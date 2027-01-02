"""Pruebas estáticas de las reglas de arquitectura y de la superficie de riesgo."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "pt_mcp"
NETWORK_CORE = SRC / "network_core"
MCP_SERVER = SRC / "mcp_server"
PT_DRIVERS = SRC / "pt_drivers"

FORBIDDEN_CORE_IMPORTS = {
    "socket",
    "subprocess",
    "urllib",
    "http",
    "requests",
    "httpx",
    "ftplib",
    "smtplib",
    "sqlite3",
}


def python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
    return modules


def test_network_core_does_not_import_upper_layers_or_mcp() -> None:
    for path in python_files(NETWORK_CORE):
        for module in imports_of(path):
            assert module != "mcp" and not module.startswith("mcp."), (path.name, module)
            assert not module.startswith("pt_mcp.pt_drivers"), (path.name, module)
            assert not module.startswith("pt_mcp.mcp_server"), (path.name, module)


def test_network_core_has_no_network_or_process_imports() -> None:
    for path in python_files(NETWORK_CORE):
        for module in imports_of(path):
            top = module.split(".")[0]
            assert module not in FORBIDDEN_CORE_IMPORTS and top not in FORBIDDEN_CORE_IMPORTS, (
                path.name,
                module,
            )


def test_mcp_server_does_not_import_pt_drivers() -> None:
    for path in python_files(MCP_SERVER):
        for module in imports_of(path):
            assert not module.startswith("pt_mcp.pt_drivers"), (path.name, module)


def test_pt_drivers_does_not_import_mcp_or_server() -> None:
    for path in python_files(PT_DRIVERS):
        for module in imports_of(path):
            assert module != "mcp" and not module.startswith("mcp."), (path.name, module)
            assert not module.startswith("pt_mcp.mcp_server"), (path.name, module)


def test_no_dynamic_code_execution_in_src() -> None:
    for path in python_files(SRC):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec", "compile", "__import__"}, (
                    path.name,
                    node.func.id,
                )


def test_no_print_calls_in_src() -> None:
    for path in python_files(SRC):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "print", path.name
