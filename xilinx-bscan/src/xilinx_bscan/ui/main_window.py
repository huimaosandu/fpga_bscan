"""
Main Window - TopJTag-style boundary scan UI.

Layout:
- Top: Toolbar (Connect, Instruction, Run)
- Left: Pin definitions tree
- Right: Pin state view (table with drive controls for EXTEST)
- Bottom: Log console
"""

from __future__ import annotations

import os
import logging
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QToolBar, QStatusBar, QTreeWidget, QTreeWidgetItem,
    QGroupBox, QLabel, QComboBox, QPushButton, QTextEdit, QFileDialog,
    QMessageBox, QProgressBar, QMenu, QSpinBox, QCheckBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QScrollArea, QSizePolicy, QLineEdit,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize, QTimer
from PyQt6.QtGui import QAction, QFont, QColor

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

# ─── TCK Frequency Options ─────────────────────────────────────────────────

TCK_FREQ_OPTIONS = [
    ("1 MHz",       1_000_000),
    ("2 MHz",       2_000_000),
    ("4 MHz",       4_000_000),
    ("6 MHz",       6_000_000),
    ("8 MHz",       8_000_000),
    ("10 MHz",      10_000_000),
    ("12 MHz",      12_000_000),
    ("15 MHz",      15_000_000),
]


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


# ─── Pin Wave Row Widget ────────────────────────────────────────────────────

class PinWaveRow(QWidget):
    """A row widget showing a pin name, current value, and drive controls (for EXTEST)."""

    def __init__(self, port_name: str, pin_type: str, parent=None):
        super().__init__(parent)
        self.port_name = port_name
        self.pin_type = pin_type
        self.has_output = pin_type in ("inout", "output3", "output2")
        self._drive_value = 0
        self._drive_enabled = False  # False = High-Z

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 1, 4, 1)
        layout.setSpacing(4)

        # Pin name
        self._name_label = QLabel(port_name)
        self._name_label.setFixedWidth(100)
        self._name_label.setFont(QFont("Consolas", 9))
        layout.addWidget(self._name_label)

        # Pin type
        self._type_label = QLabel(pin_type)
        self._type_label.setFixedWidth(60)
        self._type_label.setFont(QFont("Consolas", 8))
        self._type_label.setStyleSheet("color: #888;")
        layout.addWidget(self._type_label)

        # Current value
        self._value_label = QLabel("0")
        self._value_label.setFixedWidth(20)
        self._value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._value_label.setFont(QFont("Consolas", 10, QFont.Weight.Bold))
        layout.addWidget(self._value_label)

        # Drive controls (only for output pins)
        if self.has_output:
            self._btn_0 = QPushButton("0")
            self._btn_0.setFixedWidth(28)
            self._btn_0.setFixedHeight(22)
            self._btn_0.clicked.connect(lambda: self._set_drive(0, True))
            layout.addWidget(self._btn_0)

            self._btn_1 = QPushButton("1")
            self._btn_1.setFixedWidth(28)
            self._btn_1.setFixedHeight(22)
            self._btn_1.clicked.connect(lambda: self._set_drive(1, True))
            layout.addWidget(self._btn_1)

            self._btn_z = QPushButton("Z")
            self._btn_z.setFixedWidth(28)
            self._btn_z.setFixedHeight(22)
            self._btn_z.clicked.connect(lambda: self._set_drive(0, False))
            layout.addWidget(self._btn_z)

            self._drive_label = QLabel("High-Z")
            self._drive_label.setFixedWidth(50)
            self._drive_label.setFont(QFont("Consolas", 8))
            self._drive_label.setStyleSheet("color: #e65100;")
            layout.addWidget(self._drive_label)
        else:
            layout.addStretch()

        self._update_style()

    def _set_drive(self, value: int, enabled: bool):
        self._drive_value = value
        self._drive_enabled = enabled
        self._update_style()

    def _update_style(self):
        if not self.has_output:
            return
        # Reset button styles
        for btn in [self._btn_0, self._btn_1, self._btn_z]:
            btn.setStyleSheet("")
        if self._drive_enabled:
            if self._drive_value == 0:
                self._btn_0.setStyleSheet("background-color: #2196F3; color: white; font-weight: bold;")
                self._drive_label.setText("Drive 0")
                self._drive_label.setStyleSheet("color: #1565C0; font-weight: bold;")
            else:
                self._btn_1.setStyleSheet("background-color: #4CAF50; color: white; font-weight: bold;")
                self._drive_label.setText("Drive 1")
                self._drive_label.setStyleSheet("color: #2E7D32; font-weight: bold;")
        else:
            self._btn_z.setStyleSheet("background-color: #9E9E9E; color: white; font-weight: bold;")
            self._drive_label.setText("High-Z")
            self._drive_label.setStyleSheet("color: #e65100;")

    @property
    def drive_value(self) -> int:
        return self._drive_value

    @property
    def drive_enabled(self) -> bool:
        return self._drive_enabled

    def set_value(self, val: int):
        self._value_label.setText(str(val))
        if val == 1:
            self._value_label.setStyleSheet("color: #4CAF50; font-weight: bold;")
        else:
            self._value_label.setStyleSheet("color: #2196F3; font-weight: bold;")


