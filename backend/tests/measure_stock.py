"""Run with backend/.venv/Scripts/python.exe -m backend.tests.measure_stock."""

# ruff: noqa: E402
import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import logging
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

# Set fixture configuration before importing the environment-backed application.
os.environ["TWELVE_DATA_API_KEY"] = "measurement-fixture-key"
os.environ["TWELVE_DATA_BASE_URL"] = "https://provider.invalid"

import httpx
from fastapi.testclient import TestClient
from backend.app.main import create_app
from backend.app.services.twelve_data import TwelveDataProvider
from backend.tests.test_stocks import HISTORY_PAYLOAD, QUOTE_PAYLOAD

ROOT = Path(__file__).resolve().parents[2]
SEARCH = {
    "data": [
        {
            "symbol": "aapl",
            "instrument_name": "Apple Inc",
            "instrument_type": "Common Stock",
        }
    ]
}
URLS = {
    "search": "/api/stocks/search?q=AAPL",
    "quote": "/api/stocks/AAPL/quote",
    "history": "/api/stocks/AAPL/history?range=1M",
}
TTLS = {"search": 300, "quote": 30, "history": 600}


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


def payload(request):
    return {
        "/symbol_search": SEARCH,
        "/quote": QUOTE_PAYLOAD,
        "/time_series": HISTORY_PAYLOAD,
    }[request.url.path]


@contextmanager
def session(handler=None, uncached=False):
    calls, clock = [], Clock()

    def transport(request):
        calls.append(
            {
                "path": request.url.path,
                "params": dict(request.url.params),
                "clock": clock.value,
            }
        )
        return (
            handler(request, len(calls))
            if handler
            else httpx.Response(200, json=payload(request))
        )

    app = create_app(transport=httpx.MockTransport(transport))
    with TestClient(app) as client:
        # Test-only clock injection using the app's lifespan-owned mock client.
        provider = TwelveDataProvider(app.state.stock_provider._client, clock=clock)
        app.state.stock_provider = provider
        if uncached:
            for cache in (
                provider._search_cache,
                provider._quote_cache,
                provider._history_cache,
            ):
                cache._ttl_seconds = 0
        yield client, calls, clock, provider


def valid(kind, response):
    if response.status_code != 200:
        return False
    data = response.json()
    if kind == "search":
        return data["results"] == [
            {
                "symbol": "AAPL",
                "display_symbol": "AAPL",
                "name": "Apple Inc",
                "type": "Common Stock",
            }
        ]
    if kind == "quote":
        return (
            data["symbol"] == "AAPL"
            and data["current_price"] == 213.49
            and data["volume"] == 75000000
        )
    return [r["date"] for r in data["records"]] == ["2024-07-03", "2024-07-04"] and [
        r["close"] for r in data["records"]
    ] == [213.49, 215.5]


async def concurrent_misses():
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)  # Deliberately yield so all cold requests enter.
        return httpx.Response(200, json=QUOTE_PAYLOAD)

    async with httpx.AsyncClient(
        base_url="https://provider.invalid", transport=httpx.MockTransport(handler)
    ) as client:
        provider = TwelveDataProvider(client)
        results = await asyncio.gather(*(provider.quote("AAPL") for _ in range(8)))
        return {
            "layer": "provider service with yielding mock transport",
            "attempts": 8,
            "upstreamCalls": calls,
            "validResults": sum(r.current_price == 213.49 for r in results),
            "limitation": "Observation of uncoalesced misses, not a throughput benchmark.",
        }


