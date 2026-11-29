#!/usr/bin/env python3

"""Pure-Python helpers for Calibre <-> KOReader annotation matching.

This module deliberately has no Calibre or Qt imports so it can be unit
tested on its own. It is used by ``action.py`` for two-way sync:

* match Calibre's stored annotations to the device's annotations by a stable
  identity instead of by table key (a JSON round trip turns Lua's numeric
  keys into strings, so key-based matching never found the device entry);
* apply note edits without renumbering KOReader's annotation keys.
"""

from collections.abc import Mapping, Sequence


def _norm(value):
    """Normalise a field for identity comparison."""
    if value is None:
        return ''
    return str(value).strip()


def note_text(annotation):
    """Return the note text of an annotation (KOReader uses ``note``)."""
    if not isinstance(annotation, Mapping):
        return ''
    note = annotation.get('note')
    if note is None:
        note = annotation.get('notes')
    return '' if note is None else str(note)


def set_note(annotation, note):
    """Return a copy of ``annotation`` with its note field set to ``note``."""
    result = dict(annotation)
    if 'note' in result:
        result['note'] = note
    elif 'notes' in result:
        result['notes'] = note
    else:
        result['note'] = note
    return result


def annotation_identity(annotation):
    """Return a hashable identity that survives a note edit.

    ``datetime`` is included deliberately: if KOReader re-creates or changes
    an annotation on the device, its datetime changes and the entry is left
    untouched (KOReader wins on conflict).
    """
    if not isinstance(annotation, Mapping):
        return None
    return (
        _norm(annotation.get('datetime')),
        _norm(annotation.get('text')),
        _norm(annotation.get('chapter') or annotation.get('title')),
        _norm(annotation.get('page')),
        _norm(annotation.get('type') or 'highlight'),
        _norm(annotation.get('pen') or annotation.get('color')),
    )


def annotation_items(annotations):
    """Return annotations as a list in **numeric key** order.

    ``sorted(dict.keys())`` on JSON string keys gives ``1, 10, 2``, so use
    this wherever annotation order matters. Lists keep their existing order.
    """
    if isinstance(annotations, Mapping):
        def sort_key(key):
            try:
                return (0, int(key), '')
            except (TypeError, ValueError):
                return (1, 0, str(key))
        return [annotations[key] for key in sorted(annotations, key=sort_key)]
    if isinstance(annotations, Sequence) and not isinstance(annotations, (str, bytes)):
        return list(annotations)
    return []


def as_keyed_dict(annotations):
    """Return ``{original_key: annotation}`` without renumbering anything."""
    if isinstance(annotations, Mapping):
        return dict(annotations)
    if isinstance(annotations, Sequence) and not isinstance(annotations, (str, bytes)):
        return {i + 1: ann for i, ann in enumerate(annotations)}
    return {}


def _annotations_container(sidecar):
    """Return ``(container_key, annotations)`` for a parsed sidecar dict."""
    if not isinstance(sidecar, Mapping):
        return 'annotations', {}
    for name in ('annotations', 'bookmarks'):
        if name in sidecar:
            return name, sidecar[name]
    return 'annotations', {}


def merge_note_edits(calibre_sidecar, device_sidecar):
    """Merge Calibre note edits into a **copy** of ``device_sidecar``.

    :return: ``(merged_sidecar, pushed_keys)``. ``merged_sidecar`` is ``None``
             when there is nothing to push. Device annotations are keyed by
             identity, so neither the JSON string keys nor Calibre-side
             renumbering can break the match.
    """
    _, calibre_anns = _annotations_container(calibre_sidecar)
    ann_key_name, device_anns = _annotations_container(device_sidecar)
    device_container_is_list = isinstance(device_anns, (list, tuple))
    calibre_anns = as_keyed_dict(calibre_anns)
    device_anns = as_keyed_dict(device_anns)

    device_by_identity = {}
    for key, annotation in device_anns.items():
        identity = annotation_identity(annotation)
        if identity is not None:
            device_by_identity.setdefault(identity, key)

    edits = {}
    for annotation in calibre_anns.values():
        identity = annotation_identity(annotation)
        if identity is None:
            continue
        key = device_by_identity.get(identity)
        if key is None:
            # Removed/re-created on device — KOReader wins, leave it alone.
            continue
        if note_text(annotation) == note_text(device_anns[key]):
            continue
        edits[key] = note_text(annotation)

    if not edits:
        return None, []

    merged = dict(device_sidecar)
    merged.pop('calculated', None)
    merged_anns = {key: dict(ann) for key, ann in device_anns.items()}
    for key, note in edits.items():
        merged_anns[key] = set_note(merged_anns[key], note)
    if device_container_is_list:
        merged[ann_key_name] = [merged_anns[key] for key in sorted(merged_anns)]
    else:
        merged[ann_key_name] = merged_anns
    return merged, sorted(edits, key=str)


def apply_calibre_note_edits(sidecar_dict, edited_annotations):
    """Return a copy of ``sidecar_dict`` with note edits applied in place.

    The annotation dialog returns a list sorted by datetime; matching by
    identity means the original KOReader keys and order can be preserved.
    """
    ann_key_name, original_anns = _annotations_container(sidecar_dict)
    original_container_is_list = isinstance(original_anns, (list, tuple))
    original_anns = as_keyed_dict(original_anns)

    original_notes = {}
    for annotation in original_anns.values():
        identity = annotation_identity(annotation)
        if identity is not None:
            original_notes.setdefault(identity, note_text(annotation))

    edited_by_identity = {}
    for annotation in edited_annotations:
        identity = annotation_identity(annotation)
        if identity is None:
            continue
        note = note_text(annotation)
        # The dialog returns every annotation, not just edited ones. Only
        # apply actual note changes so untouched entries keep their shape.
        if original_notes.get(identity) != note:
            edited_by_identity[identity] = note

    result = dict(sidecar_dict)
    updated_anns = {}
    for key, annotation in original_anns.items():
        identity = annotation_identity(annotation)
        note = edited_by_identity.get(identity) if identity is not None else None
        updated_anns[key] = annotation if note is None else set_note(annotation, note)
    if original_container_is_list:
        result[ann_key_name] = [updated_anns[key] for key in sorted(updated_anns)]
    else:
        result[ann_key_name] = updated_anns
    return result
