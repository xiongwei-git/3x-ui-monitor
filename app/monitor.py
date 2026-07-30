from __future__ import annotations

import ipaddress
import threading
import time
from dataclasses import dataclass
from typing import Any, NamedTuple

from .crypto import SecretBox
from .db import connect, get_setting, is_setup
from .geoip import GeoIPResolver
from .models import SourceSnapshot
from .notifier import NotifyError, send
from .xui import XUIClient, XUIError


class Issue(NamedTuple):
    fingerprint: str
    severity: str
    title: str
    message: str


class AlertAction(NamedTuple):
    kind: str
    issue: Issue


def evaluate_alert_actions(issues: list[Issue], previous: dict[str, dict[str, Any]], now: int, repeat_seconds: int):
    active: dict[str, dict[str, Any]] = {}
    actions: list[AlertAction] = []
    for issue in issues:
        old = previous.get(issue.fingerprint, {})
        last_notified = int(old.get("last_notified", 0))
        changed = old.get("severity") != issue.severity
        if not old or changed or now - last_notified >= repeat_seconds:
            actions.append(AlertAction("alert", issue))
            last_notified = now
        active[issue.fingerprint] = {
            "severity": issue.severity,
            "title": issue.title,
            "message": issue.message,
            "first_seen": int(old.get("first_seen", now)),
            "last_seen": now,
            "last_notified": last_notified,
        }
    for fingerprint, old in previous.items():
        if fingerprint in active:
            continue
        actions.append(
            AlertAction(
                "recovery",
                Issue(fingerprint, "recovery", f"{old['title']}已恢复", f"此前状态：{old['message']}"),
            )
        )
    return actions, active


def build_issues(source_id: int, snapshot: SourceSnapshot, previous_clients: dict[str, int], elapsed: int, now: int, cfg: dict[str, int]):
    issues: list[Issue] = []
    for node in snapshot.nodes:
        prefix = f"source:{source_id}:node:{node.node_key}"
        if node.status != "online":
            issues.append(Issue(prefix + ":status", "critical", "节点离线", f"{node.name} 状态为 {node.status}"))
        if node.xray_state != "running":
            issues.append(Issue(prefix + ":xray", "critical", "Xray 异常", f"{node.name} 的 Xray 状态为 {node.xray_state}"))
        if not node.is_local and node.last_heartbeat and now - node.last_heartbeat > cfg["heartbeat"]:
            issues.append(Issue(prefix + ":heartbeat", "critical", "节点心跳超时", f"{node.name} 心跳已中断 {now-node.last_heartbeat} 秒"))
        if node.config_dirty:
            issues.append(Issue(prefix + ":config", "warning", "节点配置待同步", f"{node.name} 存在未同步配置"))
        if node.memory_percent >= cfg["memory_warn"]:
            issues.append(Issue(prefix + ":memory", "warning", "节点内存偏高", f"{node.name} 内存使用率 {node.memory_percent:.1f}%"))
    for client in snapshot.clients:
        key = f"source:{source_id}:client:{client.email}"
        if client.ip_count >= cfg["ip_warn"]:
            severity = "critical" if client.ip_count >= cfg["ip_critical"] else "warning"
            issues.append(Issue(key + ":ips", severity, "客户端来源 IP 异常", f"{client.email} 在 30 分钟内出现 {client.ip_count} 个来源 IP"))
        old = previous_clients.get(client.email)
        if old is not None and 60 <= elapsed <= 1800 and client.traffic_total >= old:
            normalized = (client.traffic_total - old) * 300 / elapsed
            if normalized >= cfg["traffic_warn"]:
                severity = "critical" if normalized >= cfg["traffic_critical"] else "warning"
                gib = normalized / 1024**3
                issues.append(Issue(key + ":traffic", severity, "客户端流量突增", f"{client.email} 折算 5 分钟流量为 {gib:.1f} GiB"))
    return issues


