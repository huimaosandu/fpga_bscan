"""
JTAG Chain Management - Multi-device chain support.

Handles JTAG chains with multiple devices, managing
instruction registers and data registers across the chain.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from ..bsdl.model import BSDLModel

logger = logging.getLogger(__name__)


# Known Xilinx IDCODE mappings
XILINX_IDCODE_MAP = {
    0x03727093: "XC7Z020 (PL TAP)",
    0x03731093: "XC7Z010 (PL TAP)",
    0x0373C093: "XC7Z015 (PL TAP)",
    0x03739093: "XC7Z030 (PL TAP)",
    0x03738093: "XC7Z045 (PL TAP)",
    0x03735093: "XC7Z100 (PL TAP)",
    0x4BA00477: "ARM DAP (PS TAP)",
    0x23727093: "XC7Z020 (PL TAP, rev=2)",
    0x13727093: "XC7Z020 (PL TAP, rev=1)",
}

# Known ARM DAP TAP info for Zynq
ZYNQ_PS_TAP = {
    "ir_length": 4,
    "idcode_instruction": 0b1110,  # IDCODE for ARM DAP
    "bypass_instruction": 0b1111,  # BYPASS for ARM DAP
}


def decode_idcode(idcode: int) -> dict:
    """Decode an IEEE 1149.1 IDCODE value.

    IDCODE format (32 bits, MSB first):
    - Bit 0: Always 1 (required by IEEE 1149.1)
    - Bits 1-11: Manufacturer ID (11 bits)
    - Bits 12-27: Part number (16 bits)
    - Bits 28-31: Version (4 bits)
    """
    if idcode == 0 or idcode == 0xFFFFFFFF:
        return {"valid": False, "raw": idcode}

    version = (idcode >> 28) & 0xF
    part_number = (idcode >> 12) & 0xFFFF
    manufacturer = (idcode >> 1) & 0x7FF
    lsb = idcode & 1

    # Decode manufacturer using JEDEC standard
    # Manufacturer ID is compressed JEDEC code
    manufacturer_name = _decode_jedec_manufacturer(manufacturer)

    device_name = XILINX_IDCODE_MAP.get(idcode, f"Unknown (0x{idcode:08X})")

    return {
        "valid": lsb == 1,
        "raw": idcode,
        "version": version,
        "part_number": part_number,
        "manufacturer_id": manufacturer,
        "manufacturer_name": manufacturer_name,
        "device_name": device_name,
    }


def _decode_jedec_manufacturer(mfr_id: int) -> str:
    """Decode JEDEC manufacturer ID to name."""
    # Xilinx manufacturer ID is 0x049 (73 decimal)
    if mfr_id == 0x049:
        return "Xilinx"
    # ARM manufacturer ID
    elif mfr_id == 0x23B:
        return "ARM"
    # Altera/Intel
    elif mfr_id == 0x06E:
        return "Altera/Intel"
    # Lattice
    elif mfr_id == 0x043:
        return "Lattice"
    else:
        return f"Unknown (0x{mfr_id:03X})"


@dataclass
class ChainDevice:
    """A device in the JTAG chain."""
    idcode: int
    ir_length: int = 6  # Default Xilinx PL TAP IR length
    bsdl_model: Optional[BSDLModel] = None
    device_name: str = ""
    device_info: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.device_name:
            info = decode_idcode(self.idcode)
            self.device_info = info
            self.device_name = info.get("device_name", f"Unknown (0x{self.idcode:08X})")

        # Set IR length based on known devices
        if self.idcode in (0x4BA00477,):
            # ARM DAP TAP
            self.ir_length = 4
        else:
            # Xilinx PL TAP default
            self.ir_length = 6


class JTAGChain:
    """JTAG chain containing one or more devices.

    Manages the chain topology and provides methods for
    calculating total IR/DR shift lengths.
    """

    def __init__(self):
        self.devices: list[ChainDevice] = []

    @property
    def total_ir_length(self) -> int:
        """Total instruction register length across all devices."""
        return sum(d.ir_length for d in self.devices)

    @property
    def device_count(self) -> int:
        return len(self.devices)

    def add_device(self, device: ChainDevice) -> None:
        """Add a device to the chain."""
        self.devices.append(device)
        logger.debug(f"Added device: {device.device_name} (IDCODE=0x{device.idcode:08X})")

    def add_device_from_idcode(self, idcode: int) -> ChainDevice:
        """Add a device to the chain from its IDCODE."""
        device = ChainDevice(idcode=idcode)
        self.add_device(device)
        return device

    def load_bsdl(self, device_index: int, bsdl_model: BSDLModel) -> None:
        """Load BSDL model for a device in the chain."""
        self.devices[device_index].bsdl_model = bsdl_model
        logger.info(f"Loaded BSDL model for device {device_index}: {bsdl_model.entity_name}")

    def get_device(self, index: int) -> ChainDevice:
        """Get device by index."""
        return self.devices[index]

    def find_device_by_idcode(self, idcode: int) -> Optional[ChainDevice]:
        """Find a device by its IDCODE."""
        for d in self.devices:
            if d.idcode == idcode:
                return d
        return None

    def __repr__(self) -> str:
        devices = ", ".join(d.device_name for d in self.devices)
        return f"JTAGChain([{devices}])"
