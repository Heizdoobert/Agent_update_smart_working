#!/usr/bin/env python3
"""Run Ruff, mypy, compileall, and bounded stdlib-only AST checks."""
from __future__ import annotations

import argparse
import ast
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Module:
    name: str
    path: Path
    tree: ast.Module


def _module_name(root: Path, path: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join([root.name, *parts])


def _load_modules(root: Path) -> dict[str, Module]:
    result: dict[str, Module] = {}
    for path in sorted(root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError) as exc:
            raise ValueError(f"cannot parse {path}: {exc}") from exc
        result[_module_name(root, path)] = Module(_module_name(root, path), path, tree)
    if not result:
        raise ValueError(f"no Python modules found under {root}")
    return result


def _relative(current: str, level: int, imported: str, is_package: bool) -> str:
    package = current.split(".") if is_package else current.split(".")[:-1]
    if level > len(package):
        return ""
    base = package[: len(package) - level + 1]
    return ".".join([*base, imported]) if imported else ".".join(base)


def _local_targets(current: str, node: ast.ImportFrom, modules: dict[str, Module]) -> list[str]:
    base = (
        _relative(current, node.level, node.module or "", modules[current].path.name == "__init__.py")
        if node.level
        else (node.module or "")
    )
    targets: list[str] = []
    for alias in node.names:
        child = f"{base}.{alias.name}"
        if alias.name != "*" and child in modules:
            targets.append(child)
        elif base in modules:
            # Attribute imports depend on the base even when another alias
            # in the same statement resolves to a child module.
            targets.append(base)
    return list(dict.fromkeys(targets))


def _bound_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    def statements(nodes: list[ast.stmt]) -> list[ast.stmt]:
        result: list[ast.stmt] = []
        for item in nodes:
            result.append(item)
            branches: list[list[ast.stmt]] = []
            if isinstance(item, ast.If):
                branches = [item.body, item.orelse]
            elif isinstance(item, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                branches = [item.body, item.orelse] if hasattr(item, "orelse") else [item.body]
            elif isinstance(item, (ast.Try, ast.TryStar)):
                branches = [item.body, item.orelse, item.finalbody, *(handler.body for handler in item.handlers)]
            for branch in branches:
                result.extend(statements(branch))
        return result

    for node in statements(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(target.id for target in targets if isinstance(target, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(alias.asname or alias.name.split(".")[0] for alias in node.names if alias.name != "*")
    return names


def _literal_exports(node: ast.expr) -> list[str] | tuple[str, ...] | None:
    if isinstance(node, (ast.List, ast.Tuple)):
        values = [item.value for item in node.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
        if len(values) == len(node.elts):
            return values if isinstance(node, ast.List) else tuple(values)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal_exports(node.left), _literal_exports(node.right)
        if isinstance(left, list) and isinstance(right, list):
            return left + right
        if isinstance(left, tuple) and isinstance(right, tuple):
            return left + right
    return None


def _mentions_module_exports(node: ast.AST) -> bool:
    # Function/class bodies have their own bindings and are not module writes.
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        return False
    return (isinstance(node, ast.Name) and node.id == "__all__") or any(
        _mentions_module_exports(child) for child in ast.iter_child_nodes(node)
    )


def _exports(tree: ast.Module) -> tuple[list[str] | None, bool]:
    values: list[str] | tuple[str, ...] | None = None
    uncertain = False
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets, value = [node.target], node.value
        else:
            uncertain |= _mentions_module_exports(node)
            continue
        if not any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
            uncertain |= _mentions_module_exports(node)
            continue
        literal = _literal_exports(value) if value is not None else None
        if isinstance(node, ast.AugAssign):
            if isinstance(node.op, ast.Add) and isinstance(values, list) and isinstance(literal, list):
                values += literal
            elif isinstance(node.op, ast.Add) and isinstance(values, tuple) and isinstance(literal, tuple):
                values += literal
            else:
                uncertain = True
        elif literal is None:
            uncertain = True
        else:
            values = literal
    return (list(values) if values is not None else None), uncertain


def _clean_dependency(dep: object) -> str:
    return re.split(r"[<=>!~ ]", str(dep), maxsplit=1)[0]


def _dependencies(root: Path) -> tuple[set[str], set[str]]:
    try:
        data = tomllib.loads((root.parent / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"cannot read pyproject.toml: {exc}") from exc
    project = data.get("project", {})
    mandatory = {_clean_dependency(dep) for dep in project.get("dependencies", [])}
    optional = {_clean_dependency(dep) for values in project.get("optional-dependencies", {}).values() for dep in values}
    return mandatory, optional


def check_ast(root: Path, *, imports: bool, exports: bool) -> int:
    if not root.is_dir() or not (root / "__init__.py").exists():
        print(f"error: --root must be a package directory containing __init__.py: {root}", file=sys.stderr)
        return 2
    try:
        modules = _load_modules(root)
        mandatory, _optional = _dependencies(root)
    except ValueError as exc:
        print(f"checker failure: {exc}", file=sys.stderr)
        return 2
    package = root.name
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    graph = {name: set[str]() for name in modules}
    errors: list[str] = []
    warnings: list[str] = []

    def external_import(module: Module, imported: str, lineno: int) -> None:
        dependency = imported.split(".", 1)[0]
        if dependency in stdlib | mandatory:
            return
        if module.name == "agent_system.memory.embedder" and dependency in {"numpy", "fastembed"}:
            warnings.append(f"{module.path}:{lineno}: optional dependency {dependency} boundary unverified")
        else:
            errors.append(f"{module.path}:{lineno}: undeclared import {imported}")

    for name, module in modules.items():
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported = alias.name
                    if imported == package or imported.startswith(package + "."):
                        if imported in modules:
                            graph[name].add(imported)
                        else:
                            errors.append(f"{module.path}:{node.lineno}: unresolved local import {imported}")
                    else:
                        external_import(module, imported, node.lineno)
            elif isinstance(node, ast.ImportFrom):
                local = node.level or (node.module and (node.module == package or node.module.startswith(package + ".")))
                if local:
                    targets = _local_targets(name, node, modules)
                    if not targets:
                        errors.append(f"{module.path}:{node.lineno}: unresolved local import from {node.module or '.'}")
                    graph[name].update(targets)
                    base = (
                        _relative(name, node.level, node.module or "", module.path.name == "__init__.py")
                        if node.level else node.module or ""
                    )
                    target_module = modules.get(base)
                    if target_module:
                        available = _bound_names(target_module.tree)
                        _, computed = _exports(target_module.tree)
                        for alias in node.names:
                            if alias.name == "*" or alias.name in available or f"{base}.{alias.name}" in modules:
                                continue
                            if computed or "__getattr__" in available:
                                warnings.append(f"{module.path}:{node.lineno}: dynamic re-export {alias.name} from {base} unverified")
                            else:
                                errors.append(f"{module.path}:{node.lineno}: re-export {alias.name} missing from {base}")
                elif node.module:
                    external_import(module, node.module, node.lineno)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "importlib"
            ):
                warnings.append(f"{module.path}:{node.lineno}: dynamic import boundary unverified")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
                warnings.append(f"{module.path}:{node.lineno}: dynamic getattr boundary unverified")
        if exports and module.path.name == "__init__.py":
            names_exported, computed = _exports(module.tree)
            if computed:
                warnings.append(f"{module.path}: computed __all__ unverified")
            elif names_exported is not None:
                missing = sorted(set(names_exported) - _bound_names(module.tree))
                if missing and "__getattr__" in _bound_names(module.tree):
                    warnings.append(f"{module.path}: __all__ names resolved dynamically via __getattr__; unverified")
                else:
                    errors.extend(f"{module.path}: __all__ exports missing name {item}" for item in missing)
    if imports:
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(current: str, trail: list[str]) -> None:
            if current in visiting:
                errors.append("import cycle: " + " -> ".join(trail[trail.index(current) :]))
                return
            if current in visited:
                return
            visiting.add(current)
            for target in sorted(graph[current]):
                visit(target, [*trail, target])
            visiting.remove(current)
            visited.add(current)

        for current in sorted(modules):
            visit(current, [current])
    for warning in sorted(set(warnings)):
        print(f"warning: {warning}", file=sys.stderr)
    for error in sorted(set(errors)):
        print(f"error: {error}", file=sys.stderr)
    return 1 if errors else 0


def _run(command: list[str]) -> int:
    print("+", " ".join(command))
    try:
        return subprocess.run(command, check=False).returncode
    except OSError as exc:
        print(f"checker failure: {exc}", file=sys.stderr)
        return 2


def _tool(name: str) -> str:
    sibling = shutil.which(name, path=str(Path(sys.executable).parent))
    if sibling:
        return sibling
    local = Path(".venv") / ("Scripts" if sys.platform == "win32" else "bin") / name
    if local.exists():
        return str(local)
    return shutil.which(name) or name


def _shell_scripts(root: Path) -> list[str]:
    """*.sh files plus extensionless sh/bash-shebang scripts (e.g. b1/agent-claude)."""
    shebang = re.compile(rb"#![^\n]*\b(ba)?sh\b")
    return sorted(
        str(path)
        for path in root.rglob("*")
        if path.is_file() and (path.suffix == ".sh" or shebang.match(path.read_bytes().split(b"\n", 1)[0]))
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("agent_system"))
    parser.add_argument("--imports", action="store_true")
    parser.add_argument("--exports", action="store_true")
    args = parser.parse_args(argv)
    if args.imports or args.exports:
        return check_ast(args.root, imports=args.imports, exports=args.exports)
    shell = _shell_scripts(Path("deploy"))
    # compileall writes bytecode by design; send it to a throwaway prefix so the
    # gate never leaves __pycache__ in the tree (deploy/ policy tests forbid it).
    with tempfile.TemporaryDirectory() as pycache:
        for command in (
            [_tool("ruff"), "check", "agent_system/", "tests/", "deploy/"],
            # deploy/ tests import pytest, so only the site-packages run covers deploy/.
            [_tool("mypy"), "agent_system/", "deploy/"],
            [sys.executable, "-m", "mypy", "--no-site-packages", "--no-incremental", "agent_system/"],
            [sys.executable, "-X", f"pycache_prefix={pycache}", "-m", "compileall", "-q", "agent_system", "tests/", "deploy/"],
            *[["bash", "-n", script] for script in shell],
        ):
            result = _run(command)
            if result:
                return result if result in (1, 2) else 2
    return check_ast(args.root, imports=True, exports=True)


if __name__ == "__main__":
    raise SystemExit(main())
