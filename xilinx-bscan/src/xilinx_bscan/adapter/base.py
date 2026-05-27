"""
JTAG Adapter Base Interface.

Abstract base class that all JTAG adapter drivers must implement.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional


class JTAGAdapter(ABC):
    """Abstract JTAG adapter interface.

    All JTAG adapter implementations (FTDI, J-Link, etc.) must
    implement this interface.
    """

    @abstractmethod
    def open(self) -> None:
        """Open connection to the JTAG adapter."""
        ...

    @abstractmethod
    def close(self) -> None:
        """Close connection to the JTAG adapter."""
        ...

    @abstractmethod
    def shift_tms_tdi(self, tms: int, tdi: int) -> int:
        """Shift one TMS/TDI bit cycle and return TDO.

        Args:
            tms: TMS bit value (0 or 1).
            tdi: TDI bit value (0 or 1).

        Returns:
            TDO bit value (0 or 1).
        """
        ...

    @abstractmethod
    def shift_tdi_bytes(self, tdi_data: bytes, tms_exit: bool = False) -> bytes:
        """Shift multiple TDI bytes efficiently.

        Args:
            tdi_data: TDI data bytes to shift.
            tms_exit: If True, set TMS=1 on the last bit.

        Returns:
            TDO data bytes shifted out.
        """
        ...

    @abstractmethod
    def set_frequency(self, freq_hz: int) -> None:
        """Set the JTAG clock frequency.

        Args:
            freq_hz: Frequency in Hz.
        """
        ...

    @abstractmethod
    def get_serial_number(self) -> Optional[str]:
        """Get the adapter serial number.

        Returns:
            Serial number string or None if not available.
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        """Adapter name for display."""
        ...

    @property
    @abstractmethod
    def is_open(self) -> bool:
        """Whether the adapter is currently open."""
        ...
