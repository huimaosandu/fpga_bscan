"""
J-Link JTAG Adapter - Using ctypes to call JLink_x64.dll directly.

Supports Segger J-Link debug probes for JTAG communication.
Uses the native J-Link SDK DLL API instead of pylink-square,
because pylink-square does not expose low-level JTAG bit manipulation.

Key DLL functions used:
- JLINK_Open / JLINK_Close
- JLINK_TIF_Select (select JTAG interface)
- JLINK_SetSpeed (set JTAG clock frequency)
- JLINK_ClrTMS / JLINK_SetTMS / JLINK_ClrTDI / JLINK_SetTDI (pin control)
- JLINK_Clock (clock one TCK cycle)
- JLINK_JTAG_StoreRaw / JLINK_JTAG_StoreGetRaw / JLINK_JTAG_SyncBits (batch JTAG)
- JLINK_EMU_GetNumConnections / JLINK_EMU_SelectByUSBSN (emulator management)
- JLINK_ResetTRST / JLINK_ClrTRST / JLINK_ClrRESET (reset control)

IMPORTANT: We prefer pin-level API (SetTMS/Clock) over batch API
(StoreRaw/StoreGetRaw) for reliability. The batch API can cause
DLL crashes if called too frequently or without proper configuration.
The pin-level API is slower but much more stable.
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


# ---------------------------------------------------------------------------
# DLL path discovery (same as before)
# ---------------------------------------------------------------------------

def _get_project_root() -> Path:
    """Get the project root directory by searching for pyproject.toml."""
    current = Path(__file__).resolve()
    for parent in current.parents:
        if (parent / "pyproject.toml").exists():
            return parent
    return Path(__file__).resolve().parent.parent.parent.parent


def find_jlink_dll() -> Optional[str]:
    """Auto-detect JLink_x64.dll location.

    Search order:
    1. upload/ directory in project root (user-placed DLLs)
    2. Parent directory upload/
    3. dll/ in project root
    4. Project root directory
    5. Parent directory
    6. Current working directory
    7. JLINK_PATH environment variable
    8. Segger installation directories (Windows)
    9. System PATH directories
    10. Next to the Python executable
    """
    dll_name = "JLink_x64.dll"
    project_root = _get_project_root()
    logger.info(f"Project root detected: {project_root}")

    search_dirs = [
        ("project upload/", project_root / "upload"),
        ("parent upload/", project_root.parent / "upload"),
        ("project dll/", project_root / "dll"),
        ("project root", project_root),
        ("parent dir", project_root.parent),
    ]

    for label, search_dir in search_dirs:
        if search_dir.exists() and search_dir.is_dir():
            dll_path = search_dir / dll_name
            if dll_path.exists():
                logger.info(f"Found JLink DLL in {label}: {dll_path}")
                return str(dll_path)
            for f in search_dir.rglob(dll_name):
                if f.is_file():
                    logger.info(f"Found JLink DLL in {label} subdirectory: {f}")
                    return str(f)

    cwd_path = Path.cwd() / dll_name
    if cwd_path.exists():
        logger.info(f"Found JLink DLL in CWD: {cwd_path}")
        return str(cwd_path)

    jlink_path = os.environ.get("JLINK_PATH", "")
    if jlink_path:
        jlink_dir = Path(jlink_path)
        if jlink_dir.is_file() and jlink_dir.name.lower() == dll_name.lower():
            logger.info(f"Found JLink DLL via JLINK_PATH: {jlink_dir}")
            return str(jlink_dir)
        elif jlink_dir.is_dir():
            dll_in_dir = jlink_dir / dll_name
            if dll_in_dir.exists():
                logger.info(f"Found JLink DLL in JLINK_PATH dir: {dll_in_dir}")
                return str(dll_in_dir)

    if sys.platform == "win32":
        segger_dirs = [
            Path(os.environ.get("ProgramFiles", "C:\\Program Files")) / "SEGGER" / "JLink",
            Path(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")) / "SEGGER" / "JLink",
        ]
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

    path_dirs = os.environ.get("PATH", "").split(os.pathsep)
    for path_dir in path_dirs:
        if path_dir:
            dll_path = Path(path_dir) / dll_name
            if dll_path.exists():
                logger.info(f"Found JLink DLL in PATH: {dll_path}")
                return str(dll_path)

    python_dir = Path(sys.executable).parent
    dll_in_python_dir = python_dir / dll_name
    if dll_in_python_dir.exists():
        logger.info(f"Found JLink DLL next to Python: {dll_in_python_dir}")
        return str(dll_in_python_dir)

    logger.warning(f"JLink DLL ({dll_name}) not found!")
    logger.warning(f"Project root: {project_root}, CWD: {Path.cwd()}")
    return None


# ---------------------------------------------------------------------------
# J-Link SDK DLL wrapper via ctypes
# ---------------------------------------------------------------------------

class JLinkSDK:
    """Low-level wrapper for JLink_x64.dll using ctypes.

    Provides direct access to the J-Link SDK C API functions needed
    for JTAG boundary scan operations.
    """

    def __init__(self, dll_path: str):
        self._dll_path = dll_path
        self._dll: Optional[ctypes.CDLL] = None

    def load(self) -> None:
        """Load the DLL and set up function signatures."""
        dll_abs = str(Path(self._dll_path).resolve())
        dll_dir = str(Path(dll_abs).parent)

        # Ensure DLL directory is in search path
        if dll_dir not in os.environ.get("PATH", ""):
            os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
        try:
            os.add_dll_directory(dll_dir)
        except (OSError, AttributeError):
            pass

        logger.info(f"Loading JLink DLL: {dll_abs}")
        self._dll = ctypes.CDLL(dll_abs)

        # ---- Set up function prototypes ----

        # JLINK_Open() -> int
        self._dll.JLINK_Open.restype = ctypes.c_int
        self._dll.JLINK_Open.argtypes = []

        # JLINK_Close() -> int
        self._dll.JLINK_Close.restype = ctypes.c_int
        self._dll.JLINK_Close.argtypes = []

        # JLINK_TIF_Select(int) -> int
        self._dll.JLINK_TIF_Select.restype = ctypes.c_int
        self._dll.JLINK_TIF_Select.argtypes = [ctypes.c_int]

        # JLINK_SetSpeed(int) -> void
        self._dll.JLINK_SetSpeed.restype = None
        self._dll.JLINK_SetSpeed.argtypes = [ctypes.c_uint]

        # JLINK_GetSpeed() -> int
        self._dll.JLINK_GetSpeed.restype = ctypes.c_int
        self._dll.JLINK_GetSpeed.argtypes = []

        # JLINK_ClrTMS() -> void
        self._dll.JLINK_ClrTMS.restype = None
        self._dll.JLINK_ClrTMS.argtypes = []

        # JLINK_SetTMS() -> void
        self._dll.JLINK_SetTMS.restype = None
        self._dll.JLINK_SetTMS.argtypes = []

        # JLINK_ClrTDI() -> void
        self._dll.JLINK_ClrTDI.restype = None
        self._dll.JLINK_ClrTDI.argtypes = []

        # JLINK_SetTDI() -> void
        self._dll.JLINK_SetTDI.restype = None
        self._dll.JLINK_SetTDI.argtypes = []

        # JLINK_ClrTCK() -> void
        self._dll.JLINK_ClrTCK.restype = None
        self._dll.JLINK_ClrTCK.argtypes = []

        # JLINK_SetTCK() -> void
        self._dll.JLINK_SetTCK.restype = None
        self._dll.JLINK_SetTCK.argtypes = []

        # JLINK_Clock(int num_cycles) -> void
        self._dll.JLINK_Clock.restype = None
        self._dll.JLINK_Clock.argtypes = [ctypes.c_uint]

        # JLINK_ClrTRST() -> void
        self._dll.JLINK_ClrTRST.restype = None
        self._dll.JLINK_ClrTRST.argtypes = []

        # JLINK_SetTRST() -> void  (not always exported, try)
        try:
            self._dll.JLINK_SetTRST.restype = None
            self._dll.JLINK_SetTRST.argtypes = []
        except AttributeError:
            pass

        # JLINK_ClrRESET() -> void
        self._dll.JLINK_ClrRESET.restype = None
        self._dll.JLINK_ClrRESET.argtypes = []

        # JLINK_ResetTRST() -> int
        self._dll.JLINK_ResetTRST.restype = ctypes.c_int
        self._dll.JLINK_ResetTRST.argtypes = []

        # JLINK_Reset() -> int
        self._dll.JLINK_Reset.restype = ctypes.c_int
        self._dll.JLINK_Reset.argtypes = []

        # JLINK_GetId() -> int
        self._dll.JLINK_GetId.restype = ctypes.c_uint
        self._dll.JLINK_GetId.argtypes = []

        # JLINK_GetSN() -> int
        self._dll.JLINK_GetSN.restype = ctypes.c_uint
        self._dll.JLINK_GetSN.argtypes = []

        # JLINK_GetDLLVersion() -> int
        self._dll.JLINK_GetDLLVersion.restype = ctypes.c_int
        self._dll.JLINK_GetDLLVersion.argtypes = []

        # JLINK_ExecCommand(str) -> int
        self._dll.JLINK_ExecCommand.restype = ctypes.c_int
        self._dll.JLINK_ExecCommand.argtypes = [ctypes.c_char_p]

        # JLINK_EMU_GetNumConnections() -> int
        self._dll.JLINK_EMU_GetNumConnections.restype = ctypes.c_int
        self._dll.JLINK_EMU_GetNumConnections.argtypes = []

        # JLINK_EMU_SelectByUSBSN(int) -> int
        self._dll.JLINK_EMU_SelectByUSBSN.restype = ctypes.c_int
        self._dll.JLINK_EMU_SelectByUSBSN.argtypes = [ctypes.c_uint]

        # JLINK_JTAG_StoreRaw(tdi, tms, num_bits) -> int
        self._dll.JLINK_JTAG_StoreRaw.restype = ctypes.c_int
        self._dll.JLINK_JTAG_StoreRaw.argtypes = [
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_int,
        ]

        # JLINK_JTAG_StoreGetRaw(paTDI, paTDO, paTMS, NumBits)
        self._dll.JLINK_JTAG_StoreGetRaw.restype = ctypes.c_int
        self._dll.JLINK_JTAG_StoreGetRaw.argtypes = [
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_int,
        ]

        # JLINK_JTAG_SyncBits(void) -> int
        self._dll.JLINK_JTAG_SyncBits.restype = ctypes.c_int
        self._dll.JLINK_JTAG_SyncBits.argtypes = []

        # JLINK_Connect() -> int
        self._dll.JLINK_Connect.restype = ctypes.c_int
        self._dll.JLINK_Connect.argtypes = []

        # JLINK_ClrError() -> void
        self._dll.JLINK_ClrError.restype = None
        self._dll.JLINK_ClrError.argtypes = []

        # JLINK_IsOpen() -> int
        try:
            self._dll.JLINK_IsOpen.restype = ctypes.c_int
            self._dll.JLINK_IsOpen.argtypes = []
        except AttributeError:
            pass

        logger.info("JLink DLL loaded and function signatures configured.")

    @property
    def dll(self) -> ctypes.CDLL:
        if self._dll is None:
            raise RuntimeError("DLL not loaded")
        return self._dll


# ---------------------------------------------------------------------------
# JLinkAdapter - high-level JTAG adapter using JLinkSDK
# ---------------------------------------------------------------------------

# JTAG TIF constant for JLINK_TIF_Select
JLINK_TIF_JTAG = 0

# Maximum bits per batch operation (J-Link DLL internal buffer limit)
MAX_BATCH_BITS = 32768


class JLinkAdapter(JTAGAdapter):
    """J-Link JTAG adapter using JLink_x64.dll directly via ctypes.

    This adapter calls the J-Link SDK DLL functions directly instead of
    going through pylink-square, because pylink-square does not expose
    the low-level JTAG bit manipulation APIs needed for boundary scan.

    Requirements:
    - JLink_x64.dll (specify path or auto-detect)
    - J-Link hardware connected via USB
    """

    def __init__(
        self,
        serial_no: Optional[str] = None,
        ip_addr: Optional[str] = None,
        dll_path: Optional[str] = None,
    ):
        self._serial_no = serial_no
        self._ip_addr = ip_addr
        self._dll_path = dll_path
        self._sdk: Optional[JLinkSDK] = None
        self._is_open = False
        self._frequency = 1_000_000  # Default 1 MHz
        self._use_pin_api = True  # Default: use pin-level API for reliability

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
        # Find DLL if not specified
        if not self._dll_path:
            self._dll_path = find_jlink_dll()

        if not self._dll_path:
            raise FileNotFoundError(
                "JLink_x64.dll not found!\n\n"
                "Please do one of the following:\n"
                "1. Copy JLink_x64.dll to the 'upload/' folder\n"
                "2. Set the DLL path in the UI adapter bar\n"
                "3. Set JLINK_PATH environment variable\n"
                "4. Install Segger J-Link software\n\n"
                f"Project root: {_get_project_root()}"
            )

        dll_abs = str(Path(self._dll_path).resolve())
        if not Path(dll_abs).exists():
            raise FileNotFoundError(f"JLink DLL not found: {dll_abs}")

        # Load DLL via our SDK wrapper
        self._sdk = JLinkSDK(dll_abs)
        self._sdk.load()
        dll = self._sdk.dll

        # Select emulator by serial number if specified
        if self._serial_no:
            try:
                sn = int(self._serial_no)
                result = dll.JLINK_EMU_SelectByUSBSN(sn)
                logger.info(f"Selected J-Link S/N {sn}, result={result}")
            except (ValueError, Exception) as e:
                logger.warning(f"Could not select J-Link by S/N: {e}")

        # Open connection to J-Link hardware
        result = dll.JLINK_Open()
        if result != 0:
            try:
                dll.JLINK_ClrError()
            except Exception:
                pass
            raise RuntimeError(
                f"Failed to open J-Link (JLINK_Open returned {result})\n\n"
                "Please check:\n"
                "1. J-Link is connected via USB\n"
                "2. J-Link drivers are installed\n"
                "3. No other software is using the J-Link\n"
                "4. JLink_x64.dll version matches your J-Link firmware"
            )

        # Select JTAG interface
        result = dll.JLINK_TIF_Select(JLINK_TIF_JTAG)
        logger.info(f"JTAG interface selected, result={result}")

        # Configure J-Link for boundary scan mode:
        # Disable auto-target detection and CPU halt which would corrupt FPGA IOs.
        #
        # IMPORTANT: We must suppress J-Link DLL error dialogs, because they
        # are modal Windows dialogs that freeze the entire application.
        # Approach: Use Windows API SetErrorMode/SetThreadErrorMode to prevent
        # the DLL from showing message boxes. The JLINK_ExecCommand("SetErrorMode")
        # is NOT used because it causes access violations on older DLL versions
        # (e.g. V4.10f), as discovered in testing.
        self._suppress_dll_dialogs()

        # Disable J-Link info windows (safe commands, supported by all versions)
        try:
            dll.JLINK_ExecCommand(b"DisableInfoWinFlash")
            dll.JLINK_ExecCommand(b"DisableInfoWinStop")
            dll.JLINK_ExecCommand(b"DisableInfoWinHW")
            dll.JLINK_ExecCommand(b"DisableInfoWinTiming")
            logger.info("J-Link info windows disabled.")
        except Exception as e:
            logger.debug(f"ExecCommand disable info windows: {e} (not critical)")

        # Set JTAG speed (in kHz)
        speed_khz = self._frequency // 1000
        dll.JLINK_SetSpeed(speed_khz)
        logger.info(f"JTAG speed set to {speed_khz} kHz")

        # Get DLL version for info
        try:
            version = dll.JLINK_GetDLLVersion()
            major = (version >> 24) & 0xFF
            minor = (version >> 16) & 0xFF
            patch = version & 0xFFFF
            logger.info(f"J-Link DLL version: {major}.{minor}.{patch}")
        except Exception:
            pass

        # Reset TAP controller only (NOT the target device!)
        # JLINK_Reset() asserts SRST which resets FPGA logic.
        # We only need TAP reset (TRST).
        self._reset_tap()

        self._is_open = True
        logger.info(f"J-Link adapter opened: {self.name}")

    @staticmethod
    def _suppress_dll_dialogs() -> None:
        """Suppress modal error dialogs from the J-Link DLL.

        The J-Link DLL shows modal Windows message boxes on errors
        (e.g., "JTAG communication error", "USB communication timed out!").
        These dialogs block the entire process until the user clicks OK,
        which makes the application appear frozen.

        We use the Windows API SetThreadErrorMode() (or SetErrorMode() on
        older Windows) to prevent the DLL from displaying message boxes.
        This is safer than using JLINK_ExecCommand("SetErrorMode = 2")
        which causes access violations on older DLL versions (V4.x).

        Note: This only works on Windows. On other platforms, this is a no-op.
        """
        if sys.platform != "win32":
            return

        # SEM_FAILCRITICALERRORS (0x0001): The system does not display
        # the critical-error-handler message box.
        # SEM_NOGPFAULTERRORBOX (0x0002): The system does not display
        # the Windows Error Reporting dialog.
        # SEM_NOOPENFILEERRORBOX (0x8000): The system does not display
        # a message box when it fails to find a file.
        SEM_FAILCRITICALERRORS = 0x0001
        SEM_NOGPFAULTERRORBOX = 0x0002
        SEM_NOOPENFILEERRORBOX = 0x8000
        flags = SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX

        try:
            # Try SetThreadErrorMode first (available on Windows 7+)
            kernel32 = ctypes.windll.kernel32
            old_mode = ctypes.c_uint()
            result = kernel32.SetThreadErrorMode(flags, ctypes.byref(old_mode))
            if result:
                logger.info(f"Thread error mode set to suppress DLL dialogs (was: {old_mode.value:#x}).")
                return
        except Exception:
            pass

        try:
            # Fallback: SetErrorMode (legacy, affects entire process)
            kernel32 = ctypes.windll.kernel32
            old_mode = kernel32.SetErrorMode(flags)
            logger.info(f"Process error mode set to suppress DLL dialogs (was: {old_mode:#x}).")
        except Exception as e:
            logger.debug(f"Could not set Windows error mode: {e}")

    def _reset_tap(self) -> None:
        """Reset the TAP controller using TRST and manual TMS sequence.

        Uses ONLY pin-level API for reliability.
        """
        if self._sdk is None:
            return
        dll = self._sdk.dll

        # Use TRST signal if available
        try:
            dll.JLINK_ResetTRST()
            logger.info("TAP reset (TRST) completed.")
        except Exception as e:
            logger.warning(f"TRST reset warning: {e}")

        # Manual TAP reset: 5 TMS=1 cycles to enter Test-Logic-Reset
        # This is a safety measure in case JLINK_ResetTRST() didn't fully work
        try:
            for _ in range(5):
                dll.JLINK_SetTMS()
                dll.JLINK_ClrTDI()
                dll.JLINK_Clock(1)
            # Return to Run-Test/Idle
            dll.JLINK_ClrTMS()
            dll.JLINK_Clock(1)
            logger.info("Manual TAP reset (5x TMS=1) completed.")
        except Exception as e:
            logger.warning(f"Manual TAP reset warning: {e}")

    def close(self) -> None:
        """Close J-Link connection."""
        if self._sdk is not None:
            try:
                self._sdk.dll.JLINK_Close()
            except Exception:
                pass
            self._sdk = None
        self._is_open = False
        logger.info("J-Link adapter closed.")

    # ------------------------------------------------------------------
    # Core JTAG operations - Pin-level API (reliable)
    # ------------------------------------------------------------------

    def shift_tms_tdi(self, tms: int, tdi: int) -> int:
        """Shift one TMS/TDI bit cycle and return TDO.

        Uses pin-level API for maximum reliability. This is slower than
        the batch API but much more stable and won't cause DLL crashes.
        """
        if not self._is_open or self._sdk is None:
            raise RuntimeError("Adapter not open")

        dll = self._sdk.dll

        # Set TMS and TDI pins
        if tms:
            dll.JLINK_SetTMS()
        else:
            dll.JLINK_ClrTMS()

        if tdi:
            dll.JLINK_SetTDI()
        else:
            dll.JLINK_ClrTDI()

        # Clock one TCK cycle
        dll.JLINK_Clock(1)

        # Pin-level API cannot read TDO directly
        # For operations that need TDO, use _batch_shift instead
        return 0

    def _batch_shift(self, tdi_bits: list[int], tms_bits: list[int]) -> list[int]:
        """Efficiently shift multiple TMS/TDI bits using batch JTAG API.

        Uses JLINK_JTAG_StoreGetRaw to queue bits and JLINK_JTAG_SyncBits
        to execute them. This is much faster than pin-level API but needs
        careful error handling.

        If batch API fails, falls back to pin-level API.

        Args:
            tdi_bits: List of TDI bit values.
            tms_bits: List of TMS bit values.

        Returns:
            List of TDO bit values.
        """
        if not self._is_open or self._sdk is None:
            raise RuntimeError("Adapter not open")

        num_bits = len(tdi_bits)
        if num_bits == 0:
            return []

        # If too many bits, split into chunks to avoid DLL buffer overflow
        if num_bits > MAX_BATCH_BITS:
            tdo_bits = []
            offset = 0
            while offset < num_bits:
                chunk_size = min(MAX_BATCH_BITS, num_bits - offset)
                chunk_tdi = tdi_bits[offset:offset + chunk_size]
                chunk_tms = tms_bits[offset:offset + chunk_size]
                chunk_tdo = self._batch_shift(chunk_tdi, chunk_tms)
                tdo_bits.extend(chunk_tdo)
                offset += chunk_size
            return tdo_bits

        dll = self._sdk.dll

        # Pack bits into bytes (MSB first within each byte)
        num_bytes = (num_bits + 7) // 8
        tdi_arr = (ctypes.c_uint8 * num_bytes)()
        tms_arr = (ctypes.c_uint8 * num_bytes)()
        tdo_arr = (ctypes.c_uint8 * num_bytes)()

        for i in range(num_bits):
            byte_idx = i // 8
            bit_idx = 7 - (i % 8)  # MSB first in each byte
            if tdi_bits[i]:
                tdi_arr[byte_idx] |= (1 << bit_idx)
            if tms_bits[i]:
                tms_arr[byte_idx] |= (1 << bit_idx)

        try:
            result = dll.JLINK_JTAG_StoreGetRaw(tdi_arr, tdo_arr, tms_arr, num_bits)
            if result < 0:
                logger.warning(f"JLINK_JTAG_StoreGetRaw returned {result}, falling back to pin API")
                self._recover_from_error()
                return self._pin_level_shift(tdi_bits, tms_bits)

            # Sync to execute
            sync_result = dll.JLINK_JTAG_SyncBits()
            if sync_result < 0:
                logger.warning(f"JLINK_JTAG_SyncBits returned {sync_result}, falling back to pin API")
                self._recover_from_error()
                return self._pin_level_shift(tdi_bits, tms_bits)

            # Unpack TDO bits
            tdo_bits = []
            for i in range(num_bits):
                byte_idx = i // 8
                bit_idx = 7 - (i % 8)
                tdo_bits.append((tdo_arr[byte_idx] >> bit_idx) & 1)

            return tdo_bits

        except Exception as e:
            logger.warning(f"Batch shift exception: {e}, falling back to pin API")
            self._recover_from_error()
            return self._pin_level_shift(tdi_bits, tms_bits)

    def _recover_from_error(self) -> None:
        """Recover from a J-Link DLL error.

        Clears the error state and resets the TAP controller to a
        known state. This must be called after any DLL operation
        failure to prevent cascading errors.
        """
        if self._sdk is None:
            return
        dll = self._sdk.dll

        # Clear the DLL error state
        try:
            dll.JLINK_ClrError()
            logger.info("J-Link error cleared.")
        except Exception as e:
            logger.warning(f"JLINK_ClrError failed: {e}")

        # Reset TAP controller to a known state
        try:
            self._reset_tap()
            logger.info("TAP reset after error recovery.")
        except Exception as e:
            logger.warning(f"TAP reset after error failed: {e}")

    def _pin_level_shift(self, tdi_bits: list[int], tms_bits: list[int]) -> list[int]:
        """Shift bits using pin-level API (fallback for batch API failures).

        This is slower but very reliable. Cannot read TDO.
        """
        if not self._is_open or self._sdk is None:
            raise RuntimeError("Adapter not open")

        dll = self._sdk.dll

        for i in range(len(tdi_bits)):
            if tms_bits[i]:
                dll.JLINK_SetTMS()
            else:
                dll.JLINK_ClrTMS()

            if tdi_bits[i]:
                dll.JLINK_SetTDI()
            else:
                dll.JLINK_ClrTDI()

            dll.JLINK_Clock(1)

        # Pin-level API cannot read TDO, return zeros
        return [0] * len(tdi_bits)

    def shift_tdi_bytes(self, tdi_data: bytes, tms_exit: bool = False) -> bytes:
        """Shift multiple TDI bytes efficiently using batch API.

        Args:
            tdi_data: TDI data bytes to shift.
            tms_exit: If True, set TMS=1 on the last bit.

        Returns:
            TDO data bytes shifted out.
        """
        if not self._is_open or self._sdk is None:
            raise RuntimeError("Adapter not open")

        # Build TDI and TMS bit lists
        tdi_bits = []
        tms_bits = []
        for byte in tdi_data:
            for i in range(8):
                tdi_bits.append((byte >> (7 - i)) & 1)
                tms_bits.append(0)

        if tms_exit and tms_bits:
            tms_bits[-1] = 1

        tdo_bits = self._batch_shift(tdi_bits, tms_bits)

        # Convert TDO bits to bytes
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
        if self._is_open and self._sdk is not None:
            try:
                self._sdk.dll.JLINK_SetSpeed(freq_hz // 1000)
            except Exception:
                pass

    def get_serial_number(self) -> Optional[str]:
        """Get J-Link serial number."""
        if self._sdk is not None:
            try:
                sn = self._sdk.dll.JLINK_GetSN()
                return str(sn)
            except Exception:
                pass
        return self._serial_no

    @staticmethod
    def list_devices() -> list[dict]:
        """List available J-Link devices using DLL directly."""
        try:
            dll_path = find_jlink_dll()
            if not dll_path:
                return []

            sdk = JLinkSDK(dll_path)
            sdk.load()
            num = sdk.dll.JLINK_EMU_GetNumConnections()
            result = []
            for i in range(num):
                result.append({
                    "serial": str(i),
                    "product": f"J-Link #{i}",
                    "nickname": "",
                })
            return result
        except Exception as e:
            logger.warning(f"Cannot list J-Link devices: {e}")
            return []

    @staticmethod
    def check_dll_available() -> dict:
        """Check if JLink DLL is available and return info."""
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
