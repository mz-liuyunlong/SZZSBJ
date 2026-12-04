"""Read-side description evidence; no DB writes and no rendered upstream HTML."""

from __future__ import annotations

import re
from html.parser import HTMLParser

PREVIEW_LIMIT = 1800
_HIDDEN = {"script", "style", "template", "head", "noscript", "iframe", "svg"}
_BLOCK = {
    "p",
    "div",
    "section",
    "article",
    "blockquote",
    "td",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}
_HEADING = re.compile(
    r"^(?:key\s+features|product\s+(?:features|highlights)|features|highlights|"
    r"bullet\s+points|five\s+(?:bullet\s+)?points|5\s+(?:bullet\s+)?points|"
    r"五点描述|五点|产品特点|产品特性|主要特点|产品卖点)\s*[:：]?\s*$",
    re.I,
)
_MARKER = re.compile(
    r"^(?:[•●▪‣◦✓✔*]|[-–—](?=\s)|(?:\d{1,2}[.)、：:]|[（(]\d{1,2}[）)]))\s*(\S.*)$"
)


class DescriptionParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.lines: list[tuple[str, str]] = []
        self.hidden: list[str] = []
        self.li_depth = 0
        self.kind = "text"

    def flush(self):
        value = " ".join("".join(self.parts).split())
        if value:
            self.lines.append(("li" if self.li_depth else self.kind, value))
        self.parts.clear()

    def handle_starttag(self, tag, attrs):
        if tag in _HIDDEN:
            self.hidden.append(tag)
            return
        if self.hidden:
            return
        if tag == "li":
            self.flush()
            self.li_depth += 1
        elif tag in _BLOCK or tag in {"ul", "ol", "br", "hr"}:
            if self.li_depth:
                self.parts.append(" ")
            else:
                self.flush()
                self.kind = "heading" if tag in {"h1", "h2", "h3", "h4", "h5", "h6"} else "text"

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag == "li" and self.li_depth:
            self.flush()
            self.li_depth -= 1
        elif tag in _BLOCK and not self.li_depth:
            self.flush()
            self.kind = "text"

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def description_lines(value: str | None) -> list[tuple[str, str]]:
    if not value:
        return []
    # Plain text line breaks are structural; pretty-printed HTML line breaks are not.
    if not re.search(r"<\s*/?\s*[a-zA-Z][^>]*>", value):
        from html import unescape

        return [
            ("text", line)
            for raw in unescape(value).splitlines()
            if (line := " ".join(raw.split()))
        ]
    parser = DescriptionParser()
    parser.feed(value)
    parser.close()
    if not parser.hidden:
        parser.flush()
    return parser.lines


def _marked(line: tuple[str, str]) -> str | None:
    kind, value = line
    match = _MARKER.match(value)
    if kind == "li":
        return match.group(1) if match else value
    return match.group(1) if match else None


def _points(lines: list[tuple[str, str]], *, short: bool) -> list[str]:
    # An explicit feature heading makes the immediately following feature block evidence.
    for i, (_, value) in enumerate(lines):
        if not _HEADING.fullmatch(value):
            continue
        selected = []
        for kind, text in lines[i + 1 :]:
            if (
                kind == "heading"
                or _HEADING.fullmatch(text)
                or re.fullmatch(
                    r"(?:specifications?|package contents?|dimensions?|technical details|"
                    r"规格参数|包装清单)\s*[:：]?",
                    text,
                    re.I,
                )
            ):
                break
            selected.append(_marked((kind, text)) or text)
        if selected:
            # Marked items are preferred. Unmarked paragraphs require exactly five.
            marked = []
            for line in lines[i + 1 : i + 1 + len(selected)]:
                item = _marked(line)
                if item:
                    marked.append(item)
            if marked and len(marked) == len(selected):
                return marked
            if len(selected) == 5:
                return selected
    runs: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        item = _marked(line)
        if item:
            current.append(item)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    if short:
        if len(runs) == 1:
            return runs[0]
        if not runs and len(lines) == 5 and all(kind == "text" for kind, _ in lines):
            return [text for _, text in lines]
    # A long description can contain specs, contents etc.; do not count arbitrary lists.
    # Accept only a standalone five-item marked description, or an explicit feature block above.
    elif len(runs) == 1 and len(runs[0]) == len(lines) == 5:
        return runs[0]
    return []


def bullets(value: str | None) -> list[str]:
    return _points(description_lines(value), short=True)


def product_descriptions(
    short_description: str | None, description: str | None
) -> tuple[list[str], str, str]:
    short_lines = description_lines(short_description)
    long_lines = description_lines(description)
    points = _points(short_lines, short=True)
    long_points = _points(long_lines, short=False)
    if not points or (len(points) != 5 and len(long_points) == 5):
        points = long_points or points
    return points, "\n".join(v for _, v in short_lines), "\n".join(v for _, v in long_lines)


def description_payload(
    short_description: str | None, description: str | None, *, preview: bool = True
) -> dict:
    points, short, long = product_descriptions(short_description, description)
    if not preview:
        return {"points": points, "shortDescription": short, "longDescription": long}
    # Bound the list response even when the upstream returns very long HTML.
    return {
        "points": [v[:PREVIEW_LIMIT] for v in points[:10]],
        "pointCount": len(points),
        "shortDescription": short[:PREVIEW_LIMIT],
        "longDescription": long[:PREVIEW_LIMIT],
        "descriptionLength": len(long),
        "descriptionTruncated": len(short) > PREVIEW_LIMIT
        or len(long) > PREVIEW_LIMIT
        or len(points) > 10
        or any(len(v) > PREVIEW_LIMIT for v in points),
    }
