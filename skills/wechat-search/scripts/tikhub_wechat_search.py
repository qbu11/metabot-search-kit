#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
微信公众号关键词搜索 — TikHub v2 API 后端
=========================================

通过 TikHub `POST /api/v1/wechat_search/v2/fetch_search` 检索微信公众号文章，
直接返回校验通过的 `https://mp.weixin.qq.com/s?...` 原文链接，免搜狗浏览器与验证码。
"""
from __future__ import annotations

import html
import logging
import os
import re
import socket
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

logger = logging.getLogger("wechat-search")

DEFAULT_HOST = "https://api.tikhub.io"
DEFAULT_PATH = "/api/v1/wechat_search/v2/fetch_search"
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
    "unauthorized",
    "forbidden",
    "invalid_api_key",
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
        if key and key not in os.environ:
            os.environ[key] = val


def load_tikhub_env() -> str:
    """Resolve TIKHUB_TOKEN from trusted kit .env files only (never auto-read CWD .env)."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / ".env",  # metabot-search-kit/.env
        here.parents[2] / "union-search-skill" / ".env",
    ]
    for path in candidates:
        _load_env_file(path)
    return os.getenv("TIKHUB_TOKEN", "").strip()


def _resolve_proxies() -> Optional[Dict[str, Optional[str]]]:
    explicit = os.getenv("SEARCH_PROXY", "").strip()
    if explicit:
        if explicit.lower() in ("none", "off", "direct"):
            return {"http": None, "https": None}
        return {"http": explicit, "https": explicit}
    for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        existing = os.getenv(k, "").strip()
        if existing:
            return {"http": existing, "https": existing}
    for candidate in _PROXY_CANDIDATES:
        port = int(candidate.rsplit(":", 1)[1])
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return {"http": candidate, "https": candidate}
        except OSError:
            continue
    return None


def _clean_text(text: Any) -> str:
    """Strip HTML tags FIRST, then unescape entities."""
    if not text:
        return ""
    no_tags = _TAG_RE.sub("", str(text))
    return _WS_RE.sub(" ", html.unescape(no_tags)).strip()


def _format_ts(ts: Any, fallback: str = "") -> str:
    if ts:
        try:
            t = int(ts)
            if t > 10**12:
                t //= 1000
            return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")
        except (ValueError, TypeError, OSError):
            pass
    return fallback


def _is_valid_wechat_article_url(raw_url: str) -> Tuple[bool, str]:
    """Require exact mp.weixin.qq.com host and article path (/s or /mp/)."""
    u = str(raw_url or "").strip()
    if not u:
        return False, ""
    if u.startswith("http://"):
        u = "https://" + u[len("http://"):]
    parsed = urlparse(u)
    if parsed.scheme != "https":
        return False, ""
    if (parsed.hostname or "").lower() != "mp.weixin.qq.com":
        return False, ""
    if not (parsed.path.startswith("/s") or parsed.path.startswith("/mp/")):
        return False, ""
    return True, u


def _extract_raw_items(payload: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[int], str, bool]:
    data = payload.get("data")
    if not isinstance(data, dict):
        return [], None, "", False
    results_obj = data.get("results")
    items: List[Dict[str, Any]] = []
    if isinstance(results_obj, dict):
        blocks = results_obj.get("data")
        if isinstance(blocks, list):
            for blk in blocks:
                if isinstance(blk, dict) and isinstance(blk.get("items"), list):
                    items.extend(blk["items"])
        elif isinstance(results_obj.get("items"), list):
            items.extend(results_obj["items"])
    elif isinstance(results_obj, list):
        items.extend(results_obj)

    raw_offset = data.get("offset")
    next_offset: Optional[int] = None
    if isinstance(raw_offset, int) and not isinstance(raw_offset, bool):
        next_offset = raw_offset
    elif isinstance(raw_offset, str) and raw_offset.isdigit():
        next_offset = int(raw_offset)

    next_cursor = str(data.get("cursor") or "").strip()
    has_more = bool(data.get("continue_flag")) and not bool(data.get("no_more"))
    return items, next_offset, next_cursor, has_more


