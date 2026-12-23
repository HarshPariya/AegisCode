"""E2B Cloud Sandbox Provider — isolated remote micro-VM execution."""
import asyncio
import os
import time
from typing import Any, Dict, List, Optional

from packages.contracts.models import DiffSummary
from packages.shared.errors import SandboxError, SecurityBlockError
from packages.shared.logging import get_logger, redact_secrets
from sandbox.interface.base import SandboxExecutionResult, SandboxProvider
from sandbox.interface.diff_helper import collect_git_diff_summary
from sandbox.policy import validate_safe_relative_path, validate_sandbox_command

logger = get_logger("aegiscode.sandbox.e2b")

_active_sandboxes: Dict[str, Any] = {}
_created_workspaces: set[str] = set()
_sandbox_lock = asyncio.Lock()


def _get_e2b_api_key() -> str:
    from packages.config.settings import get_settings
    settings = get_settings()
    key = settings.resolved_sandbox_api_key or os.environ.get("E2B_API_KEY", "") or os.environ.get("SANDBOX_API_KEY", "")
    if not key:
        raise SecurityBlockError(
            "E2B_API_KEY / SANDBOX_API_KEY is not configured. "
            "Production execution fails closed without an isolated cloud sandbox key."
        )
    return key


class E2BSandboxProvider(SandboxProvider):
    """Isolated cloud micro-VM sandbox using official E2B AsyncSandbox."""

    def __init__(
        self,
        template: str = "base",
        timeout_seconds: int = 300,
        allow_internet: bool = False,
    ):
        self.template = template
        self.timeout_seconds = timeout_seconds
        self.sandbox_ttl = max(timeout_seconds * 3, 900)
        self.allow_internet = allow_internet

    async def _get_sandbox(self, workspace_id: str):
        async with _sandbox_lock:
            if workspace_id in _active_sandboxes:
                sandbox = _active_sandboxes[workspace_id]
                try:
                    if await sandbox.is_running():
                        if hasattr(sandbox, "set_timeout"):
                            try:
                                await sandbox.set_timeout(self.sandbox_ttl)
                            except Exception:
                                pass
                        return sandbox
                except Exception:
                    pass
                _active_sandboxes.pop(workspace_id, None)
                if workspace_id in _created_workspaces:
                    raise SandboxError(
                        f"E2B sandbox for workspace {workspace_id} expired or terminated mid-task; "
                        "workspace state was lost cleanly without fabricating results."
                    )
            return await self._create_sandbox(workspace_id)

    async def _create_sandbox(self, workspace_id: str):
        api_key = _get_e2b_api_key()
        try:
            from e2b import AsyncSandbox
        except ImportError as exc:
            raise SecurityBlockError("E2B SDK ('e2b') is not installed.") from exc

        try:
            logger.info(
                f"Creating E2B micro-VM sandbox workspace={workspace_id} "
                f"(template={self.template}, allow_network={self.allow_internet})"
            )
            sandbox = await AsyncSandbox.create(
                template=self.template,
                timeout=self.sandbox_ttl,
                allow_internet_access=self.allow_internet,
                metadata={"workspace_id": workspace_id, "service": "aegiscode"},
                api_key=api_key,
            )
            _active_sandboxes[workspace_id] = sandbox
            _created_workspaces.add(workspace_id)
            return sandbox
        except SecurityBlockError:
            raise
        except Exception as exc:
            raise SandboxError(f"Failed to create E2B sandbox for {workspace_id}: {exc}") from exc

    async def create_workspace(self, workspace_id: str) -> str:
        sandbox = await self._get_sandbox(workspace_id)
        try:
            await sandbox.files.make_dir("/home/user/workspace")
        except Exception:
            pass
        return f"e2b:{sandbox.sandbox_id}"

    async def write_file(self, workspace_id: str, file_path: str, content: str) -> None:
        clean_rel = validate_safe_relative_path(file_path)
        sandbox = await self._get_sandbox(workspace_id)
        safe_path = f"/home/user/workspace/{clean_rel}"
        try:
            if "/" in clean_rel:
                parent_dir = "/home/user/workspace/" + "/".join(clean_rel.split("/")[:-1])
                try:
                    await sandbox.files.make_dir(parent_dir)
                except Exception:
                    pass
            await sandbox.files.write(safe_path, content)
        except Exception as exc:
            raise SandboxError(f"E2B write_file failed for {clean_rel}: {exc}") from exc

    async def read_file(self, workspace_id: str, file_path: str) -> str:
        clean_rel = validate_safe_relative_path(file_path)
        sandbox = await self._get_sandbox(workspace_id)
        safe_path = f"/home/user/workspace/{clean_rel}"
        try:
            content = await sandbox.files.read(safe_path)
            return content or ""
        except Exception as exc:
            raise SandboxError(f"E2B read_file failed for {clean_rel}: {exc}") from exc

    async def delete_file(self, workspace_id: str, file_path: str) -> None:
        clean_rel = validate_safe_relative_path(file_path)
        sandbox = await self._get_sandbox(workspace_id)
        safe_path = f"/home/user/workspace/{clean_rel}"
        try:
            await sandbox.files.remove(safe_path)
        except Exception as exc:
            raise SandboxError(f"E2B delete_file failed for {clean_rel}: {exc}") from exc

    async def list_files(self, workspace_id: str, sub_path: str = "") -> List[str]:
        if sub_path:
            validate_safe_relative_path(sub_path)
        clean_sub = sub_path.strip("/")

        git_res = await self.execute_command(workspace_id, "git ls-files")
        if git_res.exit_code == 0 and git_res.stdout.strip():
            tracked = []
            for raw in git_res.stdout.splitlines():
                cleaned = raw.strip().strip('"')
                if not cleaned or cleaned.startswith(".git/"):
                    continue
                if "/node_modules/" in cleaned or cleaned.startswith("node_modules/"):
                    continue
                if "/__pycache__/" in cleaned or cleaned.startswith("__pycache__/"):
                    continue
                if not clean_sub or cleaned.startswith(clean_sub):
                    tracked.append(cleaned)
            if tracked:
                return sorted(tracked)

        find_cmd = "find . -type f -not -path '*/.git*' -not -path '*/node_modules*' -not -path '*/__pycache__*' -not -path '*/.venv*' -not -path '*/.next*'"
        find_res = await self.execute_command(workspace_id, find_cmd)
        if find_res.exit_code == 0 and find_res.stdout.strip():
            files = []
            for raw in find_res.stdout.strip().splitlines():
                cleaned = raw.strip().removeprefix("./")
                if cleaned and not cleaned.startswith(".git"):
                    if not clean_sub or cleaned.startswith(clean_sub):
                        files.append(cleaned)
            return sorted(files)
        return []

    async def execute_command(
        self,
        workspace_id: str,
        command: str,
        timeout: Optional[int] = None,
    ) -> SandboxExecutionResult:
        validate_sandbox_command(command)
        sandbox = await self._get_sandbox(workspace_id)
        timeout_sec = min(timeout or 60, self.timeout_seconds)
        start_time = time.time()

        try:
            result = await asyncio.wait_for(
                sandbox.commands.run(
                    command,
                    timeout=timeout_sec,
                    cwd="/home/user/workspace",
                ),
                timeout=float(timeout_sec + 10),
            )
            duration = round(time.time() - start_time, 2)
            exit_code = result.exit_code if result.exit_code is not None else 0
            return SandboxExecutionResult(
                success=(exit_code == 0),
                exit_code=exit_code,
                stdout=redact_secrets((result.stdout or "")[:25000]),
                stderr=redact_secrets((result.stderr or "")[:25000]),
                duration_seconds=duration,
                timed_out=False,
            )
        except asyncio.TimeoutError:
            return SandboxExecutionResult(
                success=False,
                exit_code=-1,
                stdout="",
                stderr=f"E2B command timed out after {timeout_sec}s",
                duration_seconds=float(timeout_sec),
                timed_out=True,
            )
        except Exception as exc:
            # e2b CommandExitException subclasses CommandResult and carries stdout/stderr/exit_code
            if hasattr(exc, "exit_code") and hasattr(exc, "stdout") and hasattr(exc, "stderr"):
                duration = round(time.time() - start_time, 2)
                exit_code = getattr(exc, "exit_code", 1)
                if exit_code is None:
                    exit_code = 1
                return SandboxExecutionResult(
                    success=(exit_code == 0),
                    exit_code=int(exit_code),
                    stdout=redact_secrets((getattr(exc, "stdout", "") or "")[:25000]),
                    stderr=redact_secrets((getattr(exc, "stderr", "") or "")[:25000]),
                    duration_seconds=duration,
                    timed_out=False,
                )
            return SandboxExecutionResult(
                success=False,
                exit_code=1,
                stdout="",
                stderr=redact_secrets(f"E2B sandbox execution error: {exc}"),
                duration_seconds=round(time.time() - start_time, 2),
            )

    async def collect_diff(self, workspace_id: str) -> DiffSummary:
        return await collect_git_diff_summary(self, workspace_id)

    async def destroy_workspace(self, workspace_id: str) -> None:
        async with _sandbox_lock:
            sandbox = _active_sandboxes.pop(workspace_id, None)
            _created_workspaces.discard(workspace_id)
        if sandbox:
            try:
                await sandbox.kill()
                logger.info(f"E2B sandbox destroyed for workspace {workspace_id}")
            except Exception as exc:
                logger.warning(f"E2B sandbox cleanup warning for {workspace_id}: {exc}")
