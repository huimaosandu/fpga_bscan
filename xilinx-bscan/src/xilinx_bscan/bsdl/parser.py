"""
BSDL File Parser - Parses IEEE 1149.1 BSDL files.

Supports parsing of BSDL files for Xilinx and other JTAG-compliant
devices. Extracts all information needed for boundary scan operations
including instructions, boundary register definition, and pin mappings.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Optional

from .model import BSDLModel, BoundaryCell, PortInfo, PinMapping

logger = logging.getLogger(__name__)


class BSDLParser:
    """Parser for IEEE 1149.1 BSDL files.

    Parses BSDL files and produces a BSDLModel with all the
    boundary scan information needed for JTAG operations.
    """

    def __init__(self):
        self._content = ""
        self._lines = []

    def parse_file(self, filepath: str | Path) -> BSDLModel:
        """Parse a BSDL file.

        Args:
            filepath: Path to the BSDL file.

        Returns:
            BSDLModel with parsed data.
        """
        filepath = Path(filepath)
        logger.info(f"Parsing BSDL file: {filepath}")

        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            self._content = f.read()

        return self._parse()

    def parse_string(self, content: str) -> BSDLModel:
        """Parse BSDL content from string.

        Args:
            content: BSDL file content as string.

        Returns:
            BSDLModel with parsed data.
        """
        self._content = content
        return self._parse()

    def _parse(self) -> BSDLModel:
        """Parse the BSDL content."""
        model = BSDLModel()

        # Remove VHDL comments (lines starting with --)
        content = re.sub(r'--[^\n]*', '', self._content)

        # Parse entity name
        model.entity_name = self._parse_entity_name(content)

        # Parse generic (package name)
        model.package_name = self._parse_generic(content)

        # Parse ports
        model.ports = self._parse_ports(content)

        # Parse pin mappings
        model.pin_mappings = self._parse_pin_map(content)

        # Parse TAP scan clock
        model.tap_scan_clock = self._parse_tap_scan_clock(content)

        # Parse instruction length
        model.instruction_length = self._parse_instruction_length(content)

        # Parse instruction opcodes
        model.instructions = self._parse_instruction_opcodes(content)

        # Parse IDCODE register
        model.idcode_register = self._parse_idcode_register(content)

        # Parse USERCODE register
        model.usercode_register = self._parse_usercode_register(content)

        # Parse boundary length
        model.boundary_length = self._parse_boundary_length(content)

        # Parse boundary register cells
        model.boundary_cells = self._parse_boundary_register(content)

        # Parse component conformance
        model.component_conformance = self._parse_component_conformance(content)

        # Parse register access
        model.register_access = self._parse_register_access(content)

        logger.info(
            f"BSDL parsed: {model.entity_name}, "
            f"IR={model.instruction_length}, "
            f"BSR={model.boundary_length}, "
            f"cells={len(model.boundary_cells)}"
        )

        return model

    @staticmethod
    def _parse_entity_name(content: str) -> str:
        """Parse entity name from BSDL."""
        m = re.search(r'entity\s+(\w+)\s+is', content, re.IGNORECASE)
        return m.group(1) if m else ""

    @staticmethod
    def _parse_generic(content: str) -> str:
        """Parse generic parameter (package name)."""
        m = re.search(
            r'generic\s*\(\s*PHYSICAL_PIN_MAP\s*:\s*string\s*:=\s*"(\w+)"',
            content, re.IGNORECASE
        )
        return m.group(1) if m else ""

    @staticmethod
    def _parse_ports(content: str) -> list[PortInfo]:
        """Parse logical port description."""
        ports = []

        # Find port section
        m = re.search(r'port\s*\((.*?)\)\s*;\s*--\s*end\s+port\s+list',
                       content, re.IGNORECASE | re.DOTALL)
        if not m:
            return ports

        port_section = m.group(1)

        # Parse each port declaration
        # Pattern: PORT_NAME : direction type;
        # Types: bit, bit_vector (N to M)
        port_pattern = re.compile(
            r'(\w+)\s*:\s*(linkage|in|out|inout)\s+(bit(?:_vector\s*\(\s*\d+\s+to\s+\d+\s*\))?)',
            re.IGNORECASE
        )

        for pm in port_pattern.finditer(port_section):
            name = pm.group(1)
            direction = pm.group(2).lower()
            port_type = pm.group(3)

            vector_range = None
            if "bit_vector" in port_type.lower():
                vm = re.search(r'bit_vector\s*\(\s*(\d+)\s+to\s+(\d+)\s*\)', port_type)
                if vm:
                    vector_range = (int(vm.group(1)), int(vm.group(2)))

            ports.append(PortInfo(
                name=name,
                direction=direction,
                port_type=port_type,
                vector_range=vector_range,
            ))

        return ports

    @staticmethod
    def _parse_pin_map(content: str) -> list[PinMapping]:
        """Parse PIN_MAP_STRING for pin assignments."""
        mappings = []

        # Find PIN_MAP_STRING constant
        m = re.search(
            r'constant\s+\w+\s*:\s*PIN_MAP_STRING\s*:=\s*"(.*?)"\s*;',
            content, re.IGNORECASE | re.DOTALL
        )
        if not m:
            return mappings

        pin_str = m.group(1)

        # Split by comma-space followed by a port name pattern
        entries = re.split(r',\s*(?=[A-Za-z])', pin_str)

        for entry in entries:
            entry = entry.strip()
            # Pattern: PORT_NAME:PIN1 or PORT_NAME:(PIN1,PIN2,...)
            pm = re.match(r'(\w+)\s*:\s*(.*)', entry)
            if pm:
                port_name = pm.group(1)
                pins_str = pm.group(2).strip()
                if pins_str.startswith('(') and pins_str.endswith(')'):
                    pins_str = pins_str[1:-1]
                pins = [p.strip() for p in pins_str.split(',')]
                mappings.append(PinMapping(port_name=port_name, pins=pins))

        return mappings

    @staticmethod
    def _parse_tap_scan_clock(content: str) -> Optional[float]:
        """Parse TAP_SCAN_CLOCK attribute."""
        m = re.search(
            r'attribute\s+TAP_SCAN_CLOCK\s+of\s+\w+\s*:\s*signal\s+is\s+\(([0-9.e+E+]+)',
            content, re.IGNORECASE
        )
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                pass
        return None

    @staticmethod
    def _parse_instruction_length(content: str) -> int:
        """Parse INSTRUCTION_LENGTH attribute."""
        m = re.search(
            r'attribute\s+INSTRUCTION_LENGTH\s+of\s+\w+\s*:\s*entity\s+is\s+(\d+)',
            content, re.IGNORECASE
        )
        return int(m.group(1)) if m else 0

    @staticmethod
    def _parse_instruction_opcodes(content: str) -> dict[str, str]:
        """Parse INSTRUCTION_OPCODE attribute.

        Returns dict mapping instruction name to binary opcode string.
        """
        instructions = {}

        m = re.search(
            r'attribute\s+INSTRUCTION_OPCODE\s+of\s+\w+\s*:\s*entity\s+is\s*"([^"]+)"',
            content, re.IGNORECASE
        )
        if not m:
            return instructions

        opcode_str = m.group(1)

        # Split by comma-quote sequences
        # Pattern: "NAME (BINARY),"
        entries = re.findall(r'(\w+)\s*\(([01X]+)\)', opcode_str)

        for name, opcode in entries:
            instructions[name] = opcode

        return instructions

    @staticmethod
    def _parse_idcode_register(content: str) -> str:
        """Parse IDCODE_REGISTER attribute as binary string."""
        m = re.search(
            r'attribute\s+IDCODE_REGISTER\s+of\s+\w+\s*:\s*entity\s+is\s*"([^"]+)"',
            content, re.IGNORECASE
        )
        if not m:
            return ""

        # Remove & and whitespace
        idcode = m.group(1).replace('&', '').replace(' ', '').replace('\n', '')
        # Remove inline comments
        idcode = re.sub(r'--[^"]*', '', idcode)
        return idcode.strip()

    @staticmethod
    def _parse_usercode_register(content: str) -> str:
        """Parse USERCODE_REGISTER attribute."""
        m = re.search(
            r'attribute\s+USERCODE_REGISTER\s+of\s+\w+\s*:\s*entity\s+is\s*"([^"]+)"',
            content, re.IGNORECASE
        )
        return m.group(1).replace('&', '').replace(' ', '') if m else ""

    @staticmethod
    def _parse_boundary_length(content: str) -> int:
        """Parse BOUNDARY_LENGTH attribute."""
        m = re.search(
            r'attribute\s+BOUNDARY_LENGTH\s+of\s+\w+\s*:\s*entity\s+is\s+(\d+)',
            content, re.IGNORECASE
        )
        return int(m.group(1)) if m else 0

    @staticmethod
    def _parse_boundary_register(content: str) -> list[BoundaryCell]:
        """Parse BOUNDARY_REGISTER attribute.

        Parses all boundary cell definitions.
        """
        cells = []

        m = re.search(
            r'attribute\s+BOUNDARY_REGISTER\s+of\s+\w+\s*:\s*entity\s+is\s*"([^"]+)"',
            content, re.IGNORECASE | re.DOTALL
        )
        if not m:
            return cells

        reg_str = m.group(1)

        # Remove & concatenation and clean up
        reg_str = reg_str.replace('&', '').replace('\n', ' ').replace('\r', '')

        # Parse each cell definition
        # Pattern: "NNN (CELL_TYPE, PORT, FUNCTION, SAFE[, CCELL, DISVAL, DISRSLT])"
        cell_pattern = re.compile(
            r'"?\s*(\d+)\s*'  # Cell index
            r'\(\s*(\w+)\s*'  # Cell type (BC_1, BC_2, etc.)
            r',\s*(\S+?)\s*'  # Port name or *
            r',\s*(\w+)\s*'  # Function (input, output3, etc.)
            r',\s*([01XZ])\s*'  # Safe value
            r'(?:,\s*(\d+)\s*)?'  # Optional: control cell index
            r'(?:,\s*([01XZ])\s*)?'  # Optional: disable value
            r'(?:,\s*(\w+)\s*)?'  # Optional: disable result (Z, X, etc.)
            r'\)\s*"?'  # Close paren
        )

        for cm in cell_pattern.finditer(reg_str):
            index = int(cm.group(1))
            cell_type = cm.group(2)
            port_name = cm.group(3).strip().rstrip(',')
            function = cm.group(4)
            safe_str = cm.group(5)

            # Parse safe value
            safe_value = None
            if safe_str and safe_str not in ('X', 'Z'):
                try:
                    safe_value = int(safe_str)
                except ValueError:
                    safe_value = None

            # Parse optional control cell info
            control_cell = None
            disable_value = None
            disable_result = None

            if cm.group(6):
                control_cell = int(cm.group(6))
            if cm.group(7) and cm.group(7) not in ('X', 'Z'):
                try:
                    disable_value = int(cm.group(7))
                except ValueError:
                    disable_value = None
            if cm.group(8):
                disable_result = cm.group(8)

            cells.append(BoundaryCell(
                index=index,
                cell_type=cell_type,
                port_name=port_name,
                function=function,
                safe_value=safe_value,
                control_cell=control_cell,
                disable_value=disable_value,
                disable_result=disable_result,
            ))

        return cells

    @staticmethod
    def _parse_component_conformance(content: str) -> str:
        """Parse COMPONENT_CONFORMANCE attribute."""
        m = re.search(
            r'attribute\s+COMPONENT_CONFORMANCE\s+of\s+\w+\s*:\s*entity\s+is\s*"([^"]+)"',
            content, re.IGNORECASE
        )
        return m.group(1) if m else ""

    @staticmethod
    def _parse_register_access(content: str) -> dict[str, str]:
        """Parse REGISTER_ACCESS attribute."""
        result = {}

        m = re.search(
            r'attribute\s+REGISTER_ACCESS\s+of\s+\w+\s*:\s*entity\s+is\s*"([^"]+)"',
            content, re.IGNORECASE | re.DOTALL
        )
        if not m:
            return result

        access_str = m.group(1).replace('&', '').replace('\n', '')

        # Parse entries like: "BOUNDARY (SAMPLE,PRELOAD,EXTEST)"
        entries = re.findall(r'(\w+)\s*\[?(\d*)\]?\s*\(([^)]+)\)', access_str)
        for reg_name, length, instructions in entries:
            result[reg_name] = instructions

        return result
