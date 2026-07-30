import os
import threading

from flask import Flask, request

from .crypto import SecretBox
from .db import close_db, init_database
from .geoip import GeoIPDatabaseManager, GeoIPResolver
from .monitor import Poller, run_scheduler
from .views import bp


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("APP_SECRET", ""),
        ENCRYPTION_KEY=os.environ.get("APP_ENCRYPTION_KEY", ""),
        SETUP_TOKEN=os.environ.get("APP_SETUP_TOKEN", ""),
        DATABASE_PATH=os.environ.get("DATABASE_PATH", "/data/monitor.db"),
        POLL_INTERVAL_SECONDS=int(os.environ.get("POLL_INTERVAL_SECONDS", "300")),
        ONLINE_POLL_INTERVAL_SECONDS=int(os.environ.get("ONLINE_POLL_INTERVAL_SECONDS", "10")),
        CONNECTION_RETENTION_DAYS=int(os.environ.get("CONNECTION_RETENTION_DAYS", "7")),
        CONNECTION_ACTIVE_SECONDS=int(os.environ.get("CONNECTION_ACTIVE_SECONDS", "30")),
        GEOIP_CITY_DB=os.environ.get("GEOIP_CITY_DB", "/geoip/GeoLite2-City.mmdb"),
        GEOIP_ASN_DB=os.environ.get("GEOIP_ASN_DB", "/geoip/GeoLite2-ASN.mmdb"),
        GEOIP_UPLOAD_MAX_BYTES=int(os.environ.get("GEOIP_UPLOAD_MAX_BYTES", str(128 * 1024**2))),
        ALLOW_HTTP=os.environ.get("ALLOW_HTTP", "false").lower() == "true",
        START_SCHEDULER=os.environ.get("START_SCHEDULER", "true").lower() == "true",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    if not app.config["SECRET_KEY"] or len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError("APP_SECRET must contain at least 32 characters")
    if not app.config["SETUP_TOKEN"] or len(app.config["SETUP_TOKEN"]) < 12:
        raise RuntimeError("APP_SETUP_TOKEN must contain at least 12 characters")
    secret_box = SecretBox(app.config["ENCRYPTION_KEY"])
    geoip = GeoIPResolver(app.config["GEOIP_CITY_DB"], app.config["GEOIP_ASN_DB"])
    init_database(app.config["DATABASE_PATH"])
    app.extensions["secret_box"] = secret_box
    app.extensions["geoip"] = geoip
    app.extensions["geoip_manager"] = GeoIPDatabaseManager(geoip)
    app.extensions["poller"] = Poller(
        app.config["DATABASE_PATH"],
        secret_box,
        app.config["ALLOW_HTTP"],
        geoip=geoip,
        connection_retention_days=app.config["CONNECTION_RETENTION_DAYS"],
        connection_active_seconds=app.config["CONNECTION_ACTIVE_SECONDS"],
    )
    app.register_blueprint(bp)
    app.teardown_appcontext(close_db)

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; img-src 'self' data:; script-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.endpoint in {"web.setup", "web.connections", "web.geoip_admin"}:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

    if app.config["START_SCHEDULER"] and not app.config.get("TESTING"):
        stop = threading.Event()
        thread = threading.Thread(
            target=run_scheduler,
            args=(app.extensions["poller"], app.config["POLL_INTERVAL_SECONDS"], stop, app.config["ONLINE_POLL_INTERVAL_SECONDS"]),
            name="3xui-monitor-scheduler",
            daemon=True,
        )
        thread.start()
        app.extensions["scheduler_stop"] = stop
    return app
