"""Durable Background Worker for AegisCode.

Polls MongoDB for QUEUED/CREATED tasks, atomically claims leases via
find_one_and_update, emits heartbeats, recovers orphaned tasks after stale leases,
and executes workflows independently of HTTP request lifetimes.
"""
import asyncio
import signal
import sys
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from database.connection import close_database, get_database, init_database
from database.models.task import Task, TaskEvent
from database.repositories.audit_repository import AuditRepository
from database.repositories.task_repository import TaskRepository
from orchestration.graph.workflow import AegisWorkflowRunner
from packages.config.settings import get_settings
from packages.shared.constants import TaskStatus
from packages.shared.logging import get_logger

logger = get_logger("aegiscode.durable_worker")

LEASE_TIMEOUT_SECONDS = 300
HEARTBEAT_INTERVAL_SECONDS = 5
POLL_INTERVAL_SECONDS = 3

RECOVERY_ELIGIBLE_STATUSES = [
    TaskStatus.QUEUED.value,
    TaskStatus.CREATED.value,
    TaskStatus.REPOSITORY_ANALYSIS.value,
    TaskStatus.PLANNING.value,
    TaskStatus.IMPLEMENTATION.value,
    TaskStatus.TESTING.value,
    TaskStatus.REPAIRING.value,
    TaskStatus.SECURITY_REVIEW.value,
    TaskStatus.CODE_REVIEW.value,
    TaskStatus.CREATING_BRANCH.value,
    TaskStatus.COMMITTING.value,
    TaskStatus.CREATING_PULL_REQUEST.value,
]

IN_PROGRESS_STATUSES = [
    TaskStatus.REPOSITORY_ANALYSIS.value,
    TaskStatus.PLANNING.value,
    TaskStatus.IMPLEMENTATION.value,
    TaskStatus.TESTING.value,
    TaskStatus.REPAIRING.value,
    TaskStatus.SECURITY_REVIEW.value,
    TaskStatus.CODE_REVIEW.value,
    TaskStatus.CREATING_BRANCH.value,
    TaskStatus.COMMITTING.value,
    TaskStatus.CREATING_PULL_REQUEST.value,
]


