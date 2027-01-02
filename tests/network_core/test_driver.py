from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError

from pt_mcp.network_core.catalog import Catalog, EvidenceLevel, build_provisional_catalog
from pt_mcp.network_core.driver import (
    PLAN_STEP_ADAPTER,
    ConfigureHostStep,
    ConfigureIosStep,
    CreateDeviceStep,
    CreateLinkStep,
    DriverMode,
    DriverStatus,
    ObservedDevice,
    ObservedEndpoint,
    ObservedLink,
    ObservedPort,
    ObservedState,
    PTDriver,
    Reachability,
    SaveLabStep,
    StepOp,
    StepOutcome,
    TestOutcome,
    dump_plan_step,
    load_plan_step,
)
from pt_mcp.network_core.errors import ErrorCode
from pt_mcp.network_core.ir import ExpectedOutcome, TestCase


def test_driver_interface_is_abstract() -> None:
    with pytest.raises(TypeError):
        PTDriver()  # type: ignore[abstract]


def test_fake_driver_conforms_to_the_contract() -> None:
    class FakeDriver(PTDriver):
        @property
        def mode(self) -> DriverMode:
            return DriverMode.OFFLINE

        async def get_status(self) -> DriverStatus:
            return DriverStatus(mode=self.mode, available=True, detail="simulado")

        async def get_catalog(self) -> Catalog:
            return build_provisional_catalog()

        async def read_state(self) -> ObservedState:
            return ObservedState()

        async def apply_step(self, step: Any) -> StepOutcome:
            return StepOutcome(step_id=step.id, ok=True)

        async def run_test(self, case: TestCase) -> TestOutcome:
            return TestOutcome(
                test_id=case.id,
                expected=case.expected,
                observed=Reachability.REACHABLE,
                evidence=EvidenceLevel.MODELED,
            )

    async def exercise() -> None:
        driver = FakeDriver()
        assert isinstance(driver, PTDriver)
        status = await driver.get_status()
        assert status.mode is DriverMode.OFFLINE
        assert (await driver.get_catalog()).devices
        assert (await driver.read_state()).devices == ()
        outcome = await driver.apply_step(
            SaveLabStep(id="save-1", description="Guardar laboratorio")
        )
        assert outcome.ok is True
        case = TestCase.model_validate(
            {
                "id": "web",
                "source": "pc1",
                "destination": "srv1",
                "protocol": "http",
                "expected": "allow",
            }
        )
        result = await driver.run_test(case)
        assert result.passed is True
        assert result.evidence is EvidenceLevel.MODELED

    asyncio.run(exercise())


def test_driver_modes_are_closed() -> None:
    assert {mode.value for mode in DriverMode} == {"offline", "live"}
    assert {op.value for op in StepOp} == {
        "create_device",
        "create_link",
        "configure_ios",
        "configure_host",
        "save_lab",
    }


STEP_FIXTURES: list[tuple[dict[str, Any], type[Any]]] = [
    (
        {
            "id": "dev-1",
            "op": "create_device",
            "device_name": "R1",
            "model": "2911",
            "role": "router",
            "x": 100,
            "y": 200,
        },
        CreateDeviceStep,
    ),
    (
        {
            "id": "link-1",
            "op": "create_link",
            "a_device": "R1",
            "a_port": "GigabitEthernet0/0",
            "b_device": "SW1",
            "b_port": "GigabitEthernet0/1",
            "cable": "straight_through",
        },
        CreateLinkStep,
    ),
    (
        {
            "id": "ios-1",
            "op": "configure_ios",
            "device_name": "SW1",
            "commands": ["enable", "configure terminal", "vlan 10", "name USUARIOS", "end"],
        },
        ConfigureIosStep,
    ),
    (
        {
            "id": "host-1",
            "op": "configure_host",
            "device_name": "PC1",
            "host": {
                "port": "FastEthernet0",
                "ipv4": "192.168.10.20/24",
                "gateway": "192.168.10.1",
                "dns_servers": ["192.168.30.10"],
            },
        },
        ConfigureHostStep,
    ),
    ({"id": "save-1", "op": "save_lab"}, SaveLabStep),
]


@pytest.mark.parametrize(("payload", "expected_type"), STEP_FIXTURES)
def test_each_closed_step_validates_and_round_trips(
    payload: dict[str, Any], expected_type: type[Any]
) -> None:
    step = PLAN_STEP_ADAPTER.validate_python(payload)
    assert isinstance(step, expected_type)
    raw = dump_plan_step(step)
    assert load_plan_step(raw) == step
    assert load_plan_step(raw.encode("utf-8")) == step


def test_plan_step_rejects_unknown_ops_and_missing_fields() -> None:
    invalid: list[dict[str, Any]] = [
        {"id": "x", "op": "run_javascript", "code": "1+1"},
        {"id": "dev-1", "op": "create_device", "device_name": "R1", "model": "2911"},
        {"id": "link-1", "op": "create_link", "a_device": "R1", "a_port": "GigabitEthernet0/0"},
        {"id": "ios-1", "op": "configure_ios", "device_name": "SW1", "commands": []},
        {"id": "save-1", "op": "save_lab", "path": "C:/tmp/x.pkt"},
        {"id": "Save-1", "op": "save_lab"},
    ]
    for payload in invalid:
        with pytest.raises(ValidationError):
            PLAN_STEP_ADAPTER.validate_python(payload)


@pytest.mark.parametrize(
    "command",
    ["enable\nreload", "enable\r\nreload", "  enable", "enable  ", "", "enable\treload"],
)
def test_cli_commands_reject_injection_and_blank_lines(command: str) -> None:
    with pytest.raises(ValidationError):
        ConfigureIosStep.model_validate(
            {"id": "ios-1", "device_name": "SW1", "commands": [command]}
        )


