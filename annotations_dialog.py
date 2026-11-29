#!/usr/bin/env python3

"""Annotation viewer/editor dialog for KOReader Annotations Calibre plugin."""

import json
import os

from PyQt5.Qt import (
    QDialog,
    QHBoxLayout,
    QVBoxLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QAbstractItemView,
    QTextEdit,
    QSplitter,
    QWidget,
    QComboBox,
    QDesktopServices,
    QFileDialog,
    QMessageBox,
    QApplication,
    QUrl,
    Qt,
    QFont,
    QColor,
    pyqtSignal,
)

from calibre.gui2 import error_dialog, info_dialog, open_url

from calibre_plugins.koreader_annotations.annotation_sync import annotation_items
from calibre_plugins.koreader_annotations.exporter import export_annotations
from calibre_plugins.koreader_annotations.config import CONFIG
from calibre_plugins.koreader_annotations.epub_annotations import annotate_epub


# ---------------------------------------------------------------------------
# Colour mapping for highlight pen colours
# ---------------------------------------------------------------------------

PEN_COLOURS: dict[str, str] = {
    'yellow':  '#FFF176',
    'red':     '#FFCDD2',
    'green':   '#C8E6C9',
    'blue':    '#BBDEFB',
    'purple':  '#E1BEE7',
    'orange':  '#FFE0B2',
}


