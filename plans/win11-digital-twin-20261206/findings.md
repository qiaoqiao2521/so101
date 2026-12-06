# 仓库盘点与技术核查事实（2026-12-06）

## 1. 仓库内现有 3D / WebGL / 主从代码盘点
- **SO-101 官方 3D CAD 网格（13 个二进制 STL，总计 ~15.5 MB）**：
  - 位于 `workspaces/so101_ws/src/so101_description/meshes/so101/*.stl`（与 `workspaces/so101_ws/src/so101_mujoco/models/assets/*.stl` 一致）：
    `base_motor_holder_so101_v1.stl`, `base_so101_v2.stl`, `motor_holder_so101_base_v1.stl`, `motor_holder_so101_wrist_v1.stl`, `moving_jaw_so101_v1.stl`, `rotation_pitch_so101_v1.stl`, `sts3215_03a_no_horn_v1.stl`, `sts3215_03a_v1.stl`, `under_arm_so101_v1.stl`, `upper_arm_so101_v1.stl`, `waveshare_mounting_plate_so101_v2.stl`, `wrist_roll_follower_so101_v1.stl`, `wrist_roll_pitch_so101_v2.stl`。
- **SO-101 精确运动学定义**：
  - `workspaces/so101_ws/src/so101_description/urdf/so101.urdf`（URDF 关节层级与限位）
  - `workspaces/so101_ws/src/so101_mujoco/models/so101.xml`（逐连杆 `pos` + `[w,x,y,z]` 四元数 + 每网格局部 `pos`/`quat`，Z-up 实际米制尺寸，整臂高约 0.40 m；在 Three.js 中将根容器绕 X 轴旋转 `-π/2` 即可映射至 Y-up，全部 6 个关节均绕局部 Z 轴转动）
  - `so101_gz_scene/so101_official_to_urdf.yaml`（关节方向符号参考：`shoulder_pan: -1`, `shoulder_lift: +1`, `elbow_flex: -1`, `wrist_flex: -1`, `wrist_roll: +1`, `gripper: 开合`）
- **现有 WebGL 3D 预览组件**：
  - `workspaces/so101_ws/mes_frontend/src/components/LightArmPreview.vue`：基于 Three.js + OrbitControls 实现等轴测/正视/侧视/俯视预设视角、灰色虚影参考臂 + 实体实时臂、TCP 坐标读数。原组件使用简化几何体（胶囊/圆柱）且依赖 Vite+Vue 打包；整合进 `release_win11/` 时升级为原生浏览器 ES Module + 官方 13 个真实 SO-101 STL 网格（零构建步骤、零 Node 运行时依赖）。
- **本机已验证 MIT 许可 Three.js 本地源码**：
  - `/home/muqiao/work/assetfurnace-verify-20261201/upstream/core/viewer/vendor/three.module.js`（Three.js r170, MIT）
  - `/home/muqiao/work/assetfurnace-verify-20261201/upstream/core/viewer/vendor/controls/OrbitControls.js`（配套 r170）
- **现有主从遥操作逻辑参考**：
  - `mint_follower_demo/app.py` 的 `RawTeleopSession`（Lines 1309–1550）：基于相对编码器 raw 偏移（`offset_raw = follower_raw - leader_raw`）映射主臂到从臂。`release_win11/` 引入时进一步收紧安全边界：主臂强制 `read_only=True` 硬件级锁死、禁止和从臂同串口、从臂跟随受现有使能/心跳/软限位/缓入限速/加速度护栏与 Esc 急停统一管辖。

## 2. `release_win11/` 现有基线与测试约束
- 当前基线提交：`43f7f85` (`feat(win11): add minimal single-arm console and safe serial checks`)。
- 依赖：`release_win11/requirements_win11.txt` 仅含 `pyserial==3.5` 与 `PyYAML==6.0.4`。
- 基线实测（2026-12-06）：
  - `python3 -m unittest discover -s tests_win11` -> **96 tests OK**
  - `node tests_win11/test_ui.js` -> **13 behavioral checks OK**
- **关键兼容约束（从源码直接核实）**：
  1. `tests_win11/test_ui.js` 中 `doc.querySelectorAll(selector)` 断言 `selector === '.jog'`，且 `fetch` mock 仅允许初始化时请求 `/api/status`、`/api/ports`、`/api/recordings`；`Element` mock 仅支持 `.textContent/.value/.checked/.disabled/.hidden/.className/.dataset/.append/.prepend/.replaceChildren`。因此 `app.js` 必须遵守该 DOM 子集与启动请求白名单，以保证原 13 项前端安全测试零修改全绿。
  2. `release_win11/app.py` 的 CSP 为 `default-src 'self'; script-src 'self'; ...`（无 `'unsafe-inline'`），因此前端不能使用 inline `<script type="importmap">`，本地 `OrbitControls.js` 须使用相对路径 `from './three.module.js'`。
  3. 本机已安装 `/usr/bin/google-chrome` (157.0.8103.78) 与 `/home/muqiao/.local/bin/browser-bg`，可用于无头浏览器 WebGL 实拍验收。
