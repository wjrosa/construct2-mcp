"""Drive the Construct 2 editor (Windows only) without taking over the desktop.

Construct 2 has no scripting API, so this works through Windows UI Automation.
Everything here uses automation *patterns* (Invoke, Select, Expand, Value) and
window messages, which act on the control directly: no mouse movement, no
keystrokes, no focus stealing, so a person can keep using the PC. The single
exception is ``send_keys``, which is opt-in and says so.

The project tree's root item ends with ``*`` while the project has unsaved
changes; that is how ``status`` reports ``dirty``.
"""
from __future__ import annotations

import ctypes
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from .catalog import install_dir
from .project import C2Error

TITLE_PREFIX = "Construct 2 - "


def _desktop():
    from pywinauto import Desktop

    for attempt in range(2):  # comtypes builds its cache on first import; retry once
        try:
            return Desktop(backend="uia")
        except ImportError:
            if attempt:
                raise


def exe_path() -> Path:
    d = install_dir()
    if not d or not (d / "Construct2.exe").exists():
        raise C2Error("Construct2.exe not found. Install Construct 2 (r279/r280) or set C2_INSTALL_DIR.")
    return d / "Construct2.exe"


def _pids() -> list[int]:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Construct2.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, creationflags=0x08000000).stdout
    pids = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) > 1 and parts[1].isdigit():
            pids.append(int(parts[1]))
    return pids


def _is_main(title: str, cls: str) -> bool:
    # the editor frame is an MFC "Afx:" window; message boxes also start with "Construct 2 - "
    # (while a project loads the frame can be titled just "Construct 2", so don't require the " - ")
    return title.startswith("Construct 2") and cls.startswith("Afx:")


def _main_window(pid: int):
    for w in _desktop().windows(process=pid):
        if _is_main(w.window_text(), w.class_name()):
            return w
    return None


def _dialogs(pid: int) -> list:
    """Modal dialogs and message boxes (not the editor's floating, untitled tool windows)."""
    from pywinauto import Desktop

    out = []
    # UIA's top-level enumeration misses owned modal dialogs; win32 sees them all
    for w in Desktop(backend="win32").windows(process=pid, visible_only=True):
        title = w.window_text()
        if _is_main(title, w.class_name()):
            continue
        if w.class_name() == "#32770" or (title and not w.class_name().startswith("Internet Explorer")):
            out.append(_desktop().window(handle=w.handle).wrapper_object())
    return out


def _dialog_info(w) -> dict:
    texts, buttons = [], []
    try:
        for c in w.descendants():
            ct = c.element_info.control_type
            t = c.window_text()
            if ct == "Button" and t:
                buttons.append(t)
            elif ct in ("Text", "Edit", "Document") and t:
                texts.append(t)
    except Exception:
        pass
    return {"title": w.window_text(), "class": w.class_name(), "text": texts[:30], "buttons": buttons[:30],
            "handle": w.handle}


def _find(scope, name=None, control_type=None, auto_id=None):
    """First descendant matching name / control type / automation id (wrappers have no child_window)."""
    for c in scope.descendants(control_type=control_type) if control_type else scope.descendants():
        info = c.element_info
        if (name is None or info.name == name) and (auto_id is None or info.automation_id == auto_id):
            return c
    raise C2Error(f"Control not found: name={name!r} type={control_type!r} id={auto_id!r}")


def _project_tree_root(win):
    try:
        # the Projects bar's inner pane (automation id 133) holds the project tree
        pane = _find(win, control_type="Pane", auto_id="133")
        tree = _find(pane, control_type="Tree")
        items = tree.children(control_type="TreeItem")
        return items[0] if items else None
    except Exception:
        return None


