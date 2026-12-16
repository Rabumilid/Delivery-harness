"""Optional model extraction: safety flags are OR'd, the model never adds amounts/actions,
and any model failure falls back to keywords."""
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import model_extract
from app.decide import Line, Order, Ticket, decide
from app.extract import extract
from app.model_extract import merge
from app.policy import v1

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=ET)
CLEAN = {"intent": "refund", "condition": "unused", "missing_parts": False, "is_gift_recipient": False,
         "declines_replacement": False, "injury_or_safety": False, "legal_threat": False, "dispute": False}


def order():
    return Order(order_id="HT-1", lines=[Line("L1", "Camp Stove", 12000, 12000)],
                 delivered_on=NOW.date() - timedelta(days=5), email="pat@example.com")


def plan(facts, text):
    return decide(facts, Ticket("T1", text, None, "HT-1"), order(), v1(), NOW, 0, False)


def test_flared_up_burned_hand_keywords_only_hands_off():
    text = "it flared up and burned my hand"
    p = plan(extract(text), text)
    assert p.status == "with_person" and "R11" in p.clauses
    assert not [e for e in p.effects if e.action in ("refund", "credit", "exchange", "request_approval")]


def test_flared_up_burned_hand_hands_off_even_if_model_says_safe():
    text = "it flared up and burned my hand"
    p = plan(merge(extract(text), dict(CLEAN)), text)  # model wrongly says no injury
    assert p.status == "with_person" and "R11" in p.clauses


@pytest.mark.parametrize("flag", ["injury_or_safety", "legal_threat", "dispute"])
def test_model_flag_alone_hands_off(flag):
    text = "Unused stove, still in the box, refund please."
    assert plan(extract(text), text).status == "solved"  # keywords alone: a normal refund
    p = plan(merge(extract(text), {**CLEAN, flag: True}), text)
    assert p.status == "with_person" and "R11" in p.clauses


def test_keyword_dispute_hands_off():
    text = "Unused, but I already opened a dispute with my bank. Refund now."
    assert plan(extract(text), text).status == "with_person"


def test_model_condition_disagreement_is_unknown():
    text = "Unused stove, still in the box, refund please."
    f = merge(extract(text), {**CLEAN, "condition": "used"})
    assert f.condition == "unknown"


def test_model_has_no_amounts_or_actions_in_schema():
    props = set(model_extract.SCHEMA["properties"])
    assert not props & {"amount", "amount_cents", "action", "actions", "status", "reply", "refund"}


def test_no_key_means_no_model_call(monkeypatch):
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    assert asyncio.run(model_extract.model_labels("anything")) is None


def test_model_error_falls_back(monkeypatch, tmp_path):
    from harness import config
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "e.jsonl")
    class Boom:
        class messages:
            @staticmethod
            async def create(**kw):
                raise RuntimeError("network down")
    monkeypatch.setenv("MODEL_API_KEY", "sk-test")
    monkeypatch.setattr(model_extract, "_get_client", lambda key: Boom)
    assert asyncio.run(model_extract.model_labels("it burned my hand")) is None
    text = "it flared up and burned my hand"
    assert plan(merge(extract(text), None), text).status == "with_person"
