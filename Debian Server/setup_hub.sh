#!/bin/bash
# Purpose: Master provisioning script for a Lumina EduMesh Hub. Installs
#          system dependencies, creates directory structure, configures the
#          firewall, captive portal DNS, systemd services, cron jobs, disk
#          headroom tuning, and kernel-level concurrency limits.
# Usage:   sudo bash ./setup_hub.sh [--restart]
# Args:    --restart clears saved progress and re-runs every step. With no
#          argument an interrupted setup resumes from the first unfinished
#          step (completed steps are skipped).
# Env:     LUMINA_ADMIN_PASSWORD=<password> overrides the admin password;
#          otherwise the static default is lumina2026 (stored mode 0600).
#          LUMINA_SETUP_REMOTE=1 runs setup_remote.sh at the end without
#          prompting (it may print a Cloudflare login link).
#          LUMINA_BUILD_APP=0 skips the optional Android build step;
#          LUMINA_APP_DIR/FLUTTER_BIN override build_app.sh autodetection.
#          LUMINA_SETUP_RETRY_SECONDS=30 sets the automatic internet retry
#          interval while downloads wait for connectivity.
# Idempotent: Yes, safe to re-run as a repair install. Existing configs
#             are overwritten with the latest defaults.
set -e

case "${1:-}" in
    "") ;;
    --restart|--fresh) ;;
    -h|--help)
        sed -n '2,19p' "${BASH_SOURCE[0]}"
        exit 0
        ;;
    *)
        echo "Error: unknown option: $1" >&2
        echo "Usage: sudo bash ./setup_hub.sh [--restart]" >&2
        exit 2
        ;;
esac

HUB_SCRIPT="$(readlink -f -- "${BASH_SOURCE[0]}")"
HUB_DIR="$(dirname -- "$HUB_SCRIPT")"
cd "$HUB_DIR" || exit 1

PROGRESS_FILE="$HUB_DIR/data/setup_progress"
mkdir -p "$HUB_DIR/data"
if [ "${1:-}" = "--restart" ] || [ "${1:-}" = "--fresh" ]; then
    rm -f "$PROGRESS_FILE"
fi
step_done() { grep -qxF "$1" "$PROGRESS_FILE" 2>/dev/null; }
mark_step() {
    grep -qxF "$1" "$PROGRESS_FILE" 2>/dev/null || printf '%s\n' "$1" >> "$PROGRESS_FILE"
}
step_pending() {
    if step_done "$1"; then
        echo "[INFO] Already complete; skipping: $1"
        return 1
    fi
    CURRENT_STEP="$1"
    return 0
}
SETUP_RETRY_SECONDS="${LUMINA_SETUP_RETRY_SECONDS:-30}"
network_online() {
    getent hosts deb.debian.org >/dev/null 2>&1 || return 1
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --max-time 8 -o /dev/null https://deb.debian.org/ 2>/dev/null
        return
    fi
    if command -v wget >/dev/null 2>&1; then
        wget -q --timeout=8 -O /dev/null https://deb.debian.org/ 2>/dev/null
        return
    fi
    # Minimal Debian before apt may lack curl/wget/python; probe TCP with bash.
    timeout 8 bash -c 'exec 3<>/dev/tcp/deb.debian.org/80' 2>/dev/null
}
wait_until_online() {
    if network_online; then
        return 0
    fi
    echo "[WAITING] Internet is offline. Waiting for connectivity; retrying every ${SETUP_RETRY_SECONDS}s..."
    echo "          Progress is saved. Press Ctrl+C to stop; re-run setup later to resume."
    notify_event "setup" "warning" "Setup paused: internet unavailable; waiting for connectivity"
    local checks=0
    while ! network_online; do
        sleep "$SETUP_RETRY_SECONDS"
        checks=$((checks + 1))
        if [ $((checks % 10)) -eq 0 ]; then
            echo "[WAITING] Still waiting for internet..."
        fi
    done
    echo "[INFO] Internet is back online; continuing."
    notify_event "setup" "notice" "Internet restored; setup continuing"
}
pause_for_network() {
    local what="$1"
    if network_online; then
        echo "[ERROR] $what failed even though internet appears reachable." >&2
        echo "        Fix the error and re-run: sudo bash ./setup_hub.sh (resumes at this step)" >&2
        exit 1
    fi
    echo "[WAITING] $what needs internet; waiting for connectivity..."
    wait_until_online
}
internet_steps_pending() {
    for step in apt python cloudflared app_build; do
        step_done "$step" || return 0
    done
    return 1
}
CURRENT_STEP="startup"
trap 'rc=$?; if [ "$rc" -ne 0 ]; then echo "[ERROR] Setup stopped during: $CURRENT_STEP" >&2; echo "        Re-run: sudo bash ./setup_hub.sh (resumes at this step; --restart reruns all)" >&2; fi' ERR
UPLINK_MODE=""
PACKAGES=(python3 python3-pip python3-venv openssl dnsmasq network-manager ufw iptables libzim-dev ffmpeg sqlite3 curl ca-certificates iw qrencode avahi-daemon)
notify_event() {
    local category="$1" severity="$2" summary="$3"
    if [ -x "$HUB_DIR/venv/bin/python" ]; then
        "$HUB_DIR/venv/bin/python" -m app.hub_events --category "$category" \
            --severity "$severity" --summary "$summary" >/dev/null 2>&1 || true
    fi
}
verify_fail() {
    echo "[ERROR] Verification failed: $1" >&2
    notify_event "setup" "error" "Setup verification failed: $1"
    exit 1
}