def instance_status(pid: int) -> dict:
    win = _main_window(pid)
    if win is None:
        dl = _dialogs(pid)
        return {"pid": pid, "state": "starting or blocked by a dialog", "dialogs": [_dialog_info(d) for d in dl]}
    title = win.window_text()
    info: dict = {"pid": pid, "title": title}
    root = _project_tree_root(win)
    if root is not None:
        name = root.window_text()
        info["project"] = name.rstrip("*").strip()
        info["dirty"] = name.endswith("*")
    elif title.startswith(TITLE_PREFIX + "Start page"):
        info["project"] = None
    try:
        tabs = _find(win, control_type="Tab", auto_id="-3")
        info["open_tabs"] = [t.window_text() for t in tabs.children(control_type="TabItem")]
    except Exception:
        pass
    try:
        bar = _find(win, control_type="ToolBar", auto_id="59393")
        info["status_bar"] = [b.window_text() for b in bar.children(control_type="Button")]
    except Exception:
        pass
    dl = _dialogs(pid)
    if dl:
        info["dialogs"] = [_dialog_info(d) for d in dl]
    return info


def status() -> list[dict]:
    return [instance_status(p) for p in _pids()]


def find_instance(project_name: str | None = None, pid: int | None = None) -> int:
    if pid:
        if pid not in _pids():
            raise C2Error(f"No Construct 2 process {pid}")
        return pid
    st = status()
    if project_name:
        hits = [s["pid"] for s in st if (s.get("project") or "").lower() == project_name.lower()]
        if not hits:
            raise C2Error(f"Project {project_name!r} is not open in Construct 2. Open: "
                          f"{[s.get('project') for s in st]}")
        return hits[0]
    if len(st) == 1:
        return st[0]["pid"]
    raise C2Error(f"{len(st)} Construct 2 windows are open; pass pid or project. {[(s['pid'], s.get('project')) for s in st]}")


def _is_progress(d) -> bool:
    t = d.window_text().lower()
    return t.startswith(("loading", "exporting", "saving", "packaging"))


def open_project(caproj: Path, timeout: float = 300) -> dict:
    caproj = Path(caproj).resolve()
    from .project import Project

    name = Project(caproj).name
    for s in status():
        if (s.get("project") or "").lower() == name.lower():
            return {"already_open": True, **s}
    # detached, with no inherited handles: the editor must not hold the MCP server's stdio pipe open.
    # Started minimized and NOT activated, then parked off-screen (_park_offscreen): the editor must never
    # appear in front of the person using the PC or take their focus (2026-12-02: pop-ups interrupted the user).
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 7  # SW_SHOWMINNOACTIVE
    p = subprocess.Popen([str(exe_path()), str(caproj)], cwd=str(exe_path().parent), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, startupinfo=si,
                         creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    deadline = time.time() + timeout
    parked = set()
    while time.time() < deadline:
        time.sleep(1)
        if p.poll() is not None:
            raise C2Error(f"Construct 2 exited with code {p.returncode} while opening {caproj}")
        for w in [_main_window(p.pid)] + list(_dialogs(p.pid)):
            if w is not None and w.handle not in parked and _park_offscreen(w.handle):
                parked.add(w.handle)
        # progress windows ("Loading...") are not questions; anything with buttons is (e.g. "Missing effects:
        # ... will be removed from the project. Continue?" - answering Yes strips them, so the caller decides)
        dl = [d for d in _dialogs(p.pid) if not _is_progress(d)]
        questions = [i for i in (_dialog_info(d) for d in dl) if i["buttons"]]
        if questions:
            return {"pid": p.pid, "opened": False, "blocked_by": questions,
                    "hint": "Construct 2 is asking something before it finishes loading: read it, answer with "
                            "editor_dialog_click, then call editor_status."}
        win = _main_window(p.pid)
        if win is not None and not win.window_text().startswith(TITLE_PREFIX + "Start page"):
            st = instance_status(p.pid)
            if st.get("project") and (st.get("status_bar") or ["Ready"])[0] == "Ready":
                time.sleep(2)  # let the ribbon finish initialising before anyone presses it
                if dl:
                    st["dialogs"] = [_dialog_info(d) for d in dl]
                return {"opened": True, **st}
    raise C2Error(f"Construct 2 did not finish opening {caproj} within {timeout}s (pid {p.pid})")


WM_CLOSE = 0x0010


def close(pid: int, discard: bool = False, timeout: float = 30) -> dict:
    st = instance_status(pid)
    if st.get("dirty") and not discard:
        raise C2Error("This Construct 2 window has unsaved changes. Save them (editor_save) or pass discard=true.")
    win = _main_window(pid)
    if win is not None:
        ctypes.windll.user32.PostMessageW(wintypes.HWND(win.handle), WM_CLOSE, 0, 0)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        if pid not in _pids():
            return {"closed": True, "pid": pid}
        for d in _dialogs(pid):
            info = _dialog_info(d)
            # "Save changes to ...?" prompt: only answer it when discarding was asked for
            if discard and any(b in ("No", "&No", "Não") for b in info["buttons"]):
                _invoke_button(d, ("No", "&No", "Não"))
            elif not discard:
                return {"closed": False, "pid": pid, "dialog": info,
                        "hint": "Construct 2 asked something while closing; answer with editor_dialog_click."}
    if discard:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=0x08000000)
        return {"closed": True, "pid": pid, "killed": True}
    raise C2Error(f"Construct 2 (pid {pid}) did not close within {timeout}s")


