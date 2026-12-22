#!/usr/bin/env python3
"""免费多引擎搜索（ddgs）— 无需 API key，兜底源。

默认按 duckduckgo → bing → yahoo 顺序尝试，第一个有结果即返回。
中国网络下 duckduckgo 常被反爬，bing/yahoo 通常可用（需代理）。

用法:
    python ddg_direct.py "query" [max_results] [region] [backend]
    backend: auto (默认，自动 fallback) | duckduckgo | bing | brave | yahoo | google | mojeek | startpage

依赖: pip install ddgs
"""
import json
import sys

from _common import apply_proxy_to_environ, get_proxy

apply_proxy_to_environ()

FALLBACK_ORDER = ("duckduckgo", "bing", "yahoo", "brave", "mojeek", "startpage", "google")


def _search_one(query: str, max_results: int, region: str, backend: str) -> list:
    from ddgs import DDGS

    proxy = get_proxy() or None
    kwargs = {"timeout": 20}
    if proxy:
        kwargs["proxy"] = proxy
    with DDGS(**kwargs) as ddgs:
        return list(ddgs.text(query, max_results=max_results,
                              region=region, backend=backend))


def search(query: str, max_results: int = 5, region: str = "wt-wt",
           backend: str = "auto") -> tuple[list, str]:
    if backend != "auto":
        return _search_one(query, max_results, region, backend), backend

    errors = []
    for name in FALLBACK_ORDER:
        try:
            results = _search_one(query, max_results, region, name)
            if results:
                return results, name
            errors.append(f"{name}: 0 results")
        except Exception as e:  # noqa: BLE001 - 逐个 backend 容错
            errors.append(f"{name}: {type(e).__name__}")
    raise RuntimeError("所有 backend 均无结果 -> " + "; ".join(errors))


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    query = sys.argv[1]
    max_results = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    region = sys.argv[3] if len(sys.argv) > 3 else "wt-wt"
    backend = sys.argv[4] if len(sys.argv) > 4 else "auto"

    try:
        results, used = search(query, max_results, region, backend)
        print(json.dumps({"success": True, "source": f"ddgs:{used}", "query": query,
                          "count": len(results), "results": results},
                         ensure_ascii=False, indent=2))
    except ModuleNotFoundError:
        print(json.dumps({"success": False, "source": "ddgs",
                          "error": "缺少依赖 ddgs，执行: pip install ddgs"},
                         ensure_ascii=False, indent=2))
        sys.exit(1)
    except Exception as e:  # noqa: BLE001 - CLI 边界统一转 JSON
        print(json.dumps({"success": False, "source": "ddgs", "error": str(e)},
                         ensure_ascii=False, indent=2))
        sys.exit(1)


if __name__ == "__main__":
    main()
