from reinman.sources.formfav import fallback_card
from reinman.tomorrow import coverage


def test_formfav_fallback_is_conservative():
    day = "2026-11-29"
    captured = "2026-11-28T23:00:00Z"
    meeting = {"country": "us", "track": "Churchill Downs"}
    card = {"raceNumber": 1, "startTime": "2026-11-29T18:00:00Z"}
    runners = [{"number": 1, "name": "Horse One", "scratched": False, "form": "321"},
               {"number": 2, "name": "Horse Two", "scratched": False}]
    payload = {"date": day, "track": meeting["track"], **card, "abandoned": False,
               "numberOfRunners": 2, "runners": runners, "distance": "1200m"}
    result = fallback_card(payload, meeting, card, day, captured)
    assert result["meet"]["track_id"] == "CD"
    race = result["races"][0]
    assert race["distance_yards"] == 1312
    assert "ml_odds" not in race["runners"][0]
    assert "weight" not in race["runners"][0]
    assert race["runners"][0]["extra"]["formfav"]["form"] == "321"
    assert fallback_card(dict(payload, numberOfRunners=3), meeting, card, day, captured) is None
    assert fallback_card(dict(payload, runners=[runners[0], runners[0]]), meeting, card, day, captured) is None
    assert fallback_card(payload, meeting, card, day, "2026-11-29T19:00:00Z") is None
    assert fallback_card(payload, dict(meeting, track="Los Alamitos"), card, day, captured) is None


def test_coverage_distinguishes_empty_and_actual_fields():
    class DB:
        def query(self, sql, params):
            assert params == ["2026-11-29"]
            return [
                {"track_id": "CD", "race_id": "one", "source": "formfav",
                 "program_number": "1", "ml_odds": None, "sire": "S", "dam": "D",
                 "extra": '{"formfav":{"last20Starts":"12"},"past_performances":[{"speed_fig":80}]}'},
                {"track_id": "CD", "race_id": "one", "source": "formfav",
                 "program_number": "2", "ml_odds": 3, "sire": None, "dam": None, "extra": None},
                {"track_id": "GP", "race_id": "two", "source": "puntersedge",
                 "program_number": None, "ml_odds": None, "sire": None, "dam": None, "extra": None},
            ]
    result = coverage(DB(), "2026-11-29")
    assert result["known_races"] == 2
    assert result["known_active_runners"] == 2
    assert result["tracks"]["CD"]["form_stats"] == 1
    assert result["tracks"]["CD"]["past_performances"] == 1
    assert result["tracks"]["GP"]["runners"] == 0


def test_prestart_cap_reports_unavailable_not_zero(monkeypatch, tmp_path):
    import json
    from reinman import tomorrow
    from reinman.db import D1DailyBudgetReached, D1Database

    d1 = D1Database("account", "db", "token")

    def cap():
        raise D1DailyBudgetReached("Daily cap")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tomorrow, "connect", lambda: d1)
    monkeypatch.setattr(d1, "preflight", cap)
    tomorrow.main()
    report = json.loads((tmp_path / "tomorrow-coverage.json").read_text())
    assert report["coverage"]["status"] == "unavailable"
    assert "known_races" not in report["coverage"]
