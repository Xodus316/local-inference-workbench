"""Thin, host-controlled tool-calling coding loop (replaces OpenCode for builder turns).

Key properties:
- Enforces read and write scopes AT TOOL-CALL TIME (returns immediate permission errors
  instead of wasting a session and reverting afterward).
- Preserves an immutable message prefix for local KV-cache reuse (Seppia / vLLM / llama.cpp).
- Terminates explicitly via the `finish` tool, avoiding post-answer compaction loops.
- Detects stuck repeated tool calls and handles `finish_reason == "length"` cleanly.
"""
from __future__ import annotations

import base64
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from .config import ModelProfile
from .llm import LLMClient, ToolCall
from .schemas import BuilderSummary, Dispute


@dataclass
class ScopePolicy:
    """Explicit path allow/deny predicate checked before every file read or write."""
    can_read: Callable[[str], bool]
    can_write: Callable[[str], bool]
    allow_shell: bool = True


@dataclass
class ToolLoopResult:
    ok: bool
    summary: BuilderSummary
    turns: int = 0
    compactions: int = 0
    reason: str = "completed"
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    files_modified: list[str] = field(default_factory=list)


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files in the workspace matching an optional glob prefix.",
            "parameters": {
                "type": "object",
                "properties": {"prefix": {"type": "string", "description": "Optional relative directory prefix."}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a workspace text file with 1-based line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "end_line": {"type": "integer", "minimum": 1},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "Search readable workspace files for a regex pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "prefix": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or replace a file inside the allowed write scope.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace one exact unique occurrence of `old` with `new` in a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old": {"type": "string"},
                    "new": {"type": "string"},
                },
                "required": ["path", "old", "new"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command in the workspace sandbox (build, tests, linters).",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Complete this step and return a concise summary and any disputed acceptance test IDs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "disputes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "test": {"type": "string"},
                                "reason": {"type": "string"},
                            },
                            "required": ["test", "reason"],
                        },
                    },
                },
                "required": ["summary"],
            },
        },
    },
]


def normalize_relpath(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw or ":" in raw or "\x00" in raw:
        raise ValueError(f"Invalid relative path: {raw!r}")
    norm = PurePosixPath(raw.strip()).as_posix().lstrip("./")
    parts = norm.split("/")
    if not norm or norm.startswith("/") or any(p in {"", ".", "..", ".git"} for p in parts):
        raise ValueError(f"Unsafe workspace path: {raw!r}")
    return norm


def _safe_resolve(workspace: Path, rel: str) -> Path:
    target = (workspace / rel).resolve()
    root = workspace.resolve()
    if target != root and not target.is_relative_to(root):
        raise ValueError(f"Path escapes workspace: {rel}")
    return target


VIEW_IMAGE_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "view_image",
        "description": "Inspect a rendered PNG/JPG/WebP image in the workspace visually (attached as an image in the next turn).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace-relative path to the PNG/JPG/WebP image."},
            },
            "required": ["path"],
        },
    },
}


def _encode_image_data_url(raw: bytes, max_size: tuple[int, int] = (1024, 768)) -> tuple[str, int, int]:
    """Normalize an image to bounded PNG and return (data_url, width, height)."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as img:
            rgb = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            rgb.thumbnail(max_size, Image.Resampling.LANCZOS)
            w, h = rgb.size
            buf = io.BytesIO()
            rgb.save(buf, format="PNG", optimize=True)
            payload = buf.getvalue()
    except Exception:
        w, h = 0, 0
        payload = raw
    return "data:image/png;base64," + base64.b64encode(payload).decode("ascii"), w, h


def _strip_images_for_log(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip inline base64 image payloads when serializing transcripts or compaction inputs."""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, dict) and p.get("type") == "image_url":
                    url = str((p.get("image_url") or {}).get("url") or "")
                    parts.append({"type": "image_url", "image_url": {"url": f"<omitted {len(url)} chars>"}})
                else:
                    parts.append(p)
            cleaned.append({**msg, "content": parts})
        else:
            cleaned.append(msg)
    return cleaned


def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            for p in content:
                if isinstance(p, dict) and p.get("type") == "image_url":
                    total += 1200
                else:
                    total += len(json.dumps(p, ensure_ascii=False)) // 3
        else:
            total += len(json.dumps(m, ensure_ascii=False)) // 3
    return total


