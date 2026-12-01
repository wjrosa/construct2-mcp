"""construct2-mcp: an MCP server that gives an AI agent full control of Construct 2.

Two layers:
* project tools read and write the .caproj folder project directly (layouts, layers, instances,
  object types, behaviors, variables, families, event sheets, sounds, settings), validated
  against the installed plugins' edittime.js and written byte-for-byte in the editor's format;
* editor tools drive the running Construct 2 editor through Windows UI Automation (open,
  reload, save, preview, export wizard, dialogs, screenshots, any control) without moving the
  mouse or taking the keyboard.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Image, MCPServer

from . import __version__, editor, events, ops
from .catalog import get_catalog, install_dir, save_learned
from .project import C2Error, Project, backup_root, capx_extract, capx_pack

INSTRUCTIONS = """Construct 2 (r279/r280) editor control.

Work on a FOLDER project (.caproj). A .capx must be capx_extract-ed first.
Typical loop: project_info -> objects_list / layout_get / event_sheet_read -> edit with the
object_*, layout_*, instance_*, events_* tools -> editor_open or editor_reload to see it in
Construct 2 -> editor_export to build. Every edit is checked against the installed plugins and
saved immediately; the first change to each file in a session is backed up (backups_list /
backup_restore).

Events: conditions/actions are {"object": "<object, family or System>", "behavior": "<behavior
name, optional>", "ace": "<name as in the editor, or numeric id>", "params": [...] or {name: value},
"inverted": bool}. Parameter values are Construct 2 expressions as text: a literal string needs its
quotes, e.g. "\\"Hello\\"". Comparisons take = <> < <= > >=, combos take the option label or index,
keys take names like "Space" or "A". Use object_aces to see what an object can do.

