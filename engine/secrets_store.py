"""Secure BYOK API Key & Provider Credential Store for Momentum Swing Terminal.

Security invariants (per REVISED Plan Fix 3):
1. Prefer native macOS Security.framework bindings via PyObjC when installed
   (in-process C API calls; zero subprocess argv exposure).
2. The macOS `/usr/bin/security` CLI is intentionally NOT used for writing
   secrets:
   # macOS Keychain CLI 因無法安全傳遞密碼而停用，見 REVISED 文件修正 3
3. When PyObjC Security.framework is unavailable (or when an explicit
   `TERMINAL_SECRETS_PATH` / test isolation path is active), secrets are saved
   via atomic temp-file creation with `0o600` permissions in
   `~/Library/Application Support/com.harryng.momentum-terminal/secrets.json`.
4. Plaintext secrets are never written to SQLite `preferences`, WebKit
   `localStorage`, exception messages, status dicts, or application logs.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

logger = logging.getLogger("tradingview.secrets")

KEYCHAIN_SERVICE_PREFIX = "com.harryng.momentum-terminal"
DEFAULT_SECRETS_DIR = Path.home() / "Library" / "Application Support" / "com.harryng.momentum-terminal"
DEFAULT_SECRETS_PATH = DEFAULT_SECRETS_DIR / "secrets.json"

_VALID_CATEGORIES = ("ai", "fundamentals_news", "market_bars", "compliance")


class SecretsStoreError(RuntimeError):
    """Raised when reading or persisting provider credentials fails safely without leaking secrets."""


@dataclass(frozen=True)
class ProviderSpec:
    """Declarative specification of a supported external AI or market-data provider."""

    provider_id: str
    category: str
    display_name: str
    api_key_envs: Tuple[str, ...]
    api_secret_envs: Tuple[str, ...] = ()
    requires_key: bool = True
    requires_secret: bool = False
    is_credential_secret: bool = True
    quota_summary: str = ""


SUPPORTED_PROVIDERS: Dict[str, ProviderSpec] = {
    "openrouter": ProviderSpec(
        provider_id="openrouter",
        category="ai",
        display_name="OpenRouter (Free Router)",
        api_key_envs=("OPENROUTER_API_KEY",),
        requires_key=True,
        requires_secret=False,
        is_credential_secret=True,
        quota_summary="$0.00 (openrouter/free & :free models)",
    ),
    "gemini": ProviderSpec(
        provider_id="gemini",
        category="ai",
        display_name="Google Gemini",
        api_key_envs=("GEMINI_API_KEY",),
        requires_key=True,
        requires_secret=False,
        is_credential_secret=True,
        quota_summary="Free tier waterfall (gemini-2.5-flash / lite / 2.0-flash)",
    ),
    "finnhub": ProviderSpec(
        provider_id="finnhub",
        category="fundamentals_news",
        display_name="Finnhub",
        api_key_envs=("FINNHUB_API_KEY",),
        requires_key=True,
        requires_secret=False,
        is_credential_secret=True,
        quota_summary="60 req/min free tier",
    ),
    "fmp": ProviderSpec(
        provider_id="fmp",
        category="fundamentals_news",
        display_name="Financial Modeling Prep (FMP)",
        api_key_envs=("FMP_API_KEY",),
        requires_key=True,
        requires_secret=False,
        is_credential_secret=True,
        quota_summary="250 req/day free tier",
    ),
    "alphavantage": ProviderSpec(
        provider_id="alphavantage",
        category="fundamentals_news",
        display_name="Alpha Vantage",
        api_key_envs=("ALPHA_VANTAGE_API_KEY", "ALPHAVANTAGE_API_KEY"),
        requires_key=True,
        requires_secret=False,
        is_credential_secret=True,
        quota_summary="25 req/day (5 req/min) free tier",
    ),
    "alpaca": ProviderSpec(
        provider_id="alpaca",
        category="market_bars",
        display_name="Alpaca Markets",
        api_key_envs=("APCA_API_KEY_ID", "ALPACA_API_KEY"),
        api_secret_envs=("APCA_API_SECRET_KEY", "ALPACA_SECRET_KEY"),
        requires_key=True,
        requires_secret=True,
        is_credential_secret=True,
        quota_summary="Free IEX market data API v2",
    ),
    "polygon": ProviderSpec(
        provider_id="polygon",
        category="market_bars",
        display_name="Polygon.io (Massive)",
        api_key_envs=("POLYGON_API_KEY",),
        requires_key=True,
        requires_secret=False,
        is_credential_secret=True,
        quota_summary="Free delayed EOD bars tier",
    ),
    "sec_edgar": ProviderSpec(
        provider_id="sec_edgar",
        category="compliance",
        display_name="SEC EDGAR (User-Agent)",
        api_key_envs=("SEC_EDGAR_USER_AGENT",),
        requires_key=False,
        requires_secret=False,
        is_credential_secret=False,
        quota_summary="Zero-Auth 8 req/s (User-Agent contact header)",
    ),
}


def mask_key(key: Optional[str]) -> str:
    """Masks an API key so only the trailing 4 characters remain visible.

    Keys with 4 or fewer characters are masked completely so the full secret
    is never exposed.
    """
    if not key or not isinstance(key, str):
        return ""
    clean = key.strip()
    if not clean:
        return ""
    if len(clean) <= 4:
        return "*" * len(clean)
    return f"****{clean[-4:]}"


def _extract_last4(key: Optional[str]) -> Optional[str]:
    """Returns trailing 4 chars only if key exceeds 4 chars; otherwise None."""
    if not key or not isinstance(key, str):
        return None
    clean = key.strip()
    if len(clean) <= 4:
        return None
    return clean[-4:]


def _contains_control_chars(value: str) -> bool:
    """Rejects NUL/CR/LF/control bytes that could cause HTTP header injection."""
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_test_runtime() -> bool:
    return bool(
        "pytest" in sys.modules
        or "unittest" in sys.modules
        or os.environ.get("PYTEST_CURRENT_TEST")
    )


def get_default_secrets_path() -> Path:
    """Resolves secrets JSON path with explicit test-isolation safeguards."""
    env_path = os.environ.get("TERMINAL_SECRETS_PATH")
    if env_path and env_path.strip():
        return Path(env_path.strip()).expanduser().resolve()
    if _is_test_runtime():
        return (Path(tempfile.gettempdir()) / "momentum_test_secrets.json").resolve()
    return DEFAULT_SECRETS_PATH.resolve()


class _PyObjCKeychainBackend:
    """Optional in-process macOS Keychain backend using PyObjC Security framework.

    Never invokes external CLI processes so plaintext credentials never appear
    in process argument vectors (`argv`).
    """

    def __init__(self, security_module: Any) -> None:
        self._sec = security_module

    @classmethod
    def try_create(cls) -> Optional["_PyObjCKeychainBackend"]:
        if sys.platform != "darwin":
            return None
        try:
            import Security  # type: ignore
        except ImportError:
            # macOS Keychain CLI 因無法安全傳遞密碼而停用，見 REVISED 文件修正 3
            return None
        required = ("SecItemAdd", "SecItemCopyMatching", "SecItemUpdate", "SecItemDelete")
        if not all(hasattr(Security, attr) for attr in required):
            return None
        return cls(Security)

    @staticmethod
    def _service_name(provider_id: str) -> str:
        return f"{KEYCHAIN_SERVICE_PREFIX}.{provider_id}"

    def _base_query(self, provider_id: str, account: str) -> Dict[Any, Any]:
        return {
            self._sec.kSecClass: self._sec.kSecClassGenericPassword,
            self._sec.kSecAttrService: self._service_name(provider_id),
            self._sec.kSecAttrAccount: account,
        }

    def read_item(self, provider_id: str, account: str = "primary") -> Optional[str]:
        query = self._base_query(provider_id, account)
        query[self._sec.kSecReturnData] = True
        query[self._sec.kSecMatchLimit] = self._sec.kSecMatchLimitOne
        status, data = self._sec.SecItemCopyMatching(query, None)
        if status == 0 and data is not None:
            try:
                return bytes(data).decode("utf-8")
            except Exception:
                return None
        return None

    def write_item(self, provider_id: str, value: str, account: str = "primary") -> bool:
        encoded = value.encode("utf-8")
        query = self._base_query(provider_id, account)
        status, _ = self._sec.SecItemCopyMatching(query, None)
        if status == 0:
            upd_status = self._sec.SecItemUpdate(query, {self._sec.kSecValueData: encoded})
            return int(upd_status) == 0
        add_query = dict(query)
        add_query[self._sec.kSecValueData] = encoded
        add_status = self._sec.SecItemAdd(add_query, None)
        return int(add_status) == 0

    def delete_item(self, provider_id: str, account: str = "primary") -> bool:
        query = self._base_query(provider_id, account)
        status = self._sec.SecItemDelete(query)
        return int(status) == 0


class SecretsStore:
    """Thread-safe local credential store with strict zero-leakage guarantees."""

    def __init__(
        self,
        secrets_path: Optional[Union[str, Path]] = None,
        *,
        use_keychain: Optional[bool] = None,
        keychain_backend: Optional[Any] = None,
    ) -> None:
        self._lock = threading.RLock()
        explicit_env_path = bool((os.environ.get("TERMINAL_SECRETS_PATH") or "").strip())
        self.secrets_path: Path = (
            Path(secrets_path).expanduser().resolve()
            if secrets_path is not None
            else get_default_secrets_path()
        )

        # Isolate explicit paths / test runs away from the user's real Keychain.
        isolated = secrets_path is not None or explicit_env_path or _is_test_runtime()
        if keychain_backend is not None:
            self._keychain = keychain_backend
        elif use_keychain is False or (use_keychain is None and isolated):
            # macOS Keychain CLI 因無法安全傳遞密碼而停用，見 REVISED 文件修正 3
            self._keychain = None
        else:
            # macOS Keychain CLI 因無法安全傳遞密碼而停用，見 REVISED 文件修正 3
            self._keychain = _PyObjCKeychainBackend.try_create()

    @property
    def storage_backend(self) -> str:
        """Returns active primary secret storage backend ('keychain' or 'file')."""
        return "keychain" if self._keychain is not None else "file"

    @staticmethod
    def _validate_provider_id(provider_id: str) -> ProviderSpec:
        clean = str(provider_id or "").strip().lower()
        spec = SUPPORTED_PROVIDERS.get(clean)
        if spec is None:
            raise ValueError(f"Unsupported provider_id: {clean!r}")
        return spec

    def _read_file_store(self) -> Dict[str, Any]:
        if not self.secrets_path.exists():
            return {"version": 1, "providers": {}}
        try:
            raw = self.secrets_path.read_text(encoding="utf-8")
            if not raw.strip():
                return {"version": 1, "providers": {}}
            data = json.loads(raw)
            if not isinstance(data, dict):
                return {"version": 1, "providers": {}}
            providers = data.get("providers")
            if not isinstance(providers, dict):
                providers = {}
            return {"version": int(data.get("version") or 1), "providers": providers}
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Failed to read secrets file metadata (%s)", type(exc).__name__)
            return {"version": 1, "providers": {}}

    def _write_file_store(self, data: Dict[str, Any]) -> None:
        parent = self.secrets_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

        fd, tmp_name = tempfile.mkstemp(prefix=".secrets.", suffix=".tmp", dir=str(parent))
        tmp_path = Path(tmp_name)
        try:
            os.chmod(tmp_path, 0o600)
            payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.secrets_path)
            os.chmod(self.secrets_path, 0o600)
        except Exception as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise SecretsStoreError(f"Unable to persist credentials store safely ({type(exc).__name__})") from None

    @staticmethod
    def _first_env_value(env_names: Tuple[str, ...]) -> Optional[str]:
        for name in env_names:
            val = os.environ.get(name)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return None

    def _resolve_stored_entry(self, provider_id: str) -> Dict[str, Any]:
        store = self._read_file_store()
        entry = store["providers"].get(provider_id)
        return dict(entry) if isinstance(entry, dict) else {}

    def _resolve_pair_with_source(self, provider_id: str) -> Tuple[Optional[str], Optional[str], str, Dict[str, str], Dict[str, Any]]:
        spec = self._validate_provider_id(provider_id)
        entry = self._resolve_stored_entry(spec.provider_id)
        cfg = dict(entry.get("config") or {}) if isinstance(entry.get("config"), dict) else {}

        key_val: Optional[str] = None
        secret_val: Optional[str] = None
        source = "none"

        if self._keychain is not None:
            try:
                kc_key = self._keychain.read_item(spec.provider_id, "api_key")
                kc_sec = self._keychain.read_item(spec.provider_id, "api_secret") if spec.api_secret_envs else None
                if kc_key:
                    key_val = kc_key.strip()
                    secret_val = kc_sec.strip() if kc_sec else None
                    source = "keychain"
            except Exception as exc:
                logger.warning("Keychain read error for %s (%s)", spec.provider_id, type(exc).__name__)

        if source == "none":
            f_key = entry.get("api_key")
            f_sec = entry.get("api_secret")
            if isinstance(f_key, str) and f_key.strip():
                key_val = f_key.strip()
                source = "file"
            if isinstance(f_sec, str) and f_sec.strip():
                secret_val = f_sec.strip()
                if source == "none":
                    source = "file"
            if source == "none" and cfg:
                source = "file"

        if not key_val:
            env_key = self._first_env_value(spec.api_key_envs)
            if env_key:
                key_val = env_key
                if source == "none":
                    source = "env"

        if not secret_val and spec.api_secret_envs:
            env_sec = self._first_env_value(spec.api_secret_envs)
            if env_sec:
                secret_val = env_sec
                if source == "none":
                    source = "env"

        return key_val, secret_val, source, cfg, entry

    def set_provider_credentials(
        self,
        provider_id: str,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        config: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Installs or updates provider credentials and/or non-secret config safely."""
        spec = self._validate_provider_id(provider_id)

        clean_key: Optional[str] = None
        if api_key is not None:
            if not isinstance(api_key, str) or _contains_control_chars(api_key):
                raise ValueError(f"Invalid api_key format for provider {spec.provider_id}")
            clean_key = api_key.strip()
            if not clean_key:
                raise ValueError(f"api_key cannot be empty for provider {spec.provider_id}")

        clean_secret: Optional[str] = None
        if api_secret is not None:
            if not isinstance(api_secret, str) or _contains_control_chars(api_secret):
                raise ValueError(f"Invalid api_secret format for provider {spec.provider_id}")
            clean_secret = api_secret.strip()
            if not clean_secret:
                raise ValueError(f"api_secret cannot be empty for provider {spec.provider_id}")

        clean_cfg: Optional[Dict[str, str]] = None
        if config is not None:
            if not isinstance(config, dict):
                raise ValueError("config must be a mapping of string keys to string values")
            clean_cfg = {}
            for k, v in config.items():
                ks = str(k).strip()
                vs = str(v).strip()
                if not ks or _contains_control_chars(ks) or _contains_control_chars(vs):
                    raise ValueError(f"Invalid config entry for provider {spec.provider_id}")
                clean_cfg[ks] = vs

        if clean_key is None and clean_secret is None and clean_cfg is None:
            raise ValueError("At least one of api_key, api_secret, or config must be provided")

        with self._lock:
            store = self._read_file_store()
            existing = dict(store["providers"].get(spec.provider_id) or {})
            merged_cfg = dict(existing.get("config") or {})
            if clean_cfg is not None:
                merged_cfg.update(clean_cfg)

            stored_in_keychain = False
            if self._keychain is not None and (clean_key is not None or clean_secret is not None):
                try:
                    ok = True
                    if clean_key is not None:
                        ok = ok and bool(self._keychain.write_item(spec.provider_id, clean_key, "api_key"))
                    if clean_secret is not None:
                        ok = ok and bool(self._keychain.write_item(spec.provider_id, clean_secret, "api_secret"))
                    stored_in_keychain = ok
                except Exception as exc:
                    logger.warning("Keychain write fallback to 0600 file for %s (%s)", spec.provider_id, type(exc).__name__)
                    stored_in_keychain = False

            if not stored_in_keychain:
                if clean_key is not None:
                    existing["api_key"] = clean_key
                if clean_secret is not None:
                    existing["api_secret"] = clean_secret
            else:
                # Avoid leaving duplicate plaintext copy in file when Keychain write succeeded
                existing.pop("api_key", None)
                existing.pop("api_secret", None)

            if merged_cfg:
                existing["config"] = merged_cfg
            existing["updated_at"] = int(time.time())
            store["providers"][spec.provider_id] = existing
            self._write_file_store(store)

        logger.info("Updated credentials for provider %s via %s", spec.provider_id, "keychain" if stored_in_keychain else "file")
        return self.get_provider_status(spec.provider_id)

    def delete_provider_credentials(self, provider_id: str) -> bool:
        """Removes stored credentials and test metadata for a provider."""
        spec = self._validate_provider_id(provider_id)
        removed = False

        with self._lock:
            if self._keychain is not None:
                for account in ("api_key", "api_secret"):
                    try:
                        if self._keychain.delete_item(spec.provider_id, account):
                            removed = True
                    except Exception as exc:
                        logger.warning("Keychain delete notice for %s (%s)", spec.provider_id, type(exc).__name__)

            store = self._read_file_store()
            if spec.provider_id in store["providers"]:
                store["providers"].pop(spec.provider_id, None)
                self._write_file_store(store)
                removed = True

        if removed:
            logger.info("Removed stored credentials for provider %s", spec.provider_id)
        return removed

    def record_test_result(
        self,
        provider_id: str,
        ok: bool,
        tested_at: Optional[int] = None,
    ) -> None:
        """Persists non-secret connectivity probe outcome for UI status display."""
        spec = self._validate_provider_id(provider_id)
        ts = int(tested_at if tested_at is not None else time.time())
        with self._lock:
            store = self._read_file_store()
            entry = dict(store["providers"].get(spec.provider_id) or {})
            entry["last_test_ok"] = bool(ok)
            entry["last_tested_at"] = ts
            store["providers"][spec.provider_id] = entry
            self._write_file_store(store)

    def get_secret(self, provider_id: str) -> Optional[str]:
        """Returns active primary credential for internal backend client use."""
        with self._lock:
            key_val, _, _, _, _ = self._resolve_pair_with_source(provider_id)
            return key_val

    def get_secret_pair(self, provider_id: str) -> Tuple[Optional[str], Optional[str]]:
        """Returns active (api_key, api_secret) pair for internal backend client use."""
        with self._lock:
            key_val, secret_val, _, _, _ = self._resolve_pair_with_source(provider_id)
            return key_val, secret_val

    def get_provider_config(self, provider_id: str) -> Dict[str, str]:
        """Returns non-secret configuration dictionary for a provider."""
        with self._lock:
            spec = self._validate_provider_id(provider_id)
            key_val, _, _, cfg, _ = self._resolve_pair_with_source(spec.provider_id)
            result = dict(cfg)
            if spec.provider_id == "sec_edgar" and "user_agent" not in result and key_val:
                result["user_agent"] = key_val
            return result

    def get_provider_status(self, provider_id: str) -> Dict[str, Any]:
        """Returns masked, safe-for-HTTP provider status matching ProviderStatus contract."""
        with self._lock:
            spec = self._validate_provider_id(provider_id)
            key_val, secret_val, source, cfg, entry = self._resolve_pair_with_source(spec.provider_id)

            if spec.requires_secret:
                configured = bool(key_val and secret_val)
            elif spec.requires_key:
                configured = bool(key_val)
            else:
                configured = bool(key_val or cfg)

            safe_cfg = {str(k): str(v) for k, v in cfg.items()}
            if spec.provider_id == "sec_edgar" and "user_agent" not in safe_cfg and key_val:
                safe_cfg["user_agent"] = key_val

            last_test_raw = entry.get("last_test_ok")
            last_tested_raw = entry.get("last_tested_at")

            return {
                "providerId": spec.provider_id,
                "category": spec.category,
                "displayName": spec.display_name,
                "configured": configured,
                "keyLast4": _extract_last4(key_val) if spec.is_credential_secret else None,
                "maskedKey": mask_key(key_val) if spec.is_credential_secret else "",
                "hasSecret": bool(secret_val),
                "requiresKey": spec.requires_key,
                "requiresSecret": spec.requires_secret,
                "source": source,
                "quotaSummary": spec.quota_summary,
                "lastTestOk": bool(last_test_raw) if last_test_raw is not None else None,
                "lastTestedAt": int(last_tested_raw) if last_tested_raw is not None else None,
                "config": safe_cfg,
            }

    def list_provider_statuses(self) -> List[Dict[str, Any]]:
        """Returns masked statuses for all supported providers in canonical order."""
        with self._lock:
            return [self.get_provider_status(pid) for pid in SUPPORTED_PROVIDERS]

    def iter_active_secret_values(self) -> Iterable[str]:
        """Yields unique active plaintext secret strings for log-redaction registration.

        Never logs or prints returned values.
        """
        with self._lock:
            seen = set()
            collected: List[str] = []
            for pid, spec in SUPPORTED_PROVIDERS.items():
                if not spec.is_credential_secret:
                    continue
                key_val, secret_val, _, _, _ = self._resolve_pair_with_source(pid)
                for candidate in (key_val, secret_val):
                    if candidate and candidate not in seen:
                        seen.add(candidate)
                        collected.append(candidate)
            return tuple(collected)

    def __repr__(self) -> str:
        return f"<SecretsStore backend={self.storage_backend!r} path={str(self.secrets_path)!r}>"


_store_instance: Optional[SecretsStore] = None
_store_requested_path: Optional[Path] = None
_store_lock = threading.Lock()


def get_secrets_store(
    secrets_path: Optional[Union[str, Path]] = None,
    *,
    use_keychain: Optional[bool] = None,
) -> SecretsStore:
    """Returns thread-safe shared SecretsStore singleton, rebinding if path changes."""
    global _store_instance, _store_requested_path
    with _store_lock:
        target = (
            Path(secrets_path).expanduser().resolve()
            if secrets_path is not None
            else get_default_secrets_path()
        )
        if _store_instance is None or _store_requested_path != target:
            _store_instance = SecretsStore(secrets_path=target, use_keychain=use_keychain)
            _store_requested_path = target
        return _store_instance


def reset_secrets_store() -> None:
    """Clears singleton SecretsStore reference (for isolated testing)."""
    global _store_instance, _store_requested_path
    with _store_lock:
        _store_instance = None
        _store_requested_path = None
