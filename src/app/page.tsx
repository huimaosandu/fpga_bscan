'use client'

import { useState } from 'react'

// ========== Data ==========

const PROJECT_TREE = `xilinx-bscan/
├── pyproject.toml              # uv项目配置
├── uv.lock                     # uv锁文件
├── data/
│   └── bsdl/
│       └── xc7z020_clg400.bsdl # XC7Z020 BSDL文件
├── src/
│   └── xilinx_bscan/
│       ├── __init__.py         # 包初始化
│       ├── main.py             # 入口点
│       ├── core/
│       │   ├── __init__.py
│       │   ├── jtag.py         # JTAG引擎(高层操作)
│       │   ├── tap.py          # TAP状态机(16状态)
│       │   └── chain.py        # JTAG链管理(多设备)
│       ├── bsdl/
│       │   ├── __init__.py
│       │   ├── model.py        # BSDL数据模型
│       │   └── parser.py       # BSDL文件解析器
│       ├── adapter/
│       │   ├── __init__.py
│       │   ├── base.py         # 适配器抽象接口
│       │   ├── ftdi_adapter.py # FTDI适配器(pyftdi/libusb)
│       │   ├── jlink_adapter.py# J-Link适配器(pylink)
│       │   └── ftd2xx_adapter.py# FTDI适配器(ftd2xx.dll)⚠️可选
│       ├── operation/
│       │   ├── __init__.py
│       │   ├── idcode.py       # IDCODE读取(单TAP/双TAP)
│       │   ├── sample.py       # SAMPLE操作(捕获引脚)
│       │   └── extest.py       # EXTEST操作(驱动+捕获)
│       └── ui/
│           ├── __init__.py
│           └── main_window.py  # PyQt6主窗口
└── tests/                      # 测试目录`

