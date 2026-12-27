# SO-101 6-DOF 机械臂工作台

一套可以直接上手的 SO-101 机械臂工作台：把 MuJoCo 抓放仿真工位（视觉定位 + IK/OMPL + 回放报告）、实机轻量跟随控制端（`mint_follower_demo/`）、ROS/MoveIt 工程（`workspaces/so101_ws/`）与学习资料站（`apps/resources/`）放在同一个仓库里。

## 快速开始

1. 把 `so101` 与 `fishbot-ros2-slam-tools` 放在相邻目录，或用 `WORKBENCH_ROOT` 指向工作台仓库。
2. 检查工作台环境：`./so101.sh workbench doctor`
3. 启动网页工位：`./so101.sh workbench start`，打开输出的地址并进入 `/so101-station`，先选工位再点击运行仿真。

需要单独准备仿真 Python 环境时：

```bash
python3 -m venv .venv-station
.venv-station/bin/python -m pip install -r experiments/colab-twin/requirements-station-runtime.txt
export SO101_PYTHON="$PWD/.venv-station/bin/python"
./so101.sh workbench doctor
```

## 仓库里有什么

| 目录 | 用途 |
| --- | --- |
| `experiments/colab-twin/` | MuJoCo 抓放工位、视觉定位、IK/OMPL 规划、回放报告与历史实验入口 |
| `mint_follower_demo/` | 轻量实机跟随器终端与 Web 控制页，含鉴权、动作导出和离线测试 |
| `workspaces/so101_ws/` | ROS/MoveIt 工作区、Gazebo 场景、Java MES 后端与前端源码 |
| `apps/resources/` | 机器人学习资料站，独立构建并输出静态站点 |
| `so101_gz_scene/` | Gazebo 场景、坐标映射与轨迹回放入口 |
| `tools/` | 工作台启动器、离线布局检查与公开发布检查 |
| `docs/` | 架构、运动规划、实验存储与归档记录 |

## 常用命令

```bash
./so101.sh check                         # 只检查离线文件布局，不连接机械臂
./so101.sh follower                      # 启动独立实机跟随器 Web 应用
./so101.sh workbench start --port 5186   # 指定工位网页端口
python3 -m unittest discover -s mint_follower_demo/tests
```

实机跟随器启动前请先阅读 `mint_follower_demo/SECURITY.md`，通过环境变量注入管理员/操作员口令；标定、串口与用户日志只在部署机器本地保存。

## 能力边界

- 工位默认演示的是 MuJoCo 仿真抓放：支持固定场景、有限物体与坐标范围，草稿预览不等于可执行，不能外推到任意物体或任意程序。
- `./so101.sh check` 和单元测试只验证离线文件与代码，不代表真机、ROS 运行时或物理抓放已经验收。
- 实机跟随器需要本地机械臂、串口与标定配置；未配置硬件时不会自动连接设备。
- ROS 工作区保留 Humble 语义，本机 Jazzy 迁移尚未完成，不能默认宣称已移植。
- `experiments/pretrained-demo/` 中的 SmolVLA 演示驱动的是 Sawyer 仿真示例，尚未适配 SO-101，也不是工位控制策略。

## 归档与开发文档

历史仓库归集与开发记录见[归档核对记录](docs/consolidation/2026-10-31.md)，项目状态与架构见 [PROJECT.md](PROJECT.md) 和 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。
