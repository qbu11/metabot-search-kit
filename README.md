# MetaBot Search Kit

面向多端 Coding Agent（Claude Code / Codex / Antigravity / Kimi）的统一、零写盘、Token 裁剪搜索工具包。

> **中国区环境说明**：Claude Code 原生 `WebSearch` 与 `WebFetch` 在中国区不可用，接入本工具包后统一以 `sqsearch web` 替代 `WebSearch`、`sqsearch read` 替代 `WebFetch`（配合本地代理与本机 SearXNG 零阻塞可用）。

## macOS 一键安装

需要 Python 3.10+（推荐 `brew install python@3.12`）：

```bash
git clone https://github.com/qbu11/metabot-search-kit.git ~/tools/metabot-search-kit
cd ~/tools/metabot-search-kit
./install.sh
```

可选：编辑 `.env` 填入自己的 API Key（如 `TAVILY_API_KEY`、`TIKHUB_API_KEY` 等）。不填也能通过 `ddgs` / 本机 SearXNG / 本地正文抽取等零密钥通道使用。

## 30 秒上手

```bash
SQ=~/tools/metabot-search-kit/bin/sqsearch

# 1. 健康体检（离线 / 实时并发）
$SQ doctor
$SQ doctor --live

# 2. 通用搜索与读正文
$SQ web "OpenAI latest model" -n 8
$SQ read "https://example.com" --max-chars 6000
$SQ read "https://docs.rs/axum/latest/axum/" --mode headings

# 3. 技术社区
$SQ github repo "fastembed" --stars ">500" -n 8
$SQ reddit "rust axum production" -n 8

# 4. 国内社媒与微信公众号
$SQ social xiaohongshu "DeepSeek" -n 10
$SQ social douyin "DeepSeek" -n 10
$SQ social bilibili "DeepSeek" -n 10
$SQ social weibo "DeepSeek" -n 10
$SQ social zhihu "DeepSeek" -n 10
$SQ wechat keyword "DeepSeek" -n 10
$SQ wechat fetch "https://mp.weixin.qq.com/s?..."

# 5. 海外社媒与多平台并发聚合
$SQ social twitter "AI agents" -n 5
$SQ social youtube "rust async" -n 5
$SQ union "AI Agent" --group cn -n 5
```

所有子命令输出统一紧凑 JSON：`{success, status, source, query, count, results[], error, timing}`，诊断摘要输出到 `stderr`。

## 目录结构

```text
metabot-search-kit/
├── bin/sqsearch              # 唯一推荐 CLI 入口（自动使用 .venv/bin/python -B）
├── scripts/
│   ├── sqsearch.py           # 统一路由内核（TTL 熔断 / gh 回退 / Reddit 降级 / 分段读）
│   ├── _common.py            # 基础 .env 与代理加载
│   ├── tavily_search.py      # Tavily 独立脚本（兼容保留）
│   ├── searxng_search.py     # 本机 SearXNG 独立脚本（127.0.0.1:8888）
│   ├── ddg_direct.py         # ddgs 免费多引擎兜底
│   └── read_url.py           # 独立抓正文脚本（兼容保留）
├── skills/
│   ├── union-search-skill/   # 分平台适配器（小红书 v2 / 抖音 / B站 / 微博 / 知乎 / GitHub / Reddit / Twitter / YouTube 等）
│   └── wechat-search/        # 微信公众号搜索（TikHub v2 默认 + 搜狗备选）与正文抽取
├── tests/                    # 离线回归单测（unittest discover -s tests）
├── verify.py                 # 真实请求自检（--quick / --domestic / --all）
└── docs/                     # 架构与状态文档
```

## 当前活跃与已下线源（2026-12-17 实测）

- **活跃主力**：Tavily、本机 SearXNG（`com.searxng.local`，`127.0.0.1:8888`）、ddgs、GitHub（自动回退本机 `gh auth token`）、Reddit（403 自动降级 `site:reddit.com`）、本地 Trafilatura + Jina 匿名池、小红书（TikHub `app_v2`）、微信公众号（TikHub `wechat_search/v2` + `content_fetcher`）、抖音、B 站、微博、知乎、Twitter、YouTube。
- **已下线（移入回收站）**：博查（配额耗尽）、火山引擎（Key 失效）、百度千帆（未配置）、小宇宙/秘塔（未配置）。

## 安全

`.env` 含真实凭据，严禁提交、打印或外传；`sqsearch` 在内存中脱敏后再截断所有错误信息。
