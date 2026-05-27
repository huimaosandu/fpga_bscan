"""
IDCODE Read Operation - Reads JTAG device identification codes.

Supports both single-TAP and dual-TAP (Zynq) configurations.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from ..core.jtag import JTAGEngine
from ..core.chain import decode_idcode, XILINX_IDCODE_MAP

logger = logging.getLogger(__name__)


@dataclass
class IDCodeResult:
    """Result of IDCODE read operation."""
    idcode: int
    version: int = 0
    part_number: int = 0
    manufacturer_id: int = 0
    manufacturer_name: str = ""
    device_name: str = ""
    valid: bool = False

    @classmethod
    def from_idcode(cls, idcode: int) -> IDCodeResult:
        """Create IDCodeResult from raw IDCODE value."""
        info = decode_idcode(idcode)
        return cls(
            idcode=idcode,
            version=info.get("version", 0),
            part_number=info.get("part_number", 0),
            manufacturer_id=info.get("manufacturer_id", 0),
            manufacturer_name=info.get("manufacturer_name", ""),
            device_name=info.get("device_name", ""),
            valid=info.get("valid", False),
        )

    def __str__(self) -> str:
        return (
            f"IDCODE: 0x{self.idcode:08X} | "
            f"Device: {self.device_name} | "
            f"Manufacturer: {self.manufacturer_name} (0x{self.manufacturer_id:03X}) | "
            f"Version: {self.version}"
        )


@dataclass
class DualTAPIDCodeResult:
    """Result of dual-TAP IDCODE read (for Xilinx Zynq)."""
    ps_idcode: Optional[IDCodeResult] = None  # ARM DAP (PS) TAP
    pl_idcode: Optional[IDCodeResult] = None  # FPGA (PL) TAP

    def __str__(self) -> str:
        ps_str = str(self.ps_idcode) if self.ps_idcode else "PS: N/A"
        pl_str = str(self.pl_idcode) if self.pl_idcode else "PL: N/A"
        return f"{ps_str}\n{pl_str}"


class IDCodeReader:
    """Reads IDCODEs from JTAG devices in the chain.

    Supports:
    - Single-chain detection (auto-detect all devices)
    - Dual-TAP reading (for Xilinx Zynq devices)
    """

    def __init__(self, engine: JTAGEngine):
        self._engine = engine

    def read_chain(self, max_devices: int = 16) -> list[IDCodeResult]:
        """Read IDCODEs from all devices in the JTAG chain.

        Args:
            max_devices: Maximum number of devices to detect.

        Returns:
            List of IDCodeResult for each detected device.
        """
        chain = self._engine.detect_chain(max_devices)
        results = []
        for device in chain.devices:
            result = IDCodeResult.from_idcode(device.idcode)
            results.append(result)
            logger.info(f"  {result}")
        return results

    def read_dual_tap(self) -> DualTAPIDCodeResult:
        """Read IDCODEs from a dual-TAP Xilinx Zynq device.

        The XC7Z020 has two TAP controllers:
        1. PS TAP (ARM DAP): IR=4 bits, always in JTAG chain
        2. PL TAP (FPGA fabric): IR=6 bits

        Returns:
            DualTAPIDCodeResult with both TAP IDCODEs.
        """
        idcodes = self._engine.read_idcode_dual_tap()

        ps_result = IDCodeResult.from_idcode(idcodes["ps_idcode"])
        pl_result = IDCodeResult.from_idcode(idcodes["pl_idcode"])

        result = DualTAPIDCodeResult(
            ps_idcode=ps_result,
            pl_idcode=pl_result,
        )

        logger.info(f"Dual-TAP IDCODE read:\n{result}")
        return result

    def verify_idcode(self, expected_idcode: int, device_index: int = 0) -> bool:
        """Verify that a device's IDCODE matches the expected value.

        Args:
            expected_idcode: Expected IDCODE value.
            device_index: Device index in chain.

        Returns:
            True if IDCODE matches.
        """
        results = self.read_chain()
        if device_index >= len(results):
            logger.error(f"Device index {device_index} out of range")
            return False

        actual = results[device_index].idcode
        # Mask out version bits (upper 4 bits) for comparison
        masked_actual = actual & 0x0FFFFFFF
        masked_expected = expected_idcode & 0x0FFFFFFF

        match = masked_actual == masked_expected
        if match:
            logger.info(f"IDCODE verified: 0x{actual:08X} matches expected 0x{expected_idcode:08X}")
        else:
            logger.warning(
                f"IDCODE mismatch: 0x{actual:08X} != 0x{expected_idcode:08X}"
            )
        return match
