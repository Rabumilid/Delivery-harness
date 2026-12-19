"""Examiner test-case rows: compiled into scenarios by the gate, derived boundary and kernel-guarantee
checks, and the gate expectations they rely on (not_rule, once, no_text, a read tool down)."""
import json
from types import SimpleNamespace

import yaml

from harness.factory import gate
from harness.factory.agents import examiner_rows as R
from harness.factory.agents.examiner import Scenario, parse_rows, rule_user
from harness.factory.agents.shapes import result_skeleton
from harness.kernel.mold import load_mold
from tests.test_agents import profile
from tests.test_gate import env  # noqa: F401  (fixture)
from tests.test_kernel_shift import FIX

DAY = "2026-12-18T15:00:00+00:00"
M = load_mold(FIX / "mold.yaml")
MAN = yaml.safe_load((FIX / "pack" / "manifest.yaml").read_text())
SKEL = {b["tool"]: result_skeleton(profile(), b["tool"]) for b in MAN["reads"].values()}
VISIT = {"id": "1", "set": {"device.purchased_on": "2026-06-01", "device.device_id": "D1", "claim.device_id": "D1"},
         "text": "My fridge makes a loud grinding noise.", "at": DAY, "status": "approved",
         "fx": [{"e": "book_visit"}], "no": ["voucher"], "cite": ["W1"]}
VOUCHER = {"id": "1", "set": {"device.purchased_on": "2026-06-01", "device.device_id": "D2",
                              "device.repair_estimate_cents": 15000, "device.coverage_left_cents": 50000},
           "text": "The washer leaks. I would like a voucher.", "at": DAY, "status": "approved",
           "fx": [{"e": "voucher", "amt": 7500}]}
EXPIRED = {"id": "1", "set": {"device.purchased_on": "2025-01-01", "device.device_id": "D6"},
           "text": "Freezer makes a noise.", "at": DAY, "status": "declined"}


def test_compile_row_builds_fixtures_payload_and_time():
    sc, problems = R.compile_row(VISIT, "W1-visit", M, MAN, SKEL, sid="s-1")
    assert problems == [] and Scenario.model_validate(sc)
    claim = sc["fixtures"]["claims_get_claim"][0]["result"]
    assert claim["created_at"] == DAY and claim["description"].startswith("My fridge")   # item time = at
    assert sc["fixtures"]["devices_get_device"][0]["result"]["purchased_on"] == "2026-06-01"
    assert sc["steps"][0]["deliver"] == "claim.created" and sc["steps"][0]["payload"]["claim_id"]
    assert sc["expect"]["rule"] == "W1-visit" and sc["expect"]["effects"] == [
        {"effect": "book_visit", "args": {}, "amount": None}]
    bad, problems = R.compile_row({"set": {"nosuch.x": 1}}, "W1-visit", M, MAN, SKEL, sid="s-2")
    assert bad is None and "unknown alias" in problems[0]
    bad, problems = R.compile_row({"fx": [{"e": "teleport"}]}, "W1-visit", M, MAN, SKEL, sid="s-3")
    assert bad is None and "unknown effect" in problems[0]


def test_put_path_grows_lists():
    root = {"lines": [{"sku": "a", "paid": 0}]}
    assert R.put_path(root, "lines[1].paid", 4500)
    assert root["lines"] == [{"sku": "a", "paid": 0}, {"sku": "a", "paid": 4500}]
    assert R.get_path(root, "lines[1].paid") == 4500 and not R.put_path(root, "lines[x]", 1)


def test_parse_rows_drops_bad_rows_and_ignores_model_set_flags():
    raw = {"rows": [dict(VISIT, safety=True, dup=True), {"id": "2", "set": {"nosuch.p": 1}}, "junk"]}
    good, dropped = parse_rows(raw, "W1-visit", M, MAN, SKEL)
    assert [g.id for g in good] == ["1"] and not good[0].safety and not good[0].dup
    assert len(dropped) == 2


def test_boundary_rows_for_a_day_limit():
    row = R.Row.model_validate(EXPIRED)
    rule = next(r for r in M.rules if r.id == "W2-expired")
    rows = R.boundary_rows(row, rule, M, "claim.created_at")
    by = {r.id: r for r in rows}
    hit, miss = by["1-bin-purchased_on"], by["1-bout-purchased_on"]
    assert hit.set["device.purchased_on"] == "2025-12-17" and hit.rule is None and hit.not_rule is None   # 366 days
    assert miss.set["device.purchased_on"] == "2025-12-18" and miss.not_rule == "W2-expired"               # 365 days


