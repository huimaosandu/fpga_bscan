"""
JTAG Engine - High-level JTAG operations controller.

Manages the JTAG adapter and provides high-level operations like
reading IDCODE, SAMPLE, and EXTEST.

IMPORTANT DESIGN NOTES:
- All JTAG operations use the adapter's batch shift API (_batch_shift)
  to minimize DLL calls and prevent J-Link DLL crashes.
- SAMPLE mode is non-intrusive: we shift safe BSR values (all outputs
  high-Z) into the boundary scan register during Shift-DR. Even though
  TAP reset unavoidably traverses UPDATE-DR, the safe values ensure
  no output enable changes, so FPGA IO states are never affected.
- After any operation, BYPASS is loaded to all devices to disconnect
  BSR from device pins.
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
    - SAMPLE operation (capture pin states, non-intrusive)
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
            try:
                self._adapter.close()
            except Exception as e:
                logger.warning(f"Error closing adapter: {e}")
            self._connected = False
            self._chain = None
            logger.info("JTAG adapter disconnected.")

    def reset_chain(self) -> None:
        """Reset the JTAG chain (5x TMS=1 to enter Test-Logic-Reset)."""
        self._tap.reset()

    # ─── TMS Sequence Helpers ────────────────────────────────────────

    @staticmethod
    def _tms_run_idle_to_shift_dr() -> list[int]:
        """TMS sequence: Run-Test/Idle -> Shift-DR."""
        return [1, 0, 0]  # Select-DR -> Capture-DR -> Shift-DR

    @staticmethod
    def _tms_run_idle_to_shift_ir() -> list[int]:
        """TMS sequence: Run-Test/Idle -> Shift-IR."""
        return [1, 1, 0, 0]  # Select-DR -> Select-IR -> Capture-IR -> Shift-IR

    @staticmethod
    def _tms_shift_dr_to_run_idle_via_update() -> list[int]:
        """TMS sequence: Shift-DR -> Exit1-DR -> Update-DR -> Run-Test/Idle."""
        return [1, 1, 0]  # Exit1-DR -> Update-DR -> Run-Test/Idle

    @staticmethod
    def _tms_shift_ir_to_update_ir() -> list[int]:
        """TMS sequence: Shift-IR -> Exit1-IR -> Update-IR."""
        return [1, 1]  # Exit1-IR -> Update-IR

    @staticmethod
    def _tms_update_ir_to_run_idle() -> list[int]:
        """TMS sequence: Update-IR -> Run-Test/Idle."""
        return [0]

    @staticmethod
    def _tms_tap_reset() -> list[int]:
        """TMS sequence: Any state -> Test-Logic-Reset."""
        return [1, 1, 1, 1, 1]

    @staticmethod
    def _tms_tlr_to_run_idle() -> list[int]:
        """TMS sequence: Test-Logic-Reset -> Run-Test/Idle."""
        return [0]

    # ─── Batch JTAG Operations ──────────────────────────────────────

    def _batch_shift_bits(self, tdi_bits: list[int], tms_bits: list[int]) -> list[int]:
        """Shift multiple TMS/TDI bits using the adapter's batch API.

        This is MUCH more efficient than calling shift_tms_tdi() for each
        bit, because it reduces the number of DLL calls from 2*N to 2
        (one StoreGetRaw + one SyncBits).

        Args:
            tdi_bits: List of TDI bit values.
            tms_bits: List of TMS bit values.

        Returns:
            List of TDO bit values.
        """
        if not tdi_bits:
            return []

        # Use adapter's _batch_shift if available (J-Link), otherwise
        # fall back to bit-by-bit
        if hasattr(self._adapter, '_batch_shift'):
            try:
                return self._adapter._batch_shift(tdi_bits, tms_bits)
            except Exception as e:
                logger.warning(f"Batch shift failed, falling back to bit-by-bit: {e}")

        # Fallback: bit-by-bit
        tdo_bits = []
        for i in range(len(tdi_bits)):
            tdo = self._adapter.shift_tms_tdi(tms_bits[i], tdi_bits[i])
            tdo_bits.append(tdo)
        return tdo_bits

    def _build_full_sequence(self, sequences: list[tuple[list[int], list[int]]]) -> tuple[list[int], list[int]]:
        """Build combined TMS/TDI bit sequences for a complete JTAG operation.

        Args:
            sequences: List of (tdi_bits, tms_bits) tuples to concatenate.

        Returns:
            Combined (tdi_bits, tms_bits) tuple.
        """
        all_tdi = []
        all_tms = []
        for tdi, tms in sequences:
            all_tdi.extend(tdi)
            all_tms.extend(tms)
        return all_tdi, all_tms

    # ─── Chain Detection ────────────────────────────────────────────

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
        idcodes = self._read_all_idcodes_batch(max_devices)

        # Build chain from detected IDCODEs
        chain = JTAGChain()
        for i, idcode in enumerate(idcodes):
            if idcode == 0xFFFFFFFF or idcode == 0x00000000:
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

        # Load BYPASS to all devices after detection
        self._shift_bypass_all_batch()

        return chain

    def _read_all_idcodes_batch(self, max_devices: int) -> list[int]:
        """Read IDCODEs from all devices using batch operations.

        After TAP reset, all devices select IDCODE register.
        We shift through all devices' IDCODE registers in one batch.
        """
        # Build TMS/TDI sequence for reading IDCODEs
        tms_seq = list(self._tms_run_idle_to_shift_dr())  # Go to Shift-DR
        tdi_seq = [0] * len(tms_seq)

        # Read 32 bits per device, keeping TMS=0 (stay in Shift-DR)
        # On the very last bit, set TMS=1 to go to Exit1-DR
        total_bits = max_devices * 32
        for i in range(total_bits):
            if i == total_bits - 1:
                tms_seq.append(1)  # Exit1-DR on last bit
            else:
                tms_seq.append(0)  # Stay in Shift-DR
            tdi_seq.append(0)

        # Return to Run-Test/Idle
        tms_seq.extend([1, 0])  # Update-DR -> Run-Test/Idle
        tdi_seq.extend([0, 0])

        # Execute batch
        tdo_bits = self._batch_shift_bits(tdi_seq, tms_seq)

        # Parse IDCODEs from TDO
        # The first 3 TDO bits correspond to the TMS sequence going to Shift-DR
        # Then the next total_bits TDO bits are the IDCODE data
        data_offset = len(self._tms_run_idle_to_shift_dr())
        idcodes = []

        for dev_idx in range(max_devices):
            idcode = 0
            for bit_idx in range(32):
                data_idx = data_offset + dev_idx * 32 + bit_idx
                if data_idx < len(tdo_bits):
                    idcode |= (tdo_bits[data_idx] << bit_idx)

            if idcode == 0xFFFFFFFF:
                if len(idcodes) > 0:
                    break
                idcodes.append(idcode)
            elif idcode == 0x00000000:
                if len(idcodes) > 0:
                    break
                idcodes.append(idcode)
            else:
                idcodes.append(idcode)

        # Update TAP state tracking
        self._tap._state = TAPState.RUN_TEST_IDLE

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

        # Build batch sequence for dual-TAP IDCODE reading
        # Shift IR: PL TAP IDCODE (6 bits) then PS TAP IDCODE (4 bits)
        # Chain: TDI -> PS TAP -> PL TAP -> TDO
        # So we shift PL instruction first, then PS instruction
        tms_seq = list(self._tms_run_idle_to_shift_ir())
        tdi_seq = [0] * len(tms_seq)

        # PL TAP IDCODE: 0b001001, LSB first: 1,0,0,1,0,0
        pl_idcode_ir = 0b001001
        for i in range(6):
            tdi_seq.append((pl_idcode_ir >> i) & 1)
            tms_seq.append(0)  # Stay in Shift-IR

        # PS TAP IDCODE: 0b1110, LSB first: 0,1,1,1
        # Last bit: TMS=1 to exit Shift-IR
        ps_idcode_ir = 0b1110
        for i in range(4):
            if i == 3:
                tms_seq.append(1)  # Exit1-IR on last bit
            else:
                tms_seq.append(0)
            tdi_seq.append((ps_idcode_ir >> i) & 1)

        # Update-IR -> Run-Test/Idle
        tms_seq.extend([1, 0])  # Update-IR -> Run-Test/Idle
        tdi_seq.extend([0, 0])

        # Now shift DR: read 64 bits (32 PL + 32 PS)
        tms_seq.extend(self._tms_run_idle_to_shift_dr())
        tdi_seq.extend([0] * 3)

        for i in range(64):
            if i == 63:
                tms_seq.append(1)  # Exit1-DR on last bit
            else:
                tms_seq.append(0)
            tdi_seq.append(0)

        # Update-DR -> Run-Test/Idle
        tms_seq.extend([1, 0])
        tdi_seq.extend([0, 0])

        # Execute batch
        tdo_bits = self._batch_shift_bits(tdi_seq, tms_seq)

        # Parse TDO to extract IDCODEs
        # Skip IR sequence bits, then DR bits
        ir_overhead = len(self._tms_run_idle_to_shift_ir()) + 6 + 4 + 2  # TMS + PL IR + PS IR + Update-IR
        dr_overhead = len(self._tms_run_idle_to_shift_dr())

        pl_idcode = 0
        for i in range(32):
            idx = ir_overhead + dr_overhead + i
            if idx < len(tdo_bits):
                pl_idcode |= (tdo_bits[idx] << i)

        ps_idcode = 0
        for i in range(32):
            idx = ir_overhead + dr_overhead + 32 + i
            if idx < len(tdo_bits):
                ps_idcode |= (tdo_bits[idx] << i)

        self._tap._state = TAPState.RUN_TEST_IDLE

        logger.info(f"  PS (ARM DAP) IDCODE: 0x{ps_idcode:08X}")
        logger.info(f"  PL (FPGA)    IDCODE: 0x{pl_idcode:08X}")

        return {
            "ps_idcode": ps_idcode,
            "pl_idcode": pl_idcode,
        }

    # ─── SAMPLE Operation (Non-Intrusive) ───────────────────────────

    def sample(self, device_index: int = 0) -> list[int]:
        """Perform SAMPLE operation on the specified device.

        Captures the current state of all pins into the boundary scan register
        without affecting device operation.

        NON-INTRUSIVE DESIGN:
        This implementation shifts safe BSR values (all outputs high-Z) into
        the boundary scan register during Shift-DR. Even though the TAP reset
        sequence unavoidably traverses UPDATE-DR, the safe values ensure that
        no output enable is changed, so FPGA IO states are never affected.

        The sequence is:
        1. Shift SAMPLE instruction to target device, BYPASS to others
        2. Shift DR: read out captured BSR data, shift in safe values
        3. Exit1-DR -> TAP Reset (UPDATE-DR is traversed but safe values
           make it a no-op for outputs)
        4. TAP Reset loads IDCODE by default, disconnecting BSR from IOs
        5. Go to Run-Test/Idle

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

        # Build the complete JTAG sequence for SAMPLE
        tms_bits, tdi_bits, bsr_read_offset = self._build_sample_sequence(
            device_index, bsdl
        )

        # Execute the entire sequence in one batch
        tdo_bits = self._batch_shift_bits(tdi_bits, tms_bits)

        # Extract BSR data from TDO
        bsr_bits = tdo_bits[bsr_read_offset:bsr_read_offset + bsdl.boundary_length]

        # TAP state is now Test-Logic-Reset (from the TAP reset we did)
        self._tap._state = TAPState.TEST_LOGIC_RESET

        # Go to Run-Test/Idle
        self._tap.goto_state(TAPState.RUN_TEST_IDLE)

        # Load BYPASS to all devices as final safety measure
        try:
            self._shift_bypass_all_batch()
        except Exception as e:
            logger.warning(f"BYPASS reload after SAMPLE failed: {e}")
            # Not critical since TAP reset already disconnected BSR

        logger.info(f"  Captured {len(bsr_bits)} BSR bits (non-intrusive, safe BSR values).")
        return bsr_bits

    def _build_sample_sequence(
        self, device_index: int, bsdl
    ) -> tuple[list[int], list[int], int]:
        """Build complete TMS/TDI bit sequence for SAMPLE operation.

        The sequence:
        1. Run-Test/Idle -> Shift-IR
        2. Shift IR: SAMPLE to target, BYPASS to others
        3. Update-IR -> Run-Test/Idle -> Shift-DR
        4. Shift DR: bypass bits before target, BSR of target, bypass after
        5. Exit1-DR -> TAP Reset (NOT Update-DR!)

        Returns:
            (tms_bits, tdi_bits, bsr_read_offset) tuple.
        """
        # ─── IR Shift Phase ───
        # Go to Shift-IR
        tms = list(self._tms_run_idle_to_shift_ir())
        tdi = [0] * len(tms)

        # Shift instructions for all devices
        # In JTAG, the device closest to TDO is shifted first
        # We need to iterate in the correct order for the physical chain
        for dev_idx, device in enumerate(self._chain.devices):
            if dev_idx == device_index:
                ir_value = bsdl.sample_opcode
                length = bsdl.instruction_length
            else:
                if device.bsdl_model is not None:
                    ir_value = device.bsdl_model.bypass_opcode
                    length = device.bsdl_model.instruction_length
                else:
                    ir_value = (1 << device.ir_length) - 1
                    length = device.ir_length

            for i in range(length):
                is_last_bit = (
                    dev_idx == len(self._chain.devices) - 1
                    and i == length - 1
                )
                if is_last_bit:
                    tms.append(1)  # Exit1-IR
                else:
                    tms.append(0)  # Stay in Shift-IR
                tdi.append((ir_value >> i) & 1)

        # Update-IR -> Run-Test/Idle
        tms.append(1)  # Update-IR
        tdi.append(0)
        tms.append(0)  # Run-Test/Idle
        tdi.append(0)

        # ─── DR Shift Phase ───
        # Go to Shift-DR
        tms.extend(self._tms_run_idle_to_shift_dr())
        tdi.extend([0] * len(self._tms_run_idle_to_shift_dr()))

        # BSR read offset = current position in TDO
        bsr_read_offset = len(tms)

        # Shift through bypass devices before target
        bits_before = device_index
        bits_after = len(self._chain.devices) - 1 - device_index

        for i in range(bits_before):
            tms.append(0)  # Stay in Shift-DR
            tdi.append(0)

        # Shift through target BSR - shift in safe values to ensure
        # that if UPDATE-DR occurs (unavoidable during TAP reset from
        # Exit1-DR), the BSR update cells will contain safe values that
        # keep all outputs high-Z. We use _build_safe_bsr() which sets
        # control cells to their disable values.
        #
        # IMPORTANT: Even though we do TAP reset after Shift-DR, the
        # TAP state machine traverses UPDATE-DR during the reset sequence
        # (Exit1-DR -> UPDATE-DR -> Select-DR -> Select-IR -> TLR).
        # If we shift in all 0s and a control cell's disable value is 1,
        # UPDATE-DR would temporarily enable that output, causing a glitch.
        # Using safe BSR values prevents this.
        safe_bsr = self._build_safe_bsr(bsdl)
        for i in range(bsdl.boundary_length):
            is_last_bsr = (i == bsdl.boundary_length - 1) and (bits_after == 0)
            if is_last_bsr:
                tms.append(1)  # Exit1-DR on last bit
            else:
                tms.append(0)  # Stay in Shift-DR
            tdi.append(safe_bsr[i] if i < len(safe_bsr) else 0)

        # Shift through bypass devices after target
        for i in range(bits_after):
            is_last = (i == bits_after - 1)
            if is_last:
                tms.append(1)  # Exit1-DR on last bit
            else:
                tms.append(0)  # Stay in Shift-DR
            tdi.append(0)

        # ─── TAP Reset Phase ───
        # After Shift-DR, the state is Exit1-DR. The TAP reset sequence
        # (5x TMS=1) traverses UPDATE-DR, but since we shifted in safe
        # BSR values, UPDATE-DR is a no-op (outputs remain high-Z).
        # The TAP reset then loads IDCODE by default, which disconnects
        # BSR from device pins entirely.
        tms.extend(self._tms_tap_reset())
        tdi.extend([0] * 5)

        return tms, tdi, bsr_read_offset

    # ─── EXTEST Operation ───────────────────────────────────────────

    def extest(self, device_index: int = 0, bsr_data: Optional[list[int]] = None) -> list[int]:
        """Perform EXTEST operation on the specified device.

        Drives pins according to the provided BSR data and captures
        pin input states. If no BSR data is provided, uses safe values
        (all outputs High-Z).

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

        # Build the complete JTAG sequence for EXTEST
        tms_bits, tdi_bits, bsr_read_offset = self._build_extest_sequence(
            device_index, bsdl, bsr_data
        )

        # Execute the entire sequence in one batch
        tdo_bits = self._batch_shift_bits(tdi_bits, tms_bits)

        # Extract captured BSR data from TDO
        captured_bits = tdo_bits[bsr_read_offset:bsr_read_offset + bsdl.boundary_length]

        # Update TAP state
        self._tap._state = TAPState.RUN_TEST_IDLE

        logger.info(f"  Captured {len(captured_bits)} BSR bits.")
        return captured_bits

    def _build_extest_sequence(
        self, device_index: int, bsdl, bsr_data: list[int]
    ) -> tuple[list[int], list[int], int]:
        """Build complete TMS/TDI bit sequence for EXTEST operation.

        The sequence:
        1. Run-Test/Idle -> Shift-IR
        2. Shift IR: EXTEST to target, BYPASS to others
        3. Update-IR -> Run-Test/Idle -> Shift-DR
        4. Shift DR: bypass bits before, BSR data, bypass after
        5. Exit1-DR -> Update-DR -> Run-Test/Idle

        Returns:
            (tms_bits, tdi_bits, bsr_read_offset) tuple.
        """
        # ─── IR Shift Phase ───
        tms = list(self._tms_run_idle_to_shift_ir())
        tdi = [0] * len(tms)

        for dev_idx, device in enumerate(self._chain.devices):
            if dev_idx == device_index:
                ir_value = bsdl.extest_opcode
                length = bsdl.instruction_length
            else:
                if device.bsdl_model is not None:
                    ir_value = device.bsdl_model.bypass_opcode
                    length = device.bsdl_model.instruction_length
                else:
                    ir_value = (1 << device.ir_length) - 1
                    length = device.ir_length

            for i in range(length):
                is_last_bit = (
                    dev_idx == len(self._chain.devices) - 1
                    and i == length - 1
                )
                if is_last_bit:
                    tms.append(1)  # Exit1-IR
                else:
                    tms.append(0)  # Stay in Shift-IR
                tdi.append((ir_value >> i) & 1)

        # Update-IR -> Run-Test/Idle
        tms.append(1)  # Update-IR
        tdi.append(0)
        tms.append(0)  # Run-Test/Idle
        tdi.append(0)

        # ─── DR Shift Phase ───
        tms.extend(self._tms_run_idle_to_shift_dr())
        tdi.extend([0] * len(self._tms_run_idle_to_shift_dr()))

        bsr_read_offset = len(tms)

        bits_before = device_index
        bits_after = len(self._chain.devices) - 1 - device_index

        # Bypass before target
        for i in range(bits_before):
            tms.append(0)
            tdi.append(0)

        # BSR data for target
        for i in range(bsdl.boundary_length):
            is_last_bsr = (i == bsdl.boundary_length - 1) and (bits_after == 0)
            if is_last_bsr:
                tms.append(1)  # Exit1-DR
            else:
                tms.append(0)  # Stay in Shift-DR
            tdi.append(bsr_data[i] if i < len(bsr_data) else 0)

        # Bypass after target
        for i in range(bits_after):
            is_last = (i == bits_after - 1)
            if is_last:
                tms.append(1)  # Exit1-DR
            else:
                tms.append(0)
            tdi.append(0)

        # Exit1-DR -> Update-DR -> Run-Test/Idle
        tms.append(1)  # Update-DR
        tdi.append(0)
        tms.append(0)  # Run-Test/Idle
        tdi.append(0)

        return tms, tdi, bsr_read_offset

    # ─── IR Shifting ────────────────────────────────────────────────

    def _shift_ir_chain(self, target_index: int, opcode: int, ir_length: int) -> None:
        """Shift instruction register for all devices in chain.

        Target device gets the specified opcode, all others get BYPASS.
        Uses batch operations for efficiency.
        """
        # Build IR shift sequence
        tms = list(self._tms_run_idle_to_shift_ir())
        tdi = [0] * len(tms)

        for dev_idx, device in enumerate(self._chain.devices):
            if dev_idx == target_index:
                ir_value = opcode
                length = ir_length
            else:
                if device.bsdl_model is not None:
                    ir_value = device.bsdl_model.bypass_opcode
                    length = device.bsdl_model.instruction_length
                else:
                    ir_value = (1 << device.ir_length) - 1
                    length = device.ir_length

            for i in range(length):
                is_last_bit = (
                    dev_idx == len(self._chain.devices) - 1
                    and i == length - 1
                )
                if is_last_bit:
                    tms.append(1)  # Exit1-IR
                else:
                    tms.append(0)  # Stay in Shift-IR
                tdi.append((ir_value >> i) & 1)

        # Update-IR -> Run-Test/Idle
        tms.append(1)  # Update-IR
        tdi.append(0)
        tms.append(0)  # Run-Test/Idle
        tdi.append(0)

        # Execute batch
        self._batch_shift_bits(tdi, tms)
        self._tap._state = TAPState.RUN_TEST_IDLE

    def _shift_bypass_all(self) -> None:
        """Shift BYPASS instruction to all devices in the chain.

        This is used after operations to disconnect the BSR from device pins.
        Uses batch operations for efficiency.
        """
        self._shift_bypass_all_batch()

    def _shift_bypass_all_batch(self) -> None:
        """Shift BYPASS instruction to all devices using batch operations."""
        if self._chain is None:
            return

        # Build IR shift sequence
        tms = list(self._tms_run_idle_to_shift_ir())
        tdi = [0] * len(tms)

        for dev_idx, device in enumerate(self._chain.devices):
            if device.bsdl_model is not None:
                ir_value = device.bsdl_model.bypass_opcode
                length = device.bsdl_model.instruction_length
            else:
                ir_value = (1 << device.ir_length) - 1  # All 1s for BYPASS
                length = device.ir_length

            for i in range(length):
                is_last_bit = (
                    dev_idx == len(self._chain.devices) - 1
                    and i == length - 1
                )
                if is_last_bit:
                    tms.append(1)  # Exit1-IR
                else:
                    tms.append(0)  # Stay in Shift-IR
                tdi.append((ir_value >> i) & 1)

        # Update-IR -> Run-Test/Idle
        tms.append(1)  # Update-IR
        tdi.append(0)
        tms.append(0)  # Run-Test/Idle
        tdi.append(0)

        # Execute batch
        self._batch_shift_bits(tdi, tms)
        self._tap._state = TAPState.RUN_TEST_IDLE

    # ─── Safe BSR Builder ───────────────────────────────────────────

    @staticmethod
    def _build_safe_bsr(bsdl) -> list[int]:
        """Build safe BSR data for EXTEST (all outputs high-Z).

        Uses safe values from BSDL boundary register definition.
        Output enables (control cells) are set to disable outputs.
        For control cells, we use the disable_value if available,
        otherwise fall back to safe_value.
        """
        bsr = [0] * bsdl.boundary_length

        for cell in bsdl.boundary_cells:
            if cell.cell_type in ("control", "controlr"):
                # Use disable_value to ensure output is disabled
                # If disable_value is not available, use safe_value
                # Default to 1 (typically disables output in Xilinx)
                if cell.disable_value is not None:
                    bsr[cell.index] = cell.disable_value
                elif cell.safe_value is not None:
                    bsr[cell.index] = cell.safe_value
                else:
                    bsr[cell.index] = 1
            else:
                # Use safe value from BSDL
                bsr[cell.index] = cell.safe_value if cell.safe_value is not None else 0

        return bsr
