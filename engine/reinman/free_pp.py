"""Incremental collection from explicitly permitted racing document directories."""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser
from urllib.error import HTTPError

from bs4 import BeautifulSoup

from . import documents, quota
from .sources.otb_live import Firecrawl
from .util import now_iso

MAX_BYTES = 8_000_000
MAX_URLS = 20
MAX_DISCOVERED_LINKS = 40
SEEDS = {
    "https://thefreepps.com/handicapping/sires-past-performances/": "Directory returned HTTP 403; automated access unverified",
    "https://thefreepps.com/handicapping/trainers-past-performances/": "Directory returned HTTP 403; automated access unverified",
    "https://www.brisnet.com/": "Brisnet requires written permission for automated access",
    "https://www.equibase.com/": "Equibase prohibits automated access under its published terms",
}
USER_AGENT = "ReinMan personal racing collector"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def canonical(url):
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        return None
    if p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None or port is not None:
        return None
    path = p.path or "/"
    decoded = unquote(path)
    if any(part in (".", "..") for part in decoded.split("/")) or "\\" in decoded or "%" in decoded:
        return None
    return urlunsplit(("https", p.netloc.lower(), path, p.query, ""))


def approved(url, sources):
    p = urlsplit(url)
    target = canonical(url)
    if target != url:
        return False
    for source in sources:
        scope = urlsplit(source)
        if p.netloc != scope.netloc:
            continue
        if p.path.startswith(scope.path.rstrip("/") + "/") or p.path == scope.path.rstrip("/"):
            return True
    return False


def get(url, limit=MAX_BYTES, validators=None):
    headers = {"User-Agent": USER_AGENT, **(validators or {})}
    try:
        response = build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=25)
    except HTTPError as error:
        if error.code == 304 and validators:
            return None, None, error.headers
        raise
    with response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("File exceeds size limit")
        return data, response.headers.get_content_type(), response.headers


def permits(url, cache):
    p = urlsplit(url)
    robots = f"{p.scheme}://{p.netloc}/robots.txt"
    if robots not in cache:
        try:
            data, _, _ = get(robots, 200_000)
        except HTTPError as error:
            if error.code != 404:
                raise
            cache[robots] = None
        else:
            parser = RobotFileParser()
            parser.parse(data.decode("utf-8", errors="replace").splitlines())
            cache[robots] = parser
    parser = cache[robots]
    return parser is None or parser.can_fetch(USER_AGENT, url)


def register(db, url, label, parent=None, error=None):
    db.insert("free_pp_urls", {"url": url, "label": label[:300], "parent_url": parent,
                              "status": "blocked" if error else "queued", "error": error},
              verb="INSERT OR IGNORE")


def save_document(db, url, data, mime):
    fingerprint = json.dumps([list(hashlib.sha256(data).digest()), None, None], separators=(",", ":"))
    existing = db.one("SELECT document_id FROM document_upload_fingerprints WHERE fingerprint=?", [fingerprint])
    if existing:
        return existing["document_id"]
    suffix = ".pdf" if mime == "application/pdf" else ".html"
    filename = Path(urlsplit(url).path).stem[:100] or "racing"
    doc_id = db.insert("documents", {"filename":filename + suffix, "mime":mime,
                                    "size_bytes":len(data), "chars":0, "status":"uploading"})
    try:
        # Keep originals for the existing PDF layout and HTML table scanner.
        for seq, start in enumerate(range(0, len(data), 40_000)):
            chunk = data[start:start + 40_000]
            db.execute(f"INSERT INTO document_file_chunks VALUES (?, ?, X'{chunk.hex()}')", [doc_id, seq])
        db.insert("document_upload_fingerprints", {"fingerprint":fingerprint, "document_id":doc_id})
        db.execute("UPDATE documents SET status='pending' WHERE id=?", [doc_id])
    except Exception:
        db.execute("DELETE FROM documents WHERE id=? AND status='uploading'", [doc_id])
        raise
    return doc_id


def credit_available(key):
    request = Request("https://api.firecrawl.dev/v2/team/credit-usage",
                      headers={"Authorization": f"Bearer {key}"})
    with build_opener(NoRedirect()).open(request, timeout=15) as response:
        data = json.load(response)["data"]
    return data["planCredits"] == 1000 and data["remainingCredits"] > 100


