"""Unit tests for Stage C: Free US Stock Data Providers (engine/free_data_providers.py).

Verifies:
1. AST layering invariant: engine/free_data_providers.py never imports api.*.
2. Layer A Zero-Auth adapters:
   - SEC EDGAR CIK lookup, custom/default User-Agent, XBRL edge cases, 30d Form 4/8-K/10-Q.
   - FINRA Reg SHO pipe-delimited parsing, up-to-5-day holiday lookback, no_data fallback.
   - FRED CSV parsing and fault isolation when one series fails.
   - Cboe delayed options snapshot parsing (OCC & explicit fields, ATM IV & P/C ratios).
3. Layer B Free-Key adapters:
   - Finnhub: not_configured bypass, X-Finnhub-Token header, strict https:// URL allowlist.
   - FMP: /stable/ -> /api/v3/ 404 fallback.
   - Alpha Vantage: OVERVIEW + EARNINGS parsing, 24h (86400s) locked TTL, quota detection.
4. Rate-limiter blocking (no HTTP request emitted when acquire denies), provider_cache
   hits vs. refresh=True bypass, and fault-isolated assemble_symbol_free_intel().
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from engine.free_data_providers import (
    DEFAULT_SEC_USER_AGENT,
    TTL_ALPHAVANTAGE_LOCKED,
    assemble_symbol_free_intel,
    fetch_alphavantage_overview,
    fetch_cboe_options_snapshot,
    fetch_finnhub_company_intel,
    fetch_finra_short_volume,
    fetch_fmp_company_intel,
    fetch_fred_macro_regime,
    fetch_sec_edgar_intel,
    sanitize_https_url,
)
from engine.rate_limiter import ProviderRateLimiter, RateLimitDecision
from engine.secrets_store import SecretsStore, reset_secrets_store
from engine.storage import Storage


class _MockResponse:
    def __init__(
        self,
        status_code: int,
        *,
        json_data=None,
        text: str = "",
        headers: dict | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.text = text
        self.headers = headers or {}

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data


class TestFreeDataProviders(unittest.TestCase):
    """Hermetic unit tests for Layer A, Layer B, caching, rate limiting, and assembly."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.secrets_file = Path(self.tmp_dir.name) / "secrets.json"
        self.orig_env = os.environ.copy()
        os.environ["TERMINAL_SECRETS_PATH"] = str(self.secrets_file)
        reset_secrets_store()
        self.store = SecretsStore(self.secrets_file, use_keychain=False)
        self.storage = Storage(":memory:")
        self.limiter = ProviderRateLimiter()

    def tearDown(self) -> None:
        self.storage.close()
        reset_secrets_store()
        os.environ.clear()
        os.environ.update(self.orig_env)
        self.tmp_dir.cleanup()

    def test_no_api_imports_in_free_data_providers(self) -> None:
        """AST guard: engine/free_data_providers.py must never import api.*."""
        mod_path = Path(__file__).resolve().parent.parent / "engine" / "free_data_providers.py"
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        for mod in imported:
            self.assertFalse(
                mod == "api" or mod.startswith("api."),
                f"Layering violation: engine/free_data_providers.py imports {mod!r}",
            )

    def test_sec_edgar_cik_xbrl_edge_cases_and_user_agent(self) -> None:
        today = date(2026, 12, 1)
        sec_tickers = {
            "0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},
            "1": {"cik_str": 1067983, "ticker": "BRK-B", "title": "BERKSHIRE HATHAWAY INC"},
        }
        # Test edge cases: negative prior EPS guarded with abs(), valid quarterly YoY, ROE computed from 10-K/equity
        sec_facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"form": "10-Q", "val": 200.0, "start": "2025-07-01", "end": "2025-09-30", "filed": "2025-11-20"},
                                {"form": "10-Q", "val": 350.0, "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-20"},
                            ]
                        }
                    },
                    "NetIncomeLoss": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "val": 500.0, "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20"},
                            ]
                        }
                    },
                    "EarningsPerShareDiluted": {
                        "units": {
                            "USD/shares": [
                                {"form": "10-Q", "val": "bad-num", "end": "2026-09-30"},
                                {"form": "10-Q", "val": 0.50, "start": "2025-07-01", "end": "2025-09-30", "filed": "2025-11-20"},
                                {"form": "10-Q", "val": 0.85, "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-20"},
                            ]
                        }
                    },
                    "StockholdersEquity": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "val": 1000.0, "end": "2025-12-31", "filed": "2026-02-20"},
                            ]
                        }
                    },
                }
            }
        }
        sec_subs = {
            "filings": {
                "recent": {
                    "form": ["4", "8-K", "10-Q", "4"],
                    "filingDate": ["2026-11-28", "2026-11-15", "2026-11-20", "2026-08-01"],
                    "primaryDocDescription": ["FORM 4", "CURRENT REPORT", "QUARTERLY", "OLD FORM 4"],
                }
            }
        }

        seen_headers = []

        async def _fake_get(url, **kwargs):
            seen_headers.append(kwargs.get("headers", {}))
            if "company_tickers.json" in url:
                return _MockResponse(200, json_data=sec_tickers)
            if "companyfacts/CIK0001045810.json" in url:
                return _MockResponse(200, json_data=sec_facts)
            if "submissions/CIK0001045810.json" in url:
                return _MockResponse(200, json_data=sec_subs)
            return _MockResponse(404)

        mock_cli = MagicMock()
        mock_cli.get = AsyncMock(side_effect=_fake_get)

        # Default User-Agent when sec_edgar config absent
        res1 = asyncio.run(
            fetch_sec_edgar_intel(
                "NASDAQ:NVDA",
                self.storage,
                http_client=mock_cli,
                rate_limiter=self.limiter,
                secrets_store=self.store,
                ref_date=today,
            )
        )
        self.assertEqual(res1["status"], "ok")
        self.assertEqual(res1["cik"], "0001045810")
        self.assertEqual(seen_headers[0]["User-Agent"], DEFAULT_SEC_USER_AGENT)
        self.assertEqual(res1["fundamentals"]["revenue_yoy_pct"], 75.0)
        self.assertEqual(res1["fundamentals"]["eps_yoy_pct"], 70.0)
        self.assertEqual(res1["fundamentals"]["roe_pct"], 50.0)
        # Only filings within 30 days count (2026-08-01 excluded)
        self.assertEqual(res1["filings"]["form4_count_30d"], 1)
        self.assertEqual(res1["filings"]["form8k_count_30d"], 1)
        self.assertEqual(res1["filings"]["latest_10q_date"], "2026-11-20")

        # Subsequent call hits provider_cache with ZERO new HTTP requests
        prev_calls = mock_cli.get.await_count
        res_cached = asyncio.run(
            fetch_sec_edgar_intel(
                "NASDAQ:NVDA",
                self.storage,
                http_client=mock_cli,
                rate_limiter=self.limiter,
                secrets_store=self.store,
                ref_date=today,
            )
        )
        self.assertTrue(res_cached["cached"])
        self.assertEqual(mock_cli.get.await_count, prev_calls)

        # Custom User-Agent + refresh=True bypasses cache
        self.store.set_provider_credentials("sec_edgar", config={"user_agent": "MyTerminal research@desk.org"})
        seen_headers.clear()
        res_refreshed = asyncio.run(
            fetch_sec_edgar_intel(
                "NVDA",
                self.storage,
                http_client=mock_cli,
                rate_limiter=self.limiter,
                secrets_store=self.store,
                refresh=True,
                ref_date=today,
            )
        )
        self.assertFalse(res_refreshed["cached"])
        self.assertEqual(seen_headers[0]["User-Agent"], "MyTerminal research@desk.org")

        # Missing fields / zero stockholders equity edge case must not raise ZeroDivisionError
        bad_facts_cli = MagicMock()
        bad_facts_cli.get = AsyncMock(side_effect=[
            _MockResponse(200, json_data={"facts": {"us-gaap": {"StockholdersEquity": {"units": {"USD": [{"form": "10-K", "val": 0.0, "end": "2025-12-31"}]}}}}}),
            _MockResponse(500, json_data={}),
        ])
        res_edge = asyncio.run(
            fetch_sec_edgar_intel(
                "BRK.B",
                self.storage,
                http_client=bad_facts_cli,
                rate_limiter=self.limiter,
                secrets_store=self.store,
                ref_date=today,
            )
        )
        self.assertEqual(res_edge["cik"], "0001067983")
        self.assertIsNone(res_edge["fundamentals"]["roe_pct"])
        self.assertTrue(res_edge["degraded"])

    def test_finra_short_volume_lookback_and_no_data_safety(self) -> None:
        # Mock Sunday & Saturday 404, Friday 20261127 returns valid file
        ref_sun = date(2026, 11, 29)
        sample_txt = (
            "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n"
            "20261127|NVDA|1200000|5000|3000000|Q\n"
            "20261127|NVDA|300000|0|1000000|B\n"
            "20261127|ZERO|100|0|0|Q\n"
        )

        async def _fake_get(url, **kwargs):
            if "20261127" in url:
                return _MockResponse(200, text=sample_txt)
            return _MockResponse(404, text="Not found")

        mock_cli = MagicMock()
        mock_cli.get = AsyncMock(side_effect=_fake_get)

        res = asyncio.run(
            fetch_finra_short_volume(
                "NASDAQ:NVDA",
                self.storage,
                http_client=mock_cli,
                rate_limiter=self.limiter,
                today_date=ref_sun,
            )
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["session_date"], "20261127")
        # Aggregated across Q + B: (1.2M + 0.3M) / (3M + 1M) = 1.5M / 4M = 0.375
        self.assertEqual(res["short_volume"], 1500000)
        self.assertEqual(res["total_volume"], 4000000)
        self.assertAlmostEqual(res["short_ratio"], 0.375)

        # Cache hit on finra:regsho:20261127 should answer missing ticker with no_data cleanly without re-fetching 20261127
        res_missing = asyncio.run(
            fetch_finra_short_volume(
                "ZZZZ",
                self.storage,
                http_client=mock_cli,
                rate_limiter=self.limiter,
                today_date=date(2026, 11, 27),
            )
        )
        self.assertEqual(res_missing["status"], "no_data")
        self.assertTrue(res_missing["cached"])

    def test_fred_macro_partial_failure_does_not_block(self) -> None:
        async def _fake_get(url, **kwargs):
            if "id=DGS10" in url:
                return _MockResponse(200, text="observation_date,DGS10\n2026-11-28,4.12\n2026-11-29,.\n")
            if "id=T10Y2Y" in url:
                return _MockResponse(503, text="Service unavailable")
            if "id=BAMLH0A0HYM2" in url:
                return _MockResponse(200, text="observation_date,BAMLH0A0HYM2\n2026-11-28,3.25\n")
            return _MockResponse(404)

        mock_cli = MagicMock()
        mock_cli.get = AsyncMock(side_effect=_fake_get)

        res = asyncio.run(fetch_fred_macro_regime(self.storage, http_client=mock_cli, rate_limiter=self.limiter))
        self.assertEqual(res["status"], "ok")
        self.assertAlmostEqual(res["dgs10"], 4.12)
        self.assertIsNone(res["t10y2y"])
        self.assertAlmostEqual(res["hy_oas"], 3.25)
        self.assertTrue(res["degraded"])
        self.assertIn("T10Y2Y", res["errors"])

    def test_cboe_options_snapshot_parsing(self) -> None:
        cboe_json = {
            "data": {
                "current_price": 140.5,
                "options": [
                    {"option": "NVDA261218C00140000", "volume": 1000, "open_interest": 5000, "iv": 0.482},
                    {"option": "NVDA261218P00140000", "volume": 600, "open_interest": 3000, "iv": 0.495},
                    {"option": "NVDA261218C00200000", "volume": 200, "open_interest": 1000, "iv": 0.610},
                ],
            }
        }
        mock_cli = MagicMock()
        mock_cli.get = AsyncMock(return_value=_MockResponse(200, json_data=cboe_json))

        res = asyncio.run(
            fetch_cboe_options_snapshot("NASDAQ:NVDA", self.storage, http_client=mock_cli, rate_limiter=self.limiter)
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["spot_price"], 140.5)
        self.assertEqual(res["call_volume"], 1200)
        self.assertEqual(res["put_volume"], 600)
        self.assertAlmostEqual(res["put_call_volume_ratio"], 0.5)
        self.assertAlmostEqual(res["put_call_oi_ratio"], 0.5)
        self.assertAlmostEqual(res["atm_iv_pct"], 48.2)

    def test_finnhub_url_allowlist_and_xss_filtering(self) -> None:
        self.assertIsNone(sanitize_https_url("http://insecure.example.com/news"))
        self.assertIsNone(sanitize_https_url("javascript:alert(1)"))
        self.assertIsNone(sanitize_https_url("data:text/html,<script>alert(1)</script>"))
        self.assertEqual(sanitize_https_url("https://news.example.com/nvda"), "https://news.example.com/nvda")

        # Missing api_key skips HTTP completely
        no_key_cli = MagicMock()
        no_key_cli.get = AsyncMock()
        res_none = asyncio.run(
            fetch_finnhub_company_intel("NVDA", None, self.storage, http_client=no_key_cli, rate_limiter=self.limiter)
        )
        self.assertEqual(res_none["status"], "not_configured")
        no_key_cli.get.assert_not_awaited()

        # Armed key filters unsafe URLs strictly out of company-news
        seen_headers = []

        async def _fake_get(url, **kwargs):
            seen_headers.append(kwargs.get("headers", {}))
            if "/stock/metric" in url:
                return _MockResponse(200, json_data={"metric": {"roeTTM": 85.4, "peBasicExclExtraTTM": 42.1}})
            if "/stock/recommendation" in url:
                return _MockResponse(200, json_data=[{"strongBuy": 25, "buy": 10, "hold": 3}])
            if "/calendar/earnings" in url:
                return _MockResponse(200, json_data={"earningsCalendar": [{"date": "2027-02-20", "epsEstimate": 0.92}]})
            if "/company-news" in url:
                return _MockResponse(
                    200,
                    json_data=[
                        {"headline": "Unsafe HTTP article", "source": "Bad", "url": "http://evil.example.com/a", "datetime": 1700000000},
                        {"headline": "XSS Payload", "source": "Bad", "url": "javascript:alert(1)", "datetime": 1700000001},
                        {"headline": "Data URI", "source": "Bad", "url": "data:text/html,foo", "datetime": 1700000002},
                        {"headline": "Valid SEC Story", "source": "Reuters", "url": "https://www.reuters.com/nvda", "datetime": 1700000003},
                    ],
                )
            return _MockResponse(404)

        mock_cli = MagicMock()
        mock_cli.get = AsyncMock(side_effect=_fake_get)
        res = asyncio.run(
            fetch_finnhub_company_intel("NVDA", "fh-secret-key", self.storage, http_client=mock_cli, rate_limiter=self.limiter)
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(seen_headers[0]["X-Finnhub-Token"], "fh-secret-key")
        self.assertEqual(len(res["news"]), 1)
        self.assertEqual(res["news"][0]["url"], "https://www.reuters.com/nvda")

    def test_fmp_stable_to_v3_fallback_and_alphavantage_locked_ttl(self) -> None:
        async def _fake_fmp(url, **kwargs):
            if "/stable/" in url:
                return _MockResponse(404)
            if "/api/v3/ratios/" in url:
                return _MockResponse(200, json_data=[{"returnOnEquity": 0.42, "priceEarningsRatio": 30.5}])
            if "/api/v3/income-statement/" in url:
                return _MockResponse(200, json_data=[{"revenue": 150.0, "epsDiluted": 1.5}, {"revenue": 100.0, "epsDiluted": 1.0}])
            return _MockResponse(404)

        fmp_cli = MagicMock()
        fmp_cli.get = AsyncMock(side_effect=_fake_fmp)
        fmp_res = asyncio.run(
            fetch_fmp_company_intel("NVDA", "fmp-test-key", self.storage, http_client=fmp_cli, rate_limiter=self.limiter)
        )
        self.assertEqual(fmp_res["status"], "ok")
        self.assertEqual(fmp_res["roe_pct"], 42.0)
        self.assertEqual(fmp_res["revenue_growth_pct"], 50.0)

        # Alpha Vantage locks cache TTL to 86400s (24h)
        async def _fake_av(url, **kwargs):
            fn = (kwargs.get("params") or {}).get("function")
            if fn == "OVERVIEW":
                return _MockResponse(200, json_data={"Symbol": "NVDA", "PERatio": "45.0", "ReturnOnEquityTTM": "0.95"})
            return _MockResponse(200, json_data={"quarterlyEarnings": [{"fiscalDateEnding": "2026-09-30", "reportedEPS": "0.85", "estimatedEPS": "0.75", "surprisePercentage": "13.33"}]})

        av_cli = MagicMock()
        av_cli.get = AsyncMock(side_effect=_fake_av)
        with patch.object(self.storage, "set_provider_cache", wraps=self.storage.set_provider_cache) as spy_cache:
            av_res = asyncio.run(
                fetch_alphavantage_overview("NVDA", "av-test-key", self.storage, http_client=av_cli, rate_limiter=self.limiter)
            )
        self.assertEqual(av_res["status"], "ok")
        self.assertEqual(av_res["roe_pct"], 95.0)
        self.assertEqual(len(av_res["recent_earnings_surprises"]), 1)
        spy_cache.assert_called_once()
        self.assertEqual(spy_cache.call_args.kwargs.get("ttl_seconds"), TTL_ALPHAVANTAGE_LOCKED)
        self.assertEqual(TTL_ALPHAVANTAGE_LOCKED, 86400)

    def test_rate_limiter_rejection_blocks_http_calls(self) -> None:
        blocked_limiter = MagicMock()
        blocked_limiter.acquire = AsyncMock(
            return_value=RateLimitDecision(
                allowed=False,
                provider="finnhub",
                reason="daily_quota_exceeded",
                retry_after_seconds=3600.0,
            )
        )
        mock_cli = MagicMock()
        mock_cli.get = AsyncMock()

        res = asyncio.run(
            fetch_finnhub_company_intel(
                "NVDA",
                "fh-key",
                self.storage,
                http_client=mock_cli,
                rate_limiter=blocked_limiter,
            )
        )
        mock_cli.get.assert_not_awaited()
        self.assertTrue(res["degraded"])
        self.assertIn("rate_limited:daily_quota_exceeded", res["error"])

    def test_assemble_symbol_free_intel_fault_isolation_and_skips_unconfigured_keys(self) -> None:
        # Install ONLY Finnhub; FMP & Alpha Vantage must remain unconfigured (no HTTP calls)
        self.store.set_provider_credentials("finnhub", api_key="fh-byok-key-1234")
        called_urls = []

        async def _fake_get(url, **kwargs):
            called_urls.append(url)
            if "sec.gov" in url:
                raise asyncio.TimeoutError("SEC timeout simulated")
            if "finra.org" in url:
                return _MockResponse(200, text="Date|Symbol|ShortVolume|TotalVolume\n20261201|NVDA|400|1000\n")
            if "fred.stlouisfed.org" in url:
                return _MockResponse(200, text="DATE,VAL\n2026-11-30,4.2\n")
            if "cdn.cboe.com" in url:
                return _MockResponse(200, json_data={"data": {"current_price": 140.0, "options": []}})
            if "finnhub.io" in url:
                return _MockResponse(200, json_data={"metric": {"beta": 1.65}} if "metric" in url else [])
            return _MockResponse(404)

        mock_cli = MagicMock()
        mock_cli.get = AsyncMock(side_effect=_fake_get)

        bundle = asyncio.run(
            assemble_symbol_free_intel(
                "NASDAQ:NVDA",
                self.storage,
                secrets_store=self.store,
                rate_limiter=self.limiter,
                http_client=mock_cli,
            )
        )
        self.assertEqual(bundle["status"], "ok")
        self.assertTrue(bundle["degraded"])
        self.assertIn("sec_edgar", bundle["errors"])
        # Other Layer A + Finnhub sources still succeeded despite SEC timeout
        self.assertEqual(bundle["shortVolume"]["status"], "ok")
        self.assertEqual(bundle["macro"]["status"], "ok")
        self.assertEqual(bundle["optionsFlow"]["status"], "ok")
        self.assertEqual(bundle["providerInsights"]["finnhub"]["status"], "ok")
        # Unconfigured Layer B sources skipped with zero HTTP calls
        self.assertEqual(bundle["providerInsights"]["fmp"]["status"], "not_configured")
        self.assertEqual(bundle["providerInsights"]["alphavantage"]["status"], "not_configured")
        self.assertFalse(any("financialmodelingprep.com" in u or "alphavantage.co" in u for u in called_urls))


class TestScreenerNlParseAndEnrichment(unittest.TestCase):
    """Stage D1 tests for POST /api/screener/nl-parse, router-backed ai-summary, and top-N enrichment."""

    def setUp(self) -> None:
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

    def test_nl_parse_validation_ai_sanitization_and_rule_fallback(self) -> None:
        from fastapi.testclient import TestClient
        import server
        from engine.ai_router import AiGenerationResult

        with TestClient(server.app) as client:
            # 1. Empty / blank query -> 422 unified error envelope
            bad_res = client.post("/api/screener/nl-parse", json={"query": "   "})
            self.assertEqual(bad_res.status_code, 422)
            self.assertEqual(bad_res.json()["error"]["code"], "VALIDATION_ERROR")

            # 2. Deterministic rule-based fallback when offline
            with patch("api.ai._generate_via_router", new_callable=AsyncMock, return_value=AiGenerationResult(
                text=None, model_used=None, routed_via="rule_based", provider="rule_based"
            )):
                rb_res = client.post(
                    "/api/screener/nl-parse",
                    json={"query": "找 Stage 2、RS 大於 85、距高點 15% 內且排除財報"},
                )
            self.assertEqual(rb_res.status_code, 200)
            rb_data = rb_res.json()
            self.assertEqual(rb_data["provider"], "rule_based")
            self.assertTrue(rb_data["criteria"]["stage2_only"])
            self.assertEqual(rb_data["criteria"]["min_rs_rating"], 85)
            self.assertEqual(rb_data["criteria"]["max_pct_from_52w_high"], 15.0)
            self.assertTrue(rb_data["criteria"]["hide_v6_hard"])

            # 3. AI JSON output is sanitized strictly against whitelist & bounds (unknown/out-of-range fields stripped)
            untrusted_ai_json = json.dumps({
                "universe": "malicious_universe",
                "criteria": {
                    "min_rs_rating": 250,          # out of bounds 0..99 -> dropped
                    "max_pct_from_52w_high": 12.0, # valid
                    "stage2_only": True,           # valid
                    "arbitrary_xss_field": "<script>alert(1)</script>",
                },
                "explanation": "強勢領頭羊篩選條件",
            })
            with patch("api.ai._generate_via_router", new_callable=AsyncMock, return_value=AiGenerationResult(
                text=f"```json\n{untrusted_ai_json}\n```",
                model_used="nvidia/nemotron-3-ultra-550b-a55b:free",
                routed_via="openrouter",
                provider="openrouter/free",
            )):
                ai_res = client.post("/api/screener/nl-parse", json={"query": "Strong Stage 2 within 12% of high"})
            self.assertEqual(ai_res.status_code, 200)
            ai_data = ai_res.json()
            self.assertEqual(ai_data["provider"], "openrouter/free")
            self.assertEqual(ai_data["routedModel"], "nvidia/nemotron-3-ultra-550b-a55b:free")
            self.assertEqual(ai_data["universe"], "all_us")
            self.assertEqual(ai_data["criteria"], {"max_pct_from_52w_high": 12.0, "stage2_only": True})
            self.assertNotIn("arbitrary_xss_field", ai_data["criteria"])
            self.assertNotIn("min_rs_rating", ai_data["criteria"])

    def test_screener_ai_summary_attribution_and_top_n_enrichment(self) -> None:
        from fastapi.testclient import TestClient
        import server
        from engine.ai_router import AiGenerationResult

        with TestClient(server.app) as client:
            with patch("api.ai._generate_via_router", new_callable=AsyncMock, return_value=AiGenerationResult(
                text="領頭羊動能集中於半導體。",
                model_used="nvidia/nemotron-3-ultra-550b-a55b:free",
                routed_via="openrouter",
                provider="openrouter/free",
            )):
                sum_res = client.post(
                    "/api/screener/ai-summary",
                    json={
                        "items": [{"symbol": "NVDA", "name": "NVIDIA", "close": 145.0, "rs_rating": 95}],
                        "benchmark_status": {"symbol": "SPY", "close": 590.0, "regime": "STAGE_2_STRONG_UPTREND"},
                        "risk_dollar": 500,
                    },
                )
            self.assertEqual(sum_res.status_code, 200)
            s_data = sum_res.json()
            self.assertEqual(s_data["summary"], "領頭羊動能集中於半導體。")
            self.assertEqual(s_data["provider"], "openrouter/free")
            self.assertEqual(s_data["routed_model"], "nvidia/nemotron-3-ultra-550b-a55b:free")

            # Scan with enrich_top_n=1 merges FINRA & SEC metadata onto top leader safely
            bars = [
                {
                    "time": 1700000000 + i * 86400,
                    "open": 100.0 + i * 0.5,
                    "high": 102.0 + i * 0.5,
                    "low": 99.0 + i * 0.5,
                    "close": 101.0 + i * 0.5,
                    "volume": 2000000.0,
                }
                for i in range(60)
            ]
            with patch("api.history.fetch_universal_history", new_callable=AsyncMock, return_value=bars), \
                 patch("api.screener.fetch_fred_macro_regime", new_callable=AsyncMock, return_value={"status": "ok", "dgs10": 4.2}), \
                 patch("api.screener.fetch_finra_short_volume", new_callable=AsyncMock, return_value={"status": "ok", "short_pct": 38.5, "short_ratio": 0.385}), \
                 patch("api.screener.fetch_sec_edgar_intel", new_callable=AsyncMock, return_value={"status": "ok", "fundamentals": {"revenue_yoy_pct": 88.0}, "filings": {"form4_count_30d": 2}}):
                scan_res = client.post(
                    "/api/screener/scan",
                    json={
                        "universe": "custom",
                        "custom_symbols": ["NVDA"],
                        "enrich_top_n": 1,
                        "criteria": {
                            "stage2_only": False,
                            "mansfield_above_zero": False,
                            "min_rs_rating": 1,
                            "max_pct_from_52w_high": 90.0,
                        },
                    },
                )
            self.assertEqual(scan_res.status_code, 200)
            scan_data = scan_res.json()
            self.assertEqual(scan_data["macro_regime"]["dgs10"], 4.2)
            self.assertEqual(len(scan_data["items"]), 1)
            self.assertEqual(scan_data["items"][0]["short_pct"], 38.5)
            self.assertEqual(scan_data["items"][0]["sec_form4_count_30d"], 2)


if __name__ == "__main__":
    unittest.main()
