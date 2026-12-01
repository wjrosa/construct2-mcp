"""Event sheets: read them as text or JSON, and add, change, move or delete
events, groups, variables, comments and includes.

Every condition and action is checked against the ACE catalog (the plugin's
edittime.js, or the harvested built-in table), its parameters are converted to
the exact form Construct 2 stores (combo index, comparison index, object name,
key code, raw expression), and the element gets a fresh unique ``sid``.

JSON event spec (what ``add_events`` takes and ``get_event`` returns):

    {"conditions": [{"object": "Player", "behavior": "Platform", "ace": "Is on floor",
                     "params": {...} | [...], "inverted": false}],
     "actions":    [{"object": "System", "ace": "Set value", "params": ["Score", "Score + 1"]}],
     "sub_events": [ ...more items... ],
     "or": false, "disabled": false}
    {"type": "group", "title": "Controls", "description": "", "active": true, "events": [...]}
    {"type": "variable", "name": "Score", "var_type": "number", "value": "0", "constant": false, "static": false}
    {"type": "comment", "text": "..."}
    {"type": "include", "sheet": "Common"}
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from . import xmlio
from .catalog import get_catalog
from .project import C2Error, Doc, Project, _ci

CMP_OPS = {"=": 0, "==": 0, "<>": 1, "!=": 1, "≠": 1, "<": 2, "<=": 3, "≤": 3, ">": 4, ">=": 5, "≥": 5}
CMP_NAMES = ["=", "≠", "<", "≤", ">", "≥"]

# Built-in (C++) ACE parameters whose stored value is not a plain expression.
# Key: (owner, kind, id) -> {param name: (kind, [options])}
BUILTIN_PARAM_KINDS: dict[tuple[str, str, int], dict[str, tuple[str, list[str] | None]]] = {
    ("System", "actions", -2): {"Layout": ("layout", None)},
    ("System", "actions", -3): {"Object to create": ("object", None)},
    ("System", "actions", -4): {"Visibility": ("combo", ["Invisible", "Visible"])},
    ("System", "actions", -8): {"Object": ("object", None)},
    ("System", "actions", -9): {"Variable": ("globalvar", None)},
    ("System", "actions", -10): {"Variable": ("globalvar", None)},
    ("System", "actions", -11): {"Variable": ("globalvar", None)},
    ("System", "actions", -12): {"State": ("combo", ["Deactivated", "Activated", "Toggled"])},
    ("System", "actions", -14): {"Object": ("object", None)},
    ("System", "actions", -27): {"Format": ("combo", ["PNG", "JPEG"])},
    ("System", "actions", -29): {"Mode": ("combo", ["Disabled", "Enabled", "Toggle"])},
    ("System", "actions", -30): {"Mode": ("combo", ["Disabled", "Enabled", "Toggle"])},
    ("System", "actions", -46): {"Object": ("object", None)},
    ("System", "actions", -50): {"Object": ("object", None), "Instance variable": ("raw", None)},
    ("System", "conditions", -7): {"Comparison": ("cmp", None)},
    ("System", "conditions", -8): {"Comparison": ("cmp", None)},
    ("System", "conditions", -11): {"Object": ("object", None)},
    ("System", "conditions", -13): {"Object": ("object", None)},
    ("System", "conditions", -14): {"Variable": ("globalvar", None), "Comparison": ("cmp", None)},
    ("System", "conditions", -16): {"Object": ("object", None)},
    ("System", "conditions", -19): {"Object": ("object", None)},
    ("System", "conditions", -24): {"Object": ("object", None), "Order": ("combo", ["Ascending", "Descending"])},
    ("System", "conditions", -33): {"Object": ("object", None), "Comparison": ("cmp", None)},
    ("System", "conditions", -34): {"Object": ("object", None)},
    ("System", "conditions", -36): {"Object": ("object", None)},
    ("common", "actions", -4): {"Object": ("object", None)},
    ("common", "actions", -10): {"Instance variable": ("instancevar", None)},
    ("common", "actions", -11): {"Instance variable": ("instancevar", None)},
    ("common", "actions", -12): {"Instance variable": ("instancevar", None)},
    ("common", "actions", -13): {"Instance variable": ("instancevar", None), "Value": ("combo", ["False", "True"])},
    ("common", "actions", -15): {"Visibility": ("combo", ["Invisible", "Visible", "Toggle"])},
    ("common", "actions", -27): {"Mode": ("combo", ["Disabled", "Enabled", "Toggle"])},
    ("common", "actions", -29): {"Where": ("combo", ["In front of", "Behind"]), "Object": ("object", None)},
    ("common", "conditions", -1): {"Comparison": ("cmp", None)},
    ("common", "conditions", -2): {"Comparison": ("cmp", None)},
    ("common", "conditions", -5): {"Comparison": ("cmp", None)},
    ("common", "conditions", -6): {"Comparison": ("cmp", None)},
    ("common", "conditions", -7): {"Instance variable": ("instancevar", None), "Comparison": ("cmp", None)},
    ("common", "conditions", -8): {"Instance variable": ("instancevar", None)},
    ("common", "conditions", -10): {"Comparison": ("cmp", None)},
    ("common", "conditions", -15): {"Which": ("combo", ["Nearest", "Furthest"])},
}

KEY_CODES = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 48 + d for d in range(10)},
    "backspace": 8, "tab": 9, "enter": 13, "return": 13, "shift": 16, "control": 17, "ctrl": 17, "alt": 18,
    "pause": 19, "caps lock": 20, "escape": 27, "esc": 27, "space": 32, "spacebar": 32, "page up": 33,
    "page down": 34, "end": 35, "home": 36, "left arrow": 37, "left": 37, "up arrow": 38, "up": 38,
    "right arrow": 39, "right": 39, "down arrow": 40, "down": 40, "insert": 45, "delete": 46,
    **{f"f{i}": 111 + i for i in range(1, 13)},
    **{f"num {i}": 96 + i for i in range(10)},
}
KEY_NAMES = {v: k for k, v in reversed(list(KEY_CODES.items()))}


# ------------------------------------------------------------------ resolve
class AceRef:
    """A resolved ACE: where it comes from and its parameter definitions."""

    def __init__(self, owner: str, kind: str, ace_id: int, name: str, params: list[dict], display: str = "",
                 flags: list[str] | None = None, source: str = ""):
        self.owner, self.kind, self.id, self.name = owner, kind, ace_id, name
        self.params, self.display, self.flags, self.source = params, display, flags or [], source


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _builtin_params(owner: str, kind: str, ace_id: int, entry: dict) -> list[dict]:
    kinds = BUILTIN_PARAM_KINDS.get((owner, kind, ace_id), {})
    out = []
    for p in entry.get("params", []):
        k, opts = kinds.get(p["name"], ("expression", None))
        d = {"id": p["id"], "name": p["name"], "kind": k}
        if opts:
            d["options"] = opts
        if p.get("samples"):
            d["examples"] = p["samples"][:3]
        out.append(d)
    return out


def _pick(table: dict, ace, what: str) -> tuple[int, dict] | None:
    if isinstance(ace, int) or (isinstance(ace, str) and re.fullmatch(r"-?\d+", ace.strip())):
        i = int(ace)
        return (i, table[i]) if i in table else None
    key = _norm(str(ace))
    for i, a in table.items():
        if _norm(a.get("name", "")) == key or _norm(a.get("script", "") or "") == key:
            return i, a
    return None


def resolve_ace(project: Project, kind: str, obj_name: str, ace, behavior: str | None = None) -> AceRef:
    """kind: 'conditions' | 'actions'. ace: list name, script name or numeric id."""
    cat = get_catalog()
    if _ci(obj_name) == "system":
        table = {int(k): v for k, v in cat.builtin.get("System", {}).get(kind, {}).items()}
        hit = _pick(table, ace, kind)
        if not hit:
            names = sorted(v["name"] for v in table.values())
            raise C2Error(f"Unknown System {kind[:-1]} {ace!r}. Known: {names}. If it exists in the editor but "
                          f"not here, run catalog_learn on a project that uses it.")
        i, e = hit
        return AceRef("System", kind, i, e["name"], _builtin_params("System", kind, i, e), source="builtin")
    obj = project.require_object(obj_name)
    if behavior:
        bts = project.behavior_types(obj)
        bt = next((b for b in bts if _ci(b.get("name", "")) == _ci(behavior)), None)
        if bt is None:
            raise C2Error(f"{obj_name} has no behavior named {behavior!r}. Behaviors: "
                          f"{[b.get('name') for b in bts]}")
        bid = bt.find("behavior").get("id")
        addon = cat.behavior(bid)
        if addon is None:
            raise C2Error(f"Behavior addon {bid!r} is not installed")
        table = getattr(addon, kind)
        hit = _pick(table, ace, kind)
        if not hit:
            raise C2Error(f"{bid} behavior has no {kind[:-1]} {ace!r}. Known: {sorted(a['name'] for a in table.values())}")
        i, a = hit
        return AceRef(bt.get("name"), kind, i, a["name"], a["params"], a.get("display", ""), a.get("flags"),
                      source=f"behavior:{bid}")
    pid = project.plugin_id(obj)
    addon = cat.plugin(pid)
    if addon is not None:
        hit = _pick(getattr(addon, kind), ace, kind)
        if hit:
            i, a = hit
            return AceRef(obj.get("name"), kind, i, a["name"], a["params"], a.get("display", ""), a.get("flags"),
                          source=f"plugin:{pid}")
    table = {int(k): v for k, v in cat.builtin.get("common", {}).get(kind, {}).items()}
    hit = _pick(table, ace, kind)
    if hit:
        i, e = hit
        return AceRef(obj.get("name"), kind, i, e["name"], _builtin_params("common", kind, i, e), source="common")
    known = sorted(a["name"] for a in getattr(addon, kind).values()) if addon else []
    raise C2Error(f"{obj_name} ({pid}) has no {kind[:-1]} {ace!r}. Plugin {kind}: {known}; common {kind}: "
                  f"{sorted(v['name'] for v in table.values())}")


def encode_param(project: Project, p: dict, value) -> str:
    kind = p.get("kind", "expression")
    if value is None:
        raise C2Error(f"Parameter {p['name']!r} needs a value")
    if kind == "cmp":
        if isinstance(value, int):
            return str(value)
        v = str(value).strip()
        if v.isdigit():
            return v
        if v not in CMP_OPS:
            raise C2Error(f"Comparison {p['name']!r} must be one of = <> < <= > >= (got {value!r})")
        return str(CMP_OPS[v])
    if kind == "combo":
        opts = p.get("options") or []
        if isinstance(value, bool):
            value = int(value)
        if isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit()):
            i = int(value)
            if opts and not 0 <= i < len(opts):
                raise C2Error(f"{p['name']!r} index {i} out of range {opts}")
            return str(i)
        for i, o in enumerate(opts):
            if _norm(o) == _norm(str(value)):
                return str(i)
        raise C2Error(f"{p['name']!r} must be one of {opts} (or its index), got {value!r}")
    if kind == "object":
        o = project.require_object(str(value))
        return o.get("name")
    if kind == "keyboard":
        if isinstance(value, int) or str(value).isdigit():
            return str(int(value))
        k = str(value).strip()
        code = KEY_CODES.get(k.upper() if len(k) == 1 else k.lower())
        if code is None:
            raise C2Error(f"Unknown key {value!r}; use a key code or one of {sorted(KEY_CODES)[:40]}...")
        return str(code)
    if kind == "layout":
        names = list(project.layouts())
        for n in names:
            if _ci(n) == _ci(str(value)):
                return n
        raise C2Error(f"No layout {value!r}. Layouts: {names}")
    # expression, string, number, any, layer, animation, audiofile, variables: stored as typed
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def decode_param(p: dict | None, text: str):
    if not p:
        return text
    kind = p.get("kind")
    if kind == "cmp" and text.isdigit() and int(text) < 6:
        return CMP_NAMES[int(text)]
    if kind == "combo" and p.get("options") and text.isdigit() and int(text) < len(p["options"]):
        return p["options"][int(text)]
    if kind == "keyboard" and text.isdigit():
        return KEY_NAMES.get(int(text), text)
    return text


# ------------------------------------------------------------------- build
def _params_list(ref: AceRef, params) -> list[tuple[dict, object]]:
    defs = ref.params
    if params is None:
        params = []
    if isinstance(params, dict):
        out = []
        left = dict(params)
        for d in defs:
            match = next((k for k in left if _norm(k) == _norm(d["name"]) or str(k) == str(d["id"])), None)
            if match is None:
                if d.get("initial") is not None and d.get("kind") != "variadic":
                    out.append((d, d["initial"]))
                    continue
                if d.get("kind") == "variadic":
                    continue
                raise C2Error(f"{ref.name}: missing parameter {d['name']!r}. Parameters: {[x['name'] for x in defs]}")
            out.append((d, left.pop(match)))
        if left:
            raise C2Error(f"{ref.name}: unknown parameters {list(left)}. Parameters: {[x['name'] for x in defs]}")
        return out
    params = list(params)
    fixed = [d for d in defs if d.get("kind") != "variadic"]
    if len(params) < len(fixed):
        missing = fixed[len(params):]
        if all(d.get("initial") is not None for d in missing):
            params += [d["initial"] for d in missing]
        else:
            raise C2Error(f"{ref.name} takes {len(fixed)} parameters {[d['name'] for d in fixed]}, got {len(params)}")
    out = [(d, v) for d, v in zip(fixed, params)]
    extra = params[len(fixed):]
    if extra:
        var = next((d for d in defs if d.get("kind") == "variadic"), None)
        if var is None:
            raise C2Error(f"{ref.name} takes {len(fixed)} parameters, got {len(params)}")
        for i, v in enumerate(extra):
            out.append(({"id": len(fixed) + i, "name": var["name"], "kind": "expression"}, v))
    return out


def build_ace(project: Project, kind: str, spec: dict) -> ET.Element:
    tag = "condition" if kind == "conditions" else "action"
    obj = spec.get("object") or spec.get("type")
    if not obj:
        raise C2Error(f"Each {tag} needs an 'object' (an object type, family or 'System')")
    ace = spec.get("ace", spec.get("name", spec.get("id")))
    if ace is None:
        raise C2Error(f"Each {tag} needs 'ace' (its name as shown in the editor, or its numeric id)")
    ref = resolve_ace(project, kind, obj, ace, spec.get("behavior"))
    attrs = {"id": str(ref.id), "name": ref.name, "sid": project.new_sid(),
             "type": "System" if ref.owner == "System" else project.require_object(obj).get("name")}
    if spec.get("behavior"):
        attrs["behavior"] = ref.owner
    if kind == "conditions" and spec.get("inverted"):
        if "cf_not_invertible" in ref.flags or "cf_trigger" in ref.flags:
            raise C2Error(f"{ref.name} cannot be inverted")
        attrs["inverted"] = "1"
    if kind == "actions" and spec.get("disabled"):
        attrs["disabled"] = "1"
    el = ET.Element(tag, dict(sorted(attrs.items())))
    for d, v in _params_list(ref, spec.get("params")):
        pe = xmlio.sub(el, "param", {"id": str(d["id"]), "name": d["name"]})
        pe.text = encode_param(project, d, v)
    return el


def build_item(project: Project, spec: dict) -> ET.Element:
    t = spec.get("type", "event")
    if t in ("event", "event-block", "block"):
        el = ET.Element("event-block")
        attrs = {"sid": project.new_sid()}
        if spec.get("or") or spec.get("any"):
            attrs["any"] = "1"
        if spec.get("disabled"):
            attrs["disabled"] = "1"
        el.attrib.update(sorted(attrs.items()))
        conds = xmlio.sub(el, "conditions")
        for c in spec.get("conditions", []):
            conds.append(build_ace(project, "conditions", c))
        acts = xmlio.sub(el, "actions")
        for a in spec.get("actions", []):
            acts.append(build_ace(project, "actions", a))
        subs = spec.get("sub_events") or spec.get("subevents") or []
        if subs:
            se = xmlio.sub(el, "sub-events")
            for s in subs:
                se.append(build_item(project, s))
        return el
    if t == "group":
        attrs = {"description": spec.get("description", ""), "sid": project.new_sid(), "title": spec["title"]}
        if spec.get("active") is False:
            attrs["inactive"] = "1"
        if spec.get("disabled"):
            attrs["disabled"] = "1"
        el = ET.Element("event-group", dict(sorted(attrs.items())))
        se = xmlio.sub(el, "sub-events")
        for s in spec.get("events", []):
            se.append(build_item(project, s))
        return el
    if t == "variable":
        vt = spec.get("var_type", "number")
        if vt not in ("number", "text", "boolean"):
            raise C2Error("var_type must be number, text or boolean")
        attrs = {"constant": "1" if spec.get("constant") else "0", "name": spec["name"], "sid": project.new_sid(),
                 "static": "1" if spec.get("static") else "0", "type": vt}
        if spec.get("comment"):
            attrs["comment"] = spec["comment"]
        el = ET.Element("variable", dict(sorted(attrs.items())))
        val = spec.get("value", "0" if vt == "number" else ("false" if vt == "boolean" else ""))
        el.text = str(val).lower() if isinstance(val, bool) else str(val)
        return el
    if t == "comment":
        el = ET.Element("comment")
        el.text = spec.get("text", "")
        return el
    if t == "include":
        el = ET.Element("include")
        sheets = project.event_sheets()
        name = next((n for n in sheets if _ci(n) == _ci(spec["sheet"])), None)
        if name is None:
            raise C2Error(f"No event sheet {spec['sheet']!r}. Sheets: {list(sheets)}")
        el.text = name
        return el
    raise C2Error(f"Unknown item type {t!r} (event, group, variable, comment, include)")


# ------------------------------------------------------------------ locate
def _container_list(el: ET.Element) -> ET.Element | None:
    """The element holding child items: <events> for the sheet, <sub-events> for blocks/groups."""
    if el.tag == "c2eventsheet":
        return el.find("events")
    return el.find("sub-events")


def find_by_sid(root: ET.Element, sid: str) -> tuple[ET.Element, ET.Element]:
    """Return (element, parent) for any event item, condition or action with this sid."""
    parents = {c: p for p in root.iter() for c in p}
    for el in root.iter():
        if el.get("sid") == str(sid):
            return el, parents[el]
    raise C2Error(f"Nothing with sid {sid} in this sheet")


def ensure_subevents(el: ET.Element) -> ET.Element:
    se = el.find("sub-events")
    if se is None:
        se = xmlio.sub(el, "sub-events")
    return se


def insert_items(sheet: Doc, items: list[ET.Element], parent_sid: str | None = None,
                 after_sid: str | None = None, before_sid: str | None = None, index: int | None = None) -> None:
    root = sheet.root
    if after_sid or before_sid:
        ref, holder = find_by_sid(root, after_sid or before_sid)
        if ref.tag not in ("event-block", "event-group", "variable"):
            raise C2Error("after_sid/before_sid must be an event, group or variable sid")
        pos = list(holder).index(ref) + (1 if after_sid else 0)
    else:
        if parent_sid:
            parent, _ = find_by_sid(root, parent_sid)
            if parent.tag not in ("event-block", "event-group"):
                raise C2Error("parent_sid must be an event block or group")
            holder = ensure_subevents(parent)
        else:
            holder = root.find("events")
            if holder is None:
                holder = xmlio.sub(root, "events")
        pos = len(holder) if index is None else max(0, min(index, len(holder)))
    for i, it in enumerate(items):
        holder.insert(pos + i, it)


# ------------------------------------------------------------------- render
def _strip_tags(s: str) -> str:
    return re.sub(r"</?[bi]>", "", s)


def ace_to_spec(project: Project, el: ET.Element, kind: str) -> dict:
    obj = el.get("type")
    spec: dict = {"object": obj}
    if el.get("behavior"):
        spec["behavior"] = el.get("behavior")
    ref = None
    try:
        ref = resolve_ace(project, kind, obj, int(el.get("id")), el.get("behavior"))
        spec["ace"] = ref.name
    except C2Error:
        spec["ace"] = int(el.get("id"))
        spec["unresolved_name"] = el.get("name")
    defs = {d["id"]: d for d in (ref.params if ref else [])}
    spec["params"] = [decode_param(defs.get(int(p.get("id"))), p.text or "") for p in el.findall("param")]
    if el.get("inverted") == "1":
        spec["inverted"] = True
    if el.get("disabled") == "1":
        spec["disabled"] = True
    spec["sid"] = el.get("sid")
    return spec


def item_to_spec(project: Project, el: ET.Element) -> dict:
    if el.tag == "event-block":
        d: dict = {"type": "event", "sid": el.get("sid")}
        if el.get("any") == "1":
            d["or"] = True
        if el.get("disabled") == "1":
            d["disabled"] = True
        d["conditions"] = [ace_to_spec(project, c, "conditions") for c in el.find("conditions") or []]
        d["actions"] = [ace_to_spec(project, a, "actions") for a in el.find("actions") or []]
        se = el.find("sub-events")
        if se is not None and len(se):
            d["sub_events"] = [item_to_spec(project, c) for c in se if c.tag is not ET.Comment or True]
        return d
    if el.tag == "event-group":
        d = {"type": "group", "sid": el.get("sid"), "title": el.get("title"), "description": el.get("description", ""),
             "active": el.get("inactive") != "1"}
        if el.get("disabled") == "1":
            d["disabled"] = True
        se = el.find("sub-events")
        d["events"] = [item_to_spec(project, c) for c in (se if se is not None else [])]
        return d
    if el.tag == "variable":
        d = {"type": "variable", "sid": el.get("sid"), "name": el.get("name"), "var_type": el.get("type"),
             "value": el.text or "", "constant": el.get("constant") == "1", "static": el.get("static") == "1"}
        if el.get("comment"):
            d["comment"] = el.get("comment")
        return d
    if el.tag == "comment":
        return {"type": "comment", "text": el.text or ""}
    if el.tag == "include":
        return {"type": "include", "sheet": el.text}
    return {"type": "unknown", "tag": str(el.tag)}


def _ace_line(project: Project, el: ET.Element, kind: str) -> str:
    obj = el.get("type")
    beh = el.get("behavior")
    params = [p.text or "" for p in el.findall("param")]
    text = None
    try:
        ref = resolve_ace(project, kind, obj, int(el.get("id")), beh)
        defs = {d["id"]: d for d in ref.params}
        shown = [str(decode_param(defs.get(int(p.get("id"))), p.text or "")) for p in el.findall("param")]
        if ref.display:
            text = _strip_tags(re.sub(r"\{(\d+)\}", lambda m: shown[int(m.group(1))] if int(m.group(1)) < len(shown)
                                      else m.group(0), ref.display))
            text = text.replace("{my}", obj).replace("{title}", obj)
        else:
            text = ref.name + (f" ({', '.join(shown)})" if shown else "")
    except C2Error:
        text = f"{el.get('name')} [id {el.get('id')} unresolved]" + (f" ({', '.join(params)})" if params else "")
    who = obj + (f".{beh}" if beh else "")
    flags = ("NOT " if el.get("inverted") == "1" else "") + ("(disabled) " if el.get("disabled") == "1" else "")
    return f"{who}: {flags}{text}"


def render(project: Project, root: ET.Element, sids: bool = True) -> str:
    lines: list[str] = [f"Event sheet: {root.findtext('name')}"]

    def walk(holder: ET.Element | None, depth: int):
        if holder is None:
            return
        pad = "  " * depth
        for el in holder:
            tag = "" if not sids or not el.get("sid") else f"[{el.get('sid')}] "
            if el.tag == "include":
                lines.append(f"{pad}Include: {el.text}")
            elif el.tag is ET.Comment:
                continue
            elif el.tag == "comment":
                lines.append(f"{pad}// {(el.text or '').replace(chr(10), ' / ')}")
            elif el.tag == "variable":
                kind = ("static " if el.get("static") == "1" else "") + ("const " if el.get("constant") == "1" else "")
                lines.append(f"{pad}{tag}{kind}{el.get('type')} {el.get('name')} = {el.text or ''!r}")
            elif el.tag == "event-group":
                st = "" if el.get("inactive") != "1" else " (inactive)"
                st += " (disabled)" if el.get("disabled") == "1" else ""
                lines.append(f"{pad}{tag}GROUP {el.get('title')!r}{st}" +
                             (f" - {el.get('description')}" if el.get("description") else ""))
                walk(el.find("sub-events"), depth + 1)
            elif el.tag == "event-block":
                head = "EVENT" + (" (OR)" if el.get("any") == "1" else "") + (" (disabled)" if el.get("disabled") == "1" else "")
                lines.append(f"{pad}{tag}{head}")
                conds = el.find("conditions")
                acts = el.find("actions")
                for c in (conds if conds is not None else []):
                    lines.append(f"{pad}  ? {('[' + c.get('sid') + '] ') if sids else ''}{_ace_line(project, c, 'conditions')}")
                for a in (acts if acts is not None else []):
                    lines.append(f"{pad}  > {('[' + a.get('sid') + '] ') if sids else ''}{_ace_line(project, a, 'actions')}")
                walk(el.find("sub-events"), depth + 1)

    walk(root.find("events"), 0)
    return "\n".join(lines)


def count_events(root: ET.Element) -> int:
    return sum(1 for _ in root.iter("event-block"))


def new_sheet_xml(name: str) -> ET.Element:
    root = ET.Element("c2eventsheet")
    root.append(ET.Comment("All the 'name' attributes are ignored by Construct 2 - they are there for readability only."))
    xmlio.sub(root, "name", text=name)
    xmlio.sub(root, "events")
    return root
