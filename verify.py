#!/usr/bin/env python3
"""MetaBot Search Kit — 一键自检。

逐个搜索源发起真实请求，输出 PASS / FAIL / SKIP 报告。

用法:
    python verify.py            # 核心源 + 平台源（推荐，约 1-2 分钟）
    python verify.py --quick    # 只测核心源（约 20 秒）
    python verify.py --all      # 全量（含微信/搜狗，较慢）
    python verify.py --json out.json   # 同时输出 JSON 报告

依赖: pip install -r requirements.txt
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

KIT = Path(__file__).resolve().parent
PY = sys.executable

# Windows 控制台默认 GBK，强制 UTF-8 避免中文乱码
try:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001 - 老 Python / 重定向场景降级即可
    pass

# 这些错误说明 key 有效但账户侧需要处理（充值/配额），不算配置错误
QUOTA_MARKERS = ("not have enough money", "package quota", "insufficient", "余额", "quota")

# 每个测试: (名称, 分组, 命令参数, 超时秒数, 判定关键字)
TESTS = [
    ("tavily", "core", ["scripts/tavily_search.py", "OpenAI GPT latest news", "2"], 45, '"success": true'),
    ("duckduckgo", "core", ["scripts/ddg_direct.py", "python asyncio tutorial", "2"], 45, '"success": true'),
    ("searxng", "core", ["scripts/searxng_search.py", "python asyncio", "2"], 30, '"success": true'),
    ("github", "core", ["skills/union-search-skill/scripts/github/github_search.py",
                        "repo", "llama", "--stars", ">1000", "--limit", "4"], 60, None),
    ("reddit", "platform", ["skills/union-search-skill/scripts/reddit/cli.py",
                            "search", "vibe coding", "--limit", "3"], 60, None),
    ("xiaohongshu", "platform", ["skills/union-search-skill/scripts/xiaohongshu/tikhub_xhs_search.py",
                                 "--keyword", "AI Agent", "--limit", "3"], 60, None),
    ("bilibili", "platform", ["skills/union-search-skill/scripts/bilibili/tikhub_search.py",
                              "编程教程", "--limit", "3", "--json"], 60, None),
    ("douyin", "platform", ["skills/union-search-skill/scripts/douyin/tikhub_douyin_search.py",
                            "科技", "--limit", "3"], 60, None),
    ("weibo", "platform", ["skills/union-search-skill/scripts/weibo/tikhub_weibo_search.py",
                           "AI Agent", "--limit", "3"], 60, None),
    ("zhihu", "platform", ["skills/union-search-skill/scripts/zhihu/zhihu_core.py",
                           "AI Agent", "--limit", "3", "--json"], 60, None),
    ("wechat-search", "platform", ["skills/wechat-search/scripts/keyword_search.py",
                                   "AI Agent", "--engine", "tikhub", "--limit", "3", "--no-content", "--no-save"], 60, None),
    ("twitter", "platform", ["scripts/sqsearch.py", "social", "twitter", "AI agents", "-n", "3"], 60, None),
    ("youtube", "platform", ["skills/union-search-skill/scripts/youtube/youtube_search.py",
                             "python tutorial", "--limit", "3", "--json"], 60, None),
    ("google", "optional", ["skills/union-search-skill/scripts/google_search/google_search.py",
                            "claude code", "-n", "3", "--json"], 45, None),
    ("jina", "optional", ["skills/union-search-skill/scripts/jina/jina_search.py",
                          "vector database benchmark", "-m", "3", "--json"], 45, None),
]

DOMESTIC_NAMES = {"xiaohongshu", "bilibili", "douyin", "weibo", "zhihu", "wechat-search"}

# 失败时的典型提示
HINTS = {
    "tavily": "检查 TAVILY_API_KEY 是否有效 / 网络能否访问 api.tavily.com",
    "duckduckgo": "pip install ddgs；大陆网络需代理（SEARCH_PROXY 或本机 7897 端口）",
    "searxng": "确认本地 com.searxng.local 监听 127.0.0.1:8888 且启用 json 格式",
    "github": "检查 GITHUB_TOKEN 或 gh auth status；GitHub 在部分网络需代理",
    "reddit": "Reddit 在中国大陆必须代理；sqsearch reddit 会自动降级 site:reddit.com",
    "xiaohongshu": "检查 TIKHUB_TOKEN 与 app_v2/search_notes 参数（tikhub.io 控制台）",
    "bilibili": "检查 TIKHUB_TOKEN",
    "douyin": "检查 TIKHUB_TOKEN",
    "weibo": "检查 TIKHUB_TOKEN",
    "zhihu": "检查 TIKHUB_TOKEN",
    "twitter": "检查 SOCIALDATA_API_KEY / TIKHUB_TOKEN",
    "youtube": "检查 YOUTUBE_API_KEY 配额；YouTube 需代理",
    "google": "检查 GOOGLE_API_KEY + GOOGLE_SEARCH_ENGINE_ID，日配额 100 次",
    "jina": "检查 JINA_API_KEY（余额耗尽可剥离 Key 走 20 RPM 匿名池或本地 html+trafilatura）",
    "wechat-search": "默认走 TikHub wechat_search/v2（检查 TIKHUB_TOKEN）；--engine sogou 才需 Chrome",
}


def _env_summary() -> dict:
    keys = ["TAVILY_API_KEY", "GITHUB_TOKEN", "TIKHUB_TOKEN",
            "SOCIALDATA_API_KEY", "GOOGLE_API_KEY",
            "YOUTUBE_API_KEY", "JINA_API_KEY"]
    env_file = KIT / ".env"
    loaded = set()
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                if v.strip():
                    loaded.add(k.strip())
    out = {}
    for k in keys:
        raw = os.getenv(k, "").strip()
        if raw:
            out[k] = "env"
        elif k in loaded:
            out[k] = "file"
        else:
            out[k] = "missing"
    return out


def _check_json_payload_non_empty(stdout_text: str) -> tuple[bool, str]:
    """若 stdout 是合法 JSON，检查是否包含显式失败标志或空结果列表（防止 404/空 items 误判 PASS）。"""
    raw = (stdout_text or "").strip()
    if not raw or raw[0] not in "{[":
        return True, ""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return True, ""

    if isinstance(data, list):
        return (len(data) > 0, "" if data else "JSON 列表结果为空 ([])")
    if not isinstance(data, dict):
        return True, ""

    if data.get("success") is False:
        return False, f"JSON 返回 success=false: {data.get('error', '')}"
    if data.get("error"):
        return False, f"JSON 返回 error: {data.get('error')}"
    if isinstance(data.get("items"), list) and len(data["items"]) == 0:
        return False, "JSON 返回 items 为空列表"
    if isinstance(data.get("results"), list) and len(data["results"]) == 0:
        return False, "JSON 返回 results 为空列表"
    inner = data.get("data")
    if isinstance(inner, dict):
        if isinstance(inner.get("articles"), list) and len(inner["articles"]) == 0:
            return False, "JSON 返回 data.articles 为空列表"
        if inner.get("total") == 0:
            return False, "JSON 返回 data.total == 0"
    return True, ""


def run_one(name: str, group: str, args: list[str], timeout: int, must_contain):
    cmd = [PY, *args]
    cwd = KIT
    started = time.time()
    try:
        child_env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              cwd=str(cwd), encoding="utf-8", errors="replace",
                              env=child_env)
        elapsed = round(time.time() - started, 1)
        out = (proc.stdout or "") + (proc.stderr or "")
        ok = proc.returncode == 0
        if ok and must_contain and must_contain not in (proc.stdout or "").lower():
            ok = False
            out += f"\n[verify] 输出中未找到期望关键字: {must_contain}"
        if ok and len((proc.stdout or "").strip()) < 20:
            ok = False
            out += "\n[verify] 输出为空或过短"
        if ok:
            json_ok, json_reason = _check_json_payload_non_empty(proc.stdout or "")
            if not json_ok:
                ok = False
                out += f"\n[verify] {json_reason}"
        # 2026-12-08：多数脚本 API 报错时仍 exit 0 且输出 JSON 错误体，
        # 只看退出码会把 invalid_api_key 这类故障误判成 PASS（火山引擎就踩过）。
        if ok:
            low = (proc.stdout or "").lower()
            error_markers = ('"error"', 'invalid_api_key', '"code": "403"',
                             '"success": false', 'unauthorized', 'forbidden',
                             'captcha_blocked": true', 'captcha_blocked", true')
            if any(m in low for m in error_markers):
                ok = False
                out += "\n[verify] 输出含 API 错误标记，按 FAIL 处理（不再只看退出码）"
        status = "PASS" if ok else "FAIL"
        if not ok and any(m in out.lower() for m in QUOTA_MARKERS):
            status = "QUOTA"
        return {
            "name": name, "group": group, "status": status,
            "elapsed_s": elapsed, "exit_code": proc.returncode,
            "hint": "" if status == "PASS" else HINTS.get(name, ""),
            "output_tail": out.strip()[-400:],
        }
    except subprocess.TimeoutExpired:
        return {"name": name, "group": group, "status": "FAIL",
                "elapsed_s": timeout, "exit_code": None,
                "hint": f"超时 {timeout}s —— {HINTS.get(name, '')}",
                "output_tail": ""}
    except Exception as e:  # noqa: BLE001
        return {"name": name, "group": group, "status": "FAIL",
                "elapsed_s": round(time.time() - started, 1), "exit_code": None,
                "hint": str(e), "output_tail": ""}


def main() -> None:
    ap = argparse.ArgumentParser(description="MetaBot Search Kit 自检")
    ap.add_argument("--quick", action="store_true", help="只测核心源")
    ap.add_argument("--domestic", action="store_true", help="只测 6 个国内平台源（小红书/B站/抖音/微博/知乎/微信）")
    ap.add_argument("--all", action="store_true", help="全量测试（含可选源）")
    ap.add_argument("--json", dest="json_path", help="JSON 报告输出路径")
    args = ap.parse_args()

    if args.domestic:
        selected = [t for t in TESTS if t[0] in DOMESTIC_NAMES]
    else:
        groups = {"core"}
        if not args.quick:
            groups.add("platform")
        if args.all:
            groups.update({"optional", "slow"})
        selected = [t for t in TESTS if t[1] in groups]

    print("=" * 62)
    print("MetaBot Search Kit 自检")
    print("=" * 62)
    env_status = _env_summary()
    print("凭据状态: " + "  ".join(f"{k.replace('_API_KEY','').replace('_TOKEN','')}={v}"
                                   for k, v in env_status.items()))
    print(f"Python: {sys.version.split()[0]}   Kit: {KIT}")
    print("-" * 62)

    results = []
    for name, group, cmd_args, timeout, must in selected:
        print(f"[{group:8s}] {name:14s} ... ", end="", flush=True)
        r = run_one(name, group, cmd_args, timeout, must)
        results.append(r)
        print(f"{r['status']:5s} ({r['elapsed_s']}s)")
        if r["status"] != "PASS":
            if r["hint"]:
                print(f"           hint: {r['hint']}")
            if r["output_tail"]:
                tail = r["output_tail"].splitlines()[-3:]
                for line in tail:
                    print(f"           | {line[:150]}")

    passed = sum(1 for r in results if r["status"] == "PASS")
    quota = [r["name"] for r in results if r["status"] == "QUOTA"]
    failed = [r["name"] for r in results if r["status"] == "FAIL"]
    total = len(results)
    print("-" * 62)
    print(f"结果: {passed}/{total} 通过")
    if quota:
        print(f"配额问题（key 有效，需充值/换额度）: {', '.join(quota)}")
    if failed:
        print(f"失败: {', '.join(failed)} —— 按 hint 逐项修，不影响其他源使用")

    if args.json_path:
        Path(args.json_path).write_text(json.dumps({
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "python": sys.version.split()[0],
            "credentials": env_status,
            "passed": passed, "total": total,
            "results": results,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON 报告: {args.json_path}")

    sys.exit(1 if (failed or (total > 0 and passed == 0)) else 0)


if __name__ == "__main__":
    main()
