"""Resolve every condition/action in the given projects against the catalog and
report the ones that do not resolve. Usage: python tools/resolve_check.py PROJECT_DIR..."""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from construct2_mcp.events import resolve_ace, render  # noqa: E402
from construct2_mcp.project import C2Error, Project  # noqa: E402

total = 0
missing: Counter = Counter()
for arg in sys.argv[1:]:
    for cap in Path(arg).rglob("*.caproj"):
        pr = Project(cap)
        for name in pr.event_sheets():
            root = pr.sheet(name).root
            for tag, kind in (("condition", "conditions"), ("action", "actions")):
                for el in root.iter(tag):
                    total += 1
                    try:
                        resolve_ace(pr, kind, el.get("type"), int(el.get("id")), el.get("behavior"))
                    except C2Error as e:
                        obj = pr.find_object(el.get("type")) if el.get("type") != "System" else None
                        pid = pr.plugin_id(obj) if obj is not None else "System"
                        missing[(pid, el.get("behavior") and "beh", kind, el.get("id"), el.get("name"))] += 1
print(f"{total} ACEs checked, {sum(missing.values())} unresolved ({len(missing)} distinct)")
for k, n in missing.most_common(40):
    print(n, k)
if len(sys.argv) > 1:
    cap = next(Path(sys.argv[1]).rglob("*.caproj"))
    pr = Project(cap)
    first = next(iter(pr.event_sheets()))
    print(render(pr, pr.sheet(first).root)[:2500])
