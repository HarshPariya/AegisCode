"""Docker Container Sandbox implementation for isolated local execution."""
import asyncio
import shlex
import shutil
import time
from typing import List, Optional

from packages.config.settings import get_settings
from packages.contracts.models import DiffSummary
from packages.shared.errors import SecurityBlockError
from packages.shared.logging import get_logger, redact_secrets
from sandbox.interface.base import SandboxExecutionResult, SandboxProvider
from sandbox.interface.diff_helper import collect_git_diff_summary
from sandbox.local.process_sandbox import LocalProcessSandbox
from sandbox.policy import validate_sandbox_command

logger = get_logger("aegiscode.sandbox.docker")


class LocalDockerSandbox(SandboxProvider):
    """Executes commands inside ephemeral Docker containers with strict resource & network limits."""

    def __init__(self, image: str = "python:3.12-slim"):
        self.image = image
        self.fallback_sandbox = LocalProcessSandbox()
        self.has_docker_cli = shutil.which("docker") is not None
        self._daemon_ready: Optional[bool] = None

    async def is_docker_ready(self) -> bool:
        if not self.has_docker_cli:
            return False
        if self._daemon_ready is not None:
            return self._daemon_ready
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker", "info",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=3.0)
            self._daemon_ready = (proc.returncode == 0)
            return self._daemon_ready
        except Exception:
            self._daemon_ready = False
            return False

    async def create_workspace(self, workspace_id: str) -> str:
        return await self.fallback_sandbox.create_workspace(workspace_id)

    async def write_file(self, workspace_id: str, file_path: str, content: str) -> None:
        await self.fallback_sandbox.write_file(workspace_id, file_path, content)

    async def read_file(self, workspace_id: str, file_path: str) -> str:
        return await self.fallback_sandbox.read_file(workspace_id, file_path)

    async def delete_file(self, workspace_id: str, file_path: str) -> None:
        await self.fallback_sandbox.delete_file(workspace_id, file_path)

    async def list_files(self, workspace_id: str, sub_path: str = "") -> List[str]:
        return await self.fallback_sandbox.list_files(workspace_id, sub_path)

    async def execute_command(
        self,
        workspace_id: str,
        command: str,
        timeout: Optional[int] = None,
    ) -> SandboxExecutionResult:
        validate_sandbox_command(command)
        docker_active = await self.is_docker_ready()
        settings = get_settings()

        if docker_active:
            ws_path = str(self.fallback_sandbox._get_workspace_path(workspace_id)).replace("\\", "/")
            timeout_sec = timeout or 60
            start_time = time.time()
            cmd_parts = shlex.split(command)

            docker_args = [
                "run", "--rm",
                "-v", f"{ws_path}:/workspace",
                "-w", "/workspace",
                "--network", "none",
                f"--memory={settings.SANDBOX_MAX_MEMORY_MB}m",
                f"--cpus={settings.SANDBOX_MAX_CPU_CORES}",
                "--pids-limit=128",
                "--security-opt", "no-new-privileges",
                self.image,
                *cmd_parts,
            ]

            logger.info(f"Executing in Docker container [{workspace_id}]: {command[:80]}")
            try:
                process = await asyncio.create_subprocess_exec(
                    "docker",
                    *docker_args,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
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
                return SandboxExecutionResult(
                    success=False,
                    exit_code=-1,
                    stdout="",
                    stderr=f"Docker sandbox execution timed out after {timeout_sec}s",
                    duration_seconds=float(timeout_sec),
                    timed_out=True,
                )
            except Exception as exc:
                return SandboxExecutionResult(success=False, exit_code=1, stdout="", stderr=redact_secrets(str(exc)))

        if settings.is_production:
            raise SecurityBlockError("Production environment requires E2B or active container runtime; failing closed.")

        logger.warning(f"Docker daemon inactive in dev mode; delegating to LocalProcessSandbox: '{command}'")
        return await self.fallback_sandbox.execute_command(workspace_id, command, timeout=timeout)

    async def collect_diff(self, workspace_id: str) -> DiffSummary:
        return await collect_git_diff_summary(self, workspace_id)

    async def destroy_workspace(self, workspace_id: str) -> None:
        await self.fallback_sandbox.destroy_workspace(workspace_id)
