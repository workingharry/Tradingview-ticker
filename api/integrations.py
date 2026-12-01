"""REST endpoints for BYOK API key management, AI routing, and free multi-layer intel."""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

import httpx
from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse

import api.deps as deps
from api.bootstrap import logger
from api.config import is_valid_symbol_id, normalize_symbol_id
from engine.ai_router import (
    DEFAULT_OPENROUTER_MODEL,
    InvalidModelPolicyError,
    VALID_AI_PRIORITIES,
    ZeroCostViolationError,
    call_openrouter_free,
    is_zero_cost_openrouter_model,
)
from engine.free_data_providers import (
    DEFAULT_SEC_USER_AGENT,
    assemble_symbol_free_intel,
    fetch_fred_macro_regime,
)
from engine.rate_limiter import get_rate_limiter
from engine.secrets_store import SUPPORTED_PROVIDERS, get_secrets_store

integrations_router = APIRouter()
router = integrations_router


def _api_error(
    status_code: int,
    code: str,
    message: str,
    details: Any = None,
) -> JSONResponse:
    """Builds unified nested API error response envelope."""
    err_obj: Dict[str, Any] = {
        "code": code,
        "message": message,
    }
    if details is not None:
        err_obj["details"] = details
    return JSONResponse(status_code=status_code, content={"error": err_obj})


def _read_ai_routing(storage: Any) -> Dict[str, Any]:
    routing: Dict[str, Any] = {}
    if storage is not None:
        try:
            prefs = storage.get_preferences()
            if isinstance(prefs, dict) and isinstance(prefs.get("ai_routing"), dict):
                routing = dict(prefs["ai_routing"])
        except Exception as err:
            logger.debug("Unable to read stored ai_routing preference: %s", err)

    priority = str(routing.get("priority") or "openrouter_first").strip().lower()
    if priority not in VALID_AI_PRIORITIES:
        priority = "openrouter_first"

    openrouter_model = str(
        routing.get("openrouterModel")
        or routing.get("openrouter_model")
        or DEFAULT_OPENROUTER_MODEL
    ).strip() or DEFAULT_OPENROUTER_MODEL

    zero_cost_only = bool(routing.get("zeroCostOnly", routing.get("zero_cost_only", True)))
    return {
        "priority": priority,
        "openrouterModel": openrouter_model,
        "zeroCostOnly": zero_cost_only,
    }


@integrations_router.get("/api/integrations")
async def list_integrations_endpoint():
    """Lists all supported BYOK/zero-auth providers (masked metadata only) and AI routing."""
    store = get_secrets_store()
    storage = deps.get_storage()
    return {
        "status": "ok",
        "storageBackend": store.storage_backend,
        "aiRouting": _read_ai_routing(storage),
        "providers": store.list_provider_statuses(),
    }


@integrations_router.put("/api/integrations/ai-routing")
async def update_ai_routing_endpoint(payload: Optional[Dict[str, Any]] = Body(default=None)):
    """Updates AI routing priority, OpenRouter model selection, and zero-cost policy."""
    if not isinstance(payload, dict):
        return _api_error(422, "VALIDATION_ERROR", "Payload must be a JSON object.")

    storage = deps.get_storage()
    current = _read_ai_routing(storage)

    raw_priority = payload.get("priority", current["priority"])
    priority = str(raw_priority or "").strip().lower()
    if priority not in VALID_AI_PRIORITIES:
        return _api_error(
            422,
            "INVALID_AI_PRIORITY",
            f"Unsupported AI routing priority '{priority}'.",
            details={"allowed": list(VALID_AI_PRIORITIES)},
        )

    raw_zero = payload.get("zeroCostOnly", current["zeroCostOnly"])
    if not isinstance(raw_zero, bool):
        return _api_error(
            422,
            "VALIDATION_ERROR",
            "zeroCostOnly must be a boolean.",
            details={"field": "zeroCostOnly"},
        )
    zero_cost_only = raw_zero

    raw_model = payload.get("openrouterModel", current["openrouterModel"])
    if not isinstance(raw_model, str) or not raw_model.strip() or any(ord(c) < 32 or ord(c) == 127 for c in raw_model):
        return _api_error(
            422,
            "VALIDATION_ERROR",
            "openrouterModel must be a non-empty valid model slug.",
            details={"field": "openrouterModel"},
        )
    openrouter_model = raw_model.strip()

    if zero_cost_only and not is_zero_cost_openrouter_model(openrouter_model):
        return _api_error(
            422,
            "INVALID_MODEL_POLICY",
            "Zero-cost guardrail only permits 'openrouter/free' or ':free' models.",
            details={"model": openrouter_model},
        )

    new_cfg = {
        "priority": priority,
        "openrouterModel": openrouter_model,
        "zeroCostOnly": zero_cost_only,
    }
    storage.save_preferences({"ai_routing": new_cfg})
    return {
        "status": "ok",
        "aiRouting": new_cfg,
    }


