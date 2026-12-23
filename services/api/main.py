"""AegisCode AI Software Engineer — FastAPI Control Plane Entrypoint."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from database.connection import close_database, get_database, init_database
from integrations.llm.gateway import ModelGateway
from integrations.mcp.server import MCPGateway
from packages.config.settings import get_app_version, get_deployed_git_sha, get_settings
from packages.shared.errors import (
    AegisError,
    AuthError,
    AuthorizationError,
    GitHubIntegrationError,
    ModelExecutionError,
    RateLimitExceededError,
    SandboxError,
    SecurityBlockError,
    ValidationError,
    WorkflowTransitionError,
)
from packages.shared.logging import get_logger
from runtimes import get_coder_runtime
from sandbox import get_sandbox_provider
from services.api.dependencies import get_current_user
from services.api.routes import (
    approvals,
    audits,
    auth,
    events,
    github,
    governance,
    organizations,
    pull_requests,
    repositories,
    tasks,
)
from services.worker.main import DurableWorker

logger = get_logger("aegiscode.api")
settings = get_settings()

_embedded_worker: Optional[DurableWorker] = None
_embedded_worker_task: Optional[asyncio.Task] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize MongoDB connection + indexes cleanly and optionally manage embedded dev worker."""
    global _embedded_worker, _embedded_worker_task
    logger.info(
        f"Starting AegisCode API (env={settings.ENVIRONMENT}, runtime={settings.CODER_RUNTIME}, sandbox={settings.SANDBOX_PROVIDER})"
    )
    if settings.is_production:
        settings.validate_production_startup()
    await init_database()
    asyncio.create_task(auth.warm_google_jwks())

    if settings.RUN_EMBEDDED_WORKER:
        logger.warning("RUN_EMBEDDED_WORKER=true: starting embedded worker inside API process (dev convenience only).")
        _embedded_worker = DurableWorker(worker_id="embedded-api-worker")
        _embedded_worker_task = asyncio.create_task(_embedded_worker.start())

    try:
        yield
    finally:
        if _embedded_worker:
            _embedded_worker.stop()
        if _embedded_worker_task and not _embedded_worker_task.done():
            _embedded_worker_task.cancel()
            try:
                await _embedded_worker_task
            except asyncio.CancelledError:
                pass
        await auth.close_google_http_client()
        await close_database()
        logger.info("AegisCode API shutdown complete.")


app = FastAPI(
    title="AegisCode — AI Software Engineer API",
    version=get_app_version(),
    description="Control plane for autonomous AI software engineering workflows.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With", "Accept", "X-Organization-Id"],
)


@app.exception_handler(AuthError)
async def auth_error_handler(_req: Request, exc: AuthError):
    return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": exc.message})


@app.exception_handler(AuthorizationError)
async def authorization_error_handler(_req: Request, exc: AuthorizationError):
    return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": exc.message})


@app.exception_handler(SecurityBlockError)
async def security_block_handler(_req: Request, exc: SecurityBlockError):
    return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": exc.message})


@app.exception_handler(WorkflowTransitionError)
async def workflow_error_handler(_req: Request, exc: WorkflowTransitionError):
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": exc.message})


@app.exception_handler(RateLimitExceededError)
async def rate_limit_handler(_req: Request, exc: RateLimitExceededError):
    return JSONResponse(status_code=status.HTTP_429_TOO_MANY_REQUESTS, content={"detail": exc.message})


@app.exception_handler(ValidationError)
async def validation_error_handler(_req: Request, exc: ValidationError):
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": exc.message})


@app.exception_handler(GitHubIntegrationError)
async def github_error_handler(_req: Request, exc: GitHubIntegrationError):
    return JSONResponse(status_code=status.HTTP_502_BAD_GATEWAY, content={"detail": exc.message})


@app.exception_handler(ModelExecutionError)
async def model_error_handler(_req: Request, exc: ModelExecutionError):
    return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"detail": exc.message})


@app.exception_handler(SandboxError)
async def sandbox_error_handler(_req: Request, exc: SandboxError):
    return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"detail": exc.message})


@app.exception_handler(AegisError)
async def generic_aegis_error_handler(_req: Request, exc: AegisError):
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": exc.message})


# Core API routers
app.include_router(auth.router)
app.include_router(organizations.router)
app.include_router(governance.router)
app.include_router(github.router)
app.include_router(repositories.router)
app.include_router(tasks.router)
app.include_router(tasks.history_router)
app.include_router(audits.router)
app.include_router(approvals.router)
app.include_router(pull_requests.router)
app.include_router(events.router)


@app.get("/")
async def root():
    return {
        "service": "AegisCode — AI Software Engineer",
        "version": get_app_version(),
        "git_sha": get_deployed_git_sha(),
        "environment": settings.ENVIRONMENT,
        "coder_runtime": settings.CODER_RUNTIME,
        "sandbox_provider": settings.SANDBOX_PROVIDER,
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "aegiscode-api",
        "version": get_app_version(),
        "git_sha": get_deployed_git_sha(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/ready")
async def readiness():
    """Verify MongoDB, LLM credentials, coding runtime, and fail-closed sandbox readiness."""
    db_ok = False
    db_error = None
    try:
        db = await get_database()
        await asyncio.wait_for(db.command("ping"), timeout=3.0)
        db_ok = True
    except Exception as exc:
        db_error = str(exc)

    llm_health = ModelGateway().check_provider_health()
    runtime_name = get_coder_runtime().name

    sandbox_ok = False
    sandbox_error = None
    try:
        sb = get_sandbox_provider()
        sandbox_ok = sb is not None
    except Exception as exc:
        sandbox_error = str(exc)

    config_health = settings.check_production_config(strict_runtime=settings.is_production)
    ready = db_ok and sandbox_ok and (llm_health["primary_configured"] or settings.is_test) and (
        config_health["healthy"] if settings.is_production else True
    )
    status_code = status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if ready else "degraded",
            "version": get_app_version(),
            "git_sha": get_deployed_git_sha(),
            "database": {"connected": db_ok, "error": db_error},
            "llm": llm_health,
            "coder_runtime": runtime_name,
            "sandbox": {"provider": settings.SANDBOX_PROVIDER, "ready": sandbox_ok, "error": sandbox_error},
            "config_health": config_health,
            "github_app_configured": bool(settings.GITHUB_APP_ID and settings.GITHUB_PRIVATE_KEY),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )


@app.get("/api/mcp/tools")
async def list_mcp_tools(_user=Depends(get_current_user)):
    """Read-only inspection of scoped sandbox MCP tool definitions."""
    gw = MCPGateway()
    return {
        "tools": [t.model_dump() for t in gw.list_tools()],
        "external_servers": gw.list_external_servers(),
    }
