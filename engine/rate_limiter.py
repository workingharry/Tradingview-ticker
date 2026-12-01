"""Per-provider async Token Bucket, daily quota tracker, and circuit breaker.

Protects free-tier and zero-auth upstream endpoints (SEC EDGAR, Finnhub, FMP,
Alpha Vantage, OpenRouter, Gemini, Alpaca, Polygon) from burst 429s and
accidental quota exhaustion while never deadlocking callers.
"""

from __future__ import annotations

import asyncio
import email.utils
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, time as dt_time, timedelta
from typing import Any, Callable, Dict, Optional, Union


@dataclass(frozen=True)
class ProviderRateLimitConfig:
    """Overridable rate-limit, daily-quota, and circuit-breaker settings for one provider."""

    rate: Optional[float] = None            # Tokens refilled per period_seconds (None = no burst cap)
    period_seconds: float = 1.0
    capacity: Optional[float] = None        # Max burst tokens (defaults to rate when rate is set)
    daily_limit: Optional[int] = None       # Daily quota resetting at local 00:00 (None = unlimited)
    backoff_base_seconds: float = 30.0      # Default cooldown base when 429/5xx omits Retry-After
    backoff_max_seconds: float = 300.0      # Upper cap for exponential backoff


DEFAULT_PROVIDER_LIMITS: Dict[str, ProviderRateLimitConfig] = {
    "sec_edgar": ProviderRateLimitConfig(rate=8.0, period_seconds=1.0, capacity=8.0),
    "finnhub": ProviderRateLimitConfig(rate=50.0, period_seconds=60.0, capacity=50.0),
    "fmp": ProviderRateLimitConfig(rate=None, daily_limit=220),
    "alphavantage": ProviderRateLimitConfig(rate=4.0, period_seconds=60.0, capacity=4.0, daily_limit=22),
    "openrouter": ProviderRateLimitConfig(rate=18.0, period_seconds=60.0, capacity=18.0),
    "gemini": ProviderRateLimitConfig(rate=15.0, period_seconds=60.0, capacity=15.0),
    "alpaca": ProviderRateLimitConfig(rate=150.0, period_seconds=60.0, capacity=150.0),
    "polygon": ProviderRateLimitConfig(rate=5.0, period_seconds=60.0, capacity=5.0),
}


@dataclass(frozen=True)
class RateLimitDecision:
    """Checkable outcome of an acquire/try_acquire call."""

    allowed: bool
    provider: str
    reason: Optional[str] = None
    retry_after_seconds: float = 0.0
    remaining_tokens: Optional[float] = None
    remaining_daily: Optional[int] = None


class RateLimitExceededError(RuntimeError):
    """Raised when a provider call exceeds rate limit, daily quota, or open circuit."""

    def __init__(self, decision: RateLimitDecision) -> None:
        self.decision = decision
        self.provider = decision.provider
        self.reason = decision.reason or "rate_limited"
        self.retry_after_seconds = decision.retry_after_seconds
        super().__init__(
            f"Rate limit exceeded for provider '{decision.provider}' "
            f"({self.reason}; retry_after={decision.retry_after_seconds:.2f}s)"
        )


