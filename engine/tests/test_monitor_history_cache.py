"""Read-saving cache must never change prediction inputs or hide a history correction."""
import json

import numpy as np
import pytest

from reinman import features, history_cache, ingest, predict
from test_write_budget import _card, _future


BEFORE = "2026-11-25"
OLD = "AQU-20261123-1"
YESTERDAY = "AQU-20261124-1"
NOW = "AQU-20261125-1"


@pytest.fixture
def cards(db):
    for d in ("2026-11-23", "2026-11-24", BEFORE):
        ingest.store_card(db, _card(_future(120), d=d), "fixture")
    for rid in (OLD, YESTERDAY):
        db.execute("UPDATE races SET status='official' WHERE race_id=?", [rid])
        for i in range(1, 5):
            db.insert("result_finishers", dict(race_id=rid, program_number=str(i),
                                              horse_name=f"Horse {i}", finish_position=i))
    return db


def _features(db, cached):
    h = features.build_history(db, BEFORE, use_monitor_cache=cached)
    race = db.one("SELECT * FROM races WHERE race_id=?", [NOW])
    runners = db.query("SELECT * FROM runners WHERE race_id=? ORDER BY program_number", [NOW])
    return features.featurize_race(h, race, runners)


def _equal(db):
    a, ea = _features(db, False)
    b, eb = _features(db, True)
    np.testing.assert_array_equal(a, b)
    assert ea == eb
    return b


def test_cache_hit_exact_and_no_old_source_reads(cards, monkeypatch):
    db = cards
    expected = _equal(db)
    observed = []
    query = db.query

    def record(sql, params=()):
        rows = query(sql, params)
        observed.append((sql, list(params), len(rows)))
        return rows

    monkeypatch.setattr(db, "query", record)
    actual, _ = _features(db, True)
    np.testing.assert_array_equal(expected, actual)
    assert not any("FROM chart_lines" in q or "FROM historical_winners" in q for q, _, _ in observed)
    assert any(p == ["2026-11-24", "2026-11-24"] for _, p, _ in observed)
    assert not any(p == ["0000-00-00", "2026-11-23"] for _, p, _ in observed)
    assert db.scalar("SELECT COUNT(*) FROM monitor_history_manifest WHERE ready=1") == 3


@pytest.mark.parametrize("sql,params", [
    ("UPDATE runners SET weight=115 WHERE race_id=? AND program_number='1'", [OLD]),
    ("UPDATE result_finishers SET finish_position=3 WHERE race_id=? AND program_number='1'", [OLD]),
    ("DELETE FROM result_finishers WHERE race_id=? AND program_number='1'", [OLD]),
    ("UPDATE races SET is_cancelled=1 WHERE race_id=?", [OLD]),
    ("INSERT INTO result_finishers(race_id,program_number,horse_name,finish_position) VALUES (?,?,?,?)",
     [OLD, "1", "Horse 1", 2]),
    ("UPDATE races SET race_date='2026-11-26' WHERE race_id=?", [OLD]),
])
def test_historical_correction_invalidates(cards, sql, params):
    db = cards
    _equal(db)
    db.execute(sql, params)
    assert not db.scalar("SELECT 1 FROM monitor_history_manifest WHERE kind='races'")
    _equal(db)


def test_recent_updates_do_not_invalidate_old_cache(cards):
    db = cards
    _equal(db)
    token = db.scalar("SELECT token FROM monitor_history_manifest WHERE kind='races'")
    db.execute("UPDATE result_finishers SET finish_position=4 WHERE race_id=? AND program_number='1'", [YESTERDAY])
    db.execute("UPDATE runners SET weight=120 WHERE race_id=? AND program_number='1'", [NOW])
    _equal(db)
    assert db.scalar("SELECT token FROM monitor_history_manifest WHERE kind='races'") == token


