"""Unit tests for Stage A foundation: SecretsStore, ProviderRateLimiter, and provider_cache.

Verifies:
1. SecretsStore provider registry (including APCA_API_KEY_ID / APCA_API_SECRET_KEY mapping).
2. Strict zero-leakage: no plaintext in status dicts, exceptions, logs, or subprocess argv.
3. 0600 file permissions, TERMINAL_SECRETS_PATH isolation, and file > env resolution order.
4. PyObjC Security.framework adapter path vs. disabled Keychain CLI fallback.
5. Token bucket refill, daily quota reset at local 00:00, Retry-After & exponential circuit breaker.
6. SQLite provider_cache CRUD, TTL expiration, and selective invalidation.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from engine.rate_limiter import (
    DEFAULT_PROVIDER_LIMITS,
    ProviderRateLimitConfig,
    ProviderRateLimiter,
    RateLimitExceededError,
    parse_retry_after,
)
from engine.secrets_store import (
    SUPPORTED_PROVIDERS,
    SecretsStore,
    get_secrets_store,
    mask_key,
    reset_secrets_store,
)
from engine.storage import Storage


class _FakeSecModule:
    """Minimal in-memory mock of PyObjC Security.framework constants and functions."""

    kSecClass = "class"
    kSecClassGenericPassword = "genp"
    kSecAttrService = "svce"
    kSecAttrAccount = "acct"
    kSecReturnData = "r_Data"
    kSecMatchLimit = "m_Limit"
    kSecMatchLimitOne = "m_One"
    kSecValueData = "v_Data"

    def __init__(self) -> None:
        self._items = {}

    def SecItemCopyMatching(self, query, _res):
        key = (query[self.kSecAttrService], query[self.kSecAttrAccount])
        if key not in self._items:
            return (-25300, None)  # errSecItemNotFound
        data = self._items[key] if query.get(self.kSecReturnData) else None
        return (0, data)

    def SecItemAdd(self, query, _res):
        key = (query[self.kSecAttrService], query[self.kSecAttrAccount])
        if key in self._items:
            return -25299  # errSecDuplicateItem
        self._items[key] = bytes(query[self.kSecValueData])
        return 0

    def SecItemUpdate(self, query, attrs):
        key = (query[self.kSecAttrService], query[self.kSecAttrAccount])
        if key not in self._items:
            return -25300
        self._items[key] = bytes(attrs[self.kSecValueData])
        return 0

    def SecItemDelete(self, query):
        key = (query[self.kSecAttrService], query[self.kSecAttrAccount])
        if key in self._items:
            self._items.pop(key)
            return 0
        return -25300


class TestSecretsStore(unittest.TestCase):
    """Test suite for engine.secrets_store."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.secrets_file = Path(self.tmp_dir.name) / "isolated_secrets.json"
        self.orig_env = os.environ.copy()
        os.environ["TERMINAL_SECRETS_PATH"] = str(self.secrets_file)
        reset_secrets_store()

    def tearDown(self) -> None:
        reset_secrets_store()
        os.environ.clear()
        os.environ.update(self.orig_env)
        self.tmp_dir.cleanup()

    def test_supported_providers_and_alpaca_canonical_env_names(self) -> None:
        expected = {
            "openrouter",
            "gemini",
            "finnhub",
            "fmp",
            "alphavantage",
            "alpaca",
            "polygon",
            "sec_edgar",
        }
        self.assertEqual(set(SUPPORTED_PROVIDERS.keys()), expected)
        self.assertEqual(SUPPORTED_PROVIDERS["alpaca"].api_key_envs[0], "APCA_API_KEY_ID")
        self.assertEqual(SUPPORTED_PROVIDERS["alpaca"].api_secret_envs[0], "APCA_API_SECRET_KEY")

    def test_mask_key_rules(self) -> None:
        self.assertEqual(mask_key(""), "")
        self.assertEqual(mask_key("   "), "")
        self.assertEqual(mask_key("ab"), "**")
        self.assertEqual(mask_key("abcd"), "****")
        self.assertEqual(mask_key("abcde"), "****bcde")
        self.assertEqual(mask_key("sk-or-v1-secret9876"), "****9876")

    def test_file_permissions_isolation_and_resolution_priority(self) -> None:
        os.environ["OPENROUTER_API_KEY"] = "sk-or-v1-env-key-1111"
        os.environ["APCA_API_KEY_ID"] = "PKENVKEY1234"
        os.environ["APCA_API_SECRET_KEY"] = "SECENVKEY5678"

        store = get_secrets_store()
        self.assertEqual(store.secrets_path, self.secrets_file.resolve())
        self.assertEqual(store.storage_backend, "file")

        # Fallback resolves from env when file does not exist yet
        self.assertEqual(store.get_secret("openrouter"), "sk-or-v1-env-key-1111")
        self.assertEqual(store.get_secret_pair("alpaca"), ("PKENVKEY1234", "SECENVKEY5678"))
        env_status = store.get_provider_status("openrouter")
        self.assertTrue(env_status["configured"])
        self.assertEqual(env_status["source"], "env")
        self.assertEqual(env_status["keyLast4"], "1111")

        # Writing to isolated file overrides env and sets 0600 permissions
        status = store.set_provider_credentials("openrouter", api_key="sk-or-v1-file-key-9999")
        self.assertEqual(status["source"], "file")
        self.assertEqual(status["keyLast4"], "9999")
        self.assertTrue(self.secrets_file.exists())
        mode = stat.S_IMODE(self.secrets_file.stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(store.get_secret("openrouter"), "sk-or-v1-file-key-9999")

        # Status & repr never expose plaintext secret
        serialized = json.dumps(store.list_provider_statuses())
        self.assertNotIn("sk-or-v1-file-key-9999", serialized)
        self.assertNotIn("sk-or-v1-env-key-1111", serialized)
        self.assertNotIn("SECENVKEY5678", serialized)
        self.assertNotIn("sk-or-v1-file-key-9999", repr(store))

        # Deleting removes stored file entry and cleanly falls back to env
        self.assertTrue(store.delete_provider_credentials("openrouter"))
        self.assertFalse(store.delete_provider_credentials("openrouter"))
        self.assertEqual(store.get_secret("openrouter"), "sk-or-v1-env-key-1111")
        self.assertEqual(store.get_provider_status("openrouter")["source"], "env")

    def test_no_secret_in_subprocess_argv_or_logs(self) -> None:
        secret_val = "sk-or-v1-ultra-sensitive-4321"
        alpaca_sec = "alpaca-ultra-secret-8765"

        with patch("subprocess.run") as mock_run, patch("subprocess.Popen") as mock_popen:
            store = SecretsStore(self.secrets_file, use_keychain=False)
            with self.assertLogs("tradingview.secrets", level=logging.INFO) as log_cap:
                store.set_provider_credentials("openrouter", api_key=secret_val)
                store.set_provider_credentials("alpaca", api_key="PKALPHA0001", api_secret=alpaca_sec)
                store.record_test_result("openrouter", ok=True, tested_at=1700000100)
                store.get_provider_status("openrouter")

            # Ensure `/usr/bin/security` CLI was never invoked at all (zero argv exposure)
            mock_run.assert_not_called()
            mock_popen.assert_not_called()

            all_logs = "\n".join(log_cap.output)
            self.assertNotIn(secret_val, all_logs)
            self.assertNotIn(alpaca_sec, all_logs)
            self.assertNotIn("PKALPHA0001", all_logs)

        # iter_active_secret_values returns secrets silently without printing or logging
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            active = set(store.iter_active_secret_values())
        self.assertIn(secret_val, active)
        self.assertIn(alpaca_sec, active)
        self.assertEqual(stdout_buf.getvalue(), "")
        self.assertEqual(stderr_buf.getvalue(), "")

    def test_pyobjc_keychain_backend_does_not_leak_to_file_or_subprocess(self) -> None:
        from engine.secrets_store import _PyObjCKeychainBackend

        fake_sec = _FakeSecModule()
        backend = _PyObjCKeychainBackend(fake_sec)
        store = SecretsStore(self.secrets_file, keychain_backend=backend)
        self.assertEqual(store.storage_backend, "keychain")

        secret_val = "fmp-keychain-secret-2468"
        with patch("subprocess.run") as mock_run:
            status = store.set_provider_credentials("fmp", api_key=secret_val)
            mock_run.assert_not_called()

        self.assertEqual(status["source"], "keychain")
        self.assertEqual(status["keyLast4"], "2468")
        self.assertEqual(store.get_secret("fmp"), secret_val)

        # Plaintext must not be duplicated in secrets.json when Keychain succeeds
        file_text = self.secrets_file.read_text(encoding="utf-8")
        self.assertNotIn(secret_val, file_text)

        self.assertTrue(store.delete_provider_credentials("fmp"))
        self.assertIsNone(store.get_secret("fmp"))

    def test_control_chars_rejected_without_leaking_payload(self) -> None:
        store = SecretsStore(self.secrets_file, use_keychain=False)
        bad_secret = "sk-or-v1-bad\r\nX-Injected: true"
        with self.assertRaises(ValueError) as ctx:
            store.set_provider_credentials("openrouter", api_key=bad_secret)
        self.assertNotIn("sk-or-v1-bad", str(ctx.exception))


class TestProviderRateLimiter(unittest.TestCase):
    """Test suite for engine.rate_limiter."""

    def test_default_limits_present_and_overridable(self) -> None:
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["sec_edgar"].rate, 8.0)
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["sec_edgar"].period_seconds, 1.0)
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["finnhub"].rate, 50.0)
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["finnhub"].period_seconds, 60.0)
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["fmp"].daily_limit, 220)
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["alphavantage"].rate, 4.0)
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["alphavantage"].daily_limit, 22)
        self.assertEqual(DEFAULT_PROVIDER_LIMITS["openrouter"].rate, 18.0)

        limiter = ProviderRateLimiter()
        limiter.configure_provider("fmp", ProviderRateLimitConfig(daily_limit=5))
        self.assertEqual(limiter.get_config("fmp").daily_limit, 5)

    def test_token_bucket_refill_and_nonblocking_rejection(self) -> None:
        now_mono = [100.0]
        limiter = ProviderRateLimiter(
            limits={"sec_edgar": ProviderRateLimitConfig(rate=2.0, period_seconds=1.0, capacity=2.0)},
            monotonic_fn=lambda: now_mono[0],
        )

        d1 = limiter.try_acquire("sec_edgar")
        d2 = limiter.try_acquire("sec_edgar")
        d3 = limiter.try_acquire("sec_edgar")
        self.assertTrue(d1.allowed)
        self.assertTrue(d2.allowed)
        self.assertFalse(d3.allowed)
        self.assertEqual(d3.reason, "token_bucket_exhausted")
        self.assertGreater(d3.retry_after_seconds, 0.0)

        # Advance 0.5s -> 1 token refills cleanly
        now_mono[0] += 0.5
        d4 = limiter.try_acquire("sec_edgar")
        self.assertTrue(d4.allowed)

        # Async acquire can raise RateLimitExceededError without blocking caller
        with self.assertRaises(RateLimitExceededError) as ctx:
            asyncio.run(limiter.acquire("sec_edgar", wait=False, raise_on_limit=True))
        self.assertEqual(ctx.exception.provider, "sec_edgar")
        self.assertEqual(ctx.exception.reason, "token_bucket_exhausted")

    def test_daily_quota_resets_at_local_midnight(self) -> None:
        tz = timezone(timedelta(hours=8))
        current_dt = [datetime(2026, 12, 1, 23, 59, 55, tzinfo=tz)]
        limiter = ProviderRateLimiter(
            limits={"alphavantage": ProviderRateLimitConfig(rate=10.0, period_seconds=1.0, daily_limit=2)},
            local_now_fn=lambda: current_dt[0],
        )

        self.assertTrue(limiter.try_acquire("alphavantage").allowed)
        self.assertTrue(limiter.try_acquire("alphavantage").allowed)
        exhausted = limiter.try_acquire("alphavantage")
        self.assertFalse(exhausted.allowed)
        self.assertEqual(exhausted.reason, "daily_quota_exceeded")
        self.assertEqual(exhausted.remaining_daily, 0)
        self.assertGreaterEqual(exhausted.retry_after_seconds, 4.0)

        # Even wait=True does not stall waiting for midnight
        res_skip = asyncio.run(
            limiter.acquire("alphavantage", wait=True, max_wait_seconds=1.0, raise_on_limit=False)
        )
        self.assertFalse(res_skip.allowed)
        self.assertEqual(res_skip.reason, "daily_quota_exceeded")

        # Cross local 00:00 -> daily quota automatically resets to full capacity
        current_dt[0] = datetime(2026, 12, 2, 0, 0, 1, tzinfo=tz)
        after_midnight = limiter.try_acquire("alphavantage")
        self.assertTrue(after_midnight.allowed)
        self.assertEqual(after_midnight.remaining_daily, 1)

    def test_circuit_breaker_retry_after_and_exponential_backoff(self) -> None:
        now_mono = [500.0]
        now_wall = [1700000000.0]
        limiter = ProviderRateLimiter(
            limits={
                "finnhub": ProviderRateLimitConfig(
                    rate=50.0,
                    period_seconds=60.0,
                    backoff_base_seconds=30.0,
                    backoff_max_seconds=300.0,
                )
            },
            monotonic_fn=lambda: now_mono[0],
            wall_time_fn=lambda: now_wall[0],
        )

        # Without Retry-After: exponential backoff starts at 30s, then 60s
        cd1 = limiter.record_failure("finnhub", status_code=429)
        self.assertEqual(cd1, 30.0)
        denied = limiter.try_acquire("finnhub")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, "circuit_open")

        now_mono[0] += 30.1
        cd2 = limiter.record_failure("finnhub", status_code=503)
        self.assertEqual(cd2, 60.0)

        # With explicit Retry-After header (numeric)
        now_mono[0] += 61.0
        cd3 = limiter.record_failure("finnhub", status_code=429, retry_after="12")
        self.assertEqual(cd3, 12.0)

        # record_success clears breaker immediately
        limiter.record_success("finnhub")
        self.assertTrue(limiter.try_acquire("finnhub").allowed)
        self.assertFalse(limiter.get_status("finnhub")["circuitOpen"])

        # HTTP-date Retry-After parsing
        future_http_date = "Wed, 15 Nov 2023 22:13:40 GMT"  # 1700086420 if computed cleanly
        parsed = parse_retry_after(future_http_date, now_epoch=1700000000.0)
        self.assertIsNotNone(parsed)
        self.assertGreater(parsed, 0.0)


