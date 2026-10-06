"""An invented fleet: 40 narrow-body aircraft, two engines each, flying a hub-and-spoke schedule for six months. Each engine's
high-pressure compressor loses efficiency with cycles, slowly at first and then faster, in the manner of the C-MAPSS data: the loss
shows in takeoff EGT margin and a few other sensors, with noise; when the margin is gone the engine is removed unscheduled. Fault
codes fire on threshold crossings, with spurious ones. Past removals carry a mechanic's finding. Everything is a pure function of a
seed. Nothing here is a real aircraft, engine or sensor."""
import functools

import numpy as np

AIRCRAFT = 40
DAYS = 225
NOW_DAY = 180                                  # the demo's "today": day 180; 45 days of future are kept for scoring the plan
STATIONS = {"HUB": {"hangar_slots": 2}, "NTH": {"hangar_slots": 1}, "STH": {"hangar_slots": 0}, "EST": {"hangar_slots": 0}, "WST": {"hangar_slots": 0}}
CYCLES_PER_DAY = 3.2
EGT_MARGIN_NEW = 65.0                          # degrees C at takeoff, new engine
EGT_FAIL = 8.0                                 # removal when the margin falls to this
METRICS = {"egt_margin": "degC", "n2_vib": "ips", "fuel_flow_ratio": "ratio", "oil_pressure": "psi", "pack_outlet_temp": "degC", "hyd_pressure": "psi"}
ATA = {"72": "engine (HPC module)", "36": "pneumatic", "29": "hydraulic", "21": "air conditioning"}
PARTS = {"HPC module": {"stock_hub": 2, "lead_days": 10, "cost": 480_000}}
AOG_COST = 150_000                             # an unscheduled removal on the line: a cancelled rotation, a ferry, the overtime
FAULTS = {"EGT_HIGH": ("egt_margin", "<", 20.0, "amber"), "VIB_HIGH": ("n2_vib", ">", 2.6, "amber"), "OIL_LOW": ("oil_pressure", "<", 36.0, "red"), "PACK_HOT": ("pack_outlet_temp", ">", 62.0, "advisory")}


