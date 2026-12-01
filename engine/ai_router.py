"""Zero-cost OpenRouter AI router with dependency-injected Gemini fallback.

Design invariants:
1. Zero circular imports (REVISED Plan Fix 1): Never imports `api.*`. Callers
   inject an async `gemini_fn` matching `(prompt, ...) -> (text, model_name)`.
2. Strict Zero-Cost Guardrail (free-router skill + REVISED Plan Fix 2):
   - Pre-request check rejects models outside `openrouter/free` and `*:free`
     when `zero_cost_only=True`.
   - Post-response check inspects `usage.total_cost` / `usage.cost`; any
     cost > 0 raises `ZeroCostViolationError` and never returns paid output
     as a free response.
3. Reasoning-Starvation Resilience:
   - Structured JSON requests disable reasoning tokens by default so thinking
     tokens cannot crowd out the JSON body.
   - Free-form text requests allocate ample completion tokens (>= 2500) with
     `reasoning.effort="low"` and automatically retry once without reasoning if
     the upstream model exhausts `max_tokens` inside reasoning (`content=None`).
4. Never logs bearer keys, HTTP Authorization headers, or raw user secrets.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx

from engine.rate_limiter import ProviderRateLimiter, get_rate_limiter
from engine.secrets_store import SecretsStore, get_secrets_store

logger = logging.getLogger("tradingview.ai_router")

OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_OPENROUTER_MODEL = "openrouter/free"
VALID_AI_PRIORITIES = (
    "openrouter_first",
    "gemini_first",
    "openrouter_only",
    "gemini_only",
)

GeminiCallable = Callable[..., Awaitable[Tuple[Optional[str], Optional[str]]]]


class InvalidModelPolicyError(ValueError):
    """Raised when a caller requests a non-free OpenRouter model under strict zero-cost policy."""

    code = "INVALID_MODEL_POLICY"

    def __init__(self, model: str, message: Optional[str] = None) -> None:
        self.model = model
        super().__init__(
            message
            or f"Zero-cost guardrail only permits 'openrouter/free' or ':free' models (got {model!r})."
        )


class ZeroCostViolationError(RuntimeError):
    """Raised post-response when OpenRouter reports usage cost > $0.00 under zero-cost mode."""

    def __init__(
        self,
        model_requested: str,
        cost_usd: float,
        routed_model: Optional[str] = None,
    ) -> None:
        self.model_requested = model_requested
        self.routed_model = routed_model
        self.cost_usd = float(cost_usd)
        super().__init__(
            f"OpenRouter zero-cost violation: requested={model_requested!r}, "
            f"routed={routed_model!r}, cost_usd={self.cost_usd:.6f}"
        )


@dataclass(frozen=True)
class AiGenerationResult:
    """Normalized AI generation result across OpenRouter, Gemini, and rule-based tiers."""

    text: Optional[str]
    model_used: Optional[str]
    routed_via: str                   # "openrouter" | "gemini" | "rule_based"
    provider: str                     # "openrouter/free" | "gemini" | "rule_based"
    requested_model: Optional[str] = None
    cost_usd: float = 0.0
    reasoning: Optional[str] = None
    reasoning_details: Optional[List[Dict[str, Any]]] = None
    usage: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def attribution_label(self) -> str:
        """Formats model attribution consistent with /free-router transparency rules."""
        if self.routed_via == "openrouter" and self.model_used:
            via = self.requested_model or DEFAULT_OPENROUTER_MODEL
            return f"🤖 Routed Model: {self.model_used} (via {via})"
        if self.routed_via == "gemini" and self.model_used:
            return self.model_used
        if self.routed_via == "gemini":
            return "gemini"
        return "rule_based"


def is_zero_cost_openrouter_model(model: Optional[str]) -> bool:
    """Returns True solely for `openrouter/free` or slugs explicitly ending in `:free`."""
    if not model or not isinstance(model, str):
        return False
    clean = model.strip()
    if not clean:
        return False
    return clean == DEFAULT_OPENROUTER_MODEL or clean.endswith(":free")


def _build_messages(
    prompt: Optional[str],
    messages: Optional[List[Dict[str, Any]]],
    system_prompt: Optional[str],
) -> List[Dict[str, Any]]:
    if messages:
        return [dict(m) for m in messages if isinstance(m, dict)]
    built: List[Dict[str, Any]] = []
    if system_prompt and str(system_prompt).strip():
        built.append({"role": "system", "content": str(system_prompt).strip()})
    if prompt and str(prompt).strip():
        built.append({"role": "user", "content": str(prompt)})
    return built


def _extract_cost_usd(usage: Any) -> float:
    if not isinstance(usage, dict):
        return 0.0
    raw = usage.get("total_cost")
    if raw is None:
        raw = usage.get("cost")
    if raw is None:
        return 0.0
    try:
        val = float(raw)
        return val if val >= 0.0 else 0.0
    except (TypeError, ValueError):
        return 0.0


async def _post_openrouter_once(
    *,
    api_key: str,
    model: str,
    messages: List[Dict[str, Any]],
    temperature: float,
    max_tokens: int,
    enable_reasoning: bool,
    reasoning_effort: Optional[str],
    timeout: float,
    http_client: Optional[httpx.AsyncClient],
    rate_limiter: ProviderRateLimiter,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    decision = await rate_limiter.acquire("openrouter", wait=False, raise_on_limit=False)
    if not decision.allowed:
        return None, f"rate_limited:{decision.reason}"

    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    if enable_reasoning:
        r_cfg: Dict[str, Any] = {"enabled": True}
        if reasoning_effort:
            r_cfg["effort"] = reasoning_effort
        payload["reasoning"] = r_cfg
    else:
        payload["reasoning"] = {"enabled": False}

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://momentum-terminal.local",
        "X-Title": "Momentum Swing Terminal",
    }

    cli = http_client or httpx.AsyncClient(timeout=timeout)
    should_close = http_client is None
    try:
        resp = await cli.post(OPENROUTER_CHAT_URL, json=payload, headers=headers, timeout=timeout)
        if resp.status_code == 200:
            rate_limiter.record_success("openrouter")
            data = resp.json()
            return (data if isinstance(data, dict) else None), None
        if resp.status_code == 429 or resp.status_code >= 500:
            retry_after = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
            rate_limiter.record_failure(
                "openrouter",
                status_code=resp.status_code,
                retry_after=retry_after,
            )
        logger.debug("OpenRouter HTTP %s for model %s", resp.status_code, model)
        return None, f"http_{resp.status_code}"
    except Exception as exc:
        rate_limiter.record_failure("openrouter", status_code=None)
        logger.debug("OpenRouter request exception (%s)", type(exc).__name__)
        return None, f"network_error:{type(exc).__name__}"
    finally:
        if should_close:
            await cli.aclose()


async def call_openrouter_free(
    prompt: Optional[str] = None,
    *,
    messages: Optional[List[Dict[str, Any]]] = None,
    system_prompt: Optional[str] = None,
    model: str = DEFAULT_OPENROUTER_MODEL,
    api_key: Optional[str] = None,
    structured_json: bool = False,
    temperature: float = 0.4,
    max_tokens: int = 2500,
    enable_reasoning: Optional[bool] = None,
    reasoning_effort: Optional[str] = "low",
    zero_cost_only: bool = True,
    timeout: float = 25.0,
    http_client: Optional[httpx.AsyncClient] = None,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    secrets_store: Optional[SecretsStore] = None,
) -> AiGenerationResult:
    """Queries OpenRouter using zero-cost `:free` routing with post-response cost verification."""
    clean_model = str(model or DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
    if zero_cost_only and not is_zero_cost_openrouter_model(clean_model):
        raise InvalidModelPolicyError(clean_model)

    store = secrets_store or get_secrets_store()
    limiter = rate_limiter or get_rate_limiter()
    key = (api_key if api_key is not None else store.get_secret("openrouter")) or ""
    key = key.strip()
    if not key:
        return AiGenerationResult(
            text=None,
            model_used=None,
            routed_via="rule_based",
            provider="rule_based",
            requested_model=clean_model,
            error="openrouter_api_key_missing",
        )

    req_messages = _build_messages(prompt, messages, system_prompt)
    if not req_messages:
        return AiGenerationResult(
            text=None,
            model_used=None,
            routed_via="rule_based",
            provider="rule_based",
            requested_model=clean_model,
            error="empty_prompt",
        )

    use_reasoning = (not structured_json) if enable_reasoning is None else bool(enable_reasoning)
    eff_max_tokens = max(2500, int(max_tokens)) if use_reasoning else max(1, int(max_tokens))

    data, err = await _post_openrouter_once(
        api_key=key,
        model=clean_model,
        messages=req_messages,
        temperature=temperature,
        max_tokens=eff_max_tokens,
        enable_reasoning=use_reasoning,
        reasoning_effort=reasoning_effort,
        timeout=timeout,
        http_client=http_client,
        rate_limiter=limiter,
    )
    if data is None:
        return AiGenerationResult(
            text=None,
            model_used=None,
            routed_via="rule_based",
            provider="rule_based",
            requested_model=clean_model,
            error=err or "openrouter_request_failed",
        )

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    cost_usd = _extract_cost_usd(usage)
    routed_model = str(data.get("model") or clean_model)

    if zero_cost_only and cost_usd > 0.0:
        logger.error(
            "openrouter_zero_cost_violation requested=%s routed=%s cost_usd=%.6f",
            clean_model,
            routed_model,
            cost_usd,
        )
        raise ZeroCostViolationError(
            model_requested=clean_model,
            cost_usd=cost_usd,
            routed_model=routed_model,
        )

    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    message = (choices[0].get("message") if choices and isinstance(choices[0], dict) else {}) or {}
    raw_content = message.get("content")
    text = raw_content.strip() if isinstance(raw_content, str) else ""
    reasoning_text = message.get("reasoning") if isinstance(message.get("reasoning"), str) else None
    reasoning_details = (
        message.get("reasoning_details")
        if isinstance(message.get("reasoning_details"), list)
        else None
    )

    # Guard against reasoning-token starvation (observed live where reasoning eats 100% of tokens).
    if not text and use_reasoning:
        logger.info(
            "OpenRouter model %s returned empty content under reasoning mode; retrying without reasoning.",
            routed_model,
        )
        retry_data, retry_err = await _post_openrouter_once(
            api_key=key,
            model=clean_model,
            messages=req_messages,
            temperature=temperature,
            max_tokens=eff_max_tokens,
            enable_reasoning=False,
            reasoning_effort=None,
            timeout=timeout,
            http_client=http_client,
            rate_limiter=limiter,
        )
        if retry_data is not None:
            usage = retry_data.get("usage") if isinstance(retry_data.get("usage"), dict) else {}
            cost_usd = _extract_cost_usd(usage)
            routed_model = str(retry_data.get("model") or clean_model)
            if zero_cost_only and cost_usd > 0.0:
                logger.error(
                    "openrouter_zero_cost_violation requested=%s routed=%s cost_usd=%.6f",
                    clean_model,
                    routed_model,
                    cost_usd,
                )
                raise ZeroCostViolationError(
                    model_requested=clean_model,
                    cost_usd=cost_usd,
                    routed_model=routed_model,
                )
            retry_choices = retry_data.get("choices") if isinstance(retry_data.get("choices"), list) else []
            retry_msg = (retry_choices[0].get("message") if retry_choices and isinstance(retry_choices[0], dict) else {}) or {}
            retry_raw = retry_msg.get("content")
            text = retry_raw.strip() if isinstance(retry_raw, str) else ""
            reasoning_text = None
            reasoning_details = None
        else:
            err = retry_err or err

    if not text:
        return AiGenerationResult(
            text=None,
            model_used=routed_model,
            routed_via="rule_based",
            provider="rule_based",
            requested_model=clean_model,
            cost_usd=cost_usd,
            reasoning=reasoning_text,
            reasoning_details=reasoning_details,
            usage=usage,
            error=err or "empty_content",
        )

    return AiGenerationResult(
        text=text,
        model_used=routed_model,
        routed_via="openrouter",
        provider="openrouter/free",
        requested_model=clean_model,
        cost_usd=cost_usd,
        reasoning=reasoning_text,
        reasoning_details=reasoning_details,
        usage=usage,
        error=None,
    )


async def _try_gemini_injected(
    gemini_fn: Optional[GeminiCallable],
    prompt: str,
    *,
    temperature: float,
    max_tokens: int,
    kwargs: Dict[str, Any],
) -> Optional[AiGenerationResult]:
    if gemini_fn is None:
        return None
    try:
        res = await gemini_fn(prompt, temperature=temperature, max_tokens=max_tokens, **kwargs)
    except Exception as exc:
        logger.debug("Injected gemini_fn failed (%s): %s", type(exc).__name__, exc)
        return None

    if isinstance(res, tuple) and len(res) == 2:
        raw_text, model_name = res
    elif isinstance(res, str):
        raw_text, model_name = res, None
    else:
        raw_text, model_name = None, None

    if isinstance(raw_text, str) and raw_text.strip():
        return AiGenerationResult(
            text=raw_text.strip(),
            model_used=model_name,
            routed_via="gemini",
            provider="gemini",
        )
    return None


async def route_ai_generation(
    prompt: str,
    *,
    structured_json: bool = False,
    max_tokens: int = 2500,
    temperature: float = 0.4,
    system_prompt: Optional[str] = None,
    gemini_fn: Optional[GeminiCallable] = None,
    priority: str = "openrouter_first",
    openrouter_model: str = DEFAULT_OPENROUTER_MODEL,
    zero_cost_only: bool = True,
    openrouter_api_key: Optional[str] = None,
    timeout: float = 25.0,
    http_client: Optional[httpx.AsyncClient] = None,
    rate_limiter: Optional[ProviderRateLimiter] = None,
    secrets_store: Optional[SecretsStore] = None,
    **kwargs: Any,
) -> AiGenerationResult:
    """Orchestrates AI text/JSON generation across OpenRouter Free Router and injected Gemini.

    `gemini_fn` is passed via dependency injection to preserve strict layering
    (`api/*` -> `engine/*`, zero reverse imports).
    """
    clean_priority = str(priority or "openrouter_first").strip().lower()
    if clean_priority not in VALID_AI_PRIORITIES:
        raise ValueError(f"Unsupported AI routing priority: {clean_priority!r}")

    # Validate model policy upfront even when falling back or selecting gemini_first,
    # whenever OpenRouter is part of the configured route.
    if clean_priority in ("openrouter_first", "openrouter_only", "gemini_first"):
        if zero_cost_only and not is_zero_cost_openrouter_model(openrouter_model):
            raise InvalidModelPolicyError(str(openrouter_model))

    async def _attempt_openrouter() -> Optional[AiGenerationResult]:
        try:
            res = await call_openrouter_free(
                prompt,
                system_prompt=system_prompt,
                model=openrouter_model,
                api_key=openrouter_api_key,
                structured_json=structured_json,
                temperature=temperature,
                max_tokens=max_tokens,
                zero_cost_only=zero_cost_only,
                timeout=timeout,
                http_client=http_client,
                rate_limiter=rate_limiter,
                secrets_store=secrets_store,
            )
            if res.text:
                return res
            return None
        except ZeroCostViolationError:
            # Per REVISED Fix 2: refuse paid response and cascade to next tier.
            return None

    async def _attempt_gemini() -> Optional[AiGenerationResult]:
        gem_prompt = f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
        return await _try_gemini_injected(
            gemini_fn,
            gem_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            kwargs=kwargs,
        )

    route_sequence = {
        "openrouter_first": (_attempt_openrouter, _attempt_gemini),
        "gemini_first": (_attempt_gemini, _attempt_openrouter),
        "openrouter_only": (_attempt_openrouter,),
        "gemini_only": (_attempt_gemini,),
    }[clean_priority]

    for step in route_sequence:
        outcome = await step()
        if outcome is not None and outcome.text:
            return outcome

    return AiGenerationResult(
        text=None,
        model_used=None,
        routed_via="rule_based",
        provider="rule_based",
        requested_model=openrouter_model if clean_priority != "gemini_only" else None,
    )
