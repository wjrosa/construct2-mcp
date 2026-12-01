"""Read and write Construct 2 XML exactly the way the editor does.

Construct 2 saves every project file as UTF-8 XML with a fixed style:
``<?xml version="1.0" encoding="utf-8" ?>``, 4-space indentation, attributes in
alphabetical order, ``<empty />`` with a space before the slash, and ``"``
escaped as ``&quot;`` in text. Re-emitting that style byte for byte means a
file we load and save without changes is unchanged on disk, and real edits make
small, reviewable diffs.
"""
from __future__ import annotations

import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

HEADER = '<?xml version="1.0" encoding="utf-8" ?>'
INDENT = "    "


class FileStyle:
    """Formatting details detected from the original file, reused on save."""

    def __init__(self, newline: str = "\r\n", bom: bool = False, trailing_newline: bool = True,
                 header: str = HEADER):
        self.newline = newline
        self.bom = bom
        self.trailing_newline = trailing_newline
        self.header = header


def _detect_style(raw: bytes) -> FileStyle:
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:] if bom else raw
    newline = "\r\n" if b"\r\n" in text[:4096] else "\n"
    first = text.split(b"\n", 1)[0].rstrip(b"\r").decode("utf-8", "replace")
    header = first if first.startswith("<?xml") else HEADER
    return FileStyle(newline=newline, bom=bom, trailing_newline=text.endswith(b"\n"), header=header)


def parse_bytes(raw: bytes) -> tuple[ET.Element, FileStyle]:
    """Parse keeping comments, attribute order and the ``<x></x>`` vs ``<x />`` distinction.

    An element written as ``<x></x>`` gets ``text == ""``; ``<x />`` gets ``text is None``.
    """
    from xml.parsers import expat

    style = _detect_style(raw)
    builder = ET.TreeBuilder(insert_comments=True)
    p = expat.ParserCreate("utf-8")
    p.ordered_attributes = True
    stack: list[tuple[ET.Element, bool]] = []  # (element, self_closing)

    def start(tag, attrs):
        # CurrentByteIndex points at '<'; find the end of this start tag in the raw bytes.
        i = p.CurrentByteIndex
        j = raw.find(b">", i)
        self_closing = j > 0 and raw[j - 1:j] == b"/"
        el = builder.start(tag, dict(zip(attrs[0::2], attrs[1::2])))
        stack.append((el, self_closing))

    def end(tag):
        el, self_closing = stack.pop()
        builder.end(tag)
        if not self_closing and len(el) == 0 and not el.text:
            el.text = ""

    p.StartElementHandler = start
    p.EndElementHandler = end
    p.CharacterDataHandler = builder.data
    p.CommentHandler = builder.comment
    p.buffer_text = True
    p.Parse(raw, True)
    return builder.close(), style


def load(path: str | os.PathLike) -> tuple[ET.Element, FileStyle]:
    return parse_bytes(Path(path).read_bytes())


def _esc_text(s: str) -> str:
    # Construct 2 stores line breaks inside values (multi-line expressions, text
    # properties) as character references, never as literal newlines.
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&apos;").replace("\r", "&#x0D;").replace("\n", "&#x0A;"))


def _esc_attr(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;").replace("\n", "&#x0A;").replace("\r", "&#x0D;").replace("\t", "&#x09;"))


def _attr(k: str, v: str) -> str:
    # Construct 2 switches to single-quote delimiters when a value holds a double
    # quote (and still escapes it as &quot;).
    q = "'" if '"' in v else '"'
    return f" {k}={q}{_esc_attr(v)}{q}"


def _emit(el: ET.Element, depth: int, out: list[str], newline: str = "\r\n") -> None:
    pad = INDENT * depth
    if el.tag is ET.Comment:
        # The parser normalizes line breaks inside comments to "\n"; restore the file's own.
        out.append(f"{pad}<!--{(el.text or '').replace(chr(10), newline)}-->")
        return
    attrs = "".join(_attr(k, v) for k, v in el.attrib.items())
    children = list(el)
    if not children:
        if el.text is None:
            out.append(f"{pad}<{el.tag}{attrs} />")
        else:
            out.append(f"{pad}<{el.tag}{attrs}>{_esc_text(el.text)}</{el.tag}>")
        return
    out.append(f"{pad}<{el.tag}{attrs}>")
    for c in children:
        _emit(c, depth + 1, out, newline)
    out.append(f"{pad}</{el.tag}>")


def to_bytes(root: ET.Element, style: FileStyle | None = None) -> bytes:
    style = style or FileStyle()
    lines = [style.header]
    _emit(root, 0, lines, style.newline)
    text = style.newline.join(lines)
    if style.trailing_newline:
        text += style.newline
    data = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if style.bom else data


def save(path: str | os.PathLike, root: ET.Element, style: FileStyle | None = None) -> bool:
    """Atomically write root to path. Returns False when the bytes were already identical."""
    path = Path(path)
    data = to_bytes(root, style)
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".c2mcp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return True


def sub(parent: ET.Element, tag: str, attrib: dict[str, str] | None = None, text: str | None = None,
        index: int | None = None) -> ET.Element:
    """Create a child with attributes sorted like Construct 2 writes them."""
    el = ET.Element(tag, dict(sorted((attrib or {}).items())))
    if text is not None:
        el.text = text
    if index is None:
        parent.append(el)
    else:
        parent.insert(index, el)
    return el


def set_attr(el: ET.Element, key: str, value: str) -> None:
    """Set an attribute keeping alphabetical attribute order."""
    items = dict(el.attrib)
    items[key] = value
    el.attrib.clear()
    el.attrib.update(sorted(items.items()))
