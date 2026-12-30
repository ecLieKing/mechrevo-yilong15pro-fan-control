# 机械革命风扇控制

## MechrevoFan v6

Windows 11 x64 原生风扇控制工具，双击单文件 EXE 即可运行。支持翼龙 15 Pro GM5HG7A 的自定义模式曲线、预设、强冷、三路温度和登录自启动。

**风扇曲线仅在机器处于「自定义」模式时由 MechrevoFan 接管。** 切到办公、均衡或狂暴时，程序会将风扇曲线控制交还给原厂策略。

[下载 MechrevoFan.exe](https://github.com/ecLieKing/mechrevo-yilong15pro-fan-control/releases/latest/download/MechrevoFan.exe) · [使用说明](MechrevoFan/README.md) · [开发与发布交接](MechrevoFan/HANDOFF.md)

## 历史版本 v5.0.0

Windows 风扇控制工具，面向机械革命双显三模机型。Type-C（USB-C PD）供电时，如果原厂风扇调度偏保守并引起高温卡顿，可以通过本工具提高 CPU/GPU 风扇占空比。工具通过原厂 `GCUService` 的本机接口工作，无需管理员权限。Type-C 供电的功耗上限由设备和固件管理。

历史实机基线为**翼龙 15 Pro（GM5HG7A）**、电竞控制台 **5.17.51.15**、BIOS **N.1.08MRO16**、EC **1.15**。新版已在同型号设备的圆口供电 `M1T1` 表验证保存、启用、回读和恢复；其他实机范围见交接说明。

## 快速开始

1. 安装并运行与机型匹配的机械革命电竞控制台，确认 `GCUBridge` / `GCUService` 后台服务已启动。
2. 运行 `MechrevoFanGUI.exe`，或在项目目录执行 `python fan_gui.py`。
3. 打开**总览**，查看当前供电、风扇表、CPU/GPU 温度和风扇转速。圆口 240W、Type-C 100W、电池各有独立的生效配置，也可以各自选择**跟随控制台**。**临时强冷**是全局开关，关闭后按当前供电和设置恢复调度。
4. 打开**配置**，选一个供电来源，再新建或编辑配置。自定义曲线、固定最低转速和目标温度可分别启用并叠加。需要编辑 CPU/GPU 曲线时点**展开曲线**。
5. 点**保存配置**将草稿存入该供电的配置库，再点**使用此配置**指定这一版。仅保存或再次编辑库中同名配置时，当前生效版本保持原样。离线也能保存和指定配置。指定其他供电的配置后，等切换到该供电且满足策略和硬件条件时才会写入风扇表。
6. 在**设置与诊断**中调整供电策略、退出还原、托盘和登录启动设置，并查看诊断日志。默认允许 Type-C 和电池干预，圆口跟随控制台。需要让当前供电保持控制台策略时，选择**跟随控制台**。

## 曲线与恢复

配置中的自定义曲线和温控均作用于当前活动风扇表。曲线逐点取该表的官方基准作为下限，固定最低转速只抬高低于设定值的点，目标温度再按需抬高占空比。实际转速由 EC 调节，变化可能需要数十秒。固件风扇保护启用时，界面暂停手动和目标温度控制。

- **恢复当前 OEM 默认**调用原厂服务恢复当前活动风扇表，并将当前供电改为跟随控制台。
- **恢复全部原曲线**恢复工具已覆盖且保有备份的风扇表，并将三种供电都改为跟随控制台。
- 两项恢复都会保留已保存的配置库。默认关闭窗口会收至托盘，默认退出程序会还原本次会话的风扇改动并保留生效配置供下次启动使用。

设置、原曲线备份和日志保存在 `%LOCALAPPDATA%\MechrevoFanGUI\`。旧版状态会自动迁移到 v6。登录静默启动由 `state.json` 中的 `settings.autostart` 管理。分享日志前请检查本机路径和设备标识。

## 命令行

```powershell
.\fan.cmd status
.\fan.cmd boost on
.\fan.cmd boost off
.\fan.cmd duty 80
.\fan.cmd restore
```

命令行入口用于底层调试。若需按表钳制官方下限、备份改动前曲线或启用目标温度，请使用 GUI。

## 从源码打包

需要 Python 3.10+（带 Tk）和 PyInstaller。构建脚本使用 Conda 环境中的 Tcl/Tk 和运行时 DLL。

```powershell
python -m pip install pyinstaller
.\build_fan_gui.ps1
```

脚本将构建结果复制到项目根目录的 `MechrevoFanGUI.exe`。根目录中的旧程序运行时，使用 `MechrevoFanGUI.new.exe` 作为输出。

## 文档

- [使用与控制说明](FAN_CONTROL.md)
- [开发与交接说明](HANDOFF.md)
- [供电、功耗与风扇调度机理](docs/翼龙15Pro-功耗与风扇调度机理.md)
- [公开资料与实测证据](docs/mechrevo-yll15pro-dual-power-evidence.md)

## English

Windows fan control for the MECHREVO Yilong 15 Pro (GM5HG7A). The overview shows live power, fan table, temperatures, and RPM. Round-jack AC, USB-C PD, and battery each have a configuration library and an explicit active selection. Configurations can combine a custom curve, minimum fan duty, and target-temperature control. Saving edits updates the library. Select the saved configuration again to apply those edits. You can save or select while offline. Temporary fan boost is global. Fan writes use the local OEM `GCUService` interface and retain the laptop's power limits. Earlier hardware validation used Control Center 5.17.51.15.