def test_chart_and_winner_changes_are_independently_invalidated(cards):
    db = cards
    _equal(db)
    db.insert("historical_winners", dict(track_id="AQU", race_date="2025-01-01", race_number=1,
        horse_key="horse 1", horse_name="Horse 1", data=json.dumps({"surface":"Dirt"}), document_id=1,
        imported_at="2026-11-25"))
    assert not db.scalar("SELECT 1 FROM monitor_history_manifest WHERE kind='winners'")
    assert db.scalar("SELECT 1 FROM monitor_history_manifest WHERE kind='charts'")
    db.insert("chart_lines", dict(horse_key="horse 1", race_date="2025-01-02", track_id="AQU", race_number=1,
        horse_name="Horse 1", data=json.dumps({"date":"2025-01-02","track":"AQU","race_number":1,"finish":1})))
    assert not db.scalar("SELECT 1 FROM monitor_history_manifest WHERE kind='charts'")
    _equal(db)


def test_corrupt_payload_is_rebuilt(cards):
    db = cards
    expected = _equal(db)
    db.execute("UPDATE monitor_history_parts SET payload='bad' WHERE kind='races'")
    actual, _ = _features(db, True)
    np.testing.assert_array_equal(expected, actual)
    assert db.scalar("SELECT payload FROM monitor_history_parts WHERE kind='races'") != "bad"


def test_partial_migration_never_uses_cache(cards):
    db = cards
    _equal(db)
    db.execute("DROP TRIGGER mhc_races_update")
    db.execute("UPDATE races SET is_cancelled=1 WHERE race_id=?", [OLD])
    assert not history_cache.available(db)
    _equal(db)


def test_invalidation_during_build_reads_fresh(cards):
    db = cards
    calls = 0
    def load():
        nonlocal calls
        calls += 1
        if calls == 1:
            db.execute("UPDATE races SET is_cancelled=1 WHERE race_id=?", [OLD])
            return ["superseded"]
        return ["fresh"]
    assert history_cache.read_through(db, "races", "2026-11-24", load) == ["fresh"]
    assert calls == 2
    assert not db.scalar("SELECT 1 FROM monitor_history_manifest WHERE kind='races'")


def test_predictions_unchanged_on_warm_cache(cards):
    db = cards
    assert predict.predict_date(db, BEFORE, use_monitor_cache=True)["snapshots_written"] == 1
    second = predict.predict_date(db, BEFORE, use_monitor_cache=True)
    assert second["races_analyzed"] == 1
    assert second["unchanged_not_stored"] == 1
    assert second["snapshots_written"] == 0


def test_cache_hit_writes_nothing(cards):
    db = cards
    _features(db, True)
    writes = db.rows_written
    _features(db, True)
    assert db.rows_written == writes


def test_day_rollover_still_includes_previous_archived_day(cards):
    db = cards
    features.build_history(db, BEFORE, use_monitor_cache=True)
    fresh = features.build_history(db, "2026-11-26")
    cached = features.build_history(db, "2026-11-26", use_monitor_cache=True)
    assert fresh.starts == cached.starts
    assert fresh.pedigrees == cached.pedigrees
    assert db.scalar("SELECT cutoff FROM monitor_history_manifest WHERE kind='races'") == BEFORE


def test_fraction_correction_is_fresh_even_with_chart_cache(cards):
    db = cards
    db.insert("chart_lines", dict(horse_key="horse 1", race_date="2026-11-23", track_id="AQU", race_number=1,
        horse_name="Horse 1", data=json.dumps({"date":"2026-11-23","track":"AQU","race_number":1,"finish":1})))
    db.insert("results", dict(race_id=OLD, source="fixture", fractions=json.dumps([20, 40])))
    a = features.build_history(db, BEFORE, use_monitor_cache=True)
    db.execute("UPDATE results SET fractions=? WHERE race_id=?", [json.dumps([22, 44]), OLD])
    b = features.build_history(db, BEFORE, use_monitor_cache=True)
    assert a.chart["horse 1"][0]["fractions"] == [20, 40]
    assert b.chart["horse 1"][0]["fractions"] == [22, 44]


@pytest.mark.parametrize("size", [None, 450_000_000, 499_000_000])
def test_no_cache_write_without_storage_headroom(cards, monkeypatch, size):
    # Emulate a D1 connection with the observed storage metadata but use the
    # migrated in-memory database to ensure no network calls are made.
    from reinman.db import D1Database
    remote = D1Database("account", "db", "token")
    remote.size_bytes = size
    monkeypatch.setattr(remote, "query", cards.query)
    monkeypatch.setattr(remote, "execute", cards.execute)
    assert history_cache.read_through(remote, "winners", "", lambda: ["fresh"]) == ["fresh"]
    assert cards.scalar("SELECT COUNT(*) FROM monitor_history_manifest") == 0


