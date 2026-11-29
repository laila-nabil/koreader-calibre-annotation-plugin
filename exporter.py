#!/usr/bin/env python3

"""Annotation exporter for KOReader Annotations Calibre plugin.

Provides export to JSON, Markdown, and HTML formats.
"""

import json
import os
from datetime import datetime

try:
    from calibre_plugins.koreader_annotations.annotation_sync import annotation_items
except ImportError:  # standalone (tests, scripts)
    from annotation_sync import annotation_items


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def export_annotations(book_title: str, annotations: list | dict, fmt: str, output_dir: str) -> str:
    """Export annotations for one book to a file.

    :param book_title: Title of the book (used in filename and content).
    :param annotations: List or numbered-dict of annotation dicts from KOReader.
    :param fmt: One of 'json', 'markdown', 'html'.
    :param output_dir: Directory to write the file into.
    :return: Absolute path of the written file.
    :raises ValueError: If fmt is not recognised.
    """
    items = _normalise(annotations)
    safe_title = _safe_filename(book_title)

    if fmt == 'json':
        content = _to_json(book_title, items)
        ext = 'json'
    elif fmt in ('markdown', 'md'):
        content = _to_markdown(book_title, items)
        ext = 'md'
    elif fmt == 'html':
        content = _to_html(book_title, items)
        ext = 'html'
    else:
        raise ValueError(f'Unknown export format: {fmt!r}. Choose json, markdown, or html.')

    os.makedirs(output_dir, exist_ok=True)
    filename = f'{safe_title}_annotations.{ext}'
    path = os.path.join(output_dir, filename)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(content)
    return path


def export_all_annotations(
    books: list[tuple[str, list | dict]],
    fmt: str,
    output_dir: str,
) -> list[str]:
    """Export annotations for multiple books.

    :param books: List of (book_title, annotations) tuples.
    :param fmt: 'json', 'markdown', or 'html'.
    :param output_dir: Directory to write files into.
    :return: List of paths to written files (skips books with no annotations).
    """
    paths = []
    for title, annotations in books:
        items = _normalise(annotations)
        if not items:
            continue
        path = export_annotations(title, items, fmt, output_dir)
        paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# Format implementations
# ---------------------------------------------------------------------------

def _to_json(book_title: str, items: list) -> str:
    data = {
        'book': book_title,
        'exported_at': datetime.now().isoformat(),
        'annotation_count': len(items),
        'annotations': items,
    }
    return json.dumps(data, indent=2, ensure_ascii=False, default=str)


def _to_markdown(book_title: str, items: list) -> str:
    lines = [
        f'# Annotations: {book_title}',
        '',
        f'*Exported {datetime.now().strftime("%Y-%m-%d %H:%M")} · {len(items)} annotation(s)*',
        '',
    ]

    chapters: dict[str, list] = {}
    for ann in items:
        chapter = (ann.get('chapter') or ann.get('title') or 'Unknown Chapter').strip()
        chapters.setdefault(chapter or 'Unknown', []).append(ann)

    for chapter, entries in chapters.items():
        lines += [f'## {chapter}', '']
        for ann in entries:
            dt = ann.get('datetime', '')
            text = (ann.get('text') or '').strip()
            note = (ann.get('note') or ann.get('notes') or '').strip()
            page = ann.get('page', '')
            color = ann.get('pen') or ann.get('color', '')
            ann_type = ann.get('type', 'highlight')

            meta_parts = []
            if dt:
                meta_parts.append(dt)
            if page:
                meta_parts.append(f'p.{page}')
            if color:
                meta_parts.append(str(color))
            if ann_type:
                meta_parts.append(ann_type)

            if text:
                lines.append(f'> {text}')
            if meta_parts:
                lines.append(f'*{" · ".join(meta_parts)}*')
            if note:
                lines.append(f'')
                lines.append(f'**Note:** {note}')
            lines.append('')

    return '\n'.join(lines).strip() + '\n'


def _to_html(book_title: str, items: list) -> str:
    safe_title = _esc(book_title)
    now = datetime.now().strftime('%Y-%m-%d %H:%M')

    chapters: dict[str, list] = {}
    for ann in items:
        chapter = (ann.get('chapter') or ann.get('title') or 'Unknown Chapter').strip()
        chapters.setdefault(chapter or 'Unknown', []).append(ann)

    chapter_html = ''
    highlight_num = 0
    for chapter, entries in chapters.items():
        chapter_html += f'<section class="chapter">\n<h2>{_esc(chapter)}</h2>\n'
        for ann in entries:
            highlight_num += 1
            dt = _esc(ann.get('datetime', ''))
            text = _esc(ann.get('text', ''))
            note = _esc(ann.get('note') or ann.get('notes', ''))
            page = ann.get('page', '')
            color = _esc(str(ann.get('pen') or ann.get('color', '')))
            ann_type = _esc(ann.get('type', 'highlight').capitalize())

            meta = ' · '.join(filter(None, [dt, f'p.{page}' if page else '', color]))
            chapter_html += (
                f'<article class="annotation" id="ann-{highlight_num}">\n'
                f'  <header>'
                f'    <span class="num">{highlight_num}</span>'
                f'    <span class="type">{ann_type}</span>'
                f'    <span class="meta">{meta}</span>'
                f'  </header>\n'
            )
            if text:
                chapter_html += f'  <blockquote class="highlight">{text}</blockquote>\n'
            if note:
                chapter_html += f'  <p class="note"><strong>Note:</strong> {note}</p>\n'
            chapter_html += '</article>\n'
        chapter_html += '</section>\n'

    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Annotations: {safe_title}</title>
<style>
  body {{ font-family: Georgia, serif; max-width: 860px; margin: 2rem auto; padding: 0 1rem; color: #222; }}
  h1 {{ border-bottom: 2px solid #333; padding-bottom: .5rem; }}
  h2 {{ color: #444; margin-top: 2rem; }}
  .annotation {{ border-left: 4px solid #c9a96e; margin: 1.2rem 0; padding: .6rem 1rem; background: #fdf8f0; border-radius: 0 6px 6px 0; }}
  header {{ font-size: .85rem; color: #666; margin-bottom: .4rem; }}
  .num {{ font-weight: bold; margin-right: .5rem; }}
  .type {{ text-transform: capitalize; font-style: italic; margin-right: .5rem; }}
  blockquote.highlight {{ margin: .4rem 0; font-style: italic; color: #333; }}
  .note {{ margin: .4rem 0; color: #555; }}
  footer {{ margin-top: 3rem; font-size: .8rem; color: #999; border-top: 1px solid #ddd; padding-top: .5rem; }}
</style>
</head>
<body>
<h1>Annotations: {safe_title}</h1>
<p><em>Exported {_esc(now)} &nbsp;·&nbsp; {len(items)} annotation(s)</em></p>
{chapter_html}
<footer>Exported by KOReader Annotations plugin for Calibre</footer>
</body>
</html>
'''


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalise(annotations) -> list:
    """Convert numbered-dict or list to a plain list, sorted by datetime."""
    items = annotation_items(annotations)
    # Sort by datetime string (lexicographic works for ISO-ish "YYYY-MM-DD HH:MM:SS")
    return sorted(items, key=lambda a: a.get('datetime', ''))


def _safe_filename(title: str) -> str:
    """Strip characters that are unsafe in filenames."""
    return ''.join(c if c.isalnum() or c in (' ', '-', '_') else '_' for c in title).strip()[:80]


def _esc(s: str) -> str:
    """HTML-escape a string."""
    return (
        str(s)
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
        .replace('"', '&quot;')
    )
