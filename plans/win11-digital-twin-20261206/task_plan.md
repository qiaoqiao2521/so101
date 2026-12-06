# SO-101 Win11 本地化 3D 数字孪生与主从双臂整合计划

## 目标与范围
在严格保持 `release_win11/` 现有安全底座与轻量 Python 依赖（仅 `pyserial` + `PyYAML`）的前提下，将仓库内已验证的 SO-101 3D 网格/运动学资产、WebGL 交互与主从遥操作能力整合进 `release_win11/`：

1. **安全底座不动**：串口协议验帧、禁写 EEPROM、单圈/软件限位校验、五次多项式缓入限速（15°/s, 30°/s², 首次缓入 ≥3s）、页面失焦/心跳看门狗、Esc / 顶部红钮紧急卸力锁存、本机 127.0.0.1 + CSRF 校验与全部现有 96 项 Python + 13 项 UI 测试保持 100% 兼容。
2. **本地化 WebGL 3D 数字孪生**：将 Three.js r170、OrbitControls 与官方 SO-101 13 个 STL 网格全部本地化放入 `release_win11/static/`（零外网 CDN，保持严格 CSP `default-src 'self'`），实现 6 自由度实时姿态同步、网页 6 轴滑块与预设点位虚影预览及安全反向驱动真机、离线 3D 轨迹预览与真机回放。
3. **主臂/从臂灵活接入**：除原有单臂模式外，支持可选挂载第二条串口作为 **7.4V 主臂（Leader）**，强制锁死 `read_only=True`（任何路径禁止使能/卸力/写目标/写 EEPROM）；支持纯主臂手掰驱动网页 3D 实时同步，并支持勾选「同步驱动 12V 从臂安全跟随」（需从臂已明确使能、具备软件限位、采用相对偏移无跳变接入、经软限位钳制与缓入限速/加速度护栏后才下发从臂）。
4. **工业实验室风格界面**：干净克制，零渐变、零霓虹光效、零 Emoji；顶部固定醒目红色急停栏；桌面双栏工位布局（左侧 3D 视口 + 6 轴读回卡片，右侧双串口接入 + 滑块/预设控制 + 录制回放 + 操作日志）。

## 冻结接口契约（Backend <-> Frontend）

### 1. 静态资源路径（`release_win11/app.py`）
- 保留原有路径：`/`, `/index.html`, `/static/index.html`, `/app.js`, `/static/app.js`, `/style.css`, `/static/style.css`
- 新增本地资源路径（须严格防路径穿越、禁软链越界、白名单扩展名 `.html/.js/.css/.stl/.json/.svg`）：
  - `/static/so101_viewer.js`（以及 `/so101_viewer.js`）
  - `/static/vendor/three.module.js`
  - `/static/vendor/OrbitControls.js`（首行 `from 'three'` 改为 `from './three.module.js'`，避免 importmap 违反无 `'unsafe-inline'` CSP）
  - `/static/meshes/<name>.stl`（13 个 SO-101 官方二进制 STL）

### 2. `GET /api/status` 返回结构（完全向后兼容，仅增量扩展）
在原有 `state` 字段不变基础上新增三个字段（**前端启动时严禁新增额外 GET 请求，以确保原有 `tests_win11/test_ui.js` 零改动通过**）：
```json
{
  "leader": {
    "connected": false,
    "read_only": true,
    "port": "",
    "error": "",
    "motors": [],
    "feedback_age_s": null
  },
  "teleop": {
    "follow_enabled": false,
    "ready": false,
    "block_reason": "请先挂载 7.4V 只读主臂并使能 12V 从臂",
    "offset_raw": null,
    "clamped_joints": []
  },
  "presets": [
    {"id": "builtin_center", "name": "标准中位", "raw": [2048, 2048, 2048, 2048, 2048, 2048], "builtin": true},
    {"id": "builtin_rest", "name": "收拢待机", "raw": [2048, 1600, 2600, 2200, 2048, 1950], "builtin": true},
    {"id": "builtin_inspect", "name": "前探观察", "raw": [2048, 2320, 1780, 1920, 2048, 2300], "builtin": true},
    {"id": "builtin_grip_open", "name": "中位张爪", "raw": [2048, 2048, 2048, 2048, 2048, 2500], "builtin": true},
    {"id": "builtin_grip_close", "name": "中位合爪", "raw": [2048, 2048, 2048, 2048, 2048, 1850], "builtin": true}
  ]
}
```

