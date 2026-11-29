#!/usr/bin/env python3

"""Unit tests for the KOReader Annotations plugin (no Calibre dependency required)."""

import json
import os
import sys
import tempfile
import unittest

# Make the plugin package importable without Calibre installed
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from slpp import slpp as lua
from exporter import export_annotations, _normalise, _to_json, _to_markdown, _to_html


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


if __name__ == '__main__':
    unittest.main()
