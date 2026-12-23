"""Coding Agent: Delegates implementation exclusively to the configured isolated CoderRuntime."""
from typing import Any, Awaitable, Callable, List, Optional
import asyncio
from packages.contracts.models import CodingResult, ResearchResult, TaskPlan
from packages.shared.errors import ModelExecutionError
from packages.shared.logging import get_logger
from runtimes import CoderRuntime, ModelGatewayCoderRuntime, RuntimeContext, get_coder_runtime
from sandbox.interface.base import SandboxProvider

logger = get_logger("aegiscode.agent.coder")


class CodingAgent:
    """Single controlled mutation owner executing changes inside an isolated sandbox."""

    def __init__(self, runtime: Optional[CoderRuntime] = None):
        self.runtime = runtime

    def _get_runtime(self) -> CoderRuntime:
        return self.runtime or get_coder_runtime()

    async def execute_code_changes(
        self,
        task_id: str,
        organization_id: str,
        run_id: str,
        task_title: str,
        task_description: str,
        workspace_id: str,
        sandbox: SandboxProvider,
        research: Optional[ResearchResult] = None,
        plan: Optional[TaskPlan] = None,
        acceptance_criteria: Optional[List[str]] = None,
        constraints: Optional[List[str]] = None,
        repair_context: Optional[str] = None,
        timeout_seconds: int = 300,
        model_provider: Optional[str] = None,
        model_name: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        allowed_tools: Optional[List[str]] = None,
        on_tool_call: Optional[Callable[[str, dict, dict, Optional[str], float], Awaitable[Any]]] = None,
        cancel_check: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> CodingResult:
        runtime = self._get_runtime()
        logger.info(
            f"CodingAgent invoking runtime '{runtime.name}' for task {task_id} in workspace {workspace_id}"
        )

        ctx = RuntimeContext(
            task_id=task_id,
            organization_id=organization_id,
            run_id=run_id,
            workspace_id=workspace_id,
            title=task_title,
            description=task_description,
            acceptance_criteria=acceptance_criteria or (plan.acceptance_criteria if plan else []),
            constraints=constraints or [],
            research=research,
            repair_context=repair_context,
            plan_summary=plan.summary if plan else None,
            target_files=(plan.impacted_files if plan and plan.impacted_files else (research.relevant_files if research else [])),
            timeout_seconds=timeout_seconds,
            max_steps=16,
            model_provider=model_provider,
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            allowed_tools=allowed_tools,
            on_tool_call=on_tool_call,
            cancel_check=cancel_check,
        )
        try:
            return await runtime.execute(ctx, sandbox)
        except ModelExecutionError as exc:
            err_lower = str(exc).lower()
            is_quota_err = any(
                marker in err_lower
                for marker in ("429", "ratelimit", "rate limit", "resource_exhausted", "tokens per minute", "quota")
            )
            if runtime.name == "openhands" and self.runtime is None:
                reason_tag = "provider rate/TPM limits" if is_quota_err else "a tool-calling/runtime error"
                logger.warning(
                    f"OpenHands runtime failed ({reason_tag}); "
                    "failing over to lightweight ModelGatewayCoderRuntime."
                )
                if is_quota_err:
                    await asyncio.sleep(3.0)
                fallback_runtime = ModelGatewayCoderRuntime()
                result = await fallback_runtime.execute(ctx, sandbox)
                result.warnings.append(
                    f"Executed via lightweight ModelGatewayCoderRuntime after OpenHands hit {reason_tag}."
                )
                return result
            raise
