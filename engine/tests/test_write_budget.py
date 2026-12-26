"""D1 write budget: unchanged data costs no writes, meaningful changes are kept, and the
quota levels gate what may write. See docs/D1_BUDGET.md."""
import copy
from datetime import datetime, timedelta, timezone

import pytest

from reinman import cli, ingest, predict, quota
from reinman.util import to_iso


def _future(minutes):
    return to_iso(datetime.now(timezone.utc) + timedelta(minutes=minutes))


def _card(post, odds=(2.0, 3.0, 5.0, 8.0), track="AQU", d="2026-11-24", pools=False):
    runners = []
    for i, o in enumerate(odds):
        rn = {"program_number": str(i + 1), "post_position": i + 1, "horse_id": f"h{i}",
              "horse_name": f"Horse {i + 1}", "jockey_name": f"Rider, J{i}", "trainer_name": f"Coach, T{i}",
              "ml_odds": [1.5, 3.0, 5.0, 8.0][i], "live_odds": o, "scratched": False}
        if pools:
            rn.update(win_pool=1000.0 * (i + 1), place_pool=500.0, show_pool=300.0)
        runners.append(rn)
    return {"meet": {"meet_id": f"{track}-{d}", "track_id": track, "track_name": track, "race_date": d},
            "races": [{"race_number": 1, "post_time": post, "surface": "D", "distance_yards": 1320,
                       "track_condition": "Fast", "purse": 20000, "is_cancelled": False, "changes": [],
                       "runners": runners}]}


def _writes(db, fn):
    before = db.rows_written
    fn()
    return db.rows_written - before


def test_identical_card_writes_nothing(db):
    card = _card(_future(120))
    assert _writes(db, lambda: ingest.store_card(db, card, "puntersedge")) > 0
    assert _writes(db, lambda: ingest.store_card(db, copy.deepcopy(card), "puntersedge")) == 0
    assert db.scalar("SELECT COUNT(*) FROM odds_snapshots") == 4


def test_blank_source_fields_do_not_erase_stored_ones(db):
    card = _card(_future(120))
    ingest.store_card(db, card, "puntersedge")
    db.execute("UPDATE races SET temp_f=51, precip_pct=10")
    assert _writes(db, lambda: ingest.store_card(db, copy.deepcopy(card), "puntersedge")) == 0
    assert db.scalar("SELECT temp_f FROM races") == 51


def test_small_far_move_is_used_but_not_stored(db):
    post = _future(180)
    ingest.store_card(db, _card(post), "puntersedge")
    fresh = {}
    written = _writes(db, lambda: ingest.store_card(db, _card(post, odds=(2.1, 3.0, 5.0, 8.0)),
                                                   "puntersedge", fresh))
    assert written == 0
    assert db.scalar("SELECT live_odds FROM runners WHERE program_number='1'") == 2.0
    assert fresh["AQU-20261124-1"]["odds"]["1"] == 2.1  # this run's predictions see the real read


def test_big_far_move_is_stored(db):
    post = _future(180)
    ingest.store_card(db, _card(post), "puntersedge")
    ingest.store_card(db, _card(post, odds=(4.0, 3.0, 5.0, 8.0)), "puntersedge")
    assert db.scalar("SELECT live_odds FROM runners WHERE program_number='1'") == 4.0
    assert db.scalar("SELECT COUNT(*) FROM odds_snapshots WHERE program_number='1'") == 2


def test_near_post_any_change_snapshots_whole_race(db):
    post = _future(10)
    ingest.store_card(db, _card(post), "puntersedge")
    ingest.store_card(db, _card(post, odds=(2.1, 3.0, 5.0, 8.0)), "puntersedge")
    assert db.scalar("SELECT live_odds FROM runners WHERE program_number='1'") == 2.1
    assert db.scalar("SELECT COUNT(*) FROM odds_snapshots") == 8  # a consistent line at each step
    ingest.store_card(db, _card(post, odds=(2.1, 3.0, 5.0, 8.0)), "puntersedge")
    assert db.scalar("SELECT COUNT(*) FROM odds_snapshots") == 8  # no change, no snapshot


def test_unchanged_prediction_is_not_stored_again(db):
    post = _future(120)
    fresh = {}
    ingest.store_card(db, _card(post), "puntersedge", fresh)
    assert predict.predict_date(db, "2026-11-24", fresh=fresh)["snapshots_written"] == 1
    fresh = {}
    ingest.store_card(db, _card(post, odds=(2.0, 3.0, 5.0, 8.05)), "puntersedge", fresh)
    out = predict.predict_date(db, "2026-11-24", fresh=fresh)
    assert out["races_analyzed"] == 1 and out["snapshots_written"] == 0
    fresh = {}
    ingest.store_card(db, _card(post, odds=(9.0, 3.0, 1.2, 8.0)), "puntersedge", fresh)
    assert predict.predict_date(db, "2026-11-24", fresh=fresh)["snapshots_written"] == 1


