from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.models import ScanEventListResponse, ScanEventRequest


DEVICE_RECEIPT_PREFIX = "device-scan-v1-"


class ScanEventStore:
    DASHBOARD_FILTERS = ("all", "review", "applied", "failed")

    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def _init(self) -> None:
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS scan_events (
                    event_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    barcode TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    location_id INTEGER,
                    status TEXT NOT NULL,
                    product_id INTEGER,
                    product_name TEXT,
                    image_url TEXT,
                    stock_before REAL,
                    stock_after REAL,
                    lookup_payload TEXT,
                    error TEXT,
                    review_kind TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            columns = {row["name"] for row in db.execute("PRAGMA table_info(scan_events)")}
            if "location_id" not in columns:
                db.execute("ALTER TABLE scan_events ADD COLUMN location_id INTEGER")
            if "review_kind" not in columns:
                db.execute("ALTER TABLE scan_events ADD COLUMN review_kind TEXT")

    def create(self, event: ScanEventRequest) -> tuple[dict, bool]:
        # Claim an event in a single SQLite statement, even with concurrent workers.
        with self._connect() as db:
            cursor = db.execute(
                """
                INSERT INTO scan_events (event_id, device_id, barcode, mode, quantity, location_id, status)
                VALUES (?, ?, ?, ?, ?, ?, 'processing')
                ON CONFLICT(event_id) DO NOTHING
                """,
                (event.event_id, event.device_id, event.barcode, event.mode, event.quantity, event.location_id),
            )
            row = db.execute("SELECT * FROM scan_events WHERE event_id = ?", (event.event_id,)).fetchone()
            assert row is not None
            return self._row(row), cursor.rowcount == 1

    def get(self, event_id: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM scan_events WHERE event_id = ?", (event_id,)).fetchone()
        return self._row(row) if row else None

    def get_open_review(self, *, product_id: int, review_kind: str) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                """
                SELECT *
                FROM scan_events
                WHERE product_id = ?
                  AND review_kind = ?
                  AND status IN ('pending', 'researching', 'failed', 'processing')
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 1
                """,
                (product_id, review_kind),
            ).fetchone()
        return self._row(row) if row else None

    def get_open_review_by_barcode(self, *, barcode: str, review_kind: str) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                """
                SELECT *
                FROM scan_events
                WHERE barcode = ?
                  AND review_kind = ?
                  AND status IN ('pending', 'researching', 'failed', 'processing')
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 1
                """,
                (barcode, review_kind),
            ).fetchone()
        return self._row(row) if row else None

    def get_catalog_photo_review(self, *, barcode: str, variant_id: str) -> dict | None:
        # Find a specific variant's pending or ready photo, not another variant's.
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM scan_events WHERE barcode = ? AND review_kind = 'catalog_image' "
                "AND status IN ('pending', 'researching', 'failed', 'processing', 'dismissed') "
                "ORDER BY updated_at DESC, created_at DESC",
                (barcode,),
            ).fetchall()
        for row in rows:
            event = self._row(row)
            payload = event.get("lookup_payload") or {}
            if not isinstance(payload, dict) or payload.get("variant_id") != variant_id:
                continue
            if event["status"] != "dismissed" or (payload.get("catalog_image_ready") and event.get("image_url")):
                return event
        return None

    def create_review_event(
        self,
        *,
        event_id: str,
        device_id: str,
        barcode: str,
        location_id: int | None,
        product_id: int | None,
        product_name: str | None,
        image_url: str | None,
        review_kind: str,
        lookup_payload: dict | None = None,
    ) -> dict:
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO scan_events (
                    event_id,
                    device_id,
                    barcode,
                    mode,
                    quantity,
                    location_id,
                    status,
                    product_id,
                    product_name,
                    image_url,
                    lookup_payload,
                    review_kind
                )
                VALUES (?, ?, ?, 'set', 0, ?, 'pending', ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    device_id,
                    barcode,
                    location_id,
                    product_id,
                    product_name,
                    image_url,
                    json.dumps(lookup_payload) if lookup_payload is not None else None,
                    review_kind,
                ),
            )
        created = self.get(event_id)
        if created is None:
            raise RuntimeError("Review event disappeared")
        return created

    def list(self, status: str | None = None, limit: int = 100) -> list[dict]:
        query = "SELECT * FROM scan_events"
        args: list[Any] = []
        if status:
            query += " WHERE status = ?"
            args.append(status)
        query += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self._connect() as db:
            rows = db.execute(query, args).fetchall()
        return [self._row(row) for row in rows]

    def list_page(self, *, status: str | None = None, limit: int = 100, offset: int = 0) -> ScanEventListResponse:
        query = "FROM scan_events"
        args: list[Any] = []
        if status:
            query += " WHERE status = ?"
            args.append(status)
        with self._connect() as db:
            total = int(db.execute(f"SELECT COUNT(*) {query}", args).fetchone()[0])
            rows = db.execute(
                f"SELECT * {query} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        return ScanEventListResponse(
            items=[self._row(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
            counts={"all": total},
        )

    def dashboard_page(self, *, event_filter: str = "all", limit: int = 100, offset: int = 0) -> ScanEventListResponse:
        if event_filter not in self.DASHBOARD_FILTERS:
            raise ValueError(f"Unsupported dashboard filter: {event_filter}")
        where, args = self._dashboard_where(event_filter)
        count_queries = {
            f"{name}_count": self._dashboard_count(name)
            for name in self.DASHBOARD_FILTERS
        }
        with self._connect() as db:
            total = int(db.execute(f"SELECT COUNT(*) FROM scan_events WHERE {where}", args).fetchone()[0])
            rows = db.execute(
                f"SELECT * FROM scan_events WHERE {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
            counts_row = db.execute(
                "SELECT "
                + ", ".join(f"{query} AS {name}" for name, query in count_queries.items())
                + " FROM scan_events"
            ).fetchone()
        counts = {name: int(counts_row[f"{name}_count"] or 0) for name in self.DASHBOARD_FILTERS}
        return ScanEventListResponse(
            items=[self._row(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
            filter=event_filter,
            counts=counts,
        )

    def update(self, event_id: str, **values) -> dict:
        allowed = {
            "status",
            "product_id",
            "product_name",
            "image_url",
            "stock_before",
            "stock_after",
            "lookup_payload",
            "error",
            "review_kind",
        }
        updates = {key: value for key, value in values.items() if key in allowed}
        if "lookup_payload" in updates and not isinstance(updates["lookup_payload"], str):
            updates["lookup_payload"] = json.dumps(updates["lookup_payload"])
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._connect() as db:
            db.execute(
                f"UPDATE scan_events SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE event_id = ?",
                [*updates.values(), event_id],
            )
        result = self.get(event_id)
        if result is None:
            raise RuntimeError("Scan event disappeared")
        return result

    def backfill_product_snapshot(
        self,
        *,
        product_id: int,
        barcode: str,
        product_name: str | None,
        image_url: str | None,
    ) -> int:
        with self._connect() as db:
            cursor = db.execute(
                """
                UPDATE scan_events
                SET product_name = ?, image_url = ?, updated_at = CURRENT_TIMESTAMP
                WHERE status = 'applied'
                  AND (
                    product_id = ?
                    OR (product_id IS NULL AND barcode = ?)
                  )
                """,
                (product_name, image_url, product_id, barcode),
            )
        return int(cursor.rowcount or 0)

    def delete(self, event_id: str) -> bool:
        with self._connect() as db:
            if event_id.startswith(DEVICE_RECEIPT_PREFIX):
                # Dismiss a device receipt in the UI, but keep its idempotency key.
                # A delayed network replay must never recreate an already handled scan.
                cursor = db.execute(
                    "UPDATE scan_events SET status = 'dismissed', updated_at = CURRENT_TIMESTAMP "
                    "WHERE event_id = ? AND status NOT IN ('processing', 'dismissed')",
                    (event_id,),
                )
            else:
                cursor = db.execute("DELETE FROM scan_events WHERE event_id = ?", (event_id,))
        return cursor.rowcount > 0

    def _row(self, row: sqlite3.Row) -> dict:
        result = dict(row)
        result["lookup_payload"] = json.loads(result["lookup_payload"]) if result["lookup_payload"] else None
        return result

    def _dashboard_where(self, event_filter: str) -> tuple[str, list[Any]]:
        dashboard_visible = (
            "status != ?"
            " AND NOT (COALESCE(review_kind, '') = ? AND status NOT IN (?, ?, ?))"
        )
        args: list[Any] = ["dismissed", "catalog_image", "pending", "researching", "failed"]
        if event_filter == "review":
            return f"{dashboard_visible} AND status IN (?, ?, ?)", [*args, "pending", "researching", "failed"]
        if event_filter == "applied":
            return f"{dashboard_visible} AND status = ?", [*args, "applied"]
        if event_filter == "failed":
            return f"{dashboard_visible} AND status = ?", [*args, "failed"]
        return dashboard_visible, args

    def _dashboard_count(self, event_filter: str) -> str:
        where, args = self._dashboard_where(event_filter)
        replacements = []
        for value in args:
            escaped = str(value).replace("'", "''")
            replacements.append(f"'{escaped}'")
        for value in replacements:
            where = where.replace("?", value, 1)
        return f"SUM(CASE WHEN {where} THEN 1 ELSE 0 END)"
