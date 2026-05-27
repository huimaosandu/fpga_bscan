"""
SAMPLE Operation - Captures current pin states via boundary scan.

The SAMPLE instruction captures the current state of device pins
into the boundary scan register without affecting device operation.
This is a non-intrusive read operation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from ..core.jtag import JTAGEngine
from ..bsdl.model import BSDLModel

logger = logging.getLogger(__name__)


@dataclass
class SampleResult:
    """Result of a SAMPLE operation."""
    bsr_bits: list[int] = field(default_factory=list)
    pin_states: list[dict] = field(default_factory=list)
    device_name: str = ""
    boundary_length: int = 0

    def get_pin_state(self, port_name: str) -> Optional[dict]:
        """Get the state of a specific pin by port name."""
        for ps in self.pin_states:
            if ps["port_name"] == port_name:
                return ps
        return None

    def get_input_pins(self) -> list[dict]:
        """Get all input pin states."""
        return [ps for ps in self.pin_states if ps["function"] == "input"]

    def get_output_pins(self) -> list[dict]:
        """Get all output pin states."""
        return [ps for ps in self.pin_states if ps["function"] in ("output2", "output3")]

    def get_highz_pins(self) -> list[dict]:
        """Get pins that are currently high-Z (output disabled)."""
        return [
            ps for ps in self.pin_states
            if ps.get("output_enabled", True) is False
        ]

    def summary(self) -> str:
        """Generate a summary of the SAMPLE result."""
        lines = [
            f"SAMPLE Result for {self.device_name}",
            f"Boundary Length: {self.boundary_length}",
            f"Total I/O Cells: {len(self.pin_states)}",
            f"Input Pins: {len(self.get_input_pins())}",
            f"Output Pins: {len(self.get_output_pins())}",
            f"High-Z Pins: {len(self.get_highz_pins())}",
            "",
            "Pin States:",
        ]

        for ps in self.pin_states:
            pin = ps.get("pin", ps["port_name"])
            func = ps["function"]
            val = ps.get("bit_value", "?")

            if func == "input":
                lines.append(f"  {pin:20s} [{func:8s}] = {val}")
            elif func in ("output2", "output3"):
                enabled = ps.get("output_enabled", True)
                state = "DRIVE" if enabled else "HIGH-Z"
                lines.append(f"  {pin:20s} [{func:8s}] = {val} ({state})")
            elif func in ("control", "controlr"):
                lines.append(f"  {pin:20s} [{func:8s}] = {val}")

        return "\n".join(lines)


class SampleOperation:
    """Performs SAMPLE boundary scan operation.

    The SAMPLE instruction (IEEE 1149.1) captures the current
    state of all device pins into the boundary scan register
    without affecting the device's normal operation.
    """

    def __init__(self, engine: JTAGEngine):
        self._engine = engine

    def execute(self, device_index: int = 0) -> SampleResult:
        """Execute SAMPLE operation.

        Args:
            device_index: Index of target device in JTAG chain.

        Returns:
            SampleResult with captured pin states.
        """
        if self._engine.chain is None:
            self._engine.detect_chain()

        device = self._engine.chain.devices[device_index]
        bsdl = device.bsdl_model

        if bsdl is None:
            raise ValueError(
                f"No BSDL model loaded for device {device_index}. "
                f"Load a BSDL file before performing SAMPLE."
            )

        logger.info(f"Executing SAMPLE on device {device_index}...")

        # Perform SAMPLE via JTAG engine
        bsr_bits = self._engine.sample(device_index)

        # Decode BSR bits using BSDL model
        pin_states = bsdl.decode_bsr(bsr_bits)

        result = SampleResult(
            bsr_bits=bsr_bits,
            pin_states=pin_states,
            device_name=bsdl.entity_name,
            boundary_length=bsdl.boundary_length,
        )

        logger.info(f"SAMPLE complete: {len(pin_states)} pin states captured.")
        return result

    def execute_and_print(self, device_index: int = 0) -> SampleResult:
        """Execute SAMPLE and print results.

        Args:
            device_index: Index of target device in JTAG chain.

        Returns:
            SampleResult with captured pin states.
        """
        result = self.execute(device_index)
        print(result.summary())
        return result
