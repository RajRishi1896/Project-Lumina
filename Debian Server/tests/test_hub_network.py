"""Hub network helper: router-LAN addresses, boot banner, dnsmasq, uplink mode."""


import hub_network


def test_parse_lan_addresses_excludes_hotspot_loopback_and_link_local():
    ip_output = "\n".join(
        (
            "1: lo    inet 127.0.0.1/8 scope host lo",
            "2: enp12s0    inet 192.168.50.1/24 brd 192.168.50.255 scope global enp12s0",
            "3: wlp0s20f3    inet 10.42.0.1/24 brd 10.42.0.255 scope global wlp0s20f3",
            "4: eth9    inet 169.254.10.5/16 scope link eth9",
            "2: enp12s0    inet 192.168.0.42/24 scope global secondary enp12s0",
        )
    )
    assert hub_network.parse_lan_addresses(ip_output) == [
        "192.168.0.42",
        "192.168.50.1",
    ]
    assert hub_network.parse_hotspot_active(ip_output) is True
    assert hub_network.parse_hotspot_active(
        "2: enp12s0    inet 192.168.0.42/24 scope global enp12s0"
    ) is False
























def test_refresh_reloads_console_and_keeps_leaf_before_network_up(
    tmp_path, monkeypatch
):
    """Early boot must not strip SANs or leave the console on the wait banner."""
    calls = []
    monkeypatch.setattr(hub_network, "ISSUE_PATH", tmp_path / "issue")
    monkeypatch.setattr(hub_network, "_run", lambda args, **kw: "")
    monkeypatch.setattr(hub_network, "refresh_lan_dns", lambda _ip: False)
    monkeypatch.setattr(
        hub_network,
        "refresh_certificate",
        lambda: calls.append("cert") or True,
    )
    monkeypatch.setattr(
        hub_network, "_run_quiet", lambda args: calls.append(list(args))
    )

    result = hub_network.refresh()

    assert result["cert_changed"] is False
    assert "cert" not in calls
    assert ["/sbin/agetty", "--reload"] in calls
    assert ["systemctl", "try-restart", "--no-block", "lumina-hub.service"] not in calls
    assert "waiting for a network address" in (tmp_path / "issue").read_text(
        encoding="utf-8"
    )
    assert "QR error:" in (tmp_path / "issue").read_text(encoding="utf-8")

    calls.clear()
    monkeypatch.setattr(
        hub_network,
        "_run",
        lambda args, **kw: (
            "2: wlp0s20f3    inet 192.168.0.42/24 scope global wlp0s20f3"
            if "addr" in args
            else ""
        ),
    )
    result = hub_network.refresh()

    assert "cert" in calls
    assert ["systemctl", "try-restart", "--no-block", "lumina-hub.service"] in calls
    assert "https://192.168.0.42:8000" in (tmp_path / "issue").read_text(
        encoding="utf-8"
    )
