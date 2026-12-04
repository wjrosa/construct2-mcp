"""Layouts, layers, instances, object types, behaviors, variables, sounds and
project settings: the structural edits."""
from __future__ import annotations

import copy
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

from . import xmlio
from .catalog import get_catalog, property_key
from .events import new_sheet_xml
from .project import C2Error, Doc, Project, _ci, coerce_prop, default_props, png_size

WORLD_KEYS = ["x", "y", "z", "width", "height", "depth", "hotspotX", "hotspotY", "angle", "opacity"]


def _num(v) -> str:
    """Format numbers like Construct 2 (no trailing .0, up to 9 decimals)."""
    f = float(v)
    if f == int(f):
        return str(int(f))
    return f"{f:.9f}".rstrip("0").rstrip(".")


# ------------------------------------------------------------------ layouts
def layout_info(pr: Project, name: str) -> dict:
    d = pr.layout(name)
    r = d.root
    layers = []
    for layer in r.iter("layer"):
        insts = layer.find("instances")
        layers.append({
            "name": layer.get("name"), "sid": layer.get("sid"),
            "visible": layer.findtext("initially-visible") == "1",
            "background_color": layer.findtext("background-color"),
            "transparent": layer.findtext("transparent") == "1",
            "parallax": [layer.findtext("parallax/x"), layer.findtext("parallax/y")],
            "opacity": layer.findtext("opacity"), "global": layer.findtext("global") == "1",
            "instances": len(insts) if insts is not None else 0,
        })
    return {"name": r.findtext("name"), "sid": r.findtext("sid"), "event_sheet": r.findtext("event-sheet"),
            "size": [r.findtext("size/width"), r.findtext("size/height")],
            "margins": [r.findtext("margins/horizontal"), r.findtext("margins/vertical")],
            "unbounded_scrolling": r.findtext("unbounded-scrolling") == "1", "layers": layers,
            "file": str(d.path.relative_to(pr.dir))}


def _layer(doc: Doc, name: str | int | None) -> ET.Element:
    layers = list(doc.root.iter("layer"))
    if not layers:
        raise C2Error("Layout has no layers")
    if name is None:
        return layers[0]
    if isinstance(name, int) or str(name).isdigit():
        i = int(name)
        if 0 <= i < len(layers):
            return layers[i]
    for la in layers:
        if _ci(la.get("name", "")) == _ci(str(name)):
            return la
    raise C2Error(f"No layer {name!r}. Layers: {[la.get('name') for la in layers]}")


def instance_dict(pr: Project, inst: ET.Element, layer: str | None = None) -> dict:
    d: dict = {"uid": int(inst.get("uid")), "object": inst.get("type")}
    if layer is not None:
        d["layer"] = layer
    w = inst.find("world")
    if w is not None:
        for k in WORLD_KEYS:
            v = w.findtext(k)
            if v is not None:
                d[k] = float(v) if "." in v or "e" in v.lower() else int(v)
    props = inst.find("properties")
    if props is not None and len(props):
        d["properties"] = {p.tag: p.text or "" for p in props}
    iv = inst.find("instance-variables")
    if iv is not None and len(iv):
        d["variables"] = {v.tag: v.text or "" for v in iv}
    bi = inst.find("behavior-instances")
    if bi is not None and len(bi):
        d["behaviors"] = {b.get("type"): {p.tag: p.text or "" for p in (b.find("properties") or [])} for b in bi}
    return d


def list_instances(pr: Project, layout: str, layer=None, object_name: str | None = None) -> list[dict]:
    d = pr.layout(layout)
    out = []
    for la in d.root.iter("layer"):
        if layer is not None and la is not _layer(d, layer):
            continue
        for inst in la.iter("instance"):
            if object_name and _ci(inst.get("type", "")) != _ci(object_name):
                continue
            out.append(instance_dict(pr, inst, la.get("name")))
    return out


def _find_instance(pr: Project, uid: int) -> tuple[Doc, ET.Element, ET.Element]:
    for name, path in pr.layouts().items():
        doc = pr.layout(name)
        for la in doc.root.iter("layer"):
            insts = la.find("instances")
            for inst in (insts if insts is not None else []):
                if inst.get("uid") == str(uid):
                    return doc, insts, inst
    raise C2Error(f"No instance with uid {uid} in any layout")


def _first_frame_png(pr: Project, obj: ET.Element) -> Path | None:
    anims = obj.find("animation-folder")
    if anims is not None:
        a = next(anims.iter("animation"), None)
        if a is not None:
            p = pr.dir / "Animations" / obj.get("name") / a.get("name") / "000.png"
            if p.exists():
                return p
    p = pr.dir / "Textures" / f"{obj.get('name')}.png"
    return p if p.exists() else None


