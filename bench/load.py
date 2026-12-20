"""Compare frameworks end to end, over real HTTP.

Starts each framework under its server, one at a time, and hits it with oha
(`brew install oha`). ASGI apps run under uvicorn with uvloop and httptools,
and popplers also under Granian (Rust); Tornado runs on its own server. One process each, so this compares a single
core per framework. Numbers include the server and the network stack, so
they're noisier than run.py and compare.py.

Run it from the repo root:

    PYTHONPATH=. uv run --with "uvicorn[standard]" --with granian \\
        --with starlette --with fastapi --with django --with tornado \\
        bench/load.py
    ... bench/load.py --duration 30 --connections 128
    ... bench/load.py --save --label "after router change"
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BENCH = Path(__file__).parent
RESULTS = BENCH / "results"
PORT = 8765

# Row name: (framework, server).
SERVERS = {
    "popplers": ("popplers", "uvicorn"),
    "popplers/granian": ("popplers", "granian"),
    "starlette": ("starlette", "uvicorn"),
    "fastapi": ("fastapi", "uvicorn"),
    "django": ("django", "uvicorn"),
    "tornado": ("tornado", "tornado"),
}

def main():
    parser = argparse.ArgumentParser(description="popplers HTTP load comparison")
    parser.add_argument("--duration", type=int, default=10, help="seconds per run")
    parser.add_argument("--connections", type=int, default=64)
    parser.add_argument("--save", action="store_true", help="save results")
    parser.add_argument("--label", default="", help="note saved with results")
    args = parser.parse_args()

    print(f"{args.duration}s per run, {args.connections} connections\n")
    print(f"{'framework':<18}{'req/s':>12}{'p50 ms':>10}{'p99 ms':>10}")

    results = {}
    for name, (framework, server) in SERVERS.items():
        with serve(framework=framework, server=server):
            stats = load(
                url=f"http://127.0.0.1:{PORT}/ping",
                duration=args.duration,
                connections=args.connections,
            )
        results[name] = stats
        print(
            f"{name:<18}{stats['rps']:>12,.0f}"
            f"{stats['p50_ms']:>10.2f}{stats['p99_ms']:>10.2f}"
        )

    if args.save:
        save(results, args)


class serve:
    """Run one framework's server for the duration of a `with` block."""

    def __init__(self, framework, server):
        match server:
            case "uvicorn":
                self.command = [
                    sys.executable, "-m", "uvicorn", f"apps:{framework}_app",
                    "--app-dir", str(BENCH),
                    "--port", str(PORT),
                    "--log-level", "warning",
                    "--no-access-log",
                ]
            case "granian":
                self.command = [
                    sys.executable, "-m", "granian", f"apps:{framework}_app",
                    "--interface", "asgi",
                    "--working-dir", str(BENCH),
                    "--host", "127.0.0.1",
                    "--port", str(PORT),
                    "--workers", "1",
                    "--log-level", "warning",
                    "--no-access-log",
                ]
            case "tornado":
                self.command = [sys.executable, str(BENCH / "apps.py"), "tornado", str(PORT)]

    def __enter__(self):
        env = {**os.environ, "PYTHONPATH": f"{BENCH.parent}{os.pathsep}{BENCH}"}
        self.process = subprocess.Popen(self.command, env=env)
        wait_until_up(f"http://127.0.0.1:{PORT}/ping")
        return self

    def __exit__(self, *exc):
        self.process.terminate()
        self.process.wait(timeout=10)


def wait_until_up(url, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except OSError:
            time.sleep(0.1)

    raise RuntimeError(f"Server didn't come up at {url}")


def load(url, duration, connections):
    """Run oha against `url` and return requests/second and latency."""
    output = subprocess.run(
        [
            "oha", url,
            "-z", f"{duration}s",
            "-c", str(connections),
            "--no-tui",
            "--output-format", "json",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    data = json.loads(output)

    return {
        "rps": data["summary"]["requestsPerSec"],
        "p50_ms": data["latencyPercentiles"]["p50"] * 1000,
        "p99_ms": data["latencyPercentiles"]["p99"] * 1000,
        "success_rate": data["summary"]["successRate"],
    }


def save(results, args):
    RESULTS.mkdir(exist_ok=True)
    now = datetime.now()
    path = RESULTS / f"load-{now:%Y%m%d-%H%M%S}.json"
    data = {
        "saved_at": now.isoformat(timespec="seconds"),
        "label": args.label,
        "duration": args.duration,
        "connections": args.connections,
        "results": results,
    }
    path.write_text(json.dumps(data, indent=2) + "\n")
    print(f"\nsaved {path.relative_to(Path.cwd())}")


if __name__ == "__main__":
    main()