const FILE_CONTENTS: Record<string, { lang: string; content: string; desc: string }> = {
  'pyproject.toml': {
    lang: 'toml',
    desc: 'uv项目配置文件，定义依赖和入口',
    content: `[project]
name = "xilinx-bscan"
version = "0.1.0"
description = "Xilinx FPGA Boundary Scan Tool"
requires-python = ">=3.10"
dependencies = [
    "pyqt6>=6.6.0",
    "pyftdi>=0.55.0",
    "pylink-square>=0.12.0",
]

[project.optional-dependencies]
ftd2xx = ["ftd2xx>=1.3.0"]

[project.scripts]
xilinx-bscan = "xilinx_bscan.main:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"`
  },
  'core/tap.py': {
    lang: 'python',
    desc: 'TAP控制器 - IEEE 1149.1 16状态状态机实现',
    content: `class TAPState(enum.Enum):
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

class TAPController:
    """JTAG TAP Controller state machine."""
    def reset(self): ...           # 5x TMS=1 -> TLR
    def goto_state(self, target): ... # 导航到目标状态
    def shift_dr(self, bits): ...  # Shift DR数据
    def shift_ir(self, bits): ...  # Shift IR指令`
  },
  'core/jtag.py': {
    lang: 'python',
    desc: 'JTAG引擎 - 高层操作(IDCODE/SAMPLE/EXTEST)',
    content: `class JTAGEngine:
    """High-level JTAG operations engine."""
    def connect(self): ...
    def disconnect(self): ...
    def detect_chain(self, max_devices=16) -> JTAGChain: ...
    def read_idcode_dual_tap(self) -> dict: ...
        # 读取Zynq双TAP IDCODE:
        # PS TAP (ARM DAP): IR=4bit, IDCODE opcode=0xE
        # PL TAP (FPGA):    IR=6bit, IDCODE opcode=0x09
    def sample(self, device_index=0) -> list[int]: ...
    def extest(self, device_index=0, bsr_data=None) -> list[int]: ...`
  },
  'core/chain.py': {
    lang: 'python',
    desc: 'JTAG链管理 - 多设备链拓扑',
    content: `class ChainDevice:
    """Chain中单个设备"""
    idcode: int
    ir_length: int = 6  # Xilinx PL TAP默认
    bsdl_model: Optional[BSDLModel] = None

class JTAGChain:
    """JTAG链管理"""
    devices: list[ChainDevice]
    def add_device_from_idcode(self, idcode): ...
    def load_bsdl(self, device_index, bsdl_model): ...

# XC7Z020已知IDCODE:
# PL TAP: 0x03727093 (Xilinx)
# PS TAP: 0x4BA00477 (ARM DAP)`
  },
  'bsdl/parser.py': {
    lang: 'python',
    desc: 'BSDL文件解析器 - 解析IEEE 1149.1 BSDL',
    content: `class BSDLParser:
    """Parses BSDL files into BSDLModel."""
    def parse_file(self, filepath) -> BSDLModel: ...
    def parse_string(self, content) -> BSDLModel: ...

# 解析内容:
# - entity名称, package名称
# - 端口定义 (in/out/inout/linkage)
# - PIN_MAP (引脚映射)
# - INSTRUCTION_LENGTH (IR长度=6)
# - INSTRUCTION_OPCODE (IDCODE=001001, EXTEST=100110, SAMPLE=000001, ...)
# - IDCODE_REGISTER (XXXX001101110010011100001001001)
# - BOUNDARY_LENGTH (1077)
# - BOUNDARY_REGISTER (1077个边界单元定义)`
  },
  'adapter/ftdi_adapter.py': {
    lang: 'python',
    desc: 'FTDI适配器 - 使用pyftdi(libusb)，无需DLL',
    content: `class FTDIAdapter(JTAGAdapter):
    """FTDI JTAG适配器 - 使用pyftdi，无需ftd2xx.dll"""
    def __init__(self, url="ftdi://ftdi:2232/1"): ...
    def open(self): ...   # 配置MPSSE模式
    def close(self): ...
    def shift_tms_tdi(self, tms, tdi) -> int: ...
    def shift_tdi_bytes(self, data, tms_exit) -> bytes: ...
    def set_frequency(self, freq_hz): ...

# 引脚映射 (MPSSE):
# AD0 = TCK, AD1 = TDI, AD2 = TDO, AD3 = TMS`
  },
  'adapter/jlink_adapter.py': {
    lang: 'python',
    desc: 'J-Link适配器 - 使用pylink-square + JLink_x64.dll',
    content: `class JLinkAdapter(JTAGAdapter):
    """J-Link适配器 - 使用JLink_x64.dll"""
    def __init__(self, serial_no=None, ip_addr=None): ...
    def open(self): ...  # 配置JTAG接口
    def close(self): ...
    def shift_tms_tdi(self, tms, tdi) -> int: ...
    def shift_tdi_bytes(self, data, tms_exit) -> bytes: ...`
  },
  'adapter/ftd2xx_adapter.py': {
    lang: 'python',
    desc: 'FTDI适配器(ftd2xx.dll) - Windows可选方案',
    content: `class FTD2XXAdapter(JTAGAdapter):
    """FTDI适配器 - 使用ftd2xx.dll (Windows, 可选)"""
    # ⚠️ 此适配器为可选方案
    # 推荐使用FTDIAdapter(pyftdi)，无需DLL
    # ftd2xx.dll仅Windows可用`
  },
  'operation/idcode.py': {
    lang: 'python',
    desc: 'IDCODE读取 - 支持单TAP和Zynq双TAP',
    content: `class IDCodeReader:
    def read_chain(self, max_devices=16) -> list[IDCodeResult]: ...
    def read_dual_tap(self) -> DualTAPIDCodeResult: ...
        # Zynq双TAP:
        # PS TAP (ARM DAP): IR=4bit, IDCODE=0b1110
        # PL TAP (FPGA):    IR=6bit, IDCODE=0b001001
    def verify_idcode(self, expected, device_index=0) -> bool: ...

# IDCODE解码 (32位):
# Bit 0:    必须为1 (IEEE 1149.1)
# Bit 1-11: 厂商ID (Xilinx=0x049, ARM=0x23B)
# Bit 12-27: 部件号
# Bit 28-31: 版本号`
  },
  'operation/sample.py': {
    lang: 'python',
    desc: 'SAMPLE操作 - 非侵入式捕获引脚状态(安全PRELOAD)',
    content: `class SampleOperation:
    """SAMPLE - 捕获引脚状态，不影响器件工作"""
    def execute(self, device_index=0) -> SampleResult: ...
    def execute_and_print(self, device_index=0) -> SampleResult: ...

# SAMPLE流程(修复:安全值预加载+BYPASS恢复):
# 1. 构建安全BSR数据(控制cell=1=高阻,数据cell=safe值)
# 2. Shift IR: SAMPLE指令 (000001)
# 3. Shift DR: 移入安全BSR值 + 读出捕获的BSR数据
# 4. Update-DR: 安全值写入BSR更新锁存器(输出保持高阻)
# 5. Shift IR: BYPASS指令 → 断开BSR,恢复正常工作
# ⚠️ 修复: 原先移入全0导致控制cell=0(使能输出),影响FPGA!
# ⚠️ 修复: 原先未加载BYPASS,BSR保持连接可能干扰引脚!`
  },
  'operation/extest.py': {
    lang: 'python',
    desc: 'EXTEST操作 - 驱动输出+捕获输入',
    content: `class ExtestOperation:
    """EXTEST - 驱动输出引脚并捕获输入引脚"""
    def execute(self, device_index=0, bsr_data=None) -> ExtestResult: ...
    def execute_with_pin_value(self, port_name, value, ...): ...
    def execute_all_highz(self, device_index=0) -> ExtestResult: ...

# EXTEST流程:
# 1. 构建安全BSR数据(默认所有输出High-Z)
# 2. Shift IR: EXTEST指令 (100110)
# 3. Shift DR: 写入BSR数据并捕获当前值
# 4. 解码捕获的BSR: 使用BSDL模型
# ⚠️ EXTEST会驱动引脚!请确保安全值`
  },
  'ui/main_window.py': {
    lang: 'python',
    desc: 'PyQt6主窗口 - 仿TopJTAG UI + 实时波形',
    content: `class MainWindow(QMainWindow):
    """TopJTAG风格边界扫描UI + 实时波形"""
    # 布局:
    # 顶部: 适配器栏 (类型/DLL/频率/连接/指令/自动采样间隔)
    # 左侧: 设备链树 + BSDL面板 + 引脚定义(右键添加波形)
    # 右侧: 动态波形(逻辑分析仪,红色时间游标,自动滚动)
    # 底部: 日志控制台

    # 关键修复:
    # - SAMPLE使用安全BSR预加载,防止改变FPGA IO状态
    # - 采样后自动加载BYPASS指令,断开BSR恢复FPGA正常
    # - 波形渲染器添加红色时间游标显示当前采样位置
    # - TAP状态机正确跟踪EXIT1→UPDATE状态转换`
  }
}

