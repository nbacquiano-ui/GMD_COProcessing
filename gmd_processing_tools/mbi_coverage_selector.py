r"""MBI Coverage Selector — review each MBI, choose which Barangay and EA covers it,
add remarks when no EA covers an area, and save your results to new files.

One window with two tabs:

  • MBI Preview           — list every Barangay and EA that overlaps an MBI layer, pick
                            who covers each area, inspect it in Map View, and save new
                            results without changing your original layers (_mbi_preview.py).
  • Help and Information  — plain-language step-by-step guide.

Closing or minimizing the window keeps your work: open the tool again to resume
(until QGIS is closed). Original MBI and EA layers are never edited; files are only
written when you click Save Results.
"""
# Menu / panel entry (read by the GMD CO Processing plugin)
TOOL_NAME = "MBI Coverage Selector"
TOOL_GROUP = "EA Tools"
TOOL_ICON = "icons/mbi_coverage_selector.svg"

import importlib.util
import os
import sys

DIALOG_NAME = "MBICoverageSelectorDialog"
DIALOG_TITLE = "MBI Coverage Selector"
TAB_PREVIEW = "MBI Preview"
TAB_HELP = "Help and Information"
HELP_SUBTITLE = "How to review MBIs, pick covering EAs, add remarks, and save your results."

# Tab modules start with "_", so the plugin menu does not list them.
PREVIEW_MODULE = ("_mbi_preview.py", "gmd_mbi_preview")
COMMON_MODULE = "_mbi_common"   # shared helper constants (`from _mbi_common import ...`)
UI_KIT = ("ui", "ui_kit")   # the plugin's shared design system (ui/ui_kit.py + ui/lucide.py)

# Help HTML colours -> the ui_kit dark tokens (text_primary, text_secondary, surface_sunk, border_default)
HELP_DARK_SWAPS = [("#111827", "#f2f3f4"), ("#1f2937", "#f2f3f4"), ("#374151", "#a5a8ad"),
                   ("#4b5563", "#a5a8ad"), ("#f9fafb", "#1f2022"), ("#e5e7eb", "#2e3033")]

_H3 = 'style="color:#111827; font-size:14px; border-bottom:1px solid #e5e7eb; padding-bottom:4px;"'
_TABLE = 'width="100%" cellpadding="6" cellspacing="0" style="border:1px solid #e5e7eb; font-size:11px;"'
_TH = 'width="110" style="font-weight:bold; vertical-align:top;"'
_TD = 'style="font-weight:bold; vertical-align:top;"'
_NOTE = ('style="background:#f9fafb; border:1px solid #e5e7eb; border-left:4px solid {c}; '
         'padding:10px 14px; margin:12px 0 16px 0;"')

