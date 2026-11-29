# AGENTS.md — KOReader Annotations Calibre Plugin

Guide for AI coding agents working on this repository.

## Project Overview

**KOReader Annotations** is a Calibre plugin providing **two-way sync** between KOReader `.sdr/metadata.<ext>.lua` sidecar files on e-readers (USB or KOReader wireless `SMART_DEVICE_APP`) and Calibre custom columns, plus an in-Calibre annotation viewer/editor, inline annotation viewing in EPUB copies, and JSON/Markdown/HTML export.

- Licensed under GNU GPLv3.
- `slpp.py` is a bundled pure-Python Lua table parser/serializer (MIT, © SirAnthony).
- Minimum Calibre version: `5.0.1` (Python 3).

---

## Repository Layout

| File | Purpose |
|------|---------|
| `__init__.py` | `KOReaderAnnotations(InterfaceActionBase)` plugin entry point, metadata, `DEBUG`/`DRY_RUN`/`PYDEVD` flags, and HTML/Markdown annotation formatters (`format_annotations_as_html`, etc.). |
| `action.py` | `KOReaderAnnotationsAction(InterfaceAction)`: toolbar menu, USB/wireless device discovery, `.lua` sidecar read/write, KOReader → Calibre sync, Calibre → KOReader two-way push, missing-sidecar restore, and auto-sync on connect. |
| `annotation_sync.py` | Pure-Python helpers for matching annotations by stable identity and applying note edits without renumbering KOReader keys. **No Calibre/Qt dependencies.** |
| `config.py` | `SUPPORTED_DEVICES`, `CUSTOM_COLUMN_DEFAULTS`, `CONFIG` (`JSONConfig`), and `ConfigWidget` preferences UI. |
| `annotations_dialog.py` | `AnnotationsDialog` Qt dialog for viewing, searching, filtering (`highlight`, `note`, `bookmark`), inline-editing notes, exporting per-book annotations, and creating annotated EPUB copies. |
| `exporter.py` | Pure-Python exporter (`export_annotations`, `export_all_annotations`) for JSON, Markdown, and HTML. **No Calibre/Qt dependencies.** |
| `epub_annotations.py` | Pure-Python helper that writes a separate EPUB copy with KOReader highlights and notes inserted inline. **No Calibre/Qt dependencies.** |
| `sidecar_paths.py` | Pure-Python helper that builds candidate device-relative sidecar paths for KOReader's `doc` and `dir` metadata layouts. **No Calibre/Qt dependencies.** |
| `slpp.py` | Pure-Python Lua ↔ Python parser/serializer (`slpp`), including Lua short-string escape decoding/encoding. **No Calibre/Qt dependencies.** |
| `package.py` | Packaging script (`build_plugin_zip`) that bundles the plugin files and `images/` into `KOReaderAnnotations.zip`. |
| `about.txt` | Plugin description bundled inside the zip. |
| `plugin-import-name-koreader_annotations.txt` | **Required empty marker file** (0 bytes) that registers the `calibre_plugins.koreader_annotations` namespace in Calibre. Do not delete. |
| `images/icon.png` | Plugin toolbar icon. |
| `tests/test_plugin.py` | Unit tests for `slpp.py`, `exporter.py`, `annotation_sync.py`, `sidecar_paths.py`, and `epub_annotations.py` (runnable without Calibre installed). |
| `LICENSE` | GNU GPL v3 license text referenced by `README.md`. |
| `.gitignore` | Keeps generated ZIP, bytecode caches, and `.idea/` out of Git. |

---

## Common Commands

### Run Unit Tests (no Calibre required)
```bash
python tests/test_plugin.py
```

### Build the Calibre Plugin ZIP
```bash
python package.py
```
This creates `KOReaderAnnotations.zip` in the repository root using `INCLUDE_FILES` and `INCLUDE_DIRS` in `package.py`. If you add a new Python module or asset needed at runtime, add it to `package.py`.

### Install / Test in Calibre
- Via GUI: **Preferences → Plugins → Load plugin from file** → select `KOReaderAnnotations.zip`, then restart Calibre.
- During debugging, you can set `DRY_RUN = True` in `__init__.py` to skip actual metadata writes.

---

## Commit & Response Format

