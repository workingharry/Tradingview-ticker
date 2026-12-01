"""Free US Stock Data Providers Engine (Layer A Zero-Auth & Layer B Optional Free Keys).

Design invariants:
1. Zero circular imports: Never imports `api.*`. Depends only on `engine.rate_limiter`,
   `engine.secrets_store`, and `engine.storage`.
2. Cache-first & Rate-limited: Every upstream source checks `storage.provider_cache`
   first (unless `refresh=True`) and passes `ProviderRateLimiter` before any HTTP call.
3. Fault isolation: Individual provider timeouts, HTTP errors, malformed payloads, or
   rate-limit rejections degrade cleanly with explicit error attribution and never
   break sibling data layers.
4. Untrusted external payload sanitization: Enforces strict `https://` allowlist checks
   on external article URLs and safe numeric/date parsing across all third-party JSON/CSV/TXT.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import math
import re
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from engine.rate_limiter import ProviderRateLimiter, get_rate_limiter
from engine.secrets_store import SecretsStore, get_secrets_store

logger = logging.getLogger("tradingview.free_data")

DEFAULT_SEC_USER_AGENT = "Momentum Swing Terminal contact@example.com"

TTL_SEC_EDGAR = 24 * 3600
TTL_FINRA_REGSHO = 12 * 3600
TTL_FRED_MACRO = 6 * 3600
TTL_CBOE_OPTIONS = 15 * 60
TTL_FINNHUB = 4 * 3600
TTL_FMP = 12 * 3600
TTL_ALPHAVANTAGE_LOCKED = 24 * 3600

FRED_SERIES_IDS: Dict[str, str] = {
    "DGS10": "dgs10",
    "T10Y2Y": "t10y2y",
    "BAMLH0A0HYM2": "hy_oas",
}

_OCC_RE = re.compile(r"^[A-Z._\-]{1,10}(\d{6})([CP])(\d{8})$")
_VALID_TICKER_RE = re.compile(r"^[A-Z0-9._\-\^]{1,20}$")


def sanitize_https_url(url: Any) -> Optional[str]:
    """Allows strictly well-formed https:// external URLs; rejects http, javascript, data, etc."""
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw or len(raw) > 2048:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw):
        return None
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return None
    return raw


def _extract_ticker(symbol: str) -> str:
    raw = str(symbol or "").strip().upper()
    if ":" in raw:
        raw = raw.split(":")[-1].strip()
    return raw


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    raw = str(val).strip().rstrip("%")
    if not raw or raw.lower() in (".", "nan", "inf", "-inf", "none", "null", "n/a", "-"):
        return None
    try:
        f = float(raw)
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def _safe_int(val: Any) -> Optional[int]:
    f = _safe_float(val)
    if f is None:
        return None
    return int(round(f))


async def _rate_limited_get(
    provider: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, Any]] = None,
    timeout: float = 10.0,
    http_client: Optional[httpx.AsyncClient] = None,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    skip_acquire: bool = False,
) -> Tuple[Optional[httpx.Response], Optional[str]]:
    """Checks ProviderRateLimiter, performs HTTP GET, and updates circuit breaker state."""
    limiter = rate_limiter or get_rate_limiter()
    if not skip_acquire:
        decision = await limiter.acquire(provider, wait=False, raise_on_limit=False)
        if not decision.allowed:
            return None, f"rate_limited:{decision.reason}"

    cli = http_client or httpx.AsyncClient(timeout=timeout, follow_redirects=True)
    should_close = http_client is None
    try:
        req_kwargs: Dict[str, Any] = {"headers": headers or {}}
        if params:
            req_kwargs["params"] = params
        resp = await cli.get(url, timeout=timeout, **req_kwargs)
        if resp.status_code == 200:
            limiter.record_success(provider)
            return resp, None
        if resp.status_code == 429 or resp.status_code >= 500:
            retry_after = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
            limiter.record_failure(provider, status_code=resp.status_code, retry_after=retry_after)
        return resp, f"http_{resp.status_code}"
    except Exception as exc:
        limiter.record_failure(provider, status_code=None)
        logger.debug("Provider %s request error (%s)", provider, type(exc).__name__)
        return None, f"network_error:{type(exc).__name__}"
    finally:
        if should_close:
            await cli.aclose()


def _resolve_sec_user_agent(secrets_store: Optional[SecretsStore]) -> str:
    store = secrets_store or get_secrets_store()
    try:
        cfg = store.get_provider_config("sec_edgar")
        ua = str(cfg.get("user_agent") or "").strip()
    except Exception:
        ua = ""
    if not ua or any(ord(c) < 32 or ord(c) == 127 for c in ua):
        return DEFAULT_SEC_USER_AGENT
    return ua


def _parse_sec_ticker_map(raw_json: Any) -> Dict[str, Dict[str, str]]:
    """Normalizes SEC company_tickers.json or pre-normalized map into TICKER -> {cik, title}."""
    if not isinstance(raw_json, dict):
        return {}
    mapping: Dict[str, Dict[str, str]] = {}
    for k, entry in raw_json.items():
        if not isinstance(entry, dict):
            continue
        if "cik" in entry and "ticker" not in entry and isinstance(k, str):
            cik_clean = str(entry["cik"]).strip().zfill(10)
            mapping[k.strip().upper()] = {"cik": cik_clean, "title": str(entry.get("title") or "")}
            continue
        t = str(entry.get("ticker") or "").strip().upper()
        cik_raw = entry.get("cik_str") if entry.get("cik_str") is not None else entry.get("cik")
        if t and cik_raw is not None:
            try:
                cik_padded = str(int(str(cik_raw).strip())).zfill(10)
            except ValueError:
                cik_padded = str(cik_raw).strip().zfill(10)
            mapping[t] = {"cik": cik_padded, "title": str(entry.get("title") or "")}
    return mapping


