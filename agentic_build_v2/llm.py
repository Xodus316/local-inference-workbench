"""Direct structured HTTP client and tool-calling adapter for local OpenAI-compatible backends.

Bypasses OpenCode entirely for structured decision/verdict steps (plan, plan_check,
test batch authoring, diagnose, arbitrate, review) by requesting native JSON Schema
constrained decoding and enforcing explicit thinking_token_budget.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from .config import ModelProfile

T = TypeVar("T", bound=BaseModel)


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str = "stop"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class StructuredResult:
    value: Any
    usage: LLMUsage
    retries: int = 0


class LLMError(RuntimeError):
    """Unrecoverable LLM transport or schema validation error."""


class LLMClient(Protocol):
    def complete_structured(
        self,
        *,
        role: str,
        model_name: str,
        base_url: str,
        model_id: str,
        api_key: str | None,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        schema_model: type[T],
        timeout: int,
        retries: int = 2,
    ) -> StructuredResult: ...

    def chat_with_tools(
        self,
        *,
        role: str,
        model_name: str,
        base_url: str,
        model_id: str,
        api_key: str | None,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: int,
    ) -> ChatResponse: ...


def _extract_json_object(text: str) -> Any:
    """Parse strict JSON or fall back to the last complete top-level JSON object."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Empty model response")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    values: list[Any] = []
    idx = 0
    while idx < len(cleaned):
        if cleaned[idx] == "{":
            try:
                val, end = decoder.raw_decode(cleaned, idx)
                values.append(val)
                idx = end
                continue
            except json.JSONDecodeError:
                pass
        idx += 1
    if not values:
        raise ValueError("Response contained no valid JSON object")
    return values[-1]


def _resolve_api_key(api_key: str | None, profile: ModelProfile) -> str | None:
    if api_key:
        return api_key
    if profile.api_key_env:
        return os.environ.get(profile.api_key_env)
    return None


def _base_request_body(model_id: str, profile: ModelProfile, messages: list[dict[str, Any]]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "temperature": profile.temperature,
        "top_p": profile.top_p,
        "max_tokens": profile.output_tokens,
        "stream": profile.stream,
    }
    if profile.stream:
        body["stream_options"] = {"include_usage": True}
    if model_id == "muse-glimmer-1.5-30b-int4":
        body.update(top_k=64, min_p=0.0, chat_template_kwargs={
            "enable_thinking": True, "reasoning_effort": profile.reasoning_effort or "xhigh",
        })
    elif profile.reasoning_effort is not None:
        body["reasoning_effort"] = profile.reasoning_effort
    if profile.thinking_token_budget is not None and profile.send_thinking_budget_in_body:
        body["thinking_token_budget"] = profile.thinking_token_budget
    return body


