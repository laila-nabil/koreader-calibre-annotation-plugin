#!/usr/bin/env python3

"""Main InterfaceAction for KOReader Annotations Calibre plugin.

Handles:
- Syncing KOReader sidecar annotations → Calibre (always, KOReader wins)
- Pushing edited notes from Calibre → KOReader sidecar (two-way)
- Opening the annotation viewer dialog
- Auto-sync on device connection
- Export actions
"""

import io
import json
import os
import re
import time
from datetime import datetime
from enum import Enum, auto
from functools import partial

from PyQt5.Qt import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QIcon,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QThread,
    QUrl,
    QVBoxLayout,
    Qt,
    pyqtSignal,
)

from calibre.constants import numeric_version
from calibre.devices.usbms.driver import USBMS, debug_print as root_debug_print
from calibre.gui2 import error_dialog, open_url, warning_dialog
from calibre.gui2.actions import InterfaceAction
from calibre.gui2.device import device_signals
from calibre.gui2.dialogs.message_box import MessageBox
from calibre.utils.iso8601 import local_tz, utc_tz

from calibre_plugins.koreader_annotations import DEBUG, DRY_RUN, PYDEVD, KOReaderAnnotations
from calibre_plugins.koreader_annotations.annotation_sync import (
    apply_calibre_note_edits,
    merge_note_edits,
)
from calibre_plugins.koreader_annotations.config import (
    CONFIG,
    CUSTOM_COLUMN_DEFAULTS as COLUMNS,
    SUPPORTED_DEVICES,
    UNSUPPORTED_DEVICES,
)
from calibre_plugins.koreader_annotations.sidecar_paths import (
    is_system_sidecar,
    iter_device_books,
    sidecar_candidates,
)
from calibre_plugins.koreader_annotations.slpp import slpp as lua

__license__ = 'GNU GPLv3'
__docformat__ = 'restructuredtext en'

if numeric_version >= (5, 5, 0):
    module_debug_print = partial(root_debug_print, ' koreader_annotations:action:', sep='')
else:
    module_debug_print = partial(root_debug_print, 'koreader_annotations:action:')


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class GetSidecarStatus(Enum):
    PATH_NOT_FOUND = auto()
    DECODE_FAILED = auto()


class OperationStatus(Enum):
    PASS = auto()
    FAIL = auto()
    SKIP = auto()


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

def is_system_path(path: str) -> bool:
    """Backwards-compatible alias for :func:`sidecar_paths.is_system_sidecar`."""
    return is_system_sidecar(path)


def append_results(results, title, status_msg, book_uuid, sidecar_path):
    debug_print = partial(module_debug_print, 'append_results:')
    debug_print(f'{sidecar_path} - {status_msg}')
    results.append({
        'title': title,
        'result': status_msg,
        'book_uuid': book_uuid,
        'sidecar_path': sidecar_path,
    })


def parse_sidecar_lua(sidecar_lua: str) -> dict | None:
    """Parse a KOReader sidecar Lua file into a Python dict.

    :param sidecar_lua: Raw string content of the .lua file.
    :return: Parsed dict, or None on failure.
    """
    debug_print = partial(module_debug_print, 'parse_sidecar_lua:')
    try:
        clean_lua = re.sub(r'^[^{]*', '', sidecar_lua).strip()
        decoded = lua.decode(clean_lua)
    except Exception as exc:
        debug_print('could not decode sidecar_lua:', exc)
        return None

    if not isinstance(decoded, dict):
        debug_print('decoded result is not a dict')
        return None

    # Normalise bookmarks / annotations key (KOReader renamed it across versions)
    if 'bookmarks' in decoded and 'annotations' not in decoded:
        decoded['annotations'] = decoded.pop('bookmarks')

    # Convert list to numbered dict for uniform access
    if 'annotations' in decoded:
        if isinstance(decoded['annotations'], list):
            decoded['annotations'] = {
                i + 1: ann for i, ann in enumerate(decoded['annotations'])
            }
        # Compute first/last annotation timestamps
        dates = []
        for ann in decoded['annotations'].values():
            dt_str = ann.get('datetime', '')
            if dt_str:
                try:
                    dates.append(
                        datetime.strptime(dt_str, '%Y-%m-%d %H:%M:%S').replace(tzinfo=utc_tz)
                    )
                except ValueError:
                    pass
        if dates:
            decoded.setdefault('calculated', {})
            decoded['calculated']['first_annotation'] = min(dates)
            decoded['calculated']['last_annotation'] = max(dates)

    return decoded


# ---------------------------------------------------------------------------
# Main plugin action
# ---------------------------------------------------------------------------