echo "[INFO] Initializing Hardened Hub Setup..."
if [ -s "$PROGRESS_FILE" ]; then
    echo "[INFO] Resuming setup; completed steps will be skipped (use --restart for a full run)."
fi
echo "-----------------------------------"

# 1. Create local directory structure and install the operator command.
if step_pending structure; then
    echo "[INFO] Creating Hub structure..."
    mkdir -p uploads data static app zim_pages thumbnails profile_icons
    chmod +x start_hotspot.sh backup_hub.sh reset_admin.sh show_hub_info.sh show_banner.sh setup_uplink.sh lumina_menu.sh self_repair_hub.sh wifi_uplink_fallback.sh hub_network.py build_app.sh 2>/dev/null || true

    # Single remembered operator command: `sudo lumina-hub` opens the menu.
    mkdir -p /usr/local/bin
    if printf '#!/bin/bash\nexec bash %q "$@"\n' "$HUB_DIR/lumina_menu.sh" > /usr/local/bin/lumina-hub; then
        chmod 755 /usr/local/bin/lumina-hub
        echo "[INFO] Operator menu installed: sudo lumina-hub"
    else
        echo "[WARNING] Could not install /usr/local/bin/lumina-hub; run: sudo bash $HUB_DIR/lumina_menu.sh"
    fi
    mark_step structure
fi

# === INTERNET PHASE ===
# Every download runs together up front, waiting automatically for internet
# and retrying after connectivity returns. Later steps are all local.
if internet_steps_pending; then
    echo "[INFO] Download phase: packages, Python requirements, cloudflared and optional app build."
    echo "[INFO] All internet downloads run in this phase; later steps work offline."
    wait_until_online
fi

# 2. Update and Install Core Dependencies
if step_pending apt; then
    echo "[INFO] Installing System dependencies..."
    MISSING_PACKAGES=()
    for package in "${PACKAGES[@]}"; do
        if ! dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
            MISSING_PACKAGES+=("$package")
        fi
    done
    if [ "${#MISSING_PACKAGES[@]}" -gt 0 ]; then
        while true; do
            apt update || echo "[WARNING] apt update failed; trying available package lists/cache."
            if apt install -y "${MISSING_PACKAGES[@]}"; then
                break
            fi
            pause_for_network "Package installation"
        done
    else
        echo "[INFO] System dependencies already installed; skipping apt update."
    fi
    mark_step apt
fi

# 3. Install Python requirements
if step_pending python; then
    echo "[INFO] Installing Python requirements..."
    if [ ! -d "venv" ] || [ ! -f "venv/bin/python" ]; then
        rm -rf venv 2>/dev/null || true
        python3 -m venv venv
    fi
    source venv/bin/activate
    pip install --upgrade pip 2>/dev/null || true
    while true; do
        if pip install -r requirements.txt; then
            break
        fi
        pause_for_network "Python requirements installation"
    done
    mark_step python
