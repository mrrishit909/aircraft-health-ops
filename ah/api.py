"""Public API (modular monolith). Blueprint services map to: flight-data-ingestion (telemetry in), fault-code-service, component
registry, health-index and RUL (one engine's trend, anomaly score and remaining life with a band), maintenance-planner (CP-SAT over
hangar nights and parts), parts inventory, work orders (maintenance_actions), reliability analytics (Weibull, MTBUR, findings) and
the audit API. Not built: real FDR/QAR decoding, an M&E system adapter, regulatory paperwork. Every removal is a proposal a person decides.

    uvicorn ah.api:app          python -m core.jobs ah.api      # the worker
"""
import datetime
import functools
import uuid
from math import erf, sqrt
from typing import Literal

import numpy as np
from fastapi import Depends, Header, Query
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from core import audit, db, jobs
from core.app import Ctx, Problem, create_app, run

from . import engine, world

READ = {"fleet:read", "jobs:read"}
WORK = READ | {"telemetry:write", "faults:write", "plans:run", "actions:feedback"}
PERMISSIONS = {"viewer": READ, "engineer": WORK, "maintenance_manager": WORK | {"fleet:load", "audit:read"}}
app = create_app("aircraft-health-ops", PERMISSIONS)
auth = app.state.auth
IdemKey = Header(None, alias="Idempotency-Key")
START = datetime.datetime(2026, 4, 6, 0, 0, tzinfo=datetime.timezone.utc)      # day 0 is a Monday
HORIZON_DAYS = 30


def ts(h):
    return START + datetime.timedelta(hours=float(h))


def day_date(d):
    return (START + datetime.timedelta(days=int(d))).date()


def worker_ctx(job):
    return Ctx(job["tenant_id"], uuid.UUID(job["payload"]["actor_id"]), "worker", "system")


def fleet(c):
    f = c.execute("SELECT * FROM fleets").fetchone()
    if not f:
        raise Problem(409, "no_fleet", "load a fleet first: POST /v1/fleet:load")
    return f, world.build(f["model_seed"])


def aid(t, a):
    return uuid.uuid5(t, f"aircraft-{a}")


def eid(t, e):
    return uuid.uuid5(t, f"engine-{e}")


def fid(t, f):
    return uuid.uuid5(t, f"flight-{f}")


def p_fail_by_day(r):
    """A normal on the bootstrap band, read as the chance the engine has failed by each day of the horizon."""
    sd = max(2.0, (r["cycles_p90"] - r["cycles_p10"]) / 2.56)
    return {d: 0.5 * (1 + erf((d * world.CYCLES_PER_DAY - r["cycles_p50"]) / (sqrt(2) * sd))) for d in range(0, HORIZON_DAYS + 1)}


@functools.lru_cache(maxsize=4)
def fleet_health(seed, now_day):
    """Health, RUL and the Weibull baseline for every engine at a clock. Computed once per clock."""
    w = world.build(seed)
    rel = engine.reliability(w, now_day, "72")
    out = {}
    for e in w["engines"]:
        h = engine.health(seed, now_day, e["idx"])
        r = engine.rul(h) if h else None
        base = {q: round(engine.weibull_rul(rel["weibull"], h["cycles"][-1], q)) for q in (0.1, 0.5, 0.9)} if rel["weibull"] and h else None
        out[e["idx"]] = {"health": h, "rul": r, "weibull": base}
    return out, rel


# ---------------------------------------------------------------- load

class LoadIn(BaseModel):
    seed: int = Field(17, ge=0, le=10 ** 6)


@app.post("/v1/fleet:load", status_code=202, tags=["fleet"], summary="(+) Load the invented fleet at day 180: 40 aircraft, 80 engines, six months of flights with takeoff telemetry, fault codes and the maintenance history; fit the anomaly model and the health of every engine")
def load_fleet(body: LoadIn, ctx: Ctx = Depends(auth("fleet:load")), idem: str | None = IdemKey):
    def work(c):
        if c.execute("SELECT 1 FROM fleets LIMIT 1").fetchone():
            raise Problem(409, "fleet_exists")
        return 202, jobs.enqueue(c, ctx, "fleet.load", body.model_dump())
    return run(ctx, idem, body, work)


