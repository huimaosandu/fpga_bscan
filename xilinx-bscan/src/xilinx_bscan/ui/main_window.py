"""
Main Window - TopJTAG-style boundary scan UI.

Layout (matching TopJTag Probe):
- Top: Toolbar (Connect, Instruction dropdown, Run/Stop)
- Left: Pin list tree (right-click to add to waveform)
- Center: Waveform-style pin view (set 0/1/toggle per pin, like TopJTag)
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
    QToolBar, QStatusBar, QTreeWidget, QTreeWidgetItem,
    QGroupBox, QLabel, QComboBox, QPushButton, QTextEdit, QFileDialog,
    QMessageBox, QProgressBar, QTableWidget, QTableWidgetItem,
    QHeaderView, QMenu, QSpinBox, QCheckBox, QSizePolicy,
    QAbstractItemView, QLineEdit,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize, QTimer
from PyQt6.QtGui import QAction, QIcon, QFont, QColor, QPalette

from ..core.jtag import JTAGEngine
from ..core.chain import JTAGChain, ChainDevice, decode_idcode
from ..bsdl.parser import BSDLParser
from ..bsdl.model import BSDLModel, BoundaryCell
from ..adapter.base import JTAGAdapter
from ..adapter.ftdi_adapter import FTDIAdapter
from ..adapter.jlink_adapter import JLinkAdapter
from ..operation.idcode import IDCodeReader, IDCodeResult, DualTAPIDCodeResult
from ..operation.sample import SampleOperation, SampleResult
from ..operation.extest import ExtestOperation, ExtestResult

logger = logging.getLogger(__name__)


# ─── Worker Thread ───────────────────────────────────────────────────────────

class JTAGWorker(QThread):
    """Background thread for JTAG operations."""
    idcode_finished = pyqtSignal(object)
    sample_finished = pyqtSignal(object)
    extest_finished = pyqtSignal(object)
    error_occurred = pyqtSignal(str)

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


# ─── Waveform-style Pin Row Widget ──────────────────────────────────────────

class PinWaveRow(QWidget):
    """A single row in the waveform view representing one I/O pin.

    Layout: [Port Name | Pin | Type | ▼ Set 0 | ▲ Set 1 | ⇄ Toggle | State Label]
    For input-only pins, only the captured state is shown (no drive controls).
    """
    sig_changed = pyqtSignal(str, int, bool)  # port_name, output_value, output_enabled

    def __init__(self, port_name: str, pin: str, cell_type: str,
                 has_output: bool, parent=None):
        super().__init__(parent)
        self.port_name = port_name
        self._has_output = has_output
        self._output_value = 0
        self._output_enabled = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 1, 4, 1)
        layout.setSpacing(6)

        # Port name
        self._name_label = QLabel(port_name)
        self._name_label.setFixedWidth(120)
        self._name_label.setFont(QFont("Consolas", 9))
        self._name_label.setToolTip(port_name)
        layout.addWidget(self._name_label)

        # Pin
        self._pin_label = QLabel(pin)
        self._pin_label.setFixedWidth(50)
        self._pin_label.setFont(QFont("Consolas", 9))
        layout.addWidget(self._pin_label)

        # Type
        self._type_label = QLabel(cell_type)
        self._type_label.setFixedWidth(65)
        self._type_label.setFont(QFont("Consolas", 8))
        layout.addWidget(self._type_label)

        if has_output:
            # Set Low button
            self._low_btn = QPushButton("0")
            self._low_btn.setFixedSize(32, 24)
            self._low_btn.setToolTip("Drive LOW (0)")
            self._low_btn.clicked.connect(self._on_set_low)
            layout.addWidget(self._low_btn)

            # Set High button
            self._high_btn = QPushButton("1")
            self._high_btn.setFixedSize(32, 24)
            self._high_btn.setToolTip("Drive HIGH (1)")
            self._high_btn.clicked.connect(self._on_set_high)
            layout.addWidget(self._high_btn)

            # Toggle button
            self._toggle_btn = QPushButton("T")
            self._toggle_btn.setFixedSize(32, 24)
            self._toggle_btn.setToolTip("Toggle output value")
            self._toggle_btn.clicked.connect(self._on_toggle)
            layout.addWidget(self._toggle_btn)

            # High-Z button
            self._highz_btn = QPushButton("Z")
            self._highz_btn.setFixedSize(32, 24)
            self._highz_btn.setToolTip("Set High-Z (disable output)")
            self._highz_btn.clicked.connect(self._on_set_highz)
            layout.addWidget(self._highz_btn)

            # Separator
            sep = QLabel("|")
            sep.setFixedWidth(10)
            layout.addWidget(sep)

        # State display
        self._state_label = QLabel("—")
        self._state_label.setFixedWidth(100)
        self._state_label.setFont(QFont("Consolas", 10, QFont.Weight.Bold))
        layout.addWidget(self._state_label)

        layout.addStretch()

        self._update_display()

    # ── Button handlers ──

    def _on_set_low(self):
        self._output_enabled = True
        self._output_value = 0
        self._update_display()
        self.sig_changed.emit(self.port_name, self._output_value, self._output_enabled)

    def _on_set_high(self):
        self._output_enabled = True
        self._output_value = 1
        self._update_display()
        self.sig_changed.emit(self.port_name, self._output_value, self._output_enabled)

    def _on_toggle(self):
        if not self._output_enabled:
            self._output_enabled = True
        self._output_value = 1 - self._output_value
        self._update_display()
        self.sig_changed.emit(self.port_name, self._output_value, self._output_enabled)

    def _on_set_highz(self):
        self._output_enabled = False
        self._update_display()
        self.sig_changed.emit(self.port_name, self._output_value, self._output_enabled)

    # ── State update ──

    def _update_display(self):
        if self._has_output:
            if self._output_enabled:
                if self._output_value:
                    self._state_label.setText("DRIVE HIGH")
                    self._state_label.setStyleSheet("color: #2e7d32; font-weight: bold;")
                else:
                    self._state_label.setText("DRIVE LOW")
                    self._state_label.setStyleSheet("color: #1565c0; font-weight: bold;")
            else:
                self._state_label.setText("High-Z")
                self._state_label.setStyleSheet("color: #9e9e9e; font-weight: bold;")
        else:
            self._state_label.setText("—")

    def set_captured_state(self, value: int):
        """Update the captured/read state from a SAMPLE or EXTEST result."""
        if not self._has_output:
            # Input-only pin
            if value:
                self._state_label.setText("IN: HIGH")
                self._state_label.setStyleSheet("color: #2e7d32; font-weight: bold;")
            else:
                self._state_label.setText("IN: LOW")
                self._state_label.setStyleSheet("color: #1565c0; font-weight: bold;")
        # For output pins, the display shows the drive state (set by user)
        # The captured state would be shown separately if needed

    def get_drive_state(self) -> tuple[int, bool]:
        """Return (output_value, output_enabled)."""
        return self._output_value, self._output_enabled


# ─── Main Window ─────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    """Main application window - TopJTAG Probe style."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Xilinx FPGA Boundary Scan Tool")
        self.setMinimumSize(1280, 800)

        # State
        self._engine: Optional[JTAGEngine] = None
        self._adapter: Optional[JTAGAdapter] = None
        self._worker: Optional[JTAGWorker] = None
        self._current_bsdl: Optional[BSDLModel] = None
        self._last_sample_result: Optional[SampleResult] = None
        self._last_extest_result: Optional[ExtestResult] = None
        self._extest_pin_groups: dict = {}
        self._extest_current_bsdl: Optional[BSDLModel] = None
        self._is_running: bool = False

        # Waveform row widgets (port_name -> PinWaveRow)
        self._wave_rows: dict[str, PinWaveRow] = {}

        # Setup UI
        self._setup_ui()
        self._setup_toolbar()
        self._setup_statusbar()
        self._setup_logging()
        self._apply_style()

    # ═══════════════════════════════════════════════════════════════════════
    # UI Setup
    # ═══════════════════════════════════════════════════════════════════════

    def _setup_ui(self):
        """Create the main UI layout."""
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(4, 4, 4, 4)
        main_layout.setSpacing(4)

        # Top: Adapter connection bar
        adapter_bar = self._create_adapter_bar()
        main_layout.addWidget(adapter_bar)

        # Middle: Horizontal splitter (left pin list | right waveform view)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_panel = self._create_left_panel()
        splitter.addWidget(left_panel)

        right_panel = self._create_right_panel()
        splitter.addWidget(right_panel)

        splitter.setSizes([280, 800])

        main_layout.addWidget(splitter, 1)

        # Bottom: Log console
        log_panel = self._create_log_panel()
        main_layout.addWidget(log_panel)

    # ─── Adapter Bar ──────────────────────────────────────────────────────

    def _create_adapter_bar(self) -> QWidget:
        """Create adapter selection and connection bar (simplified, TopJTag style)."""
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)

        # Adapter type
        layout.addWidget(QLabel("Adapter:"))
        self._adapter_combo = QComboBox()
        self._adapter_combo.addItems(["J-Link", "FTDI (pyftdi)", "FTDI (ftd2xx)"])
        self._adapter_combo.currentIndexChanged.connect(self._on_adapter_type_changed)
        layout.addWidget(self._adapter_combo)

        # DLL Path
        layout.addWidget(QLabel("DLL:"))
        self._dll_path_combo = QComboBox()
        self._dll_path_combo.setEditable(True)
        self._dll_path_combo.setPlaceholderText("Auto-detect DLL...")
        self._dll_path_combo.setMinimumWidth(200)
        layout.addWidget(self._dll_path_combo, 1)

        browse_dll_btn = QPushButton("...")
        browse_dll_btn.setFixedWidth(32)
        browse_dll_btn.setToolTip("Browse for DLL")
        browse_dll_btn.clicked.connect(self._on_browse_dll)
        layout.addWidget(browse_dll_btn)

        # Frequency
        layout.addWidget(QLabel("Freq:"))
        self._freq_combo = QComboBox()
        self._freq_combo.addItems(["1 MHz", "5 MHz", "10 MHz", "15 MHz"])
        self._freq_combo.setCurrentIndex(0)
        layout.addWidget(self._freq_combo)

        # Connect/Disconnect
        self._connect_btn = QPushButton("Connect")
        self._connect_btn.setFixedWidth(100)
        self._connect_btn.clicked.connect(self._on_connect)
        layout.addWidget(self._connect_btn)

        # Separator
        sep1 = QLabel("|")
        layout.addWidget(sep1)

        # Instruction selector (SAMPLE / EXTEST / INTEST / BYPASS)
        layout.addWidget(QLabel("Instruction:"))
        self._instruction_combo = QComboBox()
        self._instruction_combo.addItems(["SAMPLE", "EXTEST", "INTEST", "BYPASS"])
        self._instruction_combo.setToolTip(
            "SAMPLE: Capture pin states without affecting device\n"
            "EXTEST: Drive/capture pins (boundary scan test)\n"
            "INTEST: Test internal logic\n"
            "BYPASS: Bypass device"
        )
        layout.addWidget(self._instruction_combo)

        # Run / Stop button
        self._run_btn = QPushButton("▶ Run")
        self._run_btn.setFixedWidth(80)
        self._run_btn.setEnabled(False)
        self._run_btn.setStyleSheet("QPushButton:enabled { font-weight: bold; }")
        self._run_btn.clicked.connect(self._on_run)
        layout.addWidget(self._run_btn)

        # Initialize adapter type
        self._on_adapter_type_changed(0)

        return bar

    # ─── Left Panel: Pin List ─────────────────────────────────────────────

    def _create_left_panel(self) -> QWidget:
        """Create left panel with JTAG chain + pin definition tree (TopJTag style)."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(4)

        # ── JTAG Chain group ──
        chain_group = QGroupBox("JTAG Chain")
        chain_layout = QVBoxLayout(chain_group)

        self._chain_tree = QTreeWidget()
        self._chain_tree.setHeaderLabels(["Device", "IDCODE", "IR Len"])
        self._chain_tree.setAlternatingRowColors(True)
        self._chain_tree.setMaximumHeight(120)
        chain_layout.addWidget(self._chain_tree)

        layout.addWidget(chain_group)

        # ── BSDL File group ──
        bsdl_group = QGroupBox("BSDL File")
        bsdl_layout = QVBoxLayout(bsdl_group)

        bsdl_btn_row = QHBoxLayout()
        self._load_bsdl_btn = QPushButton("Load BSDL...")
        self._load_bsdl_btn.clicked.connect(self._on_load_bsdl)
        bsdl_btn_row.addWidget(self._load_bsdl_btn)

        self._bsdl_path_label = QLabel("No BSDL loaded")
        self._bsdl_path_label.setWordWrap(True)
        self._bsdl_path_label.setStyleSheet("color: #888; font-size: 10px;")
        bsdl_btn_row.addWidget(self._bsdl_path_label, 1)
        bsdl_layout.addLayout(bsdl_btn_row)

        self._bsdl_info = QTextEdit()
        self._bsdl_info.setReadOnly(True)
        self._bsdl_info.setMaximumHeight(100)
        self._bsdl_info.setFont(QFont("Consolas", 8))
        bsdl_layout.addWidget(self._bsdl_info)

        layout.addWidget(bsdl_group)

        # ── Pin Definitions tree (TopJTag style: right-click → Add to Waveform) ──
        pin_group = QGroupBox("Pin Definitions")
        pin_layout = QVBoxLayout(pin_group)

        # Filter bar
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Filter:"))
        self._pin_filter_combo = QComboBox()
        self._pin_filter_combo.addItems([
            "All Pins", "I/O Only", "Inputs Only",
            "Outputs Only", "Controls Only",
        ])
        filter_row.addWidget(self._pin_filter_combo)
        self._pin_search_edit = QLineEdit()
        self._pin_search_edit.setPlaceholderText("Search pin...")
        self._pin_search_edit.setMaximumWidth(120)
        filter_row.addWidget(self._pin_search_edit, 1)
        pin_layout.addLayout(filter_row)

        self._pin_tree = QTreeWidget()
        self._pin_tree.setHeaderLabels(["Port", "Pin", "Type"])
        self._pin_tree.setAlternatingRowColors(True)
        self._pin_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._pin_tree.customContextMenuRequested.connect(self._on_pin_tree_context_menu)
        pin_layout.addWidget(self._pin_tree)

        # Add all I/O to waveform button
        add_all_btn = QPushButton("Add All I/O to Waveform")
        add_all_btn.clicked.connect(self._on_add_all_io_to_waveform)
        pin_layout.addWidget(add_all_btn)

        layout.addWidget(pin_group, 1)

        return panel

    # ─── Right Panel: Waveform View ───────────────────────────────────────

    def _create_right_panel(self) -> QWidget:
        """Create right panel with waveform-style pin control (TopJTag style)."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 2, 2, 2)

        # Top bar with controls
        ctrl_bar = QHBoxLayout()

        ctrl_bar.addWidget(QLabel("Waveform View"))

        ctrl_bar.addStretch()

        # Batch controls (like TopJTag)
        self._set_all_highz_btn = QPushButton("All High-Z")
        self._set_all_highz_btn.setEnabled(False)
        self._set_all_highz_btn.setToolTip("Set all outputs to High-Z (safe)")
        self._set_all_highz_btn.clicked.connect(self._on_set_all_highz)
        ctrl_bar.addWidget(self._set_all_highz_btn)

        self._set_all_low_btn = QPushButton("All Low")
        self._set_all_low_btn.setEnabled(False)
        self._set_all_low_btn.setToolTip("Drive all outputs LOW")
        self._set_all_low_btn.clicked.connect(self._on_set_all_low)
        ctrl_bar.addWidget(self._set_all_low_btn)

        self._set_all_high_btn = QPushButton("All High")
        self._set_all_high_btn.setEnabled(False)
        self._set_all_high_btn.setToolTip("Drive all outputs HIGH")
        self._set_all_high_btn.clicked.connect(self._on_set_all_high)
        ctrl_bar.addWidget(self._set_all_high_btn)

        # Waveform filter
        self._wave_filter_combo = QComboBox()
        self._wave_filter_combo.addItems([
            "All I/O", "IO_ Only", "PS_MIO Only", "PS_DDR Only",
            "Outputs Only", "Inputs Only",
        ])
        self._wave_filter_combo.currentIndexChanged.connect(self._on_wave_filter_changed)
        ctrl_bar.addWidget(self._wave_filter_combo)

        self._wave_search_edit = QLineEdit()
        self._wave_search_edit.setPlaceholderText("Search...")
        self._wave_search_edit.setMaximumWidth(120)
        self._wave_search_edit.textChanged.connect(self._on_wave_search_changed)
        ctrl_bar.addWidget(self._wave_search_edit)

        layout.addLayout(ctrl_bar)

        # Waveform scroll area - contains pin rows
        self._wave_container = QWidget()
        self._wave_layout = QVBoxLayout(self._wave_container)
        self._wave_layout.setContentsMargins(0, 0, 0, 0)
        self._wave_layout.setSpacing(1)
        self._wave_layout.addStretch()

        # Header row
        header = self._create_wave_header()
        layout.addWidget(header)

        # Scrollable waveform area
        from PyQt6.QtWidgets import QScrollArea
        scroll = QScrollArea()
        scroll.setWidget(self._wave_container)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(scroll, 1)

        # BSR Register display (collapsible)
        bsr_group = QGroupBox("BSR Register")
        bsr_layout = QVBoxLayout(bsr_group)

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

        self._bsr_apply_btn = QPushButton("Apply")
        self._bsr_apply_btn.clicked.connect(self._on_bsr_range_apply)
        bsr_ctrl.addWidget(self._bsr_apply_btn)

        self._bsr_display_combo = QComboBox()
        self._bsr_display_combo.addItems(["Bit Values", "Hex Dump"])
        bsr_ctrl.addWidget(self._bsr_display_combo)

        bsr_ctrl.addStretch()
        bsr_layout.addLayout(bsr_ctrl)

        self._bsr_text = QTextEdit()
        self._bsr_text.setReadOnly(True)
        self._bsr_text.setFont(QFont("Consolas", 9))
        self._bsr_text.setMaximumHeight(100)
        bsr_layout.addWidget(self._bsr_text)

        # Collapsible by default
        bsr_group.setCheckable(True)
        bsr_group.setChecked(False)
        layout.addWidget(bsr_group)

        return panel

    def _create_wave_header(self) -> QWidget:
        """Create header row for waveform view."""
        header = QWidget()
        layout = QHBoxLayout(header)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(6)

        lbl = QLabel("Port Name")
        lbl.setFixedWidth(120)
        lbl.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        layout.addWidget(lbl)

        lbl2 = QLabel("Pin")
        lbl2.setFixedWidth(50)
        lbl2.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        layout.addWidget(lbl2)

        lbl3 = QLabel("Type")
        lbl3.setFixedWidth(65)
        lbl3.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        layout.addWidget(lbl3)

        lbl4 = QLabel("Drive: 0 / 1 / T / Z")
        lbl4.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        layout.addWidget(lbl4)

        lbl5 = QLabel("|")
        lbl5.setFixedWidth(10)
        layout.addWidget(lbl5)

        lbl6 = QLabel("State")
        lbl6.setFixedWidth(100)
        lbl6.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        layout.addWidget(lbl6)

        layout.addStretch()

        header.setStyleSheet("background-color: #e0e0e0; border-bottom: 1px solid #bbb;")
        return header

    # ─── Log Panel ────────────────────────────────────────────────────────

    def _create_log_panel(self) -> QWidget:
        """Create log output panel."""
        group = QGroupBox("Log")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(2, 2, 2, 2)

        btn_bar = QHBoxLayout()
        clear_btn = QPushButton("Clear")
        clear_btn.setFixedWidth(60)
        clear_btn.clicked.connect(lambda: self._log_text.clear())
        btn_bar.addWidget(clear_btn)
        btn_bar.addStretch()
        layout.addLayout(btn_bar)

        self._log_text = QTextEdit()
        self._log_text.setReadOnly(True)
        self._log_text.setFont(QFont("Consolas", 9))
        self._log_text.setMaximumHeight(130)
        layout.addWidget(self._log_text)

        return group

    # ─── Toolbar ──────────────────────────────────────────────────────────

    def _setup_toolbar(self):
        """Create toolbar."""
        toolbar = QToolBar("Main Toolbar")
        toolbar.setIconSize(QSize(20, 20))
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        # File
        load_bsdl_action = QAction("Load BSDL", self)
        load_bsdl_action.setToolTip("Load a BSDL file for the selected device")
        load_bsdl_action.triggered.connect(self._on_load_bsdl)
        toolbar.addAction(load_bsdl_action)

        toolbar.addSeparator()

        # Detect Chain (replaces both IDCODE and Dual-TAP)
        detect_action = QAction("Detect Chain", self)
        detect_action.setToolTip("Detect devices in JTAG chain (reads IDCODEs)")
        detect_action.triggered.connect(self._on_detect_chain)
        toolbar.addAction(detect_action)

        toolbar.addSeparator()

        # Instruction selector in toolbar
        toolbar.addWidget(QLabel(" Instruction: "))
        self._toolbar_instruction_combo = QComboBox()
        self._toolbar_instruction_combo.addItems(["SAMPLE", "EXTEST", "INTEST", "BYPASS"])
        self._toolbar_instruction_combo.setToolTip("Select JTAG instruction")
        self._toolbar_instruction_combo.currentIndexChanged.connect(
            lambda idx: self._instruction_combo.setCurrentIndex(idx)
        )
        self._instruction_combo.currentIndexChanged.connect(
            lambda idx: self._toolbar_instruction_combo.setCurrentIndex(idx)
        )
        toolbar.addWidget(self._toolbar_instruction_combo)

        # Run in toolbar
        self._toolbar_run_btn = QPushButton("▶ Run")
        self._toolbar_run_btn.setEnabled(False)
        self._toolbar_run_btn.clicked.connect(self._on_run)
        toolbar.addWidget(self._toolbar_run_btn)

        toolbar.addSeparator()

        # Export
        export_action = QAction("Export", self)
        export_action.setToolTip("Export results to file")
        export_action.triggered.connect(self._on_export)
        toolbar.addAction(export_action)

    # ─── Status Bar ───────────────────────────────────────────────────────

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

    # ─── Logging ──────────────────────────────────────────────────────────

    def _setup_logging(self):
        """Setup logging to the log panel."""
        handler = _QtLogHandler(self._log_text)
        handler.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"
        ))
        logging.getLogger("xilinx_bscan").addHandler(handler)

        if hasattr(self, '_pending_logs'):
            for msg in self._pending_logs:
                self._log_text.append(msg)
            self._pending_logs.clear()

    # ─── Stylesheet ───────────────────────────────────────────────────────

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
                padding: 4px 10px;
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
            PinWaveRow {
                border-bottom: 1px solid #eee;
            }
        """)

    # ═══════════════════════════════════════════════════════════════════════
    # Event Handlers - Connection
    # ═══════════════════════════════════════════════════════════════════════

    def _on_connect(self):
        """Connect or disconnect from JTAG adapter."""
        if self._engine and self._engine.is_connected:
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        """Connect to selected JTAG adapter."""
        adapter_type = self._adapter_combo.currentText()
        freq_str = self._freq_combo.currentText()
        freq_hz = int(freq_str.replace(" MHz", "")) * 1_000_000

        try:
            if "FTDI (pyftdi)" in adapter_type:
                self._adapter = FTDIAdapter(url="")
            elif "J-Link" in adapter_type:
                dll_path = self._dll_path_combo.currentText().strip() or None
                self._adapter = JLinkAdapter(serial_no=None, dll_path=dll_path)
            elif "ftd2xx" in adapter_type:
                try:
                    from ..adapter.ftd2xx_adapter import FTD2XXAdapter
                    self._adapter = FTD2XXAdapter()
                except ImportError:
                    QMessageBox.warning(
                        self, "ftd2xx Not Available",
                        "ftd2xx package is not installed.\n"
                        "Install with: pip install ftd2xx\n\n"
                        "Alternatively, use the pyftdi-based FTDI adapter."
                    )
                    return
            else:
                self._adapter = FTDIAdapter(url="")

            self._adapter.set_frequency(freq_hz)
            self._engine = JTAGEngine(self._adapter)
            self._engine.connect()

            self._connect_btn.setText("Disconnect")
            self._connect_btn.setStyleSheet(
                "background-color: #ffcdd2; border: 1px solid #e57373;"
            )
            self._adapter_status.setText(f"Adapter: Connected ({adapter_type})")
            self._status_label.setText("Connected. Detect chain or load BSDL...")

            # Enable controls
            self._run_btn.setEnabled(True)
            self._toolbar_run_btn.setEnabled(True)
            self._set_all_highz_btn.setEnabled(True)
            self._set_all_low_btn.setEnabled(True)
            self._set_all_high_btn.setEnabled(True)

            self._log(f"Connected to adapter: {adapter_type}")

            # Auto-detect chain
            self._on_detect_chain()

        except Exception as e:
            QMessageBox.critical(self, "Connection Error", str(e))
            self._log(f"ERROR: {e}")

    def _disconnect(self):
        """Disconnect from JTAG adapter."""
        if self._engine:
            self._engine.disconnect()
        self._engine = None
        self._adapter = None

        self._connect_btn.setText("Connect")
        self._connect_btn.setStyleSheet("")
        self._adapter_status.setText("Adapter: Not connected")
        self._status_label.setText("Disconnected")

        self._run_btn.setEnabled(False)
        self._toolbar_run_btn.setEnabled(False)
        self._set_all_highz_btn.setEnabled(False)
        self._set_all_low_btn.setEnabled(False)
        self._set_all_high_btn.setEnabled(False)

        self._log("Disconnected from adapter.")

    def _on_adapter_type_changed(self, index: int):
        """Handle adapter type change."""
        adapter_type = self._adapter_combo.currentText()
        if "J-Link" in adapter_type:
            self._dll_path_combo.setPlaceholderText("Path to JLink_x64.dll (auto-detect)")
            try:
                from ..adapter.jlink_adapter import find_jlink_dll
                dll = find_jlink_dll()
                if dll:
                    self._dll_path_combo.setCurrentText(dll)
            except Exception:
                pass
        elif "pyftdi" in adapter_type:
            self._dll_path_combo.setPlaceholderText("Not needed for pyftdi")
        elif "ftd2xx" in adapter_type:
            self._dll_path_combo.setPlaceholderText("Path to ftd2xx.dll (auto-detect)")

    def _on_browse_dll(self):
        """Browse for DLL file."""
        adapter_type = self._adapter_combo.currentText()
        if "J-Link" in adapter_type:
            filter_str = "JLink DLL (JLink_x64.dll JLinkARM.dll);;All Files (*.dll)"
        elif "ftd2xx" in adapter_type:
            filter_str = "FTDI DLL (ftd2xx.dll);;All Files (*.dll)"
        else:
            filter_str = "DLL Files (*.dll);;All Files (*)"

        filepath, _ = QFileDialog.getOpenFileName(
            self, "Select DLL", "", filter_str
        )
        if filepath:
            self._dll_path_combo.setCurrentText(filepath)

    # ═══════════════════════════════════════════════════════════════════════
    # Event Handlers - BSDL & Chain Detection
    # ═══════════════════════════════════════════════════════════════════════

    def _on_detect_chain(self):
        """Detect devices in JTAG chain (replaces separate IDCODE + Dual-TAP)."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected",
                                "Please connect to a JTAG adapter first.")
            return

        self._status_label.setText("Detecting JTAG chain...")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)

        self._worker = JTAGWorker(self._engine, "detect_chain")
        self._worker.idcode_finished.connect(self._on_idcode_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.finished.connect(lambda: self._progress.setVisible(False))
        self._worker.start()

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
            self._bsdl_path_label.setStyleSheet("color: #2e7d32; font-size: 10px;")
            info_text = (
                f"Entity: {model.entity_name}\n"
                f"IR Length: {model.instruction_length}  |  "
                f"BSR Length: {model.boundary_length}\n"
                f"IDCODE: {model.idcode_register}"
            )
            self._bsdl_info.setText(info_text)

            # Update BSR range
            self._bsr_end.setValue(model.boundary_length)

            # Load BSDL into chain device
            if self._engine and self._engine.chain:
                for i, device in enumerate(self._engine.chain.devices):
                    if device.bsdl_model is None:
                        self._engine.chain.load_bsdl(i, model)
                        break

            # Update pin tree and waveform
            self._update_pin_tree(model)
            self._build_waveform_rows(model)

            self._log(f"Loaded BSDL: {model.entity_name} (BSR={model.boundary_length})")
            self._status_label.setText(f"BSDL loaded: {model.entity_name}")

        except Exception as e:
            QMessageBox.critical(self, "BSDL Parse Error", str(e))
            self._log(f"BSDL parse error: {e}")

    # ═══════════════════════════════════════════════════════════════════════
    # Event Handlers - Run Operation (SAMPLE / EXTEST)
    # ═══════════════════════════════════════════════════════════════════════

    def _on_run(self):
        """Run the selected instruction (SAMPLE or EXTEST)."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected",
                                "Please connect to a JTAG adapter first.")
            return

        if self._current_bsdl is None:
            QMessageBox.warning(self, "No BSDL",
                                "Please load a BSDL file first.")
            return

        instruction = self._instruction_combo.currentText()

        if instruction == "SAMPLE":
            self._run_sample()
        elif instruction == "EXTEST":
            self._run_extest()
        elif instruction == "INTEST":
            QMessageBox.information(self, "Not Implemented",
                                    "INTEST is not yet implemented.")
        elif instruction == "BYPASS":
            self._log("BYPASS selected - no operation to run.")

    def _run_sample(self):
        """Execute SAMPLE operation."""
        self._status_label.setText("Performing SAMPLE...")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)

        self._worker = JTAGWorker(self._engine, "sample")
        self._worker.sample_finished.connect(self._on_sample_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.finished.connect(lambda: self._progress.setVisible(False))
        self._worker.start()

    def _run_extest(self):
        """Execute EXTEST with current waveform pin settings."""
        # Build BSR data from waveform rows
        bsr_data = self._build_bsr_from_waveform()
        self._do_extest(bsr_data)

    def _do_extest(self, bsr_data):
        """Execute EXTEST operation."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected",
                                "Please connect to a JTAG adapter first.")
            return

        if self._current_bsdl is None:
            QMessageBox.warning(self, "No BSDL",
                                "Please load a BSDL file first.")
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

    def _build_bsr_from_waveform(self) -> list[int]:
        """Build BSR data from the waveform row states."""
        bsdl = self._current_bsdl
        if not bsdl:
            return []

        bsr_data = JTAGEngine._build_safe_bsr(bsdl)

        for port_name, row_widget in self._wave_rows.items():
            cells = self._extest_pin_groups.get(port_name)
            if cells is None:
                continue

            ctrl_cell = cells["control"]
            out_cell = cells["output"]

            if ctrl_cell and out_cell:
                output_val, output_enabled = row_widget.get_drive_state()

                # Set output value
                bsr_data[out_cell.index] = output_val

                # Set control cell
                if output_enabled:
                    bsr_data[ctrl_cell.index] = 1 - (
                        ctrl_cell.safe_value if ctrl_cell.safe_value is not None else 1
                    )
                else:
                    bsr_data[ctrl_cell.index] = (
                        ctrl_cell.safe_value if ctrl_cell.safe_value is not None else 1
                    )

        return bsr_data

    # ═══════════════════════════════════════════════════════════════════════
    # Event Handlers - Waveform Batch Controls
    # ═══════════════════════════════════════════════════════════════════════

    def _on_set_all_highz(self):
        """Set all outputs to High-Z."""
        for row_widget in self._wave_rows.values():
            if row_widget._has_output:
                row_widget._on_set_highz()

    def _on_set_all_low(self):
        """Set all outputs to drive LOW."""
        for row_widget in self._wave_rows.values():
            if row_widget._has_output:
                row_widget._on_set_low()

    def _on_set_all_high(self):
        """Set all outputs to drive HIGH."""
        for row_widget in self._wave_rows.values():
            if row_widget._has_output:
                row_widget._on_set_high()

    # ═══════════════════════════════════════════════════════════════════════
    # Event Handlers - Pin Tree & Waveform
    # ═══════════════════════════════════════════════════════════════════════

    def _on_pin_tree_context_menu(self, position):
        """Right-click context menu on pin tree → Add to Waveform."""
        item = self._pin_tree.itemAt(position)
        if not item:
            return

        menu = QMenu(self)
        add_action = menu.addAction("Add to Waveform")
        add_all_action = menu.addAction("Add All I/O to Waveform")

        action = menu.exec(self._pin_tree.mapToGlobal(position))

        if action == add_action:
            port_name = item.text(0)
            self._add_pin_to_waveform(port_name)
        elif action == add_all_action:
            self._on_add_all_io_to_waveform()

    def _on_add_all_io_to_waveform(self):
        """Add all I/O pins to waveform view."""
        if not self._current_bsdl:
            return

        # Show all rows
        for port_name, row_widget in self._wave_rows.items():
            row_widget.setVisible(True)

        self._log(f"Added all {len(self._wave_rows)} pins to waveform view")

    def _add_pin_to_waveform(self, port_name: str):
        """Make a specific pin visible in the waveform view."""
        if port_name in self._wave_rows:
            self._wave_rows[port_name].setVisible(True)

    def _on_wave_filter_changed(self, index: int):
        """Filter waveform view by pin type."""
        self._apply_waveform_filter()

    def _on_wave_search_changed(self, text: str):
        """Search waveform view by pin name."""
        self._apply_waveform_filter()

    def _apply_waveform_filter(self):
        """Apply filter and search to waveform rows."""
        if not self._wave_rows or not self._current_bsdl:
            return

        filter_mode = self._wave_filter_combo.currentIndex()
        search_text = self._wave_search_edit.text().strip().lower()

        bsdl = self._current_bsdl
        for port_name, row_widget in self._wave_rows.items():
            cells = self._extest_pin_groups.get(port_name)
            if cells is None:
                row_widget.setVisible(False)
                continue

            has_output = cells["output"] is not None
            has_input = cells["input"] is not None

            visible = True

            # Filter by type
            if filter_mode == 1:  # IO_ Only
                visible = port_name.startswith("IO_")
            elif filter_mode == 2:  # PS_MIO Only
                visible = port_name.startswith("PS_MIO")
            elif filter_mode == 3:  # PS_DDR Only
                visible = port_name.startswith("PS_DDR")
            elif filter_mode == 4:  # Outputs Only
                visible = has_output
            elif filter_mode == 5:  # Inputs Only
                visible = has_input and not has_output

            # Search filter
            if visible and search_text:
                visible = search_text in port_name.lower()

            row_widget.setVisible(visible)

    # ═══════════════════════════════════════════════════════════════════════
    # Result Handlers
    # ═══════════════════════════════════════════════════════════════════════

    def _on_idcode_result(self, results):
        """Handle IDCODE read results - auto detect dual-TAP for Zynq."""
        if isinstance(results, list):
            self._chain_tree.clear()

            for i, r in enumerate(results):
                item = QTreeWidgetItem([
                    r.device_name,
                    f"0x{r.idcode:08X}",
                    "6",
                ])
                if r.valid:
                    item.setForeground(0, QColor(0, 128, 0))
                self._chain_tree.addTopLevelItem(item)

            # If we detected 2 devices, try dual-TAP read for Zynq
            if len(results) == 2:
                try:
                    reader = IDCodeReader(self._engine)
                    dual_result = reader.read_dual_tap()
                    if dual_result.ps_idcode or dual_result.pl_idcode:
                        self._chain_tree.clear()

                        if dual_result.ps_idcode:
                            ps_item = QTreeWidgetItem([
                                f"PS (ARM DAP)",
                                f"0x{dual_result.ps_idcode.idcode:08X}",
                                "4",
                            ])
                            ps_item.setForeground(0, QColor(0, 128, 0))
                            self._chain_tree.addTopLevelItem(ps_item)

                        if dual_result.pl_idcode:
                            pl_item = QTreeWidgetItem([
                                f"PL (FPGA)",
                                f"0x{dual_result.pl_idcode.idcode:08X}",
                                "6",
                            ])
                            pl_item.setForeground(0, QColor(0, 128, 0))
                            self._chain_tree.addTopLevelItem(pl_item)

                        self._log(
                            f"Dual-TAP detected: PS=0x{dual_result.ps_idcode.idcode:08X}, "
                            f"PL=0x{dual_result.pl_idcode.idcode:08X}"
                        )
                except Exception as e:
                    logger.debug(f"Dual-TAP read failed (non-Zynq?): {e}")

            n_devices = self._chain_tree.topLevelItemCount()
            self._status_label.setText(f"Detected {n_devices} device(s)")
            self._log(f"Chain detection complete: {n_devices} device(s)")

    def _on_sample_result(self, result: SampleResult):
        """Handle SAMPLE operation result."""
        self._last_sample_result = result

        # Update waveform row captured states
        for ps in result.pin_states:
            port_name = ps.get("port_name", "")
            if port_name in self._wave_rows:
                val = ps.get("bit_value", 0)
                self._wave_rows[port_name].set_captured_state(val)

        # Update BSR display
        self._update_bsr_display(result.bsr_bits)

        self._status_label.setText(
            f"SAMPLE complete: {len(result.pin_states)} pins captured"
        )
        self._log(f"SAMPLE complete: {len(result.pin_states)} pin states captured")

    def _on_extest_result(self, result: ExtestResult):
        """Handle EXTEST operation result."""
        self._last_extest_result = result

        # Update waveform row captured states
        if hasattr(self, '_extest_pin_groups') and self._extest_pin_groups:
            for port_name, cells in self._extest_pin_groups.items():
                in_cell = cells["input"]
                ctrl_cell = cells["control"]
                out_cell = cells["output"]

                if port_name not in self._wave_rows:
                    continue
                row_widget = self._wave_rows[port_name]

                # Update captured input
                if in_cell and in_cell.index < len(result.bsr_bits_out):
                    input_val = result.bsr_bits_out[in_cell.index]
                    row_widget.set_captured_state(input_val)

        # Update BSR display
        self._update_bsr_display(result.bsr_bits_out)

        self._status_label.setText(
            f"EXTEST complete: {len(result.pin_states)} pins"
        )
        self._log(f"EXTEST complete: {len(result.pin_states)} pin states")

    def _on_operation_error(self, error_msg: str):
        """Handle operation error."""
        QMessageBox.critical(self, "Operation Error", error_msg)
        self._status_label.setText(f"Error: {error_msg}")
        self._log(f"ERROR: {error_msg}")

    # ═══════════════════════════════════════════════════════════════════════
    # UI Update Methods
    # ═══════════════════════════════════════════════════════════════════════

    def _update_pin_tree(self, bsdl: BSDLModel):
        """Update the pin definitions tree from BSDL model."""
        self._pin_tree.clear()

        # Build pin groups
        cell_by_index = {c.index: c for c in bsdl.boundary_cells}
        pin_groups: dict[str, dict] = {}
        for cell in bsdl.boundary_cells:
            if cell.port_name == "*":
                continue
            if cell.port_name not in pin_groups:
                pin_groups[cell.port_name] = {
                    "control": None, "output": None, "input": None,
                }
            if cell.function in ("output2", "output3"):
                pin_groups[cell.port_name]["output"] = cell
                if cell.control_cell is not None and cell.control_cell in cell_by_index:
                    pin_groups[cell.port_name]["control"] = cell_by_index[cell.control_cell]
            elif cell.function == "input":
                pin_groups[cell.port_name]["input"] = cell

        self._extest_pin_groups = pin_groups
        self._extest_current_bsdl = bsdl

        # Populate tree
        for port_name, cells in pin_groups.items():
            has_output = cells["output"] is not None
            has_input = cells["input"] is not None
            ctrl_cell = cells["control"]

            # Determine cell type label
            if has_output and has_input:
                cell_type = "inout"
            elif has_output:
                cell_type = "output3" if cells["output"].function == "output3" else "output2"
            else:
                cell_type = "input"

            # Get physical pin
            rep_cell = cells["output"] or cells["input"]
            pin = bsdl.get_pin_for_cell(rep_cell.index) or ""

            item = QTreeWidgetItem([port_name, pin, cell_type])
            if has_output:
                item.setForeground(0, QColor(0, 100, 0))  # Green = I/O
            else:
                item.setForeground(0, QColor(0, 0, 150))  # Blue = input
            self._pin_tree.addTopLevelItem(item)

        self._pin_tree.resizeColumnToContents(0)
        self._pin_tree.resizeColumnToContents(1)
        self._log(f"Pin tree: {self._pin_tree.topLevelItemCount()} pins loaded")

    def _build_waveform_rows(self, bsdl: BSDLModel):
        """Build waveform rows from BSDL model (all I/O pins)."""
        # Clear existing rows
        for row_widget in self._wave_rows.values():
            row_widget.deleteLater()
        self._wave_rows.clear()

        # Remove stretch from layout, we'll add it back
        while self._wave_layout.count():
            item = self._wave_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        pin_groups = self._extest_pin_groups

        for port_name, cells in pin_groups.items():
            has_output = cells["output"] is not None
            has_input = cells["input"] is not None
            ctrl_cell = cells["control"]

            # Determine cell type
            if has_output and has_input:
                cell_type = "inout"
            elif has_output:
                cell_type = cells["output"].function
            else:
                cell_type = "input"

            # Get physical pin
            rep_cell = cells["output"] or cells["input"]
            pin = bsdl.get_pin_for_cell(rep_cell.index) or ""

            row = PinWaveRow(port_name, pin, cell_type, has_output=has_output)
            row.sig_changed.connect(self._on_pin_drive_changed)
            self._wave_rows[port_name] = row
            self._wave_layout.addWidget(row)

        self._wave_layout.addStretch()
        self._log(f"Waveform: {len(self._wave_rows)} pin rows created")

    def _on_pin_drive_changed(self, port_name: str, output_value: int,
                               output_enabled: bool):
        """Handle a pin drive state change in the waveform view.

        If in EXTEST mode, immediately re-run EXTEST with updated values
        (like TopJTag's real-time pin control).
        """
        instruction = self._instruction_combo.currentText()
        if instruction == "EXTEST" and self._engine and self._engine.is_connected:
            # Auto-run EXTEST with updated pin states (TopJTag behavior)
            bsr_data = self._build_bsr_from_waveform()
            self._do_extest(bsr_data)

    # ─── BSR Display ──────────────────────────────────────────────────────

    def _on_bsr_range_apply(self):
        """Apply BSR display range."""
        if self._last_sample_result:
            self._update_bsr_display(self._last_sample_result.bsr_bits)
        elif self._last_extest_result:
            self._update_bsr_display(self._last_extest_result.bsr_bits_out)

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
        lines = []
        for i in range(start, end, 32):
            chunk = bits[i:min(i + 32, end)]
            bit_str = "".join(str(b) for b in chunk)
            lines.append(f"Cell {i:4d}-{min(i+31, end-1):4d}: {bit_str}")
        return "\n".join(lines)

    @staticmethod
    def _format_bsr_hex(bits: list[int], start: int, end: int) -> str:
        lines = []
        for i in range(start, end, 8):
            chunk = bits[i:min(i + 8, end)]
            byte_val = 0
            for j, b in enumerate(chunk):
                byte_val |= (b << (7 - j))
            bit_str = "".join(str(b) for b in chunk)
            lines.append(f"Cell {i:4d}: {bit_str} = 0x{byte_val:02X}")
        return "\n".join(lines)

    # ─── Export ────────────────────────────────────────────────────────────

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

                # Chain info
                f.write("JTAG Chain:\n")
                for i in range(self._chain_tree.topLevelItemCount()):
                    item = self._chain_tree.topLevelItem(i)
                    f.write(f"  {item.text(0)}: {item.text(1)} (IR={item.text(2)})\n")

                f.write("\n")

                # SAMPLE result
                if self._last_sample_result:
                    f.write("SAMPLE Result:\n")
                    f.write(self._last_sample_result.summary() + "\n\n")

                # EXTEST result
                if self._last_extest_result:
                    f.write("EXTEST Result:\n")
                    f.write(self._last_extest_result.summary() + "\n\n")

                # Pin states from waveform
                f.write("Pin Drive States:\n")
                for port_name, row_widget in self._wave_rows.items():
                    val, enabled = row_widget.get_drive_state()
                    if row_widget._has_output:
                        state = f"DRIVE {'HIGH' if val else 'LOW'}" if enabled else "High-Z"
                    else:
                        state = row_widget._state_label.text()
                    f.write(f"  {port_name}: {state}\n")

            self._log(f"Results exported to: {filepath}")

        except Exception as e:
            QMessageBox.critical(self, "Export Error", str(e))

    # ─── Logging ──────────────────────────────────────────────────────────

    def _log(self, message: str):
        """Append a message to the log."""
        if hasattr(self, '_log_text') and self._log_text is not None:
            self._log_text.append(message)
            self._log_text.verticalScrollBar().setValue(
                self._log_text.verticalScrollBar().maximum()
            )
        else:
            if not hasattr(self, '_pending_logs'):
                self._pending_logs = []
            self._pending_logs.append(message)

    def closeEvent(self, event):
        """Handle window close."""
        if self._engine and self._engine.is_connected:
            self._engine.disconnect()
        event.accept()


# ═════════════════════════════════════════════════════════════════════════════
# Log Handler
# ═════════════════════════════════════════════════════════════════════════════

class _QtLogHandler(logging.Handler):
    """Logging handler that writes to a QTextEdit widget."""

    def __init__(self, text_edit: QTextEdit):
        super().__init__()
        self._text_edit = text_edit

    def emit(self, record: logging.LogRecord):
        msg = self.format(record)
        self._text_edit.append(msg)
        self._text_edit.verticalScrollBar().setValue(
            self._text_edit.verticalScrollBar().maximum()
        )
