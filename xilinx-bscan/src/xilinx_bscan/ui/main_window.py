"""
Main Window - TopJTAG-style boundary scan UI.

Layout:
- Top: Toolbar (Connect, IDCODE, SAMPLE, EXTEST buttons)
- Left: Device chain tree + BSDL info panel
- Center: Tab widget (IDCODE, Pin States, BSR Register)
- Bottom: Log/output console
"""

from __future__ import annotations

import os
import sys
import logging
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QToolBar, QStatusBar, QTabWidget, QTreeWidget, QTreeWidgetItem,
    QGroupBox, QLabel, QComboBox, QPushButton, QTextEdit, QFileDialog,
    QMessageBox, QProgressBar, QTableWidget, QTableWidgetItem,
    QHeaderView, QDockWidget, QSpinBox, QCheckBox,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize
from PyQt6.QtGui import QAction, QIcon, QFont, QColor, QPalette

from ..core.jtag import JTAGEngine
from ..core.chain import JTAGChain, ChainDevice, decode_idcode
from ..bsdl.parser import BSDLParser
from ..bsdl.model import BSDLModel
from ..adapter.base import JTAGAdapter
from ..adapter.ftdi_adapter import FTDIAdapter
from ..adapter.jlink_adapter import JLinkAdapter
from ..operation.idcode import IDCodeReader, IDCodeResult, DualTAPIDCodeResult
from ..operation.sample import SampleOperation, SampleResult
from ..operation.extest import ExtestOperation, ExtestResult

logger = logging.getLogger(__name__)


class JTAGWorker(QThread):
    """Background thread for JTAG operations."""
    idcode_finished = pyqtSignal(object)  # list[IDCodeResult] or DualTAPIDCodeResult
    sample_finished = pyqtSignal(object)  # SampleResult
    extest_finished = pyqtSignal(object)  # ExtestResult
    error_occurred = pyqtSignal(str)
    log_message = pyqtSignal(str)

    def __init__(self, engine: JTAGEngine, operation: str, **kwargs):
        super().__init__()
        self._engine = engine
        self._operation = operation
        self._kwargs = kwargs

    def run(self):
        try:
            if self._operation == "detect_chain":
                reader = IDCodeReader(self._engine)
                results = reader.read_chain()
                self.idcode_finished.emit(results)

            elif self._operation == "read_dual_tap":
                reader = IDCodeReader(self._engine)
                result = reader.read_dual_tap()
                self.idcode_finished.emit(result)

            elif self._operation == "sample":
                op = SampleOperation(self._engine)
                result = op.execute(**self._kwargs)
                self.sample_finished.emit(result)

            elif self._operation == "extest":
                op = ExtestOperation(self._engine)
                result = op.execute(**self._kwargs)
                self.extest_finished.emit(result)

        except Exception as e:
            self.error_occurred.emit(str(e))


