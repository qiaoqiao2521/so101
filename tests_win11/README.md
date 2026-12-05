# SO-101 Windows 11 离线验证

客户运行入口为 [`release_win11/setup_and_run.bat`](../release_win11/setup_and_run.bat)，安装与现场操作见 [`README_WIN11.md`](../release_win11/README_WIN11.md)。本目录只保存合成测试，不参与客户端启动。

## 本次结果

2026-12-05：**96 项 Python 回归、13 项前端行为检查通过**。最终分发包在中文和空格路径解压后再次复跑通过。详细实现、故障回归、包校验值和验证边界见 [实现与测试报告](IMPLEMENTATION_REPORT_2026-12-05.md)。

## 复跑 Python 测试

先按客户端 README 安装 pyserial 和 PyYAML，再在仓库根目录执行：

```bat
release_win11\.venv\Scripts\python.exe -m unittest discover -s tests_win11 -v
```

Linux 开发环境已有这两个依赖时：

```bash
python3 -m unittest discover -s tests_win11 -v
```

测试使用合成串口与临时数据目录，不打开真实 COM，不加载客户校准，也不连接机械臂。范围包括协议验帧、只读零寄存器写入、校准保护、目标寄存器回读、运动轨迹限幅、后台看门狗、录制回放和本地 HTTP。

## 复跑前端检查

开发机已有 Node.js 时，在仓库根目录执行：

```bash
node tests_win11/test_ui.js
node --check release_win11/static/app.js
```

不需要 npm 依赖。这里使用 Node VM 和最小 DOM/API 模拟，不是真实浏览器验收；客户运行控制台也不需要 Node.js。

## 验证边界

本次未实测 Windows CMD 双击、浏览器引擎、设备驱动、真实串口或实体机械臂。没有本地校准文件可以只读验机、导出和录制；主动控制及回放仍需客户确认的六轴软件限位。完整边界与现场顺序以客户端 README 和本次测试报告为准。
