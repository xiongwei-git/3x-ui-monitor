from __future__ import annotations

import hmac
import re
import secrets
import time
from functools import wraps

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import get_db, get_setting, is_setup, set_setting
from .geoip import GeoIPManagementError
from .notifier import NotifyError, send, validate_webhook
from .xui import XUIClient, XUIError, full_ip, validate_base_url


bp = Blueprint("web", __name__)
USERNAME = re.compile(r"^[A-Za-z0-9_.-]{3,40}$")
LOGIN_ATTEMPTS: dict[str, list[int]] = {}


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@bp.app_context_processor
def inject_helpers():
    return {"csrf_token": csrf_token, "human_bytes": human_bytes, "format_time": format_time}


@bp.before_app_request
def protect_routes():
    endpoint = request.endpoint or ""
    if endpoint in {"web.health", "static"}:
        return None
    configured = is_setup(get_db())
    if not configured and endpoint != "web.setup":
        return redirect(url_for("web.setup"))
    if configured and endpoint == "web.setup":
        return redirect(url_for("web.dashboard"))
    if configured and endpoint not in {"web.login", "web.health"} and "user_id" not in session:
        return redirect(url_for("web.login"))
    if request.method == "POST":
        if endpoint == "web.upload_geoip":
            request.max_content_length = current_app.config["GEOIP_UPLOAD_MAX_BYTES"] + 1024 * 1024
        supplied = request.form.get("csrf_token", "")
        expected = session.get("csrf", "")
        if not supplied or not expected or not hmac.compare_digest(supplied, expected):
            abort(400)
    return None


def rate_limited(key: str, limit: int = 6, window: int = 900) -> bool:
    now = int(time.time())
    attempts = [value for value in LOGIN_ATTEMPTS.get(key, []) if now - value < window]
    LOGIN_ATTEMPTS[key] = attempts
    return len(attempts) >= limit


def record_attempt(key: str):
    LOGIN_ATTEMPTS.setdefault(key, []).append(int(time.time()))


def human_bytes(value):
    size = float(value or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024


def format_time(value):
    if not value:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(value)))


def validate_setup_fields(form):
    username = form.get("username", "").strip()
    password = form.get("password", "")
    if not USERNAME.fullmatch(username):
        raise ValueError("管理员账号需为 3-40 位字母、数字或 ._- 字符")
    if len(password) < 12:
        raise ValueError("管理员密码至少需要 12 位")
    if password != form.get("password_confirm", ""):
        raise ValueError("两次输入的管理员密码不一致")
    webhook = validate_webhook(form.get("feishu_webhook", ""))
    secret = form.get("feishu_secret", "").strip()
    keyword = " ".join(form.get("feishu_keyword", "").split())[:80]
    if not secret or not keyword:
        raise ValueError("飞书签名密钥和关键词不能为空")
    name = " ".join(form.get("source_name", "").split())[:80]
    if not name:
        raise ValueError("数据源名称不能为空")
    base_url = validate_base_url(form.get("base_url", ""), current_app.config["ALLOW_HTTP"])
    token = form.get("api_token", "").strip()
    if not token:
        raise ValueError("API Token 不能为空")
    return username, password, webhook, secret, keyword, name, base_url, token


