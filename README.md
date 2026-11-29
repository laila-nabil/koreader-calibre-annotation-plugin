# KOReader Annotations — Calibre Plugin

A **two-way sync** plugin for Calibre that reads and writes KOReader highlights, notes, and bookmarks on your e-reader, lets you read and edit them inside Calibre, and backs them up to JSON, Markdown, or HTML.

Repository: [laila-nabil/koreader-calibre-annotation-plugin](https://github.com/laila-nabil/koreader-calibre-annotation-plugin)  
License: GPL-3.0.  
Background and troubleshooting discussion: [Claude share](https://claude.ai/share/8932f99f-80b6-4939-8eb9-fd4d87e76756).

---

## Quick start

1. **Set up columns once** — right-click the **KOReader Annotations** toolbar button → **Configure** → map the custom columns. Use **Raw sidecar** (`#ko_sidecar`) for two-way sync. See [First-time setup](#first-time-setup).
2. **Open the right library** — the plugin writes only to the library currently open in Calibre. A confirmation dialog shows the library and device before every manual sync.
3. **Connect KOReader** — USB, or KOReader → Plugins → Calibre → Enable for wireless. Unlock the device so Calibre can read it.
4. **Pull annotations** — click the toolbar button (or choose **Sync from KOReader**). Review the result list; every skipped book has a reason.
5. **Read, edit, export** — right-click → **View Annotations**. Select a book to read/edit notes, use **View in EPUB** for inline reading, or **Export** for JSON/Markdown/HTML.

If something looks wrong, jump to the [FAQ and common errors](#faq-and-common-errors). The same page is available from the plugin menu via **FAQ / troubleshooting**.

---

## How the project works

### Overview

KOReader stores each book's reading progress, summary, and annotations inside a Lua sidecar file (`<book>.sdr/metadata.<ext>.lua`) on the device rather than in Calibre's database. This plugin bridges KOReader and Calibre in both directions:

1. **KOReader → Calibre (Pull & Backup)**
   - Connects to your e-reader over **USB** (Kobo/PocketBook/Tolino/Kindle/Folder drivers) or **Wi-Fi** (`SMART_DEVICE_APP`, KOReader's wireless Calibre driver).
   - Scans **main memory and both SD card slots** (`carda` / `cardb`) — Calibre's `device.books()` defaults to main memory only.
   - Locates each matched book's `.sdr` sidecar on the device, reads it, and decodes the Lua table into Python dicts using the bundled pure-Python parser (`slpp.py`).
   - Maps formatted HTML annotations (`#ko_annotations`), the full raw sidecar JSON (`#ko_sidecar`), and optional sync timestamps (`#ko_lastsync`, `#ko_lastmod`) into Calibre custom columns.
2. **Reading & Editing in Calibre**
   - **View Annotations** opens `AnnotationsDialog`, a Qt dialog with live text search, type filtering (`highlight`, `note`, `bookmark`), highlight pen colour-coding, a detail preview pane, and inline note editing.
   - Saving an edited note updates both `#ko_sidecar` (JSON) and `#ko_annotations` (HTML) in Calibre's database.
   - **View in EPUB** creates a separate EPUB copy with highlighted passages and note callouts inserted inline, so annotations can be read in context like in KOReader. The original EPUB in your library is never changed.
3. **Calibre → KOReader (Two-Way Push & Restore)**
   - **Push edits to KOReader** reads the current sidecar from the connected device and compares each annotation against `#ko_sidecar`.
   - **Conflict resolution (KOReader wins):** A note edit is only pushed back if the annotation's `datetime` on the device still matches the `datetime` stored in Calibre. If the annotation was modified or re-created on the device since the last sync, the device version is preserved.
   - **Sync missing sidecars to KOReader** writes the backed-up `#ko_sidecar` back to the device as a `.lua` sidecar for any book whose `.sdr` file is missing (for example, after resetting or replacing a device).
4. **Export**
   - `exporter.py` exports single or multiple books' annotations to **JSON**, **Markdown**, or standalone **HTML** grouped by chapter.

### Architecture & Module Breakdown

| File | Responsibility |
|------|----------------|
| `__init__.py` | `InterfaceActionBase` (`KOReaderAnnotations`), plugin metadata, debug/dry-run flags, and HTML/Markdown annotation formatters. |
| `action.py` | `KOReaderAnnotationsAction` (`InterfaceAction`): toolbar menu, USB/wireless device discovery, sidecar read/write, KOReader→Calibre sync, Calibre→KOReader two-way push, missing-sidecar restore, and auto-sync on connect. |
| `annotation_sync.py` | Pure-Python helpers that match annotations by stable identity and apply note edits without renumbering KOReader keys (no Calibre/Qt dependencies). |
| `config.py` | `CUSTOM_COLUMN_DEFAULTS` (column schemas & sidecar field transforms), `CONFIG` (`JSONConfig`), and `ConfigWidget` preferences UI. |
| `annotations_dialog.py` | `AnnotationsDialog` Qt viewer/editor with search, type filter, pen-colour rows, inline note editor, and per-book export. |
| `exporter.py` | Pure-Python exporter (`export_annotations`, `export_all_annotations`) for JSON, Markdown, and HTML backups. |
| `epub_annotations.py` | Pure-Python helper that writes an EPUB copy with KOReader highlights and notes inserted inline (no Calibre/Qt dependencies). |
| `sidecar_paths.py` | Pure-Python helper that enumerates books on main memory **and both SD cards** and builds candidate sidecar paths for KOReader's `doc` (next to book) and `dir` (central `docsettings`) layouts. |
| `slpp.py` | Pure-Python Lua table parser and serializer (`slpp`) with Lua short-string escape support, used to decode and re-encode KOReader `.lua` sidecar files. |
| `package.py` | Build script that packages the plugin files and `images/icon.png` into `KOReaderAnnotations.zip`. |
| `plugin-import-name-koreader_annotations.txt` | Calibre marker file registering the `calibre_plugins.koreader_annotations` namespace. |
| `tests/test_plugin.py` | Unit tests for `slpp.py`, annotation normalization, sidecar path discovery, two-way sync matching, and JSON/Markdown/HTML exports (runnable without Calibre). |

---

## Features

| Feature | Direction |
|---------|-----------|
| Sync all highlights, notes & bookmarks | KOReader → Calibre |
| **Push note edits back to device** | **Calibre → KOReader** |
| Sync missing sidecars to device | Calibre → KOReader |
| Annotation viewer with search & filter | In Calibre |
| Inline note editing in Calibre | In Calibre |
| View annotations inside an EPUB copy | In Calibre |
| Export to JSON / Markdown / HTML | Backup |
| Auto-sync on device connection | Optional |

**Conflict resolution**: KOReader always wins. If you annotated the same passage on-device since the last sync, the device version is kept and your Calibre edit is discarded.

---

## Installation

### From the Calibre plugin store
*(Not yet published — use the manual method below.)*

### Manual installation
1. Download or clone [laila-nabil/koreader-calibre-annotation-plugin](https://github.com/laila-nabil/koreader-calibre-annotation-plugin).
2. Run the packaging script:
   ```
   python package.py
   ```
   This creates `KOReaderAnnotations.zip`.
3. In Calibre: **Preferences → Plugins → Load plugin from file** and point it to the ZIP.
4. Restart Calibre.

---

## First-time setup

### 1. Create the custom columns

In the plugin's config (right-click the toolbar button → Configure), map these columns. Use **"Create new column"** for each:

| Config option | Suggested name | Column type |
|--------------|---------------|-------------|
| Annotations (HTML viewer) | `#ko_annotations` | Long text → **HTML** |
| **Raw sidecar** *(required for two-way sync)* | `#ko_sidecar` | Long text → Plain text |
| Date synced | `#ko_lastsync` | Date |
| Date modified (USB only) | `#ko_lastmod` | Date |

### 2. Connect your Kobo

Connect via **USB** or use **KOReader's built-in Calibre wireless driver** (KOReader → Plugins → Calibre → Enable).

### 3. Sync

Click the **KOReader Annotations** toolbar button to pull all annotations from the device.

> **Which Calibre library?** The plugin writes only to the library currently open in Calibre — it does not sync to every library or to a separate hidden "default" library. Before each manual sync a confirmation dialog shows the active library name/path and the connected device. Use Calibre's library switcher to open the intended library first. Auto-sync on device connection skips this prompt on purpose.

---

## Two-way sync (pushing edits back)

1. Enable **"Two-way sync"** in plugin settings.
2. Open the annotation viewer for a book (right-click toolbar button → **View Annotations**).
3. Click an annotation and edit the note in the right panel.
4. Click **💾 Save note edit**.
5. When your Kobo is connected, choose **Push edits to KOReader** from the menu.

> **Important**: The Raw sidecar column (`#ko_sidecar`) must be mapped for two-way sync to work.
>
> Note edits are matched to device annotations by a stable identity (`datetime`, text, chapter, page, type, pen) rather than by Lua table key. This keeps pushes working after the JSON round trip through Calibre, and preserves your original annotation keys/order when saving edits.

---

## Viewing annotations inside an EPUB

For books that have an EPUB format in Calibre, open the annotation viewer and click **📖 View in EPUB**. The plugin:

1. Takes the EPUB from the currently open Calibre library.
2. Finds each highlighted passage in the EPUB text, including text split across inline tags or HTML entities.
3. Writes a **separate** annotated copy to the folder you choose, wrapping highlights in their KOReader pen colours and appending notes beside the marked text.
4. Opens that copy with your system EPUB viewer.

The EPUB stored in your Calibre library is not modified. Note-only and bookmark annotations have no highlighted text to jump to, so they are not inserted; they remain visible in the viewer dialog and in JSON/Markdown/HTML exports.

If no highlights are inserted, the annotation text does not match the EPUB text exactly (for example, a different edition or translation). An untouched copy is still saved.

---

## FAQ and common errors

Start with the sync result list: every book is marked **updated**, **skipped**, or **failed**, and skipped/failed rows include a reason. Use the index below to jump to the fix.

| Symptom | Most likely cause | Go to |
|---------|------------------|-------|
| "No device found" | Device not connected/unlocked, or wireless Calibre not enabled | [No device found](#no-device-found) |
| "Device not supported" / "Device not yet tested" | Wrong driver or untested device class | [Device warnings](#device-warnings) |
| "Raw sidecar column not configured" | Required column not mapped | [Configuration errors](#configuration-errors) |
| "No annotation data" | Sync has not run yet for that book | [No annotation data](#no-annotation-data) |
| "skipped – no Calibre UUID" | Book sent wirelessly by an older KOReader, or sideloaded | [No Calibre UUID](#no-calibre-uuid) |
| "skipped – no sidecar yet" | Book never opened in KOReader | [No sidecar yet](#no-sidecar-yet) |
| Some SD-card books missing | Older plugin build or card not mounted | [SD-card books](#sd-card-books) |
| Sync wrote to the wrong library | Wrong library active when confirming | [Wrong library or device](#wrong-library-or-device) |
| "failed – decode error" | Sidecar damaged or unsupported Lua syntax | [Decode errors](#decode-errors) |
| EPUB opens with no highlights | Text differs from the annotated edition | [No EPUB highlights](#no-epub-highlights) |

### No device found

- **USB:** connect the e-reader, unlock it, and choose **USB mass storage / Transfer files** on the device if prompted. Wait until Calibre shows the device before syncing.
- **Wireless:** on the e-reader open KOReader → **Plugins** → **Calibre** → **Enable**, then in Calibre choose **Connect / Share → Connect via Wi-Fi**. Keep KOReader running during sync.
- If you have several devices connected, disconnect the wrong one and reconnect the intended device, then run sync again.

### Device warnings

- **Device not supported** means Calibre detected an MTP device. MTP hides the real filesystem, so KOReader sidecars cannot be read. Use USB mass storage or KOReader's wireless driver instead.
- **Device not yet tested** is only a warning; the plugin will continue. If annotations are missing, check the [sidecar layout](#koreader-uses-the-hash-metadata-layout) and [UUID](#no-calibre-uuid) sections.

### Configuration errors

- **Raw sidecar column not configured** — right-click the toolbar button → **Configure**, create a Long text / Plain text column such as `#ko_sidecar`, and map it as **Raw sidecar**. Two-way sync and missing-sidecar restore require it.
- **No sidecar column** has the same fix. The viewer and one-way pull still work, but pushes cannot.
- **Two-way sync disabled** — enable **Two-way sync** in **Configure** before using **Push edits to KOReader**.

### No annotation data

The selected book has no KOReader sidecar data in Calibre yet. Connect the device and click the toolbar button to run **Sync from KOReader**, then reopen the viewer.

### No Calibre UUID

This is the most common cause when books are sent **wirelessly** from Calibre to KOReader. The plugin matches a device book to your Calibre library by its Calibre UUID; without it there is no reliable match, so the book is skipped.

- Update KOReader. Older builds could drop the `uuid` field from `.metadata.calibre` after a wireless transfer; KOReader fixed this in March 2026 by preserving the UUID during metadata serialisation. Recheck the book after updating.
- Re-send the affected book from Calibre, preferably over **USB** so the Kobo driver writes the UUID into the device metadata cache.
- On the device, open `.metadata.calibre` (or `.adds/.../.metadata.calibre` when using the wireless home folder) and confirm the entry for that book contains `"uuid": "..."`. If the field is missing, Calibre cannot associate the book with your library.
- Books copied by hand (file manager, ADB, cloud sync) have no UUID at all. Send them from Calibre instead.

If most of your books arrive wirelessly, updating KOReader is the single most effective fix. The plugin itself cannot safely guess which Calibre book a UUID-less file belongs to.

### Wrong library or device

The plugin always uses the **currently open** Calibre library and the **currently connected** device. The confirmation dialog shown before a manual sync displays both; if either is wrong, click **No**, switch libraries in Calibre or reconnect the intended device, then run the sync again. Auto-sync on connection does not ask, so check the active library before connecting a device when auto-sync is enabled.

### SD-card books

Main memory and both SD card slots (`carda` and `cardb`) are scanned. If SD-card books are still missing:

- Rebuild and reinstall the plugin ZIP with `python package.py` — older builds called `device.books()` without card arguments and only saw main memory.
- Make sure the SD card is mounted and Calibre shows the books in its Device view. Books that Calibre does not list cannot be discovered.

### No sidecar yet

KOReader creates `<book>.sdr/metadata.<ext>.lua` only after the book has been opened in KOReader at least once. Open each affected book in KOReader once, then sync again.

### Books in hidden folders are skipped

Books under hidden directories such as `.kobo/kepub` (Kobo's virtual library) are ignored. Move those books into a normal folder such as `/mnt/onboard/Books/`. KOReader stores virtual-library sidecars under `.adds/koreader/docsettings/`, outside the book folder.

### KOReader uses the "hash" metadata layout

Only the `doc` (sidecar next to the book) and `dir` (central `koreader/docsettings` tree) layouts are supported. In KOReader's settings, find **Document metadata folder** / **Book metadata location** (under Document settings) and choose **Document folder** or **docsettings folder**. The plugin does not support the hashed layout.

### Only some annotations appear for a book

- Check the viewer filters: **Type**, **Color**, and the search box must be set to **All** / empty to show every annotation.
- Note pushes are skipped when the device annotation's `datetime` no longer matches the stored value. KOReader wins those conflicts: the device version is kept and the Calibre note edit is not pushed.
- The viewer only displays `highlight`, `note`, and `bookmark` entries from the `annotations` (or `bookmarks`) table.

### Decode errors

A `failed – decode error` row means the sidecar was read but the Lua table could not be parsed. It is usually caused by a partially written file. Let KOReader close the book cleanly, then sync again. If it persists, copy the `.lua` file from the device and open an issue with the file attached — do not edit it by hand.

### No EPUB highlights

**View in EPUB** inserts an annotation only when its highlighted text is found in the EPUB. A different edition, translation, or formatting can prevent a match. The viewer dialog and JSON/Markdown/HTML exports still contain all annotations. To get inline highlights, sync from the exact EPUB file that KOReader annotated, or edit the annotation text in the viewer to match.

### Still stuck

Enable Calibre's debug output and run a sync; the plugin logs the number of discovered sidecar paths and the reason each book was skipped. Compare that list with the books you expected. Background notes for this plugin: [Claude share](https://claude.ai/share/8932f99f-80b6-4939-8eb9-fd4d87e76756).

---

## Export

Select one or more books in Calibre, then choose **Export Annotations** from the plugin menu. Choose JSON, Markdown, or HTML. Files are written to the folder you select.

You can also export from inside the annotation viewer dialog.

---

## KOReader sidecar format

KOReader stores all reading data in sidecar files. In the default `doc` layout they sit next to each book:

```
/mnt/onboard/Books/
├── MyBook.epub
└── MyBook.sdr/
    └── metadata.epub.lua    ← Lua table: progress + all annotations
```

If KOReader's **Document metadata folder** setting is `dir`, sidecars live under a central `docsettings` tree instead (e.g. `.adds/koreader/docsettings/mnt/onboard/Books/MyBook.sdr/metadata.epub.lua` on Kobo). The plugin checks both layouts. The `hash` layout is not supported.

Each annotation in the `annotations` table looks like:

```lua
{
    datetime = "2024-05-10 11:32:00",
    type     = "highlight",          -- "highlight", "note", or "bookmark"
    text     = "The highlighted text.",
    note     = "My note on this.",
    chapter  = "Chapter 3",
    pen      = "yellow",
    page     = 42,
}
```

---

## Supported devices

- Kobo (USB: KOBO, KOBOTOUCH, KOBOTOUCHEXTENDED drivers)
- KOReader wireless (`SMART_DEVICE_APP` driver)
- PocketBook devices
- Kindle Keyboard
- Tolino
- Folder device (for testing)

Not supported: MTP_DEVICE (Android via MTP).

---

## Running the tests

No Calibre installation required for the core tests:

```bash
cd tests
python test_plugin.py
```

---

## Development

The plugin has a `DRY_RUN` flag in `__init__.py` — set it to `True` to prevent actual metadata writes during debugging.

```
koreader_annotations/
├── __init__.py               # Plugin metadata + annotation formatting
├── action.py                 # Main InterfaceAction (sync, export, viewer)
├── annotation_sync.py        # Stable-identity matching + note-edit helpers
├── config.py                 # Settings dialog + column defaults
├── annotations_dialog.py     # Annotation viewer/editor dialog
├── exporter.py               # JSON / Markdown / HTML export
├── sidecar_paths.py          # doc/dir sidecar path discovery
├── slpp.py                   # Lua↔Python serializer (MIT, SirAnthony)
├── images/
│   └── icon.png
├── tests/
│   └── test_plugin.py
└── README.md
```

---

## License

GNU General Public License v3.0 (GPL-3.0).

GNU GPL v3 — see [LICENSE](LICENSE).

Lua parser (`slpp.py`): MIT License — © SirAnthony.
