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


def test_parse_hotspot_active_is_false_without_hotspot_address():
    ip_output = "2: enp12s0    inet 192.168.0.42/24 scope global enp12s0"
    assert hub_network.parse_hotspot_active(ip_output) is False


def test_issue_banner_lists_router_ip_and_hotspot():
    banner = hub_network.render_issue(["192.168.0.42"], "QR-BLOCK", hotspot_active=True)
    assert "https://192.168.0.42:8000" in banner
    assert "http://192.168.0.42:8080/tls/hub-ca.crt" in banner
    assert "https://10.42.0.1:8000" in banner
    assert "Hotspot:  Lumina Hub" in banner
    assert "QR-BLOCK" in banner


def test_issue_banner_without_hotspot_omits_hotspot_and_qr():
    banner = hub_network.render_issue(["192.168.0.42"], "QR-BLOCK", hotspot_active=False)
    assert "https://192.168.0.42:8000" in banner
    assert "10.42.0.1" not in banner
    assert "QR-BLOCK" not in banner
    assert "Lumina Hub" not in banner


def test_issue_banner_waits_for_an_address_when_nothing_is_up():
    banner = hub_network.render_issue([], "", hotspot_active=False)
    assert "waiting for a network address" in banner


def test_hub_urls_put_router_addresses_first_and_append_hotspot():
    assert hub_network.hub_urls(["192.168.0.42"], hotspot_active=True) == [
        "https://192.168.0.42:8000",
        "https://10.42.0.1:8000",
    ]
    assert hub_network.hub_urls(["192.168.0.42"], hotspot_active=False) == [
        "https://192.168.0.42:8000"
    ]


def test_lan_dns_config_is_valid_without_a_wired_uplink():
    fallback = hub_network.render_lan_dns("", "")
    assert "interface=\n" not in fallback
    assert "server=\n" not in fallback
    assert "listen-address=127.0.0.1" in fallback
    assert "bind-interfaces" in fallback

    wired = hub_network.render_lan_dns("enp12s0", "192.168.0.1")
    assert "server=192.168.0.1" in wired
    assert "interface=enp12s0" in wired
    assert "no-dhcp-interface=enp12s0" in wired


def test_lan_dns_target_only_uses_a_wired_default_route(monkeypatch):
    monkeypatch.setattr(hub_network, "wired_interface", lambda _ip, _dev="": "enp12s0")
    ip_output = "2: enp12s0    inet 192.168.0.42/24 scope global enp12s0"
    wired_route = "default via 192.168.0.1 dev enp12s0 proto dhcp metric 100"
    wifi_route = "default via 192.168.0.1 dev wlp0s20f3 proto dhcp metric 600"

    assert hub_network.lan_dns_target(ip_output, wired_route) == (
        "enp12s0",
        "192.168.0.1",
    )
    assert hub_network.lan_dns_target(ip_output, wifi_route) == ("", "")
    assert hub_network.lan_dns_target(ip_output, "") == ("", "")


def test_write_if_changed_skips_identical_content(tmp_path, monkeypatch):
    target = tmp_path / "issue"
    assert hub_network._write_if_changed(target, "same\n") is True
    assert target.read_text(encoding="utf-8") == "same\n"

    def _unexpected_replace(*_args, **_kwargs):
        raise AssertionError("unchanged file must not be replaced")

    original_replace = hub_network.os.replace
    monkeypatch.setattr(hub_network.os, "replace", _unexpected_replace)
    assert hub_network._write_if_changed(target, "same\n") is False
    monkeypatch.setattr(hub_network.os, "replace", original_replace)
    assert hub_network._write_if_changed(target, "changed\n") is True
    assert target.read_text(encoding="utf-8") == "changed\n"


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


def test_wifi_uplink_mode_file_is_recognised(tmp_path, monkeypatch):
    from app import api

    monkeypatch.chdir(tmp_path)
    assert api._wifi_uplink_selected() is False
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "uplink_mode").write_text("wifi\n", encoding="utf-8")
    assert api._wifi_uplink_selected() is True
    (tmp_path / "data" / "uplink_mode").write_text("hotspot\n", encoding="utf-8")
    assert api._wifi_uplink_selected() is False
