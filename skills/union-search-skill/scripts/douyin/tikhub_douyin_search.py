#!/usr/bin/env python3
"""TikHub Douyin search API client (fetch_general_search_v2).

Features:
- CWD-independent .env & proxy loading
- Direct clickable https://www.douyin.com/video/<aweme_id> URL field
- Auto-pagination with aweme_id deduplication when page 1 < --limit
- Honest non-zero exit on HTTP/API failure; no dirty disk writes unless --save-raw
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tikhub_common import (  # noqa: E402
    check_tikhub_response,
    load_env_candidates,
    safe_truncate,
    tikhub_request,
)

DEFAULT_HOST = "api.tikhub.io"
DEFAULT_PATH = "/api/v1/douyin/search/fetch_general_search_v2"
DEFAULT_SAVE_SUFFIX = "douyin_search_v2"
MAX_AUTO_PAGES = 3


def fetch_general_search_v3(token, payload, host=DEFAULT_HOST, path=DEFAULT_PATH, timeout=30):
    return tikhub_request(
        method="POST",
        host=host,
        path=path,
        token=token,
        json_body=payload,
        timeout=timeout,
    )


def build_payload(args):
    return {
        "keyword": args.keyword,
        "cursor": str(args.cursor),
        "sort_type": str(args.sort_type),
        "publish_time": str(args.publish_time),
        "filter_duration": str(args.filter_duration),
        "content_type": str(args.content_type),
        "search_id": args.search_id or "",
        "backtrace": args.backtrace or "",
    }


def format_timestamp(ts):
    """Convert unix timestamp to human-readable string."""
    if not ts:
        return "N/A"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OSError):
        return str(ts)


def extract_tags(aweme):
    """Extract hashtags from aweme object."""
    tags = []
    text_extra = aweme.get("text_extra") or []
    for entry in text_extra:
        if isinstance(entry, dict):
            tag = (
                entry.get("hashtag_name")
                or entry.get("hash_tag_name")
                or entry.get("tag_name")
            )
            if tag:
                tags.append(f"#{tag}")

    if not tags:
        desc = aweme.get("desc") or ""
        tags = [f"#{match}" for match in re.findall(r"#([^\s#]+)", desc)]

    seen = set()
    return [x for x in tags if not (x in seen or seen.add(x))]


def parse_aweme(aweme, search_keyword):
    """Extract required fields from a single aweme (video) object."""
    if not aweme or not isinstance(aweme, dict):
        return None

    stats = aweme.get("statistics") or {}
    author = aweme.get("author") or {}
    aweme_id = aweme.get("aweme_id")
    video_url = f"https://www.douyin.com/video/{aweme_id}" if aweme_id else ""

    return {
        "search_keyword": search_keyword,
        "url": video_url,
        "video_info": {
            "aweme_id": aweme_id,
            "url": video_url,
            "title": (aweme.get("desc") or "").strip(),
            "tags": extract_tags(aweme),
            "publish_time": format_timestamp(aweme.get("create_time")),
        },
        "interaction_data": {
            "like_count": stats.get("digg_count", 0),
            "comment_count": stats.get("comment_count", 0),
            "share_count": stats.get("share_count", 0),
            "forward_count": stats.get("forward_count", 0),
            "play_count": stats.get("play_count", 0),
            "collect_count": stats.get("collect_count", 0),
        },
        "author_info": {
            "author_id": author.get("uid"),
            "author_sec_id": author.get("sec_uid"),
            "nickname": author.get("nickname"),
        },
        "media_info": {
            "play_urls": ((aweme.get("video") or {}).get("play_addr") or {}).get("url_list", []),
            "cover_urls": ((aweme.get("video") or {}).get("cover") or {}).get("url_list", []),
            "dynamic_cover_urls": ((aweme.get("video") or {}).get("dynamic_cover") or {}).get("url_list", []),
        },
    }


def extract_pagination(result):
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        return None, "", "", False
    cursor = data.get("cursor")
    search_id = data.get("search_id") or (data.get("log_pb") or {}).get("impr_id") or ""
    backtrace = data.get("backtrace") or ""
    has_more = bool(data.get("has_more"))
    return cursor, search_id, backtrace, has_more


def filter_results(result):
    """Filter full API response into structured summary."""
    search_keyword = (result.get("params") or {}).get("keyword", "N/A")
    data = result.get("data", {})
    if not isinstance(data, dict):
        data = {}

    items = data.get("business_data", [])
    if not isinstance(items, list):
        items = data.get("data", [])
    if not isinstance(items, list):
        items = []

    filtered = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_data = item.get("data", {})
        if isinstance(item_data, dict) and "aweme_info" in item_data:
            processed = parse_aweme(item_data["aweme_info"], search_keyword)
            if processed:
                filtered.append(processed)
        elif "aweme_info" in item:
            processed = parse_aweme(item["aweme_info"], search_keyword)
            if processed:
                filtered.append(processed)
        if "aweme_list" in item:
            aweme_list = item["aweme_list"]
            if isinstance(aweme_list, list):
                for aweme in aweme_list:
                    processed = parse_aweme(aweme, search_keyword)
                    if processed:
                        filtered.append(processed)
    return filtered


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

    if args.cursor is None:
        args.cursor = _env_int("TIKHUB_CURSOR", 0)
    if args.sort_type is None:
        args.sort_type = _env_str("TIKHUB_SORT_TYPE", "0")
    if args.publish_time is None:
        args.publish_time = _env_str("TIKHUB_PUBLISH_TIME", "0")
    if args.filter_duration is None:
        args.filter_duration = _env_str("TIKHUB_FILTER_DURATION", "0")
    if args.content_type is None:
        args.content_type = _env_str("TIKHUB_CONTENT_TYPE", "0")
    if args.search_id is None:
        args.search_id = _env_str("TIKHUB_SEARCH_ID", "")
    if args.backtrace is None:
        args.backtrace = _env_str("TIKHUB_BACKTRACE", "")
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
        '  python tikhub_douyin_search.py "AI Agent" --limit 10 --pretty\n'
        '  python tikhub_douyin_search.py --keyword 猫咪 --sort-type 2 --publish-time 7\n'
    )
    parser = argparse.ArgumentParser(
        description="TikHub Douyin search API client with production filtering",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=examples,
    )
    parser.add_argument("--env-file", default=_env_file_from_argv(sys.argv), help="Env file path")
    parser.add_argument("keyword", nargs="?", help="Search keyword (positional)")
    parser.add_argument("--keyword", dest="keyword_opt", help="Search keyword (overrides positional)")
    parser.add_argument("--token", help="API token")
    parser.add_argument("--cursor", type=int, help="Pagination cursor")
    parser.add_argument("--sort-type", help="Sort type: 0,1,2")
    parser.add_argument("--publish-time", help="Publish time: 0,1,7,180")
    parser.add_argument("--filter-duration", help="Duration filter")
    parser.add_argument("--content-type", help="Content type")
    parser.add_argument("--search-id", help="Search ID for pagination")
    parser.add_argument("--backtrace", help="Backtrace for pagination")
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
        _emit_json({"success": False, "source": "douyin", "error": err, "items": []}, args.pretty)
        return 2
    if not args.keyword:
        err = "Missing keyword. Provide positional keyword or --keyword."
        print(err, file=sys.stderr)
        _emit_json({"success": False, "source": "douyin", "error": err, "items": []}, args.pretty)
        return 2

    target_limit = args.limit if args.limit is not None else 10
    if target_limit == 0:
        _emit_json(
            {
                "success": True,
                "source": "douyin",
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
    raw_pages = []
    page_error = None
    max_pages = 1 if target_limit < 0 else MAX_AUTO_PAGES

    for _ in range(max_pages):
        payload = build_payload(args)
        try:
            result = fetch_general_search_v3(
                token=args.token,
                payload=payload,
                host=args.host,
                path=args.path,
                timeout=args.timeout,
            )
        except Exception as exc:
            page_error = safe_truncate(str(exc), 240, extra_secret=args.token)
            break

        ok, err_msg = check_tikhub_response(result, platform="douyin", extra_secret=args.token)
        if not ok:
            page_error = err_msg
            break

        raw_pages.append(result)
        page_items = filter_results(result)
        added = 0
        for item in page_items:
            aid = (item.get("video_info") or {}).get("aweme_id")
            if aid and aid in seen_ids:
                continue
            if aid:
                seen_ids.add(aid)
            collected.append(item)
            added += 1
            if target_limit >= 0 and len(collected) >= target_limit:
                break

        next_cursor, next_sid, next_bt, has_more = extract_pagination(result)
        if target_limit < 0 or len(collected) >= target_limit or not has_more or added == 0:
            break
        if next_cursor is not None and str(next_cursor) != str(args.cursor):
            args.cursor = next_cursor
        else:
            break
        if next_sid:
            args.search_id = next_sid
        if next_bt:
            args.backtrace = next_bt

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
                "source": "douyin",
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
        "source": "douyin",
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