If the project is open in Construct 2 with unsaved changes, project edits are refused (the editor
would overwrite them on save). If it is open and saved, the editor is reloaded after each edit
(editor_sync="reload"); pass editor_sync="skip" to batch many edits and call editor_reload once.
Editor tools never steal the mouse or keyboard, except editor_send_keys."""

mcp = MCPServer("construct2", instructions=INSTRUCTIONS, version=__version__)
SYNC_DEFAULT = os.environ.get("C2MCP_EDITOR_SYNC", "reload")


# ---------------------------------------------------------------- helpers
def _project(path: str) -> Project:
    return Project(path)


def _open_in_editor(pr: Project) -> dict | None:
    try:
        for s in editor.status():
            if (s.get("project") or "").lower() == pr.name.lower():
                return s
    except Exception:
        return None
    return None


def _edit(path: str, fn, editor_sync: str | None = None) -> Any:
    """Run an edit, save, and keep an open editor in sync."""
    pr = _project(path)
    sync = editor_sync or SYNC_DEFAULT
    opened = _open_in_editor(pr)
    if opened and opened.get("dirty"):
        raise C2Error(f"{pr.name} is open in Construct 2 (pid {opened['pid']}) with unsaved changes. Save it there "
                      f"(editor_save) or close it, then retry; otherwise the editor would overwrite this edit.")
    result = fn(pr)
    written = pr.save()
    out: dict = {"result": result, "written": written}
    if opened and written:
        if sync == "reload":
            out["editor"] = editor.reload(pr.caproj, opened["pid"])
        else:
            out["editor"] = ("Construct 2 still shows the old version: call editor_reload before using or saving "
                             "it there, or its save will overwrite these files.")
    return out


def _pid(project: str | None, pid: int | None) -> int:
    name = Project(project).name if project else None
    return editor.find_instance(name, pid)


# ---------------------------------------------------------------- project
@mcp.tool()
def project_info(project: str) -> dict:
    """Summary of a Construct 2 folder project: layouts (with their event sheets), event sheets, objects count,
    families, plugins/behaviors used, settings, sounds and files. `project` is the .caproj path or its folder."""
    return _project(project).summary()


@mcp.tool()
def project_templates() -> list[str]:
    """Templates bundled with Construct 2 that project_create can start from."""
    d = install_dir()
    if not d:
        raise C2Error("Construct 2 install not found (set C2_INSTALL_DIR)")
    return sorted(p.stem for p in (d / "templates").glob("*.capx"))


@mcp.tool()
def project_create(folder: str, name: str, template: str = "StandardLandscape16-9") -> dict:
    """Create a new folder project in `folder` (must be empty or missing) from a bundled template, and name it."""
    d = install_dir()
    src = (d / "templates" / f"{template}.capx") if d else None
    if not src or not src.exists():
        raise C2Error(f"Template {template!r} not found. Templates: {project_templates()}")
    cap = capx_extract(src, Path(folder))
    new = cap.with_name(f"{name}.caproj")
    cap.rename(new)
    ui = cap.with_name(cap.stem + ".uistate.xml")
    if ui.exists():
        ui.unlink()
    pr = Project(new)
    ops.set_project_settings(pr, {"name": name})
    # a template carries its own <unique-id>; a new project needs a fresh one, as the editor gives it
    import random
    import string
    pr.root.find("unique-id").text = "".join(random.choices(string.ascii_lowercase + string.digits, k=13))
    pr.save()
    return pr.summary()


@mcp.tool()
def project_set_settings(project: str, settings: dict, editor_sync: str | None = None) -> dict:
    """Change project properties. Keys: name, description, version, author, email, website, id, first_layout,
    pixel_rounding, preview_effects, use_loader_layout, window_size ([w, h]), or any Configuration Settings
    name ("Fullscreen in browser", "Sampling", "Preview browser", ...)."""
    return _edit(project, lambda pr: ops.set_project_settings(pr, settings), editor_sync)


@mcp.tool()
def capx_to_folder(capx: str, folder: str | None = None) -> dict:
    """Unpack a single-file .capx into a folder project (default: next to it, same name) so it can be edited."""
    return {"caproj": str(capx_extract(Path(capx), Path(folder) if folder else None))}


@mcp.tool()
def folder_to_capx(project: str, capx: str) -> dict:
    """Pack a folder project into a single .capx file (UI state files are left out)."""
    return {"capx": str(capx_pack(Path(project), Path(capx)))}


@mcp.tool()
def backups_list(project: str) -> list[dict]:
    """Backups this server made before changing the project's files (one folder per server session)."""
    pr = _project(project)
    base = pr.backup_dir()
    if not base.exists():
        return []
    return [{"session": d.name, "files": [str(f.relative_to(d)) for f in d.rglob("*") if f.is_file()]}
            for d in sorted(base.iterdir(), reverse=True)]


@mcp.tool()
def backup_restore(project: str, session: str | None = None) -> dict:
    """Copy the files saved in a backup session (default: the newest) back over the project."""
    pr = _project(project)
    base = pr.backup_dir()
    sessions = sorted(base.iterdir(), reverse=True) if base.exists() else []
    src = next((s for s in sessions if session in (None, s.name)), None)
    if src is None:
        raise C2Error(f"No backup session {session!r}")
    restored = []
    for f in src.rglob("*"):
        if f.is_file():
            dst = pr.dir / f.relative_to(src)
            shutil.copy2(f, dst)
            restored.append(str(f.relative_to(src)))
    return {"restored": restored, "from": src.name}


# ---------------------------------------------------------------- catalog
@mcp.tool()
def addons_list(kind: str = "plugin") -> list[dict]:
    """Installed plugins (kind="plugin") or behaviors (kind="behavior"): id, name, category, ACE counts."""
    cat = get_catalog()
    table = cat.plugins if kind == "plugin" else cat.behaviors
    return [a.summary() for a in sorted(table.values(), key=lambda a: a.name.lower())]


