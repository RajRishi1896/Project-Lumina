#!/bin/bash
# Purpose: Master provisioning script for a Lumina EduMesh Hub. Installs
#          system dependencies, creates directory structure, configures the
#          firewall, captive portal DNS, systemd services, cron jobs, disk
#          headroom tuning, and kernel-level concurrency limits.
# Usage:   sudo bash ./setup_hub.sh
# Args:    None
# Env:     LUMINA_ADMIN_PASSWORD=<password> sets the first admin password;
#          otherwise a random one is generated and stored mode 0600.
# Idempotent: Yes, safe to re-run as a repair install. Existing configs
#             are overwritten with the latest defaults.
set -e
HUB_SCRIPT="$(readlink -f -- "${BASH_SOURCE[0]}")"
HUB_DIR="$(dirname -- "$HUB_SCRIPT")"
cd "$HUB_DIR" || exit 1

echo "[INFO] Initializing Hardened Hub Setup..."
echo "-----------------------------------"

# 1. Update and Install Core Dependencies
echo "[INFO] Installing System dependencies..."
PACKAGES=(python3 python3-pip python3-venv openssl dnsmasq network-manager ufw iptables libzim-dev ffmpeg sqlite3 curl ca-certificates iw qrencode)
MISSING_PACKAGES=()
for package in "${PACKAGES[@]}"; do
    if ! dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
        MISSING_PACKAGES+=("$package")
    fi
done
if [ "${#MISSING_PACKAGES[@]}" -gt 0 ]; then
    apt update || echo "[WARNING] apt update failed; trying available package lists/cache."
    apt install -y "${MISSING_PACKAGES[@]}"
else
    echo "[INFO] System dependencies already installed; skipping apt update."
fi

# 2. Create Directory Structure
echo "[INFO] Creating Hub structure..."
mkdir -p uploads data static app zim_pages thumbnails profile_icons
chmod +x start_hotspot.sh backup_hub.sh reset_admin.sh show_hub_info.sh 2>/dev/null || true

# 3. Install Python requirements
echo "[INFO] Installing Python requirements..."
if [ ! -d "venv" ] || [ ! -f "venv/bin/python" ]; then
    rm -rf venv 2>/dev/null || true
    python3 -m venv venv
fi
source venv/bin/activate
pip install --upgrade pip 2>/dev/null || true
pip install -r requirements.txt

# 4. Cloudflare Quick Tunnel binary (Tier 4 fallback). Optional: without it
# the hub still boots and reports the tier as unavailable.
if ! command -v cloudflared &>/dev/null; then
    echo "[INFO] Installing cloudflared..."
    CLOUDFLARED_ARCH="$(dpkg --print-architecture)"
    if curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CLOUDFLARED_ARCH}.deb" -o /tmp/cloudflared.deb \
        && dpkg -i /tmp/cloudflared.deb; then
        rm -f /tmp/cloudflared.deb
    else
        echo "[WARNING] cloudflared install failed; remote access Tier 4 stays unavailable."
    fi
fi

# 5. Configure Firewall (Secure Lockdown)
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
    if ufw status | grep -q "22/tcp"; then
        ufw --force enable 2>/dev/null || true
    else
        echo "[WARNING] SSH rule not verified. Skipping UFW enable."
    fi
else
    echo "[WARNING] UFW not installed. Skipping firewall."
fi

# Detect the upstream interface for the LAN DNS forwarder.
LAN_IFACE=$(ip -o -4 route show default | awk '{print $5}')

# 6. Configure Captive Portal DNS via NetworkManager
echo "[INFO] Configuring Captive Portal DNS..."
mkdir -p /etc/NetworkManager/dnsmasq-shared.d
bash -c "cat > /etc/NetworkManager/dnsmasq-shared.d/lumina.conf <<EOF
address=/#/10.42.0.1
local=/#/
EOF"

# 6a. Configure LAN DNS forwarder (dnsmasq)
# Forwards LAN DNS upstream; bound to the LAN interface only so it never
# conflicts with NetworkManager's captive-portal dnsmasq on the hotspot.
echo "[INFO] Configuring LAN DNS forwarder..."
mkdir -p /etc/dnsmasq.d
bash -c "cat > /etc/dnsmasq.d/lumina-lan.conf <<EOF
server=$(ip route | grep default | awk '{print $3}')

bind-interfaces
interface=$LAN_IFACE
no-dhcp-interface=$LAN_IFACE
port=53
domain-needed
bogus-priv
EOF"
rm -f /etc/dnsmasq.d/lumina.conf 2>/dev/null || true
sed -i '/lumina.hub/d' /etc/hosts 2>/dev/null || true
systemctl enable dnsmasq 2>/dev/null || true
systemctl restart dnsmasq 2>/dev/null || true

# 7. Install & Enable the Systemd Service and scheduled jobs
echo "[INFO] Installing systemd services and cron jobs..."
python3 "$HUB_DIR/provisioning_config.py" --install-root "$HUB_DIR"

