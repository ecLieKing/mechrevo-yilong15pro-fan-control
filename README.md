# 机械革命翼龙 15 Pro Type-C 风扇控制（GM5HG7A）

面向**机械革命双显三模机型**的 Windows 风扇控制工具，旨在解决 **Type-C（USB-C PD）供电时风扇调度过于保守，导致电脑卡顿、掉帧**的问题。

仅在**机械革命翼龙 15 Pro（GM5HG7A）+ 机械革命电竞控制台 5.17.51.15**上测试过。其他机型、BIOS、EC 或控制台版本不保证可用，请勿直接套用。

程序通过原厂 `GCUService` 的本机接口控制风扇，不直接读写 EC，不需要管理员权限。它不会解除 Type-C 供电的功耗限制。

![机械革命翼龙 15 Pro Type-C 风扇控制界面](assets/gui.png)

## 什么时候适用

- 翼龙 15 Pro 用 Type-C / USB-C PD 充电时明显卡顿、掉帧，玩游戏或高负载时尤其严重；
- 用原装 240W 圆口正常，换成 100W PD 后性能和流畅度明显下降；
- 怀疑 Type-C 下风扇调度过于保守，想在当前性能模式下固定风扇转速或开启原厂强冷；
- 希望只在 Type-C 供电时修改风扇，切回圆口或电池后自动恢复原厂曲线。

它只调整风扇调度，不提升 Type-C 供电功率。如果卡顿不是风扇调度引起的，这个工具不能解决。

## 支持范围

| 项目 | 说明 |
|---|---|
| 适用机型 | 机械革命双显三模机型 |
| 实测机型 | 翼龙 15 Pro（MECHREVO Yilong 15 Pro） |
| 板号 | GM5HG7A |
| 控制台 | 机械革命电竞控制台 5.17.51.15（唯一测试版本） |
| 测试基线 | BIOS N.1.08MRO16，EC 1.15 |
| 供电 | 圆口 240W / Type-C PD / 电池；默认仅在 Type-C 下干预 |

## 使用

1. 安装并运行与机型匹配的机械革命电竞控制台，确认 `GCUBridge` / `GCUService` 后台服务正常。
2. 运行 `MechrevoFanGUI.exe`，或在项目目录执行：

   ```powershell
   python fan_gui.py
   ```

3. 设置 CPU 目标转速，点击“应用并保持”。GPU 默认勾选“GPU 同步”跟随 CPU；取消同步后可单独设置 GPU 转速。默认只在 Type-C 供电时干预；使用圆口或电池时恢复原厂或控制台自定义曲线。
4. 开启“仅在 Type-C 供电时生效”后，程序或电脑重启时会在 Type-C 下自动恢复上一次固定的转速；切到圆口或电池时自动暂停并恢复原策略。
5. 不再使用时点击“恢复原曲线”或“OEM 默认曲线”。退出程序默认也会还原。

目标转速范围为 20–100%。EC 会平滑调整转速，大幅调整后等待数十秒属于正常现象。显式点击恢复按钮会清除已记住的固定转速。

## 命令行

```powershell
.\fan.cmd status       # 查看温度、占空比、转速和风扇曲线
.\fan.cmd boost on     # 原厂强冷
.\fan.cmd boost off
.\fan.cmd duty 80      # 当前风扇表固定为 80%
.\fan.cmd restore      # 恢复当前表的 OEM 默认曲线
```

`duty` 会改写当前性能模式的风扇表；切到其他性能模式后需重新设置。GUI 会额外保存改动前的曲线，并提供原曲线恢复功能。

## 关闭与重启

