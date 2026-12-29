r"""MBI–EA Intersection Preview — inspect all Barangays and EAs intersecting an MBI layer
and multi-select which Barangays and EAs are covered.

Not a menu entry of its own (file name starts with "_"): this is the "Preview" tab of the
MBI Coverage Selector (mbi_coverage_selector.py), which loads it and builds the window.

Workflow:
  Step 1  Pick the MBI Layer (optionally tick "Only selected MBI features").
  Step 2  Tick one or more EA Layers, then verify or pick the Barangay and EA columns
          (auto-detected from the EA layers' fields).
  Step 3  Click Preview Intersections to find all intersecting Barangays and EAs.
  Step 4  Multi-select the Barangays and/or EAs to be covered (either grouped by
          MBI → Barangay → EA or by Barangay → EA). Live temporary map layers show the
          MBI cuts ('mbi_ea_preview_clipped') and whole Cut / Uncut EAs ('mbi_ea_whole_preview').
  Step 5  Click Save Output (GPKG + CSV) to export a new GeoPackage (mbi_ea_coverage,
          ea_whole_adjusted, mbi_summary) and CSV without editing the original MBI layer.
"""

import csv
import os
import traceback
from collections import Counter
from datetime import datetime

try:
    from GMD_COProcessing.gmd_processing_tools import _mbi_gsheet
    from GMD_COProcessing.gmd_processing_tools import _mbi_preview_model as _model
except ImportError:
    import _mbi_gsheet
    import _mbi_preview_model as _model

from _mbi_common import (
    MBI_CASE_UUID, MBI_LEVEL, MBI_TYPE, MBI_BARANGAY, MBI_CITY_MUN, MBI_GEOCODE,
    STATUS_FIELD, STATUS_COVERED, STATUS_NOT_COVERED, STATUS_PARTIAL,
    SLIVER_M2, SLIVER_SHARE, COLOUR_PENDING, COLOUR_COVERED, COLOUR_PARTIAL, COLOUR_RELEASED,
    _field_value, _text, _pick_field, _norm_type, _polygonal, _area, _pct,
    LEFT_WIDTH, _Cancelled,
)

DIALOG_NAME = _model.DIALOG_NAME
DIALOG_TITLE = _model.DIALOG_TITLE
DIALOG_SUBTITLE = _model.DIALOG_SUBTITLE
BGY_COLUMN_CANDIDATES = _model.BGY_COLUMN_CANDIDATES
EA_COLUMN_CANDIDATES = _model.EA_COLUMN_CANDIDATES
EA_GEOCODE_CANDIDATES = _model.EA_GEOCODE_CANDIDATES
PROV_CODE_CANDIDATES = _model.PROV_CODE_CANDIDATES
REGION_COLUMN_CANDIDATES = _model.REGION_COLUMN_CANDIDATES
PROVINCE_COLUMN_CANDIDATES = _model.PROVINCE_COLUMN_CANDIDATES
CITY_MUN_COLUMN_CANDIDATES = _model.CITY_MUN_COLUMN_CANDIDATES
ASSIGNED_BGY_FIELD = _model.ASSIGNED_BGY_FIELD
ASSIGNED_EA_FIELD = _model.ASSIGNED_EA_FIELD
CLIPPED_LAYER_NAME = _model.CLIPPED_LAYER_NAME
WHOLE_EA_LAYER_NAME = _model.WHOLE_EA_LAYER_NAME
EA_STATUS_UNCUT_COV = _model.EA_STATUS_UNCUT_COV
EA_STATUS_CUT_COV = _model.EA_STATUS_CUT_COV
EA_STATUS_CUT_REL = _model.EA_STATUS_CUT_REL
EA_STATUS_PENDING = _model.EA_STATUS_PENDING
STATUS_PENDING = _model.STATUS_PENDING
COVERED_COLOR = _model.COVERED_COLOR
UNCOVERED_COLOR = _model.UNCOVERED_COLOR
SELECTED_COLOR = _model.SELECTED_COLOR
PENDING_COLOR = _model.PENDING_COLOR
PREVIEW_SLIVER_SHARE = _model.PREVIEW_SLIVER_SHARE
NO_DATA = _model.NO_DATA
REMARKS_PRESETS = _model.REMARKS_PRESETS
DRAFT_EXTENSION = _model.DRAFT_EXTENSION
IntersectionHit = _model.IntersectionHit
MBIEntry = _model.MBIEntry
EditHistory = _model.EditHistory
_area_text = _model._area_text