def _ace_rows(table: dict, kind: str, filt: str | None) -> list[dict]:
    rows = []
    for i, a in sorted(table.items(), key=lambda kv: int(kv[0])):
        if filt and filt.lower() not in (a.get("name", "") + " " + a.get("category", "")).lower():
            continue
        r = {"id": int(i), "name": a.get("name")}
        for k in ("category", "display", "expression", "flags"):
            if a.get(k):
                r[k] = a[k]
        r["params"] = [{k: v for k, v in p.items() if k in ("id", "name", "kind", "options", "initial", "examples")}
                       for p in a.get("params", [])]
        rows.append(r)
    return rows


@mcp.tool()
def object_aces(project: str, object: str, kind: str = "all", filter: str | None = None) -> dict:
    """Everything an object (or family, or "System") can do: its plugin's conditions/actions/expressions, its
    behaviors' ones, and the common ones (position, size, instance variables...). kind: conditions, actions,
    expressions or all. filter: substring of the name/category."""
    cat = get_catalog()
    kinds = ["conditions", "actions", "expressions"] if kind == "all" else [kind]
    if object.lower() == "system":
        return {k: _ace_rows({int(i): v for i, v in cat.builtin["System"].get(k, {}).items()}, k, filter)
                for k in kinds if k != "expressions"}
    pr = _project(project)
    obj = pr.require_object(object)
    out: dict = {"object": obj.get("name"), "plugin": pr.plugin_id(obj)}
    addon = cat.plugin(pr.plugin_id(obj))
    for k in kinds:
        out[k] = _ace_rows(getattr(addon, k), k, filter) if addon else []
        if k != "expressions":
            out[f"common_{k}"] = _ace_rows({int(i): v for i, v in cat.builtin["common"].get(k, {}).items()}, k, filter)
    out["behaviors"] = {}
    for bt in pr.behavior_types(obj):
        ba = cat.behavior(bt.find("behavior").get("id"))
        if ba:
            out["behaviors"][bt.get("name")] = {k: _ace_rows(getattr(ba, k), k, filter) for k in kinds}
    return out


@mcp.tool()
def addon_info(addon: str, kind: str = "plugin", filter: str | None = None) -> dict:
    """Full definition of a plugin or behavior: settings, properties (with options and defaults), conditions,
    actions and expressions. Accepts the addon id or its display name."""
    cat = get_catalog()
    a = cat.plugin(addon) if kind == "plugin" else cat.behavior(addon)
    if a is None:
        raise C2Error(f"No {kind} {addon!r}")
    return {"summary": a.summary(), "settings": a.settings, "properties": a.properties,
            "conditions": _ace_rows(a.conditions, "conditions", filter),
            "actions": _ace_rows(a.actions, "actions", filter),
            "expressions": _ace_rows(a.expressions, "expressions", filter)}


@mcp.tool()
def catalog_learn(path: str) -> dict:
    """Teach the catalog System/common ACEs it does not know yet by harvesting them from a project or a folder
    of projects (.caproj folders and .capx files). Saved per user and used from then on."""
    from .harvest import harvest

    found, sheets = harvest([Path(path)])
    n = save_learned(found)
    get_catalog().reload()
    return {"sheets_scanned": sheets, "new_aces": n}


@mcp.tool()
def catalog_reload() -> dict:
    """Re-read installed plugins/behaviors (after installing a .c2addon)."""
    c = get_catalog()
    c.reload()
    return {"plugins": len(c.plugins), "behaviors": len(c.behaviors),
            "errors": {a.id: a.error for a in list(c.plugins.values()) + list(c.behaviors.values()) if a.error}}


# ---------------------------------------------------------------- objects
@mcp.tool()
def objects_list(project: str, filter: str | None = None) -> list[dict]:
    """Object types and families with plugin, instance variables, behaviors and animations."""
    pr = _project(project)
    items = pr.object_types() + pr.families()
    return [pr.object_info(o) for o in items if not filter or filter.lower() in o.get("name", "").lower()]