def parse_retry_after(
    value: Optional[Union[str, int, float]],
    *,
    now_epoch: Optional[float] = None,
) -> Optional[float]:
    """Parses RFC 7231 Retry-After headers (delay-seconds or HTTP-date) into non-negative seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return None
        return max(0.0, float(value))

    raw = str(value).strip()
    if not raw:
        return None
    try:
        numeric = float(raw)
        if math.isfinite(numeric):
            return max(0.0, numeric)
    except ValueError:
        pass

    try:
        target_dt = email.utils.parsedate_to_datetime(raw)
        if target_dt is not None:
            ref_epoch = float(now_epoch if now_epoch is not None else time.time())
            return max(0.0, target_dt.timestamp() - ref_epoch)
    except (TypeError, ValueError, OverflowError):
        return None
    return None


@dataclass
class _ProviderBucketState:
    tokens: float
    last_refill_mono: float
    daily_date: Any
    daily_used: int = 0
    consecutive_failures: int = 0
    circuit_open_until_mono: Optional[float] = None


def _default_local_now() -> datetime:
    return datetime.now().astimezone()


class ProviderRateLimiter:
    """Thread- and event-loop-safe rate limiter, daily quota tracker, and circuit breaker."""

    def __init__(
        self,
        limits: Optional[Dict[str, ProviderRateLimitConfig]] = None,
        *,
        monotonic_fn: Callable[[], float] = time.monotonic,
        local_now_fn: Callable[[], datetime] = _default_local_now,
        wall_time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.RLock()
        self._mono_fn = monotonic_fn
        self._local_now_fn = local_now_fn
        self._wall_time_fn = wall_time_fn

        self._configs: Dict[str, ProviderRateLimitConfig] = dict(DEFAULT_PROVIDER_LIMITS)
        if limits:
            for pid, cfg in limits.items():
                self._configs[str(pid).strip().lower()] = cfg

        self._states: Dict[str, _ProviderBucketState] = {}

    def configure_provider(self, provider: str, config: ProviderRateLimitConfig) -> None:
        """Overrides rate-limit, daily-quota, or circuit-breaker parameters at runtime."""
        pid = str(provider).strip().lower()
        if not pid:
            raise ValueError("Provider name cannot be empty")
        with self._lock:
            self._configs[pid] = config
            if pid in self._states:
                st = self._states[pid]
                cap = self._effective_capacity(config)
                if cap is not None:
                    st.tokens = min(st.tokens, cap)

    def get_config(self, provider: str) -> ProviderRateLimitConfig:
        """Returns active configuration for a provider (unconfigured defaults to unlimited)."""
        pid = str(provider).strip().lower()
        with self._lock:
            return self._configs.get(pid, ProviderRateLimitConfig())

    @staticmethod
    def _effective_capacity(cfg: ProviderRateLimitConfig) -> Optional[float]:
        if cfg.rate is None or cfg.rate <= 0:
            return None
        if cfg.capacity is not None and cfg.capacity > 0:
            return float(cfg.capacity)
        return float(cfg.rate)

    def _get_or_init_state(self, pid: str, cfg: ProviderRateLimitConfig) -> _ProviderBucketState:
        now_mono = self._mono_fn()
        now_local = self._local_now_fn()
        today = now_local.date()

        st = self._states.get(pid)
        if st is None:
            cap = self._effective_capacity(cfg)
            st = _ProviderBucketState(
                tokens=cap if cap is not None else 0.0,
                last_refill_mono=now_mono,
                daily_date=today,
                daily_used=0,
            )
            self._states[pid] = st
            return st

        # Reset daily counter when crossing local midnight (00:00)
        if st.daily_date != today:
            st.daily_date = today
            st.daily_used = 0

        # Refill token bucket
        cap = self._effective_capacity(cfg)
        if cap is not None and cfg.rate and cfg.period_seconds > 0:
            elapsed = max(0.0, now_mono - st.last_refill_mono)
            refill_per_sec = float(cfg.rate) / float(cfg.period_seconds)
            st.tokens = min(cap, st.tokens + elapsed * refill_per_sec)
        st.last_refill_mono = now_mono

        # Clear expired circuit breaker cooldown
        if st.circuit_open_until_mono is not None and now_mono >= st.circuit_open_until_mono:
            st.circuit_open_until_mono = None

        return st

    @staticmethod
    def _seconds_until_local_midnight(now_local: datetime) -> float:
        tomorrow = now_local.date() + timedelta(days=1)
        midnight = datetime.combine(tomorrow, dt_time.min, tzinfo=now_local.tzinfo)
        return max(1.0, (midnight - now_local).total_seconds())

    def try_acquire(self, provider: str, *, cost: int = 1) -> RateLimitDecision:
        """Non-blocking quota/rate/circuit check returning a checkable RateLimitDecision."""
        if cost <= 0:
            raise ValueError("cost must be positive")
        pid = str(provider).strip().lower()
        if not pid:
            raise ValueError("provider cannot be empty")

        with self._lock:
            cfg = self.get_config(pid)
            now_mono = self._mono_fn()
            now_local = self._local_now_fn()
            st = self._get_or_init_state(pid, cfg)

            cap = self._effective_capacity(cfg)
            rem_daily_before = (cfg.daily_limit - st.daily_used) if cfg.daily_limit is not None else None

            if st.circuit_open_until_mono is not None and st.circuit_open_until_mono > now_mono:
                return RateLimitDecision(
                    allowed=False,
                    provider=pid,
                    reason="circuit_open",
                    retry_after_seconds=round(st.circuit_open_until_mono - now_mono, 4),
                    remaining_tokens=round(st.tokens, 4) if cap is not None else None,
                    remaining_daily=max(0, rem_daily_before) if rem_daily_before is not None else None,
                )

            if cfg.daily_limit is not None and (st.daily_used + cost) > cfg.daily_limit:
                return RateLimitDecision(
                    allowed=False,
                    provider=pid,
                    reason="daily_quota_exceeded",
                    retry_after_seconds=round(self._seconds_until_local_midnight(now_local), 2),
                    remaining_tokens=round(st.tokens, 4) if cap is not None else None,
                    remaining_daily=max(0, cfg.daily_limit - st.daily_used),
                )

            if cap is not None and cfg.rate and cfg.period_seconds > 0:
                if cost > cap:
                    return RateLimitDecision(
                        allowed=False,
                        provider=pid,
                        reason="token_bucket_exhausted",
                        retry_after_seconds=float("inf"),
                        remaining_tokens=round(st.tokens, 4),
                        remaining_daily=max(0, rem_daily_before) if rem_daily_before is not None else None,
                    )
                if st.tokens + 1e-9 < float(cost):
                    deficit = float(cost) - st.tokens
                    refill_per_sec = float(cfg.rate) / float(cfg.period_seconds)
                    wait_sec = deficit / refill_per_sec if refill_per_sec > 0 else 1.0
                    return RateLimitDecision(
                        allowed=False,
                        provider=pid,
                        reason="token_bucket_exhausted",
                        retry_after_seconds=round(max(0.0, wait_sec), 4),
                        remaining_tokens=round(st.tokens, 4),
                        remaining_daily=max(0, rem_daily_before) if rem_daily_before is not None else None,
                    )
                st.tokens = max(0.0, st.tokens - float(cost))

            if cfg.daily_limit is not None:
                st.daily_used += cost

            rem_daily_after = max(0, cfg.daily_limit - st.daily_used) if cfg.daily_limit is not None else None
            return RateLimitDecision(
                allowed=True,
                provider=pid,
                reason=None,
                retry_after_seconds=0.0,
                remaining_tokens=round(st.tokens, 4) if cap is not None else None,
                remaining_daily=rem_daily_after,
            )

    async def acquire(
        self,
        provider: str,
        *,
        wait: bool = False,
        max_wait_seconds: float = 2.0,
        raise_on_limit: bool = True,
        cost: int = 1,
    ) -> RateLimitDecision:
        """Acquires permission for one upstream call, optionally waiting within a strict bound.

        Never deadlocks or waits indefinitely: daily exhaustion and open circuits
        exceeding `max_wait_seconds` immediately return denied or raise `RateLimitExceededError`.
        """
        deadline = self._mono_fn() + max(0.0, float(max_wait_seconds))
        while True:
            decision = self.try_acquire(provider, cost=cost)
            if decision.allowed:
                return decision

            if not wait or decision.reason == "daily_quota_exceeded":
                if raise_on_limit:
                    raise RateLimitExceededError(decision)
                return decision

            remaining_budget = deadline - self._mono_fn()
            if (
                not math.isfinite(decision.retry_after_seconds)
                or decision.retry_after_seconds <= 0
                or decision.retry_after_seconds > remaining_budget
            ):
                if raise_on_limit:
                    raise RateLimitExceededError(decision)
                return decision

            await asyncio.sleep(min(decision.retry_after_seconds, max(0.001, remaining_budget)))

    def record_success(self, provider: str) -> None:
        """Resets failure streak and closes any active circuit breaker for provider."""
        pid = str(provider).strip().lower()
        with self._lock:
            cfg = self.get_config(pid)
            st = self._get_or_init_state(pid, cfg)
            st.consecutive_failures = 0
            st.circuit_open_until_mono = None

    def record_failure(
        self,
        provider: str,
        *,
        status_code: Optional[int] = None,
        retry_after: Optional[Union[str, int, float]] = None,
    ) -> float:
        """Records an upstream 429/5xx or transport failure and computes circuit cooldown seconds.

        Respects `Retry-After` when present; otherwise applies exponential backoff
        starting at `config.backoff_base_seconds` (default 30s) up to `backoff_max_seconds`.
        """
        pid = str(provider).strip().lower()
        # Only trip cooldown for throttling/transient server/network faults (or unspecified status)
        should_backoff = status_code is None or status_code == 429 or status_code >= 500
        if not should_backoff:
            return 0.0

        with self._lock:
            cfg = self.get_config(pid)
            st = self._get_or_init_state(pid, cfg)
            now_mono = self._mono_fn()
            st.consecutive_failures += 1

            parsed_retry = parse_retry_after(retry_after, now_epoch=self._wall_time_fn())
            if parsed_retry is not None:
                cooldown = max(1.0, min(parsed_retry, cfg.backoff_max_seconds))
            else:
                exponent = max(0, st.consecutive_failures - 1)
                cooldown = min(cfg.backoff_max_seconds, cfg.backoff_base_seconds * (2 ** exponent))

            new_until = now_mono + cooldown
            if st.circuit_open_until_mono is None or new_until > st.circuit_open_until_mono:
                st.circuit_open_until_mono = new_until
            return round(cooldown, 4)

    def get_status(self, provider: str) -> Dict[str, Any]:
        """Returns non-blocking inspection snapshot of provider tokens, daily quota, and circuit."""
        pid = str(provider).strip().lower()
        with self._lock:
            cfg = self.get_config(pid)
            now_mono = self._mono_fn()
            st = self._get_or_init_state(pid, cfg)
            cap = self._effective_capacity(cfg)
            cooldown_rem = (
                max(0.0, st.circuit_open_until_mono - now_mono)
                if st.circuit_open_until_mono is not None and st.circuit_open_until_mono > now_mono
                else 0.0
            )
            return {
                "provider": pid,
                "remainingTokens": round(st.tokens, 4) if cap is not None else None,
                "capacity": cap,
                "dailyUsed": st.daily_used,
                "dailyLimit": cfg.daily_limit,
                "remainingDaily": max(0, cfg.daily_limit - st.daily_used) if cfg.daily_limit is not None else None,
                "circuitOpen": cooldown_rem > 0.0,
                "retryAfterSeconds": round(cooldown_rem, 4),
                "consecutiveFailures": st.consecutive_failures,
            }


_rate_limiter_instance: Optional[ProviderRateLimiter] = None
_rate_limiter_lock = threading.Lock()


def get_rate_limiter() -> ProviderRateLimiter:
    """Returns shared singleton ProviderRateLimiter instance."""
    global _rate_limiter_instance
    with _rate_limiter_lock:
        if _rate_limiter_instance is None:
            _rate_limiter_instance = ProviderRateLimiter()
        return _rate_limiter_instance


def reset_rate_limiter() -> None:
    """Clears singleton ProviderRateLimiter reference (for isolated testing)."""
    global _rate_limiter_instance
    with _rate_limiter_lock:
        _rate_limiter_instance = None
