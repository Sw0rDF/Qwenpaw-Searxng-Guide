# QwenPaw + SearXNG 本地搜索集成指南

> 在 QwenPaw Agent 框架中通过 MCP (Model Context Protocol) 集成自托管 SearXNG 搜索引擎,实现无速率限制、隐私保护的本地 web 搜索能力。

## 📋 目录

- [前置要求](#-前置要求)
- [架构概览](#-架构概览)
- [第一步:部署 SearXNG 后端](#第一步部署-searxng-后端)
- [第二步:创建 MCP Server 脚本](#第二步创建-mcp-server-脚本)
- [第三步:配置 QwenPaw DriverCard](#第三步配置-qwenpaw-drivercard)
- [第四步:重启 QwenPaw 并验证](#第四步重启-qwenpaw-并验证)
- [常见问题与故障排除](#-常见问题与故障排除)
- [配置参考](#-配置参考)
- [进阶：外部访问 MCP 与配置持久化](EXTERNAL_ACCESS_GUIDE.md)

---

## 🔧 前置要求

| 组件 | 版本/要求 | 说明 |
|------|-----------|------|
| QwenPaw | ≥ 2.1.0 | 支持 DriverCard MCP 格式 |
| Python | ≥ 3.10 | 系统已安装 |
| supervisor | 任意版本 | 进程守护(可选但推荐) |
| 网络 | localhost 访问 | SearXNG 绑定 127.0.0.1 |

**环境信息**(本指南基于):
- OS: Linux 5.10 (阿里云 ACK ECI 容器)
- QwenPaw: 2.1.0+
- SearXNG: 1.0.0
- Python venv: `/app/venv`

---

## 🏗️ 架构概览

```
┌─────────────────────────────────────────────────────────────┐
│                     QwenPaw Agent                           │
│  ┌───────────────────────────────────────────────────────┐  │
│  │  Tool: searXNG-local__web_search                      │  │
│  │  (由 DriverCard 自动注册)                              │  │
│  └─────────────────────┬─────────────────────────────────┘  │
│                        │ stdio (MCP protocol)               │
│  ┌─────────────────────▼─────────────────────────────────┐  │
│  │  MCP Server: mcp_searxng_local.py                     │  │
│  │  (FastMCP, @mcp.tool() 装饰器)                         │  │
│  └─────────────────────┬─────────────────────────────────┘  │
│                        │ HTTP GET                           │
│  ┌─────────────────────▼─────────────────────────────────┐  │
│  │  SearXNG Backend: http://127.0.0.1:9090               │  │
│  │  (supervisor 托管, autorestart)                        │  │
│  └───────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
```

**关键设计点**:
- SearXNG 绑定 `127.0.0.1:9090`,不暴露公网
- MCP server 通过 stdio 与 QwenPaw 通信
- QwenPaw DriverCard 管理 MCP 生命周期
- supervisor 确保 SearXNG 进程持久运行

---

## 第一步:部署 SearXNG 后端

### 1.1 安装 SearXNG

```bash
# 方法 A: pip 安装(推荐)
pip install searxng

# 方法 B: 源码部署
git clone https://github.com/searxng/searxng.git /opt/searxng
cd /opt/searxng
pip install -r requirements.txt
```

### 1.2 创建配置文件

```bash
# 创建数据目录
mkdir -p /etc/searxng /var/log/searxng

# 生成 secret key
python3 -c "import secrets; print(secrets.token_hex(32))" > /tmp/searxng_secret
SEARX_SECRET=$(cat /tmp/searxng_secret)

# 复制默认配置
cp /opt/searxng/searx/settings.yml /etc/searxng/settings.yml 2>/dev/null || \
cp /app/user-packages/python/searx/settings.yml /etc/searxng/settings.yml 2>/dev/null
```

### 1.3 使用 supervisor 托管(推荐)

编辑 `/etc/supervisor/conf.d/supervisord.conf`:

```ini
[program:searxng]
command=/app/venv/bin/python3 -m searx.webapp --bind 127.0.0.1 --port 9090
directory=/app/user-packages/python
autostart=true
autorestart=true
stdout_logfile=/var/log/searxng.log
stderr_logfile=/var/log/searxng-error.log
environment=SEARXNG_SETTINGS_PATH="/etc/searxng/settings.yml",SEARXNG_SECRET="%s",SEARXNG_PORT="9090",SEARXNG_BIND_ADDRESS="127.0.0.1"
```

> **注意**: 如果是容器化部署,需同步更新模板文件 `/etc/supervisor/conf.d/supervisord.conf.template`,否则容器重启后配置丢失。

### 1.4 启动服务

```bash
supervisorctl reread
supervisorctl update
supervisorctl start searxng

# 验证
ps aux | grep searx.webapp
curl -s http://127.0.0.1:9090/search?q=test&format=json | head -c 200
```

**预期输出**: JSON 格式的搜索结果(包含 `query`, `results`, `answers` 等字段)。

---

## 第二步:创建 MCP Server 脚本

### 2.1 创建脚本文件

路径: `<workspace>/scripts/mcp_searxng_local.py`

```python
#!/app/venv/bin/python3
# -*- coding: utf-8 -*-
"""SearXNG local MCP server (FastMCP API).

Points to the locally deployed SearXNG instance (supervisor-managed).
Uses FastMCP + @mcp.tool() which is compatible with mcp >= 1.28.
"""

import os
import sys

# Ensure we use the venv's mcp package (the user-packages one may be older).
sys.path = [p for p in sys.path if "user-packages" not in p]

import requests
from mcp.server.fastmcp import FastMCP

SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://127.0.0.1:9090").rstrip("/")

mcp = FastMCP("searXNG-local")


def _do_search(query: str, max_results: int = 10, language: str = "zh-CN") -> list[str]:
    params = {
        "q": query,
        "format": "json",
        "language": language,
        "safesearch": 1,
        "pageno": 1,
    }
    resp = requests.get(f"{SEARXNG_URL}/search", params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    results = data.get("results", [])[:max_results]
    out = []
    for idx, r in enumerate(results, start=1):
        title = r.get("title") or ""
        url = r.get("url") or ""
        content = (r.get("content") or "").strip()
        snippet = content[:300] if content else ""
        out.append(f"[{idx}] {title}\n    {url}\n    {snippet}")
    return out


@mcp.tool()
def web_search(query: str, max_results: int = 10, language: str = "zh-CN") -> str:
    """Search the web via local SearXNG instance.

    Args:
        query: Search query string.
        max_results: Maximum number of results to return (default 10).
        language: Search language code (default zh-CN).
    """
    try:
        items = _do_search(query, max_results=int(max_results), language=language)
        if not items:
            return "No results found."
        return "\n".join(items)
    except Exception as e:
        return f"Search failed: {e}"


if __name__ == "__main__":
    mcp.run()
```

### 2.2 设置执行权限

```bash
chmod +x <workspace>/scripts/mcp_searxng_local.py
```

---

## 第三步:配置 QwenPaw DriverCard

### 3.1 创建 DriverCard YAML

路径: `<workspace>/drivers/mcp/searXNG-local.yaml`

```yaml
name: searXNG-local
protocol: mcp
endpoint:
  args:
  - /run/csi/mount-root/nas/.../workspaces/default/scripts/mcp_searxng_local.py
  command: /app/venv/bin/python3
  env:
    SEARXNG_URL: http://127.0.0.1:9090
  transport: stdio
credentials: {}
config:
  description: 本地 SearXNG MCP 搜索 - 后端由 supervisor 管理,无速率限制
  display_name: searXNG-local
  tools: null
enabled: true
policy:
  default_effect: allow
  rules:
  - subject: '*'
    effect: allow
    target:
      kind: tool
      name: web_search
    principal:
      source_type: '*'
      source_value: '*'
      subject_type: '*'
      subject_value: '*'
```

### 3.2 关键配置说明

| 字段 | 值 | 说明 |
|------|-----|------|
| `name` | `searXNG-local` | DriverCard 唯一标识符 |
| `display_name` | `searXNG-local` | Agent 工具名前缀(namespace) |
| `command` | `/app/venv/bin/python3` | Python 解释器路径 |
| `args[0]` | `scripts/mcp_searxng_local.py` | MCP server 脚本路径 |
| `env.SEARXNG_URL` | `http://127.0.0.1:9090` | SearXNG 后端地址 |
| `transport` | `stdio` | 进程间通信方式 |
| `tools` | `null` | 不限制工具列表,暴露全部 |

### 3.3 工具名生成规则

QwenPaw 根据 `display_name` 自动生成工具名:

```
display_name: searXNG-local
         ↓ sanitize (_TOOL_NAME_SAFE_CHARS)
namespace: searXNG-local
         ↓ + "__" + tool_name
工具名: searXNG-local__web_search
```

> **⚠️ 重要**: `display_name` 中使用**连字符(-)**而非下划线(_),这样生成的工具名更易读且不会被误判为非法字符。

---

## 第四步:重启 QwenPaw 并验证

### 4.1 重启服务

```bash
# 重启 QwenPaw(使新 DriverCard 生效)
/app/venv/bin/qwenpaw daemon restart

# 或仅重载配置
/app/venv/bin/qwenpaw daemon reload-config
```

### 4.2 验证连接状态

```bash
# 检查 MCP 进程
ps aux | grep mcp_searxng | grep -v grep

# 检查日志
grep "searXNG-local" /var/log/app.err.log | tail -5
```

**预期日志**:
```
INFO: MCP client connected: searXNG-local
INFO: MCP client searXNG-local session established
```

### 4.3 测试搜索功能

直接在对话中请求搜索:

> "搜索今天最新的热点新闻"

或调用工具:

```bash
# 如果 CLI 可用
qwenpaw tools list --agent default | grep searXNG
```

---

## 🐛 常见问题与故障排除

### 问题 1: `ToolNotFoundError: The tool named 'xxx' doesn't exist`

**现象**: 定时任务或对话中调用搜索工具时报错。

**原因**: MCP 工具名与预期不符。可能情况:
1. `display_name` 使用了下划线(`searXNG_local`)而非连字符(`searXNG-local`)
2. QwenPaw 重启后工具名发生变化(legacy → DriverCard 迁移)
3. MCP server 未正确连接

**排查步骤**:

```bash
# 1. 确认 display_name
cat <workspace>/drivers/mcp/searXNG-local.yaml | grep display_name

# 2. 确认 MCP 进程运行
ps aux | grep mcp_searxng

# 3. 确认 SearXNG 后端可达
curl -s http://127.0.0.1:9090/search?q=test&format=json | head -c 200

# 4. 查看日志中的实际工具名
grep -i "searxng\|mcp.*connect" /var/log/app.err.log
```

**解决方案**:

| 场景 | 解决方式 |
|------|----------|
| display_name 含下划线 | 改为 `searXNG-local`(连字符),重启 QwenPaw |
| 定时任务硬编码旧工具名 | 改用自然语言 prompt,让 Agent 自动选择工具 |
| MCP 未连接 | 检查 `enabled: true`,重启 QwenPaw |

**历史案例**:
- 8/15 之前:工具名为 `SearXNG_Local__web_search`(legacy 格式)✅
- 8/15 16:52 重启后:迁移为 `searXNG-local__web_search`(DriverCard 格式)
- 8/16 00:00 定时任务失败:prompt 中仍引用旧名称 → ❌ `ToolNotFoundError`
- 8/16 08:02 定时任务成功:Agent 自动适配了新工具名 → ✅

### 问题 2: MCP 连接成功后工具数为 0

**现象**: 日志显示 `MCP client connected`,但 Agent 工具列表中没有搜索工具。

**原因**: 
1. DriverCard 配置错误(`tools` 字段限制了工具列表)
2. MCP server 的 `list_tools` 返回空

**排查**:

```bash
# 检查 MCP server 是否正常运行
ps aux | grep mcp_searxng

# 手动测试 SearXNG 后端
curl -s "http://127.0.0.1:9090/search?q=test&format=json" | python3 -c "import sys,json; d=json.load(sys.stdin); print(len(d.get('results',[])), 'results')"
```

**解决**: 确保 `tools: null`(不限制),并重启 QwenPaw。

### 问题 3: SearXNG 进程被意外终止

**现象**: `ps aux | grep searx` 无结果,端口 9090 未监听。

**原因**: 容器重启、OOM kill、或误删进程。

**解决**:

```bash
# 检查 supervisor 状态
supervisorctl status searxng

# 如果没有运行,手动启动
/etc/init.d/supervisor restart

# 检查日志
tail -50 /var/log/searxng-error.log
```

**预防**: 确保 supervisor 配置正确,并使用 `.template` 文件保证容器重启后配置持久化。

### 问题 4: searXNG-cloud 连接失败(HTTP 530)

**现象**: 配置了云端 SearXNG 服务,但连接时报 530 错误。

**原因**: 服务端暂时不可用或 QwenPaw MCP 客户端不支持 SSE headers。

**解决**: 禁用 cloud 配置,只使用 local:

```yaml
# searXNG-cloud.yaml
enabled: false
```

---

## 📎 配置参考

### 完整 DriverCard 示例

```yaml
# drivers/mcp/searXNG-local.yaml
name: searXNG-local
protocol: mcp
endpoint:
  args:
  - /path/to/workspaces/default/scripts/mcp_searxng_local.py
  command: /app/venv/bin/python3
  env:
    SEARXNG_URL: http://127.0.0.1:9090
  transport: stdio
credentials: {}
config:
  description: 本地 SearXNG MCP 搜索 - 后端由 supervisor 管理,无速率限制
  display_name: searXNG-local
  tools: null
enabled: true
policy:
  default_effect: allow
  rules:
  - subject: '*'
    effect: allow
    target:
      kind: tool
      name: web_search
    principal:
      source_type: '*'
      source_value: '*'
      subject_type: '*'
      subject_value: '*'
```

### supervisor 配置模板

```ini
# /etc/supervisor/conf.d/supervisord.conf.template
[program:searxng]
command=/app/venv/bin/python3 -m searx.webapp --bind 127.0.0.1 --port 9090
directory=/app/user-packages/python
autostart=true
autorestart=true
stdout_logfile=/var/log/searxng.log
stderr_logfile=/var/log/searxng-error.log
environment=SEARXNG_SETTINGS_PATH="/etc/searxng/settings.yml",SEARXNG_SECRET="<YOUR_SECRET>",SEARXNG_PORT="9090",SEARXNG_BIND_ADDRESS="127.0.0.1"
```

### MCP Server 脚本关键点

1. **使用 FastMCP API**(`mcp.server.fastmcp.FastMCP`),兼容 mcp ≥ 1.28
2. **sys.path 清理**:移除 `user-packages` 路径,确保使用 venv 的 mcp 包
3. **环境变量读取**:`SEARXNG_URL` 默认 `http://127.0.0.1:9090`
4. **错误处理**:搜索失败时返回友好错误信息,而非抛出异常

---

## 📚 相关资源

- [QwenPaw 官方文档](https://qwenpaw.agentscope.io/)
- [SearXNG GitHub](https://github.com/searxng/searxng)
- [MCP 协议规范](https://modelcontextprotocol.io/)
- [FastMCP 文档](https://github.com/modelcontextprotocol/python-sdk)

---

## 📝 更新日志

| 日期 | 版本 | 变更 |
|------|------|------|
| 2026-08-16 | 1.0.0 | 初始版本,基于实际生产环境经验 |
| 2026-08-16 | 1.0.1 | 补充 ToolNotFoundError 故障排除案例 |

---

**维护者**: AgentScope Team  
**许可**: MIT
