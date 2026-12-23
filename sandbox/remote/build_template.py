"""Reproducible custom E2B sandbox template builder for AegisCode (REM-07).

Builds an isolated micro-VM template derived from E2B `base` containing pinned
Python and Node.js testing/linting/typechecking tooling without mounting host
credentials or relaxing network-disabled runtime policies.
"""
from __future__ import annotations

import os
from typing import Any, Optional

from e2b import Template, default_build_logger

TEMPLATE_NAME = "aegiscode-sandbox-v1"
PYTHON_PACKAGES = [
    "pytest==8.3.5",
    "pytest-asyncio==0.24.0",
    "ruff==0.9.6",
    "mypy==1.15.0",
]
NODE_PACKAGES = [
    "typescript@5.7.3",
]


def build_aegiscode_template_spec() -> Any:
    """Return the declarative E2B Template specification."""
    return (
        Template()
        .from_template("base")
        .apt_install(["ripgrep"])
        .pip_install(PYTHON_PACKAGES, g=True)
        .npm_install(NODE_PACKAGES, g=True)
        .run_cmd("mkdir -p /home/user/workspace && chown -R user:user /home/user/workspace", user="root")
    )


def build_template(
    name: str = TEMPLATE_NAME,
    api_key: Optional[str] = None,
    cpu_count: int = 2,
    memory_mb: int = 2048,
):
    """Build and deploy the custom E2B template using E2B SDK v2."""
    resolved_key = (api_key or os.environ.get("E2B_API_KEY") or os.environ.get("SANDBOX_API_KEY") or "").strip()
    if not resolved_key:
        raise RuntimeError("E2B_API_KEY or SANDBOX_API_KEY is required to build the E2B template.")

    spec = build_aegiscode_template_spec()
    return Template.build(
        spec,
        name=name,
        cpu_count=cpu_count,
        memory_mb=memory_mb,
        on_build_logs=default_build_logger(),
        api_key=resolved_key,
    )


if __name__ == "__main__":
    from dotenv import dotenv_values

    env_cfg = dotenv_values(".env")
    key = os.environ.get("E2B_API_KEY") or env_cfg.get("E2B_API_KEY") or ""
    info = build_template(api_key=key)
    print(f"Built E2B template: alias={TEMPLATE_NAME} template_id={info.template_id} build_id={info.build_id}")
