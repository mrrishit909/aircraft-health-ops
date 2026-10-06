"""Integration, end-to-end and security tests against a real Postgres."""
import uuid

import pytest

from core import db, jobs, scenario
from ah import world

from .conftest import bearer

MANAGER, ENGINEER, VIEWER, OTHER = bearer("air", "maintenance_manager"), bearer("air", "engineer"), bearer("air", "viewer"), bearer("other", "maintenance_manager")


def test_nothing_works_before_a_fleet_is_loaded(client):
    assert client.get("/v1/reliability/ata/72", headers=VIEWER).json()["code"] == "no_fleet" and client.post("/v1/maintenance/plan", headers=ENGINEER, json={}).json()["code"] == "no_fleet"


@pytest.fixture(scope="module")
def demo(client):
    results, _ = scenario.run(client, drain=jobs.drain)
    return results


def one(sql, params=(), tenant=None):
    with db.tx(tenant) as c:
        return c.execute(sql, params).fetchone()


def test_demo_journey(demo):
    load = demo["load"]["result"]
    assert load["engines"] == 80 == one("SELECT count(*) AS n FROM components WHERE status = 'installed'")["n"] and load["flights"] == one("SELECT count(*) AS n FROM flights")["n"] and load["telemetry_rows"] == one("SELECT count(*) AS n FROM telemetry")["n"]
    assert load["watch_list"][0]["engine"] == load["simulation_truth"]["failures"][0]["engine"]                 # the watch list's top engine is the one that really fails
    h = demo["health"]
    bad = next(e for e in h["engines"] if e["engine"] == load["watch_list"][0]["engine"])
    good = next(e for e in h["engines"] if e["engine"] != bad["engine"])
    assert bad["health_index"] < 0.1 and good["health_index"] > bad["health_index"] + 0.2 and bad["anomaly_score"] > 1 > good["anomaly_score"] and bad["sustained_anomaly_since_cycle"] is not None and len(bad["series"]) > 50
    assert demo["fault"]["component_id"] == bad["component_id"] and demo["fault"]["open_codes_last_30_days"][0]["code"] == "EGT_HIGH"
    assert demo["tele"]["stored"] == 0 and [r["why"][:7] for r in demo["tele"]["rejected"]] == ["already", "already", "outside"]
    r = demo["rul"]
    assert r["rul_cycles"]["p10"] <= r["rul_cycles"]["p50"] <= r["rul_cycles"]["p90"] and r["weibull_baseline_cycles"]["0.5"] > r["rul_cycles"]["p90"] and one("SELECT count(*) AS n FROM health_predictions")["n"] == 1 and r["simulation_truth"]["true_rul_cycles"] == load["simulation_truth"]["failures"][0]["cycles"]
    p = demo["plan"]
    it = p["items"][0]
    assert p["candidates"] >= 1 and p["solver"] == "OPTIMAL" and it["slot"] is not None and it["simulation_truth"]["aog_avoided"] and it["slot"]["station"] in h["overnights"] and one("SELECT status FROM maintenance_actions WHERE id = %s", [it["action_id"]])["status"] == "done"
    f = demo["feedback"]
    assert f["status"] == "done" and f["reliability_72"]["after"]["events"] == f["reliability_72"]["before"]["events"] + 1 and f["parts"][0]["quantity"] == 1 and one("SELECT status FROM components WHERE id = %s", [f["component_removed"]["id"]])["status"] == "removed"
    assert demo["again"]["code"] == "already_done"
    rel = demo["rel"]
    assert rel["removals"] == 3 and rel["weibull"]["events"] == 3 and len(rel["survival_curve"]) == 21 and sum(rel["findings"].values()) == 3
    assert demo["audit"]["chain_valid"] and {"fleet.loaded", "fault.recorded", "telemetry.received", "plan.proposed", "action.feedback"} <= {e["action"] for e in demo["audit"]["events"]}


def test_validation(client, demo):
    post = lambda path, body, h=ENGINEER: client.post(path, headers=h, json=body)     # noqa: E731
    assert post(f"/v1/flights/{uuid.uuid4()}/telemetry", {"samples": [{"metric": "egt_margin", "position": 1, "value": 30}]}).json()["code"] == "flight_not_found"
    assert post("/v1/faults", {"tail_no": "RB-999", "code": "EGT_HIGH", "occurred_at": "2026-10-03T07:30:00Z", "severity": "amber"}).json()["code"] == "aircraft_not_found"
    assert post("/v1/faults", {"tail_no": "RB-101", "code": "EGT_HIGH", "occurred_at": "2026-10-03T07:30:00", "severity": "amber"}).json()["code"] == "timezone_required"
    assert post("/v1/faults", {"tail_no": "RB-101", "code": "EGT_HIGH", "occurred_at": "2026-12-03T07:30:00Z", "severity": "amber"}).json()["code"] == "future_fault"
    assert client.get(f"/v1/components/{uuid.uuid4()}/rul", headers=VIEWER).status_code == 404 and client.get("/v1/reliability/ata/99", headers=VIEWER).status_code == 404 and client.get(f"/v1/aircraft/{uuid.uuid4()}/health", headers=VIEWER).status_code == 404
    assert post(f"/v1/actions/{uuid.uuid4()}/feedback", {"performed_at": "2026-10-10T02:00:00Z", "finding": "nothing here", "confirmed_degradation": False}).status_code == 404
    assert post("/v1/maintenance/plan", {"horizon_days": 3}).status_code == 422


def test_roles(client, demo):
    assert client.get("/v1/reliability/ata/72").status_code == 401 and client.get("/v1/reliability/ata/72", headers=VIEWER).status_code == 200
    for path in ("/v1/faults", "/v1/maintenance/plan", f"/v1/actions/{uuid.uuid4()}/feedback", f"/v1/flights/{uuid.uuid4()}/telemetry"):
        assert client.post(path, headers=VIEWER, json={}).status_code == 403, path
    assert client.post("/v1/fleet:load", headers=ENGINEER, json={}).status_code == 403 and client.get("/v1/audit", headers=ENGINEER).status_code == 403 and client.get("/v1/audit", headers=MANAGER).status_code == 200


def test_another_operator_sees_nothing(client, demo, seeded):
    assert client.get("/v1/reliability/ata/72", headers=OTHER).json()["code"] == "no_fleet"
    for table in ("fleets", "aircraft", "components", "flights", "telemetry", "faults", "maintenance_actions", "health_predictions", "parts_inventory"):
        assert one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["other"])["n"] == 0 < one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["air"])["n"], table
    with pytest.raises(Exception, match="row-level security"), db.tx(seeded["other"]) as c:
        c.execute("INSERT INTO fleets (id, tenant_id, name, model_seed, now_day, start_date) VALUES (%s,%s,'x',1,0,'2026-04-06')", [uuid.uuid4(), seeded["air"]])


def test_idempotent_writes(client, demo):
    body = {"horizon_days": 30, "rul_p10_within_days": 30}
    again = client.post("/v1/maintenance/plan", headers={**ENGINEER, "Idempotency-Key": "demo-1:plan"}, json=body)
    assert again.status_code == 201 and again.headers["Idempotent-Replay"] == "true" and again.json()["plan_id"] == demo["plan"]["plan_id"]
    assert client.post("/v1/maintenance/plan", headers={**ENGINEER, "Idempotency-Key": "demo-1:plan"}, json={**body, "horizon_days": 20}).json()["code"] == "idempotency_key_reused"
    assert client.post("/v1/fleet:load", headers=MANAGER, json={"seed": 17}).json()["code"] == "fleet_exists"
