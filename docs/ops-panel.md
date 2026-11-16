---
project: xuebao
type: ops-panel
updated_at: "2026-07-31"
---

# 运维面板

运维面板作为独立容器 `xuebao-ops-panel` 运行，用于查看 `xuebao-bot` 和 `napcat` 日志、重启这两个容器、读取 NapCat 登录二维码、查看机器人模型配置状态。

`xuebao-ops-watchdog` 独立于机器人进程运行。它会检查容器和运行状态，把异常与恢复提醒写入运维面板。

模型状态来自 `config/ai_model_chains.json`、`config/ai_support*.json` 和机器人最近日志；面板不会主动请求语言、识图或画图模型。

面板通过 Docker socket 控制容器，因此必须只绑定到可信入口。当前部署约定是 Tailscale。

## 服务器配置

1. 在服务器安装并登录 Tailscale。

   ```bash
   tailscale up
   tailscale ip -4
   ```

2. 编辑服务器仓库里的 `.env`：

   ```bash
   OPS_PANEL_BIND=<tailscale ip -4 输出的地址>
   OPS_PANEL_PORT=8787
   OPS_PANEL_ALLOWED_CONTAINERS=xuebao-bot,napcat
   OPS_ALERT_OWNER_QQ=<你的 QQ 号>
   OPS_WATCHDOG_INTERVAL_SECONDS=30
   ```

   没配好 Tailscale 前保持：

   ```bash
   OPS_PANEL_BIND=127.0.0.1
   ```

3. 部署：

   ```bash
   scripts/deploy.sh
   ```

4. 在已登录同一 Tailscale 账号的设备上访问：

   ```text
   http://<服务器 Tailscale IP>:8787/ops
   ```

## 可选令牌

如果希望在 Tailscale 外再加一道令牌，在 `.env` 设置：

```bash
OPS_PANEL_TOKEN=<长随机字符串>
```

页面会显示令牌输入框，输入后保存到浏览器本地。

## 安全边界

- `docker-compose.yml` 默认只绑定 `127.0.0.1:8787`。
- `scripts/validate-deploy-env.sh` 会拒绝 `OPS_PANEL_BIND=0.0.0.0`。
- 面板 API 只接受 `OPS_PANEL_ALLOWED_CONTAINERS` 里的容器名。
- `xuebao-ops-panel` 挂载了 `/var/run/docker.sock`，不要把它暴露到公网。
- `xuebao-ops-watchdog` 只把提醒写入面板，不通过机器人私聊通知。
