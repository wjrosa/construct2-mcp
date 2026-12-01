"""Harvest Construct 2's built-in ACEs (negative ids) from real event sheets.

Construct 2 defines System conditions/actions and the "common" ACEs every object
gets (position, size, angle, instance variables, Destroy, ...) inside the editor's
C++ code, not in any edittime.js. Their ids only appear in saved projects, so the
catalog is built from projects that use them.

CLI:  python -m construct2_mcp.harvest OUT.json PATH [PATH ...]
PATH may be a folder (searched recursively), a .capx or a .caproj.
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


def iter_sheets(path: Path):
    """Yield (label, xml_bytes) for every event sheet under path."""
    if path.is_file() and path.suffix.lower() == ".capx":
        try:
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    low = n.lower().replace("\\", "/")
                    if low.startswith("event sheets/") and low.endswith(".xml") and "uistate" not in low:
                        yield f"{path.name}:{n}", z.read(n)
        except zipfile.BadZipFile:
            return
        return
    if path.is_file() and path.suffix.lower() == ".caproj":
        path = path.parent
    if path.is_dir():
        for p in path.rglob("*"):
            if p.suffix.lower() == ".capx":
                yield from iter_sheets(p)
            elif (p.suffix.lower() == ".xml" and p.parent.name.lower() == "event sheets"
                  and "uistate" not in p.name.lower()):
                yield str(p), p.read_bytes()


def harvest(roots: list[Path], samples: int = 3) -> tuple[dict, int]:
    cat: dict = {"System": {"conditions": {}, "actions": {}}, "common": {"conditions": {}, "actions": {}}}
    sheets = 0
    for root in roots:
        for _label, data in iter_sheets(Path(root)):
            try:
                tree = ET.fromstring(data)
            except ET.ParseError:
                continue
            sheets += 1
            for tag, kind in (("condition", "conditions"), ("action", "actions")):
                for el in tree.iter(tag):
                    try:
                        ace_id = int(el.get("id", "0"))
                    except ValueError:
                        continue
                    if ace_id >= 0 or el.get("behavior"):
                        continue
                    owner = "System" if el.get("type") == "System" else "common"
                    entry = cat[owner][kind].setdefault(str(ace_id), {"name": el.get("name", ""), "params": {},
                                                                      "seen": 0})
                    entry["seen"] += 1
                    for p in el.findall("param"):
                        pid = int(p.get("id", "0"))
                        pe = entry["params"].setdefault(pid, {"id": pid, "name": p.get("name", ""), "samples": []})
                        v = (p.text or "").strip()[:80]
                        if len(pe["samples"]) < samples and v not in pe["samples"]:
                            pe["samples"].append(v)
    for owner in cat.values():
        for kind in owner.values():
            for e in kind.values():
                e["params"] = [e["params"][k] for k in sorted(e["params"])]
    return cat, sheets


def main() -> int:
    out = Path(sys.argv[1])
    cat, sheets = harvest([Path(a) for a in sys.argv[2:]])
    out.write_text(json.dumps(cat, indent=1, sort_keys=True), encoding="utf-8")
    n = sum(len(k) for o in cat.values() for k in o.values())
    print(f"{sheets} sheets, {n} built-in ACEs -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