HELP_HTML = f"""
<div style="font-family:'Segoe UI',Arial,sans-serif; color:#1f2937; font-size:12px; line-height:1.5;">
  <div style="border-bottom:2px solid #374151; padding-bottom:8px; margin-bottom:14px;">
    <h2 style="margin:0 0 4px 0; color:#111827; font-size:17px;">MBI Coverage Selector</h2>
    <div style="color:#4b5563;">Review each MBI, choose which Barangay and EA covers it, add remarks when no EA
    covers an area, and save your results to new files without changing your original layers.</div>
  </div>

  <h3 {_H3}>Quick Start</h3>
  <ol style="margin-top:4px;">
    <li><b>Choose an MBI Layer</b> (top left). Check <i>Only selected MBIs on the map</i> if you want to review only
        the areas you highlighted on the map.</li>
    <li><b>Check your EA Layers</b> and confirm the <b>Barangay column</b> and <b>EA column</b>.</li>
    <li>Click <b style="color:#2e7d32;">Load Preview</b>. Every MBI is listed with the Barangays and EAs that overlap it.</li>
    <li>Use the <b>Group by</b> dropdown (<i>MBI → Barangay → EA</i>, <i>City/Mun</i>, <i>Province</i>, or <i>Region</i>),
        status filter (including <i>Needs EA or Remarks</i> and <i>Partially Covered</i>), and <b>mbi_level</b> filter
        to focus on specific areas.</li>
    <li><b>Pick who covers each MBI</b> by checking the box beside an EA (or press <b>Space</b> on highlighted rows).
        If an MBI is large, picking one EA assigns its part and leaves the rest open for another EA or Barangay.
        Press <b>Ctrl+Z</b> / <b>Ctrl+Y</b> to undo or redo changes, and <b>F3</b> (<b>Shift+F3</b>) to jump to the
        next (or previous) unresolved MBI.</li>
    <li><b>No EA covers an MBI?</b> Click the <b>note icon</b> in the <b>Remarks</b> column to pick a standard preset
        remark or type your own reason.</li>
    <li><b>Need to pause mid-way?</b> Click <b>Save Draft</b> to save a <code>.mbi_draft.json</code> file even if some
        MBIs are still unresolved. Later, load the same layers and click <b>Resume Draft</b>.</li>
    <li>Once every MBI has either a covering EA or a Remark, click <b style="color:#2e7d32;">Save Results</b> to export
        a new GeoPackage (<code>.gpkg</code>) and <code>.csv</code> (original <code>geocode</code> is saved as
        <code>old_geocode</code>, the assigned EA becomes <code>geocode</code>, and <code>saved_at</code> records the
        date &amp; time). A Geocode QA check warns if any 14-digit geocode is blank or malformed.</li>
    <li>Enter your name in <b>Submitted by</b> and click <b>Submit to Google Sheets</b> to send your saved
        <code>.gpkg</code> to the <i>Responses</i> sheet (including <code>saved_at</code>, <code>submitted_by</code>,
        and <code>source_file</code>). If you are offline, rows are queued automatically and sent once internet returns.</li>
  </ol>

  <h3 {_H3}>Map Colors</h3>
  <table {_TABLE}>
    <tr><td {_TH}><b style="color:#2e7d32;">Green</b></td>
        <td><b>Covered</b> — the part of the MBI assigned to a covering EA.</td></tr>
    <tr><td {_TD}><b style="color:#c62828;">Red</b></td>
        <td><b>Not Covered</b> — the part given up to another EA, or an MBI marked with Remarks (no EA).</td></tr>
    <tr><td {_TD}><b style="color:#b28704;">Yellow</b></td>
        <td><b>Selected</b> — the row you clicked in the list, highlighted together with its EA on the map.</td></tr>
    <tr><td {_TD}><b style="color:#6a1b9a;">Purple</b></td>
        <td><b>No EA Yet</b> — an MBI that still needs a covering EA or Remarks before saving.</td></tr>
  </table>

  <div {_NOTE.format(c="#4b5563")}>
    <b style="color:#111827;">Your Original Files Stay Safe:</b>
    Nothing is changed in your original MBI or EA layers. Everything stays temporary while you work, and
    <b>Save Results</b> creates a new map file (GeoPackage) and spreadsheet (CSV) in your chosen folder.
  </div>

  <div {_NOTE.format(c="#2e7d32")}>
    <b style="color:#111827;">Closed the Window by Accident?</b>
    <b>Minimize</b> or <b>Close</b> only hides the window. Open <i>MBI Coverage Selector</i> again and your list,
    selections, and remarks will still be right where you left them (until QGIS is closed).
  </div>

  <h3 {_H3}>Helpful Shortcuts</h3>
  <table {_TABLE}>
    <tr><td {_TH}>Space</td>
        <td>Check or uncheck the highlighted row(s).</td></tr>
    <tr><td {_TD}>Ctrl+Z / Ctrl+Y</td>
        <td>Undo or redo your last EA selection, remark, or draft change.</td></tr>
    <tr><td {_TD}>F3 / Shift+F3</td>
        <td>Jump to the next or previous unresolved MBI and zoom the map to it.</td></tr>
    <tr><td {_TD}>Ctrl+C</td>
        <td>Copy the full MBI ID of the selected row(s) to paste into search or documentation.</td></tr>
    <tr><td {_TD}>Double-click</td>
        <td>Zoom the map straight to that MBI.</td></tr>
    <tr><td {_TD}>Right-click</td>
        <td>Mark multiple rows at once, zoom, select on map, add/clear remarks, or copy all MBI IDs.</td></tr>
  </table>
</div>
"""