def test_fresh_read_is_required_for_live_odds(db):
    ingest.store_card(db, _card(_future(120)), "puntersedge")
    out = predict.predict_date(db, "2026-11-24")  # no read in this run: morning line only
    assert out["snapshots_written"] == 1
    notes = db.scalar("SELECT json_extract(data_notes,'$.odds_basis') FROM predictions")
    assert notes == "morning_line"


def test_material_change_rules():
    a = {"race": {"post_time": _future(60)}, "inputs_hash": "x", "wagers": [],
         "selection": {"top1": "1", "top2": "2", "top3": "3", "most_likely": "1", "decision": "pass", "confidence": "Low"},
         "data_notes": {"odds_basis": "live", "watch": []},
         "runners": [{"program_number": "1", "win_prob": 0.40}, {"program_number": "2", "win_prob": 0.60}]}
    last = {"row": {"inputs_hash": "x", "top1": "1", "top2": "2", "top3": "3", "most_likely": "1", "decision": "pass",
                    "confidence": "Low", "data_notes": '{"odds_basis": "live", "watch": []}',
                    "created_at": to_iso(datetime.now(timezone.utc))},
            "probs": {"1": 0.405, "2": 0.595}, "wagers": set()}
    assert predict.material_change(a, None) == "first"
    assert predict.material_change(a, last) is None
    enriched_notes = {**a["data_notes"], "unavailable": ["horse_history"]}
    assert predict.material_change({**a, "data_notes": enriched_notes}, last) == "data_availability"
    assert predict.material_change(a, {**last, "probs": {"1": 0.42, "2": 0.58}}) == "probabilities"
    assert predict.material_change(a, {**last, "row": {**last["row"], "inputs_hash": "y"}}) == "inputs"
    assert predict.material_change(a, {**last, "row": {**last["row"], "top1": "2"}}) == "selection"
    near = {**a, "race": {"post_time": _future(8)}}
    old = {**last, "row": {**last["row"], "created_at": to_iso(datetime.now(timezone.utc) - timedelta(minutes=12))}}
    assert predict.material_change(near, old) == "pre_post_refresh"


@pytest.mark.parametrize("used,level", [(0, "normal"), (49_999, "normal"), (50_000, "watch"), (65_000, "defer"),
                                        (75_000, "essential"), (85_000, "pause_bulk"), (90_000, "emergency")])
def test_quota_levels(db, monkeypatch, used, level):
    monkeypatch.setenv("REINMAN_QUOTA_USED", str(used))
    assert quota.status(db)["level"] == level


def test_quota_gates(db, monkeypatch):
    monkeypatch.setenv("REINMAN_QUOTA_USED", "66000")
    assert quota.may(db, "standard") and not quota.may(db, "background") and quota.may(db, "bulk")
    monkeypatch.setenv("REINMAN_QUOTA_USED", "86000")
    assert not quota.may(db, "bulk") and quota.guard_bulk(db, "backfill")["deferred"] == "backfill"
    monkeypatch.setenv("REINMAN_QUOTA_USED", "91000")
    assert not quota.may(db, "standard") and quota.may(db, "essential") and quota.may(db, "critical")
    assert quota.predict_scope(db)["within_min"] == 30
    assert quota.odds_far_move(db) > 100  # far-from-post odds are not stored in an emergency


def test_emergency_keeps_near_post_odds(db, monkeypatch):
    monkeypatch.setenv("REINMAN_QUOTA_USED", "95000")
    post = _future(10)
    ingest.store_card(db, _card(post), "puntersedge")
    ingest.store_card(db, _card(post, odds=(2.5, 3.0, 5.0, 8.0)), "puntersedge",
                      far_move=quota.odds_far_move(db))
    assert db.scalar("SELECT live_odds FROM runners WHERE program_number='1'") == 2.5


def test_job_is_one_row_and_counts_its_writes(db):
    cli.job(db, "probe", lambda: db.execute("INSERT INTO stats_cache (key, json) VALUES ('k', '{}')") or {"ok": 1})
    rows = db.query("SELECT job, status, rows_written FROM job_runs WHERE job='probe'")
    assert rows == [{"job": "probe", "status": "ok", "rows_written": 1}]
    cli.job(db, "quiet", lambda: {"nothing": True}, quiet=True)
    assert db.scalar("SELECT COUNT(*) FROM job_runs WHERE job='quiet'") == 0


def test_stats_refresh_skips_unchanged(db):
    from reinman import performance
    performance.refresh_stats(db)
    assert _writes(db, lambda: performance.refresh_stats(db)) <= 1