def reload(caproj: Path, pid: int | None = None) -> dict:
    """Close the project's editor window (it must have no unsaved changes) and reopen it, so the editor
    shows changes made to the files."""
    from .project import Project

    name = Project(caproj).name
    try:
        p = find_instance(name, pid)
    except C2Error:
        p = None
    if p:
        res = close(p)
        if not res.get("closed"):
            return res
    return open_project(caproj)


def _invoke_button(container, titles) -> str:
    titles = (titles,) if isinstance(titles, str) else tuple(titles)
    for ctype in ("Button", "SplitButton"):
        for b in container.descendants(control_type=ctype):
            text = b.window_text()  # read before invoking: the dialog may close and take the button with it
            if text in titles:
                b.invoke()
                return text
    raise C2Error(f"No button {titles[0]!r} here")


def press(pid: int, button: str) -> dict:
    """Invoke a ribbon / toolbar button by its caption (e.g. Save, Run layout, Debug layout, Export project)."""
    win = _main_window(pid)
    if win is None:
        raise C2Error("Main window not available (a dialog may be blocking it)")
    _invoke_button(win, button)
    time.sleep(0.5)
    return instance_status(pid)


def save(pid: int, timeout: float = 60) -> dict:
    win = _main_window(pid)
    qat = _find(win, name="Quick Access Toolbar", control_type="ToolBar")
    _find(qat, name="Save", control_type="Button").invoke()
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        st = instance_status(pid)
        if st.get("dialogs"):
            return {"saved": False, **st, "hint": "Saving opened a dialog; answer it with editor_dialog_click."}
        if not st.get("dirty"):
            return {"saved": True, **st}
    raise C2Error("Save did not finish (project still marked unsaved)")


def dialogs(pid: int) -> list[dict]:
    return [_dialog_info(d) for d in _dialogs(pid)]


def dialog_click(pid: int, button: str, dialog_title: str | None = None) -> dict:
    for d in _dialogs(pid):
        if dialog_title and d.window_text() != dialog_title:
            continue
        try:
            _invoke_button(d, (button, "&" + button))
            time.sleep(0.5)
            return {"clicked": button, "remaining_dialogs": dialogs(pid)}
        except C2Error:
            continue
    raise C2Error(f"No open dialog has a {button!r} button. Dialogs: {dialogs(pid)}")


def dialog_set_text(pid: int, value: str, field_index: int = 0, dialog_title: str | None = None) -> dict:
    for d in _dialogs(pid):
        if dialog_title and d.window_text() != dialog_title:
            continue
        edits = d.descendants(control_type="Edit")
        if len(edits) > field_index:
            edits[field_index].set_edit_text(value)
            return {"set": value, "dialog": _dialog_info(d)}
    raise C2Error("No matching text field in the open dialogs")


