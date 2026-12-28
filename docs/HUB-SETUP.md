# Lumina Hub: First-Time Setup

This is the complete walkthrough for turning one laptop into a Lumina Hub. Follow it in order; each step tells you how to confirm it worked.

If the hub is already running and you need day-to-day operations, read [OPERATOR_GUIDE.md](OPERATOR_GUIDE.md). This page covers only the first install.

## What you need

| Item | Requirement |
|---|---|
| Laptop | x86_64 or arm64, 2 GB RAM minimum, 20 GB free disk before content |
| Operating system | Debian 12 (Bookworm). Ubuntu 22.04+ usually works, but Debian 12 is the tested target. |
| Wi-Fi adapter | Must support AP (access point) mode |
| Network | Internet during install. Ethernet is strongly recommended. |
| Files | This repository, or a USB copy of `Debian Server/` |
| Admin password | 8+ characters with uppercase, lowercase, and a digit. Decide it now. |
| Phone | An Android phone for the final check. Optional but recommended. |

### Why Ethernet matters

`setup_hub.sh` downloads packages, Python wheels, and the Cloudflare tunnel binary. It needs internet.

After the hotspot starts, the laptop's Wi-Fi card becomes the access point. A laptop that was online over Wi-Fi loses that connection. Ethernet keeps internet available for updates and for remote access.

If the laptop has no Ethernet port, do every internet step first, then start the hotspot last. Remote access will not work until the laptop has internet again.

If the laptop has one WiFi radio and you want the hub on the school's WiFi/router instead of hosting its own hotspot, see [Use the school WiFi/router as the base network](#use-the-school-wifirouter-as-the-base-network) below. Choosing that mode turns the hotspot off because one radio cannot host an access point and join a router at the same time. Ethernet and the hotspot can run together.

## Step 1: Install Debian 12

Install Debian 12 with:

- A user account you can log in with.
- "standard system utilities". A desktop is optional; the checks below use the terminal.
- Ethernet connected, if available.

After first boot, open a terminal and update:

```bash
sudo apt update
sudo apt upgrade -y
```

If a service-restart prompt appears, accept the default.

If the kernel or firmware was updated, reboot before continuing:

```bash
sudo reboot
```

Log back in and check the clock:

```bash
timedatectl
```

The date and time must be correct. TLS certificates and login tokens depend on it.

## Step 2: Check the Wi-Fi adapter

Install the wireless tool and check for AP mode support:

```bash
sudo apt install -y iw
iw list
```

Look for `* AP` under "Supported interface modes". If it is missing, this adapter cannot host the hotspot. Use a USB Wi-Fi adapter that supports AP mode.

Check that the radio is not blocked:

```bash
rfkill list
```

If Wi-Fi shows as blocked, unblock it:

```bash
sudo rfkill unblock wifi
```

## Step 3: Put the hub files on the laptop

The install root is the folder that contains `setup_hub.sh`, `main.py`, and `app/`. You can get it in two ways.

### From Git (needs internet)

If Git is not installed:

```bash
sudo apt install -y git
```

Then clone:

```bash
cd "$HOME"
git clone https://github.com/RajRishi1896/Project-Lumina.git
cd "$HOME/Project-Lumina/Debian Server"
```

The folder name contains a space. Keep the quotes.

### From USB

Copy the contents of `Debian Server/` to `~/lumina-hub`, so `setup_hub.sh` sits at the top:

```bash
mkdir -p "$HOME/lumina-hub"
ls /media/usb/LuminaHub/setup_hub.sh
cp -r /media/usb/LuminaHub/. "$HOME/lumina-hub/"
cd "$HOME/lumina-hub"
```

Adjust `/media/usb/LuminaHub` to the actual mount path. The `ls` must find `setup_hub.sh` before you copy. A common mistake is copying the parent folder, which leaves you with `~/lumina-hub/Debian Server/setup_hub.sh`; that is the wrong level.

Check that all four required paths exist:

```bash
ls setup_hub.sh main.py app requirements.txt
```

Do not run setup from a folder you plan to move later. The systemd unit stores the absolute path. If you move the folder, re-run setup.

## Step 4: Decide the first admin password

The password rules are:

- at least 8 characters
- at least one uppercase letter
- at least one lowercase letter
- at least one digit
- at most 72 bytes

