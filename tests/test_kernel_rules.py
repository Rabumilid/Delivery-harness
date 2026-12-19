"""Kernel rule engine, mold validator, params_at, calc registry: on a small NON-refund mold."""
from datetime import datetime, timezone

import pytest

from harness.kernel.calcs import CalcRegistry
from harness.kernel.mold import Mold, params_at, validate_mold
from harness.kernel.rules import Ctx, Engine

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)

MOLD = {
    "client": {"name": "Synthetic Utility"},
    "delivery_kinds": [{"kind": "invoice.disputed", "entity": "invoice",
                        "entity_key": "payload.invoice_id"}],
    "facts": [{"name": "reason", "type": "enum", "values": ["billing_error", "hardship", "other"],
               "source": "brief"},
              {"name": "fraud", "type": "bool", "safety": True, "source": "brief"}],
    "params": [{"name": "waiver_limit_cents", "value": 5000, "source": "finance",
                "versions": [{"value": 5000, "effective_from": "start"},
                             {"value": 2000, "effective_from": "2026-03-01T00:00:00+00:00"}]},
               {"name": "grace_days", "value": 14, "source": "brief"}],
    "derive": {"age": {"days_between": [{"path": "invoice.due_on"}, "now"]}},
    "calcs": [{"name": "waiver", "returns": "money lines"}],
    "effects": {"waive": {"role": "money.credit", "money": True},
                "reply": {"role": "message.reply"}, "note": {"role": "message.note"},
                "set_status": {"role": "status.set"},
                "ask_approval": {"role": "approval.request"}},
    "approvals": {"effect": "ask_approval", "param": "waiver_limit_cents",
                  "hold_template": "hold", "subject_template": "subject", "cite": ["F9"],
                  "on_reject": [{"note": "rejected"}, {"status": "with_person"}]},
    "handoff": {"note_template": "handoff"},
    "replies": {"sign_off": "Billing team"},
    "rules": [
        {"id": "F1", "priority": 1, "when": {"fact": "fraud", "eq": True},
         "then": [{"handoff": "possible fraud"}], "cite": ["F1"], "source": "brief"},
        {"id": "F2", "priority": 2, "when": {"var": "age", "gt": {"param": "grace_days"}},
         "then": [{"reply": "too_late"}, {"status": "solved"}], "cite": ["F2"],
         "source": "brief"},
        {"id": "F3", "priority": 3, "when": {"fact": "reason", "in": ["billing_error"]},
         "then": [{"money": "waive", "calc": "waiver", "approval": True},
                  {"reply": "waived", "vars": {"total": {"calc": "waiver", "key": "total"}}},
                  {"status": "solved"}], "cite": ["F3"], "source": "brief"},
    ],
}
TEMPLATES = {"too_late": "Sorry, {age} days is past the {grace_days}-day window (policy {cites}).",
             "waived": "We waived {total:money} (policy {cites}).", "hold": "Needs approval.",
             "subject": "{name}: {amount:money}", "rejected": "Rejected {amount:money}.",
             "handoff": "To a person: {reason}."}


def _engine(amount=1500, boom=False):
    calcs = CalcRegistry()

    @calcs.register("waiver")
    def waiver(c):
        if boom:
            raise KeyError("fee")
        return {"lines": [{"line": "FEE", "amount": amount, "name": "late fee"}],
                "total": amount, "cite": ["F7"]}
    return Engine(Mold.model_validate(MOLD), calcs, TEMPLATES)


def _run(eng, reason="billing_error", fraud=False, due="2026-03-05", params=None):
    p = params or {"waiver_limit_cents": 5000, "grace_days": 14}
    return eng.decide("invoice.disputed", {"reason": reason, "fraud": fraud},
                      {"invoice": {"due_on": due}}, p, NOW)


def test_money_rule_with_calc_cites_and_template():
    p = _run(_engine())
    assert (p.outcome, p.status, p.rule_id) == ("handled", "solved", "F3")
    assert [(e.action, e.line_id, e.params["amount"]) for e in p.effects if e.action == "waive"] \
        == [("waive", "FEE", 1500)]
    assert p.clauses == ["F3", "F7"]
    body = next(e for e in p.effects if e.action == "reply").params["body"]
    assert "$15.00" in body and "F3, F7" in body and body.endswith("Billing team")
    assert next(e for e in p.effects if e.action == "waive").role == "money.credit"


def test_safety_fact_first_and_handoff_shape():
    p = _run(_engine(), fraud=True)
    assert p.status == "with_person" and [e.action for e in p.effects] == ["note", "set_status"]
    assert "possible fraud" in p.effects[0].params["body"] and p.clauses == ["F1"]


def test_days_between_and_params():
    p = _run(_engine(), due="2026-02-01")
    assert p.rule_id == "F2" and "37 days" in p.effects[0].params["body"]


def test_above_limit_defers_with_request_and_after_approval():
    p = _run(_engine(amount=6000))
    assert (p.outcome, p.status) == ("deferred", "waiting")
    assert [e.action for e in p.effects] == ["ask_approval", "reply"]
    assert p.effects[0].params == {"amount": 6000, "subject": "late fee: $60.00"}
    assert [e.params.get("amount") for e in p.after_approval if e.action == "waive"] == [6000]
    assert "F9" in p.clauses and [e.action for e in p.on_reject] == ["note", "set_status"]
    exactly = _run(_engine(amount=5000))
    assert exactly.outcome == "handled"            # strictly above only


