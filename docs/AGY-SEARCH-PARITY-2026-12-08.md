# AGY 与 Claude 搜索能力对齐记录（2026-12-08）

## 结论

AGY（Antigravity CLI / IDE）与 Claude Code 的搜索配置不相似：Claude 的有效搜索能力在脚本里，AGY 默认只有内置 `search_web`，且它的搜索规则软链全部失效。本次用脚本＋规则对齐，不接搜索类 MCP（用户要求，MCP 太费 token）。

## 配置对比

| 层 | Claude Code | AGY（改造前） |
|---|---|---|
| 内置网页搜索 | `WebSearch`/`WebFetch` 已禁用 | `search_web`＝Google grounding，一次 1 条 query |
| 正文抓取 | 无内置，靠脚本 | `read_url_content` 在 CLI 未暴露，实测无法读正文 |
| MCP | ddg-search、brightdata、searxng、web-search、pencil | 仅 pencil |
| 技能目录 | `~/.claude/skills`（含 union-search、wechat-search） | 软链同一目录 `~/.agents/skills`，脚本能力本就可用 |
| 搜索规则 | `~/.claude/rules/global.md` | `~/.gemini/config/rules/` 6 条软链全失效；实际靠 `~/.gemini/AGENTS.md → ~/.codex/AGENTS.md` |

Claude 侧 MCP 实测也并不健康：brightdata token 过期、ddg-search 被反爬、web-search 返回 0 结果、searxng 本地实例未运行。真正可用的是 metabot-search-kit 脚本（修正错误标记检测后，`verify.py --all` 10/14 PASS）。

## 同题实测：整数智能 2025–2026 融资与产品动态

| 指标 | AGY 基线（只许 `search_web`） | Claude 既有调研（43 号报告） | AGY 对齐后 |
|---|---|---|---|
| 查询方式 | 26 次 `search_web`，8 次 `no summary returned` | 脚本多源＋子代理 | 火山 2 次、Tavily 6 次、`read_url.py` 11 次，未用 `search_web` |
| 中文召回 | 几乎为零，漏掉 2025-09 A+ 轮与浙大网新系 | 投资界/天眼查/36氪/官网多源交叉 | Tavily 中文可查；火山 key 失效导致中文专用源缺席 |
| 来源 URL | 全是 `vertexaisearch...grounding-api-redirect` 重定向，无法核验 | 真实 URL | 真实 URL |
| 正文核验 | 无法读正文 | 读原文 | 读原文 |
| 独有发现 | 海外侧 2026-05 $8M Series A、Abaka Forge、VeriGUI、Lean4、10 亿+ 题库 | 中文工商/融资/专利细节 | 新增 Project Reborn（私有代码库最高 $100 万/库、企业数据最高 $500 万）、Project EVA（$1,024 万奖金池）、RemoExperts、2077AI 2025-05-13 新闻稿与 SuperGPQA/FormalMATH/YuE，均附真实 URL 与置信度 |

海外侧 $8M Series A 已用 Tavily 复核为真（Dealroom `dealroom.co/news/130102-...`），建议补进 `research/31-融资故事对标调研/43-整数智能深度调研报告.md`。

## 改动清单

1. 新增 `scripts/read_url.py`：Jina Reader 抓正文，失败回退本地 Trafilatura；支持 `--engine html`、`--selector`、`--remove-selector`；正文走 stdout、状态走 stderr，默认截 6000 字。
2. 新增 `~/.gemini/config/rules/search.md`（always_on）：命令速查、深研流程、坏源清单、`search_web` 只作英文线索。
3. 删除 6 条失效软链：`search-priority`、`research-depth-limit`、`core`、`autonomy`、`feishu-docs`、`claudeskills-io-compliance`；保留实体规则文件。
4. `~/.codex/AGENTS.md`：补正文抓取命令、坏源清单、AGY `search_web` 定位、`agy -p` 非交互必须带 `--dangerously-skip-permissions`。
5. `~/.claude/rules/global.md`：搜索章节改为脚本优先，默认不用搜索类 MCP。
6. 修复本地 SearXNG：`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.searxng.local.plist`；`my_settings.yml` 增加 `outgoing.proxies: all://: [http://127.0.0.1:7897]`（本机直连外网不通）。免费引擎仍常 CAPTCHA，仅兜底。
7. 文档同步：本 kit `README.md`、`docs/SEARCH-PLAYBOOK.md`、`docs/SOURCES.md`、`docs/HARNESS-INTEGRATION.md`。

