# 搜索与正文抓取方案横评（2026-12-08）

## 范围与证据

本次 ultracode workflow 共运行 10 个 agent：5 个维度初查，随后由 5 个独立 agent 核查。覆盖自托管搜索、正文抓取、商业搜索 API、中文搜索源和开源深研框架。价格、接口、许可和维护状态优先核对官方文档与仓库。

以下“首选”指**第一顺位实测候选**，不是已在本机通过中文召回验收的生产结论。现有第三方中文横评缺少完整 query、原始响应和统一正文权限，不能据此宣称某个服务召回率最高。

## 最终建议

当前不替换整个搜索栈，按三层增量升级：

1. **现在已落地**：Tavily 负责通用检索；`read_url.py` 用 Jina Reader + 本地 Trafilatura 读正文；union-search 和 wechat-search 保留平台专用链路。
2. **下一项最值得做**：开通 DeepSeek Search/Fetch，封装 CLI 后与 Tavily 做同题 A/B。它价格低、可在搜索时返回正文，直接针对当前中文召回和 Search→Reader 跳数问题。
3. **按失败类型补能力**：JS/会话页面再部署 Crawl4AI；需要固定官网私有索引再上 YaCy；需要可复用长报告流水线再接 GPT Researcher。不要把它们同时装成默认链路。

## 1. 自托管搜索

| 方案 | 结论 | 已核实依据与边界 |
|---|---|---|
| **4get** | 限时 PoC 首选 | AGPLv3，PHP 自部署，GET JSON API；有百度 web/news/videos/images scraper，支持按 scraper 配置轮换代理。没有自有索引，也不返回正文；百度召回和封禁率必须实测。只使用自部署实例，不把公共实例当 agent 后端。来源：https://git.lolcat.ca/lolcat/4get |
| **YaCy** | 固定站点私有索引备选 | GPLv2+，Java 17+ / Docker，HTTP/XML/JSON 接口。适合官网、竞品文档和政府站点；不是开箱即用的全网中文搜索。来源：https://github.com/yacy/yacy_search_server |
| Vane（原 Perplexica） | 从本维度剔除 | 仍是活跃项目，但网页检索依赖 SearXNG，不能解决当前 CAPTCHA 和中文召回，另需 chat/embedding 模型。来源：https://github.com/ItzCrazyKns/Vane |
| LibreY | 从短名单剔除 | 没有百度网页源，相比调整现有 SearXNG 缺少明确增量。不是已停止维护。来源：https://github.com/Ahwxorg/LibreY |
| Mwmbl | 商业调研剔除 | 中文公司长尾召回弱；官方条款明确搜索结果受 CC BY-NC-SA 4.0 约束，付费或注册不自动授予商业使用权。来源：https://developer.mwmbl.org/terms |

4get 验收至少使用 20 组中文公司、竞品和技术词，对照 Tavily 记录有效召回、权威站点 Top 3 命中、重复率、CAPTCHA/封禁率和延迟；百度源不稳定就停止投入。

## 2. 正文抓取

采用**分层路由**，不让一个工具处理所有页面：

| 页面类型 | 路由 |
|---|---|
| 静态新闻、博客、普通官网 | 本地 Trafilatura，减少云端调用和导航噪声 |
| 默认云端读取、静态抽取失败 | Jina Reader |
| JS 渲染、登录会话、复杂交互 | Crawl4AI，本地 Chromium，显式配置 `127.0.0.1:7897` 代理 |
| 本地仍被强反爬拦截的少量页面 | Firecrawl Cloud，先小额测试 |
| PDF、Office、扫描研究报告 | Docling |
| 微信公众号 | 继续使用 wechat-search 专用链路 |