class MainWindow(QMainWindow):
    """Main application window - TopJTAG-style UI."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Xilinx FPGA Boundary Scan Tool")
        self.setMinimumSize(1200, 800)

        # State
        self._engine: Optional[JTAGEngine] = None
        self._adapter: Optional[JTAGAdapter] = None
        self._worker: Optional[JTAGWorker] = None
        self._current_bsdl: Optional[BSDLModel] = None
        self._last_sample_result: Optional[SampleResult] = None
        self._last_extest_result: Optional[ExtestResult] = None

        # Setup UI
        self._setup_ui()
        self._setup_toolbar()
        self._setup_statusbar()
        self._setup_logging()

        # Apply stylesheet
        self._apply_style()

    def _setup_ui(self):
        """Create the main UI layout."""
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(4, 4, 4, 4)

        # Top: Adapter selection bar
        adapter_bar = self._create_adapter_bar()
        main_layout.addWidget(adapter_bar)

        # Middle: Splitter with left panel, center tabs, and right panel
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left panel: Device chain + BSDL info
        left_panel = self._create_left_panel()
        splitter.addWidget(left_panel)

        # Center panel: Tab widget
        center_panel = self._create_center_panel()
        splitter.addWidget(center_panel)

        # Set splitter sizes
        splitter.setSizes([250, 750])

        main_layout.addWidget(splitter, 1)

        # Bottom: Log console
        log_panel = self._create_log_panel()
        main_layout.addWidget(log_panel)

    def _create_adapter_bar(self) -> QWidget:
        """Create adapter selection and connection bar."""
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(4, 2, 4, 2)

        # Adapter type
        layout.addWidget(QLabel("Adapter:"))
        self._adapter_combo = QComboBox()
        self._adapter_combo.addItems(["J-Link", "FTDI (pyftdi)", "FTDI (ftd2xx)"])
        self._adapter_combo.setToolTip("Select JTAG adapter type")
        self._adapter_combo.currentIndexChanged.connect(self._on_adapter_type_changed)
        layout.addWidget(self._adapter_combo)

        # Connection string
        layout.addWidget(QLabel("URL/Serial:"))
        self._adapter_url = QComboBox()
        self._adapter_url.setEditable(True)
        self._adapter_url.setToolTip("Adapter URL or serial number (leave empty for auto-detect)")
        layout.addWidget(self._adapter_url, 1)

        # DLL Path (for J-Link / ftd2xx)
        layout.addWidget(QLabel("DLL:"))
        self._dll_path_combo = QComboBox()
        self._dll_path_combo.setEditable(True)
        self._dll_path_combo.setToolTip("Path to JLink_x64.dll (leave empty for auto-detect)")
        self._dll_path_combo.setPlaceholderText("Auto-detect or select DLL...")
        self._dll_path_combo.setMinimumWidth(200)
        layout.addWidget(self._dll_path_combo, 1)

        # Browse DLL button
        self._dll_browse_btn = QPushButton("📁")
        self._dll_browse_btn.setFixedWidth(36)
        self._dll_browse_btn.setToolTip("Browse for DLL file")
        self._dll_browse_btn.clicked.connect(self._on_browse_dll)
        layout.addWidget(self._dll_browse_btn)

        # Frequency
        layout.addWidget(QLabel("Freq:"))
        self._freq_combo = QComboBox()
        self._freq_combo.addItems(["1 MHz", "5 MHz", "10 MHz", "15 MHz"])
        self._freq_combo.setCurrentIndex(0)
        self._freq_combo.setToolTip("JTAG clock frequency")
        layout.addWidget(self._freq_combo)

        # Connect/Disconnect button
        self._connect_btn = QPushButton("🔗 Connect")
        self._connect_btn.setFixedWidth(120)
        self._connect_btn.clicked.connect(self._on_connect)
        layout.addWidget(self._connect_btn)

        # Check DLL button
        check_dll_btn = QPushButton("🔍")
        check_dll_btn.setFixedWidth(36)
        check_dll_btn.setToolTip("Check if DLL is found")
        check_dll_btn.clicked.connect(self._on_check_dll)
        layout.addWidget(check_dll_btn)

        # Refresh devices
        refresh_btn = QPushButton("🔄")
        refresh_btn.setFixedWidth(40)
        refresh_btn.setToolTip("Refresh device list")
        refresh_btn.clicked.connect(self._on_refresh_devices)
        layout.addWidget(refresh_btn)

        # Initialize adapter type
        self._on_adapter_type_changed(0)

        return bar

    def _create_left_panel(self) -> QWidget:
        """Create left panel with device chain tree and BSDL info."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 2, 2, 2)

        # Device chain group
        chain_group = QGroupBox("JTAG Chain")
        chain_layout = QVBoxLayout(chain_group)

        self._chain_tree = QTreeWidget()
        self._chain_tree.setHeaderLabels(["Device", "IDCODE", "IR Length"])
        self._chain_tree.setAlternatingRowColors(True)
        self._chain_tree.itemClicked.connect(self._on_device_selected)
        chain_layout.addWidget(self._chain_tree)

        # Dual-TAP IDCODE display
        self._dual_tap_label = QLabel("Dual-TAP: N/A")
        self._dual_tap_label.setWordWrap(True)
        self._dual_tap_label.setStyleSheet("padding: 4px; font-family: monospace;")
        chain_layout.addWidget(self._dual_tap_label)

        layout.addWidget(chain_group, 1)

        # BSDL file group
        bsdl_group = QGroupBox("BSDL File")
        bsdl_layout = QVBoxLayout(bsdl_group)

        bsdl_btn_layout = QHBoxLayout()
        self._load_bsdl_btn = QPushButton("📂 Load BSDL")
        self._load_bsdl_btn.clicked.connect(self._on_load_bsdl)
        bsdl_btn_layout.addWidget(self._load_bsdl_btn)

        self._bsdl_path_label = QLabel("No BSDL loaded")
        self._bsdl_path_label.setWordWrap(True)
        bsdl_btn_layout.addWidget(self._bsdl_path_label, 1)
        bsdl_layout.addLayout(bsdl_btn_layout)

        # BSDL info
        self._bsdl_info = QTextEdit()
        self._bsdl_info.setReadOnly(True)
        self._bsdl_info.setMaximumHeight(200)
        self._bsdl_info.setFont(QFont("Consolas", 9))
        bsdl_layout.addWidget(self._bsdl_info)

        layout.addWidget(bsdl_group)

        return panel

    def _create_center_panel(self) -> QWidget:
        """Create center panel with tab widget."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 2, 2, 2)

        # Operation buttons bar
        op_bar = QHBoxLayout()

        self._idcode_btn = QPushButton("📋 Read IDCODE")
        self._idcode_btn.setEnabled(False)
        self._idcode_btn.clicked.connect(self._on_read_idcode)
        op_bar.addWidget(self._idcode_btn)

        self._dual_tap_btn = QPushButton("🔧 Dual-TAP IDCODE")
        self._dual_tap_btn.setEnabled(False)
        self._dual_tap_btn.setToolTip("Read dual-TAP IDCODEs (for Zynq devices)")
        self._dual_tap_btn.clicked.connect(self._on_read_dual_tap)
        op_bar.addWidget(self._dual_tap_btn)

        self._sample_btn = QPushButton("📷 SAMPLE")
        self._sample_btn.setEnabled(False)
        self._sample_btn.clicked.connect(self._on_sample)
        op_bar.addWidget(self._sample_btn)

        self._extest_btn = QPushButton("⚡ EXTEST")
        self._extest_btn.setEnabled(False)
        self._extest_btn.setStyleSheet("QPushButton:enabled { color: #d32f2f; font-weight: bold; }")
        self._extest_btn.clicked.connect(self._on_extest)
        op_bar.addWidget(self._extest_btn)

        self._extest_highz_btn = QPushButton("⚡ EXTEST (Safe)")
        self._extest_highz_btn.setEnabled(False)
        self._extest_highz_btn.setToolTip("EXTEST with all outputs in high-Z (safe mode)")
        self._extest_highz_btn.clicked.connect(self._on_extest_highz)
        op_bar.addWidget(self._extest_highz_btn)

        op_bar.addStretch()
        layout.addLayout(op_bar)

        # Tab widget
        self._tabs = QTabWidget()

        # Tab 1: IDCODE
        idcode_tab = QWidget()
        idcode_layout = QVBoxLayout(idcode_tab)
        self._idcode_table = QTableWidget()
        self._idcode_table.setColumnCount(6)
        self._idcode_table.setHorizontalHeaderLabels([
            "IDCODE", "Device", "Manufacturer", "Part No.", "Version", "Valid"
        ])
        self._idcode_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._idcode_table.setAlternatingRowColors(True)
        idcode_layout.addWidget(self._idcode_table)
        self._tabs.addTab(idcode_tab, "📋 IDCODE")

        # Tab 2: Pin States
        pins_tab = QWidget()
        pins_layout = QVBoxLayout(pins_tab)

        # Pin filter bar
        filter_bar = QHBoxLayout()
        filter_bar.addWidget(QLabel("Filter:"))
        self._pin_filter_combo = QComboBox()
        self._pin_filter_combo.addItems(["All Pins", "I/O Only", "Inputs Only", "Outputs Only", "Controls Only"])
        self._pin_filter_combo.currentIndexChanged.connect(self._on_pin_filter_changed)
        filter_bar.addWidget(self._pin_filter_combo)

        self._pin_search = QComboBox()
        self._pin_search.setEditable(True)
        self._pin_search.setPlaceholderText("Search pin name...")
        filter_bar.addWidget(self._pin_search, 1)

        filter_bar.addStretch()
        pins_layout.addLayout(filter_bar)

        self._pin_table = QTableWidget()
        self._pin_table.setColumnCount(8)
        self._pin_table.setHorizontalHeaderLabels([
            "Cell #", "Port", "Pin", "Type", "Function", "Value", "Enabled", "Control Cell"
        ])
        self._pin_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._pin_table.setAlternatingRowColors(True)
        self._pin_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        pins_layout.addWidget(self._pin_table)
        self._tabs.addTab(pins_tab, "📌 Pin States")

        # Tab 3: BSR Register
        bsr_tab = QWidget()
        bsr_layout = QVBoxLayout(bsr_tab)

        bsr_ctrl = QHBoxLayout()
        self._bsr_start = QSpinBox()
        self._bsr_start.setRange(0, 2000)
        self._bsr_start.setPrefix("From: ")
        bsr_ctrl.addWidget(self._bsr_start)

        self._bsr_end = QSpinBox()
        self._bsr_end.setRange(0, 2000)
        self._bsr_end.setValue(100)
        self._bsr_end.setPrefix("To: ")
        bsr_ctrl.addWidget(self._bsr_end)

        self._bsr_apply_btn = QPushButton("Apply Range")
        self._bsr_apply_btn.clicked.connect(self._on_bsr_range_apply)
        bsr_ctrl.addWidget(self._bsr_apply_btn)

        self._bsr_display_combo = QComboBox()
        self._bsr_display_combo.addItems(["Bit Values", "Hex Dump"])
        bsr_ctrl.addWidget(self._bsr_display_combo)

        bsr_ctrl.addStretch()
        bsr_layout.addLayout(bsr_ctrl)

        self._bsr_text = QTextEdit()
        self._bsr_text.setReadOnly(True)
        self._bsr_text.setFont(QFont("Consolas", 10))
        bsr_layout.addWidget(self._bsr_text)
        self._tabs.addTab(bsr_tab, "🔢 BSR Register")

        # Tab 4: EXTEST Control
        extest_tab = QWidget()
        extest_layout = QVBoxLayout(extest_tab)

        extest_info = QLabel(
            "⚠️ EXTEST drives output pins! Use with caution.\n"
            "In safe mode, all outputs are set to high-Z (no driving).\n"
            "You can set individual pin values below."
        )
        extest_info.setStyleSheet("color: #d32f2f; padding: 8px; font-weight: bold;")
        extest_layout.addWidget(extest_info)

        self._extest_pin_table = QTableWidget()
        self._extest_pin_table.setColumnCount(6)
        self._extest_pin_table.setHorizontalHeaderLabels([
            "Port", "Pin", "Function", "Output Value", "Enable Output", "Captured Input"
        ])
        self._extest_pin_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        extest_layout.addWidget(self._extest_pin_table)

        extest_btn_bar = QHBoxLayout()
        self._extest_set_all_highz_btn = QPushButton("Set All High-Z")
        self._extest_set_all_highz_btn.clicked.connect(self._on_extest_set_all_highz)
        extest_btn_bar.addWidget(self._extest_set_all_highz_btn)

        self._extest_execute_custom_btn = QPushButton("⚡ Execute EXTEST")
        self._extest_execute_custom_btn.setEnabled(False)
        self._extest_execute_custom_btn.setStyleSheet("QPushButton:enabled { color: #d32f2f; font-weight: bold; }")
        self._extest_execute_custom_btn.clicked.connect(self._on_extest_execute_custom)
        extest_btn_bar.addWidget(self._extest_execute_custom_btn)

        extest_btn_bar.addStretch()
        extest_layout.addLayout(extest_btn_bar)

        self._extest_result_text = QTextEdit()
        self._extest_result_text.setReadOnly(True)
        self._extest_result_text.setMaximumHeight(150)
        self._extest_result_text.setFont(QFont("Consolas", 9))
        extest_layout.addWidget(self._extest_result_text)

        self._tabs.addTab(extest_tab, "⚡ EXTEST Control")

        layout.addWidget(self._tabs)

        return panel

    def _create_log_panel(self) -> QWidget:
        """Create log output panel."""
        group = QGroupBox("Log")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(2, 2, 2, 2)

        self._log_text = QTextEdit()
        self._log_text.setReadOnly(True)
        self._log_text.setFont(QFont("Consolas", 9))
        self._log_text.setMaximumHeight(150)

        # Clear button
        btn_bar = QHBoxLayout()
        clear_btn = QPushButton("Clear")
        clear_btn.setFixedWidth(60)
        clear_btn.clicked.connect(self._log_text.clear)
        btn_bar.addWidget(clear_btn)
        btn_bar.addStretch()
        layout.addLayout(btn_bar)
        layout.addWidget(self._log_text)

        return group

    def _setup_toolbar(self):
        """Create toolbar."""
        toolbar = QToolBar("Main Toolbar")
        toolbar.setIconSize(QSize(24, 24))
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        # File menu actions
        load_bsdl_action = QAction("📂 Load BSDL", self)
        load_bsdl_action.setToolTip("Load a BSDL file for the selected device")
        load_bsdl_action.triggered.connect(self._on_load_bsdl)
        toolbar.addAction(load_bsdl_action)

        toolbar.addSeparator()

        # JTAG operations
        detect_action = QAction("🔍 Detect Chain", self)
        detect_action.setToolTip("Detect devices in JTAG chain")
        detect_action.triggered.connect(self._on_read_idcode)
        toolbar.addAction(detect_action)

        dual_tap_action = QAction("🔧 Dual-TAP", self)
        dual_tap_action.setToolTip("Read dual-TAP IDCODEs (Zynq)")
        dual_tap_action.triggered.connect(self._on_read_dual_tap)
        toolbar.addAction(dual_tap_action)

        sample_action = QAction("📷 SAMPLE", self)
        sample_action.setToolTip("Capture pin states (SAMPLE)")
        sample_action.triggered.connect(self._on_sample)
        toolbar.addAction(sample_action)

        extest_action = QAction("⚡ EXTEST", self)
        extest_action.setToolTip("Drive/capture pins (EXTEST)")
        extest_action.triggered.connect(self._on_extest_highz)
        toolbar.addAction(extest_action)

        toolbar.addSeparator()

        # Export
        export_action = QAction("💾 Export Results", self)
        export_action.setToolTip("Export results to file")
        export_action.triggered.connect(self._on_export)
        toolbar.addAction(export_action)

    def _setup_statusbar(self):
        """Create status bar."""
        self._statusbar = QStatusBar()
        self.setStatusBar(self._statusbar)

        self._status_label = QLabel("Ready")
        self._statusbar.addWidget(self._status_label, 1)

        self._adapter_status = QLabel("Adapter: Not connected")
        self._statusbar.addPermanentWidget(self._adapter_status)

        self._progress = QProgressBar()
        self._progress.setMaximumWidth(200)
        self._progress.setVisible(False)
        self._statusbar.addPermanentWidget(self._progress)

    def _setup_logging(self):
        """Setup logging to the log panel."""
        handler = _QtLogHandler(self._log_text)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
        logging.getLogger("xilinx_bscan").addHandler(handler)

        # Flush any pending log messages that were queued before widget existed
        if hasattr(self, '_pending_logs'):
            for msg in self._pending_logs:
                self._log_text.append(msg)
            self._pending_logs.clear()

    def _apply_style(self):
        """Apply application stylesheet."""
        self.setStyleSheet("""
            QMainWindow {
                background-color: #f5f5f5;
            }
            QGroupBox {
                font-weight: bold;
                border: 1px solid #c0c0c0;
                border-radius: 4px;
                margin-top: 8px;
                padding-top: 16px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px;
            }
            QPushButton {
                padding: 5px 12px;
                border: 1px solid #b0b0b0;
                border-radius: 3px;
                background-color: #ffffff;
            }
            QPushButton:hover {
                background-color: #e3f2fd;
                border-color: #1976d2;
            }
            QPushButton:pressed {
                background-color: #bbdefb;
            }
            QPushButton:disabled {
                color: #a0a0a0;
                background-color: #f0f0f0;
            }
            QTableWidget {
                gridline-color: #e0e0e0;
                selection-background-color: #1976d2;
                selection-color: white;
            }
            QTreeWidget {
                border: 1px solid #c0c0c0;
            }
            QTextEdit {
                border: 1px solid #c0c0c0;
            }
            QTabWidget::pane {
                border: 1px solid #c0c0c0;
            }
        """)

    # ---- Event Handlers ----

    def _on_connect(self):
        """Connect or disconnect from JTAG adapter."""
        if self._engine and self._engine.is_connected:
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        """Connect to selected JTAG adapter."""
        adapter_type = self._adapter_combo.currentText()
        url = self._adapter_url.currentText()
        freq_str = self._freq_combo.currentText()
        freq_hz = int(freq_str.replace(" MHz", "")) * 1_000_000

        try:
            if "FTDI (pyftdi)" in adapter_type:
                self._adapter = FTDIAdapter(url=url)
            elif "J-Link" in adapter_type:
                serial = url if url and not url.startswith("ftdi://") else None
                dll_path = self._dll_path_combo.currentText().strip() or None
                self._adapter = JLinkAdapter(serial_no=serial, dll_path=dll_path)
            elif "ftd2xx" in adapter_type:
                try:
                    from ..adapter.ftd2xx_adapter import FTD2XXAdapter
                    self._adapter = FTD2XXAdapter()
                except ImportError:
                    QMessageBox.warning(
                        self, "ftd2xx Not Available",
                        "ftd2xx package is not installed.\n"
                        "Install with: pip install ftd2xx\n\n"
                        "Alternatively, use the pyftdi-based FTDI adapter\n"
                        "which does NOT require ftd2xx.dll."
                    )
                    return
            else:
                self._adapter = FTDIAdapter(url=url)

            self._adapter.set_frequency(freq_hz)
            self._engine = JTAGEngine(self._adapter)
            self._engine.connect()

            self._connect_btn.setText("❌ Disconnect")
            self._connect_btn.setStyleSheet("background-color: #ffcdd2;")
            self._adapter_status.setText(f"Adapter: Connected ({adapter_type})")
            self._status_label.setText("Connected. Detect chain...")

            # Enable buttons
            self._idcode_btn.setEnabled(True)
            self._dual_tap_btn.setEnabled(True)
            self._sample_btn.setEnabled(True)
            self._extest_btn.setEnabled(True)
            self._extest_highz_btn.setEnabled(True)
            self._extest_execute_custom_btn.setEnabled(True)

            self._log("Connected to adapter: " + adapter_type)

        except Exception as e:
            QMessageBox.critical(self, "Connection Error", str(e))
            self._log(f"ERROR: {e}")

    def _disconnect(self):
        """Disconnect from JTAG adapter."""
        if self._engine:
            self._engine.disconnect()
        self._engine = None
        self._adapter = None

        self._connect_btn.setText("🔗 Connect")
        self._connect_btn.setStyleSheet("")
        self._adapter_status.setText("Adapter: Not connected")
        self._status_label.setText("Disconnected")

        self._idcode_btn.setEnabled(False)
        self._dual_tap_btn.setEnabled(False)
        self._sample_btn.setEnabled(False)
        self._extest_btn.setEnabled(False)
        self._extest_highz_btn.setEnabled(False)
        self._extest_execute_custom_btn.setEnabled(False)

        self._log("Disconnected from adapter.")

    def _on_adapter_type_changed(self, index: int):
        """Handle adapter type change - update URL hints and DLL visibility."""
        adapter_type = self._adapter_combo.currentText()

        # Update URL/Serial placeholder suggestions
        self._adapter_url.clear()
        if "J-Link" in adapter_type:
            self._adapter_url.setPlaceholderText("J-Link serial number (leave empty for auto-detect)")
            self._dll_path_combo.setPlaceholderText("Path to JLink_x64.dll (leave empty for auto-detect)")
        elif "pyftdi" in adapter_type:
            self._adapter_url.addItems([
                "ftdi://ftdi:2232/1",
                "ftdi://ftdi:4232/1",
                "ftdi://ftdi:232h/1",
            ])
            self._adapter_url.setPlaceholderText("FTDI device URL")
            self._dll_path_combo.setPlaceholderText("Not needed for pyftdi")
        elif "ftd2xx" in adapter_type:
            self._adapter_url.setPlaceholderText("FTDI device index (0, 1, ...)")
            self._dll_path_combo.setPlaceholderText("Path to ftd2xx.dll (leave empty for auto-detect)")

        # Auto-detect DLL if J-Link selected
        if "J-Link" in adapter_type:
            from ..adapter.jlink_adapter import find_jlink_dll
            dll = find_jlink_dll()
            if dll:
                self._dll_path_combo.setCurrentText(dll)
                self._log(f"Auto-detected JLink DLL: {dll}")
            else:
                self._log("JLink DLL not found. Please set DLL path manually.")

    def _on_browse_dll(self):
        """Browse for DLL file."""
        adapter_type = self._adapter_combo.currentText()
        if "J-Link" in adapter_type:
            dll_name = "JLink_x64.dll"
            filter_str = "JLink DLL (JLink_x64.dll JLinkARM.dll);;All Files (*.dll)"
        elif "ftd2xx" in adapter_type:
            dll_name = "ftd2xx.dll"
            filter_str = "FTDI DLL (ftd2xx.dll);;All Files (*.dll)"
        else:
            dll_name = ""
            filter_str = "DLL Files (*.dll);;All Files (*)"

        filepath, _ = QFileDialog.getOpenFileName(
            self, f"Select {dll_name}", "", filter_str
        )
        if filepath:
            self._dll_path_combo.setCurrentText(filepath)
            self._log(f"DLL path set: {filepath}")

    def _on_check_dll(self):
        """Check if the required DLL is available."""
        adapter_type = self._adapter_combo.currentText()

        if "J-Link" in adapter_type:
            from ..adapter.jlink_adapter import JLinkAdapter
            result = JLinkAdapter.check_dll_available()
            if result["found"]:
                self._dll_path_combo.setCurrentText(result["path"])
                QMessageBox.information(
                    self, "DLL Found ✅",
                    f"JLink_x64.dll found:\n{result['path']}"
                )
            else:
                QMessageBox.warning(
                    self, "DLL Not Found ❌",
                    result["error"]
                )
        elif "ftd2xx" in adapter_type:
            try:
                import ftd2xx
                QMessageBox.information(self, "ftd2xx ✅", "ftd2xx package is available.")
            except ImportError:
                QMessageBox.warning(
                    self, "ftd2xx Not Found ❌",
                    "ftd2xx package is not installed.\n"
                    "Install with: pip install ftd2xx\n\n"
                    "Or use the pyftdi adapter instead (no DLL needed)."
                )
        else:
            QMessageBox.information(
                self, "No DLL Needed ✅",
                "pyftdi adapter does not require any DLL.\n"
                "It uses libusb which is cross-platform."
            )

    def _on_refresh_devices(self):
        """Refresh available adapter devices."""
        adapter_type = self._adapter_combo.currentText()
        devices = []

        if "FTDI" in adapter_type:
            devices = FTDIAdapter.list_devices()
        elif "J-Link" in adapter_type:
            devices = JLinkAdapter.list_devices()

        if devices:
            self._adapter_url.clear()
            for d in devices:
                url = d.get("url", d.get("serial", ""))
                desc = d.get("description", d.get("product", ""))
                self._adapter_url.addItem(f"{url} ({desc})")
            self._log(f"Found {len(devices)} device(s).")
        else:
            self._log("No devices found. Check adapter connection.")

    def _on_load_bsdl(self):
        """Load a BSDL file."""
        filepath, _ = QFileDialog.getOpenFileName(
            self, "Load BSDL File", "",
            "BSDL Files (*.bsdl *.bsd *.txt);;All Files (*)"
        )
        if not filepath:
            return

        self._load_bsdl_file(filepath)

    def _load_bsdl_file(self, filepath: str):
        """Load and parse a BSDL file."""
        try:
            parser = BSDLParser()
            model = parser.parse_file(filepath)
            self._current_bsdl = model

            # Update BSDL info
            self._bsdl_path_label.setText(os.path.basename(filepath))
            info_text = (
                f"Entity: {model.entity_name}\n"
                f"Package: {model.package_name}\n"
                f"IR Length: {model.instruction_length}\n"
                f"BSR Length: {model.boundary_length}\n"
                f"IDCODE: {model.idcode_register}\n"
                f"Instructions:\n"
            )
            for name, opcode in model.instructions.items():
                info_text += f"  {name}: {opcode}\n"

            self._bsdl_info.setText(info_text)

            # Update BSR range spinners
            self._bsr_end.setValue(model.boundary_length)

            # If we have a chain, load BSDL into device
            if self._engine and self._engine.chain:
                for i, device in enumerate(self._engine.chain.devices):
                    if device.bsdl_model is None:
                        self._engine.chain.load_bsdl(i, model)
                        break

            # Update EXTEST pin table
            self._update_extest_pin_table(model)

            self._log(f"Loaded BSDL: {model.entity_name} (BSR={model.boundary_length})")
            self._status_label.setText(f"BSDL loaded: {model.entity_name}")

        except Exception as e:
            QMessageBox.critical(self, "BSDL Parse Error", str(e))
            self._log(f"BSDL parse error: {e}")

    def _on_read_idcode(self):
        """Read IDCODEs from JTAG chain."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Please connect to a JTAG adapter first.")
            return

        self._status_label.setText("Reading IDCODEs...")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)  # Indeterminate

        self._worker = JTAGWorker(self._engine, "detect_chain")
        self._worker.idcode_finished.connect(self._on_idcode_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.finished.connect(lambda: self._progress.setVisible(False))
        self._worker.start()

    def _on_read_dual_tap(self):
        """Read dual-TAP IDCODEs for Zynq."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Please connect to a JTAG adapter first.")
            return

        self._status_label.setText("Reading Dual-TAP IDCODEs...")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)

        self._worker = JTAGWorker(self._engine, "read_dual_tap")
        self._worker.idcode_finished.connect(self._on_dual_tap_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.finished.connect(lambda: self._progress.setVisible(False))
        self._worker.start()

    def _on_sample(self):
        """Perform SAMPLE operation."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Please connect to a JTAG adapter first.")
            return

        if self._current_bsdl is None:
            QMessageBox.warning(self, "No BSDL", "Please load a BSDL file first.")
            return

        self._status_label.setText("Performing SAMPLE...")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)

        self._worker = JTAGWorker(self._engine, "sample")
        self._worker.sample_finished.connect(self._on_sample_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.finished.connect(lambda: self._progress.setVisible(False))
        self._worker.start()

    def _on_extest(self):
        """Perform EXTEST operation (with warning)."""
        reply = QMessageBox.warning(
            self, "EXTEST Warning",
            "⚠️ EXTEST will drive output pins!\n\n"
            "Make sure the board can handle the pin states.\n"
            "All outputs will be set to safe values (high-Z) by default.\n\n"
            "Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.No:
            return

        self._do_extest(None)

    def _on_extest_highz(self):
        """Perform EXTEST in safe mode (all outputs high-Z)."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Please connect to a JTAG adapter first.")
            return

        if self._current_bsdl is None:
            QMessageBox.warning(self, "No BSDL", "Please load a BSDL file first.")
            return

        self._do_extest(None)

    def _on_extest_execute_custom(self):
        """Execute EXTEST with custom pin values from the table."""
        if not self._engine or not self._engine.is_connected:
            return
        if self._current_bsdl is None:
            return

        # Build BSR data from EXTEST pin table
        bsdl = self._current_bsdl
        bsr_data = JTAGEngine._build_safe_bsr(bsdl)

        for row in range(self._extest_pin_table.rowCount()):
            port_item = self._extest_pin_table.item(row, 0)
            if port_item is None:
                continue
            port_name = port_item.text()

            # Get output value checkbox
            val_widget = self._extest_pin_table.cellWidget(row, 3)
            enable_widget = self._extest_pin_table.cellWidget(row, 4)

            if val_widget and enable_widget:
                output_val = 1 if val_widget.isChecked() else 0
                enable = enable_widget.isChecked()

                # Find matching cells in BSDL
                for cell in bsdl.boundary_cells:
                    if cell.port_name == port_name:
                        if cell.function in ("output2", "output3"):
                            bsr_data[cell.index] = output_val
                            if cell.control_cell is not None:
                                ctrl_cell = bsdl.boundary_cells[cell.control_cell]
                                if enable:
                                    bsr_data[cell.control_cell] = 1 - (ctrl_cell.disable_value or 1)
                                else:
                                    bsr_data[cell.control_cell] = ctrl_cell.disable_value or 1
                        elif cell.function in ("control", "controlr"):
                            if enable:
                                bsr_data[cell.index] = 1 - (cell.disable_value or 1)
                            else:
                                bsr_data[cell.index] = cell.disable_value or 1

        self._do_extest(bsr_data)

    def _do_extest(self, bsr_data):
        """Execute EXTEST operation."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Please connect to a JTAG adapter first.")
            return

        if self._current_bsdl is None:
            QMessageBox.warning(self, "No BSDL", "Please load a BSDL file first.")
            return

        # Ensure BSDL is loaded into chain device
        if self._engine.chain is None:
            self._engine.detect_chain()

        for device in self._engine.chain.devices:
            if device.bsdl_model is None and self._current_bsdl:
                device.bsdl_model = self._current_bsdl
                device.ir_length = self._current_bsdl.instruction_length

        self._status_label.setText("Performing EXTEST...")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)

        kwargs = {}
        if bsr_data is not None:
            kwargs["bsr_data"] = bsr_data

        self._worker = JTAGWorker(self._engine, "extest", **kwargs)
        self._worker.extest_finished.connect(self._on_extest_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.finished.connect(lambda: self._progress.setVisible(False))
        self._worker.start()

    def _on_extest_set_all_highz(self):
        """Set all output enables to unchecked in EXTEST table."""
        for row in range(self._extest_pin_table.rowCount()):
            enable_widget = self._extest_pin_table.cellWidget(row, 4)
            if enable_widget:
                enable_widget.setChecked(False)

    def _on_export(self):
        """Export results to file."""
        filepath, _ = QFileDialog.getSaveFileName(
            self, "Export Results", "bscan_results.txt",
            "Text Files (*.txt);;All Files (*)"
        )
        if not filepath:
            return

        try:
            with open(filepath, "w") as f:
                f.write("Xilinx FPGA Boundary Scan Results\n")
                f.write("=" * 60 + "\n\n")

                # Write IDCODE results
                f.write("IDCODE Table:\n")
                for row in range(self._idcode_table.rowCount()):
                    items = []
                    for col in range(self._idcode_table.columnCount()):
                        item = self._idcode_table.item(row, col)
                        items.append(item.text() if item else "")
                    f.write("  |  ".join(items) + "\n")

                f.write("\n")

                # Write pin states
                if self._last_sample_result:
                    f.write("SAMPLE Result:\n")
                    f.write(self._last_sample_result.summary() + "\n\n")

                if self._last_extest_result:
                    f.write("EXTEST Result:\n")
                    f.write(self._last_extest_result.summary() + "\n\n")

            self._log(f"Results exported to: {filepath}")

        except Exception as e:
            QMessageBox.critical(self, "Export Error", str(e))

    # ---- Result Handlers ----

    def _on_idcode_result(self, results):
        """Handle IDCODE read results."""
        if isinstance(results, list):
            self._chain_tree.clear()
            self._idcode_table.setRowCount(len(results))

            for i, r in enumerate(results):
                # Tree item
                item = QTreeWidgetItem([
                    r.device_name,
                    f"0x{r.idcode:08X}",
                    "6",
                ])
                if r.valid:
                    item.setForeground(0, QColor(0, 128, 0))
                self._chain_tree.addTopLevelItem(item)

                # Table row
                self._idcode_table.setItem(i, 0, QTableWidgetItem(f"0x{r.idcode:08X}"))
                self._idcode_table.setItem(i, 1, QTableWidgetItem(r.device_name))
                self._idcode_table.setItem(i, 2, QTableWidgetItem(r.manufacturer_name))
                self._idcode_table.setItem(i, 3, QTableWidgetItem(f"0x{r.part_number:04X}"))
                self._idcode_table.setItem(i, 4, QTableWidgetItem(str(r.version)))
                self._idcode_table.setItem(i, 5, QTableWidgetItem("✓" if r.valid else "✗"))

            self._status_label.setText(f"Detected {len(results)} device(s)")
            self._log(f"Chain detection complete: {len(results)} device(s)")

    def _on_dual_tap_result(self, result):
        """Handle dual-TAP IDCODE result."""
        self._dual_tap_label.setText(str(result))

        # Also update the IDCODE table
        results_list = []
        if result.ps_idcode:
            results_list.append(result.ps_idcode)
        if result.pl_idcode:
            results_list.append(result.pl_idcode)
        self._on_idcode_result(results_list)

        self._status_label.setText("Dual-TAP IDCODE read complete")
        self._log("Dual-TAP IDCODE read complete")

    def _on_sample_result(self, result: SampleResult):
        """Handle SAMPLE operation result."""
        self._last_sample_result = result
        self._update_pin_table(result.pin_states)
        self._update_bsr_display(result.bsr_bits)

        self._status_label.setText(f"SAMPLE complete: {len(result.pin_states)} pins captured")
        self._log(f"SAMPLE complete: {len(result.pin_states)} pin states captured")

        # Switch to Pin States tab
        self._tabs.setCurrentIndex(1)

    def _on_extest_result(self, result: ExtestResult):
        """Handle EXTEST operation result."""
        self._last_extest_result = result
        self._update_pin_table(result.pin_states)
        self._update_bsr_display(result.bsr_bits_out)

        # Update captured input values in EXTEST table
        for row in range(self._extest_pin_table.rowCount()):
            port_item = self._extest_pin_table.item(row, 0)
            if port_item is None:
                continue
            port_name = port_item.text()

            for ps in result.pin_states:
                if ps["port_name"] == port_name and ps["function"] == "input":
                    captured_item = QTableWidgetItem(str(ps.get("bit_value", "?")))
                    self._extest_pin_table.setItem(row, 5, captured_item)

        self._extest_result_text.setText(result.summary())

        self._status_label.setText(f"EXTEST complete: {len(result.pin_states)} pins")
        self._log(f"EXTEST complete: {len(result.pin_states)} pin states")

        # Switch to Pin States tab
        self._tabs.setCurrentIndex(1)

    def _on_operation_error(self, error_msg: str):
        """Handle operation error."""
        QMessageBox.critical(self, "Operation Error", error_msg)
        self._status_label.setText(f"Error: {error_msg}")
        self._log(f"ERROR: {error_msg}")

    def _on_device_selected(self, item: QTreeWidgetItem, column: int):
        """Handle device selection in chain tree."""
        # Could load BSDL for selected device, etc.
        pass

    def _on_pin_filter_changed(self, index: int):
        """Handle pin filter change."""
        if self._last_sample_result:
            self._update_pin_table(self._last_sample_result.pin_states)
        elif self._last_extest_result:
            self._update_pin_table(self._last_extest_result.pin_states)

    def _on_bsr_range_apply(self):
        """Apply BSR display range."""
        if self._last_sample_result:
            self._update_bsr_display(self._last_sample_result.bsr_bits)
        elif self._last_extest_result:
            self._update_bsr_display(self._last_extest_result.bsr_bits_out)

    # ---- UI Update Methods ----

    def _update_pin_table(self, pin_states: list[dict]):
        """Update the pin states table."""
        filter_mode = self._pin_filter_combo.currentIndex()
        search_text = self._pin_search.currentText().strip().lower()

        filtered = pin_states
        if filter_mode == 1:  # I/O Only
            filtered = [p for p in pin_states if p["function"] in ("input", "output2", "output3")]
        elif filter_mode == 2:  # Inputs Only
            filtered = [p for p in pin_states if p["function"] == "input"]
        elif filter_mode == 3:  # Outputs Only
            filtered = [p for p in pin_states if p["function"] in ("output2", "output3")]
        elif filter_mode == 4:  # Controls Only
            filtered = [p for p in pin_states if p["function"] in ("control", "controlr")]

        if search_text:
            filtered = [p for p in filtered if search_text in p.get("port_name", "").lower()
                        or search_text in p.get("pin", "").lower()]

        self._pin_table.setRowCount(len(filtered))

        for i, ps in enumerate(filtered):
            self._pin_table.setItem(i, 0, QTableWidgetItem(str(ps.get("cell_index", ""))))
            self._pin_table.setItem(i, 1, QTableWidgetItem(ps.get("port_name", "")))
            self._pin_table.setItem(i, 2, QTableWidgetItem(ps.get("pin", "")))
            self._pin_table.setItem(i, 3, QTableWidgetItem(ps.get("cell_type", "")))
            self._pin_table.setItem(i, 4, QTableWidgetItem(ps.get("function", "")))

            val_item = QTableWidgetItem(str(ps.get("bit_value", "?")))
            if ps.get("bit_value") == 1:
                val_item.setForeground(QColor(0, 128, 0))
            else:
                val_item.setForeground(QColor(200, 0, 0))
            self._pin_table.setItem(i, 5, val_item)

            # Enabled/Disabled for outputs
            if ps.get("output_enabled") is not None:
                enabled = "Yes" if ps["output_enabled"] else "High-Z"
                enabled_item = QTableWidgetItem(enabled)
                if ps["output_enabled"]:
                    enabled_item.setForeground(QColor(0, 128, 0))
                else:
                    enabled_item.setForeground(QColor(200, 0, 0))
                self._pin_table.setItem(i, 6, enabled_item)
            else:
                self._pin_table.setItem(i, 6, QTableWidgetItem("-"))

            ctrl = str(ps.get("control_cell", "-"))
            self._pin_table.setItem(i, 7, QTableWidgetItem(ctrl))

    def _update_bsr_display(self, bsr_bits: list[int]):
        """Update BSR register display."""
        start = self._bsr_start.value()
        end = min(self._bsr_end.value(), len(bsr_bits))

        if self._bsr_display_combo.currentText() == "Hex Dump":
            text = self._format_bsr_hex(bsr_bits, start, end)
        else:
            text = self._format_bsr_bits(bsr_bits, start, end)

        self._bsr_text.setText(text)

    @staticmethod
    def _format_bsr_bits(bits: list[int], start: int, end: int) -> str:
        """Format BSR bits as readable text."""
        lines = []
        for i in range(start, end, 32):
            chunk = bits[i:min(i + 32, end)]
            bit_str = "".join(str(b) for b in chunk)
            lines.append(f"Cell {i:4d}-{min(i+31, end-1):4d}: {bit_str}")
        return "\n".join(lines)

    @staticmethod
    def _format_bsr_hex(bits: list[int], start: int, end: int) -> str:
        """Format BSR bits as hex dump."""
        lines = []
        for i in range(start, end, 8):
            chunk = bits[i:min(i + 8, end)]
            byte_val = 0
            for j, b in enumerate(chunk):
                byte_val |= (b << (7 - j))
            bit_str = "".join(str(b) for b in chunk)
            lines.append(f"Cell {i:4d}: {bit_str} = 0x{byte_val:02X}")
        return "\n".join(lines)

    def _update_extest_pin_table(self, bsdl: BSDLModel):
        """Update EXTEST control table with BSDL pin info."""
        io_cells = [c for c in bsdl.boundary_cells if c.port_name != "*"
                    and c.function in ("input", "output2", "output3", "control", "controlr")]

        self._extest_pin_table.setRowCount(len(io_cells))

        for i, cell in enumerate(io_cells):
            pin = bsdl.get_pin_for_cell(cell.index) or cell.port_name

            self._extest_pin_table.setItem(i, 0, QTableWidgetItem(cell.port_name))
            self._extest_pin_table.setItem(i, 1, QTableWidgetItem(pin))
            self._extest_pin_table.setItem(i, 2, QTableWidgetItem(cell.function))

            if cell.function in ("output2", "output3"):
                # Output value checkbox
                val_cb = QCheckBox()
                val_cb.setChecked(False)
                self._extest_pin_table.setCellWidget(i, 3, val_cb)

                # Enable output checkbox
                enable_cb = QCheckBox()
                enable_cb.setChecked(False)  # Default: high-Z (safe)
                self._extest_pin_table.setCellWidget(i, 4, enable_cb)
            elif cell.function in ("control", "controlr"):
                enable_cb = QCheckBox()
                enable_cb.setChecked(False)
                self._extest_pin_table.setCellWidget(i, 4, enable_cb)

            self._extest_pin_table.setItem(i, 5, QTableWidgetItem("-"))

    def _log(self, message: str):
        """Append a message to the log."""
        if hasattr(self, '_log_text') and self._log_text is not None:
            self._log_text.append(message)
            self._log_text.verticalScrollBar().setValue(
                self._log_text.verticalScrollBar().maximum()
            )
        else:
            # Queue messages for before the log widget is created
            if not hasattr(self, '_pending_logs'):
                self._pending_logs = []
            self._pending_logs.append(message)

    def closeEvent(self, event):
        """Handle window close."""
        if self._engine and self._engine.is_connected:
            self._engine.disconnect()
        event.accept()


class _QtLogHandler(logging.Handler):
    """Logging handler that writes to a QTextEdit widget."""

    def __init__(self, text_edit: QTextEdit):
        super().__init__()
        self._text_edit = text_edit

    def emit(self, record: logging.LogRecord):
        msg = self.format(record)
        # Use QMetaObject.invokeMethod for thread safety
        self._text_edit.append(msg)
        self._text_edit.verticalScrollBar().setValue(
            self._text_edit.verticalScrollBar().maximum()
        )
