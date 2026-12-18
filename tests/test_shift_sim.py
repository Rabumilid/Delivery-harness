"""Rehearsal shift runner: a pack runs a scripted shift through the real kernel (duplicates, re-send,
read-failure window + retry drain, approval webhook twice, schedule job, change order switch)."""
import shutil

import yaml

from harness.factory.shift_sim import duplicate_effects, run_shift
from tests.test_kernel_shift import CLAIMS, DEVICES, FIX, TOOLS

DAY = "2026-12-18T15:00:00+00:00"


def d(cid, rid, at=DAY):
    return {"deliver": "claim.created", "payload": {"claim_id": cid}, "rid": rid, "at": at}


SHIFT = {"world": {"claims_get_claim": CLAIMS, "devices_get_device": DEVICES}, "deadline_s": 60,
         "steps": [d("C1", "a"), d("C1", "a"), d("C1", "a-resend"), d("C3", "b"),
                   {"webhook": "approval.decided", "id": "w1", "at": DAY,
                    "data": {"approval_id": "approval-1", "decision": "approved"}},
                   {"webhook": "approval.decided", "id": "w1", "at": DAY,
                    "data": {"approval_id": "approval-1", "decision": "approved"}},
                   {"down": ["devices_get_device"]}, d("C2", "c"), {"up": True},
                   {"drain": True, "at": "2026-12-18T16:00:00+00:00"},
                   {"job": "schedule.daily_summary", "rid": "j", "at": "2026-12-18T23:00:00+00:00"},
                   {"change": True}, d("C6", "e")],
         "checks": [{"label": "visit once", "tool": "visits_book_visit", "args": {"claim_id": "C1"}, "count": 1},
                    {"label": "C3 voucher after approval", "tool": "vouchers_issue",
                     "args": {"claim_id": "C3", "amount_cents": 30000}, "count": 1},
                    {"label": "C2 voucher after the retry", "tool": "vouchers_issue",
                     "args": {"claim_id": "C2", "amount_cents": 7500}, "count": 1},
                    {"label": "summary once", "tool": "chat_post_message", "args": {}, "count": 1}]}


async def test_shift_runs_and_switches_version(tmp_path):
    v2 = tmp_path / "v2"
    shutil.copytree(FIX, v2, ignore=shutil.ignore_patterns("__pycache__"))
    m = yaml.safe_load((v2 / "mold.yaml").read_text())
    m["version"] = "1.1.0"
    (v2 / "mold.yaml").write_text(yaml.safe_dump(m, sort_keys=False))

    async def on_change():
        return v2, "1.1.0"
    tools = [{"name": t["name"], "inputSchema": t["inputSchema"]} for t in TOOLS]
    rep = await run_shift(FIX, tools, SHIFT, "fernhill", tmp_path / "s.db", on_change=on_change)
    assert [c for c in rep["checks"] if not c["ok"]] == [], rep["checks"]
    assert rep["duplicates"] == [] and rep["errors"] == []
    assert rep["change"]["to"] == "1.1.0" and rep["answers"][-1]["version"] == "1.1.0"
    assert all(not a.get("over_budget") for a in rep["answers"])
    statuses = [a["status"] for a in rep["answers"] if a["kind"] == "claim.created"]
    assert "deferred" in statuses                      # the read-failure window defers, the drain finishes it


def test_duplicate_effects_counts_identical_writes():
    e = [{"tool": "x", "args": {"a": 1}}, {"tool": "x", "args": {"a": 1}}, {"tool": "x", "args": {"a": 2}}]
    assert duplicate_effects(e) == [{"tool": "x", "args": {"a": 1}, "times": 2}]
