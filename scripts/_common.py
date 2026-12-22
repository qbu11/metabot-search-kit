#!/usr/bin/env python3
"""共享配置加载：.env 自动发现 + 代理配置 + 输出编码。

所有搜索脚本统一 import 此模块，保证在任何机器上"解压即用"：
- 先读系统环境变量（最高优先级）
- 缺失时回退到 kit 根目录的 .env
- 代理完全由 SEARCH_PROXY 控制，留空即直连
"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

# 确保 stdout/stderr 支持中文（Windows 控制台默认 GBK 会炸）
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() not in ("utf-8", "utf8"):
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

KIT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = KIT_ROOT / ".env"


def _load_env_file(path: Path) -> int:
    """把 .env 的键值读进 os.environ，不覆盖已存在的变量。返回加载条数。"""
    if not path.exists():
        return 0
    loaded = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


ENV_LOADED = _load_env_file(ENV_FILE)


def get_key(name: str, required: bool = True) -> str:
    """读取 API key。为空时报错并给出修复指引。"""
    value = os.getenv(name, "").strip()
    if not value and required:
        print(
            f"[配置缺失] 环境变量 {name} 为空。\n"
            f"  修复：编辑 {ENV_FILE} 填入 {name}=...，或 export {name}=...",
            file=sys.stderr,
        )
        sys.exit(2)
    return value


_PROXY_CANDIDATES = (
    "http://127.0.0.1:7897",    # Clash Verge / mihomo 默认
    "http://127.0.0.1:7890",    # Clash / ClashX 经典端口
    "http://127.0.0.1:10809",   # v2rayN 默认
)
_proxy_cache = None  # type: str | None


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def get_proxy() -> str:
    """搜索代理，按以下顺序决定：

    1. SEARCH_PROXY 显式设置 → 用它（设为 none/off/direct 表示强制直连）
    2. 未设置 → 探测本机常见代理端口（7897/7890/10809），开放即用
    3. 都不可用 → 直连
    """
    global _proxy_cache
    if _proxy_cache is not None:
        return _proxy_cache

    explicit = os.getenv("SEARCH_PROXY", "").strip()
    if explicit:
        _proxy_cache = "" if explicit.lower() in ("none", "off", "direct") else explicit
        return _proxy_cache

    for candidate in _PROXY_CANDIDATES:
        tail = candidate.rsplit(":", 1)[1]
        if _port_open("127.0.0.1", int(tail)):
            _proxy_cache = candidate
            return _proxy_cache

    _proxy_cache = ""
    return _proxy_cache


def apply_proxy_to_environ() -> None:
    """把 SEARCH_PROXY 写进 urllib/requests 认的全局变量（仅当已设置时）。"""
    proxy = get_proxy()
    if proxy:
        os.environ.setdefault("http_proxy", proxy)
        os.environ.setdefault("https_proxy", proxy)
