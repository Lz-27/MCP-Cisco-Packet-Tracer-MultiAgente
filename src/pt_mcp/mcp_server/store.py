"""Persistencia atómica de workspaces en disco.

Cada workspace es un archivo JSON independiente bajo ``$PT_MCP_HOME/workspaces``.
La escritura usa archivo temporal en el mismo directorio, ``fsync`` y
``os.replace`` para que un corte no deje un JSON a medias. Los permisos se
restringen al usuario cuando el sistema lo permite.
"""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
from pathlib import Path

from pydantic import ValidationError

from pt_mcp.network_core.errors import ErrorCode, PtMcpError
from pt_mcp.network_core.ir import TopologyIR
from pt_mcp.network_core.workspace import Workspace, create_workspace

_WORKSPACE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def resolve_home() -> Path:
    """Devuelve ``PT_MCP_HOME`` o ``~/.pt-mcp`` si la variable no está definida."""
    raw = os.environ.get("PT_MCP_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".pt-mcp"


class WorkspaceStore:
    """Almacén de workspaces con carga y guardado atómicos."""

    def __init__(self, home: Path) -> None:
        self._home = home
        self._workspaces = home / "workspaces"

    @property
    def home(self) -> Path:
        return self._home

    @property
    def directory(self) -> Path:
        return self._workspaces

    @staticmethod
    def _check_id(workspace_id: str) -> None:
        if not _WORKSPACE_ID_RE.match(workspace_id):
            raise PtMcpError(
                ErrorCode.INVALID_INPUT,
                f"workspace_id inválido: {workspace_id!r}",
                location="workspace_id",
                suggested_fix=(
                    "Usa un slug en minúsculas: letra inicial, luego letras, números, "
                    "guion o guion_bajo (máximo 32 caracteres)."
                ),
            )

    def _path(self, workspace_id: str) -> Path:
        self._check_id(workspace_id)
        return self._workspaces / f"{workspace_id}.json"

    def exists(self, workspace_id: str) -> bool:
        return self._path(workspace_id).is_file()

    def list_ids(self) -> tuple[str, ...]:
        if not self._workspaces.is_dir():
            return ()
        return tuple(sorted(path.stem for path in self._workspaces.glob("*.json")))

    def load(self, workspace_id: str) -> Workspace:
        path = self._path(workspace_id)
        if not path.is_file():
            raise PtMcpError(
                ErrorCode.WORKSPACE_NOT_FOUND,
                f"No existe el workspace {workspace_id!r}",
                location="workspace_id",
                suggested_fix="Crea el workspace con create_workspace o revisa el id.",
            )
        try:
            raw = path.read_text(encoding="utf-8")
            workspace = Workspace.model_validate_json(raw)
        except (OSError, ValidationError, ValueError) as exc:
            raise PtMcpError(
                ErrorCode.INTERNAL_ERROR,
                f"El workspace {workspace_id!r} guardado no se puede leer: {exc}",
                suggested_fix="Revisa o elimina el archivo del workspace y vuelve a crearlo.",
            ) from exc
        if workspace.workspace_id != workspace_id:
            raise PtMcpError(
                ErrorCode.INTERNAL_ERROR,
                f"El archivo de {workspace_id!r} contiene otro workspace_id",
                suggested_fix="Revisa la carpeta de workspaces.",
            )
        return workspace

    def save(self, workspace: Workspace) -> None:
        self._workspaces.mkdir(parents=True, exist_ok=True)
        destination = self._path(workspace.workspace_id)
        payload = workspace.model_dump_json(indent=2)
        file_descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{workspace.workspace_id}.",
            suffix=".tmp",
            dir=self._workspaces,
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(file_descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != "nt":
                os.chmod(temp_path, 0o600)
            os.replace(temp_path, destination)
            if os.name != "nt":
                with contextlib.suppress(OSError):
                    os.chmod(self._workspaces, 0o700)
        except BaseException:
            with contextlib.suppress(OSError):
                temp_path.unlink()
            raise

    def create(
        self,
        workspace_id: str,
        name: str,
        topology: TopologyIR | None = None,
    ) -> Workspace:
        self._check_id(workspace_id)
        try:
            workspace = create_workspace(workspace_id, name, topology)
        except ValidationError as exc:
            first = exc.errors()[0]
            location = ".".join(str(part) for part in first.get("loc", ())) or "name"
            raise PtMcpError(
                ErrorCode.INVALID_INPUT,
                f"Datos del workspace inválidos en {location}: {first.get('msg', exc)}",
                location=location,
                suggested_fix="Revisa workspace_id y name.",
            ) from exc
        if self.exists(workspace_id):
            raise PtMcpError(
                ErrorCode.WORKSPACE_EXISTS,
                f"El workspace {workspace_id!r} ya existe",
                location="workspace_id",
                suggested_fix="Usa otro workspace_id o continúa con get_topology.",
            )
        self.save(workspace)
        return workspace