- **Crawl4AI**：适合作为浏览器补层，不替代全部静态抓取。中文页优先评估 `PruningContentFilterLXML`；BM25 未调好中文分词前不设为默认。官方 Cloud 有免费 1,000 credits/月，Starter $10/月、10,000 credits；不同抓取方式消耗不同 credits。来源：https://github.com/unclecode/crawl4ai 、https://crawl4ai.com/pricing
- **Firecrawl Local**：不是与 Cloud 全功能等价的单二进制方案；安装需要 Rust/C 编译器，JS 渲染需本机 Chrome/Chromium，本地 API 范围和任务持久性有限。若试用，先以 `FIRECRAWL_CLOUD=off` 验证纯本地路径。来源：https://github.com/firecrawl/firecrawl
- **Jina Reader**：继续作为现有 `read_url.py` 的云端冗余。服务代码与模型许可不能混为一谈；ReaderLM-v2、jina-vlm 为 CC BY-NC 4.0，商业自托管这些模型需另确认许可。托管免费档也有非商业限制。来源：https://github.com/jina-ai/reader 、https://jina.ai/reader
- **Trafilatura**：已在 `read_url.py --engine html` 落地。Project Reborn 页面可直接取得干净正文；36氪本地直连只得到 56 字安全检测文本，现会对不足 200 字的抽取结果报错并回退 Jina。来源：https://github.com/adbar/trafilatura
- **Docling**：只补文档解析，不参与普通网页搜索。来源：https://github.com/docling-project/docling

部署浏览器补层前，用 30–50 个真实 URL 验收正文完整率、导航噪声、token 数、延迟、失败类型和每页成本。

## 3. 商业搜索 API

| 方案 | 定位与当前官方价格 | 关键限制 |
|---|---|---|
| **Parallel Search + Extract** | 英文/海外深度调研第一实测候选。fast/turbo Search $1/千次起，Extract $1/千 URL；各 50 次 fast Search + Extract 约 $0.10 | 必须显式指定 `fast` 或 `turbo`；省略 mode 默认 advanced，同一用量约 $0.30。来源：https://docs.parallel.ai/getting-started/pricing |
| **Brave Search / LLM Context** | 独立英文索引备选，$5/千次，每月自动赠送 $5 credits | LLM Context 返回筛选后的证据块，不是指定 URL 全文。来源：https://api-dashboard.search.brave.com/documentation/pricing |
| **DataForSEO Baidu** | 百度批量补召回候选 | Baidu 不支持 Live，只能走 Standard/Priority 异步队列；不适合交互式即问即答。Priority $0.0012/10 结果 SERP。来源：https://docs.dataforseo.com/v3/serp/baidu/organic/overview/ |
| Exa | 语义检索和深搜补充 | Deep Search 当前 $12–15/千次，成本明显高于 Parallel 基础档。来源：https://exa.ai/pricing |
| Serper | 需要 Google SERP 时补充 | 是 Google 结果代理，不是独立中文索引；不解决正文抓取。来源：https://serper.dev/ |

这些服务没有找到可复现的中文独立横评，不能从英文 benchmark 外推中文质量。

## 4. 中文搜索源

