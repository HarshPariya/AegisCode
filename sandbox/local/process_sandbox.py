"""Restricted Local Process Sandbox (development & unit test use only)."""
import asyncio
import os
import shlex
import shutil
import stat
import time
from pathlib import Path
from typing import List, Optional

from packages.contracts.models import DiffSummary
from packages.shared.errors import SandboxError, SecurityBlockError
from packages.shared.logging import redact_secrets
from sandbox.interface.base import SandboxExecutionResult, SandboxProvider
from sandbox.interface.diff_helper import collect_git_diff_summary
from sandbox.policy import validate_safe_relative_path, validate_sandbox_command


def _force_remove_readonly(func, path, excinfo):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        pass


def safe_rmtree(path: Path):
    if not path.exists():
        return
    try:
        shutil.rmtree(path, onerror=_force_remove_readonly)
    except Exception:
        shutil.rmtree(path, ignore_errors=True)


class LocalProcessSandbox(SandboxProvider):
    """Local isolated workspace directory sandbox for development and test environments."""

    def __init__(self, base_workspaces_dir: Optional[str] = None):
        self.base_dir = Path(base_workspaces_dir or os.path.join(os.getcwd(), "workspaces")).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _get_workspace_path(self, workspace_id: str) -> Path:
        clean_id = validate_safe_relative_path(workspace_id)
        ws_path = (self.base_dir / clean_id).resolve()
        if not str(ws_path).startswith(str(self.base_dir)):
            raise SecurityBlockError(f"Directory traversal detected for workspace: {workspace_id}")
        return ws_path

    def _get_safe_file_path(self, workspace_id: str, file_path: str, allow_empty: bool = False) -> Path:
        ws_path = self._get_workspace_path(workspace_id)
        if allow_empty and not file_path:
            return ws_path
        clean_rel = validate_safe_relative_path(file_path)
        target = (ws_path / clean_rel).resolve()
        if not str(target).startswith(str(ws_path)):
            raise SecurityBlockError(f"Filesystem escape detected for path: {file_path}")
        return target

    async def create_workspace(self, workspace_id: str) -> str:
        ws_path = self._get_workspace_path(workspace_id)
        safe_rmtree(ws_path)
        ws_path.mkdir(parents=True, exist_ok=True)
        return str(ws_path)

    async def write_file(self, workspace_id: str, file_path: str, content: str) -> None:
        target = self._get_safe_file_path(workspace_id, file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def read_file(self, workspace_id: str, file_path: str) -> str:
        target = self._get_safe_file_path(workspace_id, file_path)
        if not target.exists():
            raise SandboxError(f"File not found: {file_path}")
        if target.is_dir():
            files = await self.list_files(workspace_id, file_path)
            return "Directory listing:\n" + "\n".join(files if files else ["(empty directory)"])
        try:
            return target.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return target.read_text(encoding="latin-1", errors="replace")

    async def delete_file(self, workspace_id: str, file_path: str) -> None:
        target = self._get_safe_file_path(workspace_id, file_path)
        if target.exists() and target.is_file():
            target.unlink()

    async def list_files(self, workspace_id: str, sub_path: str = "") -> List[str]:
        target = self._get_safe_file_path(workspace_id, sub_path, allow_empty=True)
        if not target.exists():
            return []
        ws_root = self._get_workspace_path(workspace_id)
        files = []
        for root, dirs, filenames in os.walk(target):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__", ".venv", "venv", ".next")]
            for f in filenames:
                if f.endswith((".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".pyc", ".pack", ".idx")):
                    continue
                full = Path(root) / f
                rel = full.relative_to(ws_root)
                files.append(str(rel).replace("\\", "/"))
        return sorted(files)

    async def execute_command(
        self,
        workspace_id: str,
        command: str,
        timeout: Optional[int] = None,
    ) -> SandboxExecutionResult:
        validate_sandbox_command(command)
        ws_path = self._get_workspace_path(workspace_id)
        if not ws_path.exists():
            raise SandboxError(f"Workspace {workspace_id} does not exist.")

        timeout_sec = timeout or 60
        start_time = time.time()

        parts = shlex.split(command)
        cmd, args = parts[0], parts[1:]

        # Strip all host/app secrets; pass minimal runtime paths only
        safe_env = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOME", "LANG", "NODE_PATH")
        }
        safe_env["GIT_TERMINAL_PROMPT"] = "0"
        safe_env["GCM_INTERACTIVE"] = "never"

        try:
            process = await asyncio.create_subprocess_exec(
                cmd,
                *args,
                cwd=str(ws_path),
                env=safe_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    process.communicate(),
                    timeout=timeout_sec,
                )
                duration = round(time.time() - start_time, 2)
                exit_code = process.returncode or 0
                return SandboxExecutionResult(
                    success=(exit_code == 0),
                    exit_code=exit_code,
                    stdout=redact_secrets(stdout_bytes.decode("utf-8", errors="replace")[:25000]),
                    stderr=redact_secrets(stderr_bytes.decode("utf-8", errors="replace")[:25000]),
                    duration_seconds=duration,
                    timed_out=False,
                )
            except asyncio.TimeoutError:
                process.kill()
                return SandboxExecutionResult(
                    success=False,
                    exit_code=-1,
                    stdout="",
                    stderr=f"Command timed out after {timeout_sec} seconds",
                    duration_seconds=float(timeout_sec),
                    timed_out=True,
                )
        except Exception as exc:
            return SandboxExecutionResult(
                success=False,
                exit_code=1,
                stdout="",
                stderr=redact_secrets(str(exc)),
                duration_seconds=round(time.time() - start_time, 2),
            )

    async def collect_diff(self, workspace_id: str) -> DiffSummary:
        return await collect_git_diff_summary(self, workspace_id)

    async def destroy_workspace(self, workspace_id: str) -> None:
        ws_path = self._get_workspace_path(workspace_id)
        safe_rmtree(ws_path)
