# Raspberry Pi Scanner Setup

This setup runs two separate programs:

- `device_scanner.py` reads barcode input and posts scans to Grocy Ultimate Lookup.
- `gpio_state_controller.py` reads GPIO button presses and updates the shared scanner state file.

The shared state file carries the current mode, quantity, and location. The
barcode scanner reads it before every barcode scan.

## Pi And ESP32 Config

`scanner-buttons.example.json` is intentionally shaped so the logical control
mapping can be reused by both Pi scripts and future ESP32 firmware.

The Pi scripts use:

- `state_file`
- `controls.*.pin`
- `controls.*.action`
- `controls.*.value`
- `controls.*.key` for `--stdin` testing

Future ESP32 firmware can use:

- `device.id`
- `device.server_url`
- `scanner.type`
- `display.type`
- `controls.*.esp32_pin`
- the same `action` and `value` fields

ESP32 does not normally run Linux or systemd. The service installer in this repo
is for Raspberry Pi or another Linux host only. An ESP32 version would be
firmware under Arduino/ESP-IDF/FreeRTOS.

Your barcode scanner is USB-based. That means the ESP32 path needs an ESP32
board with USB host support, such as many ESP32-S2 or ESP32-S3 boards, or a
separate USB host module. A basic ESP32-WROOM board cannot directly read a USB
keyboard-wedge barcode scanner.

## Files

```text
scripts/device_scanner.py
scripts/gpio_state_controller.py
scripts/install_pi_scanner_services.sh
scanner-buttons.example.json
```

Default shared state path:

```text
/var/lib/grocy-scanner/state.json
```

Default GPIO config path:

```text
/etc/grocy-scanner/scanner-buttons.json
```

## JSON Button Configuration

Start from the example:

```bash
cp scanner-buttons.example.json scanner-buttons.json
```

Example mapping:

```json
{
  "schema_version": 1,
  "device": {
    "id": "kitchen-scanner",
    "server_url": "http://localhost:9290"
  },
  "scanner": {
    "type": "usb_hid",
    "submit_suffix": "enter"
  },
  "display": {
    "type": "text",
    "status_template": "{mode} x{quantity} @ {location}"
  },
  "state_file": "/var/lib/grocy-scanner/state.json",
  "controls": {
    "mode_add": { "pin": 5, "esp32_pin": 4, "key": "a", "action": "mode", "value": "add" },
    "mode_remove": { "pin": 6, "esp32_pin": 5, "key": "r", "action": "mode", "value": "remove" },
    "mode_set": { "pin": 13, "esp32_pin": 6, "key": "s", "action": "mode", "value": "set" },
    "quantity_up": { "pin": 19, "esp32_pin": 7, "key": "+", "action": "quantity_delta", "value": 1 },
    "quantity_down": { "pin": 26, "esp32_pin": 8, "key": "-", "action": "quantity_delta", "value": -1 },
    "quantity_zero": { "pin": 16, "esp32_pin": 9, "key": "0", "action": "quantity_set", "value": 0 },
    "location_next": { "pin": 20, "esp32_pin": 10, "key": "l", "action": "location_next" }
  }
}
```

Supported actions:

- `mode`: set mode to `add`, `remove`, or `set`
- `quantity_delta`: add or subtract from the current quantity
- `quantity_set`: set quantity directly, commonly `0`
- `location_next`: cycle to the next Grocy location

The `key` field is optional. It lets you test the same mapping with `--stdin`
before connecting GPIO buttons.

## Test Without GPIO Hardware

Run the controller in stdin mode:

```bash
python3 scripts/gpio_state_controller.py \
  --config scanner-buttons.example.json \
  --server http://localhost:9290 \
  --stdin
```

Type either a control name or a configured key:

```text
mode_add
+
l
0
q
```

The controller prints the current state after each change:

```text
Ready: ADD x2 @ Fridge
```

## Manual Two-Program Run

Terminal 1, barcode scanner:

```bash
python3 scripts/device_scanner.py \
  --server http://localhost:9290 \
  --device-id kitchen-pi \
  --token secret-token \
  --input-mode auto \
  --scanner-device auto \
  --state-file /var/lib/grocy-scanner/state.json
```

Terminal 2, GPIO controller:

```bash
python3 scripts/gpio_state_controller.py \
  --config /etc/grocy-scanner/scanner-buttons.json \
  --server http://localhost:9290
```

For local testing, replace the second command with `--stdin`.

To see what Linux scanner candidates the host can see:

```bash
python3 scripts/device_scanner.py --list-input-devices
```

If auto-detection picks the wrong device, rerun with an explicit path from
`/dev/input/by-id/...`:

```bash
python3 scripts/device_scanner.py \
  --server http://localhost:9290 \
  --device-id kitchen-pi \
  --token secret-token \
  --input-mode evdev \
  --scanner-device /dev/input/by-id/usb-Honeywell_Xenon-event-kbd \
  --state-file /var/lib/grocy-scanner/state.json
```

## Install As Linux Services

Inspect the generated config and systemd units first:

```bash
scripts/install_pi_scanner_services.sh \
  --dry-run \
  --install-dir "$PWD" \
  --server http://localhost:9290 \
  --device-id kitchen-pi \
  --token secret-token \
  --scanner-tty /dev/tty1
```

Install and start both services:

```bash
sudo scripts/install_pi_scanner_services.sh \
  --install-dir "$PWD" \
  --server http://localhost:9290 \
  --device-id kitchen-pi \
  --token secret-token \
  --scanner-tty /dev/tty1
```

On the server, require the same token with:

```text
SCANNER_DEVICE_TOKENS=kitchen-pi:secret-token
```

Leave `SCANNER_DEVICE_TOKENS` empty for unauthenticated local testing. Multiple
devices use comma-separated pairs:

```text
SCANNER_DEVICE_TOKENS=kitchen-pi:secret-token,pantry-pi:other-token
```

`device_scanner.py` sends a heartbeat at startup and after successful scans.
The server marks devices offline when their last heartbeat is older than
`SCANNER_DEVICE_OFFLINE_AFTER_SECONDS`.

The installer creates:

```text
/etc/systemd/system/grocy-device-scanner.service
/etc/systemd/system/grocy-gpio-state-controller.service
/etc/grocy-scanner/scanner-buttons.json
/var/lib/grocy-scanner/
```

It then runs:

```bash
systemctl daemon-reload
systemctl enable --now grocy-device-scanner.service grocy-gpio-state-controller.service
```

## Service Operations

Check status:

```bash
systemctl status grocy-device-scanner.service
systemctl status grocy-gpio-state-controller.service
```

Follow logs:

```bash
journalctl -u grocy-device-scanner.service -f
journalctl -u grocy-gpio-state-controller.service -f
```

Restart after config changes:

```bash
sudo systemctl restart grocy-gpio-state-controller.service
```

Stop both services:

```bash
sudo systemctl stop grocy-device-scanner.service grocy-gpio-state-controller.service
```

## Barcode Scanner Input

`device_scanner.py` now prefers Linux input-event binding when possible. In
`--input-mode auto`, it:

- scans `/dev/input/by-id` and `/dev/input/event*`
- prefers devices whose metadata looks scanner-like
- binds the best match directly so your normal keyboard can still be used
- falls back to the original TTY/stdin loop if no likely scanner is found

If scans do not appear in the service logs:

- run `python3 scripts/device_scanner.py --list-input-devices`
- confirm the scanner sends Enter after each barcode
- rerun with `--input-mode evdev --scanner-device /dev/input/by-id/...`
- if direct device binding is not available, fall back to `--scanner-tty /dev/tty1` or another TTY

Direct `/dev/input/by-id/...` binding is the most reliable option because the
stable symlink survives better than raw `eventN` numbering across reboots.


## Opt-in continuous barcode queue

Upgrade the lookup server first. Confirm `GET /scanner/capabilities` returns
`{"receipt_protocol":"device-scan-v1"}`. Install with the existing options plus
`--durable-outbox` to persist each scan under the shared state directory in
`outbox.sqlite3`. If invoking the scanner directly, add `--outbox-file` with the
absolute SQLite path. The queue is bound to the original server and device, and
captures mode, quantity and location at scan time. The capture loop remains
ready while a background worker delivers in order. `QUEUED` means stored
locally, not that Grocy stock changed. `OK` is the server's applied receipt;
`REVIEW`, `WAITING`, or `OUTBOX BLOCKED` means further action may be required.

With the same scanner/server options, `--outbox-status --outbox-file PATH` shows
counts and review receipts without sending them. Never delete the database to
force replay. An ambiguous Grocy write or indefinitely processing receipt
requires checking its original ID and actual stock in the dashboard. Unknown
products remain in the dashboard review queue. A malformed/nonmatching receipt
response fails closed and blocks later sends. The old synchronous mode remains
available by omitting the outbox flag.