# ------------------------------------------------------------------- export
def _post_click(hwnd: int, screen_rect) -> None:
    """Click the middle of screen_rect inside window hwnd with posted messages (no cursor, no focus)."""
    pt = wintypes.POINT((screen_rect.left + screen_rect.right) // 2, (screen_rect.top + screen_rect.bottom) // 2)
    ctypes.windll.user32.ScreenToClient(wintypes.HWND(hwnd), ctypes.byref(pt))
    lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
    ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), 0x0201, 1, lp)  # WM_LBUTTONDOWN, MK_LBUTTON
    ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), 0x0202, 0, lp)  # WM_LBUTTONUP


def _platform_description(d) -> str:
    """The export wizard's description line, which changes when the wizard registers a platform choice."""
    for c in d.descendants(control_type="Pane"):
        if c.element_info.automation_id == "1021":
            return c.window_text()
    return ""


def _page_controls(d) -> dict:
    out: dict = {"title": d.window_text(), "controls": []}
    for c in d.descendants():
        ct = c.element_info.control_type
        name = c.window_text()
        if ct == "CheckBox":
            out["controls"].append({"type": "checkbox", "name": name, "checked": c.get_toggle_state() == 1})
        elif ct == "RadioButton":
            out["controls"].append({"type": "radio", "name": name, "selected": c.is_selected()})
        elif ct == "Edit":
            out["controls"].append({"type": "text", "name": name, "id": c.element_info.automation_id,
                                    "value": c.get_value()})
        elif ct == "ListItem":
            out["controls"].append({"type": "list_item", "name": name, "selected": c.is_selected()})
        elif ct == "Button" and name in ("Next", "Export", "Back", "Cancel"):
            out["controls"].append({"type": "button", "name": name})
    return out


def _apply_options(d, options: dict) -> list[str]:
    applied = []
    for c in d.descendants():
        ct = c.element_info.control_type
        name = c.window_text()
        if name not in options:
            continue
        v = options[name]
        if ct == "CheckBox":
            if (c.get_toggle_state() == 1) != bool(v):
                c.toggle()
            applied.append(name)
        elif ct in ("RadioButton", "ListItem") and v:
            c.select()
            applied.append(name)
        elif ct == "Edit":
            c.set_edit_text(str(v))
            applied.append(name)
    return applied


