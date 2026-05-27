"""
EXTEST Operation - Drives and captures pin states via boundary scan.

The EXTEST instruction allows external testing of the board-level
interconnects by driving output pins and capturing input pin values.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from ..core.jtag import JTAGEngine
from ..bsdl.model import BSDLModel

logger = logging.getLogger(__name__)


@dataclass
class ExtestResult:
    """Result of an EXTEST operation."""
    bsr_bits_in: list[int] = field(default_factory=list)   # BSR data shifted in
    bsr_bits_out: list[int] = field(default_factory=list)   # BSR data captured out
    pin_states: list[dict] = field(default_factory=list)
    device_name: str = ""
    boundary_length: int = 0

    def get_pin_state(self, port_name: str) -> Optional[dict]:
        """Get the state of a specific pin by port name."""
        for ps in self.pin_states:
            if ps["port_name"] == port_name:
                return ps
        return None

    def summary(self) -> str:
        """Generate a summary of the EXTEST result."""
        lines = [
            f"EXTEST Result for {self.device_name}",
            f"Boundary Length: {self.boundary_length}",
            f"Total I/O Cells: {len(self.pin_states)}",
            "",
            "Pin States (after EXTEST):",
        ]

        for ps in self.pin_states:
            pin = ps.get("pin", ps["port_name"])
            func = ps["function"]
            val = ps.get("bit_value", "?")

            if func == "input":
                lines.append(f"  {pin:20s} [{func:8s}] captured = {val}")
            elif func in ("output2", "output3"):
                enabled = ps.get("output_enabled", True)
                state = "DRIVE" if enabled else "HIGH-Z"
                lines.append(f"  {pin:20s} [{func:8s}] driving = {val} ({state})")
            elif func in ("control", "controlr"):
                lines.append(f"  {pin:20s} [{func:8s}] = {val}")

        return "\n".join(lines)


class ExtestOperation:
    """Performs EXTEST boundary scan operation.

    The EXTEST instruction (IEEE 1149.1) enables external testing
    of the board-level interconnects and logic. It drives output
    pins according to the boundary scan register data and captures
    input pin values.

    WARNING: EXTEST can drive pins! Make sure the BSR data is
    configured correctly to avoid damaging the device or board.
    """

    def __init__(self, engine: JTAGEngine):
        self._engine = engine

    def execute(
        self,
        device_index: int = 0,
        bsr_data: Optional[list[int]] = None,
    ) -> ExtestResult:
        """Execute EXTEST operation.

        Args:
            device_index: Index of target device in JTAG chain.
            bsr_data: BSR data to shift in. If None, uses safe values
                      (all outputs high-Z, safe values from BSDL).

        Returns:
            ExtestResult with captured pin states.
        """
        if self._engine.chain is None:
            self._engine.detect_chain()

        device = self._engine.chain.devices[device_index]
        bsdl = device.bsdl_model

        if bsdl is None:
            raise ValueError(
                f"No BSDL model loaded for device {device_index}. "
                f"Load a BSDL file before performing EXTEST."
            )

        logger.info(f"Executing EXTEST on device {device_index}...")

        # First do a SAMPLE/PRELOAD to load safe values
        if bsr_data is None:
            logger.info("No BSR data provided, using safe values (all outputs high-Z).")
            bsr_data = JTAGEngine._build_safe_bsr(bsdl)

        # Perform EXTEST via JTAG engine
        captured_bits = self._engine.extest(device_index, bsr_data)

        # Decode captured BSR bits using BSDL model
        pin_states = bsdl.decode_bsr(captured_bits)

        result = ExtestResult(
            bsr_bits_in=bsr_data,
            bsr_bits_out=captured_bits,
            pin_states=pin_states,
            device_name=bsdl.entity_name,
            boundary_length=bsdl.boundary_length,
        )

        logger.info(f"EXTEST complete: {len(pin_states)} pin states captured.")
        return result

    def execute_with_pin_value(
        self,
        port_name: str,
        value: int,
        enable_output: bool = True,
        device_index: int = 0,
    ) -> ExtestResult:
        """Execute EXTEST with a specific pin driven to a value.

        Sets one pin to the specified value while keeping all other
        pins in safe state (inputs read, outputs high-Z).

        Args:
            port_name: Port name to drive (e.g., "IO_A20").
            value: Output value (0 or 1).
            enable_output: Whether to enable the output driver.
            device_index: Device index in chain.

        Returns:
            ExtestResult with captured pin states.
        """
        if self._engine.chain is None:
            self._engine.detect_chain()

        device = self._engine.chain.devices[device_index]
        bsdl = device.bsdl_model

        if bsdl is None:
            raise ValueError("No BSDL model loaded.")

        # Start with safe BSR values
        bsr_data = JTAGEngine._build_safe_bsr(bsdl)

        # Find the output cell for the specified port
        for cell in bsdl.boundary_cells:
            if cell.port_name == port_name:
                if cell.function in ("output2", "output3"):
                    # Set output value
                    bsr_data[cell.index] = value

                    # Enable output if requested
                    if cell.control_cell is not None and enable_output:
                        # Set control cell to enable output (opposite of disable value)
                        ctrl_cell = bsdl.boundary_cells[cell.control_cell]
                        if ctrl_cell.disable_value is not None:
                            bsr_data[cell.control_cell] = 1 - ctrl_cell.disable_value
                        else:
                            bsr_data[cell.control_cell] = 0

                    break
            elif cell.port_name == port_name and cell.function == "controlr":
                if enable_output:
                    if cell.disable_value is not None:
                        bsr_data[cell.index] = 1 - cell.disable_value
                    else:
                        bsr_data[cell.index] = 0

        return self.execute(device_index, bsr_data)

    def execute_all_highz(self, device_index: int = 0) -> ExtestResult:
        """Execute EXTEST with all outputs in high-Z state.

        This is the safest EXTEST mode - it only captures input
        pin values without driving any outputs.

        Args:
            device_index: Device index in chain.

        Returns:
            ExtestResult with captured input pin states.
        """
        return self.execute(device_index, bsr_data=None)
