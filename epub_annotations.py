#!/usr/bin/env python3

"""Create an EPUB copy with KOReader annotations shown inline.

This is deliberately standalone: it uses only the Python standard library and
the already-standalone ``annotation_sync`` helper. No Calibre or Qt imports
here, so it can be tested without Calibre installed.

The original EPUB is never modified. Highlighted text is wrapped in a
``span.ko-annotation`` with the KOReader pen colour, and notes are appended as
a ``span.ko-note`` immediately after the highlight.
"""

from __future__ import annotations

import html
import os
import posixpath
import re
import tempfile
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET

try:  # Inside Calibre
    from calibre_plugins.koreader_annotations.annotation_sync import annotation_items
except ImportError:  # Direct import from tests/
    from annotation_sync import annotation_items


PEN_COLOURS: dict[str, str] = {
    'yellow': '#FFF176',
    'red': '#FFCDD2',
    'green': '#C8E6C9',
    'blue': '#BBDEFB',
    'purple': '#E1BEE7',
    'orange': '#FFE0B2',
}

DEFAULT_COLOUR = '#FFF176'

_TAG_RE = re.compile(r'(<[^>]+>)')
_ENTITY_RE = re.compile(r'&(#x[0-9A-Fa-f]+|#\d+|[A-Za-z][A-Za-z0-9]+);')
_WS_RE = re.compile(r'\s+')
_OPEN_TAG_RE = re.compile(r'<([a-zA-Z][\w:-]*)')
_BLOCK_TAGS = {
    'article', 'aside', 'blockquote', 'br', 'div', 'footer', 'h1', 'h2',
    'h3', 'h4', 'h5', 'h6', 'header', 'hr', 'li', 'ol', 'p', 'pre',
    'section', 'table', 'td', 'th', 'tr', 'ul',
}


def _localname(tag: str) -> str:
    return tag.rsplit('}', 1)[-1].lower()


def _tag_name(piece: str) -> str | None:
    """Return the element name for an opening or closing tag."""
    lower = piece.lower()
    match = _OPEN_TAG_RE.match(lower)
    if not match and lower.startswith('</'):
        match = _OPEN_TAG_RE.match('<' + lower.lstrip('</'))
    return match.group(1) if match else None


def _decode_with_map(raw: str) -> tuple[str, list[tuple[int, int]]]:
    """Decode HTML entities while mapping each decoded char to its raw span."""
    out: list[str] = []
    positions: list[tuple[int, int]] = []
    i = 0
    while i < len(raw):
        match = _ENTITY_RE.match(raw, i)
        if match:
            char = html.unescape(match.group(0)) or match.group(0)
            out.append(char)
            positions.append((i, match.end()))
            i = match.end()
        else:
            out.append(raw[i])
            positions.append((i, i + 1))
            i += 1
    return ''.join(out), positions


def _collapse_whitespace(decoded: str, positions: list[tuple[int, int]]):
    """Collapse whitespace, keeping a map back to the raw XHTML offsets."""
    chars: list[str] = []
    mapped: list[tuple[int, int]] = []
    previous_was_space = False
    for idx, char in enumerate(decoded):
        if char.isspace():
            if not previous_was_space:
                chars.append(' ')
                mapped.append(positions[idx])
            previous_was_space = True
        else:
            chars.append(char)
            mapped.append(positions[idx])
            previous_was_space = False
    return chars, mapped


def _tokenize(markup: str):
    """Split markup into tags and text, flagging text safe to annotate."""
    pieces = _TAG_RE.split(markup)
    tokenised = []
    skip_tag = None
    for idx, piece in enumerate(pieces):
        if idx % 2:
            name = _tag_name(piece)
            if name in ('head', 'script', 'style') and not piece.lower().startswith('</'):
                skip_tag = name
            elif piece.lower().startswith('</') and name == skip_tag:
                skip_tag = None
            tokenised.append((idx, piece, False))
        else:
            tokenised.append((idx, piece, skip_tag is None))
    return pieces, tokenised


def _char_map(pieces: list[str], tokenised):
    """Build a whitespace-normalised view of all annotatable text nodes."""
    chars: list[str] = []
    refs: list[tuple[int, int, int]] = []
    for seg_idx, piece, annotatable in tokenised:
        if seg_idx % 2 and _tag_name(piece) in _BLOCK_TAGS:
            # A newline sentinel prevents highlights from spanning paragraphs
            # or other block elements, which would produce invalid markup.
            chars.append('\n')
            refs.append((-1, 0, 0))
        if not annotatable or not piece:
            continue
        decoded, positions = _decode_with_map(piece)
        normalised, mapped = _collapse_whitespace(decoded, positions)
        for char, (start, end) in zip(normalised, mapped):
            chars.append(char)
            refs.append((seg_idx, start, end))
    return ''.join(chars), refs


def _needle(text) -> str:
    return _WS_RE.sub(' ', html.unescape(str(text or ''))).strip()


def _find_matches(haystack: str, annotations: list[dict]) -> list[tuple[int, int, dict]]:
    matches: list[tuple[int, int, dict]] = []
    for ann in annotations:
        needle = _needle(ann.get('text', ''))
        if not needle:
            # Note-only/bookmark annotations have no text to highlight.
            continue
        start = 0
        while True:
            pos = haystack.find(needle, start)
            if pos < 0:
                break
            end = pos + len(needle)
            if not any(pos < used_end and end > used_start for used_start, used_end, _ in matches):
                matches.append((pos, end, ann))
                break
            start = pos + 1
    return matches


