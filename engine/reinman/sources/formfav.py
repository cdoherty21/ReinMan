"""Free FormFav race-form enrichment for verified US thoroughbred cards."""
from __future__ import annotations

import json
import logging
import math
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .. import quota
from ..util import norm_name, now_iso, parse_iso
from .tracks import canonical_track_code

log = logging.getLogger(__name__)
BASE = "https://api.formfav.com/v1"
GROUPS = {"overall": "career", "track": "track", "distance": "distance",
          "trackDistance": "track_distance", "firstUp": "first_up", "secondUp": "second_up"}
FEATURES = [f"formfav_{group}_{metric}" for group in GROUPS.values()
            for metric in ("starts_log", "win_rate", "place_rate")]


class FormFav:
    def __init__(self, key=None):
        self.key = key or os.getenv("FORMFAV_API_KEY")
        self.last_request = None
        self.remaining = 200  # conservative ceiling per daily run
        self.stopped = False

    def get(self, path, **params):
        if not self.key or self.stopped or self.remaining <= 0:
            return {}
        if self.last_request is not None:
            time.sleep(max(0, 1.1 - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        self.remaining -= 1
        query = urlencode(dict(country="us", race_code="gallops",
                               timezone="America/New_York", **params))
        request = Request(f"{BASE}/{path}?{query}", headers={"X-API-Key": self.key})
        try:
            with urlopen(request, timeout=15) as response:
                remaining = response.headers.get("X-RateLimit-Remaining-Day")
                if remaining and remaining.isdigit():
                    self.remaining = min(self.remaining, int(remaining))
                return json.load(response)
        except HTTPError as error:
            log.warning("FormFav %s HTTP %s", path, error.code)
            if error.code != 404:
                self.stopped = True
        except (URLError, TimeoutError, ValueError):
            log.warning("FormFav %s unavailable", path)
            self.stopped = True
        return {}


def snapshot(runner, race_date, observed_at):
    fields = ("age", "sex", "sire", "dam", "country", "careerPrizeMoney", "form",
              "last20Starts", "stats", "weight", "claim", "jockey", "trainer", "barrier")
    return {"source": "FormFav", "race_date": race_date, "observed_at": observed_at,
            **{field: runner[field] for field in fields if runner.get(field) is not None}}


def model_features(data):
    """Use published counts, with missing and zero-start samples kept distinct."""
    stats = data.get("stats") or {}
    values = {}
    for key, group in GROUPS.items():
        record = stats.get(key) or {}
        starts = record.get("starts")
        if type(starts) is not int or starts < 0:
            continue
        values[f"formfav_{group}_starts_log"] = math.log1p(starts)
        if starts:
            for field, metric in (("wins", "win_rate"), ("places", "place_rate")):
                count = record.get(field)
                if type(count) is int and 0 <= count <= starts:
                    values[f"formfav_{group}_{metric}"] = count / starts
    return values



# Explicitly known single-code US thoroughbred venues. Mixed/unknown venues need
# an existing independently verified field, never a FormFav-only race.
FALLBACK_TRACKS = {"AQU", "BAQ", "BEL", "SAR", "FL", "GP", "TAM", "CD", "KEE",
                   "ELP", "KD", "TDN", "MVR", "BTP", "IND", "LRL", "PIM",
                   "MTH", "PRX", "PEN", "PID", "DEL", "CT", "MNR", "CNL", "FG",
                   "OP", "SA", "DMR", "GG", "EMD"}


def fallback_card(payload, meeting, card, race_date, captured):
    """Create a card only from a complete, independently listed FormFav field.

    No invented prices, surface, weight units, speed figures or running lines.
    """
    from ..util import parse_iso, to_iso, norm_name
    import re
    track = canonical_track_code(meeting.get("track"))
    number = card.get("raceNumber")
    if (track not in FALLBACK_TRACKS or meeting.get("country") != "us"
            or payload.get("date") != race_date or payload.get("raceNumber") != number
            or canonical_track_code(payload.get("track")) != track
            or payload.get("abandoned") is not False or card.get("abandoned")):
        return None
    if type(number) is not int or not 1 <= number <= 20:
        return None
    try:
        post = parse_iso(payload["startTime"])
        listed = parse_iso(card["startTime"])
        if post <= parse_iso(captured) or abs((post - listed).total_seconds()) > 900:
            return None
        from zoneinfo import ZoneInfo
        if post.astimezone(ZoneInfo("America/New_York")).date().isoformat() != race_date:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    field = payload.get("runners")
    if not isinstance(field, list) or len(field) != payload.get("numberOfRunners"):
        return None
    runners = []
    for row in field:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            return None
        program = str(row.get("number", "")).upper()
        name = norm_name(row["name"])
        if not re.fullmatch(r"[1-9][0-9]?[A-Z]?", program) or not name or type(row.get("scratched")) is not bool:
            return None
        runners.append({"program_number": program, "horse_id": f"name:{name}",
                        "horse_name": row["name"], "jockey_name": row.get("jockey"),
                        "trainer_name": row.get("trainer"), "sire": row.get("sire"),
                        "dam": row.get("dam"), "post_position": row.get("barrier"),
                        "scratched": row["scratched"],
                        "extra": {"formfav": snapshot(row, race_date, captured)}})
    if (len({r["program_number"] for r in runners}) != len(runners)
            or len({r["horse_id"] for r in runners}) != len(runners)
            or sum(not r["scratched"] for r in runners) < 2):
        return None
    # FormFav documents distances in metres (e.g. "1200m"), not miles.
    distance = re.fullmatch(r"([0-9]+)\s*m", str(payload.get("distance", "")), re.I)
    yards = round(int(distance[1]) / 0.9144) if distance and 400 <= int(distance[1]) <= 5000 else None
    return {"meet": {"meet_id": f"formfav:{track}:{race_date}", "track_id": track,
                     "track_name": meeting["track"], "race_date": race_date, "country": "USA"},
            "races": [{"race_number": number, "post_time": to_iso(post), "breed": "thoroughbred",
                       "race_name": payload.get("raceName"), "race_class": payload.get("raceClass"),
                       "distance_yards": yards, "distance_desc": payload.get("distance"),
                       "runners": runners}]}


def enrich(db, race_date, client, discover=False):
    """Conservatively match venue, race, post time and every active horse."""
    if not client.key:
        return {"skipped": "FORMFAV_API_KEY missing"}
    races = db.query("SELECT race_id, track_id, race_number, post_time FROM races "
                     "WHERE race_date=? AND status='scheduled' AND post_time>?",
                     [race_date, now_iso()])
    if not races and not discover:
        return {"matched_races": 0, "runners_updated": 0}
    by_track = {}
    for race in races:
        by_track.setdefault((race["track_id"], race["race_number"]), []).append(race)
    meetings = client.get("form/meetings", date=race_date).get("meetings", [])
    matched = updated = created = listed = rejected = 0
    seen = set()
    reasons = {}
    def reject(reason):
        nonlocal rejected
        rejected += 1
        reasons[reason] = reasons.get(reason, 0) + 1
    def report(deferred=False):
        return {"matched_races": matched, "runners_updated": updated, "new_races": created,
                "provider_listed_races": listed, "unmatched_or_rejected": rejected,
                "deferred": deferred, "rejection_reasons": reasons}
    for meeting in meetings:
        if meeting.get("country") != "us" or meeting.get("abandoned") or not meeting.get("slug"):
            continue
        track = canonical_track_code(meeting.get("track"))
        for card in meeting.get("races") or []:
            identity = (track or meeting["slug"], card.get("raceNumber"))
            if identity in seen or card.get("abandoned"):
                continue
            seen.add(identity)
            listed += 1
            if client.stopped or not client.remaining or not quota.may(db, "standard"):
                return report(True)
            candidates = by_track.get((track, card.get("raceNumber")), [])
            if not candidates and discover:
                # Never overwrite or create a second identity for a race already stored.
                if track not in FALLBACK_TRACKS:
                    reject("unknown_or_mixed_venue")
                    continue
                if db.one("SELECT 1 FROM races WHERE track_id=? AND race_date=? AND race_number=?",
                          [track, race_date, card.get("raceNumber")]):
                    reject("existing_race_not_upcoming")
                    continue
                payload = client.get("form", date=race_date, track=meeting["slug"], race=card["raceNumber"])
                canonical = fallback_card(payload, meeting, card, race_date, now_iso())
                if canonical:
                    from ..ingest import store_card
                    store_card(db, canonical, "formfav")
                    created += 1
                    updated += len(canonical["races"][0]["runners"])
                else:
                    reject("fallback_validation_failed" if payload else "empty_race_detail")
                continue
            if len(candidates) != 1:
                reject("no_unique_upcoming_match")
                continue
            race = candidates[0]
            try:
                if abs((parse_iso(card["startTime"]) - parse_iso(race["post_time"])).total_seconds()) > 900:
                    reject("post_time_mismatch")
                    continue
            except (KeyError, TypeError, ValueError):
                reject("invalid_post_time")
                continue
            payload = client.get("form", date=race_date, track=meeting["slug"], race=card["raceNumber"])
            captured = now_iso()
            if not payload or payload.get("abandoned") or parse_iso(captured) >= parse_iso(race["post_time"]):
                reject("empty_abandoned_or_posted")
                continue
            if payload.get("raceNumber") != card["raceNumber"] or canonical_track_code(payload.get("track")) != track:
                reject("race_identity_mismatch")
                continue
            local = db.query("SELECT * FROM runners WHERE race_id=?", [race["race_id"]])
            remote = {(str(r.get("number")), norm_name(r.get("name"))): r for r in payload.get("runners", [])}
            active = {(r["program_number"], norm_name(r["horse_name"])) for r in local if not r["scratched"]}
            remote_active = {key for key, r in remote.items() if not r.get("scratched")}
            if not active or active != remote_active:
                reject("active_field_mismatch")
                continue
            matched += 1
            for runner in local:
                match = remote.get((runner["program_number"], norm_name(runner["horse_name"])))
                if not match:
                    continue
                extra = json.loads(runner["extra"]) if runner.get("extra") else {}
                data = snapshot(match, race_date, captured)
                old = extra.get("formfav") or {}
                if {k: v for k, v in old.items() if k != "observed_at"} == {k: v for k, v in data.items() if k != "observed_at"}:
                    continue
                extra["formfav"] = data
                db.execute("UPDATE runners SET extra=? WHERE race_id=? AND program_number=?",
                           [json.dumps(extra), race["race_id"], runner["program_number"]])
                updated += 1
    return report()
