# 源清单与实测状态（2026-12-17 更新）

> 最新实测（2026-12-17）：`verify.py --domestic` **6/6 PASS**（小红书、B 站、抖音、微博、知乎、微信公众号）；本机 `com.searxng.local` 已恢复（`127.0.0.1:8888` 返回 `200 OK`）；统一入口已转正为 `bin/sqsearch`。

## 当前活跃源总表

| 源 | 统一调用 | 状态 | 备注 |
|---|---|---|---|
| **Tavily** | `sqsearch web "<q>" -n 8` | PASS | 中英文通用搜索首选 |
| **SearXNG（本地）** | `sqsearch web "<q>" --source searxng` | PASS | `com.searxng.local`（`127.0.0.1:8888`），零成本兜底 |
| **ddgs** | `sqsearch web "<q>" --source ddg` | PASS | 免费多引擎兜底 |
| **本地 Trafilatura + Jina** | `sqsearch read "<url>"` | PASS | 优先本地毫秒级静态抽取；Jina 遇 402 自动剥离失效 Key 切 20 RPM 匿名池并写入 TTL 熔断 |
| **GitHub** | `sqsearch github <repo\|code\|issues> "<q>"` | PASS | `.env` Token 失效时自动回退本机 `gh auth token` |
| **Reddit** | `sqsearch reddit "<q>"` | PASS | 直连 403/429 时内部自动降级 `site:reddit.com` |
| **小红书** | `sqsearch social xiaohongshu "<q>" -n 10` | PASS | 已迁移至 TikHub `app_v2/search_notes`，自带 `xsec_token` 直开链接；上游风控池高并发偶发不扣费 400 |
| **微信公众号** | `sqsearch wechat keyword "<q>" -n 10` / `fetch "<url>"` | PASS | 默认走 TikHub `wechat_search/v2`（免搜狗验证码），直出 `mp.weixin.qq.com` 原链并衔接全文抓取 |
| **抖音** | `sqsearch social douyin "<q>" -n 10` | PASS | TikHub v2 搜索，直出 `https://www.douyin.com/video/<id>` |
| **B 站** | `sqsearch social bilibili "<q>" -n 10` | PASS | TikHub B 站搜索，直出 `https://www.bilibili.com/video/<bvid>` |
| **微博** | `sqsearch social weibo "<q>" -n 10` | PASS | TikHub 自动翻页去重，直出 `https://weibo.com/<uid>/<mid>` |
| **知乎** | `sqsearch social zhihu "<q>" -n 10` | PASS | TikHub 过滤广告卡片，直出 `https://www.zhihu.com/...` |
| **Twitter / X** | `sqsearch social twitter "<q>" -n 5` | PASS | 首选 SocialData（`SOCIALDATA_API_KEY`），上游抖动/402/429 自动熔断回退 TikHub（`TIKHUB_TOKEN`） |
| **YouTube** | `sqsearch social youtube "<q>" -n 5` | PASS | YouTube Data API v3 |

## 已下线源（2026-12-17 经确认移除）

- **博查（Bocha）**：配额耗尽（HTTP 403 `package quota`），已移入 `~/.Trash`。
- **火山引擎（Volcengine）**：`invalid_api_key`，已移入 `~/.Trash`。
- **百度千帆（Baidu）**：未配置 `BAIDU_QIANFAN_API_KEY`，已移入 `~/.Trash`。
- **小宇宙 / 秘塔（XiaoyuzhouFM / Metaso）**：未配置 `METASO_API_KEY`，已移入 `~/.Trash`。
- **TwitterAPI.io**：已于 2026-12-19 永久停服（HTTP 410 `service_discontinued`），已从 `.env`、`sqsearch doctor` 与 `verify.py` 移除；X 独立通道已替换为 SocialData（`SOCIALDATA_API_KEY`，自动回退 `TIKHUB_TOKEN`）。
- **Google CSE**：项目策略 `API_KEY_SERVICE_BLOCKED`，仅保留在 `optional`，不进入默认路由。