@integrations_router.put("/api/integrations/{provider_id}")
async def upsert_integration_endpoint(
    provider_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
):
    """Installs or updates credentials/configuration for a single provider."""
    clean_pid = str(provider_id or "").strip().lower()
    spec = SUPPORTED_PROVIDERS.get(clean_pid)
    if spec is None:
        return _api_error(
            404,
            "UNSUPPORTED_PROVIDER",
            f"Unknown provider '{clean_pid}'.",
            details={"providerId": clean_pid},
        )

    if not isinstance(payload, dict):
        return _api_error(422, "VALIDATION_ERROR", "Payload must be a JSON object.")

    api_key = payload.get("apiKey") if "apiKey" in payload else payload.get("api_key")
    api_secret = payload.get("apiSecret") if "apiSecret" in payload else payload.get("api_secret")
    config = payload.get("config")

    if api_key is None and api_secret is None and config is None:
        return _api_error(
            422,
            "VALIDATION_ERROR",
            "At least one of apiKey, apiSecret, or config must be provided.",
        )

    if api_key is not None and not isinstance(api_key, str):
        return _api_error(422, "VALIDATION_ERROR", "apiKey must be a string.", details={"field": "apiKey"})
    if api_secret is not None and not isinstance(api_secret, str):
        return _api_error(422, "VALIDATION_ERROR", "apiSecret must be a string.", details={"field": "apiSecret"})
    if config is not None and not isinstance(config, dict):
        return _api_error(422, "VALIDATION_ERROR", "config must be an object.", details={"field": "config"})

    store = get_secrets_store()
    try:
        status = store.set_provider_credentials(
            clean_pid,
            api_key=api_key,
            api_secret=api_secret,
            config=config,
        )
    except ValueError:
        return _api_error(
            422,
            "VALIDATION_ERROR",
            f"Invalid credential or configuration payload for provider '{clean_pid}'.",
            details={"providerId": clean_pid},
        )

    try:
        storage = deps.get_storage()
        if storage is not None:
            storage.invalidate_provider_cache(provider=clean_pid)
    except Exception:
        pass

    return {
        "status": "ok",
        "provider": status,
    }


@integrations_router.delete("/api/integrations/{provider_id}")
async def delete_integration_endpoint(provider_id: str):
    """Removes stored credentials for a provider without altering environment fallback."""
    clean_pid = str(provider_id or "").strip().lower()
    if clean_pid not in SUPPORTED_PROVIDERS:
        return _api_error(
            404,
            "UNSUPPORTED_PROVIDER",
            f"Unknown provider '{clean_pid}'.",
            details={"providerId": clean_pid},
        )

    store = get_secrets_store()
    removed = store.delete_provider_credentials(clean_pid)
    try:
        storage = deps.get_storage()
        if storage is not None:
            storage.invalidate_provider_cache(provider=clean_pid)
    except Exception:
        pass

    return {
        "status": "ok",
        "providerId": clean_pid,
        "removed": removed,
        "provider": store.get_provider_status(clean_pid),
    }