def _existing_instance(pr: Project, type_name: str) -> ET.Element | None:
    for name in pr.layouts():
        for inst in pr.layout(name).root.iter("instance"):
            if _ci(inst.get("type", "")) == _ci(type_name):
                return inst
    return None


def _apply_instance_fields(pr: Project, obj: ET.Element, inst: ET.Element, x=None, y=None, width=None,
                           height=None, angle=None, opacity=None, z=None, properties=None, variables=None,
                           behaviors=None) -> None:
    cat = get_catalog()
    w = inst.find("world")
    for key, val in (("x", x), ("y", y), ("width", width), ("height", height), ("z", z), ("opacity", opacity)):
        if val is not None:
            if w is None:
                raise C2Error(f"{obj.get('name')} is not a world object; it has no position or size")
            w.find(key).text = _num(val)
    if angle is not None:
        w.find("angle").text = _num(float(angle))
    if properties:
        addon = cat.plugin(pr.plugin_id(obj))
        props = inst.find("properties")
        if props is None:
            props = xmlio.sub(inst, "properties", index=0)
        for k, v in properties.items():
            key, text = coerce_prop(addon.properties if addon else [], k, v)
            el = props.find(key)
            if el is None:
                el = xmlio.sub(props, key)
            el.text = text
    if variables:
        names = {v.get("name"): v for v in pr.instance_variables(obj)}
        iv = inst.find("instance-variables")
        for k, v in variables.items():
            var = next((names[n] for n in names if _ci(n) == _ci(k)), None)
            if var is None:
                raise C2Error(f"{obj.get('name')} has no instance variable {k!r}. Variables: {list(names)}")
            if iv is None:
                iv = ET.Element("instance-variables")
                pos = list(inst).index(inst.find("properties")) + 1 if inst.find("properties") is not None else 0
                inst.insert(pos, iv)
            el = iv.find(var.get("name"))
            if el is None:
                el = xmlio.sub(iv, var.get("name"))
            el.text = (str(v).lower() if isinstance(v, bool) else str(v))
    if behaviors:
        bi = inst.find("behavior-instances")
        for bname, bprops in behaviors.items():
            b = next((b for b in (bi if bi is not None else []) if _ci(b.get("type", "")) == _ci(bname)), None)
            if b is None:
                raise C2Error(f"{obj.get('name')} has no behavior {bname!r} on this instance")
            bt = next(t for t in pr.behavior_types(obj) if _ci(t.get("name", "")) == _ci(bname))
            addon = cat.behavior(bt.find("behavior").get("id"))
            props = b.find("properties")
            for k, v in (bprops or {}).items():
                key, text = coerce_prop(addon.properties if addon else [], k, v)
                el = props.find(key)
                if el is None:
                    el = xmlio.sub(props, key)
                el.text = text


def _new_instance_xml(pr: Project, obj: ET.Element) -> ET.Element:
    cat = get_catalog()
    pid = pr.plugin_id(obj)
    addon = cat.plugin(pid)
    if addon is None:
        raise C2Error(f"Plugin {pid!r} is not installed, cannot create an instance from scratch")
    inst = ET.Element("instance", {"type": obj.get("name"), "uid": "0"})
    props = xmlio.sub(inst, "properties")
    for k, v in default_props(addon.properties):
        xmlio.sub(props, k, text=v)
    ivs = pr.instance_variables(obj)
    if ivs:
        iv = xmlio.sub(inst, "instance-variables")
        for v in ivs:
            xmlio.sub(iv, v.get("name"), text=_var_default(v.get("type")))
    bts = pr.behavior_types(obj)
    if bts:
        bi = xmlio.sub(inst, "behavior-instances")
        for bt in bts:
            b = xmlio.sub(bi, "behavior-instance", {"type": bt.get("name")})
            bp = xmlio.sub(b, "properties")
            ba = cat.behavior(bt.find("behavior").get("id"))
            for k, v in default_props(ba.properties if ba else []):
                xmlio.sub(bp, k, text=v)
    if addon.settings.get("type") == "world":
        xmlio.sub(inst, "blend-mode", text="0")
        xmlio.sub(inst, "effect-fallback", text="0")
        w = xmlio.sub(inst, "world")
        size = (32, 32)
        png = _first_frame_png(pr, obj)
        if png:
            size = png_size(png)
        hx, hy = "0.5", "0.5"
        frame = obj.find("animation-folder/animation/frame") if obj.find("animation-folder") is not None else None
        if frame is None:
            a = next(obj.iter("animation"), None)
            frame = a.find("frame") if a is not None else None
        if frame is not None:
            hx, hy = frame.get("hotspotX", "0.5"), frame.get("hotspotY", "0.5")
        elif pid.lower() in ("text", "tiledbg", "9patch", "spritefont2", "textbox", "button", "list", "progressbar",
                             "sliderbar", "tilemap"):
            hx, hy = "0", "0"
        if pid.lower() == "text":
            size = (200, 30)
        for k, v in zip(WORLD_KEYS, ["0", "0", "0", str(size[0]), str(size[1]), "0", hx, hy, "0", "1"]):
            xmlio.sub(w, k, text=v)
    return inst


