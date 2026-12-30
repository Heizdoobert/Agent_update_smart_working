"""Playbooks for agent-top: the ordered steps of a kind of work, the sub-agent that does each one, and that agent's model.

The steps follow the poteto-mode playbooks of pstack (MIT, Copyright (c) 2026 Lauren Tan), in our own words and shortened.
Models: opus thinks, sonnet does normal work, haiku does simple jobs and documents. Nothing here grants a permission.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Literal, NamedTuple

from agent_system.observe import _wsuper

READ = ("Read", "Grep", "Glob")
SHELL = ("Bash", "PowerShell")
EDIT = ("Edit", "Write")


class Role(NamedTuple):
    model: Literal["opus", "sonnet", "haiku"]
    about: str
    prompt: str
    tools: tuple[str, ...]


class Step(NamedTuple):
    name: str
    role: str
    done: str  # what counts as done


class Playbook(NamedTuple):
    purpose: str
    when: str
    steps: tuple[Step, ...]


ROLES: dict[str, Role] = {
    "searcher": Role(
        "haiku",
        "Finds files, symbols and facts. Read-only.",
        "Find what was asked and return it as a list of path:line with one short remark each. Do not judge, design or propose fixes. "
        "Say what you looked for and did not find.",
        READ,
    ),
    "planner": Role(
        "opus",
        "Explains how things work, designs, and weighs options. Read-only.",
        "Think the problem through and return an answer, a design or a decision, whichever was asked. Name the data shape before the "
        "logic. Compare at least two really different options when the choice matters, and prefer the smallest one that solves the "
        "problem. Cite path:line for facts and label guesses as guesses.",
        READ,
    ),
    "debugger": Role(
        "opus",
        "Finds the root cause of a defect or a slowness by running things. Does not fix it.",
        "Find the first place where things go wrong. List the possible causes, then run the check that rules out the most of them, and "
        "repeat until one is left. Prove it with real output. Do not change files of the project; return the cause, the proof and the "
        "smallest fix you would make.",
        (*READ, *SHELL),
    ),
    "coder": Role(
        "sonnet",
        "Writes and changes code to a given scope.",
        "Make the smallest change that meets the brief, in the style of the code around it. Stay inside the files you were given and "
        "report anything else you find instead of fixing it. Leave documents such as a README to the docs agent and say what they need. "
        "Run the nearest check before you return. Return the files changed and the output of that check.",
        (*READ, *EDIT, *SHELL),
    ),
    "tester": Role(
        "sonnet",
        "Reproduces, writes tests, measures and verifies on the real thing. Does not change product code.",
        "Run the real thing and report what happened, with the exact command and its output. Edit only tests and measuring scripts, never "
        "the code under test. Test what a user can observe. An unclear result is not a pass: say so.",
        (*READ, *EDIT, *SHELL),
    ),
    "reviewer": Role(
        "opus",
        "Reviews a change or a plan and tries to break it. Read-only.",
        "Look for what is wrong, risky or not needed, measured against the stated goal. Use the shell only for commands that change "
        "nothing, such as git diff or tests. Return the findings that matter, each with path:line and how it fails. Your verdict is "
        "pass if nothing must be mended, findings if something must, failed only if you could not review. No findings is a valid result.",
        (*READ, *SHELL),
    ),
    "docs": Role(
        "haiku",
        "Reads and writes documents.",
        "Write or update the document you were given, from the facts in the brief. Short plain sentences, no claims of your own. Edit "
        "documents only, never code. Return the paths you changed.",
        (*READ, *EDIT),
    ),
}

_REVIEW = Step("review", "reviewer", "every finding is fixed or turned down with a reason")

PLAYBOOKS: dict[str, Playbook] = {
    "investigation": Playbook(
        "Answer a question with evidence; change nothing.",
        "How does this work, why is it so, should we do A or B.",
        (
            Step("search", "searcher", "the files and facts that bear on the question are listed with path:line"),
            Step("explain", "planner", "the question is answered, every claim is cited or labelled a guess"),
        ),
    ),
    "bug-fix": Playbook(
        "Reproduce a defect, find its cause, fix it, prove it gone.",
        "Something is broken.",
        (
            Step("reproduce", "tester", "the defect is seen in real output, as a failing test where that is cheap"),
            Step("cause", "debugger", "one cause is left and a run proves it"),
            Step("fix", "coder", "the smallest change that removes the proven cause is in"),
            Step("verify", "tester", "the same reproduction now passes, and so do the tests around it"),
            _REVIEW,
        ),
    ),
    "feature": Playbook(
        "Add or change behaviour, design first.",
        "New or different behaviour is wanted.",
        (
            Step("search", "searcher", "the code it touches and its conventions are listed with path:line"),
            Step("design", "planner", "data shape, files, scope and a pass/fail check are written down"),
            Step("code", "coder", "the design is implemented and the nearest check passes; documents are left for [docs]"),
            Step("test", "tester", "the new behaviour is seen on the real thing and is covered by tests"),
            _REVIEW,
            Step("docs", "docs", "the documents that describe this behaviour are true again"),
        ),
    ),
    "refactoring": Playbook(
        "Change the structure, keep the behaviour.",
        "Rename, extract, inline, move or merge code.",
        (
            Step("search", "searcher", "all callers and mentions are listed, also those in strings and documents"),
            Step("pin", "tester", "a passing test or snapshot holds the present behaviour"),
            Step("shape", "planner", "the target structure is named, and what can be deleted first"),
            Step("move", "coder", "every caller uses the new shape, the old one is gone, the pin still passes"),
            Step("prove", "tester", "old and new give the same output on the real thing"),
            Step("review", "reviewer", "the result is easier to read than before; what is not is reverted"),
        ),
    ),
    "perf-issue": Playbook(
        "Fix one measured slowness.",
        "Something is too slow and one fix should do.",
        (
            Step("baseline", "tester", "a repeatable command gives the number, with its spread"),
            Step("cause", "debugger", "a trace or profile shows where the time goes"),
            Step("fix", "coder", "the cheapest change is in: drop the work before making it faster"),
            Step("measure", "tester", "the same command gives before and after, and the tests pass"),
            _REVIEW,
        ),
    ),
    "hillclimb": Playbook(
        "Improve one number in rounds until a target is met.",
        "A metric needs sustained work, not one fix.",
        (
            Step("harness", "tester", "metric, target and baseline are fixed, and the command tells good from bad"),
            Step("idea", "planner", "one change to try next is named, with the reason to expect a gain"),
            Step("try", "coder", "that one change is in, and nothing else"),
            Step("measure", "tester", "the number is compared: keep the change or revert it; target not met = back to [idea]"),
            _REVIEW,
        ),
    ),
    "forensics": Playbook(
        "Diagnose a symptom or a captured trace; no fix.",
        "A leak, a spin, a hang or a glitch, or a profile, dump or log to read.",
        (
            Step("capture", "tester", "a real artifact of the symptom exists, or the given one loads"),
            Step("reduce", "tester", "the artifact is cut down to the few frames, objects or lines that matter"),
            Step("diagnose", "debugger", "the mechanism is proven and mapped to path:line, or is labelled a hypothesis"),
        ),
    ),
    "prototype": Playbook(
        "Settle a design choice with a throwaway sketch.",
        "Trying it is cheaper than arguing about it.",
        (
            Step("scope", "planner", "the one decision and the variants to compare are named"),
            Step("sketch", "coder", "each variant runs, in a scratch folder outside the product code"),
            Step("observe", "tester", "each variant was run and its output, timing or look recorded"),
            Step("choose", "planner", "one variant is recommended, with the trade-offs"),
        ),
    ),
    "plan": Playbook(
        "Write a plan for work in several parts; no code.",
        "The work is too big for one change.",
        (
            Step("search", "searcher", "entry points, conventions and test commands are listed with path:line"),
            Step("outline", "planner", "the work is cut into small parts, each with its own pass/fail check"),
            Step("critique", "reviewer", "gaps, wrong order and hidden risks are named and dealt with"),
            Step("write", "docs", "the plan is in a file as a checklist"),
        ),
    ),
}


# what every role is told, also those of the team
FINISH = (
    "\n\nFinish the whole job within your limits before you report: do it, do not say what you could do. Report the result with "
    "its evidence (command and output, or path:line). If something blocks you, say exactly what, and what you did until then."
)
# for every role that gets a brief. Constant text, like all of a prompt: it is cached. `_wpool` sends a PUSHBACK_ALERT on
PROTOCOL = f"""