@functools.lru_cache(maxsize=8)
def build(seed=17):
    """-> dict with aircraft, engines (with hidden degradation paths), flights, per-flight telemetry, faults, past removals."""
    r = np.random.default_rng(seed)
    aircraft = [{"idx": a, "tail_no": f"RB-{100 + a}", "model": "RB-200", "msn": f"{40000 + seed * 100 + a}", "in_service_days_ago": int(r.integers(400, 3000))} for a in range(AIRCRAFT)]
    engines = []
    for a in range(AIRCRAFT):
        for pos in (1, 2):
            age0 = int(r.integers(200, 9500))                                         # cycles since the HPC module was installed, at day 0
            # degradation: margin(c) = NEW - k * (c / L)^p with a per-engine life L (cycles) and curvature p; noise on top
            L = float(r.lognormal(np.log(12000), 0.25))
            p = float(r.uniform(1.6, 2.4))
            engines.append({"idx": len(engines), "aircraft": a, "position": pos, "serial_no": f"HPC-{seed:03d}-{a:02d}{pos}", "part_no": "HPC-M-200", "age0": age0, "life": L, "curve": p,
                            "oil_bias": float(r.normal(0, 1.5)), "vib_bias": float(r.normal(0, 0.15))})
    # the schedule: each aircraft flies about 3.2 cycles a day on a fixed weekly pattern through the hub; overnight station per day
    flights, telemetry, faults, removals = [], [], [], []
    seq = 0
    for e in engines:
        e["margin_path"] = []
    for a in range(AIRCRAFT):
        pattern = r.choice(list(STATIONS), 7, p=[0.5, 0.2, 0.1, 0.1, 0.1])       # where the aircraft sleeps each weekday
        aircraft[a]["overnights"] = [str(s) for s in pattern]
        on_wing = {pos: engines[2 * a + pos - 1]["age0"] for pos in (1, 2)}          # cycles since the current module was installed
        for d in range(DAYS):
            n = int(r.poisson(CYCLES_PER_DAY))
            for k in range(n):
                dep = d * 24 + 6 + k * 4.5 + float(r.uniform(0, 1))
                fl = {"idx": seq, "aircraft": a, "flight_no": f"RB{1000 + (seq % 900)}", "day": d, "depart_h": round(dep, 2), "arrive_h": round(dep + float(r.uniform(1.2, 3.0)), 2), "cycles": 1}
                flights.append(fl)
                for pos in (1, 2):
                    e = engines[2 * a + pos - 1]
                    on_wing[pos] += 1
                    margin_true = EGT_MARGIN_NEW - (EGT_MARGIN_NEW - 2) * (on_wing[pos] / e["life"]) ** e["curve"]
                    e["margin_path"].append((seq, int(on_wing[pos]), round(float(margin_true), 2)))
                    wear = max(0.0, (EGT_MARGIN_NEW - margin_true) / EGT_MARGIN_NEW)         # 0 new .. 1 gone
                    row = {"egt_margin": margin_true + r.normal(0, 2.2), "n2_vib": 1.2 + e["vib_bias"] + 1.4 * wear ** 2 + r.normal(0, 0.18), "fuel_flow_ratio": 1.0 + 0.06 * wear + r.normal(0, 0.012), "oil_pressure": 44 + e["oil_bias"] - 3 * wear + r.normal(0, 1.4), "pack_outlet_temp": 48 + r.normal(0, 3.5) + (6 if r.random() < 0.03 else 0), "hyd_pressure": 3000 + r.normal(0, 25)}
                    for m, v in row.items():
                        telemetry.append((seq, pos, m, round(float(v), 3)))
                    for code, (m, op, thr, sev) in FAULTS.items():
                        hit = row[m] < thr if op == "<" else row[m] > thr
                        if hit or r.random() < 0.002:
                            faults.append({"flight": seq, "aircraft": a, "engine": e["idx"], "code": code, "severity": sev, "day": d, "spurious": not hit})
                    if margin_true <= EGT_FAIL:                                                # the margin is gone: unscheduled removal, a fresh module goes on
                        removals.append({"engine": e["idx"], "aircraft": a, "day": d, "flight": seq, "cycles_on_wing": int(on_wing[pos]), "unscheduled": True, "finding": "HPC blade tip erosion and tip clearance loss confirmed", "ata": "72", "serial_no": e["serial_no"]})
                        e["serial_no"] = f"HPC-{seed:03d}-{a:02d}{pos}R{len([x for x in removals if x['engine'] == e['idx']])}"
                        e["life"], e["curve"] = float(r.lognormal(np.log(12000), 0.25)), float(r.uniform(1.6, 2.4))
                        on_wing[pos] = 0
                seq += 1
        # other past maintenance for the reliability tables: scheduled removals and no-fault-found checks on other chapters
        for k in range(int(r.integers(2, 6))):
            ata = str(r.choice(["36", "29", "21"], p=[0.4, 0.3, 0.3]))
            removals.append({"engine": None, "aircraft": a, "day": int(r.integers(0, NOW_DAY - 1)), "flight": None, "cycles_on_wing": int(r.integers(1500, 14000)), "unscheduled": bool(r.random() < 0.6), "ata": ata, "finding": str(r.choice(["no fault found", "valve seized, replaced", "leak at fitting, resealed", "sensor replaced"]))})
    return {"seed": seed, "aircraft": aircraft, "engines": engines, "flights": flights, "telemetry": telemetry, "faults": faults, "removals": removals}


def engine_series(w, e_idx, metric, upto_day=None):
    """(flight idx, cycles on wing, value) for one engine and metric, for flights on or before `upto_day`."""
    e = w["engines"][e_idx]
    pos = e["position"]
    byflight = {}
    for f, p, m, v in w["telemetry"]:
        if p == pos and m == metric and w["flights"][f]["aircraft"] == e["aircraft"] and (upto_day is None or w["flights"][f]["day"] <= upto_day):
            byflight[f] = v
    return [(f, c, byflight[f]) for f, c, _ in e["margin_path"] if f in byflight]


def truth_failure(w, e_idx, after_day):
    """When this engine's true margin reaches the removal threshold: cycles after its last flight on `after_day` (None if not within the data)."""
    e = w["engines"][e_idx]
    before = [(f, c, m) for f, c, m in e["margin_path"] if w["flights"][f]["day"] <= after_day]
    c0 = before[-1][1] if before else 0
    for f, c, m in e["margin_path"]:
        if w["flights"][f]["day"] > after_day and m <= EGT_FAIL:
            return c - c0, f
    return None, None
