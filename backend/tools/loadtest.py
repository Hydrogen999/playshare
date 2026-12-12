"""Simple load test for your server. Run it on your own computer.

  pip install httpx websockets
  python tools/loadtest.py --base https://YOUR-APP.onrender.com --email you@test.com --password "xxxx" --http 20 --ws 200 --seconds 30

What it measures
  1. HTTP: how many requests per second the server answers, and how slow the slowest ones are.
  2. WebSockets: how many chat connections stay open at the same time.

Read this first
  * Use a TEST copy of your server and a TEST account if you can. A heavy test can slow
    down or crash the live app for real users.
  * Start small (--http 5 --ws 20), then raise the numbers step by step. Stop when the
    errors start or the "p95" time goes above 1.5 seconds. That is your comfortable limit.
  * All sockets use one account, so this measures connections and speed, not a real crowd's
    friend lists. Treat the result as the best case.
"""

import argparse
import asyncio
import statistics
import sys
import time

import httpx


def pct(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * p))]


async def http_worker(client, base, headers, paths, stop_at, lat, status):
    i = 0
    while time.monotonic() < stop_at:
        path = paths[i % len(paths)]
        i += 1
        t0 = time.monotonic()
        try:
            r = await client.get(base + path, headers=headers if path.startswith("/api") else None, timeout=30)
            code = r.status_code
        except Exception as e:
            code = type(e).__name__
        lat.append(time.monotonic() - t0)
        status[code] = status.get(code, 0) + 1


async def ws_worker(url, stop_at, connect_times, results, delay):
    import websockets

    await asyncio.sleep(delay)
    t0 = time.monotonic()
    try:
        async with websockets.connect(url, open_timeout=20, max_size=2**20) as ws:
            connect_times.append(time.monotonic() - t0)
            results["connected"] += 1
            while time.monotonic() < stop_at:
                try:
                    await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
            results["held"] += 1
    except Exception as e:
        results["failed"] += 1
        results["errors"][type(e).__name__] = results["errors"].get(type(e).__name__, 0) + 1


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="for example https://playsphere.onrender.com")
    ap.add_argument("--email", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--http", type=int, default=5, help="requests running at the same time")
    ap.add_argument("--ws", type=int, default=20, help="chat sockets to keep open")
    ap.add_argument("--ramp", type=float, default=20, help="new sockets per second")
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--path", action="append", default=[], help="extra GET path to test, for example /api/v1/reels/feed")
    ap.add_argument("--yes", action="store_true", help="skip the safety question")
    a = ap.parse_args()
    base = a.base.rstrip("/")

    if not a.yes and "localhost" not in base and "127.0.0.1" not in base:
        if input(f"This will put real load on {base}. Type YES to continue: ").strip() != "YES":
            sys.exit("Cancelled.")

    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=a.http + 5)) as client:
        t0 = time.monotonic()
        r = await client.post(base + "/api/v1/auth/login", json={"email": a.email, "password": a.password}, timeout=60)
        if r.status_code != 200:
            sys.exit(f"Login failed ({r.status_code}): {r.text[:200]}")
        token = r.json()["access_token"]
        print(f"Logged in in {time.monotonic() - t0:.1f}s (first call can be slow if the server was asleep)")
        headers = {"Authorization": f"Bearer {token}"}
        paths = ["/health", "/api/v1/auth/me"] + a.path

        ws_url = base.replace("https://", "wss://").replace("http://", "ws://") + f"/ws/dm?token={token}"
        stop_at = time.monotonic() + a.seconds
        lat, status = [], {}
        connect_times, results = [], {"connected": 0, "held": 0, "failed": 0, "errors": {}}

        tasks = [http_worker(client, base, headers, paths, stop_at, lat, status) for _ in range(a.http)]
        tasks += [ws_worker(ws_url, stop_at, connect_times, results, i / max(a.ramp, 1)) for i in range(a.ws)]
        print(f"Running {a.seconds}s: {a.http} parallel HTTP workers, {a.ws} sockets...")
        t_start = time.monotonic()
        await asyncio.gather(*tasks)
        took = time.monotonic() - t_start

    ok = sum(v for k, v in status.items() if isinstance(k, int) and k < 400)
    total = sum(status.values())
    print("\n===== HTTP =====")
    print(f"requests: {total}  ({total / took:.1f} per second)   successful: {ok}  ({100 * ok / max(total, 1):.1f}%)")
    print(f"answers by status: {status}")
    if lat:
        print(f"time per request: median {statistics.median(lat) * 1000:.0f} ms | p95 {pct(lat, .95) * 1000:.0f} ms | p99 {pct(lat, .99) * 1000:.0f} ms | slowest {max(lat) * 1000:.0f} ms")
    print("\n===== WebSockets =====")
    print(f"asked for {a.ws}: connected {results['connected']}, stayed open to the end {results['held']}, failed {results['failed']}")
    if connect_times:
        print(f"time to connect: median {statistics.median(connect_times) * 1000:.0f} ms | p95 {pct(connect_times, .95) * 1000:.0f} ms")
    if results["errors"]:
        print(f"errors: {results['errors']}")
    print("\nVerdict (rough):")
    bad = (total - ok) / max(total, 1) > 0.02 or results["failed"] > 0.02 * max(a.ws, 1) or pct(lat, .95) > 1.5
    print("  Too much for this server (errors or slow answers). Your comfortable limit is lower than this test." if bad
          else "  Handled this load fine. Raise the numbers a little and test again.")


if __name__ == "__main__":
    asyncio.run(main())
