"""Document scanning. The program text below is a hand-written TEST fixture."""
import json
from datetime import datetime, timedelta, timezone

from reinman import documents, ingest
from reinman.util import to_iso

PROGRAM = """FINGER LAKES  Race 3   November 26, 2026
1  Morning Thunder (L)   Jockey: A. Rider   Trainer: B. Trainer
   Workouts: Nov15 FL 4f ft :49.20 B 12/31   Nov8 FL 3f ft :36.40 H 2/9
   Last out 3rd, wide trip
2  Silver Comet   Jockey: C. Rider
   Workouts: Nov18 FL 5f gd 1:01.40 B 4/11
3  Quiet Harbor  SCRATCHED - vet
4  Lucky Seven Stars
   Bumped at the start last time.
$2 Exacta (1-2) Paid $45.60
"""


def _card():
    post = to_iso(datetime.now(timezone.utc) + timedelta(hours=3))
    names = ["Morning Thunder", "Silver Comet", "Quiet Harbor", "Lucky Seven Stars", "Ab"]
    return {"meet": {"meet_id": "FL-2026-11-26", "track_id": "FL", "track_name": "Finger Lakes",
                     "race_date": "2026-11-26"},
            "races": [{"race_number": 3, "post_time": post, "surface": "D", "distance_yards": 1320,
                       "is_cancelled": False, "changes": [],
                       "runners": [{"program_number": str(i + 1), "post_position": i + 1,
                                    "horse_id": f"h{i}", "horse_name": n, "ml_odds": 3.0 + i,
                                    "live_odds": None, "scratched": False} for i, n in enumerate(names)]}]}