@integrations_router.post("/api/integrations/{provider_id}/test")
async def test_integration_endpoint(
    provider_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
):
    """Probes live connectivity for a stored or unsaved candidate credential."""
    clean_pid = str(provider_id or "").strip().lower()
    spec = SUPPORTED_PROVIDERS.get(clean_pid)
    if spec is None:
        return _api_error(
            404,
            "UNSUPPORTED_PROVIDER",
            f"Unknown provider '{clean_pid}'.",
            details={"providerId": clean_pid},
        )

    body = payload if isinstance(payload, dict) else {}
    raw_key = body.get("apiKey") if "apiKey" in body else body.get("api_key")
    raw_secret = body.get("apiSecret") if "apiSecret" in body else body.get("api_secret")
    raw_cfg = body.get("config") if isinstance(body.get("config"), dict) else {}

    for label, cand in (("apiKey", raw_key), ("apiSecret", raw_secret)):
        if cand is not None:
            if not isinstance(cand, str) or any(ord(c) < 32 or ord(c) == 127 for c in cand):
                return _api_error(
                    422,
                    "VALIDATION_ERROR",
                    f"Invalid characters in {label}.",
                    details={"field": label},
                )

    store = get_secrets_store()
    storage = deps.get_storage()
    limiter = get_rate_limiter()
    routing = _read_ai_routing(storage)

    using_unsaved = raw_key is not None or raw_secret is not None or bool(raw_cfg)
    stored_key, stored_sec = store.get_secret_pair(clean_pid)
    eff_key = (raw_key.strip() if isinstance(raw_key, str) and raw_key.strip() else (stored_key or ""))
    eff_secret = (raw_secret.strip() if isinstance(raw_secret, str) and raw_secret.strip() else (stored_sec or ""))

    if spec.requires_key and not eff_key:
        return _api_error(
            422,
            "MISSING_API_KEY",
            f"No API key configured or provided for '{clean_pid}'.",
            details={"providerId": clean_pid},
        )
    if spec.requires_secret and not eff_secret:
        return _api_error(
            422,
            "MISSING_API_SECRET",
            f"No API secret configured or provided for '{clean_pid}'.",
            details={"providerId": clean_pid},
        )

    t0 = time.perf_counter()
    ok = False
    routed_model: Optional[str] = None
    message = ""

    shared = deps.get_shared_client()
    cli = shared or httpx.AsyncClient(timeout=10.0, follow_redirects=True)
    should_close = shared is None

    try:
        if clean_pid == "openrouter":
            req_model = str(body.get("openrouterModel") or routing["openrouterModel"]).strip() or DEFAULT_OPENROUTER_MODEL
            zero_cost = bool(body.get("zeroCostOnly", routing["zeroCostOnly"]))
            try:
                res = await call_openrouter_free(
                    "Reply with OK.",
                    model=req_model,
                    api_key=eff_key,
                    max_tokens=32,
                    enable_reasoning=False,
                    zero_cost_only=zero_cost,
                    timeout=10.0,
                    http_client=cli,
                    rate_limiter=limiter,
                    secrets_store=store,
                )
            except InvalidModelPolicyError as policy_err:
                return _api_error(
                    422,
                    policy_err.code,
                    str(policy_err),
                    details={"model": req_model},
                )
            except ZeroCostViolationError as cost_err:
                ok = False
                routed_model = cost_err.routed_model
                message = f"Rejected: non-zero upstream cost (${cost_err.cost_usd:.6f})."
            else:
                ok = bool(res.text)
                routed_model = res.model_used
                if ok:
                    message = f"Connected ($0.00). Routed model: {routed_model}"
                else:
                    message = f"OpenRouter probe failed ({res.error or 'no_response'})."

        elif clean_pid == "gemini":
            resp = await cli.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": eff_key},
                timeout=10.0,
            )
            ok = resp.status_code == 200
            message = "Gemini API key verified." if ok else f"Gemini probe returned HTTP {resp.status_code}."

        elif clean_pid == "finnhub":
            resp = await cli.get(
                "https://finnhub.io/api/v1/quote",
                params={"symbol": "AAPL"},
                headers={"X-Finnhub-Token": eff_key},
                timeout=10.0,
            )
            ok = resp.status_code == 200
            message = "Finnhub API key verified." if ok else f"Finnhub probe returned HTTP {resp.status_code}."

        elif clean_pid == "fmp":
            resp = await cli.get(
                "https://financialmodelingprep.com/stable/quote",
                params={"symbol": "AAPL", "apikey": eff_key},
                timeout=10.0,
            )
            if resp.status_code == 404:
                resp = await cli.get(
                    "https://financialmodelingprep.com/api/v3/quote/AAPL",
                    params={"apikey": eff_key},
                    timeout=10.0,
                )
            ok = resp.status_code == 200
            message = "FMP API key verified." if ok else f"FMP probe returned HTTP {resp.status_code}."

        elif clean_pid == "alphavantage":
            resp = await cli.get(
                "https://www.alphavantage.co/query",
                params={"function": "SYMBOL_SEARCH", "keywords": "NVDA", "apikey": eff_key},
                timeout=10.0,
            )
            if resp.status_code == 200:
                av_json = resp.json() if hasattr(resp, "json") else {}
                if isinstance(av_json, dict) and ("Information" in av_json or "Note" in av_json or "Error Message" in av_json):
                    ok = False
                    message = "Alpha Vantage returned API quota/key notice."
                else:
                    ok = True
                    message = "Alpha Vantage API key verified."
            else:
                ok = False
                message = f"Alpha Vantage probe returned HTTP {resp.status_code}."

        elif clean_pid == "alpaca":
            resp = await cli.get(
                "https://data.alpaca.markets/v2/stocks/AAPL/bars/latest",
                headers={
                    "APCA-API-KEY-ID": eff_key,
                    "APCA-API-SECRET-KEY": eff_secret,
                },
                timeout=10.0,
            )
            ok = resp.status_code == 200
            message = "Alpaca Market Data key pair verified." if ok else f"Alpaca probe returned HTTP {resp.status_code}."

        elif clean_pid == "polygon":
            resp = await cli.get(
                "https://api.polygon.io/v2/aggs/ticker/AAPL/prev",
                headers={"Authorization": f"Bearer {eff_key}"},
                timeout=10.0,
            )
            ok = resp.status_code == 200
            message = "Polygon API key verified." if ok else f"Polygon probe returned HTTP {resp.status_code}."

        elif clean_pid == "sec_edgar":
            stored_cfg = store.get_provider_config("sec_edgar")
            ua = str(raw_cfg.get("user_agent") or stored_cfg.get("user_agent") or DEFAULT_SEC_USER_AGENT).strip()
            if not ua or any(ord(c) < 32 or ord(c) == 127 for c in ua):
                return _api_error(422, "VALIDATION_ERROR", "Invalid SEC EDGAR User-Agent string.")
            resp = await cli.get(
                "https://www.sec.gov/files/company_tickers.json",
                headers={"User-Agent": ua, "Accept": "application/json"},
                timeout=10.0,
            )
            ok = resp.status_code == 200
            message = "SEC EDGAR reachable with compliant User-Agent." if ok else f"SEC EDGAR probe returned HTTP {resp.status_code}."

    except Exception as exc:
        ok = False
        message = f"Connection test failed ({type(exc).__name__})."
    finally:
        if should_close:
            await cli.aclose()

    latency_ms = int((time.perf_counter() - t0) * 1000)
    if not using_unsaved:
        try:
            store.record_test_result(clean_pid, ok=ok)
        except Exception as err:
            logger.debug("Failed to record test status for %s: %s", clean_pid, err)

    return {
        "status": "ok",
        "providerId": clean_pid,
        "ok": ok,
        "latencyMs": latency_ms,
        "routedModel": routed_model,
        "quotaHint": spec.quota_summary,
        "message": message,
    }