@jobs.handler("fleet.load")
def load_job(c, job):
    t, seed, now = job["tenant_id"], job["payload"]["seed"], world.NOW_DAY
    w = world.build(seed)
    flid = uuid.uuid5(t, "fleet")
    c.execute("INSERT INTO fleets (id, tenant_id, name, model_seed, now_day, start_date) VALUES (%s,%s,'Riverbend Air RB-200 fleet',%s,%s,%s)", [flid, t, seed, now, START.date()])
    db.load(c, "aircraft", ["id", "tenant_id", "tail_no", "model", "msn", "in_service_date", "sim_index", "overnights"], [(aid(t, a["idx"]), t, a["tail_no"], a["model"], a["msn"], START.date() - datetime.timedelta(days=a["in_service_days_ago"]), a["idx"], a["overnights"]) for a in w["aircraft"]])
    comps = []
    for e in w["engines"]:
        cur = [(f, cyc) for f, cyc, _ in e["margin_path"] if w["flights"][f]["day"] <= now]
        on_wing = cur[-1][1] if cur else 0
        comps.append((eid(t, e["idx"]), t, aid(t, e["aircraft"]), "72", e["part_no"], e["serial_no"], ts(w["flights"][cur[0][0]]["depart_h"]) if cur and cur[0][1] <= 1 else None, 0, e["position"], e["idx"], "installed"))
    db.load(c, "components", ["id", "tenant_id", "aircraft_id", "ata_chapter", "part_no", "serial_no", "installed_at", "cycles_at_install", "position", "sim_index", "status"], comps)
    fl = [f for f in w["flights"] if f["day"] <= now]
    db.load(c, "flights", ["id", "tenant_id", "aircraft_id", "flight_no", "depart_ts", "arrive_ts", "cycles", "sim_index", "day"], [(fid(t, f["idx"]), t, aid(t, f["aircraft"]), f["flight_no"], ts(f["depart_h"]), ts(f["arrive_h"]), 1, f["idx"], f["day"]) for f in fl])
    seen = {f["idx"] for f in fl}
    db.load(c, "telemetry", ["flight_id", "metric", "sample_idx", "value", "unit", "tenant_id", "position"], [(fid(t, f), f"{m}", p, v, world.METRICS[m], t, p) for f, p, m, v in w["telemetry"] if f in seen])
    pos_of = {(e["aircraft"], e["position"]): e["idx"] for e in w["engines"]}
    db.load(c, "faults", ["id", "tenant_id", "aircraft_id", "flight_id", "code", "occurred_at", "severity", "component_id", "source"], [(uuid.uuid5(t, f"fault-{k}"), t, aid(t, x["aircraft"]), fid(t, x["flight"]), x["code"], ts(w["flights"][x["flight"]]["arrive_h"]), x["severity"], eid(t, x["engine"]), "aircraft") for k, x in enumerate(w["faults"]) if x["flight"] in seen])
    db.load(c, "maintenance_actions", ["id", "tenant_id", "aircraft_id", "component_id", "performed_at", "action_type", "finding", "work_order", "ata_chapter", "cycles_on_wing", "unscheduled", "status"],
            [(uuid.uuid5(t, f"ma-{k}"), t, aid(t, x["aircraft"]), eid(t, x["engine"]) if x["engine"] is not None else None, ts(x["day"] * 24 + 22), "removal" if x["ata"] == "72" else "inspection", x["finding"], f"WO-{seed}-{k:04d}", x["ata"], x["cycles_on_wing"], x["unscheduled"], "done") for k, x in enumerate(w["removals"]) if x["day"] <= now])
    db.load(c, "parts_inventory", ["id", "tenant_id", "part_no", "station", "quantity", "lead_days", "unit_cost"], [(uuid.uuid5(t, f"part-{k}"), t, k, "HUB", v["stock_hub"], v["lead_days"], v["cost"]) for k, v in world.PARTS.items()])
    fh, rel = fleet_health(seed, now)
    am = engine.anomaly_model(seed, now)
    worst = sorted([(e, v) for e, v in fh.items() if v["rul"]], key=lambda kv: kv[1]["rul"]["cycles_p50"])[:5]
    out = {"fleet_id": flid, "clock": str(day_date(now)), "day": now, "aircraft": len(w["aircraft"]), "engines": len(w["engines"]), "flights": len(fl), "telemetry_rows": sum(1 for f, *_ in w["telemetry"] if f in seen), "faults": sum(1 for x in w["faults"] if x["flight"] in seen), "maintenance_actions": sum(1 for x in w["removals"] if x["day"] <= now),
           "anomaly_model": {"version": engine.VERSION, "healthy_flights": am["healthy_flights"], "method": am["method"]}, "reliability_72": {k: rel[k] for k in ("removals", "unscheduled", "censored_on_wing", "weibull")},
           "fleet_health": {"engines_below_0_2": sum(1 for v in fh.values() if v["health"] and v["health"]["health_index"][-1] < 0.2), "engines_rul_p10_within_30_days": sum(1 for v in fh.values() if v["rul"] and v["rul"]["cycles_p10"] <= HORIZON_DAYS * world.CYCLES_PER_DAY), "mean_health_index": round(float(np.mean([v["health"]["health_index"][-1] for v in fh.values() if v["health"]])), 3)},
           "watch_list": [{"engine": e, "component_id": eid(t, e), "aircraft_id": aid(t, w["engines"][e]["aircraft"]), "last_flight_id": fid(t, v["health"]["flights"][-1]), "serial_no": w["engines"][e]["serial_no"], "tail_no": w["aircraft"][w["engines"][e]["aircraft"]]["tail_no"], "health_index": round(float(v["health"]["health_index"][-1]), 3), "rul_p10": v["rul"]["cycles_p10"], "rul_p50": v["rul"]["cycles_p50"], "rul_p90": v["rul"]["cycles_p90"]} for e, v in worst],
           "simulation_truth": {"what": "which engines really fail within the next 45 days, which the models never see", "failures": [{"engine": e["idx"], "tail_no": w["aircraft"][e["aircraft"]]["tail_no"], "cycles": world.truth_failure(w, e["idx"], now)[0], "day": w["flights"][world.truth_failure(w, e["idx"], now)[1]]["day"]} for e in w["engines"] if world.truth_failure(w, e["idx"], now)[0] is not None]}}
    audit.record(c, worker_ctx(job), "fleet.loaded", "fleet", flid, {"flights": len(fl), "day": now})
    return out