def _redact(msg: Any, token: str) -> str:
    out = str(msg if msg is not None else "")
    secrets = []
    if token and len(token) >= 8:
        secrets.append(token)
    for k, v in os.environ.items():
        if v and len(v) >= 8 and any(t in k.upper() for t in ("KEY", "TOKEN", "SECRET", "COOKIE", "PASSWORD")):
            secrets.append(v)
    for s in sorted(set(secrets), key=len, reverse=True):
        if s in out:
            out = out.replace(s, "[REDACTED]")
    return out


def _safe_truncate(msg: Any, max_len: int, token: str) -> str:
    redacted = _redact(msg, token)
    return redacted[:max_len] if max_len > 0 and len(redacted) > max_len else redacted


def _validate_https_host(host: str) -> str:
    h = str(host or "").strip()
    if h.startswith("http://"):
        raise ValueError(f"Refusing plaintext HTTP host for credentialed WeChat API: {h}")
    if not h.startswith("https://"):
        h = f"https://{h}"
    return h.rstrip("/")


class TikHubWeChatSearch:
    """TikHub v2 微信公众号文章搜索客户端"""

    def __init__(
        self,
        token: Optional[str] = None,
        host: str = DEFAULT_HOST,
        path: str = DEFAULT_PATH,
        timeout: int = 30,
    ):
        self.token = (token or load_tikhub_env()).strip()
        self.host = _validate_https_host(host)
        self.path = path if path.startswith("/") else f"/{path}"
        self.timeout = timeout
        self.last_error: Optional[str] = None

    def _fetch_page(
        self,
        keyword: str,
        offset: int = 0,
        cursor: str = "",
        business_type: str = "article",
    ) -> Dict[str, Any]:
        if not self.token:
            raise RuntimeError("Missing TIKHUB_TOKEN")
        proxies = _resolve_proxies()
        body: Dict[str, Any] = {
            "keyword": keyword,
            "business_type": business_type,
        }
        if offset:
            body["offset"] = offset
        if cursor:
            body["cursor"] = cursor

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": DEFAULT_UA,
        }
        max_attempts = 2
        last_err = ""
        for attempt in range(max_attempts):
            try:
                req_kwargs: Dict[str, Any] = {
                    "json": body,
                    "headers": headers,
                    "timeout": self.timeout,
                }
                if proxies is not None:
                    req_kwargs["proxies"] = proxies
                resp = requests.post(f"{self.host}{self.path}", **req_kwargs)
            except requests.exceptions.ReadTimeout as exc:
                # Request may already be billed; never retry ReadTimeout
                raise RuntimeError(f"TikHub 微信搜索读取超时: {_safe_truncate(exc, 200, self.token)}") from exc
            except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError) as exc:
                last_err = f"TikHub 微信搜索连接失败: {_safe_truncate(exc, 200, self.token)}"
                if attempt < max_attempts - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(last_err) from exc
            except requests.RequestException as exc:
                raise RuntimeError(f"TikHub 微信搜索请求异常: {_safe_truncate(exc, 200, self.token)}") from exc

            try:
                data = resp.json()
                if not isinstance(data, dict):
                    raise ValueError("non-dict JSON")
            except ValueError as exc:
                snippet = _safe_truncate(resp.text, 200, self.token)
                last_err = f"TikHub 微信搜索 HTTP {resp.status_code}: 非 JSON 响应: {snippet}"
                if resp.status_code in (502, 503, 504) and attempt < max_attempts - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(last_err) from exc

            raw_code = data.get("code")
            detail = data.get("detail")
            if raw_code is None and isinstance(detail, dict):
                raw_code = detail.get("code")
            code_int = raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else (
                int(raw_code) if isinstance(raw_code, str) and raw_code.isdigit() else None
            )

            if resp.status_code == 200 and code_int == 200 and data.get("success") is not False and not data.get("error"):
                return data

            if isinstance(detail, dict):
                msg_raw = f"{detail.get('message_zh') or ''} {detail.get('message') or ''}".strip() or str(detail)
            else:
                msg_raw = f"{data.get('message_zh') or ''} {data.get('message') or ''} {detail or ''} {data.get('error') or ''}".strip()
            msg_low = msg_raw.lower()
            safe_code = _safe_truncate(raw_code, 32, self.token)
            safe_msg = _safe_truncate(msg_raw, 200, self.token)
            last_err = f"TikHub 微信搜索失败 (HTTP {resp.status_code}, code={safe_code}): {safe_msg}"

            is_denied = code_int in _NON_RETRYABLE_CODES or any(m in msg_low for m in _NON_RETRYABLE_MARKERS)
            is_retryable = (not is_denied) and (
                resp.status_code in (502, 503, 504)
                or (resp.status_code == 400 and any(m in msg_low for m in _UNCHARGED_400_MARKERS))
            )
            if is_retryable and attempt < max_attempts - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(last_err)
        raise RuntimeError(last_err)

    def search(
        self,
        keyword: str,
        limit: int = 10,
        max_pages: int = 3,
        days: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """检索微信公众号文章，严格校验文章链接、防游标回退并记录部分分页错误。"""
        self.last_error = None
        if limit == 0:
            return []

        cutoff_ts = int(time.time()) - days * 86400 if days and days > 0 else None
        articles: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        offset = 0
        cursor = ""
        visited_positions: set[Tuple[int, str]] = {(0, "")}
        pages = max(1, min(max_pages, 5))

        for page_idx in range(pages):
            try:
                payload = self._fetch_page(keyword=keyword, offset=offset, cursor=cursor)
            except Exception as exc:
                self.last_error = _safe_truncate(str(exc), 240, self.token)
                if not articles:
                    raise
                logger.error("第 %d 页分页失败（保留前 %d 篇）: %s", page_idx + 1, len(articles), self.last_error)
                break

            raw_items, next_offset, next_cursor, has_more = _extract_raw_items(payload)
            if not raw_items:
                break

            added = 0
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                valid_url, clean_url = _is_valid_wechat_article_url(it.get("doc_url") or it.get("url") or "")
                if not valid_url:
                    continue

                title = _clean_text(it.get("title") or "")
                if not title:
                    continue

                ts_val = it.get("date") or it.get("timestamp")
                if cutoff_ts is not None and ts_val:
                    try:
                        t_int = int(ts_val)
                        if t_int > 10**12:
                            t_int //= 1000
                        if t_int < cutoff_ts:
                            continue
                    except (ValueError, TypeError):
                        pass

                dedup_key = str(it.get("docID") or clean_url)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                src = it.get("source") if isinstance(it.get("source"), dict) else {}
                summary = _clean_text(it.get("desc") or it.get("summary") or "")
                account = _clean_text(src.get("title") or it.get("account") or "")
                rel_time = _clean_text(src.get("dateTime") or "")
                date_str = _format_ts(ts_val, fallback=rel_time)

                articles.append({
                    "title": title,
                    "account": account,
                    "date": date_str,
                    "relative_time": rel_time,
                    "link": clean_url,
                    "summary": summary,
                    "doc_id": str(it.get("docID") or ""),
                })
                added += 1
                if limit > 0 and len(articles) >= limit:
                    return articles[:limit]

            logger.info("TikHub 微信搜索第 %d 页获取 %d 篇有效文章（累计 %d 篇）", page_idx + 1, added, len(articles))

            # 严格校验游标前进：拒绝缺失、回退或重复游标（防止 0 -> 10 -> 0 重复扣费）
            if not has_more:
                break
            eff_offset = next_offset if next_offset is not None else 0
            if next_cursor == "" and (next_offset is None or eff_offset <= offset):
                break
            next_pos = (eff_offset, next_cursor)
            if next_pos in visited_positions:
                break
            visited_positions.add(next_pos)
            offset = eff_offset
            cursor = next_cursor

        return articles[:limit] if limit > 0 else articles
