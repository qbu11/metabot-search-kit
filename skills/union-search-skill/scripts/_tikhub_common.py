#!/usr/bin/env python3
"""Shared helpers for TikHub-backed domestic platform search scripts.

Invariants:
- Never auto-loads untrusted CWD .env (only trusted kit .env or explicit --env-file)
  and enforces HTTPS-only requests to prevent cross-directory host/token hijacking.
- Redacts secrets BEFORE truncating error messages, including response codes.
- Validates strict HTTP 200 + JSON + business code == 200 (never accepts non-JSON or
  error payloads on HTTP 200).
- Retries ONLY pre-submission connection errors, clean 502/503/504 without business
  denial markers, or TikHub's explicitly uncharged HTTP 400 ("won't be charged" / "不会被扣费").
  Never retries ReadTimeout, auth, quota, balance, captcha, 404, 422, or 429.
"""
from __future__ import annotations

import html
import os
import re
import socket
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import requests

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
_PROXY_CANDIDATES = (
    "http://127.0.0.1:7897",
    "http://127.0.0.1:7890",
    "http://127.0.0.1:10809",
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

_NON_RETRYABLE_CODES = {401, 402, 403, 404, 422, 429}
_NON_RETRYABLE_MARKERS = (
    "quota",
    "balance",
    "insufficient",
    "not enough money",
    "package quota",
    "余额",
    "配额",
    "次数不足",
    "点数不足",
    "unauthorized",
    "forbidden",
    "invalid_api_key",
    "bad credentials",
    "captcha",
    "验证",
    "风控",
    "rate limit",
    "too many",
    "validation",
)
_UNCHARGED_400_MARKERS = (
    "won't be charged",
    "not be charged",
    "不会被扣费",
    "不扣费",
)


def _read_env_file(path: Path) -> int:
    if not path.is_file():
        return 0
    loaded = 0
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


def load_env_candidates(
    extra_env_file: Optional[str] = None,
    script_path: Optional[str | Path] = None,
) -> int:
    """Load trusted kit .env files (and optional explicit --env-file) without auto-reading CWD .env."""
    candidates: list[Path] = []
    if extra_env_file:
        candidates.append(Path(extra_env_file).expanduser())

    here = Path(script_path).resolve() if script_path else Path(__file__).resolve()
    for parent in here.parents:
        env_candidate = parent / ".env"
        if env_candidate not in candidates:
            candidates.append(env_candidate)
        if parent.name == "metabot-search-kit":
            break

    total = 0
    seen: set[str] = set()
    for p in candidates:
        try:
            key = str(p.resolve())
        except OSError:
            key = str(p)
        if key in seen:
            continue
        seen.add(key)
        total += _read_env_file(p)
    return total


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_proxy_mode() -> Tuple[Optional[str], bool]:
    """Return (proxy_url_or_none, force_direct).

    When SEARCH_PROXY is explicitly none/off/direct, force_direct=True so requests
    ignores ambient HTTP_PROXY/HTTPS_PROXY environment variables too.
    """
    explicit = os.getenv("SEARCH_PROXY", "").strip()
    if explicit:
        if explicit.lower() in ("none", "off", "direct"):
            return None, True
        return explicit, False
    for env_key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        existing = os.getenv(env_key, "").strip()
        if existing:
            return existing, False
    for candidate in _PROXY_CANDIDATES:
        port = int(candidate.rsplit(":", 1)[1])
        if _port_open("127.0.0.1", port):
            return candidate, False
    return None, False


def resolve_proxy() -> str:
    proxy, _ = resolve_proxy_mode()
    return proxy or ""


def apply_proxy_env() -> str:
    """Apply resolved proxy to env when active (kept for backward compatibility)."""
    proxy, force_direct = resolve_proxy_mode()
    if force_direct:
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            os.environ.pop(k, None)
        return ""
    if proxy:
        os.environ["http_proxy"] = proxy
        os.environ["https_proxy"] = proxy
    return proxy or ""


def redact_secrets(text: Any, extra_secret: str = "") -> str:
    """Redact all loaded credentials from the FULL string (always call BEFORE truncation)."""
    out = str(text if text is not None else "")
    secrets: list[str] = []
    if extra_secret and len(extra_secret) >= 8:
        secrets.append(extra_secret)
    for k, v in os.environ.items():
        if v and len(v) >= 8 and any(tok in k.upper() for tok in ("KEY", "TOKEN", "SECRET", "COOKIE", "PASSWORD")):
            secrets.append(v)
    for s in sorted(set(secrets), key=len, reverse=True):
        if s in out:
            out = out.replace(s, "[REDACTED]")
    return out


def safe_truncate(text: Any, max_len: int = 240, extra_secret: str = "") -> str:
    """Redact full text FIRST, then truncate so secrets crossing boundaries never leak."""
    redacted = redact_secrets(text, extra_secret=extra_secret)
    if max_len > 0 and len(redacted) > max_len:
        return redacted[:max_len]
    return redacted


def clean_html_text(text: Any) -> str:
    """Strip HTML tags FIRST, then unescape entities so 'A &lt; B &gt; C' stays intact."""
    if not text:
        return ""
    no_tags = _TAG_RE.sub("", str(text))
    unescaped = html.unescape(no_tags)
    return _WS_RE.sub(" ", unescaped).strip()


def _extract_error_fields(data: Dict[str, Any]) -> Tuple[Optional[int], str]:
    """Extract numeric/raw business code and full raw message text for inspection."""
    raw_code = data.get("code")
    detail = data.get("detail")
    if raw_code is None and isinstance(detail, dict):
        raw_code = detail.get("code")
    code_int: Optional[int] = None
    if isinstance(raw_code, int) and not isinstance(raw_code, bool):
        code_int = raw_code
    elif isinstance(raw_code, str) and raw_code.isdigit():
        code_int = int(raw_code)

    parts: list[str] = []
    if isinstance(detail, dict):
        for k in ("message_zh", "message", "error", "detail"):
            if detail.get(k):
                parts.append(str(detail[k]))
    elif detail:
        parts.append(str(detail))
    for k in ("message_zh", "message", "error", "_raw", "_http_reason"):
        if data.get(k):
            parts.append(str(data[k]))
    return code_int, " | ".join(parts)


def check_tikhub_response(result: Any, platform: str = "tikhub", extra_secret: str = "") -> Tuple[bool, str]:
    """Strict validation: HTTP 200 + parsed JSON + no explicit error + business code == 200."""
    if not isinstance(result, dict):
        return False, f"{platform}: 响应格式异常 ({type(result).__name__})"

    http_status = result.get("_http_status")
    code_int, raw_msg = _extract_error_fields(result)
    safe_msg = safe_truncate(raw_msg, 240, extra_secret=extra_secret)

    if http_status is not None and http_status != 200:
        return False, f"{platform}: HTTP {http_status}: {safe_msg}"

    if result.get("_non_json") or "_raw" in result:
        return False, f"{platform}: HTTP 200 返回非 JSON 响应: {safe_msg}"

    if result.get("success") is False or result.get("error"):
        return False, f"{platform}: 接口返回错误: {safe_msg}"

    raw_code = result.get("code")
    if raw_code is None:
        detail = result.get("detail")
        if detail:
            return False, f"{platform}: 缺少成功业务码: {safe_msg}"
        return False, f"{platform}: 响应缺少业务状态码 code=200"

    if code_int != 200:
        safe_code = safe_truncate(raw_code, 32, extra_secret=extra_secret)
        return False, f"{platform}: API code {safe_code}: {safe_msg}"

    return True, ""


def is_retryable_tikhub_response(data: Dict[str, Any]) -> bool:
    """Retry ONLY pre-submission connection errors, clean 502/503/504, or explicitly uncharged HTTP 400.

    Always checks business rejection codes & EN/ZH quota/captcha/balance markers FIRST.
    Never retries ReadTimeout, 401/402/403/404/422/429, or potentially charged requests.
    """
    if not isinstance(data, dict):
        return False

    # Pre-submission transport flag set by tikhub_request
    if data.get("_http_status") == 0:
        return bool(data.get("_retryable_network", False))

    status = data.get("_http_status")
    code_int, raw_msg = _extract_error_fields(data)
    low_msg = raw_msg.lower()

    # Business denial check takes absolute precedence over HTTP status
    if code_int in _NON_RETRYABLE_CODES:
        return False
    if any(marker in low_msg for marker in _NON_RETRYABLE_MARKERS):
        return False

    if status in (502, 503, 504):
        return True

    if status == 400:
        # Must explicitly state request will NOT be charged
        return any(marker in low_msg for marker in _UNCHARGED_400_MARKERS)

    return False


def build_https_url(host: str, path: str) -> str:
    """Build an HTTPS URL and reject plaintext http:// targets for credentialed calls."""
    h = str(host or "").strip()
    if not h:
        raise ValueError("Empty API host")
    if h.startswith("http://"):
        raise ValueError(f"Refusing plaintext HTTP host for credentialed request: {h}")
    if h.startswith("https://"):
        parsed = urlparse(h)
        if not parsed.netloc:
            raise ValueError(f"Invalid HTTPS host: {h}")
        base = h.rstrip("/")
    else:
        if "://" in h:
            raise ValueError(f"Unsupported URL scheme in host: {h}")
        base = f"https://{h.rstrip('/')}"
    clean_path = path if path.startswith("/") else f"/{path}"
    return f"{base}{clean_path}"


def tikhub_request(
    method: str,
    host: str,
    path: str,
    token: str,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
    max_retries: int = 2,
    retry_delay: float = 1.5,
) -> Dict[str, Any]:
    """Send an authenticated HTTPS JSON request to TikHub with strict retry & proxy control."""
    url = build_https_url(host, path)
    proxy_url, force_direct = resolve_proxy_mode()
    proxies = {"http": None, "https": None} if force_direct else (
        {"http": proxy_url, "https": proxy_url} if proxy_url else None
    )

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": DEFAULT_UA,
    }
    if json_body is not None:
        headers["Content-Type"] = "application/json"

    attempts = max(1, int(max_retries))
    last_data: Dict[str, Any] = {"_http_status": 0, "message": "no attempt", "_retryable_network": False}

    for attempt in range(attempts):
        try:
            req_kwargs: Dict[str, Any] = {
                "method": method.upper(),
                "url": url,
                "params": params,
                "json": json_body,
                "headers": headers,
                "timeout": timeout,
            }
            if proxies is not None:
                req_kwargs["proxies"] = proxies
            resp = requests.request(**req_kwargs)
            text = resp.text
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    data = parsed
                else:
                    data = {"_non_json": True, "_raw": safe_truncate(text, 500, extra_secret=token)}
            except ValueError:
                data = {
                    "_non_json": True,
                    "_http_reason": resp.reason,
                    "_raw": safe_truncate(text, 500, extra_secret=token),
                }
            data["_http_status"] = resp.status_code
        except requests.exceptions.ReadTimeout as exc:
            # Request may already have been billed server-side; DO NOT retry
            data = {
                "_http_status": 0,
                "_http_reason": "ReadTimeout",
                "_retryable_network": False,
                "message": safe_truncate(str(exc), 240, extra_secret=token),
            }
        except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError) as exc:
            data = {
                "_http_status": 0,
                "_http_reason": type(exc).__name__,
                "_retryable_network": True,
                "message": safe_truncate(str(exc), 240, extra_secret=token),
            }
        except requests.RequestException as exc:
            data = {
                "_http_status": 0,
                "_http_reason": type(exc).__name__,
                "_retryable_network": False,
                "message": safe_truncate(str(exc), 240, extra_secret=token),
            }

        last_data = data
        ok, _ = check_tikhub_response(data, extra_secret=token)
        if ok or attempt >= attempts - 1:
            return data
        if not is_retryable_tikhub_response(data):
            return data
        time.sleep(retry_delay * (attempt + 1))

    return last_data
