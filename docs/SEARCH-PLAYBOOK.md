# 搜索策略手册

搜索质量取决于三件事：**选对源、问对词、验对源**。工具只是第一层。

---

## 一、源的分层

| 层级 | 定义 | 本 kit 对应 | 用法 |
|------|------|-------------|------|
| **T0 一手源** | 官方文档、原始仓库、公告、财报、论文原文 | GitHub repo、官方网站、Jina 抓正文 | 结论的唯一依据 |
| **T1 权威聚合** | 结构化搜索 API | Tavily、Google CSE、火山引擎（权威度过滤） | 快速定位 + 找到 T0 的入口 |
| **T2 社区信号** | 真实用户反馈、踩坑记录 | Reddit、GitHub issues、Twitter、B站 | 判断"实际体验"，发现隐藏问题 |
| **T3 二手内容** | 新闻、博客、转载 | 搜索结果里的普通网页 | 只用来发现线索，不直接引用 |

**核心原则：T1/T2 用来发现，T0 用来定论。** 一个结论如果只来自 T3，就当它是线索而不是事实。

---

## 二、场景 → 打法

### 1. 查一个技术 / 工具 / 开源项目

```
Tavily basic（了解是什么）
  → GitHub repo 搜索（看 stars、最近提交、issue 活跃度）
  → GitHub issues 搜索（搜 "error" / "not working" / 具体报错）
  → Reddit（搜真实使用体验、对比）
  → 官方文档（定论）
```

不要只看 README。README 是营销，issues 才是真相。

### 2. 查一家公司 / 行业动态

```
中文/英文：Tavily（中文专用 API 待开通）
  → 需要社区口碑时再用 union-search 平台脚本
  → 找到原始公告/官网后，`.venv/bin/python scripts/read_url.py "<url>" 6000` 抓正文
```

### 3. 查中文用户口碑

```
小红书（消费/生活/产品体验）
抖音（视频类，量大但噪音高）
B站（长视频评测，质量相对高）
  → 用 tikhub 系列，--limit 10 起步，看标题和互动量筛
```

### 4. 查英文社区观点 / 最新讨论

```
Twitter（实时观点，搜 --search-type Latest 看最新）
Reddit（结构化讨论，按 upvote 排）
```

### 5. 查微信公众号深度内容

```
wechat-search/keyword_search.py 搜标题+摘要
  → 挑出有价值的文章 URL
  → content_fetcher.py 抓正文（绕过微信验证码）
```

---

### 6. 读某个页面正文（所有场景通用）

```
.venv/bin/python scripts/read_url.py "<url>" 6000
.venv/bin/python scripts/read_url.py "<url>" 6000 --engine html      # 本地 Trafilatura 抽主文
.venv/bin/python scripts/read_url.py "<url>" 6000 --selector "article" --remove-selector "nav,footer"
```

Jina Reader 优先，失败回退本地 Trafilatura；正文走 stdout，状态走 stderr。
长导航、动效重的页面（融资数据库、产品落地页）优先 `--engine html`，比加大 max_chars 省 token；
本地抽取不足 200 字会判定为反爬/安全检测并报错，这时换回 Jina 或带浏览器的抓取器。
不要用 agent 内置的网页摘要代替正文：摘要会丢数字、日期与原始链接。

---

## 三、查询词构造

### 通用技巧

- **具体化**：`"claude code mcp server 配置"` 好过 `"AI 工具"`
- **带时间锚**：`"2026"`、`"latest"`、`"release notes"`
- **带问题形态**：搜 issues 用报错原文，搜社区用 `"怎么样" / "vs" / "worth it"`
- **site 限定**：火山引擎 `--sites github.com,mp.qq.com`；Google CSE 支持 `site:`
- **排除词**：多数源不原生支持 `-term`，改用更具体的正向词

### 开源项目三查法

1. **repo 搜索**：`--stars ">1000"` 先看头部；再搜 `--stars "100..1000"` 看新锐
2. **code 搜索**：`--language python "关键词"` —— 找真实用法，比文档可靠
3. **issues 搜索**：搜 `"your exact error"` —— 90% 的坑别人踩过

判断项目健康度的三个数字：**最近提交时间、open issues 比例、star 增长趋势**。

### 中英文分流的经验值

| 内容类型 | 首选 |
|----------|------|
| 中国公司、政策、A股、行业报告 | Tavily；中文专用 API 开通后做 A/B |
| 开源项目、AI 论文、海外产品 | Tavily / GitHub |
| 中文用户真实体验 | 小红书 / B站 |
| 海外用户真实体验 | Reddit / Twitter |

---

## 四、质量校验

1. **来源核对**：引用前打开原链接，确认内容真的支持你的结论（二手转述经常失真）
2. **时间核对**：搜索结果可能是三年前的，看发布日期
3. **交叉验证**：重要数字 / 结论至少两个独立来源
4. **区分事实与观点**：官方文档是事实，Reddit 帖子是观点，两者不能混用
5. **搜不到就说搜不到**：不要用训练数据里的"印象"补搜索结果

---

## 五、常见坑

| 坑 | 表现 | 解法 |
|---|---|---|
| 把 T3 当 T2 | 引用新闻说"某项目很火" | 去 GitHub 看真实 star/提交 |
| 只看首页结果 | Tavily 返回 5 条就下结论 | 开 advanced + 换源再搜一轮 |
| 中文长尾召回不足 | 漏官网、工商或融资原文 | 换中文查询词；中文专用 API 开通后交叉检索 |
| 用 WebFetch 抓被墙页面 | 超时 / 验证码 | 用本 kit 脚本 + 代理 |
| 忽略 issue 里的"已修复" | 以为 bug 还在 | 看 issue 最后一条评论和关闭状态 |
| TikHub 配额烧穿 | 突然全部 429/403 | 批处理前先 `--limit 3` 探路 |

---

## 六、标准工作流（模板）

```bash
KIT=/path/to/metabot-search-kit

# Step 1 宽扫：中英文各一轮
python $KIT/scripts/tavily_search.py "<English query>" 10 advanced
python $KIT/scripts/tavily_search.py "<中文查询>" 10

# Step 2 收窄：如果涉及开源项目
python $KIT/skills/union-search-skill/scripts/github/github_search.py repo "<name>" --limit 10
python $KIT/skills/union-search-skill/scripts/github/github_search.py issues "<name> <error>" --state all

# Step 3 社区验证
python $KIT/skills/union-search-skill/scripts/reddit/cli.py search "<name> review" --limit 10

# Step 4 一手源定论
# 打开官方文档 / README / release notes，逐条核对
```

这套流程跑完，再写结论。