def run(samples, output):
    logging.disable(logging.CRITICAL)
    checks, expiry, rows = [], [], []

    def check(name, passed, **detail):
        checks.append(dict(name=name, passed=bool(passed), **detail))

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    report = {
        "schemaVersion": 1,
        "utc": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "commit": git("rev-parse", "HEAD"),
            "dirty": bool(git("status", "--porcelain")),
            "python": sys.version,
            "os": platform.platform(),
            "processors": os.cpu_count(),
            "layer": "in-process ASGI via TestClient, mocked provider; not loopback HTTP or real-provider latency",
            "dependencies": {
                p: importlib.metadata.version(p)
                for p in ("fastapi", "httpx", "starlette", "pydantic")
            },
            "sourceSha256": {
                str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [
                    *sorted((ROOT / "backend/app").rglob("*.py")),
                    Path(__file__),
                    ROOT / "backend/tests/test_stocks.py",
                ]
            },
        },
        "checks": checks,
        "expiry": expiry,
        "samples": rows,
        "limitations": [
            "Fictional fixtures; no real provider calls, quota, adoption or deployment verification.",
            "Mock responses do not establish actual typo/fuzzy matching, market coverage or financial accuracy.",
            "Configured 300/30/600 second TTLs are freshness policies, not measured speedups.",
            "Frontend debounce/cancellation/rendering and provider network time are not measured.",
        ],
    }
    try:
        for kind, ttl in TTLS.items():
            for offset in (-0.001, 0, 0.001):
                with session() as (client, calls, clock, _):
                    first = client.get(URLS[kind])
                    clock.value = ttl + offset
                    second = client.get(URLS[kind])
                    expected_calls = 1 if offset < 0 else 2
                    item = {
                        "kind": kind,
                        "ttl": ttl,
                        "secondRequestAt": clock.value,
                        "expectedUpstreamCalls": expected_calls,
                        "upstreamCalls": len(calls),
                        "statuses": [first.status_code, second.status_code],
                    }
                    expiry.append(item)
                    check(
                        f"{kind} expiry offset {offset}",
                        len(calls) == expected_calls
                        and valid(kind, first)
                        and valid(kind, second),
                        **item,
                    )

        normalized = {
            "search": "/api/stocks/search?q=%20aapl%20",
            "quote": "/api/stocks/%20aapl%20/quote",
            "history": "/api/stocks/%20aapl%20/history?range=1M",
        }
        for kind in URLS:
            with session() as (client, calls, _, _):
                client.get(URLS[kind])
                response = client.get(normalized[kind])
                check(
                    f"{kind} whitespace/case uses same cache key",
                    valid(kind, response) and len(calls) == 1,
                    calls=calls,
                )

        comparison = {}
        for uncached in (False, True):
            with session(uncached=uncached) as (client, calls, _, _):
                sequence = []
                for _ in range(2):
                    for kind in URLS:
                        response = client.get(URLS[kind])
                        sequence.append(
                            {
                                "kind": kind,
                                "status": response.status_code,
                                "validated": valid(kind, response),
                            }
                        )
                comparison["zeroTtlBaseline" if uncached else "normalTtl"] = {
                    "sequence": sequence,
                    "upstreamCalls": len(calls),
                    "calls": calls,
                }
                check(
                    "six-request workload "
                    + ("zero TTL" if uncached else "normal TTL"),
                    all(r["validated"] for r in sequence)
                    and len(calls) == (6 if uncached else 3),
                    upstreamCalls=len(calls),
                )
        report["cacheComparison"] = comparison

        def broken(mode, request):
            if mode == "timeout":
                raise httpx.ReadTimeout("fixture timeout", request=request)
            if mode == "network":
                raise httpx.ConnectError("fixture connection failure", request=request)
            if mode == "http429":
                return httpx.Response(429, json={"status": "error", "code": 429})
            if mode == "http500":
                return httpx.Response(500, json={"status": "error", "code": 500})
            if mode == "http200_error429":
                return httpx.Response(200, json={"status": "error", "code": 429})
            if mode == "http200_error404":
                return httpx.Response(200, json={"status": "error", "code": 404})
            if mode == "invalid_json":
                return httpx.Response(200, text="not JSON")
            return httpx.Response(
                200,
                json={
                    **QUOTE_PAYLOAD,
                    "close": {
                        "nan": "NaN",
                        "infinity": "Infinity",
                        "malformed": "oops",
                    }[mode],
                },
            )

        for mode in (
            "timeout",
            "network",
            "http429",
            "http500",
            "http200_error429",
            "http200_error404",
            "invalid_json",
            "nan",
            "infinity",
            "malformed",
        ):

            def handler(request, count, mode=mode):
                return (
                    broken(mode, request)
                    if count == 1
                    else httpx.Response(200, json=QUOTE_PAYLOAD)
                )

            with session(handler) as (client, calls, _, _):
                responses = [client.get(URLS["quote"]) for _ in range(3)]
                expected = (
                    404
                    if mode.endswith("404")
                    else 429
                    if mode.endswith("429")
                    else 502
                )
                code = (
                    "stock_not_found"
                    if expected == 404
                    else "provider_rate_limit"
                    if expected == 429
                    else "provider_unavailable"
                )
                check(
                    "error then recovery " + mode,
                    responses[0].status_code == expected
                    and responses[0].json().get("detail", {}).get("code") == code
                    and all(valid("quote", r) for r in responses[1:])
                    and len(calls) == 2,
                    statuses=[r.status_code for r in responses],
                    firstBody=responses[0].json(),
                    upstreamCalls=len(calls),
                    expectedStatus=expected,
                )

        with session(lambda request, count: httpx.Response(200, json={"data": []})) as (
            client,
            calls,
            _,
            _,
        ):
            responses = [client.get(URLS["search"]) for _ in range(2)]
            check(
                "empty search result cached intentionally",
                all(r.json() == {"results": []} for r in responses) and len(calls) == 1,
                upstreamCalls=len(calls),
            )
        with session() as (client, calls, _, _):
            response = client.get("/api/stocks/AAPL/history?range=1W")
            response2 = client.get("/api/stocks/AAPL/history?range=1Y")
            check(
                "distinct history ranges use separate entries",
                valid("history", response)
                and valid("history", response2)
                and len(calls) == 2,
                calls=calls,
            )
            report["normalizationExample"] = {
                "input": HISTORY_PAYLOAD,
                "output": response.json(),
                "quoteInput": QUOTE_PAYLOAD,
                "quoteOutput": client.get(URLS["quote"]).json(),
            }
        with session() as (client, calls, _, _):
            responses = [
                client.get("/api/stocks/search?q=%20%20"),
                client.get("/api/stocks/AAPL/history?range=INVALID"),
            ]
            check(
                "invalid local inputs avoid upstream",
                all(r.status_code == 422 for r in responses) and not calls,
                statuses=[r.status_code for r in responses],
                upstreamCalls=len(calls),
            )

        summaries = {}
        for kind in URLS:
            for mode in ("hit", "miss"):
                with session() as (client, calls, clock, _):
                    warm = client.get(URLS[kind])
                    samples_for_workload = []
                    for i in range(samples):
                        if mode == "miss":
                            clock.value += TTLS[kind] + 1
                        before = len(calls)
                        start = time.perf_counter_ns()
                        response = client.get(URLS[kind])
                        elapsed = (time.perf_counter_ns() - start) / 1e6
                        passed = valid(kind, response) and len(calls) - before == (
                            1 if mode == "miss" else 0
                        )
                        row = {
                            "kind": kind,
                            "cacheState": mode,
                            "status": response.status_code,
                            "milliseconds": elapsed,
                            "responseBytes": len(response.content),
                            "upstreamCalls": len(calls) - before,
                            "validated": passed,
                        }
                        rows.append(row)
                        samples_for_workload.append(row)
                    values = sorted(
                        r["milliseconds"]
                        for r in samples_for_workload
                        if r["validated"]
                    )
                    summaries[f"{kind}_{mode}"] = {
                        "attempts": samples,
                        "validatedSuccesses": len(values),
                        "failures": samples - len(values),
                        "medianMs": statistics.median(values) if values else None,
                        "p95Ms": values[math.ceil(0.95 * len(values)) - 1]
                        if values
                        else None,
                        "untimedWarmupStatus": warm.status_code,
                        "upstreamCallsIncludingWarmup": len(calls),
                    }
        report["timings"] = summaries
        report["concurrentMisses"] = asyncio.run(concurrent_misses())
        check(
            "eight cold service requests produce valid results",
            report["concurrentMisses"]["validResults"] == 8,
            **report["concurrentMisses"],
        )
        report["summary"] = {
            "checks": len(checks),
            "passed": sum(c["passed"] for c in checks),
            "failed": sum(not c["passed"] for c in checks),
            "timedRequests": len(rows),
            "validatedTimingFailures": sum(not r["validated"] for r in rows),
        }
    except Exception as error:
        report["fatalError"] = repr(error)
    target = ROOT / output
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(target),
                "summary": report.get("summary"),
                "fatalError": report.get("fatalError"),
            },
            indent=2,
        )
    )
    return int(
        bool(
            report.get("fatalError")
            or any(not c["passed"] for c in checks)
            or any(not r["validated"] for r in rows)
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=50)
    parser.add_argument(
        "--output", default="measurement-results/stock-baseline-01.json"
    )
    args = parser.parse_args()
    if not 2 <= args.samples <= 500:
        parser.error("samples must be 2..500")
    raise SystemExit(run(args.samples, Path(args.output)))
