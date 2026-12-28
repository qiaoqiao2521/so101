# SO-101 · 六自由度桌面机械臂仿真与实机工作台

一套覆盖「网页三维抓放仿真 → 双臂 3D 数字孪生与主从遥操作 → 动作编排与回放 → ROS 2 / MoveIt 扩展」的 SO-101 桌面机械臂工作台，统一从 `./so101.sh` 进入。

`Python 3` · `MuJoCo / OMPL` · `ROS 2 Humble` · `本地 Web 控制台` · `Linux / Windows`

![SO-101 双臂 3D 数字孪生控制台、抓放轨迹规划与六轴读回](docs/images/01-workcell-console.webp)

## 为什么使用这套工作台

桌面机械臂学习和交付常被拆成几套互不相通的工具：没有硬件时只能在文档里看抓放流程，接上真机后又要另开串口终端、录制脚本和可视化页面，动作与场景很难复用。

这套工作台把常见路径放在同一个仓库、同一套脚本入口：

- 没有机械臂时，直接在浏览器打开 `/so101-station` 跑通 MuJoCo 三维抓放仿真、避障规划与回放报告。
- 接上双臂串口后，启动 `./so101.sh follower` 或 Windows 独立包 `release_win11/`，即可在 3D 数字孪生界面里实时主从遥操作、查看腕部相机、编排多动作工单并读回六轴角度与力矩。
- 需要继续做 ROS 2 / MoveIt、Gazebo 联调或产线协同扩展时，直接使用仓库内的 `workspaces/so101_ws/` 与 `so101_gz_scene/`。

## 核心产品功能全景

### ① 双臂 3D 数字孪生与实机跟随控制台（`mint_follower_demo/` / `release_win11/`）

面向实机调试与演示的浏览器控制台，把双臂姿态、相机画面、动作库和六轴安全控制集中在同一页：

- **双臂 3D 数字孪生**：左侧 7.4V 主臂作为只读参考，右侧 12V 从臂由编码器实时驱动，可叠加目标虚影对比当前姿态与目标位置。
- **多视角观察**：支持等轴测、正视、侧视、俯视以及腕部相机 POV 视角，并在「并排（左 7.4V 主臂 / 右 12V 从臂）」与「叠合（同轴对比）」之间切换。
- **浏览器原生相机采集**：通过 `navigator.mediaDevices` 直接预览 USB 顶视与腕部相机，免安装 OpenCV 驱动；3D 视口中同步显示相机支架、腕部随动相机与 3D 视锥，并可切换双视锥显示。
- **工位 A/B 与动作编排**：1:1 桌面工位内置 A/B 标定垫与可摆放道具；支持工位 A/B 参数下的离线 3D 轨迹预览（只读预览、不写串口），以及把多个已保存动作和预设点位串联成带循环次数的工单执行。
- **六轴读回与点动**：底部六张关节点卡片实时显示各轴角度、力矩状态与原始编码器读数，支持 `±1°` 电机轴小步点动、录制回放和主从跟随。
- **紧急卸力与角色鉴权**：右上角提供红色一键紧急卸力按钮并绑定 `Esc` 快捷键，触发后立即请求六轴卸力并锁存停止；`mint_follower_demo/` 提供管理员 / 员工两种登录身份，口令由部署环境变量 `SO101_ADMIN_PASSWORD`、`SO101_OPERATOR_PASSWORD` 注入，API 使用 `X-Session-Token` 校验（详见 [安全说明](mint_follower_demo/SECURITY.md)）。Windows 原生包 [release_win11/README_WIN11.md](release_win11/README_WIN11.md) 默认仅监听 `127.0.0.1` 并使用本机防跨站令牌。

### ② MuJoCo 视觉抓放仿真工位 `/so101-station`

不接物理机械臂也能完整演练一次抓放任务：

- 网页工位选择固定工位 A/B 与配方，视觉定位目标后经位置 IK 求解关节目标，再由 OMPL RRTConnect 在 MuJoCo 规划数据上绕开障碍物。
- 规划轨迹带时间与速度约束交给独立 MuJoCo 物理实例执行，输出实际 TCP、关节状态、碰撞检查与目标误差，并生成轨迹回放报告。
- 支持复制和编辑工位参数后重新运行，任务结果可在网页回看报告、轨迹与回放；运行期间禁止切换场景，避免任务与画面错位。
- 相关入口与算法说明见 [工位实验说明](experiments/colab-twin/README.md)、[工位执行器与配方](experiments/colab-twin/STATION_EXECUTOR.md) 和 [MuJoCo 运动规划主线](docs/MUJOCO_MOTION_PLANNING.md)。

### ③ ROS 2 / MoveIt 与 Gazebo 工程栈（`workspaces/so101_ws/` · `so101_gz_scene/`）

面向 ROS 2 Humble 生态的联调、可视化与产线协同扩展：

