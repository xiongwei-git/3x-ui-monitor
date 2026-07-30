# 3x-ui Monitor

一个面向 3x-ui 3.5.0 的自托管 Web 监控控制台。

它通过 3x-ui Bearer API 远程采集面板、节点、客户端和来源 IP 信息，集中展示运行状态，
并在异常发生或恢复时发送通知。监控服务可以部署在独立服务器上，不需要与 3x-ui
安装在同一台主机。

> 当前项目处于早期版本。建议先在受控环境验证 3x-ui API 兼容性、告警阈值和数据留存
> 策略，再用于正式监控。

## 主要能力

- 一个主面板 Token 自动发现和展示其管理的子节点。
- 支持添加多个主面板或独立面板数据源。
- 展示节点状态、Xray 状态、CPU、内存、延迟和版本。
- 每 10 秒更新在线客户端及连接来源。
- 查看完整 IPv4/IPv6、客户端、来源节点、地区和 ASN/网络组织。
- 按状态、节点、客户端、完整 IP、地区或 ASN 检索最近连接。
- 检测节点离线、心跳超时、Xray 异常、多 IP 和流量突增。
- 告警去重、定期重复提醒和恢复通知。
- 在后台上传、验证、热加载和回滚 MaxMind MMDB 数据库。
- 支持 Docker Compose、可选的 Caddy HTTPS 容器、备份和迁移。

监控只调用 3x-ui 查询接口，不会修改面板配置、重启服务、封禁 IP 或执行升级。

## 适合什么场景

这个项目适合希望通过一个 Web 页面远程查看一个或多个 3x-ui 面板的人：

- 3x-ui 分布在多台服务器，希望集中观察。
- 主面板管理多个子节点，需要看到客户端来自哪个节点。
- 需要保留短期连接历史，用于排查临时连接、节点切换或异常 IP。
- 不希望把客户端 IP 发送给第三方 GeoIP 查询 API。