You have two choices:

- **Choose it yourself (recommended).** You pass it to setup as `LUMINA_ADMIN_PASSWORD`.
- **Let setup generate one.** Setup prints the password once and stores it in `data/admin_bootstrap_password.txt` with mode 0600.

Write the password down before continuing. You will change it after first login.

## Step 5: Run setup

From the install root, run the command that matches your choice.

Choose your own password:

```bash
sudo LUMINA_ADMIN_PASSWORD='Lumina-Admin-2026' bash ./setup_hub.sh
```

Replace the example with your own password. Keep the single quotes so the shell does not interpret characters. This value is used only when the database is created for the first time.

Let setup generate one:

```bash
sudo bash ./setup_hub.sh
```

Use `bash ./setup_hub.sh` rather than `./setup_hub.sh`: a copy from Windows or a USB drive may lose the executable bit.

> **SSH warning:** setup enables UFW with a default-deny incoming policy and opens port 22. If you manage this laptop over SSH on a different port, open that port before running setup, or use the physical console. Otherwise your SSH session will be cut off.

This usually takes 15 to 40 minutes, longer on a slow connection. It needs internet. It will:

- install packages, including Python, OpenSSL, NetworkManager, dnsmasq, UFW, ffmpeg, SQLite, and the Wi-Fi tools
- create the Python virtual environment and install `requirements.txt`
- install `cloudflared` for optional remote access
- configure the firewall, captive-portal DNS, and the LAN DNS forwarder
- generate the local CA and HTTPS certificate
- install the CA into this laptop's trust store
- install and start `lumina-hub.service`
- write the systemd units and cron jobs
- disable sleep on lid close and enable a nightly reboot at 3:00 AM
- enable, but not start, the hotspot

Watch for these lines:

```text
[INFO] Generating TLS material...
CA:             data/tls/hub-ca.crt
Generated cert: data/tls/hub.crt
Valid until: 2029-...
[INFO] Lumina Hub service started
...
[SUCCESS] HARDENED SETUP COMPLETE!
[INFO] Hub Address: https://10.42.0.1:8000
[INFO] Run 'sudo systemctl start lumina-hotspot' to activate WiFi hotspot
```

On a fresh hub, you should also see a first-login line:

```text
[INFO] First admin login: admin / <password>
```

If you supplied the password, the line says `(the password you supplied)` instead.

If you do not see `[SUCCESS] HARDENED SETUP COMPLETE!`, stop. Read the last error, fix it, and run the script again. It is safe to re-run.

### Warnings you can ignore

- `[WARNING] cloudflared install failed` — only optional remote access is affected.
- `[WARNING] Could not install the hub CA into the OS trust store` — the hub runs, but a browser on this laptop will warn until you import `data/tls/hub-ca.crt`.
- `[WARNING] Could not generate QR banner` — cosmetic only.
- `[INFO] data/hub.db already exists; LUMINA_ADMIN_PASSWORD applies only to a fresh hub.` — this is a repair run. Use `reset_admin.sh` to change the existing password.

### Warnings that are not okay

- `[ERROR] TLS material generation failed` — setup stops before the hub starts. Run `venv/bin/python scripts/make_hub_cert.py`, read the error, and fix it.
- A `pip install` failure — usually internet, DNS, or disk space. Fix it and re-run.

## Step 6: Start the hotspot

`setup_hub.sh` enables the hotspot for the next boot but does not start it now. Start it:

```bash
sudo systemctl start lumina-hotspot.service
sudo systemctl status lumina-hotspot.service --no-pager
```

The first start takes up to two minutes. The script deliberately cycles the radio and waits for firmware.

Expected status: `Active: active (exited)`. That is correct for this one-shot service. It does not stay as a running process.

Check the Wi-Fi device:

```bash
nmcli device status
```

The Wi-Fi device should be `connected`, with the connection name `LuminaHub`.

Students will see:

- Network name: `Lumina Hub`
- Password: `lumina2026`

These values are fixed in `start_hotspot.sh`. If your school needs a different name or password, change them there, then run:

```bash
sudo systemctl restart lumina-hotspot.service
```

The laptop's text console login screen also shows the Wi-Fi name, password, and a QR code, written by setup to `/etc/issue`. In router-WiFi mode it shows a QR code for the Wi-Fi the hub is connected to; if no connected Wi-Fi network can be found, the banner shows a `QR error:` line.

