"""Authenticated, revisioned location handoff between a selector and its Pi scanner.

The location register is separate from the heartbeat registry and from stock.
A scanner snapshots the current register before accepting a new barcode.
"""

from __future__ import annotations

from contextlib import closing
import hmac
from pathlib import Path
import sqlite3
import time
from typing import Awaitable, Callable, Literal

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.grocy import GrocyError

ACK_FRESH_SECONDS = 10
ID_MAX = 120


class LocationChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selector_id: str = Field(min_length=1, max_length=ID_MAX)
    location_id: int = Field(strict=True, gt=0)
    expected_revision: int = Field(strict=True, ge=0)


class LocationAck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(strict=True, gt=0)


class LocationOption(BaseModel):
    id: int
    name: str


class LocationState(BaseModel):
    scanner_id: str
    location_id: int | None = None
    location_name: str | None = None
    revision: int = 0
    status: Literal["unselected", "pending", "ready"] = "unselected"
    acknowledged_revision: int | None = None
    acknowledged_at: float | None = None


class RevisionConflict(Exception):
    pass


class ScannerLocationStore:
    """A durable revision register. Changing a selection clears its acknowledgement."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute(
            """CREATE TABLE IF NOT EXISTS scanner_location (
                scanner_id TEXT PRIMARY KEY,
                location_id INTEGER NOT NULL,
                location_name TEXT NOT NULL,
                revision INTEGER NOT NULL,
                acknowledged_at REAL
            )"""
        )
        connection.commit()
        return connection

    @staticmethod
    def _state(scanner_id: str, row: sqlite3.Row | None) -> LocationState:
        if row is None:
            return LocationState(scanner_id=scanner_id)
        ack = row["acknowledged_at"]
        fresh = ack is not None and 0 <= time.time() - ack <= ACK_FRESH_SECONDS
        return LocationState(
            scanner_id=scanner_id,
            location_id=row["location_id"],
            location_name=row["location_name"],
            revision=row["revision"],
            status="ready" if fresh else "pending",
            acknowledged_revision=row["revision"] if ack is not None else None,
            acknowledged_at=ack,
        )

    def get(self, scanner_id: str) -> LocationState:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM scanner_location WHERE scanner_id=?", (scanner_id,)).fetchone()
            return self._state(scanner_id, row)

    def select(self, scanner_id: str, choice: LocationOption, expected_revision: int) -> LocationState:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM scanner_location WHERE scanner_id=?", (scanner_id,)).fetchone()
            current = self._state(scanner_id, row)
            if expected_revision != current.revision:
                raise RevisionConflict("Location revision changed; get current selection before retrying")
            if current.location_id == choice.id and current.location_name == choice.name:
                return current
            db.execute(
                """INSERT INTO scanner_location
                    (scanner_id, location_id, location_name, revision, acknowledged_at)
                    VALUES (?, ?, ?, ?, NULL)
                    ON CONFLICT(scanner_id) DO UPDATE SET
                    location_id=excluded.location_id, location_name=excluded.location_name,
                    revision=excluded.revision, acknowledged_at=NULL""",
                (scanner_id, choice.id, choice.name, current.revision + 1),
            )
            row = db.execute("SELECT * FROM scanner_location WHERE scanner_id=?", (scanner_id,)).fetchone()
            return self._state(scanner_id, row)

    def acknowledge(self, scanner_id: str, revision: int) -> LocationState:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                "UPDATE scanner_location SET acknowledged_at=? WHERE scanner_id=? AND revision=?",
                (time.time(), scanner_id, revision),
            )
            if updated.rowcount != 1:
                raise RevisionConflict("Location revision changed; get current selection before acknowledging")
            row = db.execute("SELECT * FROM scanner_location WHERE scanner_id=?", (scanner_id,)).fetchone()
            return self._state(scanner_id, row)


def _require_token(expected: str | None, supplied: str | None) -> None:
    # Unlike the legacy scanner routes, selector routes are never unauthenticated.
    if not expected:
        raise HTTPException(status_code=403, detail="Location device is not configured")
    if not supplied:
        raise HTTPException(status_code=401, detail="Location device token is required")
    if not hmac.compare_digest(expected.encode(), supplied.encode()):
        raise HTTPException(status_code=403, detail="Invalid location device token")


def _strict_pairs(value: str) -> dict[str, str]:
    """Fail closed on malformed or duplicate config IDs in this new API."""
    if not value.strip():
        return {}
    pairs: dict[str, str] = {}
    for item in value.split(","):
        key, sep, target = item.partition(":")
        key, target = key.strip(), target.strip()
        if not sep or not key or not target or key in pairs:
            return {}
        pairs[key] = target
    return pairs


def _configured_pi_token(scanner_id: str) -> str | None:
    tokens = _strict_pairs(settings.scanner_device_tokens)
    expected = tokens.get(scanner_id)
    # Duplicate keys undermine per-device scope. Treat the route as
    # unconfigured until each participating device has its own token.
    selector_tokens = _strict_pairs(settings.scanner_selector_tokens)
    if (
        expected and selector_tokens
        and list(tokens.values()).count(expected) == 1
        and expected not in selector_tokens.values()
    ):
        return expected
    return None


def _selector_target(selector_id: str, token: str | None) -> str:
    target = _strict_pairs(settings.scanner_selector_bindings).get(selector_id)
    if not target or target == selector_id or not _configured_pi_token(target):
        raise HTTPException(status_code=403, detail="Location selector is not bound to a protected scanner")
    tokens = _strict_pairs(settings.scanner_selector_tokens)
    expected = tokens.get(selector_id)
    if expected and (
        list(tokens.values()).count(expected) != 1
        or expected in _strict_pairs(settings.scanner_device_tokens).values()
    ):
        raise HTTPException(status_code=403, detail="Selector must have a separate token")
    _require_token(expected, token)
    return target


def _require_mapped_scanner(scanner_id: str, token: str | None) -> None:
    if scanner_id not in _strict_pairs(settings.scanner_selector_bindings).values():
        raise HTTPException(status_code=403, detail="Scanner is not configured for location selection")
    _require_token(_configured_pi_token(scanner_id), token)


def _store() -> ScannerLocationStore:
    return ScannerLocationStore(settings.scanner_location_path)


def _no_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def build_scanner_location_router(get_locations: Callable[[], Awaitable[list[dict]]]) -> APIRouter:
    router = APIRouter(prefix="/scanner/location", tags=["scanner location"])

    async def available_locations() -> list[LocationOption]:
        try:
            rows = await get_locations()
        except GrocyError:
            raise HTTPException(status_code=502, detail="Could not read locations from Grocy")
        result = []
        for row in rows:
            try:
                location_id = int(row["id"])
                name = str(row["name"]).strip()
                if location_id <= 0 or not name or isinstance(row["id"], bool) or row["name"] is None:
                    continue
                result.append(LocationOption(id=location_id, name=name))
            except (KeyError, TypeError, ValueError):
                continue
        return result

    @router.get("/selectors/{selector_id}/locations", response_model=list[LocationOption])
    async def selector_locations(selector_id: str, response: Response, x_selector_token: str | None = Header(None)):
        _selector_target(selector_id, x_selector_token)
        _no_cache(response)
        return await available_locations()

    @router.get("/selectors/{selector_id}", response_model=LocationState)
    async def selector_state(selector_id: str, response: Response, x_selector_token: str | None = Header(None)):
        scanner_id = _selector_target(selector_id, x_selector_token)
        _no_cache(response)
        state = _store().get(scanner_id)
        if state.location_id is not None:
            if not any(item.id == state.location_id for item in await available_locations()):
                raise HTTPException(status_code=409, detail="Selected Grocy location no longer exists")
        return state

    @router.post("", response_model=LocationState)
    async def select_location(choice: LocationChoice, response: Response, x_selector_token: str | None = Header(None)):
        scanner_id = _selector_target(choice.selector_id, x_selector_token)
        _no_cache(response)
        location = next((item for item in await available_locations() if item.id == choice.location_id), None)
        if not location:
            raise HTTPException(status_code=404, detail="Unknown Grocy location")
        try:
            return _store().select(scanner_id, location, choice.expected_revision)
        except RevisionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/scanners/{scanner_id}", response_model=LocationState)
    async def scanner_state(scanner_id: str, response: Response, x_scanner_token: str | None = Header(None)):
        _require_mapped_scanner(scanner_id, x_scanner_token)
        _no_cache(response)
        state = _store().get(scanner_id)
        # Refuse a deleted shelf; don't silently permit a stale selection.
        if state.location_id is not None:
            if not any(item.id == state.location_id for item in await available_locations()):
                raise HTTPException(status_code=409, detail="Selected Grocy location no longer exists")
        return state

    @router.post("/scanners/{scanner_id}/ack", response_model=LocationState)
    async def acknowledge(scanner_id: str, ack: LocationAck, response: Response, x_scanner_token: str | None = Header(None)):
        _require_mapped_scanner(scanner_id, x_scanner_token)
        _no_cache(response)
        try:
            return _store().acknowledge(scanner_id, ack.revision)
        except RevisionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router
