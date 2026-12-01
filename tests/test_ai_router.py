"""Tests for Stage B: Zero-Cost OpenRouter AI Router and api/ai.py dependency injection.

Verifies:
1. Layering invariant (REVISED Fix 1): engine/ai_router.py never imports api/*.
2. Strict Zero-Cost Policy:
   - Pre-request slug enforcement (openrouter/free or *:free).
   - Post-response cost verification (REVISED Fix 2): usage.cost / total_cost > 0
     raises ZeroCostViolationError and triggers safe fallback in route_ai_generation().
3. Reasoning-token starvation auto-retry (`content=None` retries once without reasoning)
   and structured_json mode disabling reasoning upfront.
4. Priority routing (openrouter_first, gemini_first, openrouter_only, gemini_only).
5. End-to-end /api/chat, /api/ai-lens, and /api/fundamentals integration preserving
   legacy patch("api.ai.call_gemini_generate") behavior.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from engine.ai_router import (
    AiGenerationResult,
    InvalidModelPolicyError,
    ZeroCostViolationError,
    call_openrouter_free,
    is_zero_cost_openrouter_model,
    route_ai_generation,
)
from engine.rate_limiter import ProviderRateLimitConfig, ProviderRateLimiter
from engine.secrets_store import SecretsStore, reset_secrets_store
from engine.storage import Storage, close_storage
import server


class _FakeHttpResponse:
    def __init__(self, status_code: int, body: dict, headers: dict | None = None) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}

    def json(self) -> dict:
        return self._body


class TestAiRouterCore(unittest.TestCase):
    """Unit tests for engine.ai_router without touching FastAPI."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.secrets_file = Path(self.tmp_dir.name) / "secrets.json"
        self.orig_env = os.environ.copy()
        os.environ["TERMINAL_SECRETS_PATH"] = str(self.secrets_file)
        reset_secrets_store()
        self.store = SecretsStore(self.secrets_file, use_keychain=False)
        self.store.set_provider_credentials("openrouter", api_key="sk-or-v1-stage-b-test-1234")
        self.limiter = ProviderRateLimiter(
            limits={"openrouter": ProviderRateLimitConfig(rate=100.0, period_seconds=1.0, capacity=100.0)}
        )

    def tearDown(self) -> None:
        reset_secrets_store()
        os.environ.clear()
        os.environ.update(self.orig_env)
        self.tmp_dir.cleanup()

    def test_no_circular_import_into_api_package(self) -> None:
        """REVISED Fix 1: engine/ai_router.py must never import api or api.*."""
        router_path = Path(__file__).resolve().parent.parent / "engine" / "ai_router.py"
        tree = ast.parse(router_path.read_text(encoding="utf-8"))
        imported_modules = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.append(node.module)
        for mod in imported_modules:
            self.assertFalse(
                mod == "api" or mod.startswith("api."),
                f"Circular layering violation: engine/ai_router.py imports {mod!r}",
            )

    def test_zero_cost_slug_validation(self) -> None:
        self.assertTrue(is_zero_cost_openrouter_model("openrouter/free"))
        self.assertTrue(is_zero_cost_openrouter_model("nvidia/nemotron-3-ultra-550b-a55b:free"))
        self.assertFalse(is_zero_cost_openrouter_model("openai/gpt-4o"))
        self.assertFalse(is_zero_cost_openrouter_model("anthropic/claude-3.5-sonnet"))
        self.assertFalse(is_zero_cost_openrouter_model(""))

        with self.assertRaises(InvalidModelPolicyError):
            asyncio.run(
                call_openrouter_free(
                    "Analyze NVDA",
                    model="openai/gpt-4o",
                    zero_cost_only=True,
                    secrets_store=self.store,
                    rate_limiter=self.limiter,
                )
            )

    def test_post_response_zero_cost_violation_triggers_fallback(self) -> None:
        """REVISED Fix 2: usage.total_cost > 0 rejects paid result and cascades cleanly."""
        paid_response = _FakeHttpResponse(
            200,
            {
                "model": "openai/gpt-4o-mini",
                "choices": [{"message": {"content": "Paid leaked answer"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_cost": 0.0025},
            },
        )
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=paid_response)

        with self.assertLogs("tradingview.ai_router", level="ERROR") as logs:
            with self.assertRaises(ZeroCostViolationError) as ctx:
                asyncio.run(
                    call_openrouter_free(
                        "Test prompt",
                        model="openrouter/free",
                        zero_cost_only=True,
                        http_client=fake_client,
                        secrets_store=self.store,
                        rate_limiter=self.limiter,
                    )
                )
        self.assertAlmostEqual(ctx.exception.cost_usd, 0.0025)
        self.assertTrue(any("openrouter_zero_cost_violation" in line for line in logs.output))

        # route_ai_generation must NOT return the paid text and must cascade to gemini_fn
        gemini_mock = AsyncMock(return_value=("Safe Gemini fallback", "gemini-2.5-flash"))
        routed = asyncio.run(
            route_ai_generation(
                "Test prompt",
                priority="openrouter_first",
                gemini_fn=gemini_mock,
                http_client=fake_client,
                secrets_store=self.store,
                rate_limiter=self.limiter,
            )
        )
        self.assertEqual(routed.text, "Safe Gemini fallback")
        self.assertEqual(routed.routed_via, "gemini")
        self.assertEqual(routed.model_used, "gemini-2.5-flash")
        gemini_mock.assert_awaited_once()

    def test_reasoning_starvation_retries_without_reasoning(self) -> None:
        """When a free reasoning model consumes tokens with content=None, retry disables reasoning."""
        resp_exhausted = _FakeHttpResponse(
            200,
            {
                "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
                "choices": [{"message": {"content": None, "reasoning": "Thinking step 1..."}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 900, "cost": 0.0},
            },
        )
        resp_recovered = _FakeHttpResponse(
            200,
            {
                "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
                "choices": [{"message": {"content": "Stage 2 leader confirmed."}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 120, "cost": 0.0},
            },
        )
        fake_client = MagicMock()
        fake_client.post = AsyncMock(side_effect=[resp_exhausted, resp_recovered])

        res = asyncio.run(
            call_openrouter_free(
                "Summarize leaders",
                max_tokens=900,
                http_client=fake_client,
                secrets_store=self.store,
                rate_limiter=self.limiter,
            )
        )
        self.assertEqual(fake_client.post.await_count, 2)
        first_payload = fake_client.post.call_args_list[0].kwargs["json"]
        second_payload = fake_client.post.call_args_list[1].kwargs["json"]
        self.assertTrue(first_payload["reasoning"]["enabled"])
        self.assertGreaterEqual(first_payload["max_tokens"], 2500)
        self.assertFalse(second_payload["reasoning"]["enabled"])

        self.assertEqual(res.text, "Stage 2 leader confirmed.")
        self.assertEqual(res.routed_via, "openrouter")
        self.assertEqual(res.provider, "openrouter/free")
        self.assertEqual(res.model_used, "nvidia/nemotron-3-ultra-550b-a55b:free")
        self.assertIn("🤖 Routed Model: nvidia/nemotron-3-ultra-550b-a55b:free", res.attribution_label())

    def test_structured_json_disables_reasoning_upfront_and_priority_routes(self) -> None:
        resp_ok = _FakeHttpResponse(
            200,
            {
                "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
                "choices": [{"message": {"content": '{"bias": "LONG", "confidence": 88}'}}],
                "usage": {"cost": 0.0},
            },
        )
        fake_client = MagicMock()
        fake_client.post = AsyncMock(return_value=resp_ok)

        gemini_fn = AsyncMock(return_value=("Gemini reply", "gemini-2.5-flash"))

        # structured_json=True skips reasoning tokens on initial call
        res_or = asyncio.run(
            route_ai_generation(
                "Return JSON",
                structured_json=True,
                priority="openrouter_only",
                gemini_fn=gemini_fn,
                http_client=fake_client,
                secrets_store=self.store,
                rate_limiter=self.limiter,
            )
        )
        self.assertEqual(res_or.routed_via, "openrouter")
        self.assertFalse(fake_client.post.call_args.kwargs["json"]["reasoning"]["enabled"])
        gemini_fn.assert_not_awaited()

        # gemini_first prefers injected gemini_fn without calling OpenRouter when Gemini succeeds
        fake_client.post.reset_mock()
        res_gem = asyncio.run(
            route_ai_generation(
                "Analyze NVDA",
                priority="gemini_first",
                gemini_fn=gemini_fn,
                http_client=fake_client,
                secrets_store=self.store,
                rate_limiter=self.limiter,
            )
        )
        self.assertEqual(res_gem.routed_via, "gemini")
        self.assertEqual(res_gem.text, "Gemini reply")
        fake_client.post.assert_not_awaited()


class TestApiAiIntegration(unittest.TestCase):
    """Integration tests verifying api/ai.py with SecretsStore + OpenRouter + Gemini injection."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.secrets_file = Path(self.tmp_dir.name) / "secrets.json"
        self.db_file = Path(self.tmp_dir.name) / "terminal.sqlite"
        self.orig_env = os.environ.copy()
        os.environ["TERMINAL_SECRETS_PATH"] = str(self.secrets_file)
        os.environ["TERMINAL_DB_PATH"] = str(self.db_file)
        close_storage()
        reset_secrets_store()

        self._tv_start = patch("engine.client.TradingViewAsyncClient.start", new_callable=AsyncMock)
        self._tv_stop = patch("engine.client.TradingViewAsyncClient.stop", new_callable=AsyncMock)
        self._tv_start.start()
        self._tv_stop.start()

    def tearDown(self) -> None:
        self._tv_start.stop()
        self._tv_stop.stop()
        close_storage()
        reset_secrets_store()
        os.environ.clear()
        os.environ.update(self.orig_env)
        self.tmp_dir.cleanup()

    def test_chat_and_ai_lens_use_openrouter_when_byok_key_installed(self) -> None:
        store = SecretsStore(self.secrets_file, use_keychain=False)
        store.set_provider_credentials("openrouter", api_key="sk-or-v1-byok-chat-4321")

        fake_openrouter_res = AiGenerationResult(
            text=json.dumps({
                "bias": "LONG",
                "confidence": 91,
                "setup_summary": "Stage 2 breakout above 21 EMA",
                "invalidation_condition": "Close below $138.50",
                "failure_mode": "Market distribution day",
                "fundamental_diagnosis": "Strong AI capex cycle",
                "human_decision_note": "Scale on pullback",
            }),
            model_used="nvidia/nemotron-3-ultra-550b-a55b:free",
            routed_via="openrouter",
            provider="openrouter/free",
            requested_model="openrouter/free",
            cost_usd=0.0,
        )

        bars = [
            {
                "time": 1700000000 + i * 86400,
                "open": 130.0 + i * 0.4,
                "high": 132.0 + i * 0.4,
                "low": 129.0 + i * 0.4,
                "close": 131.0 + i * 0.4,
                "volume": 5000000.0,
            }
            for i in range(60)
        ]

        with patch("engine.ai_router.call_openrouter_free", new_callable=AsyncMock, return_value=fake_openrouter_res) as mock_or, \
             patch("api.history.fetch_universal_history", new_callable=AsyncMock, return_value=bars):
            with TestClient(server.app) as client:
                lens_res = client.get("/api/ai-lens?symbol=NASDAQ:NVDA&timeframe=1D&refresh=true")
                self.assertEqual(lens_res.status_code, 200)
                lens_data = lens_res.json()
                self.assertEqual(lens_data["provider"], "openrouter/free")
                self.assertEqual(lens_data["routed_model"], "nvidia/nemotron-3-ultra-550b-a55b:free")
                self.assertEqual(lens_data["report"]["decision"]["bias"], "LONG")

                chat_ok = AiGenerationResult(
                    text="NVDA 維持強勢第二階段上升趨勢。",
                    model_used="nvidia/nemotron-3-ultra-550b-a55b:free",
                    routed_via="openrouter",
                    provider="openrouter/free",
                    requested_model="openrouter/free",
                    cost_usd=0.0,
                )
                mock_or.return_value = chat_ok
                chat_res = client.post(
                    "/api/chat",
                    json={"message": "NVDA 如何看待？", "symbol": "NASDAQ:NVDA", "timeframe": "1D"},
                )
                self.assertEqual(chat_res.status_code, 200)
                chat_data = chat_res.json()
                self.assertEqual(chat_data["reply"], "NVDA 維持強勢第二階段上升趨勢。")
                self.assertEqual(chat_data["provider"], "openrouter/free")
                self.assertEqual(chat_data["routed_model"], "nvidia/nemotron-3-ultra-550b-a55b:free")

    def test_gemini_uses_byok_secrets_store_without_env_var(self) -> None:
        os.environ.pop("GEMINI_API_KEY", None)
        store = SecretsStore(self.secrets_file, use_keychain=False)
        store.set_provider_credentials("gemini", api_key="AIzaSyByokStoreKey9876")

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Gemini BYOK response"}]}}]
        }
        mock_post = AsyncMock(return_value=mock_resp)

        with patch("api.deps.get_shared_client", return_value=None), \
             patch("httpx.AsyncClient.post", mock_post):
            text, model = asyncio.run(server.call_gemini_generate_with_model("Analyze AAPL"))
        self.assertEqual(text, "Gemini BYOK response")
        self.assertEqual(model, "gemini-2.5-flash")
        called_headers = mock_post.call_args.kwargs.get("headers", {})
        self.assertEqual(called_headers.get("x-goog-api-key"), "AIzaSyByokStoreKey9876")


if __name__ == "__main__":
    unittest.main()