fi
# Keep the venv active for later steps that call python tools.
if [ -f "venv/bin/activate" ]; then
    source venv/bin/activate
fi

# 3a. Cloudflare Quick Tunnel binary (Tier 4 fallback). Optional: without it
# the hub still boots and reports the tier as unavailable.
if step_pending cloudflared; then
    if ! command -v cloudflared &>/dev/null; then
        echo "[INFO] Installing cloudflared..."
        CLOUDFLARED_ARCH="$(dpkg --print-architecture)"
        while ! curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CLOUDFLARED_ARCH}.deb" -o /tmp/cloudflared.deb; do
            rm -f /tmp/cloudflared.deb
            pause_for_network "cloudflared download"
        done
        if dpkg -i /tmp/cloudflared.deb; then
            rm -f /tmp/cloudflared.deb
        else
            rm -f /tmp/cloudflared.deb
            echo "[WARNING] cloudflared install failed; remote access Tier 4 stays unavailable."
        fi
    fi
    mark_step cloudflared
fi

# 3b. Optional: build the Android app when source, Flutter/Android SDK, and
# release signing exist on this machine. Low-spec hubs skip it and keep any
# prebuilt uploads/EduMesh.apk; see build_app.sh for the toolchain requirements.
if step_pending app_build; then
    if [ -x "$HUB_DIR/build_app.sh" ]; then
        while true; do
            if bash "$HUB_DIR/build_app.sh"; then
                break
            fi
            if network_online; then
                echo "[WARNING] App build failed; keeping existing uploads/EduMesh.apk."
                break
            fi
            pause_for_network "Android app build"
        done
    fi
    mark_step app_build
fi

# === OFFLINE PHASE ===

# 5. Configure Firewall (Secure Lockdown)
if step_pending firewall; then
    echo "[INFO] Configuring Firewall (UFW)..."
    if command -v ufw &>/dev/null; then
        ufw default deny incoming 2>/dev/null || true
        ufw default allow outgoing 2>/dev/null || true
        ufw allow 22/tcp 2>/dev/null || true
        ufw allow 8000/tcp 2>/dev/null || true
        ufw allow 8080/tcp 2>/dev/null || true
        ufw allow 67/udp 2>/dev/null || true
        ufw allow 53/udp 2>/dev/null || true
        ufw allow 53/tcp 2>/dev/null || true
        ufw allow 5353/udp 2>/dev/null || true
        ufw allow 5354/udp 2>/dev/null || true
        if ufw status | grep -q "22/tcp"; then
            ufw --force enable 2>/dev/null || true
        else
            echo "[WARNING] SSH rule not verified. Skipping UFW enable."
        fi
    else
        echo "[WARNING] UFW not installed. Skipping firewall."
    fi
    mark_step firewall
fi

# 6. Configure Captive Portal DNS via NetworkManager
if step_pending dns; then
    echo "[INFO] Configuring Captive Portal DNS..."
    mkdir -p /etc/NetworkManager/dnsmasq-shared.d
    bash -c "cat > /etc/NetworkManager/dnsmasq-shared.d/lumina.conf <<EOF
address=/#/10.42.0.1
local=/#/
EOF"

    # 6a. The LAN DNS forwarder (/etc/dnsmasq.d/lumina-lan.conf) is rendered by
    # hub_network.py once TLS material exists below. It stays valid even when no
    # wired uplink is present, so setup never writes an empty interface/server.
    rm -f /etc/dnsmasq.d/lumina.conf 2>/dev/null || true
    sed -i '/lumina.hub/d' /etc/hosts 2>/dev/null || true
    systemctl enable dnsmasq 2>/dev/null || true
    mark_step dns
fi

# 7. Install & Enable the Systemd Service and scheduled jobs
if step_pending provisioning; then
    echo "[INFO] Installing systemd services and cron jobs..."
    python3 "$HUB_DIR/provisioning_config.py" --install-root "$HUB_DIR"
    systemctl daemon-reload
    systemctl enable lumina-self-repair 2>/dev/null || true
    systemctl enable lumina-wifi-fallback.timer 2>/dev/null || true
    if systemctl list-unit-files avahi-daemon.service >/dev/null 2>&1; then
        systemctl enable avahi-daemon >/dev/null 2>&1 || true
        systemctl restart avahi-daemon 2>/dev/null || true
    fi
    mark_step provisioning
