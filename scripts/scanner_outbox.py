"""Durable, ordered device receipts. No Grocy credentials or product data cache."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from uuid import uuid4

RECEIPT_PROTOCOL = "device-scan-v1"
TERMINAL = {"applied", "pending", "researching", "failed", "dismissed"}


class ScannerOutbox:
    def __init__(self, path: str | Path, *, server: str, device_id: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        # The outbox is bound to one destination/device, not a movable stock queue.
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS identity (id INTEGER PRIMARY KEY CHECK(id=1), server TEXT NOT NULL, device_id TEXT NOT NULL)")
            db.execute("INSERT INTO identity VALUES (1, ?, ?) ON CONFLICT DO NOTHING", (server.rstrip('/'), device_id))
            row = db.execute("SELECT server, device_id FROM identity WHERE id=1").fetchone()
            if tuple(row) != (server.rstrip('/'), device_id):
                raise ValueError("Outbox belongs to a different server or scanner device")
            db.execute("""CREATE TABLE IF NOT EXISTS receipt (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT NOT NULL UNIQUE,
                payload TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'queued',
                result TEXT,
                error TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
        self.device_id = device_id

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def enqueue(self, payload: dict) -> str:
        if payload.get("device_id") != self.device_id:
            raise ValueError("Scan belongs to a different device")
        request_id = str(uuid4())
        captured = {**payload, "request_id": request_id}
        with self._connect() as db:
            db.execute("INSERT INTO receipt (request_id, payload) VALUES (?, ?)", (request_id, json.dumps(captured, allow_nan=False)))
        return request_id

    def next_receipt(self):
        with self._connect() as db:
            row = db.execute("SELECT * FROM receipt WHERE state IN ('queued','blocked') ORDER BY sequence LIMIT 1").fetchone()
        return dict(row) if row is not None else None

    def update(self, request_id: str, *, state: str, result: dict | None = None, error: str | None = None) -> None:
        with self._connect() as db:
            db.execute("UPDATE receipt SET state=?, result=?, error=? WHERE request_id=? AND state='queued'",
                       (state, json.dumps(result) if result is not None else None, error, request_id))

    def summary(self) -> dict[str, int]:
        with self._connect() as db:
            return {row['state']: row['count'] for row in db.execute("SELECT state, COUNT(*) AS count FROM receipt GROUP BY state")}

    def review_receipts(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT request_id, payload, state, result, error, created_at FROM receipt WHERE state IN ('review','blocked') ORDER BY sequence").fetchall()
        return [dict(row) for row in rows]


def deliver_one(outbox: ScannerOutbox, capability: Callable[[], dict], send: Callable[[dict], dict], report: Callable[[str], None] = print) -> str:
    """Deliver the first receipt, never skip a delayed/unknown earlier write.

    Returns idle/progress/retry/blocked. Terminal research and failed operations
    remain visible for reconciliation, not automatic stock mutation retries.
    """
    receipt = outbox.next_receipt()
    if receipt is None:
        return "idle"
    if receipt['state'] == 'blocked':
        report("OUTBOX BLOCKED: inspect the original receipt before further delivery")
        return "blocked"
    request_id = receipt['request_id']
    payload = json.loads(receipt['payload'])
    # Check every delivery (including retries), so older servers that ignore
    # request_id do not receive an outbox operation after a downgrade.
    try:
        protocol = capability().get('receipt_protocol')
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        outbox.update(request_id, state='queued', error=f'{type(exc).__name__}; server capabilities unavailable')
        report('WAITING: server receipt protocol unavailable; scan safely queued')
        return 'retry'
    if protocol != RECEIPT_PROTOCOL:
        outbox.update(request_id, state='queued', error='Server does not support receipt replay')
        report("WAITING: upgrade the lookup server to the receipt protocol; scan is safely queued")
        return 'retry'
    try:
        response = send(payload)
    except HTTPError as exc:
        if exc.code in {400, 409, 422}:
            outbox.update(request_id, state='review', error=f'HTTP {exc.code}; review original scan')
            report(f"REVIEW: {payload['barcode']} HTTP {exc.code}; no automatic re-scan")
            return 'progress'
        outbox.update(request_id, state='queued', error=f'HTTP {exc.code}; delivery pending')
        report(f"WAITING: server HTTP {exc.code}; receipt retained")
        return 'retry'
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        outbox.update(request_id, state='queued', error=f'{type(exc).__name__}; delivery pending')
        report(f"WAITING: {payload['barcode']} retained for same-receipt retry")
        return 'retry'

    # No receipt echo means we cannot trust whether this was an old server or
    # ambiguous upstream response. Fail closed without sending again.
    if not isinstance(response, dict) or response.get('request_id') != request_id or not response.get('event_id'):
        outbox.update(request_id, state='blocked', error='Server did not acknowledge the original receipt ID')
        report('OUTBOX BLOCKED: no matching receipt acknowledgment; reconcile stock before replay')
        return 'blocked'
    status = response.get('status')
    if status == 'processing':
        outbox.update(request_id, state='queued', result=response, error='Original scan processing')
        report(f"PROCESSING: {payload['barcode']}; waiting for the original receipt")
        return 'retry'
    if status not in TERMINAL:
        outbox.update(request_id, state='blocked', error='Unknown receipt status')
        report('OUTBOX BLOCKED: unexpected receipt status, verify server')
        return 'blocked'
    state = 'applied' if status == 'applied' else 'dismissed' if status == 'dismissed' else 'review'
    outbox.update(request_id, state=state, result=response)
    label = 'OK' if state == 'applied' else state.upper()
    report(f"{label}: {response.get('message') or payload['barcode']}")
    return 'progress'
