#!/usr/bin/env python3
"""
Bilibili 搜索工具 - 使用 TikHub API

已修复：
- 不依赖 CWD 的 .env 凭据与代理加载
- 显式超时（30s）与统一 HTTP/API 状态校验
- 清洗 HTML 实体与高亮标签，统一输出 https:// 原文链接并严格按 limit 截断
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tikhub_common import (  # noqa: E402
    check_tikhub_response,
    clean_html_text,
    load_env_candidates,
    redact_secrets,
    tikhub_request,
)


def load_env():
    """加载 .env 文件中的环境变量（不依赖 CWD）"""
    load_env_candidates(script_path=__file__)


def get_tikhub_token():
    """获取 TikHub Token"""
    load_env()
    token = os.environ.get("TIKHUB_TOKEN", "").strip()
    if not token:
        print("错误: 未找到 TIKHUB_TOKEN 环境变量", file=sys.stderr)
        print("请在 .env 文件中设置 TIKHUB_TOKEN", file=sys.stderr)
        sys.exit(2)
    return token


def get_base_url():
    """根据网络状况选择 API 域名"""
    try:
        socket.gethostbyname("api.tikhub.io")
        return "api.tikhub.io"
    except socket.gaierror:
        return "api.tikhub.dev"


def _normalize_bili_url(arcurl: str, bvid: str) -> str:
    if bvid:
        return f"https://www.bilibili.com/video/{bvid}"
    url = str(arcurl or "").strip()
    if url.startswith("http://"):
        return "https://" + url[len("http://"):]
    return url


def search_bilibili(keyword: str, limit: int = 10, order: str = "totalrank", timeout: int = 30) -> list:
    """搜索 Bilibili 视频"""
    if limit == 0:
        return []
    token = get_tikhub_token()
    base_url = get_base_url()

    response = tikhub_request(
        method="GET",
        host=base_url,
        path="/api/v1/bilibili/web/fetch_general_search",
        token=token,
        params={
            "keyword": keyword,
            "order": order,
            "page": 1,
            "page_size": max(limit, 1),
        },
        timeout=timeout,
    )
    ok, err_msg = check_tikhub_response(response, platform="bilibili", extra_secret=token)
    if not ok:
        raise RuntimeError(err_msg)

    videos = ((response.get("data") or {}).get("data") or {}).get("result") or []

    results = []
    for v in videos:
        if not isinstance(v, dict):
            continue
        bvid = v.get("bvid") or ""
        arcurl = str(v.get("arcurl") or "").strip()
        if arcurl.startswith("http://"):
            arcurl = "https://" + arcurl[len("http://"):]
        results.append({
            "bvid": bvid,
            "title": clean_html_text(v.get("title", "")),
            "url": _normalize_bili_url(arcurl, bvid),
            "author": v.get("author"),
            "mid": v.get("mid"),
            "aid": v.get("aid"),
            "arcurl": arcurl,
            "description": clean_html_text(v.get("description", "")),
            "pic": v.get("pic"),
            "play": v.get("play"),
            "duration": v.get("duration"),
            "favorites": v.get("favorites"),
            "like": v.get("like"),
            "pubdate": v.get("pubdate"),
            "tag": v.get("tag"),
        })

    return results[:limit] if limit > 0 else results


def format_json(results: list, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(results, ensure_ascii=False, indent=2)
    return json.dumps(results, ensure_ascii=False)


def format_markdown(results: list, keyword: str) -> str:
    lines = [f"# Bilibili 搜索结果: {keyword}\n"]
    lines.append(f"共找到 {len(results)} 个视频\n\n")
    for i, v in enumerate(results, 1):
        lines.append(f"## [{i}] {v.get('title', 'N/A')}\n")
        lines.append(f"- **BV号**: {v.get('bvid')}\n")
        lines.append(f"- **作者**: {v.get('author')}\n")
        lines.append(f"- **播放**: {v.get('play', 0):,}\n")
        lines.append(f"- **时长**: {v.get('duration', 'N/A')}\n")
        lines.append(f"- **链接**: {v.get('url') or v.get('arcurl')}\n")
        lines.append(f"- **标签**: {v.get('tag', 'N/A')}\n\n")
    return "".join(lines)


def format_text(results: list) -> str:
    lines = [f"Bilibili 搜索结果 (共 {len(results)} 个)\n"]
    lines.append("=" * 60 + "\n\n")
    for i, v in enumerate(results, 1):
        title = (v.get("title") or "N/A")[:60]
        lines.append(f"[{i}] {title}")
        lines.append(f"    作者: {v.get('author')} | 播放: {v.get('play', 0):,} | 时长: {v.get('duration', 'N/A')}")
        lines.append(f"    链接: {v.get('url') or v.get('arcurl')}")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="Bilibili 搜索工具 (TikHub API)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("keyword", help="搜索关键词")
    parser.add_argument("--limit", "-l", type=int, default=10, help="返回结果数量 (默认: 10)")
    parser.add_argument(
        "--order", "-o", default="totalrank",
        choices=["totalrank", "click", "pubdate", "danmaku"],
        help="排序方式 (默认: totalrank)",
    )
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--pretty", action="store_true", help="美化 JSON 输出")
    parser.add_argument("--output", "-f", help="保存结果到文件")

    args = parser.parse_args()
    load_env()

    try:
        results = search_bilibili(args.keyword, limit=args.limit, order=args.order)
        output = format_json(results, pretty=args.pretty) if args.json else format_text(results)

        if args.output:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(output)
            print(f"结果已保存到: {args.output}")
        else:
            if hasattr(sys.stdout, "reconfigure"):
                try:
                    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass
            print(output)
    except Exception as e:
        print(f"错误: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
