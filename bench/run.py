"""Benchmark suite: framework overhead per request, in-process.

Calls each ASGI app directly with a fake scope, receive, and send. No server
and no network, so results measure popplers itself and stay comparable
between runs on the same machine.

Run it from the repo root:

    PYTHONPATH=. python3 bench/run.py          # run, compare to latest save
    PYTHONPATH=. python3 bench/run.py --save   # run and save results
    PYTHONPATH=. python3 bench/run.py --save --label "after router change"

Differences under about 5% are run-to-run noise.
"""

import argparse
import asyncio
import json
import statistics
import time
from datetime import datetime
from pathlib import Path

import popplers

RESULTS = Path(__file__).parent / "results"
ITERATIONS = 20_000
ROUNDS = 7


def main():
    parser = argparse.ArgumentParser(description="popplers benchmark suite")
    parser.add_argument("--save", action="store_true", help="save results")
    parser.add_argument("--label", default="", help="note saved with results")
    args = parser.parse_args()

    results = {name: asyncio.run(measure(**case)) for name, case in CASES.items()}
    baseline = latest_saved()
    report(results, baseline)

    if args.save:
        save(results, args.label)


async def measure(app, scope):
    """Time `app` on `scope`: the median of several rounds, in µs/request."""
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    for _ in range(ITERATIONS // 10):  # warm up
        await app(scope, receive, send)

    rounds = []
    for _ in range(ROUNDS):
        start = time.perf_counter_ns()
        for _ in range(ITERATIONS):
            await app(scope, receive, send)
        rounds.append((time.perf_counter_ns() - start) / ITERATIONS / 1000)

    return statistics.median(rounds)


def report(results, baseline):
    """Print each case's time and requests/second, with change vs baseline."""
    if baseline:
        print(f"compared to {baseline['saved_at']} {baseline['label']}".rstrip())
    print(f"{'case':<24}{'µs/req':>10}{'req/s':>12}{'change':>10}")

    for name, micros in results.items():
        change = ""
        before = (baseline or {}).get("results", {}).get(name)
        if before:
            change = f"{(micros - before) / before:+.1%}"
        print(f"{name:<24}{micros:>10.2f}{1_000_000 / micros:>12,.0f}{change:>10}")


def latest_saved():
    """The most recently saved results, or None."""
    saved = sorted(RESULTS.glob("suite-*.json"))
    if not saved:
        return None

    return json.loads(saved[-1].read_text())


def save(results, label):
    RESULTS.mkdir(exist_ok=True)
    now = datetime.now()
    path = RESULTS / f"suite-{now:%Y%m%d-%H%M%S}.json"
    data = {"saved_at": now.isoformat(timespec="seconds"), "label": label, "results": results}
    path.write_text(json.dumps(data, indent=2) + "\n")
    print(f"saved {path.relative_to(Path.cwd())}")


def http_scope(path, method="GET"):
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"localhost:8000"), (b"accept", b"*/*")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }


# The floor: a bare ASGI app that answers "pong" with nothing in between.
async def raw_asgi(scope, receive, send):
    await send({
        "type": "http.response.start",
        "status": 200,
        "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", b"5")],
    })
    await send({"type": "http.response.body", "body": b"pong\n"})


class PingHandler(popplers.Handler):
    async def get(self, request):
        return popplers.Response("pong\n")


router = popplers.Router(routes=[("/ping", "GET", PingHandler)])
app = popplers.App(router=router)

CASES = {
    "raw_asgi_ping": {"app": raw_asgi, "scope": http_scope("/ping")},
    "ping": {"app": app, "scope": http_scope("/ping")},
    "not_found": {"app": app, "scope": http_scope("/nope")},
}


if __name__ == "__main__":
    main()