def _upcoming_priorities(db, checked_after):
    """Use card evidence to order candidate document links. Names are for discovery only."""
    rows = db.query("""
        WITH upcoming AS (
            SELECT u.horse_id, u.horse_name, u.sire, u.dam, u.trainer_id, u.jockey_id,
                   r.race_date, r.post_time,
                   CASE WHEN json_valid(u.extra) THEN u.extra ELSE '{}' END AS info
              FROM races r JOIN runners u USING(race_id)
             WHERE r.race_date BETWEEN date(?) AND date(?, '+2 day')
               AND r.post_time>? AND r.status='scheduled' AND r.is_cancelled=0 AND u.scratched=0
        )
        SELECT a.horse_name, a.post_time,
               NOT EXISTS (SELECT 1 FROM json_each(a.info, '$.past_performances') pp
                            WHERE pp.type='object' AND json_extract(pp.value, '$.date') < a.race_date
                              AND json_type(pp.value, '$.finish') IN ('integer','real'))
               AND NOT EXISTS (SELECT 1 FROM runners prior JOIN races r USING(race_id)
                                             JOIN result_finishers f USING(race_id)
                                WHERE prior.horse_id=a.horse_id AND r.race_date<a.race_date
                                  AND r.status='official' AND r.is_cancelled=0 AND prior.scratched=0
                                  AND f.program_number=prior.program_number
                                  AND lower(trim(f.horse_name))=lower(trim(prior.horse_name))) AS no_start,
               NOT EXISTS (SELECT 1 FROM json_each(a.info, '$.past_performances') pp
                            WHERE pp.type='object' AND json_extract(pp.value, '$.date') < a.race_date
                              AND json_type(pp.value, '$.speed_fig') IN ('integer','real')) AS no_speed,
               NOT EXISTS (SELECT 1 FROM json_each(a.info, '$.workouts') w
                            WHERE w.type='object' AND json_extract(w.value, '$.date') < a.race_date
                              AND json_type(w.value, '$.time') IN ('integer','real')) AS no_workout,
               (a.sire IS NULL OR a.dam IS NULL) AS no_pedigree,
               (a.trainer_id IS NULL OR a.jockey_id IS NULL) AS no_connections
          FROM upcoming a
    """, [checked_after] * 3)
    fields = ("no_start", "no_speed", "no_workout", "no_pedigree", "no_connections")
    ranks = sorted(rows, key=lambda row: (row["post_time"][:10], -sum(row[k] for k in fields), row["post_time"]))
    names = [row["horse_name"].casefold() for row in ranks if len(row["horse_name"]) >= 4]
    return list(zip(names, range(len(names))))


