"""xAI adapter for the coding-agent neutral tool-call contract.

The session never depends on the OpenAI-compatible wire format.  This module is
the only place which serializes neutral Caelo messages to xAI chat completions
(and to xAI Responses API for Grok 5+, which is Responses-only and carries
encrypted multi-turn reasoning items).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Iterable, List, Optional

import requests  # type: ignore

import config  # type: ignore
from caelo_core import validation as V
from caelo_core.agent.llm import AssistantTurn, ToolCall
from caelo_core.providers import responses_transport

log = logging.getLogger(__name__)


def _xai_messages(messages: List[dict]) -> List[dict]:
    """Strip provider-private replay data before crossing the xAI boundary."""
    allowed = {"role", "content", "name", "tool_calls", "tool_call_id"}
    return [{k: v for k, v in message.items() if k in allowed}
            for message in messages if isinstance(message, dict)]


def _uses_responses_api(model: str) -> bool:
    """Grok 5+ (starting with `grok-5-beta`) is documented for the Responses API
    and requires passing `reasoning.encrypted_content` items back across turns."""
    return (model or "").lower().strip().startswith("grok-5")


def _flat_tools(tools: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for definition in tools or ():
        if not isinstance(definition, dict):
            continue
        function = definition.get("function")
        function = function if isinstance(function, dict) else definition
        if not function.get("name"):
            continue
        out.append({
            "type": "function",
            "name": str(function["name"]),
            "description": str(function.get("description") or ""),
            "parameters": function.get("parameters") or {"type": "object"},
        })
    return out


def _build_responses_input(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert neutral Caelo agent history to stateless xAI Responses input.

    Replays `provider_data.xai.output` verbatim when present so encrypted
    reasoning items and native `function_call` items stay intact across turns.
    """
    items: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            if call_id:
                items.append({
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": str(message.get("content") or ""),
                })
            continue

        xai_data = (message.get("provider_data") or {}).get("xai")
        raw_output = xai_data.get("output") if isinstance(xai_data, dict) else None
        if role == "assistant" and isinstance(raw_output, list):
            items.extend(item for item in raw_output if isinstance(item, dict))
            continue

        items.extend(responses_transport.to_input([message]))
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                if not isinstance(function, dict) or not function.get("name"):
                    continue
                arguments = function.get("arguments") or "{}"
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments, ensure_ascii=False)
                items.append({
                    "type": "function_call",
                    "call_id": str(call.get("id") or ""),
                    "name": str(function["name"]),
                    "arguments": arguments,
                })
    return items


def _responses_calls(output: Any) -> tuple[ToolCall, ...]:
    calls: list[ToolCall] = []
    for index, item in enumerate(output if isinstance(output, list) else []):
        if not isinstance(item, dict) or item.get("type") != "function_call":
            continue
        raw = item.get("arguments") or "{}"
        try:
            arguments = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, json.JSONDecodeError):
            arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        calls.append(ToolCall(
            str(item.get("call_id") or item.get("id") or f"call_{index}"),
            str(item.get("name") or ""),
            arguments,
        ))
    return tuple(call for call in calls if call.name)


def _responses_text(output: Any) -> str:
    chunks: list[str] = []
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") in {"output_text", "text"}:
                if part.get("text"):
                    chunks.append(str(part["text"]))
    return "".join(chunks)


