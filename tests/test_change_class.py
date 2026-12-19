"""Change-diff classifier: param / rule / code, data releases for param and rule changes."""
from harness.factory.agents.change_class import classify_change

BASE = {"params": [{"name": "limit", "value": 10}], "rules": [{"id": "a", "then": []}],
        "calcs": [{"name": "c", "spec": "x"}], "facts": [{"name": "f"}]}


def _with(**kw):
    import copy
    d = copy.deepcopy(BASE)
    d.update(kw)
    return d


def test_no_change():
    assert classify_change(BASE, _with())["class"] == "none"


def test_param_change_is_a_data_release():
    c = classify_change(BASE, _with(params=[{"name": "limit", "value": 10,
                                             "versions": [{"effective_from": "2026-12-19", "value": 15}]}]))
    assert c["class"] == "param" and c["data_release"] and c["changed"] == {"params": ["limit"]}


def test_rule_change_is_a_data_release():
    c = classify_change(BASE, _with(rules=[{"id": "a", "then": [{"note": "n"}]}, {"id": "b"}]))
    assert c["class"] == "rule" and c["data_release"] and c["changed"]["rules"] == ["a", "b"]


def test_calc_or_binding_change_needs_code():
    c = classify_change(BASE, _with(calcs=[{"name": "c", "spec": "y"}], params=[{"name": "limit", "value": 9}]))
    assert c["class"] == "code" and not c["data_release"]
    c = classify_change(BASE, _with(), {"bindings": {"e": {"tool": "t"}}}, {"bindings": {"e": {"tool": "u"}}})
    assert c["class"] == "code" and c["changed"] == {"bindings": ["e"]}
