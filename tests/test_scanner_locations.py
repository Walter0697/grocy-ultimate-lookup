"""Selector HTTP integration tests with fake Grocy locations and a local receipt queue."""

from argparse import Namespace
import json
from urllib.error import URLError

from fastapi.testclient import TestClient
import pytest

from app.config import settings
from app.main import app, scanner
from app.grocy import GrocyError
from app import scanner_locations
from scripts import device_scanner
from scripts.scanner_outbox import ScannerOutbox, deliver_one
from scripts.scanner_state import FileScannerState, write_state

SELECTOR = {"X-Selector-Token": "test-selector-only"}
PI = {"X-Scanner-Token": "test-pi-only"}
SELECTOR_STATE = "/scanner/location/selectors/selector-a"
PI_STATE = "/scanner/location/scanners/pi-a"


@pytest.fixture
def fixture(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "scanner_selector_bindings", "selector-a:pi-a,selector-b:pi-b")
    monkeypatch.setattr(settings, "scanner_selector_tokens", "selector-a:test-selector-only,selector-b:test-selector-b")
    monkeypatch.setattr(settings, "scanner_device_tokens", "pi-a:test-pi-only,pi-b:test-pi-b")
    monkeypatch.setattr(settings, "scanner_location_path", str(tmp_path / "locations.sqlite3"))
    locations = [{"id": "3", "name": "Pantry"}, {"id": "4", "name": "Fridge"}]

    async def fake_objects(entity):
        assert entity == "locations"  # no mutation or other entity
        return list(locations)

    monkeypatch.setattr(scanner.grocy, "get_objects", fake_objects)
    with TestClient(app) as client:
        yield client, locations


def choose(client, location_id, expected_revision=0):
    return client.post(
        "/scanner/location", headers=SELECTOR,
        json={"selector_id": "selector-a", "location_id": location_id, "expected_revision": expected_revision},
    )


def test_strict_auth_and_selector_scope(fixture, monkeypatch):
    client, _ = fixture
    assert client.get(SELECTOR_STATE).status_code == 401
    assert client.get(SELECTOR_STATE, headers=PI).status_code == 401
    assert client.get(SELECTOR_STATE, headers={"X-Selector-Token": "wrong"}).status_code == 403
    assert client.get("/scanner/location/selectors/selector-b", headers=SELECTOR).status_code == 403
    assert client.get("/scanner/location/selectors/unknown", headers=SELECTOR).status_code == 403
    assert client.get(PI_STATE, headers=SELECTOR).status_code == 401
    assert client.get("/scanner/location/scanners/pi-b", headers=PI).status_code == 403
    assert client.post(PI_STATE + "/ack", headers=SELECTOR, json={"revision": 1}).status_code == 401
    # Never fall back to the legacy unauthenticated scanner behavior.
    monkeypatch.setattr(settings, "scanner_device_tokens", "")
    assert client.get(SELECTOR_STATE, headers=SELECTOR).status_code == 403


def test_shared_device_tokens_fail_closed(fixture, monkeypatch):
    client, _ = fixture
    monkeypatch.setattr(settings, "scanner_selector_tokens", "selector-a:test-selector-only,selector-b:test-selector-only")
    assert client.get(SELECTOR_STATE, headers=SELECTOR).status_code == 403
    monkeypatch.setattr(settings, "scanner_selector_tokens", "selector-a:test-pi-only,selector-b:test-selector-b")
    assert client.get(SELECTOR_STATE, headers={"X-Selector-Token": "test-pi-only"}).status_code == 403
    assert client.get(PI_STATE, headers=PI).status_code == 403
    monkeypatch.setattr(settings, "scanner_selector_tokens", "selector-a:test-selector-only,selector-b:test-selector-b")
    monkeypatch.setattr(settings, "scanner_device_tokens", "pi-a:test-pi-only,pi-b:test-pi-only")
    assert client.get(PI_STATE, headers=PI).status_code == 403
    assert choose(client, 3).status_code == 403


