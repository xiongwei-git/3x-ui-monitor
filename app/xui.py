from __future__ import annotations

import ipaddress
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .models import ClientConnectionSnapshot, ClientSnapshot, NodeSnapshot, PresenceSnapshot, SourceSnapshot


MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_CLIENTS = 10_000
MAX_CONNECTIONS = 50_000


class XUIError(RuntimeError):
    pass


def safe_text(value: Any, limit: int = 120) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def validate_base_url(value: str, allow_http: bool = False) -> str:
    parsed = urllib.parse.urlsplit(value.strip())
    allowed = {"https"} | ({"http"} if allow_http else set())
    if parsed.scheme not in allowed or not parsed.hostname:
        raise ValueError("面板地址必须使用 HTTPS")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("面板地址不能包含账号、查询参数或片段")
    path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def canonical_ip(value: str) -> str | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    if isinstance(address, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def full_ip(value: str) -> str | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(address)


def parse_client_connections(
    ips_by_guid: dict[str, Any],
    *,
    now: int,
    ip_window_seconds: int,
    active_seconds: int,
) -> list[ClientConnectionSnapshot]:
    deduplicated: dict[tuple[str, str, str], ClientConnectionSnapshot] = {}
    for raw_node_key, clients in ips_by_guid.items() if isinstance(ips_by_guid, dict) else []:
        node_key = safe_text(raw_node_key, 100)
        if not node_key or not isinstance(clients, dict):
            continue
        for raw_email, records in clients.items():
            email = safe_text(raw_email, 120)
            if not email or not isinstance(records, list):
                continue
            for record in records[:20_000]:
                if not isinstance(record, dict):
                    continue
                observed_at = normalized_timestamp(record.get("timestamp"))
                address = full_ip(str(record.get("ip") or ""))
                age = now - observed_at
                if not address or not -300 <= age <= ip_window_seconds:
                    continue
                item = ClientConnectionSnapshot(
                    node_key=node_key,
                    email=email,
                    ip_address=address,
                    observed_at=observed_at,
                    active=age <= active_seconds,
                )
                key = (node_key, email, address)
                previous = deduplicated.get(key)
                if previous is None or item.observed_at > previous.observed_at:
                    deduplicated[key] = item
                if len(deduplicated) >= MAX_CONNECTIONS:
                    return list(deduplicated.values())
    return list(deduplicated.values())


def percent(current: Any, total: Any) -> float:
    try:
        current_value, total_value = float(current), float(total)
        return round(current_value * 100 / total_value, 1) if total_value > 0 else 0
    except (TypeError, ValueError):
        return 0


def normalized_timestamp(value: Any) -> int:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return 0
    result = int(value)
    return result // 1000 if result > 10_000_000_000 else max(0, result)


def parse_clients(
    *,
    client_pages: list[dict[str, Any]],
    ips_by_guid: dict[str, Any],
    now: int,
    ip_window_seconds: int,
) -> list[ClientSnapshot]:
    recent_ips: dict[str, set[str]] = {}
    for clients in ips_by_guid.values() if isinstance(ips_by_guid, dict) else []:
        if not isinstance(clients, dict):
            continue
        for email, records in clients.items():
            if not isinstance(email, str) or not isinstance(records, list):
                continue
            for record in records[:20_000]:
                if not isinstance(record, dict):
                    continue
                timestamp = normalized_timestamp(record.get("timestamp"))
                address = canonical_ip(str(record.get("ip") or ""))
                if address and -300 <= now - timestamp <= ip_window_seconds:
                    recent_ips.setdefault(email, set()).add(address)

    online: set[str] = set()
    for page in client_pages:
        summary = page.get("summary") if isinstance(page.get("summary"), dict) else {}
        online.update(item for item in summary.get("online", []) if isinstance(item, str))

    clients_by_email: dict[str, ClientSnapshot] = {}
    for page in client_pages:
        for row in page.get("items", []) if isinstance(page.get("items"), list) else []:
            if not isinstance(row, dict):
                continue
            email = safe_text(row.get("email"), 120)
            if not email:
                continue
            traffic = row.get("traffic") if isinstance(row.get("traffic"), dict) else {}
            clients_by_email[email] = ClientSnapshot(
                email=email,
                enabled=bool(row.get("enable", True)),
                online=email in online,
                up=max(0, int(traffic.get("up") or 0)),
                down=max(0, int(traffic.get("down") or 0)),
                ip_count=len(recent_ips.get(email, set())),
                last_online=normalized_timestamp(traffic.get("lastOnline")),
            )
    return list(clients_by_email.values())


def parse_snapshot(
    *,
    source_name: str,
    is_cluster: bool,
    status: dict[str, Any],
    nodes: list[dict[str, Any]],
    client_pages: list[dict[str, Any]],
    ips_by_guid: dict[str, Any],
    now: int,
    ip_window_seconds: int,
    warnings: list[str] | None = None,
) -> SourceSnapshot:
    xray = status.get("xray") if isinstance(status.get("xray"), dict) else {}
    memory = status.get("mem") if isinstance(status.get("mem"), dict) else {}
    disk = status.get("disk") if isinstance(status.get("disk"), dict) else {}
    parsed_nodes = [
        NodeSnapshot(
            node_key=safe_text(status.get("panelGuid") or "local", 100),
            name=safe_text(source_name, 80),
            is_local=True,
            status="online",
            xray_state=safe_text(xray.get("state") or "unknown", 40).lower(),
            xray_version=safe_text(xray.get("version"), 40),
            cpu_percent=float(status.get("cpu") or 0),
            memory_percent=percent(memory.get("current"), memory.get("total")),
            disk_percent=percent(disk.get("current"), disk.get("total")),
        )
    ]
    if is_cluster:
        for row in nodes:
            if not isinstance(row, dict) or not row.get("enable", True):
                continue
            node_key = safe_text(row.get("guid") or row.get("id"), 100)
            parsed_nodes.append(
                NodeSnapshot(
                    node_key=node_key,
                    name=safe_text(row.get("name") or f"node-{node_key}", 80),
                    is_local=False,
                    status=safe_text(row.get("status") or "unknown", 40).lower(),
                    xray_state=safe_text(row.get("xrayState") or "unknown", 40).lower(),
                    panel_version=safe_text(row.get("panelVersion"), 40),
                    xray_version=safe_text(row.get("xrayVersion"), 40),
                    cpu_percent=float(row.get("cpuPct") or 0),
                    memory_percent=float(row.get("memPct") or 0),
                    latency_ms=int(row.get("latencyMs") or 0),
                    last_heartbeat=normalized_timestamp(row.get("lastHeartbeat")),
                    config_dirty=bool(row.get("configDirty")),
                )
            )

    clients = parse_clients(
        client_pages=client_pages,
        ips_by_guid=ips_by_guid,
        now=now,
        ip_window_seconds=ip_window_seconds,
    )
    return SourceSnapshot(parsed_nodes, clients, warnings or [])


class XUIClient:
    def __init__(self, base_url: str, token: str, *, allow_http: bool = False, timeout: int = 15):
        self.base_url = validate_base_url(base_url, allow_http)
        if not token or len(token) > 4096:
            raise ValueError("API Token 无效")
        self._token = token
        self.timeout = timeout

    def _request(self, method: str, path: str) -> Any:
        url = self.base_url + "/panel/api" + path
        request = urllib.request.Request(
            url,
            data=b"{}" if method == "POST" else None,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "ThreeXUIMonitor/1.0",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=ssl.create_default_context()) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                raise XUIError("认证失败，请检查面板路径和 API Token") from exc
            raise XUIError(f"3x-ui 返回 HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise XUIError("无法连接 3x-ui 面板") from exc
        if len(body) > MAX_RESPONSE_BYTES:
            raise XUIError("3x-ui 响应过大")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise XUIError("3x-ui 返回了无效数据") from exc
        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise XUIError(safe_text(payload.get("msg") if isinstance(payload, dict) else "请求失败"))
        return payload.get("obj")

    def _fetch_client_pages(self) -> list[dict[str, Any]]:
        pages: list[dict[str, Any]] = []
        page = 1
        while len(pages) * 200 < MAX_CLIENTS:
            query = urllib.parse.urlencode(
                {"page": page, "pageSize": 200, "search": "", "filter": "", "protocol": "", "sort": "email", "order": "ascend"}
            )
            result = self._request("GET", f"/clients/list/paged?{query}")
            if not isinstance(result, dict):
                raise XUIError("客户端列表格式无效")
            pages.append(result)
            if page * 200 >= int(result.get("filtered") or result.get("total") or 0):
                break
            page += 1
        return pages

    def fetch_online_clients(self) -> list[ClientSnapshot]:
        return parse_clients(
            client_pages=self._fetch_client_pages(),
            ips_by_guid={},
            now=0,
            ip_window_seconds=0,
        )

    def fetch_presence(self, *, now: int, ip_window_seconds: int, active_seconds: int) -> PresenceSnapshot:
        pages = self._fetch_client_pages()
        try:
            ips = self._request("POST", "/clients/clientIpsByGuid")
        except XUIError:
            ips = {}
        clients = parse_clients(
            client_pages=pages,
            ips_by_guid=ips if isinstance(ips, dict) else {},
            now=now,
            ip_window_seconds=ip_window_seconds,
        )
        connections = parse_client_connections(
            ips if isinstance(ips, dict) else {},
            now=now,
            ip_window_seconds=ip_window_seconds,
            active_seconds=active_seconds,
        )
        return PresenceSnapshot(clients, connections)

    def fetch_snapshot(self, source_name: str, is_cluster: bool, now: int, ip_window_seconds: int) -> SourceSnapshot:
        status = self._request("GET", "/server/status")
        nodes = self._request("GET", "/nodes/list") if is_cluster else []
        pages = self._fetch_client_pages()
        warnings: list[str] = []
        try:
            ips = self._request("POST", "/clients/clientIpsByGuid")
        except XUIError:
            ips = {}
            warnings.append("客户端来源 IP 暂不可用")
        return parse_snapshot(
            source_name=source_name,
            is_cluster=is_cluster,
            status=status if isinstance(status, dict) else {},
            nodes=nodes if isinstance(nodes, list) else [],
            client_pages=pages,
            ips_by_guid=ips if isinstance(ips, dict) else {},
            now=now,
            ip_window_seconds=ip_window_seconds,
            warnings=warnings,
        )
