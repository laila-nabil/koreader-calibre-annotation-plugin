#!/usr/bin/env python3

"""Config for KOReader Annotations plugin for Calibre."""

import os
import json
from functools import partial

from PyQt5.Qt import (
    QComboBox,
    QCheckBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QHBoxLayout,
    QVBoxLayout,
    QFormLayout,
    QWidget,
    QFrame,
    Qt,
)
from PyQt5.QtGui import QPixmap

from calibre.constants import numeric_version
from calibre.devices.usbms.driver import debug_print as root_debug_print
from calibre.utils.config import JSONConfig
from calibre.gui2 import show_restart_warning
from calibre_plugins.koreader_annotations import format_annotations_as_html

__license__ = 'GNU GPLv3'
__docformat__ = 'restructuredtext en'

# ---------------------------------------------------------------------------
# Device support
# ---------------------------------------------------------------------------

SUPPORTED_DEVICES = [
    'FOLDER_DEVICE',
    'KINDLE2',
    'KOBO',
    'KOBOTOUCH',
    'KOBOTOUCHEXTENDED',
    'POCKETBOOK622',
    'POCKETBOOK626',
    'POCKETBOOK632',
    'POCKETBOOK_IMPROVED',
    'SMART_DEVICE_APP',   # KOReader wireless
    'TOLINO',
    'USER_DEFINED',
]

UNSUPPORTED_DEVICES = [
    'MTP_DEVICE',
]

try:
    from calibre.gui2.preferences.create_custom_column import CreateNewCustomColumn
    SUPPORTS_CREATE_CUSTOM_COLUMN = True
except ImportError:
    SUPPORTS_CREATE_CUSTOM_COLUMN = False

# ---------------------------------------------------------------------------
# Custom column definitions
# ---------------------------------------------------------------------------
# Each key is a config item name. The value dict describes the Calibre custom
# column to create and where to find the data in the KOReader sidecar.
#
# data_location: list of keys to traverse in the parsed sidecar dict.
#   An empty list [] means "the whole sidecar dict".
# ---------------------------------------------------------------------------

CUSTOM_COLUMN_DEFAULTS = {
    # ---- Annotations -------------------------------------------------------
    'column_annotations': {
        'column_heading': _('KOReader Annotations'),
        'datatype': 'comments',
        'description': _('All highlights, notes, and bookmarks from KOReader (HTML).'),
        'default_lookup_name': '#ko_annotations',
        'config_label': _('Annotations (HTML viewer):'),
        'config_tool_tip': _(
            'Long text column (set "Interpret as" to HTML) '
            'storing all highlights and notes.'
        ),
        'data_source': 'sidecar',
        'data_location': ['annotations'],
        'transform': format_annotations_as_html,
    },

    # ---- Raw sidecar (required for two-way sync) ---------------------------
    'column_sidecar': {
        'column_heading': _('KOReader Raw Sidecar'),
        'datatype': 'comments',
        'description': _(
            'Raw sidecar JSON. Required for pushing edits back to KOReader. '
            'Set "Interpret this column as" to Plain text.'
        ),
        'default_lookup_name': '#ko_sidecar',
        'config_label': _('Raw sidecar (required for two-way sync):'),
        'config_tool_tip': _(
            'Long text column storing the full KOReader sidecar as JSON.\n'
            'Must be set to push annotation edits back to your device.'
        ),
        'data_source': 'sidecar',
        'data_location': [],   # [] = entire sidecar dict
        'transform': (lambda d: json.dumps(
            {k: d[k] for k in d if k != 'calculated'},
            skipkeys=True,
            indent=2,
            default=str,
        )),
    },

    # ---- Sync timestamps ---------------------------------------------------
    'column_date_synced': {
        'first_in_group': 'Sync Metadata',
        'column_heading': _('Date KOReader Synced'),
        'datatype': 'datetime',
        'description': _('Timestamp of the last annotation sync from KOReader.'),
        'default_lookup_name': '#ko_lastsync',
        'config_label': _('Date synced:'),
        'config_tool_tip': _('Date column recording last sync time.'),
        'data_source': 'sidecar',
        'data_location': ['calculated', 'date_synced'],
    },
    'column_date_sidecar_modified': {
        'column_heading': _('Date KOReader Modified'),
        'datatype': 'datetime',
        'description': _('Sidecar file modification time (USB only).'),
        'default_lookup_name': '#ko_lastmod',
        'config_label': _('Date modified (USB only):'),
        'config_tool_tip': _('Date column for sidecar mtime. USB only; always empty over wireless.'),
        'data_source': 'sidecar',
        'data_location': ['calculated', 'date_sidecar_modified'],
    },
}

