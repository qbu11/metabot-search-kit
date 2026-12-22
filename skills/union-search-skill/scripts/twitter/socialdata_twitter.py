#!/usr/bin/env python3
"""SocialData Twitter/X Data API adapter (https://docs.socialdata.tools/).

Supported operations:
- search_tweets(): GET https://api.socialdata.tools/twitter/search
- get_user_profile(): GET https://api.socialdata.tools/twitter/user/{username}
- get_tweet(): GET https://api.socialdata.tools/twitter/tweets/{tweet_id}

Security & billing invariants:
- Reads only trusted kit .env files when run standalone (never untrusted CWD .env).
- Strict HTTPS with allow_redirects=False so Bearer credentials cannot leak across redirects.
- Redacts SOCIALDATA_API_KEY BEFORE truncating error bodies.
- Never retries 401/402/403/404/422/429 or ReadTimeout (avoids burning credits).
- Preserves page-1 items and surfaces partial error if pagination page 2+ fails.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests

sys.dont_write_bytecode = True

DEFAULT_BASE_URL = "https://api.socialdata.tools"
DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
MAX_AUTO_PAGES = 3
_PROXY_CANDIDATES = (
    "http://127.0.0.1:7897",
    "http://127.0.0.1:7890",
    "http://127.0.0.1:10809",
)
_URL_CREDS_RE = re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@", re.IGNORECASE)

_SCRIPT_DIR = Path(__file__).resolve().parent
_UNION_SKILL_ROOT = _SCRIPT_DIR.parent.parent
_KIT_ROOT = _UNION_SKILL_ROOT.parent.parent


class SocialDataError(RuntimeError):
    """Typed SocialData API error preserving HTTP status code."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def redact_secret(text: Any, secret: str = "") -> str:
    out = _URL_CREDS_RE.sub(r"\1[REDACTED]@", str(text if text is not None else ""))
    tokens = {secret} if secret and len(secret) >= 8 else set()
    env_key = os.getenv("SOCIALDATA_API_KEY", "").strip()
    if len(env_key) >= 8:
        tokens.add(env_key)
    for tok in sorted(tokens, key=len, reverse=True):
        if tok in out:
            out = out.replace(tok, "[REDACTED]")
    return out


def safe_truncate(text: Any, max_len: int = 240, secret: str = "") -> str:
    cleaned = redact_secret(text, secret=secret)
    if max_len > 0 and len(cleaned) > max_len:
        return cleaned[:max_len]
    return cleaned


def load_trusted_env() -> str:
    """Load SOCIALDATA_API_KEY from os.environ or trusted kit .env files only."""
    for env_path in (_KIT_ROOT / ".env", _UNION_SKILL_ROOT / ".env"):
        if not env_path.is_file():
            continue
        try:
            for raw in env_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except OSError:
            continue
    return os.getenv("SOCIALDATA_API_KEY", "").strip()


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_proxies() -> Optional[Dict[str, Optional[str]]]:
    explicit = os.getenv("SEARCH_PROXY", "").strip()
    if explicit:
        if explicit.lower() in ("none", "off", "direct"):
            return {"http": None, "https": None}
        return {"http": explicit, "https": explicit}
    for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        val = os.getenv(k, "").strip()
        if val:
            return {"http": val, "https": val}
    for candidate in _PROXY_CANDIDATES:
        port = int(candidate.rsplit(":", 1)[1])
        if _port_open("127.0.0.1", port):
            return {"http": candidate, "https": candidate}
    return None


