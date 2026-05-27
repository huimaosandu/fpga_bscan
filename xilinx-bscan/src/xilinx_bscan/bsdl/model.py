"""
BSDL Data Model - Data structures for BSDL file contents.

Represents the parsed content of a BSDL (Boundary Scan Description
Language) file conforming to IEEE 1149.1.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class BoundaryCell:
    """A single boundary scan register cell.

    Represents one cell in the boundary scan register as defined
    in the BOUNDARY_REGISTER attribute.
    """
    index: int
    cell_type: str  # BC_1, BC_2, BC_4, etc.
    port_name: str  # Port name or '*' for internal
    function: str   # input, output2, output3, control, controlr, internal, etc.
    safe_value: Optional[int] = None  # Safe value for the cell
    control_cell: Optional[int] = None  # Index of controlling cell (for output3)
    disable_value: Optional[int] = None  # Value of control cell to disable output
    disable_result: Optional[str] = None  # Result when disabled: Z, X, etc.

    def __repr__(self) -> str:
        return (
            f"BoundaryCell({self.index}, {self.cell_type}, {self.port_name}, "
            f"{self.function}, safe={self.safe_value})"
        )


@dataclass
class PortInfo:
    """Port information from BSDL logical port description."""
    name: str
    direction: str  # in, out, inout, linkage
    port_type: str  # bit, bit_vector
    vector_range: Optional[tuple[int, int]] = None  # For bit_vector ports


@dataclass
class PinMapping:
    """Pin mapping from BSDL PIN_MAP attribute."""
    port_name: str
    pins: list[str]  # Physical pin names


@dataclass
class BSDLModel:
    """Complete BSDL model for a JTAG-compliant device.

    Contains all information parsed from a BSDL file needed for
    boundary scan operations.
    """
    entity_name: str = ""
    package_name: str = ""

    # Port information
    ports: list[PortInfo] = field(default_factory=list)

    # Pin mapping
    pin_mappings: list[PinMapping] = field(default_factory=list)

    # TAP information
    instruction_length: int = 0
    instructions: dict[str, str] = field(default_factory=dict)  # name -> opcode (binary string)

    # IDCODE
    idcode_register: str = ""  # Binary string from BSDL

    # USERCODE
    usercode_register: str = ""

    # Boundary scan register
    boundary_length: int = 0
    boundary_cells: list[BoundaryCell] = field(default_factory=list)

    # Compliance patterns
    compliance_patterns: str = ""

    # Register access mapping
    register_access: dict[str, str] = field(default_factory=dict)

    # TAP scan clock frequency
    tap_scan_clock: Optional[float] = None

    # Component conformance
    component_conformance: str = ""

    @property
    def idcode_opcode(self) -> int:
        """Get IDCODE instruction opcode as integer."""
        opcode_str = self.instructions.get("IDCODE", "")
        return int(opcode_str, 2) if opcode_str else 0

    @property
    def bypass_opcode(self) -> int:
        """Get BYPASS instruction opcode as integer."""
        opcode_str = self.instructions.get("BYPASS", "")
        return int(opcode_str, 2) if opcode_str else 0x3F  # Default all 1s

    @property
    def sample_opcode(self) -> int:
        """Get SAMPLE instruction opcode as integer."""
        opcode_str = self.instructions.get("SAMPLE", "")
        return int(opcode_str, 2) if opcode_str else 0

    @property
    def extest_opcode(self) -> int:
        """Get EXTEST instruction opcode as integer."""
        opcode_str = self.instructions.get("EXTEST", "")
        return int(opcode_str, 2) if opcode_str else 0

    @property
    def preload_opcode(self) -> int:
        """Get PRELOAD instruction opcode as integer."""
        opcode_str = self.instructions.get("PRELOAD", "")
        return int(opcode_str, 2) if opcode_str else 0

    @property
    def highz_opcode(self) -> int:
        """Get HIGHZ instruction opcode as integer."""
        opcode_str = self.instructions.get("HIGHZ", "")
        return int(opcode_str, 2) if opcode_str else 0

    def get_expected_idcode(self) -> Optional[int]:
        """Calculate expected IDCODE from BSDL definition.

        Returns the IDCODE with X bits replaced by 0.
        """
        if not self.idcode_register:
            return None
        # Replace X with 0
        binary = self.idcode_register.replace("X", "0")
        return int(binary, 2)

    def get_io_cells(self) -> list[BoundaryCell]:
        """Get only the I/O boundary cells (non-internal)."""
        return [c for c in self.boundary_cells if c.port_name != "*"]

    def get_input_cells(self) -> list[BoundaryCell]:
        """Get only input boundary cells."""
        return [c for c in self.boundary_cells if c.function == "input"]

    def get_output_cells(self) -> list[BoundaryCell]:
        """Get only output boundary cells (output2, output3)."""
        return [c for c in self.boundary_cells if c.function in ("output2", "output3")]

    def get_control_cells(self) -> list[BoundaryCell]:
        """Get only control boundary cells."""
        return [c for c in self.boundary_cells if c.function in ("control", "controlr")]

    def get_pin_for_cell(self, cell_index: int) -> Optional[str]:
        """Get the physical pin name for a boundary cell."""
        cell = self.boundary_cells[cell_index] if cell_index < len(self.boundary_cells) else None
        if cell is None:
            return None

        port_name = cell.port_name
        if port_name == "*":
            return None

        # Look up pin mapping
        for pm in self.pin_mappings:
            if pm.port_name == port_name:
                return ", ".join(pm.pins)

        return port_name

    def decode_bsr(self, bsr_bits: list[int]) -> list[dict]:
        """Decode boundary scan register bits into human-readable pin states.

        Args:
            bsr_bits: List of BSR bit values.

        Returns:
            List of dicts with pin state information.
        """
        results = []
        for cell in self.boundary_cells:
            if cell.port_name == "*":
                continue  # Skip internal cells

            bit_value = bsr_bits[cell.index] if cell.index < len(bsr_bits) else 0

            pin_info = {
                "cell_index": cell.index,
                "port_name": cell.port_name,
                "cell_type": cell.cell_type,
                "function": cell.function,
                "bit_value": bit_value,
                "pin": self.get_pin_for_cell(cell.index),
            }

            # For output3 cells, check control cell
            if cell.function == "output3" and cell.control_cell is not None:
                ctrl_value = bsr_bits[cell.control_cell] if cell.control_cell < len(bsr_bits) else 1
                pin_info["output_enabled"] = ctrl_value != cell.disable_value
                pin_info["control_cell"] = cell.control_cell
                pin_info["control_value"] = ctrl_value

            # For input cells
            if cell.function == "input":
                pin_info["input_value"] = bit_value

            results.append(pin_info)

        return results

    def __repr__(self) -> str:
        return (
            f"BSDLModel(entity={self.entity_name}, "
            f"IR_len={self.instruction_length}, "
            f"BSR_len={self.boundary_length}, "
            f"cells={len(self.boundary_cells)})"
        )
