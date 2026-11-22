#!/usr/bin/env python3
"""Ralf sandbox proxy.

A small pass-through proxy in front of an OpenAI-compatible endpoint that

* forwards /v1/* to RALF_UPSTREAM_URL (injecting the real API key, so the
  agent never sees it),
* counts tokens from the `usage` field of responses (JSON and SSE streams),
* keeps a token-bucket estimate of the upstream budget,
* treats an upstream 502 as "out of tokens": the bucket is set to zero and the
  proxy enters COOLDOWN. While cooling down every model request is answered
  with 502 without touching upstream, and the agent is told to stop via
  /ralf/status. Once the bucket has refilled to RALF_RESUME_FRACTION of
  RALF_MAX_BUDGET the proxy goes back to READY and the agent resumes.

Read-only control endpoints (reachable by the agent):
  GET /ralf/status          -> JSON state
  GET /ralf/wait?timeout=s  -> long-poll until READY (or timeout)
"""

import asyncio
import json
import logging
import os
import time

from aiohttp import ClientSession, ClientTimeout, web


def env_float(name, default):
    return float(os.environ.get(name, default))


def env_bool(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


UPSTREAM_URL = os.environ["RALF_UPSTREAM_URL"].rstrip("/")
UPSTREAM_API_KEY = os.environ.get("RALF_UPSTREAM_API_KEY", "")
MAX_BUDGET = env_float("RALF_MAX_BUDGET", 5_000_000)
RATE_PER_MIN = env_float("RALF_TOKENS_PER_MINUTE", 150_000)
RESUME_FRACTION = env_float("RALF_RESUME_FRACTION", 1.0)
INJECT_STREAM_USAGE = env_bool("RALF_INJECT_STREAM_USAGE", True)
COOLDOWN_STATUSES = {int(s) for s in os.environ.get("RALF_COOLDOWN_STATUSES", "502").split(",") if s.strip()}
LISTEN_PORT = int(os.environ.get("RALF_PROXY_PORT", "4000"))
STATE_FILE = os.environ.get("RALF_STATE_FILE", "/data/state.json")
REQUEST_TIMEOUT = env_float("RALF_REQUEST_TIMEOUT", 1800)

RATE_PER_SEC = RATE_PER_MIN / 60.0
RESUME_LEVEL = MAX_BUDGET * RESUME_FRACTION

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailers", "transfer-encoding", "upgrade", "host", "content-length", "content-encoding",
}

log = logging.getLogger("ralf")


class Budget:
    def __init__(self):
        self.bucket = MAX_BUDGET
        self.updated = time.time()
        self.state = "ready"  # ready | cooldown
        self.cooldown_since = None
        self.totals = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cooldowns": 0}
        self.ready_event = asyncio.Event()
        self.ready_event.set()
        self._load()

    # -- persistence ---------------------------------------------------------
    def _load(self):
        try:
            with open(STATE_FILE) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        self.bucket = min(MAX_BUDGET, float(data.get("bucket", MAX_BUDGET)))
        self.updated = float(data.get("updated", time.time()))
        self.state = data.get("state", "ready")
        self.cooldown_since = data.get("cooldown_since")
        self.totals.update(data.get("totals", {}))
        if self.state == "cooldown":
            self.ready_event.clear()
        log.info("restored state from %s: %s", STATE_FILE, self.state)

    def save(self):
        tmp = STATE_FILE + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump({"bucket": self.bucket, "updated": self.updated, "state": self.state,
                           "cooldown_since": self.cooldown_since, "totals": self.totals}, f)
            os.replace(tmp, STATE_FILE)
        except OSError as e:
            log.warning("could not save state: %s", e)

    # -- bucket arithmetic ---------------------------------------------------
    def refill(self):
        now = time.time()
        self.bucket = min(MAX_BUDGET, self.bucket + (now - self.updated) * RATE_PER_SEC)
        self.updated = now
        if self.state == "cooldown" and self.bucket >= RESUME_LEVEL - 1:
            log.info("budget refilled to %.0f tokens -> READY", self.bucket)
            self.state = "ready"
            self.cooldown_since = None
            self.ready_event.set()
            self.save()

    def consume(self, usage):
        self.refill()
        p = int(usage.get("prompt_tokens") or 0)
        c = int(usage.get("completion_tokens") or 0)
        t = int(usage.get("total_tokens") or (p + c))
        self.bucket -= t
        self.totals["prompt_tokens"] += p
        self.totals["completion_tokens"] += c
        self.totals["total_tokens"] += t
        self.save()
        log.info("usage prompt=%d completion=%d total=%d | bucket~%.0f", p, c, t, self.bucket)

    def enter_cooldown(self, reason):
        self.refill()
        self.bucket = 0.0
        if self.state != "cooldown":
            self.state = "cooldown"
            self.cooldown_since = time.time()
            self.totals["cooldowns"] += 1
            self.ready_event.clear()
            log.warning("%s -> COOLDOWN for ~%.0f s", reason, self.seconds_until_ready())
        self.save()

    def seconds_until_ready(self):
        if self.state != "cooldown":
            return 0.0
        return max(0.0, (RESUME_LEVEL - self.bucket) / RATE_PER_SEC)

    def status(self):
        self.refill()
        return {
            "state": self.state,
            "bucket_estimate": round(self.bucket),
            "max_budget": MAX_BUDGET,
            "tokens_per_minute": RATE_PER_MIN,
            "resume_level": RESUME_LEVEL,
            "cooldown_since": self.cooldown_since,
            "seconds_until_ready": round(self.seconds_until_ready()),
            "totals": self.totals,
        }


