"""Dump UTF-16LE strings from a Windows binary with their offsets (research helper).

Usage: python -I tools/exe_strings.py Construct2.exe OUT.tsv [minlen]
"""
import re
import sys
from pathlib import Path

data = Path(sys.argv[1]).read_bytes()
minlen = int(sys.argv[3]) if len(sys.argv) > 3 else 3
pat = re.compile(rb"(?:[\x09\x0a\x0d\x20-\x7e]\x00){%d,}" % minlen)
with open(sys.argv[2], "w", encoding="utf-8", newline="\n") as f:
    for m in pat.finditer(data):
        s = m.group().decode("utf-16le").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
        f.write(f"{m.start()}\t{s}\n")