def test_large_repeated_programs_fit_losslessly_in_bounded_race_cache(cards, monkeypatch):
    import base64
    import random
    import zlib

    # Repeated large program blocks across many starts exceed zlib's window.
    block = base64.b64encode(random.Random(7).randbytes(60_000)).decode()
    rows = [{"horse_id": i, "extra": block} for i in range(100)]
    raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    monkeypatch.setattr(history_cache, "MAX_ENCODED", 100_000)
    monkeypatch.setattr(history_cache, "MAX_RACE_ENCODED", 300_000)
    assert len(base64.b64encode(zlib.compress(raw))) > history_cache.MAX_RACE_ENCODED
    assert history_cache.read_through(cards, "races", "2026-11-24", lambda: rows) == rows
    assert cards.scalar("SELECT ready FROM monitor_history_manifest WHERE kind='races'") == 1
    assert cards.scalar("SELECT payload FROM monitor_history_parts WHERE kind='races' AND part=0").startswith("xz:")
    assert cards.scalar("SELECT parts FROM monitor_history_manifest WHERE kind='races'") > 1
    writes = cards.rows_written
    assert history_cache.read_through(cards, "races", "2026-11-24",
                                     lambda: pytest.fail("warm cache read source")) == rows
    assert cards.rows_written == writes


def test_expanded_race_limit_does_not_relax_other_kinds(cards, monkeypatch):
    import base64
    import random
    rows = [base64.b64encode(random.Random(9).randbytes(4096)).decode()]
    monkeypatch.setattr(history_cache, "MAX_ENCODED", 100)
    monkeypatch.setattr(history_cache, "MAX_RACE_ENCODED", 10_000)
    assert history_cache.read_through(cards, "charts", "", lambda: rows) == rows
    assert cards.scalar("SELECT ready FROM monitor_history_manifest WHERE kind='charts'") == 0
    assert history_cache.read_through(cards, "races", "2026-11-24", lambda: rows) == rows
    assert cards.scalar("SELECT ready FROM monitor_history_manifest WHERE kind='races'") == 1


def test_race_cache_still_bypassed_if_payload_too_large(cards, monkeypatch):
    monkeypatch.setattr(history_cache, "MAX_ENCODED", 1)
    monkeypatch.setattr(history_cache, "MAX_RACE_ENCODED", 1)
    assert history_cache.read_through(cards, "races", "2026-11-24", lambda: ["fresh"]) == ["fresh"]
    assert cards.scalar("SELECT ready FROM monitor_history_manifest WHERE kind='races'") == 0
    assert cards.scalar("SELECT COUNT(*) FROM monitor_history_parts") == 0


def test_cache_storage_reserves_space_for_new_payload(cards, monkeypatch):
    from reinman.db import D1Database
    remote = D1Database("account", "db", "token")
    remote.size_bytes = history_cache.CACHE_DB_CEILING - 10
    monkeypatch.setattr(remote, "query", cards.query)
    monkeypatch.setattr(remote, "execute", cards.execute)
    assert history_cache.read_through(remote, "races", "2026-11-24", lambda: ["fresh"]) == ["fresh"]
    assert cards.scalar("SELECT COUNT(*) FROM monitor_history_parts") == 0


def test_xz_decoder_rejects_truncated_concatenated_and_oversized_payload(monkeypatch):
    import base64
    import lzma
    raw = b'a' * 100
    compressed = lzma.compress(raw, preset=3)
    for payload in [compressed[:-1], compressed + compressed]:
        with pytest.raises((ValueError, lzma.LZMAError)):
            history_cache._decode("xz:" + base64.b64encode(payload).decode())
    monkeypatch.setattr(history_cache, "MAX_RAW", 99)
    with pytest.raises(ValueError):
        history_cache._decode("xz:" + base64.b64encode(compressed).decode())
