from io import BytesIO
from pathlib import Path

import pytest
from werkzeug.datastructures import FileStorage

from app.geoip import GeoIPDatabaseManager, GeoIPManagementError, GeoIPResolver


def test_geoip_resolver_combines_local_city_and_asn_databases(tmp_path, monkeypatch):
    city_path = tmp_path / "GeoLite2-City.mmdb"
    asn_path = tmp_path / "GeoLite2-ASN.mmdb"
    city_path.write_bytes(b"test")
    asn_path.write_bytes(b"test")

    class FakeReader:
        def __init__(self, kind):
            self.kind = kind

        def get(self, _ip):
            if self.kind == "city":
                return {
                    "country": {"iso_code": "US", "names": {"zh-CN": "美国"}},
                    "subdivisions": [{"names": {"zh-CN": "加利福尼亚州"}}],
                    "city": {"names": {"en": "Los Angeles"}},
                }
            return {
                "autonomous_system_number": 64500,
                "autonomous_system_organization": "Example Network",
            }

        def close(self):
            return None

    monkeypatch.setattr(
        "app.geoip.maxminddb.open_database",
        lambda path: FakeReader("city" if "City" in str(path) else "asn"),
    )
    resolver = GeoIPResolver(str(city_path), str(asn_path))

    result = resolver.lookup("8.8.8.8")

    assert resolver.status == {"city": True, "asn": True}
    assert result.country_code == "US"
    assert result.country_name == "美国"
    assert result.region == "加利福尼亚州"
    assert result.city == "Los Angeles"
    assert result.asn == 64500
    assert result.as_org == "Example Network"


def test_geoip_resolver_is_optional_and_ignores_private_addresses(tmp_path):
    resolver = GeoIPResolver(str(tmp_path / "missing-city.mmdb"), str(tmp_path / "missing-asn.mmdb"))

    assert resolver.configured is False
    assert resolver.lookup("192.168.1.1").country_name == ""


def test_geoip_manager_validates_installs_and_rolls_back_atomically(tmp_path, monkeypatch):
    city_path = tmp_path / "GeoLite2-City.mmdb"
    asn_path = tmp_path / "GeoLite2-ASN.mmdb"

    class Metadata:
        database_type = "GeoLite2-City"
        build_epoch = 1_700_000_000
        ip_version = 6
        node_count = 123

    class FakeReader:
        def metadata(self):
            return Metadata()

        def get(self, _ip):
            marker = city_path.read_bytes().decode() if city_path.exists() else ""
            return {"country": {"iso_code": marker, "names": {"en": marker}}}

        def close(self):
            return None

    monkeypatch.setattr("app.geoip.maxminddb.open_database", lambda _path: FakeReader())
    resolver = GeoIPResolver(str(city_path), str(asn_path))
    manager = GeoIPDatabaseManager(resolver)

    first = manager.install(
        "city",
        FileStorage(stream=BytesIO(b"v1"), filename="GeoLite2-City.mmdb"),
        max_bytes=32,
    )
    second = manager.install(
        "city",
        FileStorage(stream=BytesIO(b"v2"), filename="GeoLite2-City.mmdb"),
        max_bytes=32,
    )

    assert first.database_type == "GeoLite2-City"
    assert second.backup_available is True
    assert city_path.read_bytes() == b"v2"
    assert resolver.lookup("8.8.8.8").country_code == "v2"

    restored = manager.rollback("city")

    assert restored.database_type == "GeoLite2-City"
    assert city_path.read_bytes() == b"v1"
    assert resolver.lookup("8.8.8.8").country_code == "v1"


def test_geoip_manager_rejects_wrong_database_type_and_oversized_upload(tmp_path, monkeypatch):
    city_path = tmp_path / "GeoLite2-City.mmdb"
    asn_path = tmp_path / "GeoLite2-ASN.mmdb"

    class Metadata:
        database_type = "GeoLite2-ASN"
        build_epoch = 1_700_000_000
        ip_version = 6
        node_count = 123

    class FakeReader:
        def metadata(self):
            return Metadata()

        def close(self):
            return None

    monkeypatch.setattr("app.geoip.maxminddb.open_database", lambda _path: FakeReader())
    manager = GeoIPDatabaseManager(GeoIPResolver(str(city_path), str(asn_path)))

    with pytest.raises(GeoIPManagementError, match="类型"):
        manager.install(
            "city",
            FileStorage(stream=BytesIO(b"wrong-kind"), filename="GeoLite2-City.mmdb"),
            max_bytes=32,
        )
    with pytest.raises(GeoIPManagementError, match="大小"):
        manager.install(
            "city",
            FileStorage(stream=BytesIO(b"too-large"), filename="GeoLite2-City.mmdb"),
            max_bytes=4,
        )

    assert not city_path.exists()
    assert not any(Path(tmp_path).glob("*.tmp"))


def test_geoip_manager_restores_active_file_if_reload_fails(tmp_path, monkeypatch):
    city_path = tmp_path / "GeoLite2-City.mmdb"
    asn_path = tmp_path / "GeoLite2-ASN.mmdb"
    city_path.write_bytes(b"known-good")

    class Metadata:
        database_type = "GeoLite2-City"
        build_epoch = 1_700_000_000
        ip_version = 6
        node_count = 123

    class FakeReader:
        def metadata(self):
            return Metadata()

        def get(self, _ip):
            return {}

        def close(self):
            return None

    monkeypatch.setattr("app.geoip.maxminddb.open_database", lambda _path: FakeReader())
    resolver = GeoIPResolver(str(city_path), str(asn_path))
    manager = GeoIPDatabaseManager(resolver)
    real_reload = resolver.reload

    def fail_new_database(kind=None, *, strict=False):
        if strict:
            raise GeoIPManagementError("reload failed")
        return real_reload(kind, strict=strict)

    monkeypatch.setattr(resolver, "reload", fail_new_database)

    with pytest.raises(GeoIPManagementError, match="reload failed"):
        manager.install(
            "city",
            FileStorage(stream=BytesIO(b"new-version"), filename="GeoLite2-City.mmdb"),
            max_bytes=32,
        )

    assert city_path.read_bytes() == b"known-good"
