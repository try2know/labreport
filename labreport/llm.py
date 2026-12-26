"""Dependency-free LLM clients, disk response cache and token usage logging.

Supports OpenAI-compatible chat-completions endpoints and Ollama's native
``/api/chat`` structured-output format. API keys are read from environment
variables only and are never included in cache keys or error messages.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .json_io import atomic_write_json, read_json


class LLMError(RuntimeError):
    """Raised for transport, authentication or malformed LLM responses."""


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "openai"  # openai | ollama
    model: str = ""
    base_url: str = ""
    api_key_env: str = "LABREPORT_API_KEY"
    timeout: float = 180.0
    temperature: float = 0.2
    max_tokens: int = 8192
    response_format: str = "json_object"  # json_object | json_schema | prompt

    def __post_init__(self) -> None:
        if self.provider not in ("openai", "ollama"):
            raise ValueError("provider 必须是 openai 或 ollama")
        if not self.model.strip():
            raise ValueError("必须指定模型名（--model 或环境变量 LABREPORT_MODEL）")
        if self.response_format not in ("json_object", "json_schema", "prompt"):
            raise ValueError("response_format 必须是 json_object、json_schema 或 prompt")
        if self.timeout <= 0 or self.max_tokens <= 0:
            raise ValueError("timeout 和 max_tokens 必须为正数")


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model: str = ""
    cached: bool = False


def _http_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float, api_key: str = "") -> dict[str, Any]:
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **headers}
    req = urllib.request.Request(url, data=payload, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:600]
        if api_key:
            detail = detail.replace(api_key, "***")
        raise LLMError(f"模型接口 HTTP {exc.code}：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
        raise LLMError(f"模型接口连接失败或超时（{timeout}s）：{exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError(f"模型接口返回非 JSON 响应（前 200 字符）：{raw[:200]}") from exc
    if not isinstance(data, dict):
        raise LLMError("模型接口返回的 JSON 顶层不是对象")
    if data.get("error"):
        raise LLMError(f"模型接口返回错误：{str(data['error'])[:600]}")
    return data


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return "" if content is None else str(content)


class OpenAICompatibleClient:
    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        base = (config.base_url or os.environ.get("LABREPORT_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.url = base if base.endswith("/chat/completions") else base + "/chat/completions"

    def complete(self, messages: list[dict[str, Any]], schema: dict[str, Any] | None = None, purpose: str = "draft") -> LLMResult:
        cfg = self.config
        api_key = os.environ.get(cfg.api_key_env, "")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        body: dict[str, Any] = {
            "model": cfg.model,
            "messages": messages,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
            "stream": False,
        }
        if cfg.response_format == "json_object":
            body["response_format"] = {"type": "json_object"}
        elif cfg.response_format == "json_schema" and schema is not None:
            safe_name = "".join(c if c.isalnum() or c == "_" else "_" for c in purpose)[:48] or "labreport_spec"
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": safe_name, "strict": False, "schema": schema},
            }
        data = _http_json(self.url, body, headers, cfg.timeout, api_key)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LLMError(f"OpenAI 兼容响应缺少 choices：{str(data)[:300]}")
        text = _content_text(choices[0].get("message", {}).get("content") if isinstance(choices[0].get("message"), dict) else None)
        if not text.strip():
            raise LLMError("模型返回了空 content")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        tt = int(usage.get("total_tokens") or (pt + ct))
        return LLMResult(text=text, prompt_tokens=pt, completion_tokens=ct, total_tokens=tt, model=str(data.get("model") or cfg.model))


def _ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI-style multimodal content arrays to Ollama's text + images fields."""
    converted: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            images: list[str] = []
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "text":
                    texts.append(str(item.get("text", "")))
                elif item.get("type") == "image_url":
                    url = str((item.get("image_url") or {}).get("url", ""))
                    if url.startswith("data:") and "," in url:
                        images.append(url.split(",", 1)[1])
            new_message: dict[str, Any] = {**message, "content": "\n".join(texts)}
            if images:
                new_message["images"] = images
            converted.append(new_message)
        else:
            converted.append(message)
    return converted