class KOReaderAnnotationsAction(InterfaceAction):
    """Calibre InterfaceAction for KOReader Annotations plugin."""

    name = KOReaderAnnotations.name
    action_spec = (name, 'edit-redo.png', KOReaderAnnotations.description, None)
    action_add_menu = True
    action_menu_clone_qaction = 'Sync from KOReader'
    dont_add_to = frozenset([
        'context-menu', 'context-menu-device', 'menubar',
        'menubar-device', 'context-menu-cover-browser', 'context-menu-split',
    ])
    dont_remove_from = frozenset()
    action_type = 'current'

    # -----------------------------------------------------------------------
    # Lifecycle
    # -----------------------------------------------------------------------

    def genesis(self):
        debug_print = partial(module_debug_print, 'genesis:')
        debug_print('start')

        base = self.interface_action_base_plugin
        self.version = f'{base.name} (v{base.version_string})'

        # Icon
        icon = get_icons('images/icon.png')  # noqa: F821
        self.qaction.setIcon(icon)

        # Left-click → sync
        self.qaction.triggered.connect(self.sync_to_calibre)

        # Right-click menu
        self.create_menu_action(
            self.qaction.menu(), 'View Annotations', 'View Annotations',
            icon='view.png',
            description='Open the annotation viewer for the selected book.',
            triggered=self.show_annotations_dialog,
        )
        self.qaction.menu().addSeparator()

        self.create_menu_action(
            self.qaction.menu(), 'Sync from KOReader', 'Sync from KOReader',
            icon='edit-redo.png',
            description='Read all KOReader sidecars and update Calibre metadata.',
            triggered=self.sync_to_calibre,
        )
        self.create_menu_action(
            self.qaction.menu(), 'Push edits to KOReader', 'Push edits to KOReader',
            icon='edit-undo.png',
            description='Push note edits made in Calibre back to the device sidecar.',
            triggered=self.sync_to_device,
        )
        self.create_menu_action(
            self.qaction.menu(), 'Sync missing sidecars to KOReader',
            'Sync missing sidecars to KOReader',
            icon='edit-undo.png',
            description='Push stored sidecar JSON to any device book missing a sidecar.',
            triggered=self.sync_missing_sidecars_to_koreader,
        )
        self.qaction.menu().addSeparator()

        self.create_menu_action(
            self.qaction.menu(), 'Export Annotations', 'Export Annotations',
            icon='save.png',
            description='Export annotations for selected books to JSON/Markdown/HTML.',
            triggered=self.export_selected_books,
        )
        self.qaction.menu().addSeparator()

        self.create_menu_action(
            self.qaction.menu(), 'Configure', 'Configure',
            icon='config.png',
            description='Configure KOReader Annotations plugin.',
            triggered=self.show_config,
        )
        self.create_menu_action(
            self.qaction.menu(), 'About', 'About',
            icon='dialog_information.png',
            description='About KOReader Annotations.',
            triggered=self.show_about,
        )
        self.create_menu_action(
            self.qaction.menu(), 'Quick start / README', 'Quick start / README',
            icon='dialog_information.png',
            description='Open the step-by-step setup guide.',
            triggered=self.show_readme,
        )
        self.create_menu_action(
            self.qaction.menu(), 'FAQ / troubleshooting', 'FAQ / troubleshooting',
            icon='dialog_information.png',
            description='Open common errors and their fixes.',
            triggered=self.show_faq,
        )

        # Auto-sync on device connection
        if CONFIG['checkbox_enable_automatic_sync']:
            device_signals.device_metadata_available.connect(self._on_device_connected)

    def apply_settings(self):
        pass

    # -----------------------------------------------------------------------
    # UI actions
    # -----------------------------------------------------------------------

    def show_config(self):
        self.interface_action_base_plugin.do_user_config(self.gui)

    def show_about(self):
        text = get_resources('about.txt').decode('utf-8')  # noqa: F821
        icon = get_icons('images/icon.png')  # noqa: F821
        about = MessageBox(
            MessageBox.INFO, f'About {self.version}', text,
            det_msg='', q_icon=icon, show_copy_button=False, parent=None,
        )
        return about.exec()

    def show_readme(self):
        open_url(QUrl(
            'https://github.com/laila-nabil/koreader-calibre-annotation-plugin#quick-start'
        ))

    def show_faq(self):
        open_url(QUrl(
            'https://github.com/laila-nabil/koreader-calibre-annotation-plugin#faq-and-common-errors'
        ))

    def show_annotations_dialog(self):
        """Open the annotation viewer for the currently selected book."""
        from calibre_plugins.koreader_annotations.annotations_dialog import AnnotationsDialog  # noqa: PLC0415

        db = self.gui.current_db.new_api
        rows = self.gui.library_view.selectionModel().selectedRows()
        if not rows:
            error_dialog(
                self.gui, 'No book selected',
                'Select one book in the Calibre library, then try again.',
                show=True, show_copy_button=False,
            )
            return

        # Use the first selected book
        model = self.gui.library_view.model()
        book_id = model.id(rows[0])
        metadata = db.get_metadata(book_id)
        title = metadata.get('title', 'Unknown')

        sidecar_col = CONFIG.get('column_sidecar', '')
        if not sidecar_col:
            error_dialog(
                self.gui,
                'Raw sidecar column not configured',
                'Step 1: right-click the toolbar button → Configure.\n'
                'Step 2: create a Long text / Plain text column such as #ko_sidecar.\n'
                'Step 3: map it as "Raw sidecar" and click OK.\n\n'
                'Need details? Menu → Quick start / README.',
                show=True, show_copy_button=False,
            )
            return

        raw_sidecar = metadata.get(sidecar_col)
        if not raw_sidecar:
            error_dialog(
                self.gui,
                'No annotation data',
                f'No KOReader sidecar data is stored for "{title}" yet.\n\n'
                'Step 1: connect your e-reader and confirm the library/device dialog.\n'
                'Step 2: click the toolbar button (Sync from KOReader).\n'
                'Step 3: reopen this viewer.\n\n'
                'If the sync says "no sidecar yet", open the book once in KOReader.',
                show=True,
            )
            return

        try:
            sidecar_dict = json.loads(raw_sidecar)
        except (json.JSONDecodeError, TypeError):
            error_dialog(
                self.gui, 'Parse error',
                'The stored sidecar JSON for this book could not be read.\n\n'
                'Try syncing again. If it keeps happening, see Menu → FAQ / troubleshooting '
                '(decode errors).',
                show=True, show_copy_button=False,
            )
            return

        annotations = sidecar_dict.get('annotations') or sidecar_dict.get('bookmarks') or {}
        dlg = AnnotationsDialog(self.gui, book_id, title, annotations, db)
        dlg.exec()

        # If the user edited notes, persist them back to Calibre
        edited = dlg.get_edited_annotations()
        if edited:
            self._save_edited_annotations_to_calibre(book_id, edited, sidecar_dict, db)

    def export_selected_books(self):
        """Export annotations for all selected books."""
        from PyQt5.Qt import QFileDialog, QComboBox, QDialogButtonBox  # noqa: PLC0415
        from calibre_plugins.koreader_annotations.exporter import export_all_annotations  # noqa: PLC0415

        db = self.gui.current_db.new_api
        rows = self.gui.library_view.selectionModel().selectedRows()
        if not rows:
            error_dialog(
                self.gui, 'No book selected',
                'Select one or more books in the Calibre library, then try again.',
                show=True, show_copy_button=False,
            )
            return

        sidecar_col = CONFIG.get('column_sidecar', '')
        if not sidecar_col:
            error_dialog(
                self.gui, 'No sidecar column',
                'Right-click the toolbar button → Configure → map a Long text / '
                'Plain text column as "Raw sidecar". Then try exporting again.',
                show=True, show_copy_button=False,
            )
            return

        # Ask for format
        fmt_dialog = _FormatChooserDialog(self.gui)
        if fmt_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        fmt = fmt_dialog.chosen_format()

        output_dir = QFileDialog.getExistingDirectory(
            self.gui, 'Choose export folder',
            CONFIG.get('export_path', '') or os.path.expanduser('~'),
        )
        if not output_dir:
            return

        model = self.gui.library_view.model()
        books = []
        for row in rows:
            book_id = model.id(row)
            metadata = db.get_metadata(book_id)
            title = metadata.get('title', 'Unknown')
            raw = metadata.get(sidecar_col)
            if not raw:
                continue
            try:
                sidecar = json.loads(raw)
                anns = sidecar.get('annotations') or sidecar.get('bookmarks') or {}
                books.append((title, anns))
            except Exception:
                continue

        if not books:
            error_dialog(
                self.gui, 'Nothing to export',
                'The selected books have no synced annotation data. Run Sync from KOReader first.',
                show=True, show_copy_button=False,
            )
            return

        try:
            paths = export_all_annotations(books, fmt, output_dir)
            from calibre.gui2 import info_dialog  # noqa: PLC0415
            info_dialog(
                self.gui, 'Export complete',
                f'Exported {len(paths)} file(s) to:\n{output_dir}',
                show=True, show_copy_button=False,
            )
        except Exception as exc:
            error_dialog(
                self.gui, 'Export failed',
                f'{exc}\n\nCheck that the output folder is writable. For more help, '
                'see Menu → FAQ / troubleshooting.',
                show=True, show_copy_button=False,
            )

    # -----------------------------------------------------------------------
    # Device utilities
    # -----------------------------------------------------------------------

    def is_usb_device(self, device) -> bool:
        return isinstance(device, USBMS) or device.__class__.__name__ == 'FOLDER_DEVICE'

    def get_connected_device(self):
        """Return the currently connected device, or None."""
        try:
            if not self.gui.device_manager.is_device_present:
                raise RuntimeError('no device')
            return self.gui.device_manager.connected_device
        except Exception:
            error_dialog(
                self.gui, 'No device found',
                'No device is connected or visible to Calibre.\n\n'
                'USB: connect and unlock the device, then choose "Transfer files".\n'
                'Wireless: enable KOReader → Plugins → Calibre → Enable, then use '
                'Calibre → Connect / Share → Connect via Wi-Fi.\n\n'
                'More details: Menu → FAQ / troubleshooting.',
                show=True, show_copy_button=False,
            )
            return None

    def check_device(self, device) -> bool:
        if not device:
            return False
        cls = device.__class__.__name__
        if cls in UNSUPPORTED_DEVICES:
            error_dialog(
                self.gui, 'Device not supported',
                f'Calibre detected {cls}, which hides the filesystem from this plugin '
                '(usually MTP).\n\n'
                'Use USB mass storage / Transfer files, or KOReader\'s wireless Calibre '
                'driver instead. See Menu → FAQ / troubleshooting.',
                show=True, show_copy_button=False,
            )
            return False
        if cls not in SUPPORTED_DEVICES:
            warning_dialog(
                self.gui, 'Device not yet tested',
                f'Device type {cls} has not been tested with this plugin, so the sync '
                'will continue but some sidecar paths may be missed.\n\n'
                'If annotations are missing, check Menu → FAQ / troubleshooting.',
                show=True, show_copy_button=False,
            )
        return True

    def library_location(self) -> tuple[str, str]:
        """Return the name and path of the currently open Calibre library."""
        db = getattr(self.gui, 'current_db', None)
        candidates = []
        if db is not None:
            candidates.append(getattr(db, 'library_path', None))
            new_api = getattr(db, 'new_api', None)
            if new_api is not None:
                candidates.append(getattr(new_api, 'library_path', None))
                candidates.append(getattr(new_api, 'dbpath', None))

        for candidate in candidates:
            if not candidate:
                continue
            path = candidate.decode() if isinstance(candidate, bytes) else str(candidate)
            path = os.path.normpath(path)
            if os.path.basename(path).lower() == 'metadata.db':
                path = os.path.dirname(path)
            return os.path.basename(path) or path, path
        return 'Unknown library', 'unknown location'

    def device_label(self, device) -> str:
        """Return a human-readable label for the connected device."""
        name = None
        try:
            getter = getattr(device, 'get_device_name', None)
            if callable(getter):
                name = getter()
        except Exception:
            name = None
        if not name:
            name = (
                getattr(device, 'current_friendly_name', None)
                or getattr(device, 'device_name', None)
                or device.__class__.__name__
            )

        cls = device.__class__.__name__
        if cls == 'SMART_DEVICE_APP':
            kind = 'wireless'
        elif self.is_usb_device(device):
            kind = 'USB'
        else:
            kind = 'device'
        return f'{name} ({kind})'

    def confirm_sync_target(self, action: str, device) -> bool:
        """Ask the user to confirm the active library and connected device."""
        library_name, library_path = self.library_location()
        text = (
            f'{action} writes only to the Calibre library currently open:\n\n'
            f'  Library: {library_name}\n'
            f'  Location: {library_path}\n\n'
            f'  Connected device: {self.device_label(device)}\n\n'
            'If either is wrong, click No, switch to the intended library in '
            'Calibre or reconnect the intended device, then sync again.'
        )
        answer = QMessageBox.question(
            self.gui, f'Confirm {action}', text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def get_paths(self, device) -> list[tuple[str, str]]:
        """Return list of (uuid, sidecar_path) for all books on the device."""
        paths = []
        for book in iter_device_books(device):
            book_path = str(book.path or '')
            # Skip hidden folders and KOReader's own internal sidecars.
            if any(part.startswith('.') for part in book_path.replace('\\', '/').split('/')):
                continue
            if is_system_sidecar(book_path):
                continue

            candidates = sidecar_candidates(book_path)
            if not candidates:
                continue
            # KOReader may store sidecars next to the book (doc) or under a
            # central docsettings directory (dir). Use the first location
            # that actually exists; otherwise keep the default doc path so
            # missing-sidecar restore still writes somewhere sensible.
            sidecar_path = next(
                (path for path in candidates if self.device_path_exists(device, path)),
                candidates[0],
            )
            paths.append((book.uuid, sidecar_path))
        return paths

    def device_path_exists(self, device, path: str) -> bool:
        """Check whether a path exists on the connected device."""
        if hasattr(device, 'exists'):
            try:
                return device.exists(path)
            except Exception:
                pass
        if self.is_usb_device(device):
            try:
                return os.path.exists(path)
            except Exception:
                pass
        try:
            with io.BytesIO() as dummy:
                device.get_file(path, dummy)
            return True
        except Exception:
            return False

    def get_sidecar(self, device, path: str):
        """Read a sidecar file from the device and return a parsed dict.

        :return: Parsed dict, GetSidecarStatus.PATH_NOT_FOUND, or
                 GetSidecarStatus.DECODE_FAILED.
        """
        debug_print = partial(module_debug_print, 'get_sidecar:')
        with io.BytesIO() as outfile:
            try:
                device.get_file(path, outfile)
            except Exception:
                debug_print('could not get', path)
                return GetSidecarStatus.PATH_NOT_FOUND
            contents = outfile.getvalue()

        try:
            decoded_str = contents.decode('utf-8')
        except UnicodeDecodeError:
            debug_print('could not decode', path)
            return GetSidecarStatus.DECODE_FAILED

        parsed = parse_sidecar_lua(decoded_str)
        if parsed is None:
            return GetSidecarStatus.DECODE_FAILED

        parsed.setdefault('calculated', {})

        is_usb = self.is_usb_device(device)
        for key, task in [
            ('date_synced', lambda: datetime.now().replace(tzinfo=local_tz)),
            ('date_sidecar_modified', lambda: datetime.fromtimestamp(
                os.path.getmtime(path) if is_usb and os.path.exists(path) else time.time()
            ).replace(tzinfo=local_tz)),
        ]:
            try:
                parsed['calculated'][key] = task()
            except Exception as exc:
                debug_print(f'could not compute {key}:', exc)

        return parsed

    def _write_sidecar_to_device(self, device, path: str, sidecar_dict: dict) -> tuple[str, dict]:
        """Serialise a sidecar dict back to Lua and write it to the device.

        :return: ('success'|'failure', details_dict)
        """
        debug_print = partial(module_debug_print, '_write_sidecar_to_device:')
        clean = {k: v for k, v in sidecar_dict.items() if k != 'calculated'}
        sidecar_lua = lua.encode(clean)
        # Fix integer keys: JSON encodes them as strings, Lua needs unquoted
        sidecar_lua = re.sub(r'\["(\d+)"\]', r'[\1]', sidecar_lua)
        content = f'-- we can read Lua syntax here!\nreturn {sidecar_lua}\n'

        is_usb = self.is_usb_device(device)
        if is_usb:
            try:
                parent = os.path.dirname(path)
                os.makedirs(parent, exist_ok=True)
                with open(path, 'wb') as fh:
                    fh.write(content.encode('utf-8'))
                return 'success', {'result': 'success'}
            except Exception as exc:
                debug_print('direct write failed:', exc)
                return 'failure', {'result': str(exc)}

        if not hasattr(device, 'put_file'):
            return 'failure', {'result': 'Wireless write not supported by this device driver.'}
        try:
            with io.BytesIO(content.encode('utf-8')) as fh:
                device.put_file(path, fh)
            return 'success', {'result': 'success'}
        except Exception as exc:
            debug_print('put_file failed:', exc)
            return 'failure', {'result': str(exc)}

    # -----------------------------------------------------------------------
    # Calibre metadata update
    # -----------------------------------------------------------------------

    def update_metadata(self, uuid: str, db, keys_values: dict) -> tuple[OperationStatus, dict]:
        """Update multiple custom columns for a book identified by UUID."""
        debug_print = partial(module_debug_print, 'update_metadata:')
        try:
            book_id = db.lookup_by_uuid(uuid)
        except Exception:
            book_id = None

        if not book_id:
            return OperationStatus.SKIP, {'result': 'UUID not found in Calibre library'}

        metadata = db.get_metadata(book_id)

        # Skip if changes are not newer
        if CONFIG['checkbox_sync_if_more_recent']:
            mod_key = CONFIG['column_date_sidecar_modified']
            cur_mod = metadata.get(mod_key)
            new_mod = keys_values.get(mod_key)
            if (cur_mod and new_mod and hasattr(cur_mod, 'timestamp')
                    and hasattr(new_mod, 'timestamp')
                    and cur_mod.timestamp() >= new_mod.timestamp()):
                return OperationStatus.SKIP, {'result': 'skipped – Calibre data is newer'}

        update_log = {}
        changed_keys = []
        for key, new_val in keys_values.items():
            old_val = metadata.get(key)
            if new_val != old_val:
                changed_keys.append(key)
                metadata.set(key, new_val)
                update_log[key] = f'{old_val} → {new_val}'

        if not changed_keys:
            return OperationStatus.PASS, {'result': 'no changes needed'}

        if not (DEBUG and DRY_RUN):
            db.set_metadata(book_id, metadata, set_title=False, set_authors=False)

        update_log['result'] = 'success'
        return OperationStatus.PASS, update_log

    # -----------------------------------------------------------------------
    # KOReader → Calibre
    # -----------------------------------------------------------------------

    def _on_device_connected(self):
        self.sync_to_calibre(silent=not DEBUG, confirm=False)

    def sync_to_calibre(self, silent: bool = False, confirm: bool = True):
        """Read all KOReader sidecars on the connected device and update Calibre.

        KOReader always wins: all data is taken from the device.
        """
        debug_print = partial(module_debug_print, 'sync_to_calibre:')
        device = self.get_connected_device()
        if not self.check_device(device):
            return
        if confirm and not self.confirm_sync_target('Sync from KOReader', device):
            return

        sidecar_paths = self.get_paths(device)
        debug_print(f'found {len(sidecar_paths)} sidecar paths')

        class SyncWorker(QThread):
            progress_update = pyqtSignal(int, str)
            finished_signal = pyqtSignal(dict)

            def __init__(self, action, db, paths):
                super().__init__()
                self.action = action
                self.db = db
                self.paths = paths

            def run(self):
                results = []
                num_success = num_fail = num_skip = 0

                for idx, (uuid, sidecar_path) in enumerate(self.paths):
                    if uuid is None:
                        append_results(
                            results, None,
                            'skipped – no Calibre UUID (book may not have been sent via Calibre)',
                            uuid, sidecar_path,
                        )
                        num_skip += 1
                        continue

                    # Resolve title for progress display
                    try:
                        book_id = self.db.lookup_by_uuid(uuid)
                        title = self.db.get_metadata(book_id).get('title') if book_id else 'Unknown'
                    except Exception:
                        title = 'Unknown'

                    self.progress_update.emit(idx + 1, title or 'Unknown')

                    sidecar = self.action.get_sidecar(device, sidecar_path)

                    if sidecar is GetSidecarStatus.PATH_NOT_FOUND:
                        append_results(results, title, 'skipped – no sidecar yet', uuid, sidecar_path)
                        num_skip += 1
                        continue

                    if sidecar is GetSidecarStatus.DECODE_FAILED:
                        append_results(results, title, 'failed – decode error', uuid, sidecar_path)
                        num_fail += 1
                        continue

                    # Build column → value mapping
                    keys_values = {}

                    for config_name, col_meta in COLUMNS.items():
                        target = CONFIG[config_name]
                        if not target:
                            continue

                        value = sidecar
                        for key in col_meta['data_location']:
                            if isinstance(value, dict) and key in value:
                                value = value[key]
                            else:
                                value = None
                                break

                        if value is None:
                            continue

                        if 'transform' in col_meta:
                            try:
                                value = col_meta['transform'](value)
                            except Exception as exc:
                                debug_print(f'transform failed for {config_name}:', exc)
                                continue

                        keys_values[target] = value

                    op_status, result = self.action.update_metadata(uuid, self.db, keys_values)
                    results.append({
                        **result,
                        'title': title,
                        'book_uuid': uuid,
                        'sidecar_path': sidecar_path,
                    })
                    if op_status == OperationStatus.PASS:
                        num_success += 1
                    elif op_status == OperationStatus.FAIL:
                        num_fail += 1
                    else:
                        num_skip += 1

                self.finished_signal.emit({
                    'results': results,
                    'num_success': num_success,
                    'num_fail': num_fail,
                    'num_skip': num_skip,
                })

        db = self.gui.current_db.new_api
        start = time.perf_counter()
        self._sync_worker = SyncWorker(self, db, sidecar_paths)

        progress_dialog = None
        if not silent and len(sidecar_paths) > 10:
            progress_dialog = ProgressDialog(self.gui, 'Syncing from KOReader…', len(sidecar_paths))
            progress_dialog.show()
            self._sync_worker.progress_update.connect(progress_dialog.setValue)

        def _on_done(res):
            if progress_dialog:
                progress_dialog.close()
            if not silent:
                msg = (
                    f'Books on device: {len(sidecar_paths)}\n'
                    f'Updated: {res["num_success"]}\n'
                    f'Skipped: {res["num_skip"]}\n'
                    f'Failed: {res["num_fail"]}\n'
                    f'Time: {time.perf_counter() - start:.2f}s\n\n'
                    'Skipped or failed? See Menu → FAQ / troubleshooting.'
                )
                icon = 'info' if res['num_fail'] == 0 else ('warn' if res['num_success'] > 0 else 'error')
                SyncResultDialog(self.gui, 'Sync from KOReader', msg, res['results'], icon)

        self._sync_worker.finished_signal.connect(_on_done)
        self._sync_worker.start()

    # -----------------------------------------------------------------------
    # Calibre → KOReader (two-way sync)
    # -----------------------------------------------------------------------

    def sync_to_device(self, silent: bool = False):
        """Push note edits made in Calibre back to the KOReader sidecar.

        Only annotations whose note text differs from what's stored in the
        raw sidecar column are updated. KOReader always wins on conflict:
        if the device sidecar has a newer datetime for an annotation, we
        leave it untouched.
        """
        debug_print = partial(module_debug_print, 'sync_to_device:')

        if not CONFIG['checkbox_enable_two_way_sync'] and not silent:
            warning_dialog(
                self.gui, 'Two-way sync disabled',
                'Step 1: right-click the toolbar button → Configure.\n'
                'Step 2: enable "Two-way sync".\n'
                'Step 3: make sure a "Raw sidecar" column is mapped.\n\n'
                'Then save your note edit and push again.',
                show=True, show_copy_button=False,
            )
            return

        sidecar_col = CONFIG.get('column_sidecar', '')
        if not sidecar_col:
            error_dialog(
                self.gui, 'No sidecar column',
                'Push needs a "Raw sidecar" column. Right-click the toolbar button → '
                'Configure → map a Long text / Plain text column as "Raw sidecar".',
                show=True, show_copy_button=False,
            )
            return

        device = self.get_connected_device()
        if not self.check_device(device):
            return
        if not silent and not self.confirm_sync_target('Push notes to KOReader', device):
            return

        db = self.gui.current_db.new_api
        sidecar_paths = self.get_paths(device)
        results = []
        num_pushed = 0
        num_skip = 0
        num_fail = 0

        for uuid, path in sidecar_paths:
            if uuid is None:
                num_skip += 1
                continue
            try:
                book_id = db.lookup_by_uuid(uuid)
            except Exception:
                book_id = None
            if not book_id:
                num_skip += 1
                continue

            metadata = db.get_metadata(book_id)
            title = metadata.get('title', 'Unknown')
            raw_sidecar = metadata.get(sidecar_col)
            if not raw_sidecar:
                num_skip += 1
                continue

            # Parse Calibre's stored sidecar JSON
            try:
                calibre_sidecar = json.loads(raw_sidecar)
            except Exception:
                debug_print(f'could not parse stored sidecar for {title}')
                num_fail += 1
                continue

            # Read the current device sidecar
            device_sidecar = self.get_sidecar(device, path)
            if isinstance(device_sidecar, GetSidecarStatus):
                # Device has no sidecar yet — push the whole stored one
                if device_sidecar is GetSidecarStatus.PATH_NOT_FOUND:
                    status, detail = self._write_sidecar_to_device(device, path, calibre_sidecar)
                    results.append({'title': title, **detail})
                    if status == 'success':
                        num_pushed += 1
                    else:
                        num_fail += 1
                else:
                    num_fail += 1
                continue

            # Merge: KOReader always wins. Note edits are matched by a stable
            # annotation identity (including datetime), not by table key:
            # Calibre's JSON round trip turns Lua's numeric keys into strings,
            # so key-based matching never found the device annotation.
            merged, pushed_keys = merge_note_edits(calibre_sidecar, device_sidecar)
            if merged is None:
                num_skip += 1
                results.append({'title': title, 'result': 'no note edits to push'})
                continue

            status, detail = self._write_sidecar_to_device(device, path, merged)
            results.append({
                'title': title,
                **detail,
                'pushed_annotations': pushed_keys,
            })
            if status == 'success':
                num_pushed += 1
            else:
                num_fail += 1

        if not silent:
            msg = (
                f'Processed {len(sidecar_paths)} books\n'
                f'Pushed edits to: {num_pushed}\n'
                f'Skipped (no changes): {num_skip}\n'
                f'Failed: {num_fail}'
            )
            icon = 'info' if num_fail == 0 else 'warn'
            SyncResultDialog(self.gui, 'Push edits to KOReader', msg, results, icon)

    def _save_edited_annotations_to_calibre(
        self, book_id: int, edited_annotations: list, sidecar_dict: dict, db
    ):
        """Persist note edits from the viewer dialog back to Calibre's DB."""
        from calibre_plugins.koreader_annotations import format_annotations_as_html  # noqa: PLC0415

        sidecar_col = CONFIG.get('column_sidecar', '')
        ann_col = CONFIG.get('column_annotations', '')
        if not sidecar_col and not ann_col:
            return

        # Apply edits to the original annotations, preserving KOReader's keys
        # and order (the dialog returns a list sorted by datetime).
        updated_sidecar = apply_calibre_note_edits(sidecar_dict, edited_annotations)

        metadata = db.get_metadata(book_id)
        if sidecar_col:
            new_json = json.dumps(
                {k: v for k, v in updated_sidecar.items() if k != 'calculated'},
                indent=2, default=str,
            )
            metadata.set(sidecar_col, new_json)
        if ann_col:
            anns = updated_sidecar.get('annotations') or updated_sidecar.get('bookmarks') or {}
            if isinstance(anns, dict):
                # Keep the original order rather than lexicographic string-key
                # sorting (JSON round trips turn numeric keys into strings).
                anns = list(anns.values())
            metadata.set(ann_col, format_annotations_as_html(anns))
        db.set_metadata(book_id, metadata, set_title=False, set_authors=False)

    # -----------------------------------------------------------------------
    # Push missing sidecars to device
    # -----------------------------------------------------------------------

    def sync_missing_sidecars_to_koreader(self, silent: bool = False):
        """Push stored raw sidecar JSON to any books on device missing a sidecar."""
        debug_print = partial(module_debug_print, 'sync_missing_sidecars_to_koreader:')
        sidecar_col = CONFIG.get('column_sidecar', '')
        if not sidecar_col:
            error_dialog(
                self.gui, 'No sidecar column',
                'Raw sidecar column not mapped — cannot push metadata.',
                show=True,
            )
            return

        device = self.get_connected_device()
        if not self.check_device(device):
            return
        if not silent and not self.confirm_sync_target('Push missing sidecars to KOReader', device):
            return

        db = self.gui.current_db.new_api
        sidecar_paths = self.get_paths(device)
        results = []
        num_success = num_fail = num_skip = num_no_meta = 0

        for uuid, path in sidecar_paths:
            if self.device_path_exists(device, path):
                num_skip += 1
                continue
            try:
                book_id = db.lookup_by_uuid(uuid)
            except Exception:
                book_id = None
            if not book_id:
                num_skip += 1
                continue
            metadata = db.get_metadata(book_id)
            raw = metadata.get(sidecar_col)
            if not raw:
                num_no_meta += 1
                continue
            try:
                sidecar_dict = json.loads(raw)
            except Exception:
                num_fail += 1
                continue
            status, detail = self._write_sidecar_to_device(device, path, sidecar_dict)
            results.append({'book_uuid': uuid, 'sidecar_path': path, **detail})
            if status == 'success':
                num_success += 1
            else:
                num_fail += 1

        if not silent:
            msg = (
                f'Books on device: {len(sidecar_paths)}\n'
                f'Already had sidecar (skipped): {num_skip}\n'
                f'Successfully created: {num_success}\n'
                f'Failed: {num_fail}\n'
                f'No Calibre metadata to push: {num_no_meta}'
            )
            icon = 'info' if num_fail == 0 else 'warn'
            SyncResultDialog(self.gui, 'Push missing sidecars', msg, results, icon)

# ---------------------------------------------------------------------------
# Small helper dialogs
# ---------------------------------------------------------------------------

class ProgressDialog(QDialog):
    def __init__(self, parent, title: str, count: int):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        layout = QVBoxLayout(self)
        self.bar = QProgressBar()
        self.bar.setMinimum(0)
        self.bar.setMaximum(count)
        self.bar.setFormat('%v of %m')
        layout.addWidget(self.bar)
        self.lbl = QLabel('Starting…')
        layout.addWidget(self.lbl)

    def setValue(self, idx: int, title: str):
        self.bar.setValue(idx)
        self.lbl.setText(title)


class SyncResultDialog(QDialog):
    def __init__(self, parent, title: str, msg: str, results: list, icon_type: str = 'info'):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(800, 500)

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        icons = {'info': 'dialog_information', 'warn': 'dialog_warning', 'error': 'dialog_error'}
        icon_name = icons.get(icon_type, 'dialog_information')
        icon = QIcon.ic(f'{icon_name}.png')
        self.setWindowIcon(icon)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(icon.pixmap(48, 48))
        header.addWidget(icon_lbl)
        header.addWidget(QLabel(msg))
        header.addStretch()
        layout.addLayout(header)

        if results:
            area = QScrollArea()
            area.setWidgetResizable(True)
            layout.addWidget(area)
            table = self._build_table(results)
            area.setWidget(table)

        btn_row = QHBoxLayout()
        if results:
            copy_btn = QPushButton('Copy')
            copy_btn.clicked.connect(lambda: (
                QApplication.clipboard().setText(json.dumps(results, indent=2, default=str)),
                copy_btn.setText('Copied!')
            ))
            btn_row.addWidget(copy_btn)
        faq_btn = QPushButton('FAQ')
        faq_btn.clicked.connect(lambda: open_url(QUrl(
            'https://github.com/laila-nabil/koreader-calibre-annotation-plugin#faq-and-common-errors'
        )))
        btn_row.addWidget(faq_btn)
        btn_row.addStretch()
        ok = QPushButton('OK')
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        btn_row.addWidget(ok)
        layout.addLayout(btn_row)

        self.show()

    def _build_table(self, results: list) -> QTableWidget:
        all_keys = {k for r in results for k in r}
        priority = ['title', 'book_uuid', 'result', 'sidecar_path']
        headers = [k for k in priority if k in all_keys]
        headers += sorted(k for k in all_keys if k not in priority)

        table = QTableWidget(len(results), len(headers))
        table.setHorizontalHeaderLabels(headers)
        for row, result in enumerate(results):
            for col, key in enumerate(headers):
                item = QTableWidgetItem(str(result.get(key, '')))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setToolTip(item.text())
                table.setItem(row, col, item)
        table.resizeColumnsToContents()
        return table


class _FormatChooserDialog(QDialog):
    """Tiny dialog to pick export format."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('Choose export format')
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('Export format:'))
        self._combo = QComboBox()
        self._combo.addItems(['JSON', 'Markdown', 'HTML'])
        layout.addWidget(self._combo)
        btns = QHBoxLayout()
        ok = QPushButton('OK')
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        cancel = QPushButton('Cancel')
        cancel.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(ok)
        btns.addWidget(cancel)
        layout.addLayout(btns)

    def chosen_format(self) -> str:
        return self._combo.currentText().lower()
