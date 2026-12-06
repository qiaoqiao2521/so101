# 执行进度与验收记录

## 2026-12-06 阶段 0：仓库盘点与 SpecMesh 建档（已完成）
- 盘点官方 SO-101 13 个二进制 STL 网格（`workspaces/so101_ws/src/so101_description/meshes/so101/*.stl`）、精确运动学定义（`so101.urdf` / `so101.xml`）、`LightArmPreview.vue`、`mint_follower_demo` 遥操作参考与本地 MIT 许可 Three.js r170 + OrbitControls。
- 基线实测通过：`tests_win11/` 原 96 项 Python 测试 + 13 项 `test_ui.js` 全部通过。
- 完成 `task_plan.md`（冻结接口契约与零冲突并行文件所有权）与 `findings.md`。

## 2026-12-06 阶段 1–2：双轨并行实施（已完成）
- **Track A（`mcode_dev` 终端 `e39527ee`）**：
  - 本地化 `release_win11/static/vendor/{three.module.js,OrbitControls.js}`（去除裸模块说明符以兼容无 `'unsafe-inline'` CSP）与 13 个官方 STL 到 `release_win11/static/meshes/`。
  - 在 `config.yaml` / `so101_serial.py` / `app.py` 实现 7.4V 强制只读主臂（`read_only=True` 显式校验、禁同口、零写入全周期）、相对偏移零跳变主从安全跟随（缓入速度包络、限速/限加速度、软限位钳制、异常/跨圈/急停/心跳超时即停并卸力从臂）、内置 5 组与自定义预设点位（`data/presets.json`）及加固的静态资源路由（防路径穿越/软链/隐藏文件）。
  - 新增 `tests_win11/test_leader_teleop.py`，`release_win11/requirements_win11.txt` 保持仅 `pyserial==3.5` 与 `PyYAML==6.0.4`。
- **Track B（`mcode_dev` 终端 `26ead77d`）**：
  - 实现本地化 ES Module 3D 引擎 `release_win11/static/so101_viewer.js`（内置二进制+ASCII STL 解析器、精确 `so101.xml` 6 自由度层级运动学树、实臂/目标虚影/主臂三层渲染、TCP mm 读数、离线 3D 轨迹预览与无 WebGL 降级）。
  - 将 `index.html` / `style.css` / `app.js` 重构为干净克制的工业实验室双栏工位风格（零渐变、零霓虹、零 Emoji、顶部固定醒目红色急停栏），补齐 6 轴交互滑块、预设点位、7.4V 主臂只读挂载与同步跟随勾选框、离线 3D 轨迹预览，并保持原 `tests_win11/test_ui.js` 13 项检查零修改通过。
  - 新增 `tests_win11/test_ui_digital_twin.js` 覆盖新增数字孪生与主从前端行为。

## 2026-12-06 阶段 3–4：独立审查、FK 纠偏、精修与无头 Chrome 实拍（已完成）
- **发现并修复的真实缺陷（经总监工 FK 验算、`zcode_review` 独立审查与无头实拍共同收敛）**：
  1. `so101_viewer.js` 原 `shoulder_lift: Math.PI/2` 偏置会导致 `raw=2048` 末端扎入台面下方 205.5 mm -> 修正为 `shoulder_lift: 0` 并对齐关节符号与相机视口中心（`target.x=0.10`），使中位/待机/前探/张合爪全部呈自然直立 L 姿（中位 TCP `X 391.4 / Y 228.9 / Z 0.0 mm`）。
  2. 未连接硬件时 3D 视口原为空工作台 -> 补齐标准中位「待机参考姿态（未连接硬件）」，接入从臂或主臂后自动切回实时硬件读回。
  3. `<details class="target-details">` 原默认折叠隐藏「软启动移动到目标」按钮 -> 默认 `open`；同时为 `.arm-row button` 增加 `white-space: nowrap; flex: none;` 消除桌面端按钮折行；在 `teleopStatusNotice` 展示 `clamped_joint_names` 软限位钳制提示。
  4. `app.py` 仅观察模式下主臂断线原未更新 `_leader_last_feedback` 会高频重试 -> 补齐退避至 `record_interval_s`；`_step_teleop` 减速收尾改为精确离散制动速度公式，保证全程连续加速度 `|Δv/dt| <= acceleration_cap` 至零速无过冲。
  5. `app.js` / `so101_viewer.js` 修复离线 3D 轨迹预览期间 500ms 轮询覆盖虚影姿态的竞争缺陷；`index.html` + `app.py` 处理 `/favicon.ico`（返回 204 + `<link rel="icon" href="data:,">`）将浏览器 HTTP/日志错误清零；软渲染器（SwiftShader/llvmpipe）自动降级阴影以保障低配 Win11 流畅度。