const FTD2XX_ANALYSIS = {
  title: "ftd2xx.dll 分析结论",
  verdict: "ftd2xx.dll 是【可选】的，推荐不使用",
  details: [
    {
      label: "ftd2xx.dll 是什么",
      content: "ftd2xx.dll 是 FTDI 公司提供的官方驱动动态链接库，用于通过 USB 与 FTDI 芯片(FT2232H/FT4232H/FT232H)通信。从您提供的导出函数列表可以看到，它包含 FT_Open、FT_Close、FT_Read、FT_Write、FT_SetBitMode 等函数，用于设备管理和MPSSE模式控制。TopJTAG Probe 使用它来驱动 FTDI JTAG 适配器。"
    },
    {
      label: "JLink_x64.dll 是什么",
      content: "JLink_x64.dll 是 Segger 公司的 J-Link 调试探针的SDK动态链接库。从导出函数列表可以看到 JLINK_Clock、JLINK_Connect、JLINK_ClrTCK、JLINK_SetTDI 等JTAG底层控制函数。如果使用 J-Link 适配器，则需要此DLL。"
    },
    {
      label: "为什么可以不用 ftd2xx.dll",
      content: "本工程提供了 pyftdi 方案（基于 libusb），它可以完全替代 ftd2xx.dll 的功能。pyftdi 是跨平台的，不需要任何DLL，且开源免费。功能对比：pyftdi 支持所有 ftd2xx.dll 的 JTAG 相关功能（MPSSE模式、频率设置、数据传输），且在 Linux/macOS/Windows 上均可运行。"
    },
    {
      label: "何时需要 ftd2xx.dll",
      content: "仅当以下情况才需要：1) 你在 Windows 上运行且 FTDI 官方驱动更稳定；2) 某些 FTDI 克隆芯片仅兼容官方驱动；3) 需要使用 FTDI 的 COM 端口模式（非JTAG）。否则，推荐使用 pyftdi 方案。"
    },
    {
      label: "何时需要 JLink_x64.dll",
      content: "如果你使用 Segger J-Link 调试探针作为 JTAG 适配器，则需要 JLink_x64.dll。J-Link 是专业级调试器，支持更高时钟速率和更多功能，但需要购买硬件和软件许可证。如果你只使用 FTDI 适配器，则不需要此DLL。"
    },
    {
      label: "最终建议",
      content: "默认使用 pyftdi（无需任何DLL）。ftd2xx.dll 作为可选依赖提供（pip install ftd2xx），仅 Windows 用户在需要时安装。JLink_x64.dll 仅在拥有 J-Link 硬件时需要。pyproject.toml 中 ftd2xx 已配置为 optional-dependencies，不会默认安装。"
    }
  ]
}

const BSDL_INFO = {
  entity: "XC7Z020_CLG400",
  ir_length: 6,
  boundary_length: 1077,
  instructions: {
    "IDCODE": "001001",
    "BYPASS": "111111",
    "EXTEST": "100110",
    "SAMPLE": "000001",
    "PRELOAD": "000001",
    "HIGHZ": "001010",
    "USERCODE": "001000",
  },
  idcode_register: "XXXX001101110010011100001001001",
  expected_pl_idcode: "0x03727093",
  expected_ps_idcode: "0x4BA00477",
  dual_tap: {
    ps_tap: { name: "ARM DAP (PS)", ir_length: 4, idcode_opcode: "0b1110 (0xE)", bypass_opcode: "0b1111 (0xF)" },
    pl_tap: { name: "FPGA (PL)", ir_length: 6, idcode_opcode: "0b001001 (0x09)", bypass_opcode: "0b111111 (0x3F)" },
  }
}

// ========== Components ==========

function SectionTitle({ children, id }: { children: React.ReactNode; id: string }) {
  return (
    <h2 id={id} className="text-2xl font-bold mt-10 mb-4 text-gray-800 border-b-2 border-emerald-500 pb-2">
      {children}
    </h2>
  )
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  return (
    <pre className="bg-gray-900 text-gray-100 rounded-lg p-4 overflow-x-auto text-sm leading-relaxed font-mono">
      <code>{code}</code>
    </pre>
  )
}

function InfoCard({ title, items }: { title: string; items: { label: string; content: string }[] }) {
  return (
    <div className="bg-white rounded-xl shadow-md border border-gray-200 overflow-hidden">
      <div className="bg-gradient-to-r from-emerald-600 to-teal-600 px-6 py-3">
        <h3 className="text-lg font-bold text-white">{title}</h3>
      </div>
      <div className="p-4 space-y-3">
        {items.map((item, i) => (
          <div key={i} className="border-b border-gray-100 pb-3 last:border-0">
            <div className="font-semibold text-emerald-700 text-sm">{item.label}</div>
            <div className="text-gray-600 text-sm mt-1 leading-relaxed">{item.content}</div>
          </div>
        ))}
      </div>
    </div>
  )
}