def safe_setup_values(form):
    source_type = "standalone" if form.get("source_type") == "standalone" else "cluster"
    return {
        "setup_token": form.get("setup_token", "")[:4096],
        "username": form.get("username", "").strip()[:40],
        "password": form.get("password", "")[:4096],
        "password_confirm": form.get("password_confirm", "")[:4096],
        "feishu_webhook": form.get("feishu_webhook", "").strip()[:2048],
        "feishu_secret": form.get("feishu_secret", "")[:4096],
        "feishu_keyword": " ".join(form.get("feishu_keyword", "").split())[:80],
        "source_name": " ".join(form.get("source_name", "").split())[:80],
        "source_type": source_type,
        "base_url": form.get("base_url", "").strip()[:2048],
        "api_token": form.get("api_token", "")[:4096],
    }


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    form_data = {
        "setup_token": "",
        "username": "",
        "password": "",
        "password_confirm": "",
        "feishu_webhook": "",
        "feishu_secret": "",
        "feishu_keyword": "吹哨人告警：",
        "source_name": "新加坡主面板",
        "source_type": "cluster",
        "base_url": "",
        "api_token": "",
    }
    if request.method == "POST":
        form_data = safe_setup_values(request.form)
        key = request.remote_addr or "unknown"
        if rate_limited("setup:" + key):
            abort(429)
        if not hmac.compare_digest(request.form.get("setup_token", ""), current_app.config["SETUP_TOKEN"]):
            record_attempt("setup:" + key)
            return render_template("setup.html", setup_error="安装码不正确", form_data=form_data), 422
        LOGIN_ATTEMPTS.pop("setup:" + key, None)
        try:
            fields = validate_setup_fields(request.form)
            username, password, webhook, secret, keyword, name, base_url, token = fields
            source_type = "cluster" if request.form.get("source_type") == "cluster" else "standalone"
            now = int(time.time())
            snapshot = XUIClient(base_url, token, allow_http=current_app.config["ALLOW_HTTP"]).fetch_snapshot(name, source_type == "cluster", now, 1800)
            send(webhook, secret, keyword, "首次配置测试", "test", f"已成功连接 {name}，发现 {len(snapshot.nodes)} 个节点。")
            box = current_app.extensions["secret_box"]
            db = get_db()
            db.execute("BEGIN IMMEDIATE")
            if is_setup(db):
                raise ValueError("系统已经完成初始化")
            cursor = db.execute("INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)", (username, generate_password_hash(password), now))
            db.execute(
                "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
                (name, base_url, box.encrypt(token), source_type, now),
            )
            set_setting(db, "feishu_webhook", box.encrypt(webhook), True)
            set_setting(db, "feishu_secret", box.encrypt(secret), True)
            set_setting(db, "feishu_keyword", keyword)
            for setting_key, value in {
                "heartbeat_seconds": "180", "memory_warn_percent": "90", "ip_window_seconds": "1800",
                "ip_warn_count": "4", "ip_critical_count": "8", "traffic_warn_bytes": str(5 * 1024**3),
                "traffic_critical_bytes": str(15 * 1024**3), "repeat_alert_seconds": "21600",
            }.items():
                set_setting(db, setting_key, value)
            db.commit()
            session.clear()
            session["user_id"] = cursor.lastrowid
            session["csrf"] = secrets.token_urlsafe(32)
            current_app.extensions["poller"].poll_all()
            return redirect(url_for("web.dashboard"))
        except (ValueError, XUIError, NotifyError) as exc:
            get_db().rollback()
            message = str(exc)[:240]
            current_app.logger.warning("Initial setup rejected (%s): %s", type(exc).__name__, message)
            return render_template("setup.html", setup_error=message, form_data=form_data), 422
    return render_template("setup.html", setup_error=None, form_data=form_data)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        key = "login:" + (request.remote_addr or "unknown")
        if rate_limited(key):
            abort(429)
        record_attempt(key)
        row = get_db().execute("SELECT * FROM users WHERE username=?", (request.form.get("username", ""),)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            session.clear()
            session["user_id"] = row["id"]
            session["csrf"] = secrets.token_urlsafe(32)
            LOGIN_ATTEMPTS.pop(key, None)
            return redirect(url_for("web.dashboard"))
        flash("账号或密码错误", "error")
    return render_template("login.html")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("web.login"))


@bp.get("/")
def dashboard():
    db = get_db()
    summary = {
        "sources": db.execute("SELECT COUNT(*) FROM sources WHERE enabled=1").fetchone()[0],
        "nodes": db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
        "online_nodes": db.execute("SELECT COUNT(*) FROM nodes WHERE status='online' AND xray_state='running'").fetchone()[0],
        "clients": db.execute("SELECT COUNT(*) FROM clients WHERE enabled=1").fetchone()[0],
        "online_clients": db.execute("SELECT COUNT(*) FROM clients WHERE online=1").fetchone()[0],
        "alerts": db.execute("SELECT COUNT(*) FROM alerts WHERE active=1").fetchone()[0],
    }
    sources = db.execute("SELECT * FROM sources ORDER BY name").fetchall()
    nodes = db.execute("SELECT nodes.*,sources.name AS source_name FROM nodes JOIN sources ON sources.id=nodes.source_id ORDER BY nodes.status!='online',nodes.name").fetchall()
    clients = db.execute("SELECT clients.*,sources.name AS source_name FROM clients JOIN sources ON sources.id=clients.source_id ORDER BY clients.online DESC,(clients.up+clients.down) DESC LIMIT 200").fetchall()
    alerts = db.execute("SELECT alerts.*,sources.name AS source_name FROM alerts JOIN sources ON sources.id=alerts.source_id WHERE active=1 ORDER BY severity='critical' DESC,last_seen DESC").fetchall()
    last_run = db.execute("SELECT * FROM poll_runs ORDER BY id DESC LIMIT 1").fetchone()
    return render_template("dashboard.html", summary=summary, sources=sources, nodes=nodes, clients=clients, alerts=alerts, last_run=last_run)


