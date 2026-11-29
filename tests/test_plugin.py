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
from annotation_sync import (
    annotation_identity,
    apply_calibre_note_edits,
    as_keyed_dict,
    merge_note_edits,
    note_text,
    set_note,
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
