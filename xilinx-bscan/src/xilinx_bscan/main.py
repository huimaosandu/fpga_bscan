"""Application entry point."""

from __future__ import annotations

import sys
import logging
from pathlib import Path


def setup_logging():
    """Setup application logging."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def find_project_root() -> Path:
    """Find project root directory by searching for pyproject.toml."""
    # Start from this file's location and walk up
    current = Path(__file__).resolve()
    for parent in current.parents:
        if (parent / "pyproject.toml").exists():
            return parent
    # Fallback: assume src/xilinx_bscan/ -> project root
    return Path(__file__).resolve().parent.parent.parent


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
    project_root = find_project_root()
    bsdl_paths = [
        project_root / "data" / "bsdl" / "xc7z020_clg400.bsdl",
        Path(__file__).resolve().parent.parent.parent / "data" / "bsdl" / "xc7z020_clg400.bsdl",
    ]

    for bsdl_path in bsdl_paths:
        if bsdl_path.exists():
            try:
                window._load_bsdl_file(str(bsdl_path))
                break
            except Exception as e:
                logging.warning(f"Auto-load BSDL failed: {e}")

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
