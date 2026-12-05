"""SHA-256 transcription cache, low-quality flag (REQ-STT-05..07, P11, SPEC §16.2)."""

import hashlib
import logging
from pathlib import Path

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import SQLAlchemyError

import src.agents.transcription as tr
from src.agents.intake import run_intake
from src.database.connection import session_scope
from src.database.models import TranscriptionCache
from src.graph.state import AudioInput, TranscriptionResult
from src.security.pii_redactor import redact_transcript
from tests.conftest import make_wav_bytes
from tests.helpers import CALL_ID, cfg, fake_model, intake, patch_model, rows, seg, stored_json

VER = tr.cache_version(cfg())
PLANTED_SSN = "123-45-6789"
PLANTED_EMAIL = "jane.doe@example.com"


def test_cache_key_is_sha256_of_the_original_upload(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    """End to end: intake hashes the uploaded bytes once; that digest is the cache key."""
    data = make_wav_bytes(0.5)
    passed = run_intake(AudioInput(audio_data=data, filename="a.wav"))
    digest = hashlib.sha256(data).hexdigest()
    assert passed.audio_hash == digest
    assert passed.audio_path is not None
    assert hashlib.sha256(Path(passed.audio_path).read_bytes()).hexdigest() == digest
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    first = tr.run_transcription(passed, db_engine, config=cfg())
    tr._save_cache(db_engine, redact_transcript(first), VER)
    with session_scope(db_engine) as s:
        assert s.scalars(select(TranscriptionCache.audio_hash)).all() == [digest]


def test_mf_2_second_run_hits_cache(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    model = fake_model([seg(f"my ssn is {PLANTED_SSN}", 0, 2), seg("Thank you for calling", 2, 3)])
    patch_model(monkeypatch, model)
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    assert first.cached is False
    tr._save_cache(db_engine, redact_transcript(first), VER)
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
    tr._save_cache(db_engine, first, VER)

    def boom(config: object = None) -> None:
        raise AssertionError("model must not be loaded on a cache hit")

    monkeypatch.setattr(tr, "_get_whisper_model", boom)
    hit = tr.run_transcription(intake(), db_engine, config=cfg())
    assert hit.cached is True
    assert hit.call_id == CALL_ID


def test_miss_for_other_hash(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first, VER)
    assert tr._check_cache(db_engine, "cd" * 32, CALL_ID, VER) is None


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
    tr._save_cache(db_engine, redact_transcript(raw), VER)
    blob = stored_json(db_engine)
    assert PLANTED_SSN not in blob
    assert PLANTED_EMAIL not in blob
    assert "[REDACTED_SSN]" in blob


def test_save_is_insert_or_ignore(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    patch_model(monkeypatch, fake_model([seg("first version")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first, VER)
    changed = first.model_copy(update={"full_text": "second version"})
    tr._save_cache(db_engine, changed, VER)
    assert rows(db_engine) == 1
    assert "first version" in stored_json(db_engine)


def test_saved_entry_is_not_marked_cached(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first.model_copy(update={"cached": True}), VER)
    assert '"cached":false' in stored_json(db_engine)


def test_unreadable_cache_entry_is_a_miss(
    db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with session_scope(db_engine) as s:
        s.add(TranscriptionCache(audio_hash="ab" * 32, transcription_json="{not json"))
    with caplog.at_level(logging.WARNING):
        assert tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER) is None
    assert "unreadable" in caplog.text
    assert "not json" not in caplog.text


def test_cache_logs_no_text(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    patch_model(monkeypatch, fake_model([seg(f"ssn {PLANTED_SSN}")]))
    with caplog.at_level(logging.DEBUG):
        first = tr.run_transcription(intake(), db_engine, config=cfg())
        tr._save_cache(db_engine, redact_transcript(first), VER)
        tr.run_transcription(intake(), db_engine, config=cfg())
    assert PLANTED_SSN not in caplog.text


def test_cached_result_validates_as_transcription_result(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    tr._save_cache(db_engine, tr.run_transcription(intake(), db_engine, config=cfg()), VER)
    hit = tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER)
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


# --- cache versioning (ADR-017) ---


def _put_raw(engine: Engine, payload: str, audio_hash: str = "ab" * 32) -> None:
    with session_scope(engine) as s:
        s.add(TranscriptionCache(audio_hash=audio_hash, transcription_json=payload))


def _result_json(version: str | None) -> str:
    import json

    result = TranscriptionResult(
        call_id=CALL_ID,
        audio_hash="ab" * 32,
        segments=[],
        full_text="hello there",
        language="en",
        duration=1.0,
        avg_confidence=0.9,
        low_quality=False,
        cached=False,
    )
    data = json.loads(result.model_dump_json())
    if version is not None:
        data["cache_version"] = version
    return json.dumps(data)


def test_version_string_has_redactor_transcript_model_and_beam() -> None:
    from src.security.pii_redactor import REDACTOR_VERSION

    assert tr.cache_version(cfg(WHISPER_MODEL_SIZE="base", WHISPER_BEAM_SIZE="3")) == (
        f"r{REDACTOR_VERSION}-t{tr.TRANSCRIPT_VERSION}-base-b3"
    )


def test_row_without_version_is_a_miss_and_purged(db_engine: Engine) -> None:
    _put_raw(db_engine, _result_json(None))
    assert tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER) is None
    assert rows(db_engine) == 0


def test_row_with_old_version_is_a_miss_and_purged(db_engine: Engine) -> None:
    _put_raw(db_engine, _result_json("r1-tiny-b1"))
    assert tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER) is None
    assert rows(db_engine) == 0


def test_same_version_is_a_hit_and_kept(db_engine: Engine) -> None:
    _put_raw(db_engine, _result_json(VER))
    hit = tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER)
    assert hit is not None
    assert hit.cached is True
    assert rows(db_engine) == 1


def test_fresh_save_works_after_stale_miss(db_engine: Engine) -> None:
    _put_raw(db_engine, _result_json("r1-tiny-b1"))
    assert tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER) is None
    fresh = TranscriptionResult.model_validate_json(_result_json(None)).model_copy(
        update={"full_text": "fresh text"}
    )
    tr._save_cache(db_engine, fresh, VER)
    assert "fresh text" in stored_json(db_engine)
    hit = tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER)
    assert hit is not None
    assert hit.full_text == "fresh text"


def test_changing_model_size_is_a_miss(monkeypatch: pytest.MonkeyPatch, db_engine: Engine) -> None:
    patch_model(monkeypatch, fake_model([seg("hello there")]))
    first = tr.run_transcription(intake(), db_engine, config=cfg())
    tr._save_cache(db_engine, first, VER)
    model = fake_model([seg("hello again")])
    patch_model(monkeypatch, model)
    again = tr.run_transcription(intake(), db_engine, config=cfg(WHISPER_MODEL_SIZE="base"))
    assert again.cached is False
    assert model.transcribe.call_count == 1


def test_version_key_is_not_part_of_the_returned_model(db_engine: Engine) -> None:
    _put_raw(db_engine, _result_json(VER))
    hit = tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER)
    assert hit is not None
    assert "cache_version" not in hit.model_dump()


