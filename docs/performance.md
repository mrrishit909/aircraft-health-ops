# Performance

Docker stack (one uvicorn process, one worker, Postgres 16) after the demo: 40 aircraft, 80 engines, 23,008 flights, 276,096
telemetry values, 2,689 fault codes. Reproduce with `make demo`, then `make load-test`.

## Reads: one aircraft's health, one module's RUL and a chapter's reliability, in rotation, closed loop, 10 s per level

| Concurrency | Requests | Throughput | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|---|
| 1 | 1653 | 165.3 req/s | 6.5 ms | 9.3 ms | 10.2 ms | 0.00% |
| 8 | 1981 | 197.5 req/s | 38.7 ms | 55.4 ms | 63.3 ms | 0.00% |
| 32 | 1585 | 156.5 req/s | 158.1 ms | 185.1 ms | 194.9 ms | 0.00% |

Target from the blueprint: p95 under 500 ms for reads: met. The health, RUL and Weibull of every engine are computed once per clock and
kept in memory (the clock moves only when the fleet is loaded or advanced), so the health view serialises a 150-point series and the
RUL view does one lookup plus a write of the prediction the first time it is read. The reliability view refits the Weibull from the
maintenance rows on every call (a few milliseconds).

## Compute (in-process, one core)

| Work | Time |
|---|---|
| Six months of a fleet: 28,000 flights, 340,000 telemetry values | 0.4 s |
| Per-engine series for the fleet | 0.1 s |
| Anomaly model on 37,000 healthy flights | under 0.1 s |
| Health, RUL (300 bootstrap fits × 3 windows) and Weibull for 80 engines | 2 s |
| Maintenance plan, CP-SAT | under 0.5 s |
| Evaluation: eight fleets | about 3 s |

Not measured: raw flight-data records (thousands of samples a second); the slice works on one takeoff summary per flight.
