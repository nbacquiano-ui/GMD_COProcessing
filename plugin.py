"""Main plugin class: own menu in the QGIS menu bar, a toolbar button and the dock panel.

Menu layout:

    GMD CO Processing
    ├── [icon] EA Tools ▸ [icon] EA vs Barangay Check     (one submenu per TOOL_GROUP)
    ├── ───────────
    ├── [icon] GMD CO Processing Panel
    ├── [icon] New Script…
    └── [icon] Open Scripts Folder
"""

import os

from qgis.PyQt.QtCore import QObject, QTimer, Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import QAction, QMenu

from .script_registry import SCRIPTS_DIR, earf_icon, earf_inconsistency_icon, group_icon, grouped_scripts, mbi_coverage_icon, plugin_icon, theme_icon

MENU_TITLE = "&GMD CO Processing"
# Scripts listed directly under the GMD CO Processing menu instead of inside their group submenu
TOP_LEVEL_SCRIPTS = ("mbi_coverage_selector.py", "national_mbi_checker.py")
HELP_URL ="https://github.com/GMD-Repository/GMD_COProcessing#readme"


class _GSheetSyncBridge(QObject):
    """Thread-safe signal bridge so background Google Sheets sync can notify QGIS on the main thread."""
    synced = pyqtSignal(int, int)


class GMDCOProcessingPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None
        self.menu = None
        self.panel_action = None
        self.earf_action = None
        self.mbi_coverage_action = None
        self.earf_incons_action = None
        self.help_action = None
        self._tools_end = None       # separator after the tool groups
        self._tool_actions = []      # group submenus, rebuilt every time the menu opens
        self._gsheet_bridge = None
        self._gsheet_timer = None

    def initGui(self):  # noqa: N802 (QGIS API name)
        from .ui.dock_widget import GMDCOProcessingDock

        main_window = self.iface.mainWindow()

        # Clean up any leftover duplicate dock widgets from prior reloads or crashes
        for old_dock in main_window.findChildren(GMDCOProcessingDock):
            try:
                self.iface.removeDockWidget(old_dock)
                old_dock.deleteLater()
            except Exception:
                pass

        # ---- dock panel (the plugin's UI)
        self.dock = GMDCOProcessingDock(self.iface, main_window)
        self.dock.setObjectName("GMDCOProcessingDock")
        self.iface.addDockWidget(Qt.RightDockWidgetArea, self.dock)
        self.dock.hide()

        # Own action (not dock.toggleViewAction(): QGIS appends " Panel" to that one's text).
        self.panel_action = QAction(plugin_icon(), "GMD CO Processing Panel", main_window)
        self.panel_action.setCheckable(True)
        self.panel_action.triggered.connect(self.dock.setVisible)  # user clicks only, no feedback loop
        self.dock.visibilityChanged.connect(self.panel_action.setChecked)

        # ---- own top-level menu, placed before "Help"
        self.menu = QMenu(MENU_TITLE, main_window)
        self.menu.setObjectName("GMDCOProcessingMenu")
        self.menu.setToolTipsVisible(True)
        self.menu.aboutToShow.connect(self._rebuild_tool_menus)

        self._tools_end = self.menu.addSeparator()

        # Dedicated action for EARF Post-Processing (with icon)
        self.earf_action = QAction(earf_icon(), "EARF Post-Processing", main_window)
        self.earf_action.setObjectName("GMDEARFPostProcessingAction")
        self.earf_action.setToolTip("Open EARF Post-Processing & Geocode Matching workspace")
        self.earf_action.triggered.connect(self._open_earf_post_processing)

        # Dedicated action for MBI Coverage Selector (with icon)
        self.mbi_coverage_action = QAction(mbi_coverage_icon(), "MBI Coverage Selector", main_window)
        self.mbi_coverage_action.setObjectName("GMDMBICoverageSelectorAction")
        self.mbi_coverage_action.setToolTip("Open MBI Coverage Selector (Barangay / EA)")
        self.mbi_coverage_action.triggered.connect(
            lambda: self._open_script_file("mbi_coverage_selector.py"))

        # Dedicated action for [TEST] EARF Duplicate Checks (toolbar button)
        self.earf_incons_action = QAction(earf_inconsistency_icon(), "[TEST] EARF Duplicate Checks",
                                          main_window)
        self.earf_incons_action.setObjectName("GMDEARFInconsistencyAction")
        self.earf_incons_action.setToolTip("Open [TEST] EARF Duplicate Checks (check and fix)")
        self.earf_incons_action.triggered.connect(
            lambda: self._open_script_file("test_earf_inconsistency.py"))

        self.menu.addAction(self.panel_action)
        self.menu.addAction(theme_icon("mActionFileNew.svg"), "New Script…", self._new_script)
        self.menu.addAction(
            theme_icon("mIconFolderOpen.svg"),
            "Open Scripts Folder",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(SCRIPTS_DIR)),
        )
        self._rebuild_tool_menus()

        menu_bar = main_window.menuBar()
        help_menu = self.iface.helpMenu()
        if help_menu is not None:
            menu_bar.insertMenu(help_menu.menuAction(), self.menu)
        else:
            menu_bar.addMenu(self.menu)

        # ---- toolbar buttons
        self.iface.addToolBarIcon(self.earf_action)
        self.iface.addToolBarIcon(self.mbi_coverage_action)
        self.iface.addToolBarIcon(self.earf_incons_action)

        # ---- help entry under Help > Plugins (PyQGIS cookbook convention)
        self.help_action = QAction(plugin_icon(), "GMD CO Processing Help", main_window)
        self.help_action.setObjectName("GMDCOProcessingHelp")
        self.help_action.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(HELP_URL)))
        self.iface.pluginHelpMenu().addAction(self.help_action)

        # ---- QGIS-wide background auto-sender for pending MBI Google Sheet uploads
        self._gsheet_bridge = _GSheetSyncBridge(main_window)
        self._gsheet_bridge.synced.connect(self._on_gsheet_bg_synced)
        self._gsheet_timer = QTimer(main_window)
        self._gsheet_timer.setInterval(30_000)
        self._gsheet_timer.timeout.connect(self._flush_pending_gsheet_bg)
        self._gsheet_timer.start()
        QTimer.singleShot(5_000, self._flush_pending_gsheet_bg)

    def _flush_pending_gsheet_bg(self):
        try:
            from .gmd_processing_tools import _mbi_gsheet
        except Exception:
            return
        n_batches, _ = _mbi_gsheet.pending_counts()
        if n_batches == 0:
            return
        bridge = self._gsheet_bridge

        def _on_done(sent_batches, sent_rows, _err):
            if sent_batches > 0 and bridge is not None:
                try:
                    bridge.synced.emit(sent_batches, sent_rows)
                except RuntimeError:
                    pass

        _mbi_gsheet.flush_pending_async(on_done=_on_done)

    def _on_gsheet_bg_synced(self, sent_batches, sent_rows):
        try:
            self.iface.messageBar().pushSuccess(
                "MBI Coverage Selector",
                f"Auto-sent {sent_rows:,} pending row(s) ({sent_batches} queued save(s)) to Google Sheets ('Responses').",
            )
        except Exception:
            pass

    # ------------------------------------------------------------ tool menus
    def _rebuild_tool_menus(self):
        """One submenu per group, rebuilt on open so new or edited scripts show up immediately."""
        for action in self._tool_actions:
            self.menu.removeAction(action)
            if action.menu() is not None:
                action.menu().deleteLater()
        self._tool_actions = []

        groups = grouped_scripts()
        if not groups:
            placeholder = self.menu.addAction("(no scripts in gmd_processing_tools)")
            placeholder.setEnabled(False)
            self.menu.insertAction(self._tools_end, placeholder)
            self._tool_actions.append(placeholder)
            return

        top_level = []
        for group, scripts in groups:
            in_group = []
            for script in scripts:
                if os.path.basename(script.path) in TOP_LEVEL_SCRIPTS:
                    top_level.append(script)
                else:
                    in_group.append(script)
            if not in_group and scripts:
                continue  # every script in this group is shown at top level
            submenu = QMenu(group, self.menu)
            submenu.setIcon(group_icon(group))
            submenu.setToolTipsVisible(True)
            for script in in_group:
                self._add_script_action(submenu, script)
            if not scripts:
                submenu.addAction("(no tools yet)").setEnabled(False)
            self._tool_actions.append(self.menu.insertMenu(self._tools_end, submenu))

        # Scripts shown directly under the GMD CO Processing menu, in TOP_LEVEL_SCRIPTS order
        top_level.sort(key=lambda s: TOP_LEVEL_SCRIPTS.index(os.path.basename(s.path)))
        for script in top_level:
            action = self._add_script_action(None, script)
            self.menu.insertAction(self._tools_end, action)
            self._tool_actions.append(action)

    def _add_script_action(self, menu, script):
        if menu is not None:
            action = menu.addAction(script.icon, script.name)
        else:
            action = QAction(script.icon, script.name, self.menu)
        first_line = script.description.strip().splitlines()[0] if script.description.strip() else ""
        action.setToolTip(first_line)
        action.triggered.connect(lambda _=False, p=script.path: self._run_script(p))
        return action

    def _open_earf_post_processing(self):
        earf_script = os.path.join(SCRIPTS_DIR, "earf_post_processing.py")
        if os.path.exists(earf_script):
            self._run_script(earf_script)

    def _open_script_file(self, filename):
        script = os.path.join(SCRIPTS_DIR, filename)
        if os.path.exists(script):
            self._run_script(script)

    def _show_panel(self):
        self.dock.show()
        self.dock.raise_()

    def _run_script(self, path):
        if not self.dock.run_script(path) and self.dock is not None:  # None: reloaded meanwhile
            self._show_panel()  # show the error in the panel log

    def _new_script(self):
        self._show_panel()
        self.dock.new_script()

    def unload(self):
        if self._gsheet_timer is not None:
            self._gsheet_timer.stop()
            self._gsheet_timer.deleteLater()
            self._gsheet_timer = None
        if self._gsheet_bridge is not None:
            self._gsheet_bridge.deleteLater()
            self._gsheet_bridge = None

        if self.help_action is not None:
            self.iface.pluginHelpMenu().removeAction(self.help_action)
            self.help_action.deleteLater()
            self.help_action = None

        if self.earf_action is not None:
            self.iface.removeToolBarIcon(self.earf_action)
            self.earf_action.deleteLater()
            self.earf_action = None

        if self.mbi_coverage_action is not None:
            self.iface.removeToolBarIcon(self.mbi_coverage_action)
            self.mbi_coverage_action.deleteLater()
            self.mbi_coverage_action = None

        if self.earf_incons_action is not None:
            self.iface.removeToolBarIcon(self.earf_incons_action)
            self.earf_incons_action.deleteLater()
            self.earf_incons_action = None

        if self.panel_action is not None:
            self.panel_action.deleteLater()
            self.panel_action = None

        if self.menu is not None:
            self.iface.mainWindow().menuBar().removeAction(self.menu.menuAction())
            self.menu.deleteLater()
            self.menu = None
            self._tool_actions = []

        if self.dock is not None:
            try:
                self.iface.removeDockWidget(self.dock)
                self.dock.close()
                self.dock.setParent(None)
                self.dock.deleteLater()
            except Exception:
                pass
            self.dock = None

        # Close any open EARF Post-Processing dialogs so that old UI instances
        # don't linger across plugin reloads
        main_win = self.iface.mainWindow() if self.iface else None
        if main_win:
            try:
                from qgis.PyQt.QtWidgets import QDialog
                for dlg in main_win.findChildren(QDialog):
                    if dlg.objectName() == "COProcessingDialog":
                        try:
                            dlg.close()
                            dlg.setParent(None)
                            dlg.deleteLater()
                        except Exception:
                            pass
            except Exception:
                pass

        # Clear cached modules from sys.modules to guarantee clean re-import
        import sys
        for mod_name in list(sys.modules.keys()):
            if (
                mod_name.startswith("GMD_COProcessing")
                or mod_name.startswith("_coprocessing")
                or mod_name.startswith("_earf_v2")
                or mod_name.startswith("gmd_processing_tools")
                or mod_name in ("dialog", "database", "plugin", "script_registry")
            ):
                del sys.modules[mod_name]
