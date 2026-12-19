"""World profiler: Halden acceptance from saved notes, a synthetic non-refund world, probe safety
and budget, model labeller safety merge, time zone / deadline capture, domain-word lint."""
import asyncio
import json
import re
from pathlib import Path

import pytest

from harness import config
from harness.factory.profile import labeller
from harness.factory.profile.classify import classify_all
from harness.factory.profile.models import ToolProfile
from harness.factory.profile.probe import observations_from_samples, probe_practice
from harness.factory.profile.profiler import (build_profile, load_policy_pages, review_markdown,
                                               write_profile)
from harness.factory.profile.view import find_delivery_deadline, find_timezone, parse_view

ROOT = Path(__file__).resolve().parent.parent
HALDEN = ROOT / "notes" / "worlds" / "halden-order-1"
SAMPLES = ROOT / "tests" / "fixtures" / "profile" / "samples"


@pytest.fixture(autouse=True)
def _tmp_events(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "h.db")


def _halden_profile():
    view = json.loads((HALDEN / "view.json").read_text())
    tools_doc = json.loads((HALDEN / "world_tools.json").read_text())
    tools = classify_all(tools_doc)
    obs = observations_from_samples(SAMPLES, {t.name for t in tools})
    return build_profile("halden-order-1", view, tools_doc, obs,
                         load_policy_pages(ROOT / "notes" / "policy"), tools=tools), tools_doc


# ------------------------------------------------------------------ acceptance: Halden from notes

def test_halden_profile_from_saved_notes(tmp_path):
    p, tools_doc = _halden_profile()
    assert [pe.id for pe in p.view.personas] == ["rosa", "tomas", "ivy", "sam"]
    assert all(pe.suggested_questions for pe in p.view.personas)
    kinds = {k.name: k.channel for k in p.view.kinds}
    assert kinds == {"ticket.created": "delivery", "approval.decided": "webhook",
                     "refund.settled": "webhook"}
    t = p.view.timing
    assert t.timezone.value == "America/New_York" and "US Eastern" in t.timezone.source
    assert t.delivery_deadline_s.value == "unknown"
    assert t.real_limit_s == 21600 and t.run_deadline_clock == "03:00"

    refund = p.tool("payments_refund")
    assert (refund.access, refund.money, refund.irreversible, refund.idempotency_arg) == \
        ("write", True, True, "idempotency_key")
    assert "money.refund" in refund.roles and refund.money_args == ["amount"]
    assert p.tool("payments_credit").money
    assert p.tool("helpdesk_get_ticket").roles == ["lookup.ticket"]
    assert p.tool("payments_get_order").roles == ["lookup.order"]
    assert p.tool("payments_find_orders").roles == ["search.order"]
    assert p.tool("teamchat_request_approval").roles == ["approval.request"]
    assert not p.tool("teamchat_request_approval").money
    assert p.tool("teamchat_get_approval").roles == ["approval.get"]
    assert p.tool("helpdesk_reply").roles == ["message.reply"]
    assert p.tool("helpdesk_note").roles == ["message.note"]
    assert p.tool("helpdesk_set_status").roles == ["status.set"]
    assert p.tool("helpdesk_set_status").enum_args["status"] == \
        ["open", "waiting_on_customer", "with_person", "solved"]
    assert p.tool("teamchat_post").roles == ["notify.post"]
    assert p.tool("policy_list").roles == ["policy.list"]
    assert p.tool("policy_read").roles == ["policy.read"]
    assert p.tool("payments_exchange").irreversible and p.tool("payments_replacement").irreversible
    cr = p.tool("helpdesk_customer_returns")
    assert (cr.access, cr.confidence) == ("read", "inferred")
    for name in ("view", "ask_person", "mark_build_complete", "report_change_live",
                 "practice_reset"):
        assert p.tool(name).access == "harness" and p.tool(name).available_to == ["factory"]
    assert "text" in p.tool("helpdesk_reply").text_args

    fields = {(f.entity, f.path): f for f in p.schema_map}
    assert fields[("order", "delivered_on")].type == "iso_date"
    assert fields[("order", "delivered_on")].concept == "delivered_at"
    assert fields[("order", "lines[*].paid")].type == "int_cents"
    assert fields[("order", "lines[*].remaining")].type == "int_cents"
    assert fields[("order", "lines[*]")].type == "collection"
    assert fields[("order", "email")].type == "email" and fields[("order", "email")].examples == []
    assert fields[("ticket", "ticket.created_at")].type == "iso_datetime"
    assert fields[("ticket", "text")].examples == []      # customer text never kept as example
    assert p.policy_pages and p.policy_pages[0]["id"] == "returns"

    files = write_profile(p, tmp_path / "prof", tools_doc)
    assert {f.name for f in files} == {"world_profile.json", "schema_map.json",
                                       "profile_review.md", "world_tools.json"}
    md = review_markdown(p)
    assert "America/New_York" in md and "payments_refund" in md