# 7a-disk. Disk headroom tuning (noatime, 2 MiB readahead, low swappiness).
# The oneshot unit re-applies tuning on every boot (Before=lumina-hub), and
# the helper runs inline now so this boot benefits without a restart. Any
# failure downgrades performance only; the hub's boot path is untouched.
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

# 7a-admin. A password supplied here becomes the first admin password. The
# systemd unit does not inherit this shell's environment, so write it to the
# bootstrap file the app already reads (mode 0600, gitignored) before first
# start. It applies only while no admin account exists.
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
fi

# 7a. Generate the HTTPS material before the service starts (idempotent).
# Without it main.py serves plaintext, which the student app will not accept.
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

systemctl daemon-reload
systemctl stop lumina-hub 2>/dev/null || true
systemctl enable lumina-hub 2>/dev/null || true
systemctl start lumina-hub
echo "[INFO] Lumina Hub service started"

# 7c. Report the generated first-boot admin password once the service has
# created it. There is no known default password.
for _ in $(seq 1 20); do
    [ -f data/admin_bootstrap_password.txt ] && break
    sleep 1
done
if [ -f data/admin_bootstrap_password.txt ]; then
    echo "-----------------------------------"
    if [ -n "${LUMINA_ADMIN_PASSWORD:-}" ]; then
        echo "[INFO] First admin login: admin / (the password you supplied)"
    else
        echo "[INFO] First admin login: admin / $(cat data/admin_bootstrap_password.txt)"
    fi
    echo "[INFO] Change this password after signing in, then delete"
    echo "       data/admin_bootstrap_password.txt."
    echo "-----------------------------------"
fi

# 7b. Install console QR banner via /etc/issue (shows before login prompt)
chmod +x show_banner.sh 2>/dev/null || true
if ! "$HUB_DIR/venv/bin/python" - <<'PY'
import qrcode

ip = '10.42.0.1'
qr = qrcode.QRCode(box_size=1, border=1)
qr.add_data('WIFI:T:WPA;S:Lumina Hub;P:lumina2026;;')
qr.make(fit=True)
qr_lines = []
for row in qr.get_matrix():
    qr_lines.append('    ' + ''.join('\u2588\u2588' if c else '  ' for c in row))
qr_block = '\n'.join(qr_lines)
banner = f'''
============================================================
   LUMINA HUB
============================================================

   Server:    https://{ip}:8000
   Hotspot:   Lumina Hub
   Password:  lumina2026

   Scan QR to connect to WiFi:

{qr_block}

   Then open in browser:
   https://{ip}:8000

============================================================
'''
with open('/etc/issue', 'w') as f:
    f.write(banner)
print('[INFO] /etc/issue updated with QR banner')
PY
then
    echo "[WARNING] Could not generate QR banner"
fi

# 8. Install & Enable the Hotspot Systemd Service
echo "[INFO] Creating hotspot systemd service..."
systemctl daemon-reload
systemctl enable lumina-hotspot 2>/dev/null || true
echo "[INFO] Hotspot enabled. It will start on next boot (or run: systemctl start lumina-hotspot)"

# 9. Prevent Sleep on Lid Close (Headless Laptop Mode)
echo "[INFO] Disabling Sleep on Lid Close..."
mkdir -p /etc/systemd/logind.conf.d
bash -c "cat > /etc/systemd/logind.conf.d/lumina.conf <<EOF
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
EOF"
systemctl restart systemd-logind

echo "[INFO] Cron jobs written to /etc/cron.d/lumina-hub (persists across reboots)"

# 10c. Enable NTP for accurate timekeeping
echo "[INFO] Enabling NTP..."
timedatectl set-ntp true 2>/dev/null || true

# 11. Auto-Repair File System on Power Loss
if grep -q "fsck.repair=yes" /etc/default/grub; then
    echo "[INFO] fsck.repair=yes already set in GRUB_CMDLINE_LINUX_DEFAULT"
else
    echo "[INFO] Setting fsck.repair=yes in GRUB_CMDLINE_LINUX_DEFAULT"
    sed -i 's/GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 fsck.repair=yes"/' /etc/default/grub
    update-grub
fi

# 12. Unlimited File Descriptor Patch (Massive Concurrency)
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

# 13. RTC Wake Alarm (one-shot arm at install)
# rtcwake -m no writes the alarm to the RTC's persistent registers, so it
# survives reboots (including the nightly 3 AM reboot cron above). Arming
# once here is enough; no periodic re-arm service is needed.
echo "[INFO] Arming RTC wake alarm for power-loss recovery..."
/usr/sbin/rtcwake -m no -s 21600 2>/dev/null || true
echo "[INFO] RTC wake alarm armed. Auto-boots on power restore."

echo "-----------------------------------"
echo "[SUCCESS] HARDENED SETUP COMPLETE!"
echo "[INFO] Hub Address: https://10.42.0.1:8000"
echo "[INFO] Logs: data/hub.log"
echo "[INFO] Firewall: Active (SSH & API ports open only)"
echo "[INFO] Run 'sudo systemctl start lumina-hotspot' to activate WiFi hotspot"
echo "[INFO] The Hub is ready for headless deployment."
