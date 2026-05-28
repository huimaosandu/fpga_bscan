"""
JTAG Engine - High-level JTAG operations controller.

Manages the JTAG adapter and provides high-level operations like
reading IDCODE, SAMPLE, and EXTEST.
"""

from __future__ import annotations

import logging
from typing import Optional

from .tap import TAPController, TAPState
from .chain import JTAGChain
from ..adapter.base import JTAGAdapter

logger = logging.getLogger(__name__)


class JTAGEngine:
    """High-level JTAG operations engine.

    Provides methods for:
    - Detecting JTAG chain devices (reading IDCODEs)
    - SAMPLE operation (capture pin states)
    - EXTEST operation (drive and capture pin states)
    """

    def __init__(self, adapter: JTAGAdapter):
        self._adapter = adapter
        self._tap = TAPController(adapter)
        self._chain: Optional[JTAGChain] = None
        self._connected = False

    @property
    def adapter(self) -> JTAGAdapter:
        return self._adapter

    @property
    def tap(self) -> TAPController:
        return self._tap

    @property
    def chain(self) -> Optional[JTAGChain]:
        return self._chain

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect(self) -> None:
        """Connect to the JTAG adapter."""
        logger.info("Connecting to JTAG adapter...")
        self._adapter.open()
        self._connected = True
        logger.info("JTAG adapter connected.")

    def disconnect(self) -> None:
        """Disconnect from the JTAG adapter."""
        if self._connected:
            self._adapter.close()
            self._connected = False
            self._chain = None
            logger.info("JTAG adapter disconnected.")

    def reset_chain(self) -> None:
        """Reset the JTAG chain (5x TMS=1 to enter Test-Logic-Reset)."""
        self._tap.reset()

    def detect_chain(self, max_devices: int = 16) -> JTAGChain:
        """Detect devices in the JTAG chain by reading IDCODEs.

        Uses the IDCODE instruction after TAP reset to read
        the device identification codes from all devices in the chain.

        Args:
            max_devices: Maximum number of devices to detect.

        Returns:
            JTAGChain with detected devices.
        """
        logger.info("Detecting JTAG chain...")

        # Reset TAP to ensure all devices are in IDCODE state
        self.reset_chain()

        # After TAP reset, the IDCODE register is selected by default
        # Shift out IDCODEs from all devices
        idcodes = self._read_all_idcodes(max_devices)

        # Build chain from detected IDCODEs
        chain = JTAGChain()
        for i, idcode in enumerate(idcodes):
            if idcode == 0xFFFFFFFF or idcode == 0x00000000:
                # No more devices (BYPASS register read as all 1s or invalid)
                if i > 0:
                    break
                continue
            chain.add_device_from_idcode(idcode)
            logger.info(f"  Device {i}: IDCODE=0x{idcode:08X}")

        if len(chain.devices) == 0:
            logger.warning("No devices detected in JTAG chain!")
        else:
            logger.info(f"Detected {len(chain.devices)} device(s) in chain.")

        self._chain = chain
        return chain

    def _read_all_idcodes(self, max_devices: int) -> list[int]:
        """Read IDCODEs from all devices in the chain.

        After TAP reset, all devices select IDCODE register.
        We shift through all devices' IDCODE registers.
        """
        idcodes = []

        # Go to Shift-DR state
        self._tap.goto_state(TAPState.SHIFT_DR)

        # Read 32 bits per device
        for dev_idx in range(max_devices):
            idcode_bits = []
            for bit_idx in range(32):
                # On the last bit of the last device, exit shift
                is_last_bit = (dev_idx == max_devices - 1) and (bit_idx == 31)
                tdi = 0
                if is_last_bit:
                    # Exit1-DR: shift out last bit and exit
                    tdo = self._adapter.shift_tms_tdi(1, tdi)
                    self._tap._state = TAPState.EXIT1_DR
                else:
                    tdo = self._adapter.shift_tms_tdi(0, tdi)
                idcode_bits.append(tdo)

            idcode = 0
            for i, bit in enumerate(idcode_bits):
                idcode |= (bit << i)

            # Check for all 1s (BYPAS or no device) or all 0s (invalid)
            if idcode == 0xFFFFFFFF:
                # This might be a BYPASS register - no more IDCODEs
                # But the first device could legitimately have all-1s IDCODE
                # (unlikely but possible). We stop after the first all-1s
                # if we already have devices.
                if len(idcodes) > 0:
                    break
                idcodes.append(idcode)
            elif idcode == 0x00000000:
                # Invalid IDCODE (bit 0 must be 1 per IEEE 1149.1)
                if len(idcodes) > 0:
                    break
                idcodes.append(idcode)
            else:
                idcodes.append(idcode)

        # Go to Run-Test/Idle
        self._tap.goto_state(TAPState.RUN_TEST_IDLE)

        return idcodes

    def read_idcode_dual_tap(self) -> dict[str, int]:
        """Read IDCODEs from a dual-TAP Xilinx Zynq device.

        XC7Z020 has two TAP controllers in chain:
        1. ARM DAP TAP (PS side) - IR=4 bits, IDCODE instruction=0x0E
        2. PL TAP (FPGA fabric) - IR=6 bits, IDCODE instruction=0x09

        Returns:
            Dict with 'ps_idcode' and 'pl_idcode'.
        """
        logger.info("Reading dual-TAP IDCODEs for XC7Z020...")

        self.reset_chain()

        # For dual-TAP Zynq:
        # PS TAP (ARM DAP): IR length=4, IDCODE opcode=1110 (0xE)
        # PL TAP: IR length=6, IDCODE opcode=001001 (0x09)

        # Shift IR: first PS TAP IDCODE, then PL TAP IDCODE
        # In Zynq, PS TAP is closer to TDI, PL TAP is closer to TDO
        # So we shift PL TAP instruction first, then PS TAP instruction

        # Go to Shift-IR
        self._tap.goto_state(TAPState.SHIFT_IR)

        # Shift PL TAP IDCODE instruction (6 bits, LSB first): 001001 -> 100100
        pl_idcode_ir = 0b001001
        for i in range(6):
            is_last = (i == 5)  # Last bit of PL TAP IR
            tdi = (pl_idcode_ir >> i) & 1
            if is_last:
                # Don't exit yet, we need to shift PS TAP IR too
                self._adapter.shift_tms_tdi(0, tdi)
            else:
                self._adapter.shift_tms_tdi(0, tdi)

        # Shift PS TAP IDCODE instruction (4 bits, LSB first): 1110 -> 0111
        ps_idcode_ir = 0b1110
        for i in range(4):
            is_last = (i == 3)  # Last bit overall
            tdi = (ps_idcode_ir >> i) & 1
            if is_last:
                tdo = self._adapter.shift_tms_tdi(1, tdi)  # Exit1-IR
                self._tap._state = TAPState.EXIT1_IR
            else:
                tdo = self._adapter.shift_tms_tdi(0, tdi)

        # Go to Shift-DR to read IDCODEs
        self._tap.goto_state(TAPState.UPDATE_IR)
        self._tap.goto_state(TAPState.SHIFT_DR)

        # Read PL TAP IDCODE (32 bits) - closer to TDO, comes out first
        pl_idcode_bits = []
        for i in range(32):
            is_last = (i == 31)
            if is_last:
                tdo = self._adapter.shift_tms_tdi(1, 0)  # Exit1-DR
                self._tap._state = TAPState.EXIT1_DR
            else:
                tdo = self._adapter.shift_tms_tdi(0, 0)
            pl_idcode_bits.append(tdo)

        pl_idcode = 0
        for i, bit in enumerate(pl_idcode_bits):
            pl_idcode |= (bit << i)

        # We need to read PS IDCODE separately since both DRs
        # are 32 bits and shift out simultaneously.
        # Actually in dual-TAP, both IDCODE registers are in the DR chain.
        # We need to shift out 64 bits total.
        # Let me redo this properly.

        # Actually, for Zynq dual-TAP, both TAPs share the same DR scan chain.
        # After loading IDCODE instruction to both TAPs,
        # shifting DR gives us PS IDCODE first (closer to TDO) then PL IDCODE.
        # Wait - the order depends on physical connection.
        # In Zynq: TDI -> PS TAP -> PL TAP -> TDO
        # So DR shift: TDI -> PS DR -> PL DR -> TDO
        # Data read from TDO: PL IDCODE comes first, then PS IDCODE.

        # Re-read properly: shift 64 bits for both IDCODEs
        self._tap.goto_state(TAPState.RUN_TEST_IDLE)

        # Reload IDCODE instructions
        self._tap.goto_state(TAPState.SHIFT_IR)

        # Shift PL TAP IDCODE instruction (6 bits): 001001
        pl_idcode_ir = 0b001001
        for i in range(6):
            tdi = (pl_idcode_ir >> i) & 1
            self._adapter.shift_tms_tdi(0, tdi)

        # Shift PS TAP IDCODE instruction (4 bits): 1110
        ps_idcode_ir = 0b1110
        for i in range(4):
            is_last = (i == 3)
            tdi = (ps_idcode_ir >> i) & 1
            if is_last:
                self._adapter.shift_tms_tdi(1, tdi)  # Exit1-IR
                self._tap._state = TAPState.EXIT1_IR
            else:
                self._adapter.shift_tms_tdi(0, tdi)

        # Update-IR, then go to Shift-DR
        self._tap.goto_state(TAPState.UPDATE_IR)
        self._tap.goto_state(TAPState.SHIFT_DR)

        # Read 64 bits: PL IDCODE (32 bits) then PS IDCODE (32 bits)
        all_bits = []
        for i in range(64):
            is_last = (i == 63)
            if is_last:
                tdo = self._adapter.shift_tms_tdi(1, 0)
                self._tap._state = TAPState.EXIT1_DR
            else:
                tdo = self._adapter.shift_tms_tdi(0, 0)
            all_bits.append(tdo)

        # First 32 bits: PL IDCODE (closer to TDO)
        pl_idcode = 0
        for i in range(32):
            pl_idcode |= (all_bits[i] << i)

        # Next 32 bits: PS IDCODE
        ps_idcode = 0
        for i in range(32):
            ps_idcode |= (all_bits[32 + i] << i)

        self._tap.goto_state(TAPState.RUN_TEST_IDLE)

        logger.info(f"  PS (ARM DAP) IDCODE: 0x{ps_idcode:08X}")
        logger.info(f"  PL (FPGA)    IDCODE: 0x{pl_idcode:08X}")

        return {
            "ps_idcode": ps_idcode,
            "pl_idcode": pl_idcode,
        }

    def sample(self, device_index: int = 0) -> list[int]:
        """Perform SAMPLE operation on the specified device.

        Captures the current state of all pins into the boundary scan register
        without affecting device operation.

        This is a non-intrusive read: we shift in SAFE BSR values (from BSDL)
        so that even if UPDATE_DR latches them, outputs remain High-Z.
        After the SAMPLE, we load BYPASS to disconnect BSR from pins.

        Args:
            device_index: Index of device in chain (0-based).

        Returns:
            List of captured boundary scan register bits.
        """
        if self._chain is None:
            raise RuntimeError("Chain not detected. Call detect_chain() first.")

        device = self._chain.devices[device_index]
        bsdl = device.bsdl_model

        if bsdl is None:
            raise ValueError(f"No BSDL model loaded for device {device_index}")

        logger.info(f"Performing SAMPLE on device {device_index} ({bsdl.entity_name})...")

        # Build safe BSR data to shift in (PRELOAD phase of SAMPLE/PRELOAD).
        # Using safe values ensures that UPDATE_DR won't accidentally enable outputs.
        safe_bsr = self._build_safe_bsr(bsdl)

        # Build instruction chain: shift SAMPLE instruction to target device,
        # BYPASS to all others
        self._shift_ir_chain(device_index, bsdl.sample_opcode, bsdl.instruction_length)

        # Shift DR: target device BSR + BYPASS bits for other devices
        # BYPASS is 1 bit per device
        bypass_count = len(self._chain.devices) - 1

        self._tap.goto_state(TAPState.SHIFT_DR)

        # Shift in safe BSR values and read out captured BSR data
        # The target device's BSR is shifted out, interleaved with
        # bypass bits from other devices depending on chain order
        bsr_bits = []
        bits_before = 0
        bits_after = 0

        # Calculate bypass bits before and after target device
        for i in range(device_index):
            bits_before += 1  # BYPASS is 1 bit
        for i in range(device_index + 1, len(self._chain.devices)):
            bits_after += 1  # BYPASS is 1 bit

        # Shift through bypass devices before target
        for i in range(bits_before):
            is_last_overall = (i == bits_before - 1) and (bsdl.boundary_length == 0) and (bits_after == 0)
            if is_last_overall:
                self._adapter.shift_tms_tdi(1, 0)  # Exit1-DR
                self._tap._state = TAPState.EXIT1_DR
            else:
                self._adapter.shift_tms_tdi(0, 0)

        # Shift through target BSR - shift in SAFE values as TDI
        for i in range(bsdl.boundary_length):
            tdi = safe_bsr[i] if i < len(safe_bsr) else 0  # Safe value from BSDL
            is_last_bsr = (i == bsdl.boundary_length - 1) and (bits_after == 0)
            if is_last_bsr:
                tdo = self._adapter.shift_tms_tdi(1, tdi)  # Exit1-DR
                self._tap._state = TAPState.EXIT1_DR
            else:
                tdo = self._adapter.shift_tms_tdi(0, tdi)
            bsr_bits.append(tdo)

        # Shift through bypass devices after target
        for i in range(bits_after):
            is_last = (i == bits_after - 1)
            if is_last:
                self._adapter.shift_tms_tdi(1, 0)  # Exit1-DR
                self._tap._state = TAPState.EXIT1_DR
            else:
                self._adapter.shift_tms_tdi(0, 0)

        # Go through UPDATE_DR (latches safe values into BSR update cells)
        # then to RUN_TEST_IDLE
        # NOTE: In SAMPLE mode, the BSR update cells do NOT drive device IOs.
        # The instruction decoder's "Mode" signal keeps IOs in normal operation.
        # We still shift in safe values as a precaution.
        self._tap.goto_state(TAPState.UPDATE_DR)
        self._tap.goto_state(TAPState.RUN_TEST_IDLE)

        # CRITICAL: After SAMPLE, load BYPASS instruction to all devices.
        # This disconnects the BSR from controlling device pins.
        # Without this, the BSR update cells may interfere with normal
        # device operation on some FPGA families (e.g., Xilinx 7-series).
        try:
            self._shift_bypass_all()
        except Exception as e:
            logger.error(f"Failed to load BYPASS after SAMPLE: {e}")
            # Retry once - this is critical for non-intrusive operation
            try:
                self._tap.reset()
                self._shift_bypass_all()
                logger.info("BYPASS reload succeeded after retry.")
            except Exception as e2:
                logger.error(f"BYPASS reload also failed: {e2}")

        logger.info(f"  Captured {len(bsr_bits)} BSR bits.")
        return bsr_bits

    def extest(self, device_index: int = 0, bsr_data: Optional[list[int]] = None) -> list[int]:
        """Perform EXTEST operation on the specified device.

        Drives pins according to the provided BSR data and captures
        pin input states. If no BSR data is provided, uses safe values
        (all 0s for outputs, high-Z for output enables).

        Args:
            device_index: Index of device in chain.
            bsr_data: Optional BSR data to shift in. If None, uses safe values.

        Returns:
            List of captured boundary scan register bits.
        """
        if self._chain is None:
            raise RuntimeError("Chain not detected. Call detect_chain() first.")

        device = self._chain.devices[device_index]
        bsdl = device.bsdl_model

        if bsdl is None:
            raise ValueError(f"No BSDL model loaded for device {device_index}")

        logger.info(f"Performing EXTEST on device {device_index} ({bsdl.entity_name})...")

        # Build safe BSR data if not provided
        if bsr_data is None:
            bsr_data = self._build_safe_bsr(bsdl)
            logger.info("  Using safe BSR values (all outputs high-Z).")

        # Shift EXTEST instruction
        self._shift_ir_chain(device_index, bsdl.extest_opcode, bsdl.instruction_length)

        # Shift DR with BSR data
        bypass_count = len(self._chain.devices) - 1
        bits_before = device_index  # BYPASS bits before
        bits_after = len(self._chain.devices) - 1 - device_index  # BYPASS bits after

        self._tap.goto_state(TAPState.SHIFT_DR)

        # Shift through bypass devices before target
        for i in range(bits_before):
            self._adapter.shift_tms_tdi(0, 0)

        # Shift BSR data into target device
        captured_bits = []
        for i in range(bsdl.boundary_length):
            tdi = bsr_data[i] if i < len(bsr_data) else 0
            is_last_bsr = (i == bsdl.boundary_length - 1) and (bits_after == 0)
            if is_last_bsr:
                tdo = self._adapter.shift_tms_tdi(1, tdi)  # Exit1-DR
                self._tap._state = TAPState.EXIT1_DR
            else:
                tdo = self._adapter.shift_tms_tdi(0, tdi)
            captured_bits.append(tdo)

        # Shift through bypass devices after target
        for i in range(bits_after):
            is_last = (i == bits_after - 1)
            if is_last:
                self._adapter.shift_tms_tdi(1, 0)  # Exit1-DR
                self._tap._state = TAPState.EXIT1_DR
            else:
                self._adapter.shift_tms_tdi(0, 0)

        self._tap.goto_state(TAPState.UPDATE_DR)
        self._tap.goto_state(TAPState.RUN_TEST_IDLE)

        logger.info(f"  Captured {len(captured_bits)} BSR bits.")
        return captured_bits

    def _shift_ir_chain(self, target_index: int, opcode: int, ir_length: int) -> None:
        """Shift instruction register for all devices in chain.

        Target device gets the specified opcode, all others get BYPASS.
        """
        self._tap.goto_state(TAPState.SHIFT_IR)

        for dev_idx, device in enumerate(self._chain.devices):
            if dev_idx == target_index:
                ir_value = opcode
                length = ir_length
            else:
                # Use BYPASS instruction for other devices
                if device.bsdl_model is not None:
                    ir_value = device.bsdl_model.bypass_opcode
                    length = device.bsdl_model.instruction_length
                else:
                    # Default: all 1s for BYPASS
                    ir_value = (1 << device.ir_length) - 1
                    length = device.ir_length

            for i in range(length):
                tdi = (ir_value >> i) & 1
                is_last_bit = (
                    dev_idx == len(self._chain.devices) - 1
                    and i == length - 1
                )
                if is_last_bit:
                    self._adapter.shift_tms_tdi(1, tdi)  # Exit1-IR
                    # Update TAP state tracking
                    self._tap._state = TAPState.EXIT1_IR
                else:
                    self._adapter.shift_tms_tdi(0, tdi)

        self._tap.goto_state(TAPState.UPDATE_IR)

    def _shift_bypass_all(self) -> None:
        """Shift BYPASS instruction to all devices in the chain.

        This is used after SAMPLE to disconnect the BSR from device pins,
        ensuring normal device operation is not affected by BSR update cell values.
        """
        if self._chain is None:
            return

        self._tap.goto_state(TAPState.SHIFT_IR)

        for dev_idx, device in enumerate(self._chain.devices):
            if device.bsdl_model is not None:
                ir_value = device.bsdl_model.bypass_opcode
                length = device.bsdl_model.instruction_length
            else:
                ir_value = (1 << device.ir_length) - 1  # All 1s for BYPASS
                length = device.ir_length

            for i in range(length):
                tdi = (ir_value >> i) & 1
                is_last_bit = (
                    dev_idx == len(self._chain.devices) - 1
                    and i == length - 1
                )
                if is_last_bit:
                    self._adapter.shift_tms_tdi(1, tdi)  # Exit1-IR
                    self._tap._state = TAPState.EXIT1_IR
                else:
                    self._adapter.shift_tms_tdi(0, tdi)

        self._tap.goto_state(TAPState.UPDATE_IR)
        self._tap.goto_state(TAPState.RUN_TEST_IDLE)

    @staticmethod
    def _build_safe_bsr(bsdl) -> list[int]:
        """Build safe BSR data for EXTEST (all outputs high-Z).

        Uses safe values from BSDL boundary register definition.
        Output enables (control cells) are set to disable outputs.
        """
        bsr = [0] * bsdl.boundary_length

        for cell in bsdl.boundary_cells:
            if cell.cell_type in ("control", "controlr"):
                # Set control cell to disable output (typically 1 = high-Z)
                bsr[cell.index] = cell.safe_value if cell.safe_value is not None else 1
            else:
                # Use safe value from BSDL
                bsr[cell.index] = cell.safe_value if cell.safe_value is not None else 0

        return bsr
