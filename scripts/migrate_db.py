"""Idempotent additive MongoDB schema & tenant backfill migrations (REM-06, REM-08, REM-03).

Safe to run repeatedly on live or staging databases:
- Never drops collections or wipes task records.
- Ensures tenant-aware and crash-recovery indexes.
- Backfills organization_id on task_events from parent tasks documents.
- Initializes recovery_count=0 and pending_recovery=False on legacy task docs.
- Optionally re-encrypts stored GitHub credentials onto the active ENCRYPTION_KEY.
"""
from __future__ import annotations

import asyncio
import sys
from typing import Dict

from database.connection import close_database, ensure_indexes, get_database, init_database
from packages.shared.crypto import decrypt_secret, encrypt_secret, needs_reencryption
from packages.shared.logging import get_logger

logger = get_logger("aegiscode.migrations")


async def run_migrations(db, reencrypt_tokens: bool = False) -> Dict[str, int]:
    """Execute additive backward-compatible migrations on the given Motor database."""
    await ensure_indexes(db)
    summary: Dict[str, int] = {
        "tasks_recovery_backfilled": 0,
        "tasks_type_backfilled": 0,
        "task_events_org_backfilled": 0,
        "github_tokens_reencrypted": 0,
    }

    # 1. Backfill recovery_count and pending_recovery on older Task documents
    task_res = await db["tasks"].update_many(
        {"$or": [{"recovery_count": {"$exists": False}}, {"recovery_count": None}]},
        {"$set": {"recovery_count": 0, "pending_recovery": False}},
    )
    summary["tasks_recovery_backfilled"] = int(task_res.modified_count or 0)

    # 1b. Backfill task_type on legacy Task documents additively
    task_type_res = await db["tasks"].update_many(
        {"$or": [{"task_type": {"$exists": False}}, {"task_type": None}]},
        {"$set": {"task_type": "engineering_task"}},
    )
    summary["tasks_type_backfilled"] = int(task_type_res.modified_count or 0)

    # 2. Backfill organization_id on legacy TaskEvent documents from parent Task
    missing_filter = {"$or": [{"organization_id": {"$exists": False}}, {"organization_id": None}, {"organization_id": ""}]}
    missing_task_ids = await db["task_events"].distinct("task_id", missing_filter)
    for tid in missing_task_ids:
        if not tid:
            continue
        parent = await db["tasks"].find_one(
            {"$or": [{"id": tid}, {"_id": tid}]},
            {"organization_id": 1},
        )
        org_id = (parent or {}).get("organization_id", "")
        if org_id:
            upd = await db["task_events"].update_many(
                {"task_id": tid, **missing_filter},
                {"$set": {"organization_id": org_id}},
            )
            summary["task_events_org_backfilled"] += int(upd.modified_count or 0)

    # 3. Optional safe credential re-encryption when rotating keys
    if reencrypt_tokens:
        inst_cursor = db["github_installations"].find({"access_token": {"$ne": None}})
        async for inst_doc in inst_cursor:
            raw_tok = inst_doc.get("access_token")
            if raw_tok and needs_reencryption(raw_tok):
                plain = decrypt_secret(raw_tok)
                reenc = encrypt_secret(plain)
                await db["github_installations"].update_one(
                    {"_id": inst_doc["_id"]},
                    {"$set": {"access_token": reenc}},
                )
                summary["github_tokens_reencrypted"] += 1

    return summary


async def _main() -> None:
    reencrypt = "--reencrypt-tokens" in sys.argv
    await init_database()
    try:
        db = await get_database()
        stats = await run_migrations(db, reencrypt_tokens=reencrypt)
        logger.info(f"Migrations complete: {stats}")
    finally:
        await close_database()


if __name__ == "__main__":
    asyncio.run(_main())