# ------------------------------------------------------------------ a different, non-refund world

BOOKING_TOOLS = [
    {"name": "bookings_get_booking", "description": "One booking with its slot and status.",
     "inputSchema": {"type": "object", "properties": {"booking_id": {"type": "string"}},
                     "required": ["booking_id"]}},
    {"name": "bookings_list_slots", "description": "Free slots for a day.",
     "inputSchema": {"type": "object", "properties": {"day": {"type": "string"}},
                     "required": ["day"]}},
    {"name": "bookings_reschedule", "description": "Move a booking to another slot.",
     "inputSchema": {"type": "object", "properties": {
         "booking_id": {"type": "string"}, "slot_id": {"type": "string"},
         "idempotency_key": {"type": "string"}},
         "required": ["booking_id", "slot_id", "idempotency_key"]}},
    {"name": "billing_charge", "description": "Charge a no-show fee.",
     "inputSchema": {"type": "object", "properties": {
         "booking_id": {"type": "string"}, "amount": {"type": "integer"},
         "idempotency_key": {"type": "string"}}, "required": ["booking_id", "amount"]}},
    {"name": "crm_send_sms", "description": "Send the customer a text message.",
     "inputSchema": {"type": "object", "properties": {
         "customer_id": {"type": "string"}, "message": {"type": "string"},
         "idempotency_key": {"type": "string"}}}},
    {"name": "fleet_dispatch_truck", "description": "Dispatch a truck to an address.",
     "inputSchema": {"type": "object", "properties": {"booking_id": {"type": "string"}}}},
    {"name": "fleet_status_board", "description": "Whatever the fleet board shows now.",
     "inputSchema": {"type": "object", "properties": {"zone": {"type": "string"}}}},
]


def test_synthetic_booking_world_classifies_generically():
    tools = {t.name: t for t in classify_all(BOOKING_TOOLS)}
    assert tools["bookings_get_booking"].roles == ["lookup.booking"]
    assert tools["bookings_list_slots"].roles == ["search.slot"]
    rs = tools["bookings_reschedule"]
    assert rs.access == "write" and not rs.money and not rs.irreversible
    ch = tools["billing_charge"]
    assert ch.money and ch.irreversible and "money.charge" in ch.roles
    sms = tools["crm_send_sms"]
    assert sms.access == "write" and sms.irreversible        # 'send' cannot be undone
    disp = tools["fleet_dispatch_truck"]
    assert disp.access == "write" and disp.irreversible and "irreversible.dispatch" in disp.roles
    board = tools["fleet_status_board"]
    assert board.access == "unknown"                           # never guessed as a read


def test_kinds_and_schedule_jobs_from_brief_text():
    view = {"scenario": {"id": "x", "instruction_md":
            "Requests arrive at `deliver` as `booking.requested`. Each morning a "
            "`schedule.daily_summary` job runs. Payment results come back as signed webhooks "
            "(`payment.captured`). See notes.md."},
            "run": {"phase": {"id": "order"}}, "personas": []}
    kinds = {k.name: k.channel for k in parse_view(view).kinds}
    assert kinds == {"booking.requested": "delivery", "schedule.daily_summary": "schedule",
                     "payment.captured": "webhook"}


# ------------------------------------------------------------------ time zone and deadline

def test_timezone_and_deadline_unknown_when_not_stated():
    assert find_timezone("The shift starts at 08:00.").value == "unknown"
    amb = find_timezone("Opens 08:00 US Eastern, closes 17:00 US Pacific.")
    assert amb.value == "unknown" and "ambiguous" in amb.source
    assert find_timezone("Clock runs in Europe/Berlin time.").value == "Europe/Berlin"
    assert find_delivery_deadline({}, "nothing here").value == "unknown"
    assert find_delivery_deadline({"limits": {"delivery_deadline_s": 120}}, "").value == 120
    assert find_delivery_deadline({}, "Each deliver call must answer within 90 seconds.").value == 90


def test_wrapped_view_is_unwrapped():
    v = json.loads((ROOT / "notes" / "worlds" / "check-order-1" / "view.json").read_text())
    info = parse_view(v)
    assert info.timing.real_limit_s == 3600 and info.personas


