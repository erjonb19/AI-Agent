"""A small round-robin load balancer for the two-replica setup (backlog item 21).

    LB_UPSTREAMS=http://127.0.0.1:8001,http://127.0.0.1:8002 \
        python scripts/lb.py --port 8000

Each request goes to the next upstream in turn; one that cannot be reached is
skipped for that request (the next one is tried), so a replica that is down
does not fail the request. Bodies are buffered (the API caps a body at 64 KB,
and /mcp answers in plain JSON), so no streaming is needed. The client's address
is appended to X-Forwarded-For; the replicas trust it only from the address in
their FORWARDED_ALLOW_IPS, as on Render.

Built only from what the API already uses (httpx, uvicorn, Starlette's ASGI
interface): no new dependency. It is a test and local-run tool, not the
deploy's load balancer -- Render runs one instance.
"""

from __future__ import annotations

import argparse
import itertools
import os
import threading

import httpx

HOP_BY_HOP = {
    b"connection",
    b"keep-alive",
    b"proxy-authenticate",
    b"proxy-authorization",
    b"te",
    b"trailers",
    b"transfer-encoding",
    b"upgrade",
    b"host",
    b"content-length",
}


MAX_BODY = 1024 * 1024


async def _plain(send, status: int, body: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class RoundRobin:
    def __init__(self, upstreams: list[str], timeout: float = 30.0):
        if not upstreams:
            raise SystemExit("lb: set LB_UPSTREAMS to a comma-separated list of base URLs")
        self.upstreams = upstreams
        self._next = itertools.cycle(range(len(upstreams)))
        self._lock = threading.Lock()
        self.client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)

    def order(self) -> list[str]:
        with self._lock:
            start = next(self._next)
        return self.upstreams[start:] + self.upstreams[:start]

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    await self.client.aclose()
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if len(body) > MAX_BODY:  # the API caps at 64 KB; never buffer without bound
                await _plain(send, 413, b'{"detail": "request body too large"}')
                return
            if not msg.get("more_body"):
                break
        headers = [(k, v) for k, v in scope["headers"] if k.lower() not in HOP_BY_HOP]
        peer = (scope.get("client") or ("unknown",))[0]
        xff = [v for k, v in headers if k.lower() == b"x-forwarded-for"]
        headers = [(k, v) for k, v in headers if k.lower() != b"x-forwarded-for"]
        headers.append((b"x-forwarded-for", b", ".join(xff + [peer.encode()])))
        path = scope.get("raw_path") or scope["path"].encode()
        if scope.get("query_string"):
            path += b"?" + scope["query_string"]
        for base in self.order():
            try:
                r = await self.client.request(
                    scope["method"], base + path.decode("latin-1"), headers=headers, content=body
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # that replica is down: try the next. Only a failure to CONNECT is
                # retried -- a request a replica may already have run (a read
                # timeout, a dropped response) is never sent again, so a /query or
                # an approval decision cannot run twice (review of #192)
                continue
            except httpx.TransportError:
                await _plain(send, 502, b'{"detail": "the replica did not answer"}')
                return
            out = [
                (k.encode("latin-1"), v.encode("latin-1"))
                for k, v in r.headers.multi_items()
                if k.lower().encode() not in HOP_BY_HOP and k.lower() != "content-encoding"
            ]
            data = r.content
            out.append((b"content-length", str(len(data)).encode()))
            await send({"type": "http.response.start", "status": r.status_code, "headers": out})
            await send({"type": "http.response.body", "body": data})
            return
        msg = b'{"detail": "no replica answered"}'
        await send(
            {
                "type": "http.response.start",
                "status": 502,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(msg)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": msg})


def app_from_env() -> RoundRobin:
    return RoundRobin(
        [u.strip().rstrip("/") for u in os.environ.get("LB_UPSTREAMS", "").split(",") if u.strip()]
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    import uvicorn

    # proxy_headers off: the balancer's own peer is the TCP address, never a header
    uvicorn.run(
        app_from_env(), host=args.host, port=args.port, log_level="warning", proxy_headers=False
    )


if __name__ == "__main__":
    main()
