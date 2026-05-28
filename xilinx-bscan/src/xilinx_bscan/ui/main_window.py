"""
Main Window - TopJTag-style boundary scan UI with real-time waveform display.

Layout:
- Top: Toolbar (Connect, Instruction, Run/Stop auto-sampling)
- Left: Pin definitions tree (right-click: Add to Waveform / Set 0 / Set 1 / Set High-Z)
- Right: Dynamic waveform view (logic-analyzer style, auto-refreshes at sampling rate)
- Bottom: Log console
"""

from __future__ import annotations

import os
import time
import logging
import traceback
from pathlib import Path
from typing import Optional
from collections import deque

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QToolBar, QStatusBar, QTreeWidget, QTreeWidgetItem,
    QGroupBox, QLabel, QComboBox, QPushButton, QTextEdit, QFileDialog,
    QMessageBox, QProgressBar, QMenu, QSpinBox, QCheckBox,
    QScrollArea, QSizePolicy, QLineEdit, QAbstractItemView,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize, QTimer, QRectF, QPointF
from PyQt6.QtGui import (
    QAction, QFont, QColor, QPen, QBrush, QPainter, QPainterPath,
    QLinearGradient,
)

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

# ─── Frequency helpers ────────────────────────────────────────────────────────

FREQ_OPTIONS = [
    ("1 Hz",       1),
    ("50 Hz",      50),
    ("100 Hz",     100),
    ("500 Hz",     500),
    ("1 kHz",      1_000),
    ("5 kHz",      5_000),
    ("10 kHz",     10_000),
    ("100 kHz",    100_000),
    ("500 kHz",    500_000),
    ("1 MHz",      1_000_000),
    ("5 MHz",      5_000_000),
    ("10 MHz",     10_000_000),
    ("15 MHz",     15_000_000),
]

SIGNAL_COLORS = [
    "#2196F3", "#4CAF50", "#FF9800", "#E91E63",
    "#9C27B0", "#00BCD4", "#FF5722", "#8BC34A",
    "#3F51B5", "#CDDC39", "#795548", "#607D8B",
]

MAX_WAVEFORM_SAMPLES = 500  # max data points kept per signal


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
            tb = traceback.format_exc()
            logger.error(f"JTAG Worker error: {e}\n{tb}")
            self.error_occurred.emit(str(e))


# ─── Signal Data Model ───────────────────────────────────────────────────────

