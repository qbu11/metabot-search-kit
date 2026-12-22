# 凭据清单

所有 key 已写入 `kit/.env`（或 `skills/union-search-skill/.env`）。优先级：**系统环境变量 > .env 文件**。

## 已配置

| 变量 | 用途 | 覆盖源 | 获取/管理 |
|------|------|--------|-----------|
| `TAVILY_API_KEY` | Tavily 搜索 | tavily_search.py、union_search | https://tavily.com |
| `BOCHA_API_KEY` | 博查搜索 | bocha_search.py | https://bochaai.com |
| `GITHUB_TOKEN` | GitHub API | github_search.py | https://github.com/settings/tokens |
| `TIKHUB_TOKEN` | 小红书/抖音/B站/Twitter/微博 | tikhub_*.py | https://tikhub.io |
| `SOCIALDATA_API_KEY` | Twitter/X 独立通道（首选，异常回退 TikHub） | socialdata_twitter.py、sqsearch.py | https://socialdata.tools |
| `GOOGLE_API_KEY` + `GOOGLE_SEARCH_ENGINE_ID` | Google CSE | google_search.py | https://console.cloud.google.com |
| `VOLCENGINE_API_KEY` | 火山引擎融合搜索 | volcengine_search.py | 火山引擎控制台 |
| `YOUTUBE_API_KEY` | YouTube Data API | youtube_search.py | Google Cloud Console |
| `JINA_API_KEY` | Jina 搜索/抓正文 | jina_search.py | https://jina.ai |

## 未配置（可选）

| 变量 | 用途 | 说明 |
|------|------|------|
| `SERPAPI_API_KEY_1..N` | Bing 备用 | 支持多 key 轮询 |
| `METASO_API_KEY` | 秘塔搜索 | 中文 AI 搜索备选 |
| `WEIBO_COOKIE` | 微博 Cookie 方式 | 有效期约 3 个月 |
| `ZHIHU_COOKIE` | 知乎 Cookie 方式 | 同上 |
| `SEARCH_PROXY` | 代理 | 留空自动探测 |
| `SEARXNG_URL` | 本地 SearXNG | 默认 127.0.0.1:8888 |

## 轮换

1. 到对应平台控制台生成新 key
2. 改 `.env` 对应行（保留注释）
3. `python verify.py --quick` 确认
4. 旧 key 在平台侧删除

## 安全

- `.env` 含真实凭据：不提交 Git、不发群、不上传公开仓库
- 需要分享本 kit 给别人时，用 `.env.example` 替换 `.env`，或按源逐个发放子集 key
- 浏览器里看过的 key 视为可能泄漏，重要 key 建议 3-6 个月轮换一次
- 每个 key 的最小权限：GitHub token 只需要 `public_repo` + `read:org`（如果搜组织）

## 当前已知的账户状态

- **博查**：配额耗尽（403 `package quota`），key 本身有效。需充值或换账户。
- **Google CSE**：`API_KEY_SERVICE_BLOCKED` —— 该 key 所属项目的 Custom Search API 被禁用，需要到 Google Cloud Console 启用 `customsearch.googleapis.com`，或换 key。
- **TikHub**：正常，按次计费，注意批量任务消耗。
- **TwitterAPI.io**：已于 2026-12-19 永久停服（HTTP 410 `service_discontinued`），已移除 `TWITTERAPI_KEY`，改用 `SOCIALDATA_API_KEY`（https://socialdata.tools）作为 X 独立首选通道、异常自动回退 `TIKHUB_TOKEN`。
