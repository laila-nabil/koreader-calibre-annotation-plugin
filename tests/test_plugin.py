#!/usr/bin/env python3

"""Unit tests for the KOReader Annotations plugin (no Calibre dependency required)."""

import json
import os
import sys
import tempfile
import unittest
import zipfile

# Make the plugin package importable without Calibre installed
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from slpp import slpp as lua
from exporter import export_annotations, _normalise, _to_json, _to_markdown, _to_html
from epub_annotations import annotate_epub
from annotation_sync import (
    annotation_identity,
    annotation_items,
    apply_calibre_note_edits,
    as_keyed_dict,
    merge_note_edits,
    note_text,
    set_note,
)
from sidecar_paths import (
    is_system_sidecar,
    iter_device_books,
    normalise_device_path,
    sidecar_candidates,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

SAMPLE_ANNOTATIONS_LIST = [
    {
        'datetime': '2024-05-01 10:30:00',
        'type': 'highlight',
        'text': 'The quick brown fox jumps over the lazy dog.',
        'note': 'Classic pangram.',
        'chapter': 'Chapter 1',
        'pen': 'yellow',
        'page': 3,
    },
    {
        'datetime': '2024-05-01 11:00:00',
        'type': 'note',
        'text': '',
        'note': 'An interesting thought.',
        'chapter': 'Chapter 1',
        'pen': 'blue',
        'page': 5,
    },
    {
        'datetime': '2024-05-02 09:15:00',
        'type': 'highlight',
        'text': 'To be, or not to be, that is the question.',
        'note': 'Hamlet.',
        'chapter': 'Chapter 2',
        'pen': 'green',
        'page': 42,
    },
]

SAMPLE_ANNOTATIONS_DICT = {
    1: SAMPLE_ANNOTATIONS_LIST[0],
    2: SAMPLE_ANNOTATIONS_LIST[1],
    3: SAMPLE_ANNOTATIONS_LIST[2],
}

SAMPLE_LUA_SIDECAR = r"""-- KOReader sidecar
return {
    ["percent_finished"] = 0.45,
    ["summary"] = {
        ["status"] = "reading",
        ["modified"] = "2024-05-02",
    },
    ["annotations"] = {
        {
            ["datetime"] = "2024-05-01 10:30:00",
            ["type"] = "highlight",
            ["text"] = "The quick brown fox.",
            ["note"] = "Classic.",
            ["chapter"] = "Chapter 1",
            ["pen"] = "yellow",
            ["page"] = 3,
        },
    },
}
"""


# ---------------------------------------------------------------------------
# Lua parser tests
# ---------------------------------------------------------------------------

class TestLuaParser(unittest.TestCase):

    def test_decode_basic_table(self):
        lua_str = '{ ["key"] = "value", ["num"] = 42 }'
        result = lua.decode(lua_str)
        self.assertEqual(result['key'], 'value')
        self.assertEqual(result['num'], 42)

    def test_decode_nested(self):
        lua_str = '{ ["outer"] = { ["inner"] = true } }'
        result = lua.decode(lua_str)
        self.assertTrue(result['outer']['inner'])

    def test_decode_sidecar(self):
        import re
        clean = re.sub(r'^[^{]*', '', SAMPLE_LUA_SIDECAR).strip()
        result = lua.decode(clean)
        self.assertIsInstance(result, dict)
        self.assertAlmostEqual(result['percent_finished'], 0.45)
        self.assertEqual(result['summary']['status'], 'reading')

    def test_encode_decode_roundtrip(self):
        original = {
            'status': 'reading',
            'percent': 0.42,
            'title': 'My Book',
            'flag': True,
        }
        encoded = lua.encode(original)
        decoded = lua.decode(encoded)
        self.assertEqual(decoded['status'], 'reading')
        self.assertAlmostEqual(decoded['percent'], 0.42)
        self.assertEqual(decoded['flag'], True)

    def test_encode_dict_with_integer_keys(self):
        d = {1: 'first', 2: 'second'}
        encoded = lua.encode(d)
        self.assertIn('[1]', encoded)
        self.assertIn('[2]', encoded)

    def test_decode_nil(self):
        result = lua.decode('{ ["x"] = nil }')
        self.assertIsNone(result['x'])

    def test_decode_boolean(self):
        result = lua.decode('{ ["a"] = true, ["b"] = false }')
        self.assertTrue(result['a'])
        self.assertFalse(result['b'])

    def test_decode_standard_lua_escapes(self):
        result = lua.decode(
            r'{ ["x"] = "line1\nline2\ttab \"quoted\" back\\slash" }'
        )
        self.assertEqual(result['x'], 'line1\nline2\ttab "quoted" back\\slash')

    def test_decode_hex_decimal_and_unicode_escapes(self):
        result = lua.decode(r'{ ["x"] = "\x41\065\u{1F600}" }')
        self.assertEqual(result['x'], 'AA\U0001f600')

    def test_decode_unknown_escape_is_preserved(self):
        result = lua.decode(r'{ ["x"] = "C:\Users\Foo" }')
        self.assertEqual(result['x'], 'C:\\Users\\Foo')

    def test_encode_escapes_for_real_lua(self):
        encoded = lua.encode({'x': 'a\nb\tc\\d"e\x00'})
        self.assertIn('\\n', encoded)
        self.assertIn('\\t', encoded)
        self.assertIn('\\\\', encoded)
        self.assertIn('\\"', encoded)
        self.assertIn('\\000', encoded)
        self.assertNotIn('a\nb', encoded)

    def test_encode_decode_roundtrip_with_escapes(self):
        original = 'line1\nline2\ttab\\slash"quote"\x00\x1f'
        self.assertEqual(lua.decode(lua.encode({'x': original}))['x'], original)


# ---------------------------------------------------------------------------
# Normalise helper tests
# ---------------------------------------------------------------------------

class TestNormalise(unittest.TestCase):

    def test_list_passthrough(self):
        result = _normalise(SAMPLE_ANNOTATIONS_LIST)
        self.assertEqual(len(result), 3)
        # Should be sorted by datetime
        self.assertEqual(result[0]['datetime'], '2024-05-01 10:30:00')

    def test_dict_to_list(self):
        result = _normalise(SAMPLE_ANNOTATIONS_DICT)
        self.assertEqual(len(result), 3)

    def test_empty_list(self):
        self.assertEqual(_normalise([]), [])

    def test_empty_dict(self):
        self.assertEqual(_normalise({}), [])

    def test_sorted_by_datetime(self):
        mixed = [
            {'datetime': '2024-05-03 00:00:00', 'text': 'C'},
            {'datetime': '2024-05-01 00:00:00', 'text': 'A'},
            {'datetime': '2024-05-02 00:00:00', 'text': 'B'},
        ]
        result = _normalise(mixed)
        self.assertEqual([a['text'] for a in result], ['A', 'B', 'C'])


# ---------------------------------------------------------------------------
# Exporter tests
# ---------------------------------------------------------------------------

class TestExporter(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.title = 'Test Book'
        self.anns = SAMPLE_ANNOTATIONS_LIST

    # ---- JSON --------------------------------------------------------------

    def test_json_structure(self):
        content = _to_json(self.title, self.anns)
        data = json.loads(content)
        self.assertEqual(data['book'], self.title)
        self.assertEqual(data['annotation_count'], 3)
        self.assertIsInstance(data['annotations'], list)

    def test_json_all_fields_present(self):
        content = _to_json(self.title, self.anns)
        data = json.loads(content)
        first = data['annotations'][0]
        self.assertIn('text', first)
        self.assertIn('datetime', first)

    def test_export_json_file(self):
        path = export_annotations(self.title, self.anns, 'json', self.tmp)
        self.assertTrue(os.path.exists(path))
        self.assertTrue(path.endswith('.json'))
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        self.assertEqual(data['annotation_count'], 3)

    # ---- Markdown ----------------------------------------------------------

    def test_markdown_contains_title(self):
        content = _to_markdown(self.title, self.anns)
        self.assertIn(self.title, content)

    def test_markdown_contains_text(self):
        content = _to_markdown(self.title, self.anns)
        self.assertIn('quick brown fox', content)

    def test_markdown_contains_note(self):
        content = _to_markdown(self.title, self.anns)
        self.assertIn('Classic pangram', content)

    def test_markdown_contains_chapter_headings(self):
        content = _to_markdown(self.title, self.anns)
        self.assertIn('## Chapter 1', content)
        self.assertIn('## Chapter 2', content)

    def test_export_markdown_file(self):
        path = export_annotations(self.title, self.anns, 'markdown', self.tmp)
        self.assertTrue(path.endswith('.md'))
        with open(path, encoding='utf-8') as fh:
            content = fh.read()
        self.assertIn(self.title, content)

    # ---- HTML --------------------------------------------------------------

    def test_html_is_valid_start(self):
        content = _to_html(self.title, self.anns)
        self.assertTrue(content.strip().startswith('<!DOCTYPE html>'))

    def test_html_contains_text(self):
        content = _to_html(self.title, self.anns)
        self.assertIn('quick brown fox', content)

    def test_html_contains_note(self):
        content = _to_html(self.title, self.anns)
        self.assertIn('Classic pangram', content)

    def test_export_html_file(self):
        path = export_annotations(self.title, self.anns, 'html', self.tmp)
        self.assertTrue(path.endswith('.html'))
        with open(path, encoding='utf-8') as fh:
            content = fh.read()
        self.assertIn(self.title, content)

    # ---- Error handling ----------------------------------------------------

    def test_invalid_format_raises(self):
        with self.assertRaises(ValueError):
            export_annotations(self.title, self.anns, 'pdf', self.tmp)

    def test_dict_annotations_accepted(self):
        path = export_annotations(self.title, SAMPLE_ANNOTATIONS_DICT, 'json', self.tmp)
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        self.assertEqual(data['annotation_count'], 3)

    def test_empty_annotations(self):
        content = _to_json(self.title, [])
        data = json.loads(content)
        self.assertEqual(data['annotation_count'], 0)
        self.assertEqual(data['annotations'], [])


# ---------------------------------------------------------------------------
# Sidecar path discovery
# ---------------------------------------------------------------------------

class TestSidecarPaths(unittest.TestCase):

    def test_doc_mode_candidate_is_first(self):
        candidates = sidecar_candidates('Books/My Book.epub')
        self.assertEqual(
            candidates[0], 'Books/My Book.sdr/metadata.epub.lua'
        )
        self.assertTrue(all(c.endswith('/metadata.epub.lua') for c in candidates))

    def test_backslashes_and_leading_slash(self):
        candidates = sidecar_candidates('Books\\Sub\\book.pdf')
        self.assertEqual(
            candidates[0], 'Books/Sub/book.sdr/metadata.pdf.lua'
        )
        self.assertEqual(normalise_device_path('/mnt/onboard/a.epub'), '/mnt/onboard/a.epub')
        self.assertEqual(
            sidecar_candidates('/mnt/onboard/Books/book.epub')[0],
            '/mnt/onboard/Books/book.sdr/metadata.epub.lua',
        )

    def test_dir_mode_candidates(self):
        candidates = sidecar_candidates('/mnt/onboard/Books/book.epub')
        self.assertIn(
            '/mnt/onboard/.adds/koreader/docsettings/mnt/onboard/Books/book.sdr/metadata.epub.lua',
            candidates,
        )
        self.assertIn(
            '/mnt/onboard/.adds/koreader/docsettings/Books/book.sdr/metadata.epub.lua',
            candidates,
        )

    def test_dir_mode_candidates_on_sd_card(self):
        candidates = sidecar_candidates('/mnt/sd/Books/book.epub')
        self.assertEqual(candidates[0], '/mnt/sd/Books/book.sdr/metadata.epub.lua')
        self.assertIn(
            '/mnt/sd/.adds/koreader/docsettings/mnt/sd/Books/book.sdr/metadata.epub.lua',
            candidates,
        )
        self.assertIn(
            '/mnt/sd/.adds/koreader/docsettings/Books/book.sdr/metadata.epub.lua',
            candidates,
        )

    def test_system_sidecars_are_ignored(self):
        self.assertTrue(is_system_sidecar('kfmon.sdr/metadata.lua'))
        self.assertTrue(is_system_sidecar('koreader/docsettings/koreader.sdr/metadata.lua'))
        self.assertFalse(is_system_sidecar('Books/book.sdr/metadata.epub.lua'))

    def test_path_without_extension_has_no_candidates(self):
        self.assertEqual(sidecar_candidates('Books/.hidden'), [])
        self.assertEqual(sidecar_candidates('Books/no_extension'), [])

    def test_books_from_all_cards_are_discovered(self):
        class Book:
            def __init__(self, path, uuid):
                self.path, self.uuid = path, uuid

        class Device:
            def books(self, oncard=None, end_session=True):
                return {
                    None: [Book('/mnt/onboard/Main.epub', 'main')],
                    'carda': [Book('/mnt/sd/CardA.epub', 'card-a')],
                    'cardb': [Book('/mnt/sd2/CardB.epub', 'card-b')],
                }[oncard]

        found = list(iter_device_books(Device()))
        self.assertEqual(
            [b.path for b in found],
            ['/mnt/onboard/Main.epub', '/mnt/sd/CardA.epub', '/mnt/sd2/CardB.epub'],
        )

    def test_older_device_api_without_end_session(self):
        class Book:
            def __init__(self, path):
                self.path, self.uuid = path, 'uuid'

        class Device:
            def books(self, oncard=None):
                return [Book('/mnt/sd/Book.epub')] if oncard else []

        self.assertEqual(
            [b.path for b in iter_device_books(Device())],
            ['/mnt/sd/Book.epub'],
        )

    def test_failing_card_does_not_block_other_cards(self):
        class Book:
            def __init__(self, path):
                self.path, self.uuid = path, 'uuid'

        class Device:
            def books(self, oncard=None, end_session=True):
                if oncard == 'carda':
                    raise RuntimeError('card not mounted')
                return [Book(f'/books/{oncard}.epub')]

        self.assertEqual(
            [b.path for b in iter_device_books(Device())],
            ['/books/None.epub', '/books/cardb.epub'],
        )

    def test_duplicate_books_are_yielded_once(self):
        class Book:
            def __init__(self):
                self.path, self.uuid = '/mnt/onboard/Book.epub', 'uuid'

        book = Book()

        class Device:
            def books(self, oncard=None, end_session=True):
                return [book]

        self.assertEqual(list(iter_device_books(Device())), [book])


# ---------------------------------------------------------------------------
# Two-way sync helpers (Calibre <-> KOReader note pushes)
# ---------------------------------------------------------------------------

class TestTwoWaySyncHelpers(unittest.TestCase):
    """Regressions for the Calibre -> KOReader note push path."""

    @staticmethod
    def _device_sidecar():
        return {
            'annotations': {
                1: {
                    'datetime': '2024-05-01 10:30:00', 'type': 'highlight',
                    'text': 'First highlight', 'note': 'old note 1',
                    'chapter': 'Chapter 1', 'page': 3,
                },
                2: {
                    'datetime': '2024-05-01 11:00:00', 'type': 'note',
                    'text': 'Second highlight', 'note': 'old note 2',
                    'chapter': 'Chapter 1', 'page': 5,
                },
                3: {
                    'datetime': '2024-05-02 09:15:00', 'type': 'bookmark',
                    'text': 'Third highlight', 'chapter': 'Chapter 2', 'page': 42,
                },
            },
            'percent_finished': 0.45,
            'calculated': {'date_synced': 'must not be written back to device'},
        }

    def test_push_with_json_string_keys(self):
        device = self._device_sidecar()
        # What Calibre stores in #ko_sidecar after a JSON round trip.
        calibre = json.loads(json.dumps(device, default=str))
        self.assertIsInstance(next(iter(calibre['annotations'])), str)
        calibre['annotations']['1']['note'] = 'edited in Calibre'

        merged, pushed = merge_note_edits(calibre, device)

        self.assertEqual(pushed, [1])
        self.assertEqual(merged['annotations'][1]['note'], 'edited in Calibre')
        self.assertEqual(merged['annotations'][2]['note'], 'old note 2')
        self.assertNotIn('calculated', merged)
        # Inputs are never mutated.
        self.assertEqual(device['annotations'][1]['note'], 'old note 1')

    def test_push_after_calibre_renumbering(self):
        device = self._device_sidecar()
        # The old save path renumbered annotations in datetime order.
        calibre = {'annotations': {
            1: dict(device['annotations'][3]),
            2: dict(device['annotations'][1]),
            3: dict(device['annotations'][2]),
        }}
        calibre['annotations'][2]['note'] = 'edited first highlight'

        merged, pushed = merge_note_edits(calibre, device)

        self.assertEqual(pushed, [1])
        self.assertEqual(merged['annotations'][1]['note'], 'edited first highlight')
        self.assertNotEqual(merged['annotations'][2]['note'], 'edited first highlight')

    def test_device_change_wins(self):
        device = self._device_sidecar()
        calibre = json.loads(json.dumps(device, default=str))
        calibre['annotations']['1']['note'] = 'edited in Calibre'
        # Re-annotated on device since sync: datetime no longer matches.
        device['annotations'][1]['datetime'] = '2024-06-01 00:00:00'

        merged, pushed = merge_note_edits(calibre, device)

        self.assertIsNone(merged)
        self.assertEqual(pushed, [])
        self.assertEqual(device['annotations'][1]['note'], 'old note 1')

    def test_missing_device_annotation_is_not_recreated(self):
        device = self._device_sidecar()
        del device['annotations'][2]
        calibre = json.loads(json.dumps(self._device_sidecar(), default=str))
        calibre['annotations']['2']['note'] = 'edited'

        merged, pushed = merge_note_edits(calibre, device)

        self.assertIsNone(merged)
        self.assertEqual(pushed, [])
        self.assertNotIn(2, device['annotations'])

    def test_no_edits_means_no_push(self):
        device = self._device_sidecar()
        calibre = json.loads(json.dumps(device, default=str))

        merged, pushed = merge_note_edits(calibre, device)

        self.assertIsNone(merged)
        self.assertEqual(pushed, [])

    def test_notes_field_is_preserved(self):
        device = {'annotations': {1: {
            'datetime': '2024-05-01 10:30:00', 'text': 'A',
            'notes': 'old', 'chapter': 'Ch 1', 'page': 1,
        }}}
        calibre = {'annotations': {1: dict(device['annotations'][1], notes='new')}}

        merged, pushed = merge_note_edits(calibre, device)

        self.assertEqual(pushed, [1])
        self.assertEqual(merged['annotations'][1]['notes'], 'new')
        self.assertNotIn('note', merged['annotations'][1])

    def test_list_container_is_preserved(self):
        annotations = list(self._device_sidecar()['annotations'].values())
        device = {'annotations': annotations}
        calibre = {'annotations': [dict(a) for a in annotations]}
        calibre['annotations'][0] = dict(calibre['annotations'][0], note='edited')

        merged, pushed = merge_note_edits(calibre, device)

        self.assertEqual(pushed, [1])
        self.assertIsInstance(merged['annotations'], list)
        self.assertEqual(merged['annotations'][0]['note'], 'edited')
        self.assertEqual(as_keyed_dict(annotations), {
            1: annotations[0], 2: annotations[1], 3: annotations[2],
        })

    def test_apply_edits_preserves_keys_and_order(self):
        sidecar = self._device_sidecar()
        # The viewer returns a datetime-sorted list; edit the first row.
        edited = _normalise(sidecar['annotations'])
        edited[0] = dict(edited[0], note='edited earliest')

        updated = apply_calibre_note_edits(sidecar, edited)

        self.assertEqual(list(updated['annotations']), [1, 2, 3])
        self.assertEqual(updated['annotations'][1]['note'], 'edited earliest')
        self.assertEqual(updated['annotations'][2]['note'], 'old note 2')
        self.assertNotIn('note', updated['annotations'][3])

    def test_apply_edits_with_json_string_keys(self):
        sidecar = json.loads(json.dumps(self._device_sidecar(), default=str))
        edited = _normalise(sidecar['annotations'])
        edited[1] = dict(edited[1], note='edited B')

        updated = apply_calibre_note_edits(sidecar, edited)

        self.assertEqual(list(updated['annotations']), ['1', '2', '3'])
        self.assertEqual(updated['annotations']['2']['note'], 'edited B')

    def test_identity_ignores_note_but_tracks_datetime(self):
        ann = self._device_sidecar()['annotations'][1]
        edited = dict(ann, note='different note')
        self.assertEqual(annotation_identity(ann), annotation_identity(edited))
        self.assertNotEqual(
            annotation_identity(ann),
            annotation_identity(dict(ann, datetime='2025-01-01 00:00:00')),
        )
        self.assertEqual(note_text(edited), 'different note')
        self.assertEqual(set_note(ann, 'x')['note'], 'x')
        self.assertEqual(ann['note'], 'old note 1')

    def test_annotation_items_orders_string_keys_numerically(self):
        anns = {str(i): {'text': f'A{i}'} for i in range(1, 13)}
        items = annotation_items(anns)
        self.assertEqual(
            [a['text'] for a in items],
            [f'A{i}' for i in range(1, 13)],
        )
        self.assertEqual([a['text'] for a in annotation_items(list(anns.values()))],
                         [f'A{i}' for i in range(1, 13)])

    def test_note_text_preserves_whitespace(self):
        self.assertEqual(note_text({'note': '  spaced  '}), '  spaced  ')
        self.assertEqual(note_text({'notes': '  spaced  '}), '  spaced  ')

    def test_apply_edits_preserves_whitespace(self):
        sidecar = self._device_sidecar()
        edited = _normalise(sidecar['annotations'])
        edited[0] = dict(edited[0], note='  keep spacing  ')
        updated = apply_calibre_note_edits(sidecar, edited)
        self.assertEqual(updated['annotations'][1]['note'], '  keep spacing  ')


# ---------------------------------------------------------------------------
# __init__ formatting helpers
# ---------------------------------------------------------------------------

class TestFormatHelpers(unittest.TestCase):

    def test_format_annotations_as_html_list(self):
        # Import without Calibre by patching the sys.path
        # (we stub out what __init__ needs from calibre at import time)
        # This test only works if calibre is installed; skip gracefully otherwise.
        try:
            from __init__ import format_annotations_as_html, format_annotations_as_markdown
        except ImportError:
            self.skipTest('Calibre not installed — skipping __init__ tests')

        html = format_annotations_as_html(SAMPLE_ANNOTATIONS_LIST)
        self.assertIn('<html', html)
        self.assertIn('quick brown fox', html)

    def test_format_annotations_as_markdown_list(self):
        try:
            from __init__ import format_annotations_as_markdown
        except ImportError:
            self.skipTest('Calibre not installed — skipping __init__ tests')

        md = format_annotations_as_markdown(SAMPLE_ANNOTATIONS_LIST)
        self.assertIn('quick brown fox', md)


# ---------------------------------------------------------------------------
# EPUB inline annotations
# ---------------------------------------------------------------------------

class TestEpubAnnotations(unittest.TestCase):

    def _make_epub(self, path, body_html):
        container = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""
        opf = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Test book</dc:title>
    <dc:identifier id="id">test-book</dc:identifier>
  </metadata>
  <manifest>
    <item id="c1" href="chapter.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="c1"/></spine>
</package>
"""
        chapter = f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Untouched title</title></head>
  <body><p>{body_html}</p></body>
</html>
"""
        with zipfile.ZipFile(path, 'w') as zf:
            zf.writestr('mimetype', 'application/epub+zip')
            zf.writestr('META-INF/container.xml', container)
            zf.writestr('OEBPS/content.opf', opf)
            zf.writestr('OEBPS/chapter.xhtml', chapter)

    def _chapter(self, path):
        with zipfile.ZipFile(path) as zf:
            return zf.read('OEBPS/chapter.xhtml').decode('utf-8')

    def test_highlight_and_note_are_inserted(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, 'source.epub')
            dest = os.path.join(td, 'annotated.epub')
            self._make_epub(source, 'The quick brown fox jumps over the lazy dog.')

            ann = dict(SAMPLE_ANNOTATIONS_LIST[0], text='quick brown fox')
            self.assertEqual(annotate_epub(source, [ann], dest), 1)

            chapter = self._chapter(dest)
            self.assertIn('class="ko-annotation"', chapter)
            self.assertIn('background-color:#FFF176', chapter)
            self.assertIn('quick brown fox', chapter)
            self.assertIn('Classic pangram.', chapter)
            self.assertIn('Untouched title', chapter)
            self.assertNotIn('ko-annotation', self._chapter(source))

    def test_entities_and_inline_tags_are_matched(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, 'source.epub')
            dest = os.path.join(td, 'annotated.epub')
            self._make_epub(source, 'Hello <b>brave</b> world &amp; friends.')

            anns = [
                {'text': 'Hello brave world', 'pen': 'blue'},
                {'text': 'friends', 'note': 'All are welcome.'},
            ]
            self.assertEqual(annotate_epub(source, anns, dest), 2)

            chapter = self._chapter(dest)
            self.assertIn('background-color:#BBDEFB', chapter)
            self.assertIn('>Hello <b>brave</b> world</span>', chapter)
            self.assertIn('All are welcome.', chapter)

    def test_highlights_do_not_span_paragraphs(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, 'source.epub')
            dest = os.path.join(td, 'annotated.epub')
            self._make_epub(source, 'First paragraph.</p><p>Second paragraph.')

            self.assertEqual(
                annotate_epub(source, [{'text': 'paragraph. Second paragraph'}], dest),
                0,
            )
            self.assertNotIn('ko-annotation', self._chapter(dest))

    def test_adjacent_highlights_do_not_nest(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, 'source.epub')
            dest = os.path.join(td, 'annotated.epub')
            self._make_epub(source, 'abcdef')

            anns = [{'text': 'abc', 'pen': 'red'}, {'text': 'def', 'pen': 'green'}]
            self.assertEqual(annotate_epub(source, anns, dest), 2)

            chapter = self._chapter(dest)
            self.assertIn('abc</span><span class="ko-annotation"', chapter)
            self.assertNotIn('>abc<span class="ko-annotation"', chapter)

    def test_note_only_annotation_is_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, 'source.epub')
            dest = os.path.join(td, 'annotated.epub')
            self._make_epub(source, 'Some text without highlights.')

            self.assertEqual(annotate_epub(source, [SAMPLE_ANNOTATIONS_LIST[1]], dest), 0)
            self.assertNotIn('ko-annotation', self._chapter(dest))

    def test_source_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            source = os.path.join(td, 'source.epub')
            self._make_epub(source, 'Some text.')
            with self.assertRaises(ValueError):
                annotate_epub(source, [{'text': 'Some text'}], source)


if __name__ == '__main__':
    unittest.main()
