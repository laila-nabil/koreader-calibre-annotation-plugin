#!/usr/bin/env python3

"""Main InterfaceAction for KOReader Annotations Calibre plugin.

Handles:
- Syncing KOReader sidecar files → Calibre (always, KOReader wins)
- Pushing edited notes from Calibre → KOReader sidecar (two-way)
- Opening the annotation viewer dialog
- Auto-sync on device connection
- ProgressSync server integration
- Export actions
"""

import io
import json
import os
import re
import ssl
import time
from datetime import datetime
from enum import Enum, auto
from functools import partial
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PyQt5.Qt import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QIcon,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QThread,
    QTimer,
    QTime,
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
from calibre_plugins.koreader_annotations.config import (
    CONFIG,
    CUSTOM_COLUMN_DEFAULTS as COLUMNS,
    SUPPORTED_DEVICES,
    UNSUPPORTED_DEVICES,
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
    """Return True for KOReader internal .sdr paths that should be ignored."""
    to_ignore = ['kfmon.sdr', 'koreader.sdr']
    return any(s in path for s in to_ignore)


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
            self.qaction.menu(), 'Sync from ProgressSync', 'Sync from ProgressSync',
            icon='convert.png',
            description='Update reading progress from KOReader ProgressSync server.',
            triggered=self.sync_progress_from_progresssync,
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

        # Auto-sync on device connection
        if CONFIG['checkbox_enable_automatic_sync']:
            device_signals.device_metadata_available.connect(self._on_device_connected)

        # Scheduled ProgressSync
        if CONFIG['checkbox_enable_scheduled_progressync']:
            self._start_scheduled_progress_sync()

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
        open_url(QUrl('https://github.com/kyxap/koreader-calibre-plugin#readme'))

    def show_annotations_dialog(self):
        """Open the annotation viewer for the currently selected book."""
        from calibre_plugins.koreader_annotations.annotations_dialog import AnnotationsDialog  # noqa: PLC0415

        db = self.gui.current_db.new_api
        rows = self.gui.library_view.selectionModel().selectedRows()
        if not rows:
            error_dialog(self.gui, 'No book selected', 'Please select a book first.', show=True)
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
                'Please map the "Raw sidecar" column in the plugin settings first.',
                show=True,
            )
            return

        raw_sidecar = metadata.get(sidecar_col)
        if not raw_sidecar:
            error_dialog(
                self.gui,
                'No annotation data',
                f'No KOReader sidecar data found for "{title}".\n'
                'Sync from your device first.',
                show=True,
            )
            return

        try:
            sidecar_dict = json.loads(raw_sidecar)
        except (json.JSONDecodeError, TypeError):
            error_dialog(
                self.gui, 'Parse error', 'Could not parse stored sidecar JSON.', show=True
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
            error_dialog(self.gui, 'No book selected', 'Please select one or more books.', show=True)
            return

        sidecar_col = CONFIG.get('column_sidecar', '')
        if not sidecar_col:
            error_dialog(
                self.gui, 'No sidecar column',
                'Please map the "Raw sidecar" column in the plugin settings.', show=True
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
            error_dialog(self.gui, 'Nothing to export', 'No annotation data found in selected books.', show=True)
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
            error_dialog(self.gui, 'Export failed', str(exc), show=True)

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
                'No device is currently connected.', show=True, show_copy_button=False,
            )
            return None

    def check_device(self, device) -> bool:
        if not device:
            return False
        cls = device.__class__.__name__
        if cls in UNSUPPORTED_DEVICES:
            error_dialog(
                self.gui, 'Device not supported',
                f'Devices of type {cls} are not supported by this plugin.',
                show=True, show_copy_button=False,
            )
            return False
        if cls not in SUPPORTED_DEVICES:
            warning_dialog(
                self.gui, 'Device not yet tested',
                f'Device type {cls} has not been tested with this plugin. '
                f'Attempting sync anyway.',
                show=True, show_copy_button=False,
            )
        return True

    def get_paths(self, device) -> list[tuple[str, str]]:
        """Return list of (uuid, sidecar_path) for all books on the device."""
        paths = []
        for book in device.books():
            # Skip hidden folders
            if any(part.startswith('.') for part in book.path.replace('\\\\', '/').split('/')):
                continue
            sidecar_path = re.sub(r'\.([^./\\]+)$', r'.sdr/metadata.\1.lua', book.path)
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

        # Ensure summary exists
        parsed.setdefault('summary', {'status': 'unknown', 'modified': datetime.now().strftime('%Y-%m-%d')})

        is_usb = self.is_usb_device(device)
        for key, task in [
            ('date_synced', lambda: datetime.now().replace(tzinfo=local_tz)),
            ('date_status_changed', lambda: datetime.strptime(
                parsed['summary'].get('modified', datetime.now().strftime('%Y-%m-%d')),
                '%Y-%m-%d'
            ).replace(tzinfo=local_tz)),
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
        read_pct_key = CONFIG['column_percent_read'] or CONFIG['column_percent_read_int']

        # Skip if changes are not newer
        if CONFIG['checkbox_sync_if_more_recent']:
            mod_key = CONFIG['column_date_sidecar_modified']
            cur_mod = metadata.get(mod_key)
            new_mod = keys_values.get(mod_key)
            if cur_mod and new_mod and cur_mod.timestamp() >= new_mod.timestamp():
                return OperationStatus.SKIP, {'result': 'skipped – Calibre data is newer'}

        # Skip if already finished
        if CONFIG['checkbox_no_sync_if_finished']:
            status_key = CONFIG['column_status']
            cur_pct = metadata.get(read_pct_key)
            cur_status = metadata.get(status_key)
            if (cur_pct is not None and cur_pct >= 100) or cur_status == 'complete':
                return OperationStatus.SKIP, {'result': 'skipped – book already finished'}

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
        self.sync_to_calibre(silent=not DEBUG)

    def sync_to_calibre(self, silent: bool = False):
        """Read all KOReader sidecars on the connected device and update Calibre.

        KOReader always wins: all data is taken from the device.
        """
        debug_print = partial(module_debug_print, 'sync_to_calibre:')
        device = self.get_connected_device()
        if not self.check_device(device):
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
                        append_results(results, None, 'skipped – no UUID', uuid, sidecar_path)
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
                    summary = sidecar.get('summary', {})

                    for config_name, col_meta in COLUMNS.items():
                        target = CONFIG[config_name]
                        if not target:
                            continue

                        # Special handling for start/finish dates (write-once)
                        if config_name == 'column_date_book_started':
                            if self.db.get_metadata(book_id).get(target) is None \
                                    and summary.get('status') == 'reading':
                                sidecar['calculated']['date_book_started'] = (
                                    sidecar['calculated'].get('date_status_changed')
                                )
                        if config_name == 'column_date_book_finished':
                            if self.db.get_metadata(book_id).get(target) is None \
                                    and summary.get('status') == 'complete':
                                sidecar['calculated']['date_book_finished'] = (
                                    sidecar['calculated'].get('date_status_changed')
                                )

                        value = sidecar
                        for key in col_meta['data_location']:
                            if isinstance(value, dict) and key in value:
                                value = value[key]
                            else:
                                value = None
                                break

                        # MD5 fallback
                        if config_name == 'column_md5' and value is None:
                            value = sidecar.get('stats', {}).get('md5')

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
                    f'Time: {time.perf_counter() - start:.2f}s'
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
                'Enable "Two-way sync" in plugin settings first.',
                show=True,
            )
            return

        sidecar_col = CONFIG.get('column_sidecar', '')
        if not sidecar_col:
            error_dialog(
                self.gui, 'No sidecar column',
                'Please map the "Raw sidecar" column in plugin settings.', show=True
            )
            return

        device = self.get_connected_device()
        if not self.check_device(device):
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

            # Merge: KOReader always wins.  We only update annotations whose
            # 'notes' field was edited in Calibre AND whose 'datetime' on-device
            # still matches the timestamp we stored (meaning the user hasn't
            # re-annotated that spot on-device since the last sync).
            calibre_anns = calibre_sidecar.get('annotations') or calibre_sidecar.get('bookmarks') or {}
            device_anns = device_sidecar.get('annotations') or {}

            if not isinstance(calibre_anns, dict):
                calibre_anns = {i + 1: a for i, a in enumerate(calibre_anns)}
            if not isinstance(device_anns, dict):
                device_anns = {i + 1: a for i, a in enumerate(device_anns)}

            any_change = False
            for key, cal_ann in calibre_anns.items():
                dev_ann = device_anns.get(key)
                if dev_ann is None:
                    continue
                # KOReader wins if device datetime differs
                if cal_ann.get('datetime') != dev_ann.get('datetime'):
                    continue
                # Push note edit if it differs
                cal_note = cal_ann.get('note') or cal_ann.get('notes', '')
                dev_note = dev_ann.get('note') or dev_ann.get('notes', '')
                if cal_note != dev_note:
                    dev_ann['note'] = cal_note
                    device_anns[key] = dev_ann
                    any_change = True

            if not any_change:
                num_skip += 1
                results.append({'title': title, 'result': 'no note edits to push'})
                continue

            # Update annotations in device sidecar dict and write back
            merged = dict(device_sidecar)
            merged.pop('calculated', None)
            merged['annotations'] = device_anns
            status, detail = self._write_sidecar_to_device(device, path, merged)
            results.append({'title': title, **detail})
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

        # Merge edits back into sidecar dict
        updated_sidecar = dict(sidecar_dict)
        ann_dict = {i + 1: a for i, a in enumerate(edited_annotations)}
        updated_sidecar['annotations'] = ann_dict

        metadata = db.get_metadata(book_id)
        if sidecar_col:
            new_json = json.dumps(
                {k: v for k, v in updated_sidecar.items() if k != 'calculated'},
                indent=2, default=str,
            )
            metadata.set(sidecar_col, new_json)
        if ann_col:
            metadata.set(ann_col, format_annotations_as_html(ann_dict))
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

    # -----------------------------------------------------------------------
    # ProgressSync server
    # -----------------------------------------------------------------------

    def sync_progress_from_progresssync(self, silent: bool = False):
        """Update reading progress from KOReader's cloud ProgressSync server."""
        debug_print = partial(module_debug_print, 'sync_progress_from_progresssync:')

        md5_col = CONFIG.get('column_md5', '')
        if not md5_col:
            error_dialog(self.gui, 'No MD5 column', 'MD5 column not mapped.', show=True)
            return
        if not CONFIG.get('progress_sync_password'):
            error_dialog(self.gui, 'Not logged in', 'Add ProgressSync credentials in settings.', show=True)
            return

        read_key = CONFIG['column_percent_read_int'] or CONFIG['column_percent_read']
        status_key = CONFIG['column_status']
        if not read_key or not status_key:
            error_dialog(
                self.gui, 'Missing columns',
                'Progress and status columns must be mapped.', show=True
            )
            return

        db = self.gui.current_db.new_api
        books = db.search(f'{md5_col}:!"" ')

        ssl_ctx = ssl.create_default_context()
        if CONFIG.get('checkbox_skip_ssl_verification'):
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE

        headers = {
            'x-auth-user': CONFIG['progress_sync_username'],
            'x-auth-key': CONFIG['progress_sync_password'],
            'Accept': 'application/vnd.koreader.v1+json',
            'User-Agent': f'CalibreKOReaderAnnotations/{self.version}',
        }

        results = []
        num_success = num_skip = 0

        for book_id in books:
            metadata = db.get_metadata(book_id)
            md5 = metadata.get(md5_col)
            uuid = metadata.get('uuid')
            title = metadata.get('title')

            if (metadata.get(status_key) not in (None, 'reading')) or \
               (metadata.get(read_key) is not None and metadata.get(read_key) >= 100):
                num_skip += 1
                continue

            try:
                url = f'{CONFIG["progress_sync_url"]}/syncs/progress/{md5}'
                with urlopen(Request(url, headers=headers), timeout=20, context=ssl_ctx) as resp:
                    data = json.loads(resp.read().decode())
                if not data:
                    num_skip += 1
                    continue

                pct = round(data.get('percentage', 0) * 100)
                update = {}
                if read_key:
                    update[read_key] = pct
                if status_key:
                    update[status_key] = 'complete' if pct >= 100 else 'reading'
                loc_key = CONFIG.get('column_last_read_location', '')
                if loc_key:
                    update[loc_key] = data.get('progress', '')

                self.update_metadata(uuid, db, update)
                results.append({'title': title, 'pct': pct})
                num_success += 1

            except (HTTPError, URLError) as exc:
                debug_print(f'ProgressSync failed for {title}:', exc)
                num_skip += 1

        if not silent:
            msg = (
                f'Books with MD5: {len(books)}\n'
                f'Updated: {num_success}\n'
                f'Skipped: {num_skip}'
            )
            SyncResultDialog(
                self.gui, 'ProgressSync complete', msg, results,
                'info' if num_skip == 0 else 'warn',
            )

    def _start_scheduled_progress_sync(self):
        def _task():
            QTimer.singleShot(24 * 3600 * 1000, _task)
            self.sync_progress_from_progresssync(silent=not DEBUG)

        def _start():
            now = QTime.currentTime()
            target = QTime(CONFIG['scheduleSyncHour'], CONFIG['scheduleSyncMinute'])
            diff = now.msecsTo(target)
            if diff < 0:
                diff += 86_400_000
            QTimer.singleShot(diff, _task)

        _start()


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
