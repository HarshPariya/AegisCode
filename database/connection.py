"""Database connection management and index initialization using Motor."""
import asyncio
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from packages.config.settings import get_settings
from packages.shared.logging import get_logger

logger = get_logger("aegiscode.database")

_client: AsyncIOMotorClient | None = None
_db: AsyncIOMotorDatabase | None = None
_client_loop = None
_indexes_ensured = False


async def ensure_indexes(db: AsyncIOMotorDatabase) -> None:
    """Create MongoDB indexes required for tenant isolation, leasing, TTLs, and query speed."""
    global _indexes_ensured
    if _indexes_ensured:
        return
    try:
        await db["users"].create_index("email", unique=True)
        await db["users"].create_index("username", unique=True)
        await db["users"].create_index("google_id", sparse=True)
        await db["organizations"].create_index("slug", unique=True)
        await db["organizations"].create_index("owner_id")
        await db["memberships"].create_index([("organization_id", 1), ("user_id", 1)], unique=True)
        await db["memberships"].create_index("user_id")

        await db["repositories"].create_index([("organization_id", 1), ("full_name", 1)], unique=True)
        await db["github_installations"].create_index(
            [("organization_id", 1), ("installation_id", 1)], unique=True
        )

        await db["tasks"].create_index([("organization_id", 1), ("created_at", -1)])
        await db["tasks"].create_index([("status", 1), ("locked_by", 1), ("heartbeat_at", 1)])
        await db["tasks"].create_index(
            [("status", 1), ("locked_by", 1), ("heartbeat_at", 1), ("recovery_count", 1)]
        )
        await db["tasks"].create_index("idempotency_key", sparse=True)

        await db["task_steps"].create_index([("task_id", 1), ("step_number", 1)])
        await db["task_events"].create_index([("task_id", 1), ("timestamp", 1)])
        await db["task_events"].create_index([("organization_id", 1), ("task_id", 1), ("timestamp", 1)])
        await db["agent_runs"].create_index([("organization_id", 1), ("task_id", 1), ("created_at", 1)])
        await db["tool_calls"].create_index([("task_id", 1), ("run_id", 1), ("created_at", 1)])
        await db["usage_records"].create_index([("organization_id", 1), ("created_at", -1)])

        await db["approvals"].create_index([("organization_id", 1), ("task_id", 1), ("status", 1)])
        await db["pull_requests"].create_index([("organization_id", 1), ("task_id", 1)])
        await db["audit_logs"].create_index([("organization_id", 1), ("created_at", -1)])

        await db["workspace_policies"].create_index("organization_id", unique=True)
        await db["agent_configs"].create_index([("organization_id", 1), ("role", 1)], unique=True)

        await db["revoked_tokens"].create_index("jti", unique=True)
        await db["revoked_tokens"].create_index("expires_at", expireAfterSeconds=0)

        await db["webhook_deliveries"].create_index("delivery_id", unique=True)
        await db["webhook_deliveries"].create_index("received_at", expireAfterSeconds=86400 * 7)

        await db["repository_audits"].create_index([("organization_id", 1), ("created_at", -1)])
        await db["repository_audits"].create_index([("organization_id", 1), ("task_id", 1)])
        await db["repository_audit_files"].create_index(
            [("organization_id", 1), ("audit_id", 1), ("priority_score", -1)]
        )
        await db["repository_audit_files"].create_index(
            [("organization_id", 1), ("audit_id", 1), ("category", 1), ("inspection_status", 1)]
        )
        await db["audit_findings"].create_index([("organization_id", 1), ("audit_id", 1), ("severity", 1)])
        await db["audit_findings"].create_index([("organization_id", 1), ("audit_id", 1), ("root_cause_id", 1)])
        await db["audit_root_causes"].create_index([("organization_id", 1), ("audit_id", 1), ("priority_rank", 1)])
        await db["audit_repair_plans"].create_index([("organization_id", 1), ("audit_id", 1), ("created_at", -1)])
        await db["audit_repair_executions"].create_index([("organization_id", 1), ("audit_id", 1), ("executed_at", 1)])
        await db["audit_verification_results"].create_index([("organization_id", 1), ("audit_id", 1), ("created_at", 1)])
        await db["audit_summaries"].create_index([("organization_id", 1), ("audit_id", 1)], unique=True)

        _indexes_ensured = True
        logger.debug("MongoDB indexes ensured.")
    except Exception as exc:
        logger.warning(f"Index initialization skipped or partial: {exc}")


async def init_database() -> None:
    global _client, _db, _client_loop, _indexes_ensured
    current_loop = asyncio.get_running_loop()

    if _client is not None and _client_loop == current_loop:
        return

    if _client is not None:
        try:
            _client.close()
        except Exception:
            pass
        _client = None
        _db = None
        _indexes_ensured = False

    settings = get_settings()
    _client = AsyncIOMotorClient(
        settings.MONGODB_URI,
        minPoolSize=settings.MONGODB_MIN_POOL_SIZE,
        maxPoolSize=settings.MONGODB_MAX_POOL_SIZE,
        serverSelectionTimeoutMS=10000,
        connectTimeoutMS=10000,
        socketTimeoutMS=30000,
        tz_aware=True,
    )
    _db = _client[settings.MONGODB_DATABASE]
    _client_loop = current_loop

    try:
        await asyncio.wait_for(_db.command("ping"), timeout=4.0)
        await ensure_indexes(_db)
    except Exception as exc:
        logger.warning(f"Database warm-up ping deferred: {exc}")


async def close_database() -> None:
    global _client, _db, _client_loop, _indexes_ensured
    if _client:
        try:
            _client.close()
        except Exception:
            pass
        _client = None
        _db = None
        _client_loop = None
        _indexes_ensured = False


async def get_database() -> AsyncIOMotorDatabase:
    global _client, _db, _client_loop
    current_loop = asyncio.get_running_loop()
    if _client is None or _db is None or _client_loop != current_loop:
        await init_database()
    assert _db is not None
    return _db
