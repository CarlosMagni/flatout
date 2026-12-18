"""Firmware images for the radio nodes: uploaded `.bin` files, or built here from source with PlatformIO.

Each image is checked like the node will check it (an ESP32 application, with its kind's RLROLE marker) and
filed under the first 12 hex digits of its SHA-256 in `<data dir>/radio/images/`. The newest one of a kind (its
`built=` stamp, then when it came in) is what "update available" compares a node's `elf` with.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import ota

REPO = Path(__file__).resolve().parents[4]
# kind -> (PlatformIO project, env): the node firmwares built from this checkout
SOURCES = {"imu-node": (REPO / "addons" / "imu_fusion" / "firmware" / "node", "node"),
           "cu-node": (REPO / "firmware" / "esp32" / "cu_node", "cu_node")}
MAX_BYTES = 2 * 1024 * 1024  # a C3's update slot is 1.25 MB
KEEP = 5  # images kept per kind; older ones are deleted


@dataclass(frozen=True)
class NodeImage:
    id: str
    name: str
    role: str
    elf: str
    built: str | None
    size: int
    source: str  # "upload" | "build"
    added: float
    path: Path

    def info(self) -> dict[str, Any]:
        d = asdict(self)
        del d["path"]
        return d

    def order(self) -> tuple[datetime, float]:
        return ota.parse_built(self.built) or datetime.min, self.added


def check(data: bytes) -> tuple[str, str, str | None]:
    """(kind, elf, built) of a node image, or OtaError saying why it is not one."""
    if len(data) > MAX_BYTES:
        raise ota.OtaError("file too large for a node image")
    if len(data) < ota.ELF_OFFSET + 8 or data[0] != 0xE9:
        raise ota.OtaError("not an ESP32 application image (.bin)")
    return ota.image_role(data), ota.image_elf(data), ota.image_built(data)


def find_pio() -> str | None:
    """PlatformIO's command: on the PATH, or where its installer (or a venv of its own) puts it."""
    home = Path.home()
    return shutil.which("pio") or next(
        (str(p) for p in (home / ".platformio" / "penv" / "bin" / "pio", home / ".pio-venv" / "bin" / "pio") if p.exists()),
        None)


def can_build() -> bool:
    return find_pio() is not None and any(project.exists() for project, _ in SOURCES.values())


class ImageLibrary:
    def __init__(self, folder: Path):
        self.folder = folder
        self.index_path = folder / "index.json"
        self._images: dict[str, NodeImage] = {}
        try:
            index = json.loads(self.index_path.read_text())
        except (OSError, ValueError):
            index = {}
        for path in sorted(folder.glob("*.bin")):
            meta = index.get(path.stem, {})
            try:
                self._images[path.stem] = self._image(path.read_bytes(), path, meta.get("name", path.name),
                                                      meta.get("source", "upload"), meta.get("added", path.stat().st_mtime))
            except (OSError, ota.OtaError):
                continue

    @staticmethod
    def _image(data: bytes, path: Path, name: str, source: str, added: float) -> NodeImage:
        role, elf, built = check(data)
        return NodeImage(path.stem, name, role, elf, built, len(data), source, added, path)

    def add(self, data: bytes, name: str, source: str = "upload") -> NodeImage:
        check(data)
        iid = hashlib.sha256(data).hexdigest()[:12]
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{iid}.bin"
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        image = self._image(data, path, name[:80], source, time.time())
        self._images[iid] = image
        for old in self.list(image.role)[KEEP:]:
            self._images.pop(old.id, None)
            old.path.unlink(missing_ok=True)
        self._save_index()
        return image

    def _save_index(self) -> None:
        index = {i.id: {"name": i.name, "source": i.source, "added": i.added} for i in self._images.values()}
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(index, indent=1))
        tmp.replace(self.index_path)

    def list(self, role: str | None = None) -> list[NodeImage]:
        """Newest first."""
        return sorted((i for i in list(self._images.values()) if role is None or i.role == role),
                      key=NodeImage.order, reverse=True)

    def get(self, iid: str) -> NodeImage | None:
        return self._images.get(iid)

    def latest(self, role: str | None) -> NodeImage | None:
        found = self.list(role) if role else []
        return found[0] if found else None

    def build(self, timeout: float = 900.0) -> tuple[bool, str]:
        """Builds every node firmware of SOURCES found here and adds the images: (ok, log). Blocking."""
        pio = find_pio()
        if pio is None:
            return False, "PlatformIO (pio) not found"
        ok, out = True, []
        for role, (project, env) in SOURCES.items():
            if not project.exists():
                continue
            try:
                r = subprocess.run([pio, "run", "-d", str(project), "-e", env], capture_output=True, text=True,
                                   timeout=timeout, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as e:
                ok = False
                out.append(f"{role}: {e}")
                continue
            out.append((r.stdout + r.stderr)[-2000:])
            if r.returncode:
                ok = False
                continue
            try:
                image = self.add((project / ".pio" / "build" / env / "firmware.bin").read_bytes(), f"{role} (built here)",
                                 "build")
            except (OSError, ota.OtaError) as e:
                ok = False
                out.append(f"{role}: {e}")
                continue
            out.append(f"{role}: image {image.id}, built {image.built}")
        return ok, "\n".join(out)