@mcp.tool()
def object_create(project: str, name: str, plugin: str, image: str | None = None, frames: list[str] | None = None,
                  animation: str = "Default", speed: float = 5, loop: bool = False, folder: str | None = None,
                  properties: dict | None = None, layout: str | None = None, x: float | None = None,
                  y: float | None = None, editor_sync: str | None = None) -> dict:
    """Add an object type. plugin: id or name (Sprite, Text, TiledBg, 9patch, Keyboard, Mouse, Audio, Function,
    Array, ...). Sprites take `image` (any image file) or `frames` (several); without one a visible placeholder
    is made. Like the editor's Insert Object, a world object also gets one instance placed (on `layout`, default
    the first; at x/y, default just outside the layout) because Construct 2 can only spawn objects at runtime
    that have an instance somewhere. Project-wide plugins (Keyboard, Audio...) get their global instance;
    `properties` sets its values."""
    return _edit(project, lambda pr: ops.create_object(pr, name, plugin, image, frames, animation, speed, loop,
                                                        folder, properties, layout, x, y), editor_sync)


@mcp.tool()
def object_add_frames(project: str, object: str, images: list[str], animation: str = "Default",
                      speed: float | None = None, loop: bool | None = None, replace: bool = False,
                      editor_sync: str | None = None) -> dict:
    """Add frames to a Sprite animation (created if missing); replace=true swaps out the existing frames."""
    return _edit(project, lambda pr: ops.add_animation_frames(pr, object, images, animation, speed, loop, replace),
                 editor_sync)


@mcp.tool()
def object_add_instance_variable(project: str, object: str, name: str, var_type: str = "number",
                                 initial: Any = None, editor_sync: str | None = None) -> dict:
    """Add an instance variable (number, text or boolean) to an object or family; every existing instance gets
    `initial`."""
    return _edit(project, lambda pr: ops.add_instance_variable(pr, object, name, var_type, initial), editor_sync)


@mcp.tool()
def object_add_behavior(project: str, object: str, behavior: str, name: str | None = None,
                        properties: dict | None = None, editor_sync: str | None = None) -> dict:
    """Add a behavior (id or name: Platform, 8Direction, Bullet, Solid, Fade, Sine, ...) to an object or family.
    `properties` overrides defaults on every instance (see addon_info for names and options)."""
    return _edit(project, lambda pr: ops.add_behavior(pr, object, behavior, name, properties), editor_sync)


@mcp.tool()
def family_create(project: str, name: str, members: list[str], editor_sync: str | None = None) -> dict:
    """Create a family of object types that share a plugin."""
    return _edit(project, lambda pr: ops.create_family(pr, name, members), editor_sync)


@mcp.tool()
def object_references(project: str, object: str) -> dict:
    """Where an object or family is used: events, expressions and layout instances."""
    return ops.references(_project(project), object)


@mcp.tool()
def object_delete(project: str, object: str, force: bool = False, editor_sync: str | None = None) -> dict:
    """Delete an object type or family with its instances and images. Refused while events use it unless
    force=true."""
    return _edit(project, lambda pr: ops.delete_object(pr, object, force), editor_sync)


# ---------------------------------------------------------------- layouts
@mcp.tool()
def layout_get(project: str, layout: str) -> dict:
    """Layout size, event sheet, margins and layers (with instance counts)."""
    return ops.layout_info(_project(project), layout)


@mcp.tool()
def layout_create(project: str, name: str, width: int | None = None, height: int | None = None,
                  event_sheet: str | None = "new", folder: str | None = None, copy_from: str | None = None,
                  editor_sync: str | None = None) -> dict:
    """Add a layout. event_sheet: "new" makes "<name> sheet", a name links an existing sheet, null for none.
    copy_from duplicates another layout's layers and instances."""
    return _edit(project, lambda pr: ops.create_layout(pr, name, width, height, event_sheet, folder, copy_from),
                 editor_sync)


