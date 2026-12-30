"""Talk to any model that can call tools: hosted, or on your own machine."""

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


class ModelError(RuntimeError):
    pass


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Reply:
    text: str
    calls: list[Call] = field(default_factory=list)
    raw: dict | list | None = None  # sent back unchanged, because some models sign their own messages


@dataclass(frozen=True)
class Result:
    call: Call
    text: str
    failed: bool = False


# A conversation is a list of plain text (from us), Reply (from the model) and list[Result] (answers to its calls).
Turn = str | Reply | list[Result]

# name: address, variable that holds the key
PROVIDERS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    "azure": ("", "AZURE_OPENAI_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": ("http://localhost:11434/v1", ""),
    "lmstudio": ("http://localhost:1234/v1", ""),
    "custom": ("", "LLM_API_KEY"),
}
_ADDRESS = {"azure": "AZURE_OPENAI_ENDPOINT", "custom": "LLM_BASE_URL"}


def connect(name: str) -> "OpenAI | Anthropic":
    """``openai:<model>``, ``anthropic:<model>``, ``ollama:<model>`` and so on."""
    provider, _, model = name.partition(":")
    if provider not in PROVIDERS or not model:
        raise ModelError(f"Write the model as provider:model. Providers: rules, {', '.join(PROVIDERS)}")
    address, variable = PROVIDERS[provider]
    if provider in _ADDRESS:
        address = os.environ.get(_ADDRESS[provider], "").rstrip("/")
        if not address:
            raise ModelError(f"Set {_ADDRESS[provider]} to use {provider}")
        if provider == "azure" and not address.endswith("/openai/v1"):
            address += "/openai/v1"
    key = os.environ.get(variable, "") if variable else ""
    if variable and not key and provider != "custom":
        raise ModelError(f"Set {variable} to use {provider}")
    return Anthropic(name, model, address, key) if provider == "anthropic" else OpenAI(name, model, address, key)


@dataclass
class _Model:
    name: str
    model: str
    address: str
    key: str
    retries: int = 4
    wait: float = 2

    def _post(self, path: str, body: dict, headers: dict[str, str]) -> dict:
        request = urllib.request.Request(
            self.address + path, json.dumps(body).encode(), {"Content-Type": "application/json", **headers}
        )
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=300) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                if error.code not in (408, 429, 500, 502, 503, 529) or attempt == self.retries:
                    reason = error.read().decode(errors="replace")[:500]
                    raise ModelError(f"{self.name} answered {error.code}: {reason}") from None
            except (urllib.error.URLError, TimeoutError) as error:
                if attempt == self.retries:
                    raise ModelError(f"Could not reach {self.name}: {getattr(error, 'reason', error)}") from None
            time.sleep(self.wait * 2**attempt)
        raise AssertionError("unreachable")


class OpenAI(_Model):
    """The chat completions format, which most providers and local servers understand."""

    def next(self, system: str, turns: list[Turn], tools: list[dict]) -> Reply:
        messages: list[dict] = [{"role": "system", "content": system}]
        for turn in turns:
            if isinstance(turn, str):
                messages.append({"role": "user", "content": turn})
            elif isinstance(turn, Reply) and turn.raw:
                messages.append(turn.raw)
            elif isinstance(turn, Reply):
                message: dict = {"role": "assistant", "content": turn.text or None}
                if turn.calls:
                    message["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                        }
                        for c in turn.calls
                    ]
                messages.append(message)
            else:
                messages += [{"role": "tool", "tool_call_id": r.call.id, "content": r.text} for r in turn]
        body = {
            "model": self.model,
            "messages": messages,
            "tools": [{"type": "function", "function": t} for t in tools],
        }
        headers = {}
        if self.key:
            azure = self.name.startswith("azure:")
            headers = {"api-key": self.key} if azure else {"Authorization": f"Bearer {self.key}"}
        data = self._post("/chat/completions", body, headers)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError):
            raise ModelError(f"{self.name} sent an answer without a message") from None
        calls = [
            Call(c.get("id") or f"call-{i}", c["function"]["name"], _arguments(c["function"].get("arguments")))
            for i, c in enumerate(message.get("tool_calls") or [])
        ]
        return Reply(message.get("content") or "", calls, {"role": "assistant", **message} if calls else None)


class Anthropic(_Model):
    def next(self, system: str, turns: list[Turn], tools: list[dict]) -> Reply:
        messages: list[dict] = []
        for turn in turns:
            if isinstance(turn, str):
                messages.append({"role": "user", "content": turn})
            elif isinstance(turn, Reply) and turn.raw:
                messages.append({"role": "assistant", "content": turn.raw})
            elif isinstance(turn, Reply):
                content: list[dict] = [{"type": "text", "text": turn.text}] if turn.text else []
                content += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in turn.calls]
                messages.append({"role": "assistant", "content": content})
            else:
                content = [
                    {"type": "tool_result", "tool_use_id": r.call.id, "content": r.text, "is_error": r.failed}
                    for r in turn
                ]
                messages.append({"role": "user", "content": content})
        body = {
            "model": self.model,
            "max_tokens": 4096,
            "system": system,
            "messages": messages,
            "tools": [{**{k: t[k] for k in ("name", "description")}, "input_schema": t["parameters"]} for t in tools],
        }
        data = self._post("/messages", body, {"x-api-key": self.key, "anthropic-version": "2023-06-01"})
        blocks = data.get("content", [])
        return Reply(
            "".join(b["text"] for b in blocks if b["type"] == "text"),
            [Call(b["id"], b["name"], b["input"]) for b in blocks if b["type"] == "tool_use"],
            blocks or None,
        )


def _arguments(text: str | dict | None) -> dict:
    """Small models sometimes send broken JSON. An empty answer makes the tool explain what is missing."""
    if isinstance(text, dict):
        return text
    try:
        value = json.loads(text or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}
