# Architecture

```text
Browser -> Flask views -> SQLite
                       -> encrypted settings
Scheduler -> 3x-ui API adapters -> normalized snapshots -> anomaly engine
                                                -> Feishu signed webhook
```

This is the remote-API Docker monitor. The Singapore-local systemd monitor is a separate project
at `/Users/tedxiong/CodeX/ThreeXUIScriptMonitor`; it reads local SQLite and sends AlertBridge
events. The two implementations do not share runtime state, credentials, or deduplication.

The scheduler uses two cadences. A 10-second presence poll reads the paged client list plus
`clientIpsByGuid`, updates online flags, and stores attributed full IP observations. The five-minute
full poll collects nodes, traffic, and recent IP-count history. The presence path never changes the
traffic or canonicalized `/64` IPv6 baselines used by anomaly detection.

Full IP values are normalized, encrypted with the application key, and deduplicated with a
keyed HMAC fingerprint. They are retained for seven days by default. Only authenticated page
requests decrypt them; logs and notifications never receive full IP values. GeoIP City and ASN
lookups use local MMDB files and degrade to empty enrichment fields when those files are absent.
The authenticated GeoIP administration boundary validates database metadata, caps uploads, performs
atomic replacement, and retains one rollback version. A dedicated `geoip-data` volume is the only
additional writable filesystem surface. The resolver detects external file changes and reloads
readers without restarting the monitor.

## Read-only API contract

Each data source uses these 3x-ui endpoints only:

- `GET /panel/api/server/status`
- `GET /panel/api/nodes/list` for cluster masters
- `GET /panel/api/clients/list/paged`
- `POST /panel/api/clients/clientIpsByGuid`

The adapter immediately projects responses into normalized node, client, and connection objects.
Child-node API tokens, client UUIDs, subscription IDs, and unknown response fields are discarded.
Raw IP values are retained only through the encrypted connection-history boundary described above.

## Deployment boundary

The runtime intentionally uses one Gunicorn worker with multiple threads because the scheduler is
in-process. Horizontal replicas require moving scheduling to a separate worker and adding a shared
lease before they are safe.

The base Docker deployment binds Gunicorn to a host loopback port for SSH-tunnel access. Public
deployments add the Caddy Compose overlay, which terminates HTTPS and forwards traffic over the
private Compose network. An optional MaxMind `geoipupdate` overlay writes only to the shared
GeoIP volume and receives its credentials through a separate `.geoip.env` file. Runtime secrets,
SQLite data, MMDB files, and updater credentials are not included in release archives.