def _var_default(t: str | None) -> str:
    return {"number": "0", "boolean": "false"}.get(t or "number", "")


def add_instance(pr: Project, layout: str, object_name: str, x: float = 0, y: float = 0, layer=None, **fields) -> dict:
    obj = pr.require_object(object_name, families=False)
    addon = get_catalog().plugin(pr.plugin_id(obj))
    if addon and "pf_singleglobal" in addon.flags:
        raise C2Error(f"{object_name} is a project-wide object ({addon.name}); it has no layout instances")
    doc = pr.layout(layout)
    la = _layer(doc, layer)
    insts = la.find("instances")
    if insts is None:
        insts = ET.Element("instances")
        eff = la.find("effects")
        la.insert(list(la).index(eff) if eff is not None else len(la), insts)
    template = _existing_instance(pr, obj.get("name"))
    inst = copy.deepcopy(template) if template is not None else _new_instance_xml(pr, obj)
    inst.set("uid", pr.new_uid())
    w = inst.find("world")
    if w is not None and template is not None:
        # a cloned instance keeps the template's look but gets the image's natural size
        png = _first_frame_png(pr, obj)
        if png and "width" not in fields and "height" not in fields:
            sw, sh = png_size(png)
            w.find("width").text, w.find("height").text = str(sw), str(sh)
        angle = w.find("angle")  # 9-patch and some other plugins have no angle in <world>
        if angle is not None:
            angle.text = "0"
    insts.append(inst)
    _apply_instance_fields(pr, obj, inst, x=x, y=y, **fields)
    pr.touch(doc)
    return instance_dict(pr, inst, la.get("name"))


def update_instance(pr: Project, uid: int, layer=None, **fields) -> dict:
    doc, holder, inst = _find_instance(pr, uid)
    obj = pr.require_object(inst.get("type"), families=False)
    _apply_instance_fields(pr, obj, inst, **fields)
    if layer is not None:
        target = _layer(doc, layer)
        holder.remove(inst)
        ti = target.find("instances")
        if ti is None:
            ti = xmlio.sub(target, "instances")
        ti.append(inst)
    pr.touch(doc)
    return instance_dict(pr, inst)


def delete_instance(pr: Project, uid: int) -> None:
    doc, holder, inst = _find_instance(pr, uid)
    holder.remove(inst)
    pr.touch(doc)


def add_layer(pr: Project, layout: str, name: str, index: int | None = None, visible: bool = True,
              background_color: str = "255,255,255", transparent: bool = True, parallax=(1, 1),
              opacity: float = 1) -> dict:
    doc = pr.layout(layout)
    layers_el = doc.root.find("layers")
    if any(_ci(la.get("name", "")) == _ci(name) for la in layers_el):
        raise C2Error(f"Layer {name!r} already exists")
    la = ET.Element("layer", {"name": name, "sid": pr.new_sid()})
    for tag, val in (("initially-visible", "1" if visible else "0"), ("background-color", background_color),
                     ("transparent", "1" if transparent else "0")):
        xmlio.sub(la, tag, text=val)
    px = xmlio.sub(la, "parallax")
    xmlio.sub(px, "x", text=_num(parallax[0]))
    xmlio.sub(px, "y", text=_num(parallax[1]))
    for tag, val in (("zoom-rate", "1"), ("opacity", _num(opacity)), ("force-own-texture", "0"), ("global", "0"),
                     ("use-render-cells", "0"), ("blend-mode", "0"), ("effect-fallback", "0")):
        xmlio.sub(la, tag, text=val)
    xmlio.sub(la, "instances")
    xmlio.sub(la, "effects")
    if index is None:
        layers_el.append(la)
    else:
        layers_el.insert(index, la)
    pr.touch(doc)
    return layout_info(pr, layout)