# ---------------------------------------------------------------------------
# Checkboxes (boolean settings)
# ---------------------------------------------------------------------------

CHECKBOXES = {
    'checkbox_sync_if_more_recent': {
        'config_label': 'Sync only if changes are more recent',
        'config_tool_tip': (
            'Only update Calibre metadata if the sidecar is newer than the '
            'current Calibre data. Requires the "Date Modified" column.'
        ),
    },
    'checkbox_enable_automatic_sync': {
        'config_label': 'Automatic sync on device connection',
        'config_tool_tip': (
            'Automatically sync when a device connects. '
            'Restart Calibre after changing this setting.'
        ),
    },
    'checkbox_enable_two_way_sync': {
        'config_label': 'Enable two-way sync (push note edits back to device)',
        'config_tool_tip': (
            'After syncing from KOReader, push any notes you edited in '
            'Calibre back to the device sidecar. KOReader always wins '
            'on conflict — only your Calibre-side edits are pushed.'
        ),
    },
}

# ---------------------------------------------------------------------------
# Global config object
# ---------------------------------------------------------------------------

CONFIG = JSONConfig(os.path.join('plugins', 'KOReader Annotations.json'))
for _col in CUSTOM_COLUMN_DEFAULTS:
    CONFIG.defaults[_col] = ''
for _chk in CHECKBOXES:
    CONFIG.defaults[_chk] = False

CONFIG.defaults['export_path'] = ''   # Default export directory

if numeric_version >= (5, 5, 0):
    module_debug_print = partial(root_debug_print, ' koreader_annotations:config:', sep='')
else:
    module_debug_print = partial(root_debug_print, 'koreader_annotations:config:')

# ---------------------------------------------------------------------------
# UI helpers
# ---------------------------------------------------------------------------


def create_separator():
    """Return a horizontal QFrame separator."""
    separator = QFrame()
    separator.setFrameShape(QFrame.HLine)
    separator.setFrameShadow(QFrame.Sunken)
    return separator


# ---------------------------------------------------------------------------
# Config widget
# ---------------------------------------------------------------------------