def test_malformed_or_duplicate_pair_config_fails_closed(fixture, monkeypatch):
    client, _ = fixture
    monkeypatch.setattr(settings, "scanner_selector_bindings", "selector-a:pi-a,selector-a:pi-b")
    assert choose(client, 3).status_code == 403
    monkeypatch.setattr(settings, "scanner_selector_bindings", "selector-a:pi-a")
    monkeypatch.setattr(settings, "scanner_selector_tokens", "selector-a:test-selector-only,malformed")
    assert choose(client, 3).status_code == 403
    monkeypatch.setattr(settings, "scanner_selector_tokens", "selector-a:test-selector-only")
    monkeypatch.setattr(settings, "scanner_device_tokens", "pi-a:test-pi-only,pi-a:other")
    assert client.get(PI_STATE, headers=PI).status_code == 403
    assert choose(client, 3).status_code == 403


def test_selection_validates_location_and_compare_and_swap(fixture):
    client, _ = fixture
    r = client.get(SELECTOR_STATE, headers=SELECTOR)
    assert r.headers["cache-control"] == "no-store"
    assert r.json()["revision"] == 0
    assert r.json()["status"] == "unselected"
    assert client.get(SELECTOR_STATE + "/locations", headers=SELECTOR).json() == [
        {"id": 3, "name": "Pantry"}, {"id": 4, "name": "Fridge"}
    ]
    assert choose(client, 999).status_code == 404
    assert choose(client, True).status_code == 422
    assert choose(client, "3").status_code == 422
    assert client.post("/scanner/location", headers=SELECTOR, json={
        "selector_id": "selector-a", "scanner_id": "pi-b", "location_id": 3, "expected_revision": 0
    }).status_code == 422
    selected = choose(client, 3).json()
    assert selected["scanner_id"] == "pi-a"
    assert selected["location_name"] == "Pantry"
    assert selected["status"] == "pending"
    assert selected["revision"] == 1
    assert choose(client, 4).status_code == 409
    assert client.get("/scanner/location/scanners/pi-b", headers={"X-Scanner-Token": "test-pi-b"}).json()["status"] == "unselected"
    assert client.get(PI_STATE, headers=PI).json()["location_id"] == 3


def test_acknowledgements_expire_and_never_survive_location_change(fixture, monkeypatch):
    client, locations = fixture
    assert choose(client, 3).status_code == 200
    assert client.post(PI_STATE + "/ack", headers=PI, json={"revision": 2}).status_code == 409
    assert client.post(PI_STATE + "/ack", headers=PI, json={"revision": 1}).json()["status"] == "ready"
    status = client.get(SELECTOR_STATE, headers=SELECTOR).json()
    assert status["acknowledged_revision"] == 1
    assert status["status"] == "ready"

    real_time = scanner_locations.time.time
    timestamp = status["acknowledged_at"]
    monkeypatch.setattr(scanner_locations.time, "time", lambda: timestamp + scanner_locations.ACK_FRESH_SECONDS + 1)
    assert client.get(SELECTOR_STATE, headers=SELECTOR).json()["status"] == "pending"
    monkeypatch.setattr(scanner_locations.time, "time", real_time)

    assert choose(client, 4, 1).json()["status"] == "pending"
    assert client.post(PI_STATE + "/ack", headers=PI, json={"revision": 1}).status_code == 409
    assert client.post(PI_STATE + "/ack", headers=PI, json={"revision": 2}).json()["status"] == "ready"
    locations.pop()
    assert client.get(PI_STATE, headers=PI).status_code == 409
    assert client.get(SELECTOR_STATE, headers=SELECTOR).status_code == 409