# --- S8c: unreadable rows are purged; DB errors degrade to a miss ---
@pytest.mark.parametrize(
    "payload",
    ["{not json", f'{{"cache_version": "{VER}", "call_id": 5}}'],
    ids=["bad_json", "failed_validation"],
)
def test_unreadable_row_is_purged_so_a_fresh_save_lands(db_engine: Engine, payload: str) -> None:
    _put_raw(db_engine, payload)
    assert tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER) is None
    assert rows(db_engine) == 0
    tr._save_cache(db_engine, TranscriptionResult.model_validate_json(_result_json(None)), VER)
    hit = tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER)
    assert hit is not None
    assert hit.full_text == "hello there"


class _BoomError(SQLAlchemyError):
    """A DB failure whose message must never reach the log (P11)."""


def _raise_boom(*_args: object, **_kwargs: object) -> None:
    raise _BoomError("secret-detail 123-45-6789")


def test_db_error_on_cache_read_is_a_miss_and_logs_class_only(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(tr, "session_scope", _raise_boom)
    with caplog.at_level(logging.DEBUG):
        assert tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER) is None
    assert "_BoomError" in caplog.text
    assert "secret-detail" not in caplog.text and "123-45-6789" not in caplog.text


@pytest.mark.parametrize("payload", ["{not json", "STALE"], ids=["unreadable", "stale"])
def test_db_error_on_purge_is_a_miss_and_logs_class_only(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Engine,
    caplog: pytest.LogCaptureFixture,
    payload: str,
) -> None:
    _put_raw(db_engine, _result_json("r1-tiny-b1") if payload == "STALE" else payload)
    monkeypatch.setattr(tr, "_purge_stale", _raise_boom)
    with caplog.at_level(logging.DEBUG):
        assert tr._check_cache(db_engine, "ab" * 32, CALL_ID, VER) is None
    assert "_BoomError" in caplog.text
    assert "secret-detail" not in caplog.text


def test_db_error_in_cache_does_not_fail_transcription(
    monkeypatch: pytest.MonkeyPatch, db_engine: Engine
) -> None:
    model = fake_model([seg("hello there")])
    patch_model(monkeypatch, model)
    monkeypatch.setattr(tr, "session_scope", _raise_boom)
    result = tr.run_transcription(intake(), db_engine, config=cfg())
    assert result.cached is False
    assert result.full_text == "hello there"
    assert model.transcribe.call_count == 1