class TestProviderCacheStorage(unittest.TestCase):
    """Test suite for provider_cache CRUD & TTL handling in engine.storage.Storage."""

    def test_provider_cache_crud_ttl_and_invalidation(self) -> None:
        with Storage(":memory:") as storage:
            # Table and index exist
            cur = storage._conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='provider_cache';")
            self.assertIsNotNone(cur.fetchone())

            self.assertIsNone(storage.get_provider_cache("sec:NVDA:facts"))
            self.assertFalse(storage.set_provider_cache("bad", "sec_edgar", {"x": 1}, ttl_seconds=0))

            ok = storage.set_provider_cache(
                "sec:NVDA:facts",
                "sec_edgar",
                {"revenue_yoy": "94.2%", "cik": "0001045810"},
                ttl_seconds=3600,
                fetched_at=1000,
            )
            self.assertTrue(ok)

            # Before expiration
            hit = storage.get_provider_cache("sec:NVDA:facts", now=2000)
            self.assertIsNotNone(hit)
            self.assertEqual(hit["provider"], "sec_edgar")
            self.assertEqual(hit["payload"]["cik"], "0001045810")
            self.assertEqual(hit["expires_at"], 4600)
            self.assertFalse(hit["expired"])

            # At/after expiration
            self.assertIsNone(storage.get_provider_cache("sec:NVDA:facts", now=4600))
            stale = storage.get_provider_cache("sec:NVDA:facts", include_expired=True, now=4600)
            self.assertIsNotNone(stale)
            self.assertTrue(stale["expired"])

            # Additional row from another provider
            storage.set_provider_cache(
                "finnhub:AAPL:metric",
                "finnhub",
                {"pe": 32.1},
                ttl_seconds=10000,
                fetched_at=1000,
            )

            # Selective expired invalidation removes sec row only
            deleted_exp = storage.invalidate_provider_cache(expired_only=True, now=5000)
            self.assertEqual(deleted_exp, 1)
            self.assertIsNone(storage.get_provider_cache("sec:NVDA:facts", include_expired=True, now=5000))
            self.assertIsNotNone(storage.get_provider_cache("finnhub:AAPL:metric", now=5000))

            # Invalidate by provider
            deleted_prov = storage.invalidate_provider_cache(provider="finnhub")
            self.assertEqual(deleted_prov, 1)
            self.assertIsNone(storage.get_provider_cache("finnhub:AAPL:metric", now=5000))

        # Closed storage guard
        with self.assertRaises(RuntimeError):
            storage.get_provider_cache("finnhub:AAPL:metric")
        with self.assertRaises(RuntimeError):
            storage.set_provider_cache("k", "finnhub", {"a": 1}, ttl_seconds=60)
        with self.assertRaises(RuntimeError):
            storage.invalidate_provider_cache(provider="finnhub")