@integrations_router.get("/api/analysis/{symbol}/intel")
async def get_symbol_free_intel_endpoint(
    symbol: str,
    refresh: bool = Query(default=False),
):
    """Returns concurrently gathered Layer A zero-auth and Layer B free-key intelligence for a symbol."""
    if not is_valid_symbol_id(symbol):
        return _api_error(
            400,
            "INVALID_SYMBOL",
            "Invalid symbol format.",
            details={"symbol": str(symbol)},
        )

    clean_sym = normalize_symbol_id(symbol)
    storage = deps.get_storage()
    store = get_secrets_store()
    limiter = get_rate_limiter()

    bundle = await assemble_symbol_free_intel(
        clean_sym,
        storage=storage,
        secrets_store=store,
        rate_limiter=limiter,
        http_client=deps.get_shared_client(),
        refresh=refresh,
    )
    return {
        "status": "ok",
        "symbol": clean_sym,
        "updatedAt": bundle.get("updated_at"),
        "latencyMs": bundle.get("latency_ms"),
        "degraded": bundle.get("degraded"),
        "errors": bundle.get("errors"),
        "sources": bundle.get("sources"),
        "macro": bundle.get("macro"),
        "shortVolume": bundle.get("shortVolume"),
        "secFundamentals": bundle.get("secFundamentals"),
        "optionsFlow": bundle.get("optionsFlow"),
        "providerInsights": bundle.get("providerInsights"),
    }


@integrations_router.get("/api/macro/regime")
async def get_macro_regime_endpoint(refresh: bool = Query(default=False)):
    """Returns FRED Treasury yields, curve spread, and high-yield credit OAS regime."""
    storage = deps.get_storage()
    limiter = get_rate_limiter()
    macro = await fetch_fred_macro_regime(
        storage=storage,
        http_client=deps.get_shared_client(),
        rate_limiter=limiter,
        refresh=refresh,
    )
    return {
        "status": "ok",
        **macro,
    }
