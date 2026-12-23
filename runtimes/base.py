"""Abstract Coding Runtime interface decoupling agent orchestration from SDK implementation."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional
from packages.contracts.models import CodingResult, ResearchResult
from sandbox.interface.base import SandboxProvider


@dataclass
class RuntimeContext:
    task_id: str
    organization_id: str
    run_id: str
    workspace_id: str
    title: str
    description: str
    acceptance_criteria: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    research: Optional[ResearchResult] = None
    repair_context: Optional[str] = None
    plan_summary: Optional[str] = None
    target_files: List[str] = field(default_factory=list)
    timeout_seconds: int = 300
    max_steps: int = 16
    model_provider: Optional[str] = None
    model_name: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    allowed_tools: Optional[List[str]] = None
    on_tool_call: Optional[Callable[[str, Dict[str, Any], Dict[str, Any], Optional[str], float], Awaitable[None]]] = None
    cancel_check: Optional[Callable[[], Awaitable[bool]]] = None


class CoderRuntime(ABC):
    """Interface for autonomous coding agent runtimes operating inside an isolated sandbox."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    async def execute(
        self,
        context: RuntimeContext,
        sandbox: SandboxProvider,
    ) -> CodingResult: ...