fi

# 7a-disk. Disk headroom tuning (noatime, 2 MiB readahead, low swappiness).
# The oneshot unit re-applies tuning on every boot (Before=lumina-hub), and
# the helper runs inline now so this boot benefits without a restart. Any
# failure downgrades performance only; the hub's boot path is untouched.
if step_pending disk_tune; then
    echo "[INFO] Applying disk headroom tuning..."
    bash "$HUB_DIR/tune_disk.sh" "$HUB_DIR" || echo "[WARNING] Disk tune partially failed; hub unaffected."
    systemctl enable lumina-disk-tune 2>/dev/null || true
    # Swappiness: on 2 GB-class boxes keep anonymous pages off the swap platter
    # while the hub's small working set and the page cache share RAM.
    bash -c "cat > /etc/sysctl.d/99-lumina-hub.conf <<EOF
# Lumina Hub: prefer the page cache over swap on limited-RAM hub laptops.
vm.swappiness=10
EOF"
    sysctl -p /etc/sysctl.d/99-lumina-hub.conf 2>/dev/null || true
    mark_step disk_tune
fi

# 7a-admin. A password supplied here becomes the first admin password. The
# systemd unit does not inherit this shell's environment, so write it to the
# bootstrap file the app already reads (mode 0600, gitignored) before first
# start. It applies only while no admin account exists.
if step_pending admin_password; then
    if [ -n "${LUMINA_ADMIN_PASSWORD:-}" ]; then
        if [ -f data/hub.db ]; then
            echo "[INFO] data/hub.db already exists; LUMINA_ADMIN_PASSWORD applies only to a fresh hub."
            echo "       Run ./reset_admin.sh to change the existing admin password."
        else
            "$HUB_DIR/venv/bin/python" - "$LUMINA_ADMIN_PASSWORD" <<'PY' || exit 1
import sys
from app.dependencies import validate_password_strength

ok, message = validate_password_strength(sys.argv[1])
if not ok:
    print(f"[ERROR] LUMINA_ADMIN_PASSWORD rejected: {message}")
    raise SystemExit(1)
PY
            ( umask 077; printf '%s\n' "$LUMINA_ADMIN_PASSWORD" > data/admin_bootstrap_password.txt )
            echo "[INFO] First admin password set from LUMINA_ADMIN_PASSWORD."
        fi
    elif [ ! -f data/hub.db ]; then
        ( umask 077; printf 'lumina2026\n' > data/admin_bootstrap_password.txt )
        echo "[INFO] First admin password will be the static default: lumina2026"
    fi
    mark_step admin_password
fi

# 7a. Generate the HTTPS material before the service starts (idempotent).
# Without it main.py serves plaintext, which the student app will not accept.
if step_pending tls; then
    echo "[INFO] Generating TLS material..."
    if "$HUB_DIR/venv/bin/python" "$HUB_DIR/scripts/make_hub_cert.py"; then
        # Trust the hub's own CA so this machine's browser reaches the dashboard
        # without a warning. Non-fatal: teachers on other devices import the
        # certificate themselves.
        cp data/tls/hub-ca.crt /usr/local/share/ca-certificates/lumina-hub-ca.crt \
            && update-ca-certificates \
            || echo "[WARNING] Could not install the hub CA into the OS trust store; browsers here will warn."
    else
        echo "[ERROR] TLS material generation failed; refusing to start the hub over plaintext HTTP."
        exit 1
    fi
    mark_step tls
fi

# 7b. Render the boot banner (/etc/issue) and LAN DNS config with every
# current router/DHCP address. NetworkManager's dispatcher hook and the hub
# unit's ExecStartPre keep these current when the address changes later.
if step_pending banner; then
    echo "[INFO] Refreshing boot banner and LAN DNS..."
    if "$HUB_DIR/venv/bin/python" "$HUB_DIR/hub_network.py" --no-restart; then
        echo "[INFO] /etc/issue updated with the current hub addresses"
    else
        echo "[WARNING] Could not refresh the boot banner now; it updates when networking starts."
    fi
    mark_step banner