def test_bulk_import_stops_at_budget_and_resumes(db, monkeypatch, tmp_path):
    import json as _json
    cards = [_card(_future(300 + i), track=f"T{i}") for i in range(6)]
    path = tmp_path / "cards.json"
    path.write_text(_json.dumps({"source": "archive", "cards": cards}))
    monkeypatch.setattr(quota, "SMALL_JOB", 10)
    monkeypatch.setenv("REINMAN_QUOTA_USED", "70000")  # defer level: bulk work yields to racing
    first = cli.do_import(db, str(path))
    assert first.get("deferred") and first["cards"] < 6
    monkeypatch.setenv("REINMAN_QUOTA_USED", "0")  # after the 00:00 UTC reset
    second = cli.do_import(db, str(path))
    assert "deferred" not in second
    assert db.scalar("SELECT COUNT(DISTINCT track_id) FROM races") == 6
    assert db.scalar("SELECT COUNT(*) FROM runners") == 24  # nothing duplicated


def test_performance_page_keeps_refreshing_under_budget_pressure(db, monkeypatch):
    # The stats cache is what the Performance page shows; it costs a handful of rows and
    # must keep up with grading at every level short of an emergency.
    from reinman import performance
    monkeypatch.setenv("REINMAN_QUOTA_USED", "86000")  # pause_bulk
    monkeypatch.setattr(cli, "today", lambda: "2026-11-24")
    monkeypatch.setattr(cli, "automatic_sources", lambda db: [])
    db.execute("INSERT INTO stats_cache (key, json, computed_at) VALUES ('overall', '{}', '2026-01-01T00:00:00Z')")
    db.execute("INSERT INTO grades (race_id, prediction_id, status, graded_at) VALUES ('X-1', 1, 'graded', '2026-11-24T20:00:00Z')")
    out = cli.monitor(db)
    assert "deferred" not in out.get("stats", {}), out.get("stats")
    assert db.scalar("SELECT computed_at FROM stats_cache WHERE key='overall'") > "2026-11-24"


def test_stables_enrichment_cooldown_is_idempotent(db, monkeypatch):
    from reinman import stables
    ingest.store_card(db, _card(_future(120)), "puntersedge")
    db.execute("UPDATE runners SET sire='Sire', extra=?", ['{"horse_identity":{"age_sex":"4/G"}}'])
    monkeypatch.setattr(stables, "enrich", lambda *args: (None, None))
    assert _writes(db, lambda: stables.refresh(db)) > 0
    assert _writes(db, lambda: stables.refresh(db)) == 0



def test_free_pp_blocked_seeds_are_idempotent(db, monkeypatch):
    from reinman import free_pp
    monkeypatch.setenv("REINMAN_QUOTA_USED", "0")
    assert _writes(db, lambda: free_pp.collect(db, {})) == len(free_pp.SEEDS)
    assert _writes(db, lambda: free_pp.collect(db, {})) == 0
    assert db.scalar("SELECT COUNT(*) FROM free_pp_urls WHERE status='blocked'") == len(free_pp.SEEDS)


def test_free_pp_duplicate_original_is_idempotent(db):
    from reinman import free_pp
    data = b"%PDF-example"
    first = free_pp.save_document(db, "https://example.com/one.pdf", data, "application/pdf")
    assert _writes(db, lambda: free_pp.save_document(db, "https://example.com/two.pdf", data, "application/pdf")) == 0
    assert db.scalar("SELECT COUNT(*) FROM documents") == 1
    assert db.scalar("SELECT COUNT(*) FROM document_file_chunks WHERE document_id=?", [first]) == 1


def test_exclude_non_races_marks_futures_once(db):
    post = _future(60)
    day = post[:10]
    ingest.store_card(db, _card(post, d=day), "puntersedge")
    futures = _card("2027-05-02T06:59:00.000Z", track="KY_DERBY_SIRE_FUTURES", d=day)
    ingest.store_card(db, futures, "puntersedge")
    out = cli.exclude_non_races(db)
    assert out["marked_not_a_race"] == [f"KY_DERBY_SIRE_FUTURES-{day.replace('-', '')}-1"]
    assert db.scalar("SELECT COUNT(*) FROM races WHERE status='not_a_race' AND is_cancelled=1") == 1
    assert db.scalar("SELECT status FROM races WHERE track_id='AQU'") == "scheduled"
    assert db.scalar("SELECT COUNT(*) FROM races") == 2  # nothing deleted
    assert _writes(db, lambda: cli.exclude_non_races(db)) == 0


def test_exclude_non_races_runs_from_the_command_line(tmp_path, monkeypatch):
    # The maintenance workflow runs `reinman exclude-non-races`; it must be a registered command.
    path = tmp_path / "r.db"
    assert cli.main(["--db", f"sqlite:///{path}", "init"]) == 0
    assert cli.main(["--db", f"sqlite:///{path}", "exclude-non-races"]) == 0
    assert cli.main(["--db", f"sqlite:///{path}", "settle-resulted-races"]) == 0


def test_race_loaded_after_its_result_is_official(db):
    # Results can arrive before the card (e.g. a card imported later). The race must still
    # count as official so training and form history see it.
    post = "2026-11-23T18:00:00.000Z"
    card = _card(post, d="2026-11-23")
    ingest.store_results(db, card["meet"], [{"race_number": 1, "finishers": [
        {"program_number": "1", "horse_name": "Horse 1", "finish_position": 1}]}], "puntersedge")
    ingest.store_card(db, card, "puntersedge")
    assert db.scalar("SELECT status FROM races WHERE race_id='AQU-20261123-1'") == "official"


