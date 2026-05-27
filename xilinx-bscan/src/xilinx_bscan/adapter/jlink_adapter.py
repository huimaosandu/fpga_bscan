"""
J-Link JTAG Adapter - Using pylink-square with JLink_x64.dll.

Supports Segger J-Link debug probes for JTAG communication.
Supports custom DLL path for JLink_x64.dll.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from pathlib import Path
from typing import Optional

from .base import JTAGAdapter

logger = logging.getLogger(__name__)


def _get_project_root() -> Path:
    """Get the project root directory.

    Search upward from this file for pyproject.toml.
    Also supports the case where the project is in a subdirectory.
    """
    # Start from this file's location
    current = Path(__file__).resolve()

    # Walk up looking for pyproject.toml
    for parent in current.parents:
        if (parent / "pyproject.toml").exists():
            return parent

    # Fallback: assume src/xilinx_bscan/adapter/ -> project root
    return Path(__file__).resolve().parent.parent.parent.parent


def find_jlink_dll() -> Optional[str]:
    """Auto-detect JLink_x64.dll location.

    Search order:
    1. upload/ directory in project root (user-placed DLLs)
    2. dll/ directory in project root
    3. Current working directory
    4. JLINK_PATH environment variable
    5. Segger installation directories (Windows)
    6. System PATH directories
    7. Next to the executable/script

    Returns:
        Full path to JLink_x64.dll or None if not found.
    """
    dll_name = "JLink_x64.dll"
    project_root = _get_project_root()

    logger.info(f"Project root detected: {project_root}")

    # Collect all directories to search (in priority order)
    search_dirs = []

    # 1. upload/ in project root (PRIMARY - user DLLs)
    search_dirs.append(("project upload/", project_root / "upload"))

    # 2. Parent directory upload/ (common when project is a subfolder)
    #    e.g. "Xilinx FPGA Boundary Scan Tool/upload/" when project is
    #    "Xilinx FPGA Boundary Scan Tool/xilinx-bscan/"
    parent_dir = project_root.parent
    search_dirs.append(("parent upload/", parent_dir / "upload"))

    # 3. dll/ in project root
    search_dirs.append(("project dll/", project_root / "dll"))

    # 4. Project root directory
    search_dirs.append(("project root", project_root))

    # 5. Parent directory (DLL might be alongside the project)
    search_dirs.append(("parent dir", parent_dir))

    # Search all directories
    for label, search_dir in search_dirs:
        if search_dir.exists() and search_dir.is_dir():
            # Direct match
            dll_path = search_dir / dll_name
            if dll_path.exists():
                logger.info(f"Found JLink DLL in {label}: {dll_path}")
                return str(dll_path)
            # Also check subdirectories (one level)
            for f in search_dir.rglob(dll_name):
                if f.is_file():
                    logger.info(f"Found JLink DLL in {label} subdirectory: {f}")
                    return str(f)
            logger.debug(f"{label} exists but {dll_name} not found there")
        else:
            logger.debug(f"{label} does not exist: {search_dir}")

    # Current working directory
    cwd_path = Path.cwd() / dll_name
    if cwd_path.exists():
        logger.info(f"Found JLink DLL in CWD: {cwd_path}")
        return str(cwd_path)

    # JLINK_PATH environment variable
    jlink_path = os.environ.get("JLINK_PATH", "")
    if jlink_path:
        jlink_dir = Path(jlink_path)
        # Could be a directory or a file
        if jlink_dir.is_file() and jlink_dir.name.lower() == dll_name.lower():
            logger.info(f"Found JLink DLL via JLINK_PATH: {jlink_dir}")
            return str(jlink_dir)
        elif jlink_dir.is_dir():
            dll_in_dir = jlink_dir / dll_name
            if dll_in_dir.exists():
                logger.info(f"Found JLink DLL in JLINK_PATH dir: {dll_in_dir}")
                return str(dll_in_dir)

    # Segger installation directories (Windows)
    if sys.platform == "win32":
        segger_dirs = [
            Path(os.environ.get("ProgramFiles", "C:\\Program Files")) / "SEGGER" / "JLink",
            Path(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")) / "SEGGER" / "JLink",
        ]
        # Also search for versioned directories
        program_files = Path(os.environ.get("ProgramFiles", "C:\\Program Files")) / "SEGGER"
        if program_files.exists():
            for d in program_files.iterdir():
                if d.is_dir() and "JLink" in d.name:
                    segger_dirs.append(d)

        program_files_x86 = Path(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")) / "SEGGER"
        if program_files_x86.exists():
            for d in program_files_x86.iterdir():
                if d.is_dir() and "JLink" in d.name:
                    segger_dirs.append(d)

        for segger_dir in segger_dirs:
            if segger_dir.exists():
                dll_path = segger_dir / dll_name
                if dll_path.exists():
                    logger.info(f"Found JLink DLL in Segger dir: {dll_path}")
                    return str(dll_path)

    # System PATH directories
    path_dirs = os.environ.get("PATH", "").split(os.pathsep)
    for path_dir in path_dirs:
        if path_dir:
            dll_path = Path(path_dir) / dll_name
            if dll_path.exists():
                logger.info(f"Found JLink DLL in PATH: {dll_path}")
                return str(dll_path)

    # Next to the Python executable (for embedded Python)
    python_dir = Path(sys.executable).parent
    dll_in_python_dir = python_dir / dll_name
    if dll_in_python_dir.exists():
        logger.info(f"Found JLink DLL next to Python: {dll_in_python_dir}")
        return str(dll_in_python_dir)

    logger.warning(f"JLink DLL ({dll_name}) not found!")
    logger.warning(f"Project root: {project_root}")
    logger.warning(f"Parent dir: {parent_dir}")
    logger.warning(f"CWD: {Path.cwd()}")
    logger.warning(
        "Please do one of:\n"
        "  1. Copy JLink_x64.dll to the 'upload/' folder in the project directory\n"
        "  2. Copy JLink_x64.dll to the 'upload/' folder next to the project directory\n"
        "  3. Set DLL path in the UI adapter bar\n"
        "  4. Set JLINK_PATH environment variable\n"
        "  5. Install Segger J-Link software"
    )
    return None


class JLinkAdapter(JTAGAdapter):
    """J-Link JTAG adapter using pylink-square library.

    Uses the Segger J-Link SDK (JLink_x64.dll) via pylink-square
    Python bindings.

    Requirements:
    - JLink_x64.dll (specify path or auto-detect)
    - pylink-square Python package
    - J-Link hardware connected via USB
    """

    def __init__(
        self,
        serial_no: Optional[str] = None,
        ip_addr: Optional[str] = None,
        dll_path: Optional[str] = None,
    ):
        """Initialize J-Link adapter.

        Args:
            serial_no: J-Link serial number (for USB connection).
            ip_addr: J-Link IP address (for Ethernet connection).
            dll_path: Path to JLink_x64.dll. If None, auto-detect.
        """
        self._serial_no = serial_no
        self._ip_addr = ip_addr
        self._dll_path = dll_path
        self._jlink = None
        self._is_open = False
        self._frequency = 1_000_000  # Default 1 MHz

    @property
    def name(self) -> str:
        parts = ["J-Link"]
        if self._serial_no:
            parts.append(f"S/N: {self._serial_no}")
        elif self._ip_addr:
            parts.append(f"IP: {self._ip_addr}")
        if self._dll_path:
            parts.append(f"DLL: {os.path.basename(self._dll_path)}")
        return " (".join(parts) + ")" if len(parts) > 1 else "J-Link"

    @property
    def is_open(self) -> bool:
        return self._is_open

    @property
    def dll_path(self) -> Optional[str]:
        return self._dll_path

    def open(self) -> None:
        """Open J-Link connection and configure for JTAG."""
        try:
            import pylink
        except ImportError:
            raise ImportError(
                "pylink-square is not installed.\n"
                "Install with: uv pip install pylink-square\n\n"
                "Also ensure JLink_x64.dll is available."
            )

        # Find DLL if not specified
        if not self._dll_path:
            self._dll_path = find_jlink_dll()

        # Set DLL path for pylink
        if self._dll_path:
            dll_abs = str(Path(self._dll_path).resolve())
            if not Path(dll_abs).exists():
                raise FileNotFoundError(
                    f"JLink DLL not found: {dll_abs}\n\n"
                    "Please specify the correct path to JLink_x64.dll\n"
                    "or set the JLINK_PATH environment variable."
                )

            dll_dir = str(Path(dll_abs).parent)

            # Set JLINK_HOME so pylink-square can find the DLL
            os.environ["JLINK_HOME"] = dll_dir
            logger.info(f"Set JLINK_HOME={dll_dir}")

            # Add DLL directory to PATH so ctypes can find it
            if dll_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
                logger.info(f"Added DLL dir to PATH: {dll_dir}")

            # Windows: add DLL directory for safe DLL search
            try:
                os.add_dll_directory(dll_dir)
            except (OSError, AttributeError):
                pass

            # Preload DLL with ctypes to verify it loads correctly
            try:
                ctypes.CDLL(dll_abs)
                logger.info(f"DLL preloaded successfully: {dll_abs}")
            except OSError as e:
                logger.warning(f"DLL preload warning (may still work): {e}")

            logger.info(f"Using JLink DLL: {dll_abs}")
        else:
            raise FileNotFoundError(
                "JLink_x64.dll not found!\n\n"
                "Please do one of the following:\n"
                "1. Copy JLink_x64.dll to the 'upload/' folder in the project directory\n"
                "2. Set the DLL path in the UI adapter bar\n"
                "3. Set JLINK_PATH environment variable\n"
                "4. Install Segger J-Link software\n\n"
                f"Project root: {_get_project_root()}"
            )

        # Create JLink instance - do NOT pass lib= with a string path!
        # pylink-square's JLink(lib=...) expects a JLinkDll object, not a path string.
        # Instead, we set JLINK_HOME and PATH above so pylink finds the DLL.
        self._jlink = pylink.JLink()

        # Open connection
        try:
            if self._ip_addr:
                self._jlink.connect(self._ip_addr)
            else:
                self._jlink.open(serial_no=self._serial_no)
        except Exception as e:
            raise RuntimeError(
                f"Failed to open J-Link: {e}\n\n"
                "Please check:\n"
                "1. J-Link is connected via USB\n"
                "2. J-Link drivers are installed\n"
                "3. No other software is using the J-Link\n"
                "4. Try specifying the serial number"
            )

        # Configure JTAG interface
        self._jlink.set_tif(pylink.enums.JLinkInterfaces.JTAG)

        # Set JTAG frequency
        self._jlink.set_speed(self._frequency // 1000)  # J-Link uses kHz

        self._is_open = True
        logger.info(f"J-Link adapter opened: {self.name}")

    def close(self) -> None:
        """Close J-Link connection."""
        if self._jlink is not None:
            try:
                self._jlink.close()
            except Exception:
                pass
            self._jlink = None
        self._is_open = False
        logger.info("J-Link adapter closed.")

    def shift_tms_tdi(self, tms: int, tdi: int) -> int:
        """Shift one TMS/TDI bit using J-Link low-level JTAG API."""
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        try:
            # Set TMS
            if tms:
                self._jlink.jtag_set_tms()
            else:
                self._jlink.jtag_clr_tms()

            # Set TDI
            if tdi:
                self._jlink.jtag_set_tdi()
            else:
                self._jlink.jtag_clr_tdi()

            # Clock one cycle
            self._jlink.jtag_clock(1)

            # Read TDO
            tdo = self._jlink.jtag_get_tdo()
            return 1 if tdo else 0

        except Exception as e:
            raise RuntimeError(f"JTAG shift error: {e}")

    def shift_tdi_bytes(self, tdi_data: bytes, tms_exit: bool = False) -> bytes:
        """Shift multiple TDI bytes using J-Link."""
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        tdo_bits = []
        for byte in tdi_data:
            for i in range(8):
                tdi_bit = (byte >> (7 - i)) & 1
                tdo_bit = self.shift_tms_tdi(0, tdi_bit)
                tdo_bits.append(tdo_bit)

        if tms_exit and tdo_bits:
            # One more clock with TMS=1
            tdo_bit = self.shift_tms_tdi(1, 0)
            tdo_bits.append(tdo_bit)

        # Convert bits to bytes
        result = bytearray()
        for i in range(0, len(tdo_bits), 8):
            byte_val = 0
            for j in range(8):
                if i + j < len(tdo_bits):
                    byte_val |= (tdo_bits[i + j] << (7 - j))
            result.append(byte_val)

        return bytes(result)

    def set_frequency(self, freq_hz: int) -> None:
        """Set JTAG clock frequency."""
        self._frequency = freq_hz
        if self._is_open and self._jlink is not None:
            try:
                self._jlink.set_speed(freq_hz // 1000)  # J-Link uses kHz
            except Exception:
                pass

    def get_serial_number(self) -> Optional[str]:
        """Get J-Link serial number."""
        if self._jlink is not None:
            try:
                return str(self._jlink.serial_number)
            except Exception:
                pass
        return self._serial_no

    @staticmethod
    def list_devices() -> list[dict]:
        """List available J-Link devices."""
        try:
            import pylink
            jlink = pylink.JLink()
            num = jlink.num_connected_emulators()
            result = []
            for i in range(num):
                try:
                    info = jlink.connected_emulators()[i]
                    result.append({
                        "serial": str(info.SerialNumber),
                        "product": info.acProduct if hasattr(info, 'acProduct') else "",
                        "nickname": info.acNickname if hasattr(info, 'acNickname') else "",
                    })
                except Exception:
                    pass
            return result
        except Exception as e:
            logger.warning(f"Cannot list J-Link devices: {e}")
            return []

    @staticmethod
    def check_dll_available() -> dict:
        """Check if JLink DLL is available and return info.

        Returns:
            Dict with 'found', 'path', 'error' keys.
        """
        dll_path = find_jlink_dll()
        if dll_path:
            return {
                "found": True,
                "path": dll_path,
                "error": None,
            }
        else:
            return {
                "found": False,
                "path": None,
                "error": (
                    "JLink_x64.dll not found!\n\n"
                    "Please do one of:\n"
                    "1. Copy JLink_x64.dll to the 'upload/' folder\n"
                    "2. Set DLL path in the adapter bar\n"
                    "3. Set JLINK_PATH environment variable\n"
                    "4. Install Segger J-Link software"
                ),
            }