## 复测后追加修正

- 火山引擎 `VOLCENGINE_API_KEY` 实际已失效（`invalid_api_key`）。`verify.py` 原实现只看进程退出码与输出长度，把 API 错误 JSON 误判为 PASS；已改为识别 `invalid_api_key`/`"error"`/`"success": false` 等错误标记。修正后自检为 10/14 PASS（volcengine、google、wechat-search FAIL，bocha QUOTA）。
- 因此三处规则（AGY `search.md`、`~/.codex/AGENTS.md`、`~/.claude/rules/global.md`）的中文检索统一改为 Tavily，中文专用 API 待开通后替换。
- AGY 复测暴露的抓取短板：Yahoo Finance、Dealroom、Project Reborn 这类长导航/动效页面，Jina 前 6000–20000 字可能都是噪声。
- 已安装 `trafilatura 2.4.0` 并增加 `--engine html`。Project Reborn 本地抽取能直接得到干净正文；36氪直连只得到 56 字安全检测文本，因此本地正文不足 200 字会明确报反爬错误，`auto` 模式仍可回退 Jina。

## 搜索方案横评最终结果

ultracode 5 个维度初查 + 5 个独立核查已全部完成（10/10，无 agent 失败）。完整价格、许可、来源与验收标准见 [`SEARCH-STACK-REVIEW-2026-12-08.md`](SEARCH-STACK-REVIEW-2026-12-08.md)。

- **当前主线不变**：Tavily + `read_url.py`（Jina / Trafilatura）已经支撑可复核的 AGY 深研，不新增搜索 MCP。
- **中文第一实测候选**：DeepSeek Search/Fetch，各 5 元/千次成功请求，Search 可带正文；开通后先与 Tavily 做 30 条同题 A/B，不直接替换。
- **第二中文源**：智谱 Std 10 元/千次、Pro 30 元；百度千帆可用每月 1,500 次免费额度做政府/企业官网定向基准。
- **海外商业候选**：Parallel fast/turbo Search + Extract；必须显式指定 mode，否则默认 advanced，成本不同。
- **抓取补层**：静态页 Trafilatura，JS/会话页再考虑 Crawl4AI，强反爬少量兜底再考虑 Firecrawl Cloud。
- **自托管**：4get 仅做限时 PoC；YaCy 只建固定站点私有索引。Vane、LibreY、Mwmbl 不进入当前短名单。
- **深研框架**：需要持久化长报告流水线时首选 GPT Researcher，通过 custom retriever 复用当前搜索栈；不另起一套通用 harness。
- 第三方中文横评中的 23/26、95% 等数字不可复现，已剔除为质量证据。所有“首选”均需本机 A/B 验收。

## 待人工处理

- 火山引擎：更换 `VOLCENGINE_API_KEY`，或直接放弃改用下方新源。
- 中文搜索源选型：横评与核查已完成，优先 DeepSeek 同题 A/B；详见横评报告。未购买、未充值、未部署新增服务。
- Bocha 博查：充值或换 key（36 元/千次，免费试用 1000 次/3 个月）。
- Google CSE：Google Cloud 项目启用 Custom Search API 后再用。
- Bright Data：API token 过期，需要重新连接；不用可忽略。
- wechat-search 关键词检索：搜狗验证码；单篇 `content_fetcher.py` 不受影响。
- AGY 默认模型 Claude Opus 5.5 第三方配额 429 时，按报错提示用 `--model gemini-4-neon-medium`。