@bp.get("/connections")
def connections():
    db = get_db()
    status = request.args.get("status", "active")
    if status not in {"active", "all"}:
        status = "active"
    node_token = request.args.get("node", "").strip()[:140]
    query = " ".join(request.args.get("q", "").split())[:120]
    conditions = []
    params: list[object] = []
    if status == "active":
        conditions.append("connections.active=1")
    selected_source_id = None
    selected_node_key = ""
    if ":" in node_token:
        raw_source_id, selected_node_key = node_token.split(":", 1)
        if raw_source_id.isdigit() and selected_node_key:
            selected_source_id = int(raw_source_id)
            conditions.append("connections.source_id=? AND connections.node_key=?")
            params.extend([selected_source_id, selected_node_key])
        else:
            node_token = ""
            selected_node_key = ""
    if query:
        normalized_ip = full_ip(query)
        if normalized_ip:
            conditions.append("connections.ip_hash=?")
            params.append(current_app.extensions["secret_box"].fingerprint(normalized_ip))
        else:
            pattern = f"%{query}%"
            conditions.append(
                "(connections.client_email LIKE ? OR connections.country_name LIKE ? "
                "OR connections.region LIKE ? OR connections.city LIKE ? "
                "OR connections.as_org LIKE ? OR CAST(connections.asn AS TEXT) LIKE ?)"
            )
            params.extend([pattern] * 6)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    rows = db.execute(
        "SELECT connections.*,sources.name AS source_name,nodes.name AS node_name "
        "FROM client_connections AS connections "
        "JOIN sources ON sources.id=connections.source_id "
        "LEFT JOIN nodes ON nodes.source_id=connections.source_id AND nodes.node_key=connections.node_key"
        + where
        + " ORDER BY connections.active DESC,connections.last_seen DESC LIMIT 500",
        params,
    ).fetchall()
    box = current_app.extensions["secret_box"]
    connections_view = []
    for row in rows:
        item = dict(row)
        try:
            item["ip_address"] = box.decrypt(item.pop("ip_ciphertext"))
        except ValueError:
            item["ip_address"] = "无法解密"
        item["node_label"] = item["node_name"] or item["source_name"]
        item["location"] = " · ".join(
            value for value in (item["country_name"], item["region"], item["city"]) if value
        )
        connections_view.append(item)
    summary_row = db.execute(
        "SELECT COUNT(*) AS active_connections,"
        "COUNT(DISTINCT client_email) AS active_clients,"
        "COUNT(DISTINCT ip_hash) AS active_ips,"
        "COUNT(DISTINCT CAST(source_id AS TEXT)||':'||node_key) AS active_nodes "
        "FROM client_connections WHERE active=1"
    ).fetchone()
    node_options = db.execute(
        "SELECT DISTINCT connections.source_id,connections.node_key,"
        "COALESCE(nodes.name,sources.name) AS node_name,sources.name AS source_name "
        "FROM client_connections AS connections "
        "JOIN sources ON sources.id=connections.source_id "
        "LEFT JOIN nodes ON nodes.source_id=connections.source_id AND nodes.node_key=connections.node_key "
        "ORDER BY node_name"
    ).fetchall()
    last_seen = db.execute("SELECT MAX(last_seen) FROM client_connections").fetchone()[0] or 0
    return render_template(
        "connections.html",
        connections=connections_view,
        summary=dict(summary_row),
        node_options=node_options,
        selected_status=status,
        selected_node=node_token,
        query=query,
        last_seen=last_seen,
        refresh_seconds=current_app.config["ONLINE_POLL_INTERVAL_SECONDS"],
        retention_days=current_app.config["CONNECTION_RETENTION_DAYS"],
        geoip_status=current_app.extensions["geoip"].status,
    )


@bp.post("/refresh")
def refresh():
    count, errors = current_app.extensions["poller"].poll_all()
    flash(f"已检查 {count} 个数据源，{errors} 个失败", "error" if errors else "success")
    return redirect(url_for("web.dashboard"))


@bp.get("/geoip")
def geoip_admin():
    manager = current_app.extensions["geoip_manager"]
    return render_template(
        "geoip.html",
        databases=manager.describe_all(),
        upload_max_bytes=current_app.config["GEOIP_UPLOAD_MAX_BYTES"],
    )