def _extract_us_gaap_series(
    us_gaap: Dict[str, Any],
    concepts: Tuple[str, ...],
    unit_keys: Tuple[str, ...],
    *,
    forms: Tuple[str, ...],
) -> List[Dict[str, Any]]:
    for concept in concepts:
        c_obj = us_gaap.get(concept)
        if not isinstance(c_obj, dict):
            continue
        units = c_obj.get("units")
        if not isinstance(units, dict):
            continue
        for uk in unit_keys:
            rows = units.get(uk)
            if not isinstance(rows, list) or not rows:
                continue
            filtered = []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                form = str(r.get("form") or "").upper()
                if form not in forms:
                    continue
                val = _safe_float(r.get("val"))
                end_str = str(r.get("end") or "")
                if val is None or len(end_str) < 10:
                    continue
                start_str = str(r.get("start") or "")
                duration_days = None
                if len(start_str) >= 10:
                    try:
                        d_s = date.fromisoformat(start_str[:10])
                        d_e = date.fromisoformat(end_str[:10])
                        duration_days = (d_e - d_s).days
                    except ValueError:
                        duration_days = None
                filtered.append({
                    "val": val,
                    "end": end_str[:10],
                    "filed": str(r.get("filed") or "")[:10],
                    "form": form,
                    "fp": str(r.get("fp") or "").upper(),
                    "duration_days": duration_days,
                })
            if filtered:
                # Deduplicate by (end, form) keeping latest filing date
                dedup: Dict[Tuple[str, str], Dict[str, Any]] = {}
                for item in filtered:
                    dk = (item["end"], item["form"])
                    prev = dedup.get(dk)
                    if prev is None or item["filed"] >= prev["filed"]:
                        dedup[dk] = item
                return sorted(dedup.values(), key=lambda x: (x["end"], x["filed"]), reverse=True)
    return []


def _compute_yoy_pct(series: List[Dict[str, Any]], *, prefer_quarterly: bool = True) -> Optional[float]:
    if len(series) < 2:
        return None
    if prefer_quarterly:
        q_rows = [
            r for r in series
            if r["duration_days"] is None or r["duration_days"] <= 125
        ]
        target_rows = q_rows if len(q_rows) >= 2 else series
    else:
        target_rows = series

    latest = target_rows[0]
    try:
        latest_d = date.fromisoformat(latest["end"])
    except ValueError:
        return None

    for candidate in target_rows[1:]:
        try:
            cand_d = date.fromisoformat(candidate["end"])
        except ValueError:
            continue
        gap = (latest_d - cand_d).days
        if 320 <= gap <= 410 and abs(candidate["val"]) > 1e-9:
            pct = ((latest["val"] - candidate["val"]) / abs(candidate["val"])) * 100.0
            return round(pct, 2)
    return None


def _parse_xbrl_facts(facts_json: Any) -> Dict[str, Any]:
    if not isinstance(facts_json, dict):
        return {}
    us_gaap = facts_json.get("facts", {}).get("us-gaap", {})
    if not isinstance(us_gaap, dict):
        return {}

    rev_series = _extract_us_gaap_series(
        us_gaap,
        (
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
        ),
        ("USD",),
        forms=("10-Q", "10-K"),
    )
    ni_series = _extract_us_gaap_series(
        us_gaap,
        ("NetIncomeLoss",),
        ("USD",),
        forms=("10-Q", "10-K"),
    )
    eps_series = _extract_us_gaap_series(
        us_gaap,
        ("EarningsPerShareDiluted", "EarningsPerShareBasic"),
        ("USD/shares", "USD"),
        forms=("10-Q", "10-K"),
    )
    equity_series = _extract_us_gaap_series(
        us_gaap,
        ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
        ("USD",),
        forms=("10-K", "10-Q"),
    )

    annual_ni = next((r for r in ni_series if r["form"] == "10-K"), None)
    latest_equity = equity_series[0] if equity_series else None
    roe_pct: Optional[float] = None
    if annual_ni is not None and latest_equity is not None and latest_equity["val"] > 0:
        roe_pct = round((annual_ni["val"] / latest_equity["val"]) * 100.0, 2)

    rev_latest = rev_series[0]["val"] if rev_series else None
    ni_latest = ni_series[0]["val"] if ni_series else None
    eps_latest = eps_series[0]["val"] if eps_series else None

    return {
        "latest_revenue": rev_latest,
        "revenue_yoy_pct": _compute_yoy_pct(rev_series, prefer_quarterly=True),
        "latest_net_income": ni_latest,
        "latest_eps": eps_latest,
        "eps_yoy_pct": _compute_yoy_pct(eps_series, prefer_quarterly=True),
        "roe_pct": roe_pct,
        "period_end": rev_series[0]["end"] if rev_series else (eps_series[0]["end"] if eps_series else None),
    }


def _parse_sec_submissions(sub_json: Any, *, ref_date: Optional[date] = None) -> Dict[str, Any]:
    if not isinstance(sub_json, dict):
        return {"recent_filings": [], "form4_count_30d": 0, "form8k_count_30d": 0, "latest_10q_date": None}
    recent = (sub_json.get("filings") or {}).get("recent") or {}
    if not isinstance(recent, dict):
        return {"recent_filings": [], "form4_count_30d": 0, "form8k_count_30d": 0, "latest_10q_date": None}

    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    descs = recent.get("primaryDocDescription") or []
    count = min(len(forms), len(dates))

    today = ref_date or datetime.now(timezone.utc).date()
    recent_filings: List[Dict[str, str]] = []
    form4_30d = 0
    form8k_30d = 0
    latest_10q: Optional[str] = None

    for idx in range(count):
        f_type = str(forms[idx] or "").strip().upper()
        f_date_str = str(dates[idx] or "").strip()[:10]
        if not f_type or len(f_date_str) < 10:
            continue
        try:
            f_date = date.fromisoformat(f_date_str)
        except ValueError:
            continue
        age_days = (today - f_date).days
        if age_days < 0 or age_days > 30:
            continue

        if f_type in ("4", "4/A"):
            form4_30d += 1
        elif f_type in ("8-K", "8-K/A"):
            form8k_30d += 1
        elif f_type in ("10-Q", "10-K") and latest_10q is None:
            latest_10q = f_date_str

        if f_type in ("4", "4/A", "8-K", "8-K/A", "10-Q", "10-K") and len(recent_filings) < 10:
            desc = str(descs[idx] or "").strip() if idx < len(descs) else ""
            recent_filings.append({"form": f_type, "filing_date": f_date_str, "description": desc[:120]})

    return {
        "recent_filings": recent_filings,
        "form4_count_30d": form4_30d,
        "form8k_count_30d": form8k_30d,
        "latest_10q_date": latest_10q,
    }


