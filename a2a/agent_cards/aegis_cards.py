"""A2A Agent Cards module describing all 8 specialized AegisCode agents."""
from pydantic import BaseModel


class AgentCard(BaseModel):
    name: str
    description: str
    role: str
    capabilities: list[str] = []
    version: str = "1.0.0"


def get_all_agent_cards() -> list[AgentCard]:
    return [
        AgentCard(
            name="Supervisor Agent",
            description="Evaluates feasibility, classifies complexity/risk, routes the smallest agent team, and verifies completion criteria.",
            role="supervisor",
            capabilities=["classify", "route", "budget_allocation", "verify_completion"],
        ),
        AgentCard(
            name="Repository Researcher Agent",
            description="Inspects repository structure, manifests, dependencies, test commands, and relevant code paths.",
            role="researcher",
            capabilities=["list_files", "read_files", "trace_paths", "detect_test_commands"],
        ),
        AgentCard(
            name="Architecture & Planning Agent",
            description="Produces minimal, actionable implementation plans with impacted files, risks, and acceptance criteria.",
            role="planner",
            capabilities=["decompose", "impact_analysis", "acceptance_criteria", "risk_assessment"],
        ),
        AgentCard(
            name="Coder Agent (OpenHands Runtime)",
            description="Implements approved changes inside an isolated sandbox using the OpenHands SDK runtime.",
            role="coder",
            capabilities=["edit_code", "sandbox_tools", "diff_generation"],
        ),
        AgentCard(
            name="Tester Agent",
            description="Runs test suites, linters, and typechecks inside the isolated sandbox with structured pass/fail/skip parsing.",
            role="tester",
            capabilities=["pytest", "npm_test", "lint", "typecheck", "parse_results"],
        ),
        AgentCard(
            name="Repair Agent",
            description="Diagnoses actual test and build failures and performs bounded surgical fixes.",
            role="repair",
            capabilities=["root_cause_analysis", "bounded_repair", "retest_verification"],
        ),
        AgentCard(
            name="Security Agent",
            description="Audits diffs and dependencies for secrets, injection flaws, SSRF, unsafe deserialization, and prompt injection.",
            role="security",
            capabilities=["secret_scan", "sast_rules", "prompt_injection_defense", "ssrf_check"],
        ),
        AgentCard(
            name="Code Reviewer Agent",
            description="Independently evaluates the final diff against acceptance criteria, scope, and verification evidence.",
            role="reviewer",
            capabilities=["diff_review", "scope_check", "criteria_verification", "sign_off"],
        ),
    ]
