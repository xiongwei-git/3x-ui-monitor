# Architecture

```text
Browser -> Flask views -> SQLite
                       -> encrypted settings
Scheduler -> 3x-ui API adapters -> normalized snapshots -> anomaly engine
                                                -> Feishu signed webhook
```

The monitor is an independent remote-API service. It only needs HTTPS access to each configured
3x-ui panel and does not read the panel's local database, executable, or service manager. For a
host-local, no-UI alternative, see
[3x-ui-monitor-lite](https://github.com/xiongwei-git/3x-ui-monitor-lite).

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
deployments can optionally add the separate Caddy Compose service, which terminates HTTPS and
forwards traffic over the private Compose network; an existing host reverse proxy can be used
instead. An optional MaxMind `geoipupdate` overlay writes only to the shared GeoIP volume and
receives its credentials through a separate `.geoip.env` file. Runtime secrets, SQLite data, MMDB
files, and updater credentials are not included in release archives.