class SignalData:
    """Waveform data for one signal (pin)."""

    def __init__(self, name: str, port_name: str, color: str,
                 is_output: bool = False):
        self.name = name
        self.port_name = port_name
        self.color = color
        self.is_output = is_output
        # Drive state (for EXTEST)
        self.drive_value: int = 0
        self.drive_enabled: bool = False   # False = High-Z
        # Captured waveform data: list of (sample_index, value)
        # Only transitions are stored to save memory
        self.transitions: list[tuple[int, int]] = [(0, 0)]
        self.current_value: int = 0
        self.last_sample_index: int = 0

    def add_sample(self, sample_index: int, value: int):
        """Record a sampled value. Only store transitions."""
        self.last_sample_index = sample_index
        if value != self.current_value:
            self.transitions.append((sample_index, value))
            self.current_value = value
        # Trim old data - keep transitions list manageable
        if len(self.transitions) > MAX_WAVEFORM_SAMPLES:
            # Keep at least the initial point and recent transitions
            self.transitions = [self.transitions[0]] + self.transitions[-(MAX_WAVEFORM_SAMPLES // 2):]

    def add_drive_event(self, sample_index: int, value: int, enabled: bool):
        """Record a drive state change (EXTEST) as a waveform transition."""
        self.drive_value = value
        self.drive_enabled = enabled
        displayed_val = value if enabled else -1  # -1 = High-Z
        self.add_sample(sample_index, displayed_val)

    def get_value_at(self, sample_index: int) -> int:
        """Get the signal value at a given sample index."""
        val = 0
        for t, v in self.transitions:
            if t > sample_index:
                break
            val = v
        return val


# ─── Waveform Renderer Widget ────────────────────────────────────────────────

class WaveformRenderer(QWidget):
    """Custom widget that renders signal waveforms (logic analyzer style).

    Dark background, colored square waves, signal names on left.
    """

    SIGNAL_HEIGHT = 36
    NAME_WIDTH = 130
    MARGIN_RIGHT = 20
    MARGIN_TOP = 5
    SEPARATOR_H = 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.signals: list[SignalData] = []
        self.visible_samples = 200  # how many sample indices are visible
        self.scroll_offset = 0      # sample index offset for scrolling
        self.max_sample_index = 0
        self._auto_scroll_enabled = True
        self.setMinimumSize(400, 200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_signals(self, signals: list[SignalData]):
        self.signals = signals
        h = max(200, len(signals) * (self.SIGNAL_HEIGHT + self.SEPARATOR_H) + self.MARGIN_TOP * 2)
        self.setMinimumHeight(h)

    def scroll_to_latest(self, max_index: int):
        """Auto-scroll to show the latest data."""
        self.max_sample_index = max_index
        if self._auto_scroll_enabled and max_index > self.visible_samples:
            # Show the latest data with a small margin at the right
            self.scroll_offset = max_index - self.visible_samples + 10
        elif max_index <= self.visible_samples:
            self.scroll_offset = 0
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        w = self.width()
        h = self.height()

        # Dark background
        p.fillRect(0, 0, w, h, QColor("#1a1a2e"))

        if not self.signals:
            p.setPen(QColor("#666"))
            p.setFont(QFont("Segoe UI", 12))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter,
                       "Right-click pins in Pin Definitions to add waveforms")
            p.end()
            return

        wave_width = w - self.NAME_WIDTH - self.MARGIN_RIGHT
        if wave_width < 50:
            wave_width = 50

        y = self.MARGIN_TOP

        for sig in self.signals:
            y_bot = y + self.SIGNAL_HEIGHT

            # ── Signal name area (left) ──
            p.fillRect(0, y, self.NAME_WIDTH, self.SIGNAL_HEIGHT, QColor("#16213e"))
            p.setPen(QColor(sig.color))
            p.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
            # Truncate name if too long
            display_name = sig.name if len(sig.name) <= 16 else sig.name[:14] + ".."
            p.drawText(QRectF(4, y, self.NAME_WIDTH - 8, self.SIGNAL_HEIGHT),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       display_name)

            # Current value badge
            if sig.current_value == 1:
                badge_color = QColor("#4CAF50")
                badge_text = "1"
            elif sig.current_value == 0:
                badge_color = QColor("#2196F3")
                badge_text = "0"
            elif sig.current_value == -1:
                badge_color = QColor("#9E9E9E")
                badge_text = "Z"
            else:
                badge_color = QColor("#666")
                badge_text = "?"
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(badge_color)
            p.drawRoundedRect(self.NAME_WIDTH - 30, y + 8, 22, 20, 3, 3)
            p.setPen(QColor("#fff"))
            p.setFont(QFont("Consolas", 10, QFont.Weight.Bold))
            p.drawText(QRectF(self.NAME_WIDTH - 30, y + 8, 22, 20),
                       Qt.AlignmentFlag.AlignCenter, badge_text)

            # ── Waveform area (right) ──
            wave_x0 = self.NAME_WIDTH
            p.fillRect(wave_x0, y, wave_width, self.SIGNAL_HEIGHT, QColor("#0f3460"))

            # Draw grid lines (every 10 samples)
            p.setPen(QPen(QColor(255, 255, 255, 20), 1))
            px_per_sample = wave_width / max(self.visible_samples, 1)
            for si in range(self.scroll_offset, self.scroll_offset + self.visible_samples + 1, 10):
                gx = wave_x0 + (si - self.scroll_offset) * px_per_sample
                if wave_x0 <= gx <= wave_x0 + wave_width:
                    p.drawLine(int(gx), y, int(gx), y_bot)

            # Draw waveform
            high_y = y + 6
            low_y = y_bot - 6
            mid_y = (high_y + low_y) / 2

            pen = QPen(QColor(sig.color), 2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)

            path = QPainterPath()
            first_point = True
            prev_val = 0
            prev_x = float(wave_x0)

            for t_idx, val in sig.transitions:
                sx = wave_x0 + (t_idx - self.scroll_offset) * px_per_sample
                if sx < wave_x0:
                    prev_val = val
                    prev_x = float(wave_x0)
                    continue
                if sx > wave_x0 + wave_width:
                    break

                if val == -1:
                    target_y = mid_y
                elif val == 1:
                    target_y = high_y
                else:
                    target_y = low_y

                source_y = high_y if prev_val == 1 else (low_y if prev_val == 0 else mid_y)

                if first_point:
                    path.moveTo(prev_x, source_y)
                    first_point = False

                if prev_val != val:
                    path.lineTo(sx, source_y)
                    path.lineTo(sx, target_y)

                prev_val = val
                prev_x = sx

            # Extend to right edge
            final_y = high_y if prev_val == 1 else (low_y if prev_val == 0 else mid_y)
            path.lineTo(float(wave_x0 + wave_width), final_y)

            p.drawPath(path)

            # Separator line
            p.setPen(QPen(QColor(255, 255, 255, 30), 1))
            p.drawLine(0, y_bot, w, y_bot)

            y = y_bot + self.SEPARATOR_H

        # Time axis at bottom
        p.setPen(QColor("#888"))
        p.setFont(QFont("Consolas", 7))
        for si in range(self.scroll_offset, self.scroll_offset + self.visible_samples + 1, max(1, self.visible_samples // 5)):
            gx = wave_x0 + (si - self.scroll_offset) * px_per_sample
            if wave_x0 <= gx <= wave_x0 + wave_width:
                p.drawLine(int(gx), y, int(gx), y + 5)
                p.drawText(int(gx) - 15, y + 15, str(si))

        # Current time cursor - bright vertical line showing latest sample
        if self.max_sample_index > 0:
            cursor_x = wave_x0 + (self.max_sample_index - self.scroll_offset) * px_per_sample
            if wave_x0 <= cursor_x <= wave_x0 + wave_width:
                p.setPen(QPen(QColor(255, 80, 80, 180), 2, Qt.PenStyle.DashLine))
                p.drawLine(int(cursor_x), self.MARGIN_TOP, int(cursor_x), y)
                # Small triangle marker at top
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 80, 80))
                p.drawPolygon(QPointF(cursor_x - 5, self.MARGIN_TOP),
                              QPointF(cursor_x + 5, self.MARGIN_TOP),
                              QPointF(cursor_x, self.MARGIN_TOP + 8))
                # Sample number label
                p.setPen(QColor(255, 80, 80))
                p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
                p.drawText(int(cursor_x) + 5, self.MARGIN_TOP + 16, f"#{self.max_sample_index}")

        p.end()


# ─── Main Window ─────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    """Main application window - TopJTag Probe style with real-time waveform."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Xilinx FPGA Boundary Scan Tool")
        self.setMinimumSize(1280, 800)

        # State
        self._engine: Optional[JTAGEngine] = None
        self._adapter: Optional[JTAGAdapter] = None
        self._worker: Optional[JTAGWorker] = None
        self._current_bsdl: Optional[BSDLModel] = None
        self._extest_pin_groups: dict = {}
        self._extest_current_bsdl: Optional[BSDLModel] = None

        # Waveform state
        self._wave_signals: dict[str, SignalData] = {}   # port_name -> SignalData
        self._wave_signal_list: list[SignalData] = []     # ordered list for renderer
        self._sample_counter: int = 0
        self._auto_sampling: bool = False
        self._auto_sample_timer = QTimer(self)
        self._auto_sample_timer.timeout.connect(self._on_auto_sample_tick)
        self._auto_error_count: int = 0
        self._color_index: int = 0
        self._last_sample_time: float = 0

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
        splitter.setSizes([280, 800])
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
        for label, _ in FREQ_OPTIONS:
            self._freq_combo.addItem(label)
        self._freq_combo.setCurrentIndex(9)  # default 1 MHz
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

        # Single run
        self._run_once_btn = QPushButton("▶ Run Once")
        self._run_once_btn.setFixedWidth(90)
        self._run_once_btn.setEnabled(False)
        self._run_once_btn.clicked.connect(self._on_run_once)
        layout.addWidget(self._run_once_btn)

        # Auto-sampling start/stop
        self._auto_sample_btn = QPushButton("▶▶ Start Auto")
        self._auto_sample_btn.setFixedWidth(110)
        self._auto_sample_btn.setEnabled(False)
        self._auto_sample_btn.setToolTip("Start continuous sampling at selected rate")
        self._auto_sample_btn.clicked.connect(self._on_toggle_auto_sample)
        layout.addWidget(self._auto_sample_btn)

        # Sample interval (for auto-sampling UI refresh)
        layout.addWidget(QLabel("Interval:"))
        self._interval_combo = QComboBox()
        for ms in [100, 200, 500, 1000, 2000]:
            self._interval_combo.addItem(f"{ms} ms")
        self._interval_combo.setCurrentIndex(1)  # 200ms default
        layout.addWidget(self._interval_combo)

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
        self._pin_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._pin_tree.customContextMenuRequested.connect(self._on_pin_tree_context_menu)
        pin_layout.addWidget(self._pin_tree)

        add_all_btn = QPushButton("Add All I/O to Waveform")
        add_all_btn.clicked.connect(self._on_add_all_io)
        pin_layout.addWidget(add_all_btn)

        layout.addWidget(pin_group, 1)
        return panel

    # ─── Right Panel: Waveform View ───────────────────────────────────────

    def _create_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 2, 2, 2)

        # Control bar
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Waveform View"))
        ctrl.addStretch()

        self._clear_wave_btn = QPushButton("Clear Waveform")
        self._clear_wave_btn.clicked.connect(self._on_clear_waveform)
        ctrl.addWidget(self._clear_wave_btn)

        self._zoom_in_btn = QPushButton("Zoom +")
        self._zoom_in_btn.clicked.connect(lambda: self._zoom_waveform(0.7))
        ctrl.addWidget(self._zoom_in_btn)

        self._zoom_out_btn = QPushButton("Zoom -")
        self._zoom_out_btn.clicked.connect(lambda: self._zoom_waveform(1.4))
        ctrl.addWidget(self._zoom_out_btn)

        # Batch controls for EXTEST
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

        # Sample counter display
        self._sample_count_label = QLabel("Samples: 0")
        self._sample_count_label.setStyleSheet("font-weight: bold;")
        ctrl.addWidget(self._sample_count_label)

        layout.addLayout(ctrl)

        # Waveform renderer inside a scroll area
        self._waveform_renderer = WaveformRenderer()

        scroll = QScrollArea()
        scroll.setWidget(self._waveform_renderer)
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
        self._tb_run_btn.clicked.connect(self._on_run_once); toolbar.addWidget(self._tb_run_btn)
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
        if 0 <= idx < len(FREQ_OPTIONS):
            return FREQ_OPTIONS[idx][1]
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
            self._run_once_btn.setEnabled(True)
            self._tb_run_btn.setEnabled(True)
            self._auto_sample_btn.setEnabled(True)
            self._all_highz_btn.setEnabled(True)
            self._all_low_btn.setEnabled(True)
            self._all_high_btn.setEnabled(True)
            self._log(f"Connected: {adapter_type} @ {freq_hz} Hz")

            # Detect chain after successful connection
            self._on_detect_chain()

        except Exception as e:
            self._log(f"Connection error: {e}")
            # Clean up on failure
            self._cleanup_connection()
            QMessageBox.critical(self, "Connection Error", str(e))

    def _disconnect(self):
        self._stop_auto_sample()
        self._cleanup_connection()
        self._log("Disconnected.")

    def _cleanup_connection(self):
        """Safely clean up adapter/engine state."""
        self._auto_sampling = False
        self._auto_sample_timer.stop()
        if self._worker is not None:
            if self._worker.isRunning():
                self._worker.quit()
                self._worker.wait(2000)
            self._worker = None
        if self._engine:
            try:
                if self._engine.is_connected:
                    self._engine.disconnect()
            except Exception as e:
                logger.warning(f"Error during disconnect: {e}")
        self._engine = None
        self._adapter = None
        self._connect_btn.setText("Connect")
        self._connect_btn.setStyleSheet("")
        self._adapter_status.setText("Adapter: Not connected")
        self._run_once_btn.setEnabled(False)
        self._tb_run_btn.setEnabled(False)
        self._auto_sample_btn.setEnabled(False)
        self._all_highz_btn.setEnabled(False)
        self._all_low_btn.setEnabled(False)
        self._all_high_btn.setEnabled(False)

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
        self._status_label.setText("Detecting chain...")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)

        # Disconnect old worker signals
        if self._worker is not None:
            try:
                self._worker.idcode_finished.disconnect()
                self._worker.error_occurred.disconnect()
            except (TypeError, RuntimeError):
                pass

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
    # Run / Auto-Sample
    # ═══════════════════════════════════════════════════════════════════════

    def _on_run_once(self):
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

    def _on_toggle_auto_sample(self):
        if self._auto_sampling:
            self._stop_auto_sample()
        else:
            self._start_auto_sample()

    def _start_auto_sample(self):
        if not self._engine or not self._engine.is_connected:
            QMessageBox.warning(self, "Not Connected", "Connect first."); return
        if not self._current_bsdl:
            QMessageBox.warning(self, "No BSDL", "Load BSDL first."); return
        # Set JTAG TCK frequency - use a safe default for auto-sampling
        freq_hz = self._get_freq_hz()
        # Limit JTAG clock for auto-sampling to prevent communication errors
        # High JTAG clock + rapid polling = USB timeouts
        if freq_hz > 15_000_000:
            freq_hz = 15_000_000
            self._log(f"JTAG clock limited to 15 MHz for auto-sampling stability.")
        try:
            self._adapter.set_frequency(freq_hz)
        except Exception:
            pass
        # Get interval - enforce minimum 100ms to prevent overwhelming J-Link
        interval_ms = int(self._interval_combo.currentText().replace(" ms", ""))
        if interval_ms < 100:
            interval_ms = 100
            self._log("Interval limited to 100ms minimum for stability.")
        self._auto_sampling = True
        self._auto_error_count = 0
        self._auto_sample_btn.setText("⏹ Stop Auto")
        self._auto_sample_btn.setStyleSheet("background-color: #ffcdd2; font-weight: bold;")
        self._auto_sample_timer.start(interval_ms)
        instr = self._instruction_combo.currentText()
        self._log(f"Auto-sampling started: {instr} @ {interval_ms}ms interval, TCK={freq_hz} Hz")

    def _stop_auto_sample(self):
        self._auto_sampling = False
        self._auto_sample_timer.stop()
        self._auto_sample_btn.setText("▶▶ Start Auto")
        self._auto_sample_btn.setStyleSheet("")
        self._log("Auto-sampling stopped.")

    def _on_auto_sample_tick(self):
        """Timer tick: run one SAMPLE or EXTEST cycle."""
        if self._worker and self._worker.isRunning():
            return  # skip if previous operation still running
        if not self._engine or not self._engine.is_connected:
            self._stop_auto_sample()
            self._log("Auto-sampling stopped: adapter disconnected.")
            return
        instr = self._instruction_combo.currentText()
        if instr == "SAMPLE":
            self._run_sample()
        elif instr == "EXTEST":
            self._run_extest()

    def _run_sample(self):
        if self._worker and self._worker.isRunning():
            return
        # Disconnect old worker signals to prevent duplicate callbacks
        if self._worker is not None:
            try:
                self._worker.sample_finished.disconnect()
                self._worker.extest_finished.disconnect()
                self._worker.error_occurred.disconnect()
            except (TypeError, RuntimeError):
                pass
        self._worker = JTAGWorker(self._engine, "sample")
        self._worker.sample_finished.connect(self._on_sample_result)
        self._worker.error_occurred.connect(self._on_operation_error)
        self._worker.start()

    def _run_extest(self):
        if self._worker and self._worker.isRunning():
            return
        # Disconnect old worker signals to prevent duplicate callbacks
        if self._worker is not None:
            try:
                self._worker.sample_finished.disconnect()
                self._worker.extest_finished.disconnect()
                self._worker.error_occurred.disconnect()
            except (TypeError, RuntimeError):
                pass
        bsr_data = self._build_bsr_from_waveform()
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

    def _build_bsr_from_waveform(self) -> list[int]:
        bsdl = self._current_bsdl
        if not bsdl: return []
        bsr_data = JTAGEngine._build_safe_bsr(bsdl)
        for port_name, sig in self._wave_signals.items():
            cells = self._extest_pin_groups.get(port_name)
            if not cells: continue
            ctrl_cell = cells["control"]; out_cell = cells["output"]
            if ctrl_cell and out_cell:
                bsr_data[out_cell.index] = sig.drive_value
                if sig.drive_enabled:
                    bsr_data[ctrl_cell.index] = 1 - (ctrl_cell.safe_value if ctrl_cell.safe_value is not None else 1)
                else:
                    bsr_data[ctrl_cell.index] = ctrl_cell.safe_value if ctrl_cell.safe_value is not None else 1
        return bsr_data

    # ═══════════════════════════════════════════════════════════════════════
    # Pin Tree & Waveform Management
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

    def _on_pin_tree_context_menu(self, position):
        item = self._pin_tree.itemAt(position)
        if not item: return
        port_name = item.text(0)
        pin_type = item.text(2)
        has_output = pin_type in ("inout", "output3", "output2")

        menu = QMenu(self)
        add_action = menu.addAction("➕ Add to Waveform")
        remove_action = menu.addAction("➖ Remove from Waveform")
        menu.addSeparator()

        # EXTEST controls
        set_0_action = None; set_1_action = None; set_hz_action = None
        if has_output:
            set_0_action = menu.addAction("🔽 Set to 0 (Drive Low)")
            set_1_action = menu.addAction("🔼 Set to 1 (Drive High)")
            set_hz_action = menu.addAction("⛔ Set to High-Z")

        action = menu.exec(self._pin_tree.mapToGlobal(position))

        if action == add_action:
            self._add_signal_to_waveform(port_name)
        elif action == remove_action:
            self._remove_signal_from_waveform(port_name)
        elif action == set_0_action and has_output:
            self._set_pin_drive(port_name, value=0, enabled=True)
        elif action == set_1_action and has_output:
            self._set_pin_drive(port_name, value=1, enabled=True)
        elif action == set_hz_action and has_output:
            self._set_pin_drive(port_name, value=0, enabled=False)

    def _next_color(self) -> str:
        c = SIGNAL_COLORS[self._color_index % len(SIGNAL_COLORS)]
        self._color_index += 1
        return c

    def _add_signal_to_waveform(self, port_name: str):
        if port_name in self._wave_signals:
            self._log(f"'{port_name}' already in waveform")
            return
        if port_name not in self._extest_pin_groups: return
        cells = self._extest_pin_groups[port_name]
        has_out = cells["output"] is not None
        bsdl = self._extest_current_bsdl
        pin = bsdl.get_pin_for_cell((cells["output"] or cells["input"]).index) or ""
        sig = SignalData(port_name, port_name, self._next_color(), is_output=has_out)
        sig.name = port_name
        self._wave_signals[port_name] = sig
        self._wave_signal_list.append(sig)
        self._refresh_waveform()
        self._log(f"Added '{port_name}' to waveform")

    def _remove_signal_from_waveform(self, port_name: str):
        if port_name not in self._wave_signals: return
        sig = self._wave_signals.pop(port_name)
        self._wave_signal_list.remove(sig)
        self._refresh_waveform()
        self._log(f"Removed '{port_name}' from waveform")

    def _on_add_all_io(self):
        if not self._current_bsdl: return
        count = 0
        for port_name, cells in self._extest_pin_groups.items():
            has_out = cells["output"] is not None
            has_in = cells["input"] is not None
            if has_out or has_in:
                if port_name not in self._wave_signals:
                    self._add_signal_to_waveform(port_name)
                    count += 1
        self._log(f"Added {count} I/O pins to waveform")

    def _set_pin_drive(self, port_name: str, value: int, enabled: bool):
        sig = self._wave_signals.get(port_name)
        if sig and sig.is_output:
            sig.drive_value = value
            sig.drive_enabled = enabled
            # Record as waveform event
            sig.add_drive_event(self._sample_counter, value if enabled else -1, enabled)
            self._refresh_waveform()
            state = f"Drive {'HIGH' if value else 'LOW'}" if enabled else "High-Z"
            self._log(f"{port_name}: {state}")

    def _set_all_drive(self, enabled: bool, value: int):
        for sig in self._wave_signals.values():
            if sig.is_output:
                sig.drive_value = value; sig.drive_enabled = enabled
                sig.add_drive_event(self._sample_counter, value if enabled else -1, enabled)
        self._refresh_waveform()

    def _refresh_waveform(self):
        """Update waveform renderer and auto-scroll to latest data."""
        self._waveform_renderer.set_signals(self._wave_signal_list)
        if self._sample_counter > 0:
            self._waveform_renderer.scroll_to_latest(self._sample_counter)
        # Force immediate repaint for smooth scrolling
        self._waveform_renderer.repaint()

    def _zoom_waveform(self, factor: float):
        new_vis = max(10, min(2000, int(self._waveform_renderer.visible_samples * factor)))
        self._waveform_renderer.visible_samples = new_vis
        self._refresh_waveform()

    def _on_clear_waveform(self):
        self._sample_counter = 0
        for sig in self._wave_signals.values():
            sig.transitions = [(0, 0)]; sig.current_value = 0
        self._sample_count_label.setText("Samples: 0")
        self._refresh_waveform()
        self._log("Waveform cleared")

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
        self._sample_counter += 1
        self._auto_error_count = 0
        self._last_sample_time = time.time()

        # Update waveform signals with captured values
        for ps in result.pin_states:
            pn = ps.get("port_name", "")
            if pn in self._wave_signals:
                val = ps.get("bit_value", 0)
                self._wave_signals[pn].add_sample(self._sample_counter, val)

        self._sample_count_label.setText(f"Samples: {self._sample_counter}")

        # CRITICAL: Always refresh and auto-scroll waveform after each sample
        self._refresh_waveform()

        # Update BSR text if group is checked (visible)
        if self._current_bsdl and hasattr(self, '_bsr_text'):
            try:
                parent = self._bsr_text.parent()
                if isinstance(parent, QGroupBox) and parent.isChecked():
                    self._update_bsr_display(result.bsr_bits)
            except Exception:
                pass
        self._status_label.setText(f"SAMPLE #{self._sample_counter}: {len(result.pin_states)} pins")
        # Log only every 10th sample during auto-sampling to reduce log spam
        if not self._auto_sampling or self._sample_counter % 10 == 0:
            self._log(f"SAMPLE #{self._sample_counter}: {len(result.pin_states)} pins captured")

    def _on_extest_result(self, result: ExtestResult):
        self._sample_counter += 1
        self._auto_error_count = 0
        self._last_sample_time = time.time()

        # Update waveform with captured input values
        for pn, cells in self._extest_pin_groups.items():
            if pn not in self._wave_signals: continue
            in_cell = cells["input"]
            if in_cell and in_cell.index < len(result.bsr_bits_out):
                val = result.bsr_bits_out[in_cell.index]
                self._wave_signals[pn].add_sample(self._sample_counter, val)
        self._sample_count_label.setText(f"Samples: {self._sample_counter}")

        # CRITICAL: Always refresh and auto-scroll waveform after each sample
        self._refresh_waveform()

        # Update BSR text if group is checked (visible)
        if self._current_bsdl and hasattr(self, '_bsr_text'):
            try:
                parent = self._bsr_text.parent()
                if isinstance(parent, QGroupBox) and parent.isChecked():
                    self._update_bsr_display(result.bsr_bits_out)
            except Exception:
                pass
        self._status_label.setText(f"EXTEST #{self._sample_counter}: {len(result.pin_states)} pins")

    def _on_operation_error(self, msg: str):
        self._log(f"ERROR: {msg}")
        is_fatal = any(keyword in msg.lower() for keyword in (
            "usb communication", "timed out", "not open", "adapter not open",
            "connection lost", "device disconnected", "unrecoverable",
        ))
        if self._auto_sampling:
            self._auto_error_count += 1
            if is_fatal or self._auto_error_count >= 3:
                self._stop_auto_sample()
                # For fatal errors (USB timeout, disconnect), force cleanup
                if is_fatal:
                    self._log(f"Fatal JTAG error, disconnecting adapter.")
                    self._cleanup_connection()
                self._log(f"Auto-sampling stopped after {self._auto_error_count} error(s).")
                QMessageBox.warning(self, "Auto-Sampling Stopped",
                                    f"Auto-sampling stopped after {self._auto_error_count} error(s).\n\nLast error: {msg}")
            else:
                # Non-fatal error: try to recover by clearing J-Link error state
                if self._adapter and hasattr(self._adapter, '_recover_from_error'):
                    try:
                        self._adapter._recover_from_error()
                        self._log("J-Link error recovery attempted.")
                    except Exception:
                        pass
        else:
            # For one-shot operations, just show error
            if is_fatal:
                self._cleanup_connection()
            QMessageBox.critical(self, "Error", msg)

    # ═══════════════════════════════════════════════════════════════════════
    # BSR / Export / Logging
    # ═══════════════════════════════════════════════════════════════════════

    def _on_bsr_range_apply(self):
        pass  # TODO: implement if needed

    def _update_bsr_display(self, bsr_bits: list[int]):
        """Update the BSR register text display."""
        if not bsr_bits:
            return
        start = self._bsr_start.value()
        end = min(self._bsr_end.value(), len(bsr_bits))
        if start >= end:
            return
        if self._bsr_display_combo.currentText() == "Hex Dump":
            lines = []
            for i in range(start, end, 8):
                chunk = bsr_bits[i:min(i + 8, end)]
                byte_val = 0
                for j, b in enumerate(chunk):
                    byte_val |= (b << (7 - j))
                lines.append(f"  [{i:4d}-{min(i+7,end-1):4d}] 0x{byte_val:02X}")
            self._bsr_text.setText("\n".join(lines))
        else:
            bits_str = "".join(str(b) for b in bsr_bits[start:end])
            lines = []
            for i in range(0, len(bits_str), 64):
                idx = start + i
                lines.append(f"  [{idx:4d}] {bits_str[i:i+64]}")
            self._bsr_text.setText("\n".join(lines))

    def _on_export(self):
        fp, _ = QFileDialog.getSaveFileName(self, "Export", "bscan_results.txt", "Text (*.txt);;All (*)")
        if not fp: return
        try:
            with open(fp, "w") as f:
                f.write("Xilinx FPGA Boundary Scan Results\n" + "=" * 60 + "\n\n")
                for i in range(self._chain_tree.topLevelItemCount()):
                    it = self._chain_tree.topLevelItem(i)
                    f.write(f"  {it.text(0)}: {it.text(1)} (IR={it.text(2)})\n")
                f.write(f"\nTotal samples: {self._sample_counter}\n")
                for sig in self._wave_signal_list:
                    f.write(f"\n{sig.name}: current={sig.current_value}, drive={'ON' if sig.drive_enabled else 'High-Z'} val={sig.drive_value}\n")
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
        self._stop_auto_sample()
        self._cleanup_connection()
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