def test_settle_resulted_races_repairs_stored_ones(db):
    post = "2026-11-23T18:00:00.000Z"
    card = _card(post, d="2026-11-23")
    ingest.store_card(db, card, "puntersedge")
    db.execute("INSERT INTO results (race_id, source) VALUES ('AQU-20261123-1', 'puntersedge')")
    assert db.scalar("SELECT status FROM races") == "scheduled"
    assert cli.settle_resulted_races(db)["marked_official"] == ["AQU-20261123-1"]
    assert db.scalar("SELECT status FROM races") == "official"
    assert _writes(db, lambda: cli.settle_resulted_races(db)) == 0


def test_supplemental_sources_are_idempotent_and_preserve_official_settlement(db, monkeypatch):
    from reinman.sources.racing_apis import HorseRacingAPI, SportStatsAPI, collect_source

    day = "2026-11-24"
    start = "2026-11-25T01:30:00Z"
    card = _card(start, d=day)
    ingest.store_card(db, card, "formfav")
    monkeypatch.setenv("SPORTSTATS_API_KEY", "test")
    sport = SportStatsAPI()
    race = {"id": 9999, "start_utc": start, "meeting": {"name": "Aqueduct"},
            "surface": "Turf", "distance": "6f", "runners": card["races"][0]["runners"]}
    monkeypatch.setattr(sport, "get", lambda *a, **p: {"data": [race] if p["date"] != day else []})
    assert collect_source(db, sport, day)["matched"] == 1
    assert _writes(db, lambda: collect_source(db, sport, day)) == 0
    assert db.scalar("SELECT COUNT(*) FROM races") == 1
    assert db.scalar("SELECT surface FROM races") == "D"
    race["id"] = 87654
    assert collect_source(db, sport, day)["conflicts"] == 1

    result = {"race_number": 1, "finishers": [
        {"horse_name": "Horse 2", "program_number": "2", "finish_position": 1, "win_payoff": 14.60}],
        "payoffs": [{"wager_type": "EXACTA", "base_amount": 2, "winning_numbers": "2-1",
                     "payoff_amount": 39.80}]}
    ingest.store_results(db, card["meet"], [result], "puntersedge")
    monkeypatch.setenv("HORSERACINGAPI_KEY", "test")
    source = HorseRacingAPI()
    observed = [{"horse": "Horse 1", "position": 1}, {"horse": "Horse 2", "position": 2}]
    monkeypatch.setattr(source, "get", lambda *a, **p: {"data": [{
        "country": "USA", "date": day, "course": "Aqueduct", "races": [{
            "race_id": "rc_external", "result_available": True, "finishing_order": observed,
        }],
    }]})
    assert collect_source(db, source, day)["matched"] == 1
    assert _writes(db, lambda: collect_source(db, source, day)) == 0
    assert db.scalar("SELECT source FROM results") == "puntersedge"
    assert db.scalar("SELECT win_payoff FROM result_finishers") == 14.60
    assert db.scalar("SELECT payoff_amount FROM result_payoffs") == 39.80


def test_supplemental_matching_skips_partial_and_ambiguous_sportstats_cards(db):
    from reinman.reconcile import RaceMatcher

    start = "2026-11-24T18:30:00Z"
    card = _card(start)
    race = card["races"][0]
    ingest.store_card(db, card, "puntersedge")
    matcher = RaceMatcher(db, "2026-11-24")
    assert matcher.match("Aqueduct", race["runners"][:2], post_time=start, complete=True) is None
    evening = {**race, "day_evening": "E"}
    ingest.store_card(db, {**card, "races": [evening]}, "formfav")
    matcher = RaceMatcher(db, "2026-11-24")
    assert matcher.match("Aqueduct", race["runners"], post_time=start, complete=True) is None


def test_api_horse_racing_fetches_detail_for_unsettled_card(db, monkeypatch):
    from reinman.sources.racing_apis import APIHorseRacing, collect_source

    card = _card("2026-11-24T18:30:00Z")
    ingest.store_card(db, card, "puntersedge")
    monkeypatch.setenv("APIHORSERACING_KEY", "test")
    source = APIHorseRacing()
    requested = []

    def get(path, **params):
        requested.append(path)
        if path.startswith("results/"):
            return {"data": [{"country": "USA", "date": "2026-11-24", "course": "Aqueduct", "races": [
                {"race_id": "rc_valid", "result_available": True, "name": "Race 1 - Maiden"},
                {"race_id": "rc_skip", "result_available": True, "name": "Race 9 - Maiden"},
            ]}]}
        return {"data": {"race_id": "rc_valid", "date": "2026-11-24",
                         "result": [{"horse": "Horse 1", "position": 1}, {"horse": "Horse 2", "position": 2}]}}

    monkeypatch.setattr(source, "get", get)
    assert collect_source(db, source, "2026-11-24")["matched"] == 1
    assert requested == ["results/2026-11-24", "races/rc_valid/result"]
    assert db.scalar("SELECT COUNT(*) FROM results") == 0
    assert db.scalar("SELECT status FROM races") == "scheduled"


