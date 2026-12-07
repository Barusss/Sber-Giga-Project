"""Registry request protection with a simulated clock and no network."""
import httpx
import pytest

from app.normatives.registry import RosstandartClient, _RequestGate, _retry_after
from test_normative_verification import CARD_URL, card


class Clock:
    def __init__(self):
        self.now = 0.0

    def read(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def test_shared_gate_limits_distinct_lookup_clients():
    clock = Clock()
    calls = []

    def respond(request):
        calls.append(clock.read())
        return httpx.Response(200, text=card(), headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        gate = _RequestGate(http, clock=clock.read, sleep=clock.advance)
        for _ in range(3):
            assert RosstandartClient(gate=gate).lookup(
                "ГОСТ 29322-92", source_url=CARD_URL).status == "obsolete"
        assert calls == [0, 1, 2]


@pytest.mark.parametrize("status,header,wait,reason", [
    (429, "120", 120, "registry_rate_limited"),
    (403, "10", 600, "registry_access_denied"),
    (503, "120", 120, "registry_temporarily_unavailable"),
])
def test_cooldown_stops_other_lookups(status, header, wait, reason):
    clock = Clock()
    calls = []

    def respond(request):
        calls.append(clock.read())
        if len(calls) == 1:
            return httpx.Response(status, headers={"Retry-After": header})
        return httpx.Response(200, text=card(), headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        gate = _RequestGate(http, clock=clock.read, sleep=clock.advance)
        service = RosstandartClient(gate=gate)
        assert service.lookup("ГОСТ 29322-92", source_url=CARD_URL).reason == reason
        clock.advance(wait - 1)
        assert RosstandartClient(gate=gate).lookup("ГОСТ 29322-92", source_url=CARD_URL).reason == reason
        assert calls == [0]
        clock.advance(1)
        assert service.lookup("ГОСТ 29322-92", source_url=CARD_URL).status == "obsolete"
        assert calls == [0, wait]


def test_503_retries_are_bounded_and_back_off():
    clock = Clock()
    calls = []

    def respond(request):
        calls.append(clock.read())
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        gate = _RequestGate(http, clock=clock.read, sleep=clock.advance)
        service = RosstandartClient(gate=gate)
        assert service.lookup("ГОСТ 29322-92", source_url=CARD_URL).reason == "registry_temporarily_unavailable"
        assert calls == [0, 1, 3]
        assert service.lookup("ГОСТ 29322-92", source_url=CARD_URL).reason == "registry_temporarily_unavailable"
        assert len(calls) == 3


def test_network_outage_cools_down_without_retries():
    clock = Clock()
    calls = []

    def respond(request):
        calls.append(clock.read())
        raise httpx.ConnectError("offline")

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        gate = _RequestGate(http, clock=clock.read, sleep=clock.advance)
        service = RosstandartClient(gate=gate)
        for _ in range(5):
            assert service.lookup("ГОСТ 29322-92").reason == "registry_network_unavailable"
        assert calls == [0]


def test_retry_after_parses_seconds_and_invalid_values():
    assert _retry_after("123", 60) == 123
    assert _retry_after("invalid", 60) == 60