@mcp.tool()
def layout_set(project: str, layout: str, width: int | None = None, height: int | None = None,
               event_sheet: str | None = None, margins: list[int] | None = None,
               unbounded_scrolling: bool | None = None, editor_sync: str | None = None) -> dict:
    """Change a layout's size, event sheet, margins or unbounded scrolling."""
    return _edit(project, lambda pr: ops.set_layout_props(pr, layout, width, height, event_sheet, margins,
                                                           unbounded_scrolling), editor_sync)


@mcp.tool()
def layer_add(project: str, layout: str, name: str, index: int | None = None, visible: bool = True,
              background_color: str = "255,255,255", transparent: bool = True, parallax: list[float] = [1, 1],
              opacity: float = 1, editor_sync: str | None = None) -> dict:
    """Add a layer (index 0 = bottom). background_color is "r,g,b"."""
    return _edit(project, lambda pr: ops.add_layer(pr, layout, name, index, visible, background_color, transparent,
                                                    parallax, opacity), editor_sync)


@mcp.tool()
def layer_update(project: str, layout: str, layer: str, name: str | None = None, visible: bool | None = None,
                 background_color: str | None = None, transparent: bool | None = None,
                 parallax: list[float] | None = None, opacity: float | None = None, index: int | None = None,
                 editor_sync: str | None = None) -> dict:
    """Rename, show/hide, recolor, set parallax/opacity or reorder a layer (layer: name or index)."""
    return _edit(project, lambda pr: ops.update_layer(pr, layout, layer, name, visible, background_color,
                                                       transparent, parallax, opacity, index), editor_sync)


@mcp.tool()
def layer_delete(project: str, layout: str, layer: str, editor_sync: str | None = None) -> dict:
    """Delete a layer and its instances."""
    return _edit(project, lambda pr: ops.delete_layer(pr, layout, layer), editor_sync)


@mcp.tool()
def instances_list(project: str, layout: str, layer: str | None = None, object: str | None = None) -> list[dict]:
    """Instances in a layout: uid, object, layer, position, size, angle, opacity, properties, instance variable
    values and behavior properties."""
    return ops.list_instances(_project(project), layout, layer, object)


@mcp.tool()
def instance_add(project: str, layout: str, object: str, x: float = 0, y: float = 0, layer: str | None = None,
                 width: float | None = None, height: float | None = None, angle: float | None = None,
                 opacity: float | None = None, properties: dict | None = None, variables: dict | None = None,
                 behaviors: dict | None = None, editor_sync: str | None = None) -> dict:
    """Place an instance. properties: plugin properties ({"text": "Hi", "initial-visibility": "Invisible"});
    variables: instance variable values; behaviors: {"Platform": {"max-speed": 400}}. Returns it with its uid."""
    fields = {k: v for k, v in dict(width=width, height=height, angle=angle, opacity=opacity, properties=properties,
                                    variables=variables, behaviors=behaviors).items() if v is not None}
    return _edit(project, lambda pr: ops.add_instance(pr, layout, object, x, y, layer, **fields), editor_sync)


@mcp.tool()
def instance_update(project: str, uid: int, x: float | None = None, y: float | None = None,
                    width: float | None = None, height: float | None = None, angle: float | None = None,
                    opacity: float | None = None, layer: str | None = None, properties: dict | None = None,
                    variables: dict | None = None, behaviors: dict | None = None,
                    editor_sync: str | None = None) -> dict:
    """Move, resize, rotate, re-layer or change properties/variables/behavior properties of an instance by uid."""
    fields = {k: v for k, v in dict(x=x, y=y, width=width, height=height, angle=angle, opacity=opacity,
                                    properties=properties, variables=variables, behaviors=behaviors).items()
              if v is not None}
    return _edit(project, lambda pr: ops.update_instance(pr, uid, layer, **fields), editor_sync)


@mcp.tool()
def instance_delete(project: str, uids: list[int], editor_sync: str | None = None) -> dict:
    """Delete instances by uid."""
    def run(pr):
        for u in uids:
            ops.delete_instance(pr, u)
        return {"deleted": uids}
    return _edit(project, run, editor_sync)


