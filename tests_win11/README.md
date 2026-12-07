# SO-101 Windows 11 离线验证

客户运行入口为 [`release_win11/setup_and_run.bat`](../release_win11/setup_and_run.bat)，安装与现场操作见 [`README_WIN11.md`](../release_win11/README_WIN11.md)。本目录只保存合成测试，不参与客户端启动。

## 本次结果

2026-12-07：**158 项 Python 回归、13 项基础前端行为检查、15 项数字孪生/新增功能检查通过**。新增腕部相机、工位 A/B 抓放、跟随边跟边录、录制重命名/删除和多动作工单测试；新验收脚本见 [相机与工位截图报告](../plans/win11-camera-workcell-20261207/screenshots/acceptance_report.json)。2026-12-05 的实现报告与验证边界继续有效。

## 复跑 Python 测试

先按客户端 README 安装 pyserial 和 PyYAML，再在仓库根目录执行：

```bat
release_win11\.venv\Scripts\python.exe -m unittest discover -s tests_win11 -v
```

Linux 开发环境已有这两个依赖时：

```bash
python3 -m unittest discover -s tests_win11 -v
```

测试使用合成串口与临时数据目录，不打开真实 COM，不加载客户校准，也不连接机械臂。范围包括协议验帧、只读零寄存器写入、校准保护、目标寄存器回读、运动轨迹限幅、后台看门狗、录制回放、本地 HTTP、可选摄像头回退、工位轨迹、工单统计、跟随死区/平滑和边跟边录。

## 复跑前端检查

开发机已有 Node.js 时，在仓库根目录执行：

```bash
node tests_win11/test_ui.js
node tests_win11/test_ui_digital_twin.js
node --check release_win11/static/app.js
```

不需要 npm 依赖。这里使用 Node VM 和最小 DOM/API 模拟，不是真实浏览器验收；客户运行控制台也不需要 Node.js。真实 Chromium + SwiftShader 的无头验收可运行 `plans/win11-camera-workcell-20261207/screenshots/capture_screenshots.py`（开发机依赖 Pillow 与 websockets，不属于客户端依赖）。

## 验证边界

本次未实测 Windows CMD 双击、浏览器引擎、设备驱动、真实串口或实体机械臂。没有本地校准文件可以只读验机、导出和录制；主动控制及回放仍需客户确认的六轴软件限位。完整边界与现场顺序以客户端 README 和本次测试报告为准。