Bench validation still needed: a real USB scanner and isolated Grocy test stock.


## Optional separate ESP32 location selector (HTTP)

The ESP32 is a location selector only; keep the USB barcode scanner connected
to the Pi. The selector needs neither the Grocy API key nor the scanner's
token. No stock mutation happens when a location is selected.

On the server configure a private .env (example IDs and placeholders only):

```dotenv
SCANNER_DEVICE_TOKENS=kitchen-pi:replace-with-pi-token
SCANNER_SELECTOR_BINDINGS=kitchen-selector:kitchen-pi
SCANNER_SELECTOR_TOKENS=kitchen-selector:replace-with-different-selector-token
SCANNER_LOCATION_PATH=/data/scanner-locations.sqlite3
```

Use different strong tokens for every device; the location API refuses
shared tokens and malformed/duplicate IDs. Bindings are comma-separated
`selector-id:scanner-id` pairs; the selector cannot supply an arbitrary
scanner ID. Keep both APIs on a trusted LAN or use HTTPS with certificate
validation. Do not expose the existing legacy unauthenticated scan/dashboard
routes to an untrusted network. Keep real tokens out of source and logs.

Start the same Pi scanner with `--remote-location --outbox-file PATH --token TOKEN`
(or add `--remote-location --durable-outbox` to the Pi service installer).
The option is off by default; existing local GPIO selection works unchanged
without it. In remote mode the Pi's *effective* scan state overlays the fresh
remote shelf on local mode and quantity. The local state JSON is not overwritten,
so the controller cannot accidentally race a remote update. Disable the Pi's
local location controls in this mode; the external selector is authoritative.
The Pi polls every two seconds and verifies the location again immediately
before accepting each new barcode.

### Selector API contract

All three calls below require `X-Selector-Token: <selector-token>`.

- `GET /scanner/location/selectors/kitchen-selector/locations`: array of
  available Grocy locations, e.g. `[{"id":3,"name":"Pantry"}]`. Populate the
  OLED from the names and retain IDs.
- `GET /scanner/location/selectors/kitchen-selector`: current selection
  (including revision); initial revision is 0 and status is `unselected`.
- `POST /scanner/location`: confirm a highlighted location.
  ```json
  {"selector_id":"kitchen-selector","location_id":3,"expected_revision":0}
  ```

The POST returns the stored canonical selection (id/name and revision), not
confirmation that a Pi has applied it. After selection, poll the selector GET.
Render Ready only if the response has `status:"ready"` and
`acknowledged_revision` equals the current selection revision. The scanner
refreshes acknowledgement as it polls. A selection that has not been
acknowledged within ten seconds reports `pending`; mark the OLED Not synced
on HTTP error, network disconnect, or any other state. Do not keep showing
Ready from a cached successful response. An offline selector's unsent
highlight is not a selection; the server's prior accepted shelf remains
authoritative even if the selector cannot reach it. Do not scan while the
OLED is Not synced or a new selection is awaiting confirmation. A stale
revision gives HTTP 409:
reload current state and request a new selection only after explicit user
confirmation; never write an old retry over a newer choice. Unknown locations
return 404, and authentication failures return 401/403.

Pi calls use `X-Scanner-Token`, not the selector token. The server strictly
authenticates every new location route:

- `GET /scanner/location/scanners/kitchen-pi`: read and validate current
  selection; unknown or deleted selections cannot be silently used.
- `POST /scanner/location/scanners/kitchen-pi/ack`: acknowledge only the
  effective current revision, JSON `{"revision":1}`. Stale acknowledgements
  fail with 409. The scanner runs this automatically.

If the server/Grocy cannot confirm the current remote selection, the Pi
refuses new barcodes and asks the operator to re-scan once sync is restored,
rather than guessing the shelf. Previously enqueued scans continue delivering
with their *original* location and unique receipt; do not re-scan them.
Selections already confirmed before another location change remain part
of the capture-time receipt history. Wait for Ready before scanning. Selection
and acknowledgement are durable in the location SQLite file; Ready itself is
a short-lived acknowledgement, not a claim that a disconnected scanner is
still online.

First test with a fixture: select Pantry, wait for Ready, queue one scan; then
select Fridge, wait for Ready, queue another. Deliver both afterwards and
verify each uses its captured location. Also disconnect the Pi and verify it
refuses new scans rather than using a stale location. Disconnect the selector and verify its OLED cannot
display Ready for an unsent choice. Firmware and physical
device bench verification remain separate from this API/client change.
