"""Unit tests for the fleet simulator, the health and RUL models, the Weibull fit and the planner: no database."""
import numpy as np

from ah import engine, world

W = world.build()
NOW = world.NOW_DAY


def test_fleet_is_deterministic_and_degradation_is_monotone():
    assert world.build()["flights"] is W["flights"] and len(W["aircraft"]) == 40 and len(W["engines"]) == 80 and 20000 < len(W["flights"]) < 40000
    e = W["engines"][2]
    margins = [m for f, c, m in e["margin_path"] if W["flights"][f]["day"] <= NOW]
    assert all(b <= a + 1e-9 for a, b in zip(margins, margins[1:])) and margins[0] > margins[-1]            # the true margin only falls while a module is on wing
    rul, f = world.truth_failure(W, 2, NOW)
    assert rul is not None and 0 < rul < 200 and W["flights"][f]["day"] > NOW
    spurious = sum(x["spurious"] for x in W["faults"]) / len(W["faults"])
    assert 0.05 < spurious < 0.3


def test_health_and_anomaly_follow_the_truth():
    h = engine.health(17, NOW, 2)
    assert h["n"] > 300 and h["health_index"][-1] < 0.1 and h["anomaly_smoothed"][-1] > 1 and h["first_sustained_anomaly"] is not None
    good = engine.health(17, NOW, 0)
    assert good["health_index"][-1] > 0.7 and good["anomaly_smoothed"][-1] < 1 and good["first_sustained_anomaly"] is None
    am = engine.anomaly_model(17, NOW)
    assert am["healthy_flights"] > 10000 and "autoencoder" in am["method"]


def test_rul_band_covers_the_truth_most_of_the_time_and_is_optimistic_late():
    hits, late_bias = 0, []
    cases = 0
    for x in [x for x in W["removals"] if x["ata"] == "72"]:
        for lead in (60, 30, 10):
            d = x["day"] - lead
            if d < 60:
                continue
            h = engine.health(17, d, x["engine"])
            r = engine.rul(h)
            t = world.truth_failure(W, x["engine"], d)[0]
            cases += 1
            hits += r["cycles_p10"] <= t <= r["cycles_p90"]
            if lead == 10:
                late_bias.append(r["cycles_p50"] - t)
            assert r["cycles_p10"] <= r["cycles_p50"] <= r["cycles_p90"] and len(r["by_window"]) == 3
    assert cases >= 4 and hits / cases >= 0.5 and all(b > 0 for b in late_bias)                     # the line is optimistic ten days before failure, as the docs say


def test_weibull_fit_and_conditional_rul():
    r = np.random.default_rng(0)
    t = r.weibull(3.0, 400) * 10000
    fit = engine.weibull_fit(t, np.ones(400, bool))
    assert 2.5 < fit["shape"] < 3.6 and 9000 < fit["scale_cycles"] < 11000
    assert engine.weibull_rul(fit, 2000, 0.5) > engine.weibull_rul(fit, 8000, 0.5) > 0 and engine.weibull_rul(fit, 2000, 0.1) < engine.weibull_rul(fit, 2000, 0.9)
    rel = engine.reliability(W, NOW, "72")
    assert rel["removals"] >= 1 and rel["censored_on_wing"] == 80 and rel["weibull"]["events"] == rel["unscheduled"]


def test_planner_picks_a_night_the_aircraft_is_there_and_respects_slots_and_parts():
    pf = {d: min(1.0, d / 20) for d in range(0, 31)}
    cands = [{"engine": k, "serial_no": f"S{k}", "tail_no": f"RB-{k}", "rul_p10_cycles": 40, "rul_p50_cycles": 60, "p_fail_by_day": pf, "stations_by_day": {d: {"HUB"} if d % 2 == 0 else {"STH"} for d in range(0, 31)}} for k in range(3)]
    nights = [{"day": d, "station": "HUB", "slots": 1} for d in range(1, 31)]
    p = engine.plan(cands, nights, parts_stock=1, lead_days=10, horizon_days=30)
    slots = [it["slot"] for it in p["items"] if it["slot"]]
    assert p["status"] in ("OPTIMAL", "FEASIBLE") and all(s["day"] % 2 == 0 for s in slots) and len({s["day"] for s in slots}) == len(slots)
    assert sum(1 for s in slots if s["day"] < 10) <= 1 and len(slots) <= 2                      # one module in stock, one more after the lead time
