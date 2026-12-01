"""Open a project in Construct 2, report dialogs/status, screenshot it, optionally
save from the editor and diff what the editor rewrote.

Usage: python tests/e2e_editor.py PROJECT.caproj OUT_DIR [--save]
"""
import difflib
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from construct2_mcp import editor  # noqa: E402

cap = Path(sys.argv[1])
out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
snap = out / "before"
if snap.exists():
    shutil.rmtree(snap)
shutil.copytree(cap.parent, snap)
res = editor.open_project(cap)
print(json.dumps(res, indent=1, default=str))
pid = res["pid"]
time.sleep(2)
print("dialogs:", editor.dialogs(pid))
editor.screenshot(pid, out / "opened.png")
if "--save" in sys.argv and not editor.dialogs(pid):
    print(editor.save(pid))
    time.sleep(1)
    for f in sorted(cap.parent.rglob("*.xml")) + [cap]:
        rel = f.relative_to(cap.parent)
        if rel.name.endswith(".uistate.xml"):
            continue
        old = snap / rel
        a = old.read_text(encoding="utf-8").splitlines() if old.exists() else []
        b = f.read_text(encoding="utf-8").splitlines()
        d = list(difflib.unified_diff(a, b, str(rel), str(rel), lineterm="", n=1))
        if d:
            print("\n".join(d[:80]))
    print("diff done")
