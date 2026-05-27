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

        # JLINK_JTAG_StoreRaw(tdi, tms, num_bits) -> int (returns number of bits stored)
        # int JLINK_JTAG_StoreRaw(const U8* paTDI, const U8* paTMS, int NumBits)
        self._dll.JLINK_JTAG_StoreRaw.restype = ctypes.c_int
        self._dll.JLINK_JTAG_StoreRaw.argtypes = [
            ctypes.POINTER(ctypes.c_uint8),  # paTDI
            ctypes.POINTER(ctypes.c_uint8),  # paTMS
            ctypes.c_int,                     # NumBits
        ]

        # int JLINK_JTAG_StoreGetRaw(paTDI, paTDO, paTMS, NumBits)
        self._dll.JLINK_JTAG_StoreGetRaw.restype = ctypes.c_int
        self._dll.JLINK_JTAG_StoreGetRaw.argtypes = [
            ctypes.POINTER(ctypes.c_uint8),  # paTDI
            ctypes.POINTER(ctypes.c_uint8),  # paTDO
            ctypes.POINTER(ctypes.c_uint8),  # paTMS
            ctypes.c_int,                     # NumBits
        ]

        # int JLINK_JTAG_SyncBits(void) - execute stored JTAG operations
        self._dll.JLINK_JTAG_SyncBits.restype = ctypes.c_int
        self._dll.JLINK_JTAG_SyncBits.argtypes = []

        # JLINK_JTAG_ConfigDevices(int num_devices, ...) - simplified version
        # int JLINK_JTAG_ConfigDevices(U32 NumDevices, const U8* paIRLengths, const U16* paIdCodes, U32 Speed)
        try:
            self._dll.JLINK_JTAG_ConfigDevices.restype = ctypes.c_int
            self._dll.JLINK_JTAG_ConfigDevices.argtypes = [
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint8),
                ctypes.POINTER(ctypes.c_uint16),
                ctypes.c_uint32,
            ]
        except AttributeError:
            pass

        # JLINK_Connect() -> int
        self._dll.JLINK_Connect.restype = ctypes.c_int
        self._dll.JLINK_Connect.argtypes = []

        # JLINK_ClrError() -> void
        self._dll.JLINK_ClrError.restype = None
        self._dll.JLINK_ClrError.argtypes = []

        # JLINK_IsOpen() -> int (0=not open, 1=open)
        try:
            self._dll.JLINK_IsOpen.restype = ctypes.c_int
            self._dll.JLINK_IsOpen.argtypes = []
        except AttributeError:
            pass

        # JLINK_OpenEx(sSerial, sIP, pCtx) -> int (newer API, may not exist in all versions)
        # int JLINK_OpenEx(const char* sSerial, const char* sIP, void* pCtx)
        try:
            self._dll.JLINK_OpenEx.restype = ctypes.c_int
            self._dll.JLINK_OpenEx.argtypes = [
                ctypes.c_char_p,  # sSerial
                ctypes.c_char_p,  # sIP
                ctypes.c_void_p,  # pCtx
            ]
        except AttributeError:
            pass

        # JLINK_GetHWStatus(U8* pHWStatus) -> int
        # Simplified: just use to check if connection is alive
        try:
            self._dll.JLINK_GetHWStatus.restype = ctypes.c_int
            self._dll.JLINK_GetHWStatus.argtypes = [ctypes.c_void_p]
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
        """Initialize J-Link adapter.

        Args:
            serial_no: J-Link serial number (for USB connection).
            ip_addr: J-Link IP address (for Ethernet connection).
            dll_path: Path to JLink_x64.dll. If None, auto-detect.
        """
        self._serial_no = serial_no
        self._ip_addr = ip_addr
        self._dll_path = dll_path
        self._sdk: Optional[JLinkSDK] = None
        self._is_open = False
        self._frequency = 1_000_000  # Default 1 MHz

        # Buffer for batch JTAG operations
        self._tdi_buf = bytearray()
        self._tms_buf = bytearray()
        self._batch_mode = False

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
        """Open J-Link connection and configure for JTAG.

        Connection sequence (robust, handles multiple DLL versions):
        1. Load DLL and set up function signatures
        2. Clear any previous errors
        3. Try JLINK_Open() - some DLL versions return non-zero even on success
        4. Verify with JLINK_IsOpen() / JLINK_EMU_GetNumConnections()
        5. Select JTAG interface
        6. Set speed
        7. Reset JTAG chain
        """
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

        # ── Get DLL version first for diagnostics ──
        dll_version_str = "unknown"
        try:
            version = dll.JLINK_GetDLLVersion()
            major = (version >> 24) & 0xFF
            minor = (version >> 16) & 0xFF
            patch = version & 0xFFFF
            dll_version_str = f"{major}.{minor}.{patch}"
            logger.info(f"J-Link DLL version: {dll_version_str}")
        except Exception:
            pass

        # ── Clear any previous errors ──
        try:
            dll.JLINK_ClrError()
        except Exception:
            pass

        # ── Step 1: Try JLINK_Open() ──
        # NOTE: Different DLL versions behave differently:
        #   - Some return 0 on success, -1 on error
        #   - Some return a handle/connection count (large positive number)
        #   - Some return non-zero even on success
        # So we don't treat non-zero as immediate failure.
        open_result = dll.JLINK_Open()
        logger.info(f"JLINK_Open() returned: {open_result}")

        # ── Step 2: Check if the DLL is actually open ──
        is_open = False
        try:
            is_open_result = dll.JLINK_IsOpen()
            is_open = is_open_result != 0
            logger.info(f"JLINK_IsOpen() = {is_open_result} (open={is_open})")
        except (AttributeError, Exception) as e:
            logger.debug(f"JLINK_IsOpen() not available: {e}")
            # If IsOpen is not available, assume Open succeeded if not -1
            is_open = (open_result >= 0)

        if not is_open and open_result < 0:
            # JLINK_Open definitely failed
            raise RuntimeError(
                f"JLINK_Open() failed with error code {open_result}.\n\n"
                "Please check:\n"
                "1. J-Link is connected via USB\n"
                "2. J-Link drivers are installed (Segger USB driver)\n"
                "3. No other software is using the J-Link\n"
                "4. Try reinstalling the Segger J-Link software"
            )

        # ── Step 3: Select emulator by serial number if specified ──
        if self._serial_no:
            try:
                sn = int(self._serial_no)
                result = dll.JLINK_EMU_SelectByUSBSN(sn)
                logger.info(f"Selected J-Link S/N {sn}, result={result}")
            except (ValueError, Exception) as e:
                logger.warning(f"Could not select J-Link by S/N: {e}")

        # ── Step 4: Check for connected emulators ──
        num_connections = 0
        try:
            num_connections = dll.JLINK_EMU_GetNumConnections()
            logger.info(f"JLINK_EMU_GetNumConnections() = {num_connections}")
        except Exception as e:
            logger.debug(f"Cannot get num connections: {e}")

        # ── Step 5: Try JLINK_Connect() if needed ──
        # If JLINK_Open returned non-standard value or no connections found,
        # try explicit connect
        if not is_open or num_connections <= 0:
            # Clear errors before retry
            try:
                dll.JLINK_ClrError()
            except Exception:
                pass

            # Try JLINK_Connect
            connect_result = dll.JLINK_Connect()
            logger.info(f"JLINK_Connect() returned: {connect_result}")

            if connect_result < 0:
                # Close and retry once with JLINK_OpenEx if available
                retry_ok = False
                try:
                    dll.JLINK_Close()
                except Exception:
                    pass

                try:
                    # Try JLINK_OpenEx (newer API)
                    # int JLINK_OpenEx(const char* sSerial, const char* sIP, void* pCtx)
                    serial_str = self._serial_no.encode() if self._serial_no else b""
                    ip_str = self._ip_addr.encode() if self._ip_addr else b""
                    openex_result = dll.JLINK_OpenEx(serial_str, ip_str, None)
                    logger.info(f"JLINK_OpenEx() returned: {openex_result}")
                    if openex_result >= 0:
                        retry_ok = True
                except (AttributeError, Exception) as e:
                    logger.debug(f"JLINK_OpenEx not available or failed: {e}")

                if not retry_ok:
                    # Final attempt: try JLINK_ExecCommand to force USB connection
                    try:
                        dll.JLINK_ExecCommand(b"USB")
                        open_result2 = dll.JLINK_Open()
                        logger.info(f"JLINK_Open() after USB command returned: {open_result2}")
                        if open_result2 >= 0:
                            retry_ok = True
                    except Exception as e:
                        logger.debug(f"Retry with USB command failed: {e}")

                if not retry_ok:
                    raise RuntimeError(
                        f"Failed to connect to J-Link emulator.\n\n"
                        f"DLL version: {dll_version_str}\n"
                        f"JLINK_Open returned: {open_result}\n"
                        f"JLINK_Connect returned: {connect_result}\n"
                        f"Connected emulators found: {num_connections}\n\n"
                        "Please check:\n"
                        "1. J-Link is connected via USB\n"
                        "2. J-Link drivers are installed (Segger USB driver)\n"
                        "3. No other software is using the J-Link\n"
                        "4. J-Link LED is lit (green = connected)\n"
                        "5. Try unplugging and replugging the J-Link USB cable"
                    )

        # ── Step 6: Select JTAG interface ──
        result = dll.JLINK_TIF_Select(JLINK_TIF_JTAG)
        logger.info(f"JTAG interface selected, result={result}")

        # ── Step 7: Set JTAG speed (in kHz) ──
        speed_khz = self._frequency // 1000
        if speed_khz < 1:
            speed_khz = 1  # Minimum 1 kHz
        dll.JLINK_SetSpeed(speed_khz)
        logger.info(f"JTAG speed set to {speed_khz} kHz")

        # ── Step 8: Verify connection by reading serial number ──
        try:
            sn = dll.JLINK_GetSN()
            logger.info(f"J-Link serial number: {sn}")
        except Exception:
            pass

        # ── Step 9: Reset JTAG chain ──
        try:
            dll.JLINK_ResetTRST()
            # Also do a full reset (5 TMS=1 clocks)
            dll.JLINK_Reset()
        except Exception as e:
            logger.warning(f"Reset warning: {e}")

        self._is_open = True
        logger.info(f"J-Link adapter opened successfully: {self.name}")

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
    # Core JTAG bit-level operations
    # ------------------------------------------------------------------

    def shift_tms_tdi(self, tms: int, tdi: int) -> int:
        """Shift one TMS/TDI bit cycle and return TDO.

        Uses JLINK_JTAG_StoreGetRaw for efficient bit-level JTAG access.
        This queues one bit and immediately syncs to execute it.
        For batch operations, use _batch_shift() instead.
        """
        if not self._is_open or self._sdk is None:
            raise RuntimeError("Adapter not open")

        dll = self._sdk.dll

        # Pack 1 bit into byte arrays (MSB first within byte)
        tdi_arr = (ctypes.c_uint8 * 1)(tdi & 1)
        tms_arr = (ctypes.c_uint8 * 1)(tms & 1)
        tdo_arr = (ctypes.c_uint8 * 1)(0)

        result = dll.JLINK_JTAG_StoreGetRaw(tdi_arr, tdo_arr, tms_arr, 1)
        if result < 0:
            # Fallback: use pin-level API if StoreGetRaw fails
            if tms:
                dll.JLINK_SetTMS()
            else:
                dll.JLINK_ClrTMS()
            if tdi:
                dll.JLINK_SetTDI()
            else:
                dll.JLINK_ClrTDI()
            dll.JLINK_Clock(1)
            return 0  # Cannot read TDO with pin-level API

        # Sync to execute the queued operation
        dll.JLINK_JTAG_SyncBits()

        return tdo_arr[0] & 1

    def _batch_shift(self, tdi_bits: list[int], tms_bits: list[int]) -> list[int]:
        """Efficiently shift multiple TMS/TDI bits using batch JTAG API.

        Uses JLINK_JTAG_StoreGetRaw to queue bits and JLINK_JTAG_SyncBits
        to execute them. This is much faster than bit-by-bit pin control.

        Args:
            tdi_bits: List of TDI bit values.
            tms_bits: List of TMS bit values.

        Returns:
            List of TDO bit values.
        """
        if not self._is_open or self._sdk is None:
            raise RuntimeError("Adapter not open")

        dll = self._sdk.dll
        num_bits = len(tdi_bits)
        if num_bits == 0:
            return []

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

        result = dll.JLINK_JTAG_StoreGetRaw(tdi_arr, tdo_arr, tms_arr, num_bits)
        if result < 0:
            raise RuntimeError(f"JLINK_JTAG_StoreGetRaw failed: {result}")

        # Sync to execute
        sync_result = dll.JLINK_JTAG_SyncBits()
        if sync_result < 0:
            raise RuntimeError(f"JLINK_JTAG_SyncBits failed: {sync_result}")

        # Unpack TDO bits
        tdo_bits = []
        for i in range(num_bits):
            byte_idx = i // 8
            bit_idx = 7 - (i % 8)
            tdo_bits.append((tdo_arr[byte_idx] >> bit_idx) & 1)

        return tdo_bits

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
            tms_bits[-1] = 1  # Set TMS=1 on last bit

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
