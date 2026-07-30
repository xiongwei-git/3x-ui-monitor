from __future__ import annotations

import ipaddress
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

import maxminddb


@dataclass(frozen=True)
class GeoIPResult:
    country_code: str = ""
    country_name: str = ""
    region: str = ""
    city: str = ""
    asn: int | None = None
    as_org: str = ""


@dataclass(frozen=True)
class GeoIPDatabaseInfo:
    kind: str
    label: str
    filename: str
    present: bool = False
    valid: bool = False
    loaded: bool = False
    database_type: str = ""
    build_epoch: int = 0
    modified_at: int = 0
    size: int = 0
    ip_version: int = 0
    node_count: int = 0
    backup_available: bool = False
    error: str = ""


class GeoIPManagementError(ValueError):
    pass


def _localized_name(record: dict | None) -> str:
    names = (record or {}).get("names") or {}
    return str(names.get("zh-CN") or names.get("en") or "")


class GeoIPResolver:
    def __init__(self, city_path: str, asn_path: str):
        self.city_path = city_path
        self.asn_path = asn_path
        self._lock = threading.RLock()
        self._city = None
        self._asn = None
        self._signatures: dict[str, tuple[int, int] | None] = {"city": None, "asn": None}
        self._last_refresh_check = 0.0
        self.reload()

    @staticmethod
    def _open(path: str):
        if not path or not Path(path).is_file():
            return None
        try:
            return maxminddb.open_database(path)
        except (OSError, ValueError, maxminddb.InvalidDatabaseError):
            return None

    def _path(self, kind: str) -> str:
        return self.city_path if kind == "city" else self.asn_path

    @staticmethod
    def _signature(path: str) -> tuple[int, int] | None:
        try:
            stat = Path(path).stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def reload(self, kind: str | None = None, *, strict: bool = False) -> bool:
        changed = False
        for item in (kind,) if kind else ("city", "asn"):
            path = self._path(item)
            signature = self._signature(path)
            candidate = self._open(path) if signature is not None else None
            if signature is not None and candidate is None:
                if strict:
                    raise GeoIPManagementError("数据库无法加载，请确认文件完整且格式正确")
                continue
            attribute = f"_{item}"
            with self._lock:
                previous = getattr(self, attribute)
                setattr(self, attribute, candidate)
                self._signatures[item] = signature
                self._lookup_cached.cache_clear()
            if previous is not None:
                previous.close()
            changed = True
        return changed

    def refresh_if_changed(self, *, force: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if not force and now - self._last_refresh_check < 30:
                return False
            self._last_refresh_check = now
        changed = False
        for kind in ("city", "asn"):
            if self._signature(self._path(kind)) != self._signatures[kind]:
                changed = self.reload(kind) or changed
        return changed

    @property
    def configured(self) -> bool:
        with self._lock:
            return self._city is not None or self._asn is not None

    @property
    def status(self) -> dict[str, bool]:
        self.refresh_if_changed()
        with self._lock:
            return {"city": self._city is not None, "asn": self._asn is not None}

    def lookup(self, value: str) -> GeoIPResult:
        self.refresh_if_changed()
        with self._lock:
            return self._lookup_cached(value)

    @lru_cache(maxsize=8192)
    def _lookup_cached(self, value: str) -> GeoIPResult:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            return GeoIPResult()
        if not address.is_global:
            return GeoIPResult()

        country_code = ""
        country_name = ""
        region = ""
        city = ""
        asn = None
        as_org = ""
        if self._city is not None:
            try:
                result = self._city.get(str(address)) or {}
                country = result.get("country") or {}
                subdivisions = result.get("subdivisions") or []
                country_code = str(country.get("iso_code") or "")
                country_name = _localized_name(country)
                region = _localized_name(subdivisions[0] if subdivisions else {})
                city = _localized_name(result.get("city"))
            except (KeyError, TypeError, ValueError):
                pass
        if self._asn is not None:
            try:
                result = self._asn.get(str(address)) or {}
                asn = result.get("autonomous_system_number")
                as_org = str(
                    result.get("autonomous_system_organization")
                    or result.get("organization")
                    or result.get("isp")
                    or ""
                )
            except (KeyError, TypeError, ValueError):
                pass
        return GeoIPResult(country_code, country_name, region, city, asn, as_org)

    def close(self) -> None:
        with self._lock:
            city, asn = self._city, self._asn
            self._city = None
            self._asn = None
            self._lookup_cached.cache_clear()
        if city is not None:
            city.close()
        if asn is not None:
            asn.close()


class GeoIPDatabaseManager:
    SPECS = {
        "city": {
            "label": "地区数据库",
            "types": {"GeoLite2-City", "GeoIP2-City"},
        },
        "asn": {
            "label": "ASN / 运营商数据库",
            "types": {"GeoLite2-ASN", "GeoIP2-ASN", "GeoIP2-ISP"},
        },
    }

    def __init__(self, resolver: GeoIPResolver):
        self.resolver = resolver
        self._lock = threading.Lock()

    def _spec(self, kind: str) -> dict:
        spec = self.SPECS.get(kind)
        if spec is None:
            raise KeyError(kind)
        return spec

    def _path(self, kind: str) -> Path:
        self._spec(kind)
        return Path(self.resolver.city_path if kind == "city" else self.resolver.asn_path)

    def _backup_path(self, kind: str) -> Path:
        path = self._path(kind)
        return path.with_name(path.name + ".previous")

    @staticmethod
    def _metadata_value(metadata, name: str, default=0):
        if isinstance(metadata, dict):
            return metadata.get(name, default)
        return getattr(metadata, name, default)

    def _inspect(self, path: Path, kind: str):
        try:
            reader = maxminddb.open_database(str(path))
        except (OSError, ValueError, maxminddb.InvalidDatabaseError) as exc:
            raise GeoIPManagementError("文件不是有效的 MaxMind MMDB 数据库") from exc
        try:
            metadata = reader.metadata()
            database_type = str(self._metadata_value(metadata, "database_type", ""))
            if database_type not in self._spec(kind)["types"]:
                expected = "、".join(sorted(self._spec(kind)["types"]))
                raise GeoIPManagementError(f"数据库类型不匹配，应为：{expected}")
            return metadata
        finally:
            reader.close()

    def describe(self, kind: str) -> GeoIPDatabaseInfo:
        spec = self._spec(kind)
        path = self._path(kind)
        backup = self._backup_path(kind)
        self.resolver.refresh_if_changed(force=True)
        loaded = self.resolver.status[kind]
        if not path.is_file():
            return GeoIPDatabaseInfo(
                kind=kind,
                label=spec["label"],
                filename=path.name,
                loaded=loaded,
                backup_available=backup.is_file(),
            )
        stat = path.stat()
        try:
            metadata = self._inspect(path, kind)
            return GeoIPDatabaseInfo(
                kind=kind,
                label=spec["label"],
                filename=path.name,
                present=True,
                valid=True,
                loaded=loaded,
                database_type=str(self._metadata_value(metadata, "database_type", "")),
                build_epoch=int(self._metadata_value(metadata, "build_epoch", 0) or 0),
                modified_at=int(stat.st_mtime),
                size=stat.st_size,
                ip_version=int(self._metadata_value(metadata, "ip_version", 0) or 0),
                node_count=int(self._metadata_value(metadata, "node_count", 0) or 0),
                backup_available=backup.is_file(),
            )
        except GeoIPManagementError as exc:
            return GeoIPDatabaseInfo(
                kind=kind,
                label=spec["label"],
                filename=path.name,
                present=True,
                loaded=loaded,
                modified_at=int(stat.st_mtime),
                size=stat.st_size,
                backup_available=backup.is_file(),
                error=str(exc),
            )

    def describe_all(self) -> list[GeoIPDatabaseInfo]:
        return [self.describe(kind) for kind in ("city", "asn")]

    @staticmethod
    def _copy_upload(stream: BinaryIO, destination: Path, max_bytes: int) -> None:
        total = 0
        with destination.open("wb") as output:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise GeoIPManagementError("数据库文件大小超过允许上限")
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if total == 0:
            raise GeoIPManagementError("数据库文件不能为空")

    @staticmethod
    def _sync_directory(path: Path) -> None:
        try:
            descriptor = os.open(path, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def install(self, kind: str, upload, *, max_bytes: int) -> GeoIPDatabaseInfo:
        self._spec(kind)
        filename = str(getattr(upload, "filename", "") or "")
        if not filename.lower().endswith(".mmdb"):
            raise GeoIPManagementError("请选择扩展名为 .mmdb 的数据库文件")
        stream = getattr(upload, "stream", None)
        if stream is None:
            raise GeoIPManagementError("没有收到数据库文件")
        path = self._path(kind)
        backup = self._backup_path(kind)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{path.name}.",
                suffix=".tmp",
                dir=path.parent,
            )
            os.close(descriptor)
        except OSError as exc:
            raise GeoIPManagementError("GeoIP 数据目录不可写") from exc
        temporary = Path(temporary_name)
        with self._lock:
            try:
                self._copy_upload(stream, temporary, max_bytes)
                self._inspect(temporary, kind)
                temporary.chmod(0o644)
                had_current = path.is_file()
                if had_current:
                    os.replace(path, backup)
                try:
                    os.replace(temporary, path)
                    self._sync_directory(path.parent)
                    self.resolver.reload(kind, strict=True)
                except Exception:
                    if had_current and backup.is_file():
                        os.replace(backup, path)
                        self.resolver.reload(kind)
                    elif path.exists():
                        path.unlink()
                        self.resolver.reload(kind)
                    raise
                return self.describe(kind)
            except GeoIPManagementError:
                raise
            except OSError as exc:
                raise GeoIPManagementError("数据库保存失败，请检查目录权限和磁盘空间") from exc
            finally:
                temporary.unlink(missing_ok=True)

    def rollback(self, kind: str) -> GeoIPDatabaseInfo:
        self._spec(kind)
        path = self._path(kind)
        backup = self._backup_path(kind)
        if not backup.is_file():
            raise GeoIPManagementError("没有可回滚的上一版本")
        self._inspect(backup, kind)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, swap_name = tempfile.mkstemp(
                prefix=f".{path.name}.",
                suffix=".swap",
                dir=path.parent,
            )
            os.close(descriptor)
        except OSError as exc:
            raise GeoIPManagementError("GeoIP 数据目录不可写") from exc
        swap = Path(swap_name)
        swap.unlink(missing_ok=True)
        with self._lock:
            try:
                if path.is_file():
                    os.replace(path, swap)
                os.replace(backup, path)
                if swap.is_file():
                    os.replace(swap, backup)
                self._sync_directory(path.parent)
                self.resolver.reload(kind, strict=True)
                return self.describe(kind)
            except OSError as exc:
                raise GeoIPManagementError("数据库回滚失败，请检查目录权限和磁盘空间") from exc
            finally:
                swap.unlink(missing_ok=True)