- **Always end every final response with a suggested commit message** in a fenced code block. Use a concise Conventional Commit style (for example `fix(sync): ...`, `docs(agents): ...`) describing the work in that response. Do not claim a commit was made unless `git commit` was actually run.
- **Every commit message must end with a signature line** identifying the model details and the IDE/tool used:
  `— Big Pickle (opencode/big-pickle) · OpenCode (win32, shell: PowerShell)`
  Substitute the actual model/provider/model ID and IDE/tool if different.
- Final response order: summary of work/verification → suggested commit message (with its signature as the last line).

---

## Architecture & Key Conventions

1. **Calibre Namespace Imports**:
   - Inside Calibre plugin modules (`__init__.py`, `action.py`, `config.py`, `annotations_dialog.py`), intra-plugin imports use `calibre_plugins.koreader_annotations.<module>`.
   - Qt imports currently use `PyQt5.Qt` / `PyQt5.QtGui`.

2. **Keep `slpp.py`, `exporter.py`, `annotation_sync.py`, `sidecar_paths.py`, and `epub_annotations.py` Standalone**:
   - `tests/test_plugin.py` imports these modules directly without Calibre or PyQt5 installed.
   - Do **not** introduce `calibre.*` or `PyQt5.*` imports into them. `exporter.py` uses a `try/except ImportError` so the same file works inside Calibre and standalone.

3. **Two-Way Sync & Conflict Resolution**:
   - **KOReader always wins on conflict.**
   - `#ko_sidecar` (Long text / Plain text) stores the raw sidecar JSON in Calibre; `#ko_annotations` (Long text / HTML) stores the rendered HTML.
   - Pushing a note edit from Calibre → KOReader only overwrites the device annotation if its `datetime` on the device still matches the `datetime` stored in `#ko_sidecar`.
   - `annotation_sync.py` matches annotations by **stable identity** (`datetime`, `text`, `chapter`, `page`, `type`, `pen`), not by table key. JSON round trips turn Lua's integer keys into strings, and saving edits must not renumber them. Preserve original keys and container shape (list vs numbered dict) when writing back.
   - Note that KOReader Lua annotation tables can decode as either a Python `list` or a `dict` with integer keys (`1, 2, ...`). Helpers like `_normalise()` in `exporter.py` and `format_annotations_as_html()` in `__init__.py` handle both shapes—preserve this behavior.
   - Book discovery must enumerate **all Calibre card slots** via `sidecar_paths.iter_device_books()` (`None`, `carda`, `cardb`); plain `device.books()` returns main memory only and silently misses SD-card annotations.
   - Sync writes to `self.gui.current_db` (the currently open Calibre library), never to a hard-coded default. Manual syncs call `confirm_sync_target()` first; auto-sync passes `confirm=False`.
   - EPUB inline viewing writes a **separate** annotated copy via `epub_annotations.annotate_epub()`; never modify the EPUB stored in the Calibre library.
   - User guidance lives in the README **Quick start** and **FAQ and common errors** sections. Keep the plugin menu's **Quick start / README** and **FAQ / troubleshooting** links pointed at those anchors, and include next steps in error dialogs.

4. **Supported Devices**:
   - Configured via `SUPPORTED_DEVICES` in `config.py` (includes `KOBO`, `KOBOTOUCH`, `KOBOTOUCHEXTENDED`, `KINDLE2`, `FOLDER_DEVICE`, `SMART_DEVICE_APP`, etc.). `MTP_DEVICE` is not supported.

---

## Git & Repository Hygiene

If re-initializing or cleaning up the Git repository:
- **Do not commit generated/local artifacts**:
  - `KOReaderAnnotations.zip` (generated by `python package.py`)
  - `__pycache__/`, `tests/__pycache__/`, `*.pyc`
  - `.idea/` (JetBrains IDE settings)
- **Do commit** the empty `plugin-import-name-koreader_annotations.txt` file—Calibre will fail to load the plugin namespace without it.
- Keep `about.txt`, `README.md`, and GPLv3 / MIT license notices intact.

---

## Verification Checklist for Changes

1. Run `python tests/test_plugin.py` and ensure all non-skipped tests pass.
2. Run `python package.py` and verify `KOReaderAnnotations.zip` builds cleanly without missing-file errors.
3. If modifying `action.py`, `config.py`, or `annotations_dialog.py`, double-check all `calibre_plugins.koreader_annotations.*` imports and `package.py` file lists.
