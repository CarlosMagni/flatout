"""The garage: the cars one owns (name, scale, photo, usual driver, notes), one JSON file each.

The photo is what trackloc (the camera add-on) learns a car's look from: a JPEG data URL, cropped to
the car by the page. Files are named by the hash of the name (case aside), like the assembler's layouts.

Add-ons contribute sections to a car (`sections: {name: section}`, e.g. "physics" from the IMU add-on). The garage
knows nothing of what is in them: a section is {addon, version, ui_url, rev, updated, summary, data, state}, where
`summary` is what the lists show, `data` the full figures and `state` the add-on's own running statistics (handed
back to it only). Only the add-on that created a section writes it, with the `rev` it last read: a stale write is
refused, never merged blindly. `data` is merged by top-level key (a key set to null is removed)."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import OpError

NAME_MAX = 24  # a driver's name limit too: the car shows next to it
NOTES_MAX = 500
SCALES = ("1:24", "1:32")
MAX_PHOTO = 900_000  # characters of the data URL (same as the track assembler's photo: the WebSocket takes 1 MB)
JPEG_PREFIX = "data:image/jpeg;base64,"
SECTION_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SECTION_MAX = 256_000  # characters of a section's JSON: the add-on's histograms fit many times over
HIDDEN = ("data", "state", "client")  # what a section head leaves out (the lists, garage.get)


def section_head(sec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in sec.items() if k not in HIDDEN}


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
        self._nodes: dict[int, str] = {}  # radio node -> the car it is glued in, kept with the list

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
            rows, self._nodes = [], {}
            for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                    rows.append({"name": str(doc["name"]), "scale": doc.get("scale", ""), "driver": doc.get("driver", ""),
                                 "notes": doc.get("notes", ""), "has_photo": bool(doc.get("photo")),
                                 "updated": doc.get("updated"),
                                 # heads (+ the writer's connection, which the app turns into "running")
                                 "sections": {k: {**section_head(v), "client": v.get("client")}
                                              for k, v in (doc.get("sections") or {}).items()}})
                    sheet = ((doc.get("sections") or {}).get("calibration") or {}).get("data") or {}
                    self._nodes[int(sheet["sensor"]["node"])] = str(doc["name"])
                except (OSError, ValueError, KeyError, TypeError):
                    continue  # not a car file, or a car without a node
            self._rows = sorted(rows, key=lambda r: r["name"].casefold())
        return [{**r, "sections": {k: dict(v) for k, v in r["sections"].items()}} for r in self._rows]

    def nodes(self) -> dict[int, str]:
        """radio node -> the car it is glued in, as the calibration sheets say (the imu add-on writes them)."""
        if self._rows is None:
            self.list()
        return self._nodes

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
        old = _text(args.get("replaces"), "replaces", NAME_MAX)  # a rename: the car's file under its old name goes
        # what the add-ons measured stays with the car (the page does not send it), renamed or not
        sections = (self.get(name) or {}).get("sections") or (self.get(old) or {}).get("sections")
        if sections:
            doc["sections"] = sections
        self._write(doc)
        if old and self._path(old) != self._path(name):
            self.delete(old)
        self._rows = None
        return doc

    def _write(self, doc: dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(doc["name"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def section(self, name: Any, section: Any) -> dict[str, Any] | None:
        """A car's section as stored (None: no such car or section)."""
        return ((self.get(name) or {}).get("sections") or {}).get(section) if isinstance(section, str) else None

    def set_section(self, name: Any, section: Any, args: dict[str, Any], client: str = "") -> dict[str, Any]:
        """Write an add-on's section of a car (see the module docstring). Returns the section's head."""
        doc = self.get(name)
        if doc is None:
            raise OpError("no car by this name in the garage")
        if not isinstance(section, str) or not SECTION_NAME.match(section):
            raise OpError("section: lower-case letters, digits and _ (32 at most)")
        addon = args.get("addon")
        if not isinstance(addon, str) or not addon:
            raise OpError("addon: the id of the add-on writing the section expected")
        sections = doc.get("sections") or {}
        old = sections.get(section) or {}
        if old and old.get("addon") != addon:
            raise OpError(f"section {section} belongs to the add-on {old.get('addon')}")
        if args.get("base_rev") != old.get("rev"):
            raise OpError(f"stale: section {section} is at rev {old.get('rev')}, read it again", "stale",
                          rev=old.get("rev"))
        for key in ("data", "summary", "state"):
            if args.get(key) is not None and not isinstance(args[key], dict):
                raise OpError(f"{key}: a JSON object expected")
        ui_url = args.get("ui_url")
        if ui_url is not None and not (isinstance(ui_url, str) and re.match(r"^https?://\S{1,290}$", ui_url)):
            raise OpError("ui_url: an http or https URL expected")
        data = {**(old.get("data") or {}), **(args.get("data") or {})}
        new = {"addon": addon, "version": _text(args.get("version"), "version", 40), "ui_url": ui_url,
               "client": client, "rev": int(old.get("rev") or 0) + 1,
               "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
               "summary": args["summary"] if args.get("summary") is not None else old.get("summary") or {},
               "data": {k: v for k, v in data.items() if v is not None},
               "state": args["state"] if args.get("state") is not None else old.get("state")}
        if len(json.dumps(new, ensure_ascii=False)) > SECTION_MAX:
            raise OpError(f"section {section}: {SECTION_MAX // 1000} kB at most")
        doc["sections"] = {**sections, section: new}
        self._write(doc)
        self._rows = None
        return section_head(new)

    def delete(self, name: Any) -> bool:
        path = self._path(str(name or ""))
        self._rows = None
        if path.is_file():
            path.unlink()
            return True
        return False
