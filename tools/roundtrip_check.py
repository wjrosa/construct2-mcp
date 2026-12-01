"""Load and re-save every Construct 2 XML file under the given folders in memory;
report any file whose bytes would change. Usage: python tools/roundtrip_check.py DIR..."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from construct2_mcp import xmlio  # noqa: E402

ok = bad = 0
for root in sys.argv[1:]:
    for p in Path(root).rglob("*"):
        if p.suffix.lower() not in (".xml", ".caproj") or not p.is_file():
            continue
        raw = p.read_bytes()
        if b"<c2" not in raw[:300]:
            continue
        el, style = xmlio.parse_bytes(raw)
        new = xmlio.to_bytes(el, style)
        if new == raw:
            ok += 1
            continue
        bad += 1
        if bad <= 5:
            a, b = raw.decode("utf-8", "replace").splitlines(), new.decode("utf-8", "replace").splitlines()
            for i, (x, y) in enumerate(zip(a, b)):
                if x != y:
                    print(f"DIFF {p} line {i+1}\n  old: {x[:160]!r}\n  new: {y[:160]!r}")
                    break
            else:
                print(f"DIFF {p}: length {len(a)} vs {len(b)} lines; raw tail {raw[-40:]!r} new tail {new[-40:]!r}")
print(f"identical {ok}, changed {bad}")