# ----------------------------------------------------------------- events
@mcp.tool()
def event_sheet_read(project: str, sheet: str, format: str = "text") -> Any:
    """Read an event sheet. format="text": an indented listing like the editor's, with [sid] on every event,
    condition (?) and action (>); format="json": the same as editable specs (what events_add takes)."""
    pr = _project(project)
    root = pr.sheet(sheet).root
    if format == "json":
        holder = root.find("events")
        return [events.item_to_spec(pr, el) for el in (holder if holder is not None else [])
                if el.tag is not events.ET.Comment]
    return events.render(pr, root) + f"\n({events.count_events(root)} events)"


@mcp.tool()
def event_get(project: str, sheet: str, sid: str) -> dict:
    """One event, group, variable, condition or action as a JSON spec."""
    pr = _project(project)
    el, _ = events.find_by_sid(pr.sheet(sheet).root, sid)
    if el.tag in ("condition", "action"):
        return events.ace_to_spec(pr, el, el.tag + "s")
    return events.item_to_spec(pr, el)


@mcp.tool()
def event_sheet_create(project: str, name: str, folder: str | None = None, editor_sync: str | None = None) -> dict:
    """Add an empty event sheet (attach it with layout_set or include it with events_add type=include)."""
    return _edit(project, lambda pr: ops.create_event_sheet(pr, name, folder), editor_sync)


@mcp.tool()
def events_add(project: str, sheet: str, items: list[dict], parent_sid: str | None = None,
               after_sid: str | None = None, before_sid: str | None = None, index: int | None = None,
               editor_sync: str | None = None) -> dict:
    """Insert events, groups, variables, comments or includes. Without a position they go to the end of the
    sheet; parent_sid puts them as sub-events of an event/group; after_sid/before_sid places them next to an
    item. Item shapes:
      {"conditions": [...], "actions": [...], "sub_events": [...], "or": false, "disabled": false}
      {"type": "group", "title": "...", "description": "", "active": true, "events": [...]}
      {"type": "variable", "name": "Score", "var_type": "number|text|boolean", "value": 0, "constant": false,
       "static": false}
      {"type": "comment", "text": "..."}   {"type": "include", "sheet": "Common"}
    A condition/action: {"object": "Player", "behavior": "Platform"?, "ace": "Is on floor", "params": [...] or
    {"Name": value}, "inverted": false}. Returns the sheet as text with the new sids."""
    def run(pr):
        doc = pr.sheet(sheet)
        built = [events.build_item(pr, it) for it in items]
        events.insert_items(doc, built, parent_sid, after_sid, before_sid, index)
        pr.touch(doc)
        return {"added": [b.get("sid") for b in built]}
    out = _edit(project, run, editor_sync)
    pr = _project(project)
    out["sheet"] = events.render(pr, pr.sheet(sheet).root)
    return out


@mcp.tool()
def event_replace(project: str, sheet: str, sid: str, item: dict, editor_sync: str | None = None) -> dict:
    """Replace an event/group/variable (or a single condition/action) with a new spec, keeping its position.
    Tip: event_get, change the JSON, event_replace."""
    def run(pr):
        doc = pr.sheet(sheet)
        el, parent = events.find_by_sid(doc.root, sid)
        if el.tag in ("condition", "action"):
            new = events.build_ace(pr, el.tag + "s", item)
        else:
            new = events.build_item(pr, item)
        i = list(parent).index(el)
        parent.remove(el)
        parent.insert(i, new)
        pr.touch(doc)
        return {"replaced": sid, "new_sid": new.get("sid")}
    return _edit(project, run, editor_sync)


