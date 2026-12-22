#!/usr/bin/env python3
"""Tavily Search — 通用/英文搜索第一优先级。

用法:
    python tavily_search.py "query" [max_results] [search_depth]
    search_depth: basic (默认) | advanced

Key 来源: TAVILY_API_KEY（环境变量优先，其次 kit 根目录 .env）
"""
import json
import sys
import time
import urllib.error
import urllib.request

from _common import apply_proxy_to_environ, get_key

apply_proxy_to_environ()

API_URL = "https://api.tavily.com/search"


def search(query: str, max_results: int = 5, search_depth: str = "basic",
           include_answer: bool = True) -> dict:
    api_key = get_key("TAVILY_API_KEY")
    payload = {
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "search_depth": search_depth,
        "include_answer": include_answer,
    }
    data = json.dumps(payload).encode("utf-8")

    last_err = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                API_URL, data=data,
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, OSError) as e:
            last_err = e
            if attempt < 2:
                time.sleep(2)
    raise last_err


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    query = sys.argv[1]
    max_results = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    search_depth = sys.argv[3] if len(sys.argv) > 3 else "basic"

    try:
        result = search(query, max_results, search_depth)
        print(json.dumps({
            "success": True,
            "source": "tavily",
            "query": query,
            "count": len(result.get("results", [])),
            "answer": result.get("answer"),
            "results": [
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "content": r.get("content", ""),
                    "score": r.get("score", 0),
                }
                for r in result.get("results", [])
            ],
        }, ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001 - CLI 边界统一转 JSON
        print(json.dumps({"success": False, "source": "tavily", "error": str(e)},
                         ensure_ascii=False, indent=2))
        sys.exit(1)


if __name__ == "__main__":
    main()
