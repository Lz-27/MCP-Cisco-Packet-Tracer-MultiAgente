from __future__ import annotations

import json
from pathlib import Path

import pytest

from pt_mcp.mcp_server.store import WorkspaceStore, resolve_home
from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import Meta, TopologyIR
from pt_mcp.network_core.workspace import replace_topology


def make_store(tmp_path: Path) -> WorkspaceStore:
    return WorkspaceStore(tmp_path / "home")


def test_resolve_home_uses_env_and_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PT_MCP_HOME", str(tmp_path / "custom"))
    assert resolve_home() == tmp_path / "custom"

    monkeypatch.setenv("PT_MCP_HOME", "   ")
    assert resolve_home() == Path.home() / ".pt-mcp"

    monkeypatch.delenv("PT_MCP_HOME", raising=False)
    assert resolve_home() == Path.home() / ".pt-mcp"


def test_create_persists_workspace_file_without_temp_leftovers(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    workspace = store.create("lab1", "Laboratorio 1")
    path = store.directory / "lab1.json"
    assert path.is_file()
    assert store.exists("lab1")
    assert store.list_ids() == ("lab1",)

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["workspace_id"] == "lab1"
    assert raw["name"] == "Laboratorio 1"
    assert raw["revision"] == 0
    assert raw["stage"] == "draft"

    leftovers = [item.name for item in store.directory.iterdir() if item.suffix == ".tmp"]
    assert leftovers == []

    loaded = store.load("lab1")
    assert loaded == workspace


def test_store_lists_ids_sorted_and_ignores_missing_directory(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    assert store.list_ids() == ()
    store.create("zeta", "Zeta")
    store.create("alfa", "Alfa")
    assert store.list_ids() == ("alfa", "zeta")


def test_create_duplicate_workspace_fails(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("lab1", "Primero")
    with pytest.raises(PtMcpError) as excinfo:
        store.create("lab1", "Segundo")
    assert excinfo.value.code is ErrorCode.WORKSPACE_EXISTS
    assert store.load("lab1").name == "Primero"


@pytest.mark.parametrize(
    "workspace_id",
    ["", "Lab 1", "../escape", "1empieza", "a" * 33, "con/punto", "MAYUS"],
)
def test_invalid_workspace_ids_are_rejected(tmp_path: Path, workspace_id: str) -> None:
    store = make_store(tmp_path)
    with pytest.raises(PtMcpError) as excinfo:
        store.create(workspace_id, "Nombre")
    assert excinfo.value.code is ErrorCode.INVALID_INPUT
    assert not store.directory.exists()


def test_load_missing_workspace_fails(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(PtMcpError) as excinfo:
        store.load("nope")
    assert excinfo.value.code is ErrorCode.WORKSPACE_NOT_FOUND


def test_load_corrupt_or_mismatched_file_fails(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create("lab1", "Uno")
    path = store.directory / "lab1.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PtMcpError) as excinfo:
        store.load("lab1")
    assert excinfo.value.code is ErrorCode.INTERNAL_ERROR

    store.create("lab2", "Dos")
    other = store.load("lab2").model_dump_json()
    (store.directory / "lab1.json").write_text(other, encoding="utf-8")
    with pytest.raises(PtMcpError) as excinfo:
        store.load("lab1")
    assert excinfo.value.code is ErrorCode.INTERNAL_ERROR


def test_save_replaces_previous_content_atomically(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    workspace = store.create("lab1", "Uno")
    updated = replace_topology(
        workspace,
        TopologyIR(meta=Meta(name="Renombrado")),
    )
    store.save(updated)
    reloaded = store.load("lab1")
    assert reloaded.revision == 1
    assert reloaded.topology.meta.name == "Renombrado"
    assert [item.name for item in store.directory.iterdir()] == ["lab1.json"]


def test_create_accepts_initial_topology(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    topology = TopologyIR(meta=Meta(name="Inicial"))
    workspace = store.create("lab1", "Laboratorio", topology)
    assert workspace.topology == topology
    assert store.load("lab1").topology == topology


def test_create_invalid_name_maps_to_invalid_input(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(PtMcpError) as excinfo:
        store.create("lab1", "")
    assert excinfo.value.code is ErrorCode.INVALID_INPUT
