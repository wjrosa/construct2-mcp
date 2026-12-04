"""A Construct 2 folder project (.caproj + Layouts/ + Event sheets/ + images).

Every call loads what it needs fresh from disk, so edits made in the editor and
edits made here never work from a stale copy. Writes go through ``xmlio.save``,
which reproduces Construct 2's own formatting, and every file is backed up
once per session before its first change (see ``Project.backup``).
"""
from __future__ import annotations

import os
import random
import re
import shutil
import struct
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import xmlio
from .catalog import get_catalog, property_key


class C2Error(Exception):
    """A user-facing error: the message says what was wrong and how to fix it."""


def _ci(name: str) -> str:
    return name.strip().lower()


@dataclass
class Doc:
    path: Path
    root: ET.Element
    style: xmlio.FileStyle


_SESSION = time.strftime("%Y%m%d-%H%M%S")


def backup_root() -> Path:
    return Path(os.environ.get("C2MCP_BACKUP_DIR") or
                Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "construct2-mcp" / "backups")


class Project:
    def __init__(self, path: str | os.PathLike):
        p = Path(path).expanduser()
        if p.is_dir():
            caps = sorted(p.glob("*.caproj"))
            if not caps:
                raise C2Error(f"No .caproj in {p}. Pass a .caproj file or its folder "
                              f"(for a .capx, run capx_extract first).")
            p = caps[0]
        if p.suffix.lower() == ".capx":
            raise C2Error("This is a single-file .capx. Run capx_extract to turn it into a folder project, "
                          "edit that, and capx_pack it back if you need a .capx.")
        if not p.exists():
            raise C2Error(f"Project not found: {p}")
        self.caproj = p.resolve()
        self.dir = self.caproj.parent
        self._docs: dict[Path, Doc] = {}
        self._dirty: set[Path] = set()
        self.doc = self._load(self.caproj)

    # ------------------------------------------------------------------ files
    def _load(self, path: Path) -> Doc:
        path = path.resolve()
        if path not in self._docs:
            root, style = xmlio.load(path)
            self._docs[path] = Doc(path, root, style)
        return self._docs[path]

    @property
    def root(self) -> ET.Element:
        return self.doc.root

    @property
    def name(self) -> str:
        return self.root.findtext("name") or self.caproj.stem

    def touch(self, doc: Doc) -> None:
        self._dirty.add(doc.path)

    def backup(self, path: Path) -> None:
        """Copy a file to the session backup folder before its first change."""
        if not path.exists():
            return
        dst = self.backup_dir() / _SESSION / path.relative_to(self.dir)
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dst)

    def backup_dir(self) -> Path:
        """Per-project backup folder. Keyed by name + a hash of the path: projects made from the same
        template share the template's <unique-id>, so that alone would mix their backups."""
        import hashlib

        h = hashlib.sha1(str(self.caproj).lower().encode("utf-8")).hexdigest()[:10]
        return backup_root() / f"{re.sub(r'[^A-Za-z0-9_-]+', '_', self.name)}-{h}"

    def save(self) -> list[str]:
        written = []
        for path in sorted(self._dirty):
            d = self._docs[path]
            self.backup(path)
            if xmlio.save(path, d.root, d.style):
                written.append(str(path.relative_to(self.dir)))
        self._dirty.clear()
        return written

    # ------------------------------------------------------------- id helpers
    def all_sids(self) -> set[int]:
        sids: set[int] = set()
        pat = re.compile(rb'sid="(\d+)"|<sid>(\d+)</sid>')
        for f in [self.caproj, *self.dir.glob("Layouts/*.xml"), *self.dir.glob("Event sheets/*.xml")]:
            for m in pat.finditer(f.read_bytes()):
                sids.add(int(m.group(1) or m.group(2)))
        for d in self._docs.values():  # include unsaved new ones
            for el in d.root.iter():
                s = el.get("sid") or (el.text if el.tag == "sid" else None)
                if s and s.isdigit():
                    sids.add(int(s))
        return sids

    def new_sid(self) -> str:
        if not hasattr(self, "_sids"):
            self._sids = self.all_sids()
        while True:
            # Construct 2 uses random 15-16 digit ids, but always below 2**53: the runtime reads them
            # as JavaScript numbers, and a larger sid loses precision (two sids can collapse into one)
            s = random.randint(10 ** 14, 2 ** 53 - 1)
            if s not in self._sids:
                self._sids.add(s)
                return str(s)

    def new_uid(self) -> str:
        if not hasattr(self, "_next_uid"):
            hi = -1
            for f in self.dir.glob("Layouts/*.xml"):
                for m in re.finditer(rb'uid="(\d+)"', f.read_bytes()):
                    hi = max(hi, int(m.group(1)))
            for m in re.finditer(rb'uid="(\d+)"', self.caproj.read_bytes()):
                hi = max(hi, int(m.group(1)))
            for d in self._docs.values():
                for el in d.root.iter():
                    u = el.get("uid")
                    if u and u.isdigit():
                        hi = max(hi, int(u))
            self._next_uid = hi + 1
        u = self._next_uid
        self._next_uid += 1
        return str(u)

    # -------------------------------------------------------- object types
    def object_types(self) -> list[ET.Element]:
        folder = self.root.find("object-folder")
        return list(folder.iter("object-type")) if folder is not None else []

    def families(self) -> list[ET.Element]:
        f = self.root.find("families")
        return list(f.findall("family")) if f is not None else []

    def find_object(self, name: str, families: bool = True) -> ET.Element | None:
        for ot in self.object_types():
            if _ci(ot.get("name", "")) == _ci(name):
                return ot
        if families:
            for fam in self.families():
                if _ci(fam.get("name", "")) == _ci(name):
                    return fam
        return None

    def require_object(self, name: str, families: bool = True) -> ET.Element:
        el = self.find_object(name, families)
        if el is None:
            names = sorted(o.get("name") for o in self.object_types())
            raise C2Error(f"No object type or family named {name!r}. Object types: {', '.join(names[:80])}")
        return el

    @staticmethod
    def plugin_id(obj: ET.Element) -> str:
        if obj.tag == "family":
            return obj.get("plugin-id", "")
        p = obj.find("plugin")
        return p.get("id", "") if p is not None else ""

    def behavior_types(self, obj: ET.Element) -> list[ET.Element]:
        b = obj.find("behaviors")
        out = list(b.findall("behavior-type")) if b is not None else []
        if obj.tag == "object-type":  # family behaviors also apply to members
            for fam in self.families():
                members = [_ci(m.text or "") for m in fam.iter("member")]
                if _ci(obj.get("name", "")) in members:
                    fb = fam.find("behaviors")
                    if fb is not None:
                        out += list(fb.findall("behavior-type"))
        return out

    def instance_variables(self, obj: ET.Element) -> list[ET.Element]:
        iv = obj.find("instance-variables")
        out = list(iv.findall("instance-variable")) if iv is not None else []
        if obj.tag == "object-type":
            for fam in self.families():
                if _ci(obj.get("name", "")) in [_ci(m.text or "") for m in fam.iter("member")]:
                    fiv = fam.find("instance-variables")
                    if fiv is not None:
                        out += list(fiv.findall("instance-variable"))
        return out

    def object_info(self, obj: ET.Element) -> dict:
        info = {"name": obj.get("name"), "kind": obj.tag, "plugin": self.plugin_id(obj), "sid": obj.get("sid")}
        if obj.get("global") == "1":
            info["global"] = True
        info["instance_variables"] = [{"name": v.get("name"), "type": v.get("type")}
                                      for v in self.instance_variables(obj)]
        info["behaviors"] = [{"name": b.get("name"), "id": b.find("behavior").get("id")}
                             for b in self.behavior_types(obj)]
        anims = obj.find("animation-folder")
        if anims is not None:
            info["animations"] = [{"name": a.get("name"), "frames": len(a.findall("frame")),
                                   "speed": a.get("speed"), "loop": a.get("loop") == "1"} for a in anims.iter("animation")]
        if obj.tag == "family":
            info["members"] = [m.text for m in obj.iter("member")]
        eff = obj.find("effects")
        if eff is not None:
            info["effects"] = [e.get("name") for e in eff]
        return info

    # --------------------------------------------------------------- folders
    def _folder_items(self, folder_tag: str, item_tag: str) -> list[tuple[str, str]]:
        """[(folder path, file name)] for layouts or event sheets as listed in the .caproj."""
        out: list[tuple[str, str]] = []

        def walk(el: ET.Element, prefix: str):
            for c in el:
                if c.tag == folder_tag:
                    walk(c, f"{prefix}{c.get('name')}/")
                elif c.tag == item_tag:
                    out.append((prefix, c.text or ""))

        top = self.root.find(folder_tag)
        if top is not None:
            walk(top, "")
        return out

    def _named_docs(self, sub: str, folder_tag: str, item_tag: str) -> dict[str, Path]:
        res: dict[str, Path] = {}
        for _, fname in self._folder_items(folder_tag, item_tag):
            p = self.dir / sub / fname
            if p.exists():
                name = self._load(p).root.findtext("name") or p.stem
                res[name] = p
        return res

    def layouts(self) -> dict[str, Path]:
        return self._named_docs("Layouts", "layout-folder", "layout")

    def event_sheets(self) -> dict[str, Path]:
        return self._named_docs("Event sheets", "event-folder", "event-sheet")

    def layout(self, name: str) -> Doc:
        for n, p in self.layouts().items():
            if _ci(n) == _ci(name):
                return self._load(p)
        raise C2Error(f"No layout {name!r}. Layouts: {', '.join(self.layouts())}")

    def sheet(self, name: str) -> Doc:
        for n, p in self.event_sheets().items():
            if _ci(n) == _ci(name):
                return self._load(p)
        raise C2Error(f"No event sheet {name!r}. Event sheets: {', '.join(self.event_sheets())}")

    # -------------------------------------------------------------- summary
    def summary(self) -> dict:
        r = self.root
        cfg = {p.get("name"): p.text for p in r.iter("prop")}
        ws = r.find("window-size")
        return {
            "name": self.name, "path": str(self.caproj), "version": r.findtext("version"),
            "saved_with": r.findtext("saved-with-version"), "unique_id": r.findtext("unique-id"),
            "first_layout": r.findtext("first-layout"),
            "window_size": [int(ws.findtext("width")), int(ws.findtext("height"))] if ws is not None else None,
            "layouts": [{"name": n, "event_sheet": self._load(p).root.findtext("event-sheet")}
                        for n, p in self.layouts().items()],
            "event_sheets": list(self.event_sheets()),
            "object_types": len(self.object_types()), "families": [f.get("name") for f in self.families()],
            "plugins_used": sorted(p.get("id") for p in _children(r, "used-plugins")),
            "behaviors_used": sorted(p.get("id") for p in _children(r, "used-behaviors")),
            "settings": cfg,
            "sounds": [f.get("name") for f in _iter(r, "sounds-folder", "file")],
            "music": [f.get("name") for f in _iter(r, "music-folder", "file")],
            "files": [f.get("name") for f in _iter(r, "files-folder", "file")],
        }

    # -------------------------------------------------------- used addons
    def ensure_used(self, kind: str, addon_id: str) -> None:
        """Make sure <used-plugins>/<used-behaviors> lists an addon (the editor loads from this list)."""
        cat = get_catalog()
        a = cat.plugin(addon_id) if kind == "plugin" else cat.behavior(addon_id)
        tag = "used-plugins" if kind == "plugin" else "used-behaviors"
        child = "plugin" if kind == "plugin" else "behavior"
        lst = self.root.find(tag)
        if lst is None:
            raise C2Error(f"Project has no <{tag}> list")
        for el in lst:
            if _ci(el.get("id", "")) == _ci(addon_id):
                return
        if a is None:
            raise C2Error(f"{kind} {addon_id!r} is not installed in Construct 2")
        el = xmlio.sub(lst, child, {"author": str(a.settings.get("author", "")), "id": a.id,
                                    "version": "1"}, a.name)
        # keep the list sorted by display name like the editor does
        items = sorted(list(lst), key=lambda e: (e.text or "").lower())
        for e in list(lst):
            lst.remove(e)
        lst.extend(items)
        self.touch(self.doc)
        _ = el


