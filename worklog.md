---
Task ID: 1
Agent: Main Agent
Task: Xilinx FPGA Boundary Scan Python工程开发

Work Log:
- 分析了用户上传的BSDL文件(xc7z020_clg400)、ftd2xx.dll导出函数报告、JLink_x64.dll导出函数报告
- 分析了TopJTAG UI截图参考
- 分析了ftd2xx.dll的用途：FTDI官方驱动库，用于USB与FTDI芯片通信，为可选依赖
- 设计了分层架构：UI → Operation → Engine → Adapter
- 创建了uv项目结构(pyproject.toml)
- 实现了JTAG核心引擎：TAP状态机(16状态)、JTAG链管理、高层操作
- 实现了BSDL解析器：完整解析XC7Z020 BSDL文件
- 实现了三种适配器：FTDI(pyftdi,推荐)、J-Link(pylink)、FTD2XX(可选)
- 实现了IDCODE读取(单TAP/双TAP)、SAMPLE、EXTEST操作
- 实现了PyQt6 UI界面(仿TopJTAG风格)
- 创建了Web展示页面(项目文档/架构/源代码/DLL分析)

Stage Summary:
- 完整Python工程位于 /home/z/my-project/xilinx-bscan/
- Web展示页面已运行在Next.js (page.tsx)
- ftd2xx.dll结论：可选，推荐pyftdi替代方案
- JLink_x64.dll：仅在使用J-Link硬件时需要