def test_supplemental_provider_recovers_from_transient_and_missing_detail(db, monkeypatch):
    from urllib.error import HTTPError

    from reinman.sources import racing_apis

    card = _card("2026-11-24T18:30:00Z")
    ingest.store_card(db, card, "puntersedge")
    monkeypatch.setenv("APIHORSERACING_KEY", "test")
    monkeypatch.setattr(racing_apis.time, "sleep", lambda _: None)
    source = racing_apis.APIHorseRacing()
    requested = []

    def get(url, headers):
        requested.append(url)
        if len(requested) == 1:
            raise HTTPError(url, 503, "fixture", {}, None)
        if url.endswith("/results/2026-11-24"):
            return {"data": [{"country": "USA", "date": "2026-11-24", "course": "Aqueduct", "races": [
                {"race_id": rid, "result_available": True, "name": "Race 1 - Maiden"}
                for rid in ("withdrawn", "available")
            ]}]}
        if url.endswith("/withdrawn/result"):
            raise HTTPError(url, 404, "fixture", {}, None)
        return {"data": {"race_id": "available", "date": "2026-11-24",
                         "result": [{"horse": "Horse 1", "position": 1}, {"horse": "Horse 2", "position": 2}]}}

    monkeypatch.setattr(racing_apis, "authenticated_json", get)
    assert racing_apis.collect_source(db, source, "2026-11-24")["matched"] == 1
    assert source.status == "connected"
    assert source.remaining == 28
    assert len(requested) == 4


def test_supplemental_rate_limit_does_not_retry(monkeypatch):
    from urllib.error import HTTPError

    import pytest
    from reinman.sources import racing_apis

    def limited(url, _):
        raise HTTPError(url, 429, "fixture", {}, None)

    monkeypatch.setattr(racing_apis, "authenticated_json", limited)
    source = racing_apis.APIHorseRacing()
    with pytest.raises(racing_apis.ProviderError):
        source.get("results/2026-11-24")
    assert source.status == "limited"
    with pytest.raises(racing_apis.ProviderError):
        source.get("results/2026-11-25")
    assert source.remaining == 31


def test_model_promotion_is_conditional_and_repeating_it_writes_nothing(db):
    from reinman.registry import BASELINE_VERSION, promote, register

    register(db, "new-candidate", "ensemble", {}, {}, "fixture")
    assert _writes(db, lambda: promote(db, "missing", {}, BASELINE_VERSION)) == 0
    assert _writes(db, lambda: promote(db, "new-candidate", {}, "outdated")) == 0
    assert db.scalar("SELECT model_version FROM models WHERE status='champion'") == BASELINE_VERSION
    assert promote(db, "new-candidate", {}, BASELINE_VERSION)
    assert db.query("SELECT model_version,status FROM models ORDER BY model_version") == [
        {"model_version": "new-candidate", "status": "champion"},
        {"model_version": BASELINE_VERSION, "status": "retired"},
    ]
    assert _writes(db, lambda: promote(db, "new-candidate", {}, BASELINE_VERSION)) == 0


def test_changed_runner_identity_refreshes_snapshot_only_once(db):
    card = _card(_future(120))
    ingest.store_card(db, card, "fixture")
    assert predict.predict_date(db, "2026-11-24")["snapshots_written"] == 1
    card["races"][0]["runners"][0].update(horse_id="replacement", horse_name="Replacement Horse")
    ingest.store_card(db, card, "fixture")

    assert predict.predict_date(db, "2026-11-24")["snapshots_written"] == 1
    assert db.query(
        "SELECT horse_name FROM prediction_runners WHERE program_number='1' ORDER BY prediction_id"
    ) == [{"horse_name": "Horse 1"}, {"horse_name": "Replacement Horse"}]
    assert _writes(db, lambda: predict.predict_date(db, "2026-11-24")) == 0


def test_new_wager_settlement_marks_performance_cache_stale(db):
    from reinman.cli import stats_stale

    db.insert("stats_cache", {"key": "overall", "json": "{}", "computed_at": "2026-01-01T10:00:00Z"})
    assert stats_stale(db) is False
    db.insert("wager_grades", {"wager_id": 1, "status": "lost", "payout": 0,
                              "graded_at": "2026-01-01T11:00:00Z"})
    assert stats_stale(db) is True