fi

# Service start, static admin password enforcement, and first-boot wait.
if step_pending service; then
    systemctl daemon-reload
    systemctl enable lumina-banner.timer 2>/dev/null || true
    systemctl stop lumina-hub 2>/dev/null || true
    # Keep the admin account on the requested static password on every setup
    # run unless the operator supplied LUMINA_ADMIN_PASSWORD explicitly.
    if [ -z "${LUMINA_ADMIN_PASSWORD:-}" ] && [ -f data/hub.db ]; then
        echo "[INFO] Setting the built-in admin password to the static default: lumina2026"
        if "$HUB_DIR/venv/bin/python" - <<'PY'
import sqlite3
from app.dependencies import hash_password

conn = sqlite3.connect("data/hub.db")
try:
    row = conn.execute(
        "SELECT 1 FROM users WHERE username = 'admin' AND role = 'admin'"
    ).fetchone()
    if row is not None:
        conn.execute(
            "UPDATE users SET hashed_password = ? WHERE username = 'admin'",
            (hash_password("lumina2026"),),
        )
        for table in ("sessions", "refresh_tokens", "persistent_keys"):
            conn.execute(f"DELETE FROM {table} WHERE username = 'admin'")
        conn.commit()
finally:
    conn.close()
PY
        then
            ( umask 077; printf 'lumina2026\n' > data/admin_bootstrap_password.txt )
        else
            echo "[WARNING] Could not update the admin password; use: sudo lumina-hub reset-admin"
        fi
    fi
    systemctl enable lumina-hub 2>/dev/null || true
    systemctl start lumina-hub
    echo "[INFO] Lumina Hub service started"

    # Wait for the service to write the first-boot admin password so the
    # final summary can print it. There is no known default password.
    for _ in $(seq 1 20); do
        [ -f data/admin_bootstrap_password.txt ] && break
        sleep 1
    done
    mark_step service
fi

# 8. Install & Enable the Hotspot Systemd Service (and start it now)
if [ -f data/uplink_mode ]; then
    UPLINK_MODE="$(tr -d '[:space:]' < data/uplink_mode)"
fi
if step_pending hotspot; then
    echo "[INFO] Creating hotspot systemd service..."
    systemctl daemon-reload
    if [ "$UPLINK_MODE" = "wifi" ]; then
        echo "[INFO] Base WiFi uplink is selected; leaving the hotspot disabled."
        systemctl disable lumina-hotspot 2>/dev/null || true
    else
        systemctl enable lumina-hotspot 2>/dev/null || true
        echo "[INFO] Starting the Lumina Hub WiFi hotspot..."
        if systemctl restart lumina-hotspot >/dev/null 2>&1 && systemctl is-active --quiet lumina-hotspot; then
            echo "[INFO] Hotspot started: SSID 'Lumina Hub' (password: lumina2026)"
            "$HUB_DIR/venv/bin/python" "$HUB_DIR/hub_network.py" --no-restart >/dev/null 2>&1 || true
        else
            echo "[WARNING] Hotspot did not start automatically; run: sudo lumina-hub hotspot (or check: journalctl -u lumina-hotspot -n 50)"
        fi
    fi
    mark_step hotspot
fi

# 9. Prevent Sleep on Lid Close (Headless Laptop Mode)
if step_pending sleep; then
    echo "[INFO] Disabling Sleep on Lid Close..."
    mkdir -p /etc/systemd/logind.conf.d
    bash -c "cat > /etc/systemd/logind.conf.d/lumina.conf <<EOF
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
IdleAction=ignore
EOF"
    systemctl restart systemd-logind
    systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null 2>&1 || true
    mark_step sleep
fi

echo "[INFO] Cron jobs written to /etc/cron.d/lumina-hub (persists across reboots)"

# 10c. Enable NTP for accurate timekeeping
if step_pending ntp; then
    echo "[INFO] Enabling NTP..."
    timedatectl set-ntp true 2>/dev/null || true
    mark_step ntp
fi

