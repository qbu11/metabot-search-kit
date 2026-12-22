# 故障排查

## 先做这三件事

```bash
cd metabot-search-kit
python verify.py --quick          # 看哪些源有问题
python -c "import sys; print(sys.version)"   # Python >= 3.10
env | grep -i proxy               # 代理环境变量是否有意外值
```

---

## 按症状查

### 所有源都失败

- 网络不通：先 `curl -I https://www.baidu.com` 确认基础网络
- 代理被设错：`env | grep -i proxy`，有残留的 `http_proxy` 指向不可用端口就先 `unset`
- .env 没读到：`python scripts/tavily_search.py "test" 1` 看报错里提示的 key 名

### `SEARCH_PROXY` 问题

kit 的代理逻辑（`scripts/_common.py`）：

1. 显式 `SEARCH_PROXY` → 用它（`none` / `off` / `direct` = 强制直连）
2. 未设置 → 自动探测本机 `7897` / `7890` / `10809`
3. 都不行 → 直连

常见错误：开了代理但 Clash 处于「规则模式」且相关域名走 DIRECT。改成全局或确认规则覆盖。

### 博查 403 `package quota`

key 有效，账户余额/套餐用完了。去 bochaai.com 充值，或暂时用火山引擎/Google/Tavily 替代中文搜索。

### Google 403 `API_KEY_SERVICE_BLOCKED`

这个 key 所属的 Google Cloud 项目禁用了 Custom Search API。两条路：

1. 到 https://console.cloud.google.com/apis/library/customsearch.googleapis.com 为该项目启用
2. 换个项目的新 key

也检查 key 是否有 HTTP referrer / IP 限制。

### GitHub 搜索慢或失败

- 大陆网络必须走代理
- token 失效会返回 401，去 https://github.com/settings/tokens 重新生成
- 匿名调用有速率限制（60 次/小时），带 token 是 5000 次/小时

### Reddit 超时

Reddit 在中国大陆必须代理。也可以直接用 `--proxy http://127.0.0.1:7897` 显式指定。

### TikHub 403 / 429

- 403：余额不足或权限不够，去 tikhub.io 控制台看
- 429：频率限制，降低 `--limit`、加延迟
- 每个平台接口计费不同，批量任务先小样本探路

### YouTube `UnicodeEncodeError: 'gbk' codec`

Windows 控制台编码问题。运行时加：

```bash
set PYTHONIOENCODING=utf-8        # cmd
$env:PYTHONIOENCODING="utf-8"     # PowerShell
export PYTHONIOENCODING=utf-8     # bash
```

kit 自带脚本已在开头处理，但第三方脚本（union-search-skill 里的）可能需要上面这个环境变量。

### DuckDuckGo（ddg_direct.py）无结果

ddgs 库会尝试多个 backend。本 kit 已按 `duckduckgo → bing → yahoo → brave → mojeek → startpage → google` 顺序 fallback。

如果全部失败：

- 检查是否装了 `ddgs>=9`：`pip show ddgs`
- 检查代理
- DDG 本身对该 IP 反爬时，`bing` backend 通常还能用
- 手动指定：`python scripts/ddg_direct.py "query" 5 wt-wt bing`

### 微信搜索（wechat-search）失败

- 需要 Chrome + `DrissionPage`：`pip install DrissionPage`
- 搜狗会触发验证码：加 `--no-headless` 人工过一下
- 某个关键词搜不到是正常现象，换词/换 `--pages`

### 脚本输出中文乱码

Windows 终端默认 GBK。三种解法：

```bash
chcp 65001                                     # cmd 切 UTF-8 代码页
$env:PYTHONIOENCODING="utf-8"                  # PowerShell
export PYTHONIOENCODING=utf-8                  # Git Bash
```

JSON 输出本身是 UTF-8，写入文件或用程序解析不会乱码，只有终端显示会。

### `ModuleNotFoundError: No module named 'xxx'`

```bash
pip install -r requirements.txt
# 单独装：
pip install ddgs requests python-dotenv feedparser loguru lxml Pygments
```

---

## 逐源单独验证

```bash
# 每个源都可以独立跑，看真实错误
python scripts/tavily_search.py "test query" 2
python scripts/bocha_search.py "测试" 2
python scripts/ddg_direct.py "test" 2
python skills/union-search-skill/scripts/github/github_search.py repo "test" --limit 2
python skills/union-search-skill/scripts/reddit/cli.py search "test" --limit 2
```

---

## 还是没有答案

把这三样存下来再排查：

```bash
python verify.py --all --json report.json
python -c "import sys, platform; print(sys.version, platform.platform())"
python -m pip list | grep -Ei "ddgs|requests|dotenv|drission"
```