def export(pid: int, folder: str, platform: str = "HTML5 website", minify: bool = False,
           options: dict | None = None, timeout: float = 600) -> dict:
    """Run File > Export project through its wizard, without input.

    platform: an entry of the first page (HTML5 website, NW.js, Cordova, ...).
    options: {control caption: value} for later pages, e.g. {"Embed style": True} for HTML5 or the NW.js
    platform checkboxes. Every page's controls are returned in ``pages`` so unknown pages can be answered
    on a second run."""
    options = dict(options or {})
    if dialogs(pid):
        raise C2Error(f"Close the open dialog first: {dialogs(pid)}")
    out = Path(folder).resolve()
    out.mkdir(parents=True, exist_ok=True)
    win = _main_window(pid)
    button = _find(win, name="Export project", control_type="Button")
    button.invoke()
    pages = []
    deadline = time.time() + timeout
    handled: set = set()
    tries, last_press = 1, time.time()
    while time.time() < deadline:
        time.sleep(1)
        ds = _dialogs(pid)
        if not ds:
            if pages and any(p.get("pressed") == "Export" for p in pages):
                break
            if not pages and time.time() - last_press > 10:
                # the ribbon ignores an Invoke while the editor is still settling: press again
                if tries >= 3:
                    raise C2Error("The Export wizard did not open after 3 presses of Export project")
                button.invoke()
                tries, last_press = tries + 1, time.time()
            continue
        d = ds[0]
        title = d.window_text()
        key = (title, d.handle)
        if title.startswith("Exporting"):
            continue
        if key in handled:
            continue
        info = _page_controls(d)
        if title == "Choose a platform to export to":
            item = next((c for c in d.descendants(control_type="ListItem") if c.window_text().lower() == platform.lower()), None)
            if item is None:
                _invoke_button(d, "Cancel")
                raise C2Error(f"Unknown platform {platform!r}. Platforms: "
                              f"{[c['name'] for c in info['controls'] if c['type'] == 'list_item']}")
            # Construct 2 only takes the platform from the list's click notification: a UIA select() marks the
            # item selected but the wizard still exports the previous platform. So scroll the item into view and
            # post a click to the list control (window messages: no real mouse, no focus change).
            lst = next(c for c in d.descendants(control_type="List"))
            for _ in range(5):
                try:
                    item.iface_scroll_item.ScrollIntoView()
                except Exception:
                    pass
                time.sleep(0.4)
                _post_click(lst.handle, item.rectangle())
                time.sleep(0.6)
                # (the wizard remembers the last platform, so the description may already be the target's)
                desc = _platform_description(d)
                if item.is_selected() and desc and not desc.lower().startswith("select a platform"):
                    break
            else:
                _invoke_button(d, "Cancel")
                raise C2Error(f"Could not select platform {platform!r} in the export wizard")
            time.sleep(0.5)
            info["platform"] = item.window_text()
            info["pressed"] = _invoke_button(d, "Next")
        elif title == "Export options":
            edit = next(c for c in d.descendants(control_type="Edit") if c.element_info.automation_id == "1000")
            edit.set_edit_text(str(out) + "\\")
            cb = next((c for c in d.descendants(control_type="CheckBox") if c.element_info.automation_id == "1006"), None)
            if cb is not None and (cb.get_toggle_state() == 1) != minify:
                cb.toggle()
            info["applied"] = _apply_options(d, options)
            # HTML5 continues with Next; NW.js (and others) finish this page with Export
            info["pressed"] = _invoke_button(d, ("Next", "Export"))
        else:
            buttons = [b.window_text() for b in d.descendants(control_type="Button")]
            info["applied"] = _apply_options(d, options)
            if "Export" in buttons:
                info["pressed"] = _invoke_button(d, "Export")
            elif "Next" in buttons:
                info["pressed"] = _invoke_button(d, "Next")
            else:
                # a message box: success note or an error; report it and close it
                info["message"] = _dialog_info(d)
                for b in ("Go back to Construct 2", "OK", "Close", "Fechar"):
                    if b in buttons:
                        info["pressed"] = _invoke_button(d, b)
                        break
                pages.append(info)
                handled.add(key)
                if not any(w in " ".join(info["message"]["text"]).lower() for w in ("success", "exported")):
                    return {"exported": False, "folder": str(out), "pages": pages}
                continue
        pages.append(info)
        handled.add(key)
    else:
        raise C2Error(f"Export did not finish within {timeout}s; pages so far: {pages}")
    files = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
    return {"exported": bool(files), "folder": str(out), "files": len(files), "sample": files[:20], "pages": pages}


# --------------------------------------------------------------- inspection
def ui_tree(pid: int, depth: int = 3, root_title: str | None = None, max_items: int = 400) -> str:
    win = _main_window(pid) if not root_title else None
    if root_title:
        for w in _desktop().windows(process=pid):
            if w.window_text() == root_title:
                win = w
                break
        if win is None:
            win = _find(_main_window(pid), name=root_title)
    lines: list[str] = []

    def walk(el, d):
        if len(lines) >= max_items:
            return
        info = el.element_info
        lines.append(f"{'  ' * d}{info.control_type} {info.name!r}" + (f" id={info.automation_id}" if info.automation_id else ""))
        if d < depth:
            for c in el.children():
                walk(c, d + 1)

    walk(win, 0)
    return "\n".join(lines)


