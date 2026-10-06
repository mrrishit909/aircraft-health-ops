"""Health index and anomaly scores from takeoff telemetry, a degradation model for remaining useful life with a bootstrap band, a
Weibull population baseline, reliability analytics, and the maintenance-window planner (CP-SAT)."""
import functools

import numpy as np

from . import world

VERSION = "aircraft-health-1"
EWMA = 0.08                                    # smoothing of per-flight telemetry into a trend
FIT_CYCLES = 300                               # the RUL model fits the last 300 cycles of the smoothed margin
ANOMALY_METRICS = ["egt_margin", "n2_vib", "fuel_flow_ratio", "oil_pressure"]


def smooth(values):
    out, s = [], None
    for v in values:
        s = v if s is None else (1 - EWMA) * s + EWMA * v
        out.append(s)
    return np.array(out)


@functools.lru_cache(maxsize=4)
def fleet_series(seed, upto_day):
    """Per engine, per metric: arrays of (flight, cycles, value) up to a day. Built once per clock."""
    w = world.build(seed)
    out = {e["idx"]: {m: [] for m in world.METRICS} for e in w["engines"]}
    pos_of = {(e["aircraft"], e["position"]): e["idx"] for e in w["engines"]}
    cyc = {e["idx"]: dict(e["margin_path"][k][:2] for k in range(len(e["margin_path"]))) for e in w["engines"]}
    for f, p, m, v in w["telemetry"]:
        fl = w["flights"][f]
        if fl["day"] <= upto_day:
            e = pos_of[(fl["aircraft"], p)]
            out[e][m].append((f, cyc[e].get(f, 0), v))
    return out


@functools.lru_cache(maxsize=4)
def anomaly_model(seed, upto_day):
    """PCA on takeoff metrics of healthy flights (margin trend above 40): reconstruction error is the anomaly score, scaled so that
    the healthy 99th percentile is 1. A stand-in for the blueprint's autoencoder, and it says so."""
    series = fleet_series(seed, upto_day)
    rows = []
    for e, ms in series.items():
        n = min(len(ms[m]) for m in ANOMALY_METRICS)
        if n < 50:
            continue
        marg = smooth([v for _, _, v in ms["egt_margin"][:n]])
        X = np.column_stack([[v for _, _, v in ms[m][:n]] for m in ANOMALY_METRICS])
        rows.append(X[marg > 40])
    X = np.vstack(rows)
    mu, sd = X.mean(axis=0), X.std(axis=0) + 1e-9
    Z = (X - mu) / sd
    U, S, Vt = np.linalg.svd(Z - Z.mean(axis=0), full_matrices=False)
    comps = Vt[:2]
    rec = Z @ comps.T @ comps
    err = np.sqrt(((Z - rec) ** 2).sum(axis=1))
    scale = float(np.quantile(err, 0.99))
    return {"mu": mu, "sd": sd, "comps": comps, "scale": scale, "healthy_flights": int(len(X)), "method": "PCA with two components on four takeoff metrics, fitted on flights whose smoothed margin was above 40; score = reconstruction error over the healthy 99th percentile. A stand-in for an autoencoder, not one."}


def anomaly_scores(model, X):
    Z = (X - model["mu"]) / model["sd"]
    rec = Z @ model["comps"].T @ model["comps"]
    return np.sqrt(((Z - rec) ** 2).sum(axis=1)) / model["scale"]


def health(seed, upto_day, e_idx):
    """One engine's health: smoothed margin trend, health index 0..1, anomaly scores per flight, the first flight the score stayed above 1."""
    series = fleet_series(seed, upto_day)[e_idx]
    n = min(len(series[m]) for m in ANOMALY_METRICS)
    if n == 0:
        return None
    flights = [f for f, _, _ in series["egt_margin"][:n]]
    cycles = [c for _, c, _ in series["egt_margin"][:n]]
    raw = np.array([v for _, _, v in series["egt_margin"][:n]])
    trend = smooth(raw)
    hi = np.clip((trend - world.EGT_FAIL) / (world.EGT_MARGIN_NEW - world.EGT_FAIL), 0, 1)
    X = np.column_stack([[v for _, _, v in series[m][:n]] for m in ANOMALY_METRICS])
    sc = anomaly_scores(anomaly_model(seed, upto_day), X)
    sm = smooth(sc)
    first = next((k for k in range(len(sm)) if sm[k] > 1 and all(sm[k:k + 10] > 1)), None)
    return {"flights": flights, "cycles": cycles, "raw_margin": raw, "trend": trend, "health_index": hi, "anomaly": sc, "anomaly_smoothed": sm, "first_sustained_anomaly": first, "n": n}


