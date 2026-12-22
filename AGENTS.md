# AGENTS.md — MetaBot Search Kit 统一入口

唯一推荐入口：`~/tools/metabot-search-kit/bin/sqsearch`（自动使用 `.venv/bin/python -B`、不写盘、输出紧凑 JSON 到 `stdout`、诊断写 `stderr`）。

## 命令速查

```bash
SQ=~/tools/metabot-search-kit/bin/sqsearch

$SQ web "<query>" -n 8 [--depth basic|advanced] [--source auto|tavily|searxng|ddg]
$SQ read "<url>" [--max-chars 6000] [--mode full|headings|section|range] [--section "<标题>"] [--engine auto|html|jina]
$SQ github <repo|code|issues> "<query>" [--language L] [--stars ">1000"] [-n 8]
$SQ reddit "<query>" [-n 8] [--subreddit S]
$SQ social <xiaohongshu|douyin|bilibili|weibo|zhihu|twitter|youtube> "<query>" [-n 5]
$SQ wechat <keyword|fetch> "<arg>" [-n 5] [--days N] [--max-chars 6000]
$SQ union "<query>" --group <dev|cn|social|search|all> [-n 5]
$SQ doctor [--live] [--domestic]
```

## 路由与收敛约定

- **Claude Code 原生工具替代**：Claude Code 原生 `WebSearch` / `WebFetch` 在中国区不可用，统一用 `$SQ web` 替代 `WebSearch`、`$SQ read` 替代 `WebFetch`。
- **通用搜索**：`web` 默认按 `tavily → searxng (127.0.0.1:8888) → ddg` 路由，并结合 `~/.cache/metabot-search/circuit.json` TTL 熔断跳过故障源。
- **抓正文**：`read` 默认先走本地 `html+trafilatura`（毫秒级、去导航噪声），失败再走 Jina（遇 402 自动剥离失效 Key 切 20 RPM 匿名池并熔断旧 Key）；长文档先用 `--mode headings` 看目录再 `--mode section`。
- **代码/社区**：`github` 遇失效 `.env` Token 自动回退本机 `gh auth token`；`reddit` 遇 403/429 自动透明降级 `site:reddit.com`。
- **国内平台**：小红书（TikHub `app_v2` + `xsec_token` 原链）、微信公众号（TikHub `wechat_search/v2` 免搜狗验证码 + `fetch` 全文）、抖音、B 站、微博、知乎均已统一接入；博查、火山引擎、百度千帆、小宇宙/秘塔已下线。
- **预算与诚实引用**：常规检索控制在 3–4 轮、`<=8` 次调用；仅引用返回结果里的原始 URL；遇 `QUOTA`/`AUTH_ERROR`/`CAPTCHA` 立即停止并报告。

## 自检与测试

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m unittest discover -s tests -p "test_*.py" -v
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B verify.py --domestic
$SQ doctor --live
```