class ConfigWidget(QWidget):
    """Main configuration widget shown in Calibre Preferences → Plugins."""

    def __init__(self, plugin_action):
        QWidget.__init__(self)
        debug_print = partial(module_debug_print, 'ConfigWidget:__init__:')
        debug_print('start')
        self.action = plugin_action
        self.must_restart = False

        layout = QVBoxLayout()
        self.setLayout(layout)

        # Title row
        title_layout = TitleLayout(self, 'images/icon.png', f'Configure {self.action.version}')
        layout.addLayout(title_layout)

        # ---- Custom column mappings ----------------------------------------
        self._get_create_new_custom_column_instance = None
        self.sync_custom_columns = {}
        columns_group_box = QGroupBox(_('Column Mappings:'), self)
        layout.addWidget(columns_group_box)
        col_layout = QVBoxLayout()
        columns_group_box.setLayout(col_layout)
        form_layout = QFormLayout()
        col_layout.addLayout(form_layout)

        for config_name, metadata in CUSTOM_COLUMN_DEFAULTS.items():
            self.sync_custom_columns[config_name] = {
                'current_columns': self.get_custom_columns(
                    metadata['datatype'],
                    metadata.get('is_multiple', (False, False))[1],
                )
            }
            combo = self.create_custom_column_controls(form_layout, config_name)
            metadata['comboBox'] = combo
            combo.populate_combo(self.sync_custom_columns[config_name]['current_columns'], CONFIG[config_name])

        # ---- Sync options --------------------------------------------------
        layout.addWidget(create_separator())
        layout.addWidget(QLabel('<b>Sync Options</b>'))
        layout.addLayout(self.add_checkbox('checkbox_sync_if_more_recent'))
        layout.addLayout(self.add_checkbox('checkbox_enable_automatic_sync'))
        layout.addLayout(self.add_checkbox('checkbox_enable_two_way_sync'))

        # ---- Export path ---------------------------------------------------
        layout.addWidget(create_separator())
        layout.addWidget(QLabel('<b>Export</b>'))
        export_layout = QHBoxLayout()
        export_layout.addWidget(QLabel('Default export folder:'))
        self.export_path_input = QLineEdit(self)
        self.export_path_input.setText(CONFIG.get('export_path', ''))
        self.export_path_input.setPlaceholderText('Leave blank to choose each time')
        export_layout.addWidget(self.export_path_input)
        layout.addLayout(export_layout)

    # -----------------------------------------------------------------------

    def save_settings(self):
        debug_print = partial(module_debug_print, 'ConfigWidget:save_settings:')
        debug_print('old CONFIG = ', CONFIG)

        need_restart = (
            self.must_restart
            or CONFIG['checkbox_enable_automatic_sync'] != (
                CHECKBOXES['checkbox_enable_automatic_sync']['checkbox'].checkState() == Qt.CheckState.Checked
            )
        )

        for config_name, metadata in CUSTOM_COLUMN_DEFAULTS.items():
            CONFIG[config_name] = metadata['comboBox'].get_selected_column()

        for config_name in CHECKBOXES:
            CONFIG[config_name] = CHECKBOXES[config_name]['checkbox'].checkState() == Qt.CheckState.Checked

        CONFIG['export_path'] = self.export_path_input.text().strip()

        debug_print('new CONFIG = ', CONFIG)
        if need_restart and show_restart_warning(
            'Some changes require a Calibre restart to take effect.\nRestart now?'
        ):
            self.action.gui.quit(restart=True)

    def add_checkbox(self, checkbox_key):
        layout = QHBoxLayout()
        meta = CHECKBOXES[checkbox_key]
        checkbox = QCheckBox()
        checkbox.setCheckState(Qt.CheckState.Checked if CONFIG[checkbox_key] else Qt.CheckState.Unchecked)
        label = QLabel(meta['config_label'])
        label.setToolTip(meta['config_tool_tip'])
        label.setBuddy(checkbox)
        label.mousePressEvent = lambda event, cb=checkbox: cb.toggle()
        layout.addWidget(checkbox)
        layout.addWidget(label)
        layout.addStretch()
        CHECKBOXES[checkbox_key]['checkbox'] = checkbox
        return layout

    def create_custom_column_controls(self, form_layout, custom_col_name, min_width=320):
        meta = CUSTOM_COLUMN_DEFAULTS[custom_col_name]
        if fig := meta.get('first_in_group', False):
            form_layout.addRow(create_separator())
            if isinstance(fig, str):
                form_layout.addRow(QLabel(f'<b>{fig}</b>', self))

        label = QLabel(meta['config_label'], self)
        label.setToolTip(meta['config_tool_tip'])
        create_col_cb = (
            partial(self.create_custom_column, custom_col_name)
            if SUPPORTS_CREATE_CUSTOM_COLUMN else None
        )
        avail = self.sync_custom_columns[custom_col_name]['current_columns']
        combo = CustomColumnComboBox(self, avail, create_column_callback=create_col_cb)
        combo.setMinimumWidth(min_width)
        label.setBuddy(combo)
        form_layout.addRow(label, combo)
        self.sync_custom_columns[custom_col_name]['combo_box'] = combo
        return combo

    def create_custom_column(self, lookup_name=None):
        if not lookup_name or lookup_name not in CUSTOM_COLUMN_DEFAULTS:
            return False
        col_meta = CUSTOM_COLUMN_DEFAULTS[lookup_name]
        display_params = {
            'description': col_meta['description'],
            **col_meta.get('additional_params', {}),
        }
        instance = self.get_create_new_custom_column_instance
        if not instance:
            return False
        result = instance.create_column(
            col_meta['default_lookup_name'],
            col_meta['column_heading'],
            col_meta['datatype'],
            col_meta.get('is_multiple', (False, False))[0],
            display=display_params,
            generate_unused_lookup_name=True,
            freeze_lookup_name=False,
        )
        if result and result[0] == CreateNewCustomColumn.Result.COLUMN_ADDED:
            self.sync_custom_columns[lookup_name]['current_columns'][result[1]] = {
                'name': col_meta['column_heading']
            }
            self.sync_custom_columns[lookup_name]['combo_box'].populate_combo(
                self.sync_custom_columns[lookup_name]['current_columns'],
                result[1],
            )
            self.must_restart = True
            return True
        return False

    @property
    def get_create_new_custom_column_instance(self):
        if self._get_create_new_custom_column_instance is None and SUPPORTS_CREATE_CUSTOM_COLUMN:
            self._get_create_new_custom_column_instance = CreateNewCustomColumn(self.action.gui)
        return self._get_create_new_custom_column_instance

    def get_custom_columns(self, datatype, only_is_multiple=False):
        if SUPPORTS_CREATE_CUSTOM_COLUMN:
            custom_columns = self.get_create_new_custom_column_instance.current_columns()
        else:
            custom_columns = self.action.gui.library_view.model().custom_columns
        available = {}
        for key, column in custom_columns.items():
            if column['datatype'] == datatype:
                available[key] = column
        if only_is_multiple:
            available = {k: v for k, v in available.items() if v.get('is_multiple', False) != {}}
        return available


