import pytest
from datetime import datetime, timedelta, timezone
from database.models.task import Task
from database.repositories.task_repository import TaskRepository
from packages.shared.constants import TaskStatus
from services.worker.main import DurableWorker, LEASE_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_durable_worker_claim_and_release():
    task_repo = TaskRepository()
    worker = DurableWorker(worker_id="worker-unit-test-1")

    task = Task(
        organization_id="org-worker-unit",
        user_id="usr-worker-unit",
        repository_id="repo-worker-unit",
        title="Worker unit lease test",
        description="Test atomic claiming and releasing of tasks",
        status=TaskStatus.QUEUED,
    )
    created = await task_repo.create(task)

    try:
        claimed = await worker.claim_next_task(task_id=created.id)
        assert claimed is not None
        assert claimed.id == created.id
        assert claimed.locked_by == "worker-unit-test-1"
        assert claimed.heartbeat_at is not None

        worker2 = DurableWorker(worker_id="worker-unit-test-2")
        claimed_again = await worker2.claim_next_task(task_id=created.id)
        assert claimed_again is None

        await worker.release_task(created.id)
        released = await task_repo.get_by_id(created.id, organization_id="org-worker-unit")
        assert released.locked_by is None
        assert released.heartbeat_at is None

        claimed_by_2 = await worker2.claim_next_task(task_id=created.id)
        assert claimed_by_2 is not None
        assert claimed_by_2.locked_by == "worker-unit-test-2"
    finally:
        await task_repo.delete(created.id)


@pytest.mark.asyncio
async def test_durable_worker_crash_recovery_stale_lease():
    task_repo = TaskRepository()
    crashed_time = datetime.now(timezone.utc) - timedelta(seconds=LEASE_TIMEOUT_SECONDS + 60)

    orphaned_task = Task(
        organization_id="org-crash-recovery",
        user_id="usr-crash-recovery",
        repository_id="repo-crash-recovery",
        title="Orphaned Implementation Task",
        description="Simulates worker dying mid-execution leaving stale lease",
        status=TaskStatus.IMPLEMENTATION,
        locked_by="dead-worker-999",
        locked_at=crashed_time,
        heartbeat_at=crashed_time,
    )
    created = await task_repo.create(orphaned_task)

    try:
        survivor_worker = DurableWorker(worker_id="survivor-worker-001")
        recovered = await survivor_worker.claim_next_task(task_id=created.id)
        assert recovered is not None
        assert recovered.id == created.id
        assert recovered.locked_by == "survivor-worker-001"
        assert recovered.heartbeat_at > crashed_time
    finally:
        await task_repo.delete(created.id)