def test_grocy_location_read_failure_does_not_modify_selection(fixture, monkeypatch):
    client, _ = fixture
    assert choose(client, 3).status_code == 200

    async def unavailable(entity):
        raise GrocyError("failed to read locations")

    monkeypatch.setattr(scanner.grocy, "get_objects", unavailable)
    assert choose(client, 4, 1).status_code == 502
    # Inspect the durable register, without relying on the network.
    assert scanner_locations.ScannerLocationStore(settings.scanner_location_path).get("pi-a").location_id == 3
    assert client.get(PI_STATE, headers=PI).status_code == 502


def test_real_queue_captures_new_location_and_preserves_old_receipt(fixture, monkeypatch, tmp_path):
    client, _ = fixture
    assert choose(client, 3).status_code == 200
    state_file = tmp_path / "local-scanner.json"
    write_state(state_file, FileScannerState(mode="remove", quantity=2, location_id=99, location_name="Old local"))
    args = Namespace(
        server="http://testserver", device_id="pi-a", token="test-pi-only", remote_location=True,
        state_file=str(state_file), mode="add", quantity=1, location_id=None,
    )
    outbox = ScannerOutbox(tmp_path / "receipts.sqlite", server=args.server, device_id=args.device_id)

    # Use real API handlers and SQLite store; fake only transport and Grocy location reads.
    def get_state(args):
        response = client.get(PI_STATE, headers=PI)
        response.raise_for_status()
        return response.json()

    def post_json(server, path, data, token=None, timeout=60):
        response = client.post(path, json=data, headers={"X-Scanner-Token": token})
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(device_scanner, "get_location_state", get_state)
    monkeypatch.setattr(device_scanner, "post_json", post_json)
    assert device_scanner.queued_scan(args, outbox, "123456")
    assert client.get(SELECTOR_STATE, headers=SELECTOR).json()["status"] == "ready"
    assert choose(client, 4, 1).json()["status"] == "pending"
    assert device_scanner.queued_scan(args, outbox, "234567")
    assert client.get(SELECTOR_STATE, headers=SELECTOR).json()["status"] == "ready"

    # A disconnected selector-enabled Pi refuses new scans; existing durable
    # queued operations can still be delivered/retried from captured records.
    def offline(args):
        raise URLError("network disconnected")

    monkeypatch.setattr(device_scanner, "get_location_state", offline)
    assert not device_scanner.queued_scan(args, outbox, "345678")
    assert outbox.summary() == {"queued": 2}
    delivered = []

    def fake_stock_delivery(data):
        delivered.append(data)
        return {"request_id": data["request_id"], "event_id": data["request_id"], "status": "applied"}

    for _ in range(2):
        assert deliver_one(outbox, lambda: {"receipt_protocol": "device-scan-v1"}, fake_stock_delivery) == "progress"
    assert [(x["barcode"], x["location_id"], x["mode"], x["quantity"]) for x in delivered] == [
        ("123456", 3, "remove", 2), ("234567", 4, "remove", 2)
    ]
    assert json.loads(state_file.read_text())["location_id"] == 99  # not clobbered
    assert outbox.summary() == {"applied": 2}


def test_stale_ack_blocks_queue(monkeypatch, tmp_path):
    args = Namespace(
        server="http://testserver", device_id="pi-a", token="test-pi-only", remote_location=True,
        state_file=None, mode="add", quantity=1, location_id=None,
    )
    outbox = ScannerOutbox(tmp_path / "receipts.sqlite", server=args.server, device_id=args.device_id)
    monkeypatch.setattr(device_scanner, "get_location_state", lambda args: {
        "scanner_id": "pi-a", "location_id": 3, "location_name": "Pantry", "revision": 1,
    })
    monkeypatch.setattr(device_scanner, "post_json", lambda *a, **kw: {
        "scanner_id": "pi-a", "location_id": 4, "revision": 2, "acknowledged_revision": 2, "status": "ready",
    })
    assert not device_scanner.queued_scan(args, outbox, "123456")
    assert outbox.summary() == {}