def update_layer(pr: Project, layout: str, layer, name=None, visible=None, background_color=None,
                 transparent=None, parallax=None, opacity=None, index=None) -> dict:
    doc = pr.layout(layout)
    la = _layer(doc, layer)
    if name is not None:
        la.set("name", name)
    if visible is not None:
        la.find("initially-visible").text = "1" if visible else "0"
    if background_color is not None:
        la.find("background-color").text = background_color
    if transparent is not None:
        la.find("transparent").text = "1" if transparent else "0"
    if parallax is not None:
        la.find("parallax/x").text, la.find("parallax/y").text = _num(parallax[0]), _num(parallax[1])
    if opacity is not None:
        la.find("opacity").text = _num(opacity)
    if index is not None:
        parent = doc.root.find("layers")
        parent.remove(la)
        parent.insert(index, la)
    pr.touch(doc)
    return layout_info(pr, layout)


def delete_layer(pr: Project, layout: str, layer) -> dict:
    doc = pr.layout(layout)
    la = _layer(doc, layer)
    parent = doc.root.find("layers")
    if len(parent) == 1:
        raise C2Error("A layout needs at least one layer")
    n = len(la.find("instances") or [])
    parent.remove(la)
    pr.touch(doc)
    return {"deleted_layer": la.get("name"), "instances_removed": n}


def _register(pr: Project, folder_tag: str, item_tag: str, filename: str, folder: str | None) -> None:
    top = pr.root.find(folder_tag)
    target = top
    if folder:
        for part in folder.strip("/").split("/"):
            nxt = next((c for c in target if c.tag == folder_tag and _ci(c.get("name", "")) == _ci(part)), None)
            if nxt is None:
                nxt = ET.Element(folder_tag, {"name": part})
                # sub-folders come before items, like the editor writes them
                idx = len([c for c in target if c.tag == folder_tag])
                target.insert(idx, nxt)
            target = nxt
    xmlio.sub(target, item_tag, text=filename)
    pr.touch(pr.doc)


def _check_name(name: str, what: str) -> None:
    bad = set('\\/:*?"<>|')
    if not name.strip() or any(c in bad for c in name):
        raise C2Error(f"Invalid {what} name {name!r} (no \\ / : * ? \" < > |)")


def create_event_sheet(pr: Project, name: str, folder: str | None = None) -> dict:
    _check_name(name, "event sheet")
    if any(_ci(n) == _ci(name) for n in pr.event_sheets()):
        raise C2Error(f"Event sheet {name!r} already exists")
    path = pr.dir / "Event sheets" / f"{name}.xml"
    if path.exists():
        raise C2Error(f"{path} already exists on disk")
    root = new_sheet_xml(name)
    pr._docs[path.resolve()] = Doc(path.resolve(), root, xmlio.FileStyle(newline=pr.doc.style.newline))
    pr.touch(pr._docs[path.resolve()])
    _register(pr, "event-folder", "event-sheet", f"{name}.xml", folder)
    return {"event_sheet": name, "file": str(path.relative_to(pr.dir))}


def create_layout(pr: Project, name: str, width: int | None = None, height: int | None = None,
                  event_sheet: str | None = "new", folder: str | None = None, copy_from: str | None = None) -> dict:
    _check_name(name, "layout")
    if any(_ci(n) == _ci(name) for n in pr.layouts()):
        raise C2Error(f"Layout {name!r} already exists")
    path = pr.dir / "Layouts" / f"{name}.xml"
    if path.exists():
        raise C2Error(f"{path} already exists on disk")
    ws = pr.root.find("window-size")
    width = width or int(ws.findtext("width"))
    height = height or int(ws.findtext("height"))
    sheet_name = ""
    if event_sheet == "new":
        sheet_name = f"{name} sheet" if not any(_ci(n) == _ci(f"{name} sheet") for n in pr.event_sheets()) else name
        create_event_sheet(pr, sheet_name, folder)
    elif event_sheet:
        sheet_name = next((n for n in pr.event_sheets() if _ci(n) == _ci(event_sheet)), None)
        if sheet_name is None:
            raise C2Error(f"No event sheet {event_sheet!r}")
    if copy_from:
        src = pr.layout(copy_from)
        root = copy.deepcopy(src.root)
        root.find("name").text = name
        root.find("sid").text = pr.new_sid()
        for la in root.iter("layer"):
            la.set("sid", pr.new_sid())
        for inst in root.iter("instance"):
            inst.set("uid", pr.new_uid())
    else:
        root = ET.Element("c2layout")
        xmlio.sub(root, "name", text=name)
        xmlio.sub(root, "sid", text=pr.new_sid())
        xmlio.sub(root, "event-sheet", text=sheet_name)
        sz = xmlio.sub(root, "size")
        xmlio.sub(sz, "width", text=str(width))
        xmlio.sub(sz, "height", text=str(height))
        mg = xmlio.sub(root, "margins")
        xmlio.sub(mg, "horizontal", text="500")
        xmlio.sub(mg, "vertical", text="500")
        xmlio.sub(root, "unbounded-scrolling", text="0")
        xmlio.sub(root, "layers")
        xmlio.sub(root, "nonworld-instances")
        xmlio.sub(root, "effects")
    root.find("event-sheet").text = sheet_name
    root.find("size/width").text, root.find("size/height").text = str(width), str(height)
    doc = Doc(path.resolve(), root, xmlio.FileStyle(newline=pr.doc.style.newline))
    pr._docs[path.resolve()] = doc
    pr.touch(doc)
    if not copy_from:
        add_layer(pr, name, "Layer 0", transparent=False)
    _register(pr, "layout-folder", "layout", f"{name}.xml", folder)
    return {"layout": name, "event_sheet": sheet_name, "file": str(path.relative_to(pr.dir))}


