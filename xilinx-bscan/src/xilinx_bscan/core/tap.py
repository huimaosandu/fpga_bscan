"""
TAP (Test Access Port) Controller - JTAG state machine implementation.

Implements the 16-state IEEE 1149.1 TAP controller state machine
and provides methods for state transitions and data shifting.
"""

from __future__ import annotations

import enum
import logging
from typing import Optional

from ..adapter.base import JTAGAdapter

logger = logging.getLogger(__name__)


class TAPState(enum.Enum):
    """IEEE 1149.1 TAP Controller States."""
    TEST_LOGIC_RESET = "Test-Logic-Reset"
    RUN_TEST_IDLE = "Run-Test/Idle"
    SELECT_DR_SCAN = "Select-DR-Scan"
    CAPTURE_DR = "Capture-DR"
    SHIFT_DR = "Shift-DR"
    EXIT1_DR = "Exit1-DR"
    PAUSE_DR = "Pause-DR"
    EXIT2_DR = "Exit2-DR"
    UPDATE_DR = "Update-DR"
    SELECT_IR_SCAN = "Select-IR-Scan"
    CAPTURE_IR = "Capture-IR"
    SHIFT_IR = "Shift-IR"
    EXIT1_IR = "Exit1-IR"
    PAUSE_IR = "Pause-IR"
    EXIT2_IR = "Exit2-IR"
    UPDATE_IR = "Update-IR"


# TAP state transition table: (current_state, tms) -> next_state
_TAP_TRANSITIONS = {
    (TAPState.TEST_LOGIC_RESET, 0): TAPState.RUN_TEST_IDLE,
    (TAPState.TEST_LOGIC_RESET, 1): TAPState.TEST_LOGIC_RESET,
    (TAPState.RUN_TEST_IDLE, 0): TAPState.RUN_TEST_IDLE,
    (TAPState.RUN_TEST_IDLE, 1): TAPState.SELECT_DR_SCAN,
    (TAPState.SELECT_DR_SCAN, 0): TAPState.CAPTURE_DR,
    (TAPState.SELECT_DR_SCAN, 1): TAPState.SELECT_IR_SCAN,
    (TAPState.CAPTURE_DR, 0): TAPState.SHIFT_DR,
    (TAPState.CAPTURE_DR, 1): TAPState.EXIT1_DR,
    (TAPState.SHIFT_DR, 0): TAPState.SHIFT_DR,
    (TAPState.SHIFT_DR, 1): TAPState.EXIT1_DR,
    (TAPState.EXIT1_DR, 0): TAPState.PAUSE_DR,
    (TAPState.EXIT1_DR, 1): TAPState.UPDATE_DR,
    (TAPState.PAUSE_DR, 0): TAPState.PAUSE_DR,
    (TAPState.PAUSE_DR, 1): TAPState.EXIT2_DR,
    (TAPState.EXIT2_DR, 0): TAPState.PAUSE_DR,
    (TAPState.EXIT2_DR, 1): TAPState.UPDATE_DR,
    (TAPState.UPDATE_DR, 0): TAPState.RUN_TEST_IDLE,
    (TAPState.UPDATE_DR, 1): TAPState.SELECT_DR_SCAN,
    (TAPState.SELECT_IR_SCAN, 0): TAPState.CAPTURE_IR,
    (TAPState.SELECT_IR_SCAN, 1): TAPState.TEST_LOGIC_RESET,
    (TAPState.CAPTURE_IR, 0): TAPState.SHIFT_IR,
    (TAPState.CAPTURE_IR, 1): TAPState.EXIT1_IR,
    (TAPState.SHIFT_IR, 0): TAPState.SHIFT_IR,
    (TAPState.SHIFT_IR, 1): TAPState.EXIT1_IR,
    (TAPState.EXIT1_IR, 0): TAPState.PAUSE_IR,
    (TAPState.EXIT1_IR, 1): TAPState.UPDATE_IR,
    (TAPState.PAUSE_IR, 0): TAPState.PAUSE_IR,
    (TAPState.PAUSE_IR, 1): TAPState.EXIT2_IR,
    (TAPState.EXIT2_IR, 0): TAPState.PAUSE_IR,
    (TAPState.EXIT2_IR, 1): TAPState.UPDATE_IR,
    (TAPState.UPDATE_IR, 0): TAPState.RUN_TEST_IDLE,
    (TAPState.UPDATE_IR, 1): TAPState.SELECT_DR_SCAN,
}