# 11. Auto-Repair File System on Power Loss
if step_pending fsck; then
    if grep -q "fsck.repair=yes" /etc/default/grub; then
        echo "[INFO] fsck.repair=yes already set in GRUB_CMDLINE_LINUX_DEFAULT"
    else
        echo "[INFO] Setting fsck.repair=yes in GRUB_CMDLINE_LINUX_DEFAULT"
        sed -i 's/GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 fsck.repair=yes"/' /etc/default/grub
        update-grub
    fi
    mark_step fsck
fi

# 12. Unlimited File Descriptor Patch (Massive Concurrency)
if step_pending limits; then
    echo "[INFO] Unlocking Maximum Server Capacity..."
    if grep -q "root hard nofile 65535" /etc/security/limits.conf; then
        echo "File descriptor limits already set"
    else
        bash -c "cat >> /etc/security/limits.conf <<EOF
* soft nofile 65535
* hard nofile 65535
root soft nofile 65535
root hard nofile 65535
EOF"
    fi
    mark_step limits
fi

# 13. RTC Wake Alarm (one-shot arm at install)
# rtcwake -m no writes the alarm to the RTC's persistent registers, so it
# survives reboots (including the nightly 3 AM reboot cron above). Arming
# once here is enough; no periodic re-arm service is needed.
if step_pending rtc; then
    echo "[INFO] Arming RTC wake alarm for power-loss recovery..."
    /usr/sbin/rtcwake -m no -s 21600 2>/dev/null || true
    echo "[INFO] RTC wake alarm armed. Auto-boots on power restore."
    mark_step rtc
fi

# 14. Post-install verification: check everything, repair/retry anything missing.
echo "[INFO] Verifying installation..."
bash "$HUB_DIR/self_repair_hub.sh" || true

MISSING_VERIFY=()
for package in "${PACKAGES[@]}"; do
    dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed \
        || MISSING_VERIFY+=("$package")
done
if [ "${#MISSING_VERIFY[@]}" -gt 0 ]; then
    echo "[WARN] Missing/unconfigured packages: ${MISSING_VERIFY[*]}; retrying installation..."
    while true; do
        apt update || true
        if apt install -y "${MISSING_VERIFY[@]}"; then
            break
        fi
        pause_for_network "Package verification"
    done
    for package in "${MISSING_VERIFY[@]}"; do
        dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed \
            || verify_fail "package $package is still not installed"
    done
fi
echo "[OK] System packages verified."

if [ ! -x venv/bin/python ]; then
    python3 -m venv venv || verify_fail "Python venv could not be created"
fi
source venv/bin/activate
if ! venv/bin/python -m pip check >/dev/null 2>&1; then
    echo "[WARN] Python requirements incomplete; retrying installation..."
    while true; do
        if pip install -r requirements.txt; then
            break
        fi
        pause_for_network "Python requirements verification"
    done
    venv/bin/python -m pip check >/dev/null 2>&1 || verify_fail "Python requirements are still inconsistent"
fi
echo "[OK] Python environment verified."

if ! command -v cloudflared >/dev/null 2>&1; then
    echo "[WARN] cloudflared missing; retrying installation..."
    CLOUDFLARED_ARCH="$(dpkg --print-architecture)"
    while true; do
        if curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CLOUDFLARED_ARCH}.deb" -o /tmp/cloudflared.deb; then
            if dpkg -i /tmp/cloudflared.deb; then
                rm -f /tmp/cloudflared.deb
                break
            fi
        fi
        rm -f /tmp/cloudflared.deb
        if network_online; then
            verify_fail "cloudflared installation failed"
        fi
        pause_for_network "cloudflared verification"
    done
fi
echo "[OK] cloudflared verified."

if [ ! -x /usr/local/bin/lumina-hub ]; then
    printf '#!/bin/bash\nexec bash %q "$@"\n' "$HUB_DIR/lumina_menu.sh" > /usr/local/bin/lumina-hub \
        && chmod 755 /usr/local/bin/lumina-hub \
        || verify_fail "could not install /usr/local/bin/lumina-hub"
fi
for required in main.py app static data/tls/hub.crt data/tls/hub.key data/tls/hub-ca.crt data/tls/hub-ca.key; do
    [ -e "$required" ] || verify_fail "missing required path: $required"
