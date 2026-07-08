# jixiebi

机械臂整套包，包含以下内容：

- 原始 SolidWorks 导出的 URDF 与 STL mesh
- RViz 显示与 `joint_states` 汇总启动文件
- 纯仿真遥控器 `arm_sim_remote.py`
- 硬件遥控器 `arm_remote_gui.py`
- 动作组执行器 `action_group.py`

## 1. 适用环境

- Ubuntu 20.04
- ROS 2 Foxy

## 2. 依赖安装

目标电脑建议先安装：

```bash
sudo apt update
sudo apt install -y \
  ros-foxy-robot-state-publisher \
  ros-foxy-rviz2 \
  ros-foxy-joint-state-publisher-gui \
  python3-serial \
  python3-tk
```

说明：

- `rclpy` 和 `sensor_msgs` 随 ROS 2 Foxy 自带
- 如果没有 `python3-tk`，硬件遥控器和仿真遥控器窗口都无法弹出

## 3. 移植方式

把整个 `jixiebi` 文件夹复制到目标电脑的 ROS 2 工作空间里，例如：

```bash
<your_ws>/src/jixiebi
```

或者直接放到任意目录后，用 `colcon build --base-paths` 指向它也可以。

## 4. 构建

```bash
cd <your_ws>
source /opt/ros/foxy/setup.bash
colcon build --packages-select jixiebi --symlink-install
source <your_ws>/install/setup.bash
```

## 5. 快速自检

确认包已经被 ROS 识别：

```bash
source /opt/ros/foxy/setup.bash
source <your_ws>/install/setup.bash
ros2 pkg list | grep jixiebi
```

如果能看到 `jixiebi`，说明包已经可用。

## 6. 使用教程

### 6.1 只显示模型

仅打开 RViz 和模型，不开仿真遥控器、不开发硬件遥控器：

```bash
source /opt/ros/foxy/setup.bash
source <your_ws>/install/setup.bash
ros2 launch jixiebi display.launch.py gui:=false sine:=false remote:=false
```

### 6.2 打开 RViz + 硬件遥控器

这是最常用模式，会同时打开：

- RViz
- 硬件遥控器窗口

```bash
source /opt/ros/foxy/setup.bash
source <your_ws>/install/setup.bash
ros2 launch jixiebi display_with_hw_remote.launch.py
```

### 6.3 单独运行硬件遥控器

如果只想测试硬件遥控器窗口：

```bash
source /opt/ros/foxy/setup.bash
source <your_ws>/install/setup.bash
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/arm_remote_gui.py
```

### 6.4 纯仿真遥控器

仅打开仿真遥控器，不连实体机械臂：

```bash
source /opt/ros/foxy/setup.bash
source <your_ws>/install/setup.bash
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/arm_sim_remote.py
```

### 6.5 运行动作组

```bash
source /opt/ros/foxy/setup.bash
source <your_ws>/install/setup.bash
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/action_group.py wave
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/action_group.py pick
```

## 7. 动作组命令模式

- `wave` / `hello` / `hi` / `greet`: 打招呼动作组
- `pick` / `pnp` / `grab`: 抓瓶动作组
- `demo` / `test`: 演示动作组

例如：

```bash
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/action_group.py wave
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/action_group.py pick
```

## 8. 推荐启动顺序

### 8.1 只看显示

```bash
ros2 launch jixiebi display.launch.py gui:=false sine:=false remote:=false
```

### 8.2 实体机械臂 + RViz 联动

推荐直接：

```bash
ros2 launch jixiebi display_with_hw_remote.launch.py
```

或者分开两步：

1. 先开 RViz
```bash
ros2 launch jixiebi display.launch.py gui:=false sine:=false remote:=false
```

2. 再开硬件遥控器
```bash
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/arm_remote_gui.py
```

## 9. 硬件映射

- 电机1 -> `j1` 底座，`3200` 步/圈
- 电机3 -> `j2` 大臂，`85760` 步/圈
- 电机2 -> `j3` 小臂，`85760` 步/圈
- `SU 2` -> `j4` 小臂自旋（360°舵机）
- `SA 4` -> `j5` 手腕（位置舵机）

## 10. 常见问题

### 10.1 `Package 'jixiebi' not found`

说明当前终端没有 source 工作空间：

```bash
source /opt/ros/foxy/setup.bash
source <your_ws>/install/setup.bash
```

### 10.2 `display_with_hw_remote.launch.py` 没有弹窗

请先确认：

```bash
python3 <your_ws>/install/jixiebi/share/jixiebi/scripts/arm_remote_gui.py
```

如果报 `tkinter` 相关错误，通常是：

- 没装 `python3-tk`
- 当前终端没有图形显示环境

### 10.3 RViz 会抽搐

一般是多个 `joint_states` 发布源同时在发。

当前包内部已经通过 `joint_states_mux.py` 做了统一汇总，但仍然建议不要同时手动打开多套仿真/遥控脚本。
