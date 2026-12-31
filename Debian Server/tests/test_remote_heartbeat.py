"""Remote heartbeat: failures retry in seconds, success resets the interval."""

import asyncio

from app.remote import heartbeat


class _State:
    def __init__(self, enabled):
        self.enabled = enabled

    def load(self):
        return {"enabled": self.enabled}


class _Tunnel:
    """Dead until a start succeeds; the first start fails like boot without internet."""

    def __init__(self):
        self.running = False
        self.alive_calls = 0
        self.start_calls = 0

    def alive(self):
        self.alive_calls += 1
        return self.running

    @property
    def url(self):
        return "https://hub.trycloudflare.com" if self.running else None

    async def start(self):
        self.start_calls += 1
        if self.start_calls == 1:
            raise RuntimeError("cloudflared could not reach the internet")
        self.running = True


class _Rendezvous:
    def __init__(self, results):
        self._results = list(results)
        self.publish_calls = 0

    async def publish(self):
        self.publish_calls += 1
        if self._results:
            return self._results.pop(0)
        return True


def test_network_outage_pauses_until_connectivity_returns():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    probes = [False, False, True]

    def probe():
        return probes.pop(0)

    state = _State(enabled=True)
    tunnel = _Tunnel()
    tunnel.running = True
    rendezvous = _Rendezvous([])
    asyncio.run(
        heartbeat.run(
            state,
            tunnel,
            rendezvous,
            sleep=fake_sleep,
            max_iterations=3,
            network_probe=probe,
        )
    )
    assert delays == [15, 30, 30]
    assert tunnel.alive_calls == 1
    assert tunnel.start_calls == 0
    assert rendezvous.publish_calls == 1








def test_failure_backs_off_from_15s_and_success_resets_to_240s():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    state = _State(enabled=True)
    tunnel = _Tunnel()
    rendezvous = _Rendezvous([False, True])

    asyncio.run(
        heartbeat.run(
            state,
            tunnel,
            rendezvous,
            sleep=fake_sleep,
            max_iterations=4,
        )
    )

    # Early boot check fails to start -> 15s, failed publish -> 30s,
    # success -> healthy 240s interval.
    assert delays == [15, 15, 30, 240]
    assert tunnel.alive_calls == 4
    assert tunnel.start_calls == 2
    assert rendezvous.publish_calls == 3