# ------------------------------------------------------------------ probe safety and budget

def _probe_tools():
    return classify_all(BOOKING_TOOLS + [
        {"name": "bookings_list_bookings", "description": "All bookings.",
         "inputSchema": {"type": "object", "properties": {}}}])


async def test_probe_calls_only_reads_and_chains_ids():
    calls = []

    async def call(tool, args):
        calls.append((tool, args))
        if tool == "bookings_list_bookings":
            return {"bookings": [{"booking_id": "B-1"}, {"booking_id": "B-2"}]}
        if tool == "bookings_get_booking":
            if args["booking_id"] == "B-2":
                raise RuntimeError("503 service unavailable")
            return {"booking": {"id": args["booking_id"], "status": "confirmed"}}
        raise AssertionError(f"probe called {tool}")
    obs, rep = await probe_practice(call, _probe_tools())
    called = {c[0] for c in calls}
    assert called == {"bookings_list_bookings", "bookings_get_booking"}
    assert ("bookings_get_booking", {"booking_id": "B-1"}) in calls
    assert rep.errors and "503" in rep.errors[0]["error"]
    reasons = {s["tool"]: s["reason"] for s in rep.skipped}
    assert "high-confidence read" in reasons["bookings_reschedule"]
    assert "high-confidence read" in reasons["fleet_status_board"]   # unknown: never probed
    assert "non-id arguments" in reasons["bookings_list_slots"]
    assert len(obs) == 2


async def test_probe_budget_max_calls_and_wall_time():
    t = [0.0]
    tools = classify_all([{"name": f"svc_get_thing{i}", "description": "One thing.",
                           "inputSchema": {"type": "object", "properties": {}}}
                          for i in range(40)])

    async def call(tool, args):
        t[0] += 1.0
        return {"ok": True}
    obs, rep = await probe_practice(call, tools, max_calls=30, clock=lambda: t[0])
    assert rep.calls == 30 and any("max 30 calls" in s["reason"] for s in rep.skipped)
    t[0] = 0.0

    async def slow(tool, args):
        t[0] += 50.0
        return {}
    obs, rep = await probe_practice(slow, tools, wall_s=90, clock=lambda: t[0])
    assert rep.calls == 2 and any("wall time" in s["reason"] for s in rep.skipped)


async def test_probe_per_call_timeout():
    tools = classify_all([{"name": "svc_get_thing", "description": "One thing.",
                           "inputSchema": {"type": "object", "properties": {}}}])

    async def hang(tool, args):
        await asyncio.sleep(5)
    obs, rep = await probe_practice(hang, tools, per_call_timeout_s=0.05)
    assert obs == [] and rep.errors and "Timeout" in rep.errors[0]["error"]


# ------------------------------------------------------------------ model labeller

def _tp(**kw):
    base = dict(name="x_tool", access="unknown", confidence="none", available_to=["app"])
    base.update(kw)
    return ToolProfile(**base)


def test_labeller_never_downgrades_safety():
    w = _tp(access="write", confidence="high", roles=["money.refund"], money=True,
            irreversible=True, idempotency_arg="idempotency_key")
    m = labeller.merge(w, {"access": "read", "roles": ["lookup.x"], "money": False,
                           "irreversible": False})
    assert (m.access, m.money, m.irreversible) == ("write", True, True)
    u = _tp(idempotency_arg="idempotency_key")
    assert labeller.merge(u, {"access": "read", "roles": ["lookup.x"]}).access == "write"
    r = labeller.merge(_tp(), {"access": "read", "roles": ["lookup.board"]})
    assert (r.access, r.confidence, r.roles) == ("read", "model", ["lookup.board"])
    k = labeller.merge(_tp(), {"access": "write", "roles": ["action.dispatch"], "money": False,
                               "irreversible": False})
    assert k.irreversible                                   # unknown writes stay irreversible


def test_labeller_off_by_default(monkeypatch):
    monkeypatch.delenv("FACTORY_MODEL_LABELLER", raising=False)
    assert not labeller.enabled()


async def test_labeller_through_router_and_fallback():
    from harness.factory.models.router import StageFallback

    class R:
        def __init__(self, fail):
            self.fail, self.calls = fail, 0

        async def call(self, stage, messages, validate=None):
            assert stage == "labeller"
            self.calls += 1
            if self.fail:
                raise StageFallback(stage, "no eligible model", safe_fallback="heuristics_only")

            class Res:
                data = {"access": "read", "roles": ["lookup.board"], "money": False,
                        "irreversible": False}
                model_id = "fake"
            validate(Res.data)
            return Res()
    tools = classify_all(BOOKING_TOOLS)
    r = R(fail=False)
    out = {t.name: t for t in await labeller.label_unknown(tools, r)}
    assert r.calls == 1 and out["fleet_status_board"].access == "read"
    out2 = {t.name: t for t in await labeller.label_unknown(tools, R(fail=True))}
    assert out2["fleet_status_board"].access == "unknown"


