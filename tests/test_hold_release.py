"""HOLD_RELEASE in the factory deployer: wait for the go file, else auto-release at 60% of the time left."""
import pytest

from harness import config
from harness.factory import deployer


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.t += s


@pytest.fixture
def held(monkeypatch, tmp_path):
    monkeypatch.setenv("HOLD_RELEASE", "1")
    monkeypatch.setattr(config, "VAR_DIR", tmp_path)
    monkeypatch.setattr(deployer.store, "update_order", lambda *a, **k: None)
    monkeypatch.setattr(deployer, "_build_deadline", lambda o: 1000.0 + 100.0)
    return tmp_path


async def test_auto_release_at_60_percent(held):
    c = Clock()
    assert await deployer.hold_for_review({"order_id": "o1"}, "1.0.0", sleep=c.sleep, clock=c) == "auto"
    assert 1059 <= c.t <= 1061


async def test_go_file_releases_now(held):
    (held / "release-o2.go").touch()
    c = Clock()
    assert await deployer.hold_for_review({"order_id": "o2"}, "1.0.0", sleep=c.sleep, clock=c) == "go"
    assert c.t == 1000.0


async def test_off_for_change_orders_and_without_flag(held, monkeypatch):
    c = Clock()
    assert await deployer.hold_for_review({"order_id": "o3", "kind": "change"}, "1.1.0", sleep=c.sleep, clock=c) == "off"
    monkeypatch.delenv("HOLD_RELEASE")
    assert await deployer.hold_for_review({"order_id": "o4"}, "1.0.0", sleep=c.sleep, clock=c) == "off"
