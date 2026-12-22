"""Episodic Memory for storing and retrieving past execution traces and healing recipes."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import TypedDict

from agent_system.core.contracts import TraceRecord
from agent_system.storage.sqlite_store import SQLiteStore


class RecoveryRecipe(TypedDict):
    """A recovery recipe row as returned by ``EpisodicMemory.lookup_recipe``."""

    issue_key: str
    recipe: str
    tags: list[str]
    success_count: int
    last_used: float


_RECIPE_COLUMNS = "issue_key, recipe, tags_json, success_count, last_used"
_TRACE_TAG = "COALESCE(json_extract(metadata_json, '$.checkout'), '')"


def lookup_recipe_row(
    cur: sqlite3.Cursor, issue_key: str, checkout: str | None, any_checkout: bool = False
) -> sqlite3.Row | None:
    """The checkout's own recipe, else the untagged one; ``any_checkout`` then tries the others."""
    row: sqlite3.Row | None = None
    if checkout is not None:
        row = cur.execute(
            f"SELECT {_RECIPE_COLUMNS} FROM checkout_recipes WHERE checkout = ? AND issue_key = ?;",
            (checkout, issue_key),
        ).fetchone()
    if row is None:
        row = cur.execute(
            f"SELECT {_RECIPE_COLUMNS} FROM recovery_recipes WHERE issue_key = ?;", (issue_key,)
        ).fetchone()
    if row is None and any_checkout:
        row = cur.execute(
            f"SELECT {_RECIPE_COLUMNS} FROM checkout_recipes WHERE issue_key = ? ORDER BY last_used DESC LIMIT 1;",
            (issue_key,),
        ).fetchone()
    return row


def trace_rows(cur: sqlite3.Cursor, task_id: str, checkout: str) -> list[sqlite3.Row]:
    """Steps of ``task_id`` recorded by this checkout, else the untagged ones; never another's."""
    for tag in dict.fromkeys((checkout, "")):
        rows = cur.execute(
            "SELECT task_id, step_index, action, observation, reward, done, timestamp, metadata_json "
            f"FROM traces WHERE task_id = ? AND {_TRACE_TAG} = ? ORDER BY step_index ASC;",
            (task_id, tag),
        ).fetchall()
        if rows:
            return rows
    return []


class EpisodicMemory:
    """Manages sequential execution traces and successful recovery formulas.

    ``checkout`` (see ``semantic.checkout_of``) scopes writes and reads to one checkout.
    Without it nothing is scoped: recipes go to the untagged table, as before.
    ``any_checkout`` lets a recipe lookup fall back to other checkouts.
    """

    def __init__(
        self, store: SQLiteStore | None = None, checkout: str | None = None, any_checkout: bool = False
    ) -> None:
        self.store = store or SQLiteStore()
        self.checkout = checkout
        self.any_checkout = any_checkout
        self._init_recipes_table()

    def _init_recipes_table(self) -> None:
        def _init(cur: sqlite3.Cursor) -> None:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS recovery_recipes (
                    issue_key TEXT PRIMARY KEY,
                    recipe TEXT NOT NULL,
                    tags_json TEXT DEFAULT '[]',
                    success_count INTEGER DEFAULT 1,
                    last_used REAL NOT NULL
                );
                """
            )
        self.store.execute_with_retry(_init)

    def record_trace(self, trace: TraceRecord) -> None:
        """Record an execution step into episodic memory."""
        ts = trace.timestamp or time.time()
        metadata = trace.metadata if self.checkout is None else {**trace.metadata, "checkout": self.checkout}
        metadata_json = json.dumps(metadata, ensure_ascii=False)

        def _insert(cur: sqlite3.Cursor) -> None:
            cur.execute(
                """
                INSERT INTO traces (task_id, step_index, action, observation, reward, done, timestamp, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    trace.task_id,
                    trace.step_index,
                    trace.action,
                    trace.observation,
                    trace.reward,
                    1 if trace.done else 0,
                    ts,
                    metadata_json,
                ),
            )

        self.store.execute_with_retry(_insert)

    def get_traces(self, task_id: str) -> list[TraceRecord]:
        """Retrieve all recorded trace steps for a given task ID."""
        def _fetch(cur: sqlite3.Cursor) -> list[TraceRecord]:
            if self.checkout is None:
                rows = cur.execute(
                    "SELECT task_id, step_index, action, observation, reward, done, timestamp, metadata_json "
                    "FROM traces WHERE task_id = ? ORDER BY step_index ASC;",
                    (task_id,),
                ).fetchall()
            else:
                rows = trace_rows(cur, task_id, self.checkout)
            return [
                TraceRecord(
                    task_id=r["task_id"],
                    step_index=r["step_index"],
                    action=r["action"],
                    observation=r["observation"],
                    reward=r["reward"],
                    done=bool(r["done"]),
                    timestamp=r["timestamp"],
                    metadata=json.loads(r["metadata_json"] or "{}"),
                )
                for r in rows
            ]

        return self.store.execute_with_retry(_fetch)

    def record_recipe(
        self, issue_key: str, recipe: str, tags: list[str] | None = None
    ) -> None:
        """Record or reinforce a successful recovery formula / recipe."""
        tags_json = json.dumps(tags or [], ensure_ascii=False)
        now = time.time()

        def _upsert(cur: sqlite3.Cursor) -> None:
            if self.checkout is not None:
                cur.execute(
                    """
                    INSERT INTO checkout_recipes (checkout, issue_key, recipe, tags_json, success_count, last_used)
                    VALUES (?, ?, ?, ?, 1, ?)
                    ON CONFLICT(checkout, issue_key) DO UPDATE SET
                        recipe = excluded.recipe,
                        tags_json = excluded.tags_json,
                        success_count = checkout_recipes.success_count + 1,
                        last_used = excluded.last_used;
                    """,
                    (self.checkout, issue_key, recipe, tags_json, now),
                )
                return
            cur.execute(
                """
                INSERT INTO recovery_recipes (issue_key, recipe, tags_json, success_count, last_used)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(issue_key) DO UPDATE SET
                    recipe = excluded.recipe,
                    tags_json = excluded.tags_json,
                    success_count = recovery_recipes.success_count + 1,
                    last_used = excluded.last_used;
                """,
                (issue_key, recipe, tags_json, now),
            )

        self.store.execute_with_retry(_upsert)

    def lookup_recipe(self, issue_key: str) -> RecoveryRecipe | None:
        """Find a recovery recipe by its issue key or error signature."""
        def _get(cur: sqlite3.Cursor) -> RecoveryRecipe | None:
            row = lookup_recipe_row(cur, issue_key, self.checkout, self.any_checkout)
            if not row:
                return None
            return RecoveryRecipe(
                issue_key=row["issue_key"],
                recipe=row["recipe"],
                tags=json.loads(row["tags_json"] or "[]"),
                success_count=row["success_count"],
                last_used=row["last_used"],
            )

        return self.store.execute_with_retry(_get)