### 3. 新增 `POST` API 路由（统一受 `_same_origin(write=True)` 保护）
- `POST /api/leader/connect`：`{"port": "COM18", "client_id": "..."}` -> 调用 `runtime.connect_leader(port)`；强制 `read_only=True`；禁止与当前从臂 COM 重复。
- `POST /api/leader/disconnect`：`{"client_id": "..."}` -> 调用 `runtime.disconnect_leader()`；关闭前停止跟随，零写入主臂。
- `POST /api/teleop/follow`：`{"enabled": true|false, "client_id": "..."}` -> 调用 `runtime.set_teleop_follow(enabled, client_id)`；开启时要求从臂已使能且属于当前 `client_id`、主臂已连接且读数新鲜、无冲突动作/录制/回放；开启瞬间锚定 `offset_i = follower_raw_i - leader_raw_i`（零跳变），并在 `soft_start_s` 内平滑缓入速度上限，每步服从速度/加速度上限与软限位钳制；任何主臂读取异常、心跳超时、失焦或急停立即停止跟随并卸力从臂（绝不写主臂）。
- `POST /api/presets/save`：`{"name": "...", "positions": [6 ints], "client_id": "..."}` -> 写入 `data/presets.json`。
- `POST /api/presets/delete`：`{"preset_id": "...", "client_id": "..."}` -> 删除自定义预设（禁止删内置预设）。

### 4. 前端 DOM 与 JS 兼容契约（确保 `tests_win11/test_ui.js` 原样通过）
- 保留原有全部 DOM ID 与 `.jog` 按钮 class。
- `release_win11/static/app.js` 中 **仅对 `.jog` 调用 `document.querySelectorAll(".jog")`**，所有新增控件统一通过 `document.getElementById(...)` 访问，且只使用 `.textContent/.value/.checked/.disabled/.hidden/.className/.dataset`（兼容 `test_ui.js` 的轻量 `Element` mock）。
- `release_win11/static/so101_viewer.js` 通过全局 `window.SO101Viewer` 暴露非侵入接口；`app.js` 始终通过 `if (window.SO101Viewer)` 可选调用，在无 WebGL 的 Node VM 测试中零报错降级：
  - `window.SO101Viewer.setLivePose(raw6, limitsJoints, sourceLabel)`
  - `window.SO101Viewer.setGhostPose(raw6, limitsJoints, visible, label)`
  - `window.SO101Viewer.setLeaderPose(raw6, limitsJoints, visible)`
  - `window.SO101Viewer.playPreviewFrames(frames, limitsJoints, onProgress, onDone)`
  - `window.SO101Viewer.stopPreview()`
  - `window.SO101Viewer.setCameraView(viewName)` (`iso` | `front` | `side` | `top`)
  - `window.SO101Viewer.getDebugState()` -> `{ready, webgl, meshesLoaded, meshesTotal, framesRendered, liveRaw, ghostRaw, tcpMm}`

## 并行文件所有权矩阵（零冲突）

| 轨道 | 负责 Worker | 独占文件范围 | 禁止触碰 |
| --- | --- | --- | --- |
| Track A（后端 + 串口 + 本地资源搬运 + 后端测试） | `mcode_dev` #1 | `release_win11/config.yaml`, `release_win11/so101_serial.py`, `release_win11/app.py`, `release_win11/README_WIN11.md`, `release_win11/static/vendor/*`, `release_win11/static/meshes/*.stl`, `tests_win11/test_leader_teleop.py` | `index.html`, `style.css`, `app.js`, `so101_viewer.js`, `test_ui.js`, 旧 Python 测试文件 |
| Track B（前端 3D 数字孪生 + 实验室风格 UI + 前端测试） | `mcode_dev` #2 | `release_win11/static/so101_viewer.js`, `release_win11/static/index.html`, `release_win11/static/style.css`, `release_win11/static/app.js`, `tests_win11/test_ui_digital_twin.js` | `app.py`, `so101_serial.py`, `config.yaml`, `vendor/*`, `meshes/*`, Python 测试文件 |
| 验证轨道 | `mcode_test` | 只读运行全量回归测试 + 无头 Chrome 截图脚本（产物存入 `plans/win11-digital-twin-20261206/screenshots/`） | 不改产品源码 |
| 独立审查轨道 | `mcode_review` | 只读核查 `git diff`、安全红线、零 CDN、去 AI 味风格与测试/截图实证 | 严格只读 |

## 验收门禁
1. 原有 `tests_win11/` 96 项 Python 测试 + 13 项 `test_ui.js` 全部通过（0 回归）。
2. 新增 `tests_win11/test_leader_teleop.py` 与 `tests_win11/test_ui_digital_twin.js` 全部通过，`node --check` 检查全部 JS 语法通过。
3. 静态审计：`release_win11/static/` 零外网 CDN URL、零 Emoji、零渐变霓虹，`requirements_win11.txt` 保持仅 `pyserial` + `PyYAML`。
4. 无头浏览器实拍：真实启动本地 `release_win11/app.py`（接仿真双臂串口），验证 13/13 STL 加载成功、WebGL 3D 机械臂画面清晰无报错、滑块虚影同步、双臂接入与急停栏醒目可用，并输出多场景高清截图由总监工视觉复核。