# ------------------------------------------------------------------ helpers
def _children(root: ET.Element, tag: str) -> list[ET.Element]:
    el = root.find(tag)
    return list(el) if el is not None else []


def _iter(root: ET.Element, tag: str, child: str) -> list[ET.Element]:
    el = root.find(tag)
    return list(el.iter(child)) if el is not None else []


def png_size(path: Path) -> tuple[int, int]:
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        raise C2Error(f"{path} is not a PNG")
    w, h = struct.unpack(">II", head[16:24])
    return w, h


def capx_extract(capx: Path, dest: Path | None = None) -> Path:
    capx = Path(capx)
    dest = Path(dest) if dest else capx.with_suffix("")
    if dest.exists() and any(dest.iterdir()):
        raise C2Error(f"{dest} already exists and is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(capx) as z:
        for n in z.namelist():
            target = (dest / n).resolve()
            if not str(target).startswith(str(dest.resolve())):
                raise C2Error(f"unsafe path in archive: {n}")
        z.extractall(dest)
    caps = list(dest.glob("*.caproj"))
    if not caps:
        raise C2Error("archive has no .caproj at its root")
    return caps[0]


def capx_pack(project_dir: Path, capx: Path) -> Path:
    project_dir = Path(project_dir)
    if project_dir.suffix.lower() == ".caproj":
        project_dir = project_dir.parent
    capx = Path(capx)
    tmp = capx.with_suffix(".capx.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(project_dir.rglob("*")):
            if f.is_file() and not f.name.endswith(".uistate.xml") and f.resolve() != capx.resolve():
                z.write(f, f.relative_to(project_dir).as_posix())
    os.replace(tmp, capx)
    return capx


def default_props(addon_props: list[dict]) -> list[tuple[str, str]]:
    """(xml key, default value) for an addon's editable properties."""
    out = []
    for p in addon_props:
        if p["type"] in ("link", "section"):
            continue
        val = p.get("initial")
        if val is None:
            val = ""
        if p["type"] == "combo" and p.get("options") and val not in p["options"].split("|"):
            # combo initial is sometimes given as an index
            opts = p["options"].split("|")
            try:
                val = opts[int(val)]
            except (ValueError, IndexError):
                val = opts[0]
        out.append((property_key(p["name"]), str(val)))
    return out


def coerce_prop(addon_props: list[dict], key_or_name: str, value) -> tuple[str, str]:
    """Validate a property value for an addon; returns (xml key, stored text)."""
    for p in addon_props:
        if p["type"] in ("link", "section"):
            continue
        if property_key(p["name"]) == property_key(str(key_or_name)):
            v = value
            if p["type"] == "combo" and p.get("options"):
                opts = p["options"].split("|")
                if isinstance(v, int) and 0 <= v < len(opts):
                    v = opts[v]
                match = [o for o in opts if o.lower() == str(v).lower()]
                if not match:
                    raise C2Error(f"Property {p['name']!r} must be one of {opts}, got {value!r}")
                v = match[0]
            elif p["type"] in ("integer", "float"):
                try:
                    float(v)
                except (TypeError, ValueError):
                    raise C2Error(f"Property {p['name']!r} needs a number, got {value!r}") from None
            elif isinstance(v, bool):
                v = "Yes" if v else "No"
            return property_key(p["name"]), str(v)
    names = [p["name"] for p in addon_props if p["type"] not in ("link", "section")]
    raise C2Error(f"Unknown property {key_or_name!r}. Properties: {names}")