## 最终实测证据（2026-12-06，全部退出码 0）
- `python3 -m unittest discover -s tests_win11 -v`：**138 tests OK**（原 96 项零回归 + 新增 42 项全通过，退出码 0）
- `node --check release_win11/static/app.js` & `release_win11/static/so101_viewer.js`：**退出码 0**
- `node tests_win11/test_ui.js`：**13/13 通过**（原文件零改动，退出码 0）
- `node tests_win11/test_ui_digital_twin.js`：**10/10 通过**（含静态零 CDN/零渐变/零 Emoji/零内联校验与离线预览防轮询覆盖校验，退出码 0）
- `python3 plans/win11-digital-twin-20261206/screenshots/capture_screenshots.py`：**全部断言通过（退出码 0）**
  - 验收报告：`plans/win11-digital-twin-20261206/screenshots/acceptance_report.json`
  - 诊断指标：`console_error_count=0`, `page_exception_count=0`, `log_error_count=0`, `http_error_count=0`, `network_loading_failed_count=0`, `external_host_request_count=0`（51/51 请求均为 `127.0.0.1`），`leader_writes_count=0`，从臂与主臂 EEPROM 6/6 未改写，Esc 急停后从臂六轴力矩回读 `[0,0,0,0,0,0]`。
  - 实拍截图（已逐张视觉复核）：
    - `plans/win11-digital-twin-20261206/screenshots/01_initial_desktop.png`（1440×960）
    - `plans/win11-digital-twin-20261206/screenshots/02_dual_arm_3d_ghost.png`（1440×960）
    - `plans/win11-digital-twin-20261206/screenshots/03_armed_following.png`（1440×960）
    - `plans/win11-digital-twin-20261206/screenshots/04_estop_latched.png`（1440×960）
    - `plans/win11-digital-twin-20261206/screenshots/05_responsive_narrow.png`（430×932，无横向溢出）

## 验证边界
本轮验证基于 Linux 下仿真 STS 串口（`EmulatedSerial` / `FakeTransport`）、Node VM DOM 夹具与无头 Chrome WebGL 2.0 实拍；不等同于客户 Windows 11 真实 COM 驱动、实体 7.4V 主臂 / 12V 从臂机械动态或物理断电验收。现场部署仍须按 `release_win11/README_WIN11.md` 顺序逐步只读验机与确认六轴软件限位。

## 2026-12-06 阶段 5：双臂并排默认布局与「并排 / 叠合」切换升级（已完成）
- **改动范围（仅前端 3D/UI 与测试/实拍脚本，后端 `app.py` / `so101_serial.py` / `config.yaml` / `requirements_win11.txt` / 原 `test_ui.js` 零触碰）**：
  - `release_win11/static/so101_viewer.js`：默认启用 `layoutMode = "side_by_side"`；挂载 7.4V 主臂后左侧（`z = +0.24 m`）实体渲染青灰 7.4V 主臂、右侧（`z = -0.24 m`）实体渲染赭黄 12V 从臂，配独立地面圆环工位、中心分隔线与本地 `CanvasTexture` 底座铭牌（`7.4V 主臂 · 只读` / `12V 从臂`）；仅单臂未挂主臂时自动居中（`z = 0`）；目标虚影（ghost）与离线轨迹预览线固定贴合右侧 12V 从臂；TCP 读数基于各臂局部底座原点保持并排/叠合切换 0.0 mm 漂移；提供 `setLayoutMode("side_by_side" | "overlay")` 及扩展 `getDebugState()`。
  - `release_win11/static/{index.html,style.css,app.js}`：在 3D 工具栏新增轻量「并排 / 叠合」切换按钮与底部遥测排布状态显示（零网络请求、零渐变、零霓虹、零 Emoji）。
  - `tests_win11/test_ui_digital_twin.js` 与 `plans/win11-digital-twin-20261206/screenshots/capture_screenshots.py`：新增并排偏移、左右半区像素分离、叠合切换与 TCP 不变性断言。
- **复跑全部验证（退出码均为 `0`）**：
  - `python3 -m unittest discover -s tests_win11 -v`：**138 tests OK**
  - `node --check release_win11/static/app.js` & `so101_viewer.js`：**退出码 0**
  - `node tests_win11/test_ui.js`：**13/13 通过**
  - `node tests_win11/test_ui_digital_twin.js`：**10/10 通过**
  - `python3 plans/win11-digital-twin-20261206/screenshots/capture_screenshots.py`：**全部断言通过**（`console_error_count=0`, `page_exception_count=0`, `log_error_count=0`, `http_error_count=0`, `external_host_request_count=0`, `leader_writes_count=0`，新增 `02b_dual_arm_overlay.png` 同轴对比图并刷新全部 6 张截图）。