def _stream_responses_with_tools(
    api_key: str,
    base_url: str,
    messages: List[dict],
    model: str,
    temperature: float,
    tools: list,
    on_text: Optional[Callable[[str], None]] = None,
    stop_flag: Optional[Callable[[], bool]] = None,
    reasoning_effort: Optional[str] = None,
) -> dict:
    payload: dict[str, Any] = {
        "model": model,
        "input": _build_responses_input(messages),
        "temperature": temperature,
        "stream": True,
        "store": False,
        "tools": _flat_tools(tools),
        "tool_choice": "auto",
        "include": ["reasoning.encrypted_content"],
    }
    eff = V.normalize_effort(reasoning_effort)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _open(send_effort: bool):
        body = dict(payload)
        if send_effort and eff:
            body["reasoning"] = {"effort": eff}
        return requests.post(f"{base_url}/responses", headers=headers, json=body,
                             stream=True, timeout=600)

    content = ""
    usage: dict[str, Any] = {}
    output: list[dict[str, Any]] = []
    response = _open(bool(eff))
    if eff and getattr(response, "status_code", 200) in (400, 422):
        log.info("model %s rejected reasoning.effort=%s (HTTP %s); retrying without it",
                 model, eff, getattr(response, "status_code", "?"))
        response.close()
        response = _open(False)

    with response:
        response.raise_for_status()
        for raw in response.iter_lines(decode_unicode=False):
            if stop_flag and stop_flag():
                break
            if not raw:
                continue
            line = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw
            if line.startswith("event:"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if not line or line == "[DONE]":
                continue
            try:
                event = json.loads(line)
            except Exception:
                continue
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "")
            if event_type.endswith("output_text.delta"):
                delta = event.get("delta")
                if isinstance(delta, dict):
                    delta = delta.get("text")
                if delta:
                    content += str(delta)
                    if on_text:
                        on_text(content)
            elif event_type == "response.output_item.done":
                item = event.get("item")
                if isinstance(item, dict):
                    output.append(item)
            elif event_type == "response.completed" or event_type.endswith("response.done"):
                result = event.get("response") or event
                if isinstance(result.get("usage"), dict):
                    usage = dict(result["usage"])
                if isinstance(result.get("output"), list):
                    output = [item for item in result["output"] if isinstance(item, dict)]
            elif event_type.endswith("error") or event.get("error"):
                raise RuntimeError(str(event.get("error") or event.get("message") or "stream error"))

    if not content:
        content = _responses_text(output)
        if content and on_text:
            on_text(content)
    cost = config.real_cost_from_usage(usage)
    if cost is not None:
        usage["cost_usd"] = cost
    return AssistantTurn(
        content=content or None,
        tool_calls=_responses_calls(output),
        usage=usage,
        provider_data={"xai": {"output": output}} if output else {},
    ).to_message_dict()


def stream_chat_with_tools(
    api_key: str,
    base_url: str,
    messages: List[dict],
    model: str,
    temperature: float,
    tools: list,
    on_text: Optional[Callable[[str], None]] = None,
    stop_flag: Optional[Callable[[], bool]] = None,
    reasoning_effort: Optional[str] = None,
) -> dict:
    if _uses_responses_api(model):
        return _stream_responses_with_tools(
            api_key, base_url, messages, model, temperature, tools,
            on_text=on_text, stop_flag=stop_flag, reasoning_effort=reasoning_effort,
        )
    payload = {
        "model": model,
        "messages": _xai_messages(messages),
        "temperature": temperature,
        "stream": True,
        "tools": tools,
        "tool_choice": "auto",
    }
    eff = V.normalize_effort(reasoning_effort)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _open(send_effort: bool):
        body = dict(payload)
        if send_effort and eff:
            body["reasoning_effort"] = eff
        return requests.post(f"{base_url}/chat/completions", headers=headers, json=body,
                             stream=True, timeout=600)

    content = ""
    tool_calls: dict[int, dict] = {}
    usage: Optional[dict] = None
    response = _open(bool(eff))
    if eff and getattr(response, "status_code", 200) in (400, 422):
        log.info("model %s rejected reasoning_effort=%s (HTTP %s); retrying without it",
                 model, eff, getattr(response, "status_code", "?"))
        response.close()
        response = _open(False)

    with response:
        response.raise_for_status()
        for raw in response.iter_lines(decode_unicode=False):
            if stop_flag and stop_flag():
                break
            if not raw:
                continue
            line = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj.get("usage"), dict):
                usage = obj["usage"]
            delta = (obj.get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content"):
                content += delta["content"]
                if on_text:
                    on_text(content)
            for tool_delta in delta.get("tool_calls") or []:
                index = tool_delta.get("index", 0)
                slot = tool_calls.setdefault(index, {"id": None, "name": "", "args": ""})
                if tool_delta.get("id"):
                    slot["id"] = tool_delta["id"]
                function = tool_delta.get("function") or {}
                if function.get("name"):
                    slot["name"] = function["name"]
                if function.get("arguments"):
                    slot["args"] += function["arguments"]

    message: dict = {"role": "assistant", "content": content or None}
    if tool_calls:
        message["tool_calls"] = [
            {"id": value["id"] or f"call_{index}", "type": "function",
             "function": {"name": value["name"], "arguments": value["args"] or "{}"}}
            for index, value in sorted(tool_calls.items())
        ]
    if usage is not None:
        message["usage"] = usage
    return message
