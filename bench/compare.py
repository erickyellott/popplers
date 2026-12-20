"""Compare popplers to other ASGI frameworks, in-process.

The same harness as run.py: each app is called directly with a fake scope,
receive, and send, so this measures framework code only. Tornado isn't ASGI,
so it's only in load.py.

Run it from the repo root:

    PYTHONPATH=. uv run --with starlette --with fastapi --with django \\
        --with tornado bench/compare.py
"""

import asyncio

import apps
import run

FRAMEWORKS = {
    "raw_asgi": run.raw_asgi,
    "popplers": apps.popplers_app,
    "starlette": apps.starlette_app,
    "fastapi": apps.fastapi_app,
    "django": apps.django_app,
}


def main():
    print(f"{'framework':<12}{'µs/req':>10}{'req/s':>12}{'vs popplers':>14}")

    results = {
        name: asyncio.run(run.measure(app=app, scope=run.http_scope("/ping")))
        for name, app in FRAMEWORKS.items()
    }
    for name, micros in results.items():
        ratio = micros / results["popplers"]
        print(f"{name:<12}{micros:>10.2f}{1_000_000 / micros:>12,.0f}{ratio:>13.2f}x")


if __name__ == "__main__":
    main()