def set_layout_props(pr: Project, layout: str, width=None, height=None, event_sheet=None, margins=None,
                     unbounded_scrolling=None) -> dict:
    doc = pr.layout(layout)
    r = doc.root
    if width is not None:
        r.find("size/width").text = str(int(width))
    if height is not None:
        r.find("size/height").text = str(int(height))
    if event_sheet is not None:
        if event_sheet and not any(_ci(n) == _ci(event_sheet) for n in pr.event_sheets()):
            raise C2Error(f"No event sheet {event_sheet!r}")
        r.find("event-sheet").text = next((n for n in pr.event_sheets() if _ci(n) == _ci(event_sheet)), "")
    if margins is not None:
        r.find("margins/horizontal").text, r.find("margins/vertical").text = str(margins[0]), str(margins[1])
    if unbounded_scrolling is not None:
        r.find("unbounded-scrolling").text = "1" if unbounded_scrolling else "0"
    pr.touch(doc)
    return layout_info(pr, layout)


# ------------------------------------------------------------- object types
def _object_parent(pr: Project, folder: str | None) -> ET.Element:
    top = pr.root.find("object-folder")
    target = top
    for part in (folder or "").strip("/").split("/"):
        if not part:
            continue
        nxt = next((c for c in target if c.tag == "object-folder" and _ci(c.get("name", "")) == _ci(part)), None)
        if nxt is None:
            nxt = ET.Element("object-folder", {"name": part})
            target.insert(len([c for c in target if c.tag == "object-folder"]), nxt)
        target = nxt
    return target


