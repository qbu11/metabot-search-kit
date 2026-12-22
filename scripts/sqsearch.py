#!/usr/bin/env python3
"""MetaBot Search Kit — Production Unified Search CLI (sqsearch).

Single cross-harness search core for Claude Code, Codex, Antigravity, and Kimi:
- Zero writes inside metabot-search-kit (no __pycache__, YARS.log, or responses/ clutter).
- Trusted-only .env loading (never auto-reads untrusted CWD .env); redacts secrets & URL credentials
  BEFORE truncation; blocks HTTPS->HTTP redirect leakage on credentialed requests.
- Thread-safe TTL circuit breaker (~/.cache/metabot-search/circuit.json).
- Built-in resilience:
  * read: local html+trafilatura first -> Jina (exact HTTP 402 strips key to 20 RPM anon pool) + strict segmented modes.
  * github: pure requests client with `gh auth token` fallback (scrubs GITHUB_TOKEN/GH_TOKEN from child env).
  * reddit: YARS direct -> transparent Tavily `include_domains=["reddit.com"]` / DDG fallback with strict host validation.
  * social: xiaohongshu (app_v2 + xsec_token), douyin, bilibili, weibo, zhihu (ad-filtered), twitter (SocialData -> TikHub), youtube.
  * wechat: TikHub v2 article search (zero captcha) + ArticleContentFetcher full-text Markdown.
  * doctor: concurrent live probes (<= 10s).
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import contextlib
import io
import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse, urlunparse

import requests

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

# Neutralize yars.py module-level logging.basicConfig(filename="YARS.log") before any import.
logging.basicConfig(handlers=[logging.NullHandler()], level=logging.WARNING, force=True)

KIT_ROOT = Path(__file__).resolve().parent.parent
KIT_SCRIPTS = KIT_ROOT / "scripts"
UNION_SKILL_ROOT = KIT_ROOT / "skills" / "union-search-skill"
UNION_SCRIPTS = UNION_SKILL_ROOT / "scripts"
WECHAT_SCRIPTS = KIT_ROOT / "skills" / "wechat-search" / "scripts"

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
_PROXY_CANDIDATES = (
    "http://127.0.0.1:7897",
    "http://127.0.0.1:7890",
    "http://127.0.0.1:10809",
)
_CREDENTIAL_KEY_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|COOKIE)", re.IGNORECASE)
_URL_CREDS_RE = re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@", re.IGNORECASE)
_TRACKING_QUERY_KEYS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "gclid", "fbclid", "yclid", "mc_cid", "mc_eid", "spm", "ref_src", "ref_url", "igshid", "si",
}
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

_ENV_LOCK = threading.RLock()  # init_runtime_env() re-enters via resolve_proxy_mode()
_CIRCUIT_LOCK = threading.Lock()
_GH_LOCK = threading.Lock()

_LOADED_SECRETS: set[str] = set()
_ENV_INITIALIZED = False
_PROXY_CACHED = False
_PROXY_MODE_CACHE: Tuple[Optional[str], bool] = (None, False)
_GH_TOKEN_CACHE: Optional[str] = None
_GH_TOKEN_TRIED = False

CIRCUIT_TTLS = {
    "QUOTA": 3600,
    "AUTH_ERROR": 3600,
    "CAPTCHA": 1800,
    "RATE_LIMITED": 600,
    "CONNECTION_REFUSED": 180,
    "DOWN": 180,
    "FAILED": 300,
}


class _HTTPStatusError(RuntimeError):
    """Typed HTTP status error so callers check status_code directly instead of string matching."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Environment, Proxy, Redaction & Thread-Safe Circuit Breaker
# ---------------------------------------------------------------------------

def _ensure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _ensure_sys_path(path: Path) -> None:
    p = str(path)
    if p not in sys.path:
        sys.path.insert(0, p)


def sanitize_url_credentials(raw_url: Optional[str]) -> Optional[str]:
    """Strip user:pass@ from URLs before returning in doctor/errors/circuit."""
    if not raw_url:
        return raw_url
    return _URL_CREDS_RE.sub(r"\1[REDACTED]@", str(raw_url))


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if not key:
            continue
        if val and _CREDENTIAL_KEY_RE.search(key) and len(val) >= 8:
            _LOADED_SECRETS.add(val)
        if key not in os.environ:
            os.environ[key] = val


def _collect_env_secrets() -> None:
    for key, val in os.environ.items():
        if val and _CREDENTIAL_KEY_RE.search(key) and len(val) >= 8:
            _LOADED_SECRETS.add(val)


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_proxy_mode(use_cache: bool = True) -> Tuple[Optional[str], bool]:
    global _PROXY_CACHED, _PROXY_MODE_CACHE
    # Explicit SEARCH_PROXY always takes immediate effect (important for tests & runtime override)
    explicit = os.getenv("SEARCH_PROXY", "").strip()
    if explicit:
        if explicit.lower() in ("none", "off", "direct"):
            return None, True
        return explicit, False
    for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        existing = os.getenv(k, "").strip()
        if existing:
            return existing, False
    with _ENV_LOCK:
        if use_cache and _PROXY_CACHED:
            return _PROXY_MODE_CACHE
        found: Optional[str] = None
        for candidate in _PROXY_CANDIDATES:
            port = int(candidate.rsplit(":", 1)[1])
            if _port_open("127.0.0.1", port):
                found = candidate
                break
        _PROXY_MODE_CACHE = (found, False)
        _PROXY_CACHED = True
        return _PROXY_MODE_CACHE


def _requests_proxies() -> Optional[Dict[str, Optional[str]]]:
    proxy, force_direct = resolve_proxy_mode()
    if force_direct:
        return {"http": None, "https": None}
    if proxy:
        return {"http": proxy, "https": proxy}
    return None


def init_runtime_env() -> str:
    """One-time thread-safe initialization of trusted kit .env and proxy mode."""
    global _ENV_INITIALIZED
    with _ENV_LOCK:
        if not _ENV_INITIALIZED:
            _load_env_file(KIT_ROOT / ".env")
            _load_env_file(UNION_SKILL_ROOT / ".env")
            _collect_env_secrets()
            proxy, force_direct = resolve_proxy_mode(use_cache=False)
            if force_direct:
                for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                    os.environ.pop(k, None)
            elif proxy:
                os.environ.setdefault("http_proxy", proxy)
                os.environ.setdefault("https_proxy", proxy)
            _ENV_INITIALIZED = True
            return "" if force_direct else (proxy or "")
    proxy, force_direct = resolve_proxy_mode(use_cache=True)
    return "" if force_direct else (proxy or "")


def redact_secrets(text: Any, extra_secret: str = "") -> str:
    """Always redact URL credentials and loaded secrets on the FULL string BEFORE truncation."""
    out = _URL_CREDS_RE.sub(r"\1[REDACTED]@", str(text if text is not None else ""))
    secrets = set(_LOADED_SECRETS)
    if extra_secret and len(extra_secret) >= 8:
        secrets.add(extra_secret)
    for k, v in list(os.environ.items()):
        if v and len(v) >= 8 and _CREDENTIAL_KEY_RE.search(k):
            secrets.add(v)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def safe_truncate(text: Any, max_len: int = 240, extra_secret: str = "") -> str:
    redacted = redact_secrets(text, extra_secret=extra_secret)
    if max_len > 0 and len(redacted) > max_len:
        return redacted[:max_len]
    return redacted


def _circuit_file() -> Optional[Path]:
    if os.getenv("SQSEARCH_NO_CIRCUIT", "").strip() in ("1", "true", "yes"):
        return None
    custom = os.getenv("SQSEARCH_CIRCUIT_FILE", "").strip()
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".cache" / "metabot-search" / "circuit.json"


def _load_circuit_unlocked() -> Dict[str, Any]:
    path = _circuit_file()
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_circuit() -> Dict[str, Any]:
    with _CIRCUIT_LOCK:
        return _load_circuit_unlocked()


def _save_circuit_unlocked(data: Dict[str, Any]) -> None:
    path = _circuit_file()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def circuit_is_open(name: str, bypass: bool = False) -> Tuple[bool, str]:
    if bypass:
        return False, ""
    with _CIRCUIT_LOCK:
        entry = _load_circuit_unlocked().get(name)
    if not isinstance(entry, dict):
        return False, ""
    if time.time() < float(entry.get("until", 0)):
        return True, str(entry.get("reason") or entry.get("status") or "circuit_open")
    return False, ""


