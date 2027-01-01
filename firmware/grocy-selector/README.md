# Grocy location selector firmware (rev7)

A standalone breadboard test for the 4 MB ESP32-S3-Zero, and optional
HTTP location-selector client for the scoped API in the server location-sync PR.
The ESP32 does not scan barcodes or change stock. The Pi retains its USB barcode
scanner and durable queue; this device selects a shelf.

## 1. Verify your physical components first

Target: Waveshare ESP32-S3-Zero, ESP32-S3FH4R2 (4 MB flash / 2 MB PSRAM).
Do not assume the N8R8 variant is the same. We use the PlatformIO generic
`esp32-s3-devkitc-1` S3 profile with the explicit 4 MB flash and partition
overrides, DIO flash, native USB CDC, and no PSRAM dependency. See
[Waveshare hardware documentation](https://docs.waveshare.com/ESP32-S3-Zero)
and [PlatformIO board settings](https://docs.platformio.org/en/latest/boards/espressif32/esp32-s3-devkitc-1.html).
The profile is compiled in CI; pinout and flashing on the actual board still
require a physical test.

Disconnect USB power before wiring. Use **3.3 V only** for the display and signal
rails, and a common GND. Check the exact display labels, breadboard rail
continuity and four-leg button contact pairs before power. Verify headers are
soldered or fitted firmly. No physical pin order is assumed by the firmware.

| Function | ESP32 GPIO / power |
|---|---|
| OLED SDA | GPIO8 |
| OLED SCL | GPIO9 |
| OLED VCC | 3.3 V |
| OLED GND | GND |
| Previous button | GPIO4 to GND |
| Next button | GPIO5 to GND |
| Confirm button | GPIO6 to GND |

Buttons use internal pull-ups and are active low. Connect one contact pair to
the GPIO and the opposite pair to ground; never bridge 3.3 V and GND. The OLED
reference is 0.91-inch, 128×32 I²C; its actual controller/address must be checked.
The driver assumes SSD1306, default seven-bit address 0x3C. Set
`SELECTOR_OLED_ADDRESS` to 0x3D locally if your hardware calls for it. An I²C ACK
proves electrical communication, not the controller identity. If the actual
module uses another controller, stop and select its driver instead of treating
a blank screen as a bad board.

## 2. Bench mode: no Wi-Fi, no credentials, no inventory changes

With PlatformIO installed, from the repository root:

```sh
cd firmware/grocy-selector
pio run -e esp32-s3-zero
pio device list
# Select the verified USB serial port of your test ESP32, not another device.
pio run -e esp32-s3-zero -t upload --upload-port YOUR_PORT
pio device monitor -b 115200 --port YOUR_PORT
```

If needed, hold BOOT (GPIO0), connect USB or press RESET, release BOOT, then
upload. Use a USB data cable. Reset after flashing if the board stays in download
mode. Flashing replaces the test board's prior firmware, so back it up first if
it contains anything important. The CI artifact
`grocy-selector-esp32-s3-zero-bench` contains a separate safe standalone binary
and, if generated, a merged bench image with checksums. Prefer PlatformIO's
upload command; do not flash a merged image to a board you have not identified.
If you deliberately choose the precompiled artifact instead, extract the ZIP,
verify the SHA256SUMS, install esptool 4.8.1, and write the standalone merged
image at address 0 on your verified port:

```sh
python -m pip install esptool==4.8.1
python -m esptool --chip esp32s3 --port YOUR_PORT write_flash 0x0 bench-full.bin
```

Do not use this command on a board containing firmware/data you need to keep.

With the screen connected, Serial Monitor should list any I²C ACK addresses.
If the configured address does not respond, the program leaves the display
alone and still prints button events to Serial. Network mode requires an
OLED ACK at boot and before a POST; electrically responding hardware is not
proof of a visible display. Reboot after physically checking it. Try OLED alone first, then
attach each button. Expected behavior:

- Boot: `Hardware TEST / OFF` and `Selection 1/3`.
- Previous/next cycle locally through three test values with wraparound.
- Short Confirm prints `OK short` / `OK confirmed (test)`.
- Long Confirm (~700 ms) prints `OK long / BACK` and returns to selection 1.
- Hold either direction or Confirm: no repeated events until you release.
  A key held at boot is ignored until released.

The default build does not initialize the Wi-Fi interface. No server address
or credentials are shipped. The public network-compile target has deliberately fake, unusable configuration
(including a reserved .invalid hostname and invalid trust anchor), solely to
force full network code to link. Do not flash this compilation-only target.

## 3. Optional provisioned network mode

Only after the standalone test and paired Pi/server flow work, copy
`include/local_config.example.h` to `include/local_config.h`. This local file
is ignored by Git. Edit it privately. Set `SELECTOR_NETWORK_ENABLED` to 1,
provide the actual Wi-Fi SSID/password, Lookup service origin/base URL,
configured selector ID, and its **separate** selector token. Do not use a Grocy
API key or the Pi's scanner token. Follow the server setup in
[Pi scanner setup](../../docs/pi-scanner-setup.md). Rebuild and upload privately.
The provisioned binary embeds these settings, so **never upload that binary,
header or build directory to a public artifact**. No secrets are printed.

Use an HTTPS URL, the trusted CA PEM for your actual server, and an authorized
NTP hostname for clock initialization; certificate and hostname verification
remain enabled. The firmware does not use insecure TLS or follow redirects.
If clock synchronization or TLS verification fails, it stays Not synced.
For an explicitly trusted isolated LAN only, choose an HTTP URL and set
`SELECTOR_ALLOW_HTTP=1`: this sends your token without encryption, so never
enable it on an untrusted network. Wi-Fi is 2.4 GHz on this board.

The OLED uses a compact ASCII font; long or non-ASCII names may be shortened or
shown with replacement characters, but the numeric Grocy location ID is shown.
The first GET loads real location names, then current state. Up to 64 locations
are supported in this prototype; malformed/oversized catalog responses are
rejected, not silently truncated.

## 4. HTTP state and safe button behavior

The firmware reads `GET /scanner/location/selectors/{id}/locations` and
`GET /scanner/location/selectors/{id}`. A short, debounced confirm sends
one `POST /scanner/location` with `X-Selector-Token` and the highlighted
location ID plus last known expected revision. Before Ready, it checks the
server's current location, revision, `status:"ready"`, and matching
`acknowledged_revision`. The Pi polls and acknowledges; the ESP32 does not
pretend to do this for the Pi. It reads state approximately every two seconds
(network requests have bounded timeouts), and displays checking/not synced
while waiting or on error. A local highlight is not a server selection. The
OLED never marks a different highlight Ready. On external revision change,
confirm again or long-press Back to explicitly adopt the latest known state.
If the server binding unexpectedly changes to another Pi, reboot the selector
deliberately after checking the configuration.

A lost POST response is reconciled by GET, against the exact intended location
and allowable next revision. **No automatic repeated POST.** If the result
doesn't match, the user must explicitly confirm against a fresh revision.
Wi-Fi loss clears local readiness; the old *accepted* shelf on the server
remains authoritative. Do not scan on a new local choice until the OLED is
Ready. The Pi must use remote-location mode to refuse new captures on its
own network/Grocy failure.

## 5. Verification

Host C++ tests exercise debounce, long press, stale status, revision/ACK
matching, external change, lost-response reconciliation and wraparound timing.
Run without hardware:

```sh
g++ -std=c++17 -Wall -Wextra -Werror -Iinclude tests/logic_test.cpp -o /tmp/selector-logic-test
/tmp/selector-logic-test
```

CI also cross-compiles standalone and optional network code and uploads the safe
standalone artifact only. This is software/compilation evidence, **not**
confirmation of actual wiring, OLED controller, USB enumeration, Wi-Fi range,
or live Grocy behavior. Follow the physical test checklist before any stock
use. Verify Pantry → confirm → Ready → test scan, Fridge → confirm → Ready →
test scan against an isolated fixture. Then test Wi-Fi loss and reconnect;
already queued receipts must retain their original location.