def _request_json(
    path: str,
    *,
    token: str,
    params: Optional[Dict[str, Any]] = None,
    base_url: str = DEFAULT_BASE_URL,
    proxies: Optional[Dict[str, Optional[str]]] = None,
    timeout: int = 25,
    max_transport_retries: int = 1,
) -> Dict[str, Any]:
    if not token:
        raise SocialDataError("Missing SOCIALDATA_API_KEY", status_code=401)
    if not base_url.startswith("https://"):
        raise SocialDataError("Refusing non-HTTPS SocialData base_url")

    url = base_url.rstrip("/") + "/" + path.lstrip("/")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": DEFAULT_UA,
    }
    req_proxies = proxies if proxies is not None else resolve_proxies()

    last_exc: Optional[Exception] = None
    for attempt in range(max_transport_retries + 1):
        try:
            kwargs: Dict[str, Any] = {
                "params": params,
                "headers": headers,
                "timeout": timeout,
                "allow_redirects": False,
            }
            if req_proxies is not None:
                kwargs["proxies"] = req_proxies
            resp = requests.get(url, **kwargs)
        except (requests.exceptions.SSLError, requests.exceptions.ConnectionError) as exc:
            last_exc = exc
            if attempt < max_transport_retries:
                time.sleep(0.5)
                continue
            raise SocialDataError(
                f"SocialData network error: {safe_truncate(exc, 200, token)}",
                status_code=None,
            ) from exc
        except requests.exceptions.RequestException as exc:
            # Never blindly retry ReadTimeout (upstream may have billed the request)
            raise SocialDataError(
                f"SocialData request failed: {safe_truncate(exc, 200, token)}",
                status_code=None,
            ) from exc

        if resp.status_code == 200:
            try:
                data = resp.json()
            except ValueError as exc:
                raise SocialDataError(
                    f"SocialData returned non-JSON HTTP 200: {safe_truncate(resp.text, 160, token)}",
                    status_code=502,
                ) from exc
            if not isinstance(data, dict):
                raise SocialDataError("SocialData returned unexpected JSON shape", status_code=502)
            if data.get("status") == "error":
                msg = safe_truncate(data.get("message") or data, 200, token)
                raise SocialDataError(f"SocialData error: {msg}", status_code=502)
            return data

        err_body = safe_truncate(resp.text, 220, token)
        if resp.status_code in (502, 503, 504) and attempt < max_transport_retries:
            time.sleep(0.5)
            continue
        raise SocialDataError(f"HTTP {resp.status_code}: {err_body}", status_code=resp.status_code)

    raise SocialDataError(f"SocialData failed: {safe_truncate(last_exc, 200, token)}")


def normalize_tweet(tw: Dict[str, Any]) -> Dict[str, Any]:
    user = tw.get("user") if isinstance(tw.get("user"), dict) else {}
    screen_name = str(user.get("screen_name") or "").strip()
    tweet_id = str(tw.get("id_str") or tw.get("id") or "").strip()
    text = str(tw.get("full_text") or tw.get("text") or "").strip()
    url = f"https://x.com/{screen_name}/status/{tweet_id}" if screen_name and tweet_id else ""
    prefix = f"@{screen_name}: " if screen_name else ""
    return {
        "tweet_id": tweet_id,
        "title": f"{prefix}{text[:80]}",
        "url": url,
        "content": text,
        "author": screen_name,
        "author_name": str(user.get("name") or "").strip(),
        "published_at": str(tw.get("tweet_created_at") or "").strip(),
        "metrics": {
            "favorites": tw.get("favorite_count", 0),
            "retweets": tw.get("retweet_count", 0),
            "replies": tw.get("reply_count", 0),
            "quotes": tw.get("quote_count", 0),
            "views": tw.get("views_count", 0),
        },
    }


