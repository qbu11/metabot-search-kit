#!/usr/bin/env python3
"""网页正文抓取 — 给 agent 用的低 token 读取器。

用法:
    python read_url.py "<url>" [max_chars] [选项]

    max_chars           默认 6000，0 表示不限
    --engine auto|jina|html
                        auto（默认）先 Jina Reader，失败回退本地 HTML 正文抽取；
                        jina 只用 Jina；html 只走本地抓取＋Trafilatura 抽正文
    --selector CSS      只保留匹配节点（透传 Jina X-Target-Selector）
    --remove-selector CSS  去掉导航/页脚等节点（透传 Jina X-Remove-Selector）

长导航、动效重的页面（融资数据库、产品落地页）Jina 常常把几千字导航放在正文前，
这种页面用 --engine html 让 Trafilatura 直接抽主文，比盲目加大 max_chars 省 token。
正文写 stdout，状态写 stderr。
"""
from __future__ import annotations

import argparse
import re
import sys

import requests

from _common import apply_proxy_to_environ, get_key

apply_proxy_to_environ()

TIMEOUT = 45
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def jina_read(url: str, selector: str = "", remove_selector: str = "") -> str:
    key = get_key("JINA_API_KEY", required=False)
    headers = {"Accept": "text/markdown", "X-Retain-Images": "none"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if selector:
        headers["X-Target-Selector"] = selector
    if remove_selector:
        headers["X-Remove-Selector"] = remove_selector
    resp = requests.get(f"https://r.jina.ai/{url}", headers=headers, timeout=TIMEOUT)
    resp.raise_for_status()
    text = resp.text.strip()
    if len(text) < 200:
        raise RuntimeError(f"jina 返回内容过短({len(text)}字)")
    return text


def fetch_html(url: str) -> str:
    resp = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": UA})
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or resp.encoding
    return resp.text


def html_read(url: str) -> str:
    html = fetch_html(url)
    try:
        import trafilatura
        text = trafilatura.extract(html, output_format="markdown",
                                   favor_precision=True, include_tables=True,
                                   include_comments=False, url=url)
        if text and len(text.strip()) > 200:
            return text.strip()
    except ImportError:
        pass
    html = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if len(text) < 200:
        # 本地抽取过短通常是反爬/安全检测页，不能当正文返回
        raise RuntimeError(
            f"本地抽取正文仅 {len(text)} 字，疑似反爬或安全检测页；"
            "请改用 --engine jina，或用带浏览器的抓取器（Crawl4AI / Firecrawl）")
    return text


def main() -> None:
    ap = argparse.ArgumentParser(description="网页正文抓取")
    ap.add_argument("url")
    ap.add_argument("max_chars", nargs="?", type=int, default=6000)
    ap.add_argument("--engine", choices=["auto", "jina", "html"], default="auto")
    ap.add_argument("--selector", default="")
    ap.add_argument("--remove-selector", default="")
    args = ap.parse_args()

    plans = {
        "auto": [("jina", lambda: jina_read(args.url, args.selector, args.remove_selector)),
                 ("html+trafilatura", lambda: html_read(args.url))],
        "jina": [("jina", lambda: jina_read(args.url, args.selector, args.remove_selector))],
        "html": [("html+trafilatura", lambda: html_read(args.url))],
    }[args.engine]

    text, via, errors = "", "", []
    for name, fn in plans:
        try:
            text, via = fn(), name
            break
        except Exception as exc:  # 单源失败换下一个，最后统一报错
            errors.append(f"{name}: {exc}")
    if not text:
        print("读取失败: " + " | ".join(errors), file=sys.stderr)
        sys.exit(2)

    truncated = bool(args.max_chars) and len(text) > args.max_chars
    if truncated:
        text = text[:args.max_chars]
    print(text)
    print(f"[read_url] via={via} chars={len(text)} truncated={truncated} url={args.url}",
          file=sys.stderr)


if __name__ == "__main__":
    main()
