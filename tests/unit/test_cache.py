"""SHA-256 transcription cache, low-quality flag (REQ-STT-05..07, P11, SPEC §16.2)."""

import hashlib
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Engine, func, select, text

import src.agents.transcription as tr
from src.database.connection import session_scope
from src.database.models import TranscriptionCache
from src.graph.state import TranscriptionResult
from src.security.pii_redactor import redact_transcript
from tests.unit.test_transcription import CALL_ID, cfg, fake_model, intake, seg

PLANTED_SSN = "123-45-6789"
PLANTED_EMAIL = "jane.doe@example.com"


def rows(engine: Engine) -> int:
    with session_scope(engine) as s:
        return s.scalar(select(func.count()).select_from(TranscriptionCache)) or 0


def stored_json(engine: Engine) -> str:
    with session_scope(engine) as s:
        return s.scalar(select(TranscriptionCache.transcription_json)) or ""


def patch_model(monkeypatch: pytest.MonkeyPatch, model: MagicMock) -> None:
    monkeypatch.setattr(tr, "_get_whisper_model", lambda config=None: model)


def test_hash_8kb_chunks_matches_intake_hash(tmp_path: Path) -> None:
    data = bytes(range(256)) * 100  # 25,600 bytes: three full chunks and a remainder
    f = tmp_path / "a.wav"
    f.write_bytes(data)
    assert tr._compute_audio_hash(str(f)) == hashlib.sha256(data).hexdigest()


def test_hash_empty_file(tmp_path: Path) -> None:
    f = tmp_path / "e.wav"
    f.write_bytes(b"")
    assert tr._compute_audio_hash(str(f)) == hashlib.sha256(b"").hexdigest()


def test_mf_2_second_run_hits_cache(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    model = fake_model([seg(f"my ssn is {PLANTED_SSN}", 0, 2), seg("Thank you for calling", 2, 3)])
    patch_model(monkeypatch, model)
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    assert first.cached is False
    tr._save_cache(db_engine, redact_transcript(first))
    new_id = "11111111-2222-3333-4444-555555555555"
    second = tr.run_transcription(
        intake().model_copy(update={"call_id": new_id}), db_engine, config=cfg()
    )
    assert model.transcribe.call_count == 1
    assert second.cached is True
    assert second.call_id == new_id
    assert PLANTED_SSN not in second.full_text
    assert "[REDACTED_SSN]" in second.full_text


def test_cache_hit_skips_transcribe(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first)

    def boom(config: object = None) -> None:
        raise AssertionError("model must not be loaded on a cache hit")

    monkeypatch.setattr(tr, "_get_whisper_model", boom)
    hit = tr.run_transcription(intake(), db_engine, config=cfg())
    assert hit.cached is True
    assert hit.call_id == CALL_ID


def test_miss_for_other_hash(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first)
    assert tr._check_cache(db_engine, "cd" * 32, CALL_ID) is None


def test_no_engine_means_no_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    model = fake_model([seg("hello there")])
    patch_model(monkeypatch, model)
    assert tr.run_transcription(intake(), None, config=cfg()).cached is False


def test_intake_without_hash_skips_cache(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    no_hash = intake().model_copy(update={"audio_hash": None})
    result = tr.run_transcription(no_hash, db_engine, config=cfg())
    assert result.cached is False
    assert result.audio_hash == ""


def test_stored_json_has_no_planted_pii(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    patch_model(
        monkeypatch,
        fake_model([seg(f"my ssn is {PLANTED_SSN}", 0, 2), seg(f"mail {PLANTED_EMAIL}", 2, 4)]),
    )
    raw = tr.run_transcription(intake(), db_engine, config=cfg())
    assert PLANTED_SSN in raw.full_text  # the planted value really is in the raw result
    tr._save_cache(db_engine, redact_transcript(raw))
    blob = stored_json(db_engine)
    assert PLANTED_SSN not in blob
    assert PLANTED_EMAIL not in blob
    assert "[REDACTED_SSN]" in blob


def test_save_is_insert_or_ignore(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    patch_model(monkeypatch, fake_model([seg("first version")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first)
    changed = first.model_copy(update={"full_text": "second version"})
    tr._save_cache(db_engine, changed)
    assert rows(db_engine) == 1
    assert "first version" in stored_json(db_engine)


def test_saved_entry_is_not_marked_cached(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first.model_copy(update={"cached": True}))
    assert '"cached":false' in stored_json(db_engine)


def test_unreadable_cache_entry_is_a_miss(
    db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with session_scope(db_engine) as s:
        s.add(TranscriptionCache(audio_hash="ab" * 32, transcription_json="{not json"))
    with caplog.at_level(logging.WARNING):
        assert tr._check_cache(db_engine, "ab" * 32, CALL_ID) is None
    assert "unreadable" in caplog.text
    assert "not json" not in caplog.text


def test_cache_logs_no_text(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    patch_model(monkeypatch, fake_model([seg(f"ssn {PLANTED_SSN}")]))
    with caplog.at_level(logging.DEBUG):
        first = tr.run_transcription(intake(), db_engine, config=cfg())
        tr._save_cache(db_engine, redact_transcript(first))
        tr.run_transcription(intake(), db_engine, config=cfg())
    assert PLANTED_SSN not in caplog.text


def test_cached_result_validates_as_transcription_result(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    tr._save_cache(db_engine, tr.run_transcription(intake(), db_engine, config=cfg()))
    hit = tr._check_cache(db_engine, "ab" * 32, CALL_ID)
    assert isinstance(hit, TranscriptionResult)
    with session_scope(db_engine) as s:
        assert s.execute(text("select count(*) from transcription_cache")).scalar() == 1


# --- low quality (REQ-STT-05) ---


def _run(monkeypatch: pytest.MonkeyPatch, n_low: int, n_total: int, ratio: str = "0.5"):
    segs = [
        seg(f"word{i} here", i, i + 1, lp=-0.9, nsp=0.9)
        if i < n_low
        else seg(f"word{i} here", i, i + 1)
        for i in range(n_total)
    ]
    patch_model(monkeypatch, fake_model(segs))
    return tr.run_transcription(intake(), None, config=cfg(LOW_CONFIDENCE_HALT_RATIO=ratio))


def test_low_quality_above_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(monkeypatch, 3, 4).low_quality is True


def test_low_quality_at_ratio_is_not_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(monkeypatch, 2, 4).low_quality is False


def test_low_quality_below_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(monkeypatch, 1, 4).low_quality is False


def test_low_quality_empty_segments() -> None:
    assert tr._is_low_quality([], 0.5) is False