From this point, the laptop's Wi-Fi is the access point. If the laptop was online over Wi-Fi, that internet connection is gone until you stop the hotspot or plug in Ethernet.

### Use the school WiFi/router as the base network

Teachers and students on the same WiFi/router as the hub can open the portal at the hub's router-assigned address, for example `https://192.168.0.42:8000`. Two ways to get there:

- **Ethernet to the router (keeps the hotspot).** Plug the hub into a LAN port on the router. The wired connection uses DHCP automatically, so the router assigns the address. The hotspot on the WiFi radio keeps working at the same time.
- **Join the school WiFi as the base uplink.** If there is no Ethernet cable, choose a WiFi network as the hub's uplink:

```bash
cd ~/LuminaHub
sudo bash ./setup_uplink.sh
```

The script lists nearby WiFi networks so you can pick one (or pass `--wifi "School WiFi"` directly; set `LUMINA_WIFI_PASSWORD` when running without a terminal). It saves the connection as `LuminaBase`, connects with DHCP, disables the hotspot, and stores the choice in `data/uplink_mode`. The hub reconnects to that WiFi automatically on every boot. Switching back is `sudo bash ./setup_uplink.sh --hotspot`; forcing wired DHCP plus the hotspot is `sudo bash ./setup_uplink.sh --ethernet`.

In both cases the login banner (`/etc/issue`) shows only the hub's server WiFi address (the certificate download URL is not printed there), and it updates automatically when NetworkManager reports a new lease (a dispatcher hook refreshes the banner, LAN DNS, and the certificate SANs; the hub restarts only when its certificate gains a new address). A `lumina-banner.timer` unit also performs a clean full-screen redraw 18 seconds after boot so the complete banner and QR code are visible once networking settles; the screen is replaced rather than appended. Run `sudo bash ./show_hub_info.sh` at any time to print the current addresses. Devices on the router network must trust the hub CA before opening the HTTPS address, exactly as on the hotspot. The hotspot-only address `10.42.0.1:8000` is not reachable from the router network.