class AnnotationsDialog(QDialog):
    """Main dialog for viewing, searching, editing, and exporting annotations.

    Usage::

        dlg = AnnotationsDialog(parent_gui, book_id, book_title, annotations, db)
        dlg.exec()
        # Check dlg.edited_annotations for any changes the user made.
    """

    # Emitted when the user saves an edited note; payload is the updated
    # annotation list (same order as input).
    annotations_changed = pyqtSignal(list)

    def __init__(self, parent, book_id: int, book_title: str, annotations, db):
        """
        :param parent: Parent QWidget (Calibre main window).
        :param book_id: Calibre book_id.
        :param book_title: Book title string.
        :param annotations: List or numbered-dict of KOReader annotation dicts.
        :param db: Calibre new_api database object.
        """
        super().__init__(parent)
        self.book_id = book_id
        self.book_title = book_title
        self.db = db

        # Normalise to a plain list
        self.annotations = _normalise(annotations)
        # Map annotation identity → original index. list.index() would map
        # two identical annotations to the same row, editing the wrong one.
        self._ann_index_by_id = {id(ann): i for i, ann in enumerate(self.annotations)}
        # Track which items the user has edited (index → new note text)
        self.pending_edits: dict[int, str] = {}
        # Convenience: were there any edits at all?
        self.edited_annotations = []

        self._build_ui()
        self._populate_table(self.annotations)

    # -----------------------------------------------------------------------
    # UI construction
    # -----------------------------------------------------------------------

    def _build_ui(self):
        self.setWindowTitle(f'Annotations — {self.book_title}')
        self.setMinimumSize(1000, 650)
        self.resize(1100, 720)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # ---- Header --------------------------------------------------------
        header = QHBoxLayout()
        title_label = QLabel(f'<h2>{_esc(self.book_title)}</h2>')
        header.addWidget(title_label)
        header.addStretch()
        count_label = QLabel(f'<b>{len(self.annotations)}</b> annotation(s)')
        self.count_label = count_label
        header.addWidget(count_label)
        root.addLayout(header)

        # ---- Search / filter row -------------------------------------------
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel('Search:'))
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText('Filter by text, note, chapter…')
        self.search_box.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self.search_box)

        filter_row.addWidget(QLabel('Type:'))
        self.type_filter = QComboBox()
        self.type_filter.addItems(['All', 'highlight', 'note', 'bookmark'])
        self.type_filter.currentTextChanged.connect(self._apply_filter)
        filter_row.addWidget(self.type_filter)

        filter_row.addWidget(QLabel('Color:'))
        self.color_filter = QComboBox()
        self.color_filter.addItems(['All'] + sorted(PEN_COLOURS.keys()))
        self.color_filter.currentTextChanged.connect(self._apply_filter)
        filter_row.addWidget(self.color_filter)

        clear_btn = QPushButton('Clear')
        clear_btn.clicked.connect(self._clear_filters)
        filter_row.addWidget(clear_btn)
        root.addLayout(filter_row)

        # ---- Main splitter (table | detail panel) --------------------------
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, stretch=1)

        # Annotation table
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(['#', 'Date', 'Chapter', 'Highlight', 'Note'])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(2, 160)
        self.table.setColumnWidth(4, 200)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.selectionModel().currentRowChanged.connect(self._on_row_changed)
        splitter.addWidget(self.table)

        # Detail / edit panel
        detail_widget = QWidget()
        detail_layout = QVBoxLayout(detail_widget)
        detail_layout.setContentsMargins(8, 0, 0, 0)

        self.detail_chapter = QLabel('')
        self.detail_chapter.setWordWrap(True)
        detail_layout.addWidget(self.detail_chapter)

        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setPlaceholderText('Highlighted text')
        f = QFont()
        f.setItalic(True)
        self.detail_text.setFont(f)
        detail_layout.addWidget(self.detail_text, stretch=2)

        detail_layout.addWidget(QLabel('<b>Your note</b> (editable):'))
        self.note_edit = QTextEdit()
        self.note_edit.setPlaceholderText('Type your note here…')
        self.note_edit.textChanged.connect(self._on_note_changed)
        detail_layout.addWidget(self.note_edit, stretch=1)

        self.save_note_btn = QPushButton('💾  Save note edit')
        self.save_note_btn.setEnabled(False)
        self.save_note_btn.clicked.connect(self._save_note_edit)
        detail_layout.addWidget(self.save_note_btn)

        splitter.addWidget(detail_widget)
        splitter.setSizes([620, 380])

        # ---- Bottom button bar ---------------------------------------------
        btn_row = QHBoxLayout()

        self.epub_btn = QPushButton('📖  View in EPUB')
        self.epub_btn.setToolTip(
            'Create a copy of this EPUB with KOReader highlights and notes visible inline'
        )
        self.epub_btn.clicked.connect(self._view_in_epub)
        btn_row.addWidget(self.epub_btn)

        self.copy_btn = QPushButton('📋  Copy all to clipboard')
        self.copy_btn.clicked.connect(self._copy_all)
        btn_row.addWidget(self.copy_btn)

        self.faq_btn = QPushButton('❓  FAQ')
        self.faq_btn.setToolTip('Open common errors and fixes in the browser')
        self.faq_btn.clicked.connect(self._show_faq)
        btn_row.addWidget(self.faq_btn)

        btn_row.addStretch()

        self.export_format_combo = QComboBox()
        self.export_format_combo.addItems(['JSON', 'Markdown', 'HTML'])
        btn_row.addWidget(self.export_format_combo)

        self.export_btn = QPushButton('📤  Export')
        self.export_btn.clicked.connect(self._export)
        btn_row.addWidget(self.export_btn)

        self.close_btn = QPushButton('Close')
        self.close_btn.setDefault(True)
        self.close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.close_btn)

        root.addLayout(btn_row)

        # State
        self._current_ann_index: int | None = None
        self._note_dirty = False

    # -----------------------------------------------------------------------
    # Table population
    # -----------------------------------------------------------------------

    def _populate_table(self, items: list):
        """Fill the table with the given annotation list."""
        self.table.setRowCount(0)
        self.table.setRowCount(len(items))
        for row, ann in enumerate(items):
            orig_idx = self._ann_index_by_id.get(id(ann), row)
            num_item = QTableWidgetItem(str(row + 1))
            num_item.setData(Qt.ItemDataRole.UserRole, orig_idx)   # store original index for edit tracking
            num_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            dt_item = QTableWidgetItem(ann.get('datetime', ''))
            chapter_item = QTableWidgetItem(ann.get('chapter') or ann.get('title', ''))
            text_item = QTableWidgetItem(ann.get('text', ''))
            note_text = ann.get('note') or ann.get('notes', '')
            # If user has a pending edit, show it
            if orig_idx in self.pending_edits:
                note_text = self.pending_edits[orig_idx]
            note_item = QTableWidgetItem(note_text)

            for item in (num_item, dt_item, chapter_item, text_item, note_item):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            # Colour code by pen colour
            pen = ann.get('pen') or ann.get('color', '')
            bg = PEN_COLOURS.get(str(pen).lower(), '')
            if bg:
                colour = QColor(bg)
                for item in (num_item, dt_item, chapter_item, text_item, note_item):
                    item.setBackground(colour)

            self.table.setItem(row, 0, num_item)
            self.table.setItem(row, 1, dt_item)
            self.table.setItem(row, 2, chapter_item)
            self.table.setItem(row, 3, text_item)
            self.table.setItem(row, 4, note_item)

        self.table.resizeRowsToContents()
        self.count_label.setText(f'<b>{len(items)}</b> annotation(s)')

    # -----------------------------------------------------------------------
    # Row selection → detail panel
    # -----------------------------------------------------------------------

    def _on_row_changed(self, current, _previous):
        if not current.isValid():
            return
        row = current.row()
        orig_idx_item = self.table.item(row, 0)
        if orig_idx_item is None:
            return
        orig_idx = orig_idx_item.data(Qt.ItemDataRole.UserRole)
        self._current_ann_index = orig_idx
        ann = self.annotations[orig_idx]

        chapter = ann.get('chapter') or ann.get('title', '')
        self.detail_chapter.setText(f'<b>Chapter:</b> {_esc(chapter)}')
        self.detail_text.setPlainText(ann.get('text', ''))
        note = self.pending_edits.get(orig_idx, ann.get('note') or ann.get('notes', ''))
        self._note_dirty = False
        self.note_edit.blockSignals(True)
        self.note_edit.setPlainText(note)
        self.note_edit.blockSignals(False)
        self.save_note_btn.setEnabled(False)
        self._note_dirty = False

    def _on_note_changed(self):
        if self._current_ann_index is not None:
            self._note_dirty = True
            self.save_note_btn.setEnabled(True)

    def _save_note_edit(self):
        if self._current_ann_index is None:
            return
        new_note = self.note_edit.toPlainText()
        self.pending_edits[self._current_ann_index] = new_note
        # Refresh table cell
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == self._current_ann_index:
                self.table.item(row, 4).setText(new_note)
                break
        self.save_note_btn.setEnabled(False)
        self._note_dirty = False

    # -----------------------------------------------------------------------
    # Filtering
    # -----------------------------------------------------------------------

    def _apply_filter(self):
        query = self.search_box.text().lower()
        type_f = self.type_filter.currentText()
        color_f = self.color_filter.currentText()

        filtered = []
        for ann in self.annotations:
            if type_f != 'All' and ann.get('type', 'highlight') != type_f:
                continue
            pen = str(ann.get('pen') or ann.get('color', '')).lower()
            if color_f != 'All' and pen != color_f.lower():
                continue
            if query:
                haystack = ' '.join([
                    ann.get('text', ''),
                    ann.get('note') or ann.get('notes', ''),
                    ann.get('chapter') or ann.get('title', ''),
                ]).lower()
                if query not in haystack:
                    continue
            filtered.append(ann)

        self._populate_table(filtered)

    def _clear_filters(self):
        self.search_box.clear()
        self.type_filter.setCurrentIndex(0)
        self.color_filter.setCurrentIndex(0)
        self._populate_table(self.annotations)

    # -----------------------------------------------------------------------
    # Export / clipboard
    # -----------------------------------------------------------------------

    def _show_faq(self):
        open_url(QUrl(
            'https://github.com/laila-nabil/koreader-calibre-annotation-plugin#faq-and-common-errors'
        ))

    def _view_in_epub(self):
        """Save an annotated EPUB copy and open it in the EPUB viewer."""
        try:
            source = self.db.format(self.book_id, 'EPUB', as_path=True)
        except Exception:
            source = None
        if not source or not os.path.exists(source):
            error_dialog(
                self, 'No EPUB format',
                'This book does not have an EPUB format in the current Calibre library.',
                show=True, show_copy_button=False,
            )
            return

        default_dir = CONFIG.get('export_path', '') or os.path.expanduser('~')
        default_name = f'{_safe_filename(self.book_title)} (annotated).epub'
        dest, _chosen_filter = QFileDialog.getSaveFileName(
            self, 'Save annotated EPUB',
            os.path.join(default_dir, default_name),
            'EPUB files (*.epub)',
        )
        if not dest:
            return
        if not dest.lower().endswith('.epub'):
            dest += '.epub'

        try:
            count = annotate_epub(source, self._annotations_with_edits(), dest)
        except Exception as exc:
            error_dialog(
                self, 'Could not create annotated EPUB',
                f'{exc}', show=True, show_copy_button=False,
            )
            return

        if not count:
            info_dialog(
                self, 'No highlights inserted',
                'The annotation text was not found in this EPUB. An untouched copy '
                f'was saved to:\n{dest}',
                show=True, show_copy_button=False,
            )
            return

        info_dialog(
            self, 'Annotated EPUB created',
            f'{count} highlight(s) inserted into:\n{dest}\n\nOpening it now…',
            show=True, show_copy_button=False,
        )
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(dest))
        except Exception:
            pass

    def _copy_all(self):
        lines = []
        for ann in self.annotations:
            dt = ann.get('datetime', '')
            text = ann.get('text', '').strip()
            note = (ann.get('note') or ann.get('notes', '')).strip()
            if dt:
                lines.append(f'[{dt}]')
            if text:
                lines.append(f'> {text}')
            if note:
                lines.append(f'Note: {note}')
            lines.append('')
        QApplication.clipboard().setText('\n'.join(lines))
        info_dialog(self, 'Copied', 'Annotations copied to clipboard.', show=True, show_copy_button=False)

    def _export(self):
        fmt = self.export_format_combo.currentText().lower()
        default_dir = CONFIG.get('export_path', '') or os.path.expanduser('~')
        output_dir = QFileDialog.getExistingDirectory(
            self,
            'Choose export folder',
            default_dir,
        )
        if not output_dir:
            return
        # Merge pending edits into a copy of annotations
        anns_to_export = self._annotations_with_edits()
        try:
            path = export_annotations(self.book_title, anns_to_export, fmt, output_dir)
            info_dialog(
                self,
                'Export successful',
                f'Annotations exported to:\n{path}',
                show=True,
                show_copy_button=False,
            )
        except Exception as exc:
            error_dialog(
                self,
                'Export failed',
                f'Could not export annotations: {exc}',
                show=True,
                show_copy_button=False,
            )

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def _annotations_with_edits(self) -> list:
        """Return a copy of self.annotations with pending note edits applied."""
        result = []
        for idx, ann in enumerate(self.annotations):
            if idx in self.pending_edits:
                ann = dict(ann)
                ann['note'] = self.pending_edits[idx]
            result.append(ann)
        return result

    def get_edited_annotations(self) -> list | None:
        """Return updated annotations list if any edits were made, else None."""
        if not self.pending_edits:
            return None
        return self._annotations_with_edits()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalise(annotations) -> list:
    # annotation_items handles both lists and numbered dicts, including JSON
    # string keys like '10' that lexicographic sorting would misorder.
    return sorted(annotation_items(annotations), key=lambda a: a.get('datetime', ''))


def _esc(s: str) -> str:
    return (
        str(s)
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
        .replace('"', '&quot;')
    )


def _safe_filename(name) -> str:
    invalid = '<>:"/\\|?*'
    cleaned = ''.join('_' if char in invalid else char for char in str(name or '')).strip()
    return cleaned or 'annotations'