def run_tool_loop(
    *,
    llm: LLMClient,
    role: str,
    model_name: str,
    base_url: str,
    model_id: str,
    api_key: str | None,
    profile: ModelProfile,
    workspace: Path,
    scope: ScopePolicy,
    system_prompt: str,
    user_prompt: str,
    run_cmd: Callable[[str], tuple[int | None, str]],
    max_turns: int = 40,
    timeout: int = 300,
    max_output_chars: int = 8000,
    compaction_ratio: float = 0.75,
    transcript_path: Path | None = None,
    initial_images: list[tuple[str, bytes]] | None = None,
    enable_view_image: bool = False,
) -> ToolLoopResult:
    """Execute a bounded, scope-enforced coding loop with host-controlled auto-compaction."""
    tools = [t for t in TOOL_DEFINITIONS if scope.allow_shell or t["function"]["name"] != "run_command"]
    if enable_view_image:
        tools.append(VIEW_IMAGE_TOOL_DEF)
    if initial_images:
        user_content: Any = [{"type": "text", "text": user_prompt}]
        for label, raw in initial_images[:6]:
            data_url, _, _ = _encode_image_data_url(raw)
            user_content.append({"type": "text", "text": f"[Image: {label}]"})
            user_content.append({"type": "image_url", "image_url": {"url": data_url}})
    else:
        user_content = user_prompt
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    pending_viewed_images: list[tuple[str, str]] = []
    tool_events: list[dict[str, Any]] = []
    modified: set[str] = set()
    recent_signatures: list[str] = []
    compactions = 0
    empty_turns = 0
    last_prompt_tokens = 0
    compact_threshold = max(4096, int((profile.context - profile.output_tokens) * compaction_ratio))

    def _truncate(text: str) -> str:
        if len(text) <= max_output_chars:
            return text
        half = max_output_chars // 2 - 40
        return text[:half] + f"\n... [truncated {len(text) - max_output_chars} chars] ...\n" + text[-half:]

    def _exec(call: ToolCall) -> tuple[str, BuilderSummary | None]:
        args = call.arguments
        if "_raw_invalid_json" in args:
            return "ERROR: tool arguments were not valid JSON; retry with valid JSON.", None
        name = call.name
        try:
            if name == "list_files":
                prefix = args.get("prefix", "").strip().strip("/")
                root = _safe_resolve(workspace, prefix) if prefix else workspace.resolve()
                if not root.exists():
                    return f"ERROR: directory does not exist: {prefix}", None
                found = []
                for p in sorted(root.rglob("*")):
                    if not p.is_file():
                        continue
                    rel = p.relative_to(workspace.resolve()).as_posix()
                    if any(part in {".git", ".agentic", "__pycache__", "node_modules"} for part in p.relative_to(workspace.resolve()).parts):
                        continue
                    if scope.can_read(rel):
                        found.append(rel)
                return _truncate("\n".join(found) or "(no readable files)"), None

            if name == "read_file":
                rel = normalize_relpath(args.get("path", ""))
                if not scope.can_read(rel):
                    return f"PERMISSION DENIED: reading {rel!r} is outside your allowed read scope.", None
                path = _safe_resolve(workspace, rel)
                if not path.is_file():
                    return f"ERROR: file not found: {rel}", None
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                start = max(1, int(args.get("start_line") or 1))
                end = min(len(lines), int(args.get("end_line") or (start + 600)))
                numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
                header = f"File: {rel} (lines {start}-{end} of {len(lines)})\n"
                text = header + "\n".join(numbered)
                file_limit = max(max_output_chars, 28000)
                if len(text) > file_limit:
                    half = file_limit // 2
                    text = text[:half] + f"\n... [truncated {len(text) - file_limit} chars] ...\n" + text[-half:]
                return text, None

            if name == "search_text":
                pattern = args.get("pattern", "")
                if not pattern:
                    return "ERROR: pattern is required.", None
                rx = re.compile(pattern)
                prefix = args.get("prefix", "").strip().strip("/")
                root = _safe_resolve(workspace, prefix) if prefix else workspace.resolve()
                hits = []
                for p in sorted(root.rglob("*")):
                    if not p.is_file():
                        continue
                    rel = p.relative_to(workspace.resolve()).as_posix()
                    if any(part in {".git", ".agentic", "__pycache__", "node_modules"} for part in p.relative_to(workspace.resolve()).parts):
                        continue
                    if not scope.can_read(rel):
                        continue
                    try:
                        text = p.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        continue
                    for idx, line in enumerate(text.splitlines(), 1):
                        if rx.search(line):
                            hits.append(f"{rel}:{idx}: {line[:200]}")
                            if len(hits) >= 80:
                                break
                    if len(hits) >= 80:
                        break
                return _truncate("\n".join(hits) or "(no matches)"), None

            if name == "write_file":
                rel = normalize_relpath(args.get("path", ""))
                if not scope.can_write(rel):
                    return f"PERMISSION DENIED: writing {rel!r} is outside your allowed write scope.", None
                content = args.get("content")
                if not isinstance(content, str):
                    return "ERROR: content must be a string.", None
                path = _safe_resolve(workspace, rel)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8", newline="\n")
                modified.add(rel)
                return f"OK: wrote {rel} ({len(content.encode('utf-8'))} bytes).", None

            if name == "edit_file":
                rel = normalize_relpath(args.get("path", ""))
                if not scope.can_write(rel):
                    return f"PERMISSION DENIED: editing {rel!r} is outside your allowed write scope.", None
                old = args.get("old")
                new = args.get("new")
                if not isinstance(old, str) or not old or not isinstance(new, str):
                    return "ERROR: old (non-empty string) and new (string) are required.", None
                path = _safe_resolve(workspace, rel)
                if not path.is_file():
                    return f"ERROR: file not found: {rel}", None
                body = path.read_text(encoding="utf-8")
                count = body.count(old)
                if count == 0:
                    return f"ERROR: `old` snippet not found in {rel}. Read the file first and copy exact lines.", None
                if count > 1:
                    return f"ERROR: `old` snippet matched {count} times in {rel}; include more surrounding context.", None
                updated = body.replace(old, new, 1)
                path.write_text(updated, encoding="utf-8", newline="\n")
                modified.add(rel)
                return f"OK: edited {rel}.", None

            if name == "run_command":
                if not scope.allow_shell:
                    return "PERMISSION DENIED: shell commands are disabled for this step.", None
                command = str(args.get("command") or "").strip()
                if not command:
                    return "ERROR: command is required.", None
                code, output = run_cmd(command)
                return _truncate(f"exit_code={code}\n{output}"), None

            if name == "view_image":
                if not enable_view_image:
                    return "PERMISSION DENIED: view_image is not enabled for this step.", None
                rel = normalize_relpath(args.get("path", ""))
                if not scope.can_read(rel):
                    return f"PERMISSION DENIED: reading {rel!r} is outside your allowed read scope.", None
                path = _safe_resolve(workspace, rel)
                if not path.is_file():
                    return f"ERROR: image file not found: {rel}", None
                if path.stat().st_size > 8_000_000:
                    return f"ERROR: image exceeds 8 MB: {rel}", None
                data_url, w, h = _encode_image_data_url(path.read_bytes())
                pending_viewed_images.append((rel, data_url))
                return f"OK: loaded image {rel} ({w}x{h}); inspect the attached image below.", None

            if name == "finish":
                summary_text = str(args.get("summary") or "").strip() or "Completed."
                raw_disputes = args.get("disputes") or []
                disputes = [Dispute.model_validate(d) for d in raw_disputes if isinstance(d, dict)]
                return "FINISHED", BuilderSummary(summary=summary_text, disputes=disputes)

            return f"ERROR: unknown tool {name!r}", None
        except Exception as err:
            if type(err).__name__ == "WorkflowStopped":
                raise
            return f"ERROR: {err}", None

    def _save_transcript():
        if transcript_path is None:
            return
        transcript_path.parent.mkdir(parents=True, exist_ok=True)
        transcript_path.write_text(json.dumps(_strip_images_for_log(messages), indent=2, ensure_ascii=False), encoding="utf-8")

    def _maybe_compact() -> None:
        nonlocal messages, compactions
        # Never compact tiny conversations; trigger only when context nears threshold mid-task.
        if len(messages) <= 8:
            return
        est = max(last_prompt_tokens, _estimate_tokens(messages))
        if est < compact_threshold:
            return
        # Keep system + initial task (messages[:2]) and last safe tail starting at an assistant turn.
        tail_start = len(messages) - 4
        while tail_start > 2 and messages[tail_start].get("role") != "assistant":
            tail_start -= 1
        if tail_start <= 2:
            return
        middle = messages[2:tail_start]
        summary_req = [
            {
                "role": "system",
                "content": (
                    "Summarize the coding session progress so far into a concise technical checkpoint "
                    "(files created/edited, verified test/command outcomes, remaining defects, next action). "
                    "Do not call tools; output plain factual text only."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Modified files so far: {sorted(modified)}\n"
                    f"Conversation middle to compact ({len(middle)} messages):\n"
                    + json.dumps(_strip_images_for_log(middle), ensure_ascii=False)[:24_000]
                ),
            },
        ]
        try:
            comp_resp = llm.chat_with_tools(
                role=role, model_name=model_name, base_url=base_url, model_id=model_id,
                api_key=api_key, profile=profile, messages=summary_req, tools=[], timeout=timeout,
            )
            summary_text = comp_resp.content.strip() or f"Modified files: {sorted(modified)}"
        except Exception:
            summary_text = f"Modified files so far: {sorted(modified)}. Earlier tool outputs were compacted to free context."
        compactions += 1
        checkpoint_msg = {
            "role": "user",
            "content": (
                f"[Host context compaction #{compactions} — earlier turns summarized; workspace files on disk are intact]\n"
                f"Modified files: {sorted(modified)}\n"
                f"Progress summary:\n{summary_text}"
            ),
        }
        messages = [*messages[:2], checkpoint_msg, *messages[tail_start:]]

    try:
        for turn in range(1, max_turns + 1):
            _maybe_compact()
            resp = llm.chat_with_tools(
                role=role,
                model_name=model_name,
                base_url=base_url,
                model_id=model_id,
                api_key=api_key,
                profile=profile,
                messages=messages,
                tools=tools,
                timeout=timeout,
            )
            if resp.usage.prompt_tokens > 0:
                last_prompt_tokens = resp.usage.prompt_tokens
            assistant_msg: dict[str, Any] = {"role": "assistant", "content": resp.content}
            if resp.tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)},
                    }
                    for tc in resp.tool_calls
                ]
            messages.append(assistant_msg)

            if not resp.tool_calls:
                if resp.usage.finish_reason == "length" or not resp.content.strip():
                    empty_turns += 1
                    if empty_turns <= 3:
                        messages.append({
                            "role": "user",
                            "content": (
                                "Your last turn ended without calling a tool (hit reasoning/output cap). "
                                "Keep reasoning brief and IMMEDIATELY call `write_file` or `edit_file` to write your code "
                                "(or `finish` if all files are written and verified)."
                            ),
                        })
                        continue
                summary = BuilderSummary(summary=(resp.content.strip() or "Completed without explicit finish call.")[:4000])
                return ToolLoopResult(
                    ok=True, summary=summary, turns=turn, compactions=compactions, reason="stop_no_tool_calls",
                    tool_events=tool_events, files_modified=sorted(modified),
                )
            empty_turns = 0

            sig = json.dumps([(tc.name, tc.arguments) for tc in resp.tool_calls], sort_keys=True)
            recent_signatures.append(sig)
            if len(recent_signatures) >= 3 and len(set(recent_signatures[-3:])) == 1:
                return ToolLoopResult(
                    ok=False,
                    summary=BuilderSummary(summary="Stopped after 3 identical consecutive tool calls."),
                    turns=turn,
                    compactions=compactions,
                    reason="stuck_loop",
                    tool_events=tool_events,
                    files_modified=sorted(modified),
                )

            for call in resp.tool_calls:
                result_text, finished = _exec(call)
                tool_events.append({"turn": turn, "tool": call.name, "ok": not result_text.startswith(("ERROR:", "PERMISSION DENIED:"))})
                messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": result_text})
                if finished is not None:
                    return ToolLoopResult(
                        ok=True, summary=finished, turns=turn, compactions=compactions, reason="finish_tool",
                        tool_events=tool_events, files_modified=sorted(modified),
                    )

            if pending_viewed_images:
                # Keep total multimodal images well below backend caps (e.g. Seppia's 16-image limit)
                # by pruning older view_image turns down to the 2 most recent before adding the new one.
                view_turn_indices = [
                    idx
                    for idx, m in enumerate(messages)
                    if idx > 1
                    and m.get("role") == "user"
                    and isinstance(m.get("content"), list)
                    and any(
                        isinstance(p, dict)
                        and p.get("type") == "text"
                        and str(p.get("text") or "").startswith("[Viewed workspace image:")
                        for p in m["content"]
                    )
                ]
                for old_idx in view_turn_indices[:-2]:
                    old_labels = [
                        str(p.get("text"))
                        for p in messages[old_idx]["content"]
                        if isinstance(p, dict) and p.get("type") == "text"
                    ]
                    messages[old_idx] = {
                        "role": "user",
                        "content": " ".join(old_labels) + " (earlier preview pruned from context to stay within image budget)",
                    }
                img_parts: list[dict[str, Any]] = []
                for rel, data_url in pending_viewed_images[:2]:
                    img_parts.append({"type": "text", "text": f"[Viewed workspace image: {rel}]"})
                    img_parts.append({"type": "image_url", "image_url": {"url": data_url}})
                pending_viewed_images.clear()
                messages.append({"role": "user", "content": img_parts})

            remaining = max_turns - turn
            if max_turns >= 10 and remaining == 5:
                messages.append({
                    "role": "user",
                    "content": (
                        "Budget reminder: only 5 tool turns remain. Stop exploratory probing, finish any final edit "
                        "or verification check, and call `finish` (including `disputes` if a test itself is defective)."
                    ),
                })

        return ToolLoopResult(
            ok=False,
            summary=BuilderSummary(summary=f"Reached maximum tool turn budget ({max_turns})."),
            turns=max_turns,
            compactions=compactions,
            reason="max_turns",
            tool_events=tool_events,
            files_modified=sorted(modified),
        )
    finally:
        _save_transcript()