def rul(h, runs=300, seed=0):
    """Remaining useful life in cycles: a line fitted to the last FIT_CYCLES of the smoothed margin, projected to the removal threshold;
    the band from bootstrapping the fit's residuals. A line, not a curve: the degradation accelerates, so the line is optimistic late
    in life, and the evaluation measures by how much. -> dict"""
    c = np.array(h["cycles"], float)
    y = h["trend"]
    r = np.random.default_rng(seed)

    def horizon(cf):
        now_m = cf[1]
        slope = min(cf[0], -1e-4)                                                     # a flat or rising line still ends somewhere, far away
        return float(min(4000.0, max(0.0, (world.EGT_FAIL - now_m) / slope)))
    samples, fits = [], []
    for window in (FIT_CYCLES // 2, FIT_CYCLES, FIT_CYCLES * 3 // 2):                 # three windows: the spread between them is the model uncertainty the residuals miss
        k = c >= c[-1] - window
        cc, yy = c[k] - c[-1], y[k]
        if len(cc) < 30:
            continue
        coef = np.polyfit(cc, yy, 1)
        res = yy - np.polyval(coef, cc)
        fits.append((window, coef, res, horizon(coef)))
        for _ in range(runs // 3):
            yb = np.polyval(coef, cc) + r.choice(res, len(cc), replace=True)
            samples.append(horizon(np.polyfit(cc, yb, 1)))
    if not fits:
        return None
    main = next(f for f in fits if f[0] == FIT_CYCLES) if any(f[0] == FIT_CYCLES for f in fits) else fits[-1]
    samples = np.array(samples)
    return {"cycles_p50": round(float(np.median(samples))), "cycles_p10": round(float(np.quantile(samples, 0.1))), "cycles_p90": round(float(np.quantile(samples, 0.9))), "margin_now": round(float(main[1][1]), 2), "slope_per_100_cycles": round(float(main[1][0] * 100), 2), "fit_cycles": int(FIT_CYCLES), "residual_sd": round(float(main[2].std()), 2),
            "by_window": {str(f[0]): round(f[3]) for f in fits}, "censored_at": 4000}


def weibull_fit(times, events):
    """Weibull shape and scale by maximum likelihood with right-censoring (a simple Newton search on the shape)."""
    from scipy.optimize import minimize_scalar
    t = np.array(times, float)
    d = np.array(events, bool)
    if d.sum() < 2:
        return None

    def nll(k):
        lam = (np.sum(t ** k) / d.sum()) ** (1 / k)
        return -(np.sum(d * (np.log(k / lam) + (k - 1) * np.log(t / lam))) - np.sum((t / lam) ** k))
    res = minimize_scalar(nll, bounds=(0.3, 8.0), method="bounded")
    k = float(res.x)
    lam = float((np.sum(t ** k) / d.sum()) ** (1 / k))
    return {"shape": round(k, 2), "scale_cycles": round(lam), "n": int(len(t)), "events": int(d.sum()), "mtbur_cycles": round(float(np.sum(t) / max(1, d.sum())))}


def weibull_rul(fit, age, q):
    """Conditional quantile of remaining life given survival to `age`."""
    k, lam = fit["shape"], fit["scale_cycles"]
    s_age = np.exp(-(age / lam) ** k)
    target = s_age * (1 - q)
    t = lam * (-np.log(target)) ** (1 / k)
    return max(0.0, float(t - age))


def reliability(w, upto_day, ata):
    """Removals in a chapter: Weibull on cycles on wing (current installations censored), MTBUR, findings."""
    rem = [x for x in w["removals"] if x["ata"] == ata and x["day"] <= upto_day]
    times = [x["cycles_on_wing"] for x in rem]
    events = [x["unscheduled"] for x in rem]
    if ata == "72":
        for e in w["engines"]:
            cur = [c for f, c, _ in e["margin_path"] if w["flights"][f]["day"] <= upto_day]
            if cur:
                times.append(cur[-1])
                events.append(False)                                                  # still on wing: censored
    fit = weibull_fit(times, events) if times else None
    findings = {}
    for x in rem:
        findings[x["finding"]] = findings.get(x["finding"], 0) + 1
    return {"ata": ata, "name": world.ATA[ata], "removals": len(rem), "unscheduled": int(sum(events[:len(rem)])), "censored_on_wing": len(times) - len(rem), "weibull": fit, "findings": findings,
            "survival_curve": [{"cycles": c, "survival": round(float(np.exp(-(c / fit["scale_cycles"]) ** fit["shape"])), 3)} for c in range(0, 20001, 1000)] if fit else []}


def plan(candidates, nights, parts_stock, lead_days, horizon_days, aog_cost=world.AOG_COST, early_cost_per_cycle=35.0):
    """CP-SAT: for each candidate engine (with a failure probability by day), pick a hangar night at a station where its aircraft
    sleeps, or none; hangar slots per night and parts by day are constraints; minimise expected AOG cost plus the value of life
    given up by removing early. -> plan"""
    from ortools.sat.python import cp_model
    mdl = cp_model.CpModel()
    x = {}
    for ci, c in enumerate(candidates):
        for ni, n in enumerate(nights):
            if n["station"] in c["stations_by_day"].get(n["day"], ()):
                x[(ci, ni)] = mdl.NewBoolVar(f"x{ci}_{ni}")
    for ni, n in enumerate(nights):
        vs = [v for (ci, nj), v in x.items() if nj == ni]
        if vs:
            mdl.Add(sum(vs) <= n["slots"])
    for ci in range(len(candidates)):
        mdl.Add(sum(v for (cj, _), v in x.items() if cj == ci) <= 1)
    # parts: modules available by day d = stock + deliveries arrived (lead time from today)
    for ni, n in enumerate(nights):
        available = parts_stock + (1 if n["day"] >= lead_days else 0)
        vs = [v for (ci, nj), v in x.items() if nights[nj]["day"] <= n["day"]]
        if vs:
            mdl.Add(sum(vs) <= available)
    terms = []
    for ci, c in enumerate(candidates):
        chosen = [(ni, v) for (cj, ni), v in x.items() if cj == ci]
        p_none = c["p_fail_by_day"][horizon_days]
        # cost if no slot: failure within the horizon
        none_var = mdl.NewBoolVar(f"none{ci}")
        mdl.Add(sum(v for _, v in chosen) + none_var == 1)
        terms.append(int(aog_cost * p_none) * none_var)
        for ni, v in chosen:
            d = nights[ni]["day"]
            p_before = c["p_fail_by_day"][d]
            early = max(0.0, c["rul_p50_cycles"] - d * world.CYCLES_PER_DAY)
            terms.append(int(aog_cost * p_before + early_cost_per_cycle * early) * v)
    mdl.Minimize(sum(terms))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 5
    status = solver.Solve(mdl)
    out = []
    for ci, c in enumerate(candidates):
        pick = next((ni for (cj, ni), v in x.items() if cj == ci and solver.Value(v)), None)
        if pick is None:
            out.append({**{k: c[k] for k in ("engine", "serial_no", "tail_no", "rul_p10_cycles", "rul_p50_cycles")}, "slot": None, "p_fail_in_horizon": round(c["p_fail_by_day"][horizon_days], 3), "expected_aog_cost": round(aog_cost * c["p_fail_by_day"][horizon_days])})
        else:
            n = nights[pick]
            out.append({**{k: c[k] for k in ("engine", "serial_no", "tail_no", "rul_p10_cycles", "rul_p50_cycles")}, "slot": {"day": n["day"], "station": n["station"]}, "p_fail_before_slot": round(c["p_fail_by_day"][n["day"]], 3), "p_fail_in_horizon_without": round(c["p_fail_by_day"][horizon_days], 3), "life_given_up_cycles": round(max(0.0, c["rul_p50_cycles"] - n["day"] * world.CYCLES_PER_DAY)), "expected_aog_cost_avoided": round(aog_cost * (c["p_fail_by_day"][horizon_days] - c["p_fail_by_day"][n["day"]]))})
    return {"status": solver.StatusName(status), "items": out, "objective": round(solver.ObjectiveValue()) if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None}