如果你只需要监控一台主机、希望完全不使用 Docker 和 Web UI，可以选择轻量版
[3x-ui-monitor-lite](https://github.com/xiongwei-git/3x-ui-monitor-lite)。Lite 版直接读取
本机 3x-ui SQLite 和服务状态，使用 systemd/LaunchDaemon 调度，资源占用更低。

|  | 3x-ui Monitor | 3x-ui Monitor Lite |
| --- | --- | --- |
| 数据来源 | 远程 Bearer API | 本机 SQLite 和服务状态 |
| 部署位置 | 任意可访问 3x-ui API 的服务器 | 3x-ui 所在主机 |
| 管理界面 | Web 控制台 | 无 UI |
| 运行方式 | Docker Compose | Python + systemd/LaunchDaemon |
| 多数据源 | 支持 | 每个安装实例监控本机 |
| 连接历史 | 加密保存，默认 7 天 | 默认不保存原始 IP |

## 架构

```text
Browser
   │
   ▼
Flask Web ───────────────► SQLite
   │                         ├─ 加密配置
   │                         ├─ 节点与告警状态
   │                         └─ 加密连接历史
   │
   └─ Scheduler ──────────► 3x-ui API
              │
              ├───────────► 本地 MaxMind MMDB
              └───────────► 飞书自定义机器人
```

当前版本直接对接飞书自定义机器人，不依赖 AlertBridge。告警去重、重复提醒和恢复状态
都由本项目维护。

## 快速开始

服务器需要：

- Docker Engine
- Docker Compose v2
- OpenSSL
- 能够通过 HTTPS 访问目标 3x-ui 面板
- 3x-ui API Token
- 飞书自定义机器人 Webhook、签名密钥和关键词

克隆仓库并部署：

```sh
git clone https://github.com/xiongwei-git/3x-ui-monitor.git
cd 3x-ui-monitor
./scripts/deploy.sh
```

部署脚本会：

1. 生成应用密钥、加密密钥和一次性安装码。
2. 创建持久化数据卷。
3. 构建并启动监控容器。
4. 默认只监听服务器的 `127.0.0.1:18088`。

根据脚本输出建立 SSH 隧道：

```sh
ssh -L 18088:127.0.0.1:18088 <user>@<server-ip>
```

然后打开 `http://127.0.0.1:18088`，使用一次性安装码完成管理员、通知和第一个
3x-ui 数据源配置。

## 使用域名和 HTTPS

项目没有把 Caddy 安装在监控应用镜像中。仓库提供了一个可选的
`compose.caddy.yaml` 部署组件；只有使用 `--domain` 参数时，部署脚本才会拉取官方
`caddy:2-alpine` 镜像，并在监控容器之外启动一个独立的 Caddy 容器。

使用这个可选方案时，先把域名解析到部署服务器，并确保服务器的 `80/443` 端口没有
被其他服务占用，然后执行：

```sh
./scripts/deploy.sh --domain monitor.example.com
```

这个 Caddy 容器负责自动申请和续期证书，并将 HTTPS 请求反向代理到监控容器。部署
服务器需要允许：

- `80/tcp`
- `443/tcp`
- `443/udp`，用于 HTTP/3，可选

应用端口 `18088` 不需要开放到公网。

如果服务器已经运行 Nginx、宝塔或其他 Caddy，不要使用 `--domain` 参数，也不需要
启动项目提供的 Caddy 容器。保持监控服务监听 `127.0.0.1:18088`，再由现有 Web
服务器反向代理到 `http://127.0.0.1:18088`。同时在 `.env` 中设置
`COOKIE_SECURE=true` 并重新启动监控容器；证书申请和续期继续由现有 Web 服务器负责。

## 3x-ui 数据源

如果一个主面板已经管理其他节点，只需要添加主面板的一个 API Token。系统会调用
主面板的聚合接口，自动发现节点并标记客户端来源。

没有接入主面板的独立 3x-ui，需要作为单独数据源添加。

API Token 是完整管理员凭据。本项目虽然只调用查询接口，仍会按高敏感凭据处理：

- 使用 `APP_ENCRYPTION_KEY` 加密后写入 SQLite。
- 不写入日志、通知或页面源代码。
- 默认拒绝 HTTP 面板地址，避免 Token 明文传输。

## GeoIP 数据库

地区和 ASN 信息来自本地 MaxMind MMDB，不会对每个客户端 IP 发起外部查询。

服务启动后，在“IP 数据库”页面上传：

- `GeoLite2-City.mmdb`
- `GeoLite2-ASN.mmdb`

后台会验证数据库类型和大小，原子替换文件，保留一个上一版本，并立即热加载。缺少
MMDB 不会影响连接采集，只会让对应地区或 ASN 字段显示为 `-`。

需要自动更新时：

```sh
cp .geoip.env.example .geoip.env
chmod 600 .geoip.env
# 编辑 .geoip.env，填写 MaxMind Account ID 和 License Key
docker compose -f compose.yaml -f compose.geoip.yaml up -d
```

更新服务使用 MaxMind 官方 `geoipupdate` 镜像，每 24 小时检查 City 和 ASN 数据库。
更新凭据只进入更新容器，不进入监控应用。

## 安全与隐私

- 单管理员模式，首次配置需要一次性安装码。
- 登录和首次配置有限速保护。
- 所有写操作使用 CSRF 校验。
- 容器以非 root 用户运行，根文件系统只读，并移除 Linux capabilities。
- 完整客户端 IP 使用 Fernet 加密保存，并使用 HMAC 指纹去重和精确搜索。
- 完整 IP 默认保留 7 天，过期自动清理。
- 完整 IP 不进入日志或通知，连接页面使用 `Cache-Control: no-store`。
- MMDB 位于独立 `geoip-data` 数据卷，不与 SQLite 或应用代码混放。
- 默认仅绑定环回地址；公网访问应使用 HTTPS。

IP 地理位置只能作为近似信息。VPN、移动网络、CDN、代理和 Anycast 都可能让结果与
客户端实际位置不同。

## 备份与升级

创建备份：

```sh
./scripts/backup.sh
```

备份包含一致性 SQLite 快照和 `.env`。必须保留原 `APP_ENCRYPTION_KEY`，否则无法
解密 API Token、通知密钥和完整 IP 历史。

升级代码后重新运行部署脚本：

```sh
./scripts/deploy.sh
```

脚本会保留现有 `.env` 和 Docker 数据卷。

## 文档

- [部署与运维](docs/deployment.md)
- [架构和 3x-ui API 边界](docs/architecture.md)
- [安全部署决策](docs/decisions/001-secure-docker-deployment.md)
- [连接历史与本地 GeoIP 决策](docs/decisions/002-encrypted-client-connection-history.md)
- [IP 数据库管理决策](docs/decisions/003-admin-managed-geoip-databases.md)

## 许可证

本项目采用 [Apache License 2.0](LICENSE) 开源。

## 本地开发

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

生成可分发的 Docker 部署包：

```sh
./scripts/package.sh
```

发布包会写入 `dist/`，不包含 `.env`、`.geoip.env`、SQLite、MMDB 或其他运行时数据。