def _tools_dir():
    if "__file__" in globals():
        return os.path.dirname(os.path.abspath(__file__))
    from qgis.core import QgsApplication
    return os.path.join(QgsApplication.qgisSettingsDirPath(), "python", "plugins",
                        "GMD_COProcessing", "gmd_processing_tools")


def _load_module(file_name, module_name):
    """Load one tab's module from this folder."""
    return _load_module_from(_tools_dir(), file_name, module_name)


def _load_module_from(folder, file_name, module_name):
    path = os.path.join(folder, file_name)
    if not os.path.exists(path):
        raise FileNotFoundError(f"{DIALOG_TITLE}: missing {path}")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_tab_modules():
    """Load the Preview tab module. It imports _mbi_common and _mbi_preview_model at load time,
    so this folder is on sys.path while loading (taken off again after, unless it was there
    already) and stale copies of edited helper modules are dropped from sys.modules first."""
    folder = _tools_dir()
    added = folder not in sys.path
    if added:
        sys.path.append(folder)
    for mod_name in (
        COMMON_MODULE,
        "_mbi_preview_model",
        "GMD_COProcessing.gmd_processing_tools._mbi_preview_model",
        "_mbi_gsheet",
        "GMD_COProcessing.gmd_processing_tools._mbi_gsheet",
    ):
        sys.modules.pop(mod_name, None)
    try:
        return _load_module(*PREVIEW_MODULE)
    finally:
        if added and folder in sys.path:
            sys.path.remove(folder)


def _code_stamp():
    """Modification times of this script and its tab module. A hidden window built from
    older code is replaced instead of resumed, so code changes show without restarting QGIS."""
    stamp = []
    for name in (os.path.basename(__file__) if "__file__" in globals() else "mbi_coverage_selector.py",
                 PREVIEW_MODULE[0], "_mbi_preview_model.py", COMMON_MODULE + ".py", "_mbi_gsheet.py"):
        path = os.path.join(_tools_dir(), name)
        stamp.append(os.path.getmtime(path) if os.path.exists(path) else 0)
    ui_dir = os.path.join(os.path.dirname(_tools_dir()), UI_KIT[0])
    for name in ("ui_kit.py", "lucide.py"):
        path = os.path.join(ui_dir, name)
        stamp.append(os.path.getmtime(path) if os.path.exists(path) else 0)
    return tuple(stamp)


def _load_ui_kit():
    """The plugin's ui_kit (ui/ui_kit.py): imported as part of the plugin package when QGIS has
    loaded it, else straight from the file (with ui/ on sys.path for its lucide import)."""
    plugin_dir = os.path.dirname(_tools_dir())
    try:
        return importlib.import_module(f"{os.path.basename(plugin_dir)}.{UI_KIT[0]}.{UI_KIT[1]}")
    except ImportError:
        pass
    ui_dir = os.path.join(plugin_dir, UI_KIT[0])
    added = ui_dir not in sys.path
    if added:
        sys.path.append(ui_dir)
    try:
        return _load_module_from(ui_dir, UI_KIT[1] + ".py", "gmd_mbi_ui_kit")
    finally:
        if added and ui_dir in sys.path:
            sys.path.remove(ui_dir)