- 点窗口关闭按钮：默认最小化到托盘继续运行；关闭“关闭窗口后最小化到托盘”后才会退出，并按“退出时还原”恢复。
- 退出后再次启动：若开启 Type-C 限定且当前为 Type-C，会重新应用上次固定转速；圆口或电池下保持 OEM/控制台曲线。
- 未退出直接重启：程序不额外执行关机还原，状态已实时保存；重启后由登录自启动按当前供电处理。开启 Type-C 限定会自动开启并要求保留“登录后静默启动”，否则重启后无法执行供电门控。
- 自启动只认用户显式保存在 `state.json` 的 `autostart` 设置。仅存在旧启动项不会让新版自动开机启动；程序启动时会清理旧版 `.lnk`/直接 exe 启动项。
- 实际入口是启动文件夹 `MechrevoFanGUI.vbs` 加 `HKCU\...\Run` 备份。VBS 会同时检查 exe 和 `%LOCALAPPDATA%\MechrevoFanGUI\autostart.on` 标记；软件目录被删或标记被关时，脚本静默删除自身、标记和注册表项，下次开机不报错。
- 若重启中断了曲线写入，程序会识别半写入状态并保留原备份，不会把残缺曲线当成新的还原基准。

## 温度显示

- CPU 温度来自原厂 `GCUService`
- GPU0、GPU1 通过 Windows 自带 `D3DKMT` 接口读取，无需下载组件、无需管理员权限，不按硬件名称匹配
- 固定显示两个 GPU 槽位：混合模式下 GPU0 为核显、GPU1 为独显；核显模式或独显直连时未启用的槽位显示 `0`，不隐藏

## 性能占用

- 状态每 2 秒读取一次，完整风扇曲线每 10 秒读取一次，避免高频请求 OEM 服务
- GPU0/GPU1 温度最多每 2 秒读取一次，复用同一轮询节奏
- 窗口可见时每 200ms 处理一次界面消息，最小化到托盘后降到 500ms
- 不扫描网卡等无关硬件，不使用第三方运行时
- 模拟状态下的空闲界面实测约 0.16% 单核占用、38 MB 内存；实际值随系统和显卡驱动略有差异

## 从源码打包

需要 Python 3.10+ 和 PyInstaller：

```powershell
python -m pip install pyinstaller
.\build_fan_gui.ps1
```

生成的 `MechrevoFanGUI.exe` 位于项目根目录。exe、原始 ACPI 表和本机逆向分析产物不会提交到仓库。

## 常见检索词

机械革命 翼龙15Pro 风扇控制、翼龙 15 Pro Type-C 供电卡顿、USB-C PD 掉帧、100W PD 玩游戏卡、风扇调度保守、风扇转速低、FAN_BOOST 强冷、GM5HG7A 风扇曲线、双显三模、GCUService、电竞控制台 5.17.51.15、MECHREVO Yilong 15 Pro fan control。

## English

Windows fan control utility for the MECHREVO Yilong 15 Pro (GM5HG7A), intended for MECHREVO dual-GPU, triple-mode laptops. It addresses stuttering and frame drops on Type-C / USB-C PD power caused by overly conservative fan scheduling. Tested only with MECHREVO Control Center 5.17.51.15. It controls fans through the OEM `GCUService` local interface and does not bypass the Type-C power limit.

## 文档

- [使用与控制说明](FAN_CONTROL.md)
- [开发与交接说明](HANDOFF.md)
- [供电、功耗与风扇调度机理](docs/翼龙15Pro-功耗与风扇调度机理.md)
- [公开资料与实测证据](docs/mechrevo-yll15pro-dual-power-evidence.md)

## 注意

风扇设置会影响温度与硬件保护策略。固件风扇保护生效时，程序会禁用手动控制。出现异常高温、风扇异响或控制状态不一致时，立即恢复 OEM 默认曲线并退出程序。

设置、原曲线备份和日志保存在 `%LOCALAPPDATA%\MechrevoFanGUI\`。`state.json` 和 `actions.log` 可读取 UTF-8（含 BOM）或 GBK，写回时统一为 UTF-8。公开问题或日志前，请再次检查其中是否包含本机路径或设备标识。
