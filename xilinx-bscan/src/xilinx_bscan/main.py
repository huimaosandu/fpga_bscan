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

    # Auto-load BSDL if available (search both .bsdl and .bsd extensions)
    project_root = find_project_root()
    bsdl_search_dirs = [
        project_root,
        project_root.parent,
        Path(__file__).resolve().parent.parent.parent,
    ]
    bsdl_filenames = [
        "xc7z020_clg400.bsdl",
        "xc7z020_clg400.bsd",
    ]
    bsdl_subdirs = [
        "data/bsdl",
        "upload",
        "",
    ]

    bsdl_loaded = False
    for search_dir in bsdl_search_dirs:
        if bsdl_loaded:
            break
        for subdir in bsdl_subdirs:
            if bsdl_loaded:
                break
            base = search_dir / subdir if subdir else search_dir
            for filename in bsdl_filenames:
                bsdl_path = base / filename
                if bsdl_path.exists():
                    try:
                        window._load_bsdl_file(str(bsdl_path))
                        bsdl_loaded = True
                        break
                    except Exception as e:
                        logging.warning(f"Auto-load BSDL failed: {e}")

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
