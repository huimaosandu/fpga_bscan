"""Application entry point."""

from __future__ import annotations

import sys
import logging


def setup_logging():
    """Setup application logging."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main():
    """Main entry point for the Xilinx Boundary Scan Tool."""
    setup_logging()

    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import Qt

    # Enable high DPI scaling
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("Xilinx FPGA Boundary Scan Tool")
    app.setOrganizationName("XilinxBScan")

    from .ui.main_window import MainWindow
    window = MainWindow()
    window.show()

    # Auto-load BSDL if available
    from pathlib import Path
    bsdl_path = Path(__file__).parent.parent.parent.parent / "data" / "bsdl" / "xc7z020_clg400.bsdl"
    if bsdl_path.exists():
        window._load_bsdl_file(str(bsdl_path))

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
