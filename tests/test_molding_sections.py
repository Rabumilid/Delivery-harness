"""Sectioned mold writing: frame + rules, per-section repair, marked defaults instead of total failure."""
import copy

import pytest

from harness.factory.agents.molding import _evaluate
from harness.factory.agents.molding_sections import write_sectioned
from tests.test_agents import profile, scripted_mold


def asker(frame_answers, rules_answers):
    seq = {"frame": list(frame_answers), "rules": list(rules_answers)}
    calls = []

    async def ask(extra, user):
        k = "frame" if "FRAME only" in extra else "rules"
        calls.append(k)
        if not seq[k]:
            raise RuntimeError("no model answer")
        return copy.deepcopy(seq[k].pop(0))
    return ask, calls


def run(ask):
    prof = profile()
    return write_sectioned(ask, lambda d: _evaluate(d, prof), "USER", {"order_id": "o"})


async def test_whole_mold_answers_work_for_both_sections():
    ask, calls = asker([scripted_mold()], [scripted_mold()])
    data, mold, man, issues, rep = await run(ask)
    assert mold is not None and not [i for i in issues if not i.startswith("warn:")]
    assert calls == ["frame", "rules"] and rep["rules_default"] is None and len(mold.rules) >= 4


async def test_bad_rules_after_repair_become_marked_defaults():
    bad = scripted_mold()
    for r in bad["mold"]["rules"]:
        r["when"] = {"fact": "no_such_fact"}                 # every rule references an undefined fact
    ask, calls = asker([scripted_mold()], [bad, bad])
    data, mold, man, issues, rep = await run(ask)
    assert calls == ["frame", "rules", "rules"]
    assert mold is not None and not [i for i in issues if not i.startswith("warn:")]
    assert rep["rules_default"] and all(r.default for r in mold.rules if r.id.startswith("default_"))


async def test_one_bad_rule_is_dropped_and_the_rest_kept():
    one = scripted_mold()
    one["mold"]["rules"][0]["when"] = {"fact": "no_such_fact"}
    bad_id = one["mold"]["rules"][0]["id"]
    ask, _ = asker([scripted_mold()], [one, one])
    data, mold, man, issues, rep = await run(ask)
    ids = {r.id for r in mold.rules}
    assert bad_id not in ids and len(ids) >= 3 and "dropped" in str(rep["rules_default"])


async def test_frame_that_stays_broken_fails_the_stage():
    broken = scripted_mold()
    broken["mold"]["delivery_kinds"][0]["gather"][0]["role"] = "lookup.nothing_like_this"
    ask, _ = asker([broken, broken], [])
    data, mold, man, issues, rep = await run(ask)
    assert data is None and rep["frame_repaired"] is True


async def test_no_rules_answer_at_all_still_gives_a_safe_mold():
    ask, _ = asker([scripted_mold()], [])
    data, mold, man, issues, rep = await run(ask)
    assert mold is not None and rep["rules_default"] == "all"