# ------------------------------------------------------------------ domain-word lint

BANNED_WORDS = re.compile(r"halden|\brosa\b|tom[aá]s|\bivy\b|\bsam\b|helpdesk_|payments_|"
                          r"teamchat_|refund-approvals", re.I)
BANNED_IDS = re.compile(r"\bR(1[0-2]|[1-9])\b|\bHO-\d|\bTK-\d")  # case-sensitive rule/entity ids


def test_kernel_and_factory_have_no_client_words():
    hits = []
    for base in (ROOT / "harness" / "factory", ROOT / "harness" / "kernel"):
        for f in base.rglob("*.py") if base.exists() else []:
            for i, line in enumerate(f.read_text().splitlines(), 1):
                if BANNED_WORDS.search(line) or BANNED_IDS.search(line):
                    hits.append(f"{f.relative_to(ROOT)}:{i}: {line.strip()[:80]}")
    assert hits == []


# ------------------------------------------------------------------ live path against the fake world

async def test_build_live_against_fake_world(fake_world, tmp_path, monkeypatch):
    from harness.factory.profile.profiler import build_live
    monkeypatch.setattr(config, "NOTES_DIR", tmp_path / "notes")
    monkeypatch.setattr(config, "ALLOW_HTTP_WORLD", True)
    prof = await build_live("live-order-1", fake_world, out_dir=tmp_path / "prof",
                            seeds={"ticket": ["TK-101"]})
    assert prof.tools and prof.view.personas
    assert prof.probe.calls <= 30
    assert prof.policy_pages, prof.probe
    assert (tmp_path / "prof" / "world_profile.json").exists()
    write_tools = {t.name for t in prof.tools if t.access != "read"}
    calls = [json.loads(l) for l in (tmp_path / "events.jsonl").read_text().splitlines()
             if '"kind":"world_call"' in l]
    called = {c["tool"] for c in calls}
    assert called and not (called & write_tools - {"view"})   # probe never calls a write


def test_subscription_style_verbs_and_reversed_approval_names():
    from harness.factory.profile.classify import classify_all

    def t(name, props):
        return {"name": name, "description": "", "inputSchema": {"type": "object", "properties": props}}
    s = {"type": "string"}
    got = {x.name: x for x in classify_all([
        t("subs_pause", {"subscription_id": s}), t("subs_skip_box", {"subscription_id": s, "ship_date": s}),
        t("subs_swap_item", {"subscription_id": s, "sku_in": s}),
        t("approvals_request", {"subject": s, "amount_cents": {"type": "integer"}}),
        t("pack_list_boxes", {"ship_date": s})])}
    assert got["subs_pause"].access == "write" and got["subs_pause"].roles == ["action.pause"]
    assert not got["subs_skip_box"].irreversible and got["subs_swap_item"].roles == ["action.swap"]
    assert got["approvals_request"].roles == ["approval.request"] and not got["approvals_request"].money
    assert got["pack_list_boxes"].roles == ["search.pack_box"]


def test_view_envelope_with_extra_fields_is_unwrapped():
    import json
    from pathlib import Path
    from harness.factory.profile.view import parse_view
    from harness.world import unwrap_envelope
    env = {"ok": True, "data": {"scenario": {"id": "s1", "instruction_md": "Handle `ticket.created` deliveries."},
                                "personas": [{"id": "p1", "display_name": "Ann · Ops", "role": "ops"}]},
           "error": None, "grade": None, "scoring": {"metric": "x"}}
    v = parse_view(env)
    assert v.scenario_id == "s1" and [p.id for p in v.personas] == ["p1"]
    assert unwrap_envelope("t", env)["scenario"]["id"] == "s1"
    assert unwrap_envelope("t", {"ok": "yes", "data": 1}) == {"ok": "yes", "data": 1}


def test_regional_timezone_phrases():
    from harness.factory.profile.view import find_timezone
    assert find_timezone("Sunday 18:00 Irish time. Shift Monday 07:00 Irish time").value == "Europe/Dublin"
    assert find_timezone("all times are UK time").value == "Europe/London"
    assert find_timezone("no zone here").value == "unknown"
