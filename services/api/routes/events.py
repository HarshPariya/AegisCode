"""Server-Sent Events (SSE) live task timeline streaming with strict JWT & tenant checks."""
import asyncio
import json
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from database.repositories.telemetry_repository import (
    AgentRunRepository,
    RevokedTokenRepository,
    ToolCallRepository,
)
from database.repositories.task_repository import TaskRepository
from database.repositories.user_repository import MembershipRepository, OrganizationRepository, UserRepository
from packages.shared.auth import decode_access_token
from packages.shared.constants import TERMINAL_TASK_STATUSES
from packages.shared.errors import AuthError
from packages.shared.logging import redact_dict

router = APIRouter(prefix="/api/tasks", tags=["Events"])


async def _authenticate_sse(
    request: Request, token: Optional[str], requested_org_id: Optional[str] = None
) -> tuple[str, str]:
    raw_token = token
    if not raw_token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            raw_token = auth_header[len("Bearer "):].strip()

    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing authentication token.")

    try:
        claims = decode_access_token(raw_token)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=exc.message)

    jti = claims.get("jti")
    if jti and await RevokedTokenRepository().is_revoked(jti):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session token has been revoked.")

    user = await UserRepository().get_by_id(claims["sub"])
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User inactive or not found.")

    explicit_org_id = (requested_org_id or request.headers.get("X-Organization-Id") or "").strip()
    if explicit_org_id:
        org = await OrganizationRepository().get_by_id(explicit_org_id)
        if org and (org.owner_id == user.id or await MembershipRepository().get_membership(org.id, user.id)):
            return user.id, org.id
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not belong to the requested workspace organization.",
        )

    org_id = claims.get("org_id")
    if org_id:
        org = await OrganizationRepository().get_by_id(org_id)
        if org and (org.owner_id == user.id or await MembershipRepository().get_membership(org.id, user.id)):
            return user.id, org.id

    orgs = await OrganizationRepository().list({"owner_id": user.id}, limit=1)
    if orgs:
        return user.id, orgs[0].id
    mems = await MembershipRepository().list({"user_id": user.id}, limit=1)
    if mems:
        return user.id, mems[0].organization_id
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No active organization workspace.")


@router.get("/{task_id}/events/stream")
async def stream_task_events(
    task_id: str,
    request: Request,
    token: Optional[str] = Query(default=None),
    org_id: Optional[str] = Query(default=None),
):
    """Stream real task events over SSE until task reaches a terminal or awaiting-approval state."""
    _, active_org_id = await _authenticate_sse(request, token, org_id)
    task_repo = TaskRepository()
    task = await task_repo.get_by_id(task_id, organization_id=active_org_id)
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")

    terminal_values = {s.value for s in TERMINAL_TASK_STATUSES}

    async def event_generator():
        last_seen = 0
        last_sig = None
        run_repo = AgentRunRepository()
        tool_repo = ToolCallRepository()
        for _ in range(720):
            if await request.is_disconnected():
                break

            events = await task_repo.list_events(task_id, organization_id=active_org_id, limit=500)
            if len(events) > last_seen:
                for ev in events[last_seen:]:
                    payload = {
                        "id": ev.id,
                        "task_id": ev.task_id,
                        "run_id": ev.run_id,
                        "type": ev.type,
                        "actor": ev.actor,
                        "status": ev.status,
                        "metadata": redact_dict(ev.metadata or {}),
                        "timestamp": ev.timestamp.isoformat() if ev.timestamp else None,
                    }
                    yield f"data: {json.dumps(payload)}\n\n"
                last_seen = len(events)

            runs, tools = await asyncio.gather(
                run_repo.list_by_task(task_id, active_org_id, limit=100),
                tool_repo.list_by_task(task_id, active_org_id, limit=200),
            )
            sig = (tuple((r.id, r.status) for r in runs), len(tools))
            if sig != last_sig and last_sig is not None:
                yield f"data: {json.dumps({'type': 'telemetry.updated', 'task_id': task_id, 'runs': len(runs), 'tools': len(tools)})}\n\n"
            last_sig = sig

            latest = await task_repo.get_by_id(task_id, organization_id=active_org_id)
            cur_val = getattr(latest.status, "value", str(latest.status)) if latest else None
            if cur_val in terminal_values:
                done_payload = {
                    "event_id": "terminal",
                    "task_id": task_id,
                    "type": "task.stream.finished",
                    "actor": "system",
                    "status": cur_val,
                    "metadata": {},
                }
                yield f"data: {json.dumps(done_payload)}\n\n"
                break

            await asyncio.sleep(0.75)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
