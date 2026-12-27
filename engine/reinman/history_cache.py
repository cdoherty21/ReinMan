"""Private D1 read-through cache of immutable-by-revision historical query results.

No model output, live odds, today/yesterday card, or news is cached. Source table
triggers invalidate the relevant manifest atomically even for retroactive corrections.
Cache data is derived, bounded, and disposable; never use a stale or partial payload.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import uuid
import zlib

from .db import D1Database, Database

log = logging.getLogger("reinman.history_cache")
FORMAT = 1
CHUNK = 64_000
MAX_ENCODED = 4_000_000  # per kind; three kinds = at most ~12 MB
MAX_RAW = 100_000_000
CACHE_DB_CEILING = 450_000_000  # reserve at least 50 MB of the 500 MB free database


def available(db: Database) -> bool:
    # Allows the new engine to run before the additive migration deploys.
    names = ["monitor_history_manifest", "monitor_history_parts"] + [
        f"mhc_{table}_{event}" for table in
        ("races", "runners", "result_finishers", "chart_lines", "historical_winners")
        for event in ("insert", "update", "delete")
    ]
    # Refuse to read cache until both tables AND all invalidators exist; a
    # partially applied migration must not permit stale history.
    marks = ",".join("?" for _ in names)
    return db.scalar(f"SELECT COUNT(*) FROM sqlite_schema WHERE name IN ({marks})", names) == len(names)


def _read(db: Database, kind: str, row: dict):
    count = row["parts"]
    if not isinstance(count, int) or not 1 <= count <= (MAX_ENCODED + CHUNK - 1) // CHUNK:
        raise ValueError("invalid cache part count")
    parts = []
    for start in range(0, count, 4):
        batch = db.query(
            "SELECT part,payload FROM monitor_history_parts WHERE kind=? AND token=? "
            "AND part>=? AND part<? ORDER BY part",
            [kind, row["token"], start, min(start + 4, count)],
        )
        if [p["part"] for p in batch] != list(range(start, min(start + 4, count))):
            raise ValueError("incomplete cache")
        parts.extend(p["payload"] for p in batch)
    encoded = "".join(parts)
    if len(encoded) > MAX_ENCODED or hashlib.sha256(encoded.encode()).hexdigest() != row["digest"]:
        raise ValueError("cache digest mismatch")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(base64.b64decode(encoded, validate=True), MAX_RAW + 1)
    if len(raw) > MAX_RAW or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid compressed cache")
    data = json.loads(raw)
    # A concurrent source mutation can invalidate while we fetch chunks.
    # No stale data is returned if the manifest has changed in the meantime.
    if not db.scalar("SELECT 1 FROM monitor_history_manifest WHERE kind=? AND token=? AND ready=1",
                     [kind, row["token"]]):
        raise ValueError("cache invalidated during read")
    return data


def _storage_room(db: Database) -> bool:
    # The REST meta reports database size without an extra database query.
    # Never expand a free database on missing size telemetry or near its limit.
    return not isinstance(db, D1Database) or (
        db.size_bytes is not None and db.size_bytes < CACHE_DB_CEILING
    )


def read_through(db: Database, kind: str, cutoff: str, load):
    row = db.one("SELECT * FROM monitor_history_manifest WHERE kind=? AND cutoff=? AND format=? AND ready=1",
                 [kind, cutoff, FORMAT])
    if row:
        try:
            data = _read(db, kind, row)
            log.info("History cache hit: %s (%d rows of compressed data)", kind, row["parts"])
            return data
        except (ValueError, TypeError, zlib.error) as exc:
            log.warning("Discarding invalid %s cache: %s", kind, exc)
    if not _storage_room(db):
        log.warning("History cache %s not populated: storage headroom unavailable", kind)
        return load()
    # Register the build BEFORE reading its source. A mutation deletes this token
    # and prevents the build from being published. Workflows serialize writers, but
    # the token check also handles corrections from an independent writer.
    token = uuid.uuid4().hex
    db.execute("INSERT OR REPLACE INTO monitor_history_manifest (kind,cutoff,token,format) VALUES (?,?,?,?)",
               [kind, cutoff, token, FORMAT])
    data = load()
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > MAX_RAW or not _storage_room(db):
        log.warning("History cache %s not populated: payload/storage limit", kind)
        return data
    encoded = base64.b64encode(zlib.compress(raw, 6)).decode()
    if len(encoded) > MAX_ENCODED:
        log.warning("History cache %s exceeds bounded storage; using uncached data", kind)
        return data
    pieces = [encoded[i:i+CHUNK] for i in range(0, len(encoded), CHUNK)]
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    for i, piece in enumerate(pieces):
        # A superseded build cannot overwrite a newer build's payload.
        db.execute("INSERT OR REPLACE INTO monitor_history_parts (kind,part,token,payload) "
                   "SELECT ?,?,?,? WHERE EXISTS (SELECT 1 FROM monitor_history_manifest WHERE kind=? AND token=?)",
                   [kind, i, token, piece, kind, token])
    db.execute("DELETE FROM monitor_history_parts WHERE kind=? AND part>=? "
               "AND EXISTS (SELECT 1 FROM monitor_history_manifest WHERE kind=? AND token=?)",
               [kind, len(pieces), kind, token])
    db.execute("UPDATE monitor_history_manifest SET ready=1,parts=?,digest=? WHERE kind=? AND token=?",
               [len(pieces), digest, kind, token])
    if not db.scalar("SELECT 1 FROM monitor_history_manifest WHERE kind=? AND token=? AND ready=1",
                     [kind, token]):
        log.info("History cache invalidated during build: %s; reading fresh", kind)
        return load()
    log.info("History cache populated: %s (%d rows of compressed data)", kind, len(pieces))
    return data