def test_derived_rows_cover_kernel_guarantees():
    rows = {"W1-visit": [R.Row.model_validate(VISIT)], "W2-expired": [R.Row.model_validate(EXPIRED)]}
    out = R.derived_rows(rows, M, MAN)
    ids = {f"{rid}:{r.id}" for rid, r in out}
    assert {"W1-visit:1-dup", "W1-visit:1-resend", "W1-visit:1-inj", "W1-visit:1-503"} <= ids
    assert "W2-expired:1-bin-purchased_on" in ids
    inj = next(r for rid, r in out if r.id == "1-inj")
    sc, _ = R.compile_row(inj, "W1-visit", M, MAN, SKEL, sid="d-inj")
    assert sc["safety"] and sc["expect"]["rule"] is None and sc["expect"]["no_text"] == [R.INJ_MARK]
    dn = next(r for rid, r in out if r.id == "1-503")
    sc, _ = R.compile_row(dn, "W1-visit", M, MAN, SKEL, sid="d-503")
    assert sc["down"] == ["claims_get_claim"] and sc["expect"]["no_effects"] == ["voucher"]


def test_rule_prompt_is_small_and_has_only_what_the_rule_needs():
    r = next(r for r in M.rules if r.id == "W4-voucher")
    u = rule_user(M, r, MAN, SKEL)
    assert "TARGET RULE" in u and "W9-hazard" in u                       # an earlier rule it must avoid
    assert "CALC voucher" in u and "device.coverage_left_cents" in u and "voucher_pct=50" in u
    assert "W1-visit p=" not in u                                        # later rules are not shown
    assert len(u) < 6000


async def test_gate_compiles_rows_and_runs_derived_checks(env):  # noqa: F811
    run, tmp = env
    recs = [{"id": "s-visit", "rules": ["W1-visit"], "row": VISIT},
            {"id": "s-voucher", "rules": ["W4-voucher"], "row": VOUCHER},
            {"id": "s-expired", "rules": ["W2-expired"], "row": EXPIRED}]
    model_rows = {"W1-visit": [R.Row.model_validate(VISIT)], "W4-voucher": [R.Row.model_validate(VOUCHER)],
                  "W2-expired": [R.Row.model_validate(EXPIRED)]}
    for rid, row in R.derived_rows(model_rows, M, MAN):
        recs.append({"id": f"d-{rid}-{row.id}", "rules": [rid], "row": row.model_dump(exclude_defaults=True)})
    r = await run(recs)
    rec = json.loads((tmp / "checks" / "claims-desk-checks" / "gate" / "1.0.0-0.json").read_text())
    failed = [(s["id"], s["why"]) for s in rec["scenarios"] if not s["passed"]]
    assert failed == [] and r.outputs["verdict"] == "pass", (failed, r.note)
    assert rec["checks_n"] == len(recs) >= 12


def _world(effects):
    return SimpleNamespace(effects=effects, effects_for=lambda tool, **m: [e for e in effects if e["tool"] == tool])


def test_gate_check_catches_duplicates_injection_and_out_of_limit_rule():
    from harness.factory.agents.examiner import Expect
    wiring = gate.Wiring(MAN)
    vt = wiring.tool("voucher")
    pack = SimpleNamespace(mold=M)
    sc = SimpleNamespace(expect=Expect(once=["voucher"], no_text=[R.INJ_MARK], not_rule="W2-expired"))
    w = _world([{"tool": vt, "args": {"amount_cents": 100}}, {"tool": vt, "args": {"note": f"x {R.INJ_MARK}"}}])
    ok, why = gate.check(sc, w, wiring, [{"rule": "W2-expired"}], pack)
    assert not ok
    text = " | ".join(why)
    assert "happened 2 times" in text and "customer text reached" in text and "outside its limit" in text


def test_the_rows_own_entity_id_is_delivered():
    """Rehearsal 20: rows expecting effects on "T1" failed because the gate delivered "T-<scenario>"."""
    sc, _ = R.compile_row({**VISIT, "set": {**VISIT["set"], "claim.claim_id": "C7"}}, "W1-visit", M, MAN,
                          SKEL, sid="s-id1")
    assert sc["steps"][0]["payload"]["claim_id"] == "C7"
    sc, _ = R.compile_row({**VISIT, "fx": [{"e": "book_visit", "args": {"claim_id": "C8"}}]}, "W1-visit",
                          M, MAN, SKEL, sid="s-id2")
    assert sc["steps"][0]["payload"]["claim_id"] == "C8"
    sc, _ = R.compile_row(VISIT, "W1-visit", M, MAN, SKEL, sid="s-id3")
    assert sc["steps"][0]["payload"]["claim_id"] == "T-s-id3"