class OllamaClient:
    """Ollama native client; supports its JSON Schema `format` parameter."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        base = (config.base_url or os.environ.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434").rstrip("/")
        if base.endswith("/api/chat"):
            self.url = base
        else:
            if base.endswith("/v1"):
                base = base[:-3]
            self.url = base + "/api/chat"

    def complete(self, messages: list[dict[str, Any]], schema: dict[str, Any] | None = None, purpose: str = "draft") -> LLMResult:
        cfg = self.config
        body: dict[str, Any] = {
            "model": cfg.model,
            "messages": _ollama_messages(messages),
            "stream": False,
            "options": {"temperature": cfg.temperature, "num_predict": cfg.max_tokens},
        }
        if cfg.response_format != "prompt":
            body["format"] = schema if (schema is not None and cfg.response_format == "json_schema") else "json"
        data = _http_json(self.url, body, {}, cfg.timeout)
        msg = data.get("message")
        text = _content_text(msg.get("content") if isinstance(msg, dict) else None)
        if not text.strip():
            raise LLMError("Ollama 返回了空 content")
        pt = int(data.get("prompt_eval_count") or 0)
        ct = int(data.get("eval_count") or 0)
        return LLMResult(text=text, prompt_tokens=pt, completion_tokens=ct, total_tokens=pt + ct, model=str(data.get("model") or cfg.model))


def make_transport_client(config: LLMConfig):
    return OpenAICompatibleClient(config) if config.provider == "openai" else OllamaClient(config)


def extract_json(text: str) -> Any:
    """Parse JSON from raw text, Markdown code fences or surrounding prose."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for index, ch in enumerate(cleaned):
        if ch not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(cleaned[index:])
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError("模型输出中未找到可解析的 JSON；请只返回 JSON 对象")


class CachedLLMClient:
    """Cache successful LLM text responses on disk and log actual new token usage.

    Cache keys include model, endpoint, generation settings, messages and schema,
    never API keys. A cache hit reports zero *new* tokens and logs `cache_hit=True`.
    """

    def __init__(self, transport: Any, workdir: str | Path, use_cache: bool = True) -> None:
        self.transport = transport
        self.workdir = Path(workdir)
        self.use_cache = use_cache
        self.cache_dir = self.workdir / "cache" / "llm"
        self.usage_log = self.workdir / "usage.jsonl"
        if self.use_cache:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _key(self, messages: list[dict[str, Any]], schema: dict[str, Any] | None, purpose: str) -> str:
        cfg = getattr(self.transport, "config", None)
        payload = {
            "cache_version": 1,
            "provider": getattr(cfg, "provider", type(self.transport).__name__),
            "model": getattr(cfg, "model", getattr(self.transport, "model", "")),
            "base_url": getattr(cfg, "base_url", ""),
            "temperature": getattr(cfg, "temperature", None),
            "max_tokens": getattr(cfg, "max_tokens", None),
            "response_format": getattr(cfg, "response_format", None),
            "messages": messages,
            "schema": schema,
            "purpose": purpose,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _log(self, row: dict[str, Any]) -> None:
        self.usage_log.parent.mkdir(parents=True, exist_ok=True)
        row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **row}
        with self.usage_log.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def complete(self, messages: list[dict[str, Any]], schema: dict[str, Any] | None = None, purpose: str = "draft") -> LLMResult:
        key = self._key(messages, schema, purpose)
        cache_file = self.cache_dir / f"{key}.json"
        if self.use_cache and cache_file.is_file():
            try:
                saved = read_json(cache_file)
                self._log({
                    "stage": purpose,
                    "cache_hit": True,
                    "cache_key": key[:16],
                    "model": saved.get("model", ""),
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "source_total_tokens": saved.get("total_tokens", 0),
                })
                return LLMResult(
                    text=saved["text"], model=saved.get("model", ""), cached=True
                )
            except (OSError, ValueError, KeyError, TypeError):
                # Corrupt cache entry is treated as a miss and replaced atomically.
                pass

        start = time.monotonic()
        result = self.transport.complete(messages, schema=schema, purpose=purpose)
        latency_ms = int((time.monotonic() - start) * 1000)
        if self.use_cache:
            atomic_write_json(cache_file, {
                "text": result.text,
                "model": result.model,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "total_tokens": result.total_tokens,
                "purpose": purpose,
            })
        self._log({
            "stage": purpose,
            "cache_hit": False,
            "cache_key": key[:16],
            "model": result.model,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "total_tokens": result.total_tokens,
            "latency_ms": latency_ms,
        })
        return result
