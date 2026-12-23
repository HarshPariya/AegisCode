"""OpenHands Software Agent SDK (openhands-sdk) Runtime Adapter (ADR-001).

Routes all file and terminal actions through AegisCode's isolated SandboxProvider
and policy validator so customer repository code never touches the control plane host.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence

from openhands.sdk import (
    LLM,
    Action,
    Agent,
    Conversation,
    Observation,
    Tool,
    ToolDefinition,
)
from openhands.sdk.tool import ToolExecutor, register_tool
from pydantic import Field

from integrations.llm.gateway import resolve_provider_api_key
from packages.config.settings import get_settings
from packages.contracts.models import CodingResult, DiffSummary
from packages.shared.errors import ModelExecutionError
from packages.shared.logging import get_logger, redact_secrets
from runtimes.base import CoderRuntime, RuntimeContext
from sandbox.interface.base import SandboxProvider
from sandbox.policy import (
    frame_untrusted_context,
    scan_for_prompt_injection,
    validate_safe_relative_path,
    validate_sandbox_command,
)

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")

logger = get_logger("aegiscode.runtime.openhands")


class SandboxObservation(Observation):
    """Concrete Observation subclass required for OpenHands discriminated-union schema serialization."""


class ListFilesAction(Action):
    sub_path: str = Field(default="", description="Optional subdirectory relative path")


class ReadFileAction(Action):
    file_path: str = Field(description="Relative path of the file inside the repository")


class WriteFileAction(Action):
    file_path: str = Field(description="Relative path of the file to create or overwrite")
    content: str = Field(description="Complete UTF-8 content of the file")


class DeleteFileAction(Action):
    file_path: str = Field(description="Relative path of the file to delete")


class SearchCodeAction(Action):
    pattern: str = Field(description="Substring or symbol name to search for")
    sub_path: str = Field(default="", description="Optional relative directory scope")


class RunCommandAction(Action):
    command: str = Field(description="Allowlisted verification command (pytest, ruff, npm test, git diff, etc.)")


def format_litellm_model(provider: str, model_name: str) -> str:
    """Format provider + model into LiteLLM canonical string expected by OpenHands SDK."""
    p = (provider or "").strip().lower()
    m = (model_name or "").strip()
    if not m:
        return "groq/llama-3.3-70b-versatile" if p == "groq" else "gpt-4o"
    if p == "groq" and not m.startswith("groq/"):
        return f"groq/{m}"
    if p == "gemini" and not m.startswith("gemini/"):
        return f"gemini/{m}"
    if p == "anthropic" and not m.startswith("anthropic/"):
        return f"anthropic/{m}"
    if p == "openai" and m.startswith("openai/"):
        return m
    return m


class OpenHandsCoderRuntime(CoderRuntime):
    """Primary coding runtime powered by the official MIT-licensed `openhands-sdk`."""

    @property
    def name(self) -> str:
        return "openhands"

    def _build_prompt(self, context: RuntimeContext) -> str:
        lines = [
            f"Engineering Task: {context.title}",
            f"Requirements:\n{context.description}",
        ]
        if context.acceptance_criteria:
            lines.append(
                "Acceptance Criteria:\n"
                + "\n".join(f"- {c}" for c in context.acceptance_criteria)
            )
        if context.constraints:
            lines.append(
                "Constraints:\n" + "\n".join(f"- {c}" for c in context.constraints)
            )
        if context.plan_summary:
            lines.append(f"Approved Implementation Plan:\n{context.plan_summary}")
        if context.target_files:
            lines.append("Impacted / Target Files:\n" + ", ".join(context.target_files))
        if context.research:
            lines.append(
                f"Repository Research Summary:\n{context.research.summary}\n"
                f"Suspected Root Cause: {context.research.suspected_root_cause}\n"
                f"Relevant Files: {', '.join(context.research.relevant_files[:20])}"
            )
        if context.repair_context:
            lines.append(
                "CRITICAL REPAIR CONTEXT (Previous test/lint failure):\n"
                f"{context.repair_context}"
            )
        lines.append(
            "\nInstructions:\n"
            "1. Inspect relevant files using your sandbox file listing/reading/search tools.\n"
            "2. ONLY modify files if actual errors/bugs exist or requested code changes genuinely apply to the codebase. "
            "Do NOT invent unrelated placeholder files when no changes are needed.\n"
            "3. Verify edits with fast single commands only (never chain with &&, ||, ;, or pipes; never run package installs "
            "like npm install / pip install or blocking foreground servers like node server.js / npm start / uvicorn; use "
            "node --check, python -m unittest, pytest, or tsc instead).\n"
            "4. Preserve unrelated existing behavior and comments. Never fabricate outputs.\n"
            "5. Call FinishTool when complete with an accurate summary of modified files (or why no edits were needed) and observed results."
        )
        return "\n\n".join(lines)

    async def execute(
        self,
        context: RuntimeContext,
        sandbox: SandboxProvider,
    ) -> CodingResult:
        settings = get_settings()
        primary_key = settings.resolved_coder_api_key
        primary_provider = settings.MODEL_PROVIDER
        primary_model = settings.CODER_RUNTIME_MODEL or format_litellm_model(
            primary_provider, settings.MODEL_NAME
        )

        # Workspace AgentConfig override (REM-05) takes precedence when explicitly configured
        explicit_override = False
        if context.model_provider or context.model_name:
            ov_prov = (context.model_provider or settings.MODEL_PROVIDER).strip().lower()
            ov_name = (context.model_name or settings.MODEL_NAME).strip()
            ov_key = resolve_provider_api_key(ov_prov, settings)
            if ov_key:
                primary_provider = ov_prov
                primary_model = format_litellm_model(ov_prov, ov_name)
                primary_key = ov_key
                explicit_override = True

        # If CODER_RUNTIME_MODEL explicitly names another provider (e.g. gemini/...),
        # match its configured API key when CODER_RUNTIME_API_KEY wasn't separately set.
        if (
            not explicit_override
            and settings.CODER_RUNTIME_MODEL
            and "/" in settings.CODER_RUNTIME_MODEL
            and not settings.CODER_RUNTIME_API_KEY
        ):
            override_prov = settings.CODER_RUNTIME_MODEL.split("/", 1)[0].strip().lower()
            if override_prov == (settings.MODEL_FALLBACK_PROVIDER or "").strip().lower() and settings.MODEL_FALLBACK_API_KEY:
                primary_provider = override_prov
                primary_key = settings.MODEL_FALLBACK_API_KEY

        candidates: List[tuple[str, str, str]] = []
        if primary_key and primary_key not in ("mock-api-key", "your-api-key-here"):
            candidates.append((primary_provider, primary_model, primary_key))

        if settings.MODEL_FALLBACK_PROVIDER and settings.MODEL_FALLBACK_API_KEY:
            fb_model = format_litellm_model(
                settings.MODEL_FALLBACK_PROVIDER,
                settings.MODEL_FALLBACK_NAME or settings.MODEL_NAME,
            )
            fb_entry = (settings.MODEL_FALLBACK_PROVIDER, fb_model, settings.MODEL_FALLBACK_API_KEY)
            if fb_entry not in candidates:
                # Groq's free tier 8k TPM limit on openai/gpt-oss-20b reliably overflows on OpenHands'
                # full tool-schema prompt (~7.2k tokens); prioritize configured higher-TPM fallback first
                # unless workspace explicitly pinned a different model.
                if (
                    not explicit_override
                    and not settings.CODER_RUNTIME_MODEL
                    and primary_provider == "groq"
                    and "gpt-oss-20b" in primary_model
                ):
                    candidates.insert(0, fb_entry)
                else:
                    candidates.append(fb_entry)

        if not candidates:
            raise ModelExecutionError(
                "OpenHands coding runtime has no configured LLM API credentials "
                "(CODER_RUNTIME_API_KEY / MODEL_API_KEY)."
            )

        last_error: Optional[Exception] = None
        for provider, model_str, api_key in candidates:
            if context.cancel_check and await context.cancel_check():
                raise asyncio.CancelledError("Task cancelled before coding runtime execution.")
            try:
                return await self._run_openhands_session(
                    context=context,
                    sandbox=sandbox,
                    provider=provider,
                    model_str=model_str,
                    api_key=api_key,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = exc
                logger.warning(
                    f"OpenHands runtime failed with {model_str}: {redact_secrets(str(exc))}"
                )

        raise ModelExecutionError(
            f"OpenHands coding runtime failed across all configured providers: "
            f"{redact_secrets(str(last_error or 'unknown error'))}"
        )

    async def _run_openhands_session(
        self,
        context: RuntimeContext,
        sandbox: SandboxProvider,
        provider: str,
        model_str: str,
        api_key: str,
    ) -> CodingResult:
        loop = asyncio.get_running_loop()
        commands_executed: List[str] = []
        warnings: List[str] = []

        def _run_coro_sync(coro, timeout: float = 90.0):
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
            return fut.result(timeout=timeout)

        def _record_tool(name: str, args: dict, res: dict, err: Optional[str], dur: float) -> None:
            if context.on_tool_call:
                try:
                    _run_coro_sync(context.on_tool_call(name, args, res, err, dur), timeout=15.0)
                except Exception as cb_err:
                    logger.debug(f"Tool telemetry callback skipped: {cb_err}")

        class ListFilesExecutor(ToolExecutor[ListFilesAction, SandboxObservation]):
            def __call__(self, action: ListFilesAction, conversation=None) -> SandboxObservation:
                t0 = time.perf_counter()
                try:
                    if action.sub_path:
                        validate_safe_relative_path(action.sub_path)
                    files = _run_coro_sync(sandbox.list_files(context.workspace_id, action.sub_path))
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.list_files", {"sub_path": action.sub_path}, {"count": len(files)}, None, dur)
                    return SandboxObservation.from_text("\n".join(files[:250]) or "(workspace is empty)")
                except Exception as exc:
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.list_files", {"sub_path": action.sub_path}, {}, str(exc), dur)
                    return SandboxObservation.from_text(f"Error listing files: {exc}", is_error=True)

        class ReadFileExecutor(ToolExecutor[ReadFileAction, SandboxObservation]):
            def __call__(self, action: ReadFileAction, conversation=None) -> SandboxObservation:
                t0 = time.perf_counter()
                try:
                    rel = validate_safe_relative_path(action.file_path)
                    content = _run_coro_sync(sandbox.read_file(context.workspace_id, rel))
                    injections = scan_for_prompt_injection(content)
                    if injections:
                        warnings.append(f"Potential prompt injection text detected in {rel}: {injections[0]}")
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.read_file", {"file_path": rel}, {"bytes": len(content)}, None, dur)
                    framed = frame_untrusted_context(rel, content[:18000])
                    return SandboxObservation.from_text(framed)
                except Exception as exc:
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.read_file", {"file_path": action.file_path}, {}, str(exc), dur)
                    return SandboxObservation.from_text(f"Error reading file: {exc}", is_error=True)

        class WriteFileExecutor(ToolExecutor[WriteFileAction, SandboxObservation]):
            def __call__(self, action: WriteFileAction, conversation=None) -> SandboxObservation:
                t0 = time.perf_counter()
                try:
                    rel = validate_safe_relative_path(action.file_path)
                    _run_coro_sync(sandbox.write_file(context.workspace_id, rel, action.content))
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.write_file", {"file_path": rel, "bytes": len(action.content)}, {"status": "written"}, None, dur)
                    return SandboxObservation.from_text(f"Successfully wrote {rel} ({len(action.content)} chars).")
                except Exception as exc:
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.write_file", {"file_path": action.file_path}, {}, str(exc), dur)
                    return SandboxObservation.from_text(f"Error writing file: {exc}", is_error=True)

        class DeleteFileExecutor(ToolExecutor[DeleteFileAction, SandboxObservation]):
            def __call__(self, action: DeleteFileAction, conversation=None) -> SandboxObservation:
                t0 = time.perf_counter()
                try:
                    rel = validate_safe_relative_path(action.file_path)
                    _run_coro_sync(sandbox.delete_file(context.workspace_id, rel))
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.delete_file", {"file_path": rel}, {"status": "deleted"}, None, dur)
                    return SandboxObservation.from_text(f"Successfully deleted {rel}.")
                except Exception as exc:
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.delete_file", {"file_path": action.file_path}, {}, str(exc), dur)
                    return SandboxObservation.from_text(f"Error deleting file: {exc}", is_error=True)

        class SearchCodeExecutor(ToolExecutor[SearchCodeAction, SandboxObservation]):
            def __call__(self, action: SearchCodeAction, conversation=None) -> SandboxObservation:
                t0 = time.perf_counter()
                try:
                    if action.sub_path:
                        validate_safe_relative_path(action.sub_path)
                    files = _run_coro_sync(sandbox.list_files(context.workspace_id, action.sub_path))
                    needle = action.pattern.lower()
                    hits: List[str] = []
                    for fpath in files[:40]:
                        try:
                            txt = _run_coro_sync(sandbox.read_file(context.workspace_id, fpath))
                            for ln_no, ln in enumerate(txt.splitlines(), 1):
                                if needle in ln.lower():
                                    hits.append(f"{fpath}:{ln_no}: {ln.strip()[:140]}")
                                    if len(hits) >= 40:
                                        break
                        except Exception:
                            continue
                        if len(hits) >= 40:
                            break
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.search", {"pattern": action.pattern}, {"matches": len(hits)}, None, dur)
                    return SandboxObservation.from_text("\n".join(hits) if hits else f"No matches for '{action.pattern}'.")
                except Exception as exc:
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("workspace.search", {"pattern": action.pattern}, {}, str(exc), dur)
                    return SandboxObservation.from_text(f"Search error: {exc}", is_error=True)

        class RunCommandExecutor(ToolExecutor[RunCommandAction, SandboxObservation]):
            def __call__(self, action: RunCommandAction, conversation=None) -> SandboxObservation:
                t0 = time.perf_counter()
                try:
                    validate_sandbox_command(action.command)
                    cmd_low = action.command.strip().lower()
                    allow_net = bool(getattr(sandbox, "allow_internet", False))
                    if not allow_net and (
                        cmd_low.startswith(("npm install", "npm i ", "npm ci", "yarn install", "yarn add", "pnpm install", "pnpm add", "pip install", "python -m pip install"))
                    ):
                        msg = (
                            "Package installation is disabled inside the offline sandbox (SANDBOX_ALLOW_NETWORK=false). "
                            "Do not install external packages; inspect existing files or run node --check / unittest / pytest."
                        )
                        _record_tool("terminal.execute_command", {"command": action.command}, {}, msg, 0.0)
                        return SandboxObservation.from_text(msg, is_error=True)

                    if cmd_low.startswith(("npm start", "npm run dev", "yarn start", "yarn dev", "uvicorn ", "python -m uvicorn")) or (
                        cmd_low.startswith("node ") and "--check" not in cmd_low and "test" not in cmd_low and ("server" in cmd_low or "app.js" in cmd_low or "index.js" in cmd_low)
                    ):
                        msg = (
                            "Long-running interactive server commands cannot run inside the step terminal. "
                            "Use syntax/test checks such as `node --check <file>` or `python -m unittest` instead."
                        )
                        _record_tool("terminal.execute_command", {"command": action.command}, {}, msg, 0.0)
                        return SandboxObservation.from_text(msg, is_error=True)

                    commands_executed.append(action.command)
                    res = _run_coro_sync(sandbox.execute_command(context.workspace_id, action.command, timeout=45), timeout=60.0)
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("terminal.execute_command", {"command": action.command}, {"exit_code": res.exit_code}, None, dur)
                    out = f"exit_code={res.exit_code}\nSTDOUT:\n{res.stdout[:8000]}\nSTDERR:\n{res.stderr[:4000]}"
                    return SandboxObservation.from_text(out)
                except Exception as exc:
                    dur = round(time.perf_counter() - t0, 3)
                    _record_tool("terminal.execute_command", {"command": action.command}, {}, str(exc), dur)
                    return SandboxObservation.from_text(f"Command blocked/failed: {exc}", is_error=True)

        class SandboxListTool(ToolDefinition[ListFilesAction, SandboxObservation]):
            @classmethod
            def create(cls, conv_state=None, **params) -> Sequence["SandboxListTool"]:
                return [
                    cls(
                        description="List repository files inside the isolated sandbox workspace.",
                        action_type=ListFilesAction,
                        observation_type=SandboxObservation,
                        executor=ListFilesExecutor(),
                    )
                ]

        class SandboxReadTool(ToolDefinition[ReadFileAction, SandboxObservation]):
            @classmethod
            def create(cls, conv_state=None, **params) -> Sequence["SandboxReadTool"]:
                return [
                    cls(
                        description="Read a repository file inside the isolated sandbox workspace.",
                        action_type=ReadFileAction,
                        observation_type=SandboxObservation,
                        executor=ReadFileExecutor(),
                    )
                ]

        class SandboxWriteTool(ToolDefinition[WriteFileAction, SandboxObservation]):
            @classmethod
            def create(cls, conv_state=None, **params) -> Sequence["SandboxWriteTool"]:
                return [
                    cls(
                        description="Write complete updated file contents inside the isolated sandbox workspace.",
                        action_type=WriteFileAction,
                        observation_type=SandboxObservation,
                        executor=WriteFileExecutor(),
                    )
                ]

        class SandboxDeleteTool(ToolDefinition[DeleteFileAction, SandboxObservation]):
            @classmethod
            def create(cls, conv_state=None, **params) -> Sequence["SandboxDeleteTool"]:
                return [
                    cls(
                        description="Delete a file inside the isolated sandbox workspace.",
                        action_type=DeleteFileAction,
                        observation_type=SandboxObservation,
                        executor=DeleteFileExecutor(),
                    )
                ]

        class SandboxSearchTool(ToolDefinition[SearchCodeAction, SandboxObservation]):
            @classmethod
            def create(cls, conv_state=None, **params) -> Sequence["SandboxSearchTool"]:
                return [
                    cls(
                        description="Search for text or symbol occurrences inside the isolated sandbox workspace.",
                        action_type=SearchCodeAction,
                        observation_type=SandboxObservation,
                        executor=SearchCodeExecutor(),
                    )
                ]

        class SandboxCommandTool(ToolDefinition[RunCommandAction, SandboxObservation]):
            @classmethod
            def create(cls, conv_state=None, **params) -> Sequence["SandboxCommandTool"]:
                return [
                    cls(
                        description="Run allowlisted test/lint/git-diff verification commands in the isolated sandbox.",
                        action_type=RunCommandAction,
                        observation_type=SandboxObservation,
                        executor=RunCommandExecutor(),
                    )
                ]

        tool_suffix = uuid.uuid4().hex[:8]
        t_list = f"aegis_list_{tool_suffix}"
        t_read = f"aegis_read_{tool_suffix}"
        t_write = f"aegis_write_{tool_suffix}"
        t_del = f"aegis_delete_{tool_suffix}"
        t_search = f"aegis_search_{tool_suffix}"
        t_cmd = f"aegis_cmd_{tool_suffix}"

        register_tool(t_list, SandboxListTool)
        register_tool(t_read, SandboxReadTool)
        register_tool(t_write, SandboxWriteTool)
        register_tool(t_del, SandboxDeleteTool)
        register_tool(t_search, SandboxSearchTool)
        register_tool(t_cmd, SandboxCommandTool)

        settings = get_settings()
        cap_overrides = (
            {"supports_prompt_cache_key": False, "supports_prompt_cache_retention": False}
            if provider != "openai"
            else None
        )
        llm_kwargs: Dict[str, Any] = {
            "model": model_str,
            "api_key": api_key,
            "temperature": settings.MODEL_TEMPERATURE if context.temperature is None else float(context.temperature),
            "max_output_tokens": settings.MODEL_MAX_TOKENS if context.max_tokens is None else int(context.max_tokens),
            "timeout": float(min(context.timeout_seconds or settings.MODEL_TIMEOUT_SECONDS, 300)),
            "num_retries": settings.CODER_RUNTIME_MAX_RETRIES,
            "retry_min_wait": 2,
            "retry_max_wait": 20,
            "retry_multiplier": 2.0,
            "caching_prompt": False,
            "prompt_cache_retention": None,
            "capability_overrides": cap_overrides,
            "drop_params": True,
            "usage_id": f"aegis-{context.task_id}-{tool_suffix}",
        }
        if provider == "anthropic":
            llm_kwargs["reasoning_effort"] = "low"
            llm_kwargs["extended_thinking_budget"] = 1024
        llm = LLM(**llm_kwargs)

        agent = Agent(
            llm=llm,
            tools=[
                Tool(name=t_list),
                Tool(name=t_read),
                Tool(name=t_write),
                Tool(name=t_del),
                Tool(name=t_search),
                Tool(name=t_cmd),
            ],
            include_default_tools=["FinishTool"],
            system_prompt_kwargs={"cli_mode": False},
        )

        with tempfile.TemporaryDirectory(prefix="oh_ctrl_") as ctrl_dir:
            conversation: Any = Conversation(
                agent=agent,
                workspace=ctrl_dir,
                visualizer=None,
                max_iteration_per_run=context.max_steps,
                stuck_detection=True,
                delete_on_close=True,
            )
            try:
                conversation.send_message(self._build_prompt(context))
                await asyncio.wait_for(
                    conversation.arun(),
                    timeout=float(context.timeout_seconds),
                )
                exec_status = getattr(conversation.state, "execution_status", None)
                exec_status_val = getattr(exec_status, "value", str(exec_status or "")).lower()
                if exec_status_val and exec_status_val not in ("finished", "idle"):
                    raise ModelExecutionError(
                        f"OpenHands coding session stopped before completion (status={exec_status_val})."
                    )
                stats = conversation.conversation_stats
                combined = stats.get_combined_metrics() if stats else None
                accum = getattr(combined, "accumulated_token_usage", None) if combined else None
                in_tokens = int(getattr(accum, "prompt_tokens", 0) or 0)
                out_tokens = int(getattr(accum, "completion_tokens", 0) or 0)

                summary_text = "OpenHands coding session completed."
                for ev in reversed(list(conversation.state.events)):
                    msg_content = getattr(ev, "llm_message", None)
                    if msg_content and getattr(ev, "source", "") == "agent":
                        parts = getattr(msg_content, "content", [])
                        texts = [getattr(p, "text", "") for p in parts if getattr(p, "text", "")]
                        if texts:
                            summary_text = "\n".join(texts)[:1200]
                            break
                    action_obj = getattr(ev, "action", None)
                    if action_obj and getattr(action_obj, "message", None):
                        summary_text = str(action_obj.message)[:1200]
                        break
            finally:
                try:
                    conversation.close()
                except Exception:
                    pass

        diff: DiffSummary = await sandbox.collect_diff(context.workspace_id)
        modified_files = [f.file_path for f in diff.files]

        return CodingResult(
            summary=redact_secrets(summary_text),
            modified_files=modified_files,
            diff_summary=diff,
            commands_executed=commands_executed,
            warnings=warnings,
            no_changes_needed=(diff.files_changed == 0),
            runtime_used=f"openhands:{model_str}",
            provider_used=provider,
            model_used=model_str,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
        )