def _placeholder_png(path: Path, w: int = 32, h: int = 32) -> None:
    """A visible stand-in image (checkered magenta square with a dark border) until real art exists."""
    from PIL import Image, ImageDraw

    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (w, h), (230, 60, 200, 255))
    d = ImageDraw.Draw(img)
    for y in range(0, h, 8):
        for x in range(0, w, 8):
            if (x // 8 + y // 8) % 2:
                d.rectangle([x, y, x + 7, y + 7], fill=(250, 150, 235, 255))
    d.rectangle([0, 0, w - 1, h - 1], outline=(40, 20, 40, 255))
    img.save(path)


def _copy_png(src: str | None, dst: Path) -> tuple[int, int]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src:
        s = Path(src)
        if not s.exists():
            raise C2Error(f"Image not found: {s}")
        if s.suffix.lower() != ".png":
            from PIL import Image

            Image.open(s).convert("RGBA").save(dst)
        else:
            shutil.copyfile(s, dst)
    else:
        _placeholder_png(dst)
    return png_size(dst)


def create_object(pr: Project, name: str, plugin: str, image: str | None = None, frames: list[str] | None = None,
                  animation: str = "Default", speed: float = 5, loop: bool = False, folder: str | None = None,
                  properties: dict | None = None, layout: str | None = None, x: float | None = None,
                  y: float | None = None) -> dict:
    """Create an object type. World objects also get one placed instance (on `layout`, default the first
    layout; at x/y, default just outside the layout's top-left corner): Construct 2 can only create an
    object at runtime if an instance of it exists in some layout, and its own Insert Object does the same."""
    info = _create_object_type(pr, name, plugin, image, frames, animation, speed, loop, folder, properties)
    addon = get_catalog().plugin(plugin)
    if addon.settings.get("type") == "world":
        lay = layout or next(iter(pr.layouts()), None)
        if lay:
            png = _first_frame_png(pr, pr.require_object(name, families=False))
            w, h = png_size(png) if png else (32, 32)
            inst = add_instance(pr, lay, name, -w if x is None else x, -h if y is None else y)
            info["placed_instance"] = {"layout": lay, "uid": inst["uid"], "x": inst["x"], "y": inst["y"]}
    return info


def _create_object_type(pr: Project, name: str, plugin: str, image: str | None, frames: list[str] | None,
                        animation: str, speed: float, loop: bool, folder: str | None,
                        properties: dict | None) -> dict:
    _check_name(name, "object")
    if pr.find_object(name) is not None:
        raise C2Error(f"An object or family named {name!r} already exists")
    cat = get_catalog()
    addon = cat.plugin(plugin)
    if addon is None:
        raise C2Error(f"Plugin {plugin!r} is not installed. Installed: {sorted(a.id for a in cat.plugins.values())}")
    single = "pf_singleglobal" in addon.flags
    if single:
        for ot in pr.object_types():
            if _ci(pr.plugin_id(ot)) == _ci(addon.id):
                raise C2Error(f"{addon.name} can only be added once; the project already has {ot.get('name')!r}")
    ot = ET.Element("object-type", {"name": name, "sid": pr.new_sid()})
    xmlio.sub(ot, "plugin", {"id": addon.id})
    if "pf_animations" in addon.flags:
        imgs = frames or [image] if (frames or image) else [None]
        af = xmlio.sub(ot, "animation-folder")
        an = xmlio.sub(af, "animation", {"framecount": str(len(imgs)), "loop": "1" if loop else "0", "name": animation,
                                         "pingpong": "0", "repeatcount": "1", "repeatto": "0", "sid": pr.new_sid(),
                                         "speed": _num(speed)})
        for i, src in enumerate(imgs):
            _copy_png(src, pr.dir / "Animations" / name / animation / f"{i:03d}.png")
            xmlio.sub(an, "frame", {"duration": "1", "hotspotX": "0.5", "hotspotY": "0.5"})
    elif "pf_texture" in addon.flags or "pf_tiling" in addon.flags:
        _copy_png(image, pr.dir / "Textures" / f"{name}.png")
        xmlio.sub(ot, "texture")
    parent = _object_parent(pr, folder if folder is not None else ("Plugins" if single else None))
    parent.append(ot)
    pr.ensure_used("plugin", addon.id)
    if single:
        gi_parent = pr.root.find("global-instances")
        gi = xmlio.sub(gi_parent, "global-instance", {"type": name, "uid": pr.new_uid()})
        defaults = default_props(addon.properties)
        if defaults:
            props = xmlio.sub(gi, "properties")
            for k, v in defaults:
                xmlio.sub(props, k, text=v)
            for k, v in (properties or {}).items():
                key, text = coerce_prop(addon.properties, k, v)
                props.find(key).text = text
    pr.touch(pr.doc)
    return pr.object_info(ot)


def add_animation_frames(pr: Project, object_name: str, images: list[str], animation: str = "Default",
                         speed: float | None = None, loop: bool | None = None, replace: bool = False) -> dict:
    obj = pr.require_object(object_name, families=False)
    af = obj.find("animation-folder")
    if af is None:
        raise C2Error(f"{object_name} has no animations (not a Sprite-like object)")
    an = next((a for a in af.iter("animation") if _ci(a.get("name", "")) == _ci(animation)), None)
    if an is None:
        an = xmlio.sub(af, "animation", {"framecount": "0", "loop": "0", "name": animation, "pingpong": "0",
                                         "repeatcount": "1", "repeatto": "0", "sid": pr.new_sid(), "speed": "5"})
    folder = pr.dir / "Animations" / obj.get("name") / an.get("name")
    if replace:
        for f in list(an.findall("frame")):
            an.remove(f)
        if folder.exists():
            for p in folder.glob("*.png"):
                p.unlink()
    start = len(an.findall("frame"))
    for i, src in enumerate(images):
        _copy_png(src, folder / f"{start + i:03d}.png")
        xmlio.sub(an, "frame", {"duration": "1", "hotspotX": "0.5", "hotspotY": "0.5"})
    xmlio.set_attr(an, "framecount", str(len(an.findall("frame"))))
    if speed is not None:
        xmlio.set_attr(an, "speed", _num(speed))
    if loop is not None:
        xmlio.set_attr(an, "loop", "1" if loop else "0")
    pr.touch(pr.doc)
    return pr.object_info(obj)


def _instances_of(pr: Project, obj: ET.Element):
    names = {_ci(obj.get("name"))}
    if obj.tag == "family":
        names = {_ci(m.text or "") for m in obj.iter("member")}
    for lname in pr.layouts():
        doc = pr.layout(lname)
        for inst in doc.root.iter("instance"):
            if _ci(inst.get("type", "")) in names:
                yield doc, inst


def add_instance_variable(pr: Project, object_name: str, name: str, var_type: str = "number",
                          initial=None) -> dict:
    if var_type not in ("number", "text", "boolean"):
        raise C2Error("var_type must be number, text or boolean")
    obj = pr.require_object(object_name)
    if any(_ci(v.get("name", "")) == _ci(name) for v in pr.instance_variables(obj)):
        raise C2Error(f"{object_name} already has an instance variable {name!r}")
    iv = obj.find("instance-variables")
    if iv is None:
        iv = ET.Element("instance-variables")
        obj.insert(1 if obj.tag == "object-type" else list(obj).index(obj.find("members")) + 1, iv)
    xmlio.sub(iv, "instance-variable", {"name": name, "sid": pr.new_sid(), "type": var_type})
    value = _var_default(var_type) if initial is None else (str(initial).lower() if isinstance(initial, bool)
                                                            else str(initial))
    for doc, inst in _instances_of(pr, obj):
        ivs = inst.find("instance-variables")
        if ivs is None:
            ivs = ET.Element("instance-variables")
            props = inst.find("properties")
            inst.insert(list(inst).index(props) + 1 if props is not None else 0, ivs)
        xmlio.sub(ivs, name, text=value)
        pr.touch(doc)
    pr.touch(pr.doc)
    return pr.object_info(obj)


def add_behavior(pr: Project, object_name: str, behavior: str, name: str | None = None,
                 properties: dict | None = None) -> dict:
    cat = get_catalog()
    addon = cat.behavior(behavior)
    if addon is None:
        raise C2Error(f"Behavior {behavior!r} is not installed. Installed: {sorted(a.id for a in cat.behaviors.values())}")
    obj = pr.require_object(object_name)
    name = name or addon.name.replace(" ", "")
    existing = pr.behavior_types(obj)
    if any(_ci(b.get("name", "")) == _ci(name) for b in existing):
        raise C2Error(f"{object_name} already has a behavior named {name!r}")
    if "bf_onlyone" in addon.flags and any(_ci(b.find("behavior").get("id")) == _ci(addon.id) for b in existing):
        raise C2Error(f"{addon.name} can only be added once per object")
    bs = obj.find("behaviors")
    if bs is None:
        bs = ET.Element("behaviors")
        after = [t for t in ("plugin", "instance-variables", "members") if obj.find(t) is not None]
        obj.insert(list(obj).index(obj.find(after[-1])) + 1 if after else 0, bs)
    bt = xmlio.sub(bs, "behavior-type", {"name": name, "sid": pr.new_sid()})
    xmlio.sub(bt, "behavior", {"id": addon.id})
    defaults = default_props(addon.properties)
    values = dict(defaults)
    for k, v in (properties or {}).items():
        key, text = coerce_prop(addon.properties, k, v)
        values[key] = text
    for doc, inst in _instances_of(pr, obj):
        bi = inst.find("behavior-instances")
        if bi is None:
            bi = ET.Element("behavior-instances")
            anchor = next((t for t in ("instance-variables", "properties") if inst.find(t) is not None), None)
            inst.insert(list(inst).index(inst.find(anchor)) + 1 if anchor else 0, bi)
        b = xmlio.sub(bi, "behavior-instance", {"type": name})
        bp = xmlio.sub(b, "properties")
        for k, _ in defaults:
            xmlio.sub(bp, k, text=values[k])
        pr.touch(doc)
    pr.ensure_used("behavior", addon.id)
    pr.touch(pr.doc)
    return pr.object_info(obj)


def create_family(pr: Project, name: str, members: list[str]) -> dict:
    _check_name(name, "family")
    if pr.find_object(name) is not None:
        raise C2Error(f"{name!r} already exists")
    objs = [pr.require_object(m, families=False) for m in members]
    if not objs:
        raise C2Error("A family needs at least one member")
    pids = {pr.plugin_id(o) for o in objs}
    if len(pids) != 1:
        raise C2Error(f"All family members must use the same plugin, got {sorted(pids)}")
    fams = pr.root.find("families")
    fam = xmlio.sub(fams, "family", {"name": name, "plugin-id": pids.pop(), "sid": pr.new_sid()})
    ms = xmlio.sub(fam, "members")
    for o in objs:
        xmlio.sub(ms, "member", text=o.get("name"))
    pr.touch(pr.doc)
    return pr.object_info(fam)


def references(pr: Project, name: str) -> dict:
    """Where an object/family name is used: events (type= and params) and layout instances."""
    import re

    pat = re.compile(rf"(?<![\w.]){re.escape(name)}(?=\.|\b)", re.IGNORECASE)
    ev = []
    for sname in pr.event_sheets():
        for el in pr.sheet(sname).root.iter():
            if el.tag in ("condition", "action") and _ci(el.get("type", "")) == _ci(name):
                ev.append({"sheet": sname, "sid": el.get("sid"), "as": "object"})
            elif el.tag == "param" and el.text and pat.search(el.text):
                ev.append({"sheet": sname, "text": el.text[:120], "as": "expression"})
    insts = [{"layout": la, "uid": i["uid"]} for la in pr.layouts()
             for i in list_instances(pr, la, object_name=name)]
    return {"events": ev, "instances": insts}


def delete_object(pr: Project, name: str, force: bool = False) -> dict:
    obj = pr.require_object(name)
    refs = references(pr, obj.get("name"))
    if refs["events"] and not force:
        raise C2Error(f"{name} is used by {len(refs['events'])} event(s)/expression(s); delete those first or pass "
                      f"force=true (events will then reference a missing object). First: {refs['events'][:5]}")
    removed = 0
    if obj.tag == "object-type":
        for doc, inst in list(_instances_of(pr, obj)):
            for holder in doc.root.iter("instances"):
                if inst in list(holder):
                    holder.remove(inst)
                    removed += 1
            pr.touch(doc)
        for fam in pr.families():
            for ms in fam.iter("members"):
                for m in list(ms):
                    if _ci(m.text or "") == _ci(obj.get("name")):
                        ms.remove(m)
        gis = pr.root.find("global-instances")
        for gi in list(gis if gis is not None else []):
            if _ci(gi.get("type", "")) == _ci(obj.get("name")):
                gis.remove(gi)
        for p in (pr.dir / "Animations" / obj.get("name"), pr.dir / "Textures" / f"{obj.get('name')}.png"):
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()
    parents = {c: p for p in pr.root.iter() for c in p}
    parents[obj].remove(obj)
    pr.touch(pr.doc)
    return {"deleted": obj.get("name"), "instances_removed": removed, "dangling_event_refs": len(refs["events"])}


# ------------------------------------------------------------- sounds/files
def import_file(pr: Project, src: str, kind: str = "sound", folder: str | None = None) -> dict:
    s = Path(src)
    if not s.exists():
        raise C2Error(f"File not found: {s}")
    tag, sub, item = {"sound": ("sounds-folder", "Sounds", "file"), "music": ("music-folder", "Music", "file"),
                      "file": ("files-folder", "Files", "file")}[kind]
    if kind in ("sound", "music") and s.suffix.lower() not in (".ogg", ".m4a", ".webm", ".mp3", ".wav"):
        raise C2Error("Sounds/music should be .ogg + .m4a (Construct 2 needs both for all browsers)")
    dst = pr.dir / sub / s.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(s, dst)
    top = pr.root.find(tag)
    if top is None:
        top = xmlio.sub(pr.root, tag)
    folder_tag = "file-folder" if kind == "file" else tag
    target = top
    for part in (folder or "").strip("/").split("/"):
        if part:
            nxt = next((c for c in target if c.tag == folder_tag and _ci(c.get("name", "")) == _ci(part)), None)
            if nxt is None:
                nxt = ET.Element(folder_tag, {"name": part})
                target.insert(0, nxt)
            target = nxt
    if not any(_ci(f.get("name", "")) == _ci(s.name) for f in top.iter("file")):
        xmlio.sub(target, item, {"name": s.name})
    pr.touch(pr.doc)
    return {"imported": str(dst.relative_to(pr.dir))}


# ---------------------------------------------------------- project settings
TOP_SETTINGS = {"name": "name", "description": "description", "version": "version", "author": "author",
                "email": "author-email", "website": "author-website", "id": "app-id", "first_layout": "first-layout",
                "pixel_rounding": "pixel-rounding", "preview_effects": "preview-effects",
                "use_loader_layout": "use-loader-layout"}


def set_project_settings(pr: Project, settings: dict) -> dict:
    changed = {}
    for k, v in settings.items():
        key = k.strip().lower().replace(" ", "_").replace("-", "_")
        if key == "window_size":
            ws = pr.root.find("window-size")
            ws.find("width").text, ws.find("height").text = str(int(v[0])), str(int(v[1]))
        elif key in TOP_SETTINGS:
            el = pr.root.find(TOP_SETTINGS[key])
            if el is None:
                raise C2Error(f"Project file has no <{TOP_SETTINGS[key]}>")
            if key == "first_layout" and v and not any(_ci(n) == _ci(v) for n in pr.layouts()):
                raise C2Error(f"No layout {v!r}")
            el.text = ("1" if v else "0") if isinstance(v, bool) else str(v)
        else:
            props = pr.root.find("configuration-settings")
            p = next((p for p in props if _ci(p.get("name", "")) == _ci(k)), None)
            if p is None:
                raise C2Error(f"Unknown setting {k!r}. Top-level: {list(TOP_SETTINGS)} + window_size; configuration: "
                              f"{[p.get('name') for p in props]}")
            p.text = str(v)
        changed[k] = v
    pr.touch(pr.doc)
    return changed
