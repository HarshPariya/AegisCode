"""Tenant-scoped MongoDB repositories for Repository Health Audit records."""
from __future__ import annotations

from typing import Optional

from database.models.audit import (
    AuditFinding,
    AuditSummary,
    RepairExecution,
    RepairPlan,
    RepositoryAudit,
    RepositoryAuditFile,
    RootCause,
    VerificationResult,
)
from database.repositories.base import BaseRepository
from packages.shared.errors import AuthorizationError


class _TenantScopedAuditRepo(BaseRepository):
    async def get_scoped(self, id: str, organization_id: str):
        doc = await super().get_by_id(id)
        if not doc:
            return None
        if doc.organization_id != organization_id:
            raise AuthorizationError(
                f"Resource {id} in {self.collection_name} does not belong to organization {organization_id}"
            )
        return doc


class RepositoryAuditRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(RepositoryAudit, "repository_audits")

    async def get_by_id_or_task(self, id_or_task_id: str, organization_id: str) -> Optional[RepositoryAudit]:
        col = await self._col()
        doc = await col.find_one(
            {
                "$or": [
                    {"id": id_or_task_id},
                    {"_id": id_or_task_id},
                    {"task_id": id_or_task_id},
                ]
            }
        )
        if not doc:
            return None
        model = self._to_model(doc)
        if model.organization_id != organization_id:
            raise AuthorizationError(
                f"Audit '{id_or_task_id}' does not belong to organization '{organization_id}'."
            )
        return model

    async def list_by_org(
        self,
        organization_id: str,
        *,
        repository_id: Optional[str] = None,
        audit_mode: Optional[str] = None,
        status: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[RepositoryAudit]:
        query: dict = {"organization_id": organization_id}
        if repository_id:
            query["repository_id"] = repository_id
        if audit_mode:
            query["audit_mode"] = audit_mode
        if status:
            query["status"] = status.upper()
        return await self.list(
            query=query,
            skip=skip,
            limit=limit,
            sort_field="created_at",
            sort_direction=-1,
        )


class RepositoryAuditFileRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(RepositoryAuditFile, "repository_audit_files")

    async def replace_for_audit(self, audit_id: str, organization_id: str, items: list[RepositoryAuditFile]) -> None:
        col = await self._col()
        await col.delete_many({"audit_id": audit_id, "organization_id": organization_id})
        if not items:
            return
        docs = []
        for item in items:
            d = item.model_dump()
            d["_id"] = d["id"]
            docs.append(d)
        for i in range(0, len(docs), 250):
            await col.insert_many(docs[i : i + 250])

    async def list_paginated(
        self,
        audit_id: str,
        organization_id: str,
        *,
        category: Optional[str] = None,
        inspection_status: Optional[str] = None,
        ecosystem: Optional[str] = None,
        search: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[list[RepositoryAuditFile], int]:
        import re

        query: dict = {"audit_id": audit_id, "organization_id": organization_id}
        if category:
            query["category"] = category
        if inspection_status:
            query["inspection_status"] = inspection_status
        if ecosystem:
            query["ecosystem"] = ecosystem
        if search:
            safe_q = re.escape(search.strip()[:120])
            if safe_q:
                query["file_path"] = {"$regex": safe_q, "$options": "i"}
        total = await self.count(query)
        rows = await self.list(
            query=query,
            skip=skip,
            limit=limit,
            sort_field="priority_score",
            sort_direction=-1,
        )
        return rows, total


class AuditFindingRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(AuditFinding, "audit_findings")

    async def replace_for_audit(self, audit_id: str, organization_id: str, items: list[AuditFinding]) -> None:
        col = await self._col()
        await col.delete_many({"audit_id": audit_id, "organization_id": organization_id})
        if not items:
            return
        docs = []
        for item in items:
            d = item.model_dump()
            d["_id"] = d["id"]
            docs.append(d)
        await col.insert_many(docs)

    async def list_for_audit(
        self,
        audit_id: str,
        organization_id: str,
        *,
        severity: Optional[str] = None,
        nature: Optional[str] = None,
        category: Optional[str] = None,
        root_cause_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 100,
    ) -> tuple[list[AuditFinding], int]:
        query: dict = {"audit_id": audit_id, "organization_id": organization_id}
        if severity:
            query["severity"] = severity
        if nature:
            query["nature"] = nature
        if category:
            query["category"] = category
        if root_cause_id:
            query["root_cause_id"] = root_cause_id
        total = await self.count(query)
        rows = await self.list(
            query=query,
            skip=skip,
            limit=limit,
            sort_field="created_at",
            sort_direction=1,
        )
        return rows, total


class RootCauseRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(RootCause, "audit_root_causes")

    async def replace_for_audit(self, audit_id: str, organization_id: str, items: list[RootCause]) -> None:
        col = await self._col()
        await col.delete_many({"audit_id": audit_id, "organization_id": organization_id})
        if not items:
            return
        docs = []
        for item in items:
            d = item.model_dump()
            d["_id"] = d["id"]
            docs.append(d)
        await col.insert_many(docs)

    async def list_for_audit(self, audit_id: str, organization_id: str) -> list[RootCause]:
        return await self.list(
            query={"audit_id": audit_id, "organization_id": organization_id},
            sort_field="priority_rank",
            sort_direction=1,
            limit=200,
        )


class RepairPlanRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(RepairPlan, "audit_repair_plans")

    async def get_latest_for_audit(self, audit_id: str, organization_id: str) -> Optional[RepairPlan]:
        rows = await self.list(
            query={"audit_id": audit_id, "organization_id": organization_id},
            sort_field="created_at",
            sort_direction=-1,
            limit=1,
        )
        return rows[0] if rows else None


class RepairExecutionRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(RepairExecution, "audit_repair_executions")

    async def list_for_audit(self, audit_id: str, organization_id: str) -> list[RepairExecution]:
        return await self.list(
            query={"audit_id": audit_id, "organization_id": organization_id},
            sort_field="executed_at",
            sort_direction=1,
            limit=100,
        )


class VerificationResultRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(VerificationResult, "audit_verification_results")

    async def list_for_audit(self, audit_id: str, organization_id: str) -> list[VerificationResult]:
        return await self.list(
            query={"audit_id": audit_id, "organization_id": organization_id},
            sort_field="created_at",
            sort_direction=1,
            limit=50,
        )


class AuditSummaryRepository(_TenantScopedAuditRepo):
    def __init__(self):
        super().__init__(AuditSummary, "audit_summaries")

    async def upsert_for_audit(self, summary: AuditSummary) -> AuditSummary:
        col = await self._col()
        data = summary.model_dump()
        existing = await col.find_one(
            {"audit_id": summary.audit_id, "organization_id": summary.organization_id}
        )
        if existing:
            data.pop("id", None)
            data.pop("_id", None)
            await col.update_one({"_id": existing["_id"]}, {"$set": data})
            return summary
        data["_id"] = data["id"]
        await col.insert_one(data)
        return summary

    async def get_for_audit(self, audit_id: str, organization_id: str) -> Optional[AuditSummary]:
        col = await self._col()
        doc = await col.find_one({"audit_id": audit_id, "organization_id": organization_id})
        return self._to_model(doc) if doc else None