def _parse_sse_stream(resp) -> dict[str, Any]:
    """Assemble OpenAI-compatible SSE chunks into a standard chat.completion response dict."""
    content_parts: list[str] = []
    tool_calls_by_index: dict[int, dict[str, Any]] = {}
    finish_reason = "stop"
    usage: dict[str, Any] = {}
    data_lines: list[str] = []

    def _consume_event(payload: str) -> None:
        nonlocal finish_reason, usage
        text = payload.strip()
        if not text or text == "[DONE]":
            return
        frame = json.loads(text)
        if "error" in frame:
            err = frame["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise LLMError(f"Streaming error from backend: {msg}")
        if isinstance(frame.get("usage"), dict):
            usage = frame["usage"]
        choices = frame.get("choices") or []
        if not choices:
            return
        choice = choices[0]
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
        delta = choice.get("delta") or {}
        if isinstance(delta.get("content"), str):
            content_parts.append(delta["content"])
        for tc in delta.get("tool_calls") or []:
            idx = int(tc.get("index", 0))
            slot = tool_calls_by_index.setdefault(
                idx, {"id": f"call_{idx}", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                slot["function"]["arguments"] += fn["arguments"]

    while True:
        raw_line = resp.readline()
        if not raw_line:
            if data_lines:
                _consume_event("\n".join(data_lines))
            break
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
        elif not line and data_lines:
            _consume_event("\n".join(data_lines))
            data_lines.clear()

    message: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
    if tool_calls_by_index:
        message["tool_calls"] = [tool_calls_by_index[i] for i in sorted(tool_calls_by_index)]
    return {"choices": [{"index": 0, "finish_reason": finish_reason, "message": message}], "usage": usage}


class HttpLLMClient:
    """Zero-dependency OpenAI-compatible HTTP client for local vLLM / llama.cpp / Seppia / Ollama."""

    def __init__(self, post_fn: Callable[[str, dict, dict, int], dict] | None = None):
        self._post = post_fn or self._default_post

    @staticmethod
    def _default_post(url: str, body: dict, headers: dict, timeout: int) -> dict:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers = dict(headers)
        if body.get("stream"):
            req_headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(url, data=data, method="POST", headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = (resp.headers.get_content_type() or "").lower()
                if ctype == "text/event-stream":
                    return _parse_sse_stream(resp)
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", errors="replace")[:800]
            raise LLMError(f"HTTP {err.code} from {url}: {detail}") from err
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as err:
            raise LLMError(f"Transport error calling {url}: {err}") from err

    def _chat_url(self, base_url: str) -> str:
        root = base_url.rstrip("/")
        return root + "/chat/completions" if root.endswith("/v1") else root + "/v1/chat/completions"

    def _headers(self, api_key: str | None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def complete_structured(
        self,
        *,
        role: str,
        model_name: str,
        base_url: str,
        model_id: str,
        api_key: str | None,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        schema_model: type[T],
        timeout: int,
        retries: int = 2,
    ) -> StructuredResult:
        url = self._chat_url(base_url)
        headers = self._headers(_resolve_api_key(api_key, profile))
        schema = schema_model.model_json_schema()
        schema_compact = json.dumps(schema, separators=(",", ":"))
        schema_note = (
            f"\n\nOutput ONLY a single JSON object (no markdown fences or extra keys) strictly matching "
            f"this JSON Schema for {schema_model.__name__}:\n{schema_compact}"
        )
        base_messages = [dict(m) for m in messages]
        if base_messages and base_messages[0].get("role") == "system":
            base_messages[0]["content"] = str(base_messages[0].get("content") or "") + schema_note
        else:
            base_messages.insert(0, {"role": "system", "content": schema_note.strip()})
        conversation = list(base_messages)
        last_error = "unknown error"
        last_usage = LLMUsage()

        for attempt in range(retries + 1):
            body = _base_request_body(model_id, profile, conversation)
            if profile.supports_json_schema:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_model.__name__,
                        "strict": True,
                        "schema": schema,
                    },
                }
            raw = self._post(url, body, headers, timeout)
            choice = (raw.get("choices") or [{}])[0]
            finish = choice.get("finish_reason") or "stop"
            usage_raw = raw.get("usage") or {}
            last_usage = LLMUsage(
                prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
                completion_tokens=int(usage_raw.get("completion_tokens") or 0),
                finish_reason=finish,
            )
            content = ((choice.get("message") or {}).get("content") or "").strip()
            if finish != "stop" or not content:
                last_error = f"Model finished with {finish!r} and empty or truncated content"
            else:
                try:
                    parsed = schema_model.model_validate(_extract_json_object(content))
                    return StructuredResult(value=parsed, usage=last_usage, retries=attempt)
                except (ValueError, ValidationError) as err:
                    last_error = str(err)[:800]
            if attempt < retries:
                conversation = [
                    *base_messages,
                    {"role": "assistant", "content": content[:4000] or "(empty)"},
                    {
                        "role": "user",
                        "content": (
                            f"Your previous JSON output failed schema validation:\n{last_error}\n\n"
                            f"Return ONLY a valid JSON object matching the exact {schema_model.__name__} schema above "
                            "(use the exact field names, no extra keys). Keep reasoning concise."
                        ),
                    },
                ]
        raise LLMError(f"{role} ({model_name}) failed to return valid {schema_model.__name__}: {last_error}")

    def chat_with_tools(
        self,
        *,
        role: str,
        model_name: str,
        base_url: str,
        model_id: str,
        api_key: str | None,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: int,
    ) -> ChatResponse:
        url = self._chat_url(base_url)
        headers = self._headers(_resolve_api_key(api_key, profile))
        body = _base_request_body(model_id, profile, messages)
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        raw = self._post(url, body, headers, timeout)
        choice = (raw.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        usage_raw = raw.get("usage") or {}
        usage = LLMUsage(
            prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
            completion_tokens=int(usage_raw.get("completion_tokens") or 0),
            finish_reason=choice.get("finish_reason") or "stop",
        )
        calls: list[ToolCall] = []
        for idx, tc in enumerate(message.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments")
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    args = {"_raw_invalid_json": raw_args}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {}
            calls.append(ToolCall(id=str(tc.get("id") or f"call_{idx}"), name=str(fn.get("name") or ""), arguments=args))
        return ChatResponse(content=(message.get("content") or ""), tool_calls=calls, usage=usage, raw=raw)


class ScriptedLLMClient:
    """Deterministic local test client for CPU unit and end-to-end tests."""

    def __init__(
        self,
        *,
        structured_handlers: dict[str, Callable[[dict[str, Any]], BaseModel | dict]] | None = None,
        tool_handlers: dict[str, Callable[[list[dict[str, Any]], int], ChatResponse]] | None = None,
    ):
        self.structured_handlers = structured_handlers or {}
        self.tool_handlers = tool_handlers or {}
        self.calls: list[dict[str, Any]] = []
        self._tool_turn_counts: dict[str, int] = {}

    def complete_structured(
        self,
        *,
        role: str,
        model_name: str,
        base_url: str,
        model_id: str,
        api_key: str | None,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        schema_model: type[T],
        timeout: int,
        retries: int = 2,
    ) -> StructuredResult:
        self.calls.append({"kind": "structured", "role": role, "model": model_name, "schema": schema_model.__name__})
        handler = self.structured_handlers[role]
        result = handler({"role": role, "model": model_name, "messages": messages, "schema": schema_model})
        value = result if isinstance(result, schema_model) else schema_model.model_validate(result)
        return StructuredResult(value=value, usage=LLMUsage(prompt_tokens=100, completion_tokens=50))

    def chat_with_tools(
        self,
        *,
        role: str,
        model_name: str,
        base_url: str,
        model_id: str,
        api_key: str | None,
        profile: ModelProfile,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout: int,
    ) -> ChatResponse:
        turn = self._tool_turn_counts.get(role, 0)
        self._tool_turn_counts[role] = turn + 1
        self.calls.append({"kind": "tool_turn", "role": role, "model": model_name, "turn": turn})
        handler = self.tool_handlers[role]
        return handler(messages, turn)
