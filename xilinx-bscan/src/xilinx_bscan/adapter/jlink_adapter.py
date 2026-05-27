"""
J-Link JTAG Adapter - Using pylink-square or ctypes with JLink_x64.dll.

Supports Segger J-Link debug probes for JTAG communication.
"""

from __future__ import annotations

import logging
from typing import Optional

from .base import JTAGAdapter

logger = logging.getLogger(__name__)


class JLinkAdapter(JTAGAdapter):
    """J-Link JTAG adapter using pylink-square library.

    Uses the Segger J-Link SDK (JLink_x64.dll) via pylink-square
    Python bindings.

    Requirements:
    - Segger J-Link software installed
    - JLink_x64.dll in system PATH or specified via JLINK_PATH
    - pylink-square Python package
    """

    def __init__(self, serial_no: Optional[str] = None, ip_addr: Optional[str] = None):
        """Initialize J-Link adapter.

        Args:
            serial_no: J-Link serial number (for USB connection).
            ip_addr: J-Link IP address (for Ethernet connection).
        """
        self._serial_no = serial_no
        self._ip_addr = ip_addr
        self._jlink = None
        self._is_open = False
        self._frequency = 1_000_000  # Default 1 MHz

    @property
    def name(self) -> str:
        if self._serial_no:
            return f"J-Link (S/N: {self._serial_no})"
        elif self._ip_addr:
            return f"J-Link (IP: {self._ip_addr})"
        return "J-Link"

    @property
    def is_open(self) -> bool:
        return self._is_open

    def open(self) -> None:
        """Open J-Link connection and configure for JTAG."""
        try:
            import pylink
        except ImportError:
            raise ImportError(
                "pylink-square is not installed. Install with: pip install pylink-square\n"
                "Also ensure Segger J-Link software is installed."
            )

        self._jlink = pylink.JLink()

        if self._ip_addr:
            self._jlink.connect(self._ip_addr)
        else:
            self._jlink.open(serial_no=self._serial_no)

        # Configure JTAG interface
        self._jlink.set_tif(pylink.enums.JLinkInterfaces.JTAG)

        # Connect to target (auto-detect)
        self._jlink.connect("Cortex-A9")  # Zynq PS core

        # Set JTAG frequency
        self._jlink.set_speed(self._frequency // 1000)  # J-Link uses kHz

        self._is_open = True
        logger.info(f"J-Link adapter opened: {self.name}")

    def close(self) -> None:
        """Close J-Link connection."""
        if self._jlink is not None:
            self._jlink.close()
            self._jlink = None
        self._is_open = False
        logger.info("J-Link adapter closed.")

    def shift_tms_tdi(self, tms: int, tdi: int) -> int:
        """Shift one TMS/TDI bit using J-Link low-level JTAG API."""
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        # Use J-Link JTAG raw functions
        # JLINK_JTAG_StoreRaw allocates raw JTAG data
        # JLINK_JTAG_Send sends it

        # For single-bit operation, use JTAG clock function
        if tms:
            self._jlink.jtag_set_tms()
        else:
            self._jlink.jtag_clr_tms()

        if tdi:
            self._jlink.jtag_set_tdi()
        else:
            self._jlink.jtag_clr_tdi()

        self._jlink.jtag_clock(1)

        # Read TDO
        tdo = self._jlink.jtag_get_tdo()

        return 1 if tdo else 0

    def shift_tdi_bytes(self, tdi_data: bytes, tms_exit: bool = False) -> bytes:
        """Shift multiple TDI bytes using J-Link block transfer."""
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        # For block transfers, use J-Link's JTAG communicate functions
        # This is a simplified implementation
        tdo_result = bytearray()
        for byte in tdi_data:
            for i in range(8):
                tdi_bit = (byte >> (7 - i)) & 1
                tdo_bit = self.shift_tms_tdi(0, tdi_bit)
                tdo_result_byte = tdo_result[-1] if tdo_result else 0
                # Accumulate bits

        # Simplified: use bit-by-bit for now
        tdo_bits = []
        for byte in tdi_data:
            for i in range(8):
                tdi_bit = (byte >> (7 - i)) & 1
                tdo_bit = self.shift_tms_tdi(0, tdi_bit)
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
            self._jlink.set_speed(freq_hz // 1000)  # J-Link uses kHz

    def get_serial_number(self) -> Optional[str]:
        """Get J-Link serial number."""
        if self._jlink is not None:
            return str(self._jlink.serial_number)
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
                info = jlink.connected_emulators()[i]
                result.append({
                    "serial": str(info.SerialNumber),
                    "product": info.acProduct,
                    "nickname": info.acNickname,
                })
            return result
        except Exception as e:
            logger.warning(f"Cannot list J-Link devices: {e}")
            return []
