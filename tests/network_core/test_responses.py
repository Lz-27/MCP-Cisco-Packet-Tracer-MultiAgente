import pytest
from pydantic import ValidationError

from pt_mcp.network_core.errors import ErrorCode, Finding, PtMcpError, Severity
from pt_mcp.network_core.responses import ToolResponse

RESPONSE_KEYS = {"ok", "data", "warnings", "error_code", "suggested_fix", "revision"}


def test_success_dumps_all_contract_fields() -> None:
    payload = ToolResponse.success({"revision": 0}, revision=0).model_dump(mode="json")
    assert set(payload) == RESPONSE_KEYS
    assert payload["ok"] is True
    assert payload["error_code"] is None
    assert payload["suggested_fix"] is None


def test_failure_requires_and_echoes_error_code() -> None:
    error = PtMcpError(
        ErrorCode.PLAN_STALE,
        "El estado de PT cambió.",
        suggested_fix="Vuelve a ejecutar plan_changes.",
    )
    response = ToolResponse.from_error(error, revision=4)
    assert response.ok is False
    assert response.error_code is ErrorCode.PLAN_STALE
    assert response.suggested_fix == "Vuelve a ejecutar plan_changes."
    assert response.revision == 4
    assert response.model_dump(mode="json")["error_code"] == "PLAN_STALE"


def test_consistency_rules() -> None:
    with pytest.raises(ValidationError):
        ToolResponse(ok=False)
    with pytest.raises(ValidationError):
        ToolResponse(ok=True, error_code=ErrorCode.INTERNAL_ERROR)
    with pytest.raises(ValidationError):
        ToolResponse(ok=True, suggested_fix="haz algo")
    with pytest.raises(ValidationError):
        ToolResponse(ok=True, revision=-1)
    with pytest.raises(ValidationError):
        ToolResponse.model_validate({"ok": True, "extra": 1})


def test_warnings_accept_findings() -> None:
    warning = Finding(
        code=ErrorCode.PERMIT_ANY_UNJUSTIFIED,
        severity=Severity.WARNING,
        message="permit ip any any sin justificación",
        location="/acls/0/rules/1",
    )
    response = ToolResponse.success(warnings=(warning,))
    dumped = response.model_dump(mode="json")
    assert dumped["warnings"][0]["code"] == "PERMIT_ANY_UNJUSTIFIED"
    assert dumped["warnings"][0]["severity"] == "warning"
