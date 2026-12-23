"""Sandbox execution engine factory with fail-closed production enforcement."""
import shutil
from packages.config.settings import get_settings
from packages.shared.errors import SecurityBlockError
from sandbox.interface.base import SandboxExecutionResult, SandboxProvider
from sandbox.local.docker_sandbox import LocalDockerSandbox
from sandbox.local.process_sandbox import LocalProcessSandbox
from sandbox.policy import validate_sandbox_command
from sandbox.remote.e2b_sandbox import E2BSandboxProvider


def get_sandbox_provider(allow_network_override: bool | None = None) -> SandboxProvider:
    """Resolve configured SandboxProvider.

    Production mode (`ENVIRONMENT=production`) fails closed unless E2B cloud micro-VM
    isolation is explicitly configured with a valid API key.
    """
    settings = get_settings()
    allow_net = (
        allow_network_override
        if allow_network_override is not None
        else settings.SANDBOX_ALLOW_NETWORK
    )

    if settings.is_production:
        if settings.SANDBOX_PROVIDER != "e2b" or not settings.resolved_sandbox_api_key:
            raise SecurityBlockError(
                "Production requires SANDBOX_PROVIDER=e2b and E2B_API_KEY/SANDBOX_API_KEY. "
                "Failing closed to protect control-plane host."
            )
        return E2BSandboxProvider(
            template=settings.E2B_TEMPLATE,
            timeout_seconds=settings.SANDBOX_TIMEOUT_SECONDS,
            allow_internet=allow_net,
        )

    if settings.SANDBOX_PROVIDER == "e2b":
        if not settings.resolved_sandbox_api_key:
            raise SecurityBlockError(
                "SANDBOX_PROVIDER=e2b configured without E2B_API_KEY / SANDBOX_API_KEY."
            )
        return E2BSandboxProvider(
            template=settings.E2B_TEMPLATE,
            timeout_seconds=settings.SANDBOX_TIMEOUT_SECONDS,
            allow_internet=allow_net,
        )

    if settings.SANDBOX_PROVIDER == "local_docker":
        return LocalDockerSandbox(image=settings.SANDBOX_DOCKER_IMAGE)

    if settings.SANDBOX_PROVIDER == "local_process":
        return LocalProcessSandbox()

    return (
        LocalDockerSandbox(image=settings.SANDBOX_DOCKER_IMAGE)
        if shutil.which("docker")
        else LocalProcessSandbox()
    )


__all__ = [
    "SandboxProvider",
    "SandboxExecutionResult",
    "LocalProcessSandbox",
    "LocalDockerSandbox",
    "E2BSandboxProvider",
    "validate_sandbox_command",
    "get_sandbox_provider",
]