def ui_act(pid: int, name: str, control_type: str | None = None, action: str = "invoke", value: str | None = None,
           within: str | None = None, index: int = 0) -> dict:
    """Find a control by name (and type) and act on it through its automation pattern."""
    win = _main_window(pid)
    scope = win
    if within:
        for w in _desktop().windows(process=pid):
            if w.window_text() == within:
                scope = w
                break
        else:
            scope = _find(win, name=within)
    matches = [c for c in scope.descendants() if c.window_text() == name and
               (control_type is None or c.element_info.control_type == control_type)]
    if len(matches) <= index:
        raise C2Error(f"No control named {name!r}" + (f" of type {control_type}" if control_type else ""))
    c = matches[index]
    if action == "invoke":
        c.invoke()
    elif action == "select":
        c.select()
    elif action == "expand":
        c.expand()
    elif action == "collapse":
        c.collapse()
    elif action == "toggle":
        c.toggle()
    elif action == "set_value":
        c.iface_value.SetValue(value or "")
    elif action == "get_value":
        return {"value": c.iface_value.CurrentValue}
    elif action == "default":
        # MSAA default action: what a double-click does (e.g. opens a project tree item)
        from pywinauto.uia_defines import get_elem_interface

        get_elem_interface(c.element_info.element, "LegacyIAccessible").DoDefaultAction()
    elif action == "double_click":
        if not foreground_allowed():
            raise C2Error("double_click moves the real mouse and would interrupt the person using this PC: refused. "
                          "Use invoke/select/expand, or ask the PC's user to allow it (~/.claude/allow-foreground).")
        c.double_click_input()  # needs real input; only for controls with no pattern
    else:
        raise C2Error("action must be invoke, select, expand, collapse, toggle, set_value, get_value, double_click")
    time.sleep(0.3)
    return {"done": action, "control": name, "dialogs": dialogs(pid)}


def foreground_allowed() -> bool:
    """True only while the PC's user has allowed windows to come forward: they created
    ~/.claude/allow-foreground themselves in the last 2 hours. Automation must never steal focus otherwise."""
    try:
        return time.time() - (Path.home() / ".claude" / "allow-foreground").stat().st_mtime < 2 * 3600
    except OSError:
        return False


def _park_offscreen(hwnd: int) -> bool:
    """Move a top-level window left of the virtual desktop WITHOUT activating it (restoring it from minimized
    straight to that spot). UIA patterns keep working there; PrintWindow still photographs it."""
    if foreground_allowed():
        return False

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                    ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                    ("rcNormalPosition", wintypes.RECT)]

    user32 = ctypes.windll.user32
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
        return False
    r = wp.rcNormalPosition
    w, h = max(r.right - r.left, 800), max(r.bottom - r.top, 600)
    x = user32.GetSystemMetrics(76) - w - 256  # SM_XVIRTUALSCREEN
    y = user32.GetSystemMetrics(77)            # SM_YVIRTUALSCREEN
    wp.rcNormalPosition = wintypes.RECT(x, y, x + w, y + h)
    wp.showCmd = 4  # SW_SHOWNOACTIVATE
    if not user32.SetWindowPlacement(hwnd, ctypes.byref(wp)):
        return False
    # SetWindowPlacement pulls the spot back onto a monitor; SetWindowPos does not clamp.
    return bool(user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010))  # NOSIZE|NOZORDER|NOACTIVATE


def send_keys(pid: int, keys: str) -> dict:
    """Type into the editor. THIS BRINGS CONSTRUCT 2 TO THE FRONT AND USES THE REAL KEYBOARD, so it is
    refused unless the PC's user allowed it (foreground_allowed)."""
    if not foreground_allowed():
        raise C2Error("send_keys needs the real keyboard and focus, which would interrupt the person using this "
                      "PC: refused. Use a UIA action (invoke/select/set_value) or edit the project files instead. "
                      "Only the PC's user can allow it, by creating ~/.claude/allow-foreground themselves.")
    win = _main_window(pid)
    win.set_focus()
    win.type_keys(keys, pause=0.03)
    time.sleep(0.3)
    return instance_status(pid)


# --------------------------------------------------------------- screenshot
def screenshot(pid: int, path: Path) -> Path:
    """Capture the editor window with PrintWindow: works while other windows cover it."""
    from PIL import Image

    win = _main_window(pid) or (_dialogs(pid)[0] if _dialogs(pid) else None)
    if win is None:
        raise C2Error("No Construct 2 window to capture")
    hwnd = win.handle
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    hdc = user32.GetWindowDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mdc, bmp)
    user32.PrintWindow(hwnd, mdc, 2)  # PW_RENDERFULLCONTENT

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    bi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(hwnd, hdc)
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    # windows extend 8 px past the visible frame when maximized; crop the invisible border
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path
