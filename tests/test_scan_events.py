import sqlite3

from app.models import ScanEventRequest
from app.scan_events import ScanEventStore


def test_store_persists_scan_location(tmp_path) -> None:
    store = ScanEventStore(str(tmp_path / "events.sqlite3"))
    event, created = store.create(
        ScanEventRequest(
            event_id="event-1",
            device_id="kitchen-pi",
            barcode="123",
            mode="add",
            quantity=2,
            location_id=7,
        )
    )

    assert created is True
    assert event["location_id"] == 7


def test_store_deletes_scan_event(tmp_path) -> None:
    store = ScanEventStore(str(tmp_path / "events.sqlite3"))
    store.create(
        ScanEventRequest(
            event_id="event-1",
            device_id="kitchen-pi",
            barcode="123",
            mode="add",
            quantity=2,
        )
    )

    assert store.delete("event-1") is True
    assert store.get("event-1") is None
    assert store.delete("event-1") is False


def test_store_migrates_existing_database_with_location_column(tmp_path) -> None:
    path = tmp_path / "events.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            """
            CREATE TABLE scan_events (
                event_id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL,
                barcode TEXT NOT NULL,
                mode TEXT NOT NULL,
                quantity REAL NOT NULL,
                status TEXT NOT NULL,
                product_id INTEGER,
                product_name TEXT,
                image_url TEXT,
                stock_before REAL,
                stock_after REAL,
                lookup_payload TEXT,
                error TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

    ScanEventStore(str(path))

    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(scan_events)")}
    assert "location_id" in columns


def test_dashboard_page_applies_filter_pagination_and_counts(tmp_path) -> None:
    store = ScanEventStore(str(tmp_path / "events.sqlite3"))
    for event_id, status, review_kind in (
        ("event-1", "applied", None),
        ("event-2", "failed", None),
        ("event-3", "pending", "catalog_image"),
        ("event-4", "applied", "catalog_image"),
        ("event-5", "dismissed", None),
    ):
        store.create(
            ScanEventRequest(
                event_id=event_id,
                device_id="kitchen-pi",
                barcode=event_id,
                mode="add",
                quantity=1,
            )
        )
        store.update(event_id, status=status, review_kind=review_kind)

    page = store.dashboard_page(event_filter="review", limit=1, offset=0)

    assert page.total == 2
    assert page.limit == 1
    assert page.offset == 0
    assert len(page.items) == 1
    assert page.items[0]["event_id"] in {"event-2", "event-3"}
    assert page.counts == {"all": 3, "review": 2, "applied": 1, "failed": 1}


def test_concurrent_receipt_claim_creates_once(tmp_path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    store = ScanEventStore(str(tmp_path / "events.sqlite3"))
    event = ScanEventRequest(event_id="shared-event", device_id="scanner", barcode="0123", mode="add", quantity=1)
    barrier = Barrier(8)

    def claim(_):
        barrier.wait(timeout=5)
        return store.create(event)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, range(8)))
    assert sum(created for _, created in results) == 1
    assert all(row["event_id"] == "shared-event" for row, _ in results)
    assert len(store.list()) == 1
