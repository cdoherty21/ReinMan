"""Match supplemental provider data without creating races or settling wagers."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json
from zoneinfo import ZoneInfo

from .sources.tracks import canonical_track_code, track_info
from .util import norm_name, now_iso, parse_iso


class RaceMatcher:
    """Match against one snapshot of the canonical cards for a track-local date."""

    def __init__(self, db, day: str):
        self.tracks = defaultdict(dict)
        self.open_tracks = defaultdict(set)
        for row in db.query(
            """SELECT r.race_id, r.race_number, r.post_time, t.name AS track_name, r.track_id,
                      n.horse_name, n.scratched, s.race_id AS settled
               FROM races r JOIN tracks t USING(track_id) JOIN runners n USING(race_id)
               LEFT JOIN results s USING(race_id)
               WHERE r.race_date=? AND r.status NOT IN ('cancelled', 'not_a_race')""", [day]
        ):
            track = canonical_track_code(row["track_name"], row["track_id"])
            if not track:
                continue
            race = self.tracks[track].setdefault(row["race_id"], {
                "number": row["race_number"], "post_time": row["post_time"],
                "field": set(), "active": set(),
            })
            horse = norm_name(row["horse_name"])
            race["field"].add(horse)
            if not row["scratched"]:
                race["active"].add(horse)
            if not row["settled"]:
                self.open_tracks[track].add(row["race_number"])

    def needs_result(self, course, race_number):
        numbers = self.open_tracks.get(canonical_track_code(course), set())
        return bool(numbers) if race_number is None else race_number in numbers

    def match(self, course: str, runners: list[dict], *, race_number: int | None = None,
              post_time: str | None = None, complete: bool = False) -> str | None:
        incoming = {norm_name(r["horse_name"]) for r in runners}
        if "" in incoming or len(incoming) < 2 or len(incoming) != len(runners):
            return None
        matches = []
        for rid, race in self.tracks.get(canonical_track_code(course), {}).items():
            if race_number is not None and race["number"] != race_number:
                continue
            if post_time and race["post_time"]:
                try:
                    drift = abs((parse_iso(post_time) - parse_iso(race["post_time"])).total_seconds())
                except (TypeError, ValueError):
                    continue
                if drift > 45 * 60:
                    continue
            if incoming <= race["field"] and (not complete or race["active"] <= incoming):
                matches.append(rid)
        return matches[0] if len(matches) == 1 else None


def local_day(course: str, utc_time: str) -> str | None:
    zone = track_info(canonical_track_code(course) or "").get("tz")
    if not zone:
        return None
    try:
        instant = datetime.fromisoformat(utc_time.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    if instant.tzinfo is None:
        return None
    return instant.astimezone(ZoneInfo(zone)).date().isoformat()


def store_observation(db, race_id: str, source: str, provider_id: str, kind: str, data: dict) -> bool:
    # A provider changing the identity mapped to a stored race is a conflict, not
    # an update. The same external identifier cannot attach to two races.
    key = ["race_id", "source", "kind"]
    old = db.one("SELECT * FROM race_source_observations WHERE race_id=? AND source=? AND kind=?",
                 [race_id, source, kind])
    if old and old["provider_id"] != provider_id:
        return False
    if not old and db.one(
        "SELECT 1 FROM race_source_observations WHERE source=? AND provider_id=? AND kind=?",
        [source, provider_id, kind],
    ):
        return False
    if old and kind == "result":
        previous = {(norm_name(f["horse_name"]), f["finish_position"])
                    for f in json.loads(old["data"])["finishers"]}
        incoming = {(norm_name(f["horse_name"]), f["finish_position"]) for f in data["finishers"]}
        if not previous <= incoming:
            return False
    if old and kind == "card":
        data = {**json.loads(old["data"]), **{k: v for k, v in data.items() if v is not None}}
    db.sync("race_source_observations", [{
        "race_id": race_id, "source": source, "provider_id": provider_id, "kind": kind,
        "data": data, "updated_at": now_iso(),
    }], key=key, existing={(race_id, source, kind): old} if old else {})
    return True