done
echo "[OK] Core files, TLS material and operator command verified."

for unit in lumina-hub.service lumina-self-repair.service lumina-banner.timer lumina-wifi-fallback.timer; do
    if ! systemctl is-enabled --quiet "$unit" 2>/dev/null; then
        systemctl enable "$unit" 2>/dev/null || true
        systemctl is-enabled --quiet "$unit" 2>/dev/null || verify_fail "unit $unit is not enabled"
    fi
done

for attempt in 1 2 3 4 5; do
    if systemctl is-active --quiet lumina-hub.service \
        && curl -fsS --max-time 5 --cacert data/tls/hub-ca.crt https://127.0.0.1:8000/ping >/dev/null 2>&1 \
        && curl -fsS --max-time 5 http://127.0.0.1:8080/tls/hub-ca.crt >/dev/null 2>&1; then
        break
    fi
    echo "[WARN] Hub service check failed (attempt $attempt/5); restarting lumina-hub..."
    systemctl restart lumina-hub.service 2>/dev/null || true
    sleep 4
done
systemctl is-active --quiet lumina-hub.service || verify_fail "lumina-hub.service is not active"
curl -fsS --max-time 5 --cacert data/tls/hub-ca.crt https://127.0.0.1:8000/ping >/dev/null 2>&1 \
    || verify_fail "hub HTTPS /ping is not responding"
curl -fsS --max-time 5 http://127.0.0.1:8080/tls/hub-ca.crt >/dev/null 2>&1 \
    || verify_fail "hub HTTP certificate endpoint (8080) is not responding"
echo "[OK] Hub API and certificate endpoints verified."

DB_CHECK="$(sqlite3 data/hub.db "PRAGMA integrity_check;" 2>/dev/null || true)"
if [ "$DB_CHECK" != "ok" ]; then
    echo "[WARN] Database integrity check failed; retrying self-repair..."
    bash "$HUB_DIR/self_repair_hub.sh" || true
    systemctl restart lumina-hub.service 2>/dev/null || true
    sleep 4
    DB_CHECK="$(sqlite3 data/hub.db "PRAGMA integrity_check;" 2>/dev/null || true)"
    [ "$DB_CHECK" = "ok" ] || verify_fail "database integrity check failed"
fi
echo "[OK] Database integrity verified."

if [ "${UPLINK_MODE:-}" != "wifi" ]; then
    if ! systemctl is-active --quiet lumina-hotspot.service; then
        echo "[WARN] Hotspot not active; retrying start..."
        for attempt in 1 2 3; do
            systemctl restart lumina-hotspot.service 2>/dev/null || true
            sleep 2
            systemctl is-active --quiet lumina-hotspot.service && break
        done
        systemctl is-active --quiet lumina-hotspot.service || verify_fail "lumina-hotspot.service is not active"
    fi
    echo "[OK] Lumina Hub hotspot verified."
fi

if command -v ufw >/dev/null 2>&1; then
    if ! ufw status 2>/dev/null | grep -q "Status: active"; then
        ufw --force enable >/dev/null 2>&1 || true
        ufw status 2>/dev/null | grep -q "Status: active" || verify_fail "UFW firewall is not active"
    fi
    echo "[OK] Firewall verified."
fi
echo "[OK] Verification complete; everything is installed and responding."
notify_event "setup" "notice" "Hub setup completed and verification passed"

echo "-----------------------------------"
echo "[SUCCESS] HARDENED SETUP COMPLETE!"
echo ""

if [ -s data/admin_bootstrap_password.txt ]; then
    ADMIN_PASSWORD="$(cat data/admin_bootstrap_password.txt)"
else
    ADMIN_PASSWORD="(the password you set in Settings)"
fi

HUB_URLS="$("$HUB_DIR/venv/bin/python" "$HUB_DIR/hub_network.py" --urls 2>/dev/null | tr '\n' ' ' | sed 's/ *$//')"
HUB_URLS="${HUB_URLS:-https://10.42.0.1:8000}"

if [ "${UPLINK_MODE:-}" = "wifi" ]; then
cat <<EOF
============================================================
  YOUR HUB IS READY. DO THESE FOUR THINGS:
