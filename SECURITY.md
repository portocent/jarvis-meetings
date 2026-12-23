# Security

## Reporting a vulnerability

Please report it privately through GitHub: on this repository, open
**Security → Report a vulnerability**. Do not open a public issue.

## What the server is built for

`jarvis-server` is meant for one person, inside their own Tailscale network:

- It listens on 127.0.0.1 and on the machine's Tailscale IP, and checks each
  client with Tailscale (`tailscale whois`) and a shared token.
- Traffic is plain HTTP inside that network; Tailscale encrypts it between
  machines.
- Exposing it on other interfaces (`JARVIS_BIND=0.0.0.0`) is not supported.