def test_integration_health_reports_dated_requests(db, monkeypatch):
    from types import SimpleNamespace

    from reinman import integrations

    providers = ("HorseRacingAPI", "APIHorseRacing", "SportStatsAPI")
    for factory, name in zip(providers, ("horseracingapi", "apihorseracing", "sportstatsapi")):
        monkeypatch.setattr(integrations, factory,
                            lambda name=name: SimpleNamespace(name=name, remaining=32, status="connected"))
    monkeypatch.setattr(integrations, "probe", lambda *_a, **_k: "missing")

    def collect(_db, provider, _day):
        provider.remaining -= 2
        return {"matched": 1, "unmatched": 0, "conflicts": 0}

    monkeypatch.setattr(integrations, "collect_source", collect)
    report = integrations.refresh(db, "2026-11-28", "2026-11-29", "2026-11-30")
    assert report["collections"]["sportstatsapi"] == [
        {"date": day, "requests": 2, "matched": 1, "unmatched": 0, "conflicts": 0}
        for day in ("2026-11-29", "2026-11-30")
    ]


def test_r2_reconcile_and_archive_migration_rewrite_nothing(db):
    """New write paths (migration 0106): an identical second run writes 0 rows."""
    from datetime import datetime, timezone
    from reinman import archive
    from test_archive import FakeWorker, _docs, _measure
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    archive.reconcile(db, now=now, measure=_measure())
    assert _writes(db, lambda: archive.reconcile(db, now=now, measure=_measure())) == 0
    _docs(db)
    worker = FakeWorker(db)
    archive.migrate_originals(db, worker=worker)
    assert _writes(db, lambda: archive.migrate_originals(db, worker=worker)) == 0


def test_pace_simulation_shares_the_snapshot_without_repeated_writes(db):
    import json

    card = _card(_future(120))
    for i, runner in enumerate(card["races"][0]["runners"]):
        runner["extra"] = {"past_performances": [
            {"date": "2026-11-12", "track": "AQU", "finish": i + 1,
             "call_positions": [i + 1], "field_size": 4}
        ]}
    ingest.store_card(db, card, "puntersedge")
    assert predict.predict_date(db, "2026-11-24")["snapshots_written"] == 1
    pace = json.loads(db.scalar("SELECT pace FROM predictions"))["simulation"]
    assert pace["simulations"] >= 4000
    assert len(pace["runners"]) == 4
    assert _writes(db, lambda: predict.predict_date(db, "2026-11-24")) == 0

    changed = copy.deepcopy(card)
    changed["races"][0]["runners"][-1]["scratched"] = True
    ingest.store_card(db, changed, "puntersedge")
    assert predict.predict_date(db, "2026-11-24")["snapshots_written"] == 1
    latest = json.loads(db.scalar("SELECT pace FROM predictions ORDER BY prediction_id DESC LIMIT 1"))
    assert latest["simulation"]["field_size"] == 3


def test_imported_odds_require_a_fresh_observation_too(db):
    import json
    ingest.store_card(db, _card(_future(120)), "fixture-import")
    predict.predict_date(db, "2026-11-24")
    notes = json.loads(db.scalar("SELECT data_notes FROM predictions"))
    assert notes["odds_basis"] == "morning_line"
    assert db.scalar("SELECT COUNT(*) FROM prediction_runners WHERE odds_source='live'") == 0


def test_reimported_chart_does_not_rewrite_observations(db):
    from pathlib import Path

    from reinman import charts

    chart = (Path(__file__).parent / "fixtures" / "equibase_chart_prx_20261123.txt").read_text()
    assert _writes(db, lambda: charts.apply(db, chart)) > 0
    assert _writes(db, lambda: charts.apply(db, chart)) == 0


def test_free_pp_does_not_repeat_unchanged_work_within_cooldown(db, monkeypatch):
    from email.message import Message

    from reinman import free_pp

    url = "https://example.com/form"
    requests = []
    headers = Message()
    headers["ETag"] = '"fixture"'
    monkeypatch.setenv("REINMAN_QUOTA_USED", "0")
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.setattr(free_pp.time, "sleep", lambda _: None)

    def fetch(uri, limit=free_pp.MAX_BYTES, validators=None):
        requests.append((uri, validators))
        if uri.endswith("robots.txt"):
            return b"User-agent: *\nAllow: /", "text/plain", Message()
        if validators:
            return None, None, headers
        return b"<p>Index</p>", "text/html", headers

    monkeypatch.setattr(free_pp, "get", fetch)
    free_pp.collect(db, {url: "Permission fixture"})
    assert _writes(db, lambda: free_pp.collect(db, {url: "Permission fixture"})) == 0
    assert len(requests) == 2
    db.execute("UPDATE free_pp_urls SET checked_at='2020-01-01' WHERE url=?", [url])
    free_pp.collect(db, {url: "Permission fixture"})
    assert requests[-1] == (url, {"If-None-Match": '"fixture"'})
    assert db.scalar("SELECT COUNT(*) FROM documents") == 0


def test_read_quota_defers_bulk_even_when_writes_are_low(db, monkeypatch):
    monkeypatch.setenv("REINMAN_QUOTA_USED", "100")
    monkeypatch.setenv("REINMAN_READ_QUOTA_USED", "4400000")
    s = quota.status(db)
    assert s["rows_written"] == 100 and s["read_pct"] == 88
    assert s["level"] == "pause_bulk"
    assert quota.guard_bulk(db, "backfill")["deferred"] == "backfill"
    db.rows_read += 200000
    assert quota.status(db)["level"] == "emergency"


