# Mechrevo Fan Control

面向**机械革命双线三模机型**的 Windows 风扇控制工具，旨在解决 **Type-C 供电时风扇调度过于保守，导致电脑卡顿**的问题。

仅在**机械革命翼龙 15 Pro（GM5HG7A）+ 机械革命电竞控制台 5.17.51.15**上测试过。其他机型、BIOS、EC 或控制台版本不保证可用，请勿直接套用。

程序通过原厂 `GCUService` 的本机接口控制风扇，不直接读写 EC，不需要管理员权限。它不会解除 Type-C 供电的功耗限制。

![程序界面](assets/gui.png)

## 使用

1. 安装并运行与机型匹配的机械革命电竞控制台，确认 `GCUBridge` / `GCUService` 后台服务正常。
2. 运行 `MechrevoFanGUI.exe`，或在项目目录执行：

   ```powershell
   python fan_gui.py
   ```

3. 设置目标转速，点击“应用并保持”。默认只在 Type-C 供电时干预；使用圆口或电池时恢复原曲线。
4. 不再使用时点击“恢复原曲线”或“OEM 默认曲线”。退出程序默认也会还原。

目标转速范围为 20–100%。EC 会平滑调整转速，大幅调整后等待数十秒属于正常现象。

## 命令行

```powershell
.\fan.cmd status       # 查看温度、占空比、转速和风扇曲线
.\fan.cmd boost on     # 原厂强冷
.\fan.cmd boost off
.\fan.cmd duty 80      # 当前风扇表固定为 80%
.\fan.cmd restore      # 恢复当前表的 OEM 默认曲线
```

`duty` 会改写当前性能模式的风扇表；切到其他性能模式后需重新设置。GUI 会额外保存改动前的曲线，并提供原曲线恢复功能。

## 从源码打包

需要 Python 3.10+ 和 PyInstaller：

```powershell
python -m pip install pyinstaller
.\build_fan_gui.ps1
```

生成的 `MechrevoFanGUI.exe` 位于项目根目录。exe、原始 ACPI 表和本机逆向分析产物不会提交到仓库。

## 文档

- [使用与控制说明](FAN_CONTROL.md)
- [开发与交接说明](HANDOFF.md)
- [供电、功耗与风扇调度机理](docs/翼龙15Pro-功耗与风扇调度机理.md)
- [公开资料与实测证据](docs/mechrevo-yll15pro-dual-power-evidence.md)

## 注意

风扇设置会影响温度与硬件保护策略。固件风扇保护生效时，程序会禁用手动控制。出现异常高温、风扇异响或控制状态不一致时，立即恢复 OEM 默认曲线并退出程序。

设置、原曲线备份和日志保存在 `%LOCALAPPDATA%\MechrevoFanGUI\`。公开问题或日志前，请再次检查其中是否包含本机路径或设备标识。