def make_panel_class():
    from qgis.PyQt import QtWidgets
    from qgis.PyQt.QtCore import QEvent, QSettings, QTimer, Qt, QVariant, pyqtSignal
    from qgis.PyQt.QtGui import QBrush, QColor, QIcon, QKeySequence, QPainter, QPixmap
    from qgis.core import (
        QgsApplication,
        QgsCategorizedSymbolRenderer,
        QgsCoordinateTransform,
        QgsDistanceArea,
        QgsFeature,
        QgsFeatureRequest,
        QgsField,
        QgsFillSymbol,
        QgsGeometry,
        QgsMapLayerProxyModel,
        QgsProject,
        QgsRendererCategory,
        QgsSpatialIndex,
        QgsVectorFileWriter,
        QgsVectorLayer,
        QgsWkbTypes,
    )
    from qgis.gui import QgsFileWidget, QgsMapCanvas, QgsMapLayerComboBox, QgsMapToolPan, QgsRubberBand

    COL_ITEM, COL_BGY, COL_EA, COL_STATUS, COL_REMARKS = range(5)
    TREE_COLS = ["MBI / Barangay / EA", "Barangay", "EA", "Coverage", "Remarks"]

    ROLE_KIND = Qt.UserRole + 1     # 'mbi' | 'bgy' | 'ea' | 'hit'
    ROLE_HIDS = Qt.UserRole + 2     # tuple of hit_id(s) represented by this row
    ROLE_ORDER = Qt.UserRole + 3
    ROLE_SEARCH = Qt.UserRole + 4

    DARK_TEXT = QBrush(QColor("#111111"))
    ROW_EXTRA_HEIGHT = 8
    polygon_filter = QgsMapLayerProxyModel.PolygonLayer

    def button(text, height=None, role=None, icon=None):
        btn = QtWidgets.QPushButton(text)
        if role:
            btn.setProperty("role", role)
        if icon:
            btn.setProperty("lucide", icon)
        if height:
            btn.setProperty("h", height)
        return btn

    def group(title):
        box = QtWidgets.QGroupBox(title)
        lay = QtWidgets.QVBoxLayout(box)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        return box, lay

    def repolish(widget):
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def color_swatch(qcolor, hatched=False):
        """Small 12x12 color swatch icon for MBI / EA rows in the preview tree."""
        pm = QPixmap(12, 12)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        brush = QBrush(qcolor, Qt.BDiagPattern if hatched else Qt.SolidPattern)
        p.setBrush(brush)
        p.setPen(qcolor.darker(145))
        p.drawRoundedRect(1, 1, 10, 10, 2, 2)
        p.end()
        return QIcon(pm)

    def note_icon(filled=False):
        """Clean 14x14 speech-bubble / note icon for the Remarks column."""
        from qgis.PyQt.QtCore import QPointF
        from qgis.PyQt.QtGui import QPen, QPolygonF
        pm = QPixmap(14, 14)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        stroke = QColor("#1f5fbf") if filled else QColor("#6b7280")
        fill = QColor("#e7f0fd") if filled else QColor("#ffffff")
        p.setPen(QPen(stroke, 1.3))
        p.setBrush(fill)
        p.drawRoundedRect(1, 1, 12, 9, 2.5, 2.5)
        # Small speech tail at bottom-left
        tail = QPolygonF([QPointF(3.5, 10.0), QPointF(2.5, 13.0), QPointF(6.5, 10.0)])
        p.drawPolygon(tail)
        # Note lines inside
        p.setPen(QPen(stroke, 1.1))
        p.drawLine(4, 4, 10, 4)
        p.drawLine(4, 7, 8, 7)
        p.end()
        return QIcon(pm)

    def layer_combo(filters):
        combo = QgsMapLayerComboBox()
        combo.setFilters(filters)
        combo.setAllowEmptyLayer(True)
        combo.setLayer(None)
        combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(12)
        return combo

    class RowSpacingDelegate(QtWidgets.QStyledItemDelegate):
        def sizeHint(self, option, index):
            size = super().sizeHint(option, index)
            size.setHeight(size.height() + ROW_EXTRA_HEIGHT)
            return size

    class LayerCheckDelegate(QtWidgets.QStyledItemDelegate):
        """Clicking anywhere on a layer row toggles its checkbox."""

        def editorEvent(self, event, model, option, index):
            if not (index.flags() & Qt.ItemIsUserCheckable) or not (index.flags() & Qt.ItemIsEnabled):
                return False
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                cur = index.data(Qt.CheckStateRole)
                model.setData(index, Qt.Unchecked if cur == Qt.Checked else Qt.Checked,
                              Qt.CheckStateRole)
                return True
            return False

    class PreviewTreeItem(QtWidgets.QTreeWidgetItem):
        """Case-insensitive sorting for tree columns."""

        def __lt__(self, other):
            tree = self.treeWidget()
            col = tree.sortColumn() if tree is not None else COL_ITEM
            a = str(self.text(col) or "").lower()
            b = str(other.text(col) or "").lower()
            return a < b

    class PreviewTreeWidget(QtWidgets.QTreeWidget):
        """Tree widget where pressing Space cleanly toggles coverage on all selected row(s)."""

        def __init__(self, on_space, parent=None):
            super().__init__(parent)
            self._on_space = on_space

        def keyPressEvent(self, event):
            if event.key() == Qt.Key_Space and not event.isAutoRepeat():
                if self._on_space():
                    event.accept()
                    return
            super().keyPressEvent(event)

    class PreviewPanel(QtWidgets.QWidget):
        """Preview tab page of the MBI Coverage Selector window."""

        _gsheet_sync_done = pyqtSignal(int, int, str)

        def __init__(self, iface, parent=None):
            super().__init__(parent)
            self.setObjectName(DIALOG_NAME)
            self.iface = iface

            self.mbi_layer_id = None
            self.mbi_fields = None    # QgsFields snapshot from loaded MBI layer
            self.mbi_entries = {}     # mbi_fid -> MBIEntry
            self.hits = {}            # hit_id -> IntersectionHit
            self.mbi_order = {}       # mbi_key -> [hit_id, ...] in the order ticked
            self.mbi_rem = {}         # mbi_key -> (rem_geom, rem_area, covered_share)
            self.mbi_remarks = {}     # mbi_key -> str (per-MBI remark, recorded on all EAs of that MBI)
            self._saved_order = {}    # snapshot of mbi_order last saved to a new GPKG
            self._saved_remarks = {}  # snapshot of mbi_remarks last saved to a new GPKG
            self._history = EditHistory()
            self._last_saved_path = ""
            self._last_submitted_path = ""
            self._filename_user_edited = False
            self._temp_layer_id = None
            self._whole_ea_layer_id = None
            self._embed_bands = {}
            self._embed_cuts_layer = None
            self._embed_whole_layer = None
            self._embed_zoomed = False
            self.mbi_colors = {}      # mbi_key -> QColor (unique per MBI while uncovered)
            self.ea_colors = {}       # ea_uid  -> QColor (matching EA style / palette)
            self.da = None
            self._bands = {}
            self.running = False
            self.cancel_requested = False
            self._painting = False
            self._inputs_ok = False
            self.is_dark = self.palette().color(self.palette().Window).lightness() < 128

            root = QtWidgets.QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.addWidget(self._build_ui(), 1)

            prj = QgsProject.instance()
            prj.layersAdded.connect(self.refresh_ea_list)
            prj.layersRemoved.connect(self.refresh_ea_list)
            self.mbi_combo.layerChanged.connect(self.refresh_ea_list)
            self.mbi_combo.layerChanged.connect(self.validate_inputs)
            self.bgy_col_combo.currentIndexChanged.connect(self.validate_inputs)
            self.ea_col_combo.currentIndexChanged.connect(self.validate_inputs)

            self._gsheet_sync_done.connect(self._on_gsheet_sync_done)
            self._gsheet_timer = QTimer(self)
            self._gsheet_timer.setInterval(30_000)  # auto-retry pending uploads every 30s
            self._gsheet_timer.timeout.connect(self._flush_pending_gsheet_async)
            self._gsheet_timer.start()
            self._update_pending_gsheet_ui()
            QTimer.singleShot(2_000, self._flush_pending_gsheet_async)

            self.refresh_ea_list()
            self.apply_theme()
            self.update_summary()

        # ──────────────── construction ────────────────
        def _build_ui(self):
            tab = QtWidgets.QWidget()
            root = QtWidgets.QHBoxLayout(tab)
            root.setContentsMargins(8, 8, 8, 8)
            root.setSpacing(12)

            # ── LEFT: MBI & EA parameters (resizable inside the main splitter) ──
            left = QtWidgets.QWidget()
            left.setMinimumWidth(220)
            ll = QtWidgets.QVBoxLayout(left)
            ll.setContentsMargins(0, 0, 0, 0)
            ll.setSpacing(6)

            box, lay = group("MBI Layer")
            self.mbi_combo = layer_combo(polygon_filter)
            self.mbi_combo.setToolTip("Choose the MBI layer you want to review.")
            lay.addWidget(self.mbi_combo)
            self.mbi_hint = self._hint()
            lay.addWidget(self.mbi_hint)
            self.selected_only = QtWidgets.QCheckBox("Only selected MBIs on the map")
            self.selected_only.setToolTip("Review only the MBI areas currently highlighted on the map.")
            lay.addWidget(self.selected_only)
            ll.addWidget(box)

            box, lay = group("EA Layer(s) && Columns")
            sel_row = QtWidgets.QHBoxLayout()
            self.btn_all = button("Select All", 28)
            self.btn_all.clicked.connect(lambda: self._check_all_ea(True))
            self.btn_none = button("Clear", 28)
            self.btn_none.clicked.connect(lambda: self._check_all_ea(False))
            sel_row.addWidget(self.btn_all)
            sel_row.addWidget(self.btn_none)
            lay.addLayout(sel_row)

            self.ea_list = QtWidgets.QListWidget()
            self.ea_list.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
            self.ea_list.setAlternatingRowColors(True)
            self.ea_list.setToolTip("Click a layer to check/uncheck it. Tick every EA layer to inspect.")
            self.ea_list.setItemDelegate(LayerCheckDelegate(self.ea_list))
            self.ea_list.itemChanged.connect(self._on_ea_layers_changed)
            lay.addWidget(self.ea_list, 1)

            self.layer_count_label = self._hint("Selected layers: 0 / 0")
            lay.addWidget(self.layer_count_label)

            form = QtWidgets.QFormLayout()
            form.setContentsMargins(0, 4, 0, 0)
            form.setSpacing(6)
            self.bgy_col_combo = QtWidgets.QComboBox()
            self.bgy_col_combo.setToolTip(
                "Column in the EA layer(s) containing the Barangay name or code.")
            self.ea_col_combo = QtWidgets.QComboBox()
            self.ea_col_combo.setToolTip(
                "Column in the EA layer(s) containing the EA code or name.")
            form.addRow("Barangay column:", self.bgy_col_combo)
            form.addRow("EA column:", self.ea_col_combo)
            lay.addLayout(form)

            self.ea_hint = self._hint()
            lay.addWidget(self.ea_hint)
            ll.addWidget(box, 1)

            self.load_btn = button("Load Preview", role="primary", icon="play")
            self.load_btn.setToolTip(
                "List every Barangay and EA that overlaps the chosen MBI layer.")
            self.load_btn.clicked.connect(self.load_preview)
            ll.addWidget(self.load_btn)

            r1 = QtWidgets.QHBoxLayout()
            self.cancel_btn = button("Cancel", role="danger", icon="x")
            self.cancel_btn.clicked.connect(self.request_cancel)
            self.clear_btn = button("Clear")
            self.clear_btn.setToolTip("Clear the preview tree and log.")
            self.clear_btn.clicked.connect(self.clear_all)
            r1.addWidget(self.cancel_btn)
            r1.addWidget(self.clear_btn)
            ll.addLayout(r1)

            self.progress = QtWidgets.QProgressBar()
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.progress.setTextVisible(False)
            self.progress.setFixedHeight(4)
            ll.addWidget(self.progress)

            # ── RIGHT: preview tree, actions, log ──
            right = QtWidgets.QWidget()
            rl = QtWidgets.QVBoxLayout(right)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(6)

            self.summary = QtWidgets.QLabel(NO_DATA)
            self.summary.setWordWrap(True)
            rl.addWidget(self.summary)

            filters = QtWidgets.QHBoxLayout()
            self.search_edit = QtWidgets.QLineEdit()
            self.search_edit.setPlaceholderText("Search by MBI ID, Barangay, or EA…")
            self.search_edit.setClearButtonEnabled(True)
            self.search_edit.textChanged.connect(self.apply_filter)
            filters.addWidget(self.search_edit, 1)

            self.view_combo = QtWidgets.QComboBox()
            self.view_combo.addItem("By MBI → Barangay → EA", "mbi")
            self.view_combo.addItem("By MBI → City/Mun → Barangay → EA", "mbi_citymun")
            self.view_combo.addItem("By MBI → Province → City/Mun → Barangay → EA", "mbi_province")
            self.view_combo.addItem("By MBI → Region → Province → City/Mun → Barangay → EA", "mbi_region")
            self.view_combo.setToolTip("Switch how intersecting Regions, Provinces, City/Muns, Barangays and EAs are grouped.")
            self.view_combo.currentIndexChanged.connect(self.rebuild_tree)
            filters.addWidget(self.view_combo)

            self.show_combo = QtWidgets.QComboBox()
            self.show_combo.addItem("All", "all")
            self.show_combo.addItem("Needs EA or Remarks", "unresolved")
            self.show_combo.addItem("Partially Covered", "partial")
            self.show_combo.addItem("Covered", "covered")
            self.show_combo.addItem("With Remarks", "remarks")
            self.show_combo.addItem("Multiple Barangays", "multi_bgy")
            self.show_combo.currentIndexChanged.connect(self.apply_filter)
            filters.addWidget(self.show_combo)

            self.level_combo = QtWidgets.QComboBox()
            self.level_combo.addItem("All Levels", "")
            self.level_combo.setToolTip("Filter MBIs by mbi_level (e.g. Inter-Barangay, Inter-Municipal).")
            self.level_combo.currentIndexChanged.connect(self.apply_filter)
            filters.addWidget(self.level_combo)

            self.next_unresolved_btn = QtWidgets.QToolButton()
            self.next_unresolved_btn.setText("Next")
            self.next_unresolved_btn.setToolTip("Jump to next unresolved MBI (F3 / Shift+F3 for previous)")
            self.next_unresolved_btn.clicked.connect(lambda: self.jump_next_unresolved(reverse=False))
            filters.addWidget(self.next_unresolved_btn)

            self.undo_btn = QtWidgets.QToolButton()
            self.undo_btn.setIcon(QgsApplication.getThemeIcon("/mActionUndo.svg"))
            self.undo_btn.setToolTip("Undo last selection or remark change (Ctrl+Z)")
            self.undo_btn.clicked.connect(self.undo)
            filters.addWidget(self.undo_btn)

            self.redo_btn = QtWidgets.QToolButton()
            self.redo_btn.setIcon(QgsApplication.getThemeIcon("/mActionRedo.svg"))
            self.redo_btn.setToolTip("Redo last undone change (Ctrl+Y)")
            self.redo_btn.clicked.connect(self.redo)
            filters.addWidget(self.redo_btn)

            for icon, tip, slot in (
                ("/mActionExpandTree.svg", "Expand all", lambda: self.tree.expandAll()),
                ("/mActionCollapseTree.svg", "Collapse all", lambda: self.tree.collapseAll()),
            ):
                tb = QtWidgets.QToolButton()
                tb.setIcon(QgsApplication.getThemeIcon(icon))
                tb.setToolTip(tip)
                tb.clicked.connect(slot)
                filters.addWidget(tb)

            self.zoom_btn = QtWidgets.QToolButton()
            self.zoom_btn.setIcon(QgsApplication.getThemeIcon("/mActionZoomToSelected.svg"))
            self.zoom_btn.setToolTip("Zoom to selected rows on the map")
            self.zoom_btn.clicked.connect(self.zoom_to_selection)
            filters.addWidget(self.zoom_btn)

            self.map_view_btn = button("Map View", height=28, icon="map")
            self.map_view_btn.setCheckable(True)
            self.map_view_btn.setToolTip(
                "Show or hide the embedded Map View displaying the cut area for the checked EA(s).")
            self.map_view_btn.toggled.connect(self.toggle_map_view)
            filters.addWidget(self.map_view_btn)
            rl.addLayout(filters)

            self.tree = PreviewTreeWidget(self.toggle_selected_items)
            self.tree.setColumnCount(len(TREE_COLS))
            self.tree.setHeaderLabels(TREE_COLS)
            self.tree.setAlternatingRowColors(True)
            self.tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
            self.tree.setUniformRowHeights(True)
            self.tree.setIndentation(18)
            self.tree.setItemDelegate(RowSpacingDelegate(self.tree))
            head_view = self.tree.header()
            head_view.setStretchLastSection(True)
            head_view.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
            head_view.setMinimumSectionSize(60)
            self.tree.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
            self.tree.setSortingEnabled(True)
            self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
            self.tree.customContextMenuRequested.connect(self.show_context_menu)
            self.tree.itemChanged.connect(self.on_item_changed)
            self.tree.itemClicked.connect(self.on_item_clicked)
            self.tree.itemDoubleClicked.connect(self.on_double_click)
            self.tree.itemSelectionChanged.connect(self.on_selection_changed)
            self._copy_shortcut = QtWidgets.QShortcut(QKeySequence.Copy, self.tree)
            self._copy_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            self._copy_shortcut.activated.connect(self.copy_selected_uuids)
            self._undo_shortcut = QtWidgets.QShortcut(QKeySequence.Undo, self)
            self._undo_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            self._undo_shortcut.activated.connect(self.undo)
            self._redo_shortcut = QtWidgets.QShortcut(QKeySequence.Redo, self)
            self._redo_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            self._redo_shortcut.activated.connect(self.redo)
            self._redo_shortcut_y = QtWidgets.QShortcut(QKeySequence("Ctrl+Y"), self)
            self._redo_shortcut_y.setContext(Qt.WidgetWithChildrenShortcut)
            self._redo_shortcut_y.activated.connect(self.redo)
            self._next_unres_shortcut = QtWidgets.QShortcut(QKeySequence("F3"), self)
            self._next_unres_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            self._next_unres_shortcut.activated.connect(lambda: self.jump_next_unresolved(reverse=False))
            self._prev_unres_shortcut = QtWidgets.QShortcut(QKeySequence("Shift+F3"), self)
            self._prev_unres_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            self._prev_unres_shortcut.activated.connect(lambda: self.jump_next_unresolved(reverse=True))
            rl.addWidget(self.tree, 1)

            swatch = '<span style="background-color:{}; border:1px solid #999;">&nbsp;&nbsp;&nbsp;</span> {}'
            self.legend = QtWidgets.QLabel(
                " &nbsp;&nbsp;".join([
                    swatch.format(COLOUR_COVERED, "✔ Covered"),
                    swatch.format(COLOUR_PARTIAL, "Partly covered"),
                    swatch.format(COLOUR_PENDING, "Needs EA or Remarks"),
                ])
                + " &nbsp;&nbsp;·&nbsp; Click the note icon in Remarks to add a reason"
            )
            self.legend.setWordWrap(True)
            rl.addWidget(self.legend)

            # ── Coverage actions card ──
            self.action_card = QtWidgets.QFrame()
            self.action_card.setObjectName("card")
            gf = QtWidgets.QVBoxLayout(self.action_card)
            gf.setContentsMargins(12, 12, 12, 12)
            gf.setSpacing(8)

            erow = QtWidgets.QHBoxLayout()
            erow.addWidget(QtWidgets.QLabel("Save folder:"))
            self.folder_widget = QgsFileWidget()
            self.folder_widget.setStorageMode(QgsFileWidget.GetDirectory)
            self.folder_widget.setToolTip("Folder where Save Results creates the new map file and spreadsheet.")
            self.folder_widget.fileChanged.connect(self.validate_inputs)
            erow.addWidget(self.folder_widget, 1)
            gf.addLayout(erow)

            fnrow = QtWidgets.QHBoxLayout()
            fnrow.addWidget(QtWidgets.QLabel("File name:"))
            self.filename_edit = QtWidgets.QLineEdit()
            self.filename_edit.setPlaceholderText("e.g. 011_mbi (auto-suggested, editable)")
            self.filename_edit.setToolTip(
                "Suggested file name based on prov_code or the first 3 digits of the geocode + '_mbi'.\n"
                "You can edit this name before saving ('.gpkg' and '.csv' are added automatically).")
            self.filename_edit.textEdited.connect(self._on_filename_edited)
            fnrow.addWidget(self.filename_edit, 1)
            fnrow.addWidget(QtWidgets.QLabel("Submitted by:"))
            self.submitted_by_edit = QtWidgets.QLineEdit()
            saved_submitter = QSettings().value("GMD_COProcessing/mbi_submitted_by", "", type=str) or ""
            self.submitted_by_edit.setText(saved_submitter or _mbi_gsheet.default_submitted_by())
            self.submitted_by_edit.setPlaceholderText("Mapper / PSO name")
            self.submitted_by_edit.setMaximumWidth(180)
            self.submitted_by_edit.setToolTip(
                "Name recorded in the 'submitted_by' column when submitting to Google Sheets.")
            self.submitted_by_edit.editingFinished.connect(self._save_submitted_by_pref)
            fnrow.addWidget(self.submitted_by_edit)
            gf.addLayout(fnrow)

            trow = QtWidgets.QHBoxLayout()
            self.live_temp_check = QtWidgets.QCheckBox("Show live preview on main map:")
            self.live_temp_check.setChecked(True)
            self.live_temp_check.setToolTip(
                "Show temporary preview layers on the main QGIS map as you work.\n"
                "Your original layers are never changed.")
            self.live_temp_check.toggled.connect(self._on_live_temp_toggled)
            trow.addWidget(self.live_temp_check)
            self.map_view_combo = QtWidgets.QComboBox()
            self.map_view_combo.addItem("MBI Areas + EA Boundaries", "both")
            self.map_view_combo.addItem("EA Boundaries only", "whole_ea")
            self.map_view_combo.addItem("MBI Areas only", "cuts")
            self.map_view_combo.setToolTip(
                "Choose what to show on the main map while reviewing:\n"
                "• MBI Areas: covered (green), not covered (red), and pending (purple) areas\n"
                "• EA Boundaries: updated EA outlines")
            self.map_view_combo.currentIndexChanged.connect(self._on_map_view_changed)
            trow.addWidget(self.map_view_combo, 1)
            gf.addLayout(trow)

            gsrow = QtWidgets.QHBoxLayout()
            self.gsheet_pending_label = QtWidgets.QLabel("")
            self.gsheet_pending_label.setStyleSheet("color: #b45309; font-weight: 600;")
            self.gsheet_pending_label.setVisible(False)
            gsrow.addWidget(self.gsheet_pending_label, 1)
            self.gsheet_retry_btn = QtWidgets.QPushButton("Send Pending")
            self.gsheet_retry_btn.setFixedHeight(22)
            self.gsheet_retry_btn.setToolTip("Retry sending queued offline rows to Google Sheets now.")
            self.gsheet_retry_btn.clicked.connect(lambda: self._flush_pending_gsheet_async(manual=True))
            self.gsheet_retry_btn.setVisible(False)
            gsrow.addWidget(self.gsheet_retry_btn)
            gf.addLayout(gsrow)

            drow = QtWidgets.QHBoxLayout()
            self.save_draft_btn = button("Save Draft", icon="file-down")
            self.save_draft_btn.setToolTip(
                "Save your in-progress selections and remarks to a draft file (.mbi_draft.json)\n"
                "even if some MBIs are still unresolved, so you can resume later.")
            self.save_draft_btn.clicked.connect(self.save_draft)
            self.load_draft_btn = button("Resume Draft", icon="folder-open")
            self.load_draft_btn.setToolTip(
                "Load a saved .mbi_draft.json file to restore previous EA selections and remarks.")
            self.load_draft_btn.clicked.connect(self.load_draft)
            self.reset_btn = button("Clear Selections", icon="rotate-ccw")
            self.reset_btn.setToolTip("Clear all EA selections and Remarks in the list.")
            self.reset_btn.clicked.connect(self.clear_choices)
            drow.addWidget(self.save_draft_btn, 1)
            drow.addWidget(self.load_draft_btn, 1)
            drow.addWidget(self.reset_btn)
            gf.addLayout(drow)

            arow = QtWidgets.QHBoxLayout()
            self.save_btn = button("Save Results", role="primary", icon="save")
            self.save_btn.setToolTip(
                "Save your work locally to a new GeoPackage (.gpkg) and CSV\n"
                "without changing your original layers.\n"
                "Available once every MBI has a covering EA or Remarks.")
            self.save_btn.clicked.connect(self.save_output_files)
            self.submit_btn = button("Submit to Google Sheets", icon="arrow-up-from-line")
            self.submit_btn.setToolTip(
                "Send your saved GeoPackage rows to Google Sheets ('Responses').\n"
                "Uses your latest saved file automatically, or lets you pick a saved .gpkg file.")
            self.submit_btn.clicked.connect(self.submit_to_google_sheets)

            arow.addWidget(self.save_btn, 1)
            arow.addWidget(self.submit_btn, 1)
            gf.addLayout(arow)

            self.draft_hint = self._hint(
                "Your changes are temporary (original layers are never changed). Pick a covering EA or add Remarks for each MBI to save.")
            gf.addWidget(self.draft_hint)

            rl.addWidget(self.action_card)

            log_label = QtWidgets.QLabel("Log")
            log_label.setProperty("kind", "caption")
            rl.addWidget(log_label)
            self.log_box = QtWidgets.QPlainTextEdit()
            self.log_box.setReadOnly(True)
            self.log_box.setFixedHeight(125)
            rl.addWidget(self.log_box)

            # ── Embedded Map View side pane (collapsible via 'Map View' button) ──
            self.map_pane = QtWidgets.QFrame()
            self.map_pane.setObjectName("card")
            self.map_pane.setMinimumWidth(360)
            ml = QtWidgets.QVBoxLayout(self.map_pane)
            ml.setContentsMargins(10, 10, 10, 10)
            ml.setSpacing(6)

            mhead = QtWidgets.QHBoxLayout()
            mhead.setSpacing(6)
            mtitle = QtWidgets.QLabel("<b>Map View</b>")
            mhead.addWidget(mtitle)
            mhead.addStretch()
            self.embed_reset_btn = button("Reset Zoom", height=28, icon="search")
            self.embed_reset_btn.setToolTip("Zoom the Map View to fit the loaded MBI / cut areas.")
            self.embed_reset_btn.clicked.connect(self.reset_embed_zoom)
            mhead.addWidget(self.embed_reset_btn)
            self.embed_close_btn = button("Close", height=28)
            self.embed_close_btn.clicked.connect(lambda: self.map_view_btn.setChecked(False))
            mhead.addWidget(self.embed_close_btn)
            ml.addLayout(mhead)

            dot = '<span style="color:{}; font-size:13px;">&#9679;</span> {}'
            self.embed_legend = QtWidgets.QLabel(
                " &nbsp;&nbsp;".join([
                    dot.format(COVERED_COLOR, "Covered"),
                    dot.format(UNCOVERED_COLOR, "Not Covered"),
                    dot.format(SELECTED_COLOR, "Selected"),
                    dot.format(PENDING_COLOR, "No EA Yet"),
                ])
            )
            self.embed_legend.setWordWrap(True)
            ml.addWidget(self.embed_legend)

            mdisp = QtWidgets.QHBoxLayout()
            mdisp.addWidget(QtWidgets.QLabel("Show:"))
            self.embed_mode_combo = QtWidgets.QComboBox()
            self.embed_mode_combo.addItem("MBI Areas + EA Boundaries", "both")
            self.embed_mode_combo.addItem("MBI Areas only", "cuts")
            self.embed_mode_combo.addItem("EA Boundaries only", "whole_ea")
            self.embed_mode_combo.currentIndexChanged.connect(
                lambda *_: self._refresh_embed_map(reset_extent=True))
            mdisp.addWidget(self.embed_mode_combo, 1)
            ml.addLayout(mdisp)

            self.embed_canvas = QgsMapCanvas()
            self.embed_canvas.setCanvasColor(Qt.white)
            self.embed_canvas.enableAntiAliasing(True)
            self._embed_pan_tool = QgsMapToolPan(self.embed_canvas)
            self.embed_canvas.setMapTool(self._embed_pan_tool)
            ml.addWidget(self.embed_canvas, 1)

            self.embed_footer = self._hint(
                "Click any row to highlight it on the map. Check an EA to mark it covered.")
            ml.addWidget(self.embed_footer)
            self.map_pane.setVisible(False)

            self.splitter = QtWidgets.QSplitter(Qt.Horizontal)
            self.splitter.setChildrenCollapsible(False)
            self.splitter.addWidget(left)
            self.splitter.addWidget(right)
            self.splitter.addWidget(self.map_pane)
            self.splitter.setStretchFactor(0, 0)
            self.splitter.setStretchFactor(1, 3)
            self.splitter.setStretchFactor(2, 2)
            self.splitter.setSizes([LEFT_WIDTH, 760, 0])

            root.addWidget(self.splitter, 1)
            return tab

        # ──────────────── hints & theme ────────────────
        def _hint(self, text=""):
            lab = QtWidgets.QLabel(text)
            lab.setWordWrap(True)
            lab.setProperty("kind", "hint")
            lab.setProperty("hintKind", "info")
            return lab

        def set_hint(self, label, text, kind="info"):
            label.setText(text)
            label.setProperty("hintKind", kind)
            label.setProperty("kind", "hint")
            label.setProperty("tone", {"error": "error", "ok": "success"}.get(kind, ""))
            repolish(label)

        def apply_theme(self):
            self.summary.setProperty("kind", "subtitle")
            self.legend.setProperty("kind", "muted")
            self.log_box.setObjectName("log")
            self.progress.setProperty("tone", "accent")
            self.embed_legend.setProperty("kind", "muted")
            for w in (self.summary, self.legend, self.embed_legend, self.log_box, self.progress):
                repolish(w)
            for lab in (self.mbi_hint, self.ea_hint, self.layer_count_label, self.draft_hint,
                        self.embed_footer):
                self.set_hint(lab, lab.text(), lab.property("hintKind") or "info")

        def dispose(self):
            """Cleanly stop timers and disconnect project signals before destroying this panel."""
            try:
                if getattr(self, "_gsheet_timer", None) is not None:
                    self._gsheet_timer.stop()
            except Exception:
                pass
            try:
                prj = QgsProject.instance()
                prj.layersAdded.disconnect(self.refresh_ea_list)
                prj.layersRemoved.disconnect(self.refresh_ea_list)
            except Exception:
                pass
            try:
                self.clear_bands()
            except Exception:
                pass

        def on_window_hidden(self):
            self.clear_bands()

        def resume(self):
            self.refresh_ea_list()
            self.validate_inputs()

        # ──────────────── EA layer list & columns ────────────────
        def _ea_items(self):
            return [self.ea_list.item(i) for i in range(self.ea_list.count())
                    if self.ea_list.item(i).data(Qt.UserRole)]

        def ea_layers(self):
            prj = QgsProject.instance()
            return [
                lyr for lyr in (
                    prj.mapLayer(i.data(Qt.UserRole))
                    for i in self._ea_items()
                    if i.checkState() == Qt.Checked
                ) if lyr is not None
            ]

        def refresh_ea_list(self, *_args):
            checked = {i.data(Qt.UserRole) for i in self._ea_items() if i.checkState() == Qt.Checked}
            mbi = self.mbi_combo.currentLayer()
            layers = [
                l for l in QgsProject.instance().mapLayers().values()
                if isinstance(l, QgsVectorLayer)
                and l.geometryType() == QgsWkbTypes.PolygonGeometry
                and (mbi is None or l.id() != mbi.id())
                and "_ea" in l.name().lower()
                and l.id() not in (self._temp_layer_id, self._whole_ea_layer_id)
                and l.name() not in (CLIPPED_LAYER_NAME, WHOLE_EA_LAYER_NAME)
                and not l.name().lower().endswith(("_mbi_ea_coverage", "_ea_whole_adjusted"))
            ]
            self.ea_list.blockSignals(True)
            self.ea_list.clear()
            for layer in sorted(layers, key=lambda l: l.name().lower()):
                item = QtWidgets.QListWidgetItem(layer.name())
                item.setData(Qt.UserRole, layer.id())
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if layer.id() in checked else Qt.Unchecked)
                self.ea_list.addItem(item)
            self.ea_list.blockSignals(False)
            self._refresh_ea_columns()
            self.validate_inputs()

        def _check_all_ea(self, on):
            self.ea_list.blockSignals(True)
            for item in self._ea_items():
                item.setCheckState(Qt.Checked if on else Qt.Unchecked)
            self.ea_list.blockSignals(False)
            self._on_ea_layers_changed()

        def _on_ea_layers_changed(self, *_args):
            self._refresh_ea_columns()
            self.validate_inputs()

        def _refresh_ea_columns(self):
            """Populate Barangay and EA column combos from the checked EA layer(s)."""
            eas = self.ea_layers()
            prev_bgy = self.bgy_col_combo.currentText()
            prev_ea = self.ea_col_combo.currentText()

            # Preserve order of fields appearing across checked layers (case-insensitive dedupe)
            seen = {}
            ordered_fields = []
            for lyr in eas:
                for f in lyr.fields():
                    low = f.name().lower()
                    if low not in seen:
                        seen[low] = f.name()
                        ordered_fields.append(f.name())

            def fill(combo, prev, candidates):
                combo.blockSignals(True)
                combo.clear()
                for name in ordered_fields:
                    combo.addItem(name)
                picked = ""
                if prev and prev.lower() in seen:
                    picked = seen[prev.lower()]
                else:
                    for c in candidates:
                        if c.lower() in seen:
                            picked = seen[c.lower()]
                            break
                    if not picked and ordered_fields:
                        picked = ordered_fields[0]
                if picked:
                    idx = combo.findText(picked)
                    if idx >= 0:
                        combo.setCurrentIndex(idx)
                combo.blockSignals(False)

            fill(self.bgy_col_combo, prev_bgy, BGY_COLUMN_CANDIDATES)
            fill(self.ea_col_combo, prev_ea, EA_COLUMN_CANDIDATES)

        def bgy_col(self):
            return self.bgy_col_combo.currentText().strip()

        def ea_col(self):
            return self.ea_col_combo.currentText().strip()

        # ──────────────── validation & state ────────────────
        def validate_inputs(self, *_args):
            if not hasattr(self, "log_box"):
                return False
            ok = True
            mbi = self.mbi_combo.currentLayer()
            if mbi is None:
                self.set_hint(self.mbi_hint, "Choose an MBI layer to review.")
                ok = False
            else:
                sel = mbi.selectedFeatureCount()
                extra = f" · {sel:,} selected" if sel else ""
                self.set_hint(self.mbi_hint, f"{mbi.featureCount():,} MBI(s){extra}", "ok")

            eas = self.ea_layers()
            self.set_hint(self.layer_count_label,
                          f"Selected layers: {len(eas)} / {len(self._ea_items())}")
            if not eas:
                self.set_hint(self.ea_hint, "Check at least one EA layer.", "error")
                ok = False
            elif not self.bgy_col() or not self.ea_col():
                self.set_hint(self.ea_hint, "Choose both the Barangay and EA columns.", "error")
                ok = False
            else:
                total = sum(l.featureCount() for l in eas)
                self.set_hint(self.ea_hint, f"{total:,} EA(s) ready", "ok")

            self._inputs_ok = ok
            self.update_buttons()
            return ok

        def _snapshot_order(self):
            return {k: list(v) for k, v in self.mbi_order.items() if v}

        def _snapshot_remarks(self):
            return {k: v.strip() for k, v in self.mbi_remarks.items() if v and v.strip()}

        def _unresolved_mbis(self):
            """Unique MBI entries that have neither a covered EA nor a non-empty remark."""
            unresolved = []
            seen = set()
            for entry in self.mbi_entries.values():
                if not entry.hits:
                    continue
                mkey = self._mbi_key_for_entry(entry)
                if mkey in seen:
                    continue
                seen.add(mkey)
                has_cov = any(h.covered for h in entry.hits)
                has_rem = bool((self.mbi_remarks.get(mkey) or "").strip())
                if not has_cov and not has_rem:
                    unresolved.append(entry)
            return unresolved

        def _has_unsaved_edits(self):
            return (
                self._snapshot_order() != self._saved_order
                or self._snapshot_remarks() != self._saved_remarks
            )

        def _update_draft_hint(self):
            if not self.hits:
                self.set_hint(
                    self.draft_hint,
                    "Your changes are temporary (original layers are never changed). Pick a covering EA or add Remarks for each MBI to save.",
                )
                return
            unresolved = self._unresolved_mbis()
            if unresolved:
                self.set_hint(
                    self.draft_hint,
                    f"{len(unresolved):,} MBI(s) still need a covering EA or Remarks before you can save.",
                    "error",
                )
            elif self._has_unsaved_edits():
                self.set_hint(
                    self.draft_hint,
                    "All MBIs are ready — click Save Results to save your work.",
                    "ok",
                )
            elif self._last_saved_path:
                if self._last_submitted_path == self._last_saved_path:
                    self.set_hint(
                        self.draft_hint,
                        f"Saved & submitted {os.path.basename(self._last_saved_path)} to Google Sheets.",
                        "ok",
                    )
                else:
                    self.set_hint(
                        self.draft_hint,
                        f"Saved to {os.path.basename(self._last_saved_path)} — review it, then click Submit to Google Sheets when final.",
                        "ok",
                    )
            else:
                self.set_hint(
                    self.draft_hint,
                    "All MBIs are ready — click Save Results to save your work.",
                    "ok",
                )

        def _on_filename_edited(self, _text):
            self._filename_user_edited = True

        def _save_submitted_by_pref(self):
            QSettings().setValue("GMD_COProcessing/mbi_submitted_by", self.submitted_by_edit.text().strip())

        @staticmethod
        def _sanitize_file_stem(name):
            raw = (name or "").strip()
            for ext in (".gpkg", ".csv"):
                if raw.lower().endswith(ext):
                    raw = raw[:-len(ext)].strip()
            cleaned = "".join(c if (c.isalnum() or c in "-_ ") else "_" for c in raw).strip(" ._")
            return cleaned or "mbi"

        def _suggested_file_stem(self):
            """Suggest '<prov_code>_mbi' or '<first 3 digits of geocode>_mbi'."""
            def _pick_top(values):
                cleaned = [v.strip() for v in values if v and v.strip()]
                return Counter(cleaned).most_common(1)[0][0] if cleaned else ""

            def _geo3(val):
                digits = "".join(c for c in (val or "") if c.isdigit())
                return digits[:3] if len(digits) >= 3 else ""

            cov_hits = [h for h in self.hits.values() if h.covered]
            all_hits = list(self.hits.values())
            entries = list(self.mbi_entries.values())

            # 1. Prefer prov_code (covered hits -> all hits -> MBI entries)
            for pool in (
                [h.prov_code for h in cov_hits],
                [h.prov_code for h in all_hits],
                [e.prov_code for e in entries],
            ):
                code = _pick_top(pool)
                if code:
                    return self._sanitize_file_stem(f"{code}_mbi")

            # 2. Fallback to first 3 digits of geocode (covered EAs -> all EAs -> MBI geocode / involved_areas)
            mbi_geos = []
            for e in entries:
                if e.geocode:
                    mbi_geos.append(e.geocode)
                elif self.mbi_fields is not None:
                    inv_idx = self.mbi_fields.indexOf("involved_areas")
                    if inv_idx >= 0:
                        attrs = e.fid_attrs.get(e.fid) or []
                        if inv_idx < len(attrs) and attrs[inv_idx]:
                            mbi_geos.append(str(attrs[inv_idx]))

            for pool in (
                [_geo3(h.ea_geocode) for h in cov_hits],
                [_geo3(h.ea_geocode) for h in all_hits],
                [_geo3(g) for g in mbi_geos],
            ):
                prefix = _pick_top(pool)
                if prefix:
                    return self._sanitize_file_stem(f"{prefix}_mbi")

            return "mbi"

        def update_buttons(self):
            has_hits = bool(self.hits)
            all_resolved = has_hits and (len(self._unresolved_mbis()) == 0)
            self.load_btn.setEnabled(not self.running and self._inputs_ok)
            self.cancel_btn.setEnabled(self.running)
            self.clear_btn.setEnabled(not self.running and (has_hits or bool(self.log_box.toPlainText())))
            for w in (self.folder_widget, self.filename_edit, self.live_temp_check,
                      self.map_view_combo, self.reset_btn, self.save_draft_btn, self.load_draft_btn):
                w.setEnabled(not self.running and has_hits)
            self.undo_btn.setEnabled(not self.running and has_hits and self._history.can_undo)
            self.redo_btn.setEnabled(not self.running and has_hits and self._history.can_redo)
            self.next_unresolved_btn.setEnabled(not self.running and has_hits and not all_resolved)
            self.save_btn.setEnabled(not self.running and all_resolved and self.mbi_layer is not None)
            self.submit_btn.setEnabled(not self.running)
            if (self._last_saved_path and not self._has_unsaved_edits()
                    and self._last_submitted_path == self._last_saved_path):
                self.submit_btn.setText("Submitted ✔")
            else:
                self.submit_btn.setText("Submit to Google Sheets")
            if has_hits and not self._filename_user_edited:
                self.filename_edit.setText(self._suggested_file_stem())
            self._update_draft_hint()

        def set_busy(self, busy):
            self.running = busy
            self.cancel_requested = False
            for w in (self.mbi_combo, self.selected_only, self.ea_list, self.btn_all, self.btn_none,
                      self.bgy_col_combo, self.ea_col_combo,
                      self.tree, self.search_edit, self.view_combo, self.show_combo,
                      self.level_combo, self.submitted_by_edit):
                w.setEnabled(not busy)
            self.update_buttons()

        @property
        def mbi_layer(self):
            return QgsProject.instance().mapLayer(self.mbi_layer_id) if self.mbi_layer_id else None

        def log(self, text):
            stamp = datetime.now().strftime("%H:%M:%S")
            for line in str(text).splitlines() or [""]:
                self.log_box.appendPlainText(f"[{stamp}] {line}")

        def tick(self, done, total, text=None):
            self.progress.setValue(int(100 * min(done, total) / max(total, 1)))
            if text:
                self.summary.setText(text)
            QtWidgets.QApplication.processEvents()
            if self.cancel_requested:
                raise _Cancelled()

        def request_cancel(self):
            if self.running:
                self.cancel_requested = True
                self.summary.setText("Cancelling…")

        def _confirm_save_or_discard(self, action_label):
            """Ask Save / Discard / Cancel when unsaved temporary changes exist.
            Returns True to proceed with discarding/continuing, False to abort."""
            if not self._has_unsaved_edits():
                return True
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Question)
            box.setWindowTitle(DIALOG_TITLE)
            box.setText(f"You have unsaved temporary edits before {action_label}.")
            box.setInformativeText("Would you like to save your output first, discard your edits, or cancel?")
            btn_save = box.addButton("Save Output", QtWidgets.QMessageBox.AcceptRole)
            btn_discard = box.addButton("Discard Edits", QtWidgets.QMessageBox.DestructiveRole)
            box.addButton(QtWidgets.QMessageBox.Cancel)
            box.exec_()
            clicked = box.clickedButton()
            if clicked == btn_save:
                return bool(self.save_output_files())
            return clicked == btn_discard

        def clear_all(self):
            if not self._confirm_save_or_discard("clearing the preview"):
                return
            self.clear_bands()
            self._remove_temp_layers()
            self._painting = True
            self.tree.clear()
            self._painting = False
            self.mbi_entries = {}
            self.hits = {}
            self.mbi_order = {}
            self.mbi_rem = {}
            self.mbi_remarks = {}
            self.mbi_colors = {}
            self.ea_colors = {}
            self._saved_order = {}
            self._saved_remarks = {}
            self._history.clear()
            self._last_saved_path = ""
            self._last_submitted_path = ""
            self._filename_user_edited = False
            self.filename_edit.clear()
            self._populate_level_combo()
            self.mbi_fields = None
            self.mbi_layer_id = None
            self._embed_cuts_layer = None
            self._embed_whole_layer = None
            self._embed_zoomed = False
            if self.map_pane.isVisible():
                self.embed_canvas.setLayers([])
                self.embed_canvas.refresh()
                self.set_hint(self.embed_footer, "Click any row to preview its location.")
            self.log_box.clear()
            self.progress.setValue(0)
            self.validate_inputs()
            self.update_summary()

        # ──────────────── intersection computation ────────────────
        def load_preview(self):
            if self.running or not self.validate_inputs():
                return
            if not self._confirm_save_or_discard("reloading intersections"):
                return
            mbi_layer = self.mbi_combo.currentLayer()
            ea_layers = self.ea_layers()
            bgy_col, ea_col = self.bgy_col(), self.ea_col()
            only_sel = self.selected_only.isChecked()

            if only_sel and mbi_layer.selectedFeatureCount() == 0:
                QtWidgets.QMessageBox.information(
                    self, DIALOG_TITLE,
                    "No features are selected in the MBI layer.\n"
                    "Select features on the map, or untick 'Only selected MBI features'.")
                return

            self.clear_bands()
            self.set_busy(True)
            self.progress.setValue(0)
            self.log("-" * 50)
            self.log(f"Intersecting '{mbi_layer.name()}' with {len(ea_layers)} EA layer(s) "
                     f"(Barangay: '{bgy_col}', EA: '{ea_col}')…")

            try:
                prj = QgsProject.instance()
                self.da = QgsDistanceArea()
                self.da.setSourceCrs(mbi_layer.crs(), prj.transformContext())
                self.da.setEllipsoid(prj.ellipsoid() or "WGS84")

                # 1. Read MBI features (deduplicate rows sharing the same case_uuid so each
                #    MBI appears once in the preview, while tracking all backing fids for Save).
                req = QgsFeatureRequest()
                if only_sel:
                    req.setFilterFids(list(mbi_layer.selectedFeatureIds()))
                mbi_entries = {}
                by_uuid = {}
                mbi_total = max(
                    mbi_layer.selectedFeatureCount() if only_sel else mbi_layer.featureCount(), 1)
                uuid_field = _pick_field(mbi_layer, [MBI_CASE_UUID, "map_uuid", "uuid"])
                mbi_reg_f = _pick_field(mbi_layer, REGION_COLUMN_CANDIDATES)
                mbi_prov_f = _pick_field(mbi_layer, PROVINCE_COLUMN_CANDIDATES)
                mbi_city_f = _pick_field(mbi_layer, CITY_MUN_COLUMN_CANDIDATES)
                mbi_prov_code_f = _pick_field(mbi_layer, PROV_CODE_CANDIDATES)
                for idx, feat in enumerate(mbi_layer.getFeatures(req)):
                    if idx % 100 == 0:
                        self.tick(idx, mbi_total * 2, f"Reading MBI features ({idx:,}/{mbi_total:,})…")
                    if not feat.hasGeometry():
                        continue
                    g = QgsGeometry(feat.geometry())
                    if not g.isGeosValid():
                        g = g.makeValid()
                    if g.isEmpty():
                        continue
                    uuid = _text(feat, uuid_field) if uuid_field else ""
                    mbi_type = _norm_type(_text(feat, MBI_TYPE))
                    mbi_level = _text(feat, MBI_LEVEL)
                    mbi_reg = _text(feat, mbi_reg_f) if mbi_reg_f else ""
                    mbi_prov = _text(feat, mbi_prov_f) if mbi_prov_f else ""
                    mbi_city = _text(feat, mbi_city_f) if mbi_city_f else ""
                    mbi_prov_code = _text(feat, mbi_prov_code_f) if mbi_prov_code_f else ""
                    side_bgy = _text(feat, MBI_BARANGAY)
                    side_city = _text(feat, MBI_CITY_MUN) or mbi_city
                    side_geo = _text(feat, MBI_GEOCODE)
                    side_name = ", ".join(p for p in (side_bgy, side_city) if p) or side_geo
                    row_bgy_key = side_bgy or side_geo

                    if uuid and uuid in by_uuid:
                        entry = by_uuid[uuid]
                        entry.all_fids.append(feat.id())
                        entry.fid_bgy[feat.id()] = row_bgy_key
                        entry.fid_attrs[feat.id()] = list(feat.attributes())
                        continue

                    area = _area(g, self.da)
                    entry = MBIEntry(
                        feat.id(), uuid, mbi_type, mbi_level, side_name, g, area,
                        region=mbi_reg, province=mbi_prov, city_mun=side_city,
                        prov_code=mbi_prov_code, geocode=side_geo)
                    entry.fid_bgy[feat.id()] = row_bgy_key
                    entry.fid_attrs[feat.id()] = list(feat.attributes())
                    mbi_entries[feat.id()] = entry
                    if uuid:
                        by_uuid[uuid] = entry

                if not mbi_entries:
                    self.log("No valid MBI polygon features found.")
                    self.mbi_entries = {}
                    self.hits = {}
                    self.mbi_order = {}
                    self.mbi_rem = {}
                    self.mbi_remarks = {}
                    self._history.clear()
                    self.mbi_layer_id = mbi_layer.id()
                    self._populate_level_combo()
                    self.rebuild_tree()
                    self.update_summary()
                    return

                # Build spatial index of MBI geometries for fast lookup
                mbi_index = QgsSpatialIndex()
                for entry in mbi_entries.values():
                    sf = QgsFeature(entry.fid)
                    sf.setGeometry(entry.geom)
                    mbi_index.addFeature(sf)

                # 2. Scan EA layers and intersect with candidate MBI features
                hits = {}
                hit_seq = 0
                ea_total = max(sum(l.featureCount() for l in ea_layers), 1)
                done = 0
                for layer in ea_layers:
                    bgy_f = _pick_field(layer, [bgy_col])
                    ea_f = _pick_field(layer, [ea_col])
                    ea_geo_f = _pick_field(layer, EA_GEOCODE_CANDIDATES)
                    reg_f = _pick_field(layer, REGION_COLUMN_CANDIDATES)
                    prov_f = _pick_field(layer, PROVINCE_COLUMN_CANDIDATES)
                    city_f = _pick_field(layer, CITY_MUN_COLUMN_CANDIDATES)
                    prov_code_f = _pick_field(layer, PROV_CODE_CANDIDATES)
                    xform = QgsCoordinateTransform(layer.crs(), mbi_layer.crs(), prj)
                    need_transform = layer.crs() != mbi_layer.crs()
                    attr_names = list(dict.fromkeys(
                        f for f in (bgy_f, ea_f, ea_geo_f, reg_f, prov_f, city_f, prov_code_f) if f))
                    ea_req = QgsFeatureRequest().setSubsetOfAttributes(attr_names, layer.fields())
                    for feat in layer.getFeatures(ea_req):
                        if done % 250 == 0:
                            self.tick(mbi_total + int(mbi_total * done / ea_total),
                                      mbi_total * 2,
                                      f"Intersecting EAs ({done:,}/{ea_total:,})…")
                        done += 1
                        if not feat.hasGeometry():
                            continue
                        eg = QgsGeometry(feat.geometry())
                        if need_transform:
                            eg.transform(xform)
                        cand_fids = mbi_index.intersects(eg.boundingBox())
                        if not cand_fids:
                            continue
                        if not eg.isGeosValid():
                            eg = eg.makeValid()
                        if eg.isEmpty():
                            continue
                        bgy_val = _text(feat, bgy_f) if bgy_f else ""
                        ea_val = _text(feat, ea_f) if ea_f else ""
                        ea_geo = _text(feat, ea_geo_f) if ea_geo_f else ""
                        ea_reg = _text(feat, reg_f) if reg_f else ""
                        ea_prov = _text(feat, prov_f) if prov_f else ""
                        ea_city = _text(feat, city_f) if city_f else ""
                        ea_prov_code = _text(feat, prov_code_f) if prov_code_f else ""
                        bgy_display = bgy_val or "(No Barangay)"
                        ea_display = ea_val or f"EA #{feat.id()}"
                        ea_uid = f"{layer.id()}|{feat.id()}"

                        for mbi_fid in cand_fids:
                            entry = mbi_entries[mbi_fid]
                            if not entry.geom.intersects(eg):
                                continue
                            inter = _polygonal(entry.geom.intersection(eg))
                            inter_area = _area(inter, self.da) if inter is not None else 0.0
                            if inter_area <= SLIVER_M2:
                                continue
                            hit_seq += 1
                            hit = IntersectionHit(
                                hit_id=hit_seq,
                                mbi_fid=mbi_fid,
                                mbi_uuid=entry.uuid,
                                mbi_type=entry.mbi_type,
                                mbi_level=entry.mbi_level,
                                mbi_area=entry.area,
                                ea_uid=ea_uid,
                                ea_layer_id=layer.id(),
                                ea_layer_name=layer.name(),
                                ea_fid=feat.id(),
                                bgy_val=bgy_display,
                                ea_val=ea_display,
                                inter_geom=inter,
                                inter_area=inter_area,
                                ea_geom=eg,
                                region_val=ea_reg or entry.region,
                                province_val=ea_prov or entry.province,
                                city_mun_val=ea_city or entry.city_mun,
                                prov_code=ea_prov_code or entry.prov_code,
                                ea_geocode=ea_geo,
                            )
                            hits[hit_seq] = hit
                            entry.hits.append(hit)

                self.mbi_layer_id = mbi_layer.id()
                self.mbi_fields = mbi_layer.fields()
                self.mbi_entries = mbi_entries
                self.hits = hits
                self.mbi_order = {}
                self.mbi_rem = {}
                self.mbi_remarks = {}
                self._saved_order = {}
                self._saved_remarks = {}
                self._history.clear()
                self._last_saved_path = ""
                self._last_submitted_path = ""
                self._filename_user_edited = False
                self._embed_zoomed = False
                self.filename_edit.setText(self._suggested_file_stem())
                self._populate_level_combo()
                self._assign_colors()
                for k in {h.mbi_key for h in hits.values()}:
                    self._resolve_mbi(k)
                if self.live_temp_check.isChecked():
                    self._sync_temp_layer()
                if self.map_pane.isVisible():
                    self._refresh_embed_map(reset_extent=True)

                n_mbi_hit = sum(1 for e in mbi_entries.values() if e.hits)
                n_bgy = len({h.bgy_val for h in hits.values()})
                n_ea = len({(h.bgy_val, h.ea_val) for h in hits.values()})
                self.log(
                    f"Found {len(hits):,} intersection(s) across {n_mbi_hit:,} / {len(mbi_entries):,} "
                    f"MBI feature(s): {n_bgy:,} Barangay(s), {n_ea:,} EA(s)."
                )
                self.rebuild_tree()
                self.update_summary()
                self.progress.setValue(100)
            except _Cancelled:
                self.log("Preview cancelled.")
                self.summary.setText("Preview cancelled.")
            except Exception as exc:
                self.log(f"ERROR: {exc}\n{traceback.format_exc()}")
                QtWidgets.QMessageBox.critical(self, DIALOG_TITLE, str(exc))
            finally:
                self.set_busy(False)

        # ──────────────── tree building & sync ────────────────
        def rebuild_tree(self):
            self._painting = True
            self.tree.setSortingEnabled(False)
            self.tree.clear()

            mode = self.view_combo.currentData() or "mbi"
            self._populate_by_mbi(mode)

            self.tree.setSortingEnabled(True)
            self.tree.expandAll()
            for col in range(len(TREE_COLS)):
                self.tree.resizeColumnToContents(col)
            self.tree.setColumnWidth(COL_ITEM, max(240, min(self.tree.columnWidth(COL_ITEM), 360)))
            self._painting = False
            self.apply_filter()

        def _make_item(self, parent, text, bgy_text, ea_text, _area_m2, _pct_val,
                       kind, hids, search_text):
            it = PreviewTreeItem(parent) if parent is not None else PreviewTreeItem()
            it.setText(COL_ITEM, text)
            it.setText(COL_BGY, bgy_text)
            it.setText(COL_EA, ea_text)
            it.setData(COL_ITEM, ROLE_KIND, kind)
            it.setData(COL_ITEM, ROLE_HIDS, tuple(hids))
            it.setData(COL_ITEM, ROLE_SEARCH, search_text.lower())
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            return it

        def _add_mbi_bgy_children(self, parent, entry, hits):
            """Populate Barangay → EA nodes under an MBI, City/Mun, Province, or Region node."""
            by_bgy = {}
            for h in hits:
                by_bgy.setdefault(h.bgy_val, []).append(h)
            for bgy_name in sorted(by_bgy.keys()):
                b_hits = sorted(by_bgy[bgy_name], key=lambda h: (-h.inter_area, h.ea_val))
                b_hids = [h.hit_id for h in b_hits]
                b_item = self._make_item(
                    parent, bgy_name, bgy_name,
                    f"{len(b_hits)} EA{'s' if len(b_hits) != 1 else ''}",
                    0.0, None,
                    "bgy", b_hids,
                    f"{entry.label} {bgy_name} " + " ".join(
                        f"{h.region_val} {h.province_val} {h.city_mun_val} {h.ea_val}" for h in b_hits
                    ),
                )
                for h in b_hits:
                    self._make_item(
                        b_item, h.ea_val, h.bgy_val, h.ea_val,
                        h.inter_area, h.share,
                        "hit", (h.hit_id,),
                        f"{entry.label} {h.region_val} {h.province_val} {h.city_mun_val} {h.bgy_val} {h.ea_val}",
                    )

        def _add_mbi_citymun_children(self, parent, entry, hits):
            """Populate City/Mun → Barangay → EA nodes."""
            by_city = {}
            for h in hits:
                by_city.setdefault(h.city_mun_val, []).append(h)
            for city_name in sorted(by_city.keys()):
                c_hits = by_city[city_name]
                c_bgys = {h.bgy_val for h in c_hits}
                c_item = self._make_item(
                    parent, city_name,
                    f"{len(c_bgys)} barangay{'s' if len(c_bgys) != 1 else ''}",
                    f"{len(c_hits)} EA{'s' if len(c_hits) != 1 else ''}",
                    0.0, None,
                    "city_mun", [h.hit_id for h in c_hits],
                    f"{entry.label} {city_name} " + " ".join(
                        f"{h.region_val} {h.province_val} {h.bgy_val} {h.ea_val}" for h in c_hits
                    ),
                )
                self._add_mbi_bgy_children(c_item, entry, c_hits)

        def _add_mbi_province_children(self, parent, entry, hits):
            """Populate Province → City/Mun → Barangay → EA nodes."""
            by_prov = {}
            for h in hits:
                by_prov.setdefault(h.province_val, []).append(h)
            for prov_name in sorted(by_prov.keys()):
                p_hits = by_prov[prov_name]
                p_cities = {h.city_mun_val for h in p_hits}
                p_bgys = {h.bgy_val for h in p_hits}
                p_item = self._make_item(
                    parent, prov_name,
                    f"{len(p_cities)} city/mun · {len(p_bgys)} bgy",
                    f"{len(p_hits)} EA{'s' if len(p_hits) != 1 else ''}",
                    0.0, None,
                    "province", [h.hit_id for h in p_hits],
                    f"{entry.label} {prov_name} " + " ".join(
                        f"{h.region_val} {h.city_mun_val} {h.bgy_val} {h.ea_val}" for h in p_hits
                    ),
                )
                self._add_mbi_citymun_children(p_item, entry, p_hits)

        def _populate_by_mbi(self, mode="mbi"):
            entries = [e for e in self.mbi_entries.values() if e.hits]
            entries.sort(key=lambda e: (e.mbi_level, e.uuid, e.fid))
            for entry in entries:
                all_hids = [h.hit_id for h in entry.hits]
                bgy_names = sorted({h.bgy_val for h in entry.hits})
                search_mbi = " ".join(
                    [entry.label, entry.uuid, entry.mbi_type]
                    + [f"{h.region_val} {h.province_val} {h.city_mun_val} {h.bgy_val} {h.ea_val}" for h in entry.hits]
                )
                top = self._make_item(
                    None, entry.label,
                    f"{len(bgy_names)} barangay{'s' if len(bgy_names) != 1 else ''}",
                    f"{len(entry.hits)} EA{'s' if len(entry.hits) != 1 else ''}",
                    entry.area, 1.0 if entry.area > 0 else 0.0,
                    "mbi", all_hids, search_mbi,
                )
                font = top.font(COL_ITEM)
                font.setBold(True)
                top.setFont(COL_ITEM, font)
                top.setToolTip(COL_ITEM, f"MBI FID {entry.fid}" + (f" · {entry.uuid}" if entry.uuid else ""))

                if mode == "mbi_region":
                    by_reg = {}
                    for h in entry.hits:
                        by_reg.setdefault(h.region_val, []).append(h)
                    for reg_name in sorted(by_reg.keys()):
                        r_hits = by_reg[reg_name]
                        r_provs = {h.province_val for h in r_hits}
                        r_bgys = {h.bgy_val for h in r_hits}
                        r_item = self._make_item(
                            top, reg_name,
                            f"{len(r_provs)} province{'s' if len(r_provs) != 1 else ''} · {len(r_bgys)} bgy",
                            f"{len(r_hits)} EA{'s' if len(r_hits) != 1 else ''}",
                            0.0, None,
                            "region", [h.hit_id for h in r_hits],
                            f"{entry.label} {reg_name} " + " ".join(
                                f"{h.province_val} {h.city_mun_val} {h.bgy_val} {h.ea_val}" for h in r_hits
                            ),
                        )
                        self._add_mbi_province_children(r_item, entry, r_hits)
                elif mode == "mbi_province":
                    self._add_mbi_province_children(top, entry, entry.hits)
                elif mode == "mbi_citymun":
                    self._add_mbi_citymun_children(top, entry, entry.hits)
                else:
                    self._add_mbi_bgy_children(top, entry, entry.hits)

                self.tree.addTopLevelItem(top)
                self._paint_subtree(top)

        def _populate_by_bgy(self):
            by_bgy = {}
            for h in self.hits.values():
                by_bgy.setdefault(h.bgy_val, {}).setdefault(h.ea_val, []).append(h)

            for bgy_name in sorted(by_bgy.keys()):
                ea_map = by_bgy[bgy_name]
                b_hits = [h for hs in ea_map.values() for h in hs]
                b_hids = [h.hit_id for h in b_hits]
                b_area = sum(h.inter_area for h in b_hits)
                n_mbi = len({h.mbi_fid for h in b_hits})
                top = self._make_item(
                    None, bgy_name, bgy_name,
                    f"{len(ea_map)} EA{'s' if len(ea_map) != 1 else ''} · {n_mbi} MBI{'s' if n_mbi != 1 else ''}",
                    b_area, None,
                    "bgy", b_hids, f"{bgy_name} " + " ".join(f"{h.ea_val} {h.mbi_label}" for h in b_hits),
                )
                font = top.font(COL_ITEM)
                font.setBold(True)
                top.setFont(COL_ITEM, font)

                for ea_name in sorted(ea_map.keys()):
                    e_hits = sorted(ea_map[ea_name], key=lambda h: (-h.inter_area, h.mbi_fid))
                    e_hids = [h.hit_id for h in e_hits]
                    e_area = sum(h.inter_area for h in e_hits)
                    self._make_item(
                        top, ea_name, bgy_name, ea_name,
                        e_area, None,
                        "hit" if len(e_hids) == 1 else "ea",
                        e_hids, f"{bgy_name} {ea_name} " + " ".join(h.mbi_label for h in e_hits),
                    )

                self.tree.addTopLevelItem(top)
                self._paint_subtree(top)

        def _mbi_key_for_entry(self, entry):
            return entry.uuid.strip() if entry.uuid and entry.uuid.strip() else f"fid:{entry.fid}"

        def _assign_colors(self):
            """Four-color system: green = Covered, red = Not Covered, yellow = Selected,
            purple = Pending (no EA selected yet)."""
            self.mbi_colors = {
                self._mbi_key_for_entry(e): QColor(PENDING_COLOR)
                for e in self.mbi_entries.values() if e.hits
            }
            self.ea_colors = {
                h.ea_uid: QColor(COVERED_COLOR)
                for h in self.hits.values()
            }

        def _resolve_mbi(self, mbi_key):
            """Cut the MBI polygon sequentially along each ticked EA's boundary.

            Whatever remains uncovered (MBI - claimed) stays available for other EAs — in the
            same barangay or in another barangay / side of the same MBI. Any unticked EA whose
            overlap with the remaining cut is <= SLIVER_M2 (including the other side of an
            already-covered MBI) is automatically marked unavailable / Not covered."""
            entries = [e for e in self.mbi_entries.values() if self._mbi_key_for_entry(e) == mbi_key]
            if not entries:
                return
            whole_geom = entries[0].geom
            whole_area = entries[0].area
            order = self.mbi_order.get(mbi_key, [])

            claimed = None
            new_order = []
            for hid in order:
                h = self.hits.get(hid)
                if h is None:
                    continue
                if h.inter_geom is not None:
                    piece = h.inter_geom if claimed is None else _polygonal(h.inter_geom.difference(claimed))
                else:
                    piece = whole_geom if claimed is None else _polygonal(whole_geom.difference(claimed))
                piece_area = _area(piece, self.da)
                if piece is not None and piece_area > SLIVER_M2:
                    h.kept_geom = piece
                    h.kept_area = piece_area
                    h.avail_geom = piece
                    h.avail_area = piece_area
                    h.covered = True
                    h.can_pick = True
                    claimed = piece if claimed is None else QgsGeometry.unaryUnion([claimed, piece])
                    new_order.append(hid)
                else:
                    h.kept_geom = None
                    h.kept_area = 0.0
                    h.covered = False

            self.mbi_order[mbi_key] = new_order

            rem = whole_geom if claimed is None else _polygonal(whole_geom.difference(claimed))
            rem_area = _area(rem, self.da)
            sliver_tol = max(SLIVER_M2, PREVIEW_SLIVER_SHARE * whole_area)
            if rem is None or rem_area <= sliver_tol:
                rem = None
                rem_area = 0.0
                covered_share = 1.0 if new_order else 0.0
            else:
                covered_share = min(max(1.0 - rem_area / whole_area, 0.0), 0.999) if whole_area > 0 else 0.0
            self.mbi_rem[mbi_key] = (rem, rem_area, covered_share)

            kept_set = set(new_order)
            for e in entries:
                for h in e.hits:
                    if h.hit_id in kept_set:
                        # If this covered EA also had part of its overlap claimed by an
                        # earlier EA, record that cut as not covered for this EA.
                        if h.inter_geom is not None and h.kept_geom is not None:
                            lost = _polygonal(h.inter_geom.difference(h.kept_geom))
                            lost_area = _area(lost, self.da)
                            if lost is not None and lost_area > SLIVER_M2:
                                h.cut_not_cov_geom = lost
                                h.cut_not_cov_area = lost_area
                            else:
                                h.cut_not_cov_geom = None
                                h.cut_not_cov_area = 0.0
                        else:
                            h.cut_not_cov_geom = None
                            h.cut_not_cov_area = 0.0
                        continue
                    h.covered = False
                    h.kept_geom = None
                    h.kept_area = 0.0
                    # Part of this EA's MBI overlap claimed by other covering EA(s):
                    # cut along this EA's boundary and automatically 2_Not Covered.
                    if claimed is not None and h.inter_geom is not None:
                        cut_nc = _polygonal(h.inter_geom.intersection(claimed))
                        cut_nc_area = _area(cut_nc, self.da)
                        if cut_nc is not None and cut_nc_area > SLIVER_M2:
                            h.cut_not_cov_geom = cut_nc
                            h.cut_not_cov_area = cut_nc_area
                        else:
                            h.cut_not_cov_geom = None
                            h.cut_not_cov_area = 0.0
                    else:
                        h.cut_not_cov_geom = None
                        h.cut_not_cov_area = 0.0

                    if rem is None:
                        h.avail_geom = None
                        h.avail_area = 0.0
                        h.can_pick = False
                    elif h.inter_geom is not None:
                        avail = h.inter_geom if claimed is None else _polygonal(h.inter_geom.intersection(rem))
                        avail_area = _area(avail, self.da)
                        min_avail = SLIVER_M2 if claimed is None else sliver_tol
                        if avail is not None and avail_area > min_avail:
                            h.avail_geom = avail
                            h.avail_area = avail_area
                            h.can_pick = True
                        else:
                            h.avail_geom = None
                            h.avail_area = 0.0
                            h.can_pick = False
                    else:
                        # Touching EA (0 m² overlap): still pickable while an uncovered cut remains
                        h.avail_geom = rem
                        h.avail_area = rem_area
                        h.can_pick = True

        def _paint_item(self, item):
            hids = item.data(COL_ITEM, ROLE_HIDS) or ()
            if not hids:
                return
            kind = item.data(COL_ITEM, ROLE_KIND)
            base_flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable

            if kind == "hit" and len(hids) == 1:
                h = self.hits[hids[0]]
                has_claimed = bool(self.mbi_order.get(h.mbi_key))
                if h.covered:
                    item.setFlags(base_flags | Qt.ItemIsUserCheckable)
                    state = Qt.Checked
                    pct_val = h.kept_share
                    status_text = "✔ Covers"
                    colour = COLOUR_COVERED
                    tip = f"Keeps {_area_text(h.kept_area)} ({_pct(pct_val)} of MBI), cut along EA boundary."
                elif h.can_pick:
                    item.setFlags(base_flags | Qt.ItemIsUserCheckable)
                    state = Qt.Unchecked
                    pct_val = h.avail_share
                    status_text = "Available" if has_claimed else ""
                    colour = None
                    tip = (
                        f"Remaining cut available for this EA: {_area_text(h.avail_area)} "
                        f"({_pct(pct_val)} of MBI; original overlap {_area_text(h.inter_area)})."
                        if has_claimed else
                        f"Overlap with MBI: {_area_text(h.inter_area)} ({_pct(h.share)} of MBI)."
                    )
                else:
                    item.setFlags(base_flags)
                    state = Qt.Unchecked
                    status_text = "Not covered (already covered)"
                    colour = COLOUR_RELEASED
                    tip = (
                        "This EA's overlap is already covered by another EA / side of the same MBI.\n"
                        "Untick the covering EA first if you want to assign this area here."
                    )
                item.setToolTip(COL_STATUS, tip)
                item.setText(COL_REMARKS, "")
                item.setIcon(COL_REMARKS, QIcon())
                if h.covered:
                    ea_col = self.ea_colors.get(h.ea_uid)
                    item.setIcon(COL_STATUS, color_swatch(ea_col, hatched=False) if ea_col else QIcon())
                else:
                    item.setIcon(COL_STATUS, QIcon())
            else:
                hs = [self.hits[hid] for hid in hids]
                cov_hs = [h for h in hs if h.covered]
                avail_hs = [h for h in hs if not h.covered and h.can_pick]
                cov_n = len(cov_hs)
                avail_n = len(avail_hs)
                can_toggle = (cov_n > 0 or avail_n > 0)
                item.setFlags(base_flags | Qt.ItemIsUserCheckable if can_toggle else base_flags)

                if kind == "mbi":
                    mkey = hs[0].mbi_key
                    rem_geom, rem_area, cov_share = self.mbi_rem.get(mkey, (None, 0.0, 0.0))
                    mbi_col = self.mbi_colors.get(mkey)
                    remark = (self.mbi_remarks.get(mkey) or "").strip()
                    item.setText(COL_REMARKS, remark)
                    item.setIcon(COL_REMARKS, note_icon(filled=bool(remark)))
                    item.setToolTip(
                        COL_REMARKS,
                        f"{remark}\n\nClick to edit Remarks (recorded on all EAs of this MBI)." if remark
                        else "Click to add Remarks (recorded on all EAs of this MBI).",
                    )
                    if cov_n > 0 and rem_geom is None:
                        state = Qt.Checked
                        status_text = "✔ Covered"
                        colour = COLOUR_COVERED
                        ea_col = self.ea_colors.get(cov_hs[0].ea_uid)
                        item.setIcon(COL_STATUS, color_swatch(ea_col, hatched=False) if ea_col else QIcon())
                    elif cov_n > 0:
                        state = Qt.PartiallyChecked
                        status_text = "Partly covered"
                        colour = COLOUR_PARTIAL
                        item.setIcon(COL_STATUS, color_swatch(mbi_col, hatched=False) if mbi_col else QIcon())
                    elif remark:
                        state = Qt.Unchecked
                        status_text = "No EA (with remarks)"
                        colour = COLOUR_RELEASED
                        item.setIcon(COL_STATUS, color_swatch(QColor(UNCOVERED_COLOR), hatched=False))
                    elif avail_n > 0:
                        state = Qt.Unchecked
                        status_text = f"Available ({_area_text(rem_area)} left)" if cov_share > 0 else ""
                        colour = COLOUR_PENDING
                        item.setIcon(COL_STATUS, color_swatch(mbi_col, hatched=False) if mbi_col else QIcon())
                    else:
                        state = Qt.Unchecked
                        status_text = "Not covered (already covered)"
                        colour = COLOUR_RELEASED
                        item.setIcon(COL_STATUS, color_swatch(QColor(UNCOVERED_COLOR), hatched=False))
                else:
                    item.setText(COL_REMARKS, "")
                    item.setIcon(COL_REMARKS, QIcon())
                    if cov_n > 0 and avail_n == 0:
                        state = Qt.Checked
                        status_text = "✔ Covered"
                        colour = COLOUR_COVERED
                    elif cov_n > 0:
                        state = Qt.PartiallyChecked
                        status_text = f"Partly ({cov_n} covered · {avail_n} avail)"
                        colour = COLOUR_PARTIAL
                    elif avail_n > 0:
                        state = Qt.Unchecked
                        any_claimed = any(bool(self.mbi_order.get(h.mbi_key)) for h in avail_hs)
                        status_text = f"Available ({avail_n} EA{'s' if avail_n != 1 else ''})" if any_claimed else ""
                        colour = COLOUR_PENDING if item.parent() is None else None
                    else:
                        state = Qt.Unchecked
                        status_text = "Not covered (already covered)"
                        colour = COLOUR_RELEASED

            if item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(COL_ITEM, state)
            else:
                item.setData(COL_ITEM, Qt.CheckStateRole, None)
            item.setText(COL_STATUS, status_text)
            for col in range(len(TREE_COLS)):
                if colour:
                    item.setBackground(col, QBrush(QColor(colour)))
                    item.setForeground(col, DARK_TEXT)
                else:
                    item.setData(col, Qt.BackgroundRole, None)
                    item.setData(col, Qt.ForegroundRole, None)

        def _paint_subtree(self, item):
            self._paint_item(item)
            for i in range(item.childCount()):
                self._paint_subtree(item.child(i))

        def _refresh_all_paint(self):
            was = self._painting
            self._painting = True
            for i in range(self.tree.topLevelItemCount()):
                self._paint_subtree(self.tree.topLevelItem(i))
            self._painting = was

        # ──────────────── checkbox & multi-select ────────────────
        def _apply_hit_coverage(self, hids, covered, record_history=False):
            """Update ordered EA selections per MBI and re-cut along EA boundaries.

            - Checking an EA adds it to its MBI's selection order; the MBI is cut along that
              EA's boundary, and any uncovered remainder stays available to other EAs in the
              same barangay or in another barangay / side of the same MBI.
            - Any other EA / side whose overlap is fully consumed by earlier picks becomes
              automatically Not covered."""
            before_order = self._snapshot_order() if record_history else None
            before_remarks = self._snapshot_remarks() if record_history else None
            touched_keys = set()
            for hid in hids:
                h = self.hits.get(hid)
                if h is None:
                    continue
                mkey = h.mbi_key
                order = self.mbi_order.setdefault(mkey, [])
                if covered:
                    if not h.can_pick and not h.covered:
                        continue
                    if hid not in order:
                        order.append(hid)
                else:
                    if hid in order:
                        order.remove(hid)
                touched_keys.add(mkey)
            if record_history and self._snapshot_order() != before_order:
                self._history.push(before_order, before_remarks)
            for mkey in touched_keys:
                self._resolve_mbi(mkey)
            if self.live_temp_check.isChecked():
                self._sync_temp_layer()
            if self.map_pane.isVisible():
                self._refresh_embed_map(reset_extent=False)

        def _populate_level_combo(self):
            prev = self.level_combo.currentData() or ""
            self.level_combo.blockSignals(True)
            self.level_combo.clear()
            self.level_combo.addItem("All Levels", "")
            levels = sorted({
                (e.mbi_level or "").strip()
                for e in self.mbi_entries.values()
                if e.hits and (e.mbi_level or "").strip()
            })
            for lv in levels:
                self.level_combo.addItem(lv, lv)
            idx = self.level_combo.findData(prev)
            self.level_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.level_combo.setVisible(len(levels) > 0)
            self.level_combo.blockSignals(False)

        def _push_history(self):
            self._history.push(self.mbi_order, self.mbi_remarks)

        def _restore_snapshot(self, order_snap, remarks_snap):
            all_keys = {h.mbi_key for h in self.hits.values()}
            self.mbi_order = {k: list(v) for k, v in order_snap.items() if k in all_keys and v}
            self.mbi_remarks = {k: v for k, v in remarks_snap.items() if k in all_keys and v}
            for mkey in all_keys:
                self._resolve_mbi(mkey)
            if self.live_temp_check.isChecked():
                self._sync_temp_layer()
            if self.map_pane.isVisible():
                self._refresh_embed_map(reset_extent=False)
            self._refresh_all_paint()
            self.update_summary()
            self.update_buttons()
            self.apply_filter()
            self.on_selection_changed()

        def undo(self):
            if self.running or not self.hits or not self._history.can_undo:
                return
            snap = self._history.undo(self.mbi_order, self.mbi_remarks)
            if snap is None:
                return
            self._restore_snapshot(*snap)
            self.log("Undid last change.")

        def redo(self):
            if self.running or not self.hits or not self._history.can_redo:
                return
            snap = self._history.redo(self.mbi_order, self.mbi_remarks)
            if snap is None:
                return
            self._restore_snapshot(*snap)
            self.log("Redid change.")

        def on_item_changed(self, item, column):
            if self._painting or column != COL_ITEM:
                return
            hids = item.data(COL_ITEM, ROLE_HIDS) or ()
            if not hids:
                return
            new_val = item.checkState(COL_ITEM) == Qt.Checked
            self._apply_hit_coverage(hids, new_val, record_history=True)
            self._refresh_all_paint()
            self.update_summary()
            self.update_buttons()
            self.on_selection_changed()

        def set_all_covered(self, covered):
            self._apply_hit_coverage(list(self.hits.keys()), covered, record_history=True)
            self._refresh_all_paint()
            self.update_summary()
            self.update_buttons()
            self.on_selection_changed()

        def _set_items_covered(self, items, covered):
            hids = []
            for it in items:
                hids.extend(it.data(COL_ITEM, ROLE_HIDS) or ())
            if not hids:
                return
            self._apply_hit_coverage(hids, covered, record_history=True)
            self._refresh_all_paint()
            self.update_summary()
            self.update_buttons()
            self.on_selection_changed()

        def toggle_selected_items(self):
            """Toggle coverage on all selected tree row(s) when pressing Space."""
            items = self.tree.selectedItems()
            if not items:
                cur = self.tree.currentItem()
                if cur is not None:
                    items = [cur]
            if not items:
                return False
            hids = []
            for it in items:
                hids.extend(it.data(COL_ITEM, ROLE_HIDS) or ())
            if not hids:
                return False
            # If any selected item has an uncovered pickable hit, cover them; else uncover.
            has_pickable_uncov = any(
                (not self.hits[hid].covered) and self.hits[hid].can_pick
                for hid in hids if hid in self.hits
            )
            has_cov = any(self.hits[hid].covered for hid in hids if hid in self.hits)
            if not has_pickable_uncov and not has_cov:
                return True  # locked (already covered by another EA): consume Space cleanly
            self._set_items_covered(items, has_pickable_uncov)
            return True

        def apply_filter(self, *_args):
            q = self.search_edit.text().strip().lower()
            show = self.show_combo.currentData() or "all"
            want_level = self.level_combo.currentData() or ""
            for i in range(self.tree.topLevelItemCount()):
                top = self.tree.topLevelItem(i)
                hids = top.data(COL_ITEM, ROLE_HIDS) or ()
                cov_n = sum(1 for hid in hids if self.hits[hid].covered)
                mkeys = {self.hits[hid].mbi_key for hid in hids}
                has_rem = any(bool((self.mbi_remarks.get(k) or "").strip()) for k in mkeys)
                if want_level:
                    levels = {(self.hits[hid].mbi_level or "").strip() for hid in hids}
                    if want_level not in levels:
                        top.setHidden(True)
                        continue
                if show == "covered" and cov_n == 0:
                    top.setHidden(True)
                    continue
                if show == "partial":
                    has_rem_geom = any(
                        (self.mbi_rem.get(k, (None, 0.0, 0.0))[1] or 0.0) > SLIVER_M2
                        for k in mkeys
                    )
                    if cov_n == 0 or not has_rem_geom:
                        top.setHidden(True)
                        continue
                if show == "unresolved" and (cov_n > 0 or has_rem):
                    top.setHidden(True)
                    continue
                if show == "remarks" and not has_rem:
                    top.setHidden(True)
                    continue
                if show == "multi_bgy":
                    bgys = {self.hits[hid].bgy_val for hid in hids}
                    if len(bgys) < 2:
                        top.setHidden(True)
                        continue
                if q:
                    rem_text = " ".join((self.mbi_remarks.get(k) or "") for k in mkeys).lower()
                    text = (top.data(COL_ITEM, ROLE_SEARCH) or "") + " " + rem_text
                    top.setHidden(q not in text)
                else:
                    top.setHidden(False)

        def jump_next_unresolved(self, reverse=False):
            """Select, scroll to, and zoom to the next (or previous) unresolved MBI."""
            if self.running or not self.hits:
                return
            n = self.tree.topLevelItemCount()
            if n == 0:
                return

            def _is_unresolved_top(top):
                hids = top.data(COL_ITEM, ROLE_HIDS) or ()
                if not hids:
                    return False
                if any(self.hits[hid].covered for hid in hids):
                    return False
                mkeys = {self.hits[hid].mbi_key for hid in hids}
                return not any(bool((self.mbi_remarks.get(k) or "").strip()) for k in mkeys)

            # Find current top-level row index
            cur = self.tree.currentItem()
            while cur is not None and cur.parent() is not None:
                cur = cur.parent()
            start = self.tree.indexOfTopLevelItem(cur) if cur is not None else -1

            step = -1 if reverse else 1
            indices = [((start + step * (k + 1)) % n) for k in range(n)]
            target = None
            for idx in indices:
                top = self.tree.topLevelItem(idx)
                if not top.isHidden() and _is_unresolved_top(top):
                    target = top
                    break
            if target is None:
                # Check if an unresolved item exists but is hidden by current filter
                for idx in indices:
                    top = self.tree.topLevelItem(idx)
                    if _is_unresolved_top(top):
                        top.setHidden(False)
                        target = top
                        break
            if target is None:
                self.log("All loaded MBIs are already resolved!")
                return

            self.tree.clearSelection()
            target.setSelected(True)
            self.tree.setCurrentItem(target)
            self.tree.scrollToItem(target, QtWidgets.QAbstractItemView.PositionAtCenter)
            self.zoom_to_selection()

        def update_summary(self):
            if not self.hits:
                self.summary.setText(NO_DATA)
                return
            n_mbi = len({h.mbi_fid for h in self.hits.values()})
            n_bgy = len({h.bgy_val for h in self.hits.values()})
            n_ea = len({(h.bgy_val, h.ea_val) for h in self.hits.values()})
            cov_hits = [h for h in self.hits.values() if h.covered]
            cov_mbi = len({h.mbi_fid for h in cov_hits})
            cov_bgy = len({h.bgy_val for h in cov_hits})
            cov_ea = len({(h.bgy_val, h.ea_val) for h in cov_hits})
            self.summary.setText(
                f"{n_mbi:,} MBI(s) · {n_bgy:,} Barangay(s) · {n_ea:,} EA(s) — "
                f"Covered: {cov_mbi:,} MBI(s), {cov_bgy:,} Barangay(s), {cov_ea:,} EA(s)"
            )

        # ──────────────── map highlights, embedded Map View & zoom ────────────────
        def toggle_map_view(self, visible):
            self.map_pane.setVisible(visible)
            if visible:
                sizes = self.splitter.sizes()
                left_w = sizes[0] if sizes and sizes[0] > 0 else LEFT_WIDTH
                rem = max(self.splitter.width() - left_w, 720)
                self.splitter.setSizes([left_w, int(rem * 0.54), int(rem * 0.46)])
                self._refresh_embed_map(reset_extent=not self._embed_zoomed)
                self._update_embed_bands()
            else:
                self._clear_embed_bands()

        def _clear_embed_bands(self):
            for band in self._embed_bands.values():
                try:
                    band.reset(QgsWkbTypes.PolygonGeometry)
                    self.embed_canvas.scene().removeItem(band)
                except Exception:
                    pass
            self._embed_bands = {}

        def _make_embed_band(self, key, stroke, fill, width=2, style=Qt.SolidLine):
            band = QgsRubberBand(self.embed_canvas, QgsWkbTypes.PolygonGeometry)
            band.setColor(QColor(*stroke))
            band.setFillColor(QColor(*fill))
            band.setWidth(width)
            band.setLineStyle(style)
            self._embed_bands[key] = band
            return band

        def _refresh_embed_map(self, reset_extent=False):
            """Render the cut area and/or whole Cut/Uncut EAs in the embedded Map View."""
            if not self.map_pane.isVisible():
                return
            layer = self.mbi_layer
            if layer is None or not self.hits:
                self.embed_canvas.setLayers([])
                self.embed_canvas.refresh()
                return

            mode = self.embed_mode_combo.currentData() or "both"
            self.embed_canvas.setDestinationCrs(layer.crs())

            layers_top_down = []
            if mode in ("both", "cuts"):
                self._embed_cuts_layer = self._build_clipped_layer(
                    layer.crs(), name="_embed_cuts", include_pending=True)
                layers_top_down.append(self._embed_cuts_layer)
            else:
                self._embed_cuts_layer = None

            if mode in ("both", "whole_ea"):
                self._embed_whole_layer = self._build_whole_ea_layer(layer.crs(), name="_embed_whole")
                layers_top_down.append(self._embed_whole_layer)
            else:
                self._embed_whole_layer = None

            # Include base EA layers underneath so surrounding EA boundaries & labels show
            for ea_lyr in self.ea_layers():
                layers_top_down.append(ea_lyr)
            layers_top_down.append(layer)

            self.embed_canvas.setLayers(layers_top_down)
            if reset_extent or not self._embed_zoomed:
                self.reset_embed_zoom()
            else:
                self.embed_canvas.refresh()
            self._update_embed_bands()

        def _zoom_embed_to_items(self, items):
            """Zoom the embedded Map View directly to the given tree item(s)."""
            if not self.map_pane.isVisible() or not items or not self.mbi_entries:
                return
            extent = None
            mode = self.embed_mode_combo.currentData() or "both"
            for it in items:
                for hid in (it.data(COL_ITEM, ROLE_HIDS) or ()):
                    h = self.hits.get(hid)
                    if h is None:
                        continue
                    geom = (
                        h.ea_geom if mode == "whole_ea"
                        else (h.kept_geom if h.covered else (h.inter_geom or self.mbi_entries[h.mbi_fid].geom))
                    )
                    if geom is not None and not geom.isEmpty():
                        box = geom.boundingBox()
                        if extent is None:
                            extent = box
                        else:
                            extent.combineExtentWith(box)
            if extent is None or extent.isEmpty():
                return
            extent.scale(1.4)
            self.embed_canvas.setExtent(extent)
            self._embed_zoomed = True
            self.embed_canvas.refresh()

        def reset_embed_zoom(self):
            """Zoom the embedded Map View to the selected row(s) or all loaded MBIs / EAs."""
            if not self.map_pane.isVisible() or not self.mbi_entries:
                return
            items = self.tree.selectedItems()
            if items:
                self._zoom_embed_to_items(items)
                return
            extent = None
            mode = self.embed_mode_combo.currentData() or "both"
            for entry in self.mbi_entries.values():
                if entry.hits and entry.geom is not None:
                    box = entry.geom.boundingBox()
                    if extent is None:
                        extent = box
                    else:
                        extent.combineExtentWith(box)
            if mode == "whole_ea" and self._embed_whole_layer is not None:
                box = self._embed_whole_layer.extent()
                if not box.isEmpty():
                    extent = box
            if extent is not None and not extent.isEmpty():
                extent.scale(1.35)
                self.embed_canvas.setExtent(extent)
                self._embed_zoomed = True
            self.embed_canvas.refresh()

        def _update_embed_bands(self):
            """Highlight the selected row's MBI / covered cut / available cut inside Map View."""
            self._clear_embed_bands()
            if not self.map_pane.isVisible() or not self.mbi_layer:
                return
            items = self.tree.selectedItems()
            if not items:
                cov_n = sum(1 for h in self.hits.values() if h.covered)
                self.set_hint(
                    self.embed_footer,
                    f"{cov_n:,} EA cut(s) covered — click any row to inspect & zoom."
                    if cov_n else "Click any row to preview its location. Tick EAs to see the cut area live.",
                )
                return

            ea_band = self._make_embed_band("ea", (245, 127, 23, 235), (255, 235, 59, 45),
                                            width=2, style=Qt.DashLine)
            sel_band = self._make_embed_band("sel", (249, 168, 37, 255), (255, 235, 59, 125), width=3)
            seen_mbi, seen_ea, seen_hit = set(), set(), set()
            labels = []
            mbi_extent = None
            for it in items:
                kind = it.data(COL_ITEM, ROLE_KIND)
                show_ea = kind in ("hit", "ea", "bgy")
                for hid in (it.data(COL_ITEM, ROLE_HIDS) or ()):
                    if hid in seen_hit:
                        continue
                    seen_hit.add(hid)
                    h = self.hits[hid]
                    if show_ea and h.ea_uid not in seen_ea and h.ea_geom is not None:
                        seen_ea.add(h.ea_uid)
                        ea_band.addGeometry(QgsGeometry(h.ea_geom), None)
                    if h.mbi_fid not in seen_mbi:
                        seen_mbi.add(h.mbi_fid)
                        entry = self.mbi_entries.get(h.mbi_fid)
                        if entry and entry.geom:
                            sel_band.addGeometry(QgsGeometry(entry.geom), None)
                            box = entry.geom.boundingBox()
                            if mbi_extent is None:
                                mbi_extent = box
                            else:
                                mbi_extent.combineExtentWith(box)
                    geom = h.kept_geom if h.covered else (h.avail_geom if h.can_pick else h.cut_not_cov_geom)
                    if geom is not None:
                        sel_band.addGeometry(QgsGeometry(geom), None)
                    if len(labels) < 3:
                        st = f"✔ Covers {_area_text(h.kept_area)}" if h.covered else (
                            f"Available {_area_text(h.avail_area)}" if h.can_pick else "Not covered (cut)"
                        )
                        labels.append(f"{h.bgy_val} / {h.ea_val} ({st})")
            if mbi_extent is not None and not mbi_extent.isEmpty():
                cur_ext = self.embed_canvas.extent()
                if cur_ext.isEmpty() or not cur_ext.intersects(mbi_extent):
                    mbi_extent.scale(1.6)
                    self.embed_canvas.setExtent(mbi_extent)
                    self._embed_zoomed = True
                    self.embed_canvas.refresh()
            extra = f" (+{len(seen_hit) - len(labels)} more)" if len(seen_hit) > len(labels) else ""
            self.set_hint(self.embed_footer, " · ".join(labels) + extra if labels else "Click any row to preview.")

        def clear_bands(self):
            for band in self._bands.values():
                try:
                    band.reset(QgsWkbTypes.PolygonGeometry)
                    if self.iface and self.iface.mapCanvas():
                        self.iface.mapCanvas().scene().removeItem(band)
                except Exception:
                    pass
            self._bands = {}
            self._clear_embed_bands()

        def _make_band(self, key, stroke, fill, width=2, style=Qt.SolidLine):
            canvas = self.iface.mapCanvas() if self.iface else None
            if canvas is None:
                return None
            band = QgsRubberBand(canvas, QgsWkbTypes.PolygonGeometry)
            band.setColor(QColor(*stroke))
            band.setFillColor(QColor(*fill))
            band.setWidth(width)
            band.setLineStyle(style)
            self._bands[key] = band
            return band

        def on_selection_changed(self):
            self.clear_bands()
            if not self.iface or not self.iface.mapCanvas() or not self.mbi_layer:
                return
            items = self.tree.selectedItems()
            if not items:
                if self.map_pane.isVisible():
                    self._update_embed_bands()
                return
            canvas = self.iface.mapCanvas()
            xform = QgsCoordinateTransform(
                self.mbi_layer.crs(), canvas.mapSettings().destinationCrs(), QgsProject.instance())

            ea_band = self._make_band("ea", (245, 127, 23, 235), (255, 235, 59, 45),
                                      width=2, style=Qt.DashLine)
            sel_band = self._make_band("sel", (249, 168, 37, 255), (255, 235, 59, 125), width=3)
            seen_mbi = set()
            seen_ea = set()
            seen_hit = set()
            for it in items:
                kind = it.data(COL_ITEM, ROLE_KIND)
                show_ea = kind in ("hit", "ea", "bgy")
                for hid in (it.data(COL_ITEM, ROLE_HIDS) or ()):
                    if hid in seen_hit:
                        continue
                    seen_hit.add(hid)
                    h = self.hits[hid]
                    if show_ea and h.ea_uid not in seen_ea and h.ea_geom is not None:
                        seen_ea.add(h.ea_uid)
                        eg = QgsGeometry(h.ea_geom)
                        eg.transform(xform)
                        ea_band.addGeometry(eg, None)
                    if h.mbi_fid not in seen_mbi:
                        seen_mbi.add(h.mbi_fid)
                        entry = self.mbi_entries.get(h.mbi_fid)
                        if entry and entry.geom:
                            g = QgsGeometry(entry.geom)
                            g.transform(xform)
                            sel_band.addGeometry(g, None)
                    geom = (
                        h.kept_geom if h.covered
                        else (h.avail_geom if h.can_pick else h.cut_not_cov_geom)
                    )
                    if geom is not None:
                        g = QgsGeometry(geom)
                        g.transform(xform)
                        sel_band.addGeometry(g, None)
            if self.map_pane.isVisible():
                self._update_embed_bands()

        def on_item_clicked(self, item, col):
            if col == COL_REMARKS and item.data(COL_ITEM, ROLE_KIND) == "mbi":
                self._edit_remarks_for_items([item])

        def on_double_click(self, item, col):
            if col == COL_REMARKS:
                if item.data(COL_ITEM, ROLE_KIND) != "mbi":
                    self._edit_remarks_for_items([item])
                return
            self.zoom_to_items([item])

        def zoom_to_selection(self):
            self.zoom_to_items(self.tree.selectedItems())

        def zoom_to_items(self, items):
            if not items or not self.mbi_layer:
                return
            if self.map_pane.isVisible():
                self._zoom_embed_to_items(items)
            if not self.iface or not self.iface.mapCanvas():
                return
            canvas = self.iface.mapCanvas()
            xform = QgsCoordinateTransform(
                self.mbi_layer.crs(), canvas.mapSettings().destinationCrs(), QgsProject.instance())
            extent = None
            mbi_fids = set()
            for it in items:
                for hid in (it.data(COL_ITEM, ROLE_HIDS) or ()):
                    h = self.hits[hid]
                    mbi_fids.add(h.mbi_fid)
                    geom = h.inter_geom if h.inter_geom is not None else self.mbi_entries[h.mbi_fid].geom
                    if geom is not None:
                        box = xform.transformBoundingBox(geom.boundingBox())
                        if extent is None:
                            extent = box
                        else:
                            extent.combineExtentWith(box)
            if extent is None:
                return
            extent.scale(1.4)
            canvas.setExtent(extent)
            canvas.refresh()
            if mbi_fids:
                canvas.flashFeatureIds(self.mbi_layer, list(mbi_fids))

        def show_context_menu(self, pos):
            items = self.tree.selectedItems()
            clicked = self.tree.itemAt(pos)
            if clicked is not None and clicked not in items:
                items = [clicked]
            menu = QtWidgets.QMenu(self)
            if items:
                menu.addAction("Mark selected as Covered",
                               lambda: self._set_items_covered(items, True))
                menu.addAction("Mark selected as Not Covered",
                               lambda: self._set_items_covered(items, False))
                menu.addAction("Add / Edit Remarks…",
                               lambda: self._edit_remarks_for_items(items))
                menu.addAction("Clear Remarks",
                               lambda: self._clear_remarks_for_items(items))
                menu.addSeparator()
                menu.addAction(QgsApplication.getThemeIcon("/mActionZoomToSelected.svg"),
                               "Zoom to selected", lambda: self.zoom_to_items(items))
                menu.addAction("Select MBI on map",
                               lambda: self._select_on_map(items, target="mbi"))
                menu.addAction("Select EA on map",
                               lambda: self._select_on_map(items, target="ea"))
                menu.addSeparator()
                menu.addAction("Copy MBI ID (Ctrl+C)",
                               lambda: self._copy_uuids_for_items(items))
                menu.addAction("Copy All MBI IDs", self.copy_all_uuids)
                menu.addSeparator()
            elif self.mbi_entries:
                menu.addAction("Copy All MBI IDs", self.copy_all_uuids)
                menu.addSeparator()
            menu.addAction("Expand all", self.tree.expandAll)
            menu.addAction("Collapse all", self.tree.collapseAll)
            menu.exec_(self.tree.viewport().mapToGlobal(pos))

        def _mbi_keys_for_items(self, items):
            keys = []
            for it in items:
                for hid in (it.data(COL_ITEM, ROLE_HIDS) or ()):
                    mk = self.hits[hid].mbi_key
                    if mk not in keys:
                        keys.append(mk)
            return keys

        def _edit_remarks_for_items(self, items):
            keys = self._mbi_keys_for_items(items)
            if not keys:
                return
            current = self.mbi_remarks.get(keys[0], "") if len(keys) == 1 else ""
            prompt = (
                f"Enter remarks for MBI {keys[0]} (recorded on all its EAs):"
                if len(keys) == 1
                else f"Enter remarks for {len(keys):,} selected MBI(s):"
            )
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle("MBI Remarks")
            dlg.setMinimumWidth(440)
            vlay = QtWidgets.QVBoxLayout(dlg)
            vlay.addWidget(QtWidgets.QLabel(prompt))

            preset_row = QtWidgets.QHBoxLayout()
            preset_row.addWidget(QtWidgets.QLabel("Preset:"))
            preset_combo = QtWidgets.QComboBox()
            preset_combo.addItem("— Choose a standard remark —", "")
            for p in REMARKS_PRESETS:
                preset_combo.addItem(p, p)
            preset_row.addWidget(preset_combo, 1)
            vlay.addLayout(preset_row)

            edit = QtWidgets.QLineEdit(current)
            edit.setPlaceholderText("Type custom remarks or pick a preset above…")
            edit.setClearButtonEnabled(True)
            vlay.addWidget(edit)

            def _apply_preset(idx):
                val = preset_combo.itemData(idx) or ""
                if val:
                    edit.setText(val)
                    edit.setFocus()

            preset_combo.currentIndexChanged.connect(_apply_preset)

            btns = QtWidgets.QDialogButtonBox(
                QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
            )
            btns.accepted.connect(dlg.accept)
            btns.rejected.connect(dlg.reject)
            vlay.addWidget(btns)

            if dlg.exec_() != QtWidgets.QDialog.Accepted:
                return
            cleaned = edit.text().strip()
            self._push_history()
            for mk in keys:
                if cleaned:
                    self.mbi_remarks[mk] = cleaned
                else:
                    self.mbi_remarks.pop(mk, None)
            if self.live_temp_check.isChecked():
                self._sync_temp_layer()
            if self.map_pane.isVisible():
                self._refresh_embed_map(reset_extent=False)
            self._refresh_all_paint()
            self.update_buttons()
            self.apply_filter()
            self.log(f"Updated remarks for {len(keys):,} MBI(s).")

        def _clear_remarks_for_items(self, items):
            keys = self._mbi_keys_for_items(items)
            if not keys:
                return
            self._push_history()
            for mk in keys:
                self.mbi_remarks.pop(mk, None)
            if self.live_temp_check.isChecked():
                self._sync_temp_layer()
            if self.map_pane.isVisible():
                self._refresh_embed_map(reset_extent=False)
            self._refresh_all_paint()
            self.update_buttons()
            self.apply_filter()
            self.log(f"Cleared remarks for {len(keys):,} MBI(s).")

        def _copy_uuids_for_items(self, items):
            uuids = []
            for it in items:
                for hid in (it.data(COL_ITEM, ROLE_HIDS) or ()):
                    u = (self.hits[hid].mbi_uuid or "").strip()
                    if u and u not in uuids:
                        uuids.append(u)
            if not uuids:
                return
            QtWidgets.QApplication.clipboard().setText("\n".join(uuids))
            self.log(f"Copied {len(uuids):,} UUID(s) to clipboard.")

        def copy_selected_uuids(self):
            self._copy_uuids_for_items(self.tree.selectedItems())

        def copy_all_uuids(self):
            uuids = []
            for entry in self.mbi_entries.values():
                if entry.hits:
                    u = (entry.uuid or "").strip()
                    if u and u not in uuids:
                        uuids.append(u)
            if not uuids:
                return
            QtWidgets.QApplication.clipboard().setText("\n".join(uuids))
            self.log(f"Copied all {len(uuids):,} loaded UUID(s) to clipboard.")

        def _select_on_map(self, items, target="mbi"):
            prj = QgsProject.instance()
            if target == "mbi":
                layer = self.mbi_layer
                if layer is None:
                    return
                fids = sorted({self.hits[hid].mbi_fid for it in items
                               for hid in (it.data(COL_ITEM, ROLE_HIDS) or ())})
                layer.selectByIds(fids)
                self.log(f"Selected {len(fids):,} MBI feature(s) in '{layer.name()}'.")
            else:
                by_layer = {}
                for it in items:
                    for hid in (it.data(COL_ITEM, ROLE_HIDS) or ()):
                        h = self.hits[hid]
                        by_layer.setdefault(h.ea_layer_id, set()).add(h.ea_fid)
                total = 0
                for lid, fids in by_layer.items():
                    lyr = prj.mapLayer(lid)
                    if lyr is not None:
                        lyr.selectByIds(sorted(fids))
                        total += len(fids)
                self.log(f"Selected {total:,} EA feature(s) across {len(by_layer)} layer(s).")

        # ──────────────── outputs: clipped MBI cuts, whole Cut/Uncut EAs, new-file save ────────────────
        def _rgba_str(self, qcolor, alpha):
            return f"{qcolor.red()},{qcolor.green()},{qcolor.blue()},{alpha}"

        def _style_clipped_layer(self, layer):
            """Three-category layer style (+ Yellow highlight when selected):
            Green = Covered, Red = Not Covered, Purple = Pending (no EA selected yet)."""
            sym_cov = QgsFillSymbol.createSimple({
                "color": "67,160,71,160",
                "outline_color": "27,94,32,255",
                "outline_width": "0.7",
                "outline_style": "solid",
            })
            sym_nc = QgsFillSymbol.createSimple({
                "color": "229,57,53,135",
                "outline_color": "183,28,28,255",
                "outline_width": "0.8",
                "outline_style": "solid",
            })
            sym_pend = QgsFillSymbol.createSimple({
                "color": "142,36,170,130",
                "outline_color": "74,20,140,255",
                "outline_width": "0.8",
                "outline_style": "solid",
            })
            layer.setRenderer(QgsCategorizedSymbolRenderer(STATUS_FIELD, [
                QgsRendererCategory(STATUS_COVERED, sym_cov, "Covered"),
                QgsRendererCategory(STATUS_NOT_COVERED, sym_nc, "Not Covered"),
                QgsRendererCategory(STATUS_PENDING, sym_pend, "No EA Selected"),
            ]))

        def _style_whole_ea_layer(self, layer):
            """Neutral outline-only style for Whole EAs so only the MBI polygons carry the
            Green / Red / Purple coverage colors."""
            sym = QgsFillSymbol.createSimple({
                "color": "0,0,0,0",
                "style": "no",
                "outline_color": "90,98,110,210",
                "outline_width": "0.5",
                "outline_style": "solid",
            })
            from qgis.core import QgsSingleSymbolRenderer
            layer.setRenderer(QgsSingleSymbolRenderer(sym))

        def _build_clipped_layer(self, crs, name=CLIPPED_LAYER_NAME, include_pending=False, for_save=False, saved_at=None):
            """Memory layer of every Covered and Not-Covered MBI–EA cut, copying all original
            MBI attributes plus the EA's Barangay, EA, area, share, and coverage_status.
            When include_pending=True (for live map previews), uncovered MBI remainders are
            also included in each MBI's unique hatched color.
            When for_save=True, the original 'geocode' column is renamed to 'old_geocode',
            the assigned EA column is saved as 'geocode', and 'saved_at' records the save date/time."""
            uri = "MultiPolygon" + (f"?crs={crs.authid()}" if crs.authid() else "")
            out = QgsVectorLayer(uri, name, "memory")
            out.setCrs(crs)

            assigned_field_name = "geocode" if for_save else ASSIGNED_EA_FIELD
            saved_at_val = (saved_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")) if for_save else None
            has_old_geocode = (
                self.mbi_fields is not None
                and any(fld.name().lower() == "old_geocode" for fld in self.mbi_fields)
            )

            # Copy original MBI fields (skipping 'fid' so GPKG doesn't clash on primary key)
            base_fields = []
            base_src_indices = []
            existing_low = set()
            if self.mbi_fields is not None:
                for idx, fld in enumerate(self.mbi_fields):
                    low = fld.name().lower()
                    if low == "fid":
                        continue
                    if for_save and low == ASSIGNED_EA_FIELD.lower():
                        continue
                    if for_save and low == "geocode":
                        if has_old_geocode or "old_geocode" in existing_low:
                            continue
                        nf = QgsField(fld)
                        nf.setName("old_geocode")
                        base_fields.append(nf)
                        base_src_indices.append(idx)
                        existing_low.add("old_geocode")
                        continue
                    if low in existing_low:
                        continue
                    base_fields.append(QgsField(fld))
                    base_src_indices.append(idx)
                    existing_low.add(low)

            extra_defs = [
                (assigned_field_name, QVariant.String),
                (STATUS_FIELD, QVariant.String),
                ("remarks", QVariant.String),
            ]
            if for_save:
                extra_defs.append(("saved_at", QVariant.String))
            out_fields = list(base_fields)
            for ename, etype in extra_defs:
                if ename.lower() not in existing_low:
                    out_fields.append(QgsField(ename, etype))
                    existing_low.add(ename.lower())

            out.dataProvider().addAttributes(out_fields)
            out.updateFields()
            name_to_idx = {f.name().lower(): i for i, f in enumerate(out.fields())}
            feats = []

            def _pick_src_attrs(entry, bgy_val):
                target = bgy_val.strip().lower()
                if len(entry.all_fids) > 1 and target:
                    for fid in entry.all_fids:
                        if (entry.fid_bgy.get(fid) or "").strip().lower() == target:
                            return entry.fid_attrs.get(fid)
                return entry.fid_attrs.get(entry.fid)

            def _add_feat(h, geom, status):
                if geom is None or geom.isEmpty():
                    return
                entry = self.mbi_entries.get(h.mbi_fid)
                g = QgsGeometry(geom)
                g.convertToMultiType()
                f = QgsFeature(out.fields())
                f.setGeometry(g)
                attrs = [None] * len(out.fields())
                src = _pick_src_attrs(entry, h.bgy_val) if entry is not None else None
                if src is not None:
                    for out_i, src_i in enumerate(base_src_indices):
                        if src_i < len(src):
                            attrs[out_i] = src[src_i]
                is_cov = (status == STATUS_COVERED)
                updates = {
                    assigned_field_name.lower(): h.ea_geocode,
                    STATUS_FIELD.lower(): status,
                    "remarks": (self.mbi_remarks.get(h.mbi_key) or "").strip() or None,
                }
                if for_save:
                    updates["saved_at"] = saved_at_val
                if "ea_role" in name_to_idx:
                    updates["ea_role"] = "Covers" if is_cov else "Releases"
                for k, v in updates.items():
                    if k in name_to_idx:
                        attrs[name_to_idx[k]] = v
                f.setAttributes(attrs)
                feats.append(f)

            def _add_pending_entry(entry, rem_geom):
                if rem_geom is None or rem_geom.isEmpty():
                    return
                mkey = self._mbi_key_for_entry(entry)
                remark = (self.mbi_remarks.get(mkey) or "").strip() or None
                untouched = not any(h.covered for h in entry.hits)

                if untouched and entry.hits:
                    # Record EVERY intersecting EA of this untouched MBI (not just 1 row)
                    st = STATUS_NOT_COVERED if remark else STATUS_PENDING
                    for h in entry.hits:
                        geom_use = h.inter_geom if (h.inter_geom is not None and not h.inter_geom.isEmpty()) else entry.geom
                        _add_feat(h, geom_use, st)
                    return

                # Partially covered MBI: record its uncovered remainder
                g = QgsGeometry(rem_geom)
                g.convertToMultiType()
                f = QgsFeature(out.fields())
                f.setGeometry(g)
                attrs = [None] * len(out.fields())
                src = entry.fid_attrs.get(entry.fid)
                if src is not None:
                    for out_i, src_i in enumerate(base_src_indices):
                        if src_i < len(src):
                            attrs[out_i] = src[src_i]
                updates = {
                    assigned_field_name.lower(): None,
                    STATUS_FIELD.lower(): STATUS_NOT_COVERED if remark else STATUS_PENDING,
                    "remarks": remark,
                }
                if for_save:
                    updates["saved_at"] = saved_at_val
                for k, v in updates.items():
                    if k in name_to_idx:
                        attrs[name_to_idx[k]] = v
                f.setAttributes(attrs)
                feats.append(f)

            # 1. Not-covered cuts first (underneath), 2. uncovered MBI remainders (purple),
            #    3. covered cuts on top (green).
            for h in self.hits.values():
                if h.cut_not_cov_geom is not None and h.cut_not_cov_area > SLIVER_M2:
                    _add_feat(h, h.cut_not_cov_geom, STATUS_NOT_COVERED)
            seen_keys = set()
            for entry in self.mbi_entries.values():
                if not entry.hits:
                    continue
                mkey = self._mbi_key_for_entry(entry)
                if mkey in seen_keys:
                    continue
                seen_keys.add(mkey)
                has_rem = bool((self.mbi_remarks.get(mkey) or "").strip())
                if not include_pending and not has_rem:
                    continue
                rem_geom, rem_area, _cov_share = self.mbi_rem.get(mkey, (entry.geom, entry.area, 0.0))
                if rem_geom is not None and rem_area > SLIVER_M2:
                    _add_pending_entry(entry, rem_geom)
            for h in self.hits.values():
                if h.covered:
                    geom = h.kept_geom if h.kept_geom is not None else h.inter_geom
                    _add_feat(h, geom, STATUS_COVERED)

            out.dataProvider().addFeatures(feats)
            out.updateExtents()
            self._style_clipped_layer(out)
            return out

        def _build_whole_ea_layer(self, crs, name=WHOLE_EA_LAYER_NAME):
            """Memory layer of the whole intersecting EA polygons showing each EA after cutting
            out any MBI area covered by another EA (Uncut vs Cut)."""
            uri = "MultiPolygon" + (f"?crs={crs.authid()}" if crs.authid() else "")
            out = QgsVectorLayer(uri, name, "memory")
            out.setCrs(crs)
            fields = [
                QgsField("barangay", QVariant.String),
                QgsField("ea", QVariant.String),
                QgsField("ea_layer", QVariant.String),
                QgsField("ea_status", QVariant.String),
                QgsField("ea_style_key", QVariant.String),
                QgsField("orig_area_m2", QVariant.Double),
                QgsField("final_area_m2", QVariant.Double),
                QgsField("cut_out_m2", QVariant.Double),
                QgsField("covered_mbis", QVariant.Int),
                QgsField("released_mbis", QVariant.Int),
            ]
            out.dataProvider().addAttributes(fields)
            out.updateFields()

            by_ea = {}
            for h in self.hits.values():
                by_ea.setdefault(h.ea_uid, []).append(h)

            feats = []
            for uid, hs in by_ea.items():
                orig_geom = hs[0].ea_geom
                if orig_geom is None or orig_geom.isEmpty():
                    continue
                orig_area = _area(orig_geom, self.da)
                kept_hits = [h for h in hs if h.covered]
                rel_hits = [
                    h for h in hs
                    if h.cut_not_cov_geom is not None and h.cut_not_cov_area > SLIVER_M2
                ]
                if rel_hits:
                    rel_geoms = [h.cut_not_cov_geom for h in rel_hits]
                    rel_union = rel_geoms[0] if len(rel_geoms) == 1 else QgsGeometry.unaryUnion(rel_geoms)
                    final_geom = _polygonal(orig_geom.difference(rel_union))
                    ea_status = EA_STATUS_CUT_COV if kept_hits else EA_STATUS_CUT_REL
                    ea_style_key = "covered" if kept_hits else "not_covered"
                else:
                    final_geom = orig_geom
                    ea_status = EA_STATUS_UNCUT_COV if kept_hits else EA_STATUS_PENDING
                    ea_style_key = "covered" if kept_hits else "pending"

                if final_geom is None or final_geom.isEmpty():
                    continue
                final_area = _area(final_geom, self.da)
                cut_out = max(orig_area - final_area, 0.0)
                g = QgsGeometry(final_geom)
                g.convertToMultiType()
                f = QgsFeature(out.fields())
                f.setGeometry(g)
                f.setAttributes([
                    hs[0].bgy_val,
                    hs[0].ea_val,
                    hs[0].ea_layer_name,
                    ea_status,
                    ea_style_key,
                    round(orig_area, 2),
                    round(final_area, 2),
                    round(cut_out, 2),
                    len(kept_hits),
                    len(rel_hits),
                ])
                feats.append(f)

            out.dataProvider().addFeatures(feats)
            out.updateExtents()
            self._style_whole_ea_layer(out)
            return out

        def _build_summary_layer(self, crs, name="mbi_summary"):
            """Non-destructive copy of the loaded MBI rows with assigned_bgy, assigned_ea, and
            coverage_status updated (original MBI layer is never edited)."""
            uri = "MultiPolygon" + (f"?crs={crs.authid()}" if crs.authid() else "")
            out = QgsVectorLayer(uri, name, "memory")
            out.setCrs(crs)

            base_fields, base_src_indices, existing_low = [], [], set()
            if self.mbi_fields is not None:
                for idx, fld in enumerate(self.mbi_fields):
                    low = fld.name().lower()
                    if low == "fid" or low in existing_low:
                        continue
                    base_fields.append(QgsField(fld))
                    base_src_indices.append(idx)
                    existing_low.add(low)
            out_fields = list(base_fields)
            for fname in (ASSIGNED_BGY_FIELD, ASSIGNED_EA_FIELD, STATUS_FIELD, "remarks"):
                if fname.lower() not in existing_low:
                    out_fields.append(QgsField(fname, QVariant.String))
                    existing_low.add(fname.lower())
            out.dataProvider().addAttributes(out_fields)
            out.updateFields()
            name_to_idx = {f.name().lower(): i for i, f in enumerate(out.fields())}

            feats = []
            for entry in self.mbi_entries.values():
                if not entry.hits or entry.geom is None:
                    continue
                mkey = self._mbi_key_for_entry(entry)
                rem_geom, _rem_area, _cov_share = self.mbi_rem.get(mkey, (None, 0.0, 0.0))
                chosen_all = [h for h in entry.hits if h.covered]
                multi_row = len(entry.all_fids) > 1
                for fid in entry.all_fids:
                    row_bgy = (entry.fid_bgy.get(fid) or "").strip().lower()
                    if multi_row and row_bgy:
                        chosen = [h for h in chosen_all if h.bgy_val.strip().lower() == row_bgy]
                    else:
                        chosen = chosen_all
                    row_hits = [
                        h for h in entry.hits
                        if not (multi_row and row_bgy) or h.bgy_val.strip().lower() == row_bgy
                    ]
                    bgys, eas = [], []
                    for h in chosen:
                        if h.bgy_val and h.bgy_val not in bgys:
                            bgys.append(h.bgy_val)
                    for h in (chosen if chosen else row_hits):
                        if h.ea_geocode and h.ea_geocode not in eas:
                            eas.append(h.ea_geocode)
                    if not chosen:
                        status = STATUS_NOT_COVERED
                    elif rem_geom is None:
                        status = STATUS_COVERED
                    else:
                        status = STATUS_PARTIAL

                    g = QgsGeometry(entry.geom)
                    g.convertToMultiType()
                    f = QgsFeature(out.fields())
                    f.setGeometry(g)
                    attrs = [None] * len(out.fields())
                    src = entry.fid_attrs.get(fid)
                    if src is not None:
                        for out_i, src_i in enumerate(base_src_indices):
                            if src_i < len(src):
                                attrs[out_i] = src[src_i]
                    attrs[name_to_idx[ASSIGNED_BGY_FIELD.lower()]] = ",".join(bgys) or None
                    attrs[name_to_idx[ASSIGNED_EA_FIELD.lower()]] = ",".join(eas) or None
                    attrs[name_to_idx[STATUS_FIELD.lower()]] = status
                    attrs[name_to_idx["remarks"]] = (self.mbi_remarks.get(mkey) or "").strip() or None
                    if "ea_role" in name_to_idx:
                        attrs[name_to_idx["ea_role"]] = "Covers" if chosen else "Releases"
                    f.setAttributes(attrs)
                    feats.append(f)

            out.dataProvider().addFeatures(feats)
            out.updateExtents()
            return out

        def _remove_temp_layers(self):
            prj = QgsProject.instance()
            ids = set()
            for lid in (self._temp_layer_id, self._whole_ea_layer_id):
                if lid and prj.mapLayer(lid) is not None:
                    ids.add(lid)
            for name in (CLIPPED_LAYER_NAME, WHOLE_EA_LAYER_NAME):
                for lyr in prj.mapLayersByName(name):
                    if lyr.dataProvider().name() == "memory":
                        ids.add(lyr.id())
            if ids:
                prj.removeMapLayers(list(ids))
            self._temp_layer_id = None
            self._whole_ea_layer_id = None

        def _upsert_memory_layer(self, attr_name, layer_name, fresh):
            prj = QgsProject.instance()
            cur_id = getattr(self, attr_name)
            existing = prj.mapLayer(cur_id) if cur_id else None
            if existing is None or existing.dataProvider().name() != "memory":
                matches = [l for l in prj.mapLayersByName(layer_name)
                           if l.dataProvider().name() == "memory"]
                existing = matches[0] if matches else None

            if existing is not None:
                # Replace if field schema changed, otherwise update in place
                if existing.fields().names() == fresh.fields().names():
                    existing.dataProvider().truncate()
                    existing.dataProvider().addFeatures(list(fresh.getFeatures()))
                    existing.setRenderer(fresh.renderer().clone())
                    existing.updateExtents()
                    existing.triggerRepaint()
                    setattr(self, attr_name, existing.id())
                    return
                prj.removeMapLayers([existing.id()])

            prj.addMapLayer(fresh)
            setattr(self, attr_name, fresh.id())

        def _on_live_temp_toggled(self, checked):
            if checked and self.hits:
                self._sync_temp_layer()
            elif not checked:
                self._remove_temp_layers()

        def _on_map_view_changed(self, *_args):
            if self.live_temp_check.isChecked() and self.hits:
                self._sync_temp_layer()

        def _sync_temp_layer(self):
            """Keep temporary memory layer(s) updated on the QGIS map canvas according to
            the chosen Map View mode. Original MBI & EA layers are never modified."""
            layer = self.mbi_layer
            if layer is None:
                return
            prj = QgsProject.instance()
            mode = self.map_view_combo.currentData() or "both"
            want_cuts = mode in ("both", "cuts")
            want_whole = mode in ("both", "whole_ea")

            if want_whole and self.hits:
                self._upsert_memory_layer(
                    "_whole_ea_layer_id", WHOLE_EA_LAYER_NAME,
                    self._build_whole_ea_layer(layer.crs()),
                )
            elif self._whole_ea_layer_id and prj.mapLayer(self._whole_ea_layer_id) is not None:
                prj.removeMapLayers([self._whole_ea_layer_id])
                self._whole_ea_layer_id = None

            if want_cuts and self.hits:
                self._upsert_memory_layer(
                    "_temp_layer_id", CLIPPED_LAYER_NAME,
                    self._build_clipped_layer(layer.crs(), include_pending=True),
                )
            elif self._temp_layer_id and prj.mapLayer(self._temp_layer_id) is not None:
                prj.removeMapLayers([self._temp_layer_id])
                self._temp_layer_id = None

        def clear_choices(self):
            """Clear all temporary EA selections and remarks (asking Save / Discard / Cancel first)."""
            if self.running or not self.hits:
                return
            if not self._confirm_save_or_discard("clearing all choices"):
                return
            self._push_history()
            self.mbi_remarks = {}
            self._apply_hit_coverage(list(self.hits.keys()), False)
            self._refresh_all_paint()
            self.update_summary()
            self.update_buttons()
            self.apply_filter()
            self.on_selection_changed()
            self.log("Cleared all EA selections and remarks.")

        def save_draft(self):
            """Save current EA selections and remarks to a .mbi_draft.json file so work can
            be resumed later even when some MBIs are still unresolved."""
            if self.running or not self.hits:
                return
            file_stem = self._sanitize_file_stem(
                self.filename_edit.text().strip() or self._suggested_file_stem()
            )
            folder = self.folder_widget.filePath().strip()
            default_path = os.path.join(folder or "", f"{file_stem}{DRAFT_EXTENSION}")
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save Draft", default_path, f"MBI Draft (*{DRAFT_EXTENSION});;JSON (*.json)",
            )
            if not path:
                return
            if not path.lower().endswith(".json"):
                path += DRAFT_EXTENSION
            try:
                layer = self.mbi_layer
                draft = _model.serialize_draft(
                    self.mbi_order, self.mbi_remarks, self.hits,
                    mbi_layer_name=layer.name() if layer is not None else "",
                    filename=file_stem,
                    folder=folder,
                )
                _model.save_draft_file(path, draft)
                n_sel = sum(len(v) for v in draft["selections"].values())
                n_rem = len(draft["remarks"])
                self.log(f"Saved draft: {path} ({n_sel:,} EA pick(s), {n_rem:,} remark(s))")
                QtWidgets.QMessageBox.information(
                    self, DIALOG_TITLE,
                    f"Draft saved:\n{os.path.basename(path)}\n\n"
                    f"• {n_sel:,} EA selection(s)\n"
                    f"• {n_rem:,} MBI remark(s)\n\n"
                    "Load the same MBI & EA layers later and click 'Resume Draft' to continue.",
                )
            except Exception as exc:
                self.log(f"ERROR saving draft: {exc}")
                QtWidgets.QMessageBox.critical(self, DIALOG_TITLE, f"Could not save draft:\n{exc}")

        def load_draft(self):
            """Restore EA selections and remarks from a saved .mbi_draft.json file."""
            if self.running or not self.hits:
                return
            start_dir = self.folder_widget.filePath().strip() or ""
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Resume Saved Draft", start_dir, f"MBI Draft (*{DRAFT_EXTENSION});;JSON (*.json)",
            )
            if not path:
                return
            try:
                draft = _model.load_draft_file(path)
                valid_keys = {h.mbi_key for h in self.hits.values()}
                new_order, new_remarks, stats = _model.match_draft_to_hits(draft, self.hits, valid_keys)
                self._push_history()
                self._restore_snapshot(new_order, new_remarks)
                if draft.get("folder") and os.path.isdir(draft["folder"]) and not self.folder_widget.filePath().strip():
                    self.folder_widget.setFilePath(draft["folder"])
                if draft.get("filename") and not self._filename_user_edited:
                    self.filename_edit.setText(draft["filename"])
                missed_note = ""
                if stats["missed_picks"] or stats["missed_remarks"]:
                    missed_note = (
                        f"\n\nSkipped (not found in currently loaded layers): "
                        f"{stats['missed_picks']:,} EA pick(s), {stats['missed_remarks']:,} remark(s)."
                    )
                self.log(
                    f"Resumed draft '{os.path.basename(path)}': "
                    f"{stats['matched_picks']:,} EA pick(s), {stats['matched_remarks']:,} remark(s)."
                )
                QtWidgets.QMessageBox.information(
                    self, DIALOG_TITLE,
                    f"Resumed draft '{os.path.basename(path)}':\n\n"
                    f"• Restored {stats['matched_picks']:,} EA selection(s)\n"
                    f"• Restored {stats['matched_remarks']:,} MBI remark(s)"
                    + missed_note,
                )
            except Exception as exc:
                self.log(f"ERROR loading draft: {exc}")
                QtWidgets.QMessageBox.critical(self, DIALOG_TITLE, f"Could not load draft:\n{exc}")

        def _confirm_geocode_qa(self, rows, action_label):
            """Warn if any row has a blank or non-14-digit old_geocode / geocode.
            Returns True to proceed, False to cancel."""
            warnings = _model.validate_geocodes_in_rows(rows)
            if not warnings:
                return True
            msg = (
                "Geocode QA Check found potential issues:\n\n• "
                + "\n• ".join(warnings)
                + f"\n\nDo you want to proceed with {action_label} anyway?"
            )
            ans = QtWidgets.QMessageBox.warning(
                self, f"{DIALOG_TITLE} — Geocode QA", msg,
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel,
                QtWidgets.QMessageBox.Cancel,
            )
            return ans == QtWidgets.QMessageBox.Yes

        def _update_pending_gsheet_ui(self):
            n_batches, n_rows = _mbi_gsheet.pending_counts()
            has_pending = n_batches > 0
            self.gsheet_pending_label.setVisible(has_pending)
            self.gsheet_retry_btn.setVisible(has_pending)
            if has_pending:
                self.gsheet_pending_label.setText(
                    f"Pending: {n_batches} save(s), {n_rows:,} row(s) — auto-sends when online"
                )

        def _flush_pending_gsheet_async(self, manual=False):
            """Send any queued offline batches in a background thread (shared with plugin.py)."""
            n_batches, _ = _mbi_gsheet.pending_counts()
            if n_batches == 0:
                self._update_pending_gsheet_ui()
                return
            if manual:
                self.gsheet_retry_btn.setEnabled(False)

            def _on_done(sent_batches, sent_rows, last_err):
                try:
                    self._gsheet_sync_done.emit(sent_batches, sent_rows, last_err if manual else "")
                except RuntimeError:
                    pass

            started = _mbi_gsheet.flush_pending_async(on_done=_on_done)
            if not started and manual:
                self.gsheet_retry_btn.setEnabled(True)

        def _on_gsheet_sync_done(self, sent_batches, sent_rows, manual_err):
            self.gsheet_retry_btn.setEnabled(True)
            self._update_pending_gsheet_ui()
            if sent_batches > 0:
                self.log(
                    f"Auto-sent {sent_rows:,} pending row(s) ({sent_batches} queued save(s)) "
                    f"to Google Sheets 'Responses'."
                )
            elif manual_err:
                self.log(f"Still offline — pending rows remain queued ({manual_err}).")

        def _send_rows_to_google_sheet(self, rows, file_name):
            """Send pre-built 16-column rows immediately; queue if offline."""
            if not rows:
                return "empty", 0, None, ""
            ok, n_sent, start_row, err = _mbi_gsheet.post_rows(rows)
            if ok:
                _mbi_gsheet.record_submitted(file_name, rows)
                # Also flush any earlier pending offline batches now that internet is available
                self._flush_pending_gsheet_async()
                return "sent", n_sent, start_row, ""
            # Offline or network failure: save to persistent pending queue for auto-retry
            _mbi_gsheet.enqueue_batch(file_name, rows)
            self._update_pending_gsheet_ui()
            return "pending", len(rows), None, err

        def submit_to_google_sheets(self):
            """Dedicated Submit button: sends the latest saved .gpkg (or lets the user pick a
            saved .gpkg file) to Google Sheets ('Responses') with duplicate-submission protection."""
            if self.running:
                return

            # Block submitting stale data if there are unsaved edits in the current session
            if self.hits and self._has_unsaved_edits():
                QtWidgets.QMessageBox.warning(
                    self, DIALOG_TITLE,
                    "You have unsaved edits.\n\n"
                    "Please click Save Results first so your saved file is up to date before submitting.",
                )
                return

            gpkg_path = ""
            if self._last_saved_path and os.path.isfile(self._last_saved_path):
                if self._last_submitted_path == self._last_saved_path:
                    ans = QtWidgets.QMessageBox.question(
                        self, DIALOG_TITLE,
                        f"'{os.path.basename(self._last_saved_path)}' was already submitted.\n\n"
                        "Would you like to choose a different saved .gpkg file to submit?",
                        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    )
                    if ans != QtWidgets.QMessageBox.Yes:
                        return
                else:
                    gpkg_path = self._last_saved_path

            if not gpkg_path:
                start_dir = self.folder_widget.filePath().strip() or ""
                gpkg_path, _ = QtWidgets.QFileDialog.getOpenFileName(
                    self, "Choose Saved MBI GeoPackage to Submit",
                    start_dir, "GeoPackage (*.gpkg)",
                )
                if not gpkg_path:
                    return

            file_name = os.path.basename(gpkg_path)
            src_layer = QgsVectorLayer(gpkg_path, file_name, "ogr")
            if not src_layer.isValid():
                QtWidgets.QMessageBox.warning(
                    self, DIALOG_TITLE, f"Could not open '{file_name}' as a valid GeoPackage layer.")
                return

            submitter = self.submitted_by_edit.text().strip() or _mbi_gsheet.default_submitted_by()
            self._save_submitted_by_pref()
            rows = _mbi_gsheet.build_rows_from_layer(
                src_layer, submitted_by=submitter, source_file=file_name
            )
            if not rows:
                QtWidgets.QMessageBox.information(
                    self, DIALOG_TITLE, f"'{file_name}' has no rows to submit.")
                return
            if not self._confirm_geocode_qa(rows, "submitting to Google Sheets"):
                return

            # Duplicate-submission protection (checks both already-submitted history & pending queue)
            prior = _mbi_gsheet.find_submitted(rows)
            if prior is not None:
                if prior["status"] == "pending":
                    QtWidgets.QMessageBox.information(
                        self, DIALOG_TITLE,
                        f"These exact rows from '{file_name}' are already in the Pending queue "
                        f"(queued {prior['submitted_at']}) and will be sent automatically once online.",
                    )
                    return
                dup = QtWidgets.QMessageBox.warning(
                    self, DIALOG_TITLE,
                    f"These exact rows ({prior['row_count']:,} row(s)) were already submitted on "
                    f"{prior['submitted_at']} ({prior['file_name']}).\n\n"
                    "Send them again anyway?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel,
                    QtWidgets.QMessageBox.Cancel,
                )
                if dup != QtWidgets.QMessageBox.Yes:
                    return
            else:
                confirm = QtWidgets.QMessageBox.question(
                    self, DIALOG_TITLE,
                    f"Submit {len(rows):,} row(s) from '{file_name}' to Google Sheets ('Responses')?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel,
                )
                if confirm != QtWidgets.QMessageBox.Yes:
                    return

            self.set_busy(True)
            try:
                self.summary.setText("Submitting results to Google Sheets…")
                QtWidgets.QApplication.processEvents()
                state, n_sent, start_row, gs_err = self._send_rows_to_google_sheet(rows, file_name)
                if gpkg_path == self._last_saved_path:
                    self._last_submitted_path = gpkg_path
                if state == "sent":
                    row_note = f" starting at Row {start_row}" if start_row else ""
                    self.log(f"Submitted {n_sent:,} row(s) from '{file_name}' to Google Sheets 'Responses'{row_note}.")
                    QtWidgets.QMessageBox.information(
                        self, DIALOG_TITLE,
                        f"Submitted {n_sent:,} row(s) from '{file_name}' to Google Sheets ('Responses'){row_note}.",
                    )
                elif state == "pending":
                    self.log(
                        f"No internet — queued {n_sent:,} row(s) from '{file_name}' as Pending; "
                        f"will send automatically once online ({gs_err})."
                    )
                    QtWidgets.QMessageBox.information(
                        self, DIALOG_TITLE,
                        f"No internet connection right now.\n\n"
                        f"Queued {n_sent:,} row(s) from '{file_name}' as Pending — they will be sent "
                        f"automatically to Google Sheets ('Responses') as soon as internet returns.",
                    )
            finally:
                self.set_busy(False)
                self.update_summary()

        def save_output_files(self):
            """Non-destructive save: write a brand-new GeoPackage (mbi_ea_coverage +
            ea_whole_adjusted + mbi_summary) and CSV, keeping the original MBI layer untouched.
            Returns True if saved, False if cancelled or blocked."""
            layer = self.mbi_layer
            if self.running or layer is None or not self.hits:
                return False
            unresolved = self._unresolved_mbis()
            if unresolved:
                sample = "\n".join(f"• {e.label}" for e in unresolved[:10])
                more = f"\n… and {len(unresolved) - 10:,} more" if len(unresolved) > 10 else ""
                QtWidgets.QMessageBox.warning(
                    self, DIALOG_TITLE,
                    f"{len(unresolved):,} MBI(s) still have neither a covering EA nor Remarks:\n\n"
                    f"{sample}{more}\n\n"
                    "Select a covering EA or add Remarks for every MBI before saving.",
                )
                return False
            file_stem = self._sanitize_file_stem(
                self.filename_edit.text().strip() or self._suggested_file_stem()
            )
            folder = self.folder_widget.filePath().strip()
            if not folder or not os.path.isdir(folder):
                picked_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                    self, "Save Results",
                    os.path.join(folder or "", f"{file_stem}.gpkg"),
                    "GeoPackage (*.gpkg)",
                )
                if not picked_path:
                    return False
                folder = os.path.dirname(picked_path)
                file_stem = self._sanitize_file_stem(os.path.basename(picked_path))
                self.folder_widget.setFilePath(folder)
                self.filename_edit.setText(file_stem)
                self._filename_user_edited = True
            else:
                self.filename_edit.setText(file_stem)

            gpkg_path = os.path.join(folder, f"{file_stem}.gpkg")
            csv_path = os.path.join(folder, f"{file_stem}.csv")
            overwrite_note = (
                f"\n\nNote: '{file_stem}.gpkg' already exists and will be overwritten."
                if os.path.exists(gpkg_path) else ""
            )

            cov_mbis = len({h.mbi_key for h in self.hits.values() if h.covered})
            rem_mbis = len({
                self._mbi_key_for_entry(e)
                for e in self.mbi_entries.values()
                if e.hits and not any(h.covered for h in e.hits)
                and (self.mbi_remarks.get(self._mbi_key_for_entry(e)) or "").strip()
            })
            confirm = QtWidgets.QMessageBox.question(
                self, DIALOG_TITLE,
                f"Save results as '{file_stem}.gpkg' and '{file_stem}.csv' in:\n{folder}\n\n"
                f"  • {cov_mbis:,} MBI(s) with covering EA(s)\n"
                + (f"  • {rem_mbis:,} MBI(s) with Remarks (no covering EA)\n" if rem_mbis else "")
                + f"\nOriginal '{layer.name()}' will not be modified."
                + overwrite_note,
                QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Cancel,
            )
            if confirm != QtWidgets.QMessageBox.Save:
                return False

            self.set_busy(True)
            try:
                prj = QgsProject.instance()
                ctx = prj.transformContext()

                # 1. Build and write only the single final layer with the file name itself
                #    (no separate layer name or group name)
                saved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                cuts_layer = self._build_clipped_layer(
                    layer.crs(), name=file_stem, for_save=True, saved_at=saved_at
                )
                qa_rows = _mbi_gsheet.build_rows_from_layer(cuts_layer)
                if not self._confirm_geocode_qa(qa_rows, "saving"):
                    return False
                opts = QgsVectorFileWriter.SaveVectorOptions()
                opts.driverName = "GPKG"
                opts.layerName = file_stem
                opts.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteFile
                err, msg = QgsVectorFileWriter.writeAsVectorFormatV2(cuts_layer, gpkg_path, ctx, opts)
                if err != QgsVectorFileWriter.NoError:
                    raise RuntimeError(f"Failed writing '{file_stem}.gpkg': {msg}")

                # 2. Write CSV summary (1 row per Covered or Not-Covered cut + pending rows)
                with open(csv_path, "w", newline="", encoding="utf-8-sig") as fh:
                    w = csv.writer(fh)
                    w.writerow([
                        "mbi_fid", "case_uuid", "mbi_type", "mbi_level",
                        "ea_barangay", "ea_code", "geocode",
                        "coverage_status", "remarks", "saved_at",
                    ])
                    for h in self.hits.values():
                        rem_txt = (self.mbi_remarks.get(h.mbi_key) or "").strip()
                        if h.covered:
                            status_txt = STATUS_COVERED
                        elif h.cut_not_cov_area > SLIVER_M2 or rem_txt:
                            status_txt = STATUS_NOT_COVERED
                        else:
                            status_txt = ""
                        w.writerow([
                            h.mbi_fid, h.mbi_uuid, h.mbi_type, h.mbi_level,
                            h.bgy_val, h.ea_val, h.ea_geocode,
                            status_txt, rem_txt, saved_at,
                        ])

                # 3. Replace temporary memory layers with the single saved final layer in QGIS
                self._remove_temp_layers()
                saved_cuts = QgsVectorLayer(gpkg_path, file_stem, "ogr")
                if saved_cuts.isValid():
                    self._style_clipped_layer(saved_cuts)
                    prj.addMapLayer(saved_cuts)

                self._saved_order = self._snapshot_order()
                self._saved_remarks = self._snapshot_remarks()
                self._last_saved_path = gpkg_path
                self._last_submitted_path = ""
                self.log(f"Saved final GPKG: {gpkg_path} ({cuts_layer.featureCount():,} row(s))")
                self.log(f"Saved CSV: {csv_path}")
                QtWidgets.QMessageBox.information(
                    self, DIALOG_TITLE,
                    f"Saved output files locally (original '{layer.name()}' untouched):\n\n"
                    f"• {os.path.basename(gpkg_path)} ({cuts_layer.featureCount():,} row(s))\n"
                    f"• {os.path.basename(csv_path)}\n\n"
                    f"When you are ready to send this as final, click 'Submit to Google Sheets'.",
                )
                return True
            except Exception as exc:
                self.log(f"ERROR saving output: {exc}\n{traceback.format_exc()}")
                QtWidgets.QMessageBox.critical(self, DIALOG_TITLE, str(exc))
                return False
            finally:
                self.set_busy(False)

    return PreviewPanel