# ---------------------------------------------------------------- ingestion

class Sample(BaseModel):
    metric: Literal["egt_margin", "n2_vib", "fuel_flow_ratio", "oil_pressure", "pack_outlet_temp", "hyd_pressure"]
    position: Literal[1, 2]
    value: float


class TelemetryIn(BaseModel):
    samples: list[Sample] = Field(min_length=1, max_length=64)


@app.post("/v1/flights/{flight_id}/telemetry", status_code=201, tags=["ingestion"], summary="Takeoff-phase summaries for a flight, one value per metric and engine position; impossible values and duplicates are refused")
def telemetry(flight_id: uuid.UUID, body: TelemetryIn, ctx: Ctx = Depends(auth("telemetry:write")), idem: str | None = IdemKey):
    def work(c):
        fleet(c)
        fl = c.execute("SELECT id FROM flights WHERE id = %s", [flight_id]).fetchone()
        if not fl:
            raise Problem(404, "flight_not_found")
        limits = {"egt_margin": (-20, 120), "n2_vib": (0, 10), "fuel_flow_ratio": (0.8, 1.3), "oil_pressure": (0, 100), "pack_outlet_temp": (-20, 120), "hyd_pressure": (0, 4000)}
        stored, rejected = 0, []
        for s in body.samples:
            lo, hi = limits[s.metric]
            if not lo <= s.value <= hi:
                rejected.append({"metric": s.metric, "position": s.position, "why": f"outside {lo}..{hi}"})
                continue
            r = c.execute("INSERT INTO telemetry (flight_id, metric, sample_idx, value, unit, tenant_id, position) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [flight_id, s.metric, s.position, s.value, world.METRICS[s.metric], ctx.tenant_id, s.position])
            if r.rowcount == 0:
                rejected.append({"metric": s.metric, "position": s.position, "why": "already stored for this flight"})
            else:
                stored += 1
        audit.record(c, ctx, "telemetry.received", "flight", flight_id, {"stored": stored, "rejected": len(rejected)})
        return 201, {"flight_id": flight_id, "stored": stored, "rejected": rejected}
    return run(ctx, idem, body, work)


class FaultIn(BaseModel):
    tail_no: str
    flight_id: uuid.UUID | None = None
    code: str = Field(min_length=3, max_length=20)
    occurred_at: datetime.datetime
    severity: Literal["advisory", "amber", "red"]
    position: Literal[1, 2] | None = None


@app.post("/v1/faults", status_code=201, tags=["ingestion"], summary="A fault code from the aircraft or a pilot report, attached to an engine when it names a position")
def post_fault(body: FaultIn, ctx: Ctx = Depends(auth("faults:write")), idem: str | None = IdemKey):
    def work(c):
        f, w = fleet(c)
        ac = c.execute("SELECT id, sim_index FROM aircraft WHERE tail_no = %s", [body.tail_no]).fetchone()
        if not ac:
            raise Problem(404, "aircraft_not_found")
        if body.occurred_at.tzinfo is None:
            raise Problem(422, "timezone_required")
        if body.occurred_at > ts(f["now_day"] * 24 + 24):
            raise Problem(422, "future_fault", "a fault cannot be in the future")
        comp = c.execute("SELECT id FROM components WHERE aircraft_id = %s AND position = %s AND status = 'installed'", [ac["id"], body.position]).fetchone() if body.position else None
        fid_ = uuid.uuid7()
        c.execute("INSERT INTO faults (id, tenant_id, aircraft_id, flight_id, code, occurred_at, severity, component_id, source) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'report')", [fid_, ctx.tenant_id, ac["id"], body.flight_id, body.code, body.occurred_at, body.severity, comp and comp["id"]])
        audit.record(c, ctx, "fault.recorded", "fault", fid_, {"tail_no": body.tail_no, "code": body.code, "severity": body.severity})
        open_ = c.execute("SELECT code, count(*) AS n FROM faults WHERE aircraft_id = %s AND cleared_at IS NULL AND occurred_at > %s GROUP BY code ORDER BY n DESC", [ac["id"], ts(f["now_day"] * 24 - 30 * 24)]).fetchall()
        return 201, {"fault_id": fid_, "tail_no": body.tail_no, "component_id": comp and comp["id"], "open_codes_last_30_days": open_}
    return run(ctx, idem, body, work)


# ---------------------------------------------------------------- health, RUL

def tail(c, aircraft_id):
    ac = c.execute("SELECT * FROM aircraft WHERE id = %s", [aircraft_id]).fetchone()
    if not ac:
        raise Problem(404, "aircraft_not_found")
    return ac


@app.get("/v1/aircraft/{aircraft_id}/health", tags=["health"], summary="Both engines: the smoothed EGT-margin trend, health index, anomaly score per flight, when the anomaly became sustained, when the first fault code fired, and remaining life")
def aircraft_health(aircraft_id: uuid.UUID, ctx: Ctx = Depends(auth("fleet:read"))):
    with db.tx(ctx.tenant_id) as c:
        f, w = fleet(c)
        ac = tail(c, aircraft_id)
        faults = c.execute("SELECT c.position, f.code, min(f.occurred_at) AS first_at, count(*) AS n FROM faults f JOIN components c ON c.id = f.component_id WHERE f.aircraft_id = %s GROUP BY 1, 2 ORDER BY 1, 3", [aircraft_id]).fetchall()
    fh, rel = fleet_health(f["model_seed"], f["now_day"])
    engines = []
    for e in w["engines"]:
        if e["aircraft"] != ac["sim_index"]:
            continue
        v = fh[e["idx"]]
        h, r = v["health"], v["rul"]
        step = max(1, h["n"] // 120)
        first = h["first_sustained_anomaly"]
        first_fault = next((x for x in faults if x["position"] == e["position"] and x["code"] == "EGT_HIGH"), None)
        engines.append({"component_id": eid(ctx.tenant_id, e["idx"]), "engine": e["idx"], "position": e["position"], "serial_no": e["serial_no"], "cycles_on_wing": h["cycles"][-1], "health_index": round(float(h["health_index"][-1]), 3), "margin_trend": round(float(h["trend"][-1]), 1), "anomaly_score": round(float(h["anomaly_smoothed"][-1]), 2),
                        "sustained_anomaly_since_cycle": h["cycles"][first] if first is not None else None, "cycles_since_anomaly": (h["cycles"][-1] - h["cycles"][first]) if first is not None else None, "first_egt_fault_at": first_fault and str(first_fault["first_at"]), "egt_faults": first_fault["n"] if first_fault else 0,
                        "rul": r, "weibull_baseline": v["weibull"], "series": [{"flight": h["flights"][k], "cycles": h["cycles"][k], "margin": round(float(h["raw_margin"][k]), 1), "trend": round(float(h["trend"][k]), 1), "anomaly": round(float(h["anomaly_smoothed"][k]), 2)} for k in range(0, h["n"], step)] + [{"flight": h["flights"][-1], "cycles": h["cycles"][-1], "margin": round(float(h["raw_margin"][-1]), 1), "trend": round(float(h["trend"][-1]), 1), "anomaly": round(float(h["anomaly_smoothed"][-1]), 2)}],
                        "simulation_truth": {"true_margin": next(m for fl_, cc, m in reversed(e["margin_path"]) if w["flights"][fl_]["day"] <= f["now_day"]), "fails_in_cycles": world.truth_failure(w, e["idx"], f["now_day"])[0]}})
    return jsonable_encoder({"aircraft_id": aircraft_id, "tail_no": ac["tail_no"], "clock": str(day_date(f["now_day"])), "overnights": ac["overnights"], "engines": engines, "anomaly_method": engine.anomaly_model(f["model_seed"], f["now_day"])["method"], "model_version": engine.VERSION})


@app.get("/v1/components/{component_id}/rul", tags=["health"], summary="Remaining useful life of one engine module in cycles and days with a band, the fit behind it, the fleet Weibull baseline, and the prediction stored as evidence")
def component_rul(component_id: uuid.UUID, ctx: Ctx = Depends(auth("fleet:read"))):
    with db.tx(ctx.tenant_id) as c:
        f, w = fleet(c)
        comp = c.execute("SELECT * FROM components WHERE id = %s", [component_id]).fetchone()
        if not comp:
            raise Problem(404, "component_not_found")
        fh, rel = fleet_health(f["model_seed"], f["now_day"])
        v = fh[comp["sim_index"]]
        h, r = v["health"], v["rul"]
        if not r:
            raise Problem(409, "not_enough_flights")
        pid = uuid.uuid7()
        evidence = {"fit": {k: r[k] for k in ("margin_now", "slope_per_100_cycles", "fit_cycles", "residual_sd", "by_window")}, "anomaly_score": round(float(h["anomaly_smoothed"][-1]), 2), "flights_used": h["n"], "last_flight": h["flights"][-1], "weibull_baseline": v["weibull"], "method": "line on the smoothed takeoff EGT margin over three windows, bootstrap band"}
        if not c.execute("SELECT 1 FROM health_predictions WHERE component_id = %s AND asof = %s", [component_id, ts(f["now_day"] * 24)]).fetchone():
            c.execute("INSERT INTO health_predictions (id, tenant_id, component_id, asof, health_index, rul_cycles, lower, upper, model_version, evidence) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", [pid, ctx.tenant_id, component_id, ts(f["now_day"] * 24), round(float(h["health_index"][-1]), 3), r["cycles_p50"], r["cycles_p10"], r["cycles_p90"], engine.VERSION, Jsonb(evidence)])
    truth = world.truth_failure(w, comp["sim_index"], f["now_day"])[0]
    days = lambda cyc: round(cyc / world.CYCLES_PER_DAY, 1)       # noqa: E731
    return jsonable_encoder({"component_id": component_id, "serial_no": comp["serial_no"], "tail_no": w["aircraft"][w["engines"][comp["sim_index"]]["aircraft"]]["tail_no"], "position": comp["position"], "asof": str(day_date(f["now_day"])), "cycles_on_wing": h["cycles"][-1], "health_index": round(float(h["health_index"][-1]), 3),
                             "rul_cycles": {"p10": r["cycles_p10"], "p50": r["cycles_p50"], "p90": r["cycles_p90"]}, "rul_days": {"p10": days(r["cycles_p10"]), "p50": days(r["cycles_p50"]), "p90": days(r["cycles_p90"])}, "p_fail_by_day": {str(d): round(p, 3) for d, p in p_fail_by_day(r).items() if d % 5 == 0},
                             "evidence": evidence, "weibull_baseline_cycles": v["weibull"], "weibull_note": f"the fleet's population curve given {h['cycles'][-1]} cycles on wing, fitted on {rel['weibull']['events'] if rel['weibull'] else 0} unscheduled removals: barely identified, shown as the baseline a desk without telemetry would have",
                             "model_version": engine.VERSION, "simulation_truth": {"true_rul_cycles": truth, "inside_band": (r["cycles_p10"] <= truth <= r["cycles_p90"]) if truth is not None else None}})


# ---------------------------------------------------------------- planning and feedback

class PlanIn(BaseModel):
    horizon_days: int = Field(HORIZON_DAYS, ge=7, le=45)
    rul_p10_within_days: int = Field(30, ge=1, le=45, description="engines whose P10 remaining life falls inside this many days are candidates")


@app.post("/v1/maintenance/plan", status_code=201, tags=["planning"], summary="For every engine at risk, the hangar night that minimises expected AOG cost plus life given up, under hangar slots, where the aircraft sleeps and parts availability (CP-SAT); each slot becomes a proposed work order")
def maintenance_plan(body: PlanIn, ctx: Ctx = Depends(auth("plans:run")), idem: str | None = IdemKey):
    def work(c):
        f, w = fleet(c)
        now = f["now_day"]
        fh, rel = fleet_health(f["model_seed"], now)
        parts = c.execute("SELECT quantity, lead_days FROM parts_inventory WHERE part_no = 'HPC module'").fetchone()
        cands = []
        for e in w["engines"]:
            r = fh[e["idx"]]["rul"]
            if r and r["cycles_p10"] <= body.rul_p10_within_days * world.CYCLES_PER_DAY:
                a = w["aircraft"][e["aircraft"]]
                pf = p_fail_by_day(r)
                pf = {d: pf.get(d, pf[HORIZON_DAYS]) for d in range(0, body.horizon_days + 1)}
                cands.append({"engine": e["idx"], "serial_no": e["serial_no"], "tail_no": a["tail_no"], "rul_p10_cycles": r["cycles_p10"], "rul_p50_cycles": r["cycles_p50"], "p_fail_by_day": pf, "stations_by_day": {d: {a["overnights"][(now + d) % 7]} for d in range(0, body.horizon_days + 1)}})
        nights = [{"day": d, "station": s, "slots": v["hangar_slots"]} for d in range(1, body.horizon_days + 1) for s, v in world.STATIONS.items() if v["hangar_slots"] > 0]
        plan = engine.plan(cands, nights, parts["quantity"], parts["lead_days"], body.horizon_days)
        pid = uuid.uuid7()
        c.execute("DELETE FROM maintenance_actions WHERE status = 'proposed'")
        for it in plan["items"]:
            if it["slot"]:
                it["action_id"] = uuid.uuid7()
                c.execute("INSERT INTO maintenance_actions (id, tenant_id, aircraft_id, component_id, action_type, ata_chapter, unscheduled, status, planned_station, planned_day, plan_id, created_by, work_order) VALUES (%s,%s,%s,%s,'removal','72',false,'proposed',%s,%s,%s,%s,%s)",
                          [it["action_id"], ctx.tenant_id, aid(ctx.tenant_id, w["engines"][it["engine"]]["aircraft"]), eid(ctx.tenant_id, it["engine"]), it["slot"]["station"], now + it["slot"]["day"], pid, ctx.actor_id, f"WO-P-{str(pid)[-6:]}-{it['engine']}"])
                it["component_id"] = eid(ctx.tenant_id, it["engine"])
                it["slot"]["date"] = str(day_date(now + it["slot"]["day"]))
            tr = world.truth_failure(w, it["engine"], now)
            it["simulation_truth"] = {"fails_in_cycles": tr[0], "fails_on_day": (w["flights"][tr[1]]["day"] - now) if tr[1] is not None else None, "aog_avoided": bool(it["slot"] and tr[1] is not None and it["slot"]["day"] < w["flights"][tr[1]]["day"] - now)}
        audit.record(c, ctx, "plan.proposed", "plan", pid, {"candidates": len(cands), "slots": sum(1 for it in plan["items"] if it["slot"]), "status": plan["status"]})
        return 201, {"plan_id": pid, "clock": str(day_date(now)), "horizon_days": body.horizon_days, "candidates": len(cands), "solver": plan["status"], "objective_expected_cost": plan["objective"], "items": plan["items"],
                     "hangar_nights": {s: v["hangar_slots"] for s, v in world.STATIONS.items() if v["hangar_slots"]}, "parts": {"HPC module": {"in_stock_hub": parts["quantity"], "lead_days": parts["lead_days"]}}, "aog_cost": world.AOG_COST,
                     "how": "each candidate's chance of failing by each day comes from its RUL band; a slot costs AOG × chance of failing before it plus the life given up; no slot costs AOG × chance of failing in the horizon; hangar slots per night, where the aircraft sleeps, and modules in stock (plus one after the lead time) are constraints. The work orders are proposals until a person performs them and records the finding"}
    return run(ctx, idem, body, work)


class FeedbackIn(BaseModel):
    performed_at: datetime.datetime
    finding: str = Field(min_length=5, max_length=300)
    confirmed_degradation: bool
    work_order: str | None = None


@app.post("/v1/actions/{action_id}/feedback", tags=["planning"], summary="A mechanic performs the proposed removal and records the finding; the module is swapped, the finding joins the reliability record, and the Weibull is refitted")
def feedback(action_id: uuid.UUID, body: FeedbackIn, ctx: Ctx = Depends(auth("actions:feedback")), idem: str | None = IdemKey):
    def work(c):
        f, w = fleet(c)
        act = c.execute("SELECT * FROM maintenance_actions WHERE id = %s FOR UPDATE", [action_id]).fetchone()
        if not act:
            raise Problem(404, "action_not_found")
        if act["status"] != "proposed":
            raise Problem(409, "already_done", f"this action is {act['status']}")
        if body.performed_at.tzinfo is None:
            raise Problem(422, "timezone_required")
        comp = c.execute("SELECT * FROM components WHERE id = %s", [act["component_id"]]).fetchone()
        fh, rel_before = fleet_health(f["model_seed"], f["now_day"])
        cycles = fh[comp["sim_index"]]["health"]["cycles"][-1]
        c.execute("UPDATE maintenance_actions SET status = 'done', performed_at = %s, finding = %s, cycles_on_wing = %s, feedback_by = %s, feedback_at = now(), work_order = coalesce(%s, work_order) WHERE id = %s", [body.performed_at, body.finding, cycles, ctx.actor_id, body.work_order, action_id])
        c.execute("UPDATE components SET status = 'removed' WHERE id = %s", [comp["id"]])
        new_serial = f"{comp['serial_no']}-R"
        c.execute("INSERT INTO components (id, tenant_id, aircraft_id, ata_chapter, part_no, serial_no, installed_at, cycles_at_install, position, sim_index, status) VALUES (%s,%s,%s,'72',%s,%s,%s,0,%s,%s,'installed')", [uuid.uuid7(), ctx.tenant_id, comp["aircraft_id"], comp["part_no"], new_serial, body.performed_at, comp["position"], comp["sim_index"]])
        c.execute("UPDATE parts_inventory SET quantity = quantity - 1 WHERE part_no = 'HPC module' AND quantity > 0")
        # reliability refit with this removal added (scheduled, with the finding)
        rows = c.execute("SELECT cycles_on_wing, unscheduled, finding FROM maintenance_actions WHERE ata_chapter = '72' AND status = 'done' AND cycles_on_wing IS NOT NULL").fetchall()
        times = [float(r_["cycles_on_wing"]) for r_ in rows] + [float(fh[e["idx"]]["health"]["cycles"][-1]) for e in w["engines"] if e["idx"] != comp["sim_index"]]
        events = [bool(r_["unscheduled"]) or (r_["finding"] or "").lower().startswith("hpc") for r_ in rows] + [False] * (len(times) - len(rows))
        fit = engine.weibull_fit(times, events)
        findings = {}
        for r_ in rows:
            findings[r_["finding"]] = findings.get(r_["finding"], 0) + 1
        audit.record(c, ctx, "action.feedback", "maintenance_action", action_id, {"finding": body.finding[:80], "confirmed": body.confirmed_degradation, "cycles_on_wing": cycles})
        return 200, {"action_id": action_id, "status": "done", "component_removed": {"id": comp["id"], "serial_no": comp["serial_no"], "cycles_on_wing": cycles}, "component_installed": {"serial_no": new_serial}, "finding": body.finding, "confirmed_degradation": body.confirmed_degradation,
                     "reliability_72": {"before": rel_before["weibull"], "after": fit, "findings": findings, "note": "a confirmed finding counts as a degradation event in the Weibull even though the removal was scheduled; 'no fault found' would count as censored"},
                     "parts": c.execute("SELECT part_no, station, quantity FROM parts_inventory").fetchall()}
    return run(ctx, idem, body, work)


@app.get("/v1/reliability/ata/{chapter}", tags=["reliability"], summary="Removals in an ATA chapter: Weibull shape and scale with on-wing units censored, MTBUR, the findings, and the survival curve")
def reliability(chapter: str, ctx: Ctx = Depends(auth("fleet:read"))):
    with db.tx(ctx.tenant_id) as c:
        f, w = fleet(c)
        if chapter not in world.ATA:
            raise Problem(404, "chapter_not_found", f"chapters: {list(world.ATA)}")
        rows = c.execute("SELECT cycles_on_wing, unscheduled, finding, performed_at FROM maintenance_actions WHERE ata_chapter = %s AND status = 'done' ORDER BY performed_at", [chapter]).fetchall()
    rel = engine.reliability(w, f["now_day"], chapter)
    if chapter == "72":
        fh, _ = fleet_health(f["model_seed"], f["now_day"])
        times = [float(r_["cycles_on_wing"]) for r_ in rows if r_["cycles_on_wing"] is not None] + [float(v["health"]["cycles"][-1]) for v in fh.values() if v["health"]]
        events = [bool(r_["unscheduled"]) or (r_["finding"] or "").lower().startswith("hpc") for r_ in rows if r_["cycles_on_wing"] is not None] + [False] * sum(1 for v in fh.values() if v["health"])
        rel["weibull"] = engine.weibull_fit(times, events)
        rel["removals"], rel["unscheduled"] = len(rows), int(sum(bool(r_["unscheduled"]) for r_ in rows))
        rel["findings"] = {}
        for r_ in rows:
            rel["findings"][r_["finding"]] = rel["findings"].get(r_["finding"], 0) + 1
        if rel["weibull"]:
            rel["survival_curve"] = [{"cycles": cyc, "survival": round(float(np.exp(-(cyc / rel["weibull"]["scale_cycles"]) ** rel["weibull"]["shape"])), 3)} for cyc in range(0, 20001, 1000)]
    return jsonable_encoder({**rel, "actions": [dict(r_) for r_ in rows][-12:], "note": "with only a handful of removals the Weibull shape is barely identified; the scale is the number to read, and the band on any engine's RUL comes from its own trend, not from this curve"})