class Poller:
    def __init__(
        self,
        database_path: str,
        secret_box: SecretBox,
        allow_http: bool = False,
        *,
        geoip: GeoIPResolver | None = None,
        connection_retention_days: int = 7,
        connection_active_seconds: int = 30,
    ):
        self.database_path = database_path
        self.secret_box = secret_box
        self.allow_http = allow_http
        self.geoip = geoip
        self.connection_retention_days = max(1, min(connection_retention_days, 365))
        self.connection_active_seconds = max(10, min(connection_active_seconds, 300))
        self._lock = threading.Lock()

    def _config(self, db):
        return {
            "heartbeat": int(get_setting(db, "heartbeat_seconds", "180")),
            "memory_warn": int(get_setting(db, "memory_warn_percent", "90")),
            "ip_warn": int(get_setting(db, "ip_warn_count", "4")),
            "ip_critical": int(get_setting(db, "ip_critical_count", "8")),
            "traffic_warn": int(get_setting(db, "traffic_warn_bytes", str(5 * 1024**3))),
            "traffic_critical": int(get_setting(db, "traffic_critical_bytes", str(15 * 1024**3))),
            "repeat": int(get_setting(db, "repeat_alert_seconds", "21600")),
            "ip_window": int(get_setting(db, "ip_window_seconds", "1800")),
        }

    def poll_all(self) -> tuple[int, int]:
        if not self._lock.acquire(blocking=False):
            return 0, 0
        started = int(time.time())
        errors = 0
        try:
            refresh_geoip = getattr(self.geoip, "refresh_if_changed", None)
            if callable(refresh_geoip):
                refresh_geoip()
            with connect(self.database_path) as db:
                if not is_setup(db):
                    return 0, 0
                sources = db.execute("SELECT * FROM sources WHERE enabled=1 ORDER BY id").fetchall()
            for source in sources:
                try:
                    self.poll_source(int(source["id"]))
                except Exception:
                    errors += 1
            with connect(self.database_path) as db:
                db.execute(
                    "INSERT INTO poll_runs(started_at,finished_at,source_count,error_count) VALUES(?,?,?,?)",
                    (started, int(time.time()), len(sources), errors),
                )
            return len(sources), errors
        finally:
            self._lock.release()

    def poll_source(self, source_id: int) -> None:
        now = int(time.time())
        with connect(self.database_path) as db:
            source = db.execute("SELECT * FROM sources WHERE id=? AND enabled=1", (source_id,)).fetchone()
            if not source:
                return
            cfg = self._config(db)
            previous_clients = {row["email"]: int(row["up"] + row["down"]) for row in db.execute("SELECT email,up,down FROM clients WHERE source_id=?", (source_id,))}
            elapsed = now - int(source["last_checked"] or 0)
            token = self.secret_box.decrypt(source["api_token"])
        try:
            snapshot = XUIClient(source["base_url"], token, allow_http=self.allow_http).fetch_snapshot(
                source["name"], source["source_type"] == "cluster", now, cfg["ip_window"]
            )
        except (XUIError, ValueError) as exc:
            self._record_failure(source_id, str(exc), now, cfg["repeat"])
            raise
        issues = build_issues(source_id, snapshot, previous_clients, elapsed, now, cfg)
        self._persist(source_id, snapshot, issues, now, cfg["repeat"])

    def poll_online_all(self) -> tuple[int, int]:
        if not self._lock.acquire(blocking=False):
            return 0, 0
        errors = 0
        try:
            refresh_geoip = getattr(self.geoip, "refresh_if_changed", None)
            if callable(refresh_geoip):
                refresh_geoip()
            with connect(self.database_path) as db:
                if not is_setup(db):
                    return 0, 0
                sources = db.execute("SELECT * FROM sources WHERE enabled=1 ORDER BY id").fetchall()
            for source in sources:
                try:
                    now = int(time.time())
                    with connect(self.database_path) as db:
                        cfg = self._config(db)
                    token = self.secret_box.decrypt(source["api_token"])
                    presence = XUIClient(
                        source["base_url"], token, allow_http=self.allow_http
                    ).fetch_presence(
                        now=now,
                        ip_window_seconds=cfg["ip_window"],
                        active_seconds=self.connection_active_seconds,
                    )
                    self._persist_presence(
                        int(source["id"]),
                        presence.clients,
                        presence.connections,
                        now,
                    )
                except Exception:
                    errors += 1
            return len(sources), errors
        finally:
            self._lock.release()

    def _persist_online(self, source_id: int, clients) -> None:
        with connect(self.database_path) as db:
            self._update_online(db, source_id, clients)

    @staticmethod
    def _update_online(db, source_id: int, clients) -> None:
        db.execute("UPDATE clients SET online=0 WHERE source_id=?", (source_id,))
        db.executemany(
            "UPDATE clients SET online=?,last_online=? WHERE source_id=? AND email=?",
            [(int(client.online), client.last_online, source_id, client.email) for client in clients],
        )

    def _persist_presence(self, source_id: int, clients, connections, now: int) -> None:
        cutoff = now - self.connection_retention_days * 86400
        with connect(self.database_path) as db:
            self._update_online(db, source_id, clients)
            db.execute("UPDATE client_connections SET active=0 WHERE source_id=?", (source_id,))
            for connection in connections:
                address = ipaddress.ip_address(connection.ip_address)
                geo = self.geoip.lookup(connection.ip_address) if self.geoip is not None else None
                country_code = geo.country_code if geo else ""
                country_name = geo.country_name if geo else ""
                region = geo.region if geo else ""
                city = geo.city if geo else ""
                asn = geo.asn if geo else None
                as_org = geo.as_org if geo else ""
                db.execute(
                    "INSERT INTO client_connections("
                    "source_id,node_key,client_email,ip_hash,ip_ciphertext,ip_version,"
                    "country_code,country_name,region,city,asn,as_org,first_seen,last_seen,active"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(source_id,node_key,client_email,ip_hash) DO UPDATE SET "
                    "country_code=excluded.country_code,country_name=excluded.country_name,"
                    "region=excluded.region,city=excluded.city,asn=excluded.asn,as_org=excluded.as_org,"
                    "last_seen=MAX(client_connections.last_seen,excluded.last_seen),active=excluded.active",
                    (
                        source_id,
                        connection.node_key,
                        connection.email,
                        self.secret_box.fingerprint(connection.ip_address),
                        self.secret_box.encrypt(connection.ip_address),
                        address.version,
                        country_code,
                        country_name,
                        region,
                        city,
                        asn,
                        as_org,
                        connection.observed_at,
                        connection.observed_at,
                        int(connection.active),
                    ),
                )
            db.execute("DELETE FROM client_connections WHERE last_seen<?", (cutoff,))

    def _active(self, db, source_id: int):
        return {
            row["fingerprint"]: dict(row)
            for row in db.execute("SELECT * FROM alerts WHERE source_id=? AND active=1", (source_id,))
        }

    def _persist(self, source_id: int, snapshot: SourceSnapshot, issues: list[Issue], now: int, repeat: int):
        with connect(self.database_path) as db:
            previous = self._active(db, source_id)
            actions, active = evaluate_alert_actions(issues, previous, now, repeat)
            db.execute("DELETE FROM nodes WHERE source_id=?", (source_id,))
            db.executemany(
                "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(source_id, n.node_key, n.name, int(n.is_local), n.status, n.xray_state, n.panel_version, n.xray_version, n.cpu_percent, n.memory_percent, n.disk_percent, n.latency_ms, n.last_heartbeat, int(n.config_dirty), now) for n in snapshot.nodes],
            )
            db.execute("DELETE FROM clients WHERE source_id=?", (source_id,))
            db.executemany(
                "INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?)",
                [(source_id, c.email, int(c.enabled), int(c.online), c.up, c.down, c.ip_count, c.last_online, now) for c in snapshot.clients],
            )
            db.execute("UPDATE sources SET last_checked=?,last_error='' WHERE id=?", (now, source_id))
            self._save_alert_state(db, source_id, active, previous, now)
        self._notify(actions)
        self._mark_notified(actions, now)

    def _record_failure(self, source_id: int, message: str, now: int, repeat: int):
        issue = Issue(f"source:{source_id}:unreachable", "critical", "数据源连接失败", message[:240])
        with connect(self.database_path) as db:
            previous = self._active(db, source_id)
            actions, active = evaluate_alert_actions([issue], {k: v for k, v in previous.items() if k == issue.fingerprint}, now, repeat)
            db.execute("UPDATE sources SET last_checked=?,last_error=? WHERE id=?", (now, message[:240], source_id))
            self._save_alert_state(db, source_id, {**{k: v for k, v in previous.items() if k != issue.fingerprint}, **active}, previous, now)
        self._notify(actions)
        self._mark_notified(actions, now)

    def _save_alert_state(self, db, source_id, active, previous, now):
        for fingerprint, state in active.items():
            db.execute(
                "INSERT INTO alerts(fingerprint,source_id,severity,title,message,active,first_seen,last_seen,last_notified,resolved_at,occurrences) VALUES(?,?,?,?,?,1,?,?,?,?,1) "
                "ON CONFLICT(fingerprint) DO UPDATE SET severity=excluded.severity,title=excluded.title,message=excluded.message,active=1,last_seen=excluded.last_seen,resolved_at=NULL,occurrences=alerts.occurrences+1",
                (fingerprint, source_id, state["severity"], state["title"], state["message"], state["first_seen"], now, int(previous.get(fingerprint, {}).get("last_notified", 0)), None),
            )
        for fingerprint in set(previous) - set(active):
            db.execute("UPDATE alerts SET active=0,resolved_at=?,last_seen=? WHERE fingerprint=?", (now, now, fingerprint))

    def _notification_config(self):
        with connect(self.database_path) as db:
            values = {key: get_setting(db, key) for key in ("feishu_webhook", "feishu_secret", "feishu_keyword")}
        return {key: self.secret_box.decrypt(value) if key != "feishu_keyword" else value for key, value in values.items()}

    def _notify(self, actions: list[AlertAction]):
        if not actions:
            return
        cfg = self._notification_config()
        for kind in ("alert", "recovery"):
            selected = [a for a in actions if a.kind == kind]
            if not selected:
                continue
            level = "recovery" if kind == "recovery" else ("critical" if any(a.issue.severity == "critical" for a in selected) else "warning")
            title = f"{len(selected)} 项异常已恢复" if kind == "recovery" else f"检测到 {len(selected)} 项异常"
            lines = [f"{index}. {a.issue.title}：{a.issue.message}" for index, a in enumerate(selected[:20], 1)]
            send(cfg["feishu_webhook"], cfg["feishu_secret"], cfg["feishu_keyword"], title, level, "\n".join(lines))

    def _mark_notified(self, actions, now):
        if not actions:
            return
        with connect(self.database_path) as db:
            db.executemany("UPDATE alerts SET last_notified=? WHERE fingerprint=?", [(now, action.issue.fingerprint) for action in actions if action.kind == "alert"])


def run_scheduler(poller: Poller, interval_seconds: int, stop: threading.Event, online_interval_seconds: int = 30):
    if stop.wait(10):
        return
    next_full_poll = 0.0
    while not stop.is_set():
        now = time.monotonic()
        if now >= next_full_poll:
            poller.poll_all()
            next_full_poll = time.monotonic() + interval_seconds
        else:
            poller.poll_online_all()
        wait_seconds = min(online_interval_seconds, max(1.0, next_full_poll - time.monotonic()))
        stop.wait(wait_seconds)