def extra_qss(kit, t):
    """Rules this tool adds to ui_kit's window stylesheet."""
    raised = t["surface_raised"]
    check = kit.lucide.icon_file("check", t["on_accent"])
    minus = kit.lucide.icon_file("minus", t["on_accent"])
    return f"""
QLabel[kind="hint"][tone="success"] {{ color: {t['success']}; }}
QTabWidget::pane {{ background: {t['surface_page']}; }}
QTabWidget QTreeView, QTabWidget QListWidget {{ background: {raised}; border: 1px solid {t['border_default']};
  border-radius: {kit.RADIUS_CONTROL}px; }}
QTreeView {{ alternate-background-color: {kit.solid(t['surface_sunk'], raised)};
  selection-background-color: {kit.solid(t['accent_tint_on'], raised)}; selection-color: {t['text_primary']}; }}
QGroupBox#runBox {{ background: {kit.solid(t['alert_tint'], raised)}; border-color: {t['alert']}; }}
QGroupBox#runBox::title {{ color: {t['alert']}; }}
QTextBrowser {{ background: {raised}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator, QListWidget::indicator, QTreeView::indicator {{ width: 16px; height: 16px;
  border: 1px solid {t['border_input']}; border-radius: {kit.RADIUS_CHIP}px; background: {raised}; }}
QCheckBox::indicator:hover, QListWidget::indicator:hover, QTreeView::indicator:hover {{
  border-color: {t['text_tertiary']}; }}
QCheckBox::indicator:checked, QListWidget::indicator:checked, QTreeView::indicator:checked {{
  background: {t['accent']}; border-color: {t['accent']}; image: url("{check}"); }}
QCheckBox::indicator:indeterminate, QTreeView::indicator:indeterminate {{
  background: {t['accent']}; border-color: {t['accent']}; image: url("{minus}"); }}
QCheckBox::indicator:disabled, QTreeView::indicator:disabled {{ background: {t['surface_sunk']};
  border-color: {t['border_default']}; }}
"""


