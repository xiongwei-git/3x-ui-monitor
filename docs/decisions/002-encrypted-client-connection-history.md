# ADR-002: Encrypted client connection history and local GeoIP

## Status

Accepted

## Date

2026-07-30

## Context

The monitor already receives per-client IP observations grouped by the `panelGuid` of the 3x-ui
node that saw them, but it previously reduced those observations to an IP count and discarded the
raw values. The administrator needs a near-real-time view containing the full IP, client, source
node, approximate location, ASN, and network organization.

Full IP addresses are sensitive operational data. Sending them to a third-party lookup API or
storing them as plaintext would expand the privacy and breach impact of this single-admin tool.
The existing anomaly engine also groups IPv6 privacy addresses by `/64`; that behavior must remain
stable even though the new page needs the complete IPv6 address.

## Decision

- Poll the 3x-ui presence endpoints every 10 seconds. This matches the upstream client-IP scan
  cadence and provides near-real-time rather than sub-second semantics.
- Keep the existing five-minute traffic/IP-count anomaly poll unchanged.
- Store full normalized IPv4 and IPv6 values encrypted with `APP_ENCRYPTION_KEY`.
- Store a keyed HMAC fingerprint beside each ciphertext for deduplication and exact-IP search.
- Retain connection observations for seven days and delete expired rows during successful presence
  polls.
- Decrypt full IP values only while rendering the authenticated connection page.
- Set `Cache-Control: no-store` and `Pragma: no-cache` on that page.
- Never include full IP values in logs or notification messages.
- Resolve country, region, city, ASN, and network organization from local MaxMind City and ASN MMDB
  files. Missing or invalid files produce empty enrichment fields without stopping collection.
- Keep IPv6 `/64` canonicalization exclusively for anomaly counting; the connection record keeps
  the complete normalized IPv6 address.

## Alternatives Considered

- External GeoIP web API: rejected because it discloses every observed client IP and adds network,
  quota, and availability dependencies.
- Plaintext IPs in SQLite: rejected because backups or volume access would immediately expose the
  complete history.
- No history: safer, but rejected because it prevents investigation of short-lived connections and
  node-switching behavior.
- Thirty-day retention: deferred because seven days provides useful investigation history with a
  smaller privacy footprint.
- 3x-ui WebSocket ingestion: rejected for this version because its bearer API does not emit full IP
  events; IP attribution remains a polling endpoint.

## Consequences

- Backups contain encrypted IP history plus the key needed to decrypt it and must be protected like
  credentials.
- Exact-IP search is supported through HMAC equality, while partial-IP search is intentionally not
  supported.
- GeoIP files must be downloaded and updated separately; they are excluded from release bundles.
- Location and organization fields are approximate and may identify a VPN, mobile carrier, relay,
  or hosting provider rather than a person's physical location.
