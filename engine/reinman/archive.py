"""Private R2 archive: Cloudflare usage reconciliation and the migration of originals.

The Worker owns the R2 binding and the free-tier guard (worker/src/archive.ts). This
module runs in GitHub Actions and talks to the Worker with the workflow's OIDC identity
token, so no archive secret is stored anywhere.

* ``reconcile`` reads Cloudflare's own, account-wide R2 usage (GraphQL analytics) and the
  bucket's public-access settings, and records them in ``r2_state``. The Worker refuses
  every R2 operation when this has not succeeded within ``r2_verify_max_age_hours``.
* ``migrate_originals`` copies original uploads from D1 to R2 in bounded batches. Each
  upload carries its SHA-256 (R2 rejects a mismatch), is read back and hashed again, and
  only then marked verified. D1 copies are released separately, from Settings.

This is application-level protection, not a provider billing cap. See docs/R2_ARCHIVE.md.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from .db import Database
from .usage import GRAPHQL, _post, account_usage

log = logging.getLogger(__name__)

BUCKET = "rein-man-archive"
AUDIENCE = "rein-man-archive"
DEFAULT_URL = "https://rein-man.doherty-connor30.workers.dev"
REFRESH_HOURS = 6  # an unchanged measurement younger than this is not written again

# Cloudflare's operation classes (https://developers.cloudflare.com/r2/pricing/).
CLASS_A = {"ListBuckets", "PutBucket", "ListObjects", "PutObject", "CopyObject", "CompleteMultipartUpload",
           "CreateMultipartUpload", "LifecycleStorageTierTransition", "ListMultipartUploads", "UploadPart",
           "UploadPartCopy", "ListParts", "PutBucketEncryption", "PutBucketCors", "PutBucketLifecycleConfiguration"}
CLASS_B = {"HeadBucket", "HeadObject", "GetObject", "UsageSummary", "GetBucketEncryption", "GetBucketLocation",
           "GetBucketCors", "GetBucketLifecycleConfiguration"}
FREE = {"DeleteObject", "DeleteBucket", "AbortMultipartUpload"}


class ArchiveUnavailable(RuntimeError):
    """The original is archived in R2 but cannot be fetched right now (retry later)."""


def classify(action: str) -> str:
    """Unknown operation types count as Class A, the more expensive class."""
    if action in CLASS_B:
        return "b"
    if action in FREE:
        return "free"
    return "a"


# ------------------------------------------------------------------ Cloudflare measurements

def _graphql(token: str, query: str, variables: dict) -> dict:
    out = _post(GRAPHQL, token, {"query": query, "variables": variables})
    if out.get("errors"):
        raise RuntimeError(json.dumps(out["errors"])[:500])
    return out["data"]["viewer"]["accounts"][0]


def r2_operations(account: str, token: str, now: datetime) -> dict:
    """Account-wide R2 operations over the last 30 days (all buckets), by class."""
    query = """query($a: String!, $s: Time!, $e: Time!) { viewer { accounts(filter: {accountTag: $a}) {
      r2OperationsAdaptiveGroups(limit: 10000, filter: {datetime_geq: $s, datetime_leq: $e}) {
        sum { requests } dimensions { actionType } } } } }"""
    totals = {"a": 0, "b": 0, "free": 0}
    # One query per day keeps each inside the dataset's maximum time range.
    for back in range(30):
        end = now - timedelta(days=back)
        start = end - timedelta(days=1)
        acct = _graphql(token, query, {"a": account, "s": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                       "e": end.strftime("%Y-%m-%dT%H:%M:%SZ")})
        for g in acct["r2OperationsAdaptiveGroups"]:
            totals[classify(g["dimensions"]["actionType"])] += int(g["sum"]["requests"])
    return totals


def r2_storage(account: str, token: str, now: datetime) -> int:
    """Account-wide stored bytes: each bucket's latest size in the last day, summed."""
    query = """query($a: String!, $s: Time!, $e: Time!) { viewer { accounts(filter: {accountTag: $a}) {
      r2StorageAdaptiveGroups(limit: 10000, filter: {datetime_geq: $s, datetime_leq: $e}) {
        max { payloadSize metadataSize } dimensions { bucketName } } } } }"""
    acct = _graphql(token, query, {"a": account, "s": (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                   "e": now.strftime("%Y-%m-%dT%H:%M:%SZ")})
    per_bucket: dict[str, int] = {}
    for g in acct["r2StorageAdaptiveGroups"]:
        size = int(g["max"]["payloadSize"] or 0) + int(g["max"]["metadataSize"] or 0)
        per_bucket[g["dimensions"]["bucketName"]] = max(per_bucket.get(g["dimensions"]["bucketName"], 0), size)
    return sum(per_bucket.values())


def public_access(account: str, token: str) -> str:
    """'private' only when both the r2.dev URL and every custom domain are confirmed off."""
    base = f"https://api.cloudflare.com/client/v4/accounts/{account}/r2/buckets/{BUCKET}/domains"
    try:
        managed = _post(f"{base}/managed", token, method="GET")["result"]
        custom = _post(f"{base}/custom", token, method="GET")["result"]
    except Exception as error:  # noqa: BLE001 — token without R2 read: unknown, not private
        log.warning("public-access check unavailable: %s", str(error)[:200])
        return "unknown"
    if managed.get("enabled") or any(d.get("enabled", True) for d in custom.get("domains") or []):
        return "public"
    return "private"


def reconcile(db: Database, account: str | None = None, token: str | None = None,
              now: datetime | None = None, measure=None) -> dict:
    """Record Cloudflare's measured usage. Raises when it cannot be measured, so the
    workflow fails visibly; the Worker then fails closed once the last measurement ages."""
    now = now or datetime.now(timezone.utc)
    account = account or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    token = token or os.environ.get("CLOUDFLARE_ANALYTICS_TOKEN") or os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if measure is None:
        if not account or not token:
            raise RuntimeError("CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_ANALYTICS_TOKEN are required")
        ops = r2_operations(account, token, now)
        measured = {"a": ops["a"], "b": ops["b"], "bytes": r2_storage(account, token, now),
                    "public": public_access(account, token), "d1": d1_measurements(account, token)}
    else:
        measured = measure(now)
    state = db.one("SELECT * FROM r2_state WHERE id=1")
    iso = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
    same = (state["cf_class_a_30d"] == measured["a"] and state["cf_class_b_30d"] == measured["b"]
            and state["cf_stored_bytes"] == measured["bytes"] and state["public_access"] == measured["public"])
    fresh = state["verified_at"] and datetime.fromisoformat(state["verified_at"].replace("Z", "+00:00")) > now - timedelta(hours=REFRESH_HOURS)
    if not (same and fresh):
        # The marks record Rein Man's own reservation totals at this moment, so operations
        # reserved after the measurement are added on top of it until the next one.
        db.execute("UPDATE r2_state SET cf_class_a_30d=?, cf_class_b_30d=?, cf_stored_bytes=?, public_access=?, "
                   "cf_mark_a=total_a, cf_mark_b=total_b, cf_mark_bytes=stored_bytes, verified_at=? WHERE id=1",
                   [measured["a"], measured["b"], measured["bytes"], measured["public"], iso])
    snapshot = {"day": iso[:10], "at": iso, "r2_stored_bytes": measured["bytes"],
                "r2_class_a_30d": measured["a"], "r2_class_b_30d": measured["b"],
                **(measured.get("d1") or {})}
    db.sync("infra_snapshots", [snapshot], ["day"], ignore=("at",))
    limits = {r["key"]: r["value"] for r in db.query("SELECT key, value FROM infra_limits")}
    pct = max(measured["bytes"] / max(limits["r2_storage_bytes"], 1), measured["a"] / max(limits["r2_class_a_30d"], 1),
              measured["b"] / max(limits["r2_class_b_30d"], 1)) * 100
    return {"source": "Cloudflare GraphQL analytics (measured, account-wide)", "class_a_30d": measured["a"],
            "class_b_30d": measured["b"], "stored_bytes": measured["bytes"], "public_access": measured["public"],
            "percent_of_safety_limit": round(pct, 2), "written": not (same and fresh)}


def d1_measurements(account: str, token: str) -> dict:
    """Today's account-wide D1 rows and the database's size, for the dashboard."""
    out: dict = {}
    usage = account_usage(account, token, days=1)
    if usage.get("available"):
        day = usage["days"].get(datetime.now(timezone.utc).strftime("%Y-%m-%d")) or {}
        dbs = day.get("databases") or {}
        out["d1_rows_written"] = day.get("rows_written")
        out["d1_rows_read"] = sum(d["rows_read"] for d in dbs.values()) if dbs else None
    try:
        listing = _post(f"https://api.cloudflare.com/client/v4/accounts/{account}/d1/database?per_page=100", token, method="GET")
        out["d1_bytes"] = sum(int(d.get("file_size") or 0) for d in listing.get("result") or [])
    except Exception:  # noqa: BLE001
        pass
    return out


# ------------------------------------------------------------------ engine → Worker

def oidc_token() -> str:
    url, bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"), os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not bearer:
        raise ArchiveUnavailable("no GitHub OIDC token (the workflow needs `permissions: id-token: write`)")
    req = urllib.request.Request(f"{url}&audience={AUDIENCE}", headers={"Authorization": f"Bearer {bearer}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())["value"]


def _worker(method: str, path: str, data: bytes | None = None, headers: dict | None = None) -> tuple[int, bytes]:
    url = os.environ.get("REINMAN_URL", DEFAULT_URL).rstrip("/") + path
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {oidc_token()}", "User-Agent": "reinman-engine",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def fetch_original(doc_id: int) -> bytes:
    status, body = _worker("GET", f"/api/archive/internal/original/{doc_id}")
    if status != 200:
        raise ArchiveUnavailable(f"archive returned {status}: {body[:200].decode(errors='replace')}")
    return body


def is_archived(db: Database, doc_id: int) -> bool:
    try:
        return bool(db.scalar("SELECT EXISTS(SELECT 1 FROM archive_objects WHERE document_id=?)", [doc_id]))
    except Exception:  # noqa: BLE001 — before migration 0106
        return False


# ------------------------------------------------------------------ migration

def migrate_originals(db: Database, limit: int = 60, read_original=None, worker=None) -> dict:
    """Copy complete D1 originals to R2, then read each back and verify its SHA-256.
    Resumable and idempotent: archived documents are skipped, unverified ones re-checked.
    Incomplete uploads (status 'uploading') are left untouched in D1."""
    from .documents import _original_bytes
    read_original = read_original or (lambda d: _original_bytes(db, d))
    worker = worker or _worker
    out = {"uploaded": 0, "deduplicated": 0, "verified": 0, "skipped": [], "stopped": None}
    unverified = db.query("SELECT document_id, sha256 FROM archive_objects WHERE verified_at IS NULL ORDER BY document_id LIMIT ?", [limit])
    todo = db.query(
        "SELECT d.id, d.size_bytes FROM documents d WHERE d.status NOT IN ('uploading') "
        "AND EXISTS (SELECT 1 FROM document_file_chunks c WHERE c.document_id=d.id) "
        "AND NOT EXISTS (SELECT 1 FROM archive_objects a WHERE a.document_id=d.id) ORDER BY d.id LIMIT ?", [limit])

    def verify(doc_id: int, sha: str) -> bool:
        # from=archive: read the R2 object itself, not the D1 copy that may still exist.
        status, body = worker("GET", f"/api/archive/internal/original/{doc_id}?from=archive")
        if status != 200:
            out["stopped"] = f"read-back of {doc_id}: {status} {body[:200].decode(errors='replace')}"
            return False
        if hashlib.sha256(body).hexdigest() != sha:
            out["skipped"].append({"document_id": doc_id, "reason": "read-back checksum mismatch; not verified"})
            return True
        status, _ = worker("POST", f"/api/archive/internal/verified/{doc_id}", json.dumps({"sha256": sha}).encode(),
                           {"Content-Type": "application/json"})
        out["verified"] += status == 200
        return True

    for row in unverified:
        if not verify(row["document_id"], row["sha256"]):
            return out
    for doc in todo:
        data = read_original(doc["id"])
        if not data or (doc["size_bytes"] and len(data) != doc["size_bytes"]):
            out["skipped"].append({"document_id": doc["id"], "reason": "stored original is incomplete; left in D1"})
            continue
        sha = hashlib.sha256(data).hexdigest()
        status, body = worker("PUT", f"/api/archive/internal/original/{doc['id']}", data,
                              {"X-Content-SHA256": sha, "Content-Type": "application/octet-stream",
                               "Content-Length": str(len(data))})
        if status not in (200, 201):
            # The guard refused or R2 failed: stop the batch (no automatic retry loop).
            out["stopped"] = f"upload of {doc['id']}: {status} {body[:200].decode(errors='replace')}"
            return out
        info = json.loads(body or b"{}")
        if info.get("duplicate"):
            out["deduplicated"] += 1
        else:
            out["uploaded"] += 1
        if not verify(doc["id"], sha):
            return out
    return out
