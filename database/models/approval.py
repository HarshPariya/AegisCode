from datetime import datetime
from typing import Any, Dict, Optional
from pydantic import Field
from database.models.base import MongoBaseModel


class Approval(MongoBaseModel):
    task_id: str
    organization_id: str
    approval_type: str = "execution_approval"  # plan_approval | execution_approval
    requested_by: str = "system"
    requested_by_agent: str = "supervisor"
    action: str = "High-Risk Operation"
    approved_by: Optional[str] = None
    status: str = "pending"  # pending | approved | rejected
    risk_level: str = "MEDIUM"
    reason: str = ""
    details: Dict[str, Any] = Field(default_factory=dict)
    decision: Optional[str] = None
    decision_reason: Optional[str] = None
    decision_note: Optional[str] = None
    decided_by_user_id: Optional[str] = None
    decided_at: Optional[datetime] = None
    diff: Optional[str] = None
