"""Live run 1: every relay poller hung (no poll for 17 min, process alive). The watchdog replaces a
poller that makes no progress, even one stuck where cancellation does not reach."""
import asyncio

import pytest

from harness import relay


class StuckWorld:
    opened = 0
    polls = 0
    release = False

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        StuckWorld.opened += 1
        return self

    async def __aexit__(self, *exc):
        return None

    async def list_tools(self, deadline_s=0):
        return []

    async def call(self, tool, args=None, **k):
        StuckWorld.polls += 1
        while True:                    # stuck and deaf to cancellation, like a wedged transport
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                if StuckWorld.release:     # end of test only
                    raise
                continue


@pytest.mark.asyncio
async def test_watchdog_replaces_a_stuck_poller(monkeypatch, tmp_path):
    from harness import config
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")
    monkeypatch.setattr(relay, "WorldClient", StuckWorld)
    monkeypatch.setattr(relay, "POLLERS", 1)
    monkeypatch.setattr(relay, "WAIT_S", 0)
    monkeypatch.setattr(relay, "STALL_S", 0.3)
    monkeypatch.setattr(relay, "WATCH_S", 0.1)
    monkeypatch.setattr(config, "relay_settings", lambda: ("https://relay.test/mcp", "k"))
    StuckWorld.opened = StuckWorld.polls = 0
    StuckWorld.release = False
    try:
        assert relay.start()
        await asyncio.sleep(1.2)
        assert StuckWorld.polls >= 2          # a fresh poller polled again after the first got stuck
        assert relay.status()["errors"] >= 1
        assert "relay_poller_stalled" in (tmp_path / "events.jsonl").read_text()
    finally:
        StuckWorld.release = True
        for t in list(relay._tasks):
            t.cancel()
        relay.stop()
        await asyncio.sleep(0.05)
