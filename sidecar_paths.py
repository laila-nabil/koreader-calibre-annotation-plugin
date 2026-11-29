#!/usr/bin/env python3

"""Pure-Python helpers for locating KOReader sidecar files on a device.

KOReader can store `<book>.sdr/metadata.<ext>.lua` next to the book (the
default ``doc`` mode) or under a central ``docsettings`` directory (``dir``
mode). This module builds candidate device paths for both layouts while
preserving the path format returned by Calibre's ``book.path`` (notably a
leading ``/``). The ``hash`` layout is not supported because it depends on
KOReader's partial-MD5 cache. No Calibre or Qt imports here.
"""

# Relative to the device root, after any ``/mnt/onboard`` prefix.
DOCSETTINGS_ROOTS = (
    '.adds/koreader/docsettings',  # KOReader on Kobo
    'koreader/docsettings',        # other layouts
)

_IGNORED_NAMES = ('kfmon.sdr', 'koreader.sdr')


def normalise_device_path(path: str) -> str:
    """Return a device path with forward slashes, keeping a leading '/'."""
    if not path:
        return ''
    path = str(path).replace('\\', '/')
    return '/' + path.lstrip('/') if path.startswith('/') else path


def is_system_sidecar(path: str) -> bool:
    """True for KOReader internal sidecar paths that are not books."""
    normalised = normalise_device_path(path)
    return any(name in normalised for name in _IGNORED_NAMES)


def _split_extension(path: str) -> tuple[str, str]:
    """Split ``folder/book.epub`` into ``('folder/book', 'epub')``."""
    name = path.rsplit('/', 1)[-1]
    if '.' not in name or name.startswith('.'):
        return path, ''
    stem, ext = path.rsplit('.', 1)
    if '/' in ext or not ext:
        return path, ''
    return stem, ext


def sidecar_candidates(book_path: str) -> list[str]:
    """Return candidate sidecar paths for a book, most likely first.

    Callers should use the first candidate that actually exists and fall
    back to the first (``doc`` mode) candidate when none do, so a missing
    sidecar can still be restored.
    """
    path = normalise_device_path(book_path)
    stem, ext = _split_extension(path)
    if not ext:
        return []
    lead = '/' if path.startswith('/') else ''
    filename = f'metadata.{ext}.lua'
    candidates = [f'{stem}.sdr/{filename}']

    bare_stem = stem.lstrip('/')
    # KOReader's ``dir`` mode stores the full absolute document path below
    # docsettings. On Kobo that means the /mnt/onboard prefix appears twice.
    for root in DOCSETTINGS_ROOTS:
        candidate = f'{lead}{root}/{bare_stem}.sdr/{filename}'
        if candidate not in candidates:
            candidates.append(candidate)
    if bare_stem.startswith('mnt/onboard/'):
        suffix = bare_stem[len('mnt/onboard/'):]
        for root in DOCSETTINGS_ROOTS:
            # Depending on the Calibre driver, the device root may be the
            # Kobo mount point itself or its parent. Cover both spellings.
            for settings_stem in (bare_stem, suffix):
                candidate = f'{lead}mnt/onboard/{root}/{settings_stem}.sdr/{filename}'
                if candidate not in candidates:
                    candidates.append(candidate)
    return candidates
