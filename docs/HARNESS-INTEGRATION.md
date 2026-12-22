# 接入其他 Harness

三种接入方式，按你的 harness 选。

---

## 方式 A：Claude Code（最简单）

```bash
# 1. 放到 skills 目录（全局或项目级）
cp -r metabot-search-kit/skills/union-search-skill  ~/.claude/skills/
cp -r metabot-search-kit/skills/wechat-search       ~/.claude/skills/
cp -r metabot-search-kit/scripts                    ~/.claude/scripts/search-kit/

# 2. 把 .env 复制到 skill 根（union-search-skill 会从自己根目录读）
cp metabot-search-kit/.env ~/.claude/skills/union-search-skill/.env

# 3. 在 CLAUDE.md 里加一段规则（或用 kit 里的 AGENTS.md 作为模板）
```

在 `CLAUDE.md` / 项目规则里加：

```markdown
## 搜索工具

禁止使用 WebSearch 和 WebFetch。所有搜索走以下脚本（JSON 输出）：

- 通用/英文: python ~/.claude/scripts/search-kit/tavily_search.py "query" 5
- 中文:      python ~/.claude/scripts/search-kit/bocha_search.py "查询" 10
- 兜底:      python ~/.claude/scripts/search-kit/ddg_direct.py "query" 5
- GitHub:    python ~/.claude/skills/union-search-skill/scripts/github/github_search.py ...
- 完整用法见 ~/.claude/skills/union-search-skill/SKILL.md
```

---

## 方式 B：Codex / OpenCode / 其他读 AGENTS.md 的 harness

本 kit 根目录的 `AGENTS.md` 就是为这类 harness 写的。

```bash
# 把 kit 放到项目内或固定路径，例如 ~/tools/metabot-search-kit
# 在你的项目 AGENTS.md 里引用：
```

```markdown
## 搜索能力

搜索统一使用 ~/tools/metabot-search-kit 下的脚本，详见该目录 AGENTS.md。
核心命令：
- python ~/tools/metabot-search-kit/scripts/tavily_search.py "query" 5
- python ~/tools/metabot-search-kit/scripts/bocha_search.py "查询" 10
```

Codex 会读 `AGENTS.md`；OpenCode 同理。kit 内 `AGENTS.md` 已包含完整的源选择决策树和参数速查。

---

## 方式 C：Cursor / Windsurf / Cline

放进项目根目录的规则文件：

```bash
# Cursor: .cursor/rules/search.mdc  或 .cursorrules
# Windsurf: .windsurfrules
# Cline: .clinerules
```

内容：

```markdown
# 搜索规则

需要联网检索时，调用本地搜索工具包（路径：<你的路径>/metabot-search-kit）：

```bash
python <path>/metabot-search-kit/scripts/tavily_search.py "<query>" 5
python <path>/metabot-search-kit/scripts/bocha_search.py "<查询>" 10
python <path>/metabot-search-kit/skills/union-search-skill/scripts/github/github_search.py repo "<query>" --limit 10
```

不要使用内置 web 搜索。完整说明见 <path>/metabot-search-kit/AGENTS.md。
```

---

## 方式 D：自研 Agent（Python / LangChain / CrewAI / OpenAI SDK）

### D1. subprocess 封装（最省事）

```python
import json
import subprocess
from pathlib import Path

KIT = Path("/path/to/metabot-search-kit")

def search(source: str, query: str, limit: int = 5) -> dict:
    """统一调用 kit 搜索脚本，返回结构化结果。"""
    script = {
        "tavily": KIT / "scripts/tavily_search.py",
        "bocha": KIT / "scripts/bocha_search.py",
        "ddg": KIT / "scripts/ddg_direct.py",
    }[source]
    proc = subprocess.run(
        ["python", str(script), query, str(limit)],
        capture_output=True, text=True, encoding="utf-8",
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
        timeout=60)
    return json.loads(proc.stdout)
```

### D2. OpenAI Function Calling 定义

