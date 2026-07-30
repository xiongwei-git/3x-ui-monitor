# ADR-003: Admin-managed GeoIP databases in a dedicated volume

## Status

Accepted

## Date

2026-07-30

## Context

The connection view depends on local City and ASN MMDB files. Requiring shell access for every
installation and update makes normal operation fragile, while allowing arbitrary file writes from
the Web process would weaken the read-only container boundary. Updates can also race with lookups or
leave a partial file if they replace a database in place.

The administrator needs to see which database is active, install a new version, recover from a bad
update, and optionally use MaxMind's official updater without exposing its license key to the
monitor application.

## Decision

- Store MMDB files in a dedicated Docker named volume, `geoip-data`, separate from the SQLite
  `monitor-data` volume.
- Give the non-root monitor process write access only to the GeoIP volume; keep the container root
  filesystem read-only.
- Expose one authenticated administration page for City and ASN/ISP database status.
- Accept only `.mmdb` uploads, cap each file at 128 MiB, and validate MaxMind metadata against an
  explicit allowlist before installation.
- Write uploads to a temporary file in the target volume, flush them, validate them, and use an
  atomic rename for replacement.
- Retain one `.previous` version for each database and expose a CSRF-protected rollback action. Do
  not expose a delete action.
- Reload MMDB readers after an administrative change and detect external file changes at most every
  30 seconds.
- Provide an optional Compose overlay using MaxMind's official `geoipupdate` image. Store its
  Account ID and License Key in a separate `.geoip.env` file that is not visible to the monitor
  container or included in release archives.

## Alternatives Considered

- Continue with a read-only host bind mount: rejected because every update would require shell
  access and a container restart.
- Store MMDB files in the SQLite data volume: rejected because it would grant the updater access to
  encrypted operational history and application state.
- Download databases directly in Flask: rejected because credential handling, retry behavior, and
  update protocol already belong to MaxMind's maintained updater.
- Use an online per-IP lookup service: rejected because it discloses client IPs and introduces
  quotas and an availability dependency.

## Consequences

- The Web process can modify only GeoIP database files in its dedicated volume.
- A malformed, mislabeled, empty, or oversized upload is rejected before replacing the active file.
- Manual replacement is reversible by one version; automatic updater changes do not create the
  application-managed rollback file.
- GeoIP data is replaceable and is not included in the application backup. The optional updater
  credentials must be recreated or backed up separately during migration.
