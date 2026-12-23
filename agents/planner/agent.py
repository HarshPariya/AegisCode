"""Architecture & Planning Agent: Minimal actionable implementation planning."""
from typing import List, Optional, Tuple
from integrations.llm.gateway import LLMUsage, ModelGateway, get_model_gateway
from packages.contracts.models import ResearchResult, SupervisorDecision, TaskPlan
from packages.shared.constants import TaskClassification
from packages.shared.logging import get_logger

logger = get_logger("aegiscode.agent.planner")

_SYSTEM_PROMPT = """You are the Architecture & Planning Agent for AegisCode.
Decompose the engineering task into a minimal, concrete, verifiable implementation plan.
Rules:
1. Only set requires_code_changes=true when real bugs/defects exist in the inspected repository OR the user explicitly requested an applicable code addition/modification matching files or tech present in the repo.
2. Set requires_code_changes=false and fill no_change_reason if:
   - The user asks to check/inspect/audit whether existing code files are okay and no defects are seen in ResearchResult (note: Tester will still verify syntax/tests and trigger repair automatically if any hidden failure is detected), OR
   - The requested fix references files or technologies that do not exist in the repository (e.g., fixing CSS in a pure backend Express/JSON API with zero CSS/HTML/frontend files) without asking to build a brand-new frontend from scratch. Never invent placeholder boilerplate files just to force a diff.
3. For small changes or documentation tasks, keep the plan concise (2-4 steps) without over-engineering.
4. Specify exact impacted files grounded in the ResearchResult, acceptance criteria, and required test commands.
5. When requires_code_changes=false, keep steps focused on verification (tester and reviewer agents) with no coder edit steps."""


class PlannerAgent:
    def __init__(self, gateway: Optional[ModelGateway] = None):
        self.gateway = gateway

    def _get_gateway(self, task_id: Optional[str] = None, gateway: Optional[ModelGateway] = None) -> ModelGateway:
        return self.gateway or gateway or get_model_gateway(task_id=task_id)

    async def create_plan(
        self,
        task_id: str,
        title: str,
        description: str,
        acceptance_criteria: List[str],
        constraints: List[str],
        research: Optional[ResearchResult],
        decision: SupervisorDecision,
        gateway: Optional[ModelGateway] = None,
        cancel_check=None,
    ) -> Tuple[TaskPlan, LLMUsage]:
        logger.info(f"Planner generating implementation plan for task {task_id}")
        gw = self._get_gateway(task_id, gateway=gateway)

        research_block = "No prior research output."
        if research:
            research_block = (
                f"Summary: {research.summary}\n"
                f"Root Cause: {research.suspected_root_cause}\n"
                f"Languages/Frameworks: {research.languages} / {research.frameworks}\n"
                f"Relevant Files: {research.relevant_files}\n"
                f"Related Tests: {research.related_tests}\n"
                f"Discovered Test Commands: {research.discovered_test_commands}\n"
                f"Risks: {research.risks}"
            )

        prompt = (
            f"Task Title: {title}\n"
            f"Task Description: {description}\n"
            f"Classification: {decision.classification.value}\n"
            f"Requested Acceptance Criteria: {acceptance_criteria or ['Derived from task description']}\n"
            f"Constraints: {constraints or ['None']}\n\n"
            f"Research Evidence:\n{research_block}\n\n"
            "Produce a focused TaskPlan."
        )
        plan, usage = await gw.generate_structured_with_usage(
            prompt=prompt,
            system_prompt=_SYSTEM_PROMPT,
            response_schema=TaskPlan,
            cancel_check=cancel_check,
        )
        plan.task_classification = decision.classification.value
        plan.selected_agents = [a.value for a in decision.selected_agents]
        plan.requires_plan_approval = decision.requires_plan_approval
        if not plan.acceptance_criteria and acceptance_criteria:
            plan.acceptance_criteria = list(acceptance_criteria)
        if decision.classification == TaskClassification.DOCS_ONLY:
            plan.estimated_complexity = "low"
        if not plan.requires_code_changes and not plan.no_change_reason:
            plan.no_change_reason = plan.summary
        return plan, usage
