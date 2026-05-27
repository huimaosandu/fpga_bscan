"""
FTDI JTAG Adapter - Using pyftdi (libusb-based, no DLL required).

Supports FTDI FT2232H, FT4232H, FT232H etc. for JTAG communication.
Uses MPSSE (Multi-Protocol Synchronous Serial Engine) mode.
"""

from __future__ import annotations

import logging
from typing import Optional

from .base import JTAGAdapter

logger = logging.getLogger(__name__)

# FTDI JTAG pin mapping (using MPSSE on channel A of FT2232H/FT4232H)
# AD0 (TCK) = Pin 0 (Clock)
# AD1 (TDI) = Pin 1 (Data Out)
# AD2 (TDO) = Pin 2 (Data In)
# AD3 (TMS) = Pin 3 (Chip Select)

TCK_PIN = 0x01  # AD0
TDI_PIN = 0x02  # AD1
TDO_PIN = 0x04  # AD2
TMS_PIN = 0x08  # AD3

JTAG_OUTPUT_PINS = TCK_PIN | TDI_PIN | TMS_PIN


class FTDIAdapter(JTAGAdapter):
    """FTDI-based JTAG adapter using pyftdi.

    Uses the pyftdi library which communicates via libusb,
    so NO ftd2xx.dll is required.

    Supports: FT2232H, FT4232H, FT232H, etc.
    """

    def __init__(self, url: str = "ftdi://ftdi:2232/1"):
        """Initialize FTDI adapter.

        Args:
            url: FTDI device URL (e.g., "ftdi://ftdi:2232/1").
                 Use "ftdi://ftdi:4232/1" for FT4232H.
                 Use "ftdi://ftdi:232h/1" for FT232H.
        """
        self._url = url
        self._ftdi = None
        self._is_open = False
        self._frequency = 1_000_000  # Default 1 MHz

    @property
    def name(self) -> str:
        return f"FTDI ({self._url})"

    @property
    def is_open(self) -> bool:
        return self._is_open

    def open(self) -> None:
        """Open FTDI device and configure for MPSSE JTAG mode."""
        try:
            from pyftdi.ftdi import Ftdi
        except ImportError:
            raise ImportError(
                "pyftdi is not installed. Install with: pip install pyftdi\n"
                "Also ensure libusb is installed on your system."
            )

        self._ftdi = Ftdi()
        self._ftdi.open_from_url(self._url)

        # Configure for MPSSE mode
        self._ftdi.set_bitmode(0, Ftdi.BitMode.MPSSE)

        # Set initial pin states
        self._ftdi.write_data(bytes([
            0x80,  # Set low byte data bits
            0x00,  # Initial data: all low
            JTAG_OUTPUT_PINS,  # Direction: output pins
        ]))

        # Set clock frequency
        self._apply_frequency()

        # Disable loopback
        self._ftdi.write_data(bytes([0x85]))

        self._is_open = True
        logger.info(f"FTDI adapter opened: {self._url}")

    def close(self) -> None:
        """Close FTDI device."""
        if self._ftdi is not None:
            self._ftdi.set_bitmode(0, self._ftdi.BitMode.RESET)
            self._ftdi.close()
            self._ftdi = None
        self._is_open = False
        logger.info("FTDI adapter closed.")

    def shift_tms_tdi(self, tms: int, tdi: int) -> int:
        """Shift one TMS/TDI bit cycle using MPSSE.

        This is slow for bit-by-bit operation but provides full control.
        For bulk operations, use shift_tdi_bytes() instead.
        """
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        # Use MPSSE clock data bits out on -ve edge, in on +ve edge
        # Clock Data Bits Out on -ve clock edge, Bits In on +ve edge
        # Command: 0x22 (clock bits MSB, read TDO)
        # We use GPIO for TMS, so this is a two-step process

        # Set TMS value via GPIO
        data = 0
        if tms:
            data |= TMS_PIN
        if tdi:
            data |= TDI_PIN

        # Set data and direction
        self._ftdi.write_data(bytes([
            0x80,  # Set low byte
            data,  # Data value
            JTAG_OUTPUT_PINS,  # Direction
        ]))

        # Clock one bit
        self._ftdi.write_data(bytes([
            0x22,  # Clock data bits out on -ve, in on +ve (MSB first)
            0x00,  # 1 bit (length - 1 = 0)
            tdi & 0xFF,  # Data byte
        ]))

        # Read TDO
        result = self._ftdi.read_data(1)
        tdo = (result[0] >> 0) & 1 if len(result) > 0 else 0

        return tdo

    def shift_tdi_bytes(self, tdi_data: bytes, tms_exit: bool = False) -> bytes:
        """Shift multiple TDI bytes using MPSSE block transfer.

        This is much faster than bit-by-bit shifting.
        TMS is held at 0 during the transfer, then set to 1 on
        the last bit if tms_exit is True.
        """
        if not self._is_open:
            raise RuntimeError("Adapter not open")

        tdo_result = bytearray()

        if len(tdi_data) == 0:
            return bytes(tdo_result)

        # Shift bytes in bulk (TMS=0)
        if len(tdi_data) > 1 or (len(tdi_data) == 1 and not tms_exit):
            chunk_size = min(len(tdi_data), 65536)
            for offset in range(0, len(tdi_data), chunk_size):
                chunk = tdi_data[offset:offset + chunk_size]
                n = len(chunk)

                if n == 1 and tms_exit and offset + n == len(tdi_data):
                    break  # Handle last byte with TMS exit below

                # MPSSE: Clock Data Bytes Out on -ve edge, In on +ve edge
                cmd = bytes([
                    0x24,  # Clock bytes out on -ve, in on +ve (MSB first)
                    (n - 1) & 0xFF,
                    ((n - 1) >> 8) & 0xFF,
                ]) + chunk
                self._ftdi.write_data(cmd)

                # Read TDO data
                tdo_chunk = self._ftdi.read_data(n)
                tdo_result.extend(tdo_chunk)

        # Handle last byte with TMS exit if needed
        if tms_exit and len(tdi_data) > 0:
            last_byte = tdi_data[-1]
            # Use clock data byte with TMS=1 on last bit
            cmd = bytes([
                0x36,  # Clock data bits out on -ve, in on +ve, TMS=1 on last
                0x07,  # 8 bits - 1 = 7
                last_byte,
            ])
            self._ftdi.write_data(cmd)
            tdo_last = self._ftdi.read_data(1)
            tdo_result.extend(tdo_last)

        return bytes(tdo_result)

    def set_frequency(self, freq_hz: int) -> None:
        """Set JTAG clock frequency."""
        self._frequency = freq_hz
        if self._is_open:
            self._apply_frequency()

    def _apply_frequency(self) -> None:
        """Apply the frequency setting to the FTDI device."""
        if self._ftdi is not None:
            self._ftdi.set_frequency(self._frequency)

    def get_serial_number(self) -> Optional[str]:
        """Get FTDI device serial number."""
        if self._ftdi is not None:
            return self._ftdi.get_serial_number()
        return None

    @staticmethod
    def list_devices() -> list[dict]:
        """List available FTDI devices.

        Returns:
            List of device info dicts with 'url', 'description', 'serial'.
        """
        try:
            from pyftdi.ftdi import Ftdi
            devices = Ftdi.list_devices()
            result = []
            for dev in devices:
                result.append({
                    "url": f"ftdi://{dev[0]:04x}:{dev[1]:04x}/{dev[2] or 1}",
                    "description": f"{dev[0]:04x}:{dev[1]:04x}",
                    "serial": dev[2] or "",
                })
            return result
        except ImportError:
            logger.warning("pyftdi not installed, cannot list devices.")
            return []
