import base64
from io import BytesIO
import os
import re
import time

from app import create_app
from app.db import connect
from app.geoip import GeoIPResult
from app.models import ClientConnectionSnapshot, ClientSnapshot, NodeSnapshot, SourceSnapshot


def make_app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "START_SCHEDULER": False,
            "SECRET_KEY": "s" * 48,
            "ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "SETUP_TOKEN": "setup-token-123456",
            "DATABASE_PATH": str(tmp_path / "monitor.db"),
            "GEOIP_CITY_DB": str(tmp_path / "geoip" / "GeoLite2-City.mmdb"),
            "GEOIP_ASN_DB": str(tmp_path / "geoip" / "GeoLite2-ASN.mmdb"),
        }
    )


def test_first_start_exposes_health_and_setup_page(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()

    health = client.get("/healthz")
    setup = client.get("/setup")

    assert health.json == {"status": "ok", "configured": False}
    assert setup.status_code == 200
    assert "首次配置" in setup.text


def test_snapshot_persistence_stores_only_normalized_fields(tmp_path):
    app = make_app(tmp_path)
    now = int(time.time())
    with connect(app.config["DATABASE_PATH"]) as db:
        db.execute(
            "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
            ("test", "https://example.com/path", app.extensions["secret_box"].encrypt("token"), "cluster", now),
        )
    snapshot = SourceSnapshot(
        nodes=[NodeSnapshot("local", "test", True, "online", "running")],
        clients=[ClientSnapshot("primary", True, True, 10, 20, 1)],
    )

    app.extensions["poller"]._persist(1, snapshot, [], now, 3600)

    with connect(app.config["DATABASE_PATH"]) as db:
        assert db.execute("SELECT name FROM nodes").fetchone()[0] == "test"
        assert tuple(db.execute("SELECT email,up,down,ip_count FROM clients").fetchone()) == ("primary", 10, 20, 1)


def test_alert_state_can_be_written(tmp_path):
    app = make_app(tmp_path)
    now = int(time.time())
    with connect(app.config["DATABASE_PATH"]) as db:
        db.execute(
            "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
            ("test", "https://example.com/path", app.extensions["secret_box"].encrypt("token"), "cluster", now),
        )
        app.extensions["poller"]._save_alert_state(
            db,
            1,
            {"source:1:offline": {"severity": "critical", "title": "离线", "message": "test", "first_seen": now}},
            {},
            now,
        )
        assert db.execute("SELECT active FROM alerts").fetchone()[0] == 1


def test_first_run_setup_encrypts_secrets_and_opens_dashboard(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    snapshot = SourceSnapshot(
        nodes=[NodeSnapshot("local", "Primary Panel", True, "online", "running")],
        clients=[],
    )
    monkeypatch.setattr("app.views.XUIClient.fetch_snapshot", lambda *_args, **_kwargs: snapshot)
    monkeypatch.setattr("app.monitor.XUIClient.fetch_snapshot", lambda *_args, **_kwargs: snapshot)
    monkeypatch.setattr("app.views.send", lambda *_args, **_kwargs: None)
    client = app.test_client()
    setup_page = client.get("/setup").text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', setup_page).group(1)

    response = client.post(
        "/setup",
        data={
            "csrf_token": csrf,
            "setup_token": "setup-token-123456",
            "username": "admin",
            "password": "correct-horse-battery",
            "password_confirm": "correct-horse-battery",
            "feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/test",
            "feishu_secret": "signing-secret",
            "feishu_keyword": "告警：",
            "source_name": "Primary Panel",
            "source_type": "cluster",
            "base_url": "https://panel.example.com/custom",
            "api_token": "full-admin-token",
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")
    with connect(app.config["DATABASE_PATH"]) as db:
        source = db.execute("SELECT api_token FROM sources").fetchone()[0]
        secret = db.execute("SELECT value FROM settings WHERE key='feishu_secret'").fetchone()[0]
        assert "full-admin-token" not in source
        assert "signing-secret" not in secret
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    dashboard = client.get("/")
    assert '<meta http-equiv="refresh" content="30">' in dashboard.text


def test_failed_setup_is_explicit_and_preserves_submitted_fields_without_caching(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    monkeypatch.setattr(
        "app.views.XUIClient.fetch_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("测试连接失败")),
    )
    client = app.test_client()
    setup_page = client.get("/setup").text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', setup_page).group(1)

    response = client.post(
        "/setup",
        data={
            "csrf_token": csrf,
            "setup_token": "setup-token-123456",
            "username": "admin-user",
            "password": "correct-horse-battery",
            "password_confirm": "correct-horse-battery",
            "feishu_webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/secret-hook-id",
            "feishu_secret": "signing-secret",
            "feishu_keyword": "监控告警：",
            "source_name": "Backup Panel",
            "source_type": "standalone",
            "base_url": "https://panel.example.com/custom",
            "api_token": "full-admin-token",
        },
    )

    assert response.status_code == 422
    assert "配置未保存" in response.text
    assert "测试连接失败" in response.text
    assert 'value="admin-user"' in response.text
    assert 'value="Backup Panel"' in response.text
    assert 'value="https://panel.example.com/custom"' in response.text
    assert '<option value="standalone" selected>' in response.text
    assert 'value="setup-token-123456"' in response.text
    assert response.text.count('value="correct-horse-battery"') == 2
    assert 'value="https://open.feishu.cn/open-apis/bot/v2/hook/secret-hook-id"' in response.text
    assert 'value="signing-secret"' in response.text
    assert 'value="full-admin-token"' in response.text
    assert response.headers["Cache-Control"] == "no-store"
    with connect(app.config["DATABASE_PATH"]) as db:
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0


def test_connections_page_requires_login_and_decrypts_ip_only_for_admin(tmp_path):
    app = make_app(tmp_path)
    now = int(time.time())

    class FakeGeoIP:
        configured = True

        def lookup(self, _ip):
            return GeoIPResult("US", "美国", "California", "Los Angeles", 64500, "Example Network")

    app.extensions["poller"].geoip = FakeGeoIP()
    with connect(app.config["DATABASE_PATH"]) as db:
        user_id = db.execute(
            "INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
            ("admin", "unused", now),
        ).lastrowid
        db.execute(
            "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
            ("Primary Panel", "https://example.com", app.extensions["secret_box"].encrypt("token"), "cluster", now),
        )
        db.execute(
            "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, "node-guid", "US-01", 0, "online", "running", "", "", 0, 0, 0, 0, now, 0, now),
        )
    app.extensions["poller"]._persist_presence(
        1,
        [],
        [ClientConnectionSnapshot("node-guid", "primary", "203.0.113.9", now, True)],
        now,
    )

    client = app.test_client()
    anonymous = client.get("/connections")
    assert anonymous.status_code == 302
    assert anonymous.headers["Location"].endswith("/login")

    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
    response = client.get("/connections")

    assert response.status_code == 200
    assert "实时接入" in response.text
    assert "203.0.113.9" in response.text
    assert "Los Angeles" in response.text
    assert "US-01" in response.text
    assert "AS64500" in response.text
    assert response.headers["Cache-Control"] == "no-store"


def test_geoip_admin_requires_login_and_manages_upload_and_rollback(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    now = int(time.time())
    with connect(app.config["DATABASE_PATH"]) as db:
        user_id = db.execute(
            "INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
            ("admin", "unused", now),
        ).lastrowid

    client = app.test_client()
    anonymous = client.get("/geoip")
    assert anonymous.status_code == 302
    assert anonymous.headers["Location"].endswith("/login")

    calls = []
    manager = app.extensions["geoip_manager"]
    monkeypatch.setattr(manager, "install", lambda kind, upload, max_bytes: calls.append(("install", kind, upload.filename, max_bytes)))
    monkeypatch.setattr(manager, "rollback", lambda kind: calls.append(("rollback", kind)))

    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id
    page = client.get("/geoip")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    uploaded = client.post(
        "/geoip/city/upload",
        data={
            "csrf_token": csrf,
            "database": (BytesIO(b"fake-mmdb"), "GeoLite2-City.mmdb"),
        },
        content_type="multipart/form-data",
    )
    rolled_back = client.post("/geoip/city/rollback", data={"csrf_token": csrf})

    assert page.status_code == 200
    assert "IP 数据库" in page.text
    assert page.headers["Cache-Control"] == "no-store"
    assert uploaded.status_code == 302
    assert rolled_back.status_code == 302
    assert calls == [
        ("install", "city", "GeoLite2-City.mmdb", app.config["GEOIP_UPLOAD_MAX_BYTES"]),
        ("rollback", "city"),
    ]


def test_geoip_admin_rejects_unknown_kind_and_missing_csrf(tmp_path):
    app = make_app(tmp_path)
    now = int(time.time())
    with connect(app.config["DATABASE_PATH"]) as db:
        user_id = db.execute(
            "INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
            ("admin", "unused", now),
        ).lastrowid
    client = app.test_client()
    with client.session_transaction() as browser_session:
        browser_session["user_id"] = user_id

    missing_csrf = client.post(
        "/geoip/city/upload",
        data={"database": (BytesIO(b"fake-mmdb"), "GeoLite2-City.mmdb")},
        content_type="multipart/form-data",
    )
    unknown_kind = client.post(
        "/geoip/country/upload",
        data={"csrf_token": client.get("/geoip").text.split('name="csrf_token" value="', 1)[1].split('"', 1)[0]},
    )

    assert missing_csrf.status_code == 400
    assert unknown_kind.status_code == 404
