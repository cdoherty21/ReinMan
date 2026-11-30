"""Daily collectors for three supplemental racing feeds."""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from datetime import date, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .. import quota
from ..reconcile import RaceMatcher, local_day, store_observation


class ProviderError(Exception):
    pass


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def authenticated_json(url, headers):
    request = Request(url, headers={**headers, "Accept": "application/json"})
    with build_opener(NoRedirects()).open(request, timeout=12) as response:
        return json.load(response)


def http_status(code):
    return {401: "rejected", 402: "limited", 403: "restricted",
            429: "limited"}.get(code, "unavailable")


class RacingAPI:
    auth = "X-API-Key"

    def __init__(self):
        self.key = os.getenv(self.secret, "").strip()
        self.status = "unchecked" if self.key else "missing"
        self.remaining = 32

    def get(self, path, **params):
        if not self.remaining:
            raise ProviderError
        self.remaining -= 1
        query = f"?{urlencode(params)}" if params else ""
        value = f"Bearer {self.key}" if self.auth == "Authorization" else self.key
        try:
            payload = authenticated_json(f"{self.base}/{path}{query}", {self.auth: value})
            if (not isinstance(payload, dict) or not isinstance(payload.get("data"), (dict, list))
                    or payload.get("success") is False):
                self.status = "unavailable"
                raise ProviderError
        except HTTPError as error:
            self.status = http_status(error.code)
            raise ProviderError from None
        except (OSError, URLError, ValueError):
            self.status = "unavailable"
            raise ProviderError from None
        self.status = "connected"
        return payload


def finishers(rows, name_key, position_key="position"):
    output = []
    for row in rows:
        name, position = row.get(name_key), str(row.get(position_key))
        if isinstance(name, str) and name.strip() and position.isdecimal() and int(position) > 0:
            output.append({"horse_name": name, "finish_position": int(position)})
    return sorted(output, key=lambda row: (row["finish_position"], row["horse_name"]))


def result_record(race, course, order):
    if not order or order[0]["finish_position"] != 1:
        return None
    return {
        "course": course, "provider_id": str(race["race_id"]), "kind": "result",
        "runners": order, "data": {"finishers": order},
    }


class HorseRacingAPI(RacingAPI):
    name = "horseracingapi"
    secret = "HORSERACINGAPI_KEY"
    base = "https://api.horseracingapi.org/v1"

    def collect(self, day, matcher):
        # The yesterday endpoint is available on both free and paid plans.
        page = 1
        while page <= 8:
            result = self.get("results/yesterday", country="USA", per_page=25, page=page)
            for meeting in result["data"]:
                if meeting.get("country") != "USA" or meeting.get("date") != day:
                    continue
                for race in meeting["races"]:
                    if race.get("result_available") is True:
                        order = finishers(race.get("finishing_order") or [], "horse")
                        if record := result_record(race, meeting["course"], order):
                            yield record
            next_page = result.get("meta", {}).get("next_page")
            if next_page != page + 1:
                break
            page = next_page


class APIHorseRacing(RacingAPI):
    name = "apihorseracing"
    secret = "APIHORSERACING_KEY"
    base = "https://api.apihorseracing.com/v1"

    def collect(self, day, matcher):
        for meeting in self.get(f"results/{day}")["data"]:
            if meeting.get("country") != "USA" or meeting.get("date") != day:
                continue
            for race in meeting["races"]:
                if race.get("result_available") is not True:
                    continue
                if self.remaining == 0:
                    return
                course = meeting["course"]
                # Use the listing to avoid fetching detail for races we cannot use.
                number = re.match(r"Race\s+(\d+)\b", race.get("name") or "", re.I)
                number = int(number[1]) if number else None
                if not matcher.needs_result(course, number):
                    continue
                detail = self.get(f"races/{quote(str(race['race_id']), safe='')}/result")["data"]
                if detail.get("race_id") != race["race_id"] or detail.get("date") != day:
                    continue
                if record := result_record(race, course, finishers(detail.get("result") or [], "horse")):
                    yield {**record, "race_number": number}


class SportStatsAPI(RacingAPI):
    name = "sportstatsapi"
    secret = "SPORTSTATS_API_KEY"
    base = "https://api.sportstatsapi.com/api/v1"
    auth = "Authorization"

    def collect(self, day, matcher):
        # A US evening card may have its UTC start date on the next day.
        for utc_day in (day, (date.fromisoformat(day) + timedelta(days=1)).isoformat()):
            cursor = None
            for _ in range(5):
                params = {"cursor": cursor} if cursor else {}
                payload = self.get("horse-racing/races", date=utc_day, region="usa", limit=100, **params)
                for race in payload["data"]:
                    meeting = race.get("meeting") or {}
                    start = race.get("start_utc")
                    course = meeting.get("name")
                    if not start or not course or local_day(course, start) != day or not race.get("id"):
                        continue
                    field = [r for r in race.get("runners") or [] if r.get("horse_name")]
                    if len(field) < 2:
                        continue
                    yield {
                        "course": course, "provider_id": str(race["id"]), "kind": "card",
                        "post_time": start, "runners": field,
                        "data": {"surface": race.get("surface"), "distance": race.get("distance")},
                    }
                next_cursor = payload.get("meta", {}).get("next_cursor")
                if not next_cursor or next_cursor == cursor:
                    break
                cursor = next_cursor


def collect_source(db, provider, day):
    """Reject competing provider IDs for the same race before persisting."""
    counts = {"matched": 0, "unmatched": 0, "conflicts": 0}
    groups = defaultdict(dict)
    if not provider.key:
        return counts
    matcher = RaceMatcher(db, day)
    try:
        for row in provider.collect(day, matcher):
            rid = matcher.match(row["course"], row["runners"], race_number=row.get("race_number"),
                                post_time=row.get("post_time"), complete=row["kind"] == "card")
            if rid:
                group = groups[rid, row["kind"]]
                identity = row["provider_id"]
                if identity not in group:
                    group[identity] = row
                elif group[identity] != row:
                    group[identity] = None
            else:
                counts["unmatched"] += 1
    except ProviderError:
        pass
    except (AttributeError, KeyError, TypeError, ValueError):
        provider.status = "unavailable"
    for (rid, kind), group in groups.items():
        if len(group) != 1 or next(iter(group.values())) is None:
            counts["conflicts"] += 1
            continue
        row = next(iter(group.values()))
        if not quota.may(db, "standard"):
            break
        key = row["provider_id"]
        if store_observation(db, rid, provider.name, key, kind, row["data"]):
            counts["matched"] += 1
        else:
            counts["conflicts"] += 1
    return counts
