"""Generic shape fixes for model outputs: fixture nesting, hand-off expectations, mold coercion."""
from types import SimpleNamespace as NS

from harness.factory.agents.shapes import (coerce_mold_output, conform_result, normalise_expect,
                                           result_skeleton)

KNOWN_FLAT = {"id", "delivered_on", "lines[*]", "lines[*].paid", "lines[*].line_id"}
KNOWN_WRAPPED = {"item.id", "item.created_at", "item.ref", "item_id", "text"}


def test_unwraps_an_extra_level():
    r, ch = conform_result({"order": {"id": "O1", "delivered_on": "2026-01-01",
                                      "lines": [{"line_id": "L1", "paid": 5}]}}, KNOWN_FLAT)
    assert ch and r["id"] == "O1" and r["lines"][0]["paid"] == 5


def test_unwraps_a_doubled_wrapper_but_keeps_the_real_one():
    r, ch = conform_result({"item": {"item": {"id": "X", "ref": "O1"}, "item_id": "X"}}, KNOWN_WRAPPED)
    assert ch and r == {"item": {"id": "X", "ref": "O1"}, "item_id": "X"}


def test_wraps_when_the_real_key_is_missing():
    r, ch = conform_result({"id": "X", "created_at": "t", "ref": "O1"}, KNOWN_WRAPPED)
    assert ch and r == {"item": {"id": "X", "created_at": "t", "ref": "O1"}}


def test_correct_result_is_left_alone():
    good = {"item": {"id": "X", "ref": "O1"}, "item_id": "X", "text": "hi"}
    assert conform_result(good, KNOWN_WRAPPED) == (good, False)
    assert conform_result(None, KNOWN_FLAT) == (None, False)


def test_skeleton_follows_real_nesting():
    prof = NS(schema_map=[NS(tool="t", path=p, type=ty, examples=ex) for p, ty, ex in [
        ("item.id", "id", ["X1"]), ("item_id", "id", []), ("lines[*]", "collection", []),
        ("lines[*].paid", "int_cents", [100])]])
    assert result_skeleton(prof, "t") == {"item": {"id": "X1"}, "item_id": "...", "lines": [{"paid": 100}]}


def test_handoff_expectation_becomes_status():
    item = {"expect": {"effects": [{"effect": "handoff"}, {"effect": "note"}], "no_effects": ["refund", "ask"]}}
    normalise_expect(item, {"note", "refund", "reply"}, "with_person")
    assert item["expect"] == {"effects": [{"effect": "note"}], "no_effects": ["refund"], "status": "with_person"}


def test_mold_without_wrapper_and_flow_strings():
    d = coerce_mold_output({"version": "1.0.0", "rules": [{"then": ["{reply: done}"]}], "bind": {"a": 1}})
    assert d == {"mold": {"version": "1.0.0", "rules": [{"then": [{"reply": "done"}]}]},
                 "bind": {"a": 1}, "caps": {}}
    assert coerce_mold_output(d) == d        # idempotent


def test_approvals_list_and_bare_words_are_coerced():
    d = coerce_mold_output({"mold": {"rules": [{}], "approvals": [{"effect": "ask", "on_reject": ["note", "x"]}]}})
    assert d["mold"]["approvals"] == {"effect": "ask", "on_reject": [{"note": "approval rejected"}, "x"]}


def test_schema_errors_become_located_issues():
    import pytest
    from pydantic import ValidationError

    from harness.factory.agents.shapes import schema_issues
    from harness.kernel.mold import Mold
    with pytest.raises(ValidationError) as ei:
        Mold.model_validate({"version": "1.0.0", "rules": [], "approvals": {"on_reject": ["x"]}})
    issues = schema_issues(ei.value)
    assert any(i.startswith("schema: approvals.on_reject.0:") and '"x"' in i for i in issues)


