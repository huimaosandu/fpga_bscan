"""
FTDI JTAG Adapter - Using ftd2xx DLL (Windows only, optional).

This adapter uses the FTDI ftd2xx.dll directly via the ftd2xx Python package.
It is an alternative to the pyftdi-based FTDIAdapter.

WHY YOU MIGHT NEED ftd2xx.dll:
- You are using a FTDI-based JTAG adapter (FT2232H, FT4232H, FT232H, etc.)
- The ftd2xx.dll is FTDI's official proprietary driver library
- Some FTDI devices work better with the official driver vs libusb

WHY YOU MIGHT NOT NEED IT:
- If using pyftdi (libusb-based), no DLL is needed
- If using J-Link, you need JLink_x64.dll instead
- pyftdi is cross-platform; ftd2xx.dll is Windows-only

CONCLUSION: ftd2xx.dll is OPTIONAL. The pyftdi-based FTDIAdapter is the
recommended default and does not require any DLL.
"""

from __future__ import annotations

import logging
from typing import Optional

from .base import JTAGAdapter

logger = logging.getLogger(__name__)

# FTDI JTAG pin assignments
TCK_PIN = 0x01
TDI_PIN = 0x02
TDO_PIN = 0x04
TMS_PIN = 0x08
JTAG_OUTPUT_PINS = TCK_PIN | TDI_PIN | TMS_PIN

# FTD2XX bit mode for MPSSE
BITMODE_MPSSE = 0x02
BITMODE_RESET = 0x00


class FTD2XXAdapter(JTAGAdapter):
    """FTDI JTAG adapter using ftd2xx.dll (Windows only).

    This is an OPTIONAL adapter for users who prefer to use the
    official FTDI ftd2xx.dll driver instead of pyftdi.

    Requirements:
    - ftd2xx.dll (from FTDI driver installation)
    - ftd2xx Python package: pip install ftd2xx
    - Windows operating system
    """

    def __init__(self, device_index: int = 0, serial_no: Optional[str] = None):
        """Initialize ftd2xx adapter.

        Args:
            device_index: FTDI device index (0-based).
            serial_no: FTDI device serial number (alternative to index).
        """
        self._device_index = device_index
        self._serial_no = serial_no
        self._ft = None
        self._is_open = False
        self._frequency = 1_000_000

    @property
    def name(self) -> str:
        return f"FTD2XX (idx={self._device_index})"

    @property
    def is_open(self) -> bool:
        return self._is_open

    def open(self) -> None:
        """Open FTDI device using ftd2xx DLL."""
        try:
            import ftd2xx as ftd
        except ImportError:
            raise ImportError(
                "ftd2xx package is not installed.\n"
                "Install with: pip install ftd2xx\n"
                "Also ensure ftd2xx.dll is in your system PATH.\n\n"
                "ALTERNATIVE: Use the pyftdi-based FTDIAdapter instead, "
                "which does NOT require ftd2xx.dll:\n"
                "  from xilinx_bscan.adapter import FTDIAdapter"
            )

        # Open device by serial number or index
        if self._serial_no:
            self._ft = ftd.openEx(self._serial_no.encode())
        else:
            self._ft = ftd.open(self._device_index)

        # Reset device
        self._ft.resetDevice()

        # Set MPSSE mode
        self._ft.setBitMode(0, BITMODE_MPSSE)

        # Set timeout
        self._ft.setTimeouts(1000, 1000)

        # Set latency timer
        self._ft.setLatencyTimer(2)

        # Purge buffers
        self._ft.purge(ftd.defines.PURGE_RX | ftd.defines.PURGE_TX)

        # Set initial GPIO state
        self._ft.write(bytes([
            0x80,  # Set low byte data bits
            0x00,  # Initial data
            JTAG_OUTPUT_PINS,  # Direction
        ]))

        # Disable loopback
        self._ft.write(bytes([0x85]))

        # Set clock frequency
        self._apply_frequency()

        self._is_open = True
        logger.info(f"FTD2XX adapter opened: {self.name}")

    def close(self) -> None:
        """Close FTDI device."""
        if self._ft is not None:
            self._ft.setBitMode(0, BITMODE_RESET)
            self._ft.close()
            self._ft = None
        self._is_open = False
        logger.info("FTD2XX adapter closed.")

    def shift_tms_tdi(self, tms: int, tdi: int) -> int:
        """Shift one TMS/TDI bit cycle."""
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        # Set TMS and TDI via GPIO
        data = 0
        if tms:
            data |= TMS_PIN
        if tdi:
            data |= TDI_PIN

        self._ft.write(bytes([
            0x80,  # Set low byte
            data,
            JTAG_OUTPUT_PINS,
        ]))

        # Clock one bit with read
        self._ft.write(bytes([
            0x22,  # Clock bits MSB, read
            0x00,  # 1 bit
            tdi & 0xFF,
        ]))

        # Read TDO
        result = self._ft.read(1)
        tdo = (result[0] >> 0) & 1 if len(result) > 0 else 0

        return tdo

    def shift_tdi_bytes(self, tdi_data: bytes, tms_exit: bool = False) -> bytes:
        """Shift multiple TDI bytes."""
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        tdo_result = bytearray()
        n = len(tdi_data)

        if n > 0:
            if n > 1 or not tms_exit:
                # Bulk transfer
                cmd = bytes([
                    0x24,  # Clock bytes out on -ve, in on +ve
                    (n - 1) & 0xFF,
                    ((n - 1) >> 8) & 0xFF,
                ]) + tdi_data
                self._ft.write(cmd)
                tdo_result.extend(self._ft.read(n))

            if tms_exit:
                # Last byte with TMS=1
                last_byte = tdi_data[-1]
                cmd = bytes([
                    0x36,  # Clock bits with TMS=1 on last
                    0x07,  # 8 bits
                    last_byte,
                ])
                self._ft.write(cmd)
                tdo_result.extend(self._ft.read(1))

        return bytes(tdo_result)

    def set_frequency(self, freq_hz: int) -> None:
        """Set JTAG clock frequency."""
        self._frequency = freq_hz
        if self._is_open:
            self._apply_frequency()

    def _apply_frequency(self) -> None:
        """Apply frequency using FTDI divisor."""
        if self._ft is not None:
            # For FT2232H: base clock = 60 MHz for high-speed, 12 MHz for full-speed
            # Divisor value = (base_clock / (2 * freq)) - 1
            # Using 60 MHz base
            base_clock = 60_000_000
            divisor = int(base_clock / (2 * self._frequency)) - 1
            divisor = max(0, min(divisor, 0xFFFF))

            # Set clock divisor command
            self._ft.write(bytes([
                0x86,  # Set clock divisor
                divisor & 0xFF,
                (divisor >> 8) & 0xFF,
            ]))

    def get_serial_number(self) -> Optional[str]:
        """Get FTDI device serial number."""
        if self._ft is not None:
            try:
                info = self._ft.getDeviceInfo()
                return info.get("serial", None)
            except Exception:
                pass
        return self._serial_no

    @staticmethod
    def list_devices() -> list[dict]:
        """List available FTDI devices using ftd2xx."""
        try:
            import ftd2xx as ftd
            count = ftd.createDeviceInfoList()
            result = []
            for i in range(count):
                info = ftd.getDeviceInfoDetail(i)
                result.append({
                    "index": i,
                    "description": info.get("description", ""),
                    "serial": info.get("serial", ""),
                    "type": info.get("type", 0),
                })
            return result
        except ImportError:
            logger.warning("ftd2xx not installed, cannot list devices.")
            return []
