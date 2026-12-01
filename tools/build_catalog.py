"""Rebuild src/construct2_mcp/data/builtin_aces.json.

Example parameter values come only from the projects in --public (e.g. the examples
bundled with Construct 2); --private projects contribute ids, names and parameter
names but none of their code. Usage:
  python tools/build_catalog.py --public "C:/Program Files/Construct 2/examples" --private D:/my-games
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from construct2_mcp.harvest import harvest  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--public", nargs="*", default=[])
ap.add_argument("--private", nargs="*", default=[])
a = ap.parse_args()
pub, n1 = harvest([Path(p) for p in a.public])
priv, n2 = harvest([Path(p) for p in a.private], samples=0)
for owner, kinds in priv.items():
    for kind, aces in kinds.items():
        dst = pub[owner][kind]
        for k, v in aces.items():
            if k not in dst:
                for p in v["params"]:
                    p["samples"] = []
                dst[k] = v
            else:
                dst[k]["seen"] += v["seen"]
out = Path(__file__).resolve().parents[1] / "src/construct2_mcp/data/builtin_aces.json"
out.write_text(json.dumps(pub, indent=1, sort_keys=True), encoding="utf-8")
print(f"public sheets {n1}, private sheets {n2}, ACEs {sum(len(k) for o in pub.values() for k in o.values())}")