def test_operators_written_as_calcs_are_rewritten():
    d = coerce_mold_output({"mold": {"rules": [{}], "derive": {
        "days": {"calc": "days_between", "args": [{"path": "o.at"}, "now"]},
        "flag": {"calc": "any", "args": [{"fact": "a"}, {"fact": "b"}]},
        "own": {"calc": "my_calc"}}}})
    assert d["mold"]["derive"] == {"days": {"days_between": [{"path": "o.at"}, "now"]},
                                   "flag": {"any": [{"fact": "a"}, {"fact": "b"}]}, "own": {"calc": "my_calc"}}


def test_fact_shapes_are_coerced():
    d = coerce_mold_output({"mold": {"rules": [{}], "facts": [
        {"name": "a", "keywords": [["x", "y"]], "default": {"value": False, "reason": "assumed"}}]}})
    assert d["mold"]["facts"][0] == {"name": "a", "keywords": ["x", "y"], "default": True, "reason": "assumed"}


def test_fact_refs_fixed_typos_and_derived_names():
    from harness.factory.agents.shapes import fix_near_names
    m = {"facts": [{"name": "defective"}, {"name": "gift_order"}], "derive": {"why": {"lit": 1}},
         "rules": [{"when": {"all": [{"fact": "defectve"}, {"fact": "why"}, {"fact": "unknown_thing"}]}}]}
    notes = fix_near_names(m)
    assert m["rules"][0]["when"]["all"] == [{"fact": "defective"}, {"var": "why"}, {"fact": "unknown_thing"}]
    assert len(notes) == 2           # the unknown fact stays for the critic and the repair pass


def test_rule_kind_from_id_and_nulls_dropped():
    d = coerce_mold_output({"mold": {
        "delivery_kinds": [{"kind": "item.created"}], "webhooks": [{"type": "item.settled"}],
        "handoff": {"status": "x", "note_template": None},
        "rules": [{"id": "item.created.1", "kind": "*"}, {"id": "item.settled_ok"},
                  {"id": "global_safety", "kind": "*"}, {"id": "item.created.2", "kind": "other"}]}})
    m = d["mold"]
    assert [r.get("kind") for r in m["rules"]] == ["item.created", "item.settled", "*", "other"]
    assert m["handoff"] == {"status": "x"}


def test_reply_text_written_as_template_name_is_used_as_is():
    from harness.factory.agents.builder import TEMPLATE_NAME, literal_template
    need = {"kind": "reply", "used_by": ["R"], "cite": [], "vars": {"amount"}}
    assert not TEMPLATE_NAME.match("Sorry, we will refund {amount}.") and TEMPLATE_NAME.match("defect_offer")
    assert literal_template("Sorry, we will refund {amount}.", need) == "Sorry, we will refund {amount}."
    assert literal_template("Use {unknown} here", need) == "Use {{unknown}} here"


def test_effect_style_reply_status_note_become_actions():
    d = coerce_mold_output({"mold": {"handoff": {"status_effect": "set_state"}, "rules": [{"id": "a", "then": [
        {"effect": "reply", "args": {"template": "ask_id", "n": {"lit": 1}}},
        {"effect": "set_state", "args": {"status": "pending"}},
        {"effect": "note", "args": {"template": "inner"}},
        {"effect": "book", "args": {"slot": "x"}}]}]}})
    assert d["mold"]["rules"][0]["then"] == [{"reply": "ask_id", "vars": {"n": {"lit": 1}}}, {"status": "pending"},
                                             {"note": "inner"}, {"effect": "book", "args": {"slot": "x"}}]


def test_delivery_kind_fields_given_as_operands_are_coerced():
    from harness.factory.agents.shapes import coerce_mold_output
    d = coerce_mold_output({"mold": {"rules": [], "delivery_kinds": [
        {"kind": "a.b", "time": {"now": True}, "text": "ticket.text"},
        {"kind": "c.d", "time": {"path": "x.created_at"}}]}})
    k = d["mold"]["delivery_kinds"]
    assert k[0]["time"] == "" and k[0]["text"] == ["ticket.text"] and k[1]["time"] == "x.created_at"
