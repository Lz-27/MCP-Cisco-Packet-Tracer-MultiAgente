import pytest
from pydantic import ValidationError

from pt_mcp.network_core.errors import (
    ErrorCode,
    ErrorDetail,
    Finding,
    PtMcpError,
    Severity,
)


def test_codes_are_unique_and_use_their_own_name_as_value() -> None:
    values = [code.value for code in ErrorCode]
    assert len(values) == len(set(values))
    assert all(code.value == code.name for code in ErrorCode)


def test_codes_required_by_the_contract_exist() -> None:
    required = {
        "REVISION_CONFLICT",
        "WORKSPACE_NOT_FOUND",
        "WORKSPACE_EXISTS",
        "PLAN_NOT_FOUND",
        "PLAN_STALE",
        "PLAN_CONFLICT",
        "APPLY_IN_PROGRESS",
        "MODEL_NOT_FOUND",
        "IP_DUPLICATE",
        "SUBNET_OVERLAP",
        "NETWORK_OR_BROADCAST_ADDRESS",
        "VLSM_INSUFFICIENT",
        "GATEWAY_OUTSIDE_SUBNET",
        "DHCP_POOL_WITHOUT_EXCLUSIONS",
        "PORT_NOT_FOUND",
        "PORT_OCCUPIED",
        "CABLE_INCOMPATIBLE",
        "VLAN_UNDECLARED",
        "VLAN_NOT_ALLOWED_ON_TRUNK",
        "NATIVE_VLAN_MISMATCH",
        "COMMAND_NOT_SUPPORTED",
        "SSH_NOT_HARDENED",
        "PERMIT_ANY_UNJUSTIFIED",
        "PARTIALLY_APPLIED",
    }
    assert required <= {code.name for code in ErrorCode}


def test_error_keeps_location_and_suggested_fix() -> None:
    error = PtMcpError(
        ErrorCode.REVISION_CONFLICT,
        "La revisión esperada no coincide con la actual.",
        location="/revision",
        suggested_fix="Llama a get_topology y reintenta con la revisión vigente.",
    )
    detail = error.to_detail()
    assert detail.error_code is ErrorCode.REVISION_CONFLICT
    assert detail.location == "/revision"
    assert detail.suggested_fix is not None
    assert "REVISION_CONFLICT" in str(error)


def test_detail_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        ErrorDetail.model_validate(
            {"error_code": "INVALID_INPUT", "message": "x", "unexpected": True}
        )


def test_finding_severities_are_closed() -> None:
    assert {severity.value for severity in Severity} == {"blocking", "warning"}
    finding = Finding(
        code=ErrorCode.PERMIT_ANY_UNJUSTIFIED,
        severity=Severity.BLOCKING,
        message="permit ip any any sin justificación",
        location="/acls/0/rules/2",
    )
    assert finding.suggested_fix is None
    with pytest.raises(ValidationError):
        Finding.model_validate(
            {
                "code": "PERMIT_ANY_UNJUSTIFIED",
                "severity": "info",
                "message": "x",
                "location": "/acls/0",
            }
        )