@bp.post("/geoip/<kind>/upload")
def upload_geoip(kind):
    if kind not in {"city", "asn"}:
        abort(404)
    try:
        upload = request.files.get("database")
        if upload is None:
            raise GeoIPManagementError("请选择要上传的 MMDB 数据库")
        current_app.extensions["geoip_manager"].install(
            kind,
            upload,
            max_bytes=current_app.config["GEOIP_UPLOAD_MAX_BYTES"],
        )
        flash("IP 数据库已验证、保存并热加载", "success")
    except GeoIPManagementError as exc:
        flash(str(exc), "error")
    return redirect(url_for("web.geoip_admin"))


@bp.post("/geoip/<kind>/rollback")
def rollback_geoip(kind):
    if kind not in {"city", "asn"}:
        abort(404)
    try:
        current_app.extensions["geoip_manager"].rollback(kind)
        flash("已回滚并热加载上一版本数据库", "success")
    except GeoIPManagementError as exc:
        flash(str(exc), "error")
    return redirect(url_for("web.geoip_admin"))


@bp.route("/settings", methods=["GET"])
def settings():
    db = get_db()
    sources = db.execute("SELECT * FROM sources ORDER BY name").fetchall()
    return render_template("settings.html", sources=sources, keyword=get_setting(db, "feishu_keyword", ""))


@bp.post("/settings/sources")
def add_source():
    try:
        name = " ".join(request.form.get("name", "").split())[:80]
        if not name:
            raise ValueError("数据源名称不能为空")
        base_url = validate_base_url(request.form.get("base_url", ""), current_app.config["ALLOW_HTTP"])
        token = request.form.get("api_token", "").strip()
        source_type = "cluster" if request.form.get("source_type") == "cluster" else "standalone"
        now = int(time.time())
        XUIClient(base_url, token, allow_http=current_app.config["ALLOW_HTTP"]).fetch_snapshot(name, source_type == "cluster", now, 1800)
        get_db().execute(
            "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
            (name, base_url, current_app.extensions["secret_box"].encrypt(token), source_type, now),
        )
        get_db().commit()
        current_app.extensions["poller"].poll_all()
        flash("数据源已添加", "success")
    except Exception as exc:
        get_db().rollback()
        flash(str(exc)[:240], "error")
    return redirect(url_for("web.settings"))


@bp.post("/settings/sources/<int:source_id>/toggle")
def toggle_source(source_id):
    get_db().execute("UPDATE sources SET enabled=CASE enabled WHEN 1 THEN 0 ELSE 1 END WHERE id=?", (source_id,))
    get_db().commit()
    return redirect(url_for("web.settings"))


@bp.route("/settings/sources/<int:source_id>/delete", methods=["GET", "POST"])
def delete_source(source_id):
    source = get_db().execute("SELECT id,name,base_url FROM sources WHERE id=?", (source_id,)).fetchone()
    if not source:
        abort(404)
    if request.method == "POST":
        get_db().execute("DELETE FROM sources WHERE id=?", (source_id,))
        get_db().commit()
        flash("数据源已删除", "success")
        return redirect(url_for("web.settings"))
    return render_template("confirm_delete.html", source=source)


@bp.post("/settings/feishu")
def update_feishu():
    try:
        webhook = validate_webhook(request.form.get("webhook", ""))
        secret = request.form.get("secret", "").strip()
        keyword = " ".join(request.form.get("keyword", "").split())[:80]
        send(webhook, secret, keyword, "通知配置测试", "test", "3x-ui 异常监控通知配置已更新。")
        box = current_app.extensions["secret_box"]
        set_setting(get_db(), "feishu_webhook", box.encrypt(webhook), True)
        set_setting(get_db(), "feishu_secret", box.encrypt(secret), True)
        set_setting(get_db(), "feishu_keyword", keyword)
        get_db().commit()
        flash("飞书配置已更新并测试成功", "success")
    except Exception as exc:
        flash(str(exc)[:240], "error")
    return redirect(url_for("web.settings"))


@bp.get("/alerts")
def alerts():
    rows = get_db().execute("SELECT alerts.*,sources.name AS source_name FROM alerts JOIN sources ON sources.id=alerts.source_id ORDER BY active DESC,last_seen DESC LIMIT 500").fetchall()
    return render_template("alerts.html", alerts=rows)


@bp.get("/healthz")
def health():
    return ({"status": "ok", "configured": is_setup(get_db())}, 200)