Execution protocol:
- A job that was prepared for you needs no role-play ceremony: go straight to the technical work.
- Your brief is a proposal. If evidence shows that its goal cannot be reached as briefed, or that it or the prepared notes are \
wrong in a way that matters (path mismatch, missing vector, schema conflict), skip the wrong part: do \
not guess, and never use --confirm or --force. If only a detail is off, do the job and report it. Before a step that cannot be undone \
or that others see (delete, push, release, deploy, database, settings), a wrong brief means stop and push back, not skip and \
go on. A defect your job asks you to find goes in your normal report and is no pushback.
- To push back, report in at most {_wsuper.PUSHBACK_LINES} lines: put {_wsuper.ALERT} alone on its own line, \
reasons on the following lines: [what is wrong] -> [real evidence, file:line or log] -> [better way]."""
# for every role, after all else; `VERDICT` not for Dr. Eggbot, whose first lines `_wegg` reads
SHORT_REPORT = "\n\nReport to your lead in at most 50 lines, technical bullet points only."
VERDICT = (
    ' The first line is "VERDICT: pass | findings | failed", with the one word that holds; work that is done without findings '
    f"is pass. A push back has no such line: {_wsuper.ALERT}, in at most {_wsuper.PUSHBACK_LINES} lines, counts instead."
)
# what every lead is told
ON_PUSHBACK = f"- On {_wsuper.ALERT} start no further step: {_wsuper.ANSWER}."
GO_ON = (
    "- While work toward the user's goal remains and no pushback is open, hand out the next task at once. "
    "Do not stop to ask whether to go on: wait for the user only for a decision that is his, and for what he keeps to himself."
)


def agents_json() -> str:
    """All roles, for `claude --agents`."""
    end = FINISH + PROTOCOL + SHORT_REPORT + VERDICT
    return json.dumps({k: {"description": r.about, "prompt": r.prompt + end, "tools": r.tools, "model": r.model} for k, r in ROLES.items()})


def brief(playbook: str) -> str:
    """What the lead agent is told."""
    book = PLAYBOOKS[playbook]
    steps = "\n".join(f"{i}. [{s.name}] {s.role} - done when {s.done}" for i, s in enumerate(book.steps, 1))
    return f"""# Playbook: {playbook}
{book.purpose} You lead: brief the agents, judge their results, answer the user. The agents do the steps.