def _colour_for(ann: dict) -> str:
    pen = str(ann.get('pen') or ann.get('color') or '').lower()
    return PEN_COLOURS.get(pen, DEFAULT_COLOUR)


def _opening_tag(ann: dict) -> str:
    colour = _colour_for(ann)
    return (
        '<span class="ko-annotation" '
        f'style="background-color:{colour};">'
    )


def _closing_tag(ann: dict) -> str:
    note = ann.get('note') or ann.get('notes') or ''
    note = str(note).strip()
    if not note:
        return '</span>'
    safe_note = html.escape(note, quote=True)
    return (
        '</span>'
        '<span class="ko-note" title="KOReader note" '
        'style="color:#555;font-style:italic;">'
        f'📝 {safe_note}</span>'
    )


def _insert_highlights(markup: str, annotations: list[dict]) -> tuple[str, int]:
    pieces, tokenised = _tokenize(markup)
    haystack, refs = _char_map(pieces, tokenised)
    matches = _find_matches(haystack, annotations)
    if not matches:
        return markup, 0

    insertions: dict[int, list[tuple[int, str]]] = {}
    for start, end, ann in matches:
        start_seg, start_pos, _ = refs[start]
        end_seg, _, end_pos = refs[end - 1]
        insertions.setdefault(start_seg, []).append((start_pos, _opening_tag(ann)))
        insertions.setdefault(end_seg, []).append((end_pos, _closing_tag(ann)))

    for seg_idx, items in insertions.items():
        # Apply later offsets first. At the same offset, apply opening tags
        # before closing tags so adjacent highlights end up as
        # </span><span ...> rather than <span ...></span>.
        ordered = sorted(
            items,
            key=lambda item: (
                -item[0],
                0 if item[1].startswith('<span class="ko-annotation"') else 1,
            ),
        )
        for pos, text in ordered:
            pieces[seg_idx] = pieces[seg_idx][:pos] + text + pieces[seg_idx][pos:]

    return ''.join(pieces), len(matches)


def _find_opf(zin: zipfile.ZipFile, names: set[str]) -> str:
    container = 'META-INF/container.xml'
    if container in names:
        try:
            root = ET.fromstring(zin.read(container))
            for elem in root.iter():
                if _localname(elem.tag) == 'rootfile' and elem.get('full-path'):
                    return unquote(elem.get('full-path'))
        except Exception:
            pass
    for name in sorted(names):
        if name.lower().endswith('.opf'):
            return name
    raise ValueError('This EPUB has no OPF package file')


def _document_names(zin: zipfile.ZipFile, opf_path: str, names: set[str]) -> list[str]:
    try:
        root = ET.fromstring(zin.read(opf_path))
    except Exception as exc:
        raise ValueError(f'Could not parse {opf_path}: {exc}') from exc

    base = posixpath.dirname(opf_path)
    documents: list[str] = []
    for elem in root.iter():
        if _localname(elem.tag) != 'item':
            continue
        href = elem.get('href')
        if not href:
            continue
        media_type = (elem.get('media-type') or '').lower()
        is_document = (
            media_type in ('application/xhtml+xml', 'text/html')
            or href.lower().endswith(('.xhtml', '.html', '.htm'))
        )
        if not is_document:
            continue
        name = unquote(href)
        name = posixpath.normpath(posixpath.join(base, name)) if base else posixpath.normpath(name)
        if name in names and name not in documents:
            documents.append(name)
    return documents


def _decode_bytes(data: bytes) -> tuple[str, str]:
    try:
        # utf-8-sig strips a BOM if present; write it back as plain utf-8.
        return data.decode('utf-8-sig'), 'utf-8'
    except UnicodeDecodeError:
        return data.decode('latin-1'), 'latin-1'


def annotate_epub(source_epub: str, annotations, dest_epub: str) -> int:
    """Write ``dest_epub`` with KOReader annotations visible inline.

    :return: number of highlights inserted.
    """
    source_epub = os.path.abspath(str(source_epub))
    dest_epub = os.path.abspath(str(dest_epub))
    if source_epub == dest_epub:
        raise ValueError('The annotated EPUB must be saved to a different file')

    anns = [dict(ann) for ann in annotation_items(annotations)]
    out_dir = os.path.dirname(dest_epub) or '.'
    os.makedirs(out_dir, exist_ok=True)

    fd, temp_path = tempfile.mkstemp(prefix='.ko-annotations-', suffix='.epub', dir=out_dir)
    os.close(fd)

    try:
        total = 0
        with zipfile.ZipFile(source_epub, 'r') as zin:
            names = set(zin.namelist())
            opf_path = _find_opf(zin, names)
            documents = _document_names(zin, opf_path, names)

            modified: dict[str, bytes] = {}
            for name in documents:
                original = zin.read(name)
                markup, encoding = _decode_bytes(original)
                annotated, count = _insert_highlights(markup, anns)
                if count:
                    modified[name] = annotated.encode(encoding)
                    total += count

            with zipfile.ZipFile(temp_path, 'w') as zout:
                for info in zin.infolist():
                    data = modified.get(info.filename)
                    if data is None:
                        data = zin.read(info.filename)
                    zout.writestr(info, data)

        os.replace(temp_path, dest_epub)
        return total
    except Exception:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
