"""The ACE catalog: every condition, action and expression the editor knows.

Plugins and behaviors describe themselves in ``edittime.js`` by calling SDK
functions (``AddCondition``, ``AddNumberParam``...). We run each file in an
embedded JavaScript engine (duktape via dukpy) with stub versions of those
functions and record what it declares, exactly as the editor would see it.

System ACEs and the "common" ACEs every object gets (position, size, instance
variables, Destroy...) are built into the editor's C++ code; their ids come from
``data/builtin_aces.json``, harvested from real projects (see
tools/harvest_builtin_aces.py).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path

PRELUDE = r"""
var __bits = {};
(function(){
  var names = ["pf_singleglobal","pf_texture","pf_tiling","pf_animations","pf_position_aces","pf_size_aces",
    "pf_angle_aces","pf_appearance_aces","pf_zorder_aces","pf_nosize","pf_effects","pf_predraw","pf_deprecated",
    "pf_behavior_aces"];
  for (var i=0;i<names.length;i++){ this[names[i]] = 1<<i; __bits[names[i]] = 1<<i; }
  var c = ["cf_trigger","cf_fake_trigger","cf_static","cf_not_invertible","cf_deprecated","cf_incompatible_with_triggers",
    "cf_looping","cf_fast_trigger"];
  for (var i=0;i<c.length;i++){ this[c[i]] = 1<<i; __bits[c[i]] = 1<<i; }
  this.af_deprecated = 1; __bits.af_deprecated = 1;
  var e = ["ef_deprecated","ef_return_number","ef_return_string","ef_return_any","ef_variadic_parameters"];
  for (var i=0;i<e.length;i++){ this[e[i]] = 1<<i; __bits[e[i]] = 1<<i; }
  var b = ["bf_onlyone"];
  this.bf_onlyone = 1; __bits.bf_onlyone = 1;
  this.cf_none = 0; this.af_none = 0; this.ef_none = 0; this.pf_none = 0; this.bf_none = 0;
  var ept = ["ept_integer","ept_float","ept_text","ept_color","ept_font","ept_combo","ept_link","ept_section"];
  for (var i=0;i<ept.length;i++){ this[ept[i]] = ept[i].substr(4); }
}).call(this);

var __ace = {conditions: [], actions: [], expressions: []};
var __params = [];
var __combo = [];
function __p(kind, name, desc, extra){ var p = {kind: kind, name: String(name), description: desc===undefined?"":String(desc)};
  if (extra) for (var k in extra) p[k] = extra[k]; __params.push(p); }
function __id(x){ return (typeof x === "number" && x === Math.floor(x)) ? x : null; }
function AddNumberParam(n,d,init,id){ __p("number",n,d,{initial: init===undefined?null:String(init), id_override: __id(id)}); }
function AddStringParam(n,d,init,id){ __p("string",n,d,{initial: init===undefined?null:String(init), id_override: __id(id)}); }
function AddAnyTypeParam(n,d,init,id){ __p("any",n,d,{initial: init===undefined?null:String(init), id_override: __id(id)}); }
function AddCmpParam(n,d){ __p("cmp",n,d,{options:["=","≠","<","≤",">","≥"]}); }
function AddComboParamOption(t){ __combo.push(String(t)); }
function AddComboParam(n,d,init,id){ __p("combo",n,d,{options: __combo, initial: init===undefined?0:init, id_override: __id(id)}); __combo = []; }
function AddObjectParam(n,d){ __p("object",n,d); }
function AddLayerParam(n,d){ __p("layer",n,d); }
function AddLayoutParam(n,d){ __p("layout",n,d); }
function AddKeybParam(n,d){ __p("keyboard",n,d); }
function AddAudioFileParam(n,d){ __p("audiofile",n,d); }
function AddAnimationParam(n,d){ __p("animation",n,d); }
function AddFileParam(n,d){ __p("projectfile",n,d); }
function AddFunctionNameParam(n,d){ __p("functionname",n,d); }
function AddObjectInstanceVarParam(n,d){ __p("instancevar",n,d); }
function AddVariadicParams(n,d){ __p("variadic",n,d); }
function AddVariableParam(n,d){ __p("variable",n,d); }
function AddCondition(id, flags, list, cat, disp, desc, script){
  __ace.conditions.push({id:id, flags:flags|0, name:String(list), category:String(cat), display:String(disp),
    description: String(desc||""), script:String(script||""), params: __params}); __params = []; }
