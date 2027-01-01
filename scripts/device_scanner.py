#!/usr/bin/env python3
"""Prototype barcode scanner client for a Raspberry Pi or Linux terminal."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import math
from pathlib import Path
import sys
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

try:
    from scanner_state import DEFAULT_STATE_PATH, FileScannerState, payload_from_state, read_state
except ImportError:  # pragma: no cover - used when imported as scripts.device_scanner
    from scripts.scanner_state import DEFAULT_STATE_PATH, FileScannerState, payload_from_state, read_state

try:
    from linux_input import (
        detect_scanner_candidate,
        discover_input_devices,
        iter_barcode_scans,
        open_device_error_message,
    )
except ImportError:  # pragma: no cover - used when imported as scripts.device_scanner
    from scripts.linux_input import (
        detect_scanner_candidate,
        discover_input_devices,
        iter_barcode_scans,
        open_device_error_message,
    )


try:
    from scanner_outbox import ScannerOutbox, deliver_one
except ImportError:  # pragma: no cover - imported as scripts.device_scanner
    from scripts.scanner_outbox import ScannerOutbox, deliver_one


def auth_headers(token: str | None) -> dict[str, str]:
    return {"X-Scanner-Token": token} if token else {}


def post_json(base_url: str, path: str, payload: dict, token: str | None = None, timeout: int = 60) -> dict:
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", **auth_headers(token)}
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=body,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def get_capabilities(base_url: str, token: str | None = None) -> dict:
    request = urllib.request.Request(f"{base_url.rstrip('/')}/scanner/capabilities", headers=auth_headers(token))
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def post_scan(base_url: str, payload: dict, token: str | None = None) -> dict:
    return post_json(base_url, "/scanner/scan", payload, token=token, timeout=60)


def post_heartbeat(base_url: str, payload: dict, token: str | None = None) -> dict:
    return post_json(base_url, "/scanner/heartbeat", payload, token=token, timeout=20)


def get_location_state(args) -> dict:
    scanner_id = urllib.parse.quote(args.device_id, safe="")
    request = urllib.request.Request(
        f"{args.server.rstrip('/')}/scanner/location/scanners/{scanner_id}",
        headers=auth_headers(args.token),
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def apply_remote_location(args, state: FileScannerState) -> FileScannerState:
    """Fetch and acknowledge the current server revision; no cached fallback."""
    snapshot = get_location_state(args)
    if not isinstance(snapshot, dict) or snapshot.get("scanner_id") != args.device_id:
        raise ValueError("Incorrect location response")
    location = snapshot.get("location_id")
    name = snapshot.get("location_name")
    revision = snapshot.get("revision")
    if (
        type(location) is not int or location <= 0
        or not isinstance(name, str) or not name.strip()
        or type(revision) is not int or revision <= 0
    ):
        raise ValueError("No selected location")
    # The canonical location replaces only location in the captured scanner state;
    # local mode and quantity remain local. The existing JSON file is never raced
    # against the GPIO controller's writer.
    effective = replace(state, location_id=location, location_name=name)
    scanner_id = urllib.parse.quote(args.device_id, safe="")
    ack = post_json(
        args.server, f"/scanner/location/scanners/{scanner_id}/ack",
        {"revision": revision}, token=args.token, timeout=5,
    )
    if (
        not isinstance(ack, dict)
        or ack.get("scanner_id") != args.device_id
        or ack.get("location_id") != location
        or ack.get("revision") != revision
        or ack.get("acknowledged_revision") != revision
        or ack.get("status") != "ready"
    ):
        raise ValueError("Location was not acknowledged")
    return effective


def capture_local_state(args) -> FileScannerState:
    """Fail closed rather than inferring add/default from a corrupt state file."""
    if args.state_file:
        raw = json.loads(Path(args.state_file).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("mode") not in {"add", "remove", "set"}:
            raise ValueError("Invalid scanner mode")
        if "quantity" not in raw:
            raise ValueError("Missing quantity")
        qty = float(raw["quantity"])
        location = raw.get("location_id")
        if location is not None and (type(location) is not int or location <= 0):
            raise ValueError("Invalid location")
        state = FileScannerState(mode=raw["mode"], quantity=qty, location_id=location, location_name=raw.get("location_name"))
    else:
        state = FileScannerState(mode=args.mode, quantity=args.quantity, location_id=args.location_id)
    if state.mode not in {"add", "remove", "set"}:
        raise ValueError("Invalid scanner mode")
    if not math.isfinite(state.quantity) or state.quantity < 0 or (state.mode != "set" and state.quantity <= 0):
        raise ValueError("Invalid quantity")
    if state.location_id is not None and (type(state.location_id) is not int or state.location_id <= 0):
        raise ValueError("Invalid location")
    return state


def capture_scan_state(args) -> FileScannerState:
    state = capture_local_state(args)
    return apply_remote_location(args, state) if getattr(args, "remote_location", False) else state


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send barcode scans to Grocy Ultimate Lookup.")
    parser.add_argument("--server", default="http://localhost:9290", help="Grocy Ultimate Lookup base URL")
    parser.add_argument("--device-id", default="kitchen-pi", help="Device ID shown in the dashboard")
    parser.add_argument("--token", help="Optional scanner device token sent as X-Scanner-Token")
    parser.add_argument(
        "--input-mode",
        choices=["auto", "stdin", "evdev"],
        default="auto",
        help="Read barcodes from Linux input events when possible, otherwise stdin",
    )
    parser.add_argument(
        "--scanner-device",
        default="auto",
        help="Linux event device path or /dev/input/by-id symlink. Use 'auto' to detect a likely scanner.",
    )
    parser.add_argument(
        "--list-input-devices",
        action="store_true",
        help="Print detected Linux input devices and exit",
    )
    parser.add_argument("--mode", choices=["add", "remove", "set"], default="add", help="Stock operation mode")
    parser.add_argument("--quantity", type=float, default=1, help="Quantity for the stock operation")
    parser.add_argument("--location-id", type=int, help="Optional Grocy location ID")
    parser.add_argument(
        "--state-file",
        help=f"Read mode/quantity/location from this JSON file before each scan, e.g. {DEFAULT_STATE_PATH}",
    )
    parser.add_argument("--outbox-file", help="Enable nonblocking, durable scanning using this SQLite file (requires receipt-capable server)")
    parser.add_argument("--outbox-status", action="store_true", help="Show outbox state and receipts needing review without sending")
    parser.add_argument("--remote-location", action="store_true",
                        help="Require an authenticated, current server location before accepting each new scan (requires outbox and token)")
    parser.add_argument("barcode", nargs="?", help="Barcode to send once; omit for scanner stdin loop")
    return parser.parse_args()


def payload(args: argparse.Namespace, barcode: str) -> dict:
    if args.state_file:
        return payload_from_state(args.device_id, barcode, read_state(args.state_file))
    data = {
        "device_id": args.device_id,
        "barcode": barcode.strip(),
        "mode": args.mode,
        "quantity": args.quantity,
    }
    if args.location_id:
        data["location_id"] = args.location_id
    return data


def heartbeat_payload(args: argparse.Namespace, state: FileScannerState | None = None) -> dict:
    if state is not None or args.state_file:
        state = state if state is not None else read_state(args.state_file)
        data = {
            "device_id": args.device_id,
            "mode": state.mode,
            "quantity": state.quantity,
            "location_id": state.location_id,
            "location_name": state.location_name,
            "version": "device_scanner.py",
        }
    else:
        data = {
            "device_id": args.device_id,
            "mode": args.mode,
            "quantity": args.quantity,
            "location_id": args.location_id,
            "version": "device_scanner.py",
        }
    return {key: value for key, value in data.items() if value is not None}


def print_response(result: dict) -> None:
    marker = "REVIEW" if result.get("needs_review") else "OK"
    print(f"[{marker}] {result.get('message')}")
    print(json.dumps(result, indent=2))


def choose_input_source(args: argparse.Namespace, detected=None) -> str | None:
    if args.input_mode == "stdin":
        return None
    if args.scanner_device and args.scanner_device != "auto":
        return args.scanner_device
    if detected is None:
        detected = detect_scanner_candidate()
    if args.input_mode == "evdev":
        return detected.preferred_path if detected else None
    if args.input_mode == "auto" and detected:
        return detected.preferred_path
    return None


def list_input_devices() -> int:
    devices = discover_input_devices()
    if not devices:
        print("No Linux input devices found.")
        return 0
    for device in devices:
        reasons = ", ".join(device.reasons) if device.reasons else "no scanner hints"
        print(
            f"{device.preferred_path}\n"
            f"  event: {device.event_path}\n"
            f"  name: {device.name}\n"
            f"  ids: {device.vendor_id}:{device.product_id}\n"
            f"  score: {device.score} ({reasons})"
        )
    return 0


def scan_once(args: argparse.Namespace, barcode: str) -> int:
    if not barcode.strip():
        return 0
    try:
        state = read_state(args.state_file) if args.state_file else None
        if args.state_file:
            print(f"Scanning {barcode.strip()} with {state.status()}", file=sys.stderr)
            print("BUSY: sending scan to server; ignore scanner input until Ready is shown.", file=sys.stderr)
        data = payload_from_state(args.device_id, barcode, state) if state else payload(args, barcode)
        # Each physical scan gets a unique receipt; later transport retries must
        # reuse this exact payload, never generate another UUID for the same scan.
        data["request_id"] = str(uuid4())
        print_response(post_scan(args.server, data, token=args.token))
        try:
            post_heartbeat(args.server, heartbeat_payload(args), token=args.token)
        except Exception as exc:
            print(f"Heartbeat failed: {exc}", file=sys.stderr)
        if args.state_file:
            print(f"Ready: {read_state(args.state_file).status()}", file=sys.stderr)
        return 0
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8"), file=sys.stderr)
    except Exception as exc:
        print(f"Scan failed: {exc}", file=sys.stderr)
    return 1


def queue_delivery(args, outbox, report=None):
    return deliver_one(outbox, lambda: get_capabilities(args.server, args.token),
                       lambda data: post_scan(args.server, data, token=args.token),
                       report or (lambda message: print(message, file=sys.stderr, flush=True)))


def queued_scan(args, outbox: ScannerOutbox, barcode: str) -> bool:
    if not barcode.strip():
        return False
    try:
        # Capture the current location before durable enqueue. Delivery/retries
        # never re-read it or rewrite already captured receipts.
        state = capture_scan_state(args)
        data = payload_from_state(args.device_id, barcode, state)
        receipt = outbox.enqueue(data)
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        hint = "check location sync and scan again" if getattr(args, "remote_location", False) else "check disk/state and scan again"
        print(f"NOT QUEUED: {barcode.strip()} ({type(exc).__name__}); {hint}", file=sys.stderr, flush=True)
        return False
    print(f"QUEUED: {data['barcode']} {data['mode'].upper()} x{data['quantity']} @ {data.get('location_id', 'default')} ({receipt})", file=sys.stderr, flush=True)
    return True


def run_queued(args) -> int:
    outbox = ScannerOutbox(args.outbox_file, server=args.server, device_id=args.device_id)
    if args.outbox_status:
        print(json.dumps({"counts": outbox.summary(), "review": outbox.review_receipts()}, indent=2))
        return 0
    if args.barcode:
        if not queued_scan(args, outbox, args.barcode):
            return 1
        # Single-scan invocation persists first and attempts one delivery. The
        # running station/next invocation handles anything still queued.
        return 0 if queue_delivery(args, outbox) == "progress" else 1

    stop = threading.Event()
    wake = threading.Event()

    def deliver_loop():
        last_message = None

        def report(message):
            nonlocal last_message
            if message != last_message or not message.startswith(("WAITING:", "PROCESSING:")):
                print(message, file=sys.stderr, flush=True)
            last_message = message

        while not stop.is_set():
            try:
                outcome = queue_delivery(args, outbox, report)
            except (OSError, sqlite3.Error) as exc:
                report(f"WAITING: local outbox unavailable ({type(exc).__name__}); check disk")
                outcome = "retry"
            if outcome == "progress":
                continue
            if outcome == "blocked":
                return
            # Retrying only the stored UUID never repeats a new stock operation.
            wake.wait(1 if outcome == "idle" else 5)
            wake.clear()

    def heartbeat_loop():
        remote = getattr(args, "remote_location", False)
        last_status = None
        while not stop.is_set():
            try:
                state = capture_scan_state(args) if remote else None
                post_heartbeat(args.server, heartbeat_payload(args, state), token=args.token)
                message = f"Ready: {state.status()}" if state is not None else None
            except Exception:
                message = ("NOT SYNCED: location unavailable; new scans will be refused"
                           if remote else "Heartbeat unavailable; scans can still be queued")
            if message and message != last_status:
                print(message, file=sys.stderr, flush=True)
            last_status = message
            stop.wait(2 if remote else 30)

    worker = threading.Thread(target=deliver_loop, daemon=True)
    heartbeat = threading.Thread(target=heartbeat_loop, daemon=True)
    worker.start()
    heartbeat.start()
    input_device = None
    try:
        detected = detect_scanner_candidate() if args.scanner_device == "auto" else None
        input_device = choose_input_source(args, detected=detected)
        if getattr(args, "remote_location", False):
            print("Waiting for synced location. New scans require server location; queued receipts are preserved.", file=sys.stderr, flush=True)
        else:
            print("Ready. Each scan is saved locally before delivery.", file=sys.stderr, flush=True)
        for barcode in iter_barcode_scans(input_device) if input_device else sys.stdin:
            if queued_scan(args, outbox, barcode):
                wake.set()
    except KeyboardInterrupt:
        print("Stopped. Unsynced receipts remain in the outbox.", file=sys.stderr)
    except OSError as exc:
        print(open_device_error_message(input_device, exc) if input_device else str(exc), file=sys.stderr)
        return 1
    finally:
        stop.set()
        wake.set()
        worker.join(timeout=1)
        heartbeat.join(timeout=1)
    return 0


def main() -> int:
    args = parse_args()
    if args.list_input_devices:
        return list_input_devices()
    if args.outbox_status and not args.outbox_file:
        print("--outbox-status requires --outbox-file", file=sys.stderr)
        return 2
    if args.remote_location and (not args.outbox_file or not args.token):
        print("--remote-location requires --outbox-file and --token", file=sys.stderr)
        return 2
    if args.outbox_file:
        return run_queued(args)
    if args.barcode:
        return scan_once(args, args.barcode)

    detected = detect_scanner_candidate() if args.scanner_device == "auto" else None
    input_device = choose_input_source(args, detected=detected)

    failures = 0
    try:
        post_heartbeat(args.server, heartbeat_payload(args), token=args.token)
    except Exception as exc:
        print(f"Heartbeat failed: {exc}", file=sys.stderr)

    if args.state_file:
        print(f"Ready: {read_state(args.state_file).status()}", file=sys.stderr)
        print("State is reloaded from the state file before each scan.", file=sys.stderr)

    if input_device:
        if detected and args.scanner_device == "auto":
            print(
                f"Using detected scanner device: {detected.name} [{detected.vendor_id}:{detected.product_id}] "
                f"at {input_device}",
                file=sys.stderr,
            )
        else:
            print(f"Using scanner device: {input_device}", file=sys.stderr)
        print("Ready. Waiting for barcode scanner input.", file=sys.stderr)
        try:
            for barcode in iter_barcode_scans(input_device):
                failures += scan_once(args, barcode)
        except OSError as exc:
            print(open_device_error_message(input_device, exc), file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\nStopped.", file=sys.stderr)
        return 1 if failures else 0

    print("Ready. Scan barcode then Enter. Press Ctrl+C to stop.", file=sys.stderr)
    try:
        for barcode in sys.stdin:
            failures += scan_once(args, barcode)
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
