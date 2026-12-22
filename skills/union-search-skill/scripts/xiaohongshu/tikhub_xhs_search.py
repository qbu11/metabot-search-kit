#!/usr/bin/env python3
"""TikHub Xiaohongshu search notes client (app_v2/search_notes).

Upgraded from deprecated /api/v1/xiaohongshu/app/search_notes (HTTP 404)
to /api/v1/xiaohongshu/app_v2/search_notes with xsec_token clickable URLs,
auto-pagination, strict HTTP/business validation, and partial-failure reporting.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tikhub_common import (  # noqa: E402
    check_tikhub_response,
    clean_html_text,
    load_env_candidates,
    safe_truncate,
    tikhub_request,
)

DEFAULT_HOST = "api.tikhub.io"
DEFAULT_PATH = "/api/v1/xiaohongshu/app_v2/search_notes"
DEFAULT_SAVE_SUFFIX = "xhs_search_notes"
MAX_AUTO_PAGES = 5


def load_env_file(path):
    """Load trusted kit .env files (and optional explicit --env-file)."""
    load_env_candidates(extra_env_file=path, script_path=__file__)


def get_env_int(name, default):
    value = os.getenv(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def get_env_str(name, default):
    return os.getenv(name) or default


def get_env_file_from_argv(argv):
    for i, arg in enumerate(argv):
        if arg == "--env-file" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return ""


def _normalize_note_type(val):
    if not val:
        return "不限"
    mapping = {
        "视频": "视频笔记",
        "图文": "普通笔记",
        "普通": "普通笔记",
        "直播": "直播笔记",
    }
    return mapping.get(str(val).strip(), str(val).strip())


def normalize_v2_params(params):
    """Map both legacy app/search_notes keys and app_v2/search_notes keys cleanly."""
    p = dict(params or {})
    note_type = p.get("note_type") or p.get("filter_note_type") or "不限"
    time_filter = p.get("time_filter") or p.get("filter_note_time") or "不限"
    search_session_id = p.get("search_session_id")
    if search_session_id is None:
        search_session_id = p.get("session_id", "")

    out = {
        "keyword": p.get("keyword", ""),
        "page": p.get("page", 1),
        "sort_type": p.get("sort_type") or "general",
        "note_type": _normalize_note_type(note_type),
        "time_filter": time_filter,
        "source": p.get("source") or "explore_feed",
        "ai_mode": 0 if p.get("ai_mode") is None else p["ai_mode"],
    }
    if p.get("search_id"):
        out["search_id"] = p["search_id"]
    if search_session_id:
        out["search_session_id"] = search_session_id
    return out


def normalize_legacy_params(params):
    """Preserve legacy app/search_notes param names when a custom non-app_v2 path is requested."""
    p = dict(params or {})
    return {
        "keyword": p.get("keyword", ""),
        "page": p.get("page", 1),
        "sort_type": p.get("sort_type") or "general",
        "filter_note_type": p.get("filter_note_type") or p.get("note_type") or "不限",
        "filter_note_time": p.get("filter_note_time") or p.get("time_filter") or "不限",
        "search_id": p.get("search_id", ""),
        "session_id": p.get("session_id") if p.get("session_id") is not None else p.get("search_session_id", ""),
    }


def parse_args():
    examples = (
        "Examples:\n"
        '  python tikhub_xhs_search.py "AI Agent" --limit 10\n'
        '  python tikhub_xhs_search.py --keyword 美食 --page 1 --sort-type general\n'
        '  python tikhub_xhs_search.py "穿搭" --note-type 视频笔记 --time-filter 一周内\n'
    )
    parser = argparse.ArgumentParser(
        description="TikHub Xiaohongshu search notes client (app_v2)",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=examples,
    )
    parser.add_argument("--env-file", default=get_env_file_from_argv(sys.argv), help="Env file path")
    parser.add_argument("keyword", nargs="?", help="Search keyword (positional)")
    parser.add_argument("--keyword", dest="keyword_opt", help="Search keyword (overrides positional)")
    parser.add_argument("--token", help="API token")
    parser.add_argument("--page", type=int, help="Starting page number (default: 1)")
    parser.add_argument("--search-id", help="Search ID from XHS API")
    parser.add_argument("--session-id", help="Legacy alias for --search-session-id")
    parser.add_argument("--search-session-id", help="Search session ID from XHS API")
    parser.add_argument("--sort-type", help="Sort type, e.g. general")
    parser.add_argument("--note-type", help="Note type: 不限/视频笔记/普通笔记/直播笔记")
    parser.add_argument("--filter-note-type", help="Legacy alias for --note-type")
    parser.add_argument("--time-filter", help="Time filter: 不限/一天内/一周内/半年内")
    parser.add_argument("--filter-note-time", help="Legacy alias for --time-filter")
    parser.add_argument("--source", help="Source parameter (default: explore_feed)")
    parser.add_argument("--host", help="API host")
    parser.add_argument("--path", help="API path")
    parser.add_argument("--timeout", type=int, help="Timeout seconds")
    parser.add_argument("--limit", type=int, help="Max items to output (default: 10, -1 for all)")
    parser.add_argument("--sort-by", help="Sort by stats field: liked_count/collected_count/comments_count")
    parser.add_argument("--sort-order", choices=["asc", "desc"], help="Sort order (asc/desc)")
    parser.add_argument("--save-raw", action="store_true", help="Save raw API responses into responses/")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    return parser.parse_args()


def apply_env_defaults(args):
    args.token = args.token or get_env_str("TIKHUB_TOKEN", "")
    args.keyword = args.keyword_opt or args.keyword or get_env_str("TIKHUB_XHS_KEYWORD", "")
    args.page = args.page or get_env_int("TIKHUB_XHS_PAGE", 1)
    args.search_id = args.search_id or get_env_str("TIKHUB_XHS_SEARCH_ID", "")
    args.search_session_id = (
        args.search_session_id
        or args.session_id
        or get_env_str("TIKHUB_XHS_SESSION_ID", "")
    )
    args.sort_type = args.sort_type or get_env_str("TIKHUB_XHS_SORT_TYPE", "general")
    args.raw_note_type = args.note_type or args.filter_note_type or get_env_str("TIKHUB_XHS_FILTER_NOTE_TYPE", "不限")
    args.note_type = _normalize_note_type(args.raw_note_type)
    args.time_filter = (
        args.time_filter or args.filter_note_time or get_env_str("TIKHUB_XHS_FILTER_NOTE_TIME", "不限")
    )
    args.source = args.source or get_env_str("TIKHUB_XHS_SOURCE", "")
    args.host = args.host or get_env_str("TIKHUB_HOST", DEFAULT_HOST)
    args.path = args.path or get_env_str("TIKHUB_XHS_PATH", DEFAULT_PATH)
    args.timeout = args.timeout or get_env_int("TIKHUB_TIMEOUT", 30)
    args.limit = args.limit if args.limit is not None else get_env_int("TIKHUB_XHS_LIMIT", 10)
    args.sort_by = args.sort_by or get_env_str("TIKHUB_XHS_SORT_BY", "")
    args.sort_order = args.sort_order or get_env_str("TIKHUB_XHS_SORT_ORDER", "desc")
    return args


def fetch_search_notes(token, params, host=DEFAULT_HOST, path=DEFAULT_PATH, timeout=30):
    req_params = normalize_v2_params(params) if "app_v2" in path else normalize_legacy_params(params)
    return tikhub_request(
        method="GET",
        host=host,
        path=path,
        token=token,
        params=req_params,
        timeout=timeout,
        max_retries=4,
        retry_delay=1.0,
    )


def dedupe_keep_order(values):
    seen = set()
    output = []
    for value in values:
        if value not in seen:
            seen.add(value)
            output.append(value)
    return output


def extract_tags_from_text(text):
    if not text:
        return []
    matches = re.findall(r"#([^#\s]+)", text)
    return dedupe_keep_order([f"#{match}" for match in matches])


def infer_note_type(note):
    raw_type = note.get("type")
    if isinstance(raw_type, str):
        lowered = raw_type.lower()
        if "video" in lowered:
            return "video"
        if lowered in ("normal", "image", "note"):
            return "image"

    images = note.get("images_list") or []
    if images:
        return "image"

    if note.get("has_music"):
        return "video"

    return "unknown"


def coerce_int(value):
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value))
    except ValueError:
        return 0


def sort_items(items, sort_by, sort_order):
    if not sort_by:
        return items
    reverse = sort_order != "asc"
    return sorted(
        items,
        key=lambda item: coerce_int((item.get("stats") or {}).get(sort_by)),
        reverse=reverse,
    )


def build_note_url(note_id, xsec_token=""):
    if not note_id:
        return ""
    base = f"https://www.xiaohongshu.com/explore/{note_id}"
    if xsec_token:
        return f"{base}?xsec_token={quote(str(xsec_token), safe='')}&xsec_source=pc_search"
    return base


def extract_pagination(result):
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return "", "", False
    search_id = data.get("search_id") or data.get("searchId") or ""
    session_id = data.get("search_session_id") or data.get("sessionId") or ""
    next_page = bool(data.get("next_page"))
    inner = data.get("data")
    if isinstance(inner, dict):
        search_id = search_id or inner.get("search_id") or inner.get("searchId") or ""
        session_id = session_id or inner.get("search_session_id") or inner.get("sessionId") or ""
        if "has_more" in inner:
            next_page = bool(inner.get("has_more"))
    return search_id, session_id, next_page


def extract_items(result):
    items = []
    data = result.get("data") if isinstance(result, dict) else None
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            data = None

    if isinstance(data, dict):
        inner = data.get("data")
        if isinstance(inner, dict):
            items = inner.get("items", [])
        elif isinstance(inner, list):
            items = inner
        else:
            items = data.get("items", [])
    elif isinstance(data, list):
        items = data

    if not isinstance(items, list):
        return []

    output = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        note = entry.get("note")
        if not isinstance(note, dict):
            continue

        note_id = note.get("id") or note.get("note_id")
        if not note_id:
            continue
        title = clean_html_text(note.get("title") or "")
        desc = clean_html_text(note.get("desc") or "")
        tags = dedupe_keep_order(extract_tags_from_text(title) + extract_tags_from_text(desc))
        user = note.get("user") if isinstance(note.get("user"), dict) else {}
        xsec_token = note.get("xsec_token") or entry.get("xsec_token") or ""
        interact = note.get("interact_info") if isinstance(note.get("interact_info"), dict) else {}

        output.append({
            "note_id": note_id,
            "title": title or desc[:60],
            "url": build_note_url(note_id, xsec_token),
            "xsec_token": xsec_token,
            "tags": tags,
            "desc": desc,
            "note_type": infer_note_type(note),
            "raw_type": note.get("type"),
            "timestamp": note.get("timestamp"),
            "stats": {
                "liked_count": note.get("liked_count", interact.get("liked_count")),
                "collected_count": note.get("collected_count", interact.get("collected_count")),
                "comments_count": note.get("comments_count", interact.get("comments_count")),
            },
            "author": {
                "user_id": user.get("userid") or user.get("user_id"),
                "red_id": user.get("red_id"),
                "nickname": user.get("nickname"),
            },
        })
    return output


def _emit_json(obj, pretty=False):
    indent = 2 if pretty else None
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    print(json.dumps(obj, indent=indent, ensure_ascii=False))


def main():
    env_file = get_env_file_from_argv(sys.argv)
    load_env_file(env_file)
    args = apply_env_defaults(parse_args())

    if not args.token:
        err = "Missing API token. Set --token or TIKHUB_TOKEN."
        print(err, file=sys.stderr)
        _emit_json({"success": False, "source": "xiaohongshu", "error": err, "items": []}, args.pretty)
        return 2
    if not args.keyword:
        err = "Missing keyword. Provide positional keyword or --keyword."
        print(err, file=sys.stderr)
        _emit_json({"success": False, "source": "xiaohongshu", "error": err, "items": []}, args.pretty)
        return 2

    target_limit = args.limit if args.limit is not None else 10
    if target_limit == 0:
        _emit_json(
            {"success": True, "source": "xiaohongshu", "query": args.keyword, "count": 0, "saved_to": None, "items": []},
            args.pretty,
        )
        return 0

    collected = []
    seen_ids = set()
    page = args.page
    search_id = args.search_id
    session_id = args.search_session_id
    raw_pages = []
    page_error = None

    max_pages = 1 if target_limit < 0 else MAX_AUTO_PAGES
    for _ in range(max_pages):
        params = {
            "keyword": args.keyword,
            "page": page,
            "sort_type": args.sort_type,
            "note_type": args.note_type,
            "filter_note_type": args.raw_note_type,
            "time_filter": args.time_filter,
            "filter_note_time": args.time_filter,
            "search_id": search_id,
            "search_session_id": session_id,
            "session_id": session_id,
            "source": args.source,
        }
        try:
            result = fetch_search_notes(
                token=args.token,
                params=params,
                host=args.host,
                path=args.path,
                timeout=args.timeout,
            )
        except Exception as exc:
            page_error = safe_truncate(str(exc), 240, extra_secret=args.token)
            break

        ok, err_msg = check_tikhub_response(result, platform="xiaohongshu", extra_secret=args.token)
        if not ok:
            page_error = err_msg
            break

        raw_pages.append(result)
        page_items = extract_items(result)
        added = 0
        for it in page_items:
            nid = it.get("note_id")
            if nid and nid in seen_ids:
                continue
            if nid:
                seen_ids.add(nid)
            collected.append(it)
            added += 1

        next_sid, next_sess, has_next = extract_pagination(result)
        search_id = next_sid or search_id
        session_id = next_sess or session_id
        if target_limit < 0 or len(collected) >= target_limit or not has_next or added == 0:
            break
        page += 1

    save_path = None
    if args.save_raw and raw_pages:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        save_dir = os.path.join(base_dir, "responses")
        os.makedirs(save_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        save_path = os.path.join(save_dir, f"{timestamp}_{DEFAULT_SAVE_SUFFIX}.json")
        payload_to_save = raw_pages[0] if len(raw_pages) == 1 else raw_pages
        with open(save_path, "w", encoding="utf-8") as handle:
            json.dump(payload_to_save, handle, ensure_ascii=False)

    items = sort_items(collected, args.sort_by, args.sort_order)
    if target_limit >= 0:
        items = items[:target_limit]

    if page_error:
        print(page_error, file=sys.stderr)
        _emit_json(
            {
                "success": False,
                "partial": bool(items),
                "source": "xiaohongshu",
                "query": args.keyword,
                "count": len(items),
                "saved_to": save_path,
                "error": page_error,
                "items": items,
            },
            args.pretty,
        )
        return 1

    output = {
        "success": True,
        "source": "xiaohongshu",
        "query": args.keyword,
        "count": len(items),
        "saved_to": save_path,
        "items": items,
    }
    _emit_json(output, args.pretty)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
