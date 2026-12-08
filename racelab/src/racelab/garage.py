"""The garage: the cars one owns (name, scale, photo, usual driver, notes), one JSON file each.

The photo is what trackloc (the camera add-on) learns a car's look from: a JPEG data URL, cropped to
the car by the page. Files are named by the hash of the name (case aside), like the assembler's layouts."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .errors import OpError

NAME_MAX = 24  # a driver's name limit too: the car shows next to it
NOTES_MAX = 500
SCALES = ("1:24", "1:32")
MAX_PHOTO = 900_000  # characters of the data URL (same as the track assembler's photo: the WebSocket takes 1 MB)
JPEG_PREFIX = "data:image/jpeg;base64,"


def _photo(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or not raw.startswith(JPEG_PREFIX) or len(raw) > MAX_PHOTO:
        raise OpError(f"photo: JPEG data URL of at most {MAX_PHOTO // 1000} kB expected")
    try:
        head = base64.b64decode(raw[len(JPEG_PREFIX):], validate=True)[:3]
    except (binascii.Error, ValueError):
        raise OpError("photo: invalid base64") from None
    if head != b"\xff\xd8\xff":
        raise OpError("photo: not a JPEG image")
    return raw


def _text(raw: Any, key: str, limit: int) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise OpError(f"{key}: text expected")
    raw = raw.strip()
    if len(raw) > limit:
        raise OpError(f"{key}: {limit} characters at most")
    return raw


class GarageStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._rows: list[dict[str, Any]] | None = None  # the list, kept until a car changes (it is in meta)

    def _path(self, name: str) -> Path:
        return self.folder / f"{hashlib.sha1(name.strip().casefold().encode()).hexdigest()[:16]}.json"

    def get(self, name: Any) -> dict[str, Any] | None:
        name = str(name or "")
        path = self._path(name)
        if not name.strip() or not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def list(self) -> list[dict[str, Any]]:
        """Every car without its photo (`has_photo` says whether it has one), by name."""
        if self._rows is None:
            rows = []
            for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                    rows.append({"name": str(doc["name"]), "scale": doc.get("scale", ""), "driver": doc.get("driver", ""),
                                 "notes": doc.get("notes", ""), "has_photo": bool(doc.get("photo")),
                                 "updated": doc.get("updated")})
                except (OSError, ValueError, KeyError, TypeError):
                    continue  # not a car file
            self._rows = sorted(rows, key=lambda r: r["name"].casefold())
        return [dict(r) for r in self._rows]

    def save(self, args: dict[str, Any]) -> dict[str, Any]:
        name = _text(args.get("name"), "name", NAME_MAX)
        if not name:
            raise OpError("name: the car needs a name")
        scale = args.get("scale")
        if scale not in SCALES:
            raise OpError(f"scale: one of {', '.join(SCALES)} expected")
        doc = {"name": name, "scale": scale, "photo": _photo(args.get("photo")),
               "driver": _text(args.get("driver"), "driver", NAME_MAX), "notes": _text(args.get("notes"), "notes", NOTES_MAX),
               "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        old = _text(args.get("replaces"), "replaces", NAME_MAX)  # a rename: the car's file under its old name goes
        if old and self._path(old) != path:
            self.delete(old)
        self._rows = None
        return doc

    def delete(self, name: Any) -> bool:
        path = self._path(str(name or ""))
        self._rows = None
        if path.is_file():
            path.unlink()
            return True
        return False
