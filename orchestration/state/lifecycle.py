"""Validated workflow state machine with strict transition enforcement."""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

from database.models.task import Task, TaskEvent
from database.repositories.audit_repository import AuditRepository
from database.repositories.task_repository import TaskRepository
from packages.shared.constants import TaskStatus
from packages.shared.errors import WorkflowTransitionError
from packages.shared.logging import get_logger

logger = get_logger("aegiscode.orchestration.lifecycle")

VALID_TRANSITIONS: Dict[TaskStatus, Set[TaskStatus]] = {
    TaskStatus.CREATED: {TaskStatus.QUEUED, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.QUEUED: {TaskStatus.REPOSITORY_ANALYSIS, TaskStatus.PLANNING, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.REPOSITORY_ANALYSIS: {
        TaskStatus.PLANNING,
        TaskStatus.TESTING,
        TaskStatus.IMPLEMENTATION,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.PLANNING: {
        TaskStatus.WAITING_FOR_PLAN_APPROVAL,
        TaskStatus.SECURITY_REVIEW,
        TaskStatus.IMPLEMENTATION,
        TaskStatus.TESTING,
        TaskStatus.CODE_REVIEW,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.WAITING_FOR_PLAN_APPROVAL: {
        TaskStatus.IMPLEMENTATION,
        TaskStatus.TESTING,
        TaskStatus.SECURITY_REVIEW,
        TaskStatus.BLOCKED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.IMPLEMENTATION: {
        TaskStatus.TESTING,
        TaskStatus.SECURITY_REVIEW,
        TaskStatus.CODE_REVIEW,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.TESTING: {
        TaskStatus.REPAIRING,
        TaskStatus.PLANNING,
        TaskStatus.SECURITY_REVIEW,
        TaskStatus.CODE_REVIEW,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.REPAIRING: {
        TaskStatus.TESTING,
        TaskStatus.IMPLEMENTATION,
        TaskStatus.SECURITY_REVIEW,
        TaskStatus.FAILED,
        TaskStatus.BLOCKED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.SECURITY_REVIEW: {
        TaskStatus.PLANNING,
        TaskStatus.IMPLEMENTATION,
        TaskStatus.CODE_REVIEW,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.CODE_REVIEW: {
        TaskStatus.WAITING_FOR_APPROVAL,
        TaskStatus.CREATING_BRANCH,
        TaskStatus.COMPLETED,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.WAITING_FOR_APPROVAL: {
        TaskStatus.CREATING_BRANCH,
        TaskStatus.BLOCKED,
        TaskStatus.CANCELLED,
        TaskStatus.FAILED,
    },
    TaskStatus.CREATING_BRANCH: {
        TaskStatus.COMMITTING,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.COMMITTING: {
        TaskStatus.CREATING_PULL_REQUEST,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.CREATING_PULL_REQUEST: {
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    # Recoverable / Resume transitions
    TaskStatus.FAILED: {TaskStatus.QUEUED, TaskStatus.REPOSITORY_ANALYSIS, TaskStatus.CREATING_BRANCH},
    TaskStatus.BLOCKED: {TaskStatus.QUEUED, TaskStatus.WAITING_FOR_PLAN_APPROVAL, TaskStatus.WAITING_FOR_APPROVAL, TaskStatus.CANCELLED},
    TaskStatus.CANCELLED: {TaskStatus.QUEUED},
    TaskStatus.COMPLETED: set(),
}


def _to_status_enum(value: TaskStatus | str) -> TaskStatus:
    if isinstance(value, TaskStatus):
        return value
    return TaskStatus(str(value))


class TaskStateManager:
    def __init__(self, task_repo: Optional[TaskRepository] = None, audit_repo: Optional[AuditRepository] = None):
        self.task_repo = task_repo or TaskRepository()
        self.audit_repo = audit_repo or AuditRepository()

    async def transition_to(
        self,
        task: Task,
        new_status: TaskStatus | str,
        actor: str = "supervisor",
        reason: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        organization_id: Optional[str] = None,
    ) -> Task:
        """Strictly validate and persist a workflow state transition with event & audit logging."""
        current_status = _to_status_enum(task.status)
        target_status = _to_status_enum(new_status)

        if current_status == target_status:
            return task

        allowed = VALID_TRANSITIONS.get(current_status, set())
        if target_status not in allowed:
            raise WorkflowTransitionError(
                f"Invalid workflow transition from {current_status.value} to {target_status.value} "
                f"(allowed: {[s.value for s in allowed]})."
            )

        org_id = organization_id or task.organization_id
        update_fields: Dict[str, Any] = {"status": target_status.value}
        if target_status in (TaskStatus.FAILED, TaskStatus.BLOCKED) and reason:
            update_fields["error_message"] = reason
        elif target_status in (TaskStatus.QUEUED, TaskStatus.COMPLETED):
            update_fields["error_message"] = None

        updated_task = await self.task_repo.update(task.id, update_fields, organization_id=org_id)
        task.status = target_status
        if "error_message" in update_fields:
            task.error_message = update_fields["error_message"]

        ev_meta = dict(metadata or {})
        if reason:
            ev_meta.setdefault("reason", reason)
            ev_meta.setdefault("message", reason)
        ev_meta["from_status"] = current_status.value
        ev_meta["to_status"] = target_status.value

        event = TaskEvent(
            organization_id=org_id,
            task_id=task.id,
            run_id=task.trace_id or str(uuid.uuid4()),
            type=f"task.status.{target_status.value.lower()}",
            actor=actor,
            status=target_status.value,
            metadata=ev_meta,
            timestamp=datetime.now(timezone.utc),
        )
        await self.task_repo.add_event(event)

        if target_status in {
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.BLOCKED,
            TaskStatus.WAITING_FOR_PLAN_APPROVAL,
            TaskStatus.WAITING_FOR_APPROVAL,
        }:
            await self.audit_repo.log_action(
                organization_id=org_id,
                user_id=task.user_id,
                task_id=task.id,
                actor_type="system" if actor != "user" else "user",
                actor_id=actor,
                action=f"TASK_{target_status.value}",
                resource=f"task:{task.id}",
                result="SUCCESS" if target_status == TaskStatus.COMPLETED else target_status.value,
                details=ev_meta,
            )

        logger.info(f"Task {task.id}: {current_status.value} -> {target_status.value} (actor={actor})")
        return updated_task or task

    async def cancel_task(self, task: Task, reason: str = "Cancelled by user") -> Task:
        current = _to_status_enum(task.status)
        if current in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}:
            return task
        return await self.transition_to(
            task,
            TaskStatus.CANCELLED,
            actor="user",
            reason=reason,
            metadata={"cancellation_reason": reason},
        )

    async def resume_task(self, task: Task, approved_stage: bool = False) -> Task:
        current = _to_status_enum(task.status)
        if current == TaskStatus.WAITING_FOR_PLAN_APPROVAL:
            if not approved_stage:
                raise WorkflowTransitionError("Plan approval is required before resuming.")
            target = TaskStatus.IMPLEMENTATION
        elif current == TaskStatus.WAITING_FOR_APPROVAL:
            if not approved_stage:
                raise WorkflowTransitionError("Execution approval is required before resuming.")
            target = TaskStatus.CREATING_BRANCH
        elif current in {TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.CANCELLED}:
            target = TaskStatus.QUEUED
        else:
            raise WorkflowTransitionError(f"Cannot resume task in status {current.value}")

        return await self.transition_to(
            task,
            target,
            actor="user",
            reason=f"Resumed from {current.value}",
            metadata={"resumed_from": current.value},
        )