function AddAction(id, flags, list, cat, disp, desc, script){
  __ace.actions.push({id:id, flags:flags|0, name:String(list), category:String(cat), display:String(disp),
    description: String(desc||""), script:String(script||""), params: __params}); __params = []; }
function AddExpression(id, flags, list, cat, exp, desc){
  __ace.expressions.push({id:id, flags:flags|0, name:String(list), category:String(cat), expression:String(exp),
    description: String(desc||""), params: __params}); __params = []; }
function ACESDone(){}
var cr = {
  Property: function(type, name, initial, desc, param, readonly){
    this.type = type; this.name = String(name); this.initial = initial===undefined?null:String(initial);
    this.description = desc===undefined?"":String(desc); this.options = param===undefined?null:String(param);
    this.readonly = !!readonly; },
  do_cmp: function(){ return false; },
  RGB: function(r, g, b){ return r + "," + g + "," + b; },  // layouts store colors as "r,g,b"
  GetRValue: function(){ return 0; }, GetGValue: function(){ return 0; }, GetBValue: function(){ return 0; },
  vector2: function(x, y){ this.x = x; this.y = y; },
  rect: function(l, t, r, b){ this.left = l; this.top = t; this.right = r; this.bottom = b; },
  quad: function(){}, color: function(){}
};
function assert2(){}
function lang(key){ return String(key); }  // editor UI string lookup; only used for link labels
function CreateIDEObjectType(){ return {}; }
function CreateIDEInstance(){ return {}; }
function CreateIDEBehaviorType(){ return {}; }
function IDEObjectType(){} function IDEInstance(){} function IDEBehaviorType(){} function IDEBehaviorInstance(){}
var property_list = [];
"""

EPILOGUE = r"""
(function(){
  var s = null, kind = null;
  if (typeof GetPluginSettings === "function") { s = GetPluginSettings(); kind = "plugin"; }
  else if (typeof GetBehaviorSettings === "function") { s = GetBehaviorSettings(); kind = "behavior"; }
  var settings = {};
  if (s) for (var k in s) settings[k] = (typeof s[k] === "number" || typeof s[k] === "boolean") ? s[k] : String(s[k]);
  var props = [];
  for (var i=0;i<property_list.length;i++){ var p = property_list[i]; if (p && p.name !== undefined)
    props.push({type:p.type, name:p.name, initial:p.initial, description:p.description, options:p.options, readonly:p.readonly}); }
  return {kind: kind, settings: settings, aces: __ace, properties: props, bits: __bits};
})()
"""

FLAG_PREFIX = {"plugin": "pf_", "behavior": "bf_", "conditions": "cf_", "actions": "af_", "expressions": "ef_"}


def property_key(name: str) -> str:
    """'Initial visibility' -> 'initial-visibility' (how layouts store instance properties)."""
    return re.sub(r"\s+", "-", name.strip().lower())


@dataclass
class Addon:
    id: str
    kind: str  # plugin | behavior | builtin
    name: str
    path: str
    settings: dict = field(default_factory=dict)
    conditions: dict[int, dict] = field(default_factory=dict)
    actions: dict[int, dict] = field(default_factory=dict)
    expressions: dict[int, dict] = field(default_factory=dict)
    properties: list[dict] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    error: str | None = None

    def summary(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "category": self.settings.get("category", ""),
                "type": self.settings.get("type", ""), "flags": self.flags, "conditions": len(self.conditions),
                "actions": len(self.actions), "expressions": len(self.expressions), "error": self.error}


def _decode_flags(value: int, bits: dict, prefix: str) -> list[str]:
    return [k for k, v in bits.items() if k.startswith(prefix) and value & v]


def install_dir() -> Path | None:
    """Locate the Construct 2 install (env C2_INSTALL_DIR, registry, default paths)."""
    env = os.environ.get("C2_INSTALL_DIR")
    cands = [Path(env)] if env else []
    try:
        import winreg

        for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        try:
                            with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sk:
                                if "Construct 2" in str(winreg.QueryValueEx(sk, "DisplayName")[0]):
                                    cands.append(Path(winreg.QueryValueEx(sk, "InstallLocation")[0]))
                        except OSError:
                            continue
            except OSError:
                continue
    except ImportError:
        pass
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramW6432")):
        if base:
            cands.append(Path(base) / "Construct 2")
    for c in cands:
        if (c / "Construct2.exe").exists() or (c / "exporters" / "html5").is_dir():
            return c
    return None


def addon_dirs() -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    inst = install_dir()
    if inst:
        out += [("plugin", inst / "exporters/html5/plugins"), ("behavior", inst / "exporters/html5/behaviors")]
    appdata = os.environ.get("APPDATA")
    if appdata:  # per-user addons installed with .c2addon
        out += [("plugin", Path(appdata) / "Construct2/plugins"), ("behavior", Path(appdata) / "Construct2/behaviors")]
    for extra in filter(None, os.environ.get("C2_ADDON_DIRS", "").split(os.pathsep)):
        out += [("plugin", Path(extra) / "plugins"), ("behavior", Path(extra) / "behaviors")]
    return [(k, d) for k, d in out if d.is_dir()]


def _read_js(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def load_addon(path: Path, kind_hint: str) -> Addon:
    import dukpy

    src = _read_js(path)
    try:
        res = dukpy.evaljs([PRELUDE, src, EPILOGUE])
    except Exception as e:  # a broken third-party addon must not break the catalog
        return Addon(id=path.parent.name, kind=kind_hint, name=path.parent.name, path=str(path),
                     error=f"edittime.js failed: {str(e).splitlines()[0][:200]}")
    s = res.get("settings") or {}
    kind = res.get("kind") or kind_hint
    bits = res.get("bits") or {}
    a = Addon(id=str(s.get("id", path.parent.name)), kind=kind, name=str(s.get("name", path.parent.name)),
              path=str(path), settings=s, properties=res.get("properties") or [])
    a.flags = _decode_flags(int(s.get("flags", 0) or 0), bits, FLAG_PREFIX[kind])
    for k in ("conditions", "actions", "expressions"):
        table = getattr(a, k)
        for ace in res["aces"][k]:
            ace["flags"] = _decode_flags(int(ace.get("flags", 0)), bits, FLAG_PREFIX[k])
            for i, p in enumerate(ace["params"]):
                # a 4th argument to Add*Param overrides the stored param id (kept for
                # compatibility after an addon reorders its parameters)
                ov = p.pop("id_override", None)
                p["id"] = i if ov is None else int(ov)
            table[int(ace["id"])] = ace
    return a


class Catalog:
    def __init__(self) -> None:
        self.plugins: dict[str, Addon] = {}
        self.behaviors: dict[str, Addon] = {}
        self.builtin: dict = {}
        self.reload()

    def reload(self) -> None:
        self.plugins.clear()
        self.behaviors.clear()
        for kind, d in addon_dirs():
            for f in sorted(d.glob("*/edittime.js")):
                a = load_addon(f, kind)
                table = self.plugins if a.kind == "plugin" else self.behaviors
                # later dirs (user addons) override bundled ones with the same id
                table[a.id.lower()] = a
        self.builtin = json.loads(resources.files("construct2_mcp.data").joinpath("builtin_aces.json")
                                  .read_text(encoding="utf-8"))
        user = _user_builtin_path()
        if user.exists():
            merge_builtin(self.builtin, json.loads(user.read_text(encoding="utf-8")))

    @staticmethod
    def _lookup(table: dict[str, Addon], key: str) -> Addon | None:
        """By addon id ('EightDir'), else by display name ('8 Direction', '8Direction')."""
        a = table.get(key.lower())
        if a is not None:
            return a
        n = re.sub(r"[^a-z0-9]", "", key.lower())
        return next((x for x in table.values() if re.sub(r"[^a-z0-9]", "", x.name.lower()) == n), None)

    def plugin(self, plugin_id: str) -> Addon | None:
        return self._lookup(self.plugins, plugin_id)

    def behavior(self, behavior_id: str) -> Addon | None:
        return self._lookup(self.behaviors, behavior_id)

    def builtin_ace(self, owner: str, kind: str, ace_id: int) -> dict | None:
        return self.builtin.get(owner, {}).get(kind, {}).get(str(ace_id))


def _user_builtin_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "construct2-mcp"
    return base / "builtin_aces.learned.json"


def merge_builtin(into: dict, extra: dict) -> int:
    added = 0
    for owner, kinds in extra.items():
        for kind, aces in kinds.items():
            dst = into.setdefault(owner, {}).setdefault(kind, {})
            for k, v in aces.items():
                if k not in dst:
                    dst[k] = v
                    added += 1
    return added


def save_learned(extra: dict) -> int:
    path = _user_builtin_path()
    cur = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    n = merge_builtin(cur, extra)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cur, indent=1, sort_keys=True), encoding="utf-8")
    return n


@lru_cache(maxsize=1)
def get_catalog() -> Catalog:
    return Catalog()