# ─── Main Window ─────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    """Main application window - TopJTag Probe style."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Xilinx FPGA Boundary Scan Tool")
        self.setMinimumSize(1100, 700)

        # State
        self._engine: Optional[JTAGEngine] = None
        self._adapter: Optional[JTAGAdapter] = None
        self._worker: Optional[JTAGWorker] = None
        self._current_bsdl: Optional[BSDLModel] = None
        self._extest_pin_groups: dict = {}
        self._extest_current_bsdl: Optional[BSDLModel] = None
        self._pin_rows: dict[str, PinWaveRow] = {}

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
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(4, 4, 4, 4)
        main_layout.setSpacing(4)

        # Adapter bar
        main_layout.addWidget(self._create_adapter_bar())

        # Splitter: left pin tree | right waveform
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._create_left_panel())
        splitter.addWidget(self._create_right_panel())
        splitter.setSizes([280, 700])
        main_layout.addWidget(splitter, 1)

        # Log
        main_layout.addWidget(self._create_log_panel())

    # ─── Adapter Bar ──────────────────────────────────────────────────────

    def _create_adapter_bar(self) -> QWidget:
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(6)

        layout.addWidget(QLabel("Adapter:"))
        self._adapter_combo = QComboBox()
        self._adapter_combo.addItems(["J-Link", "FTDI (pyftdi)", "FTDI (ftd2xx)"])
        self._adapter_combo.currentIndexChanged.connect(self._on_adapter_type_changed)
        layout.addWidget(self._adapter_combo)

        layout.addWidget(QLabel("DLL:"))
        self._dll_path_combo = QComboBox()
        self._dll_path_combo.setEditable(True)
        self._dll_path_combo.setPlaceholderText("Auto-detect DLL...")
        self._dll_path_combo.setMinimumWidth(180)
        layout.addWidget(self._dll_path_combo, 1)
        browse_btn = QPushButton("...")
        browse_btn.setFixedWidth(28)
        browse_btn.clicked.connect(self._on_browse_dll)
        layout.addWidget(browse_btn)

        layout.addWidget(QLabel("TCK Freq:"))
        self._freq_combo = QComboBox()
        for label, _ in TCK_FREQ_OPTIONS:
            self._freq_combo.addItem(label)
        self._freq_combo.setCurrentIndex(0)  # default 1 MHz
        layout.addWidget(self._freq_combo)

        self._connect_btn = QPushButton("Connect")
        self._connect_btn.setFixedWidth(90)
        self._connect_btn.clicked.connect(self._on_connect)
        layout.addWidget(self._connect_btn)

        layout.addWidget(QLabel("|"))

        layout.addWidget(QLabel("Instruction:"))
        self._instruction_combo = QComboBox()
        self._instruction_combo.addItems(["SAMPLE", "EXTEST", "INTEST", "BYPASS"])
        layout.addWidget(self._instruction_combo)

        # Run button
        self._run_btn = QPushButton("▶ Run")
        self._run_btn.setFixedWidth(80)
        self._run_btn.setEnabled(False)
        self._run_btn.clicked.connect(self._on_run)
        layout.addWidget(self._run_btn)

        self._on_adapter_type_changed(0)
        return bar

    # ─── Left Panel ───────────────────────────────────────────────────────

    def _create_left_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(4)

        # JTAG Chain
        chain_group = QGroupBox("JTAG Chain")
        chain_layout = QVBoxLayout(chain_group)
        self._chain_tree = QTreeWidget()
        self._chain_tree.setHeaderLabels(["Device", "IDCODE", "IR Len"])
        self._chain_tree.setAlternatingRowColors(True)
        self._chain_tree.setMaximumHeight(100)
        chain_layout.addWidget(self._chain_tree)
        layout.addWidget(chain_group)

        # BSDL
        bsdl_group = QGroupBox("BSDL File")
        bsdl_layout = QVBoxLayout(bsdl_group)
        row = QHBoxLayout()
        self._load_bsdl_btn = QPushButton("Load BSDL...")
        self._load_bsdl_btn.clicked.connect(self._on_load_bsdl)
        row.addWidget(self._load_bsdl_btn)
        self._bsdl_path_label = QLabel("No BSDL loaded")
        self._bsdl_path_label.setStyleSheet("color: #888; font-size: 10px;")
        row.addWidget(self._bsdl_path_label, 1)
        bsdl_layout.addLayout(row)
        self._bsdl_info = QTextEdit()
        self._bsdl_info.setReadOnly(True)
        self._bsdl_info.setMaximumHeight(80)
        self._bsdl_info.setFont(QFont("Consolas", 8))
        bsdl_layout.addWidget(self._bsdl_info)
        layout.addWidget(bsdl_group)

        # Pin Definitions
        pin_group = QGroupBox("Pin Definitions")
        pin_layout = QVBoxLayout(pin_group)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Filter:"))
        self._pin_filter_combo = QComboBox()
        self._pin_filter_combo.addItems(["All Pins", "I/O Only", "Inputs Only", "Outputs Only"])
        filter_row.addWidget(self._pin_filter_combo)
        self._pin_search_edit = QLineEdit()
        self._pin_search_edit.setPlaceholderText("Search...")
        self._pin_search_edit.setMaximumWidth(100)
        filter_row.addWidget(self._pin_search_edit, 1)
        pin_layout.addLayout(filter_row)

        self._pin_tree = QTreeWidget()
        self._pin_tree.setHeaderLabels(["Port", "Pin", "Type"])
        self._pin_tree.setAlternatingRowColors(True)
        pin_layout.addWidget(self._pin_tree)

        layout.addWidget(pin_group, 1)
        return panel

    # ─── Right Panel: Pin State / Waveform View ───────────────────────────

    def _create_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 2, 2, 2)

        # Control bar
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Pin States"))

        self._add_pins_btn = QPushButton("Add All I/O Pins")
        self._add_pins_btn.setEnabled(False)
        self._add_pins_btn.clicked.connect(self._on_add_all_pins)
        ctrl.addWidget(self._add_pins_btn)

        self._clear_pins_btn = QPushButton("Clear")
        self._clear_pins_btn.clicked.connect(self._on_clear_pins)
        ctrl.addWidget(self._clear_pins_btn)

        # EXTEST batch controls
        self._all_highz_btn = QPushButton("All High-Z")
        self._all_highz_btn.setEnabled(False)
        self._all_highz_btn.clicked.connect(lambda: self._set_all_drive(False, 0))
        ctrl.addWidget(self._all_highz_btn)

        self._all_low_btn = QPushButton("All Low")
        self._all_low_btn.setEnabled(False)
        self._all_low_btn.clicked.connect(lambda: self._set_all_drive(True, 0))
        ctrl.addWidget(self._all_low_btn)

        self._all_high_btn = QPushButton("All High")
        self._all_high_btn.setEnabled(False)
        self._all_high_btn.clicked.connect(lambda: self._set_all_drive(True, 1))
        ctrl.addWidget(self._all_high_btn)

        ctrl.addStretch()
        layout.addLayout(ctrl)

        # Scroll area for pin rows
        self._pins_container = QWidget()
        self._pins_layout = QVBoxLayout(self._pins_container)
        self._pins_layout.setContentsMargins(0, 0, 0, 0)
        self._pins_layout.setSpacing(1)
        self._pins_layout.addStretch()

        scroll = QScrollArea()
        scroll.setWidget(self._pins_container)
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll, 1)

        # BSR Register (collapsible)
        bsr_group = QGroupBox("BSR Register")
        bsr_group.setCheckable(True)
        bsr_group.setChecked(False)
        bsr_layout = QVBoxLayout(bsr_group)
        bsr_ctrl = QHBoxLayout()
        self._bsr_start = QSpinBox(); self._bsr_start.setRange(0, 2000); self._bsr_start.setPrefix("From: ")
        bsr_ctrl.addWidget(self._bsr_start)
        self._bsr_end = QSpinBox(); self._bsr_end.setRange(0, 2000); self._bsr_end.setValue(100); self._bsr_end.setPrefix("To: ")
        bsr_ctrl.addWidget(self._bsr_end)
        self._bsr_apply_btn = QPushButton("Apply"); self._bsr_apply_btn.clicked.connect(self._on_bsr_range_apply)
        bsr_ctrl.addWidget(self._bsr_apply_btn)
        self._bsr_display_combo = QComboBox(); self._bsr_display_combo.addItems(["Bit Values", "Hex Dump"])
        bsr_ctrl.addWidget(self._bsr_display_combo)
        bsr_ctrl.addStretch()
        bsr_layout.addLayout(bsr_ctrl)
        self._bsr_text = QTextEdit(); self._bsr_text.setReadOnly(True); self._bsr_text.setFont(QFont("Consolas", 9)); self._bsr_text.setMaximumHeight(80)
        bsr_layout.addWidget(self._bsr_text)
        layout.addWidget(bsr_group)

        return panel

    # ─── Log Panel ────────────────────────────────────────────────────────

    def _create_log_panel(self) -> QWidget:
        group = QGroupBox("Log")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(2, 2, 2, 2)
        row = QHBoxLayout()
        clear_btn = QPushButton("Clear"); clear_btn.setFixedWidth(60)
        clear_btn.clicked.connect(lambda: self._log_text.clear())
        row.addWidget(clear_btn); row.addStretch()
        layout.addLayout(row)
        self._log_text = QTextEdit()
        self._log_text.setReadOnly(True)
        self._log_text.setFont(QFont("Consolas", 9))
        self._log_text.setMaximumHeight(120)
        layout.addWidget(self._log_text)
        return group

    # ─── Toolbar ──────────────────────────────────────────────────────────

    def _setup_toolbar(self):
        toolbar = QToolBar("Main Toolbar")
        toolbar.setIconSize(QSize(20, 20))
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        a = QAction("Load BSDL", self); a.triggered.connect(self._on_load_bsdl)
        toolbar.addAction(a)
        toolbar.addSeparator()
        a2 = QAction("Detect Chain", self); a2.triggered.connect(self._on_detect_chain)
        toolbar.addAction(a2)
        toolbar.addSeparator()
        toolbar.addWidget(QLabel(" Instruction: "))
        self._tb_instr_combo = QComboBox()
        self._tb_instr_combo.addItems(["SAMPLE", "EXTEST", "INTEST", "BYPASS"])
        self._tb_instr_combo.currentIndexChanged.connect(lambda i: self._instruction_combo.setCurrentIndex(i))
        self._instruction_combo.currentIndexChanged.connect(lambda i: self._tb_instr_combo.setCurrentIndex(i))
        toolbar.addWidget(self._tb_instr_combo)
        self._tb_run_btn = QPushButton("▶ Run"); self._tb_run_btn.setEnabled(False)
        self._tb_run_btn.clicked.connect(self._on_run); toolbar.addWidget(self._tb_run_btn)
        toolbar.addSeparator()
        a3 = QAction("Export", self); a3.triggered.connect(self._on_export); toolbar.addAction(a3)

    # ─── Status / Logging / Style ─────────────────────────────────────────

    def _setup_statusbar(self):
        self._statusbar = QStatusBar(); self.setStatusBar(self._statusbar)
        self._status_label = QLabel("Ready"); self._statusbar.addWidget(self._status_label, 1)
        self._adapter_status = QLabel("Adapter: Not connected"); self._statusbar.addPermanentWidget(self._adapter_status)
        self._progress = QProgressBar(); self._progress.setMaximumWidth(200); self._progress.setVisible(False)
        self._statusbar.addPermanentWidget(self._progress)

    def _setup_logging(self):
        handler = _QtLogHandler(self._log_text)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
        logging.getLogger("xilinx_bscan").addHandler(handler)
        if hasattr(self, '_pending_logs'):
            for msg in self._pending_logs: self._log_text.append(msg)
            self._pending_logs.clear()

    def _apply_style(self):
        self.setStyleSheet("""
            QMainWindow { background-color: #f5f5f5; }
            QGroupBox { font-weight: bold; border: 1px solid #c0c0c0; border-radius: 4px; margin-top: 8px; padding-top: 16px; }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; }
            QPushButton { padding: 4px 10px; border: 1px solid #b0b0b0; border-radius: 3px; background-color: #ffffff; }
            QPushButton:hover { background-color: #e3f2fd; border-color: #1976d2; }
            QPushButton:pressed { background-color: #bbdefb; }
            QPushButton:disabled { color: #a0a0a0; background-color: #f0f0f0; }
            QTreeWidget { border: 1px solid #c0c0c0; }
            QTextEdit { border: 1px solid #c0c0c0; }
        """)

    # ═══════════════════════════════════════════════════════════════════════
    # Connection
    # ═══════════════════════════════════════════════════════════════════════

    def _on_connect(self):
        if self._engine and self._engine.is_connected:
            self._disconnect()
        else:
            self._connect()

    def _get_freq_hz(self) -> int:
        idx = self._freq_combo.currentIndex()
        if 0 <= idx < len(TCK_FREQ_OPTIONS):
            return TCK_FREQ_OPTIONS[idx][1]
        return 1_000_000

    def _connect(self):
        adapter_type = self._adapter_combo.currentText()
        freq_hz = self._get_freq_hz()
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
                    QMessageBox.warning(self, "ftd2xx Not Available", "pip install ftd2xx")
                    return
            else:
                self._adapter = FTDIAdapter(url="")

            self._adapter.set_frequency(freq_hz)
            self._engine = JTAGEngine(self._adapter)
            self._engine.connect()

            self._connect_btn.setText("Disconnect")
            self._connect_btn.setStyleSheet("background-color: #ffcdd2; border: 1px solid #e57373;")
            self._adapter_status.setText(f"Adapter: Connected ({adapter_type})")
            self._status_label.setText("Connected.")
            self._run_btn.setEnabled(True)
            self._tb_run_btn.setEnabled(True)
            self._add_pins_btn.setEnabled(True)
            self._all_highz_btn.setEnabled(True)
            self._all_low_btn.setEnabled(True)
            self._all_high_btn.setEnabled(True)
            self._log(f"Connected: {adapter_type} @ {freq_hz} Hz")
            self._on_detect_chain()
        except Exception as e:
            QMessageBox.critical(self, "Connection Error", str(e))
            self._log(f"ERROR: {e}")

    def _disconnect(self):
        if self._engine: self._engine.disconnect()
        self._engine = None; self._adapter = None
        self._connect_btn.setText("Connect"); self._connect_btn.setStyleSheet("")
        self._adapter_status.setText("Adapter: Not connected")
        self._run_btn.setEnabled(False); self._tb_run_btn.setEnabled(False)
        self._add_pins_btn.setEnabled(False)
        self._all_highz_btn.setEnabled(False); self._all_low_btn.setEnabled(False); self._all_high_btn.setEnabled(False)
        self._log("Disconnected.")

    def _on_adapter_type_changed(self, index):
        t = self._adapter_combo.currentText()
        if "J-Link" in t:
            self._dll_path_combo.setPlaceholderText("JLink_x64.dll path...")
            try:
                from ..adapter.jlink_adapter import find_jlink_dll
                dll = find_jlink_dll()
                if dll: self._dll_path_combo.setCurrentText(dll)
            except Exception: pass
        elif "pyftdi" in t:
            self._dll_path_combo.setPlaceholderText("Not needed")
        else:
            self._dll_path_combo.setPlaceholderText("DLL path...")

    def _on_browse_dll(self):
        t = self._adapter_combo.currentText()
        f = "JLink DLL (JLink_x64.dll);;All Files (*.dll)" if "J-Link" in t else "DLL Files (*.dll);;All Files (*)"
        fp, _ = QFileDialog.getOpenFileName(self, "Select DLL", "", f)
        if fp: self._dll_path_combo.setCurrentText(fp)

    # ═══════════════════════════════════════════════════════════════════════
    # Chain / BSDL
    # ═══════════════════════════════════════════════════════════════════════

    def _on_detect_chain(self):
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Connect first."); return
        self._status_label.setText("Detecting chain..."); self._progress.setVisible(True); self._progress.setRange(0, 0)
        self._worker = JTAGWorker(self._engine, "detect_chain")
        self._worker.idcode_finished.connect(self._on_idcode_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.finished.connect(lambda: self._progress.setVisible(False))
        self._worker.start()

    def _on_load_bsdl(self):
        fp, _ = QFileDialog.getOpenFileName(self, "Load BSDL", "", "BSDL (*.bsdl *.bsd *.txt);;All (*)")
        if fp: self._load_bsdl_file(fp)

    def _load_bsdl_file(self, filepath: str):
        try:
            model = BSDLParser().parse_file(filepath)
            self._current_bsdl = model
            self._bsdl_path_label.setText(os.path.basename(filepath))
            self._bsdl_path_label.setStyleSheet("color: #2e7d32; font-size: 10px;")
            self._bsdl_info.setText(
                f"Entity: {model.entity_name}\nIR={model.instruction_length} BSR={model.boundary_length} IDCODE={model.idcode_register}")
            self._bsr_end.setValue(model.boundary_length)
            if self._engine and self._engine.chain:
                for i, d in enumerate(self._engine.chain.devices):
                    if d.bsdl_model is None: self._engine.chain.load_bsdl(i, model); break
            self._update_pin_tree(model)
            self._log(f"BSDL loaded: {model.entity_name} (BSR={model.boundary_length})")
            self._status_label.setText(f"BSDL: {model.entity_name}")
        except Exception as e:
            QMessageBox.critical(self, "BSDL Error", str(e))
            self._log(f"BSDL error: {e}")

    # ═══════════════════════════════════════════════════════════════════════
    # Run Operations
    # ═══════════════════════════════════════════════════════════════════════

    def _on_run(self):
        """Execute one SAMPLE or EXTEST cycle."""
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Connect first."); return
        if not self._current_bsdl:
            QMessageBox.warning(self, "No BSDL", "Load BSDL first."); return
        instr = self._instruction_combo.currentText()
        if instr == "SAMPLE":
            self._run_sample()
        elif instr == "EXTEST":
            self._run_extest()
        elif instr == "INTEST":
            QMessageBox.information(self, "N/A", "INTEST not implemented.")
        else:
            self._log("BYPASS - no operation.")

    def _run_sample(self):
        if self._worker and self._worker.isRunning():
            return
        self._worker = JTAGWorker(self._engine, "sample")
        self._worker.sample_finished.connect(self._on_sample_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.start()

    def _run_extest(self):
        if self._worker and self._worker.isRunning():
            return
        bsr_data = self._build_bsr_from_pins()
        # Ensure BSDL loaded
        if self._engine.chain is None: self._engine.detect_chain()
        for d in self._engine.chain.devices:
            if d.bsdl_model is None and self._current_bsdl:
                d.bsdl_model = self._current_bsdl; d.ir_length = self._current_bsdl.instruction_length
        kwargs = {"bsr_data": bsr_data} if bsr_data is not None else {}
        self._worker = JTAGWorker(self._engine, "extest", **kwargs)
        self._worker.extest_finished.connect(self._on_extest_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.start()

    def _build_bsr_from_pins(self) -> list[int]:
        bsdl = self._current_bsdl
        if not bsdl: return []
        bsr_data = JTAGEngine._build_safe_bsr(bsdl)
        for port_name, row in self._pin_rows.items():
            cells = self._extest_pin_groups.get(port_name)
            if not cells: continue
            ctrl_cell = cells["control"]; out_cell = cells["output"]
            if ctrl_cell and out_cell:
                bsr_data[out_cell.index] = row.drive_value
                if row.drive_enabled:
                    bsr_data[ctrl_cell.index] = 1 - (ctrl_cell.safe_value if ctrl_cell.safe_value is not None else 1)
                else:
                    bsr_data[ctrl_cell.index] = ctrl_cell.safe_value if ctrl_cell.safe_value is not None else 1
        return bsr_data

    # ═══════════════════════════════════════════════════════════════════════
    # Pin Tree & Pin State Management
    # ═══════════════════════════════════════════════════════════════════════

    def _update_pin_tree(self, bsdl: BSDLModel):
        self._pin_tree.clear()
        cell_by_index = {c.index: c for c in bsdl.boundary_cells}
        pin_groups = {}
        for cell in bsdl.boundary_cells:
            if cell.port_name == "*": continue
            if cell.port_name not in pin_groups:
                pin_groups[cell.port_name] = {"control": None, "output": None, "input": None}
            if cell.function in ("output2", "output3"):
                pin_groups[cell.port_name]["output"] = cell
                if cell.control_cell is not None and cell.control_cell in cell_by_index:
                    pin_groups[cell.port_name]["control"] = cell_by_index[cell.control_cell]
            elif cell.function == "input":
                pin_groups[cell.port_name]["input"] = cell

        self._extest_pin_groups = pin_groups
        self._extest_current_bsdl = bsdl

        for port_name, cells in pin_groups.items():
            has_out = cells["output"] is not None; has_in = cells["input"] is not None
            ct = "inout" if has_out and has_in else ("output3" if has_out else "input")
            pin = bsdl.get_pin_for_cell((cells["output"] or cells["input"]).index) or ""
            item = QTreeWidgetItem([port_name, pin, ct])
            item.setForeground(0, QColor(0, 100, 0) if has_out else QColor(0, 0, 150))
            self._pin_tree.addTopLevelItem(item)

        self._pin_tree.resizeColumnToContents(0)
        self._log(f"Pin tree: {self._pin_tree.topLevelItemCount()} pins")

    def _on_add_all_pins(self):
        """Add all I/O pins to the pin state view."""
        if not self._current_bsdl: return
        count = 0
        for port_name, cells in self._extest_pin_groups.items():
            if port_name not in self._pin_rows:
                has_out = cells["output"] is not None
                has_in = cells["input"] is not None
                if has_out or has_in:
                    ct = "inout" if has_out and has_in else ("output3" if has_out else "input")
                    self._add_pin_row(port_name, ct)
                    count += 1
        self._log(f"Added {count} pins to view")

    def _add_pin_row(self, port_name: str, pin_type: str):
        if port_name in self._pin_rows: return
        row = PinWaveRow(port_name, pin_type)
        self._pin_rows[port_name] = row
        # Insert before the stretch
        self._pins_layout.insertWidget(self._pins_layout.count() - 1, row)

    def _on_clear_pins(self):
        for row in self._pin_rows.values():
            row.setParent(None); row.deleteLater()
        self._pin_rows.clear()

    def _set_all_drive(self, enabled: bool, value: int):
        for row in self._pin_rows.values():
            if row.has_output:
                row._set_drive(value, enabled)
        state = f"Drive {'HIGH' if value else 'LOW'}" if enabled else "High-Z"
        self._log(f"All outputs: {state}")

    # ═══════════════════════════════════════════════════════════════════════
    # Result Handlers
    # ═══════════════════════════════════════════════════════════════════════

    def _on_idcode_result(self, results):
        if isinstance(results, list):
            self._chain_tree.clear()
            for r in results:
                item = QTreeWidgetItem([r.device_name, f"0x{r.idcode:08X}", "6"])
                if r.valid: item.setForeground(0, QColor(0, 128, 0))
                self._chain_tree.addTopLevelItem(item)
            if len(results) == 2:
                try:
                    reader = IDCodeReader(self._engine)
                    dual = reader.read_dual_tap()
                    if dual.ps_idcode or dual.pl_idcode:
                        self._chain_tree.clear()
                        if dual.ps_idcode:
                            i = QTreeWidgetItem(["PS (ARM DAP)", f"0x{dual.ps_idcode.idcode:08X}", "4"])
                            i.setForeground(0, QColor(0, 128, 0)); self._chain_tree.addTopLevelItem(i)
                        if dual.pl_idcode:
                            i = QTreeWidgetItem(["PL (FPGA)", f"0x{dual.pl_idcode.idcode:08X}", "6"])
                            i.setForeground(0, QColor(0, 128, 0)); self._chain_tree.addTopLevelItem(i)
                        self._log(f"Dual-TAP: PS=0x{dual.ps_idcode.idcode:08X}, PL=0x{dual.pl_idcode.idcode:08X}")
                except Exception: pass
            n = self._chain_tree.topLevelItemCount()
            self._status_label.setText(f"Detected {n} device(s)")
            self._log(f"Chain: {n} device(s)")

    def _on_sample_result(self, result: SampleResult):
        # Update pin rows with captured values
        for ps in result.pin_states:
            pn = ps.get("port_name", "")
            if pn in self._pin_rows:
                val = ps.get("bit_value", 0)
                self._pin_rows[pn].set_value(val)
        self._status_label.setText(f"SAMPLE: {len(result.pin_states)} pins captured")
        self._log(f"SAMPLE complete: {len(result.pin_states)} pin states")

    def _on_extest_result(self, result: ExtestResult):
        # Update pin rows with captured input values
        for pn, cells in self._extest_pin_groups.items():
            if pn not in self._pin_rows: continue
            in_cell = cells["input"]
            if in_cell and in_cell.index < len(result.bsr_bits_out):
                val = result.bsr_bits_out[in_cell.index]
                self._pin_rows[pn].set_value(val)
        self._status_label.setText(f"EXTEST: {len(result.pin_states)} pins captured")
        self._log(f"EXTEST complete: {len(result.pin_states)} pin states")

    def _on_operation_error(self, msg: str):
        self._log(f"ERROR: {msg}")
        QMessageBox.critical(self, "Error", msg)

    # ═══════════════════════════════════════════════════════════════════════
    # BSR / Export / Logging
    # ═══════════════════════════════════════════════════════════════════════

    def _on_bsr_range_apply(self):
        pass  # TODO: implement if needed

    def _on_export(self):
        fp, _ = QFileDialog.getSaveFileName(self, "Export", "bscan_results.txt", "Text (*.txt);;All (*)")
        if not fp: return
        try:
            with open(fp, "w") as f:
                f.write("Xilinx FPGA Boundary Scan Results\n" + "=" * 60 + "\n\n")
                for i in range(self._chain_tree.topLevelItemCount()):
                    it = self._chain_tree.topLevelItem(i)
                    f.write(f"  {it.text(0)}: {it.text(1)} (IR={it.text(2)})\n")
                for pn, row in self._pin_rows.items():
                    f.write(f"  {pn}: value={row._value_label.text()}, drive={'ON' if row.drive_enabled else 'High-Z'} val={row.drive_value}\n")
            self._log(f"Exported to: {fp}")
        except Exception as e:
            QMessageBox.critical(self, "Export Error", str(e))

    def _log(self, message: str):
        if hasattr(self, '_log_text') and self._log_text is not None:
            self._log_text.append(message)
            self._log_text.verticalScrollBar().setValue(self._log_text.verticalScrollBar().maximum())
        else:
            if not hasattr(self, '_pending_logs'): self._pending_logs = []
            self._pending_logs.append(message)

    def closeEvent(self, event):
        if self._engine and self._engine.is_connected: self._engine.disconnect()
        event.accept()


# ═════════════════════════════════════════════════════════════════════════════
# Log Handler
# ═════════════════════════════════════════════════════════════════════════════

class _QtLogHandler(logging.Handler):
    def __init__(self, text_edit: QTextEdit):
        super().__init__()
        self._text_edit = text_edit

    def emit(self, record: logging.LogRecord):
        msg = self.format(record)
        self._text_edit.append(msg)
        self._text_edit.verticalScrollBar().setValue(self._text_edit.verticalScrollBar().maximum())