@mcp.tool()
def ace_add(project: str, sheet: str, event_sid: str, kind: str, ace: dict, index: int | None = None,
            editor_sync: str | None = None) -> dict:
    """Add one condition (kind="condition") or action (kind="action") to an existing event."""
    def run(pr):
        doc = pr.sheet(sheet)
        ev, _ = events.find_by_sid(doc.root, event_sid)
        if ev.tag != "event-block":
            raise C2Error("event_sid must be an event (not a group or variable)")
        holder = ev.find(kind + "s")
        el = events.build_ace(pr, kind + "s", ace)
        holder.insert(len(holder) if index is None else index, el)
        pr.touch(doc)
        return {"added": el.get("sid")}
    return _edit(project, run, editor_sync)


@mcp.tool()
def events_delete(project: str, sheet: str, sids: list[str], editor_sync: str | None = None) -> dict:
    """Delete events, groups, variables, conditions or actions by sid (an event goes with its sub-events)."""
    def run(pr):
        doc = pr.sheet(sheet)
        for s in sids:
            el, parent = events.find_by_sid(doc.root, s)
            parent.remove(el)
        pr.touch(doc)
        return {"deleted": sids}
    return _edit(project, run, editor_sync)


@mcp.tool()
def event_move(project: str, sheet: str, sid: str, parent_sid: str | None = None, after_sid: str | None = None,
               before_sid: str | None = None, index: int | None = None, editor_sync: str | None = None) -> dict:
    """Move an event/group/variable: into parent_sid (as sub-event), next to after_sid/before_sid, or to a
    top-level index."""
    def run(pr):
        doc = pr.sheet(sheet)
        el, parent = events.find_by_sid(doc.root, sid)
        parent.remove(el)
        events.insert_items(doc, [el], parent_sid, after_sid, before_sid, index)
        pr.touch(doc)
        return {"moved": sid}
    return _edit(project, run, editor_sync)


@mcp.tool()
def event_set_flags(project: str, sheet: str, sid: str, disabled: bool | None = None, inverted: bool | None = None,
                    or_block: bool | None = None, group_active: bool | None = None,
                    editor_sync: str | None = None) -> dict:
    """Toggle flags: disabled (event, group or action), inverted (condition), or_block (event), group_active."""
    def run(pr):
        doc = pr.sheet(sheet)
        el, _ = events.find_by_sid(doc.root, sid)

        def flag(attr, on):
            if on is None:
                return
            if on:
                events.xmlio.set_attr(el, attr, "1")
            elif attr in el.attrib:
                del el.attrib[attr]
        flag("disabled", disabled)
        flag("inverted", inverted)
        flag("any", or_block)
        if group_active is not None:
            flag("inactive", not group_active)
        pr.touch(doc)
        return events.item_to_spec(pr, el) if el.tag not in ("condition", "action") else \
            events.ace_to_spec(pr, el, el.tag + "s")
    return _edit(project, run, editor_sync)


# ------------------------------------------------------------------ files
@mcp.tool()
def file_import(project: str, path: str, kind: str = "sound", folder: str | None = None,
                editor_sync: str | None = None) -> dict:
    """Import a sound (kind="sound"), music track ("music") or project file ("file"). For audio, import both the
    .ogg and the .m4a so every browser can play it."""
    return _edit(project, lambda pr: ops.import_file(pr, path, kind, folder), editor_sync)


# ----------------------------------------------------------------- editor
@mcp.tool()
def editor_status() -> list[dict]:
    """Running Construct 2 windows: pid, project, unsaved changes (dirty), open tabs, status bar, dialogs."""
    return editor.status()


@mcp.tool()
def editor_open(project: str) -> dict:
    """Open a project in Construct 2 (starts the editor; reuses a window that already has it open)."""
    return editor.open_project(Project(project).caproj)


@mcp.tool()
def editor_reload(project: str) -> dict:
    """Close and reopen the project in Construct 2 so it shows changes made to the files. Refused when the
    editor has unsaved changes."""
    return editor.reload(Project(project).caproj)


