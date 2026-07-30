# Docker 部署指南

本指南适用于 `3x-ui Monitor` Docker/Web 版本。监控服务可以独立部署，只需要能够
通过 HTTPS 访问目标 3x-ui API，不需要读取 3x-ui 本机文件或 SQLite 数据库。

## 1. 服务器准备

建议使用主流 64 位 Linux，最低准备 1 vCPU、512 MiB 内存和 2 GiB 可用磁盘。安装：

- Docker Engine
- Docker Compose v2（`docker compose`）
- OpenSSL

将 `ThreeXUIMonitor-docker-*.tar.gz` 上传到服务器并解压：

```sh
tar -xzf ThreeXUIMonitor-docker-*.tar.gz
cd ThreeXUIMonitor
```

## 2. 无域名部署

```sh
./scripts/deploy.sh
```

服务默认只监听服务器的 `127.0.0.1:18088`。在 Mac 上建立 SSH 隧道：

```sh
ssh -L 18088:127.0.0.1:18088 <user>@<server-ip>
```

保持终端连接，然后打开 `http://127.0.0.1:18088`。这种方式无需开放服务器的
`18088` 公网端口。

## 3. 域名 HTTPS 部署

项目没有把 Caddy 安装在监控应用镜像中。域名部署有两种方式，根据服务器现状选择
其中一种。

### 3.1 使用项目提供的可选 Caddy 容器

仓库中的 `compose.caddy.yaml` 是可选的 Compose 组件。使用 `--domain` 参数时，
部署脚本会拉取官方 `caddy:2-alpine` 镜像，在监控容器之外启动独立的 Caddy
容器，并让它负责 HTTPS 证书和反向代理。

1. 将域名的 A/AAAA 记录解析到服务器。
2. 确认服务器的 `80/443` 端口没有被 Nginx、宝塔或其他服务占用。
3. 云防火墙放行 `80/tcp`、`443/tcp` 和 `443/udp`。
4. 执行：

```sh
./scripts/deploy.sh --domain monitor.example.com
```

只有这种部署方式会启动项目提供的 Caddy 容器。它会自动申请和续期证书，访问地址为
`https://monitor.example.com`。

### 3.2 使用服务器现有的反向代理

如果服务器已经运行 Nginx、宝塔或其他 Caddy，不要使用 `--domain` 参数，也不要
启动 `compose.caddy.yaml`：

```sh
./scripts/deploy.sh
```

保持监控服务监听 `127.0.0.1:18088`，在 `.env` 中将 `COOKIE_SECURE` 设置为
`true`，执行 `docker compose up -d` 让配置生效，然后让现有 Web 服务器反向代理到
`http://127.0.0.1:18088`。域名、HTTPS 证书和续期均由现有 Web 服务器管理，项目
提供的 Caddy 容器不会参与。

## 4. 首次配置

部署脚本会输出一次性安装码。首次配置依次填写：

1. 管理员账号和密码。
2. 飞书 Webhook、签名密钥和关键词。
3. 3x-ui 主面板地址和 API Token。

若主面板已经管理其他节点，只添加这一个主面板 Token；没有接入主面板的独立面板
才需要单独添加。飞书 IP 白名单必须包含监控服务器的公网出口 IP。

## 5. 配置本地 GeoIP 数据

从 MaxMind 账号下载 `GeoLite2-City.mmdb` 和 `GeoLite2-ASN.mmdb`。登录监控后台，
打开“IP 数据库”，分别上传两个 MMDB 文件。

后台只接受 MMDB 文件，默认单文件上限为 128 MiB。文件会先验证数据库类型，再原子
替换并热加载。每类数据库保留一个上一版本，可在同一页面回滚。数据库缺失或无效
不会阻止连接采集，但实时接入页面不会显示对应的地区或 ASN。

### 可选：MaxMind 官方自动更新

复制凭据模板：

```sh
cp .geoip.env.example .geoip.env
chmod 600 .geoip.env
```

编辑 `.geoip.env`，填写 MaxMind Account ID 和 License Key，然后启动更新服务：

```sh
docker compose -f compose.yaml -f compose.geoip.yaml up -d
```

使用项目提供的可选 Caddy 容器时，同时包含三个 Compose 文件：

```sh
docker compose \
  -f compose.yaml \
  -f compose.caddy.yaml \
  -f compose.geoip.yaml \
  up -d
```

更新容器使用 `ghcr.io/maxmind/geoipupdate:v7.1.1`，每 24 小时检查
`GeoLite2-City` 和 `GeoLite2-ASN`。两个服务只共享 `geoip-data` 数据卷；MaxMind
凭据不会进入监控容器。数据库发生变化后，监控进程会在 30 秒内检查并热加载。

## 6. 日常运维

查看状态和日志：

```sh
docker compose ps
docker compose logs --tail=200 monitor
```

更新或重新部署：

```sh
./scripts/deploy.sh
```

备份：

```sh
./scripts/backup.sh
```

备份包包含数据库快照和 `.env`。迁移时两者必须一起恢复；缺少原
`APP_ENCRYPTION_KEY` 将无法解密 API Token 和飞书密钥。

## 7. 防火墙基线

无域名模式只需要原有 SSH 端口。域名模式额外开放：

| 方向 | 协议 | 端口 | 用途 |
| --- | --- | --- | --- |
| 入站 | TCP | 80 | HTTPS 证书签发和跳转 |
| 入站 | TCP | 443 | Web 管理页面 |
| 入站 | UDP | 443 | HTTP/3，可选但已支持 |

不要开放 `18088` 到公网。出站需要允许 HTTPS，以访问 3x-ui 面板、飞书和证书服务。

## 8. 数据位置

- 配置和加密密钥：项目目录下 `.env`，权限为 `600`。
- SQLite 数据：Docker 命名卷 `monitor-data`。
- GeoIP 数据：独立 Docker 命名卷 `geoip-data`。
- MaxMind 自动更新凭据：可选的 `.geoip.env`，权限为 `600`，仅更新容器可见。
- 可选 Caddy 容器的证书：Docker 命名卷 `caddy-data`。

容器使用非 root 用户、只读根文件系统、最小 Linux capabilities 和日志轮转。当前
调度器在进程内运行，因此只应部署一个 `monitor` 实例。

SQLite 中的完整客户端 IP 已加密并默认保留 7 天。备份同时包含 SQLite 与
`APP_ENCRYPTION_KEY`，可解密完整 IP，必须按敏感凭据保管。