```json
[
  {
    "type": "function",
    "function": {
      "name": "web_search",
      "description": "通用/英文网络搜索，返回标题、URL、摘要。适合查资料、找官方文档、技术调研。",
      "parameters": {
        "type": "object",
        "properties": {
          "query": {"type": "string", "description": "搜索词，英文效果最好"},
          "max_results": {"type": "integer", "default": 5},
          "depth": {"type": "string", "enum": ["basic", "advanced"], "default": "basic"}
        },
        "required": ["query"]
      }
    }
  },
  {
    "type": "function",
    "function": {
      "name": "cn_search",
      "description": "中文网络搜索，适合中国公司、政策、A股、中文资讯。",
      "parameters": {
        "type": "object",
        "properties": {
          "query": {"type": "string"},
          "max_results": {"type": "integer", "default": 10},
          "mode": {"type": "string", "enum": ["web", "ai", "agent"], "default": "web"}
        },
        "required": ["query"]
      }
    }
  },
  {
    "type": "function",
    "function": {
      "name": "github_search",
      "description": "搜 GitHub 仓库/代码/Issue。找开源项目、技术选型、报错解法时使用。",
      "parameters": {
        "type": "object",
        "properties": {
          "query": {"type": "string"},
          "type": {"type": "string", "enum": ["repo", "code", "issues"], "default": "repo"},
          "language": {"type": "string"},
          "min_stars": {"type": "integer"},
          "limit": {"type": "integer", "default": 10}
        },
        "required": ["query"]
      }
    }
  }
]
```

### D3. LangChain Tool

```python
from langchain_core.tools import tool
from pathlib import Path
import subprocess, json, os

KIT = Path("/path/to/metabot-search-kit")

@tool
def tavily_search(query: str, max_results: int = 5) -> str:
    """通用/英文网络搜索。"""
    proc = subprocess.run(
        ["python", str(KIT / "scripts/tavily_search.py"), query, str(max_results)],
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=60)
    return proc.stdout
```

### D4. 需要 MCP Server？

kit 暂不内置 MCP server。最简做法（约 40 行）：

```python
# mcp_search_server.py — 用 mcp SDK 暴露两个工具
from mcp.server.fastmcp import FastMCP
import subprocess, json, os
from pathlib import Path

KIT = Path(__file__).parent
mcp = FastMCP("metabot-search")

@mcp.tool()
def web_search(query: str, max_results: int = 5) -> str:
    """通用/英文网络搜索"""
    p = subprocess.run(["python", str(KIT/"scripts/tavily_search.py"), query, str(max_results)],
                       capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return p.stdout

@mcp.tool()
def cn_search(query: str, max_results: int = 10) -> str:
    """中文网络搜索"""
    p = subprocess.run(["python", str(KIT/"scripts/bocha_search.py"), query, str(max_results)],
                       capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return p.stdout

if __name__ == "__main__":
    mcp.run()
```

注册到 Claude Code：

```json
{
  "mcpServers": {
    "metabot-search": {
      "command": "python",
      "args": ["/path/to/metabot-search-kit/mcp_search_server.py"]
    }
  }
}
```

---

## 接入检查清单

- [ ] `pip install -r requirements.txt` 成功
- [ ] `python verify.py` 核心源全 PASS（博查 QUOTA 可接受，属于账户问题）
- [ ] harness 的规则文件里已写明"禁止内置 WebSearch，用本 kit"
- [ ] 代理策略已确认（大陆网络：SEARCH_PROXY 或本机 7897 端口）

---

## 方式 D：Antigravity（agy）

规则文件：`~/.gemini/config/rules/search.md`（`trigger: always_on`，2026-12-08 新增）。

要点：AGY 内置 `search_web` 走 Google grounding，一次一条 query、中文命中差、来源是
`vertexaisearch.cloud.google.com/grounding-api-redirect/...` 重定向链接，不能作为引用。
因此规则要求：中文/英文搜索与正文读取一律 `run_command` 调本 kit 脚本，`search_web` 只补英文线索。
不接搜索类 MCP（工具描述与返回体费 token）。

排障：若 AGY 仍只用 `search_web`，检查该 rules 文件是否存在、以及 `~/.gemini/config/rules/`
下是否有指向 `~/.claude/rules/*.md` 的失效软链（2026-12-08 时 6 条全失效，搜索相关两条已移除）。
