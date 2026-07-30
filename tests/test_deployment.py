import base64
import os
from pathlib import Path
import subprocess
import tarfile


ROOT = Path(__file__).resolve().parents[1]


def test_compose_defaults_to_loopback_and_keeps_container_hardened():
    compose = (ROOT / "compose.yaml").read_text()

    assert "${BIND_ADDRESS:-127.0.0.1}:${WEB_PORT:-18088}:8080" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "max-size: \"10m\"" in compose
    assert "geoip-data:/geoip" in compose
    assert "geoip-data:" in compose


def test_caddy_overlay_provides_automatic_https():
    overlay = (ROOT / "compose.caddy.yaml").read_text()
    caddyfile = (ROOT / "Caddyfile").read_text()

    assert '"80:80"' in overlay
    assert '"443:443"' in overlay
    assert "caddy-data:/data" in overlay
    assert "{$MONITOR_DOMAIN}" in caddyfile
    assert "reverse_proxy monitor:8080" in caddyfile


def test_release_bundle_contains_deployment_files_but_no_runtime_secrets(tmp_path):
    bundle = tmp_path / "ThreeXUIMonitor-docker.tar.gz"
    subprocess.run(["sh", str(ROOT / "scripts/package.sh"), str(bundle)], cwd=ROOT, check=True)

    with tarfile.open(bundle) as archive:
        names = set(archive.getnames())

    assert "ThreeXUIMonitor/.env.example" in names
    assert "ThreeXUIMonitor/compose.yaml" in names
    assert "ThreeXUIMonitor/compose.caddy.yaml" in names
    assert "ThreeXUIMonitor/compose.geoip.yaml" in names
    assert "ThreeXUIMonitor/.geoip.env.example" in names
    assert "ThreeXUIMonitor/LICENSE" in names
    assert "ThreeXUIMonitor/scripts/deploy.sh" in names
    assert "ThreeXUIMonitor/.env" not in names
    assert "ThreeXUIMonitor/.geoip.env" not in names
    assert not any(name.endswith((".db", ".db-wal", ".db-shm", ".mmdb")) for name in names)


def test_geoip_updater_overlay_uses_official_image_and_isolates_credentials():
    overlay = (ROOT / "compose.geoip.yaml").read_text()

    assert "ghcr.io/maxmind/geoipupdate:" in overlay
    assert ".geoip.env" in overlay
    assert "GeoLite2-City GeoLite2-ASN" in overlay
    assert "geoip-data:/usr/share/GeoIP" in overlay


def test_deploy_script_generates_protected_valid_environment(tmp_path):
    bundle = tmp_path / "bundle.tar.gz"
    subprocess.run(["sh", str(ROOT / "scripts/package.sh"), str(bundle)], cwd=ROOT, check=True)
    with tarfile.open(bundle) as archive:
        archive.extractall(tmp_path, filter="data")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text("#!/bin/sh\nexit 0\n")
    fake_docker.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    project = tmp_path / "ThreeXUIMonitor"

    subprocess.run(
        ["sh", "scripts/deploy.sh", "--domain", "monitor.example.com", "--port", "19000"],
        cwd=project,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    env_file = project / ".env"
    values = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
    assert env_file.stat().st_mode & 0o077 == 0
    assert len(values["APP_SECRET"]) >= 64
    assert len(base64.urlsafe_b64decode(values["APP_ENCRYPTION_KEY"])) == 32
    assert len(values["APP_SETUP_TOKEN"]) >= 16
    assert values["MONITOR_DOMAIN"] == "monitor.example.com"
    assert values["COOKIE_SECURE"] == "true"
    assert values["BIND_ADDRESS"] == "127.0.0.1"
    assert values["WEB_PORT"] == "19000"
    assert values["ONLINE_POLL_INTERVAL_SECONDS"] == "10"
    assert values["CONNECTION_RETENTION_DAYS"] == "7"
    assert values["CONNECTION_ACTIVE_SECONDS"] == "30"
    assert values["GEOIP_CITY_DB"] == "/geoip/GeoLite2-City.mmdb"
    assert values["GEOIP_ASN_DB"] == "/geoip/GeoLite2-ASN.mmdb"
    assert values["GEOIP_UPLOAD_MAX_BYTES"] == "134217728"