============================================================

1. The hub joins your chosen base WiFi/router automatically
   on every boot. The hotspot is off because one WiFi radio
   cannot host both networks.

2. On a phone or laptop on the same WiFi/router, open:
     ${HUB_URLS}

   The router-assigned address is shown at boot on the console and
   any time with:  sudo lumina-hub info

   The operator menu asks what to do and where:
     sudo lumina-hub
   Choose 2 to switch to local hotspot only, 3 to connect a WiFi
   network, 4 for Ethernet, 5 to reset the admin password, and
   8/9 to back up or restore (it asks where to save/restore from).

3. Sign in as the administrator:
     username: admin
     password: ${ADMIN_PASSWORD}

4. After signing in, the dashboard shows "Finish setting up your hub";
   step 1 opens Settings. Use the same checklist to add a teacher
   account, upload content, and connect the first student device.

All operator tools are in one menu: sudo lumina-hub
  Hub info, local-hotspot-only switch, WiFi/Ethernet uplink, admin reset,
  service status/logs/restart, backup (asks where), restore (asks where
  from), SSH recovery and boot banner.
Re-run this summary any time:     sudo lumina-hub info
Forgot the password?              sudo lumina-hub reset-admin
============================================================
EOF
else
cat <<EOF
============================================================
  YOUR HUB IS READY. DO THESE FOUR THINGS:
============================================================

1. The WiFi hotspot is running now and starts automatically on every
   boot. On a phone, join WiFi "Lumina Hub" (password: lumina2026)
   then open:  https://10.42.0.1:8000

   Current hub addresses:
     ${HUB_URLS}

2. The operator menu asks what to do and where:
     sudo lumina-hub
   Choose 2 to switch to local hotspot only, 3 to connect a WiFi
   network (school WiFi/router base uplink), or 4 for Ethernet.
   (An Ethernet cable to the router also works alongside the
   hotspot; the router-assigned IP is then shown automatically.)

3. Sign in as the administrator:
     username: admin
     password: ${ADMIN_PASSWORD}

4. After signing in, the dashboard shows "Finish setting up your hub";
   step 1 opens Settings. Use the same checklist to add a teacher
   account, upload content, and connect the first student device.

All operator tools are in one menu: sudo lumina-hub
  Hub info, local-hotspot-only switch, WiFi/Ethernet uplink, admin reset,
  service status/logs/restart, backup (asks where), restore (asks where
  from), SSH recovery and boot banner.
Re-run this summary any time:     sudo lumina-hub info
Forgot the password?              sudo lumina-hub reset-admin
============================================================
EOF
fi
echo "[INFO] Hub Address(es): ${HUB_URLS}"
echo "[INFO] Logs: data/hub.log"
echo "[INFO] Firewall: Active (SSH & API ports open only)"

# Optional global access: setup_remote.sh prints the Cloudflare login link
# when Wrangler is not logged in. Ask only on an interactive terminal so
# unattended installs still finish; LUMINA_SETUP_REMOTE=1 opts in directly.
if [ ! -f /etc/systemd/system/lumina-hub.service.d/remote.conf ] && command -v cloudflared >/dev/null 2>&1; then
    SETUP_REMOTE=0
    if [ "${LUMINA_SETUP_REMOTE:-}" = "1" ]; then
        SETUP_REMOTE=1
    elif [ -t 0 ] && [ -t 1 ]; then
        ANSWER=""
        read -rp "Set up global remote access now? A Cloudflare login link may appear [y/N]: " ANSWER || ANSWER=""
        case "$ANSWER" in
            y|Y|yes|YES) SETUP_REMOTE=1 ;;
        esac
    fi
    if [ "$SETUP_REMOTE" = "1" ]; then
        bash "$HUB_DIR/setup_remote.sh" || echo "[WARNING] Remote setup did not finish; re-run: sudo bash ./setup_remote.sh"
    else
        echo "[INFO] Enable global access any time with: sudo bash ./setup_remote.sh"
    fi
fi
echo "[INFO] The Hub is ready for headless deployment."
rm -f "$PROGRESS_FILE"
trap - ERR
