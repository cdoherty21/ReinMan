"""Check the credentials available to the daily collectors and report safe statuses."""
from __future__ import annotations

import os
from urllib.error import HTTPError
from urllib.parse import urlencode

from .sources.racing_apis import (
    APIHorseRacing, HorseRacingAPI, SportStatsAPI, authenticated_json, collect_source, http_status,
)


def probe(secret, url, response_field, bearer=False):
    key = os.getenv(secret, "").strip()
    if not key:
        return "missing"
    headers = {"Authorization": f"Bearer {key}"} if bearer else {"X-API-Key": key}
    try:
        result = authenticated_json(url, headers)
        if not isinstance(result, dict) or response_field not in result or result.get("success") is False:
            return "unavailable"
    except HTTPError as error:
        return http_status(error.code)
    except (OSError, ValueError):
        return "unavailable"
    return "connected"


def refresh(db, yesterday, today, tomorrow):
    counts, connections = {}, {}
    for provider, days in ((HorseRacingAPI(), (yesterday,)), (APIHorseRacing(), (yesterday,)),
                           (SportStatsAPI(), (today, tomorrow))):
        reports = []
        for day in days:
            remaining = provider.remaining
            summary = collect_source(db, provider, day)
            reports.append({"date": day, "requests": remaining - provider.remaining, **summary})
        counts[provider.name] = reports
        connections[provider.name] = provider.status
    form_query = urlencode({"date": today, "country": "us", "race_code": "gallops",
                            "timezone": "America/New_York"})
    connections["formfav"] = probe("FORMFAV_API_KEY",
        f"https://api.formfav.com/v1/form/meetings?{form_query}", "meetings")
    connections["puntersedge"] = probe("PUNTERSEDGE_API_KEY",
        "https://api.puntersedge.online/v1/usage", "credits_remaining")
    connections["firecrawl"] = probe("FIRECRAWL_API_KEY",
        "https://api.firecrawl.dev/v2/team/credit-usage", "data", bearer=True)
    return {"connections": connections, "collections": counts}
