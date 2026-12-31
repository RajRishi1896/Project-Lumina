"""Remote heartbeat: failures retry in seconds, success resets the interval."""

import asyncio
import time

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


def test_network_probe_reports_offline_when_dns_fails(monkeypatch):
    from app.remote import network as remote_network

    def fail_lookup(*args, **kwargs):
        raise OSError("no network")

    monkeypatch.setattr(remote_network.socket, "getaddrinfo", fail_lookup)
    assert remote_network.network_online() is False


def test_stale_unhealthy_tunnel_is_restarted_before_publish():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    class _HealthTunnel(_Tunnel):
        def __init__(self):
            super().__init__()
            self.running = True
            self.started_at = time.monotonic() - 1000
            self.stop_calls = 0

        async def probe(self):
            return self.stop_calls > 0

        async def stop(self):
            self.stop_calls += 1
            self.running = False
            self.started_at = 0.0

        async def start(self):
            self.start_calls += 1
            self.running = True
            self.started_at = time.monotonic()

    state = _State(enabled=True)
    tunnel = _HealthTunnel()
    rendezvous = _Rendezvous([])
    asyncio.run(
        heartbeat.run(
            state, tunnel, rendezvous, sleep=fake_sleep, max_iterations=1
        )
    )
    assert tunnel.stop_calls == 1
    assert tunnel.start_calls == 1
    assert rendezvous.publish_calls == 1
    assert delays == [15]


def test_fresh_tunnel_is_not_probed_during_dns_grace():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    class _FreshTunnel(_Tunnel):
        def __init__(self):
            super().__init__()
            self.running = True
            self.started_at = time.monotonic()

        async def probe(self):
            raise AssertionError("fresh tunnel must not be probed during grace")

    state = _State(enabled=True)
    tunnel = _FreshTunnel()
    rendezvous = _Rendezvous([])
    asyncio.run(
        heartbeat.run(
            state, tunnel, rendezvous, sleep=fake_sleep, max_iterations=1
        )
    )
    assert rendezvous.publish_calls == 1
    assert delays == [15]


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


def test_healthy_start_checks_early_then_every_240s():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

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
        )
    )

    assert delays == [15, 240, 240]
    assert tunnel.start_calls == 0
    assert rendezvous.publish_calls == 3


def test_disabled_state_skips_tunnel_and_publish():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    state = _State(enabled=False)
    tunnel = _Tunnel()
    rendezvous = _Rendezvous([])

    asyncio.run(
        heartbeat.run(
            state,
            tunnel,
            rendezvous,
            sleep=fake_sleep,
            max_iterations=2,
        )
    )

    # While disabled the loop rechecks in-memory state every 15 seconds so a
    # failed first publish right after enabling recovers promptly.
    assert delays == [15, 15]
    assert tunnel.alive_calls == 0
    assert tunnel.start_calls == 0
    assert rendezvous.publish_calls == 0


def test_running_tunnel_without_url_is_not_published():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    class _StartingTunnel(_Tunnel):
        @property
        def url(self):
            return None

    state = _State(enabled=True)
    tunnel = _StartingTunnel()
    tunnel.running = True
    rendezvous = _Rendezvous([])

    asyncio.run(
        heartbeat.run(
            state,
            tunnel,
            rendezvous,
            sleep=fake_sleep,
            max_iterations=2,
        )
    )

    # A cloudflared process that has not printed its URL yet must not cause a
    # publish with a null or stale tunnel URL. The first retry waits 15 seconds
    # and a second consecutive failure would back off to 30.
    assert delays == [15, 15]
    assert tunnel.start_calls == 0
    assert rendezvous.publish_calls == 0


def test_sustained_failure_holds_at_max_retry_interval():
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    state = _State(enabled=True)
    tunnel = _Tunnel()
    tunnel.running = True
    rendezvous = _Rendezvous([False] * 7)

    asyncio.run(
        heartbeat.run(
            state,
            tunnel,
            rendezvous,
            sleep=fake_sleep,
            max_iterations=7,
        )
    )

    # Retry backoff doubles to the 240s cap and stays there instead of
    # treating the capped interval as a healthy start and dropping to 15s.
    assert delays == [15, 15, 30, 60, 120, 240, 240]
    assert rendezvous.publish_calls == 7


def test_wake_event_keeps_disabled_hub_idle_then_publishes_on_enable():
    async def scenario():
        wake = asyncio.Event()
        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        state = _State(enabled=False)
        tunnel = _Tunnel()
        tunnel.running = True
        rendezvous = _Rendezvous([])
        task = asyncio.create_task(
            heartbeat.run(
                state,
                tunnel,
                rendezvous,
                sleep=fake_sleep,
                max_iterations=1,
                wake=wake,
            )
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert sleeps == []
        assert rendezvous.publish_calls == 0
        assert not task.done()

        state.enabled = True
        wake.set()
        await asyncio.wait_for(task, timeout=1)
        assert rendezvous.publish_calls == 1
        assert sleeps == []

    asyncio.run(scenario())


def test_heartbeat_waits_for_lifecycle_lock_before_publishing():
    async def scenario():
        delays = []

        async def fake_sleep(seconds):
            delays.append(seconds)

        state = _State(enabled=True)
        tunnel = _Tunnel()
        tunnel.running = True
        rendezvous = _Rendezvous([])
        lock = asyncio.Lock()
        await lock.acquire()
        task = asyncio.create_task(
            heartbeat.run(
                state,
                tunnel,
                rendezvous,
                sleep=fake_sleep,
                max_iterations=1,
                lock=lock,
            )
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert rendezvous.publish_calls == 0
        lock.release()
        await task
        assert rendezvous.publish_calls == 1

    asyncio.run(scenario())
