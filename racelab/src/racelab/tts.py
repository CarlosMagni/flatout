"""Natural voice for the spoken announcements, generated here by Piper (neural TTS, local, French).

Optional: RaceLab runs without it. `Tts.available` is true once the `piper_tts` package imports and the
voice files are in `<data dir>/voices/`. `voice.install` (a button, never automatic) gets both.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import logging
import subprocess
import sys
import threading
import urllib.request
import wave
from pathlib import Path
from typing import Any

from .update import certificates

logger = logging.getLogger(__name__)

VOICE = "fr_FR-siwis-medium"
BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/siwis/medium/"
MAX_TEXT = 200
CACHE_MAX_BYTES = 50 * 1024 * 1024  # the same phrases repeat; the oldest go past this
PIP_TIMEOUT_S = 900
DOWNLOAD_TIMEOUT_S = 60


def piper_importable() -> bool:
    try:
        importlib.import_module("piper_tts")
        return True
    except ImportError:
        return False


class Tts:
    def __init__(self, data_dir: Path):
        self.dir = data_dir / "voices"
        self.cache = self.dir / "cache"
        self.model = self.dir / f"{VOICE}.onnx"
        self._voice: Any = None
        self._lock = threading.Lock()
        self.install_state: dict[str, Any] = {"installing": False, "stage": None, "done": 0, "total": 0, "error": None}

    @property
    def installed(self) -> bool:
        return self.model.is_file() and self.model.with_name(self.model.name + ".json").is_file()

    @property
    def available(self) -> bool:
        return self.installed and piper_importable()

    def status(self) -> dict[str, Any]:
        return {"available": self.available, "installed": self.installed, "voice": VOICE, **self.install_state}

    def say(self, text: str) -> bytes:
        """The WAV of `text` (blocking: run it in an executor). Raises ValueError for a bad text,
        RuntimeError when the voice is not usable."""
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= MAX_TEXT or len(text) > MAX_TEXT:
            raise ValueError(f"text: a string of 1 to {MAX_TEXT} characters")
        text = text.strip()
        if not self.available:
            raise RuntimeError("the natural voice is not installed")
        key = hashlib.sha256(
            f"{self.model.name}\0{self.model.stat().st_size}\0{self.model.stat().st_mtime_ns}\0{text}".encode()).hexdigest()
        hit = self.cache / f"{key}.wav"
        try:
            data = hit.read_bytes()
            hit.touch()  # recently used = kept longest
            return data
        except OSError:
            pass
        with self._lock:  # one synthesis at a time: the model is not shared between threads
            if self._voice is None:
                from piper_tts import PiperVoice

                self._voice = PiperVoice.load(str(self.model))
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                self._voice.synthesize_wav(text, w)
            data = buf.getvalue()
        self._store(hit, data)
        return data

    def _store(self, path: Path, data: bytes) -> None:
        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
            files = sorted(self.cache.glob("*.wav"), key=lambda p: p.stat().st_mtime)
            total = sum(p.stat().st_size for p in files)
            while files and total > CACHE_MAX_BYTES:
                old = files.pop(0)
                total -= old.stat().st_size
                old.unlink(missing_ok=True)
        except OSError as e:  # the cache is a convenience: never fail the announcement for it
            logger.warning("voice cache: %s", e)

    def install(self) -> None:
        """pip-installs piper-tts if missing, then downloads the two voice files. Blocking (run it in an
        executor); progress in `install_state`; raises RuntimeError on failure."""
        st = self.install_state
        st.update(installing=True, stage="package", done=0, total=0, error=None)
        try:
            if not piper_importable():
                code = subprocess.call([sys.executable, "-m", "pip", "install", "piper-tts>=1.3"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       stdin=subprocess.DEVNULL, timeout=PIP_TIMEOUT_S)
                importlib.invalidate_caches()
                if code or not piper_importable():
                    raise RuntimeError(f"pip install piper-tts failed (code {code})")
            self.dir.mkdir(parents=True, exist_ok=True)
            st["stage"] = "model"
            for name in (f"{VOICE}.onnx.json", f"{VOICE}.onnx"):  # the big one last: `installed` needs both
                self._download(BASE_URL + name, self.dir / name)
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            st["error"] = str(e)
            raise RuntimeError(str(e)) from e
        finally:
            st.update(installing=False, stage=None)

    def _download(self, url: str, dest: Path) -> None:
        if dest.is_file():
            return
        tmp = dest.with_name(dest.name + ".part")
        with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_S, context=certificates()) as r, open(tmp, "wb") as out:
            self.install_state["total"] = int(r.headers.get("Content-Length") or 0)
            self.install_state["done"] = 0
            while chunk := r.read(1 << 16):
                out.write(chunk)
                self.install_state["done"] += len(chunk)
        tmp.replace(dest)