def circuit_trip(name: str, status: str, reason: str, ttl: Optional[int] = None) -> None:
    dur = ttl if ttl is not None else CIRCUIT_TTLS.get(status, 300)
    with _CIRCUIT_LOCK:
        data = _load_circuit_unlocked()
        data[name] = {
            "status": status,
            "reason": safe_truncate(reason, 180),
            "until": round(time.time() + dur, 1),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save_circuit_unlocked(data)


def circuit_reset(name: str) -> None:
    with _CIRCUIT_LOCK:
        data = _load_circuit_unlocked()
        if name in data:
            data.pop(name, None)
            _save_circuit_unlocked(data)


# ---------------------------------------------------------------------------
# Normalization & Response Builders
# ---------------------------------------------------------------------------

def canonicalize_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    url = sanitize_url_credentials(str(raw_url).strip()) or ""
    if not url:
        return ""
    if url.startswith("/r/"):
        url = f"https://www.reddit.com{url}"
    parsed = urlparse(url)
    if parsed.netloc.casefold().endswith("search.yahoo.com"):
        ru_vals = parse_qs(parsed.query).get("RU")
        if not ru_vals:
            m = re.search(r"/RU=([^/]+)/", parsed.path)
            if m:
                ru_vals = [m.group(1)]
        if ru_vals:
            url = unquote(ru_vals[0])
            parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return url
    kept_pairs = []
    for pair in parsed.query.split("&"):
        if not pair:
            continue
        k = pair.split("=", 1)[0].casefold()
        if k in _TRACKING_QUERY_KEYS or k.startswith("utm_"):
            continue
        kept_pairs.append(pair)
    return urlunparse((
        parsed.scheme.casefold(),
        parsed.netloc.casefold(),
        parsed.path,
        parsed.params,
        "&".join(kept_pairs),
        "",
    ))


def trim_snippet(text: Any, max_chars: int = 500) -> str:
    """Redact secrets BEFORE truncating so boundary-crossing credentials never leak."""
    if text is None:
        return ""
    redacted = redact_secrets(str(text))
    cleaned = re.sub(r"\s+", " ", redacted).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        if max_chars <= 3:
            return cleaned[:max_chars]
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def classify_error(err_msg: str, status_code: Optional[int] = None) -> str:
    low = (err_msg or "").casefold()
    if status_code == 402 or any(
        tok in low
        for tok in ("package quota", "quota exceeded", "insufficient quota", "quota", "balance", "payment required", "http 402", "余额", "配额")
    ):
        return "QUOTA"
    if status_code == 401 or any(
        tok in low
        for tok in (
            "invalid_api_key", "invalid api key", "api_key_service_blocked",
            "unauthorized", "authentication failed", "bad credentials", "missing api", "missing tikhub",
            "缺少", "未配置", "环境变量", "为空",
        )
    ):
        return "AUTH_ERROR"
    if status_code == 429 or any(tok in low for tok in ("rate limit", "too many requests", "http 429")):
        return "RATE_LIMITED"
    if any(tok in low for tok in ("captcha", "antispider", "captcha_blocked", "验证码", "安全验证")):
        return "CAPTCHA"
    if any(tok in low for tok in ("connection refused", "errno 61", "econnrefused")):
        return "CONNECTION_REFUSED"
    if any(tok in low for tok in ("timed out", "timeout", "readtimeout", "connecttimeout")):
        return "TIMEOUT"
    return "FAILED"


def _build_response(
    *,
    success: bool,
    status: str,
    source: str,
    query: str,
    results: List[Dict[str, Any]],
    error: Optional[str],
    local_init_ms: float,
    network_io_ms: float,
    total_ms: float,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    net_ms = round(max(0.0, network_io_ms), 3)
    tot_ms = round(max(net_ms, total_ms), 3)
    init_ms = round(min(max(0.0, local_init_ms), max(0.0, tot_ms - net_ms)), 3)
    payload: Dict[str, Any] = {
        "success": success,
        "status": status,
        "source": source,
        "query": redact_secrets(query),
        "count": len(results),
        "results": results,
        "error": safe_truncate(error, 300) if error else None,
        "timing": {
            "local_init_ms": init_ms,
            "network_io_ms": net_ms,
            "total_ms": tot_ms,
        },
    }
    if extra:
        payload.update(extra)
    return payload


def _normalize_search_items(items: List[Dict[str, Any]], max_snippet: int, default_source: str = "") -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = ""
        for k in ("url", "html_url", "link", "href", "permalink", "arcurl", "source_url"):
            if item.get(k):
                url = canonicalize_url(str(item[k]))
                break
        title = trim_snippet(item.get("title") or item.get("full_name") or item.get("name") or "", 220)
        snippet_raw = (
            item.get("snippet")
            or item.get("content")
            or item.get("description")
            or item.get("excerpt")
            or item.get("body")
            or item.get("desc")
            or item.get("summary")
            or item.get("text")
            or ""
        )
        entry: Dict[str, Any] = {
            "title": title,
            "url": url,
            "snippet": trim_snippet(snippet_raw, max_snippet),
        }
        src = item.get("source") or item.get("_source_platform") or default_source
        if src:
            entry["source"] = str(src)
        for opt_key in ("score", "stars", "stargazers_count", "language", "author", "subreddit", "published_at", "date", "account"):
            if item.get(opt_key) not in (None, ""):
                val = item[opt_key]
                entry[opt_key] = redact_secrets(val) if isinstance(val, str) else val
        normalized.append(entry)
    return normalized


# ---------------------------------------------------------------------------
# 1. Web Search (tavily -> searxng -> ddg with circuit breaker)
# ---------------------------------------------------------------------------

def _tavily_search_raw(
    query: str,
    max_results: int,
    depth: str,
    include_domains: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    key = os.getenv("TAVILY_API_KEY", "").strip()
    if not key:
        raise RuntimeError("环境变量 TAVILY_API_KEY 为空")
    payload: Dict[str, Any] = {
        "api_key": key,
        "query": query,
        "max_results": max_results,
        "search_depth": depth,
        "include_answer": not bool(include_domains),
    }
    if include_domains:
        payload["include_domains"] = list(include_domains)
    proxies = _requests_proxies()
    # allow_redirects=False prevents 307/308 HTTPS->HTTP redirect from leaking POST body api_key
    kwargs: Dict[str, Any] = {
        "json": payload,
        "headers": {"Content-Type": "application/json"},
        "timeout": 30,
        "allow_redirects": False,
    }
    if proxies is not None:
        kwargs["proxies"] = proxies
    resp = requests.post("https://api.tavily.com/search", **kwargs)
    if 300 <= resp.status_code < 400:
        raise _HTTPStatusError(resp.status_code, f"HTTP {resp.status_code}: unexpected redirect refused")
    if resp.status_code != 200:
        raise _HTTPStatusError(resp.status_code, f"HTTP {resp.status_code}: {safe_truncate(resp.text, 200, key)}")
    data = resp.json()
    items = [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "content": r.get("content", ""),
            "score": r.get("score", 0),
        }
        for r in data.get("results", [])
    ]
    return items, data.get("answer")


def _searxng_search_raw(query: str, max_results: int) -> List[Dict[str, Any]]:
    sx_url = os.getenv("SEARXNG_URL", "http://127.0.0.1:8888/search").strip() or "http://127.0.0.1:8888/search"
    parsed = urlparse(sx_url)
    host = (parsed.hostname or "127.0.0.1").lower()
    if parsed.scheme == "http" and host not in _LOCAL_HOSTS:
        raise RuntimeError(f"Refusing plaintext HTTP remote SearXNG URL: {sanitize_url_credentials(sx_url)}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not _port_open(host, port, timeout=0.3):
        raise RuntimeError(f"Connection refused: {sanitize_url_credentials(sx_url)}")
    proxies = {"http": None, "https": None} if host in _LOCAL_HOSTS else _requests_proxies()
    kwargs: Dict[str, Any] = {
        "params": {"q": query, "format": "json", "language": "zh-CN"},
        "headers": {"User-Agent": DEFAULT_UA},
        "timeout": 15,
        "allow_redirects": False,
    }
    if proxies is not None:
        kwargs["proxies"] = proxies
    resp = requests.get(sx_url, **kwargs)
    if resp.status_code != 200:
        raise _HTTPStatusError(resp.status_code, f"HTTP {resp.status_code}: {safe_truncate(resp.text, 200)}")
    data = resp.json()
    return [
        {
            "title": (r.get("title") or "").strip(),
            "url": r.get("url", ""),
            "content": (r.get("content") or "").strip(),
        }
        for r in (data.get("results") or [])[:max_results]
    ]


def _ddg_search_raw(query: str, max_results: int, backend: str = "auto") -> Tuple[List[Dict[str, Any]], str]:
    _ensure_sys_path(KIT_SCRIPTS)
    import ddg_direct

    results, used = ddg_direct.search(query=query, max_results=max_results, region="wt-wt", backend=backend)
    normalized = [
        {
            "title": r.get("title", ""),
            "url": r.get("href") or r.get("url") or "",
            "content": r.get("body") or r.get("snippet") or r.get("content") or "",
        }
        for r in results
        if isinstance(r, dict)
    ]
    return normalized, f"ddgs:{used}"


def cmd_web(
    query: str,
    max_results: int = 8,
    depth: str = "basic",
    source: str = "auto",
    max_snippet: int = 500,
    no_cache: bool = False,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    if max_results == 0:
        return _build_response(
            success=True, status="PASS", source=source, query=query, results=[],
            error=None, local_init_ms=0.0, network_io_ms=0.0, total_ms=(time.perf_counter() - t0) * 1000.0,
        )

    init_runtime_env()
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0

    plan = ["tavily", "searxng", "ddg"] if source == "auto" else [source]
    used_source = source
    errors: List[str] = []
    items_raw: List[Dict[str, Any]] = []
    answer: Optional[str] = None
    success = False
    status = "FAILED"

    for src in plan:
        if source == "auto":
            is_open, reason = circuit_is_open(f"web:{src}", bypass=no_cache)
            if is_open:
                errors.append(f"{src}: circuit_open({reason})")
                continue
        try:
            if src == "tavily":
                items_raw, answer = _tavily_search_raw(query, max_results, depth)
                used_source = "tavily"
            elif src == "searxng":
                items_raw = _searxng_search_raw(query, max_results)
                used_source = "searxng"
            elif src == "ddg":
                items_raw, used_source = _ddg_search_raw(query, max_results)
            else:
                raise ValueError(f"Unsupported web source: {src}")
            if not items_raw and source == "auto" and src != plan[-1]:
                errors.append(f"{src}: empty")
                continue
            circuit_reset(f"web:{src}")
            success = True
            status = "PASS" if items_raw else "EMPTY"
            break
        except Exception as exc:
            err_str = safe_truncate(str(exc), 240)
            st = classify_error(err_str, getattr(exc, "status_code", None))
            errors.append(f"{src}: {err_str}")
            status = st
            used_source = src
            if st in ("QUOTA", "AUTH_ERROR", "CAPTCHA", "CONNECTION_REFUSED"):
                circuit_trip(f"web:{src}", st, err_str)
            if source != "auto" or st == "CAPTCHA":
                break

    t_net1 = time.perf_counter()
    results = _normalize_search_items(items_raw[:max_results], max_snippet=max_snippet, default_source=used_source)
    extra: Dict[str, Any] = {}
    if answer:
        extra["answer"] = trim_snippet(answer, max_snippet)
    return _build_response(
        success=success, status=status, source=used_source, query=query, results=results,
        error=" | ".join(errors) if not success else None,
        local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0, extra=extra,
    )


# ---------------------------------------------------------------------------
# 2. Webpage Reader (HTML+Trafilatura first -> Jina w/ exact 402 key-strip & TTL)
# ---------------------------------------------------------------------------

def _html_read_local(url: str) -> str:
    proxies = _requests_proxies()
    kwargs: Dict[str, Any] = {"headers": {"User-Agent": DEFAULT_UA}, "timeout": 30}
    if proxies is not None:
        kwargs["proxies"] = proxies
    resp = requests.get(url, **kwargs)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or resp.encoding
    html_text = resp.text
    try:
        import trafilatura

        extracted = trafilatura.extract(
            html_text, output_format="markdown",
            favor_precision=True, include_tables=True, include_comments=False, url=url,
        )
        if extracted and len(extracted.strip()) >= 200:
            return extracted.strip()
    except ImportError:
        pass
    stripped = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html_text)
    stripped = re.sub(r"(?s)<!--.*?-->", " ", stripped)
    stripped = re.sub(r"(?s)<[^>]+>", " ", stripped)
    stripped = re.sub(r"[ \t\xa0]+", " ", stripped)
    stripped = re.sub(r"\n\s*\n+", "\n\n", stripped).strip()
    if len(stripped) < 200:
        raise RuntimeError(f"本地抽取正文仅 {len(stripped)} 字，疑似 JS 渲染或反爬拦截")
    return stripped


def _jina_read_request(url: str, *, use_key: bool, selector: str = "", remove_selector: str = "") -> str:
    key = os.getenv("JINA_API_KEY", "").strip() if use_key else ""
    headers = {"Accept": "text/markdown", "X-Retain-Images": "none", "User-Agent": DEFAULT_UA}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if selector:
        headers["X-Target-Selector"] = selector
    if remove_selector:
        headers["X-Remove-Selector"] = remove_selector
    proxies = _requests_proxies()
    kwargs: Dict[str, Any] = {
        "headers": headers,
        "timeout": 35,
        "allow_redirects": False if key else True,
    }
    if proxies is not None:
        kwargs["proxies"] = proxies
    resp = requests.get(f"https://r.jina.ai/{url}", **kwargs)
    if resp.status_code != 200:
        raise _HTTPStatusError(resp.status_code, f"HTTP {resp.status_code}: {safe_truncate(resp.text, 200, key)}")
    text = resp.text.strip()
    if len(text) < 200:
        raise RuntimeError(f"jina 返回内容过短({len(text)}字)")
    return text


def _jina_read_smart(url: str, selector: str = "", remove_selector: str = "", no_cache: bool = False) -> Tuple[str, str]:
    """Try keyed Jina unless 402-tripped; ONLY exact HTTP 402 strips key to 20 RPM anonymous pool."""
    has_key = bool(os.getenv("JINA_API_KEY", "").strip())
    key_tripped, _ = circuit_is_open("read:jina_key", bypass=no_cache)
    anon_tripped, anon_reason = circuit_is_open("read:jina_anon", bypass=no_cache)

    if has_key and not key_tripped:
        try:
            text = _jina_read_request(url, use_key=True, selector=selector, remove_selector=remove_selector)
            circuit_reset("read:jina_key")
            return text, "jina:keyed"
        except _HTTPStatusError as exc:
            if exc.status_code == 402:
                circuit_trip("read:jina_key", "QUOTA", str(exc), ttl=86400)
            else:
                raise

    if anon_tripped:
        raise RuntimeError(f"jina_anon circuit_open({anon_reason})")
    try:
        text = _jina_read_request(url, use_key=False, selector=selector, remove_selector=remove_selector)
        circuit_reset("read:jina_anon")
        return text, "jina:anon"
    except _HTTPStatusError as exc:
        if exc.status_code in (402, 429):
            st = "QUOTA" if exc.status_code == 402 else "RATE_LIMITED"
            circuit_trip("read:jina_anon", st, str(exc), ttl=600)
        raise


def _apply_read_mode(
    text: str, mode: str, section: str, start: int, max_chars: int
) -> Tuple[str, bool, Dict[str, Any], Optional[str]]:
    """Redact full text FIRST, then slice according to mode; fail loudly on unmatched section."""
    safe_text = redact_secrets(text)
    total_chars = len(safe_text)

    if mode == "headings":
        headings = []
        offset = 0
        for line in safe_text.splitlines(keepends=True):
            stripped = line.strip()
            if re.match(r"^#{1,6}\s+\S", stripped):
                headings.append({"offset": offset, "heading": stripped[:140]})
            offset += len(line)
        outline = "\n".join(f"[{h['offset']}] {h['heading']}" for h in headings) or "(无 Markdown 标题，建议用 --mode range)"
        truncated = bool(max_chars) and len(outline) > max_chars
        return (outline[:max_chars] if truncated else outline), truncated, {"total_chars": total_chars, "heading_count": len(headings)}, None

    if mode == "section":
        if not section or not section.strip():
            return "", False, {"total_chars": total_chars}, "--mode section 需要提供非空 --section 标题关键词"
        needle = section.strip().casefold()
        lines = safe_text.splitlines(keepends=True)
        hit_idx = -1
        hit_level = 6
        for idx, line in enumerate(lines):
            m = re.match(r"^(#{1,6})\s+(.+)", line.strip())
            if m and needle in m.group(2).casefold():
                hit_idx = idx
                hit_level = len(m.group(1))
                break
        if hit_idx < 0:
            return "", False, {"total_chars": total_chars, "matched_section": None}, f"未找到匹配章节: {section}"
        end_idx = len(lines)
        for idx in range(hit_idx + 1, len(lines)):
            m = re.match(r"^(#{1,6})\s+", lines[idx].strip())
            if m and len(m.group(1)) <= hit_level:
                end_idx = idx
                break
        chunk = "".join(lines[hit_idx:end_idx]).strip()
        truncated = bool(max_chars) and len(chunk) > max_chars
        return (chunk[:max_chars] if truncated else chunk), truncated, {"total_chars": total_chars, "matched_section": section}, None

    if mode == "range":
        s = max(0, start)
        chunk = safe_text[s : s + max_chars] if max_chars > 0 else safe_text[s:]
        truncated = max_chars > 0 and (s + max_chars) < total_chars
        return chunk, truncated, {"total_chars": total_chars, "start": s}, None

    truncated = bool(max_chars) and total_chars > max_chars
    return (safe_text[:max_chars] if truncated else safe_text), truncated, {"total_chars": total_chars}, None


def cmd_read(
    url: str,
    max_chars: int = 6000,
    engine: str = "auto",
    mode: str = "full",
    section: str = "",
    start: int = 0,
    selector: str = "",
    remove_selector: str = "",
    no_cache: bool = False,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    init_runtime_env()
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0

    parsed_u = urlparse(url)
    if parsed_u.scheme not in ("http", "https") or not parsed_u.netloc:
        return _build_response(
            success=False, status="FAILED", source=engine, query=url, results=[],
            error=f"Invalid URL: {sanitize_url_credentials(url)}",
            local_init_ms=local_init_ms, network_io_ms=0.0, total_ms=(time.perf_counter() - t0) * 1000.0,
        )

    plan = (["jina", "html"] if (selector or remove_selector) else ["html", "jina"]) if engine == "auto" else [engine]

    raw_text = ""
    via = engine
    errors: List[str] = []
    success = False
    status = "FAILED"

    for step in plan:
        try:
            if step == "html":
                raw_text = _html_read_local(url)
                via = "html+trafilatura"
            elif step == "jina":
                raw_text, via = _jina_read_smart(url, selector=selector, remove_selector=remove_selector, no_cache=no_cache)
            else:
                raise ValueError(f"Unsupported read engine: {step}")
            success = True
            status = "PASS" if raw_text.strip() else "EMPTY"
            break
        except Exception as exc:
            err_str = safe_truncate(str(exc), 240)
            errors.append(f"{step}: {err_str}")
            status = classify_error(err_str, getattr(exc, "status_code", None))
            via = step

    t_net1 = time.perf_counter()
    final_text, truncated, mode_meta, mode_err = ("", False, {}, None)
    if success:
        final_text, truncated, mode_meta, mode_err = _apply_read_mode(raw_text, mode, section, start, max_chars)
        if mode_err:
            success = False
            status = "NOT_FOUND"
            errors.append(mode_err)

    canon_url = canonicalize_url(url)
    results = [{"title": canon_url, "url": canon_url, "content": final_text}] if success else []
    extra = {
        "url": canon_url,
        "engine": via,
        "mode": mode,
        "chars": len(final_text),
        "truncated": truncated,
        "content": final_text,
        **mode_meta,
    }
    return _build_response(
        success=success, status=status, source=via, query=canon_url, results=results,
        error=" | ".join(errors) if not success else None,
        local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0, extra=extra,
    )


# ---------------------------------------------------------------------------
# 3. GitHub Search (pure requests + `gh auth token` keyring fallback)
# ---------------------------------------------------------------------------

def _get_gh_cli_token() -> Optional[str]:
    """Fetch token from `gh auth token` keyring with GITHUB_TOKEN/GH_TOKEN scrubbed from child env."""
    global _GH_TOKEN_CACHE, _GH_TOKEN_TRIED
    with _GH_LOCK:
        if _GH_TOKEN_TRIED:
            return _GH_TOKEN_CACHE
        _GH_TOKEN_TRIED = True
        try:
            clean_env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
            proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=5, env=clean_env)
            tok = (proc.stdout or "").strip()
            if proc.returncode == 0 and tok:
                _LOADED_SECRETS.add(tok)
                _GH_TOKEN_CACHE = tok
                return tok
        except Exception:
            pass
        return None


def _github_api_search(kind: str, full_query: str, limit: int, no_cache: bool = False) -> Tuple[List[Dict[str, Any]], str]:
    endpoint_map = {
        "repo": "https://api.github.com/search/repositories",
        "code": "https://api.github.com/search/code",
        "issues": "https://api.github.com/search/issues",
    }
    url = endpoint_map[kind]
    proxies = _requests_proxies()

    candidates: List[Tuple[str, Optional[str]]] = []
    env_tok = os.getenv("GITHUB_TOKEN", "").strip()
    env_tripped, _ = circuit_is_open("github:env_token", bypass=no_cache)
    if env_tok and not env_tripped:
        candidates.append(("env_token", env_tok))
    gh_tok = _get_gh_cli_token()
    if gh_tok and gh_tok != env_tok:
        candidates.append(("gh_cli", gh_tok))
    if kind != "code":
        candidates.append(("anonymous", None))

    if not candidates:
        raise RuntimeError("GitHub code search requires a valid GITHUB_TOKEN or authenticated `gh` CLI")

    last_err = ""
    for auth_mode, token in candidates:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": DEFAULT_UA,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        kwargs: Dict[str, Any] = {
            "params": {"q": full_query, "per_page": min(max(limit, 1), 30)},
            "headers": headers,
            "timeout": 25,
            "allow_redirects": False if token else True,
        }
        if proxies is not None:
            kwargs["proxies"] = proxies
        resp = requests.get(url, **kwargs)
        if resp.status_code == 200:
            if auth_mode == "env_token":
                circuit_reset("github:env_token")
            data = resp.json()
            return (data.get("items") or [])[:limit], auth_mode

        err = f"HTTP {resp.status_code}: {safe_truncate(resp.text, 200, token or '')}"
        last_err = err
        if resp.status_code == 401 and auth_mode == "env_token":
            circuit_trip("github:env_token", "AUTH_ERROR", err, ttl=3600)
            continue
        if resp.status_code in (401, 403) and auth_mode != candidates[-1][0]:
            continue
        raise _HTTPStatusError(resp.status_code, err)
    raise RuntimeError(last_err or "GitHub search failed")


def cmd_github(
    kind: str,
    query: str,
    language: str = "",
    stars: str = "",
    limit: int = 8,
    max_snippet: int = 500,
    no_cache: bool = False,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    kind_map = {"repo": "repo", "repos": "repo", "code": "code", "issue": "issues", "issues": "issues"}
    normalized_kind = kind_map.get(kind.lower())
    if not normalized_kind:
        raise ValueError(f"Unsupported github kind: {kind}")

    parts = [query.strip()]
    if language:
        parts.append(f"language:{language}")
    if stars and normalized_kind == "repo":
        parts.append(f"stars:{stars}")
    full_query = " ".join(p for p in parts if p)

    if limit == 0:
        return _build_response(
            success=True, status="PASS", source=f"github:{normalized_kind}", query=full_query, results=[],
            error=None, local_init_ms=0.0, network_io_ms=0.0, total_ms=(time.perf_counter() - t0) * 1000.0,
        )

    init_runtime_env()
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0
    items_raw: List[Dict[str, Any]] = []
    success = False
    status = "FAILED"
    error: Optional[str] = None
    auth_mode = ""

    try:
        raw_items, auth_mode = _github_api_search(normalized_kind, full_query, limit, no_cache=no_cache)
        for item in raw_items:
            if normalized_kind == "repo":
                items_raw.append({
                    "title": item.get("full_name", ""),
                    "url": item.get("html_url", ""),
                    "description": item.get("description") or "",
                    "stars": item.get("stargazers_count", 0),
                    "language": item.get("language") or "",
                })
            elif normalized_kind == "code":
                repo = item.get("repository") or {}
                items_raw.append({
                    "title": f"{repo.get('full_name', '')}:{item.get('path', '')}",
                    "url": item.get("html_url", ""),
                    "description": f"file={item.get('path', '')} repo={repo.get('full_name', '')}",
                })
            else:
                items_raw.append({
                    "title": f"#{item.get('number', '')}: {item.get('title', '')}",
                    "url": item.get("html_url", ""),
                    "description": item.get("body") or "",
                    "author": (item.get("user") or {}).get("login", ""),
                })
        success = True
        status = "PASS" if items_raw else "EMPTY"
    except Exception as exc:
        error = safe_truncate(str(exc), 240)
        status = classify_error(error, getattr(exc, "status_code", None))

    t_net1 = time.perf_counter()
    results = _normalize_search_items(items_raw, max_snippet=max_snippet, default_source="github")
    extra = {"auth_mode": auth_mode} if auth_mode else None
    return _build_response(
        success=success, status=status, source=f"github:{normalized_kind}", query=full_query, results=results,
        error=error, local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0, extra=extra,
    )


# ---------------------------------------------------------------------------
# 4. Reddit Search (YARS -> Tavily include_domains=["reddit.com"] / DDG w/ strict host check)
# ---------------------------------------------------------------------------

def _is_reddit_host(raw_url: str) -> bool:
    host = (urlparse(str(raw_url or "")).hostname or "").lower()
    return host == "reddit.com" or host.endswith(".reddit.com")


def _reddit_yars_raw(query: str, limit: int, subreddit: str, proxy: str) -> List[Dict[str, Any]]:
    _ensure_sys_path(UNION_SCRIPTS / "reddit")
    from yars import YARS

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        miner = YARS(proxy=proxy or None, timeout=15)
        raw = miner.search_subreddit(subreddit=subreddit, query=query, limit=limit) if subreddit else miner.search_reddit(query=query, limit=limit)
    printed = buf.getvalue().strip()
    if printed and any(m in printed for m in ("Failed to fetch", "Unexpected", "错误", "403", "429")):
        raise RuntimeError(printed)
    return raw[:limit] if isinstance(raw, list) else []


def _reddit_site_fallback(query: str, limit: int, subreddit: str, no_cache: bool = False) -> Tuple[List[Dict[str, Any]], str]:
    """Use ddgs yahoo -> bing directly for site:reddit.com (verified 1.7s & 5/5 hit; Tavily drops reddit.com)."""
    errors = []
    ddg_open, ddg_reason = circuit_is_open("web:ddg", bypass=no_cache)
    if ddg_open:
        raise RuntimeError(f"reddit site fallback skipped: ddg circuit_open({ddg_reason})")

    site_prefix = f"site:reddit.com/r/{subreddit}" if subreddit else "site:reddit.com"
    site_query = f"{site_prefix} {query}".strip()
    for backend in ("yahoo", "bing"):
        try:
            raw, used_ddg = _ddg_search_raw(site_query, max_results=max(limit, 8), backend=backend)
            filtered = [it for it in raw if _is_reddit_host(str(it.get("url") or ""))]
            if subreddit:
                sub_tag = f"/r/{subreddit.lower()}"
                sub_filtered = [it for it in filtered if sub_tag in str(it.get("url") or "").lower()]
                if sub_filtered:
                    filtered = sub_filtered
            if filtered:
                return filtered[:limit], f"reddit:{used_ddg}_site"
        except Exception as exc:
            errors.append(f"{backend}: {safe_truncate(exc, 160)}")

    raise RuntimeError("reddit site fallback empty: " + " | ".join(errors))


def cmd_reddit(
    query: str,
    limit: int = 8,
    subreddit: str = "",
    max_snippet: int = 500,
    no_cache: bool = False,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    display_query = f"r/{subreddit}: {query}" if subreddit else query
    if limit == 0:
        return _build_response(
            success=True, status="PASS", source="reddit", query=display_query, results=[],
            error=None, local_init_ms=0.0, network_io_ms=0.0, total_ms=(time.perf_counter() - t0) * 1000.0,
        )

    proxy = init_runtime_env()
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0

    items_raw: List[Dict[str, Any]] = []
    used_source = "reddit"
    success = False
    status = "FAILED"
    error: Optional[str] = None
    yars_tripped, _ = circuit_is_open("reddit:yars", bypass=no_cache)

    if not yars_tripped:
        try:
            items_raw = _reddit_yars_raw(query=query, limit=limit, subreddit=subreddit, proxy=proxy)
            circuit_reset("reddit:yars")
            success = True
            status = "PASS" if items_raw else "EMPTY"
        except Exception as exc:
            err_yars = safe_truncate(str(exc), 200)
            if "403" in err_yars or "429" in err_yars:
                circuit_trip("reddit:yars", "RATE_LIMITED", err_yars, ttl=1800)
            error = err_yars

    if not success:
        try:
            items_raw, used_source = _reddit_site_fallback(query=query, limit=limit, subreddit=subreddit, no_cache=no_cache)
            success = True
            status = "PASS" if items_raw else "EMPTY"
            error = None
        except Exception as exc:
            fb_err = safe_truncate(str(exc), 200)
            error = f"{error} | {fb_err}" if error else fb_err
            status = classify_error(error)

    t_net1 = time.perf_counter()
    results = _normalize_search_items(items_raw, max_snippet=max_snippet, default_source=used_source)
    return _build_response(
        success=success, status=status, source=used_source, query=display_query, results=results,
        error=error, local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0,
    )


# ---------------------------------------------------------------------------
# 5. Social Search (all 7 active platforms, preserving page-1 items on page-2+ exceptions)
# ---------------------------------------------------------------------------

def _twitter_search_routed(
    query: str,
    limit: int,
    no_cache: bool = False,
) -> Tuple[List[Dict[str, Any]], Optional[str], str]:
    """Primary: SocialData API (SOCIALDATA_API_KEY) -> transparent fallback: TikHub (TIKHUB_TOKEN)."""
    _ensure_sys_path(UNION_SCRIPTS)
    _ensure_sys_path(UNION_SCRIPTS / "twitter")
    import _tikhub_common
    import socialdata_twitter
    import tikhub_twitter_search

    sd_key = os.getenv("SOCIALDATA_API_KEY", "").strip()
    tikhub_token = os.getenv("TIKHUB_TOKEN", "").strip()
    sd_err: Optional[str] = None

    if sd_key:
        tripped, trip_reason = circuit_is_open("social:twitter:socialdata", bypass=no_cache)
        if tripped:
            sd_err = f"socialdata circuit_open({safe_truncate(trip_reason, 80, sd_key)})"
        else:
            try:
                items, partial_err = socialdata_twitter.search_tweets(
                    query=query,
                    search_type="Top",
                    limit=limit,
                    token=sd_key,
                    proxies=_requests_proxies(),
                    timeout=25,
                )
                if not partial_err:
                    circuit_reset("social:twitter:socialdata")
                    if items or not tikhub_token:
                        return items, None, "twitter:socialdata"
                else:
                    return items, partial_err, "twitter:socialdata"
            except Exception as exc:
                code = getattr(exc, "status_code", None)
                err_msg = safe_truncate(str(exc), 110, sd_key)
                sd_err = f"socialdata: {err_msg}"
                if code in (401, 403):
                    circuit_trip("social:twitter:socialdata", "AUTH_ERROR", err_msg, ttl=3600)
                elif code == 402:
                    circuit_trip("social:twitter:socialdata", "QUOTA", err_msg, ttl=3600)
                elif code == 429:
                    circuit_trip("social:twitter:socialdata", "RATE_LIMITED", err_msg, ttl=600)
                elif code in (500, 502, 503, 504) or code is None:
                    circuit_trip("social:twitter:socialdata", "DOWN", err_msg, ttl=180)
                if not tikhub_token:
                    raise

    if not tikhub_token:
        raise RuntimeError(sd_err or "Missing SOCIALDATA_API_KEY and TIKHUB_TOKEN")

    try:
        raw = tikhub_twitter_search.fetch_search_timeline(
            token=tikhub_token, params={"keyword": query, "search_type": "Top"}, timeout=30,
        )
        ok, err_msg = _tikhub_common.check_tikhub_response(raw, platform="twitter", extra_secret=tikhub_token)
        if not ok:
            raise RuntimeError(err_msg)
        timeline = (raw.get("data") or {}).get("timeline") or []
        return [
            {
                "title": f"@{tw.get('screen_name', '')}: {(tw.get('text') or '')[:80]}",
                "url": f"https://x.com/{tw.get('screen_name', '')}/status/{tw.get('tweet_id', '')}" if tw.get("screen_name") and tw.get("tweet_id") else "",
                "content": tw.get("text") or "",
                "author": tw.get("screen_name", ""),
                "published_at": tw.get("created_at") or "",
            }
            for tw in timeline[:limit]
            if isinstance(tw, dict)
        ], None, "twitter:tikhub"
    except Exception as exc:
        th_err = safe_truncate(str(exc), 110, tikhub_token)
        combined = f"{sd_err} | tikhub: {th_err}" if sd_err else th_err
        raise RuntimeError(combined) from exc


def _social_platform_raw(platform: str, query: str, limit: int) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    _ensure_sys_path(UNION_SCRIPTS)
    import _tikhub_common

    if platform == "xiaohongshu":
        _ensure_sys_path(UNION_SCRIPTS / "xiaohongshu")
        import tikhub_xhs_search

        token = os.getenv("TIKHUB_TOKEN", "").strip()
        if not token:
            raise RuntimeError("Missing TIKHUB_TOKEN")
        collected: List[Dict[str, Any]] = []
        seen: set[str] = set()
        page, sid, sess = 1, "", ""
        partial_err: Optional[str] = None
        for _ in range(tikhub_xhs_search.MAX_AUTO_PAGES):
            try:
                raw = tikhub_xhs_search.fetch_search_notes(
                    token=token,
                    params={"keyword": query, "page": page, "sort_type": "general", "note_type": "不限", "time_filter": "不限", "search_id": sid, "search_session_id": sess},
                    timeout=30,
                )
            except Exception as exc:
                err_msg = safe_truncate(str(exc), 240, token)
                if not collected:
                    raise RuntimeError(err_msg) from exc
                partial_err = err_msg
                break
            ok, err_msg = _tikhub_common.check_tikhub_response(raw, platform="xiaohongshu", extra_secret=token)
            if not ok:
                if not collected:
                    raise RuntimeError(err_msg)
                partial_err = err_msg
                break
            added = 0
            for it in tikhub_xhs_search.extract_items(raw):
                nid = str(it.get("note_id") or "")
                if nid and nid in seen:
                    continue
                if nid:
                    seen.add(nid)
                collected.append({
                    "title": it.get("title") or "",
                    "url": it.get("url") or "",
                    "content": it.get("desc") or "",
                    "author": (it.get("author") or {}).get("nickname", ""),
                })
                added += 1
                if len(collected) >= limit:
                    return collected[:limit], None
            next_sid, next_sess, has_next = tikhub_xhs_search.extract_pagination(raw)
            sid, sess = next_sid or sid, next_sess or sess
            if not has_next or added == 0:
                break
            page += 1
        return collected[:limit], partial_err

    if platform == "douyin":
        _ensure_sys_path(UNION_SCRIPTS / "douyin")
        import tikhub_douyin_search

        token = os.getenv("TIKHUB_TOKEN", "").strip()
        if not token:
            raise RuntimeError("Missing TIKHUB_TOKEN")
        collected, seen, cursor, sid, bt, partial_err = [], set(), 0, "", "", None
        for _ in range(tikhub_douyin_search.MAX_AUTO_PAGES):
            payload = {
                "keyword": query, "cursor": str(cursor), "sort_type": "0", "publish_time": "0",
                "filter_duration": "0", "content_type": "0", "search_id": sid, "backtrace": bt,
            }
            try:
                raw = tikhub_douyin_search.fetch_general_search_v3(token=token, payload=payload, timeout=30)
            except Exception as exc:
                err_msg = safe_truncate(str(exc), 240, token)
                if not collected:
                    raise RuntimeError(err_msg) from exc
                partial_err = err_msg
                break
            ok, err_msg = _tikhub_common.check_tikhub_response(raw, platform="douyin", extra_secret=token)
            if not ok:
                if not collected:
                    raise RuntimeError(err_msg)
                partial_err = err_msg
                break
            added = 0
            for item in tikhub_douyin_search.filter_results(raw):
                vi = item.get("video_info") or {}
                aid = str(vi.get("aweme_id") or "")
                if aid and aid in seen:
                    continue
                if aid:
                    seen.add(aid)
                collected.append({
                    "title": vi.get("title") or "(无标题视频)",
                    "url": item.get("url") or vi.get("url") or "",
                    "content": " ".join(vi.get("tags") or []) or vi.get("title") or "",
                    "author": (item.get("author_info") or {}).get("nickname", ""),
                    "published_at": vi.get("publish_time", ""),
                })
                added += 1
                if len(collected) >= limit:
                    return collected[:limit], None
            nc, nsid, nbt, has_more = tikhub_douyin_search.extract_pagination(raw)
            if not has_more or added == 0 or nc is None or str(nc) == str(cursor):
                break
            cursor, sid, bt = nc, nsid or sid, nbt or bt
        return collected[:limit], partial_err

    if platform == "bilibili":
        _ensure_sys_path(UNION_SCRIPTS / "bilibili")
        import tikhub_search as bili_search

        videos = bili_search.search_bilibili(keyword=query, limit=limit)
        return [
            {
                "title": v.get("title", ""),
                "url": v.get("url") or v.get("arcurl") or "",
                "content": v.get("description") or "",
                "author": v.get("author") or "",
            }
            for v in videos[:limit]
        ], None

    if platform == "weibo":
        _ensure_sys_path(UNION_SCRIPTS / "weibo")
        import tikhub_weibo_search

        token = os.getenv("TIKHUB_TOKEN", "").strip()
        if not token:
            raise RuntimeError("Missing TIKHUB_TOKEN")
        collected, seen, page, partial_err = [], set(), 1, None
        for _ in range(tikhub_weibo_search.MAX_AUTO_PAGES):
            try:
                raw = tikhub_weibo_search.fetch_search(token=token, keyword=query, page=page, timeout=30)
            except Exception as exc:
                err_msg = safe_truncate(str(exc), 240, token)
                if not collected:
                    raise RuntimeError(err_msg) from exc
                partial_err = err_msg
                break
            ok, err_msg = _tikhub_common.check_tikhub_response(raw, platform="weibo", extra_secret=token)
            if not ok:
                if not collected:
                    raise RuntimeError(err_msg)
                partial_err = err_msg
                break
            added = 0
            for p in tikhub_weibo_search.filter_results(raw, query):
                wid = str(p.get("weibo_id") or p.get("url") or "")
                if wid and wid in seen:
                    continue
                if wid:
                    seen.add(wid)
                collected.append({
                    "title": p.get("title") or "",
                    "url": p.get("url") or "",
                    "content": p.get("content") or "",
                    "author": (p.get("user_info") or {}).get("screen_name", ""),
                    "published_at": p.get("created_at") or "",
                })
                added += 1
                if len(collected) >= limit:
                    return collected[:limit], None
            if not tikhub_weibo_search.has_more_pages(raw) or added == 0:
                break
            page += 1
        return collected[:limit], partial_err

    if platform == "zhihu":
        _ensure_sys_path(UNION_SCRIPTS / "zhihu")
        import zhihu_core

        zhihu_core.logger.remove()
        zhihu_core.logger.add(lambda _: None)
        core = zhihu_core.ZhihuSearchCore(api_token=os.getenv("TIKHUB_TOKEN", "").strip() or None)
        items = core.search(keyword=query, limit=limit, save_response=False)
        out = [
            {
                "title": it.get("title", ""),
                "url": it.get("url", ""),
                "content": it.get("excerpt", ""),
                "author": (it.get("author") or {}).get("name", ""),
            }
            for it in items[:limit]
        ]
        if core.last_error and not out:
            raise RuntimeError(core.last_error)
        return out, core.last_error

    if platform == "twitter":
        items, partial_err, _ = _twitter_search_routed(query=query, limit=limit, no_cache=False)
        return items, partial_err

    if platform == "youtube":
        _ensure_sys_path(UNION_SCRIPTS / "youtube")
        import youtube_search

        api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("Missing YOUTUBE_API_KEY")
        video_ids = youtube_search.search_videos(api_key=api_key, keyword=query, limit=limit)
        if not video_ids:
            return [], None
        details = youtube_search.get_video_details(api_key=api_key, video_ids=video_ids, include_comments=False)
        return [
            {
                "title": d.get("title", ""),
                "url": d.get("url", ""),
                "content": d.get("description", ""),
                "author": d.get("channel_title", ""),
                "published_at": d.get("published_at", ""),
            }
            for d in details[:limit]
        ], None

    raise ValueError(f"Unsupported social platform: {platform}")


def cmd_social(
    platform: str,
    query: str,
    limit: int = 5,
    max_snippet: int = 500,
    no_cache: bool = False,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    if limit == 0:
        return _build_response(
            success=True, status="PASS", source=platform, query=query, results=[],
            error=None, local_init_ms=0.0, network_io_ms=0.0, total_ms=(time.perf_counter() - t0) * 1000.0,
        )

    init_runtime_env()
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0

    items_raw: List[Dict[str, Any]] = []
    used_source = platform
    success = False
    status = "FAILED"
    error: Optional[str] = None
    partial = False
    try:
        if platform == "twitter":
            items_raw, partial_err, used_source = _twitter_search_routed(
                query=query, limit=limit, no_cache=no_cache,
            )
        else:
            items_raw, partial_err = _social_platform_raw(platform=platform, query=query, limit=limit)
        if partial_err:
            error = safe_truncate(partial_err, 240)
            status = classify_error(error)
            partial = bool(items_raw)
            success = False
        else:
            success = True
            status = "PASS" if items_raw else "EMPTY"
    except Exception as exc:
        error = safe_truncate(str(exc), 240)
        status = classify_error(error, getattr(exc, "status_code", None))

    t_net1 = time.perf_counter()
    results = _normalize_search_items(items_raw, max_snippet=max_snippet, default_source=used_source)
    extra = {"partial": True} if partial else None
    return _build_response(
        success=success, status=status, source=used_source, query=query, results=results,
        error=error, local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0, extra=extra,
    )


# ---------------------------------------------------------------------------
# 6. WeChat Search & Fetch (TikHub v2 default + ArticleContentFetcher)
# ---------------------------------------------------------------------------

def cmd_wechat(
    mode: str,
    arg: str,
    limit: int = 5,
    pages: int = 1,
    days: Optional[int] = None,
    engine: str = "auto",
    max_snippet: int = 500,
    max_chars: int = 6000,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    if mode == "keyword" and limit == 0:
        return _build_response(
            success=True, status="PASS", source="wechat:keyword", query=arg, results=[],
            error=None, local_init_ms=0.0, network_io_ms=0.0, total_ms=(time.perf_counter() - t0) * 1000.0,
        )

    init_runtime_env()
    _ensure_sys_path(WECHAT_SCRIPTS)
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0

    results: List[Dict[str, Any]] = []
    success = False
    status = "FAILED"
    error: Optional[str] = None
    extra: Dict[str, Any] = {}
    used_source = f"wechat:{mode}"

    try:
        if mode == "fetch":
            from content_fetcher import ArticleContentFetcher

            fetcher = ArticleContentFetcher(strategy="auto")
            try:
                article = fetcher.fetch(arg)
            finally:
                fetcher.close()
            content_md = redact_secrets((article.get("content_md") or "").strip())
            if not content_md:
                raise RuntimeError("wechat fetch returned empty content")
            truncated = bool(max_chars) and len(content_md) > max_chars
            if truncated:
                content_md = content_md[:max_chars]
            canon_url = canonicalize_url(arg)
            results = [{
                "title": trim_snippet(article.get("title") or canon_url, 220),
                "url": canon_url,
                "snippet": trim_snippet(content_md, max_snippet),
                "author": redact_secrets(article.get("author") or ""),
                "published_at": redact_secrets(article.get("publish_time") or ""),
                "content": content_md,
                "source": "wechat:fetch",
            }]
            extra["content"] = content_md
            extra["truncated"] = truncated
            success = True
            status = "PASS"
        elif mode == "keyword":
            from tikhub_wechat_search import TikHubWeChatSearch, load_tikhub_env

            token = load_tikhub_env()
            chosen = ("tikhub" if token else "sogou") if engine == "auto" else engine
            used_source = f"wechat:{chosen}"
            if chosen == "tikhub":
                searcher = TikHubWeChatSearch(token=token)
                arts = searcher.search(arg, limit=limit, max_pages=max(1, pages), days=days)
                results = _normalize_search_items(arts[:limit], max_snippet=max_snippet, default_source=used_source)
                if searcher.last_error:
                    error = safe_truncate(searcher.last_error, 240)
                    status = classify_error(error)
                    extra["partial"] = bool(results)
                    success = False
                else:
                    success = True
                    status = "PASS" if results else "EMPTY"
            else:
                from sogou_search import SogouWeChatSearch
                from url_resolver import SogouUrlResolver

                searcher = SogouWeChatSearch(headless=True)
                browser_page = None
                try:
                    articles = searcher.search(arg, max_pages=max(1, pages), days=days)
                    browser_page = searcher._page
                    searcher._owns_page = False
                    if not articles:
                        if hasattr(searcher, "_check_captcha") and searcher._check_captcha():
                            raise RuntimeError("captcha_blocked: 检测到搜狗验证码页面")
                        success = True
                        status = "EMPTY"
                    else:
                        resolver = SogouUrlResolver(page=browser_page)
                        articles = resolver.batch_resolve(articles[:limit])
                        results = _normalize_search_items(articles[:limit], max_snippet=max_snippet, default_source=used_source)
                        success = True
                        status = "PASS" if results else "EMPTY"
                finally:
                    if browser_page is not None:
                        try:
                            browser_page.quit()
                        except Exception:
                            pass
                    else:
                        searcher.close()
        else:
            raise ValueError(f"Unsupported wechat mode: {mode}")
    except Exception as exc:
        error = safe_truncate(str(exc), 240)
        status = classify_error(error)

    t_net1 = time.perf_counter()
    return _build_response(
        success=success, status=status, source=used_source, query=arg, results=results,
        error=error, local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0, extra=extra or None,
    )


# ---------------------------------------------------------------------------
# 7. Union Aggregated Search (consistent partial-failure status & exit code)
# ---------------------------------------------------------------------------

def cmd_union(query: str, group: str = "dev", limit: int = 5, max_snippet: int = 500) -> Dict[str, Any]:
    t0 = time.perf_counter()
    groups: Dict[str, List[str]] = {
        "dev": ["github", "reddit"],
        "cn": ["xiaohongshu", "douyin", "bilibili", "weibo", "zhihu", "wechat"],
        "social": ["xiaohongshu", "douyin", "bilibili", "weibo", "zhihu", "twitter", "youtube"],
        "search": ["tavily", "searxng", "ddg"],
        "all": ["github", "reddit", "tavily", "ddg", "xiaohongshu", "douyin", "bilibili", "weibo", "zhihu", "twitter", "youtube"],
    }
    if group not in groups:
        raise ValueError(f"Unsupported union group: {group}")
    if limit == 0:
        return _build_response(
            success=True, status="PASS", source=f"union:{group}", query=query, results=[],
            error=None, local_init_ms=0.0, network_io_ms=0.0, total_ms=(time.perf_counter() - t0) * 1000.0,
        )

    init_runtime_env()
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0
    targets = groups[group]

    def _run_one(plat: str) -> Tuple[str, Dict[str, Any]]:
        if plat == "github":
            return plat, cmd_github("repo", query, limit=limit, max_snippet=max_snippet)
        if plat == "reddit":
            return plat, cmd_reddit(query, limit=limit, max_snippet=max_snippet)
        if plat in ("tavily", "searxng", "ddg"):
            return plat, cmd_web(query, max_results=limit, source=plat, max_snippet=max_snippet)
        if plat == "wechat":
            return plat, cmd_wechat("keyword", query, limit=limit, max_snippet=max_snippet)
        return plat, cmd_social(plat, query, limit=limit, max_snippet=max_snippet)

    merged: List[Dict[str, Any]] = []
    platform_status: Dict[str, str] = {}
    platform_errors: List[str] = []
    seen_urls: set[str] = set()
    any_failed = False
    any_succeeded = False

    with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
        futs = {pool.submit(_run_one, p): p for p in targets}
        for fut in as_completed(futs):
            plat = futs[fut]
            try:
                _, res = fut.result()
                st = res.get("status", "FAILED")
                platform_status[plat] = st
                if res.get("success") and not res.get("partial"):
                    any_succeeded = True
                else:
                    any_failed = True
                if res.get("error"):
                    platform_errors.append(f"{plat}: {res['error']}")
                for it in res.get("results") or []:
                    u = canonicalize_url(str(it.get("url") or ""))
                    if u and u in seen_urls:
                        continue
                    if u:
                        seen_urls.add(u)
                    merged.append(it)
            except Exception as exc:
                any_failed = True
                err_s = safe_truncate(str(exc), 180)
                platform_status[plat] = classify_error(err_s)
                platform_errors.append(f"{plat}: {err_s}")

    t_net1 = time.perf_counter()
    if any_failed:
        success = False
        status = "PARTIAL" if merged else classify_error(" | ".join(platform_errors))
    else:
        success = True
        status = "PASS" if merged else "EMPTY"

    extra: Dict[str, Any] = {"platform_status": platform_status}
    if any_failed and merged:
        extra["partial"] = True
    return _build_response(
        success=success, status=status, source=f"union:{group}", query=query, results=merged,
        error=" | ".join(platform_errors) if platform_errors else None,
        local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0, extra=extra,
    )


# ---------------------------------------------------------------------------
# 8. Concurrent Doctor (sanitized URLs + real static doc HTML probe)
# ---------------------------------------------------------------------------

def cmd_doctor(live: bool = False, include_domestic: bool = False) -> Dict[str, Any]:
    t0 = time.perf_counter()
    proxy = init_runtime_env()
    t_net0 = time.perf_counter()
    local_init_ms = (t_net0 - t0) * 1000.0

    cred_keys = ["TAVILY_API_KEY", "GITHUB_TOKEN", "TIKHUB_TOKEN", "SOCIALDATA_API_KEY", "YOUTUBE_API_KEY", "JINA_API_KEY"]
    credentials = {k: {"present": bool(os.getenv(k, "").strip()), "length": len(os.getenv(k, "").strip())} for k in cred_keys}
    gh_cli_ok = bool(_get_gh_cli_token())

    searxng_url = os.getenv("SEARXNG_URL", "http://127.0.0.1:8888/search").strip() or "http://127.0.0.1:8888/search"
    parsed_sx = urlparse(searxng_url)
    sx_host = parsed_sx.hostname or "127.0.0.1"
    sx_port = parsed_sx.port or (443 if parsed_sx.scheme == "https" else 80)

    local_services = {
        "proxy": {"url": sanitize_url_credentials(proxy) if proxy else None, "up": bool(proxy)},
        "searxng": {"url": sanitize_url_credentials(searxng_url), "up": _port_open(sx_host, sx_port, timeout=0.25)},
        "gh_cli": {"authenticated": gh_cli_ok},
    }

    live_checks: List[Dict[str, Any]] = []
    if live:
        probes: List[Tuple[str, Callable[[], Dict[str, Any]]]] = [
            ("tavily", lambda: cmd_web("OpenAI Python SDK", max_results=2, source="tavily", no_cache=True)),
            ("searxng", lambda: cmd_web("Python asyncio", max_results=2, source="searxng", no_cache=True)),
            ("github", lambda: cmd_github("repo", "fastembed", limit=2, no_cache=True)),
            ("reddit", lambda: cmd_reddit("rust axum", limit=2, no_cache=True)),
            ("read_html", lambda: cmd_read("https://docs.python.org/3/library/json.html", max_chars=800, engine="html", no_cache=True)),
        ]
        if include_domestic:
            probes.extend([
                ("xiaohongshu", lambda: cmd_social("xiaohongshu", "AI Agent", limit=2)),
                ("douyin", lambda: cmd_social("douyin", "科技", limit=2)),
                ("bilibili", lambda: cmd_social("bilibili", "编程教程", limit=2)),
                ("weibo", lambda: cmd_social("weibo", "AI Agent", limit=2)),
                ("zhihu", lambda: cmd_social("zhihu", "AI Agent", limit=2)),
                ("wechat", lambda: cmd_wechat("keyword", "AI Agent", limit=2, engine="tikhub")),
            ])
        with ThreadPoolExecutor(max_workers=min(6, len(probes))) as pool:
            futs = {pool.submit(fn): name for name, fn in probes}
            for fut in as_completed(futs):
                name = futs[fut]
                try:
                    res = fut.result()
                    live_checks.append({
                        "source": name, "status": res["status"], "success": res["success"],
                        "count": res["count"], "total_ms": res["timing"]["total_ms"], "error": res["error"],
                    })
                except Exception as exc:
                    live_checks.append({
                        "source": name, "status": "FAILED", "success": False,
                        "count": 0, "total_ms": 0.0, "error": safe_truncate(exc, 200),
                    })
        order = {name: i for i, (name, _) in enumerate(probes)}
        live_checks.sort(key=lambda r: order.get(r["source"], 99))

    t_net1 = time.perf_counter()
    results = live_checks if live else [
        {"title": f"cred:{k}", "url": "", "snippet": f"present={v['present']} len={v['length']}"}
        for k, v in credentials.items()
    ]
    all_ok = (all(c["success"] for c in live_checks) if live_checks else True)
    return _build_response(
        success=all_ok, status="PASS" if all_ok else "DEGRADED",
        source="doctor:live" if live else "doctor:offline",
        query="live" if live else "offline", results=results, error=None,
        local_init_ms=local_init_ms, network_io_ms=(t_net1 - t_net0) * 1000.0,
        total_ms=(time.perf_counter() - t0) * 1000.0,
        extra={"credentials": credentials, "local_services": local_services, "circuit": _load_circuit(), "kit_root": str(KIT_ROOT)},
    )


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="sqsearch", description="MetaBot Search Kit Unified CLI")
    sub = ap.add_subparsers(dest="command", required=True)

    p_web = sub.add_parser("web", help="General web search (tavily -> searxng -> ddg)")
    p_web.add_argument("query")
    p_web.add_argument("-n", "--limit", type=int, default=8)
    p_web.add_argument("--depth", choices=["basic", "advanced"], default="basic")
    p_web.add_argument("--source", choices=["auto", "tavily", "searxng", "ddg"], default="auto")
    p_web.add_argument("--max-snippet", type=int, default=500)
    p_web.add_argument("--no-cache", action="store_true")

    p_read = sub.add_parser("read", help="Read webpage main content (HTML+Trafilatura -> Jina)")
    p_read.add_argument("url")
    p_read.add_argument("--max-chars", type=int, default=6000)
    p_read.add_argument("--engine", choices=["auto", "html", "jina"], default="auto")
    p_read.add_argument("--mode", choices=["full", "headings", "section", "range"], default="full")
    p_read.add_argument("--section", default="")
    p_read.add_argument("--start", type=int, default=0)
    p_read.add_argument("--selector", default="")
    p_read.add_argument("--remove-selector", default="")
    p_read.add_argument("--no-cache", action="store_true")

    p_gh = sub.add_parser("github", help="Search GitHub repos/code/issues (auto gh auth fallback)")
    p_gh.add_argument("kind", choices=["repo", "repos", "code", "issues", "issue"])
    p_gh.add_argument("query")
    p_gh.add_argument("--language", default="")
    p_gh.add_argument("--stars", default="")
    p_gh.add_argument("-n", "--limit", type=int, default=8)
    p_gh.add_argument("--max-snippet", type=int, default=500)
    p_gh.add_argument("--no-cache", action="store_true")

    p_rd = sub.add_parser("reddit", help="Search Reddit (auto site:reddit.com fallback on 403)")
    p_rd.add_argument("query")
    p_rd.add_argument("-n", "--limit", type=int, default=8)
    p_rd.add_argument("--subreddit", default="")
    p_rd.add_argument("--max-snippet", type=int, default=500)
    p_rd.add_argument("--no-cache", action="store_true")

    p_soc = sub.add_parser("social", help="Search social platforms")
    p_soc.add_argument("platform", choices=["xiaohongshu", "douyin", "bilibili", "weibo", "zhihu", "twitter", "youtube"])
    p_soc.add_argument("query")
    p_soc.add_argument("-n", "--limit", type=int, default=5)
    p_soc.add_argument("--max-snippet", type=int, default=500)
    p_soc.add_argument("--no-cache", action="store_true")

    p_wx = sub.add_parser("wechat", help="WeChat article search (TikHub v2) or full-text fetch")
    p_wx.add_argument("mode", choices=["keyword", "fetch"])
    p_wx.add_argument("arg")
    p_wx.add_argument("-n", "--limit", type=int, default=5)
    p_wx.add_argument("--pages", type=int, default=1)
    p_wx.add_argument("--days", type=int, default=None)
    p_wx.add_argument("--engine", choices=["auto", "tikhub", "sogou"], default="auto")
    p_wx.add_argument("--max-snippet", type=int, default=500)
    p_wx.add_argument("--max-chars", type=int, default=6000)

    p_un = sub.add_parser("union", help="Concurrent multi-platform search")
    p_un.add_argument("query")
    p_un.add_argument("--group", choices=["dev", "cn", "social", "search", "all"], default="dev")
    p_un.add_argument("-n", "--limit", type=int, default=5)
    p_un.add_argument("--max-snippet", type=int, default=500)

    p_doc = sub.add_parser("doctor", help="Check credentials, local services, and live backends")
    p_doc.add_argument("--live", action="store_true")
    p_doc.add_argument("--domestic", action="store_true", help="Include 6 domestic TikHub sources in --live")

    return ap


def main(argv: Optional[List[str]] = None) -> int:
    _ensure_utf8_streams()
    ap = build_parser()
    args = ap.parse_args(argv)

    if args.command == "web":
        res = cmd_web(args.query, max_results=args.limit, depth=args.depth, source=args.source, max_snippet=args.max_snippet, no_cache=args.no_cache)
    elif args.command == "read":
        res = cmd_read(
            args.url, max_chars=args.max_chars, engine=args.engine, mode=args.mode,
            section=args.section, start=args.start, selector=args.selector,
            remove_selector=args.remove_selector, no_cache=args.no_cache,
        )
    elif args.command == "github":
        res = cmd_github(args.kind, args.query, language=args.language, stars=args.stars, limit=args.limit, max_snippet=args.max_snippet, no_cache=args.no_cache)
    elif args.command == "reddit":
        res = cmd_reddit(args.query, limit=args.limit, subreddit=args.subreddit, max_snippet=args.max_snippet, no_cache=args.no_cache)
    elif args.command == "social":
        res = cmd_social(args.platform, args.query, limit=args.limit, max_snippet=args.max_snippet, no_cache=args.no_cache)
    elif args.command == "wechat":
        res = cmd_wechat(
            args.mode, args.arg, limit=args.limit, pages=args.pages, days=args.days,
            engine=args.engine, max_snippet=args.max_snippet, max_chars=args.max_chars,
        )
    elif args.command == "union":
        res = cmd_union(args.query, group=args.group, limit=args.limit, max_snippet=args.max_snippet)
    elif args.command == "doctor":
        res = cmd_doctor(live=args.live, include_domestic=args.domestic)
    else:
        raise ValueError(f"Unknown command: {args.command}")

    out_json = redact_secrets(json.dumps(res, ensure_ascii=False))
    print(out_json)
    print(
        f"[sqsearch] cmd={args.command} source={res.get('source')} status={res.get('status')} "
        f"count={res.get('count')} total_ms={res.get('timing', {}).get('total_ms')}",
        file=sys.stderr,
    )
    return 0 if res.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
