# ralf

A ralph-wiggum loop for [OpenCode](https://opencode.ai) running against an offline,
OpenAI-compatible endpoint, inside a network sandbox with a token budget.

```
            internal network (no internet)            egress
┌───────────────┐        ┌──────────────────────────┐
│ agent         │ :4000  │ sandbox                  │──► RALF_UPSTREAM_URL (LLM)
│ opencode loop ├───────►│  ralf_proxy.py (budget)  │
│ /workspace    │ :3128  │  squid (apt allow-list)  │──► Ubuntu apt mirrors
└───────────────┘        └──────────────────────────┘
```

* **agent**: Ubuntu + OpenCode. Only attached to an `internal` docker network, so it
  can reach nothing but the sandbox. The project folder is mounted at `/workspace`;
  the readme is mounted read-only on top. Runs `opencode run` in a loop with the
  prompt in [agent/prompt.md](agent/prompt.md), continuing the same session
  (OpenCode auto-compaction keeps it going); `progress.md` is the agent's memory.
* **sandbox**: Ubuntu, attached to both networks.
  * `ralf_proxy.py` forwards `/v1/*` to the upstream, injects the real API key
    (the agent never sees it), counts tokens from `usage` (also in streams, by
    adding `stream_options.include_usage`), and keeps a token bucket
    (`RALF_MAX_BUDGET`, refilling at `RALF_TOKENS_PER_MINUTE`).
  * An upstream **502** means "out of tokens": the bucket is set to 0 and the
    sandbox enters **cooldown**. The agent sees this on `/ralf/status`, stops
    OpenCode, and waits until the bucket is back at
    `RALF_RESUME_FRACTION × RALF_MAX_BUDGET` (5M / 150k/min ≈ 33 min), then
    continues the session. State survives restarts (`sandbox-state` volume).
  * squid allows only `APT_ALLOWED_DOMAINS` (24.04 and 26.04 share the same mirrors).

## Toolchains in the agent

Installed the way the official images do it (steps copied from their Dockerfiles,
linked in [agent/Dockerfile](agent/Dockerfile); update versions by copying from there):

| Tool | Version | Source |
|---|---|---|
| Java | Temurin 21 (`/opt/java/openjdk`) | `eclipse-temurin` (Ubuntu noble) |
| Node.js | 26 (`/usr/local`) | `node:26` |
| Python | 3.16 (`/usr/local`, built from source; `python3`) | `python:3.16-rc` |

Python 3.16 is still a pre-release (currently 3.16.0a2). On Ubuntu 24.04 there is no
`libmpdec-dev`, so `decimal` uses the pure-Python implementation; with
`UBUNTU_VERSION=26.04` the C version is built.

## Company CA certificates

Put PEM `*.crt` files (`-----BEGIN CERTIFICATE-----`, several per file allowed) into
`./certs` (or point `RALF_CERTS_DIR` elsewhere). At start:

* **agent**: Temurin's unmodified CA entrypoint
  ([agent/__cacert_entrypoint.sh](agent/__cacert_entrypoint.sh)) imports them into the
  JVM truststore (`$JAVA_HOME/lib/security/cacerts`, password `changeit`) and the
  system store (`update-ca-certificates`). Python, pip, requests, curl and Node are
  pointed at the system bundle via `SSL_CERT_FILE`, `SSL_CERT_DIR`,
  `REQUESTS_CA_BUNDLE`, `PIP_CERT`, `CURL_CA_BUNDLE` and `NODE_EXTRA_CA_CERTS`.
* **sandbox**: added to the system store, so the proxy trusts an HTTPS upstream
  signed by the company CA.

Note: Python 3.13+ verifies strictly; a CA certificate without a `keyUsage`
extension is rejected by Python (but not by Java/Node/curl).

## Usage

1. Prepare the project folder: a `readme.md` describing the task, which **links
   `progress.md`** (the agent cannot edit the readme), e.g.
   `Progress notes: [progress.md](progress.md)`. Making it a git repo is recommended;
   the agent commits (it cannot push).
2. `cp .env.example .env` and set at least `RALF_PROJECT_DIR`, `RALF_UPSTREAM_URL`,
   `RALF_MODEL` (and `RALF_MODEL_CONTEXT` so compaction triggers at the right size).
   If the endpoint runs on the docker host, use `host.docker.internal`.
3. `docker compose up --build -d` and follow with `docker compose logs -f`.
4. Budget/status: `curl localhost:4000/ralf/status`.

The loop ends when `progress.md` contains the line `RALF_STATUS: DONE`, after
`RALF_MAX_ITERATIONS` (0 = forever), or after `RALF_MAX_CONSECUTIVE_ERRORS` failed runs.
For several projects at once, use one `.env` per project with distinct
`RALF_INSTANCE` and `RALF_STATUS_PORT` (`docker compose --env-file other.env up -d`).

To start over with a fresh OpenCode session: `docker compose down` and
`docker volume rm ralf-<instance>_opencode-data`.

## Configuration

All variables are listed with defaults in [.env.example](.env.example). Key ones:

| Variable | Default | Meaning |
|---|---|---|
| `RALF_UPSTREAM_URL` | – | OpenAI-compatible base URL incl. `/v1` |
| `RALF_UPSTREAM_API_KEY` | empty | Injected by the sandbox |
| `RALF_MODEL` | – | Model id at the endpoint |
| `RALF_MODEL_CONTEXT` / `_OUTPUT` | 128000 / 16384 | Limits OpenCode uses for compaction |
| `RALF_MAX_BUDGET` | 5000000 | Token bucket size |
| `RALF_TOKENS_PER_MINUTE` | 150000 | Refill rate |
| `RALF_RESUME_FRACTION` | 1.0 | Resume when bucket ≥ fraction × max |
| `RALF_COOLDOWN_STATUSES` | 502 | Upstream statuses meaning "out of tokens" |
| `APT_ALLOWED_DOMAINS` | Ubuntu archive/security/ports | squid allow-list (suffix match) |
| `APT_MIRROR_URL` | empty | Rewrite agent apt sources to this mirror |
| `UBUNTU_VERSION` | 24.04 | Base image for both containers |
| `RALF_CERTS_DIR` | ./certs | Company CA `*.crt` files |
| `OPENCODE_VERSION` | 1.19.6 | Installed at build time |
