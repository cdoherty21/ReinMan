"""Private R2 archive: reconciliation, migration of originals and the document fallback."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from reinman import archive, documents

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def _measure(a=10, b=20, size=1000, public="private"):
    return lambda now: {"a": a, "b": b, "bytes": size, "public": public, "d1": {"d1_bytes": 5}}


def _writes(db, fn):
    before = db.rows_written
    fn()
    return db.rows_written - before


def test_reconcile_records_measurement_and_identical_rerun_writes_nothing(db):
    out = archive.reconcile(db, now=NOW, measure=_measure())
    assert out["written"] and out["class_a_30d"] == 10
    state = db.one("SELECT * FROM r2_state")
    assert state["verified_at"].startswith("2026-12-01T12:00") and state["public_access"] == "private"
    assert state["cf_mark_a"] == 0 and state["cf_stored_bytes"] == 1000
    assert db.one("SELECT * FROM infra_snapshots")["d1_bytes"] == 5
    # Same numbers an hour later: nothing written (a timestamp alone never justifies a write).
    assert _writes(db, lambda: archive.reconcile(db, now=NOW + timedelta(hours=1), measure=_measure())) == 0
    # New numbers, or a stale verification, are written.
    assert _writes(db, lambda: archive.reconcile(db, now=NOW + timedelta(hours=2), measure=_measure(a=11))) > 0
    assert _writes(db, lambda: archive.reconcile(db, now=NOW + timedelta(hours=9), measure=_measure(a=11))) > 0


def test_unknown_operation_types_count_as_class_a():
    assert archive.classify("PutObject") == "a" and archive.classify("GetObject") == "b"
    assert archive.classify("DeleteObject") == "free" and archive.classify("SomethingNew") == "a"


class FakeWorker:
    """The Worker's internal archive routes over the test database (guard simulated by ``allow``)."""

    def __init__(self, db, allow=10**9):
        self.db, self.allow, self.objects, self.calls = db, allow, {}, []

    def __call__(self, method, path, data=None, headers=None):
        self.calls.append((method, path))
        path, _, query = path.partition("?")
        if method == "GET":
            assert query == "from=archive", "verification must read the R2 object, not the D1 copy"
        kind, doc = path.rsplit("/", 2)[-2:]
        doc = int(doc)
        row = self.db.one("SELECT * FROM archive_objects WHERE document_id=?", [doc])
        if method == "PUT":
            if row:
                return 200, json.dumps({"ok": True, "duplicate": "already archived"}).encode()
            if self.allow <= 0:
                return 503, b'{"error":"Class A safety limit reached","guard":true}'
            sha = headers["X-Content-SHA256"]
            if hashlib.sha256(data).hexdigest() != sha:
                return 502, b"{}"
            self.allow -= 1
            self.objects[f"originals/sha256/{sha}"] = data
            self.db.insert("archive_objects", {"document_id": doc, "object_key": f"originals/sha256/{sha}", "sha256": sha,
                                               "bytes": len(data), "stored_at": "2026-12-01T00:00:00Z"})
            return 201, b'{"ok":true}'
        if method == "GET":
            return (200, self.objects[row["object_key"]]) if row else (404, b"")
        ok = row and row["verified_at"] is None and json.loads(data)["sha256"] == row["sha256"]
        if ok:
            self.db.execute("UPDATE archive_objects SET verified_at='2026-12-01T00:00:01Z' WHERE document_id=?", [doc])
        return (200 if ok else 409), b"{}"


def _docs(db):
    files = {1: b"%PDF-1.7 one", 2: b"%PDF-1.7 two two", 3: b"partial"}
    for i, body in files.items():
        db.insert("documents", {"id": i, "filename": f"{i}.pdf", "mime": "application/pdf",
                                "size_bytes": 100 if i == 3 else len(body), "chars": 1,
                                "status": "uploading" if i == 3 else "processed"})
        db.execute(f"INSERT INTO document_file_chunks VALUES (?, 0, X'{body.hex()}')", [i])
    return files


def test_migration_verifies_every_copy_is_resumable_and_leaves_incomplete_uploads(db):
    files = _docs(db)
    worker = FakeWorker(db)
    out = archive.migrate_originals(db, worker=worker)
    assert out["uploaded"] == 2 and out["verified"] == 2 and out["stopped"] is None
    rows = db.query("SELECT document_id, sha256, verified_at FROM archive_objects ORDER BY document_id")
    assert [r["document_id"] for r in rows] == [1, 2]
    assert all(r["verified_at"] for r in rows)
    assert rows[0]["sha256"] == hashlib.sha256(files[1]).hexdigest()
    # The incomplete upload (status 'uploading') is untouched and its D1 chunks remain.
    assert db.scalar("SELECT COUNT(*) FROM document_file_chunks") == 3
    # A second run has nothing to do: no calls, no writes.
    calls = len(worker.calls)
    assert _writes(db, lambda: archive.migrate_originals(db, worker=worker)) == 0
    assert len(worker.calls) == calls


def test_guard_refusal_stops_the_batch_without_retrying(db):
    _docs(db)
    worker = FakeWorker(db, allow=1)
    out = archive.migrate_originals(db, worker=worker)
    assert out["uploaded"] == 1 and "safety limit" in out["stopped"]
    assert [c[0] for c in worker.calls].count("PUT") == 2  # one success, one refusal, no retry
    # Next run (after the administrator resumes) continues where it stopped.
    worker.allow = 5
    assert archive.migrate_originals(db, worker=worker)["uploaded"] == 1


def test_interrupted_verification_is_finished_next_run(db):
    files = _docs(db)
    sha = hashlib.sha256(files[1]).hexdigest()
    db.insert("archive_objects", {"document_id": 1, "object_key": f"originals/sha256/{sha}", "sha256": sha,
                                  "bytes": len(files[1]), "stored_at": "x"})
    worker = FakeWorker(db)
    worker.objects[f"originals/sha256/{sha}"] = files[1]
    out = archive.migrate_originals(db, worker=worker)
    assert out["verified"] == 2 and out["uploaded"] == 1


def test_released_original_is_fetched_from_the_archive_or_the_document_waits(db, monkeypatch):
    db.insert("documents", {"id": 7, "filename": "x.pdf", "chars": 4, "status": "pending"})
    db.insert("document_chunks", {"document_id": 7, "seq": 0, "text": "text"})
    db.insert("archive_objects", {"document_id": 7, "object_key": "k", "sha256": "s", "bytes": 3, "stored_at": "x"})
    monkeypatch.setattr(archive, "fetch_original", lambda doc_id: b"abc")
    assert documents._original_bytes(db, 7) == b"abc"

    def unavailable(doc_id):
        raise archive.ArchiveUnavailable("paused")
    monkeypatch.setattr(archive, "fetch_original", unavailable)
    out = documents.process_pending(db)
    assert "archived original unavailable" in out["deferred"]
    assert db.scalar("SELECT status FROM documents WHERE id=7") == "pending"


def test_corrupted_archive_copy_is_never_marked_verified(db):
    files = _docs(db)
    worker = FakeWorker(db)
    real = worker.__call__

    def corrupt(method, path, data=None, headers=None):
        status, body = real(method, path, data, headers)
        return (status, b"damaged") if method == "GET" else (status, body)
    out = archive.migrate_originals(db, worker=corrupt)
    assert out["verified"] == 0 and len(out["skipped"]) == 2
    assert db.scalar("SELECT COUNT(*) FROM archive_objects WHERE verified_at IS NOT NULL") == 0
    assert db.scalar("SELECT COUNT(*) FROM document_file_chunks") == len(files)
