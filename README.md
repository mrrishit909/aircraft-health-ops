# AI Aviation Maintenance & Aircraft Health

For an airline's maintenance control: it watches each engine's takeoff telemetry for degradation before the fault codes fire,
estimates remaining useful life with a band and a population baseline beside it, finds the hangar night that avoids an aircraft on
the ground, and keeps the mechanic's finding as evidence that feeds the fleet's reliability record.

Built from blueprint 12 of "Advanced Engineering Build Book, Volume III" as a **vertical slice**: the demo scenario end to end,
with the platform parts real and the rest listed under [Not built](#not-built-and-why).

**The fleet, its engines, flights, telemetry, fault codes and maintenance history come from a simulator in this repository, with one
failure mode (compressor wear) that follows a smooth curve with noise. Nothing is a real aircraft, engine or sensor, and nothing here
is airworthiness advice. Every removal is a proposal that a person performs and records.**

## Run it

```bash
docker compose up --build        # migrates, seeds, serves http://localhost:8222/ui/ with one worker
docker compose run --rm test     # 11 tests against a throwaway database (about 6 s)
```

Open http://localhost:8222/ui/ and press **Run all steps** (about 5 seconds), or `make bootstrap demo`.
Demo tokens (local only): `air-maintenance_manager-demo`, `air-engineer-demo`, `air-viewer-demo`. Run `make reset` before a second demo run.

## The demo, step by step

1. Day 180 of an invented fleet: 40 aircraft, 80 HPC modules, 23,008 flights with six takeoff metrics each, 2,689 fault codes (a seventh spurious), two unscheduled removals in the history. An anomaly model (PCA on 37,000 healthy flights, a stand-in for the blueprint's autoencoder and labelled as one), a health index and a remaining-life estimate for every engine. The response names the engine that really fails in the next 45 days, which the models never see.
2. The watch-list aircraft, RB-101. Engine 1's EGT margin trend is at 9 °C with 6,797 cycles on wing, health index 0.02, anomaly score 1.5 and sustained for 582 cycles; 556 EGT fault codes on record. Engine 2 is ordinary. The real margin, 8.8 °C, is shown beside the trend. A pilot's fault report is attached to the engine; a telemetry post has two samples refused as already stored and one as impossible.
3. Remaining life for the worn module: P50 68 cycles (21 days), band 60–139, from a line over three windows on the smoothed margin. The fleet Weibull says 4,567, because it knows the population and not the engine, and the page says that two removals barely identify it. The truth is 43 cycles: outside the band, and the page says why: a line fitted to a steepening curve is optimistic late in life.
4. The planner: one candidate with P10 life inside 30 days; the hangar night tomorrow at the hub (two slots, the aircraft sleeps there, two modules in stock) at an expected cost of $4,948 against an 82% chance of failing in the horizon otherwise. The truth: the engine fails on day 13; the slot comes first. The work order is a proposal.
5. The mechanic performs it and records the finding, blade tip erosion confirmed. The module is swapped, the stock drops to one, and the chapter's Weibull is refitted with the third event; the reliability view shows removals, MTBUR, findings and the survival curve with its caveat.
6. The audit log, in a hash chain.

## Architecture

```mermaid
flowchart LR
  UI[Web UI: trends, RUL, plan] --> API
  subgraph API[FastAPI monolith]
    FD[flight-data-ingestion + fault codes]
    HI[health-index + anomaly: PCA]
    RL[rul-model: line + bootstrap, Weibull baseline]
    MP[maintenance-planner: CP-SAT]
    WO[work orders + feedback]
    RA[reliability analytics]
  end
  subgraph W[worker]
    LD[fleet load: history + models]
  end
  API -->|tenant tx, RLS| PG[(PostgreSQL 16)]
  W --> PG
```

| Piece | How it works |
|---|---|
| Simulator (`ah/world.py`) | Each module's margin falls as a power of cycles over its own life, slowly then faster; takeoff metrics follow the wear with noise; fault codes on fixed thresholds plus spurious ones; removal when the margin is gone, a fresh module after; a weekly overnight pattern per aircraft; other chapters' maintenance for the reliability tables. |
| Anomaly | PCA (two components) on four takeoff metrics fitted on flights whose smoothed margin was above 40; reconstruction error over the healthy 99th percentile; sustained when it stays above 1 for ten flights. |
| Health and RUL | EWMA of the margin → health index 0..1; a line on the last 150, 300 and 450 cycles projected to the threshold, residual bootstrap pooled across windows for the band. The Weibull (right-censored MLE) gives the population's conditional quantiles as the baseline. |
| Planner | CP-SAT: for each candidate a hangar night where its aircraft sleeps, or none; slots per night and modules available by day are constraints; the objective is AOG cost × chance of failing before the slot plus life given up, against AOG × chance of failing in the horizon. |
| Feedback | A proposed action is performed with a finding; the module is swapped, stock decremented, the Weibull refitted with the finding counted as an event. |
| Platform | Row-level security per operator, Postgres job queue, Idempotency-Key replay, hash-chained audit log, `/metrics`. |

## Data model

`migrations/002_aviation.sql` follows the blueprint (aircraft, components, flights, telemetry, faults, maintenance_actions,
health_predictions); additions are marked `(+)`: fleets (seed and clock), parts_inventory, engine position on telemetry and
components, planning and feedback fields on actions, evidence on predictions.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/v1/flights/{id}/telemetry` | Takeoff summaries per metric and engine; impossible values and duplicates refused |
| POST | `/v1/faults` | A fault code, attached to an engine when it names a position |
| GET | `/v1/aircraft/{id}/health` | Both engines: trend, health index, anomaly, RUL, Weibull, the truth |
| GET | `/v1/components/{id}/rul` | Remaining life with band, evidence stored, chance of failure by day |
| POST | `/v1/maintenance/plan` | Hangar nights for engines at risk (CP-SAT); proposed work orders |
| POST | `/v1/actions/{id}/feedback` | The mechanic's finding; swap, stock, Weibull refit |
| GET | `/v1/reliability/ata/{chapter}` | Weibull, MTBUR, findings, survival curve |
| POST | `/v1/fleet:load` | (+) 202 + job: load the fleet and fit the models |

Contract: [`docs/openapi.json`](docs/openapi.json).

## Measured

[`docs/evaluation.md`](docs/evaluation.md) (`python -m ah.evaluate`, eight fleets the demo never uses) and
[`docs/performance.md`](docs/performance.md).

| Component | Result | Baseline |
|---|---|---|
| Detection lead before removal | about 490 cycles (sustained anomaly) | first genuine fault code about 530 cycles: no earlier |
| RUL error 10 days before failure | 3–27 cycles, optimistic | Weibull 1,700–1,800 cycles |
| RUL band coverage | about 40% | an 80% band: too narrow |
| Planner rule, 20 days out | 5 of 6 failing engines called, all in time | about 58 cycles of life given up each |

Three things these numbers say plainly. In this world the EGT margin is the signal, so a fixed fault threshold catches the decline
about as early as the anomaly score; the score's gain is fewer false alarms and a smooth number, not lead. The RUL line is close
near failure and optimistic late, and its band is too narrow; the planner uses the P10 for that reason. And six failures across
eight fleets are small numbers, which the evaluation says first.

## The hardest tradeoff

Using the engine's own trend against the fleet's curve. The Weibull is what reliability engineering has always used, and with two
removals it says a worn engine has 4,500 cycles left; the trend says 68. The trend is right here and the page says so, but it is
right because this world has one failure mode that shows in the margin; a real engine can fail in ways the margin never shows, and
then the population curve is all there is. The slice keeps both on the page, names which is which, and lets the planner act on the
trend's P10 while the mechanic's finding goes back to the population record so the curve improves one removal at a time.

## Threat model (summary)

| Threat | Mitigation here | Gap |
|---|---|---|
| A bad or duplicated telemetry value | Per-metric ranges; a value already stored for the flight is refused; the batch audited | No source authentication beyond the API token |
| A removal done on a model's say-so | The plan writes proposals; a person performs and records the finding; the proposal cannot be closed twice | One signature, no independent review |
| A prediction nobody can trace | Every RUL read stores the fit, the windows, the anomaly score, the flights used and the baseline as evidence | Evidence is a JSON record, not a signed document |
| One operator seeing another's fleet | Row-level security on every table; tested through the API and directly in the database | |

## Not built, and why

- **FDR/QAR decoding and flight-phase segmentation**: the simulator emits one takeoff summary per flight.
- **The autoencoder**: PCA with two components does the same job on four metrics and is labelled a stand-in.
- **Survival models with covariates**: a right-censored Weibull is fitted; with two or three events nothing richer is identified.
- **More failure modes**: compressor wear is the only one; the evaluation says so first.
- **An M&E system adapter and regulatory paperwork**: work orders are rows with a status and a finding.
- **Kafka, Redis, OpenTelemetry, Grafana, MLflow, Terraform, CI, SSO, a Next.js front end**: not needed to prove the slice; no cloud account used.

## Commercial sketch

Buyer: airlines, MROs, fleet operators. Pricing shape from the blueprint: per aircraft per month, an enterprise fleet licence, an MRO
analytics module, private deployment. The blueprint says regulatory workflows stay human-controlled; here nothing is removed until a
person records that it was.

## Layout

```
core/        platform kit: db + RLS, jobs, audit chain, HTTP, scenario runner, load test
ah/          world (fleet, degradation, telemetry, faults), engine (health, anomaly, RUL, Weibull, planner), api, seed, evaluate
migrations/  forward-only SQL          web/   UI, scenario.json, demo.json (recorded run)
tests/       11 tests                  docs/  evaluation.md, performance.md, openapi.json
```
