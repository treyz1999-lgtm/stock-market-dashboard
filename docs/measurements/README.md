# Stock Market Dashboard — measurement evidence

Collected December 2, 2026 on `feature/measurement-tools`. Application behavior unchanged; added mock-backed collection tooling in `backend/tests/measure_stock.py`. Collection preceded committing/pushing the evidence branch. No real-provider call, deployment check or live KB ingestion is established by this report.

## Reproduce

From the repository root in PyCharm's terminal:

```powershell
backend/.venv/Scripts/python.exe -m backend.tests.measure_stock --samples 50 --output measurement-results/stock-baseline-03.json
backend/.venv/Scripts/python.exe -m pytest backend/tests -q
backend/.venv/Scripts/ruff.exe check backend
```

Uses existing development dependencies. It sets a fictional API key and `.invalid` provider URL before importing the app; all provider clients use `httpx.MockTransport`. Existing local `.env` files are not modified or copied. A fresh isolated app/cache is created for each scenario. No timing loops consume the real provider quota.

## Verified findings

- **28/28 collection checks passed**, and the separate existing **23/23 backend tests passed**. These are overlapping but differently structured evidence; do not sum them into a count of distinct independent scenarios.
- **300/300 timed requests validated** in the final run, 50 each for search/quote/history hit and miss workloads. Initial and post-formatting runs both passed; raw reports are archived here as `stock-baseline-01.json` and `stock-baseline-02.json`. The final run fingerprints the formatted collector source.
- Search, quote and history expiry was verified at TTL minus 0.001 seconds, exactly TTL and TTL plus 0.001 seconds in fresh scenarios using an injected clock. TTLs are 300/30/600 seconds respectively. Each scenario begins with a successful request at clock zero; the second request requires a refresh at or after expiry.
- Case/whitespace variants reuse the same search, quote and history entries through the HTTP routes. Different history ranges use separate entries.
- A fixed six-request sequence (search, quote, history, repeated once) makes **three upstream mock calls with normal TTLs versus six with test-only zero TTLs**. This supports request reuse for that exact workload, not a general production savings percentage or a measured deployed speedup. The zero-TTL setting is harness-only; application TTLs are unchanged.
- Ten quote error/recovery sequences cover timeout, network failure, HTTP429, HTTP500, HTTP200 error JSON (429 and 404), invalid JSON, NaN, infinity and malformed numeric text. Each returns the expected client error, succeeds on retry and caches the later success: three client requests, two provider calls. Failures are not cached as successful quotes in these scenarios.
- Empty search results are cached intentionally. Invalid blank search/range inputs are rejected before upstream work. Existing suite additionally covers company-name lookup, result caps, unknown symbols, history errors and supported date ranges.
- Raw provider strings normalize into typed quote fields; two fixture history records arrive newest-first and return oldest-first with expected closes. Input/output examples are archived. This does not verify live data completeness, deduplication, market accuracy or provider coverage.
- Eight deliberately overlapping cold quote requests at the provider-service layer make **eight upstream calls**, each with valid results. This records the current lack of request coalescing; do not claim one call per concurrent batch or interpret this as a throughput test.

## Timing boundaries

`time.perf_counter_ns` surrounds `TestClient.get`. This is **in-process ASGI with an immediate mock provider**, not a network server benchmark, real Twelve Data latency, deployed cold-start measurement or browser timing. Response JSON validation runs after stopping the timer. Every raw row retains status, bytes, upstream-call delta and validation outcome; medians and nearest-rank p95 use validated successes only.

Each of the six workloads has one untimed warmup. Hit loops leave the injected cache clock unchanged. Miss loops advance that clock beyond TTL before every sample; there is no real-time wait. The payload is identical between hit/miss workloads. The clock policy deliberately models hits or misses, not organic production traffic. See `stock-baseline-02.json` under `timings` and `samples` for values and the timestamp/environment/source revision. Do not infer a production optimization percentage from tiny local fixture timings.

Collected from base `3992e97` with dirty=true: the new collector was uncommitted. Full SHA, runtime/dependency/OS metadata and source fingerprints are saved in JSON. JUnit regression evidence is `backend-tests.xml`. Lint passed. Existing Starlette/httpx TestClient deprecation warning remains; tests still passed. No dependency upgrade was made.

## Remaining optional work

- Browser-level debounce, cancellation, stale-response display and loading/error states using controlled response order. A configured 350ms delay is not measured UI behavior, and browser cancellation does not prove provider work stopped.
- Current hosted search-to-quote-to-history verification and bounded real-provider checks for representative symbols/typos/free-plan coverage, with date/plan/quota context. Mock behavior does not establish fuzzy matching or autocomplete quality.
- Cache-growth/expired-key retention, sustained load, real-network timings or further data-quality cases.
- Request coalescing is a possible future feature; no implementation or reduced concurrent request count is claimed.
- Review/promote qualified results into live KB/context separately when requested.

Required core cache/error/normalization collection is complete for resume evidence. Returning measurements does not imply all frontend/deployment behaviors or optional engineering features are complete. Existing candidate ownership and remembered provider-migration context remain unchanged.