| 方案 | 建议 | 已核实价格与能力 |
|---|---|---|
| **DeepSeek Search / Fetch** | **第一顺位实测候选** | Search 与 Fetch 各 5 元/千次成功请求；仅 HTTP 200 且 Search 结果非空或 Fetch 返回正文才计费。`count` 与 `need_content` 不加价；Search 最高 100 QPS，Fetch 25 QPS。可复用 DeepSeek key，2026-10-17 正式开放。来源：https://api-docs.deepseek.com/zh-cn/guides/search |
| **智谱 Search-Std / Pro** | 补召回备选 | Std 10 元/千次、Pro 30 元；搜狗和夸克各 50 元。接口为 `/paas/v4/web_search`，不返回完整正文，仍需 Reader。来源：https://docs.bigmodel.cn/cn/guide/tools/web-search |
| 阿里云 OpenSearch | 已有阿里云资产或需一体正文时备选 | Lite 12 元、Pro 18 元、Max 28 元/千次。`pro-fetch + mainText` 为深度正文解析，合计 28 元；Lite/Pro 配合 `mainText` 也可快速解析。未查到“新账号 10 次免费”的当前官方依据。来源：https://help.aliyun.com/zh/open-search/ai-search-open-platform/billing-methods-and-billing-items |
| 百度千帆 | 政府、企业官网白名单 A/B | 每月 1,500 次免费，按天约 50 次发放，默认 3 QPS。国内标准版 36 元、国内增强版 40 元、国外增强版 72 元、全球旗舰版 72 元/千次。正文字段当前是最多 2,000 字相关片段，不是全文；100 站点过滤为限时免费的付费功能。来源：https://cloud.baidu.com/doc/qianfan/s/1mh4sv6c4 、https://cloud.baidu.com/doc/qianfan-api/s/Wmbq4z7e5 |
| 博查 | 不作为付费主源 | Web 36 元、AI 60 元/千次；支持按量和资源包，免费试用 1,000 次/3 个月。当前本机配额耗尽。定价仍更新，不是停止维护。来源：https://docs.bocha.cn/pricing |
| 秘塔 | 暂缓，控制台核价后再测 | 当前公开价格 URL 跳回首页，历史报道的 0.03 元/次不能当现价。REST API 存在；ModelScope MCP 入口的维护主体需核实。来源：https://metaso.cn/search-api |

第三方文章中的“23/26、16/26、9/26”“权威源 Top 3 超 95%”等数字全部降级为不可复现的单次观察：不同服务使用了不同正文输入量，且没有公开完整数据集和评分脚本，不能作为采购依据。

中文源正式切换前，用同一批 30 条公司、融资、工商和政策查询，对 DeepSeek、智谱及修复后的火山做盲测。统一 Top-k 和正文权限，保存 query、时间、原始 JSON 与最终采用证据，统计有效召回、官网/一手源 Top 3 命中、正文成功率、空结果率、延迟和每份可用资料成本。

## 5. 开源深研框架

| 方案 | 结论 |
|---|---|
| **GPT Researcher** | 框架首选。保留 Tavily，或用 `RETRIEVER=custom` + `RETRIEVER_ENDPOINT` 接 HTTP 适配器，返回 `[{url, raw_content}]`；官方 scraper 支持 BeautifulSoup、browser、nodriver、Tavily Extract、Firecrawl。来源：https://github.com/assafelovic/gpt-researcher |
| LearningCircuit/local-deep-research | 只在需要加密本地知识库、来源持久化和多格式导出时采用。API 有登录会话、CSRF 等约束，自定义搜索还要注册引擎并加入模块白名单，不是无认证即启即用服务。来源：https://github.com/LearningCircuit/local-deep-research |
| Jina node-DeepResearch | 可作事实核查、补链接和单点追问的 OpenAI 兼容端点，不承担长报告；商业使用不要依赖非商业免费额度。来源：https://github.com/jina-ai/node-DeepResearch |
| langchain-ai/local-deep-researcher | 只借鉴简短 LangGraph 流程。核心 `src` 最近提交停在 2025-03-24，2026-10-15 只是依赖更新；不是优先部署底座。来源：https://github.com/langchain-ai/local-deep-researcher |
| DeerFlow 2.0 | 从本维度剔除。2.0 是通用 SuperAgent harness，与 v1 无共享代码，不能按 v1 的报告生成能力评估。来源：https://github.com/bytedance/deer-flow |

## 建议开通顺序

1. **DeepSeek**：复用现有 DeepSeek key 或开通搜索权限；先跑 30 条同题 A/B，再决定是否替换 Tavily 的中文部分。
2. **智谱 Search-Std**：需要第二中文源交叉验证时开通，先不用 50 元/千次的搜狗/夸克档。
3. **百度千帆**：用每月 1,500 次免费额度做政府与企业官网定向基准，不先充值。
4. **Parallel**：海外公司和英文技术调研量大时开通；CLI 接入，不接 MCP。
5. **Crawl4AI**：不需要 key；只有真实 URL 验收证明 JS/会话页面是主要失败源时再部署。

本清单只是选型建议，未购买、未充值、未部署上述新增服务。