To arrange internet access through the router for remote access, see [Step 11](#step-11-optional-remote-access).

## Step 7: Verify the hub

Go to the install root and check the service and the HTTPS listener:

```bash
sudo systemctl status lumina-hub.service --no-pager
curl --cacert data/tls/hub-ca.crt -s https://localhost:8000/ping
```

Expected: `active (running)` and `{"status":"pong"}`.

Check the two listeners:

```bash
sudo ss -tlnp | grep -E ':8000|:8080'
```

You should see both ports. Port 8000 is HTTPS. Port 8080 is the plaintext probe and CA listener.

Check the firewall:

```bash
sudo ufw status
```

Expected allowed ports: 22, 8000, 8080, 53, 67, and 5353.

On the laptop itself, open:

```text
https://10.42.0.1:8000
```

The CA is trusted on this machine, so there should be no warning. If you installed without a desktop, verify from a phone after importing the CA, or use `curl --cacert` from another machine.

Print the hub address and a QR code:

```bash
sudo bash ./show_hub_info.sh
```

## Step 8: Sign in and secure the admin account

1. Open `https://10.42.0.1:8000`.
2. Sign in as `admin` with the password from Step 4.
   - If you let setup generate it, read it with `sudo cat data/admin_bootstrap_password.txt`.
3. Change it immediately: open **Settings**, then use the **Change Admin Password** card. The hub deletes `data/admin_bootstrap_password.txt` when the change succeeds.
4. Create teacher accounts: open **Danger Zone**, then **Manage Teacher Accounts** → **+ Create Teacher**.

If you forget the admin password later:

```bash
sudo bash ./reset_admin.sh
```

The script prompts for a new password, revokes the admin sessions, and restarts the hub.

## Step 9: Connect a phone

1. On the phone, join `Lumina Hub` with password `lumina2026`.
2. The captive portal should open. If it does not, open `https://10.42.0.1:8000`.
3. A browser will warn until the phone trusts the hub CA. Import `data/tls/hub-ca.crt` from a trusted channel; do not tap through the warning. On Android, the path is usually **Settings → Security → Encryption & credentials → Install a certificate → CA certificate**; the exact menu name varies by phone.
4. Install the Android app. The welcome page links to `/files/EduMesh.apk` (arm64); older 32-bit phones use the `/files/EduMesh-32bit.apk` link. Android will ask permission to install from the browser; allow it for this one file.

If the download does not work, put both APKs in `uploads/`:

```bash
sudo cp /path/to/EduMesh.apk uploads/EduMesh.apk
sudo cp /path/to/EduMesh-32bit.apk uploads/EduMesh-32bit.apk
sudo chmod 644 uploads/EduMesh.apk uploads/EduMesh-32bit.apk
```

Reload the welcome page. If you build the app yourself, see the APK deployment section in [README.md](../README.md#apk-deployment).

The Android app fetches the CA from port 8080 on first contact and pins it. You do not need to install the CA manually for the app.

Check:

- The phone opens the welcome page.
- The app installs.
- A student can register or sign in.
- A teacher account can sign in on the dashboard.

## Step 10: Make the first backup

Automatic backups run daily at 2:00 AM, but only while the hub is powered on. Make one now:

```bash
sudo bash ./backup_hub.sh
```

Expected: `Backup complete`, an integrity check `PASS`, and a new folder under `backups/`.

The backup includes the database, profile icons, and small logs. It does **not** include uploaded PDFs, videos, or ZIM archives. Copy `uploads/` to a USB drive separately:

```bash
sudo tar -czf /media/usb/lumina-uploads-$(date +%F).tar.gz uploads/
```

Adjust `/media/usb` to the actual USB mount path.

Keep a copy of `data/tls/` if you want existing phones to keep trusting the hub after a disk replacement:

```bash
sudo tar -czf /media/usb/lumina-tls-$(date +%F).tar.gz data/tls
```

If you use remote access, also copy `data/remote_identity.json`:

```bash
sudo tar -czf /media/usb/lumina-remote-$(date +%F).tar.gz data/remote_identity.json
```

## Step 11 (optional): Remote access

Skip this if students only use the hub at school. The hub is complete without it.

Remote access needs:

- internet on the laptop, over Ethernet or the base WiFi/router
- a Cloudflare account
- a one-time Worker deployment
- an admin decision to enable it

**Fast path:** `setup_hub.sh` offers this at the end, or run it directly:

```bash
sudo bash ./setup_remote.sh
```

`setup_remote.sh` deploys the Worker (looking for `cloudflare-worker/` inside the hub directory or beside it; override with `LUMINA_WORKER_DIR`), keeps the generated KV namespace id in gitignored `data/worker_kv_id` and deploys from `data/cloudflare-worker-deploy` so the tracked `wrangler.toml` stays a placeholder, sets `PUBLISH_SECRET`, writes the systemd drop-in with `LUMINA_RENDEZVOUS_URL` and `LUMINA_REMOTE_AUTO_ENABLE=1`, restarts the hub, and waits for the tunnel to report ready. For an unattended fresh Hub deploy, set `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` so Wrangler skips the browser login. The hub starts the tunnel again on every boot and retries failed tunnels/publishes with backoff when internet returns. If Wrangler is not logged in, the script prints the Cloudflare authorization link and, on a headless SSH session, the `ssh -N -L 8976:127.0.0.1:8976 <user>@<hub-ip>` port-forward to complete the browser callback. To reuse an already deployed Worker instead of deploying from the hub, run:

```bash
sudo env LUMINA_RENDEZVOUS_URL=https://lumina-rendezvous.<subdomain>.workers.dev bash ./setup_remote.sh
```

The manual steps below do the same thing piece by piece.

1. On a computer with Node.js, create the Worker's KV namespace and deploy the Worker, following [cloudflare-worker/README.md](../cloudflare-worker/README.md). Note the `https://lumina-rendezvous.<subdomain>.workers.dev` URL. You will set `PUBLISH_SECRET` after step 2.
2. On the hub, create the identity file if it does not exist yet, then read the publish secret:

```bash
curl --cacert data/tls/hub-ca.crt -s https://localhost:8000/remote/status >/dev/null
sudo python3 -c 'import json; print(json.load(open("data/remote_identity.json"))["publish_secret"])'
```

On the Worker machine, run `wrangler secret put PUBLISH_SECRET` and paste that value.

3. Put the Worker URL into the service environment:

```bash
sudo mkdir -p /etc/systemd/system/lumina-hub.service.d
sudo tee /etc/systemd/system/lumina-hub.service.d/10-rendezvous.conf >/dev/null <<'EOF'
[Service]
Environment="LUMINA_RENDEZVOUS_URL=https://lumina-rendezvous.<subdomain>.workers.dev"
EOF
sudo systemctl daemon-reload
sudo systemctl restart lumina-hub.service
```

Check that the hub picked up the URL:

```bash
curl --cacert data/tls/hub-ca.crt -s https://localhost:8000/remote/status
```

The response should include `"rendezvous_configured": true`.

4. Enable remote access with an admin token:

```bash
BASE=https://localhost:8000
CA=data/tls/hub-ca.crt
TOKEN=$(curl --cacert "$CA" -s -X POST "$BASE/token" \
  -d "username=admin" --data-urlencode "password=YOUR_ADMIN_PASSWORD" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
curl --cacert "$CA" -s -X POST -H "Authorization: Bearer $TOKEN" "$BASE/remote/enable"
```

Expected: JSON with `"published": true` and `"status": {"enabled": true, ...}` including a `tunnel_url` ending in `trycloudflare.com`.

Replace `YOUR_ADMIN_PASSWORD` with the password from Step 4. If it contains `$`, `!`, or backticks, wrap the value in single quotes, for example `--data-urlencode 'password=...'`. If the `TOKEN=` line prints a JSON error or a Python error, the admin password is wrong or the hub did not restart.

The next commands reuse `$BASE`, `$CA`, and `$TOKEN`. Run them in the same terminal. If you close it, repeat step 4.

5. Create a pairing code:

```bash
curl --cacert "$CA" -s -X POST -H "Authorization: Bearer $TOKEN" "$BASE/remote/pairing-code"
```

The code expires in five minutes.

6. On the phone, open the login page, choose **Remote access**, and enter the code.

To list paired devices:

```bash
curl --cacert "$CA" -s -H "Authorization: Bearer $TOKEN" "$BASE/remote/devices"
```

To revoke one:

```bash
curl --cacert "$CA" -s -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/remote/devices/DEV-..."
```

To turn remote access off:

```bash
curl --cacert "$CA" -s -X POST -H "Authorization: Bearer $TOKEN" "$BASE/remote/disable"
```

Read the known limits in [README.md](../README.md#remote-access-opt-in). Downloads, PDFs, and video streams stay on HTTP. The web dashboard and Kiwix article assets still need the LAN.

## Re-running setup and updating

- **Repair:** run `sudo bash ./setup_hub.sh` again. It rewrites configuration with the current defaults, keeps the database and TLS material, and does not reset an existing admin password. It also refreshes `/etc/issue`, the LAN DNS config, and the NetworkManager dispatcher hook from the current addresses.
- **Update the server code:** make a backup, replace the files, install any new dependencies, and restart:

```bash
sudo bash ./backup_hub.sh
source venv/bin/activate
pip install -r requirements.txt
deactivate
sudo systemctl restart lumina-hub.service
```

- **Update the app download:** `setup_hub.sh` calls `build_app.sh`, which builds signed split ARM release APKs into `uploads/EduMesh.apk` (arm64) and `uploads/EduMesh-32bit.apk` (armv7) only when the Android source, Flutter/Android SDK, and `android/key.properties` plus keystore are present on the setup machine. Each must stay under 25 MB or the script keeps the existing APKs. That toolchain takes roughly 10–14 GB persistent disk (16–20 GB peak with build intermediates) and 4+ GB RAM, so most hubs should keep prebuilt APKs copied from a dev machine instead. Set `LUMINA_BUILD_APP=0` to skip the check.
- **Move the install folder:** re-run setup from the new location so the systemd units point there, then `sudo systemctl daemon-reload`.
- **Nightly reboot:** the hub reboots at 3:00 AM by design. The hotspot and hub start again on boot.

## Troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| Setup stops during `apt` | `ip route`, `ping deb.debian.org` | Connect Ethernet, fix DNS, re-run setup. |
| `pip install` fails | `df -h /`, internet | Free disk space, fix the network, re-run. |
| Hub not active | `sudo journalctl -u lumina-hub -n 50 --no-pager`, `tail -50 data/hub.log` | Fix the reported error, then `sudo systemctl restart lumina-hub.service`. |
| Port 8000 already in use | `sudo ss -tlnp` | Find the process holding :8000; stop it or move it to another port. |
| Certificate error from `curl` | `timedatectl`, `ls -l data/tls` | Fix the clock. If files are missing, run `venv/bin/python scripts/make_hub_cert.py`. |
| Hotspot not active | `cat data/uplink_mode`, `sudo journalctl -u lumina-hotspot -n 50 --no-pager` | Read the error. If `data/uplink_mode` is `wifi`, the hotspot is intentionally off; return with `sudo bash ./setup_uplink.sh --hotspot`. Otherwise check AP support and `rfkill` first. |
| Base WiFi does not reconnect after reboot | `nmcli connection show --active`, `sudo nmcli connection up LuminaBase` | Re-run `sudo bash ./setup_uplink.sh --wifi "<SSID>"`. Confirm the radio is not blocked with `rfkill list`. |
| Router-network devices cannot open the portal | `sudo bash ./show_hub_info.sh`, `ip -4 -o addr show`, `sudo ufw status` | Use the router-assigned address shown (not `10.42.0.1`). Confirm the device is on the same router network and trusts the hub CA. |
| Certificate missing the new router address | `openssl x509 -in data/tls/hub.crt -noout -ext subjectAltName` | `sudo venv/bin/python hub_network.py` renews the leaf from current addresses (CA preserved) and restarts the hub if the certificate changed. |
| Wi-Fi device is `unmanaged` | `nmcli device status` | Debian's installer may have configured Wi-Fi in `/etc/network/interfaces`. Remove the wlan stanza and restart NetworkManager. |
| No Wi-Fi device at all | `ip link`, `dmesg` | Install the adapter firmware package (for Intel, `firmware-iwlwifi`), then reboot. |
| Phone sees Wi-Fi but no page | `sudo systemctl status lumina-hub.service`, `sudo ufw status` | Start the hub, confirm the phone is on `Lumina Hub`, open `https://10.42.0.1:8000`. |
| Browser warns about the certificate | — | Import `data/tls/hub-ca.crt`; do not bypass the warning. |
| Captive portal does not open | — | Open `https://10.42.0.1:8000` manually. |
| Forgot admin password | — | `sudo bash ./reset_admin.sh`. |
| Remote enable returns 503 | `cloudflared --version`, internet | Re-run setup with internet, or install `cloudflared` manually. |
| Pairing returns 409 | `curl --cacert data/tls/hub-ca.crt -s https://localhost:8000/remote/status` | Set `LUMINA_RENDEZVOUS_URL`, restart the hub, then create the code. |
| Paired phone cannot find the hub | `/remote/status`, Worker URL | Confirm the Worker is deployed and the record is published; call `/remote/publish`. |

Useful log commands:

```bash
sudo journalctl -u lumina-hub -f
sudo journalctl -u lumina-hotspot -n 100 --no-pager
tail -f data/hub.log
```

## First-day checklist

- [ ] `[SUCCESS] HARDENED SETUP COMPLETE!` was printed
- [ ] `lumina-hub` is active and `/ping` returns `{"status":"pong"}`
- [ ] either `lumina-hotspot` is active and the `Lumina Hub` SSID is visible, or a base WiFi/router is connected (`sudo bash ./setup_uplink.sh`) and its assigned address works for teachers
- [ ] the laptop boot screen shows the current hub address(es)
- [ ] the admin password was changed and `data/admin_bootstrap_password.txt` was deleted
- [ ] at least one teacher account exists
- [ ] `uploads/EduMesh.apk` is downloadable from the welcome page
- [ ] a student can connect, register, and open a resource
- [ ] a backup exists and was copied off the laptop
- [ ] `uploads/` was copied off the laptop
- [ ] optional: remote access is enabled and one phone is paired

## Next reading

- Day-to-day operations: [OPERATOR_GUIDE.md](OPERATOR_GUIDE.md)
- Remote access and known limits: [README.md](../README.md#remote-access-opt-in)
- Worker deployment: [cloudflare-worker/README.md](../cloudflare-worker/README.md)
- TLS trust model: [adr/ADR-008-hub-tls.md](adr/ADR-008-hub-tls.md)