def make_dialog_class():
    from qgis.PyQt import QtWidgets
    from qgis.PyQt.QtCore import QEvent, Qt
    from qgis.PyQt.QtGui import QIcon

    preview_mod = _load_tab_modules()
    kit = _load_ui_kit()
    PreviewPanel = preview_mod.make_panel_class()

    def icon(rel):
        path = os.path.join(_tools_dir(), rel)
        return QIcon(path) if os.path.exists(path) else QIcon()

    class CoverageSelectorDialog(QtWidgets.QDialog):
        def __init__(self, iface, parent=None):
            super().__init__(parent)
            self.setObjectName(DIALOG_NAME)
            self.setWindowTitle(DIALOG_TITLE)
            self.setWindowIcon(icon(TOOL_ICON))
            self.setWindowFlags(self.windowFlags()
                                | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint)
            self.setAttribute(Qt.WA_DeleteOnClose, False)
            self.setMinimumSize(900, 600)
            self.resize(1150, 780)
            self.iface = iface
            self.is_dark = kit.is_dark(self)

            root = QtWidgets.QVBoxLayout(self)
            root.setContentsMargins(16, 12, 16, 12)
            root.setSpacing(8)
            self.title_label = QtWidgets.QLabel(DIALOG_TITLE)
            self.title_label.setProperty("kind", "heading")
            root.addWidget(self.title_label)
            self.sub_label = QtWidgets.QLabel()
            self.sub_label.setProperty("kind", "muted")
            self.sub_label.setWordWrap(True)
            root.addWidget(self.sub_label)

            self.preview_panel = PreviewPanel(iface)
            self.panels = (self.preview_panel,)
            self.subtitles = {
                self.preview_panel: preview_mod.DIALOG_SUBTITLE,
            }

            self.tabs = QtWidgets.QTabWidget()
            self.tabs.setDocumentMode(False)
            self.tabs.addTab(self.preview_panel, TAB_PREVIEW)
            help_tab = QtWidgets.QWidget()
            hl = QtWidgets.QVBoxLayout(help_tab)
            hl.setContentsMargins(8, 8, 8, 8)
            self.help_text = QtWidgets.QTextBrowser()
            self.help_text.setOpenExternalLinks(True)
            hl.addWidget(self.help_text)
            self.tabs.addTab(help_tab, TAB_HELP)
            self.tabs.currentChanged.connect(self._on_tab)
            root.addWidget(self.tabs, 1)

            close_row = QtWidgets.QHBoxLayout()
            close_row.setSpacing(8)
            close_row.addStretch()
            min_btn = kit.button("Minimize")
            min_btn.setMinimumWidth(100)
            min_btn.setToolTip("Minimize this window; your work stays as it is.")
            min_btn.clicked.connect(self.showMinimized)
            close_row.addWidget(min_btn)
            close_btn = kit.button("Close")
            close_btn.setMinimumWidth(100)
            close_btn.setToolTip("Hide this window. Open the tool again to resume where you left off\n"
                                 "(your list, selections, and remarks stay saved until QGIS is closed).")
            close_btn.clicked.connect(self.close)
            close_row.addWidget(close_btn)
            root.addLayout(close_row)

            self._on_tab(self.tabs.currentIndex())
            kit.prepare(self)
            self.apply_theme()

        # ──────────────── tabs ────────────────
        def _on_tab(self, index):
            page = self.tabs.widget(index)
            self.sub_label.setText(self.subtitles.get(page, HELP_SUBTITLE))
            for panel in self.panels:
                if panel is not page:
                    panel.clear_bands()

        # ──────────────── theme ────────────────
        def apply_theme(self):
            """One stylesheet for the whole window (ui_kit + this tool's extra rules)."""
            for panel in self.panels:
                panel.apply_theme()
            t, scale = kit.theme(self), kit.font_scale()
            chevron = kit.lucide.icon_file("chevron-down", t["text_secondary"])
            chevron_off = kit.lucide.icon_file("chevron-down", t["text_tertiary"])
            self.setStyleSheet(kit.window_qss(t, scale, chevron, chevron_off)
                               + kit.scale_px(extra_qss(kit, t), scale))
            kit.lucide.set_icons(self, t, kit.scale_px(kit.GLYPH, scale))
            html = HELP_HTML
            if self.is_dark:
                for a, b in HELP_DARK_SWAPS:
                    html = html.replace(a, b)
            self.help_text.setHtml(html)

        def _check_theme(self):
            dark = kit.is_dark(self)
            if dark != self.is_dark:
                self.is_dark = dark
                self.apply_theme()

        def showEvent(self, event):
            super().showEvent(event)
            self._check_theme()

        def changeEvent(self, event):
            super().changeEvent(event)
            if event.type() == QEvent.PaletteChange:
                self._check_theme()

        # ──────────────── hide / resume ────────────────
        def _hidden(self):
            for panel in self.panels:
                panel.on_window_hidden()

        def done(self, result):
            self._hidden()
            super().done(result)

        def closeEvent(self, event):
            self._hidden()
            super().closeEvent(event)

        def resume(self):
            """Bring a hidden / minimized window back with your work intact."""
            for panel in self.panels:
                panel.resume()
            self.showNormal()
            self.raise_()
            self.activateWindow()

    return CoverageSelectorDialog


# ─────────────────── entry point ───────────────────

def show_dialog():
    """Open the MBI Coverage Selector window (non-modal, so the map stays usable)."""
    from qgis.PyQt.QtWidgets import QDialog

    qgis_iface = globals().get("iface")
    if qgis_iface is None:
        try:
            from qgis.utils import iface as qgis_iface
        except ImportError:
            qgis_iface = None
    main = qgis_iface.mainWindow() if qgis_iface is not None else None

    if main is not None:
        stamp = _code_stamp()
        for old in main.findChildren(QDialog, DIALOG_NAME):
            if hasattr(old, "resume") and getattr(old, "code_stamp", None) == stamp:
                old.resume()
                return old
            old.close()
            for p in getattr(old, "panels", ()):
                if hasattr(p, "dispose"):
                    p.dispose()
            old.deleteLater()

    dialog = make_dialog_class()(qgis_iface, main)
    dialog.code_stamp = _code_stamp() if main is not None else None
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog


if "qgis" in sys.modules and not os.environ.get("MBI_COVERAGE_SELECTOR_NO_DIALOG"):
    _DIALOG = show_dialog()
elif "qgis" not in sys.modules:
    print("Run this script inside QGIS: GMD CO Processing > EA Tools > MBI Coverage Selector.")
