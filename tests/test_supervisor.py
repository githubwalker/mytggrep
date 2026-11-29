"""Supervisor in main.py: restarts the clients on failures, stops on a shutdown signal. No network."""

import asyncio
import os

import pytest

os.environ.setdefault("API_ID", "1")
os.environ.setdefault("API_HASH", "test-hash")
os.environ.setdefault("BOT_TOKEN", "1:test-token")
os.environ.setdefault("CHANNELS_TO_MONITOR", '["-1001"]')
os.environ.setdefault("MY_DESTINATION", "-1002")

import main  # noqa: E402


class FakeClient:
    def __init__(self, name, start_error=None, healthy=True):
        self.name = name
        self.start_error = start_error
        self.healthy = healthy
        self.is_connected = False
        self.stopped = False

    async def start(self):
        if self.start_error:
            raise self.start_error
        self.is_connected = True

    async def stop(self):
        self.is_connected = False
        self.stopped = True

    async def get_me(self):
        if not self.healthy:
            raise OSError("no connection")
        return object()


@pytest.fixture(autouse=True)
def fast_timings(monkeypatch):
    monkeypatch.setattr(main, "WATCHDOG_INTERVAL", 0.01)
    monkeypatch.setattr(main, "BACKOFF_MIN", 0.01)
    monkeypatch.setattr(main, "BACKOFF_MAX", 0.01)


def run_main_with(monkeypatch, client_pairs, stop_after_pairs):
    """Run main(); create_clients() hands out client_pairs in order; send a shutdown once stop_after_pairs were used."""
    created = []
    stop_event_holder = {}
    original_event = asyncio.Event

    def capture_event():
        event = original_event()
        stop_event_holder.setdefault("event", event)
        return event

    def create_clients():
        pair = client_pairs[len(created)]
        created.append(pair)
        if len(created) == stop_after_pairs:
            asyncio.get_running_loop().call_later(0.05, stop_event_holder["event"].set)
        return pair

    monkeypatch.setattr(main, "create_clients", create_clients)
    monkeypatch.setattr(main.asyncio, "Event", capture_event)
    asyncio.run(asyncio.wait_for(main.main(), 5))
    return created


def test_restarts_after_start_failure(monkeypatch):
    failing = (FakeClient("app", start_error=ConnectionError("boom")), FakeClient("bot"))
    working = (FakeClient("app"), FakeClient("bot"))

    created = run_main_with(monkeypatch, [failing, working], stop_after_pairs=2)

    assert len(created) == 2
    assert all(c.stopped for c in working)


def test_restarts_when_watchdog_detects_dead_connection(monkeypatch):
    dead = (FakeClient("app", healthy=False), FakeClient("bot"))
    working = (FakeClient("app"), FakeClient("bot"))

    created = run_main_with(monkeypatch, [dead, working], stop_after_pairs=2)

    assert len(created) == 2
    assert all(c.stopped for c in dead)
    assert all(c.stopped for c in working)


def test_unauthorized_is_fatal(monkeypatch):
    revoked = (FakeClient("app", start_error=main.Unauthorized()), FakeClient("bot"))

    with pytest.raises(main.Unauthorized):
        run_main_with(monkeypatch, [revoked], stop_after_pairs=99)