def test_step_outcome_requires_error_code_only_on_failure() -> None:
    assert StepOutcome(step_id="a", ok=True).error_code is None
    failure = StepOutcome(step_id="a", ok=False, error_code=ErrorCode.COMMAND_REJECTED)
    assert failure.ok is False
    with pytest.raises(ValidationError):
        StepOutcome(step_id="a", ok=False)
    with pytest.raises(ValidationError):
        StepOutcome(step_id="a", ok=True, error_code=ErrorCode.COMMAND_REJECTED)


def make_outcome(expected: str, observed: Reachability) -> TestOutcome:
    return TestOutcome(
        test_id="web",
        expected=ExpectedOutcome(expected),
        observed=observed,
        evidence=EvidenceLevel.VERIFIED,
    )


def test_test_outcome_computes_passed_from_expected_and_observed() -> None:
    assert make_outcome("allow", Reachability.REACHABLE).passed is True
    assert make_outcome("allow", Reachability.UNREACHABLE).passed is False
    assert make_outcome("block", Reachability.UNREACHABLE).passed is True
    assert make_outcome("block", Reachability.REACHABLE).passed is False
    assert make_outcome("allow", Reachability.TIMEOUT).passed is None
    assert make_outcome("block", Reachability.ERROR).passed is None
    dumped = make_outcome("allow", Reachability.REACHABLE).model_dump(mode="json")
    assert dumped["passed"] is True


def test_test_outcome_requires_explicit_evidence() -> None:
    with pytest.raises(ValidationError):
        TestOutcome(
            test_id="web",
            expected=ExpectedOutcome.ALLOW,
            observed=Reachability.REACHABLE,
        )


def sample_state() -> ObservedState:
    return ObservedState(
        pt_version="9.0.1",
        devices=(
            ObservedDevice(
                name="SW1",
                model="2960-24TT",
                ports=(
                    ObservedPort(name="FastEthernet0/1", admin_up=True),
                    ObservedPort(name="FastEthernet0/2", admin_up=False),
                ),
            ),
            ObservedDevice(
                name="PC1",
                model="PC-PT",
                ports=(
                    ObservedPort(
                        name="FastEthernet0", ipv4="192.168.10.20/24", admin_up=True
                    ),
                ),
            ),
        ),
        links=(
            ObservedLink(
                endpoint_a=ObservedEndpoint(device="PC1", port="FastEthernet0"),
                endpoint_b=ObservedEndpoint(device="SW1", port="FastEthernet0/1"),
            ),
        ),
    )


def test_observed_state_fingerprint_is_order_independent() -> None:
    state = sample_state()
    reordered = ObservedState(
        pt_version=state.pt_version,
        devices=(
            state.devices[1],
            ObservedDevice(
                name="SW1",
                model="2960-24TT",
                ports=tuple(reversed(state.devices[0].ports)),
            ),
        ),
        links=(
            ObservedLink(
                endpoint_a=state.links[0].endpoint_b,
                endpoint_b=state.links[0].endpoint_a,
            ),
        ),
    )
    assert state.fingerprint() == reordered.fingerprint()
    assert len(state.fingerprint()) == 64
    assert ObservedState.model_validate(state.model_dump(mode="json")) == state


def test_observed_state_fingerprint_detects_drift() -> None:
    state = sample_state()
    changed_ip = ObservedState.model_validate(
        state.model_copy(
            update={
                "devices": (
                    state.devices[0],
                    ObservedDevice(
                        name="PC1",
                        model="PC-PT",
                        ports=(
                            ObservedPort(
                                name="FastEthernet0",
                                ipv4="192.168.10.21/24",
                                admin_up=True,
                            ),
                        ),
                    ),
                )
            }
        ).model_dump()
    )
    changed_link = state.model_copy(
        update={
            "links": (
                ObservedLink(
                    endpoint_a=ObservedEndpoint(device="PC1", port="FastEthernet0"),
                    endpoint_b=ObservedEndpoint(device="SW1", port="FastEthernet0/2"),
                ),
            )
        }
    )
    changed_gateway = state.model_copy(
        update={
            "devices": (
                state.devices[0],
                ObservedDevice(
                    name="PC1",
                    model="PC-PT",
                    ports=(
                        ObservedPort(
                            name="FastEthernet0",
                            ipv4="192.168.10.20/24",
                            admin_up=True,
                            gateway="192.168.10.1",
                            dns_servers=("192.168.30.10",),
                            description="PC de usuarios",
                        ),
                    ),
                ),
            )
        }
    )
    changed_hostname = state.model_copy(
        update={
            "devices": (
                state.devices[0],
                ObservedDevice(
                    name="PC1",
                    model="PC-PT",
                    hostname="PC1-LAB",
                    ports=state.devices[1].ports,
                ),
            )
        }
    )
    empty = ObservedState()
    assert len(
        {
            state.fingerprint(),
            changed_ip.fingerprint(),
            changed_link.fingerprint(),
            changed_gateway.fingerprint(),
            changed_hostname.fingerprint(),
        }
    ) == 5
    assert empty.fingerprint() != state.fingerprint()


def test_driver_status_and_observed_models_reject_unknown_fields() -> None:
    status = DriverStatus(mode="offline", available=True, detail="listo")
    assert status.pt_version is None
    with pytest.raises(ValidationError):
        DriverStatus.model_validate({"mode": "offline", "available": True, "extra": 1})
    with pytest.raises(ValidationError):
        DriverStatus.model_validate({"mode": "remote", "available": True})
    with pytest.raises(ValidationError):
        ObservedPort.model_validate({"name": "FastEthernet0", "extra": True})
    with pytest.raises(ValidationError):
        ObservedPort.model_validate({"name": "FastEthernet0\nreload"})