def test_no_upcoming_races_skips_history_scan(db, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("history scan should not run without upcoming races")
    monkeypatch.setattr(predict, "build_history", forbidden)
    assert predict.predict_date(db, "1900-01-01")["races_analyzed"] == 0


def test_d1_rest_budget_fails_closed(monkeypatch):
    from datetime import datetime, timezone
    from reinman.db import D1Database, D1BudgetExceeded
    from reinman import usage

    day = datetime.now(timezone.utc).date().isoformat()
    monkeypatch.setattr(usage, "account_usage", lambda *a, **k: {
        "available": True, "days": {day: {"rows_read": 3_499_900, "rows_written": 100}},
    })
    remote = D1Database("account", "db", "token")
    remote._guard_budget()
    remote.rows_read = 100
    with pytest.raises(D1BudgetExceeded, match="daily safety"):
        remote._guard_budget()
    monkeypatch.setattr(usage, "account_usage", lambda *a, **k: {"available": False})
    with pytest.raises(D1BudgetExceeded, match="analytics unavailable"):
        D1Database("account", "db", "token")._guard_budget()


def test_d1_rest_per_command_budget(monkeypatch):
    from reinman.db import D1Database, D1BudgetExceeded
    from reinman import usage

    monkeypatch.setattr(usage, "account_usage", lambda *a, **k: {"available": True, "days": {}})
    remote = D1Database("account", "db", "token")
    remote._guard_budget()
    remote.rows_read = 600_000
    with pytest.raises(D1BudgetExceeded, match="per-command"):
        remote._guard_budget()


def test_shadow_arena_records_and_grades_once_without_touching_official_picks(db, monkeypatch):
    import json
    from types import SimpleNamespace

    from reinman import model_arena
    from reinman.registry import BASELINE_VERSION, ensure_baseline, register

    monkeypatch.setenv("REINMAN_QUOTA_USED", "0")
    date = "2026-11-24"
    ingest.store_card(db, _card(_future(25)), "puntersedge")
    rid = db.scalar("SELECT race_id FROM races")
    ensure_baseline(db)
    register(db, "logit-shadow", "ensemble", {"kind": "market_baseline"}, {}, "", status="rejected")
    register(db, "second-shadow", "ensemble", {"kind": "market_baseline"}, {}, "", status="retired")

    predict.predict_date(db, date)
    a = db.one("SELECT * FROM model_arena_races")
    assert a["race_id"] == rid
    assert a["champion"] == BASELINE_VERSION
    assert set(json.loads(a["forecasts"])) == {BASELINE_VERSION, "logit-shadow", "second-shadow"}
    assert a["captured_at"] < a["post_time"]
    assert db.query("SELECT DISTINCT model_version FROM predictions") == [{"model_version": BASELINE_VERSION}]
    # Same card, forecasts, and feed inputs: no duplicate or shadow rewrite.
    assert _writes(db, lambda: predict.predict_date(db, date)) == 0
    arow = {k: a[k] for k in ("race_id", "captured_at", "post_time", "champion", "odds_basis", "forecasts")}
    assert _writes(db, lambda: model_arena.record(db, [arow])) == 0
    assert model_arena.settle(db, lambda _: pytest.fail("cannot grade before post")) == 0
    monkeypatch.setattr(model_arena, "now_iso", lambda: _future(35))
    db.insert("results", {"race_id": rid, "source": "test"})
    result = SimpleNamespace(cancelled=False, official=True, race={"post_time": a["post_time"]}, scratched_programs=set(), fin=[
        {"program_number": str(i), "finish_position": i} for i in range(1, 5)
    ])
    assert model_arena.settle(db, lambda _: result) == 1
    assert _writes(db, lambda: model_arena.settle(db, lambda _: result)) == 0
    king = db.one("SELECT * FROM model_arena_totals WHERE model_version=? AND opponent=''", [BASELINE_VERSION])
    ch = db.one("SELECT * FROM model_arena_totals WHERE model_version='logit-shadow' AND opponent=?", [BASELINE_VERSION])
    assert king["races"] == 1  # not counted twice despite two challengers
    assert ch["races"] == 1 and ch["opponent_wins"] == king["wins"] == 1
    assert ch["opponent_loss"] == pytest.approx(king["loss"])
    assert db.scalar("SELECT COUNT(*) FROM grades") == 0


def test_shadow_arena_skips_under_quota_pressure_and_after_post(db, monkeypatch):
    from reinman import model_arena
    from reinman.registry import ensure_baseline, register

    monkeypatch.setenv("REINMAN_QUOTA_USED", "70000")
    ingest.store_card(db, _card(_future(10)), "puntersedge")
    ensure_baseline(db)
    register(db, "logit-shadow", "ensemble", {"kind": "market_baseline"}, {}, "", status="rejected")
    predict.predict_date(db, "2026-11-24")
    assert db.scalar("SELECT COUNT(*) FROM predictions") == 1
    assert db.scalar("SELECT COUNT(*) FROM model_arena_races") == 0
    assert not model_arena.enabled(db)

    monkeypatch.setenv("REINMAN_QUOTA_USED", "0")
    rid = db.scalar("SELECT race_id FROM races")
    post = _future(-1)
    db.execute("UPDATE races SET post_time=? WHERE race_id=?", [post, rid])
    assert _writes(db, lambda: model_arena.record(db, [{"race_id": rid, "captured_at": _future(-2),
        "post_time": post, "champion": "king", "odds_basis": "morning_line", "forecasts": "{}"}])) == 0


def test_shadow_arena_does_not_grade_unmatched_starters_or_late_scratches():
    from types import SimpleNamespace

    from reinman import model_arena

    forecasts = {"king": {"p": {"1": .6, "2": .4}, "picks": ["1", "2"]}}
    partial = SimpleNamespace(official=True, cancelled=False, scratched_programs=set(), fin=[
        {"program_number": "1", "finish_position": 1}])
    assert model_arena.score(forecasts, partial) is None
    partial.fin.append({"program_number": "2", "finish_position": 2})
    partial.scratched_programs = {"2"}
    assert model_arena.score(forecasts, partial) is None


def test_d1_reserve_throttles_optional_jobs_before_hard_stop(monkeypatch):
    from reinman.db import D1Database
    d1 = D1Database("account", "db", "token")
    monkeypatch.setenv("REINMAN_QUOTA_USED", "1500")
    monkeypatch.setenv("REINMAN_READ_QUOTA_USED", "2800000")
    assert not quota.may(d1, "background")
    assert quota.guard_bulk(d1, "train")
    assert not quota.may(d1, "standard")
    assert quota.may(d1, "stats")
    assert quota.may(d1, "critical")

    monkeypatch.setenv("REINMAN_READ_QUOTA_USED", "100")
    monkeypatch.setenv("REINMAN_QUOTA_USED", "70000")
    assert not quota.may(d1, "stats")
    assert quota.may(d1, "critical")


def test_monitor_keeps_raceday_prediction_with_optional_work_paused(db, monkeypatch):
    monkeypatch.setenv("REINMAN_QUOTA_USED", "1500")
    monkeypatch.setenv("REINMAN_READ_QUOTA_USED", "3050000")
    monkeypatch.setattr(cli, "today", lambda: "2026-11-24")
    monkeypatch.setattr(cli, "automatic_sources", lambda _: [])
    ingest.store_card(db, _card(_future(30)), "puntersedge")
    out = cli.monitor(db)
    assert out["documents"]["deferred"] and out["news"]["deferred"]
    assert out["stats"]["deferred"]
    assert out["predict"]["snapshots_written"] == 1
    assert "grade" in out


def test_live_history_skips_payout_query_but_dataset_keeps_it(db, monkeypatch):
    from reinman import features
    ingest.store_card(db, _card(_future(30)), "puntersedge")
    queries = []
    original = db.query

    def record(sql, params=()):
        queries.append(sql)
        return original(sql, params)

    monkeypatch.setattr(db, "query", record)
    features.build_history(db, "2026-11-25")
    assert not any("JOIN races ra" in sql and "result_payoffs" in sql for sql in queries)
    features.load_races(db, end="2026-11-24")
    assert any("JOIN races ra" in sql and "result_payoffs" in sql for sql in queries)


def test_daily_only_defers_prestart_cap(monkeypatch, tmp_path):
    from reinman.db import D1DailyBudgetReached, D1Database
    d1 = D1Database("account", "db", "token")
    out = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(cli, "connect", lambda _: d1)

    def cap():
        raise D1DailyBudgetReached("Daily cap")

    monkeypatch.setattr(d1, "preflight", cap)
    assert cli.main(["daily"]) == 0
    assert out.read_text() == "deferred=true\n"

    monkeypatch.setattr(d1, "preflight", lambda: None)
    monkeypatch.setattr(cli, "ensure_baseline", lambda _: cap())
    monkeypatch.setattr("sys.argv", ["reinman", "daily"])
    assert cli.entrypoint() == 1


def test_d1_process_reserve_defers_optional_work_but_not_raceday(monkeypatch):
    from reinman.db import D1Database
    db = D1Database("account", "db", "token")
    monkeypatch.setenv("REINMAN_QUOTA_USED", "100")
    monkeypatch.setenv("REINMAN_READ_QUOTA_USED", "100")
    db.rows_read = 421_000
    assert not quota.may(db, "stats")
    assert not quota.may(db, "standard")
    assert not quota.may(db, "background")
    assert quota.may(db, "critical")
    db.rows_read = 0
    db.rows_written = 15_000
    assert not quota.may(db, "stats")
    assert quota.may(db, "critical")
    db.rows_written = 0
    assert quota.may(db, "stats")
    assert quota.may(db, "standard")
