# Security

## Reporting a vulnerability

Please report it privately through GitHub: on this repository, open
**Security → Report a vulnerability**. Do not open a public issue.

## What the server is built for

`jarvis-server` is meant for one person, inside their own Tailscale network:

- It listens on 127.0.0.1 and on the machine's Tailscale IP, and accepts
  only its own host names (a guard against DNS rebinding).
- The recording client's API needs a shared bearer token. The web pages are
  open to the same machine; from another machine, only to the Tailscale
  logins in `allowed_logins` (by default, the owner of the node), checked
  with `tailscale whois`. Web forms must come from the same origin.
- Traffic is plain HTTP inside that network; Tailscale encrypts it between
  machines.
- Exposing it on other interfaces (`JARVIS_BIND=0.0.0.0`) is not supported.