@mcp.tool()
def editor_close(project: str | None = None, pid: int | None = None, discard: bool = False) -> dict:
    """Close a Construct 2 window. Unsaved changes block this unless discard=true."""
    return editor.close(_pid(project, pid), discard)


@mcp.tool()
def editor_save(project: str | None = None, pid: int | None = None) -> dict:
    """Press Save in Construct 2."""
    return editor.save(_pid(project, pid))


@mcp.tool()
def editor_preview(project: str | None = None, pid: int | None = None, debug: bool = False) -> dict:
    """Run the current layout in the browser (Run layout / Debug layout). Construct 2 serves the preview at
    http://localhost:50000 and opens it in the project's preview browser."""
    p = _pid(project, pid)
    st = editor.press(p, "Debug layout" if debug else "Run layout")
    return {"preview_url": "http://localhost:50000", **st}


@mcp.tool()
def editor_export(folder: str, project: str | None = None, pid: int | None = None, platform: str = "HTML5 website",
                  minify: bool = False, options: dict | None = None) -> dict:
    """Export through File > Export project. platform: HTML5 website, NW.js, Cordova, ... (first wizard page).
    minify needs Java. options answers later pages by control caption, e.g. {"Embed style": true}. The result
    lists every page's controls, so an unexpected page can be answered by calling again with options."""
    return editor.export(_pid(project, pid), folder, platform, minify, options)


@mcp.tool()
def editor_screenshot(project: str | None = None, pid: int | None = None) -> Image:
    """Picture of the Construct 2 window (captured even when other windows cover it)."""
    p = _pid(project, pid)
    path = Path(tempfile.gettempdir()) / "construct2-mcp" / f"editor-{p}.png"
    editor.screenshot(p, path)
    return Image(path=str(path))


@mcp.tool()
def editor_dialogs(project: str | None = None, pid: int | None = None) -> list[dict]:
    """Open dialogs and message boxes in Construct 2 with their text and buttons."""
    return editor.dialogs(_pid(project, pid))


@mcp.tool()
def editor_dialog_click(button: str, project: str | None = None, pid: int | None = None,
                        dialog_title: str | None = None) -> dict:
    """Press a button (OK, Cancel, Yes, No, Next, ...) in an open Construct 2 dialog."""
    return editor.dialog_click(_pid(project, pid), button, dialog_title)


@mcp.tool()
def editor_dialog_set_text(value: str, project: str | None = None, pid: int | None = None, field_index: int = 0,
                           dialog_title: str | None = None) -> dict:
    """Type into a text field of an open dialog (by order, 0 = first)."""
    return editor.dialog_set_text(_pid(project, pid), value, field_index, dialog_title)


@mcp.tool()
def editor_ui_tree(project: str | None = None, pid: int | None = None, depth: int = 3,
                   root: str | None = None) -> str:
    """The editor's UI Automation tree (control type, name, automation id), from the main window or a named
    control/dialog. Use it to find controls for editor_ui_act."""
    return editor.ui_tree(_pid(project, pid), depth, root)


@mcp.tool()
def editor_ui_act(name: str, project: str | None = None, pid: int | None = None, control_type: str | None = None,
                  action: str = "invoke", value: str | None = None, within: str | None = None,
                  index: int = 0) -> dict:
    """Act on any editor control by name through UI Automation: invoke (buttons, ribbon), select (tabs, list and
    tree items), expand/collapse, toggle (checkboxes), set_value/get_value, default (a tree item's double-click
    action). No mouse or keyboard is used."""
    return editor.ui_act(_pid(project, pid), name, control_type, action, value, within, index)


@mcp.tool()
def editor_send_keys(keys: str, project: str | None = None, pid: int | None = None) -> dict:
    """LAST RESORT: brings Construct 2 to the front and types with the real keyboard (pywinauto syntax:
    ^s = Ctrl+S, {ENTER}, {F5}). Interrupts whoever is using the PC; prefer editor_ui_act."""
    return editor.send_keys(_pid(project, pid), keys)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
