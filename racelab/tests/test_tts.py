"""Natural voice: tts.py (Piper, skipped without it) and the voice.* ops' validation."""

from __future__ import annotations

import base64
import io
import wave
from pathlib import Path

import pytest

from racelab.app import OpError, RaceLabApp
from racelab.config import Config
from racelab.tts import MAX_TEXT, VOICE, Tts

pytest.importorskip("piper_tts")
HOME_VOICES = Path.home() / ".racelab" / "voices"
needs_model = pytest.mark.skipif(not (HOME_VOICES / f"{VOICE}.onnx").is_file(), reason="voice model not installed")


def _tts(tmp_path) -> Tts:
    (tmp_path / "voices").mkdir()
    for suffix in (".onnx", ".onnx.json"):
        (tmp_path / "voices" / f"{VOICE}{suffix}").symlink_to(HOME_VOICES / f"{VOICE}{suffix}")
    return Tts(tmp_path)


def test_not_installed_is_not_available(tmp_path):
    tts = Tts(tmp_path)
    assert tts.status()["available"] is False and tts.status()["installed"] is False
    with pytest.raises(RuntimeError):
        tts.say("Partez !")


@needs_model
def test_say_returns_a_wav_then_hits_the_cache(tmp_path):
    tts = _tts(tmp_path)
    wav = tts.say("Partez !")
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getframerate() == 22050 and w.getnframes() > 1000
    assert len(list((tmp_path / "voices" / "cache").glob("*.wav"))) == 1
    tts._voice = None
    assert tts.say("Partez !") == wav and tts._voice is None


@needs_model
@pytest.mark.parametrize("text", ["", "   ", "x" * (MAX_TEXT + 1), 5, None])
def test_say_refuses_a_bad_text(tmp_path, text):
    with pytest.raises(ValueError):
        _tts(tmp_path).say(text)


def _app(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path)
    return RaceLabApp(cfg)


@pytest.mark.parametrize("text", ["", "x" * 201, 5, None])
def test_op_say_validates_before_anything(tmp_path, text):
    import asyncio

    app = _app(tmp_path)
    with pytest.raises(OpError, match="1 to 200"):
        asyncio.run(app._op_voice_say({"text": text}, "t"))


def test_op_say_refused_when_not_installed_and_status(tmp_path):
    import asyncio

    app = _app(tmp_path)
    with pytest.raises(OpError, match="not installed"):
        asyncio.run(app._op_voice_say({"text": "Partez !"}, "t"))
    st = app._op_voice_status({}, "t")
    assert st["available"] is False and st["voice"] == VOICE and st["installing"] is False
    assert app.snapshot()["voice"]["voice"] == VOICE


@needs_model
def test_op_say_returns_base64_wav(tmp_path):
    import asyncio

    app = _app(tmp_path)
    app.tts = _tts(tmp_path)

    async def go():
        app.loop = asyncio.get_running_loop()
        return await app._op_voice_say({"text": "Dernier tour !"}, "t")

    wav = base64.b64decode(asyncio.run(go())["wav"])
    assert wav[:4] == b"RIFF"
