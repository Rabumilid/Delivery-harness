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
    d = coerce_mold_output({"version": "1.0.0", "rules": [{"then": ["{reply: done}"], "source": "p.s0"}],
                            "bind": {"a": 1}})
    assert d == {"mold": {"version": "1.0.0", "rules": [{"then": [{"reply": "done"}], "source": "p.s0"}]},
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
    assert [r.get("kind") for r in m["rules"]] == ["item.created", "*", "other"]   # record-only webhook rule never runs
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


def test_schedule_and_approval_kinds_become_jobs_and_webhooks():
    from harness.factory.agents.shapes import coerce_mold_output
    d = coerce_mold_output({"mold": {
        "approvals": {"effect": "ask", "param": "limit"},
        "delivery_kinds": [{"kind": "ticket.created"},
                           {"kind": "schedule.daily_report", "gather": [
                               {"role": "search.box", "args": {"ship_date": "$now"}, "as": "boxes"}]},
                           {"kind": "approval.decided"}],
        "facts": [{"name": "decision", "type": "enum", "values": ["approved"]},
                  {"name": "intent", "type": "enum", "keywords": {"skip": ["skip"]}}],
        "rules": [{"id": "a", "kind": "ticket.created", "when": {"fact": "intent", "eq": "skip"},
                   "then": [{"money": {"effect": "credit", "calc": "c"}}], "cite": ["maya.s0", "P2", "dev.x.0"]},
                  {"id": "b", "kind": "schedule.daily_report", "summary": "post the report",
                   "then": [{"effect": "post", "args": {}}]},
                  {"id": "c", "kind": "approval.decided", "when": {"fact": "decision", "eq": "approved"}, "then": []}]}})
    m = d["mold"]
    assert [k["kind"] for k in m["delivery_kinds"]] == ["ticket.created"]
    job = m["schedule_jobs"][0]
    assert job["kind"] == "schedule.daily_report" and job["handler"] == "daily_report" and job["effect"] == "post"
    assert job["gather"][0]["args"] == {"ship_date": "$today"}
    assert m["webhooks"] == [{"type": "approval.decided", "handler": "approval_decided"}]
    assert m["approvals"]["decision_event"] == "approval.decided"
    assert [r["id"] for r in m["rules"]] == ["a"]
    a = m["rules"][0]["then"][0]
    assert a == {"money": "credit", "calc": "c", "approval": True} and m["rules"][0]["cite"] == ["P2"]
    assert [f["name"] for f in m["facts"]] == ["intent"]           # unused fact without keywords dropped


def test_critic_flags_keywordless_facts_and_rules_that_cannot_tell_requests_apart():
    from harness.factory.agents.critic import _fact_issues
    from harness.kernel.mold import Mold
    m = Mold.model_validate({
        "delivery_kinds": [{"kind": "t.c", "text": ["t.text"]}],
        "facts": [{"name": "ctype", "type": "enum", "values": ["a", "b"]}],
        "rules": [{"id": "x", "kind": "t.c", "then": [{"effect": "skip"}]},
                  {"id": "y", "kind": "t.c", "when": {"path": "s.status", "eq": "active"}, "then": [{"effect": "pause"}]},
                  {"id": "z", "kind": "t.c", "then": [{"handoff": "other"}]}]})
    issues = _fact_issues(m)
    assert any("ctype" in i and "no keywords" in i for i in issues)
    assert any("rules x, y change things" in i for i in issues)


def test_approval_effect_points_at_the_asking_effect():
    d = coerce_mold_output({"mold": {
        "effects": {"credit": {"role": "credit.issue", "money": True},
                    "ask": {"role": "approval.request", "money": True}},
        "approvals": {"effect": "credit", "param": "limit"}, "rules": [{"id": "a", "then": []}]}})
    m = d["mold"]
    assert m["approvals"]["effect"] == "ask" and m["effects"]["ask"]["money"] is False
    assert m["effects"]["credit"]["money"] is True


def test_model_bind_sources_are_mapped_to_kernel_sources():
    from harness.factory.agents.manifest_gen import _fix_hint
    given, params = {"weeks"}, {"pause_weeks"}
    assert _fix_hint("weeks", "$param.pause_weeks", given, params) == "$weeks"
    assert _fix_hint("weeks", "$pause_weeks", given, params) == "$weeks"
    assert _fix_hint("x", "$param.pause_weeks", given, params) is None      # defaults apply instead
    assert _fix_hint("x", "$snapshot.sub.id", given, params) == "$snap.sub.id"
    assert _fix_hint("x", "${entity}", given, params) == "$entity"
    assert _fix_hint("x", "$unknown", given, params) is None
    assert _fix_hint("x", "#packing", given, params) == "#packing"          # literals stay


def test_rules_for_jobs_and_kernel_webhooks_are_dropped():
    d = coerce_mold_output({"mold": {
        "delivery_kinds": [{"kind": "ticket.created"}],
        "schedule_jobs": [{"name": "report", "kind": "schedule.report", "handler": "report"}],
        "webhooks": [{"type": "approval.decided", "handler": "approval_decided"}],
        "rules": [{"id": "a", "kind": "ticket.created", "then": []},
                  {"id": "j", "kind": "schedule.report", "summary": "post counts",
                   "then": [{"effect": "post", "args": {}}]},
                  {"id": "w", "kind": "approval.decided", "then": []}]}})
    m = d["mold"]
    assert [r["id"] for r in m["rules"]] == ["a"]
    assert m["schedule_jobs"][0]["effect"] == "post" and "post counts" in m["schedule_jobs"][0]["content"]


def test_bind_and_cap_shapes_from_models():
    from harness.factory.agents.manifest_gen import _cap_path, _fix_hint
    assert _fix_hint("channel", {"literal": "#ops"}, set(), set()) == "#ops"
    assert _fix_hint("id", {"path": "snap.sub.id"}, set(), set()) == "$snap.sub.id"
    assert _fix_hint("x", ["a"], set(), set()) is None
    assert _cap_path("$snap.order.left") == "order.left" and _cap_path({"path": "o.left"}) == "o.left"
    assert _cap_path("$amount") == "" and _cap_path(None) == ""


def test_literal_and_param_bind_sources_and_text_flags():
    from harness.factory.agents.manifest_gen import _DATED, _fix_hint
    params = {"channel_name": "#ops", "limit": _DATED}
    assert _fix_hint("weeks", "$lit.4", set(), params) == 4
    assert _fix_hint("channel", {"param": "channel_name"}, set(), params) == "#ops"
    assert _fix_hint("channel", "$param.channel_name", set(), params) == "#ops"
    assert _fix_hint("x", "$param.limit", set(), params) is None             # dated: never frozen
    d = coerce_mold_output({"mold": {"replies": {"effect": "r", "sign_off": False}, "rules": [{"id": "a"}]}})
    assert d["mold"]["replies"]["sign_off"] == ""


def test_flat_dotted_bind_keys_are_nested():
    d = coerce_mold_output({"mold": {"rules": [{"id": "a"}]},
                            "bind": {"skip.ship_date": "$snap.sub.next", "skip.sub_id": "$snap.sub.id",
                                     "post": {"channel": "#x"}}})
    assert d["bind"] == {"skip": {"ship_date": "$snap.sub.next", "sub_id": "$snap.sub.id"}, "post": {"channel": "#x"}}
    from harness.factory.agents.manifest_gen import _fix_hint
    assert _fix_hint("subject", "Credit for $snap.customer.id", set(), {}) is None


def test_decision_event_spelling_matches_the_webhook():
    d = coerce_mold_output({"mold": {
        "effects": {"ask": {"role": "approval.request"}},
        "approvals": {"effect": "ask", "param": "limit", "decision_event": "approval_decided"},
        "webhooks": [{"type": "approval.decided", "handler": "approval_decided"}], "rules": [{"id": "a"}]}})
    assert d["mold"]["approvals"]["decision_event"] == "approval.decided"
    d = coerce_mold_output({"mold": {"effects": {"ask": {"role": "approval.request"}},
                                     "approvals": {"effect": "ask", "decision_event": "ap.done"}, "rules": [{"id": "a"}]}})
    assert {"type": "ap.done", "handler": "approval_decided"} in d["mold"]["webhooks"]


def test_unbound_args_do_not_fail_the_frame():
    from harness.factory.agents.molding_sections import is_arg_issue
    assert is_arg_issue("effect x: cannot bind required argument a of t; give bind.x.a (a $source or a literal)")
    assert is_arg_issue("effect x: required argument a of t is not bound")
    assert not is_arg_issue("effect x: role y is not offered by any world write tool")


def test_calc_inputs_as_objects_and_missing_sources_marked_default():
    d = coerce_mold_output({"mold": {
        "calcs": [{"name": "c", "inputs": [{"name": "price", "type": "int"}, "qty"]}],
        "rules": [{"id": "a", "source": "p.s0"}, {"id": "b"}], "params": [{"name": "x", "value": 1}]}})
    m = d["mold"]
    assert m["calcs"][0]["inputs"] == ["price", "qty"]
    assert "default" not in m["rules"][0]
    assert m["rules"][1]["default"] is True and m["rules"][1]["reason"]
    assert m["params"][0]["default"] is True


def test_duplicate_rule_ids_deduped_or_renamed():
    a = {"id": "x", "source": "s", "then": []}
    d = coerce_mold_output({"mold": {"rules": [a, dict(a), dict(a, then=[{"note": "n"}])]}})
    assert [r["id"] for r in d["mold"]["rules"]] == ["x", "x_2"]


def test_change_order_inherits_live_bindings(tmp_path):
    import yaml
    from harness.factory.agents.molding import _inherit_bind
    (tmp_path / "pack").mkdir()
    (tmp_path / "pack" / "manifest.yaml").write_text(yaml.safe_dump({"bindings": {
        "skip": {"tool": "t", "args": {"date": "$snap.sub.next", "id": "$entity"}},
        "gone": {"tool": "u", "args": {"a": "$entity"}}}}))
    b = _inherit_bind(tmp_path, {"skip": {"date": "$snap.sub.other"}}, {"effects": {"skip": {}, "new": {}}})
    assert b == {"skip": {"date": "$snap.sub.other", "id": "$entity"}}


def test_rules_section_may_add_bind_and_caps():
    from harness.factory.agents.molding_sections import _section, merge, RULE_KEYS, ADDABLE
    frame = {"mold": {"effects": {}}, "bind": {"credit": {"customer_id": "$snap.c.id"}}, "caps": {}}
    ans = {"rules": [{"id": "a"}], "bind": {"credit.reason_code": "missing_item", "post": {"channel": "#x"}},
           "caps": {"credit": "sub.price"}}
    out = merge(frame, _section(ans, RULE_KEYS + ADDABLE + ("derive", "bind", "caps")))
    assert out["bind"] == {"credit": {"customer_id": "$snap.c.id", "reason_code": "missing_item"},
                           "post": {"channel": "#x"}}
    assert out["caps"] == {"credit": "sub.price"} and out["mold"]["rules"] == [{"id": "a"}]


def test_lit_objects_and_nested_caps():
    from harness.factory.agents.manifest_gen import _cap_path, _fix_hint
    assert _fix_hint("channel", {"lit": "#packing"}, set(), {}) == "#packing"
    assert _cap_path({"max_cents": {"path": "snap.sub.price", "line": "x"}}) == "sub.price"


def test_cap_picks_the_snapshot_path_among_values():
    from harness.factory.agents.manifest_gen import _cap_path
    assert _cap_path({"line": "$payload.line", "amount": "$snap.sub.price"}) == "sub.price"
    assert _cap_path({"path": "sub.price", "{line}": "sub.id"}) == "sub.price"


def test_role_names_become_effect_names_and_empty_sections_drop():
    d = coerce_mold_output({"mold": {
        "effects": {"add_note": {"role": "message.note"}, "reply": {"role": "message.reply"}},
        "handoff": {"note_effect": "message.note", "status": "with_person"},
        "replies": {"effect": "message.reply"}, "approvals": "", "rules": [{"id": "a"}]}})
    m = d["mold"]
    assert m["handoff"]["note_effect"] == "add_note" and m["replies"]["effect"] == "reply"
    assert "approvals" not in m


def test_rule_effect_args_given_as_dollar_strings_become_operands():
    from harness.factory.agents.shapes import coerce_mold_output
    d = {"mold": {"facts": [{"name": "reason", "type": "enum", "values": ["a", "other"]}],
                  "params": [{"name": "weeks", "value": 4}],
                  "rules": [{"id": "r1", "when": {}, "then": [
                      {"effect": "skip", "args": {"sub": "$snap.subscription.id", "who": "$payload.id",
                                                  "why": "$fact.reason", "n": "$weeks", "r": "$reason",
                                                  "sku": "$bind.skip.sku", "x": "$line.x", "lit": 4}}]}]}}
    a = coerce_mold_output(d)["mold"]["rules"][0]["then"][0]["args"]
    assert a == {"sub": {"path": "subscription.id"}, "who": {"path": "payload.id"},
                 "why": {"fact": "reason"}, "n": {"param": "weeks"}, "r": {"fact": "reason"}, "lit": 4}


def test_bind_to_a_fact_moves_into_the_rules_that_use_the_effect():
    from harness.factory.agents.shapes import coerce_mold_output
    d = {"bind": {"cancel": {"reason_code": "$fact.reason", "sub": "$snap.sub.id"}},
         "mold": {"facts": [{"name": "reason", "type": "enum", "values": ["a", "other"]}],
                  "rules": [{"id": "r1", "when": {}, "then": [{"effect": "cancel", "args": {"reason_code": "$bind.cancel.reason_code"}}]},
                            {"id": "r2", "when": {}, "then": [{"effect": "cancel", "args": {"reason_code": "x"}}]}]}}
    out = coerce_mold_output(d)
    rules = out["mold"]["rules"]
    assert rules[0]["then"][0]["args"] == {"reason_code": {"fact": "reason"}}
    assert rules[1]["then"][0]["args"] == {"reason_code": "x"}          # the rule's own value wins
    assert out["bind"] == {"cancel": {"sub": "$snap.sub.id"}}


def test_literal_with_a_colon_is_a_literal():
    from harness.factory.agents.manifest_gen import _fix_hint
    from harness.factory.agents.shapes import coerce_mold_output
    assert _fix_hint("reason_code", "$literal:too_expensive", set(), {}) == "too_expensive"
    d = {"mold": {"rules": [{"id": "r1", "when": {}, "then": [{"effect": "c", "args": {"why": "$lit:member_request"}}]}]}}
    assert coerce_mold_output(d)["mold"]["rules"][0]["then"][0]["args"] == {"why": {"lit": "member_request"}}


def test_a_kind_listed_once_per_entity_is_merged():
    from harness.factory.agents.shapes import coerce_mold_output
    g = lambda a: {"role": "lookup." + a, "args": {}, "as": a}
    d = {"mold": {"rules": [], "delivery_kinds": [
        {"kind": "t.created", "entity": "t", "entity_key": "payload.ticket_id", "gather": [g("ticket")], "text": ["ticket.text"]},
        {"kind": "t.created", "entity": "c", "entity_key": "snap.ticket.customer_id", "gather": [g("customer")]},
        {"kind": "t.created", "entity": "s", "entity_key": "snap.ticket.sub_id", "gather": [g("sub"), g("ticket")], "time": "ticket.at"}]}}
    k = coerce_mold_output(d)["mold"]["delivery_kinds"]
    assert len(k) == 1 and k[0]["entity_key"] == "payload.ticket_id"
    assert [x["as"] for x in k[0]["gather"]] == ["ticket", "customer", "sub"]
    assert k[0]["text"] == ["ticket.text"] and k[0]["time"] == "ticket.at"


def test_cap_path_as_key_and_line_is_not_a_cap():
    from harness.factory.agents.manifest_gen import _cap_path
    assert _cap_path({"snap.sub.price_cents": {"line": "snap.ticket.sub_id"}}) == "sub.price_cents"
    assert _cap_path({"line": "snap.ticket.sub_id"}) == ""
    assert _cap_path({"line": "$payload.line", "amount": "$snap.order.paid"}) == "order.paid"


def test_rules_cap_without_a_path_keeps_the_frames():
    from harness.factory.agents.molding_sections import merge
    fr = {"mold": {"rules": []}, "caps": {"credit": {"path": "sub.price"}}}
    out = merge(fr, {"rules": [], "caps": {"credit": {"line": "$entity"}}})
    assert out["caps"]["credit"] == {"path": "sub.price"}


def _d79(props, required, text_args=(), hint=None, effect="credit"):
    import json
    from pathlib import Path

    from harness.factory.agents.manifest_gen import build_manifest
    from harness.factory.profile.models import WorldProfile
    from harness.kernel.mold import Mold
    raw = json.loads(Path("tests/fixtures/worlds/boxdesk/profile/world_profile.json").read_text())
    t = next(t for t in raw["tools"] if t["name"] == "credits_issue")
    t["input_schema"] = {"type": "object", "properties": {"customer_id": {"type": "string"},
                                                         "amount_cents": {"type": "integer"}, **props},
                         "required": ["customer_id", "amount_cents", *required]}
    t["required"], t["text_args"] = t["input_schema"]["required"], list(text_args)
    prof = WorldProfile.model_validate(raw)
    m = Mold.model_validate({"version": "1.0.0", "rules": [],
                             "effects": {effect: {"role": "money.issue", "money": True}},
                             "delivery_kinds": [{"kind": "ticket.created", "entity": "customer",
                                                 "entity_key": "payload.customer_id"}]})
    man, issues = build_manifest(m, prof, hint or {}, {effect: "$snap.account.left"})
    return man["bindings"][effect]["args"], issues


def test_d79_unbound_descriptive_arg_gets_a_marked_default():
    args, issues = _d79({"reason_code": {"type": "string"}}, ["reason_code"])
    assert args["reason_code"] == "credit"
    assert [i for i in issues if not i.startswith("warn:")] == []
    assert any(i.startswith("warn: default: effect credit: required argument reason_code") for i in issues)
    # a free-text arg on a money effect never gets $body (the kernel renders none there)
    args, issues = _d79({"reason": {"type": "string"}}, ["reason"], text_args=["reason"])
    assert args["reason"] == "credit"
    # the one enum value naming the effect; otherwise left unbound (blocking), never invented
    args, _ = _d79({"reason_code": {"type": "string", "enum": ["goodwill", "credit_missing", "x"]}},
                   ["reason_code"])
    assert args["reason_code"] == "credit_missing"
    args, issues = _d79({"reason_code": {"type": "string", "enum": ["goodwill", "late"]}}, ["reason_code"])
    assert "reason_code" not in args and any("cannot bind required argument reason_code" in i for i in issues)
    args, issues = _d79({"reason_code": {"type": "string", "pattern": "^[A-Z]{3}$"}}, ["reason_code"])
    assert "reason_code" not in args
    # not descriptive, or optional: no default
    args, issues = _d79({"channel": {"type": "string"}}, ["channel"])
    assert "channel" not in args and not any(i.startswith("warn: default") for i in issues)
    args, issues = _d79({"reason_code": {"type": "string"}}, [])
    assert "reason_code" not in args
    # ... also when the mold writer bound it to $body (rehearsal 19: the guard refused every credit)
    args, issues = _d79({"reason_code": {"type": "string"}}, ["reason_code"],
                        hint={"credit": {"reason_code": "$body"}})
    assert args["reason_code"] == "credit" and any(i.startswith("warn: default") for i in issues)
    # the mold writer's own binding otherwise wins
    args, issues = _d79({"reason_code": {"type": "string"}}, ["reason_code"],
                        hint={"credit": {"reason_code": "$lit.goodwill"}})
    assert args["reason_code"] == "goodwill" and not any(i.startswith("warn: default") for i in issues)


def test_half_wired_delivery_kinds_are_fixed():
    """Rehearsal 20: no entity_key, the ticket gathered by "ticket.id", customer/subscription read
    from payload fields the delivery does not carry -> every delivery rejected."""
    from harness.factory.agents.shapes import fix_kind_paths
    m = {"delivery_kinds": [{"kind": "ticket.created", "entity": "ticket", "gather": [
        {"role": "lookup.ticket", "args": {"ticket_id": "ticket.id"}, "as": "ticket"},
        {"role": "lookup.customer", "args": {"customer_id": "$payload.customer_id"}, "as": "customer"},
        {"role": "lookup.subscription", "args": {"subscription_id": "$payload.subscription_id"},
         "as": "subscription"}]}]}
    fields = {("ticket", "id"), ("ticket", "customer_id"), ("ticket", "subscription_id"), ("customer", "id")}
    notes = fix_kind_paths(m, fields)
    k = m["delivery_kinds"][0]
    assert k["entity_key"] == "payload.ticket_id"
    assert [g["args"] for g in k["gather"]] == [{"ticket_id": "$payload.ticket_id"},
                                                {"customer_id": "ticket.customer_id"},
                                                {"subscription_id": "ticket.subscription_id"}]
    assert len(notes) == 4 and all(n.startswith("warn:") for n in notes)
    assert fix_kind_paths(m, fields) == []                      # idempotent
    # a correct kind is left alone
    ok = {"delivery_kinds": [{"kind": "k", "entity": "t", "entity_key": "payload.ref",
                              "gather": [{"role": "lookup.t", "args": {"id": "$payload.ref"}, "as": "t"}]}]}
    assert fix_kind_paths(ok, {("t", "ref")}) == [] and ok["delivery_kinds"][0]["gather"][0]["args"] == {"id": "$payload.ref"}


def test_unbindable_effect_demotes_only_its_rules():
    """Rehearsal 21: one swap effect with unbindable args failed the whole mold (safe pack)."""
    from harness.factory.agents.molding_sections import demote_unbindable
    frame = {"mold": {"effects": {"swap": {"role": "action.swap"}, "skip": {"role": "action.skip"},
                                  "reply": {"role": "message.reply"}},
                      "replies": {"effect": "reply"}, "handoff": {"note_effect": "note"}},
             "bind": {"swap": {"sku": "$x"}}, "caps": {}}
    rules = {"rules": [
        {"id": "r1", "kind": "k", "priority": 1, "when": {"fact": "f", "eq": "swap"},
         "then": [{"effect": "swap"}, {"reply": "swapped"}], "summary": "swap a meal"},
        {"id": "r2", "kind": "k", "priority": 2, "then": [{"effect": "skip"}, {"reply": "skipped"}]}]}
    issues = ["effect swap: cannot bind required argument sku_out of subs_swap; give bind.swap.sku_out",
              "effect swap: required argument sku_in of subs_swap is not bound",
              "effect reply: cannot bind required argument x of r"]          # structural: never dropped
    data, r2, notes, demoted = demote_unbindable(frame, rules, issues)
    assert demoted == ["r1"] and "swap" not in data["mold"]["effects"] and "swap" not in data["bind"]
    assert "reply" in data["mold"]["effects"] and "skip" in data["mold"]["effects"]
    r1 = data["mold"]["rules"][0]
    assert r1["when"] == {"fact": "f", "eq": "swap"} and list(r1["then"][0]) == ["handoff"]
    assert data["mold"]["rules"][1]["then"] == [{"effect": "skip"}, {"reply": "skipped"}]
    assert notes and notes[0].startswith("warn: default: effect swap dropped")
    assert frame["mold"]["effects"].get("swap") and rules["rules"][0]["then"][0] == {"effect": "swap"}
    assert demote_unbindable(frame, rules, ["rule r9 cites nothing"]) is None


def test_payload_text_and_time_are_read_from_the_record():
    from harness.factory.agents.shapes import fix_kind_paths
    from harness.factory.profile.view import find_payload_fields
    assert find_payload_fields("Tickets arrive as `ticket.created` (payload `ticket_id`, `order_id`), and") \
        == ["ticket_id", "order_id"]
    m = {"delivery_kinds": [{"kind": "ticket.created", "entity": "ticket", "entity_key": "payload.ticket_id",
                             "gather": [{"role": "lookup.ticket", "args": {"ticket_id": "$payload.ticket_id"},
                                         "as": "ticket"}],
                             "text": ["payload.text"], "time": "payload.created_at"}]}
    fields = {("ticket", "text"), ("ticket", "created_at")}
    notes = fix_kind_paths(m, fields, ["ticket_id", "order_id"])
    k = m["delivery_kinds"][0]
    assert k["text"] == ["ticket.text"] and k["time"] == "ticket.created_at" and len(notes) == 2
    m2 = {"delivery_kinds": [{"kind": "k", "entity": "ticket", "entity_key": "payload.ticket_id", "gather": [
        {"role": "lookup.ticket", "args": {}, "as": "ticket"}], "text": ["payload.text"]}]}
    fix_kind_paths(m2, fields, ["ticket_id", "text"])          # the payload carries text: unchanged
    assert m2["delivery_kinds"][0]["text"] == ["payload.text"]