# Optimal TMS sequence from RUN_TEST_IDLE to each target state
_PATH_TO_STATE = {
    TAPState.TEST_LOGIC_RESET: [1, 1, 1, 1, 1],  # 5 TMS=1 from any state
    TAPState.SHIFT_DR: [1, 0, 0],        # Run-Idle -> Select-DR -> Capture-DR -> Shift-DR
    TAPState.SHIFT_IR: [1, 1, 0, 0],     # Run-Idle -> Select-DR -> Select-IR -> Capture-IR -> Shift-IR
    TAPState.UPDATE_DR: [1, 1],           # From Exit1-DR -> Update-DR (via Shift-DR -> Exit1-DR)
    TAPState.UPDATE_IR: [1, 1],           # From Exit1-IR -> Update-IR
    TAPState.RUN_TEST_IDLE: [0],          # From Update-DR/IR or from Run-Idle itself
}


class TAPController:
    """JTAG TAP Controller state machine.

    Manages TAP state transitions and tracks the current state.
    """

    def __init__(self, adapter: JTAGAdapter):
        self._adapter = adapter
        self._state = TAPState.TEST_LOGIC_RESET

    @property
    def state(self) -> TAPState:
        return self._state

    def reset(self) -> None:
        """Reset TAP to Test-Logic-Reset state (5 TMS=1)."""
        for _ in range(5):
            self._adapter.shift_tms_tdi(1, 0)
        self._state = TAPState.TEST_LOGIC_RESET
        logger.debug("TAP reset -> Test-Logic-Reset")

    def shift_tms(self, tms: int) -> None:
        """Shift one TMS bit and update state."""
        self._state = _TAP_TRANSITIONS[(self._state, tms)]
        self._adapter.shift_tms_tdi(tms, 0)
        logger.debug(f"TMS={tms} -> {self._state.value}")

    def goto_state(self, target: TAPState) -> None:
        """Transition to the specified TAP state.

        Handles common transitions efficiently, especially from
        intermediate states like EXIT1_DR/EXIT1_IR.
        """
        if self._state == target:
            return

        # Handle common intermediate states directly
        if self._state == TAPState.EXIT1_DR:
            if target == TAPState.UPDATE_DR:
                self.shift_tms(1)  # EXIT1_DR -> UPDATE_DR
                return
            elif target == TAPState.PAUSE_DR:
                self.shift_tms(0)  # EXIT1_DR -> PAUSE_DR
                return
            elif target == TAPState.RUN_TEST_IDLE:
                self.shift_tms(1)  # EXIT1_DR -> UPDATE_DR
                self.shift_tms(0)  # UPDATE_DR -> RUN_TEST_IDLE
                return

        if self._state == TAPState.EXIT1_IR:
            if target == TAPState.UPDATE_IR:
                self.shift_tms(1)  # EXIT1_IR -> UPDATE_IR
                return
            elif target == TAPState.PAUSE_IR:
                self.shift_tms(0)  # EXIT1_IR -> PAUSE_IR
                return
            elif target == TAPState.RUN_TEST_IDLE:
                self.shift_tms(1)  # EXIT1_IR -> UPDATE_IR
                self.shift_tms(0)  # UPDATE_IR -> RUN_TEST_IDLE
                return

        if self._state == TAPState.UPDATE_DR:
            if target == TAPState.RUN_TEST_IDLE:
                self.shift_tms(0)  # UPDATE_DR -> RUN_TEST_IDLE
                return
            elif target == TAPState.SELECT_DR_SCAN:
                self.shift_tms(1)  # UPDATE_DR -> SELECT_DR_SCAN
                return

        if self._state == TAPState.UPDATE_IR:
            if target == TAPState.RUN_TEST_IDLE:
                self.shift_tms(0)  # UPDATE_IR -> RUN_TEST_IDLE
                return
            elif target == TAPState.SELECT_DR_SCAN:
                self.shift_tms(1)  # UPDATE_IR -> SELECT_DR_SCAN
                return

        # For other states, go to a known state first
        if self._state not in (TAPState.RUN_TEST_IDLE, TAPState.TEST_LOGIC_RESET):
            self.reset()

        if self._state == TAPState.TEST_LOGIC_RESET and target != TAPState.TEST_LOGIC_RESET:
            self.shift_tms(0)  # TLR -> Run-Test/Idle

        if self._state == target:
            return

        # Now from Run-Test/Idle, navigate to target
        if target == TAPState.RUN_TEST_IDLE:
            return

        if target == TAPState.TEST_LOGIC_RESET:
            self.reset()
            return

        if target == TAPState.SHIFT_DR:
            tms_seq = [1, 0, 0]
        elif target == TAPState.SHIFT_IR:
            tms_seq = [1, 1, 0, 0]
        elif target == TAPState.CAPTURE_DR:
            tms_seq = [1, 0]
        elif target == TAPState.CAPTURE_IR:
            tms_seq = [1, 1, 0]
        elif target == TAPState.UPDATE_DR:
            tms_seq = [1, 0, 0, 1, 1]
        elif target == TAPState.UPDATE_IR:
            tms_seq = [1, 1, 0, 0, 1, 1]
        elif target == TAPState.PAUSE_DR:
            tms_seq = [1, 0, 0, 1, 0]
        elif target == TAPState.PAUSE_IR:
            tms_seq = [1, 1, 0, 0, 1, 0]
        else:
            self.reset()
            if target != TAPState.TEST_LOGIC_RESET:
                self.shift_tms(0)
                self.goto_state(target)
            return

        for tms in tms_seq:
            self.shift_tms(tms)

    def shift_dr(self, tdi_bits: list[int], exit_after: bool = True) -> list[int]:
        """Shift data through DR register.

        Must be in SHIFT_DR state before calling.

        Args:
            tdi_bits: List of TDI bits to shift in.
            exit_after: If True, transition to Update-DR after shifting.

        Returns:
            List of TDO bits shifted out.
        """
        if self._state != TAPState.SHIFT_DR:
            raise RuntimeError(f"Must be in SHIFT_DR state, current: {self._state.value}")

        tdo_bits = []
        for i, tdi in enumerate(tdi_bits):
            if exit_after and i == len(tdi_bits) - 1:
                tdo = self._adapter.shift_tms_tdi(1, tdi)  # Exit1-DR
                self._state = TAPState.EXIT1_DR
            else:
                tdo = self._adapter.shift_tms_tdi(0, tdi)
            tdo_bits.append(tdo)

        if exit_after:
            self.goto_state(TAPState.UPDATE_DR)
            self.goto_state(TAPState.RUN_TEST_IDLE)

        return tdo_bits

    def shift_ir(self, tdi_bits: list[int], exit_after: bool = True) -> list[int]:
        """Shift instruction through IR register.

        Must be in SHIFT_IR state before calling.

        Args:
            tdi_bits: List of TDI bits to shift in.
            exit_after: If True, transition to Update-IR after shifting.

        Returns:
            List of TDO bits shifted out.
        """
        if self._state != TAPState.SHIFT_IR:
            raise RuntimeError(f"Must be in SHIFT_IR state, current: {self._state.value}")

        tdo_bits = []
        for i, tdi in enumerate(tdi_bits):
            if exit_after and i == len(tdi_bits) - 1:
                tdo = self._adapter.shift_tms_tdi(1, tdi)  # Exit1-IR
                self._state = TAPState.EXIT1_IR
            else:
                tdo = self._adapter.shift_tms_tdi(0, tdi)
            tdo_bits.append(tdo)

        if exit_after:
            self.goto_state(TAPState.UPDATE_IR)
            self.goto_state(TAPState.RUN_TEST_IDLE)

        return tdo_bits