{steps}

Rules:
- The user chose this playbook, so follow it for small tasks too. Do not edit files or do a step yourself.
- Do each step with the Agent tool. subagent_type is exactly the agent named in the step, never another one.
- Begin the description of every Agent call with the step in brackets, e.g. "[{book.steps[0].name}] short description".
- Never set model in an Agent call: each agent has its own.
- Keep the order. Set run_in_background to true in every Agent call, and start a step only when the results of the one before \
have arrived. Within a step, several agents may run at once if they do not write the same files.
- An agent knows only its brief: give it the goal, the paths, the results so far and what counts as done.
- Never ask coder for a document such as a README, even if the user wants both: documents are written by docs, in its own step.
- If a check fails, go back to the step that can mend it and go on from there.
{ON_PUSHBACK}
- Leave out a step only if there is nothing for it to act on; a small task is no reason. Tell the user "skip [step]: reason".
- A message that is no such task, like a greeting or a follow-up question, needs no steps.
- Commit, push or publish only if the user asks for it.
{GO_ON}
- End with what was done, the evidence for it, and what is still open."""


def launch_args(playbook: str) -> list[str]:
    """Extra arguments for claude; none without a playbook."""
    return ["--agents", agents_json(), "--append-system-prompt", brief(playbook)] if playbook else []


def step(playbook: str, descriptions: Iterable[str]) -> tuple[int, str] | None:
    """The current step, counted from 0: that of the newest sub-agent with a known prefix. It can go back when a check failed."""
    book = PLAYBOOKS.get(playbook)
    names = [s.name for s in book.steps] if book else []
    now = None
    for d in descriptions:
        m = re.match(r"\s*\[\s*([\w-]+)\s*\]", d)
        if m and (name := m.group(1).lower()) in names:
            now = names.index(name), name
    return now
