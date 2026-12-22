#!/usr/bin/env python3
"""SearXNG 本地聚合搜索 — 零配额、可离线自托管（可选组件）。

用法:
    python searxng_search.py "query" [count] [language]
    language: zh-CN (默认) | en

前置条件: 本机或用 Docker 跑一个 SearXNG，监听 8888 端口并开启 json 格式。
    docker run -d -p 8888:8080 --name searxng \\
      -v ./searxng:/etc/searxng searxng/searxng
    # settings.yml 里 search.formats 需包含 json

地址来源: SEARXNG_URL（默认 http://127.0.0.1:8888）
"""
import json
import os
import sys
import urllib.parse
import urllib.request

from _common import apply_proxy_to_environ

apply_proxy_to_environ()

SEARXNG_URL = os.getenv("SEARXNG_URL", "http://127.0.0.1:8888/search")


def search(query: str, count: int = 10, language: str = "zh-CN") -> list:
    params = urllib.parse.urlencode({
        "q": query, "format": "json", "language": language,
    })
    req = urllib.request.Request(
        f"{SEARXNG_URL}?{params}",
        headers={"User-Agent": "Mozilla/5.0 (metabot-search-kit)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8"))
    return data.get("results", [])[:count]


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    query = sys.argv[1]
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    language = sys.argv[3] if len(sys.argv) > 3 else "zh-CN"
    if language == "en":
        language = "en-US"

    try:
        results = search(query, count, language)
    except Exception as e:  # noqa: BLE001 - CLI 边界统一转 JSON
        print(json.dumps({
            "success": False, "source": "searxng",
            "error": str(e),
            "hint": f"确认 SearXNG 运行在 {SEARXNG_URL}（可选组件，未部署可忽略）",
        }, ensure_ascii=False, indent=2))
        sys.exit(2)

    print(json.dumps({
        "success": True, "source": "searxng", "query": query,
        "count": len(results),
        "results": [
            {
                "title": (r.get("title") or "").strip(),
                "url": r.get("url", ""),
                "content": (r.get("content") or "").strip(),
                "engine": r.get("engine", ""),
            }
            for r in results
        ],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
