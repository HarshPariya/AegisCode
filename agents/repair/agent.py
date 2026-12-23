"""Repair Agent: Root-cause diagnosis and bounded surgical repair of failing tests/checks."""
from typing import Optional
from pydantic import BaseModel
from agents.coder.agent import CodingAgent
from agents.tester.agent import TestingAgent
from integrations.llm.gateway import LLMUsage, ModelGateway, get_model_gateway
from packages.contracts.models import RepairResult, ResearchResult, TaskPlan, TestingResult
from packages.shared.logging import get_logger
from sandbox.interface.base import SandboxProvider

logger = get_logger("aegiscode.agent.repair")


class _FailureDiagnosis(BaseModel):
    root_cause: str
    fix_strategy: str
    target_files: list[str] = []
    resolvable: bool = True


_SYSTEM_PROMPT = """You are the Repair Agent for AegisCode.
Analyze actual test/lint/typecheck failures and diagnose the exact root cause.
Propose a minimal, surgical repair strategy targeting only relevant files.
Set resolvable=false if the failure is caused by missing external infrastructure or unresolvable environment issues."""


class RepairAgent:
    def __init__(
        self,
        gateway: Optional[ModelGateway] = None,
        coder: Optional[CodingAgent] = None,
        tester: Optional[TestingAgent] = None,
    ):
        self.gateway = gateway
        self.coder = coder or CodingAgent()
        self.tester = tester or TestingAgent()

    def _get_gateway(self, task_id: Optional[str] = None, gateway: Optional[ModelGateway] = None) -> ModelGateway:
        return self.gateway or gateway or get_model_gateway(task_id=task_id)

    async def diagnose_and_repair(
        self,
        task_id: str,
        organization_id: str,
        run_id: str,
        attempt_number: int,
        max_attempts: int,
        task_title: str,
        task_description: str,
        failing_test: TestingResult,
        sandbox: SandboxProvider,
        workspace_id: str,
        research: Optional[ResearchResult] = None,
        plan: Optional[TaskPlan] = None,
        gateway: Optional[ModelGateway] = None,
        coder_overrides: Optional[dict] = None,
        on_tool_call=None,
        cancel_check=None,
    ) -> tuple[RepairResult, LLMUsage]:
        logger.info(f"RepairAgent diagnosing failure attempt {attempt_number}/{max_attempts} for task {task_id}")
        gw = self._get_gateway(task_id, gateway=gateway)

        diag_prompt = (
            f"Task: {task_title}\n"
            f"Attempt: {attempt_number}/{max_attempts}\n"
            f"Commands Run: {failing_test.commands_run}\n"
            f"Test Output:\n{failing_test.raw_output[-6000:]}\n"
            "Diagnose the root cause and provide minimal surgical fix instructions."
        )
        diag, usage = await gw.generate_structured_with_usage(
            prompt=diag_prompt,
            system_prompt=_SYSTEM_PROMPT,
            response_schema=_FailureDiagnosis,
            cancel_check=cancel_check,
        )

        if not diag.resolvable:
            return (
                RepairResult(
                    fixed=False,
                    attempt_number=attempt_number,
                    root_cause=diag.root_cause,
                    escalated=True,
                    escalation_reason=f"Failure deemed unresolvable automatically: {diag.root_cause}",
                    testing_result=failing_test,
                ),
                usage,
            )

        repair_guidance = (
            f"Root Cause: {diag.root_cause}\n"
            f"Fix Strategy: {diag.fix_strategy}\n"
            f"Target Files: {diag.target_files}\n"
            f"Failure Output:\n{failing_test.raw_output[-3500:]}"
        )

        ov = coder_overrides or {}
        coding_res = await self.coder.execute_code_changes(
            task_id=task_id,
            organization_id=organization_id,
            run_id=f"{run_id}-r{attempt_number}",
            task_title=task_title,
            task_description=task_description,
            workspace_id=workspace_id,
            sandbox=sandbox,
            research=research,
            plan=plan,
            repair_context=repair_guidance,
            timeout_seconds=ov.get("timeout_seconds", 300),
            model_provider=ov.get("model_provider"),
            model_name=ov.get("model_name"),
            temperature=ov.get("temperature"),
            max_tokens=ov.get("max_tokens"),
            allowed_tools=ov.get("allowed_tools"),
            on_tool_call=on_tool_call,
            cancel_check=cancel_check,
        )

        retest = await self.tester.run_tests(sandbox, workspace_id, research=research)
        return (
            RepairResult(
                fixed=retest.passed,
                attempt_number=attempt_number,
                root_cause=diag.root_cause,
                modified_files=coding_res.modified_files,
                diff_summary=coding_res.diff_summary,
                testing_result=retest,
                escalated=(not retest.passed and attempt_number >= max_attempts),
                escalation_reason=(
                    f"Repair exhausted {max_attempts} bounded attempts."
                    if (not retest.passed and attempt_number >= max_attempts)
                    else None
                ),
            ),
            usage,
        )
