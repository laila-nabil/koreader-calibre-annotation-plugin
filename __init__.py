#!/usr/bin/env python3

"""KOReader Annotations Plugin for Calibre.

Two-way sync of KOReader highlights, notes, and bookmarks with Calibre.
Forked from kyxap/koreader-calibre-plugin (GPL-3.0).
"""

import json
import os
from functools import partial

from calibre.constants import DEBUG as _DEBUG
from calibre.constants import numeric_version
from calibre.customize import InterfaceActionBase
from calibre.devices.usbms.driver import debug_print as root_debug_print
from calibre.utils.config import JSONConfig

__license__ = 'GNU GPLv3'
__copyright__ = '2024, KOReader Annotations Plugin contributors'
__docformat__ = 'restructuredtext en'

DEBUG = _DEBUG
DRY_RUN = False   # Set True during debugging to skip actual metadata writes
PYDEVD = False    # Set True to connect to PyCharm remote debugger

if numeric_version >= (5, 5, 0):
    module_debug_print = partial(
        root_debug_print,
        ' koreader_annotations:__init__:',
        sep=''
    )
else:
    module_debug_print = partial(root_debug_print, 'koreader_annotations:__init__:')


class KOReaderAnnotations(InterfaceActionBase):
    """Calibre plugin: two-way KOReader annotation sync."""

    name = 'KOReader Annotations'
    description = (
        'Two-way sync of KOReader highlights, notes, and bookmarks with Calibre. '
        'View, edit, and export your annotations from within Calibre.'
    )
    author = 'KOReader Annotations Plugin contributors'
    version = (1, 0, 0)
    version_string = '1.0.0'
    minimum_calibre_version = (5, 0, 1)   # Python 3
    config = JSONConfig(os.path.join('plugins', 'KOReader Annotations.json'))
    actual_plugin = 'calibre_plugins.koreader_annotations.action:KOReaderAnnotationsAction'

    def is_customizable(self):
        return True

    def config_widget(self):
        if self.actual_plugin_:
            from calibre_plugins.koreader_annotations.config import (  # noqa: PLC0415
                ConfigWidget,
            )
            return ConfigWidget(self.actual_plugin_)
        return None

    def save_settings(self, config_widget):
        config_widget.save_settings()


# ---------------------------------------------------------------------------
# Annotation formatting helpers (used by config.py transform)
# ---------------------------------------------------------------------------

def format_annotations_as_html(annotations):
    """Convert a KOReader annotations dict/list into an HTML string for
    storage in a Calibre 'Long text / HTML' column.

    :param annotations: dict (numbered keys) or list of annotation dicts
    :return: HTML string
    """
    if isinstance(annotations, list):
        items = annotations
    elif isinstance(annotations, dict):
        # Numbered dict from slpp {1: {...}, 2: {...}}
        items = [annotations[k] for k in sorted(annotations.keys())]
    else:
        return ''

    # Group by chapter
    chapters: dict[str, list] = {}
    for ann in items:
        chapter = ann.get('chapter') or ann.get('title') or 'Unknown Chapter'
        if chapter not in chapters:
            chapters[chapter] = []
        chapters[chapter].append(ann)

    html = (
        '<!DOCTYPE html>\n<html>\n<head>\n'
        '<meta charset="utf-8">\n'
        '<title>KOReader Annotations</title>\n'
        '</head>\n<body>\n'
    )

    highlight_num = 0
    for chapter, entries in chapters.items():
        safe_chapter = chapter.strip() or 'Unknown'
        html += f'<div class="chapter">\n<h3><u>{_escape(safe_chapter)}</u></h3>\n<blockquote>\n'
        for ann in entries:
            highlight_num += 1
            dt = _escape(ann.get('datetime', ''))
            text = _escape(ann.get('text', ''))
            note = _escape(ann.get('note') or ann.get('notes', ''))
            ann_type = ann.get('type', 'highlight')
            color = ann.get('pen') or ann.get('color', '')
            page = ann.get('page', '')

            # Encode all raw fields as a hidden JSON comment for round-trip
            hidden = json.dumps(ann, default=str, ensure_ascii=False)

            html += (
                f'<p>'
                f'<strong>{highlight_num}. {ann_type.capitalize()}</strong>'
                f'{" — " + _escape(str(color)) if color else ""}'
                f'{" (p." + _escape(str(page)) + ")" if page else ""}'
                f' — {dt}<br/>'
                f'{text}'
            )
            if note:
                html += f'<br/><br/><strong>Note:</strong> <em>{note}</em>'
            html += f'<!-- KOReaderAnnotation:{hidden} -->\n</p>\n'
        html += '</blockquote>\n</div>\n'

    html += '</body>\n</html>'
    return html.strip()


def format_annotations_as_markdown(annotations):
    """Convert annotations to Markdown (for display/backup).

    :param annotations: dict or list of annotation dicts
    :return: Markdown string
    """
    if isinstance(annotations, list):
        items = annotations
    elif isinstance(annotations, dict):
        items = [annotations[k] for k in sorted(annotations.keys())]
    else:
        return ''

    chapters: dict[str, list] = {}
    for ann in items:
        chapter = ann.get('chapter') or ann.get('title') or 'Unknown Chapter'
        chapters.setdefault(chapter, []).append(ann)

    lines = []
    for chapter, entries in chapters.items():
        lines.append(f'## {chapter.strip() or "Unknown"}')
        lines.append('')
        for ann in entries:
            dt = ann.get('datetime', '')
            text = ann.get('text', '').strip()
            note = (ann.get('note') or ann.get('notes', '')).strip()
            page = ann.get('page', '')
            color = ann.get('pen') or ann.get('color', '')

            meta_parts = []
            if dt:
                meta_parts.append(dt)
            if page:
                meta_parts.append(f'p.{page}')
            if color:
                meta_parts.append(color)
            meta = ' · '.join(meta_parts)

            if text:
                lines.append(f'> {text}')
            if meta:
                lines.append(f'*{meta}*')
            if note:
                lines.append(f'**Note:** {note}')
            lines.append('')

    return '\n'.join(lines).strip()


def _escape(s):
    """HTML-escape a string."""
    return (
        str(s)
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
        .replace('"', '&quot;')
    )
