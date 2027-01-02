"""Sobre de respuesta uniforme que devuelven todas las herramientas MCP."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pt_mcp.network_core.errors import ErrorCode, Finding, PtMcpError


class ToolResponse(BaseModel):
    """Respuesta uniforme: ``ok``, ``data``, ``warnings``, ``error_code``,
    ``suggested_fix`` y ``revision``.

    El mensaje legible de un error viaja en el texto del resultado MCP
    (marcado con ``isError``); aquí van el código estable y la corrección.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    data: dict[str, Any] | None = None
    warnings: tuple[Finding, ...] = ()
    error_code: ErrorCode | None = None
    suggested_fix: str | None = None
    revision: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_consistency(self) -> ToolResponse:
        if self.ok:
            if self.error_code is not None or self.suggested_fix is not None:
                raise ValueError(
                    "Una respuesta correcta no puede incluir error_code ni suggested_fix"
                )
        elif self.error_code is None:
            raise ValueError("Una respuesta fallida debe incluir error_code")
        return self

    @classmethod
    def success(
        cls,
        data: dict[str, Any] | None = None,
        *,
        warnings: tuple[Finding, ...] = (),
        revision: int | None = None,
    ) -> ToolResponse:
        return cls(ok=True, data=data, warnings=warnings, revision=revision)

    @classmethod
    def failure(
        cls,
        error_code: ErrorCode,
        *,
        suggested_fix: str | None = None,
        warnings: tuple[Finding, ...] = (),
        revision: int | None = None,
    ) -> ToolResponse:
        return cls(
            ok=False,
            warnings=warnings,
            error_code=error_code,
            suggested_fix=suggested_fix,
            revision=revision,
        )

    @classmethod
    def from_error(cls, error: PtMcpError, *, revision: int | None = None) -> ToolResponse:
        return cls.failure(
            error.code,
            suggested_fix=error.suggested_fix,
            revision=revision,
        )
