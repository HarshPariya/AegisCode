"""Coding runtime factory selecting primary OpenHands runtime or ModelGateway runtime."""
from packages.config.settings import get_settings
from runtimes.base import CoderRuntime, RuntimeContext
from runtimes.gateway_runtime import ModelGatewayCoderRuntime
from runtimes.openhands_runtime import OpenHandsCoderRuntime


def get_coder_runtime() -> CoderRuntime:
    settings = get_settings()
    if settings.CODER_RUNTIME == "model_gateway":
        return ModelGatewayCoderRuntime()
    return OpenHandsCoderRuntime()


__all__ = [
    "CoderRuntime",
    "RuntimeContext",
    "OpenHandsCoderRuntime",
    "ModelGatewayCoderRuntime",
    "get_coder_runtime",
]
