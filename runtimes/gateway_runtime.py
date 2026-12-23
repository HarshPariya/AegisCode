"""Fallback ModelGateway + MCPGateway coding runtime adapter."""
import asyncio
import json
import time
from typing import Any, Dict, List

from packages.config.settings import get_settings
from packages.contracts.models import CodingResult, DiffSummary
from packages.shared.logging import get_logger, redact_secrets
from integrations.llm.gateway import get_model_gateway
from integrations.mcp.server import MCPGateway
from runtimes.base import CoderRuntime, RuntimeContext
from sandbox.interface.base import SandboxProvider

logger = get_logger("aegiscode.runtime.gateway")

_SYSTEM_PROMPT = """You are the Senior Coding Agent for AegisCode.
You modify files ONLY inside the isolated sandbox workspace via the provided MCP tools:
- workspace_list_files
- workspace_read_file
- workspace_write_file
- workspace_delete_file
- workspace_search
- terminal_execute_command

Rules:
1. Always inspect existing files before modifying them.
2. ONLY edit files if real errors exist or requested changes genuinely belong in the codebase. If no changes are warranted, do NOT invent placeholder files.
3. Stay strictly scoped to requested files; NEVER modify, reformat, or rewrite unrelated source files or tests.
4. Never claim a file was edited unless workspace_write_file succeeded.
5. For terminal_execute_command, pass a single allowlisted command only (never chain with &&, ||, ;, or pipes).
6. When done, respond with JSON: {"summary": "...", "modified_files": [...], "warnings": [...]}."""


class ModelGatewayCoderRuntime(CoderRuntime):
    """Lightweight tool-calling coder runtime backed directly by ModelGateway and MCPGateway."""

    @property
    def name(self) -> str:
        return "model_gateway"

    async def execute(
        self,
        context: RuntimeContext,
        sandbox: SandboxProvider,
    ) -> CodingResult:
        settings = get_settings()
        gateway = get_model_gateway(
            task_id=context.task_id,
            provider=context.model_provider,
            model_name=context.model_name,
            temperature=context.temperature,
            max_tokens=context.max_tokens,
            timeout_seconds=context.timeout_seconds,
        )
        mcp = MCPGateway(sandbox=sandbox)

        default_tools = [
            "workspace.list_files",
            "workspace.read_file",
            "workspace.write_file",
            "workspace.delete_file",
            "workspace.search",
            "terminal.execute_command",
        ]
        if context.allowed_tools:
            allowed_tool_names = [t for t in default_tools if t in set(context.allowed_tools)] or default_tools
        else:
            allowed_tool_names = default_tools
        tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name.replace(".", "_"),
                    "description": t.description,
                    "parameters": t.input_schema,
                },
            }
            for t in mcp.list_tools(allowed_tool_names)
        ]

        user_prompt = (
            f"Task: {context.title}\n"
            f"Description:\n{context.description}\n"
            f"Acceptance Criteria: {context.acceptance_criteria or ['Fulfill the task safely']}\n"
            f"Constraints: {context.constraints or ['None']}\n"
            f"Plan Summary: {context.plan_summary or 'N/A'}\n"
            f"Target Files: {context.target_files or (context.research.relevant_files if context.research else [])}\n"
        )
        if context.repair_context:
            user_prompt += f"\nRepair Failure Context:\n{context.repair_context}\n"

        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        total_in = 0
        total_out = 0
        actual_provider = gateway.primary.provider
        actual_model = gateway.primary.model_name
        commands_executed: List[str] = []
        warnings: List[str] = []
        summary = "Coding session completed."

        for _step in range(context.max_steps):
            if context.cancel_check and await context.cancel_check():
                raise asyncio.CancelledError("Task cancelled during ModelGateway coding loop.")

            res = await gateway.chat_completion(
                messages=messages,
                tools=tools,
                temperature=context.temperature if context.temperature is not None else settings.MODEL_TEMPERATURE,
                cancel_check=context.cancel_check,
            )
            total_in += res.usage.input_tokens
            total_out += res.usage.output_tokens
            if res.usage.provider:
                actual_provider = res.usage.provider
            if res.usage.model:
                actual_model = res.usage.model
            messages.append(res.raw_message)

            if not res.tool_calls:
                if res.content:
                    summary = res.content[:1000]
                break

            for tc in res.tool_calls:
                fn_name = tc["function"]["name"]
                raw_args = tc["function"].get("arguments") or "{}"
                t0 = time.perf_counter()
                err_str = None
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    args["workspace_id"] = context.workspace_id
                    if fn_name == "terminal_execute_command" and args.get("command"):
                        commands_executed.append(str(args["command"]))
                    tool_res = await mcp.call_tool(
                        name=fn_name,
                        arguments=args,
                        scoped_workspace_id=context.workspace_id,
                        allowed_tools=allowed_tool_names,
                    )
                    if tool_res.get("prompt_injection_warnings"):
                        warnings.extend(tool_res["prompt_injection_warnings"])
                    content_out = json.dumps(tool_res)[:16000]
                except Exception as exc:
                    err_str = str(exc)
                    tool_res = {"error": err_str}
                    content_out = json.dumps(tool_res)

                dur = round(time.perf_counter() - t0, 3)
                if context.on_tool_call:
                    try:
                        await context.on_tool_call(fn_name, args if isinstance(raw_args, dict) else {"raw": raw_args[:200]}, tool_res, err_str, dur)
                    except Exception:
                        pass

                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.get("id", "call_0"),
                    "name": fn_name,
                    "content": content_out,
                })

        diff: DiffSummary = await sandbox.collect_diff(context.workspace_id)
        return CodingResult(
            summary=redact_secrets(summary),
            modified_files=[f.file_path for f in diff.files],
            diff_summary=diff,
            commands_executed=commands_executed,
            warnings=warnings,
            no_changes_needed=(diff.files_changed == 0),
            runtime_used=f"model_gateway:{actual_provider}/{actual_model}",
            provider_used=actual_provider,
            model_used=actual_model,
            input_tokens=total_in,
            output_tokens=total_out,
        )