- `workspaces/so101_ws/` 包含 `so101_description`（URDF/STL 与 RViz 显示）、`so101_bringup`（仿真/实机 bringup 与轨迹控制）、`so101_gazebo`、`so101_moveit_config`、`so101_mujoco`、`yolov8_detector`，以及 Java MES 后端与 Vue 前端源码，可承接任务下发、状态回传和产线协同。
- `so101_gz_scene/` 提供官方模型到 URDF 的坐标映射（`so101_official_to_urdf.yaml`、`mint_joint_map.identity.yaml`）、Gazebo world 生成、轨迹发布与回放、关节状态回放和 RViz / 跟随器联动 launch 文件。
- 详见 [ROS 2 工作区说明](workspaces/so101_ws/README.md)。

### ④ 独立机器人学习资料站 `apps/resources/`

- 基于 Astro + Starlight + Pagefind 的机器人知识与入门导航站点，可独立静态构建，不依赖机械臂控制、ROS 或仿真运行环境。
- 收录 SO-101 / FishBot 公开资源、指南与交付说明，内容检查和静态站点构建均可单独运行；使用方式见 [资料站说明](apps/resources/README.md)。

## 快速开始

前置条件：Python 3；若运行 ROS 工作区需 ROS 2 Humble；若构建资料站需 Node.js 22+。网页工位通过 `./so101.sh workbench` 委托相邻的 FishBot 工作台，请把 `so101` 与 `fishbot-ros2-slam-tools` 放在相邻目录，或在启动前设置 `WORKBENCH_ROOT` 指向工作台仓库。

```bash
# 1. 检查工位环境
./so101.sh workbench doctor

# 2. 启动网页工位，打开终端输出的地址后进入 /so101-station
./so101.sh workbench start

# 3. 启动双臂数字孪生与实机跟随控制台
./so101.sh follower

# 4. 离线检查仓库文件布局
./so101.sh check
```

需要为仿真工位单独准备 Python 虚拟环境时：

```bash
python3 -m venv .venv-station
.venv-station/bin/python -m pip install -r experiments/colab-twin/requirements-station-runtime.txt
export SO101_PYTHON="$PWD/.venv-station/bin/python"
./so101.sh workbench doctor
```

启动网页工位后进入 `/so101-station`，选择工位并点击运行仿真即可体验；需要指定端口时可向 `./so101.sh workbench start` 追加 `--port 5186`。

## 适用场景、硬件前置条件与许可说明

- **默认网页体验**：网页端默认开箱运行三维仿真与离线轨迹预览，无需连接机械臂；`/so101-station` 适合在无硬件环境演练抓放流程与查看轨迹报告。
- **连接真机**：需要准备 SO-101 7.4V 主臂与 12V 从臂、匹配的 USB 串口适配器（如 CH340 / FTDI）、本地标定文件与安全限位配置；`mint_follower_demo/` 启动前需通过环境变量设置 `SO101_ADMIN_PASSWORD` 与 `SO101_OPERATOR_PASSWORD`，详见 [mint_follower_demo/SECURITY.md](mint_follower_demo/SECURITY.md)。串口权限由设备所有者通过 `dialout` 组或 udev 规则配置，标定、串口配置与用户日志仅保存在部署机器本地。
- **ROS 与预训练示例**：`workspaces/so101_ws/` 基于 ROS 2 Humble；`experiments/pretrained-demo/` 保留为 Sawyer 预训练策略（SmolVLA + LeRobot）的独立参考示例，使用方式见 [预训练示例说明](experiments/pretrained-demo/README.md)。
- **许可与来源**：仓库内第三方模型、驱动、教程与资料保留各自上游来源及许可说明；资料站的 Astro / Starlight 依赖与外部资源链接许可见 [apps/resources/THIRD_PARTY.md](apps/resources/THIRD_PARTY.md)。

## 深入文档与开发验证

- 项目状态与架构：[PROJECT.md](PROJECT.md)、[架构说明](docs/ARCHITECTURE.md)、[决策记录](docs/DECISIONS.md)
- 仿真与规划：[MuJoCo 运动规划](docs/MUJOCO_MOTION_PLANNING.md)、[Colab 与工位实验](experiments/colab-twin/README.md)
- 归档与历史整理：[实验存储与云端归档](docs/experiment-storage.md)、[2026-10-31 仓库归集审查](docs/consolidation/2026-10-31.md)、[2026-11-17 分支收敛记录](docs/branch-consolidation-20261117.md)
- 控制台与扩展：[mint_follower_demo 说明](mint_follower_demo/README.md)、[Windows 运行包说明](release_win11/README_WIN11.md)、[ROS 2 工作区](workspaces/so101_ws/README.md)、[资料站](apps/resources/README.md)

本地静态检查与单元测试：

```bash
./so101.sh check
python3 -m unittest discover -s mint_follower_demo/tests
python3 -m unittest discover -s tests
```

资料站独立构建与内容检查：

```bash
cd apps/resources
npm ci
npm run check:content
npm run build
```

### 开发与贡献

新增或调整模块时，请同步更新对应目录的 README 与本地测试；整体目录关系见 [架构说明](docs/ARCHITECTURE.md)，主要设计取舍记录在 [决策记录](docs/DECISIONS.md)。提交前运行 `./so101.sh check` 与上面的单元测试命令即可完成本地回归。
