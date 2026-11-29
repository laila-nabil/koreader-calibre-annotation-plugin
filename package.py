#!/usr/bin/env python3

"""Package the KOReader Annotations Calibre plugin into KOReaderAnnotations.zip."""

import os
import zipfile

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_ZIP = os.path.join(ROOT_DIR, 'KOReaderAnnotations.zip')

INCLUDE_FILES = [
    '__init__.py',
    'action.py',
    'annotation_sync.py',
    'annotations_dialog.py',
    'config.py',
    'epub_annotations.py',
    'exporter.py',
    'sidecar_paths.py',
    'slpp.py',
    'about.txt',
    'plugin-import-name-koreader_annotations.txt',
]

INCLUDE_DIRS = [
    'images',
]


def build_plugin_zip(output_path: str = OUTPUT_ZIP) -> str:
    """Create a Calibre-installable plugin zip archive."""
    with zipfile.ZipFile(output_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path in INCLUDE_FILES:
            abs_path = os.path.join(ROOT_DIR, rel_path)
            if not os.path.isfile(abs_path):
                raise FileNotFoundError(f'Missing required plugin file: {rel_path}')
            zf.write(abs_path, arcname=rel_path)

        for rel_dir in INCLUDE_DIRS:
            abs_dir = os.path.join(ROOT_DIR, rel_dir)
            if not os.path.isdir(abs_dir):
                continue
            for root, _dirs, files in os.walk(abs_dir):
                for filename in sorted(files):
                    abs_file = os.path.join(root, filename)
                    arcname = os.path.relpath(abs_file, ROOT_DIR).replace('\\', '/')
                    zf.write(abs_file, arcname=arcname)

    return output_path


if __name__ == '__main__':
    zip_path = build_plugin_zip()
    print(f'Created {zip_path}')