# ---------------------------------------------------------------------------
# Reusable widgets
# ---------------------------------------------------------------------------

class TitleLayout(QHBoxLayout):
    """Icon + title header for the config widget."""

    def __init__(self, parent, icon_path, title):
        QHBoxLayout.__init__(self)
        icon_label = QLabel(parent)
        pixmap = QPixmap()
        pixmap.loadFromData(get_resources(icon_path))  # noqa: F821
        icon_label.setPixmap(pixmap)
        icon_label.setMaximumSize(64, 64)
        icon_label.setScaledContents(True)
        self.addWidget(icon_label)

        title_label = QLabel(f'<h2>{title}</h2>', parent)
        title_label.setContentsMargins(10, 0, 10, 0)
        self.addWidget(title_label)
        self.addStretch()

        readme = QLabel('<a href="#">Readme</a>', parent)
        readme.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        readme.linkActivated.connect(parent.action.show_readme)
        self.addWidget(readme)

        about = QLabel('<a href="#">About</a>', parent)
        about.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        about.linkActivated.connect(parent.action.show_about)
        self.addWidget(about)


class CustomColumnComboBox(QComboBox):
    """Drop-down listing available Calibre custom columns."""

    def __init__(self, parent, custom_columns=None, selected_column='', create_column_callback=None):
        super().__init__(parent)
        if custom_columns is None:
            custom_columns = {}
        self.create_column_callback = create_column_callback
        if create_column_callback is not None:
            self.currentTextChanged.connect(self._on_text_changed)
        self.populate_combo(custom_columns, selected_column)

    def populate_combo(self, custom_columns, selected_column, show_lookup_name=True):
        self.blockSignals(True)
        self.clear()
        self.column_names = []

        if self.create_column_callback is not None:
            self.column_names.append('Create new column')
            self.addItem('Create new column')

        self.column_names.append('do not sync')
        self.addItem('do not sync')
        selected_idx = 1

        for key in sorted(custom_columns.keys()):
            self.column_names.append(key)
            display = (
                '%s (%s)' % (key, custom_columns[key]['name'])
                if show_lookup_name else custom_columns[key]['name']
            )
            self.addItem(display)
            if key == selected_column:
                selected_idx = len(self.column_names) - 1

        self.setCurrentIndex(selected_idx)
        self.current_index = selected_idx
        self.blockSignals(False)

    def get_selected_column(self):
        selected = self.column_names[self.currentIndex()]
        if selected in ('Create new column', 'do not sync'):
            return ''
        return selected

    def _on_text_changed(self, new_text):
        if new_text == 'Create new column':
            if not self.create_column_callback():
                self.setCurrentIndex(self.current_index)
        else:
            self.current_index = self.currentIndex()

    def wheelEvent(self, event):
        event.ignore()
