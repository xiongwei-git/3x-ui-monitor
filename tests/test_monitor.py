import base64
import os
import time

from app import create_app
from app.db import connect
from app.geoip import GeoIPResult
from app.models import ClientConnectionSnapshot, ClientSnapshot, PresenceSnapshot
from app.monitor import Issue, evaluate_alert_actions


def test_alerts_are_deduplicated_and_recover():
    issue = Issue("node:7:offline", "critical", "节点离线", "US-01")
    actions, active = evaluate_alert_actions([issue], {}, now=1000, repeat_seconds=3600)
    assert [action.kind for action in actions] == ["alert"]

    actions, active = evaluate_alert_actions([issue], active, now=1300, repeat_seconds=3600)
    assert actions == []

    actions, active = evaluate_alert_actions([], active, now=1600, repeat_seconds=3600)
    assert [action.kind for action in actions] == ["recovery"]
    assert active == {}


def test_fast_online_refresh_does_not_change_traffic_or_ip_baseline(tmp_path):
    database = tmp_path / "monitor.db"
    app = create_app(
        {
            "TESTING": True,
            "START_SCHEDULER": False,
            "SECRET_KEY": "s" * 48,
            "ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "SETUP_TOKEN": "setup-token-123456",
            "DATABASE_PATH": str(database),
        }
    )
    now = int(time.time())
    with connect(str(database)) as db:
        db.execute(
            "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
            ("test", "https://example.com", app.extensions["secret_box"].encrypt("token"), "cluster", now),
        )
        db.executemany(
            "INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (1, "America-2", 1, 0, 100, 200, 3, 10, now - 300),
                (1, "super", 1, 1, 400, 500, 2, 20, now - 300),
            ],
        )

    app.extensions["poller"]._persist_online(
        1,
        [
            ClientSnapshot("America-2", True, True, 999, 999, 0, now),
            ClientSnapshot("super", True, False, 999, 999, 0, 20),
        ],
    )

    with connect(str(database)) as db:
        america = db.execute("SELECT online,up,down,ip_count,last_online FROM clients WHERE email='America-2'").fetchone()
        super_client = db.execute("SELECT online,up,down,ip_count,last_online FROM clients WHERE email='super'").fetchone()
    assert tuple(america) == (1, 100, 200, 3, now)
    assert tuple(super_client) == (0, 400, 500, 2, 20)


def test_connection_observations_are_encrypted_deduplicated_and_expire(tmp_path):
    database = tmp_path / "monitor.db"
    app = create_app(
        {
            "TESTING": True,
            "START_SCHEDULER": False,
            "SECRET_KEY": "s" * 48,
            "ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "SETUP_TOKEN": "setup-token-123456",
            "DATABASE_PATH": str(database),
            "CONNECTION_RETENTION_DAYS": 7,
        }
    )
    now = int(time.time())

    class FakeGeoIP:
        configured = True

        def lookup(self, _ip):
            return GeoIPResult("US", "美国", "California", "Los Angeles", 64500, "Example Network")

    app.extensions["poller"].geoip = FakeGeoIP()
    with connect(str(database)) as db:
        db.execute(
            "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
            ("test", "https://example.com", app.extensions["secret_box"].encrypt("token"), "cluster", now),
        )
        db.execute(
            "INSERT INTO client_connections(source_id,node_key,client_email,ip_hash,ip_ciphertext,ip_version,"
            "country_code,country_name,region,city,asn,as_org,first_seen,last_seen,active) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, "old-node", "old", "old-hash", app.extensions["secret_box"].encrypt("198.51.100.1"), 4,
             "", "", "", "", None, "", now - 8 * 86400, now - 8 * 86400, 0),
        )

    observation = ClientConnectionSnapshot("node-guid", "primary", "203.0.113.9", now - 3, True)
    app.extensions["poller"]._persist_presence(1, [], [observation], now)
    app.extensions["poller"]._persist_presence(
        1,
        [],
        [ClientConnectionSnapshot("node-guid", "primary", "203.0.113.9", now, True)],
        now,
    )

    with connect(str(database)) as db:
        rows = db.execute("SELECT * FROM client_connections").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert "203.0.113.9" not in row["ip_ciphertext"]
    assert app.extensions["secret_box"].decrypt(row["ip_ciphertext"]) == "203.0.113.9"
    assert row["ip_hash"] == app.extensions["secret_box"].fingerprint("203.0.113.9")
    assert row["last_seen"] == now
    assert row["active"] == 1
    assert row["city"] == "Los Angeles"
    assert row["asn"] == 64500


def test_fast_poll_fetches_and_persists_presence(tmp_path, monkeypatch):
    database = tmp_path / "monitor.db"
    app = create_app(
        {
            "TESTING": True,
            "START_SCHEDULER": False,
            "SECRET_KEY": "s" * 48,
            "ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
            "SETUP_TOKEN": "setup-token-123456",
            "DATABASE_PATH": str(database),
        }
    )
    now = int(time.time())
    with connect(str(database)) as db:
        db.execute(
            "INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
            ("admin", "unused", now),
        )
        db.execute(
            "INSERT INTO sources(name,base_url,api_token,source_type,created_at) VALUES(?,?,?,?,?)",
            ("test", "https://example.com", app.extensions["secret_box"].encrypt("token"), "cluster", now),
        )
        db.execute(
            "INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?)",
            (1, "primary", 1, 0, 10, 20, 0, 0, now),
        )
    monkeypatch.setattr(
        "app.monitor.XUIClient.fetch_presence",
        lambda *_args, **_kwargs: PresenceSnapshot(
            [ClientSnapshot("primary", True, True, 0, 0, 0, now)],
            [ClientConnectionSnapshot("node-guid", "primary", "203.0.113.9", now, True)],
        ),
    )

    assert app.extensions["poller"].poll_online_all() == (1, 0)

    with connect(str(database)) as db:
        assert db.execute("SELECT online FROM clients WHERE email='primary'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM client_connections").fetchone()[0] == 1