def test_guards_and_failures_hand_off_without_money():
    for eng in (_engine(amount=0), _engine(boom=True)):
        p = _run(eng)
        assert p.status == "with_person" and not [e for e in p.effects if e.action == "waive"]
    nomatch = _run(_engine(), reason="other")
    assert nomatch.status == "with_person" and "no rule matched" in nomatch.summary


def test_unknown_values_never_satisfy_ordering():
    eng = _engine()
    ctx = Ctx(eng.mold, eng.calcs, {}, {}, {"grace_days": 14}, NOW)
    assert ctx.cond({"var": "age", "gt": {"param": "grace_days"}}) is False
    assert ctx.cond({"path": "invoice.due_on", "missing": True}) is True


def test_params_at_selects_by_item_time():
    m = Mold.model_validate(MOLD)
    assert params_at(m, datetime(2026, 2, 1, tzinfo=timezone.utc))["waiver_limit_cents"] == 5000
    assert params_at(m, datetime(2026, 3, 2, tzinfo=timezone.utc))["waiver_limit_cents"] == 2000
    assert params_at(m, None)["waiver_limit_cents"] == 5000
    assert params_at(m, NOW, {"grace_days": 7})["grace_days"] == 7


def test_validator_clean_then_catches_reference_errors():
    m = Mold.model_validate(MOLD)
    blocking = [i for i in validate_mold(m, calc_names={"waiver"}, template_names=set(TEMPLATES))
                if not i.startswith("warn:")]
    assert blocking == []
    bad = dict(MOLD, rules=MOLD["rules"] + [
        {"id": "F4", "priority": 0, "then": [{"reply": "nope"}], "source": "x"},
        {"id": "F5", "when": {"fact": "ghost", "eq": 1, "param": "nolimit"},
         "then": [{"effect": "teleport"}]}])
    issues = validate_mold(Mold.model_validate(bad), calc_names=set(),
                           template_names=set(TEMPLATES), profile_roles={"message.reply"})
    text = "\n".join(issues)
    for needle in ("fact 'ghost' is used but not defined", "unreachable",
                   "template 'nope' is used but not defined", "calc 'waiver' is declared but not "
                   "implemented", "effect 'teleport' is used but not in the effects table",
                   "rule F5: needs a source", "role 'money.credit' not offered by the world"):
        assert needle in text, needle


def test_get_path_accepts_snap_prefix_and_indexes():
    from harness.kernel.rules import get_path
    snap = {"sub": {"items": [{"sku": "A"}, {"sku": "B"}]}}
    assert get_path(snap, "snap.sub.items[1].sku") == "B"
    assert get_path(snap, "sub.items.0.sku") == "A"
    assert get_path(snap, "sub.items[5].sku") is None


def test_get_path_accepts_dollar_and_snapshot_prefixes():
    from harness.kernel.rules import get_path
    snap = {"ticket": {"text": "hi"}, "payload": {"id": "T1"}}
    assert get_path(snap, "$snap.ticket.text") == "hi"
    assert get_path(snap, "snapshot.ticket.text") == "hi"
    assert get_path(snap, "$payload.id") == "T1"


@pytest.mark.parametrize("ret", [1500, {"amount": 1500}])
def test_money_calc_may_return_one_amount(ret):
    calcs = CalcRegistry()
    calcs.register("waiver")(lambda c: ret)
    p = _run(Engine(Mold.model_validate(MOLD), calcs, TEMPLATES))
    assert [(e.action, e.line_id, e.params["amount"]) for e in p.effects if e.action == "waive"] \
        == [("waive", "-", 1500)]
    bad = CalcRegistry()
    bad.register("waiver")(lambda c: 0)
    assert _run(Engine(Mold.model_validate(MOLD), bad, TEMPLATES)).status == "with_person"


def test_handoff_keeps_the_rules_own_note_and_reply_but_nothing_else():
    """Rehearsal 20: a hand-off rule's explicit note (and reply) were dropped for the generic note."""
    import copy
    m = copy.deepcopy(MOLD)
    m["rules"][0]["then"] = [{"handoff": "possible fraud"},
                             {"effect": "note", "args": {"body": {"lit": "Fraud flag: to the risk team."}}},
                             {"money": "waive", "calc": "waiver"}, {"reply": "too_late"},
                             {"status": "with_person"}]
    calcs = CalcRegistry()
    calcs.register("waiver")(lambda c: {"lines": [{"line": "FEE", "amount": 100}], "total": 100})
    p = Engine(Mold.model_validate(m), calcs, TEMPLATES).decide(
        "invoice.disputed", {"reason": "billing_error", "fraud": True}, {"invoice": {"due_on": "2026-02-01"}},
        {"waiver_limit_cents": 5000, "grace_days": 14}, NOW)
    assert [e.action for e in p.effects] == ["note", "set_status", "reply"]
    assert p.effects[0].params["body"] == "Fraud flag: to the risk team."
    assert p.status == "with_person" and not any(e.action == "waive" for e in p.effects)


def test_validator_flags_unknown_action_shapes():
    """Rehearsal 25: {calc, key} written as an action only failed at delivery time."""
    from harness.kernel.mold import validate_mold
    m = Mold.model_validate({"version": "1", "rules": [{"id": "r7", "kind": "k", "source": "s",
                                                        "then": [{"calc": "x", "key": "y"}, {"reply": "t"}]}]})
    assert any(i.startswith("rule r7: then has an unknown action ['calc', 'key']") for i in validate_mold(m))