def search_tweets(
    query: str,
    *,
    search_type: str = "Top",
    limit: int = 5,
    token: str = "",
    proxies: Optional[Dict[str, Optional[str]]] = None,
    timeout: int = 25,
    max_pages: int = MAX_AUTO_PAGES,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Search tweets via GET /twitter/search with cursor pagination and partial-error preservation."""
    if limit <= 0:
        return [], None
    api_key = token.strip() or load_trusted_env()
    if not api_key:
        raise SocialDataError("Missing SOCIALDATA_API_KEY", status_code=401)

    stype = "Latest" if str(search_type).lower() == "latest" else "Top"
    collected: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    cursor: Optional[str] = None
    partial_err: Optional[str] = None

    for _ in range(max(1, max_pages)):
        params: Dict[str, Any] = {"query": query, "type": stype}
        if cursor:
            params["cursor"] = cursor
        try:
            data = _request_json(
                "/twitter/search",
                token=api_key,
                params=params,
                proxies=proxies,
                timeout=timeout,
            )
        except Exception as exc:
            if not collected:
                raise
            partial_err = safe_truncate(str(exc), 220, api_key)
            break

        tweets = data.get("tweets") or []
        added = 0
        for tw in tweets:
            if not isinstance(tw, dict):
                continue
            item = normalize_tweet(tw)
            tid = item["tweet_id"] or item["url"]
            if tid and tid in seen_ids:
                continue
            if tid:
                seen_ids.add(tid)
            collected.append(item)
            added += 1
            if len(collected) >= limit:
                return collected[:limit], None

        next_cursor = data.get("next_cursor")
        if not next_cursor or next_cursor == cursor or added == 0:
            break
        cursor = str(next_cursor)

    return collected[:limit], partial_err


def get_user_profile(
    username: str,
    *,
    token: str = "",
    proxies: Optional[Dict[str, Optional[str]]] = None,
    timeout: int = 25,
) -> Dict[str, Any]:
    api_key = token.strip() or load_trusted_env()
    clean = username.strip().lstrip("@")
    if not clean:
        raise SocialDataError("Missing username", status_code=422)
    return _request_json(
        f"/twitter/user/{quote(clean, safe='')}",
        token=api_key,
        proxies=proxies,
        timeout=timeout,
    )


def get_tweet(
    tweet_id: str,
    *,
    token: str = "",
    proxies: Optional[Dict[str, Optional[str]]] = None,
    timeout: int = 25,
) -> Dict[str, Any]:
    api_key = token.strip() or load_trusted_env()
    clean = tweet_id.strip()
    if not clean.isdigit():
        raise SocialDataError("Invalid tweet_id (must be digits)", status_code=422)
    return _request_json(
        f"/twitter/tweets/{clean}",
        token=api_key,
        proxies=proxies,
        timeout=timeout,
    )


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    ap = argparse.ArgumentParser(description="SocialData Twitter/X API CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_s = sub.add_parser("search", help="Search tweets")
    p_s.add_argument("query")
    p_s.add_argument("--type", choices=["Top", "Latest"], default="Top")
    p_s.add_argument("-n", "--limit", type=int, default=5)

    p_u = sub.add_parser("user", help="Get user profile")
    p_u.add_argument("username")

    p_t = sub.add_parser("tweet", help="Get single tweet details")
    p_t.add_argument("tweet_id")

    args = ap.parse_args(argv)
    token = load_trusted_env()

    try:
        if args.cmd == "search":
            items, partial_err = search_tweets(args.query, search_type=args.type, limit=args.limit, token=token)
            out = {
                "success": partial_err is None,
                "source": "twitter:socialdata",
                "query": args.query,
                "count": len(items),
                "results": items,
                "error": partial_err,
            }
            print(redact_secret(json.dumps(out, ensure_ascii=False), token))
            return 0 if partial_err is None else 1
        if args.cmd == "user":
            data = get_user_profile(args.username, token=token)
            print(redact_secret(json.dumps({"success": True, "source": "twitter:socialdata", "user": data}, ensure_ascii=False), token))
            return 0
        if args.cmd == "tweet":
            data = get_tweet(args.tweet_id, token=token)
            print(redact_secret(json.dumps({"success": True, "source": "twitter:socialdata", "tweet": normalize_tweet(data)}, ensure_ascii=False), token))
            return 0
    except Exception as exc:
        err = safe_truncate(str(exc), 240, token)
        print(json.dumps({"success": False, "source": "twitter:socialdata", "error": err}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
