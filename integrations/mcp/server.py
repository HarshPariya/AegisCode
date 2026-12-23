"""Model Context Protocol (MCP) scoped tool gateway with schema & policy validation."""
import time
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, ValidationError as PydanticValidationError
from packages.config.settings import get_settings
from packages.shared.constants import RiskLevel
from packages.shared.errors import SecurityBlockError, ValidationError
from packages.shared.logging import get_logger, redact_dict
from sandbox import get_sandbox_provider
from sandbox.interface.base import SandboxProvider
from sandbox.policy import (
    scan_for_prompt_injection,
    validate_safe_relative_path,
    validate_sandbox_command,
)

logger = get_logger("aegiscode.mcp")


class MCPToolDefinition(BaseModel):
    name: str
    description: str
    input_schema: Dict[str, Any]
    risk_level: RiskLevel = RiskLevel.LOW
    read_only: bool = True


class _WorkspaceReadArgs(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    file_path: str = Field(min_length=1, max_length=512)


class _WorkspaceWriteArgs(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    file_path: str = Field(min_length=1, max_length=512)
    content: str = Field(max_length=500_000)


class _WorkspaceDeleteArgs(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    file_path: str = Field(min_length=1, max_length=512)


class _WorkspaceListArgs(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    sub_path: str = Field(default="", max_length=512)


class _WorkspaceSearchArgs(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    pattern: str = Field(min_length=1, max_length=200)
    sub_path: str = Field(default="", max_length=512)


class _TerminalArgs(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=128)
    command: str = Field(min_length=1, max_length=512)


class MCPGateway:
    """Scoped MCP tool gateway enforcing allowlists, schema validation, and sandbox boundaries."""

    def __init__(self, sandbox: Optional[SandboxProvider] = None):
        self.sandbox = sandbox
        self.settings = get_settings()
        self.tools: Dict[str, MCPToolDefinition] = {
            "workspace.read_file": MCPToolDefinition(
                name="workspace.read_file",
                description="Read a file from the isolated task sandbox workspace.",
                input_schema=_WorkspaceReadArgs.model_json_schema(),
                risk_level=RiskLevel.LOW,
                read_only=True,
            ),
            "workspace.write_file": MCPToolDefinition(
                name="workspace.write_file",
                description="Write or update a file inside the isolated task sandbox workspace.",
                input_schema=_WorkspaceWriteArgs.model_json_schema(),
                risk_level=RiskLevel.MEDIUM,
                read_only=False,
            ),
            "workspace.delete_file": MCPToolDefinition(
                name="workspace.delete_file",
                description="Delete a file inside the isolated task sandbox workspace.",
                input_schema=_WorkspaceDeleteArgs.model_json_schema(),
                risk_level=RiskLevel.MEDIUM,
                read_only=False,
            ),
            "workspace.list_files": MCPToolDefinition(
                name="workspace.list_files",
                description="List files inside the isolated task sandbox workspace.",
                input_schema=_WorkspaceListArgs.model_json_schema(),
                risk_level=RiskLevel.LOW,
                read_only=True,
            ),
            "workspace.search": MCPToolDefinition(
                name="workspace.search",
                description="Search repository files inside the isolated sandbox workspace.",
                input_schema=_WorkspaceSearchArgs.model_json_schema(),
                risk_level=RiskLevel.LOW,
                read_only=True,
            ),
            "terminal.run_tests": MCPToolDefinition(
                name="terminal.run_tests",
                description="Run allowlisted test or lint commands inside the isolated sandbox.",
                input_schema=_TerminalArgs.model_json_schema(),
                risk_level=RiskLevel.LOW,
                read_only=True,
            ),
            "terminal.execute_command": MCPToolDefinition(
                name="terminal.execute_command",
                description="Execute allowlisted verification commands inside the isolated sandbox.",
                input_schema=_TerminalArgs.model_json_schema(),
                risk_level=RiskLevel.MEDIUM,
                read_only=False,
            ),
        }

    def _get_sandbox(self) -> SandboxProvider:
        if self.sandbox is None:
            self.sandbox = get_sandbox_provider()
        return self.sandbox

    def list_tools(self, allowed_tools: Optional[List[str]] = None) -> List[MCPToolDefinition]:
        if allowed_tools is None:
            return list(self.tools.values())
        allowed_set = set(allowed_tools)
        return [t for name, t in self.tools.items() if name in allowed_set]

    def list_external_servers(self) -> List[str]:
        """Return explicitly allowlisted external MCP server endpoints (empty by default)."""
        return self.settings.allowed_mcp_servers

    async def call_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        scoped_workspace_id: Optional[str] = None,
        allowed_tools: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Validate tool name, role permissions, workspace scope, and arguments before execution."""
        key = name if name in self.tools else None
        if not key:
            normalized = name.replace("-", "_")
            for candidate in self.tools:
                if candidate.replace(".", "_") == normalized:
                    key = candidate
                    break
        if not key:
            raise ValidationError(f"Unknown or unapproved MCP tool: '{name}'")

        if allowed_tools is not None and key not in allowed_tools:
            raise SecurityBlockError(f"Tool '{key}' is not authorized for the current agent role.")

        if not isinstance(arguments, dict):
            raise ValidationError("Tool arguments must be a JSON object.")

        args = dict(arguments)
        if scoped_workspace_id:
            if args.get("workspace_id") and args["workspace_id"] != scoped_workspace_id:
                raise SecurityBlockError("Cross-workspace tool invocation blocked.")
            args["workspace_id"] = scoped_workspace_id

        started = time.perf_counter()
        sb = self._get_sandbox()

        try:
            if key == "workspace.read_file":
                read_args = _WorkspaceReadArgs.model_validate(args)
                safe_path = validate_safe_relative_path(read_args.file_path)
                content = await sb.read_file(read_args.workspace_id, safe_path)
                injections = scan_for_prompt_injection(content)
                return {
                    "file_path": safe_path,
                    "content": content,
                    "prompt_injection_warnings": injections,
                    "duration_seconds": round(time.perf_counter() - started, 3),
                }

            if key == "workspace.write_file":
                write_args = _WorkspaceWriteArgs.model_validate(args)
                safe_path = validate_safe_relative_path(write_args.file_path)
                await sb.write_file(write_args.workspace_id, safe_path, write_args.content)
                return {
                    "status": "written",
                    "file_path": safe_path,
                    "bytes": len(write_args.content.encode("utf-8")),
                    "duration_seconds": round(time.perf_counter() - started, 3),
                }

            if key == "workspace.delete_file":
                delete_args = _WorkspaceDeleteArgs.model_validate(args)
                safe_path = validate_safe_relative_path(delete_args.file_path)
                await sb.delete_file(delete_args.workspace_id, safe_path)
                return {
                    "status": "deleted",
                    "file_path": safe_path,
                    "duration_seconds": round(time.perf_counter() - started, 3),
                }

            if key == "workspace.list_files":
                list_args = _WorkspaceListArgs.model_validate(args)
                if list_args.sub_path:
                    validate_safe_relative_path(list_args.sub_path)
                files = await sb.list_files(list_args.workspace_id, list_args.sub_path)
                return {"files": files, "count": len(files)}

            if key == "workspace.search":
                search_args = _WorkspaceSearchArgs.model_validate(args)
                if search_args.sub_path:
                    validate_safe_relative_path(search_args.sub_path)
                files = await sb.list_files(search_args.workspace_id, search_args.sub_path)
                needle = search_args.pattern.lower()
                matches = []
                for fpath in files[:120]:
                    try:
                        txt = await sb.read_file(search_args.workspace_id, fpath)
                        for idx, line in enumerate(txt.splitlines(), 1):
                            if needle in line.lower():
                                matches.append({"file": fpath, "line": idx, "text": line.strip()[:160]})
                                if len(matches) >= 40:
                                    break
                    except Exception:
                        continue
                    if len(matches) >= 40:
                        break
                return {"matches": matches, "count": len(matches)}

            if key in ("terminal.run_tests", "terminal.execute_command"):
                term_args = _TerminalArgs.model_validate(args)
                validate_sandbox_command(term_args.command)
                res = await sb.execute_command(term_args.workspace_id, term_args.command)
                return redact_dict(res.model_dump())

        except PydanticValidationError as exc:
            raise ValidationError(f"Invalid arguments for tool '{key}': {exc}") from exc

        raise NotImplementedError(f"Handler for {key} not implemented")