class TestIntegrationsRestEndpointsAndRedaction(unittest.TestCase):
    """Stage D1 tests for /api/integrations*, /api/analysis/{sym}/intel, /api/macro/regime, and log redaction."""

    def setUp(self) -> None:
        from unittest.mock import AsyncMock, patch
        from engine.storage import close_storage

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
        from engine.storage import close_storage

        self._tv_start.stop()
        self._tv_stop.stop()
        close_storage()
        reset_secrets_store()
        os.environ.clear()
        os.environ.update(self.orig_env)
        self.tmp_dir.cleanup()

    def test_integrations_crud_masking_and_unified_error_envelopes(self) -> None:
        from fastapi.testclient import TestClient
        import server

        secret_openrouter = "sk-or-v1-d1-endpoint-secret-9876"
        with TestClient(server.app) as client:
            # 1. GET /api/integrations returns all providers without exposing plaintext
            list_res = client.get("/api/integrations")
            self.assertEqual(list_res.status_code, 200)
            list_data = list_res.json()
            self.assertEqual(list_data["status"], "ok")
            self.assertIn("aiRouting", list_data)
            self.assertEqual(len(list_data["providers"]), len(SUPPORTED_PROVIDERS))

            # 2. PUT unsupported provider -> 404 unified error envelope
            bad_prov = client.put("/api/integrations/unknown_vendor", json={"apiKey": "abc123"})
            self.assertEqual(bad_prov.status_code, 404)
            self.assertEqual(bad_prov.json()["error"]["code"], "UNSUPPORTED_PROVIDER")

            # 3. PUT control-char key -> 422 without echoing key
            bad_val = client.put("/api/integrations/openrouter", json={"apiKey": "sk-or-v1-bad\r\nleak"})
            self.assertEqual(bad_val.status_code, 422)
            self.assertEqual(bad_val.json()["error"]["code"], "VALIDATION_ERROR")
            self.assertNotIn("sk-or-v1-bad", bad_val.text)

            # 4. PUT valid BYOK keys (openrouter + alpaca + polygon)
            put_res = client.put("/api/integrations/openrouter", json={"apiKey": secret_openrouter})
            self.assertEqual(put_res.status_code, 200)
            prov_obj = put_res.json()["provider"]
            self.assertTrue(prov_obj["configured"])
            self.assertEqual(prov_obj["keyLast4"], "9876")
            self.assertEqual(prov_obj["source"], "file")
            self.assertNotIn(secret_openrouter, put_res.text)

            put_alp = client.put(
                "/api/integrations/alpaca",
                json={"apiKey": "PKD1TEST1234", "apiSecret": "SECD1TEST5678"},
            )
            self.assertEqual(put_alp.status_code, 200)
            self.assertTrue(put_alp.json()["provider"]["hasSecret"])

            # Verify live PolygonDataProvider / AlpacaDataProvider reflect installed SecretsStore without restart
            from engine.providers import AlpacaDataProvider, PolygonDataProvider
            client.put("/api/integrations/polygon", json={"apiKey": "POLYD1KEY4444"})
            poly = PolygonDataProvider()
            alp = AlpacaDataProvider()
            self.assertEqual(poly.api_key, "POLYD1KEY4444")
            self.assertEqual(alp.key_id, "PKD1TEST1234")
            self.assertEqual(alp.secret_key, "SECD1TEST5678")

            # 5. PUT /api/integrations/ai-routing rejects paid slug under zeroCostOnly=True
            bad_route = client.put(
                "/api/integrations/ai-routing",
                json={"priority": "openrouter_first", "openrouterModel": "openai/gpt-4o", "zeroCostOnly": True},
            )
            self.assertEqual(bad_route.status_code, 422)
            self.assertEqual(bad_route.json()["error"]["code"], "INVALID_MODEL_POLICY")

            ok_route = client.put(
                "/api/integrations/ai-routing",
                json={"priority": "gemini_first", "openrouterModel": "nvidia/nemotron-3-ultra-550b-a55b:free", "zeroCostOnly": True},
            )
            self.assertEqual(ok_route.status_code, 200)
            self.assertEqual(ok_route.json()["aiRouting"]["priority"], "gemini_first")

            # 6. DELETE /api/integrations/openrouter removes stored secret cleanly
            del_res = client.delete("/api/integrations/openrouter")
            self.assertEqual(del_res.status_code, 200)
            self.assertTrue(del_res.json()["removed"])

    def test_integrations_test_probe_and_intel_endpoints(self) -> None:
        from unittest.mock import AsyncMock, MagicMock, patch
        from fastapi.testclient import TestClient
        import server
        from engine.ai_router import AiGenerationResult

        os.environ.pop("OPENROUTER_API_KEY", None)
        with TestClient(server.app) as client:
            # Missing key -> 422 MISSING_API_KEY
            miss_res = client.post("/api/integrations/finnhub/test", json={})
            self.assertEqual(miss_res.status_code, 422)
            self.assertEqual(miss_res.json()["error"]["code"], "MISSING_API_KEY")

            # Unsaved OpenRouter candidate probe with zero-cost violation check / success
            fake_or_res = AiGenerationResult(
                text="OK",
                model_used="nvidia/nemotron-3-ultra-550b-a55b:free",
                routed_via="openrouter",
                provider="openrouter/free",
                requested_model="openrouter/free",
                cost_usd=0.0,
            )
            with patch("api.integrations.call_openrouter_free", new_callable=AsyncMock, return_value=fake_or_res):
                probe_res = client.post(
                    "/api/integrations/openrouter/test",
                    json={"apiKey": "sk-or-v1-unsaved-probe-7777"},
                )
            self.assertEqual(probe_res.status_code, 200)
            probe_data = probe_res.json()
            self.assertTrue(probe_data["ok"])
            self.assertEqual(probe_data["routedModel"], "nvidia/nemotron-3-ultra-550b-a55b:free")
            # Unsaved key must not persist to store
            self.assertNotEqual(get_secrets_store().get_secret("openrouter"), "sk-or-v1-unsaved-probe-7777")

            # Invalid symbol on /api/analysis/{symbol}/intel -> 400 INVALID_SYMBOL
            bad_sym = client.get("/api/analysis/BAD!!SYMBOL/intel")
            self.assertEqual(bad_sym.status_code, 400)
            self.assertEqual(bad_sym.json()["error"]["code"], "INVALID_SYMBOL")

            # Valid intel & macro endpoints delegate cleanly
            with patch(
                "api.integrations.assemble_symbol_free_intel",
                new_callable=AsyncMock,
                return_value={
                    "symbol": "NASDAQ:NVDA",
                    "updated_at": 1700000000,
                    "latency_ms": 15,
                    "degraded": False,
                    "errors": {},
                    "sources": {"sec_edgar": {"status": "ok"}},
                    "macro": {"status": "ok", "dgs10": 4.2},
                    "shortVolume": {"status": "ok", "short_ratio": 0.41},
                    "secFundamentals": {"status": "ok"},
                    "optionsFlow": {"status": "ok"},
                    "providerInsights": {"finnhub": {"status": "not_configured"}},
                },
            ):
                intel_res = client.get("/api/analysis/NVDA/intel")
            self.assertEqual(intel_res.status_code, 200)
            self.assertEqual(intel_res.json()["symbol"], "NASDAQ:NVDA")
            self.assertEqual(intel_res.json()["shortVolume"]["short_ratio"], 0.41)

            with patch(
                "api.integrations.fetch_fred_macro_regime",
                new_callable=AsyncMock,
                return_value={"provider": "fred", "status": "ok", "dgs10": 4.25, "t10y2y": 0.15, "hy_oas": 3.1, "degraded": False, "errors": {}},
            ):
                macro_res = client.get("/api/macro/regime")
            self.assertEqual(macro_res.status_code, 200)
            self.assertAlmostEqual(macro_res.json()["dgs10"], 4.25)

    def test_log_redaction_strips_api_keys_and_bearer_tokens(self) -> None:
        from api.bootstrap import RedactTokenFilter

        store = SecretsStore(self.secrets_file, use_keychain=False)
        store.set_provider_credentials("finnhub", api_key="custom-finnhub-secret-998877")

        rec = logging.LogRecord(
            name="httpx",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=(
                "GET https://financialmodelingprep.com/stable/quote?apikey=fmpSecret123&token=sess999 "
                "headers Authorization=Bearer superJwtToken sk-or-v1-abcdefghij AIzaSyFakeKey1234567890 "
                "custom=custom-finnhub-secret-998877"
            ),
            args=(),
            exc_info=None,
        )
        RedactTokenFilter().filter(rec)
        self.assertNotIn("fmpSecret123", rec.msg)
        self.assertNotIn("sess999", rec.msg)
        self.assertNotIn("superJwtToken", rec.msg)
        self.assertNotIn("sk-or-v1-abcdefghij", rec.msg)
        self.assertNotIn("AIzaSyFakeKey1234567890", rec.msg)
        self.assertNotIn("custom-finnhub-secret-998877", rec.msg)


if __name__ == "__main__":
    unittest.main()
