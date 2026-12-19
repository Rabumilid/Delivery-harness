"""A3 generic capabilities: weekday / local time / cut-off rules in the client's time zone, params per
customer type, report aggregation helpers, jobs in the client's day, topic ownership from
"Responsible for ..." text."""
import shutil
from datetime import datetime, timezone

import yaml

from harness.factory.agents.discovery import default_topics, plan_topics, responsible_topics
from harness.factory.profile.models import Persona
from harness.kernel.jobs import JobView
from harness.kernel.mold import Mold
from harness.kernel.rules import Ctx
from tests.test_kernel_shift import FIX, make

NOW = datetime(2026, 12, 18, 3, 30, tzinfo=timezone.utc)      # Thu 21:30 in Chicago, Fri in UTC


def ctx(tz="America/Chicago", snap=None, params=None, now=NOW):
    return Ctx(Mold(timezone=tz), None, {}, snap or {}, params or {}, now)


def test_weekday_local_time_and_date_use_the_client_zone():
    c = ctx()
    assert c.value({"weekday": {"now": True}}) == "thu"
    assert c.value({"local_time": {"now": True}}) == "21:30"
    assert c.value({"local_date": {"now": True}}) == "2026-12-17"
    assert ctx(tz="").value({"weekday": {"now": True}}) == "fri"          # no zone: the time's own offset
    assert c.cond({"local_time": {"now": True}, "gte": "21:00"}) is True
    assert c.cond({"weekday": {"now": True}, "in": ["sat", "sun"]}) is False


def test_cutoff_and_hours_between():
    snap = {"box": {"ship_date": "2026-12-20", "packed_at": "2026-12-17T20:00:00-06:00"}}
    c = ctx(snap=snap)
    cut = c.value({"cutoff": {"date": {"path": "box.ship_date"}, "days_before": 2, "at": "23:59"}})
    assert cut.isoformat() == "2026-12-18T23:59:00-06:00"
    assert c.cond({"now": True, "lte": {"cutoff": {"date": {"path": "box.ship_date"}, "days_before": 2,
                                                   "at": "23:59"}}}) is True
    assert c.cond({"now": True, "lte": {"cutoff": {"date": {"path": "box.ship_date"}, "days_before": 3,
                                                   "at": "12:00"}}}) is False
    assert c.value({"hours_between": [{"path": "box.packed_at"}, {"now": True}]}) == 1.5
    # an ISO string on one side, a datetime on the other: still ordered as times
    assert c.cond({"path": "box.packed_at", "lt": {"now": True}}) is True


def test_days_between_counts_calendar_days_in_the_client_zone():
    snap = {"o": {"at": "2026-12-17T23:30:00-06:00"}}              # 05:30 UTC on the 18th
    assert ctx(snap=snap).value({"days_between": [{"path": "o.at"}, {"now": True}]}) == 0
    assert ctx(tz="", snap=snap).value({"days_between": [{"path": "o.at"}, {"now": True}]}) == 1   # own offsets
    assert ctx(tz="Asia/Tokyo", snap=snap).value({"days_between": [{"path": "o.at"}, {"now": True}]}) == 0


def test_param_per_customer_type():
    params = {"credit_limit": {"vip": 5000, "default": 2000}}
    vip = ctx(snap={"customer": {"tier": "vip"}}, params=params)
    other = ctx(snap={"customer": {"tier": "basic"}}, params=params)
    op = {"param": "credit_limit", "key": {"path": "customer.tier"}}
    assert vip.value(op) == 5000 and other.value(op) == 2000
    assert vip.cond({"lit": 4000, "lte": op}) is True and other.cond({"lit": 4000, "lte": op}) is False


def test_report_helpers():
    items = [{"sku": "B", "qty": 2}, {"sku": "A", "qty": 1}, {"sku": "B", "qty": 3}, "junk"]
    v = JobView("packing", NOW, "2026-12-17", {}, {"open": items})
    assert v.items("open") == items and v.items("nothing") == []
    assert JobView.count_by(items[:3], "sku") == {"A": 1, "B": 2}
    assert JobView.sum_by(items, "sku", "qty") == {"A": 1, "B": 5}


async def test_daily_job_period_is_the_client_day(tmp_path):
    d = tmp_path / "tz"
    shutil.copytree(FIX, d, ignore=shutil.ignore_patterns("__pycache__"))
    m = yaml.safe_load((d / "mold.yaml").read_text())
    m["timezone"] = "America/Chicago"
    (d / "mold.yaml").write_text(yaml.safe_dump(m, sort_keys=False))
    k, w, _, _, _ = make(tmp_path, pack_dir=d)
    r = await k.deliver("schedule.daily_summary", {}, "j1", now=NOW)
    assert "2026-12-17" in r["summary"], r                          # 03:30 UTC Fri = Thursday in Chicago


def persona(desc, role="", pid="p1"):
    return Persona(id=pid, role=role, description=desc)


def test_topics_from_responsible_for_text():
    p = persona("Responsible for allergens, the packing report and VIP customers.")
    assert responsible_topics(p) == ["safety", "reports", "customer_types"]
    q = persona("Ops lead. Responsible for loyalty points & cut-off times.", role="ops lead")
    assert responsible_topics(q) == ["loyalty_points", "cutoffs"]
    assert default_topics(q)[:2] == ["loyalty_points", "cutoffs"]          # then the role's topics
    assert responsible_topics(persona("Handles everything.")) == []


def test_plan_topics_keeps_responsible_topics_with_model_topics():
    from types import SimpleNamespace
    p = persona("Responsible for allergens.", role="support lead")
    prof = SimpleNamespace(view=SimpleNamespace(personas=[p], kinds=[]), tools=[])
    own = plan_topics(prof, {"p1": ["rules", "replies"]})
    assert own["p1"][:3] == ["safety", "rules", "replies"]


def test_cutoff_time_and_days_from_params():
    c = ctx(snap={"box": {"ship_date": "2026-12-20"}}, params={"cut_at": "18:00", "cut_days": 2})
    cut = c.value({"cutoff": {"date": {"path": "box.ship_date"}, "days_before": {"param": "cut_days"},
                              "at": {"param": "cut_at"}}})
    assert cut.isoformat() == "2026-12-18T18:00:00-06:00"
