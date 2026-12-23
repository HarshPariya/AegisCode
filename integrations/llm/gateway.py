"""Production-grade, provider-agnostic LLM Gateway with real token & cost accounting.

Supports:
- Providers: groq, openai, gemini, anthropic (and test-only mock when ENVIRONMENT=test & MODEL_PROVIDER=mock)
- Bounded exponential backoff retries and Retry-After handling on 429 rate limits
- Configured real fallback provider on primary exhaustion
- Per-task token budget enforcement
- Real input/output token accounting and provider pricing cost estimation
- Structured Pydantic output validation and tool-calling loop support
- Cancellation checks and provider health diagnostics
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Type, TypeVar

import httpx
from pydantic import BaseModel, ValidationError as PydanticValidationError
from packages.config.settings import get_settings
from packages.shared.errors import ModelExecutionError
from packages.shared.logging import get_logger, redact_secrets

logger = get_logger("aegiscode.llm.gateway")


def _sanitize_gemini_schema(node: Any) -> Any:
    """Strip JSON Schema keys ($schema, title, additionalProperties) rejected by Gemini tools API."""
    if isinstance(node, list):
        return [_sanitize_gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    cleaned: Dict[str, Any] = {}
    for k, v in node.items():
        if k in ("$schema", "title", "additionalProperties", "default"):
            continue
        cleaned[k] = _sanitize_gemini_schema(v)
    return cleaned

T = TypeVar("T", bound=BaseModel)

# Approximate USD cost per 1M tokens (input, output) for transparent telemetry
MODEL_PRICING_PER_1M: Dict[str, tuple[float, float]] = {
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "openai/gpt-oss-20b": (0.10, 0.50),
    "openai/gpt-oss-120b": (0.15, 0.75),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gemini-1.5-flash": (0.075, 0.30),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-3-flash-preview": (0.15, 0.60),
    "gemini-3.1-flash-lite-preview": (0.075, 0.30),
    "gemini-flash-latest": (0.15, 0.60),
    "claude-3-5-sonnet-latest": (3.00, 15.00),
    "claude-sonnet-4-5": (3.00, 15.00),
}

_task_token_usage: Dict[str, int] = {}
_task_cost_usage: Dict[str, float] = {}


def estimate_cost_usd(model_name: str, input_tokens: int, output_tokens: int) -> float:
    """Compute estimated USD cost from real provider token usage when pricing is known."""
    key = (model_name or "").split("/")[-1] if not (model_name or "").startswith("openai/") else model_name
    rates = MODEL_PRICING_PER_1M.get(model_name) or MODEL_PRICING_PER_1M.get(key)
    if not rates:
        return 0.0
    in_rate, out_rate = rates
    return round((input_tokens / 1_000_000.0) * in_rate + (output_tokens / 1_000_000.0) * out_rate, 6)


def record_token_usage(task_id: str, total_tokens: int, cost_usd: float = 0.0) -> int:
    total = _task_token_usage.get(task_id, 0) + max(0, total_tokens)
    _task_token_usage[task_id] = total
    _task_cost_usage[task_id] = round(_task_cost_usage.get(task_id, 0.0) + max(0.0, cost_usd), 6)
    return total


def get_token_usage(task_id: str) -> int:
    return _task_token_usage.get(task_id, 0)


def get_cost_usage(task_id: str) -> float:
    return _task_cost_usage.get(task_id, 0.0)


def clear_token_usage(task_id: str) -> None:
    _task_token_usage.pop(task_id, None)
    _task_cost_usage.pop(task_id, None)


class RateLimitError(Exception):
    def __init__(self, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.retry_after = retry_after


class TransientProviderError(Exception):
    pass


class NonRetryableProviderError(Exception):
    pass


@dataclass
class LLMUsage:
    provider: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class LLMCallResult:
    content: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    raw_message: Dict[str, Any] = field(default_factory=dict)
    usage: LLMUsage = field(default_factory=LLMUsage)


class ProviderConfig:
    """Configuration for a single LLM provider."""

    def __init__(
        self,
        provider: str,
        api_key: str,
        model_name: str,
        temperature: float = 0.0,
        max_tokens: int = 4096,
        timeout_seconds: int = 60,
        max_retries: int = 3,
        retry_delay: float = 2.0,
    ):
        self.provider = (provider or "").strip().lower()
        self.api_key = (api_key or "").strip()
        self.model_name = (model_name or "").strip()
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.retry_delay = retry_delay

    @property
    def has_real_credentials(self) -> bool:
        placeholders = {
            "",
            "your-api-key-here",
            "your-groq-or-openai-api-key-here",
            "mock-api-key",
            "sk-placeholder",
            "replace_with_key",
        }
        return self.api_key.lower() not in placeholders and not self.api_key.startswith("<")

    @property
    def base_url(self) -> str:
        if self.provider == "groq":
            return "https://api.groq.com/openai/v1"
        if self.provider == "openai":
            return "https://api.openai.com/v1"
        if self.provider == "anthropic":
            return "https://api.anthropic.com/v1"
        return "https://api.openai.com/v1"


def _extract_json_block(text: str) -> str:
    clean = (text or "").strip()
    if clean.startswith("```json"):
        clean = clean[7:]
    elif clean.startswith("```"):
        clean = clean[3:]
    if clean.endswith("```"):
        clean = clean[:-3]
    clean = clean.strip()
    if not clean.startswith("{") and "{" in clean and "}" in clean:
        start = clean.find("{")
        end = clean.rfind("}")
        if end > start:
            clean = clean[start:end + 1]
    return clean


def resolve_provider_api_key(provider: str, settings=None) -> str:
    """Resolve the configured server-side API key matching a given LLM provider."""
    s = settings or get_settings()
    prov = (provider or "").strip().lower()
    if prov == (s.MODEL_PROVIDER or "").strip().lower():
        return (s.MODEL_API_KEY or "").strip()
    if s.MODEL_FALLBACK_PROVIDER and prov == s.MODEL_FALLBACK_PROVIDER.strip().lower():
        return (s.MODEL_FALLBACK_API_KEY or "").strip()
    if s.CODER_RUNTIME_MODEL and "/" in s.CODER_RUNTIME_MODEL:
        cr_prov = s.CODER_RUNTIME_MODEL.split("/", 1)[0].strip().lower()
        if prov == cr_prov and s.CODER_RUNTIME_API_KEY:
            return s.CODER_RUNTIME_API_KEY.strip()
    return ""


SUPPORTED_AGENT_PROVIDERS = frozenset({"groq", "gemini", "openai", "anthropic"})

PERMITTED_MODELS_BY_PROVIDER: Dict[str, List[str]] = {
    "groq": [
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "qwen/qwen3-32b",
    ],
    "gemini": [
        "gemini-3.1-flash-lite-preview",
        "gemini-3-flash-preview",
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.0-flash",
    ],
    "openai": [
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
    ],
    "anthropic": [
        "claude-sonnet-4-5",
        "claude-3-5-sonnet-latest",
    ],
}


class ModelGateway:
    """Reliable multi-provider LLM gateway with retries, fallback, budgets, and usage tracking."""

    def __init__(
        self,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        task_id: Optional[str] = None,
        max_tokens_per_task: Optional[int] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ):
        settings = get_settings()
        self.settings = settings
        chosen_provider = (provider or settings.MODEL_PROVIDER).strip().lower()
        chosen_model = (model_name or settings.MODEL_NAME).strip()
        if api_key is not None:
            resolved_key = api_key
        else:
            resolved_key = resolve_provider_api_key(chosen_provider, settings)
            if not resolved_key and chosen_provider == (settings.MODEL_PROVIDER or "").strip().lower():
                resolved_key = settings.MODEL_API_KEY

        eff_temp = settings.MODEL_TEMPERATURE if temperature is None else float(temperature)
        eff_max_tok = settings.MODEL_MAX_TOKENS if max_tokens is None else int(max_tokens)
        eff_timeout = settings.MODEL_TIMEOUT_SECONDS if timeout_seconds is None else int(timeout_seconds)

        self.primary = ProviderConfig(
            provider=chosen_provider,
            api_key=resolved_key,
            model_name=chosen_model,
            temperature=eff_temp,
            max_tokens=eff_max_tok,
            timeout_seconds=eff_timeout,
            max_retries=settings.MODEL_MAX_RETRIES,
            retry_delay=settings.MODEL_RETRY_DELAY_SECONDS,
        )

        self.fallback: Optional[ProviderConfig] = None
        if settings.MODEL_FALLBACK_PROVIDER and settings.MODEL_FALLBACK_API_KEY:
            fb_prov = settings.MODEL_FALLBACK_PROVIDER.strip().lower()
            fb_model = settings.MODEL_FALLBACK_NAME or settings.MODEL_NAME
            if not (fb_prov == chosen_provider and fb_model == chosen_model):
                self.fallback = ProviderConfig(
                    provider=fb_prov,
                    api_key=settings.MODEL_FALLBACK_API_KEY,
                    model_name=fb_model,
                    temperature=eff_temp,
                    max_tokens=eff_max_tok,
                    timeout_seconds=eff_timeout,
                    max_retries=2,
                    retry_delay=1.5,
                )

        self.task_id = task_id
        self.max_tokens_per_task = max_tokens_per_task or settings.MODEL_MAX_TOKENS_PER_TASK

    @property
    def has_real_credentials(self) -> bool:
        return self.primary.has_real_credentials or bool(self.fallback and self.fallback.has_real_credentials)

    def _check_budget(self) -> None:
        if self.task_id:
            used = get_token_usage(self.task_id)
            if used >= self.max_tokens_per_task:
                raise ModelExecutionError(
                    f"Task {self.task_id} exceeded LLM token budget ({used}/{self.max_tokens_per_task} tokens)."
                )

    def _record_usage(self, usage: LLMUsage) -> None:
        if self.task_id and usage.total_tokens > 0:
            record_token_usage(self.task_id, usage.total_tokens, usage.cost_usd)

    async def generate_structured_with_usage(
        self,
        prompt: str,
        system_prompt: str,
        response_schema: Type[T],
        temperature: Optional[float] = None,
        cancel_check: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> tuple[T, LLMUsage]:
        """Generate structured JSON validated against a Pydantic schema and return real usage."""
        if cancel_check and await cancel_check():
            raise asyncio.CancelledError("Task cancelled before LLM invocation.")

        # Explicit test-mode mock provider only (never used in development or production)
        if self.settings.is_test and self.primary.provider == "mock":
            raise ModelExecutionError(
                "Mock provider requested without test double override. Inject test doubles in unit tests."
            )

        if not self.has_real_credentials:
            raise ModelExecutionError(
                "No valid LLM provider credentials configured (MODEL_API_KEY). "
                "Cannot execute AI agent without a configured provider."
            )

        self._check_budget()

        schema_json = json.dumps(response_schema.model_json_schema())
        augmented_system = (
            f"{system_prompt}\n\n"
            f"Respond strictly with valid JSON matching this JSON schema (no surrounding prose):\n{schema_json}"
        )

        last_err: Optional[Exception] = None
        for cfg in [c for c in (self.primary, self.fallback) if c and c.has_real_credentials]:
            try:
                raw_res = await self._call_provider_with_retry(
                    cfg=cfg,
                    messages=[
                        {"role": "system", "content": augmented_system},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=temperature,
                    json_mode=True,
                    tools=None,
                    cancel_check=cancel_check,
                )
                clean_json = _extract_json_block(raw_res.content)
                parsed = json.loads(clean_json)
                validated = response_schema.model_validate(parsed)
                self._record_usage(raw_res.usage)
                return validated, raw_res.usage
            except asyncio.CancelledError:
                raise
            except (json.JSONDecodeError, PydanticValidationError) as exc:
                last_err = exc
                logger.warning(f"[{cfg.provider}] Structured schema validation failed: {exc}")
            except Exception as exc:
                last_err = exc
                logger.warning(f"[{cfg.provider}] Provider failed ({exc}); checking fallback if configured.")

        raise ModelExecutionError(
            f"All configured LLM providers failed to produce valid {response_schema.__name__}: "
            f"{redact_secrets(str(last_err or 'unknown error'))}"
        )

    async def generate_structured(
        self,
        prompt: str,
        system_prompt: str,
        response_schema: Type[T],
        temperature: Optional[float] = None,
        cancel_check: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> T:
        result, _ = await self.generate_structured_with_usage(
            prompt=prompt,
            system_prompt=system_prompt,
            response_schema=response_schema,
            temperature=temperature,
            cancel_check=cancel_check,
        )
        return result

    async def chat_completion(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        cancel_check: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> LLMCallResult:
        """Execute a chat completion turn (with optional OpenAI-style function tools)."""
        if cancel_check and await cancel_check():
            raise asyncio.CancelledError("Task cancelled before LLM turn.")
        if not self.has_real_credentials:
            raise ModelExecutionError("No valid LLM provider credentials configured.")
        self._check_budget()

        last_err: Optional[Exception] = None
        for cfg in [c for c in (self.primary, self.fallback) if c and c.has_real_credentials]:
            try:
                res = await self._call_provider_with_retry(
                    cfg=cfg,
                    messages=messages,
                    temperature=temperature,
                    json_mode=False,
                    tools=tools,
                    cancel_check=cancel_check,
                )
                self._record_usage(res.usage)
                return res
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_err = exc
                logger.warning(f"[{cfg.provider}] Chat turn failed: {exc}")

        raise ModelExecutionError(
            f"All LLM providers failed during chat completion: {redact_secrets(str(last_err or 'unknown'))}"
        )

    async def _call_provider_with_retry(
        self,
        cfg: ProviderConfig,
        messages: List[Dict[str, Any]],
        temperature: Optional[float],
        json_mode: bool,
        tools: Optional[List[Dict[str, Any]]],
        cancel_check: Optional[Callable[[], Awaitable[bool]]],
    ) -> LLMCallResult:
        last_exc: Optional[Exception] = None
        for attempt in range(cfg.max_retries):
            if cancel_check and await cancel_check():
                raise asyncio.CancelledError("Task cancelled during LLM retry wait.")
            try:
                if cfg.provider in ("groq", "openai"):
                    return await self._call_openai_compatible(cfg, messages, temperature, json_mode, tools)
                if cfg.provider == "gemini":
                    return await self._call_gemini(cfg, messages, temperature, json_mode, tools)
                if cfg.provider == "anthropic":
                    return await self._call_anthropic(cfg, messages, temperature, tools)
                raise NonRetryableProviderError(f"Unsupported LLM provider: {cfg.provider}")
            except NonRetryableProviderError:
                raise
            except RateLimitError as exc:
                last_exc = exc
                wait = exc.retry_after if exc.retry_after else cfg.retry_delay * (2 ** attempt)
                wait = min(wait, 30.0)
                logger.warning(
                    f"[{cfg.provider}] Rate limit (429) attempt {attempt + 1}/{cfg.max_retries}; sleeping {wait:.1f}s"
                )
                await asyncio.sleep(wait)
            except TransientProviderError as exc:
                last_exc = exc
                wait = min(cfg.retry_delay * (2 ** attempt), 20.0)
                logger.warning(
                    f"[{cfg.provider}] Transient error attempt {attempt + 1}/{cfg.max_retries}: {exc}; sleeping {wait:.1f}s"
                )
                await asyncio.sleep(wait)
            except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
                last_exc = exc
                wait = min(cfg.retry_delay * (2 ** attempt), 20.0)
                logger.warning(
                    f"[{cfg.provider}] Timeout attempt {attempt + 1}/{cfg.max_retries}; sleeping {wait:.1f}s"
                )
                await asyncio.sleep(wait)
            except Exception as exc:
                last_exc = exc
                if attempt < cfg.max_retries - 1:
                    await asyncio.sleep(min(cfg.retry_delay * (2 ** attempt), 15.0))

        raise ModelExecutionError(f"[{cfg.provider}] Exhausted {cfg.max_retries} retries: {last_exc}")

    async def _call_openai_compatible(
        self,
        cfg: ProviderConfig,
        messages: List[Dict[str, Any]],
        temperature: Optional[float],
        json_mode: bool,
        tools: Optional[List[Dict[str, Any]]],
    ) -> LLMCallResult:
        payload: Dict[str, Any] = {
            "model": cfg.model_name,
            "messages": messages,
            "temperature": temperature if temperature is not None else cfg.temperature,
            "max_tokens": cfg.max_tokens,
        }
        if json_mode and not tools:
            payload["response_format"] = {"type": "json_object"}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AegisCode-Engine/1.0",
        }
        async with httpx.AsyncClient(timeout=float(cfg.timeout_seconds)) as client:
            resp = await client.post(f"{cfg.base_url}/chat/completions", headers=headers, json=payload)
            if (
                resp.status_code == 400
                and json_mode
                and "response_format" in payload
                and "json_validate_failed" in resp.text
            ):
                fallback_payload = dict(payload)
                fallback_payload.pop("response_format", None)
                resp = await client.post(f"{cfg.base_url}/chat/completions", headers=headers, json=fallback_payload)

        if resp.status_code == 429:
            body_lower = resp.text.lower()
            if "requests per day" in body_lower or "(rpd)" in body_lower or "daily limit" in body_lower:
                raise NonRetryableProviderError(
                    f"[{cfg.provider}] Daily quota (RPD) exhausted (429); failing over immediately."
                )
            if "request too large" in body_lower:
                raise NonRetryableProviderError(
                    f"[{cfg.provider}] Request too large for TPM quota (429); failing over immediately."
                )
            ra_hdr = resp.headers.get("Retry-After")
            ra = float(ra_hdr) if ra_hdr and ra_hdr.replace(".", "", 1).isdigit() else None
            raise RateLimitError(f"429 Rate Limit: {resp.text[:200]}", retry_after=ra)
        if resp.status_code in (401, 403):
            raise NonRetryableProviderError(f"[{cfg.provider}] Authentication failed ({resp.status_code}).")
        if resp.status_code == 404:
            raise NonRetryableProviderError(f"[{cfg.provider}] Model '{cfg.model_name}' not found (404).")
        if resp.status_code in (400, 413, 422):
            raise NonRetryableProviderError(f"[{cfg.provider}] Invalid or oversized request ({resp.status_code}): {resp.text[:300]}")
        if resp.status_code in (500, 502, 503, 504):
            raise TransientProviderError(f"[{cfg.provider}] HTTP {resp.status_code}: {resp.text[:200]}")
        if resp.status_code >= 400:
            raise ModelExecutionError(f"[{cfg.provider}] HTTP {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        msg = data["choices"][0]["message"]
        usage_raw = data.get("usage") or {}
        in_tok = int(usage_raw.get("prompt_tokens", 0) or 0)
        out_tok = int(usage_raw.get("completion_tokens", 0) or 0)
        tot_tok = int(usage_raw.get("total_tokens", in_tok + out_tok) or (in_tok + out_tok))
        cost = estimate_cost_usd(cfg.model_name, in_tok, out_tok)

        return LLMCallResult(
            content=msg.get("content") or "",
            tool_calls=msg.get("tool_calls") or [],
            raw_message=msg,
            usage=LLMUsage(
                provider=cfg.provider,
                model=cfg.model_name,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
                cost_usd=cost,
            ),
        )

    async def _call_gemini(
        self,
        cfg: ProviderConfig,
        messages: List[Dict[str, Any]],
        temperature: Optional[float],
        json_mode: bool,
        tools: Optional[List[Dict[str, Any]]],
    ) -> LLMCallResult:
        system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        contents: List[Dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role == "system":
                continue
            if role == "tool":
                contents.append({
                    "role": "user",
                    "parts": [{"text": f"[Tool Result: {m.get('name', 'tool')}]\n{m.get('content', '')}"}],
                })
            elif role == "assistant":
                parts: List[Dict[str, Any]] = []
                if m.get("content"):
                    parts.append({"text": m["content"]})
                if m.get("tool_calls"):
                    for tc in m["tool_calls"]:
                        fn = tc.get("function", {})
                        args_raw = fn.get("arguments", "{}")
                        try:
                            args_obj = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
                        except Exception:
                            args_obj = {}
                        parts.append({"functionCall": {"name": fn.get("name", ""), "args": args_obj}})
                if parts:
                    contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user", "parts": [{"text": m.get("content", "")}]})

        gen_cfg: Dict[str, Any] = {
            "temperature": temperature if temperature is not None else cfg.temperature,
            "maxOutputTokens": cfg.max_tokens,
        }
        if json_mode and not tools:
            gen_cfg["response_mime_type"] = "application/json"

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_cfg,
        }
        if system_parts:
            payload["system_instruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if tools:
            decls = []
            for t in tools:
                fn = t.get("function", {})
                raw_params = fn.get("parameters", {"type": "object", "properties": {}})
                decls.append({
                    "name": fn.get("name"),
                    "description": fn.get("description", ""),
                    "parameters": _sanitize_gemini_schema(raw_params),
                })
            payload["tools"] = [{"function_declarations": decls}]

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg.model_name}:generateContent"
        async with httpx.AsyncClient(timeout=float(cfg.timeout_seconds)) as client:
            resp = await client.post(url, headers={"x-goog-api-key": cfg.api_key}, json=payload)

        if resp.status_code == 429:
            raise RateLimitError(f"Gemini 429: {resp.text[:200]}")
        if resp.status_code in (401, 403):
            raise NonRetryableProviderError(f"[gemini] Auth error ({resp.status_code}).")
        if resp.status_code == 404:
            raise NonRetryableProviderError(f"[gemini] Model '{cfg.model_name}' not found (404).")
        if resp.status_code in (500, 502, 503, 504):
            raise TransientProviderError(f"[gemini] HTTP {resp.status_code}: {resp.text[:200]}")
        if resp.status_code >= 400:
            raise ModelExecutionError(f"[gemini] HTTP {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise ModelExecutionError("[gemini] Empty candidate response.")
        parts = candidates[0].get("content", {}).get("parts", [])
        text_chunks: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        for idx, p in enumerate(parts):
            if "text" in p:
                text_chunks.append(p["text"])
            if "functionCall" in p:
                fc = p["functionCall"]
                tool_calls.append({
                    "id": f"call_{idx}_{fc.get('name', 'tool')}",
                    "type": "function",
                    "function": {
                        "name": fc.get("name", ""),
                        "arguments": json.dumps(fc.get("args", {})),
                    },
                })

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount", 0) or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount", 0) or 0)
        tot_tok = int(usage_meta.get("totalTokenCount", in_tok + out_tok) or (in_tok + out_tok))
        cost = estimate_cost_usd(cfg.model_name, in_tok, out_tok)
        content = "\n".join(text_chunks)
        raw_msg: Dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            raw_msg["tool_calls"] = tool_calls

        return LLMCallResult(
            content=content,
            tool_calls=tool_calls,
            raw_message=raw_msg,
            usage=LLMUsage(
                provider="gemini",
                model=cfg.model_name,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
                cost_usd=cost,
            ),
        )

    async def _call_anthropic(
        self,
        cfg: ProviderConfig,
        messages: List[Dict[str, Any]],
        temperature: Optional[float],
        tools: Optional[List[Dict[str, Any]]],
    ) -> LLMCallResult:
        system_text = "\n\n".join(m["content"] for m in messages if m.get("role") == "system" and m.get("content"))
        conv_msgs = [
            {"role": "user" if m["role"] == "tool" else m["role"], "content": m.get("content", "")}
            for m in messages
            if m.get("role") != "system"
        ]
        payload: Dict[str, Any] = {
            "model": cfg.model_name,
            "max_tokens": cfg.max_tokens,
            "temperature": temperature if temperature is not None else cfg.temperature,
            "messages": conv_msgs,
        }
        if system_text:
            payload["system"] = system_text
        if tools:
            payload["tools"] = [
                {
                    "name": t["function"]["name"],
                    "description": t["function"].get("description", ""),
                    "input_schema": t["function"].get("parameters", {"type": "object", "properties": {}}),
                }
                for t in tools
            ]

        headers = {
            "x-api-key": cfg.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=float(cfg.timeout_seconds)) as client:
            resp = await client.post(f"{cfg.base_url}/messages", headers=headers, json=payload)

        if resp.status_code == 429:
            raise RateLimitError(f"Anthropic 429: {resp.text[:200]}")
        if resp.status_code in (401, 403):
            raise NonRetryableProviderError(f"[anthropic] Auth error ({resp.status_code}).")
        if resp.status_code in (500, 502, 503, 504, 529):
            raise TransientProviderError(f"[anthropic] HTTP {resp.status_code}: {resp.text[:200]}")
        if resp.status_code >= 400:
            raise ModelExecutionError(f"[anthropic] HTTP {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        text_chunks: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        for blk in data.get("content", []):
            if blk.get("type") == "text":
                text_chunks.append(blk.get("text", ""))
            elif blk.get("type") == "tool_use":
                tool_calls.append({
                    "id": blk.get("id", "call_0"),
                    "type": "function",
                    "function": {
                        "name": blk.get("name", ""),
                        "arguments": json.dumps(blk.get("input", {})),
                    },
                })
        usage_raw = data.get("usage") or {}
        in_tok = int(usage_raw.get("input_tokens", 0) or 0)
        out_tok = int(usage_raw.get("output_tokens", 0) or 0)
        tot_tok = in_tok + out_tok
        cost = estimate_cost_usd(cfg.model_name, in_tok, out_tok)
        content = "\n".join(text_chunks)
        raw_msg: Dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            raw_msg["tool_calls"] = tool_calls

        return LLMCallResult(
            content=content,
            tool_calls=tool_calls,
            raw_message=raw_msg,
            usage=LLMUsage(
                provider="anthropic",
                model=cfg.model_name,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
                cost_usd=cost,
            ),
        )

    def check_provider_health(self) -> Dict[str, Any]:
        return {
            "primary_provider": self.primary.provider,
            "primary_model": self.primary.model_name,
            "primary_configured": self.primary.has_real_credentials,
            "fallback_provider": self.fallback.provider if self.fallback else None,
            "fallback_model": self.fallback.model_name if self.fallback else None,
            "fallback_configured": bool(self.fallback and self.fallback.has_real_credentials),
            "max_tokens_per_task": self.max_tokens_per_task,
        }


def get_model_gateway(
    task_id: Optional[str] = None,
    max_tokens_per_task: Optional[int] = None,
    provider: Optional[str] = None,
    model_name: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    timeout_seconds: Optional[int] = None,
) -> ModelGateway:
    return ModelGateway(
        provider=provider,
        model_name=model_name,
        task_id=task_id,
        max_tokens_per_task=max_tokens_per_task,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
    )
