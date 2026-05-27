# Xilinx FPGA Boundary Scan Tool

A Python-based JTAG boundary scan tool for Xilinx FPGAs, with support for dual-TAP devices like Zynq 7000 (XC7Z020).

## Features

- **Dual-TAP IDCODE Reading** - Supports Zynq PS+PL dual TAP architecture
- **SAMPLE Operation** - Capture pin states without affecting device operation
- **EXTEST Operation** - Drive and capture pin states (with safe mode)
- **BSDL Parser** - Parse BSDL files for boundary register definitions
- **TopJTAG-style PyQt6 UI** - Professional GUI with device chain, pin states, BSR register views

## Supported Adapters

| Adapter | Library | DLL Required |
|---------|---------|-------------|
| Segger J-Link | pylink-square | JLink_x64.dll |
| FTDI (pyftdi) | pyftdi | None (uses libusb) |
| FTDI (ftd2xx) | ftd2xx | ftd2xx.dll |

## Quick Start

### 1. Install uv (if not already installed)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

### 2. Setup project

```powershell
cd xilinx-bscan
uv sync
```

### 3. Place your DLL

For **J-Link** users: Copy `JLink_x64.dll` to the `upload/` folder:

```powershell
mkdir upload  # if not exists
copy JLink_x64.dll upload\
```

Or set the DLL path in the UI adapter bar, or set environment variable:

```powershell
set JLINK_PATH=D:\path\to\JLink_x64.dll
```

### 4. Run

```powershell
uv run xilinx-bscan
```

## Project Structure

```
xilinx-bscan/
├── pyproject.toml              # uv project config
├── README.md
├── upload/                     # Place DLLs here (JLink_x64.dll, etc.)
├── data/
│   └── bsdl/
│       └── xc7z020_clg400.bsdl
└── src/xilinx_bscan/
    ├── main.py                 # Entry point
    ├── core/
    │   ├── jtag.py             # JTAG engine
    │   ├── tap.py              # TAP controller state machine
    │   └── chain.py            # JTAG chain management
    ├── adapter/
    │   ├── base.py             # Abstract adapter interface
    │   ├── jlink_adapter.py    # J-Link adapter (pylink-square)
    │   ├── ftdi_adapter.py     # FTDI adapter (pyftdi)
    │   └── ftd2xx_adapter.py   # FTDI adapter (ftd2xx)
    ├── operation/
    │   ├── idcode.py           # IDCODE read operation
    │   ├── sample.py           # SAMPLE operation
    │   └── extest.py           # EXTEST operation
    ├── bsdl/
    │   ├── model.py            # BSDL data models
    │   └── parser.py           # BSDL file parser
    └── ui/
        └── main_window.py      # PyQt6 main window
```

## XC7Z020 Dual TAP Architecture

The Zynq XC7Z020 has two TAP controllers in the JTAG chain:

| TAP | IR Length | IDCODE Opcode | Expected IDCODE |
|-----|-----------|---------------|-----------------|
| PS (ARM DAP) | 4 bits | 0xE (1110) | 0x4BA00477 |
| PL (FPGA) | 6 bits | 0x09 (001001) | 0x03727093 |

## License

MIT