class DurableWorker:
    """Durable background worker with atomic MongoDB task leasing and crash recovery."""

    def __init__(
        self,
        worker_id: Optional[str] = None,
        max_crash_recoveries: Optional[int] = None,
    ):
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.max_crash_recoveries = (
            max_crash_recoveries
            if max_crash_recoveries is not None
            else int(getattr(get_settings(), "MAX_CRASH_RECOVERIES", 3))
        )
        self.task_repo = TaskRepository()
        self.audit_repo = AuditRepository()
        self.is_running = False
        self._current_task_id: Optional[str] = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._current_exec_task: Optional[asyncio.Task] = None
        self._lease_lost: bool = False

    def _stale_threshold(self, now: datetime) -> datetime:
        return now - timedelta(seconds=LEASE_TIMEOUT_SECONDS)

    async def fail_exhausted_stale_tasks(self, task_id: Optional[str] = None) -> int:
        """Atomically move stale interrupted tasks that exhausted recovery_count to FAILED."""
        db = await get_database()
        coll = db.get_collection("tasks")
        now = datetime.now(timezone.utc)
        stale_threshold = self._stale_threshold(now)
        limit = max(0, int(self.max_crash_recoveries))

        recovery_threshold_clause: dict = (
            {"recovery_count": {"$gte": limit}}
            if limit > 0
            else {"$or": [{"recovery_count": {"$gte": 0}}, {"recovery_count": {"$exists": False}}, {"recovery_count": None}]}
        )

        stale_clauses = [
            {"pending_recovery": True},
            {"locked_by": {"$ne": None}, "heartbeat_at": {"$lt": stale_threshold}},
            {"locked_by": {"$ne": None}, "heartbeat_at": None},
        ]

        query: dict = {
            "status": {"$in": RECOVERY_ELIGIBLE_STATUSES},
            "$and": [
                recovery_threshold_clause,
                {"$or": stale_clauses},
            ],
        }
        if task_id:
            query["_id"] = task_id

        exhausted_count = 0
        while True:
            err_msg = (
                f"Task exceeded maximum worker crash recovery limit ({limit}) "
                "and was moved to FAILED to prevent infinite reclaim loops."
            )
            raw = await coll.find_one_and_update(
                query,
                {
                    "$set": {
                        "status": TaskStatus.FAILED.value,
                        "locked_by": None,
                        "heartbeat_at": None,
                        "pending_recovery": False,
                        "failure_reason": "crash_recovery_limit_exceeded",
                        "error_message": err_msg,
                        "updated_at": now,
                    }
                },
                sort=[("created_at", 1)],
                return_document=True,
            )
            if not raw:
                break
            exhausted_count += 1
            tid = str(raw.get("id") or raw.get("_id"))
            org_id = str(raw.get("organization_id") or "")
            rec_count = int(raw.get("recovery_count") or 0)
            logger.warning(
                f"[{self.worker_id}] Task {tid} exceeded max crash recoveries ({rec_count}/{limit}); marked FAILED."
            )
            try:
                await self.task_repo.add_event(
                    TaskEvent(
                        organization_id=org_id,
                        task_id=tid,
                        run_id=str(raw.get("trace_id") or tid),
                        type="worker.recovery.exhausted",
                        actor=self.worker_id,
                        status=TaskStatus.FAILED.value,
                        metadata={
                            "message": err_msg,
                            "failure_reason": "crash_recovery_limit_exceeded",
                            "recovery_count": rec_count,
                            "max_crash_recoveries": limit,
                        },
                    )
                )
                await self.audit_repo.log_action(
                    organization_id=org_id,
                    user_id=str(raw.get("user_id") or "system"),
                    task_id=tid,
                    actor_type="worker",
                    actor_id=self.worker_id,
                    action="worker.crash_recovery.exhausted",
                    resource=f"task:{tid}",
                    result="FAILED",
                    details={
                        "recovery_count": rec_count,
                        "max_crash_recoveries": limit,
                        "failure_reason": "crash_recovery_limit_exceeded",
                    },
                )
            except Exception as audit_err:
                logger.warning(f"Could not persist exhausted recovery audit for {tid}: {audit_err}")
        return exhausted_count

    async def claim_next_task(self, task_id: Optional[str] = None) -> Optional[Task]:
        """Atomically claim an available task, separating clean queue/resumes from crash recoveries."""
        db = await get_database()
        coll = db.get_collection("tasks")

        await self.fail_exhausted_stale_tasks(task_id=task_id)

        now = datetime.now(timezone.utc)
        stale_threshold = self._stale_threshold(now)
        limit = max(0, int(self.max_crash_recoveries))

        # 1. Normal claim: unclaimed QUEUED/CREATED or cleanly unlocked approval resume.
        # NEVER increments recovery_count or retry_count.
        normal_filter: dict = {
            "status": {"$in": RECOVERY_ELIGIBLE_STATUSES},
            "locked_by": None,
            "pending_recovery": {"$ne": True},
        }
        if task_id:
            normal_filter["_id"] = task_id

        normal_update = {
            "$set": {
                "locked_by": self.worker_id,
                "locked_at": now,
                "heartbeat_at": now,
                "pending_recovery": False,
                "updated_at": now,
            }
        }
        raw = await coll.find_one_and_update(
            normal_filter,
            normal_update,
            sort=[("created_at", 1)],
            return_document=True,
        )

        # 2. Stale/crash recovery claim: atomically increment recovery_count (strictly separate from retry_count)
        is_recovery_claim = False
        if not raw and limit > 0:
            recovery_filter: dict = {
                "status": {"$in": RECOVERY_ELIGIBLE_STATUSES},
                "$and": [
                    {
                        "$or": [
                            {"pending_recovery": True},
                            {"locked_by": {"$ne": None}, "heartbeat_at": {"$lt": stale_threshold}},
                            {"locked_by": {"$ne": None}, "heartbeat_at": None},
                        ]
                    },
                    {
                        "$or": [
                            {"recovery_count": {"$lt": limit}},
                            {"recovery_count": {"$exists": False}},
                            {"recovery_count": None},
                        ]
                    },
                ],
            }
            if task_id:
                recovery_filter["_id"] = task_id

            raw = await coll.find_one_and_update(
                recovery_filter,
                {
                    "$set": {
                        "locked_by": self.worker_id,
                        "locked_at": now,
                        "heartbeat_at": now,
                        "pending_recovery": False,
                        "updated_at": now,
                    },
                    "$inc": {"recovery_count": 1},
                },
                sort=[("created_at", 1)],
                return_document=True,
            )
            is_recovery_claim = raw is not None

        if not raw:
            return None
        if "_id" in raw and "id" not in raw:
            raw["id"] = str(raw["_id"])
        raw.pop("_id", None)
        claimed = Task.model_validate(raw)
        if is_recovery_claim:
            logger.warning(
                f"[{self.worker_id}] Recovered stale task {claimed.id} "
                f"(status={claimed.status}, recovery_count={claimed.recovery_count}/{limit}, "
                f"repair_count={claimed.retry_count})."
            )
            try:
                await self.task_repo.add_event(
                    TaskEvent(
                        organization_id=claimed.organization_id,
                        task_id=claimed.id,
                        run_id=claimed.trace_id or claimed.id,
                        type="worker.lease.recovered",
                        actor=self.worker_id,
                        status=getattr(claimed.status, "value", str(claimed.status)),
                        metadata={
                            "message": f"Recovered interrupted lease (attempt {claimed.recovery_count}/{limit}).",
                            "recovery_count": claimed.recovery_count,
                            "max_crash_recoveries": limit,
                            "repair_count": claimed.retry_count,
                        },
                    )
                )
            except Exception as evt_err:
                logger.warning(f"Could not emit lease recovery event for {claimed.id}: {evt_err}")
        return claimed

    async def _heartbeat_loop(self, task_id: str) -> None:
        db = await get_database()
        coll = db.get_collection("tasks")
        while self.is_running and self._current_task_id == task_id:
            try:
                await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
                res = await coll.update_one(
                    {
                        "_id": task_id,
                        "locked_by": self.worker_id,
                        "status": {"$ne": TaskStatus.CANCELLED.value},
                    },
                    {"$set": {"heartbeat_at": datetime.now(timezone.utc)}},
                )
                if getattr(res, "matched_count", 1) == 0:
                    self._lease_lost = True
                    logger.warning(
                        f"[{self.worker_id}] Heartbeat lost lease or observed cancellation for task {task_id}."
                    )
                    if self._current_exec_task and not self._current_exec_task.done():
                        self._current_exec_task.cancel()
                    break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning(f"Heartbeat warning for task {task_id}: {exc}")

    async def release_task(self, task_id: str, *, pending_recovery: bool = False) -> None:
        db = await get_database()
        coll = db.get_collection("tasks")
        try:
            await coll.update_one(
                {"_id": task_id, "locked_by": self.worker_id},
                {
                    "$set": {
                        "locked_by": None,
                        "heartbeat_at": None,
                        "pending_recovery": pending_recovery,
                    }
                },
            )
        except Exception as exc:
            logger.warning(f"Could not release lease for task {task_id}: {exc}")

    async def process_task(self, task: Task) -> None:
        self._current_task_id = task.id
        self._lease_lost = False
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(task.id))
        logger.info(
            f"[{self.worker_id}] Processing task {task.id} ('{task.title}') from status {task.status}"
        )
        interrupted = False
        try:
            runner = AegisWorkflowRunner()
            self._current_exec_task = asyncio.create_task(runner.execute_task_workflow(task))
            state = await self._current_exec_task
            logger.info(f"[{self.worker_id}] Task {task.id} yielded status {state.status}")
        except asyncio.CancelledError:
            interrupted = True
            if self._current_exec_task and not self._current_exec_task.done():
                self._current_exec_task.cancel()
                try:
                    await self._current_exec_task
                except asyncio.CancelledError:
                    pass
                except Exception as inner_exc:
                    logger.warning(f"[{self.worker_id}] Cancelled execution cleanup note: {inner_exc}")
            logger.warning(
                f"[{self.worker_id}] Task {task.id} execution interrupted (lease_lost={self._lease_lost}); "
                "re-raising for worker shutdown/recovery handling."
            )
            raise
        except Exception as exc:
            logger.error(f"[{self.worker_id}] Unhandled error executing task {task.id}: {exc}", exc_info=True)
        finally:
            if self._heartbeat_task and not self._heartbeat_task.done():
                self._heartbeat_task.cancel()
                try:
                    await self._heartbeat_task
                except asyncio.CancelledError:
                    pass
            should_mark_pending = interrupted and not self._lease_lost
            await self.release_task(task.id, pending_recovery=should_mark_pending)
            self._current_task_id = None
            self._heartbeat_task = None
            self._current_exec_task = None

    async def start(self) -> None:
        self.is_running = True
        logger.info(f"Durable Worker [{self.worker_id}] started.")
        while self.is_running:
            try:
                task = await self.claim_next_task()
                if task:
                    await self.process_task(task)
                else:
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"Durable Worker [{self.worker_id}] loop error: {exc}", exc_info=True)
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
        self.is_running = False
        logger.info(f"Durable Worker [{self.worker_id}] stopped cleanly.")

    def stop(self) -> None:
        self.is_running = False


async def run_worker() -> None:
    logger.info("Initializing AegisCode Durable Worker Engine...")
    settings = get_settings()
    if settings.is_production:
        settings.validate_production_startup(require_http_origins=False)
    await init_database()

    worker = DurableWorker()
    stop_event = asyncio.Event()

    def handle_exit(*_args):
        logger.info("Shutdown signal received for Durable Worker.")
        worker.stop()
        stop_event.set()

    loop = asyncio.get_running_loop()
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, handle_exit)
    except (NotImplementedError, AttributeError):
        signal.signal(signal.SIGINT, lambda s, f: handle_exit())
        signal.signal(signal.SIGTERM, lambda s, f: handle_exit())

    worker_task = asyncio.create_task(worker.start())
    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        pass
    finally:
        worker.stop()
        if not worker_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(worker_task), timeout=10.0)
            except asyncio.TimeoutError:
                logger.warning("Graceful worker drain timed out; cancelling active worker task.")
                worker_task.cancel()
                try:
                    await worker_task
                except asyncio.CancelledError:
                    pass
            except asyncio.CancelledError:
                pass
        await close_database()
        logger.info("Durable Worker shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        sys.exit(0)
