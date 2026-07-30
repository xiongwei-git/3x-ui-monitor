# ThreeXUI Monitor

面向 3x-ui 3.5.0 的只读异常监控控制台。通过官方 Bearer API Token
采集主机、节点、客户端流量和来源 IP 统计，使用飞书机器人发送异常与恢复通知。

## 项目边界

这是通用的 Docker/Web 版本，不是部署在新加坡服务器上的 systemd 脚本版：

- `VPSOps` 负责 VPS 清单、SSH、系统维护和经过确认的 3x-ui 管理操作。
- `ThreeXUIScriptMonitor` 负责新加坡生产脚本监控，读取本机 SQLite 并通知
  AlertBridge。
- 本项目通过远程 3x-ui API Token 采集数据，提供 Web 页面，当前直接调用飞书
  机器人，并可部署到中立服务器。

本项目不会替代或修改脚本版实例，也不共享其配置、状态、密钥和 AlertBridge
去重记录。两个监控可以并行用于评估，但正式长期运行前应明确各自告警范围，避免
同一异常重复通知。

## 主面板 Token

如果一个 3x-ui 主面板已经管理其他节点，只添加主面板的一个 API Token 即可。
系统调用主面板的节点和客户端聚合接口，自动展示所有子节点。没有接入主面板的独立
3x-ui 才需要作为单独数据源添加。

API Token 是 3x-ui 的完整管理员凭据。本应用只调用监控接口，不提供任何修改、重启、
升级或删除操作；Token 使用 Fernet 加密后存入 SQLite，原始 API 响应不落盘、不写日志。

## 功能

- 首次启动向导：一次性安装码、管理员、飞书和首个数据源。
- 多数据源：主面板自动发现子节点，独立面板单独添加。
- 运行总览：节点、Xray、CPU、内存、延迟、客户端、流量和来源 IP 数量。
- 实时接入：每 10 秒更新完整 IP、客户端、来源节点、地区、ASN 和运营商信息。
- IP 数据库后台：查看 MMDB 元数据，验证并上传新版本，保留一个可回滚版本。
- 异常检测：节点离线、Xray 异常、心跳超时、配置未同步、多 IP、流量突增。
- 告警去重：默认六小时重复提醒，恢复后发送恢复通知。
- Docker 单容器、SQLite 数据卷、非 root、只读根文件系统。

## 快速部署

服务器需要 Docker Engine、Docker Compose v2 和 OpenSSL。解压部署包后执行：

```sh
./scripts/deploy.sh
```

脚本会自动生成 `.env` 和三组随机密钥，启动容器，并显示一次性安装码。默认只监听
服务器的 `127.0.0.1:18088`，不会把管理页面直接暴露到公网。按照脚本输出，在 Mac
上建立 SSH 隧道后访问 `http://127.0.0.1:18088`。

有域名时，先将域名解析到服务器，再执行：

```sh
./scripts/deploy.sh --domain monitor.example.com
```

该模式会启动 Caddy，自动申请和续期 HTTPS 证书，并设置安全 Cookie。云防火墙只需
开放 SSH、`80/tcp`、`443/tcp` 和 `443/udp`；无需开放 `18088`。

详细步骤见 [docs/deployment.md](docs/deployment.md)。

## 重新部署与升级

`deploy.sh` 可以重复运行，不会重置 `.env`、管理员账号或 SQLite 数据卷。更新代码后
使用相同命令即可重建容器。有域名的服务器会从 `.env` 读取已有域名，因此后续直接
执行 `./scripts/deploy.sh` 也会继续使用 HTTPS 模式。

生成可上传到其他服务器的部署包：

```sh
./scripts/package.sh
```

发布包写入 `dist/`，包含源码、Compose 配置和文档，不包含 `.env`、数据库或备份。

正式公网部署建议放在 HTTPS 反向代理后，将 `.env` 中的
`COOKIE_SECURE=true`，并限制管理页面来源地址。

## 备份与迁移

```sh
./scripts/backup.sh
```

备份同时包含一致性 SQLite 快照和 `.env`。恢复时必须保留原
`APP_ENCRYPTION_KEY`，否则已加密的 API Token 和飞书密钥无法解密。
备份文件包含应用密钥，应按服务器密码同等级别保管。

迁移流程：复制项目、恢复 `.env` 和数据库、启动新容器、验证轮询，再停止旧实例。
同一数据库不应同时由两个运行实例写入。

## 网络要求

- 监控服务器必须能通过 HTTPS 访问各 3x-ui 面板。
- 3x-ui 面板若有限制来源地址，需要放行监控服务器的公网出口 IP。
- 飞书机器人 IP 白名单也应添加监控服务器的公网出口 IP，而不是日常访问电脑的 IP。
- `ALLOW_HTTP=false` 默认保持不变，避免 API Token 通过明文 HTTP 传输。

## GeoIP 与完整 IP

实时接入页面使用本地 MaxMind MMDB，不会把客户端 IP 发送给第三方查询服务。服务
启动后，管理员可以在“IP 数据库”页面分别上传 `GeoLite2-City.mmdb` 和
`GeoLite2-ASN.mmdb`。后台会验证 MMDB 类型和大小，原子替换文件，保留一个上一版本，
并立即热加载；不需要重启容器。

GeoIP 文件保存在独立 Docker 命名卷 `geoip-data`，不与 SQLite、加密连接历史或应用
代码混放。单个上传文件默认上限为 128 MiB。

需要自动更新时，复制并填写只保存在部署服务器上的更新配置：

```sh
cp .geoip.env.example .geoip.env
chmod 600 .geoip.env
# 编辑 .geoip.env，填写 MaxMind Account ID 和 License Key
docker compose -f compose.yaml -f compose.geoip.yaml up -d
```

可选更新服务使用 MaxMind 官方 `geoipupdate` 镜像，每 24 小时检查 City 和 ASN 数据。
更新凭据只进入更新容器，不进入监控应用。MMDB 和 `.geoip.env` 都不包含在发布包中。
缺少数据库时，完整 IP、客户端和来源节点仍然采集，地区或 ASN 显示为 `-`。

完整 IP 使用 `APP_ENCRYPTION_KEY` 加密后存入 SQLite，并使用不可逆 HMAC 指纹去重；
默认保留 7 天，过期自动删除。完整 IP 不写入应用日志或通知。备份同时包含数据库和
解密密钥，因此可以恢复 IP 历史，必须按敏感凭据保管。IP 地理位置是近似结果，不能
用于判断具体地址或个人位置。

## 默认阈值

- 轮询周期：5 分钟
- 在线客户端与实时接入刷新：10 秒
- 完整 IP 加密保留：7 天
- 当前活跃判断窗口：30 秒
- 节点心跳：180 秒
- 30 分钟来源 IP：4 个警告、8 个严重
- 折算 5 分钟流量：5 GiB 警告、15 GiB 严重
- 未恢复异常：6 小时重复提醒

## 本地测试

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```
