# ADR-001: Secure Docker deployment modes

## Status

Accepted

## Date

2026-07-15

## Context

The monitor handles full-admin 3x-ui API tokens, Feishu credentials, and an administrator password.
It must be easy to move to a neutral VPS, including before the user has prepared a domain, without
making the setup page or secrets available over public plaintext HTTP.

## Decision

The base Compose file binds the application to `127.0.0.1` and is accessed through an SSH tunnel.
An optional Compose overlay runs Caddy for automatic public HTTPS when `MONITOR_DOMAIN` is set.
The deployment script generates and preserves secrets, enables secure cookies in domain mode, and
validates the composed configuration before starting containers.

## Alternatives Considered

- Public HTTP on a high port: rejected because credentials are submitted during setup and login.
- Always require a domain: rejected because it blocks immediate deployment and private testing.
- Bundle TLS directly into Flask/Gunicorn: rejected because certificate lifecycle and proxy behavior
  are better handled by a dedicated reverse proxy.

## Consequences

- A domain deployment needs public 80/443 and working DNS.
- A no-domain deployment requires an SSH tunnel for every browser session.
- The application remains a single instance because scheduling is in-process.
- The release archive excludes runtime secrets and persistent data; migrations require a separate
  encrypted backup containing both `.env` and the SQLite snapshot.
