"""The transcription worker, with Whisper replaced by a fake model."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from recording import transcriber as transcriber_mod
from recording.transcriber import Transcriber


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def fake_model(monkeypatch):
    model = MagicMock()
    model.transcribe.return_value = (
        [SimpleNamespace(text=" hello "), SimpleNamespace(text="world ")],
        None,
    )
    factory = MagicMock(return_value=model)
    monkeypatch.setattr(transcriber_mod, "WhisperModel", factory)
    return SimpleNamespace(model=model, factory=factory)


def test_model_is_loaded_once_and_reused(fake_model):
    t = Transcriber(AsyncMock())

    assert t._load_model() is fake_model.model
    assert t._load_model() is fake_model.model
    fake_model.factory.assert_called_once()


def test_transcribe_file_joins_segment_text(fake_model):
    assert Transcriber(AsyncMock()).transcribe_file("a.ogg") == "hello world"
    _, kwargs = fake_model.model.transcribe.call_args
    assert kwargs["language"] == "en"


def test_async_transcribe_runs_off_thread(fake_model):
    assert run(Transcriber(AsyncMock()).transcribe("a.ogg")) == "hello world"


def test_eager_load_failure_is_only_a_warning(monkeypatch, caplog):
    monkeypatch.setattr(transcriber_mod, "WhisperModel", MagicMock(side_effect=OSError("no model")))

    run(Transcriber(AsyncMock())._eager_load_model())

    assert "Eager model load failed" in caplog.text


def _run_worker(t, items):
    """Queue *items*, let the worker drain them, then cancel it."""
    async def _go():
        for item in items:
            await t.enqueue(*item)
        task = asyncio.create_task(t._worker())
        await t._queue.join()
        task.cancel()
        await task

    run(_go())


def test_worker_stores_transcript_and_perf(fake_model, tmp_path):
    ogg = tmp_path / "seg.ogg"
    ogg.write_bytes(b"x")
    db = AsyncMock()
    t = Transcriber(db)

    _run_worker(t, [(str(ogg), 5, 60.0)])

    db.set_segment_transcript.assert_awaited_once_with(5, "hello world")
    method = db.log_perf.await_args.args[1]
    assert method == "transcribe"


def test_worker_marks_silence_blank_and_skips_perf_without_duration(fake_model, tmp_path):
    fake_model.model.transcribe.return_value = ([], None)
    ogg = tmp_path / "seg.ogg"
    ogg.write_bytes(b"x")
    db = AsyncMock()

    _run_worker(Transcriber(db), [(str(ogg), 6, 0)])

    db.set_segment_transcript.assert_awaited_once_with(6, "Blank")
    db.log_perf.assert_not_awaited()


def test_worker_skips_missing_files(fake_model, tmp_path, caplog):
    db = AsyncMock()

    _run_worker(Transcriber(db), [(str(tmp_path / "gone.ogg"), 7, 60.0)])

    db.set_segment_transcript.assert_not_awaited()
    assert "file not found" in caplog.text


def test_worker_survives_a_failed_transcription(fake_model, tmp_path, caplog):
    ogg = tmp_path / "seg.ogg"
    ogg.write_bytes(b"x")
    fake_model.model.transcribe.side_effect = [RuntimeError("decode"), ([SimpleNamespace(text="ok")], None)]
    db = AsyncMock()

    _run_worker(Transcriber(db), [(str(ogg), 8, 60.0), (str(ogg), 9, 60.0)])

    assert "Transcription failed for segment 8" in caplog.text
    db.set_segment_transcript.assert_awaited_once_with(9, "ok")


def test_start_and_stop_manage_both_tasks(fake_model):
    async def _go():
        t = Transcriber(AsyncMock())
        t.start()
        await asyncio.sleep(0.01)
        t.stop()
        await asyncio.gather(t._task, t._load_task, return_exceptions=True)
        return t

    t = run(_go())

    assert t._task.done() and t._load_task.done()


def test_stop_before_start_is_a_no_op():
    Transcriber(AsyncMock()).stop()


def test_eager_load_success_is_logged(fake_model, caplog):
    caplog.set_level("INFO", logger="discord_bot")
    run(Transcriber(AsyncMock())._eager_load_model())
    assert "pre-loaded successfully" in caplog.text