def collect(db, sources=None):
    """Only URLs with documented permission are enabled in the operator allowlist."""
    if not quota.may(db, "background"):
        return {"deferred": "D1 quota"}
    sources = sources if sources is not None else json.loads(os.getenv("FREE_PP_APPROVED_SOURCES") or "{}")
    sources = {u: reason for raw, reason in sources.items()
               if (u := canonical(raw)) and isinstance(reason, str) and reason.strip()}
    for url, error in SEEDS.items():
        register(db, url, "Source review", error=error)
    for url, reason in sources.items():
        register(db, url, reason)
    if not sources:
        return _finish_collection(db, 0, {})
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=1)).isoformat()
    scope = list(sources)
    prefixes = [urlunsplit((p.scheme, p.netloc, p.path.rstrip("/") + "/", "", ""))
                for p in map(urlsplit, scope)]
    rows = db.query(
        "SELECT * FROM free_pp_urls WHERE (status='queued' OR "
        "(status IN ('directory','downloaded','error') AND checked_at<? "
        "AND (retry_after IS NULL OR retry_after<=?))) "
        "AND EXISTS (SELECT 1 FROM json_each(?) scope WHERE "
        "substr(url, 1, length(scope.value))=scope.value "
        "OR url=substr(scope.value, 1, length(scope.value)-1) "
        "OR substr(url, 1, length(scope.value))=substr(scope.value, 1, length(scope.value)-1)||'?') "
        "ORDER BY checked_at, url LIMIT 200",
        [cutoff, now.isoformat(), json.dumps(prefixes)],
    )
    active = _upcoming_priorities(db, checked_after=now_iso())
    rows = [row for row in rows if approved(row["url"], sources)]
    rows.sort(key=lambda row: min(
        (priority for name, priority in active if name in row["label"].casefold()),
        default=len(active),
    ))
    credits, discovered = 0, 0
    robots, stopped_hosts = {}, set()
    imported = False
    for row in rows[:MAX_URLS]:
        if not quota.may(db, "background"):
            break
        url = row["url"]
        host = urlsplit(url).hostname
        if host in stopped_hosts:
            continue
        state, error, doc_id = "error", None, row["document_id"]
        checked_at = now_iso()
        change = {"checked_at": checked_at}
        try:
            if not permits(url, robots):
                raise PermissionError("robots.txt disallows collection")
            validators = {header: row[column] for header, column in
                          (("If-None-Match", "etag"), ("If-Modified-Since", "last_modified"))
                          if row[column] and row["content_sha256"]}
            data, mime, headers = get(url, validators=validators)
            fingerprint = hashlib.sha256(data).hexdigest() if data is not None else row["content_sha256"]
            if data is None or fingerprint == row["content_sha256"]:
                state = "directory" if row["status"] == "directory" or doc_id is None else "downloaded"
            elif data.startswith(b"%PDF-"):
                doc_id = save_document(db, url, data, "application/pdf")
                state, imported = "downloaded", True
            elif mime == "text/html":
                soup = BeautifulSoup(data, "html.parser")
                for a in soup.find_all("a", href=True, limit=2000):
                    if discovered >= MAX_DISCOVERED_LINKS or not quota.may(db, "background"):
                        break
                    link = canonical(urljoin(url, a["href"]))
                    if link and approved(link, sources) and link != url:
                        register(db, link, a.get_text(" ", strip=True), url)
                        discovered += 1
                if soup.find("table"):
                    key = os.getenv("FIRECRAWL_API_KEY", "").strip()
                    if key and credits < 5 and credit_available(key):
                        credits += 1
                        scraped = Firecrawl(key).scrape(url, formats=["html"], parsers=[])
                        html = scraped.get("html")
                        if html and len(html.encode()) < MAX_BYTES:
                            data = html.encode()
                    doc_id = save_document(db, url, data, "text/html")
                    state, imported = "downloaded", True
                else:
                    state = "directory"
            else:
                raise ValueError("Unsupported document format")
            change.update(last_success_at=checked_at, consecutive_failures=0,
                          retry_after=None, content_sha256=fingerprint)
            if data is not None:
                change.update(etag=headers.get("ETag"), last_modified=headers.get("Last-Modified"))
        except PermissionError as exc:
            state, error = "blocked", str(exc)[:400]
            stopped_hosts.add(host)
        except HTTPError as exc:
            error = f"HTTP {exc.code}"
            if exc.code in (401, 403, 451):
                state = "blocked"
            if state == "blocked" or exc.code == 429 or exc.code >= 500:
                stopped_hosts.add(host)
        except Exception as exc:
            error = type(exc).__name__ + ": " + str(exc)[:350]
        if error:
            failures = min(row["consecutive_failures"] + 1, 4)
            change.update(last_failure_at=checked_at, consecutive_failures=failures,
                          retry_after=(now + timedelta(days=2 ** (failures - 1))).isoformat())
        db.sync("free_pp_urls", [{"url": url, "label": row["label"], "status": state,
                                 "error": error, "document_id": doc_id, **change}],
                ["url"], existing={(url,): row}, ignore=())
        time.sleep(1)
    result = documents.process_queue(db) if imported else {}
    return _finish_collection(db, credits, result)


def _finish_collection(db, credits, result):
    archive_dir = os.getenv("FREE_PP_ARCHIVE_DIR")
    if archive_dir:
        export_archives(db, Path(archive_dir))
    records = db.scalar("SELECT COUNT(*) FROM chart_lines WHERE document_id IN (SELECT document_id FROM free_pp_urls)") or 0
    records += db.scalar("SELECT COUNT(*) FROM historical_winners WHERE document_id IN (SELECT document_id FROM free_pp_urls)") or 0
    return {"horse_records":records, "firecrawl_credits_reserved":credits, "sources":db.query("SELECT status, COUNT(*) AS total FROM free_pp_urls GROUP BY status"),
            "import":result}


def export_archives(db, directory):
    """Export only originals already lawfully collected; split below 60 MB."""
    directory.mkdir(parents=True, exist_ok=True)
    rows = db.query("SELECT DISTINCT d.id,d.filename,d.size_bytes FROM documents d JOIN free_pp_urls u "
                    "ON u.document_id=d.id WHERE d.size_bytes < ? ORDER BY d.id", [MAX_BYTES])
    archive, total, part = None, 0, 0
    try:
        for row in rows:
            data = documents._original_bytes(db, row["id"])
            if not data or len(data) >= MAX_BYTES:
                continue
            if archive is None or total + len(data) > 55_000_000:
                if archive:
                    archive.close()
                part += 1
                archive = ZipFile(directory / f"free-pp-{part}.zip", "w", ZIP_DEFLATED)
                total = 0
            archive.writestr(f'{row["id"]}-{Path(row["filename"]).name}', data)
            total += len(data) + 1024
    finally:
        if archive:
            archive.close()