function FileExplorer({ files, onSelect }: { files: string[]; onSelect: (f: string) => void }) {
  const [selected, setSelected] = useState<string>('')
  return (
    <div className="flex flex-wrap gap-2">
      {files.map(f => (
        <button
          key={f}
          onClick={() => { setSelected(f); onSelect(f) }}
          className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-all ${
            selected === f
              ? 'bg-emerald-600 text-white shadow-md'
              : 'bg-gray-100 text-gray-700 hover:bg-emerald-50 hover:text-emerald-700'
          }`}
        >
          📄 {f}
        </button>
      ))}
    </div>
  )
}

function BSDLTable() {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm border-collapse">
        <thead>
          <tr className="bg-emerald-600 text-white">
            <th className="px-4 py-2 text-left">属性</th>
            <th className="px-4 py-2 text-left">值</th>
            <th className="px-4 py-2 text-left">说明</th>
          </tr>
        </thead>
        <tbody>
          <tr className="bg-gray-50"><td className="px-4 py-2 font-mono">Entity</td><td className="px-4 py-2 font-mono">{BSDL_INFO.entity}</td><td className="px-4 py-2">器件型号</td></tr>
          <tr><td className="px-4 py-2 font-mono">IR Length</td><td className="px-4 py-2 font-mono">{BSDL_INFO.ir_length}</td><td className="px-4 py-2">指令寄存器位数</td></tr>
          <tr className="bg-gray-50"><td className="px-4 py-2 font-mono">BSR Length</td><td className="px-4 py-2 font-mono">{BSDL_INFO.boundary_length}</td><td className="px-4 py-2">边界扫描寄存器位数</td></tr>
          <tr><td className="px-4 py-2 font-mono">PL IDCODE</td><td className="px-4 py-2 font-mono text-emerald-600">{BSDL_INFO.expected_pl_idcode}</td><td className="px-4 py-2">FPGA PL TAP期望IDCODE</td></tr>
          <tr className="bg-gray-50"><td className="px-4 py-2 font-mono">PS IDCODE</td><td className="px-4 py-2 font-mono text-blue-600">{BSDL_INFO.expected_ps_idcode}</td><td className="px-4 py-2">ARM DAP PS TAP期望IDCODE</td></tr>
        </tbody>
      </table>

      <h4 className="font-bold mt-6 mb-2 text-gray-700">指令操作码</h4>
      <table className="w-full text-sm border-collapse">
        <thead>
          <tr className="bg-gray-700 text-white">
            <th className="px-4 py-2 text-left">指令</th>
            <th className="px-4 py-2 text-left">操作码(二进制)</th>
            <th className="px-4 py-2 text-left">目标寄存器</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(BSDL_INFO.instructions).map(([name, opcode], i) => (
            <tr key={name} className={i % 2 === 0 ? 'bg-gray-50' : ''}>
              <td className="px-4 py-2 font-mono font-semibold">{name}</td>
              <td className="px-4 py-2 font-mono">{opcode}</td>
              <td className="px-4 py-2 text-gray-600">
                {name === 'IDCODE' || name === 'USERCODE' ? 'DEVICE_ID' :
                 name === 'BYPASS' || name === 'HIGHZ' ? 'BYPASS' :
                 'BOUNDARY'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h4 className="font-bold mt-6 mb-2 text-gray-700">双TAP配置 (XC7Z020 Zynq)</h4>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="bg-blue-50 border border-blue-200 rounded-lg p-4">
          <div className="font-bold text-blue-700 mb-2">PS TAP (ARM DAP)</div>
          <div className="text-sm space-y-1">
            <div>IR长度: <span className="font-mono">{BSDL_INFO.dual_tap.ps_tap.ir_length}</span></div>
            <div>IDCODE操作码: <span className="font-mono">{BSDL_INFO.dual_tap.ps_tap.idcode_opcode}</span></div>
            <div>BYPASS操作码: <span className="font-mono">{BSDL_INFO.dual_tap.ps_tap.bypass_opcode}</span></div>
          </div>
        </div>
        <div className="bg-emerald-50 border border-emerald-200 rounded-lg p-4">
          <div className="font-bold text-emerald-700 mb-2">PL TAP (FPGA)</div>
          <div className="text-sm space-y-1">
            <div>IR长度: <span className="font-mono">{BSDL_INFO.dual_tap.pl_tap.ir_length}</span></div>
            <div>IDCODE操作码: <span className="font-mono">{BSDL_INFO.dual_tap.pl_tap.idcode_opcode}</span></div>
            <div>BYPASS操作码: <span className="font-mono">{BSDL_INFO.dual_tap.pl_tap.bypass_opcode}</span></div>
          </div>
        </div>
      </div>
    </div>
  )
}

function ArchitectureDiagram() {
  return (
    <div className="bg-gray-900 rounded-xl p-6 text-gray-100 font-mono text-sm overflow-x-auto">
      <pre>{`
┌──────────────────────────────────────────────────────────────┐
│                    PyQt6 UI (main_window.py)                 │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌────────────────┐ │
│  │  IDCODE  │ │  SAMPLE  │ │  EXTEST  │ │  BSR Register  │ │
│  │   Tab    │ │   Tab    │ │   Tab    │ │     Tab        │ │
│  └────┬─────┘ └────┬─────┘ └────┬─────┘ └───────┬────────┘ │
│       │             │             │                │          │
├───────┴─────────────┴─────────────┴────────────────┴──────────┤
│                    Operation Layer                            │
│  ┌──────────┐  ┌──────────────┐  ┌──────────────────────┐   │
│  │ IDCodeR. │  │ SampleOper.  │  │   ExtestOperation    │   │
│  │read_chain│  │   execute()  │  │execute()/highz()/pin │   │
│  │dual_tap  │  │              │  │                      │   │
│  └────┬─────┘  └──────┬───────┘  └──────────┬───────────┘   │
│       │               │                      │               │
├───────┴───────────────┴──────────────────────┴───────────────┤
│                    JTAG Engine (core/)                        │
│  ┌──────────────────────────────────────────────────────┐   │
│  │                    JTAGEngine                         │   │
│  │  detect_chain() / read_idcode_dual_tap()             │   │
│  │  sample() / extest()                                 │   │
│  └────────┬──────────────────────────────┬──────────────┘   │
│           │                              │                   │
│  ┌────────▼────────┐          ┌─────────▼──────────┐       │
│  │  TAPController  │          │    JTAGChain        │       │
│  │  16-state FSM   │          │  ChainDevice list   │       │
│  │  goto_state()   │          │  load_bsdl()        │       │
│  │  shift_dr/ir()  │          │                      │       │
│  └────────┬────────┘          └─────────┬──────────┘       │
│           │                              │                   │
├───────────┴──────────────────────────────┴───────────────────┤
│                    Adapter Layer (adapter/)                   │
│  ┌───────────────┐  ┌──────────────┐  ┌───────────────┐    │
│  │ FTDIAdapter   │  │ JLinkAdapter │  │FTD2XXAdapter  │    │
│  │ (pyftdi) ✅   │  │(JLink_x64)  │  │(ftd2xx.dll)   │    │
│  │ 无需DLL!      │  │              │  │ ⚠️ 可选       │    │
│  └───────┬───────┘  └──────┬───────┘  └───────┬───────┘    │
└──────────┼─────────────────┼──────────────────┼────────────┘
           │                 │                  │
    ┌──────▼──────┐  ┌──────▼──────┐   ┌──────▼──────┐
    │   pyftdi    │  │ pylink-     │   │  ftd2xx     │
    │  (libusb)   │  │ square      │   │   DLL       │
    └──────┬──────┘  └──────┬──────┘   └──────┬──────┘
           │                │                  │
    ┌──────▼──────┐  ┌──────▼──────┐   ┌──────▼──────┐
    │ FTDI芯片    │  │ J-Link     │   │ FTDI芯片    │
    │ FT2232H等   │  │ 调试探针   │   │ FT2232H等   │
    └─────────────┘  └─────────────┘   └─────────────┘
`}</pre>
    </div>
  )
}

function WorkflowDiagram() {
  return (
    <div className="bg-gray-900 rounded-xl p-6 text-gray-100 font-mono text-sm overflow-x-auto">
      <pre>{`
╔═══════════════════════════════════════════════════════════════╗
║                    IDCODE 读取流程                           ║
╠═══════════════════════════════════════════════════════════════╣
║                                                               ║
║  1. TAP Reset (5x TMS=1) → Test-Logic-Reset                 ║
║     ↓ (TAP Reset后，所有设备自动选择IDCODE寄存器)            ║
║  2. Shift-DR → 读取32位IDCODE × N个设备                      ║
║     ↓                                                         ║
║  3. 解码IDCODE:                                               ║
║     XC7Z020 PL: 0x03727093 (Xilinx, 厂商ID=0x049)           ║
║     ARM DAP PS: 0x4BA00477 (ARM, 厂商ID=0x23B)              ║
║                                                               ║
╠═══════════════════════════════════════════════════════════════╣
║                 Dual-TAP IDCODE (Zynq)                       ║
╠═══════════════════════════════════════════════════════════════╣
║                                                               ║
║  TDI ──→ [PS TAP (IR=4bit)] ──→ [PL TAP (IR=6bit)] ──→ TDO  ║
║                                                               ║
║  Shift-IR: 先发PL IDCODE(001001), 再发PS IDCODE(1110)       ║
║  Shift-DR: 先读出PL IDCODE(32bit), 再读PS IDCODE(32bit)     ║
║                                                               ║
╠═══════════════════════════════════════════════════════════════╣
║                    SAMPLE 操作流程                            ║
╠═══════════════════════════════════════════════════════════════╣
║                                                               ║
║  1. Shift-IR: 加载SAMPLE指令 (000001)                        ║
║     └── 其他设备加载BYPASS (111111)                           ║
║  2. Capture-DR: 硬件自动捕获当前引脚状态到BSR                ║
║  3. Shift-DR: 移出1077位BSR数据                              ║
║  4. 解码BSR: 使用BSDL模型映射引脚名/值/使能状态              ║
║     └── 非侵入式!不影响器件正常工作                           ║
║                                                               ║
╠═══════════════════════════════════════════════════════════════╣
║                    EXTEST 操作流程                            ║
╠═══════════════════════════════════════════════════════════════╣
║                                                               ║
║  1. PRELOAD阶段: Shift-IR + Shift-DR 加载BSR数据             ║
║     └── 安全值: 所有输出控制cell=1(高阻态)                   ║
║  2. Shift-IR: 加载EXTEST指令 (100110)                        ║
║  3. Update-DR: BSR数据更新到输出引脚                         ║
║     └── ⚠️ 此时引脚会被驱动!                                  ║
║  4. Capture-DR: 捕获输入引脚当前值                           ║
║  5. Shift-DR: 移出捕获的BSR数据                              ║
║  6. 解码: 获取每个引脚的驱动值和捕获值                       ║
║                                                               ║
╚═══════════════════════════════════════════════════════════════╝
`}</pre>
    </div>
  )
}

// ========== Main Page ==========

export default function Home() {
  const [selectedFile, setSelectedFile] = useState<string>('')
  const [activeSection, setActiveSection] = useState<string>('overview')

  const fileNames = Object.keys(FILE_CONTENTS)

  return (
    <div className="min-h-screen bg-gradient-to-br from-gray-50 to-gray-100">
      {/* Header */}
      <header className="bg-gradient-to-r from-emerald-700 via-teal-700 to-cyan-700 text-white shadow-xl">
        <div className="max-w-7xl mx-auto px-6 py-8">
          <div className="flex items-center gap-4">
            <div className="w-14 h-14 bg-white/20 rounded-xl flex items-center justify-center text-3xl">
              🔌
            </div>
            <div>
              <h1 className="text-3xl font-bold">Xilinx FPGA Boundary Scan Tool</h1>
              <p className="text-emerald-200 mt-1">XC7Z020 双TAP JTAG边界扫描 · IDCODE/SAMPLE/EXTEST · PyQt6 UI</p>
            </div>
          </div>
          {/* Nav */}
          <nav className="flex gap-2 mt-6 flex-wrap">
            {[
              { id: 'overview', label: '📋 项目概览' },
              { id: 'architecture', label: '🏗️ 架构设计' },
              { id: 'bsdl', label: '📄 BSDL信息' },
              { id: 'code', label: '💻 源代码' },
              { id: 'workflow', label: '🔄 操作流程' },
              { id: 'ftd2xx', label: '🔧 DLL分析' },
              { id: 'usage', label: '🚀 使用指南' },
            ].map(s => (
              <button
                key={s.id}
                onClick={() => setActiveSection(s.id)}
                className={`px-4 py-2 rounded-lg text-sm font-medium transition-all ${
                  activeSection === s.id
                    ? 'bg-white text-emerald-700 shadow-md'
                    : 'bg-white/10 hover:bg-white/20 text-white'
                }`}
              >
                {s.label}
              </button>
            ))}
          </nav>
        </div>
      </header>

      <main className="max-w-7xl mx-auto px-6 py-8">
        {/* Overview */}
        {activeSection === 'overview' && (
          <div className="space-y-6">
            <SectionTitle id="overview">项目概览</SectionTitle>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              <div className="bg-white rounded-xl shadow-md p-6 border-l-4 border-emerald-500">
                <div className="text-3xl mb-2">🎯</div>
                <h3 className="font-bold text-lg">目标器件</h3>
                <p className="text-gray-600 mt-1">XC7Z020 CLG400 (Zynq-7000)</p>
                <p className="text-sm text-gray-500 mt-1">双TAP: PS(ARM DAP) + PL(FPGA)</p>
              </div>
              <div className="bg-white rounded-xl shadow-md p-6 border-l-4 border-blue-500">
                <div className="text-3xl mb-2">⚡</div>
                <h3 className="font-bold text-lg">核心功能</h3>
                <p className="text-gray-600 mt-1">IDCODE读取 / SAMPLE采样 / EXTEST测试</p>
                <p className="text-sm text-gray-500 mt-1">支持双TAP IDCODE读取</p>
              </div>
              <div className="bg-white rounded-xl shadow-md p-6 border-l-4 border-purple-500">
                <div className="text-3xl mb-2">🖥️</div>
                <h3 className="font-bold text-lg">PyQt6 UI</h3>
                <p className="text-gray-600 mt-1">仿TopJTAG Probe界面</p>
                <p className="text-sm text-gray-500 mt-1">设备链树 / 引脚表 / BSR寄存器</p>
              </div>
            </div>

            <SectionTitle id="tree">目录结构</SectionTitle>
            <CodeBlock lang="text" code={PROJECT_TREE} />
          </div>
        )}

        {/* Architecture */}
        {activeSection === 'architecture' && (
          <div className="space-y-6">
            <SectionTitle id="architecture">软件架构</SectionTitle>
            <ArchitectureDiagram />

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-6">
              <div className="bg-white rounded-xl shadow-md p-6">
                <h3 className="font-bold text-emerald-700 mb-3">📐 设计原则</h3>
                <ul className="space-y-2 text-sm text-gray-600">
                  <li>• <strong>分层架构</strong>: UI → Operation → Engine → Adapter</li>
                  <li>• <strong>适配器模式</strong>: JTAGAdapter抽象接口，支持多种硬件</li>
                  <li>• <strong>BSDL驱动</strong>: 边界扫描操作完全由BSDL文件定义</li>
                  <li>• <strong>安全优先</strong>: EXTEST默认High-Z，防止损坏器件</li>
                  <li>• <strong>后台线程</strong>: JTAG操作在QThread中执行，UI不卡顿</li>
                </ul>
              </div>
              <div className="bg-white rounded-xl shadow-md p-6">
                <h3 className="font-bold text-blue-700 mb-3">📦 依赖关系</h3>
                <ul className="space-y-2 text-sm text-gray-600">
                  <li>• <strong>PyQt6</strong>: UI框架 (MIT许可)</li>
                  <li>• <strong>pyftdi</strong>: FTDI驱动 (libusb, 跨平台)</li>
                  <li>• <strong>pylink-square</strong>: J-Link驱动 (需JLink_x64.dll)</li>
                  <li>• <strong>ftd2xx</strong>: [可选] FTDI官方驱动 (仅Windows)</li>
                  <li>• <strong>uv</strong>: Python包管理和虚拟环境</li>
                </ul>
              </div>
            </div>
          </div>
        )}

        {/* BSDL Info */}
        {activeSection === 'bsdl' && (
          <div className="space-y-6">
            <SectionTitle id="bsdl">BSDL文件信息 — XC7Z020 CLG400</SectionTitle>
            <BSDLTable />
          </div>
        )}

        {/* Source Code */}
        {activeSection === 'code' && (
          <div className="space-y-6">
            <SectionTitle id="code">源代码浏览</SectionTitle>
            <FileExplorer files={fileNames} onSelect={setSelectedFile} />

            {selectedFile && FILE_CONTENTS[selectedFile] && (
              <div className="mt-4">
                <div className="bg-emerald-50 border border-emerald-200 rounded-t-lg px-4 py-2">
                  <span className="font-bold text-emerald-700">{selectedFile}</span>
                  <span className="text-gray-500 ml-3">{FILE_CONTENTS[selectedFile].desc}</span>
                </div>
                <CodeBlock lang={FILE_CONTENTS[selectedFile].lang} code={FILE_CONTENTS[selectedFile].content} />
              </div>
            )}
          </div>
        )}

        {/* Workflow */}
        {activeSection === 'workflow' && (
          <div className="space-y-6">
            <SectionTitle id="workflow">JTAG操作流程</SectionTitle>
            <WorkflowDiagram />
          </div>
        )}

        {/* ftd2xx Analysis */}
        {activeSection === 'ftd2xx' && (
          <div className="space-y-6">
            <SectionTitle id="ftd2xx">DLL分析结论</SectionTitle>
            <InfoCard title={FTD2XX_ANALYSIS.title} items={FTD2XX_ANALYSIS.details} />

            <div className="bg-amber-50 border-2 border-amber-300 rounded-xl p-6 mt-4">
              <div className="flex items-start gap-3">
                <span className="text-3xl">⚠️</span>
                <div>
                  <h3 className="font-bold text-amber-800 text-lg">结论: ftd2xx.dll 是【可选的】</h3>
                  <p className="text-amber-700 mt-2">
                    推荐使用 <code className="bg-amber-100 px-1 rounded">pyftdi</code> 方案（基于libusb），<strong>无需任何DLL</strong>，
                    跨平台且开源。ftd2xx.dll 仅在 Windows + FTDI 官方驱动需求时使用。
                    JLink_x64.dll 仅在使用 Segger J-Link 硬件时需要。
                    两者都已作为适配器可选方案集成到工程中。
                  </p>
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mt-4">
              <div className="bg-emerald-50 border border-emerald-200 rounded-xl p-4">
                <div className="font-bold text-emerald-700 mb-2">✅ pyftdi (推荐)</div>
                <ul className="text-sm text-gray-600 space-y-1">
                  <li>• 跨平台 (Linux/Mac/Win)</li>
                  <li>• 无需DLL</li>
                  <li>• 开源免费</li>
                  <li>• 支持MPSSE全功能</li>
                </ul>
              </div>
              <div className="bg-amber-50 border border-amber-200 rounded-xl p-4">
                <div className="font-bold text-amber-700 mb-2">⚠️ ftd2xx.dll (可选)</div>
                <ul className="text-sm text-gray-600 space-y-1">
                  <li>• 仅Windows</li>
                  <li>• FTDI官方驱动</li>
                  <li>• 需安装ftd2xx包</li>
                  <li>• 某些克隆芯片兼容性更好</li>
                </ul>
              </div>
              <div className="bg-blue-50 border border-blue-200 rounded-xl p-4">
                <div className="font-bold text-blue-700 mb-2">🔵 JLink_x64.dll</div>
                <ul className="text-sm text-gray-600 space-y-1">
                  <li>• 需J-Link硬件</li>
                  <li>• 需安装Segger软件</li>
                  <li>• 专业级调试器</li>
                  <li>• 支持更高速率</li>
                </ul>
              </div>
            </div>
          </div>
        )}

        {/* Usage */}
        {activeSection === 'usage' && (
          <div className="space-y-6">
            <SectionTitle id="usage">使用指南</SectionTitle>

            <div className="bg-white rounded-xl shadow-md p-6 space-y-6">
              <div>
                <h3 className="font-bold text-lg mb-2">1. 安装 (使用uv)</h3>
                <CodeBlock lang="bash" code={`# 克隆项目后进入目录
cd xilinx-bscan

# 使用uv创建虚拟环境并安装依赖
uv sync

# 可选: 安装ftd2xx支持 (仅Windows, 仅FTDI适配器需要)
uv sync --extra ftd2xx

# ⚠️ J-Link用户: 将JLink_x64.dll放到项目目录或设置路径
# 方式1: 复制DLL到项目根目录
#    copy "你的JLink安装路径\\JLink_x64.dll" .
# 方式2: 设置环境变量
#    set JLINK_PATH=E:\\Segger\\JLink_V796
# 方式3: 在GUI中手动选择DLL路径 (推荐!)

# ⚠️ FTDI(pyftdi)用户: 需要安装libusb
# Ubuntu/Debian: sudo apt install libusb-1.0-0-dev
# macOS: brew install libusb
# Windows: 下载libusb驱动 (Zadig工具)
# J-Link用户不需要安装libusb!`} />
              </div>

              <div>
                <h3 className="font-bold text-lg mb-2">2. 运行GUI</h3>
                <CodeBlock lang="bash" code={`# 启动PyQt6 GUI
uv run xilinx-bscan

# 或者
uv run python -m xilinx_bscan.main`} />
              </div>

              <div>
                <h3 className="font-bold text-lg mb-2">3. 使用步骤</h3>
                <div className="space-y-3">
                  {[
                    { step: "1", title: "设置DLL路径", desc: "Adapter选J-Link → DLL栏点击📁浏览选择JLink_x64.dll → 或点击🔍自动检测" },
                    { step: "2", title: "连接适配器", desc: "URL/Serial留空(自动检测)或填J-Link序列号 → 点击🔗Connect" },
                    { step: "3", title: "加载BSDL", desc: "点击Load BSDL，选择xc7z020_clg400.bsdl文件" },
                    { step: "4", title: "读取IDCODE", desc: "点击Read IDCODE检测链上设备，或Dual-TAP IDCODE读取Zynq双TAP" },
                    { step: "5", title: "SAMPLE", desc: "点击SAMPLE捕获当前引脚状态(非侵入式)" },
                    { step: "6", title: "EXTEST", desc: "点击EXTEST(Safe)安全模式测试，或在EXTEST Control标签页自定义引脚值" },
                  ].map(s => (
                    <div key={s.step} className="flex items-start gap-3">
                      <div className="w-8 h-8 bg-emerald-600 text-white rounded-full flex items-center justify-center font-bold text-sm flex-shrink-0">
                        {s.step}
                      </div>
                      <div>
                        <div className="font-semibold">{s.title}</div>
                        <div className="text-gray-600 text-sm">{s.desc}</div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <h3 className="font-bold text-lg mb-2">4. 编程方式使用</h3>
                <CodeBlock lang="python" code={`from xilinx_bscan.core.jtag import JTAGEngine
from xilinx_bscan.adapter.ftdi_adapter import FTDIAdapter
from xilinx_bscan.bsdl.parser import BSDLParser
from xilinx_bscan.operation.idcode import IDCodeReader
from xilinx_bscan.operation.sample import SampleOperation
from xilinx_bscan.operation.extest import ExtestOperation

# 1. 连接适配器
adapter = FTDIAdapter(url="ftdi://ftdi:2232/1")
adapter.set_frequency(1_000_000)  # 1 MHz
engine = JTAGEngine(adapter)
engine.connect()

# 2. 读取双TAP IDCODE (Zynq)
reader = IDCodeReader(engine)
result = reader.read_dual_tap()
print(f"PS IDCODE: 0x{result.ps_idcode.idcode:08X}")
print(f"PL IDCODE: 0x{result.pl_idcode.idcode:08X}")

# 3. 加载BSDL
parser = BSDLParser()
bsdl = parser.parse_file("data/bsdl/xc7z020_clg400.bsdl")
engine.chain.devices[0].bsdl_model = bsdl

# 4. SAMPLE
sample = SampleOperation(engine)
result = sample.execute()
print(result.summary())

# 5. EXTEST (安全模式 - 所有输出High-Z)
extest = ExtestOperation(engine)
result = extest.execute_all_highz()
print(result.summary())

# 6. 断开
engine.disconnect()`} />
              </div>
            </div>
          </div>
        )}
      </main>

      {/* Footer */}
      <footer className="bg-gray-800 text-gray-400 mt-16">
        <div className="max-w-7xl mx-auto px-6 py-6 text-center text-sm">
          <p>Xilinx FPGA Boundary Scan Tool · XC7Z020 CLG400 · IEEE 1149.1 / 1149.6</p>
          <p className="mt-1">Built with Python + PyQt6 + pyftdi · Managed by uv</p>
        </div>
      </footer>
    </div>
  )
}
