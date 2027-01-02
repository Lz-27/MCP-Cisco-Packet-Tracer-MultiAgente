from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from mcp.types import LATEST_PROTOCOL_VERSION

from pt_mcp.mcp_server.server import EXPOSED_TOOLS, FORBIDDEN_SCHEMA_KEYWORDS

ROOT = Path(__file__).resolve().parents[2]
ENVELOPE_KEYS = {
    "ok",
    "data",
    "warnings",
    "error_code",
    "suggested_fix",
    "revision",
}


def _env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PT_MCP_HOME": str(tmp_path / "home"),
            "PT_DRIVER_MODE": "offline",
            "LOG_LEVEL": "INFO",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        }
    )
    src = str(ROOT / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    env.update(overrides)
    return env


def _start(tmp_path: Path, **overrides: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "pt_mcp"],
        cwd=ROOT,
        env=_env(tmp_path, **overrides),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def _send(proc: subprocess.Popen[str], message: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
    proc.stdin.flush()


def _recv(proc: subprocess.Popen[str]) -> dict[str, Any]:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line, "el servidor cerró stdout antes de responder"
    parsed = json.loads(line)
    assert parsed["jsonrpc"] == "2.0"
    return parsed


def _stop(proc: subprocess.Popen[str]) -> tuple[int, str, str]:
    try:
        assert proc.stdin is not None
        proc.stdin.close()
        returncode = proc.wait(timeout=15)
        stdout = proc.stdout.read() if proc.stdout is not None else ""
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        return returncode, stdout, stderr
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_stdio_server_contract_and_stdout_hygiene(tmp_path: Path) -> None:
    proc = _start(tmp_path)
    try:
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "contract-test", "version": "0.1.0"},
                },
            },
        )
        initialized = _recv(proc)
        assert initialized["id"] == 1
        assert "result" in initialized
        assert initialized["result"]["serverInfo"]["name"] == "pt-mcp"

        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {},
            },
        )
        listed = _recv(proc)
        assert listed["id"] == 2
        tools = listed["result"]["tools"]
        assert [tool["name"] for tool in tools] == list(EXPOSED_TOOLS)
        for tool in tools:
            assert tool["description"]
            schema_text = json.dumps(tool["inputSchema"])
            for keyword in FORBIDDEN_SCHEMA_KEYWORDS:
                assert keyword not in schema_text, (tool["name"], keyword)
            annotations = tool["annotations"]
            assert annotations["destructiveHint"] is False
            assert annotations["idempotentHint"] is True
            assert annotations["openWorldHint"] is False
            assert annotations["readOnlyHint"] is (
                tool["name"] in {"get_status", "get_catalog", "get_topology"}
            )

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_status", "arguments": {}},
            },
        )
        status = _recv(proc)
        assert status["id"] == 3
        result = status["result"]
        assert result["isError"] is False
        assert set(result["structuredContent"]) == ENVELOPE_KEYS
        assert result["structuredContent"]["ok"] is True
        assert result["structuredContent"]["data"]["mode"] == "offline"
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "upsert_devices", "arguments": {}},
            },
        )
        invalid = _recv(proc)
        assert invalid["id"] == 4
        bad_result = invalid["result"]
        assert bad_result["isError"] is True
        assert set(bad_result["structuredContent"]) == ENVELOPE_KEYS
        assert bad_result["structuredContent"]["error_code"] == "INVALID_INPUT"
        assert bad_result["content"][0]["text"].startswith("INVALID_INPUT: ")

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "create_workspace",
                    "arguments": {"workspace_id": "lab1", "name": "Laboratorio 1"},
                },
            },
        )
        created = _recv(proc)
        assert created["id"] == 5
        create_result = created["result"]
        assert create_result["isError"] is False
        assert create_result["structuredContent"]["revision"] == 0
        assert create_result["structuredContent"]["data"]["stage"] == "draft"

        returncode, remaining_stdout, stderr = _stop(proc)
        assert returncode == 0
        assert remaining_stdout == ""
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    workspace_file = tmp_path / "home" / "workspaces" / "lab1.json"
    assert workspace_file.is_file()
    persisted = json.loads(workspace_file.read_text(encoding="utf-8"))
    assert persisted["workspace_id"] == "lab1"
    assert persisted["revision"] == 0

    log_lines = [line for line in stderr.splitlines() if line.strip()]
    assert log_lines, "se esperaba al menos un log en stderr"
    for line in log_lines:
        entry = json.loads(line)
        assert entry["logger"].startswith("pt_mcp")
        assert "level" in entry and "message" in entry
    assert any("server_started" in line for line in stderr.splitlines())


def test_live_mode_fails_on_stderr_without_polluting_stdout(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "pt_mcp"],
        cwd=ROOT,
        env=_env(tmp_path, PT_DRIVER_MODE="live"),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert completed.returncode == 2
    assert completed.stdout == ""
    entries = [json.loads(line) for line in completed.stderr.splitlines() if line.strip()]
    assert any(
        entry.get("message") == "server_start_failed"
        and entry.get("error_code") == "DRIVER_UNAVAILABLE"
        for entry in entries
    )