def _upload(db, text, **kw):
    doc_id = db.insert("documents", {"filename": kw.get("filename", "program.pdf"), "chars": len(text),
                                     "race_date": kw.get("race_date"), "track_id": kw.get("track_id"),
                                     "research_only": kw.get("research_only", 0)})
    for i in range(0, len(text), 50):
        db.insert("document_chunks", {"document_id": doc_id, "seq": i // 50, "text": text[i:i + 50]})
    return doc_id


def test_program_is_linked_and_mined(db):
    ingest.store_card(db, _card(), "test")
    doc_id = _upload(db, PROGRAM, race_date="2026-11-26")
    assert documents.process_pending(db) == {"processed": 1, "errors": 0}
    doc = db.one("SELECT * FROM documents WHERE id=?", [doc_id])
    s = json.loads(doc["summary"])
    assert doc["status"] == "processed" and s["races_linked"] == ["FL-20261126-3"]
    assert s["horses_matched"] == 4          # "Ab" is too short to match safely
    assert s["workouts"] == 3 and s["workouts_applied_to_cards"] == 3
    assert s["payouts"] == 1 and s["scratch_mentions"] == 1
    extra = json.loads(db.scalar("SELECT extra FROM runners WHERE race_id='FL-20261126-3' AND program_number='1'"))
    w = sorted(extra["workouts"], key=lambda x: x["date"])
    assert [(x["date"], x["distance_yards"], x["rank"], x["of"]) for x in w] == [
        ("2026-11-08", 660, 2, 9), ("2026-11-15", 880, 12, 31)]
    passage = db.scalar("SELECT text FROM document_notes WHERE kind='passage' AND program_number='4'")
    assert "Bumped at the start" in passage and "Silver Comet" not in passage
    pay = json.loads(db.scalar("SELECT data FROM document_notes WHERE kind='payout'"))
    assert pay["wager_type"] == "EXACTA" and pay["payoff_amount"] == 45.6 and pay["winning_numbers"] == "1-2"
    # re-running does not reprocess or duplicate
    assert documents.process_pending(db) == {"processed": 0, "errors": 0}


def test_legacy_research_flag_does_not_exclude_workouts(db):
    ingest.store_card(db, _card(), "test")
    _upload(db, PROGRAM, race_date="2026-11-26", research_only=1)
    documents.process_pending(db)
    assert len(json.loads(db.scalar("SELECT extra FROM runners WHERE program_number='1'"))["workouts"]) == 2
    assert db.scalar("SELECT COUNT(*) FROM document_notes WHERE kind='workout'") == 3


def test_unrelated_text_links_nothing(db):
    ingest.store_card(db, _card(), "test")
    _upload(db, "Morning thunder is expected over the lake. Nothing else here.")
    documents.process_pending(db)
    s = json.loads(db.scalar("SELECT summary FROM documents"))
    assert s["races_linked"] == [] and s["horses_matched"] == 0


def test_canonical_json_upload_imports_cards(db):
    _upload(db, json.dumps({"cards": [_card()], "results": []}), filename="cards.json")
    documents.process_pending(db)
    assert db.scalar("SELECT COUNT(*) FROM runners") == 5
    assert json.loads(db.scalar("SELECT summary FROM documents"))["canonical_import"] is True


def test_dates_found_in_text():
    assert documents.dates_in("Card for 11/26/2026 and November 27, 2026 (2026-11-28)") == {
        "2026-11-26", "2026-11-27", "2026-11-28"}

def test_pocket_pp_waits_for_the_exact_card(db):
    doc_id = _upload(db, "FL-11/26/2026-3\n" + PROGRAM)
    assert documents.process_pending(db) == {"processed": 0, "errors": 0}
    assert db.scalar("SELECT status FROM documents WHERE id=?", [doc_id]) == "waiting"
    wrong = _card()
    wrong["races"][0]["race_number"] = 4
    ingest.store_card(db, wrong, "test")
    assert documents.process_pending(db) == {"processed": 0, "errors": 0}
    ingest.store_card(db, _card(), "test")
    assert documents.process_pending(db) == {"processed": 1, "errors": 0}
    summary = json.loads(db.scalar("SELECT summary FROM documents WHERE id=?", [doc_id]))
    assert summary["races_linked"] == ["FL-20261126-3"]

def test_supported_pdf_program_creates_a_card_with_no_feed(db, monkeypatch):
    layout = """MAKE SELECTION BY PROGRAM NUMBER     PAST PERFORMANCES
    Owner and trainer    MORNING THUNDER   2026: 4 1 0 0
   1 MORNING THUNDER 51
  5-2
  Workout(s): 15 Nov 26 FL 4F ft :49.20b 12/31
    Owner and trainer    SILVER COMET   2026: 3 0 0 1
   2 SILVER COMET 45
  3-1
FL-11/26/2026-3
"""
    doc_id = _upload(db, "%PDF-1.3 binary mislabeled as text", filename="FL_4x9PPs")
    original = b"%PDF-1.3 original"
    db.insert("document_file_chunks", {"document_id": doc_id, "seq": 0, "bytes": original})

    def extract(data):
        assert data == original
        return layout

    monkeypatch.setattr(documents.programs, "pdf_layout", extract)
    assert documents.process_pending(db) == {"processed": 1, "errors": 0}
    race = db.one("SELECT source, post_time FROM races WHERE race_id='FL-20261126-3'")
    assert race == {"source": "uploaded_program", "post_time": None}
    runners = db.query("SELECT horse_name, ml_odds, extra FROM runners ORDER BY program_number")
    assert [(r["horse_name"], r["ml_odds"]) for r in runners] == [("MORNING THUNDER", 2.5), ("SILVER COMET", 3)]
    summary = json.loads(db.scalar("SELECT summary FROM documents WHERE id=?", [doc_id]))
    assert summary["race_cards_imported"] == ["FL-20261126-3"]
    assert summary["races_linked"] == ["FL-20261126-3"]


def test_program_reuses_card_when_track_was_stored_under_old_vendor_code(db):
    existing = _card()
    existing["meet"].update(track_id="FINGER_LAKES", track_name="Finger Lakes")
    ingest.store_card(db, existing, "test")
    uploaded = _card()
    imported, linked = documents._store_program_cards(db, [uploaded])
    assert imported == []
    assert linked == {"FINGER_LAKES-20261126-3"}
    assert db.scalar("SELECT COUNT(*) FROM races") == 1
    doc_id = _upload(db, PROGRAM)
    summary = documents.scan(db, {"id": doc_id, "program_race_ids": linked}, PROGRAM)
    assert summary["races_linked"] == ["FINGER_LAKES-20261126-3"]


def test_csv_entry_table_creates_race_and_adds_missing_fields(db):
    head = "Track,Race Date,Race,Program,Horse,Post Time,Distance,Surface,Jockey,Trainer,Weight,Morning Line\n"
    rows = (
        "Finger Lakes,2026-11-26,3,1,Morning Thunder,1:00 PM,6 furlongs,Dirt,A Rider,B Trainer,120,5/2\n"
        "Finger Lakes,2026-11-26,3,2,Silver Comet,1:00 PM,6 furlongs,Dirt,C Rider,D Trainer,122,3/1\n"
    )
    doc_id = _upload(db, head + rows, filename="card.csv")
    assert documents.process_pending(db) == {"processed": 1, "errors": 0}
    race = db.one("SELECT post_time,distance_yards,surface FROM races")
    assert race == {"post_time": "2026-11-26T18:00:00.000Z", "distance_yards": 1320, "surface": "D"}
    assert db.scalar("SELECT weight FROM runners WHERE program_number='1'") == 120
    assert "FL-20261126-3" in db.scalar("SELECT summary FROM documents WHERE id=?", [doc_id])

    _upload(db, head + rows.replace("120,5/2", "125,9/2"), filename="update.csv")
    documents.process_pending(db)
    assert db.scalar("SELECT COUNT(*) FROM races") == 1
    assert db.scalar("SELECT weight FROM runners WHERE program_number='1'") == 120


def test_partial_extract_only_enriches_a_complete_card(db):
    partial = """Finger Lakes | 2026-11-26
Scheduled races: 8 | First post ET: 12:10 PM
STATUS: PARTIAL EXTRACT ONLY. Not a complete race card.
Race 3 | claiming $5,000 | purse $13,700 | 6f dirt
1 | Morning Thunder | 41,34,53 | A Rider | B Trainer | 5/2
2 | Incorrect Horse | 48,42,43 | C Rider | D Trainer | 3/1
Reported scratch: Race 3 Quiet Harbor
"""
    doc_id = _upload(db, partial, filename="finger-lakes.txt")
    documents.process_pending(db)
    assert db.scalar("SELECT COUNT(*) FROM races") == 0
    assert "Partial extract recognized" in db.scalar("SELECT summary FROM documents WHERE id=?", [doc_id])
    ingest.store_card(db, _card(), "official_program")
    db.execute("UPDATE documents SET status='pending' WHERE id=?", [doc_id])
    documents.process_pending(db)
    summary = json.loads(db.scalar("SELECT summary FROM documents WHERE id=?", [doc_id]))
    assert summary["races_linked"] == ["FL-20261126-3"]
    assert summary["partial_conflicts"] == [3]
    assert summary["horses_matched"] == 1
    assert db.scalar("SELECT COUNT(*) FROM runners") == 5
    assert db.scalar("SELECT scratched FROM runners WHERE program_number='3'") == 0
    assert db.scalar("SELECT COUNT(*) FROM document_notes WHERE kind='scratch report'") == 1


def test_ready_count_and_job_guards(db, monkeypatch, tmp_path):
    from reinman import cli
    assert documents.ready_count(db) == 0
    _upload(db, "nothing to see here, just a note about the weather")
    assert documents.ready_count(db) == 1
    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert cli.documents_ready(db) == {"ready": 1}
    assert out.read_text() == "ready=1\n"
    calls = []
    first = cli.guarded(db, "daily_cycle", 12, False, lambda: calls.append(1) or {"ran": True})
    assert first == {"ran": True}
    assert "skipped" in cli.guarded(db, "daily_cycle", 12, False, lambda: calls.append(2))
    assert cli.guarded(db, "daily_cycle", 12, True, lambda: calls.append(3) or {"ran": True}) == {"ran": True}
    assert calls == [1, 3]


def test_overlapping_entry_rows_preserve_nonconflicting_fields():
    from reinman.document_tables import table_cards

    tables = [[
        ["Track", "Date", "Race", "Program", "Horse", "Jockey", "Trainer", "Weight", "Post Time"],
        ["AQU", "2026-11-24", "1", "1", "First Horse", "Jane Doe", "", "120", "1:00 PM"],
        ["AQU", "2026-11-24", "1", "1", "FIRST HORSE", "", "Joe Doe", "122", "2:00 PM"],
        ["AQU", "2026-11-24", "1", "2", "Second Horse", "", "", "", ""],
    ]]
    race = table_cards(tables, {})[0]["races"][0]
    runner = race["runners"][0]
    assert runner["jockey_name"] == "Jane Doe"
    assert runner["trainer_name"] == "Joe Doe"
    assert runner["weight"] is None
    assert race["post_time"] is None


def test_semicolon_csv_with_bom_and_quoted_names_builds_cards():
    from reinman.document_formats import read_document
    from reinman.document_tables import table_cards

    text = '\ufeffTrack;Race Date;Race Number;Program;Horse;Trainer\n'
    text += 'AQU;2026-11-24;1;1;First Horse;"Doe, Jane"\n'
    text += 'AQU;2026-11-24;1;2;Second Horse;"Doe, John"\n'
    _, tables = read_document("entries.csv", text.encode("utf-8"), text)
    race = table_cards(tables, {})[0]["races"][0]
    assert [runner["trainer_name"] for runner in race["runners"]] == ["Doe, Jane", "Doe, John"]