async def fetch_sec_edgar_intel(
    ticker: str,
    storage: Any,
    http_client: Optional[httpx.AsyncClient] = None,
    *,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    secrets_store: Optional[SecretsStore] = None,
    refresh: bool = False,
    ref_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Fetches SEC EDGAR XBRL fundamentals and 30-day Form 4 / 8-K / 10-Q filing summary."""
    t0 = time.perf_counter()
    clean_ticker = _extract_ticker(ticker)
    if not clean_ticker or not _VALID_TICKER_RE.match(clean_ticker):
        return {
            "provider": "sec_edgar",
            "status": "invalid_symbol",
            "degraded": True,
            "latency_ms": 0,
            "error": "invalid_ticker",
        }

    ua = _resolve_sec_user_agent(secrets_store)
    sec_headers = {"User-Agent": ua, "Accept": "application/json"}

    # 1. Resolve CIK from cached company_tickers map (24h TTL)
    ticker_map: Dict[str, Dict[str, str]] = {}
    tickers_cache = None if refresh else storage.get_provider_cache("sec_edgar:company_tickers")
    if tickers_cache and isinstance(tickers_cache.get("payload"), dict):
        ticker_map = _parse_sec_ticker_map(tickers_cache["payload"])
    else:
        resp, err = await _rate_limited_get(
            "sec_edgar",
            "https://www.sec.gov/files/company_tickers.json",
            headers=sec_headers,
            http_client=http_client,
            rate_limiter=rate_limiter,
        )
        if resp is not None and resp.status_code == 200:
            try:
                ticker_map = _parse_sec_ticker_map(resp.json())
                if ticker_map:
                    storage.set_provider_cache(
                        "sec_edgar:company_tickers",
                        "sec_edgar",
                        ticker_map,
                        ttl_seconds=TTL_SEC_EDGAR,
                    )
            except Exception as exc:
                err = f"parse_error:{type(exc).__name__}"
        if not ticker_map:
            return {
                "provider": "sec_edgar",
                "status": "error",
                "degraded": True,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "error": err or "cik_map_unavailable",
            }

    cik_entry = (
        ticker_map.get(clean_ticker)
        or ticker_map.get(clean_ticker.replace(".", "-"))
        or ticker_map.get(clean_ticker.replace("-", "."))
    )
    if not cik_entry:
        return {
            "provider": "sec_edgar",
            "status": "no_data",
            "degraded": False,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "symbol": clean_ticker,
            "error": "cik_not_found",
        }

    cik = cik_entry["cik"]
    company_title = cik_entry.get("title") or clean_ticker
    errors: List[str] = []
    cached_hits = 0

    # 2. XBRL CompanyFacts (24h TTL)
    facts_summary: Dict[str, Any] = {}
    facts_cache_key = f"sec_edgar:companyfacts:{clean_ticker}"
    facts_cache = None if refresh else storage.get_provider_cache(facts_cache_key)
    if facts_cache and isinstance(facts_cache.get("payload"), dict):
        facts_summary = facts_cache["payload"]
        cached_hits += 1
    else:
        f_resp, f_err = await _rate_limited_get(
            "sec_edgar",
            f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
            headers=sec_headers,
            http_client=http_client,
            rate_limiter=rate_limiter,
        )
        if f_resp is not None and f_resp.status_code == 200:
            try:
                facts_summary = _parse_xbrl_facts(f_resp.json())
                storage.set_provider_cache(
                    facts_cache_key,
                    "sec_edgar",
                    facts_summary,
                    ttl_seconds=TTL_SEC_EDGAR,
                )
            except Exception as exc:
                errors.append(f"companyfacts_parse:{type(exc).__name__}")
        else:
            errors.append(f"companyfacts:{f_err or 'failed'}")

    # 3. Submissions recent Form 4 / 8-K / 10-Q (24h TTL)
    sub_summary: Dict[str, Any] = {}
    sub_cache_key = f"sec_edgar:submissions:{clean_ticker}"
    sub_cache = None if refresh else storage.get_provider_cache(sub_cache_key)
    if sub_cache and isinstance(sub_cache.get("payload"), dict):
        sub_summary = sub_cache["payload"]
        cached_hits += 1
    else:
        s_resp, s_err = await _rate_limited_get(
            "sec_edgar",
            f"https://data.sec.gov/submissions/CIK{cik}.json",
            headers=sec_headers,
            http_client=http_client,
            rate_limiter=rate_limiter,
        )
        if s_resp is not None and s_resp.status_code == 200:
            try:
                sub_summary = _parse_sec_submissions(s_resp.json(), ref_date=ref_date)
                storage.set_provider_cache(
                    sub_cache_key,
                    "sec_edgar",
                    sub_summary,
                    ttl_seconds=TTL_SEC_EDGAR,
                )
            except Exception as exc:
                errors.append(f"submissions_parse:{type(exc).__name__}")
        else:
            errors.append(f"submissions:{s_err or 'failed'}")

    has_any_data = bool(facts_summary or sub_summary)
    return {
        "provider": "sec_edgar",
        "status": "ok" if has_any_data else "error",
        "symbol": clean_ticker,
        "cik": cik,
        "company_name": company_title,
        "fundamentals": facts_summary,
        "filings": sub_summary,
        "cached": cached_hits == 2,
        "degraded": bool(errors),
        "error": "; ".join(errors) if errors else None,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    }


def _parse_finra_regsho_text(raw_text: str) -> Dict[str, Dict[str, Any]]:
    """Parses FINRA Reg SHO pipe-delimited daily file into SYMBOL -> {short_volume, total_volume, short_ratio}."""
    if not raw_text or not isinstance(raw_text, str):
        return {}
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return {}

    header_parts = [h.strip().lower() for h in lines[0].split("|")]
    try:
        sym_idx = header_parts.index("symbol")
        short_idx = header_parts.index("shortvolume")
        total_idx = header_parts.index("totalvolume")
    except ValueError:
        return {}

    date_idx = header_parts.index("date") if "date" in header_parts else -1
    records: Dict[str, Dict[str, Any]] = {}

    for line in lines[1:]:
        parts = line.split("|")
        if len(parts) <= max(sym_idx, short_idx, total_idx):
            continue
        sym = parts[sym_idx].strip().upper()
        if not sym:
            continue
        short_v = _safe_float(parts[short_idx])
        total_v = _safe_float(parts[total_idx])
        if short_v is None or total_v is None or short_v < 0 or total_v <= 0:
            continue

        prev = records.get(sym)
        if prev is None:
            records[sym] = {
                "date": parts[date_idx].strip() if 0 <= date_idx < len(parts) else "",
                "short_volume": int(round(short_v)),
                "total_volume": int(round(total_v)),
                "short_ratio": round(short_v / total_v, 4),
            }
        else:
            agg_short = prev["short_volume"] + int(round(short_v))
            agg_total = prev["total_volume"] + int(round(total_v))
            prev["short_volume"] = agg_short
            prev["total_volume"] = agg_total
            prev["short_ratio"] = round(agg_short / agg_total, 4) if agg_total > 0 else 0.0
    return records


async def fetch_finra_short_volume(
    ticker: str,
    storage: Any,
    http_client: Optional[httpx.AsyncClient] = None,
    *,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    refresh: bool = False,
    today_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Fetches FINRA Reg SHO daily short volume looking back up to 5 days for holidays/weekends."""
    t0 = time.perf_counter()
    clean_ticker = _extract_ticker(ticker)
    if not clean_ticker:
        return {
            "provider": "finra",
            "status": "no_data",
            "degraded": False,
            "latency_ms": 0,
            "error": "invalid_ticker",
        }

    ref = today_date or datetime.now(timezone.utc).date()
    day_map: Optional[Dict[str, Dict[str, Any]]] = None
    matched_ymd: Optional[str] = None
    was_cached = False
    last_error: Optional[str] = None

    for offset in range(6):
        cand_date = ref - timedelta(days=offset)
        ymd = cand_date.strftime("%Y%m%d")
        cache_key = f"finra:regsho:{ymd}"

        if not refresh:
            hit = storage.get_provider_cache(cache_key)
            if hit and isinstance(hit.get("payload"), dict) and hit["payload"]:
                day_map = hit["payload"]
                matched_ymd = ymd
                was_cached = True
                break

        url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{ymd}.txt"
        resp, err = await _rate_limited_get(
            "finra",
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            http_client=http_client,
            rate_limiter=rate_limiter,
        )
        if err and err.startswith("rate_limited:"):
            return {
                "provider": "finra",
                "status": "no_data",
                "symbol": clean_ticker,
                "degraded": True,
                "error": err,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
            }
        if resp is not None and resp.status_code == 200:
            parsed = _parse_finra_regsho_text(resp.text)
            if parsed:
                storage.set_provider_cache(
                    cache_key,
                    "finra",
                    parsed,
                    ttl_seconds=TTL_FINRA_REGSHO,
                )
                day_map = parsed
                matched_ymd = ymd
                break
            last_error = "malformed_or_empty_file"
        else:
            last_error = err or "not_found"

    if not day_map or matched_ymd is None:
        return {
            "provider": "finra",
            "status": "no_data",
            "symbol": clean_ticker,
            "degraded": bool(last_error and not last_error.startswith("http_404")),
            "error": last_error or "no_recent_regsho_file",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    row = day_map.get(clean_ticker) or day_map.get(clean_ticker.replace(".", ""))
    if not isinstance(row, dict):
        return {
            "provider": "finra",
            "status": "no_data",
            "symbol": clean_ticker,
            "session_date": matched_ymd,
            "cached": was_cached,
            "degraded": False,
            "error": "ticker_not_in_file",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    return {
        "provider": "finra",
        "status": "ok",
        "symbol": clean_ticker,
        "session_date": matched_ymd,
        "short_volume": row["short_volume"],
        "total_volume": row["total_volume"],
        "short_ratio": row["short_ratio"],
        "short_pct": round(row["short_ratio"] * 100.0, 2),
        "cached": was_cached,
        "degraded": False,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    }


def _parse_fred_csv(raw_csv: str) -> Optional[Dict[str, Any]]:
    if not raw_csv or not isinstance(raw_csv, str):
        return None
    reader = csv.reader(io.StringIO(raw_csv.strip()))
    rows = list(reader)
    if len(rows) < 2:
        return None
    for row in reversed(rows[1:]):
        if len(row) < 2:
            continue
        obs_date = str(row[0]).strip()
        val = _safe_float(row[1])
        if obs_date and val is not None:
            return {"date": obs_date, "value": round(val, 4)}
    return None


async def fetch_fred_macro_regime(
    storage: Any,
    http_client: Optional[httpx.AsyncClient] = None,
    *,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Fetches FRED DGS10, T10Y2Y, and BAMLH0A0HYM2 series concurrently with 6h per-series TTL."""
    t0 = time.perf_counter()
    limiter = rate_limiter or get_rate_limiter()

    cached_payloads: Dict[str, Dict[str, Any]] = {}
    permits: Dict[str, Optional[str]] = {}
    for series_id in FRED_SERIES_IDS:
        cache_key = f"fred:{series_id}"
        if not refresh:
            hit = storage.get_provider_cache(cache_key)
            if hit and isinstance(hit.get("payload"), dict):
                cached_payloads[series_id] = hit["payload"]
                continue
        decision = await limiter.acquire("fred", wait=False, raise_on_limit=False)
        permits[series_id] = None if decision.allowed else f"rate_limited:{decision.reason}"

    async def _one_series(series_id: str) -> Tuple[str, Optional[Dict[str, Any]], bool, Optional[str]]:
        if series_id in cached_payloads:
            return series_id, cached_payloads[series_id], True, None
        permit_err = permits.get(series_id)
        if permit_err is not None:
            return series_id, None, False, permit_err

        cache_key = f"fred:{series_id}"
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
        resp, err = await _rate_limited_get(
            "fred",
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            http_client=http_client,
            rate_limiter=limiter,
            skip_acquire=True,
        )
        if resp is not None and resp.status_code == 200:
            parsed = _parse_fred_csv(resp.text)
            if parsed is not None:
                storage.set_provider_cache(
                    cache_key,
                    "fred",
                    parsed,
                    ttl_seconds=TTL_FRED_MACRO,
                )
                return series_id, parsed, False, None
            return series_id, None, False, "empty_or_invalid_csv"
        return series_id, None, False, err or "fetch_failed"

    results = await asyncio.gather(
        *(_one_series(sid) for sid in FRED_SERIES_IDS),
        return_exceptions=True,
    )

    series_values: Dict[str, Optional[float]] = {out_key: None for out_key in FRED_SERIES_IDS.values()}
    series_dates: Dict[str, Optional[str]] = {}
    errors: Dict[str, str] = {}
    cached_count = 0

    for sid, res in zip(FRED_SERIES_IDS.keys(), results):
        out_key = FRED_SERIES_IDS[sid]
        if isinstance(res, Exception):
            errors[sid] = f"exception:{type(res).__name__}"
            continue
        _, payload, is_cached, err = res
        if is_cached:
            cached_count += 1
        if err:
            errors[sid] = err
        if isinstance(payload, dict):
            series_values[out_key] = payload.get("value")
            series_dates[sid] = payload.get("date")

    t10y2y = series_values["t10y2y"]
    hy_oas = series_values["hy_oas"]
    yield_curve = None
    if t10y2y is not None:
        yield_curve = "INVERTED" if t10y2y < 0 else "NORMAL"
    credit_stress = None
    if hy_oas is not None:
        credit_stress = "ELEVATED" if hy_oas >= 5.0 else "CALM"

    available = sum(1 for v in series_values.values() if v is not None)
    return {
        "provider": "fred",
        "status": "ok" if available > 0 else "error",
        "dgs10": series_values["dgs10"],
        "t10y2y": series_values["t10y2y"],
        "hy_oas": series_values["hy_oas"],
        "dates": series_dates,
        "yield_curve": yield_curve,
        "credit_stress": credit_stress,
        "cached": cached_count == len(FRED_SERIES_IDS),
        "degraded": bool(errors),
        "errors": errors,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    }


def _parse_option_contract_fields(opt: Dict[str, Any]) -> Tuple[Optional[str], Optional[float]]:
    raw_type = str(opt.get("option_type") or opt.get("type") or "").strip().upper()
    opt_type: Optional[str] = None
    if raw_type in ("C", "CALL"):
        opt_type = "C"
    elif raw_type in ("P", "PUT"):
        opt_type = "P"

    strike = _safe_float(opt.get("strike"))
    occ = str(opt.get("option") or "").strip().upper()
    if occ:
        m = _OCC_RE.match(occ)
        if m:
            if opt_type is None:
                opt_type = m.group(2)
            if strike is None:
                strike = float(int(m.group(3))) / 1000.0
    return opt_type, strike


def _parse_cboe_payload(raw_json: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw_json, dict) or not isinstance(raw_json.get("data"), dict):
        return None
    body = raw_json["data"]
    spot = _safe_float(body.get("current_price"))
    options = body.get("options")
    if not isinstance(options, list):
        options = []

    call_vol = 0
    put_vol = 0
    call_oi = 0
    put_oi = 0
    best_dist: Optional[float] = None
    atm_iv: Optional[float] = None

    for opt in options:
        if not isinstance(opt, dict):
            continue
        opt_type, strike = _parse_option_contract_fields(opt)
        vol = max(0, _safe_int(opt.get("volume")) or 0)
        oi = max(0, _safe_int(opt.get("open_interest")) or 0)
        iv = _safe_float(opt.get("iv"))

        if opt_type == "C":
            call_vol += vol
            call_oi += oi
        elif opt_type == "P":
            put_vol += vol
            put_oi += oi

        if spot and spot > 0 and strike and strike > 0 and iv and iv > 0:
            dist = abs(strike - spot)
            if best_dist is None or dist < best_dist:
                best_dist = dist
                atm_iv = round(iv * 100.0 if iv <= 5.0 else iv, 2)

    pc_vol_ratio = round(put_vol / call_vol, 3) if call_vol > 0 else None
    pc_oi_ratio = round(put_oi / call_oi, 3) if call_oi > 0 else None

    return {
        "spot_price": round(spot, 4) if spot is not None else None,
        "atm_iv_pct": atm_iv,
        "call_volume": call_vol,
        "put_volume": put_vol,
        "call_open_interest": call_oi,
        "put_open_interest": put_oi,
        "put_call_volume_ratio": pc_vol_ratio,
        "put_call_oi_ratio": pc_oi_ratio,
        "contract_count": len(options),
    }


async def fetch_cboe_options_snapshot(
    ticker: str,
    storage: Any,
    http_client: Optional[httpx.AsyncClient] = None,
    *,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Fetches Cboe delayed options snapshot on demand for a single stock (15m cache TTL)."""
    t0 = time.perf_counter()
    clean_ticker = _extract_ticker(ticker)
    if not clean_ticker or not _VALID_TICKER_RE.match(clean_ticker):
        return {
            "provider": "cboe",
            "status": "invalid_symbol",
            "degraded": True,
            "latency_ms": 0,
            "error": "invalid_ticker",
        }

    cboe_sym = f"_{clean_ticker}" if clean_ticker in ("SPX", "VIX", "RUT") else clean_ticker.replace(".", "-")
    cache_key = f"cboe:options:{cboe_sym}"

    if not refresh:
        hit = storage.get_provider_cache(cache_key)
        if hit and isinstance(hit.get("payload"), dict):
            return {
                "provider": "cboe",
                "status": "ok",
                "symbol": clean_ticker,
                "cached": True,
                "degraded": False,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                **hit["payload"],
            }

    url = f"https://cdn.cboe.com/api/global/delayed_quotes/options/{cboe_sym}.json"
    resp, err = await _rate_limited_get(
        "cboe",
        url,
        headers={"User-Agent": "Mozilla/5.0"},
        http_client=http_client,
        rate_limiter=rate_limiter,
    )
    if resp is None or resp.status_code != 200:
        return {
            "provider": "cboe",
            "status": "error" if (err and not err.startswith("http_404")) else "no_data",
            "symbol": clean_ticker,
            "cached": False,
            "degraded": True,
            "error": err or "cboe_unavailable",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    try:
        parsed = _parse_cboe_payload(resp.json())
    except Exception as exc:
        parsed = None
        err = f"parse_error:{type(exc).__name__}"

    if not parsed:
        return {
            "provider": "cboe",
            "status": "no_data",
            "symbol": clean_ticker,
            "cached": False,
            "degraded": True,
            "error": err or "malformed_cboe_payload",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    storage.set_provider_cache(cache_key, "cboe", parsed, ttl_seconds=TTL_CBOE_OPTIONS)
    return {
        "provider": "cboe",
        "status": "ok",
        "symbol": clean_ticker,
        "cached": False,
        "degraded": False,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        **parsed,
    }


def _sanitize_finnhub_news(raw_news: Any, *, limit: int = 5) -> List[Dict[str, Any]]:
    if not isinstance(raw_news, list):
        return []
    safe_items: List[Dict[str, Any]] = []
    for item in raw_news:
        if not isinstance(item, dict):
            continue
        safe_url = sanitize_https_url(item.get("url"))
        if safe_url is None:
            # Drop non-https / malformed links strictly per XSS safety contract
            continue
        headline = str(item.get("headline") or "").strip()[:240]
        if not headline:
            continue
        safe_items.append({
            "headline": headline,
            "source": str(item.get("source") or "").strip()[:80],
            "url": safe_url,
            "datetime": _safe_int(item.get("datetime")),
        })
        if len(safe_items) >= limit:
            break
    return safe_items


async def fetch_finnhub_company_intel(
    ticker: str,
    api_key: Optional[str],
    storage: Any,
    http_client: Optional[httpx.AsyncClient] = None,
    *,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    refresh: bool = False,
    today_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Fetches Finnhub metrics, recommendations, earnings calendar, and sanitized news (4h TTL)."""
    t0 = time.perf_counter()
    clean_key = str(api_key or "").strip()
    if not clean_key:
        return {
            "provider": "finnhub",
            "status": "not_configured",
            "degraded": False,
            "latency_ms": 0,
        }

    clean_ticker = _extract_ticker(ticker)
    if not clean_ticker or not _VALID_TICKER_RE.match(clean_ticker):
        return {
            "provider": "finnhub",
            "status": "invalid_symbol",
            "degraded": True,
            "latency_ms": 0,
            "error": "invalid_ticker",
        }

    cache_key = f"finnhub:intel:{clean_ticker}"
    if not refresh:
        hit = storage.get_provider_cache(cache_key)
        if hit and isinstance(hit.get("payload"), dict):
            return {
                "provider": "finnhub",
                "status": "ok",
                "symbol": clean_ticker,
                "cached": True,
                "degraded": False,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                **hit["payload"],
            }

    ref = today_date or datetime.now(timezone.utc).date()
    news_from = (ref - timedelta(days=14)).isoformat()
    news_to = ref.isoformat()
    earn_from = ref.isoformat()
    earn_to = (ref + timedelta(days=90)).isoformat()
    headers = {"X-Finnhub-Token": clean_key}
    base = "https://finnhub.io/api/v1"

    endpoints = [
        ("metric", f"{base}/stock/metric", {"symbol": clean_ticker, "metric": "all"}),
        ("recommendation", f"{base}/stock/recommendation", {"symbol": clean_ticker}),
        ("earnings", f"{base}/calendar/earnings", {"symbol": clean_ticker, "from": earn_from, "to": earn_to}),
        ("news", f"{base}/company-news", {"symbol": clean_ticker, "from": news_from, "to": news_to}),
    ]

    raw_parts: Dict[str, Any] = {}
    errors: List[str] = []

    for label, url, params in endpoints:
        resp, err = await _rate_limited_get(
            "finnhub",
            url,
            headers=headers,
            params=params,
            http_client=http_client,
            rate_limiter=rate_limiter,
        )
        if resp is not None and resp.status_code == 200:
            try:
                raw_parts[label] = resp.json()
            except Exception as exc:
                errors.append(f"{label}_parse:{type(exc).__name__}")
        else:
            errors.append(f"{label}:{err or 'failed'}")
            if err and err.startswith("rate_limited:"):
                break

    m_dict = (raw_parts.get("metric") or {}).get("metric") if isinstance(raw_parts.get("metric"), dict) else {}
    m_dict = m_dict if isinstance(m_dict, dict) else {}

    rec_list = raw_parts.get("recommendation") if isinstance(raw_parts.get("recommendation"), list) else []
    latest_rec = rec_list[0] if rec_list and isinstance(rec_list[0], dict) else None

    earn_cal = (
        (raw_parts.get("earnings") or {}).get("earningsCalendar")
        if isinstance(raw_parts.get("earnings"), dict)
        else []
    )
    earn_list = earn_cal if isinstance(earn_cal, list) else []
    next_earn = earn_list[0] if earn_list and isinstance(earn_list[0], dict) else None

    payload = {
        "metrics": {
            "pe_ttm": _safe_float(m_dict.get("peNormalizedAnnual") or m_dict.get("peBasicExclExtraTTM")),
            "roe_ttm": _safe_float(m_dict.get("roeTTM")),
            "eps_growth_ttm_yoy": _safe_float(m_dict.get("epsGrowthTTMYoy")),
            "rev_growth_ttm_yoy": _safe_float(m_dict.get("revenueGrowthTTMYoy")),
            "beta": _safe_float(m_dict.get("beta")),
            "fifty_two_week_high": _safe_float(m_dict.get("52WeekHigh")),
            "fifty_two_week_low": _safe_float(m_dict.get("52WeekLow")),
        },
        "recommendation": latest_rec,
        "next_earnings": next_earn,
        "news": _sanitize_finnhub_news(raw_parts.get("news"), limit=5),
    }

    if raw_parts:
        storage.set_provider_cache(cache_key, "finnhub", payload, ttl_seconds=TTL_FINNHUB)

    return {
        "provider": "finnhub",
        "status": "ok" if raw_parts else "error",
        "symbol": clean_ticker,
        "cached": False,
        "degraded": bool(errors),
        "error": "; ".join(errors) if errors else None,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        **payload,
    }


async def _fmp_get_with_fallback(
    stable_url: str,
    stable_params: Dict[str, Any],
    legacy_url: str,
    legacy_params: Dict[str, Any],
    *,
    api_key: str,
    http_client: Optional[httpx.AsyncClient],
    rate_limiter: Optional[ProviderRateLimiter],
) -> Tuple[Optional[Any], Optional[str]]:
    """Attempts FMP `/stable/` path first, falling back to `/api/v3/` on HTTP 404."""
    p_stable = {**stable_params, "apikey": api_key}
    resp, err = await _rate_limited_get(
        "fmp",
        stable_url,
        params=p_stable,
        http_client=http_client,
        rate_limiter=rate_limiter,
    )
    if resp is not None and resp.status_code == 200:
        try:
            return resp.json(), None
        except Exception as exc:
            return None, f"parse_error:{type(exc).__name__}"

    if resp is not None and resp.status_code == 404:
        p_legacy = {**legacy_params, "apikey": api_key}
        resp_v3, err_v3 = await _rate_limited_get(
            "fmp",
            legacy_url,
            params=p_legacy,
            http_client=http_client,
            rate_limiter=rate_limiter,
        )
        if resp_v3 is not None and resp_v3.status_code == 200:
            try:
                return resp_v3.json(), None
            except Exception as exc:
                return None, f"parse_error:{type(exc).__name__}"
        return None, err_v3 or "legacy_failed"

    return None, err or "stable_failed"


async def fetch_fmp_company_intel(
    ticker: str,
    api_key: Optional[str],
    storage: Any,
    http_client: Optional[httpx.AsyncClient] = None,
    *,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Fetches structured ratios and income/earnings data from FMP (12h cache TTL)."""
    t0 = time.perf_counter()
    clean_key = str(api_key or "").strip()
    if not clean_key:
        return {
            "provider": "fmp",
            "status": "not_configured",
            "degraded": False,
            "latency_ms": 0,
        }

    clean_ticker = _extract_ticker(ticker)
    if not clean_ticker or not _VALID_TICKER_RE.match(clean_ticker):
        return {
            "provider": "fmp",
            "status": "invalid_symbol",
            "degraded": True,
            "latency_ms": 0,
            "error": "invalid_ticker",
        }

    cache_key = f"fmp:intel:{clean_ticker}"
    if not refresh:
        hit = storage.get_provider_cache(cache_key)
        if hit and isinstance(hit.get("payload"), dict):
            return {
                "provider": "fmp",
                "status": "ok",
                "symbol": clean_ticker,
                "cached": True,
                "degraded": False,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                **hit["payload"],
            }

    base = "https://financialmodelingprep.com"
    ratios_json, r_err = await _fmp_get_with_fallback(
        f"{base}/stable/ratios",
        {"symbol": clean_ticker, "limit": 4},
        f"{base}/api/v3/ratios/{clean_ticker}",
        {"limit": 4},
        api_key=clean_key,
        http_client=http_client,
        rate_limiter=rate_limiter,
    )

    errors: List[str] = []
    if r_err:
        errors.append(f"ratios:{r_err}")

    inc_json: Any = None
    if not (r_err and r_err.startswith("rate_limited:")):
        inc_json, i_err = await _fmp_get_with_fallback(
            f"{base}/stable/income-statement",
            {"symbol": clean_ticker, "limit": 4},
            f"{base}/api/v3/income-statement/{clean_ticker}",
            {"limit": 4},
            api_key=clean_key,
            http_client=http_client,
            rate_limiter=rate_limiter,
        )
        if i_err:
            errors.append(f"income:{i_err}")

    ratios_list = ratios_json if isinstance(ratios_json, list) else []
    latest_ratio = ratios_list[0] if ratios_list and isinstance(ratios_list[0], dict) else {}

    inc_list = inc_json if isinstance(inc_json, list) else []
    latest_inc = inc_list[0] if inc_list and isinstance(inc_list[0], dict) else {}

    # Compute revenue YoY when >= 2 periods match or previous period exists
    rev_yoy: Optional[float] = None
    if len(inc_list) >= 2 and isinstance(inc_list[1], dict):
        curr_rev = _safe_float(latest_inc.get("revenue"))
        prev_rev = _safe_float(inc_list[1].get("revenue"))
        if curr_rev is not None and prev_rev is not None and abs(prev_rev) > 1e-9:
            rev_yoy = round(((curr_rev - prev_rev) / abs(prev_rev)) * 100.0, 2)

    has_data = bool(latest_ratio or latest_inc)
    payload = {
        "roe_pct": _safe_float(latest_ratio.get("returnOnEquity")),
        "pe_ratio": _safe_float(latest_ratio.get("priceEarningsRatio") or latest_ratio.get("priceToEarningsRatio")),
        "gross_profit_margin": _safe_float(latest_ratio.get("grossProfitMargin")),
        "latest_revenue": _safe_float(latest_inc.get("revenue")),
        "latest_eps_diluted": _safe_float(latest_inc.get("epsDiluted") or latest_inc.get("epsdiluted")),
        "revenue_growth_pct": rev_yoy,
        "filing_date": str(latest_inc.get("date") or latest_ratio.get("date") or "") or None,
    }

    if payload["roe_pct"] is not None and abs(payload["roe_pct"]) <= 5.0:
        # FMP returns ROE as decimal fraction (e.g. 0.35 -> 35.0%)
        payload["roe_pct"] = round(payload["roe_pct"] * 100.0, 2)

    if has_data:
        storage.set_provider_cache(cache_key, "fmp", payload, ttl_seconds=TTL_FMP)

    return {
        "provider": "fmp",
        "status": "ok" if has_data else "error",
        "symbol": clean_ticker,
        "cached": False,
        "degraded": bool(errors),
        "error": "; ".join(errors) if errors else None,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        **payload,
    }


async def fetch_alphavantage_overview(
    ticker: str,
    api_key: Optional[str],
    storage: Any,
    http_client: Optional[httpx.AsyncClient] = None,
    *,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Fetches Alpha Vantage OVERVIEW & EARNINGS for a SINGLE symbol on demand.

    IMPORTANT QUOTA CONSTRAINT:
    Alpha Vantage's free tier is capped at 25 requests/day (5 requests/min).
    This function MUST NEVER be called inside a batch stock-screening loop.
    Results are enforced to a minimum 24-hour (`86400s`) SQLite cache TTL that
    cannot be shortened by callers.
    """
    t0 = time.perf_counter()
    clean_key = str(api_key or "").strip()
    if not clean_key:
        return {
            "provider": "alphavantage",
            "status": "not_configured",
            "degraded": False,
            "latency_ms": 0,
        }

    clean_ticker = _extract_ticker(ticker)
    if not clean_ticker or not _VALID_TICKER_RE.match(clean_ticker):
        return {
            "provider": "alphavantage",
            "status": "invalid_symbol",
            "degraded": True,
            "latency_ms": 0,
            "error": "invalid_ticker",
        }

    # Immutable 24-hour TTL floor so free daily quota (25 req/day) is preserved.
    enforced_ttl = TTL_ALPHAVANTAGE_LOCKED
    cache_key = f"alphavantage:overview:{clean_ticker}"
    if not refresh:
        hit = storage.get_provider_cache(cache_key)
        if hit and isinstance(hit.get("payload"), dict):
            return {
                "provider": "alphavantage",
                "status": "ok",
                "symbol": clean_ticker,
                "cached": True,
                "degraded": False,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                **hit["payload"],
            }

    limiter = rate_limiter or get_rate_limiter()
    errors: List[str] = []

    async def _av_query(fn_name: str) -> Optional[Dict[str, Any]]:
        resp, err = await _rate_limited_get(
            "alphavantage",
            "https://www.alphavantage.co/query",
            params={"function": fn_name, "symbol": clean_ticker, "apikey": clean_key},
            http_client=http_client,
            rate_limiter=limiter,
        )
        if resp is None or resp.status_code != 200:
            errors.append(f"{fn_name.lower()}:{err or 'failed'}")
            return None
        try:
            body = resp.json()
        except Exception as exc:
            errors.append(f"{fn_name.lower()}_parse:{type(exc).__name__}")
            return None
        if isinstance(body, dict) and ("Note" in body or "Information" in body or "Error Message" in body):
            if "Note" in body or "Information" in body:
                limiter.record_failure("alphavantage", status_code=429)
                errors.append(f"{fn_name.lower()}:quota_notice")
            else:
                errors.append(f"{fn_name.lower()}:api_error")
            return None
        return body if isinstance(body, dict) else None

    ov_data = await _av_query("OVERVIEW")
    earn_data: Optional[Dict[str, Any]] = None
    if not any("rate_limited" in e or "quota_notice" in e for e in errors):
        earn_data = await _av_query("EARNINGS")

    roe_raw = _safe_float((ov_data or {}).get("ReturnOnEquityTTM"))
    q_rev_yoy = _safe_float((ov_data or {}).get("QuarterlyRevenueGrowthYOY"))
    q_eps_yoy = _safe_float((ov_data or {}).get("QuarterlyEarningsGrowthYOY"))

    q_surprises: List[Dict[str, Any]] = []
    if isinstance(earn_data, dict) and isinstance(earn_data.get("quarterlyEarnings"), list):
        for qe in earn_data["quarterlyEarnings"][:4]:
            if not isinstance(qe, dict):
                continue
            q_surprises.append({
                "fiscal_date": str(qe.get("fiscalDateEnding") or "")[:10],
                "reported_eps": _safe_float(qe.get("reportedEPS")),
                "estimated_eps": _safe_float(qe.get("estimatedEPS")),
                "surprise_pct": _safe_float(qe.get("surprisePercentage")),
            })

    has_data = bool(ov_data and ov_data.get("Symbol")) or bool(q_surprises)
    payload = {
        "pe_ratio": _safe_float((ov_data or {}).get("PERatio")),
        "forward_pe": _safe_float((ov_data or {}).get("ForwardPE")),
        "eps": _safe_float((ov_data or {}).get("EPS")),
        "roe_pct": round(roe_raw * 100.0, 2) if roe_raw is not None and abs(roe_raw) <= 5.0 else roe_raw,
        "quarterly_rev_yoy_pct": round(q_rev_yoy * 100.0, 2) if q_rev_yoy is not None and abs(q_rev_yoy) <= 5.0 else q_rev_yoy,
        "quarterly_eps_yoy_pct": round(q_eps_yoy * 100.0, 2) if q_eps_yoy is not None and abs(q_eps_yoy) <= 5.0 else q_eps_yoy,
        "recent_earnings_surprises": q_surprises,
    }

    if has_data:
        storage.set_provider_cache(cache_key, "alphavantage", payload, ttl_seconds=enforced_ttl)

    return {
        "provider": "alphavantage",
        "status": "ok" if has_data else "error",
        "symbol": clean_ticker,
        "cached": False,
        "degraded": bool(errors),
        "error": "; ".join(errors) if errors else None,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        **payload,
    }


async def assemble_symbol_free_intel(
    symbol: str,
    storage: Any,
    secrets_store: Optional[SecretsStore] = None,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    http_client: Optional[httpx.AsyncClient] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Concurrently gathers all Layer A zero-auth sources plus configured Layer B free-key sources."""
    t0 = time.perf_counter()
    clean_sym = str(symbol or "").strip().upper()
    store = secrets_store or get_secrets_store()
    limiter = rate_limiter or get_rate_limiter()

    task_specs: List[Tuple[str, Any]] = [
        (
            "sec_edgar",
            fetch_sec_edgar_intel(
                clean_sym,
                storage,
                http_client=http_client,
                rate_limiter=limiter,
                secrets_store=store,
                refresh=refresh,
            ),
        ),
        (
            "finra",
            fetch_finra_short_volume(
                clean_sym,
                storage,
                http_client=http_client,
                rate_limiter=limiter,
                refresh=refresh,
            ),
        ),
        (
            "fred",
            fetch_fred_macro_regime(
                storage,
                http_client=http_client,
                rate_limiter=limiter,
                refresh=refresh,
            ),
        ),
        (
            "cboe",
            fetch_cboe_options_snapshot(
                clean_sym,
                storage,
                http_client=http_client,
                rate_limiter=limiter,
                refresh=refresh,
            ),
        ),
    ]

    finnhub_key = store.get_secret("finnhub")
    fmp_key = store.get_secret("fmp")
    av_key = store.get_secret("alphavantage")

    if finnhub_key:
        task_specs.append((
            "finnhub",
            fetch_finnhub_company_intel(
                clean_sym,
                finnhub_key,
                storage,
                http_client=http_client,
                rate_limiter=limiter,
                refresh=refresh,
            ),
        ))
    if fmp_key:
        task_specs.append((
            "fmp",
            fetch_fmp_company_intel(
                clean_sym,
                fmp_key,
                storage,
                http_client=http_client,
                rate_limiter=limiter,
                refresh=refresh,
            ),
        ))
    if av_key:
        task_specs.append((
            "alphavantage",
            fetch_alphavantage_overview(
                clean_sym,
                av_key,
                storage,
                http_client=http_client,
                rate_limiter=limiter,
                refresh=refresh,
            ),
        ))

    outcomes = await asyncio.gather(
        *(coro for _, coro in task_specs),
        return_exceptions=True,
    )

    by_provider: Dict[str, Dict[str, Any]] = {}
    errors: Dict[str, str] = {}
    sources_meta: Dict[str, Dict[str, Any]] = {}

    for (name, _), outcome in zip(task_specs, outcomes):
        if isinstance(outcome, Exception):
            err_msg = f"exception:{type(outcome).__name__}"
            by_provider[name] = {
                "provider": name,
                "status": "error",
                "degraded": True,
                "error": err_msg,
                "latency_ms": 0,
            }
            errors[name] = err_msg
        elif isinstance(outcome, dict):
            by_provider[name] = outcome
            if outcome.get("degraded") or outcome.get("status") == "error":
                errors[name] = str(outcome.get("error") or outcome.get("status") or "degraded")
        else:
            by_provider[name] = {"provider": name, "status": "error", "degraded": True, "latency_ms": 0}
            errors[name] = "invalid_outcome"

        meta_entry = by_provider[name]
        sources_meta[name] = {
            "source": name,
            "status": meta_entry.get("status", "unknown"),
            "cached": bool(meta_entry.get("cached", False)),
            "degraded": bool(meta_entry.get("degraded", False)),
            "latency_ms": int(meta_entry.get("latency_ms") or 0),
            "error": meta_entry.get("error"),
        }

    # Explicit metadata for unconfigured Layer B providers without making HTTP requests
    for opt_name in ("finnhub", "fmp", "alphavantage"):
        if opt_name not in by_provider:
            unconf = {"provider": opt_name, "status": "not_configured", "degraded": False, "latency_ms": 0}
            by_provider[opt_name] = unconf
            sources_meta[opt_name] = {
                "source": opt_name,
                "status": "not_configured",
                "cached": False,
                "degraded": False,
                "latency_ms": 0,
                "error": None,
            }

    return {
        "status": "ok",
        "symbol": clean_sym,
        "updated_at": int(time.time()),
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        "degraded": bool(errors),
        "errors": errors,
        "sources": sources_meta,
        "macro": by_provider["fred"],
        "shortVolume": by_provider["finra"],
        "secFundamentals": by_provider["sec_edgar"],
        "optionsFlow": by_provider["cboe"],
        "providerInsights": {
            "finnhub": by_provider["finnhub"],
            "fmp": by_provider["fmp"],
            "alphavantage": by_provider["alphavantage"],
        },
    }
