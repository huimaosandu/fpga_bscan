"""JTAG Adapter Drivers"""

from .base import JTAGAdapter
from .ftdi_adapter import FTDIAdapter
from .jlink_adapter import JLinkAdapter

# Optional: ftd2xx-based adapter
try:
    from .ftd2xx_adapter import FTD2XXAdapter
except ImportError:
    FTD2XXAdapter = None

__all__ = ["JTAGAdapter", "FTDIAdapter", "JLinkAdapter", "FTD2XXAdapter"]
