"""GitHub webhook signature verification, replay protection, and event handling."""
import hashlib
import hmac
from typing import Optional
from database.models.pull_request import PullRequest
from database.repositories.base import BaseRepository
from database.repositories.repository_repository import (
    GitHubInstallationRepository,
    RepositoryRepository,
)
from database.repositories.task_repository import TaskRepository
from database.repositories.telemetry_repository import WebhookDeliveryRepository
from packages.shared.constants import TaskStatus
from packages.shared.errors import SecurityBlockError
from packages.shared.logging import get_logger

logger = get_logger("aegiscode.github.webhooks")


def verify_github_signature(payload: bytes, signature: str, secret: str) -> bool:
    """Verify GitHub webhook HMAC-SHA256 signature."""
    if not secret:
        raise SecurityBlockError("GITHUB_WEBHOOK_SECRET is not configured.")
    if not signature or not signature.startswith("sha256="):
        raise SecurityBlockError("Invalid or missing GitHub webhook signature format.")
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise SecurityBlockError("GitHub webhook signature verification failed.")
    return True


async def handle_github_webhook_event(
    event_type: str,
    payload: dict,
    delivery_id: Optional[str] = None,
) -> dict:
    """Validate replay uniqueness and apply incoming GitHub webhook updates."""
    if delivery_id:
        delivery_repo = WebhookDeliveryRepository()
        is_new = await delivery_repo.record_if_new(delivery_id, event_type)
        if not is_new:
            logger.warning(f"Duplicate GitHub webhook delivery ignored: {delivery_id}")
            return {"status": "duplicate_ignored", "event": event_type, "delivery_id": delivery_id}

    logger.info(f"Processing GitHub webhook: {event_type} (delivery={delivery_id or 'none'})")

    if event_type == "ping":
        return {"status": "pong", "event": "ping"}

    if event_type == "pull_request":
        pr_data = payload.get("pull_request") or {}
        repo_full = (payload.get("repository") or {}).get("full_name")
        pr_number = pr_data.get("number")
        is_merged = bool(pr_data.get("merged", False))
        pr_state = "merged" if is_merged else pr_data.get("state", "open")
        merged_at = pr_data.get("merged_at")

        if repo_full and pr_number:
            pr_repo = BaseRepository(PullRequest, "pull_requests")
            task_repo = TaskRepository()
            matches = await pr_repo.list(
                query={"repository_full_name": repo_full, "pr_number": pr_number},
                limit=20,
            )
            for pr_doc in matches:
                await pr_repo.update(
                    pr_doc.id,
                    {"state": pr_state, "status": pr_state, "merged_at": merged_at},
                )
                if pr_doc.task_id:
                    updates: dict = {"pr_status": pr_state}
                    if merged_at:
                        updates["merged_at"] = merged_at
                    if is_merged:
                        updates["status"] = TaskStatus.COMPLETED.value
                    await task_repo.update(pr_doc.task_id, updates)

        return {"status": "processed", "event": event_type, "pr_state": pr_state}

    if event_type == "installation":
        action = payload.get("action")
        inst_id = (payload.get("installation") or {}).get("id")
        if action in ("deleted", "suspend") and inst_id:
            inst_repo = GitHubInstallationRepository()
            repo_repo = RepositoryRepository()
            linked = await inst_repo.find_by_installation_id_for_webhook(inst_id)
            for inst in linked:
                await repo_repo.delete_by_installation(inst.organization_id, inst_id)
                await inst_repo.delete_by_installation_and_org(inst_id, inst.organization_id)
        return {"status": "processed", "event": event_type, "action": action}

    return {"status": "received", "event": event_type}
