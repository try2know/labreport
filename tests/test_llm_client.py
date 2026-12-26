"""Local loopback HTTP tests for LLM transports, cache and token accounting."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from labreport.llm import (
    CachedLLMClient,
    LLMConfig,
    LLMError,
    OllamaClient,
    OpenAICompatibleClient,
    _ollama_messages,
    extract_json,
)


class _MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.requests.append((self.path, body, dict(self.headers)))
        if self.path.startswith("/secret-error"):
            payload = {"error": {"message": f"invalid token {self.server.leak_key}"}}
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if self.path.endswith("/api/chat"):
            payload = {
                "model": body["model"],
                "message": {"role": "assistant", "content": self.server.next_content},
                "prompt_eval_count": 30,
                "eval_count": 15,
            }
        else:
            payload = {
                "model": body["model"],
                "choices": [{"message": {"role": "assistant", "content": self.server.next_content}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            }
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _LoopbackServer:
    def __enter__(self):
        self.server = HTTPServer(("127.0.0.1", 0), _MockHandler)
        self.server.requests = []
        self.requests = self.server.requests
        self.server.next_content = '{"ok": true}'
        self.server.leak_key = "sk-LEAK-SECRET-999"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class LLMClientTests(unittest.TestCase):
    def test_openai_transport_cache_and_zero_new_tokens_on_hit(self) -> None:
        with _LoopbackServer() as srv, tempfile.TemporaryDirectory(prefix="llm_cache_test_") as td:
            secret = "sk-test-API-key-123456"
            with patch.dict(os.environ, {"LR_TEST_KEY": secret}, clear=False):
                cfg = LLMConfig(
                    provider="openai",
                    model="mock-model",
                    base_url=srv.url + "/v1",
                    api_key_env="LR_TEST_KEY",
                    response_format="json_schema",
                )
                client = CachedLLMClient(OpenAICompatibleClient(cfg), td)
                messages = [{"role": "user", "content": "只返回 JSON"}]
                schema = {"type": "object"}
                r1 = client.complete(messages, schema=schema, purpose="section:test")
                r2 = client.complete(messages, schema=schema, purpose="section:test")

                self.assertFalse(r1.cached)
                self.assertEqual(r1.total_tokens, 20)
                self.assertTrue(r2.cached)
                self.assertEqual((r2.prompt_tokens, r2.completion_tokens, r2.total_tokens), (0, 0, 0))
                self.assertEqual(len(srv.requests), 1)
                path, body, headers = srv.requests[0]
                self.assertEqual(path, "/v1/chat/completions")
                self.assertEqual(headers.get("Authorization"), f"Bearer {secret}")
                self.assertEqual(body["response_format"]["type"], "json_schema")

                logs = [json.loads(line) for line in (Path(td) / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual(len(logs), 2)
                self.assertFalse(logs[0]["cache_hit"])
                self.assertTrue(logs[1]["cache_hit"])
                self.assertEqual(logs[1]["total_tokens"], 0)
                self.assertEqual(logs[1]["source_total_tokens"], 20)

                # Secret must never appear in cache files or usage logs.
                for p in Path(td).rglob("*"):
                    if p.is_file():
                        self.assertNotIn(secret.encode(), p.read_bytes())

    def test_ollama_native_schema_and_fenced_json(self) -> None:
        with _LoopbackServer() as srv:
            srv.server.next_content = "```json\n{\"answer\": 42}\n```"
            cfg = LLMConfig(
                provider="ollama",
                model="local-model",
                base_url=srv.url + "/v1",
                response_format="json_schema",
            )
            client = OllamaClient(cfg)
            schema = {"type": "object", "required": ["answer"]}
            result = client.complete([{"role": "user", "content": "give json"}], schema=schema)
            self.assertEqual(extract_json(result.text), {"answer": 42})
            self.assertEqual((result.prompt_tokens, result.completion_tokens, result.total_tokens), (30, 15, 45))
            path, body, _ = srv.requests[0]
            self.assertEqual(path, "/api/chat")  # /v1 suffix normalized for native Ollama API
            self.assertEqual(body["format"], schema)

    def test_multimodal_messages_for_openai_and_ollama(self) -> None:
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "请参考图片写步骤"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
                ],
            }
        ]
        converted = _ollama_messages(messages)
        self.assertEqual(converted[0]["content"], "请参考图片写步骤")
        self.assertEqual(converted[0]["images"], ["QUJD"])

        with _LoopbackServer() as srv:
            cfg = LLMConfig(provider="openai", model="vision-model", base_url=srv.url)
            client = OpenAICompatibleClient(cfg)
            client.complete(messages)
            _, body, _ = srv.requests[0]
            content = body["messages"][0]["content"]
            self.assertIsInstance(content, list)
            self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,QUJD")

    def test_http_auth_error_is_sanitized_and_not_cached(self) -> None:
        with _LoopbackServer() as srv, tempfile.TemporaryDirectory(prefix="llm_err_test_") as td:
            secret = "sk-LEAK-SECRET-999"
            with patch.dict(os.environ, {"LR_TEST_KEY": secret}, clear=False):
                cfg = LLMConfig(
                    provider="openai",
                    model="mock",
                    base_url=srv.url + "/secret-error",
                    api_key_env="LR_TEST_KEY",
                )
                client = CachedLLMClient(OpenAICompatibleClient(cfg), td)
                with self.assertRaises(LLMError) as ctx:
                    client.complete([{"role": "user", "content": "x"}])
                self.assertNotIn(secret, str(ctx.exception))
                self.assertIn("***", str(ctx.exception))
                self.assertEqual(len(srv.requests), 1)
                self.assertFalse((Path(td) / "usage.jsonl").exists())

    def test_extract_json_from_surrounding_text(self) -> None:
        self.assertEqual(extract_json('说明：如下\n{"a": 1, "b": [2, 3]}\n完毕'), {"a": 1, "b": [2, 3]})
        with self.assertRaises(ValueError):
            extract_json("没有 JSON 对象")


if __name__ == "__main__":
    unittest.main()