async def refill_ticker(app):
    async def tick():
        while True:
            app["budget"].refill()
            await asyncio.sleep(5)
    task = asyncio.create_task(tick())
    yield
    task.cancel()


async def client_session(app):
    app["client"] = ClientSession(timeout=ClientTimeout(total=REQUEST_TIMEOUT), auto_decompress=False)
    yield
    await app["client"].close()


# -- control endpoints -------------------------------------------------------
async def handle_status(request):
    return web.json_response(request.app["budget"].status())


async def handle_wait(request):
    budget = request.app["budget"]
    timeout = float(request.query.get("timeout", "600"))
    try:
        await asyncio.wait_for(budget.ready_event.wait(), timeout)
    except asyncio.TimeoutError:
        pass
    return web.json_response(budget.status())


async def handle_health(request):
    return web.Response(text="ok")


# -- proxy -------------------------------------------------------------------
def cooldown_response(budget):
    body = {"error": {"type": "ralf_cooldown", "code": 502,
                      "message": f"Token budget exhausted; resuming in ~{budget.seconds_until_ready():.0f}s"}}
    return web.json_response(body, status=502)


def extract_usage_from_sse(buffer, found):
    """Parse complete SSE lines in buffer; return the remainder."""
    *lines, rest = buffer.split(b"\n")
    for line in lines:
        line = line.strip()
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            continue
        try:
            obj = json.loads(payload)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("usage"), dict):
            found["usage"] = obj["usage"]  # last one wins (it is cumulative)
    return rest


async def handle_proxy(request):
    budget = request.app["budget"]
    budget.refill()
    if budget.state == "cooldown":
        return cooldown_response(budget)

    tail = request.match_info["tail"]
    url = f"{UPSTREAM_URL}/{tail}"
    if request.query_string:
        url += "?" + request.query_string

    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
    headers["Accept-Encoding"] = "identity"
    if UPSTREAM_API_KEY:
        headers["Authorization"] = f"Bearer {UPSTREAM_API_KEY}"

    body = await request.read()
    if body and request.method == "POST" and INJECT_STREAM_USAGE:
        try:
            obj = json.loads(body)
            if isinstance(obj, dict) and obj.get("stream"):
                so = obj.setdefault("stream_options", {})
                if isinstance(so, dict) and "include_usage" not in so:
                    so["include_usage"] = True
                    body = json.dumps(obj).encode()
        except ValueError:
            pass

    budget.totals["requests"] += 1
    try:
        upstream = await request.app["client"].request(request.method, url, headers=headers, data=body or None)
    except Exception as e:  # connection errors etc.
        log.error("upstream error for %s: %s", url, e)
        return web.json_response({"error": {"type": "ralf_upstream_unreachable", "message": str(e)}}, status=504)

    async with upstream:
        if upstream.status in COOLDOWN_STATUSES:
            text = await upstream.text(errors="replace")
            budget.enter_cooldown(f"upstream {upstream.status} on /{tail}: {text[:200]}")
            return cooldown_response(budget)

        resp_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in HOP_BY_HOP}
        ctype = upstream.headers.get("Content-Type", "")

        if "text/event-stream" in ctype:
            resp = web.StreamResponse(status=upstream.status, headers=resp_headers)
            await resp.prepare(request)
            found, buf = {}, b""
            async for chunk in upstream.content.iter_any():
                await resp.write(chunk)
                buf = extract_usage_from_sse(buf + chunk, found)
            extract_usage_from_sse(buf + b"\n", found)
            await resp.write_eof()
            if "usage" in found:
                budget.consume(found["usage"])
            elif upstream.status < 400:
                log.warning("stream on /%s finished without usage info", tail)
            return resp

        data = await upstream.read()
        if upstream.status < 400 and "json" in ctype:
            try:
                obj = json.loads(data)
                if isinstance(obj, dict) and isinstance(obj.get("usage"), dict):
                    budget.consume(obj["usage"])
            except ValueError:
                pass
        return web.Response(status=upstream.status, body=data, headers=resp_headers)


def main():
    logging.basicConfig(level=os.environ.get("RALF_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = web.Application(client_max_size=256 * 1024 * 1024)
    app["budget"] = Budget()
    app.cleanup_ctx.append(client_session)
    app.cleanup_ctx.append(refill_ticker)
    app.router.add_get("/ralf/status", handle_status)
    app.router.add_get("/ralf/wait", handle_wait)
    app.router.add_get("/health", handle_health)
    app.router.add_route("*", "/v1/{tail:.*}", handle_proxy)
    log.info("upstream=%s max_budget=%.0f rate=%.0f/min resume_at=%.0f",
             UPSTREAM_URL, MAX_BUDGET, RATE_PER_MIN, RESUME_LEVEL)
    web.run_app(app, port=LISTEN_PORT, access_log=None)


if __name__ == "__main__":
    main()
