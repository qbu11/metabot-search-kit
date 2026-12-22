#!/usr/bin/env python3
"""TikHub Weibo search API client (app/fetch_search_all).

Features:
- CWD-independent .env & proxy loading
- Auto-pagination across pages with weibo_id deduplication to satisfy --limit
- HTML cleanup for content and clickable https://weibo.com/<uid>/<mid> URLs
- Honest non-zero exit on HTTP/API failure; no dirty disk writes unless --save-raw
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tikhub_common import (  # noqa: E402
    check_tikhub_response,
    clean_html_text,
    load_env_candidates,
    safe_truncate,
    tikhub_request,
)

DEFAULT_HOST = "api.tikhub.io"
DEFAULT_PATH = "/api/v1/weibo/app/fetch_search_all"
DEFAULT_SAVE_SUFFIX = "weibo_search"
MAX_AUTO_PAGES = 5


def fetch_search(token, keyword, page=1, host=DEFAULT_HOST, path=DEFAULT_PATH, timeout=30):
    """调用微博搜索 API (GET 请求, app/fetch_search_all)"""
    return tikhub_request(
        method="GET",
        host=host,
        path=path,
        token=token,
        params={"query": keyword, "page": page},
        timeout=timeout,
    )


def parse_weibo(item, search_keyword):
    """解析单条微博数据 (app/fetch_search_all 格式)"""
    if not item or not isinstance(item, dict):
        return None

    mid = item.get("mid") or item.get("id")
    if not mid:
        return None

    text = clean_html_text(item.get("text_raw") or item.get("text") or "")
    created_at = item.get("created_at")

    user = item.get("user") or {}
    uid = user.get("id")
    user_info = {
        "user_id": uid,
        "screen_name": user.get("screen_name"),
        "profile_url": f"https://weibo.com/u/{uid}" if uid else "",
    }

    reposts = item.get("reposts_count", 0)
    comments = item.get("comments_count", 0)
    attitudes = item.get("attitudes_count", 0)

    pics = item.get("pics") or []
    pic_urls = []
    for p in pics:
        if isinstance(p, dict):
            url = p.get("url") or (p.get("large") or {}).get("url", "")
            if url:
                pic_urls.append(url)

    source = clean_html_text(item.get("source", ""))
    url = f"https://weibo.com/{uid}/{mid}" if uid else ""

    return {
        "search_keyword": search_keyword,
        "weibo_id": str(mid),
        "title": text[:80],
        "content": text,
        "created_at": created_at,
        "user_info": user_info,
        "interaction_data": {
            "reposts_count": reposts,
            "comments_count": comments,
            "attitudes_count": attitudes,
        },
        "images": pic_urls,
        "source": source,
        "url": url,
    }


def filter_results(result, search_keyword):
    """过滤微博 API 响应数据 (app/fetch_search_all 格式)

    结构: data.items[] -> each group has .items[] -> each has .data (the weibo post)
    """
    posts = []
    if not isinstance(result, dict):
        return posts

    data = result.get("data", {})
    if not isinstance(data, dict):
        return posts

    groups = data.get("items", [])
    if not isinstance(groups, list):
        return posts

    for group in groups:
        if not isinstance(group, dict):
            continue
        inner_items = group.get("items")
        if isinstance(inner_items, list):
            for item in inner_items:
                if not isinstance(item, dict):
                    continue
                idata = item.get("data", {})
                if not isinstance(idata, dict):
                    continue
                if "mid" not in idata and "attitudes_count" not in idata:
                    continue
                processed = parse_weibo(idata, search_keyword)
                if processed:
                    posts.append(processed)
        elif isinstance(group.get("data"), dict):
            idata = group["data"]
            if "mid" in idata or "attitudes_count" in idata:
                processed = parse_weibo(idata, search_keyword)
                if processed:
                    posts.append(processed)

    return posts


def has_more_pages(result) -> bool:
    """Check explicit pagination flags returned by Weibo search API."""
    if not isinstance(result, dict):
        return False
    data = result.get("data")
    if not isinstance(data, dict):
        return False
    if "has_more" in data:
        return bool(data.get("has_more"))
    cardlist = data.get("cardlistInfo")
    if isinstance(cardlist, dict) and "page" in cardlist and cardlist.get("page") is None:
        return False
    return True


def load_env_file(path):
    load_env_candidates(extra_env_file=path, script_path=__file__)


def _env_int(name, default):
    value = os.getenv(name)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_str(name, default):
    value = os.getenv(name)
    return default if value is None else value


def _env_file_from_argv(argv):
    for i, arg in enumerate(argv):
        if arg == "--env-file" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return ""


def apply_env_defaults(args):
    if args.token is None:
        args.token = _env_str("TIKHUB_TOKEN", "")

    keyword = args.keyword_opt if args.keyword_opt is not None else args.keyword
    if keyword is None:
        keyword = _env_str("TIKHUB_KEYWORD", "")
    args.keyword = keyword

    if args.page is None:
        args.page = _env_int("TIKHUB_PAGE", 1)
    if args.host is None:
        args.host = _env_str("TIKHUB_HOST", DEFAULT_HOST)
    if args.path is None:
        args.path = _env_str("TIKHUB_PATH", DEFAULT_PATH)
    if args.timeout is None:
        args.timeout = _env_int("TIKHUB_TIMEOUT", 30)
    if args.limit is None:
        args.limit = _env_int("TIKHUB_LIMIT", 10)
    return args


def parse_args():
    examples = (
        "Examples:\n"
        '  python tikhub_weibo_search.py "AI Agent" --limit 10 --pretty\n'
        '  python tikhub_weibo_search.py "热点" --page 2\n'
    )
    parser = argparse.ArgumentParser(
        description="TikHub Weibo search API client (app/fetch_search_all)",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=examples,
    )
    parser.add_argument("--env-file", default=_env_file_from_argv(sys.argv), help="Env file path")
    parser.add_argument("keyword", nargs="?", help="Search keyword (positional)")
    parser.add_argument("--keyword", dest="keyword_opt", help="Search keyword (overrides positional)")
    parser.add_argument("--token", help="API token")
    parser.add_argument("--page", type=int, help="Starting page number (default: 1)")
    parser.add_argument("--host", help="API host")
    parser.add_argument("--path", help="API path")
    parser.add_argument("--timeout", type=int, help="Timeout seconds")
    parser.add_argument("--limit", type=int, help="Max items to output (default: 10)")
    parser.add_argument("--save-raw", action="store_true", help="Save raw and filtered JSON to responses/")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    return parser.parse_args()


def _emit_json(obj, pretty=False):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    print(json.dumps(obj, indent=2 if pretty else None, ensure_ascii=False))


def main():
    env_file = _env_file_from_argv(sys.argv)
    load_env_file(env_file)
    args = apply_env_defaults(parse_args())

    if not args.token:
        err = "Missing API token. Set --token or TIKHUB_TOKEN."
        print(err, file=sys.stderr)
        _emit_json({"success": False, "source": "weibo", "error": err, "items": []}, args.pretty)
        return 2
    if not args.keyword:
        err = "Missing keyword. Provide positional keyword or --keyword."
        print(err, file=sys.stderr)
        _emit_json({"success": False, "source": "weibo", "error": err, "items": []}, args.pretty)
        return 2

    target_limit = args.limit if args.limit is not None else 10
    if target_limit == 0:
        _emit_json(
            {
                "success": True,
                "source": "weibo",
                "query": args.keyword,
                "count": 0,
                "full_response_saved_at": None,
                "filtered_summary_saved_at": None,
                "items": [],
            },
            args.pretty,
        )
        return 0

    collected = []
    seen_ids = set()
    page = args.page
    raw_pages = []
    page_error = None
    max_pages = 1 if target_limit < 0 else MAX_AUTO_PAGES

    for _ in range(max_pages):
        try:
            result = fetch_search(
                token=args.token,
                keyword=args.keyword,
                page=page,
                host=args.host,
                path=args.path,
                timeout=args.timeout,
            )
        except Exception as exc:
            page_error = safe_truncate(str(exc), 240, extra_secret=args.token)
            break

        ok, err_msg = check_tikhub_response(result, platform="weibo", extra_secret=args.token)
        if not ok:
            page_error = err_msg
            break

        raw_pages.append(result)
        page_items = filter_results(result, args.keyword)
        added = 0
        for p in page_items:
            wid = p.get("weibo_id") or p.get("url")
            if wid and wid in seen_ids:
                continue
            if wid:
                seen_ids.add(wid)
            collected.append(p)
            added += 1
            if target_limit >= 0 and len(collected) >= target_limit:
                break

        if target_limit < 0 or len(collected) >= target_limit or not has_more_pages(result) or added == 0:
            break
        page += 1

    filtered_items = collected[:target_limit] if target_limit >= 0 else collected
    full_save_path = None
    filtered_save_path = None
    if args.save_raw and raw_pages:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        save_dir = os.path.join(base_dir, "responses")
        os.makedirs(save_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        full_save_path = os.path.join(save_dir, f"{timestamp}_{DEFAULT_SAVE_SUFFIX}.json")
        filtered_save_path = os.path.join(save_dir, f"{timestamp}_{DEFAULT_SAVE_SUFFIX}_filtered.json")
        payload_to_save = raw_pages[0] if len(raw_pages) == 1 else raw_pages
        with open(full_save_path, "w", encoding="utf-8") as handle:
            json.dump(payload_to_save, handle, ensure_ascii=False)
        with open(filtered_save_path, "w", encoding="utf-8") as handle:
            json.dump(filtered_items, handle, ensure_ascii=False, indent=2)

    if page_error:
        print(page_error, file=sys.stderr)
        _emit_json(
            {
                "success": False,
                "partial": bool(filtered_items),
                "source": "weibo",
                "query": args.keyword,
                "count": len(filtered_items),
                "full_response_saved_at": full_save_path,
                "filtered_summary_saved_at": filtered_save_path,
                "error": page_error,
                "items": filtered_items,
            },
            args.pretty,
        )
        return 1

    output = {
        "success": True,
        "source": "weibo",
        "query": args.keyword,
        "count": len(filtered_items),
        "full_response_saved_at": full_save_path,
        "filtered_summary_saved_at": filtered_save_path,
        "items": filtered_items,
    }
    _emit_json(output, args.pretty)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
