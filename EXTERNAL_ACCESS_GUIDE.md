# 外部访问 SearXNG MCP 与配置持久化指南

## 概述

本文档补充了 QwenPaw 环境下 SearXNG 的配置，说明如何将 SearXNG MCP 服务暴露给外部客户端（如本地 Chatbox），并实现配置持久化以防止容器重启后丢失。

## 1. 部署网络版 MCP 服务 (SSE 模式)

### 背景

原项目中的 MCP 服务通过 `stdio` 传输协议运行，仅限 QwenPaw 内部 Agent 使用，外部客户端无法直接连接。

### 操作步骤

#### 1.1 克隆 MCP 服务器项目

```bash
cd /workspace
rm -rf searxng-mcp-server
git clone --depth 1 https://github.com/The-AI-Workshops/searxng-mcp-server.git
cd searxng-mcp-server
```

#### 1.2 创建配置文件

```bash
cat > .env <<EOF
SEARXNG_BASE_URL=http://127.0.0.1:9090
HOST=0.0.0.0
PORT=18080
TRANSPORT=sse
EOF
```

> **注意**：需要根据实际 SearXNG 地址调整 `SEARXNG_BASE_URL`。本例中 SearXNG 监听在 `127.0.0.1:9090`。

#### 1.3 安装依赖并启动

```bash
pip3 install -r requirements.txt
nohup python3 server.py > mcp.log 2>&1 &
sleep 3
```

#### 1.4 验证服务

```bash
# 检查端口监听
cat /proc/net/tcp | grep "$(printf '%04X' 18080 | sed 's/\(..\)\(..\)/\2\1/')" | grep -q "0A" && echo "✅ 端口 18080 已监听"

# 测试 SSE 端点
curl -N http://127.0.0.1:18080/sse
```

若看到 `event: endpoint` 和 `data: /messages/?session_id=...` 输出，则服务正常。

### API 兼容性说明

安装的 `fastmcp` 库版本可能较新，如果启动时报以下错误：

```
TypeError: FastMCP.__init__() got an unexpected keyword argument 'description'
```

需要编辑 `server.py`，移除 `description` 参数：

```python
mcp = FastMCP(
    "mcp-searxng",
    lifespan=searxng_lifespan,
    host=os.getenv("HOST", "0.0.0.0"),
    port=int(os.getenv("PORT", "18080"))
)
```

## 2. 实现 SearXNG 配置持久化

### 问题

QwenPaw 容器重启后，`/etc/searxng/settings.yml` 中的修改会丢失，通过网页做的偏好设置无法保留。

### 解决方案

将配置文件迁移到 `/workspace`（持久化存储），并通过 `SEARXNG_SETTINGS_PATH` 环境变量让 SearXNG 加载持久化配置。

#### 2.1 创建持久化目录并复制配置

```bash
mkdir -p /workspace/searxng-config
cp /etc/searxng/settings.yml /workspace/searxng-config/settings.yml
```

#### 2.2 修改 Supervisor 配置

SearXNG 由 Supervisor 管理，配置文件位于 `/etc/supervisor/conf.d/supervisord.conf`。

在 `[program:searxng]` 的 `environment` 行中添加：

```
SEARXNG_SETTINGS_PATH="/workspace/searxng-config/settings.yml"
```

修改后的 `environment` 行示例：

```
environment=SEARXNG_SECRET="...",SEARXNG_PORT="9090",SEARXNG_BIND_ADDRESS="127.0.0.1",SEARXNG_SETTINGS_PATH="/workspace/searxng-config/settings.yml",PYTHONUNBUFFERED="1"
```

#### 2.3 重启 SearXNG 服务

```bash
pkill -f "searx.webapp"
sleep 3
```

Supervisor 配置了 `autorestart=true`，进程被杀死后会自动重新拉起，并加载持久化配置。

#### 2.4 验证

```bash
# 确认新进程环境变量已生效
cat /proc/$(pgrep -f "searx.webapp")/environ 2>/dev/null | tr '\0' '\n' | grep SEARXNG_SETTINGS_PATH
# 应输出：SEARXNG_SETTINGS_PATH=/workspace/searxng-config/settings.yml

# 测试搜索功能
curl -s "http://127.0.0.1:9090/search?q=test&format=json" | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'搜索正常，返回 {len(d.get(\"results\",[]))} 条结果')"
```

## 3. 外部访问配置 (Cloudflare Tunnel)

### 前提

QwenPaw 容器已通过 Cloudflare Tunnel 暴露到公网（通常在容器启动时自动配置）。

### 步骤

#### 3.1 添加 Tunnel 转发规则

在 Cloudflare Tunnel 配置中新增一条转发规则，将子域名指向内网的 MCP 服务：

```yaml
hostname: mcp.your-domain.com
service: http://127.0.0.1:18080
```

或使用命令行：

```bash
cloudflared tunnel route dns <tunnel-name> mcp.your-domain.com
```

#### 3.2 本地 Chatbox 配置

| 参数 | 值 |
|------|-----|
| 传输协议 | `sse` |
| URL | `https://mcp.your-domain.com/sse` |
| 其他选项 | 留空 |

#### 3.3 验证

```bash
curl -N https://mcp.your-domain.com/sse
```

若看到 `event: endpoint` 和 `data: /messages/?session_id=...` 输出，则说明外部访问配置成功。

## 4. 注意事项

1. **不要修改 SearXNG 原有配置**：保持其在 9090 端口运行，所有外部访问通过 MCP 服务（18080 端口）转发。
2. **不要修改 QwenPaw 现有服务**：MCP 服务独立运行，不影响 QwenPaw 内部功能。
3. **Supervisor 不暴露 socket**：QwenPaw 的 Supervisor 运行在 PID 1，但未暴露 Unix socket，因此无法使用 `supervisorctl`，需通过 `pkill` 方式重启服务。
4. **配置修改后需重启**：编辑 `/workspace/searxng-config/settings.yml` 后，执行 `pkill -f "searx.webapp"` 使配置生效。