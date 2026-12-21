# 机械革命翼龙 15 Pro Type-C / 电池风扇控制（GM5HG7A）

面向**机械革命双显三模机型**的 Windows 风扇控制工具，用于解决 **Type-C（USB-C PD）供电时风扇调度过于保守，导致电脑卡顿、掉帧**的问题。

从 v3.0.0 起，界面重新设计为三个页签；v3.1.0 再加入“固定最低转速”和“自适应目标温度”两种模式；v3.2.0 在曲线图上叠加琥珀色“实际生效”曲线，v3.2.1 进一步降低开销（隐藏空闲时轮询降到 10 秒、控件只在属性变化时重绘），v3.2.2 修正“固定最低转速”状态显示并润色界面；v4.0.0 改为**按供电保存独立挡位**（240W / PD 100W / 电池）并重构曲线页：

- **按供电独立挡位**：240W（圆口）、PD 100W（Type-C）、电池各自拥有独立的挡位列表，可新建、重命名、删除多个曲线；在任意供电下都能编辑另外两个供电，切换供电时自动应用对应挡位。每条曲线应用时仍按当前操作模式的官方基准逐点钳制；
- **自定义风扇曲线**：分别编辑 CPU / GPU 各 16 个温度档位的占空比，**每个点都不得低于该模式自己的官方基准曲线**（编辑器里以虚线显示官方下限，拖动时自动钳制，默认值即官方曲线）；办公模式 9 档（最高 55%）、游戏/自定义 10 档（最高 95%）、狂暴 11 档（最高 100%），不会互相串用；
- **固定最低转速**：每个供电独立记忆。输入一个目标百分比，当前曲线中低于该值的点会被抬到该值，高于该值的点保持不变（例如 40% 会把 0/30/35% 抬到 40%，45% 以上不动）；
- **目标温度控制**：每个供电独立记忆目标温度与自适应开关。温度达到或超过目标时自动抬高当前供电选中的挡位，低于目标 2°C 以上时缓慢回落；切换供电或操作模式时动态偏移归零；
- **自适应模式**：在目标温度闭环上增加温度 EMA 平滑和渐变限速（每次写入升速最多 +8%、降速最多 -3%，带 1°C 回差），减少风扇忽高忽低，同时继续按目标温度收敛；
- **按供电类型生效**：圆口 240W / Type-C PD 100W / 电池可分别勾选（默认 Type-C + 电池开启，圆口关闭）；未勾选的供电会暂停并恢复原曲线，但保留该供电的挡位与设定。

仅在**机械革命翼龙 15 Pro（GM5HG7A）+ 机械革命电竞控制台 5.17.51.15**上测试过。其他机型、BIOS、EC 或控制台版本不保证可用，请勿直接套用。

程序通过原厂 `GCUService` 的本机接口控制风扇，不直接读写 EC，不需要管理员权限。它不会解除 Type-C 供电的功耗限制。

![机械革命翼龙 15 Pro 风扇控制界面](assets/gui.png)

## 什么时候适用

- 翼龙 15 Pro 用 Type-C / USB-C PD 充电时明显卡顿、掉帧，玩游戏或高负载时尤其严重；
- 原厂曲线在 Type-C 或电池供电下偏保守，希望按温度档位上调 CPU / GPU 风扇曲线；
- 希望只设一个温度上限（如 CPU 80°C、GPU 75°C），让工具自动加风直到温度压到目标以下；
- 希望只在 Type-C / 电池时生效，插回原装 240W 圆口时自动恢复原厂或控制台曲线。

它只调整风扇调度，不提升 Type-C 供电功率。如果卡顿不是风扇调度引起的，这个工具不能解决。

## 支持范围

| 项目 | 说明 |
|---|---|
| 适用机型 | 机械革命双显三模机型 |
| 实测机型 | 翼龙 15 Pro（MECHREVO Yilong 15 Pro） |
| 板号 | GM5HG7A |
| 控制台 | 机械革命电竞控制台 5.17.51.15（唯一测试版本） |
| 测试基线 | BIOS N.1.08MRO16，EC 1.15 |
| 供电 | 圆口 240W / Type-C PD / 电池；默认在 Type-C 与电池下干预，圆口保持原厂策略 |

## 使用

1. 安装并运行与机型匹配的机械革命电竞控制台，确认 `GCUBridge` / `GCUService` 后台服务正常。
2. 运行 `MechrevoFanGUI.exe`，或在项目目录执行：

   ```powershell
   python fan_gui.py
   ```

3. **曲线调节**页：
   - 顶部第一行为供电选择：`240W`、`PD 100W`、`电池`，`●` 为当前供电；点击即可编辑任意供电（右侧会提示“当前供电 / 正在编辑”）。
   - 第二行为该供电的自定义挡位列表：点击挡位切换、`＋ 新建` 创建、`重命名` / `删除` 管理；第三行“快速基准”可把游戏 / 办公 / 狂暴的官方曲线复制到当前草稿再微调。
   - 左侧为 CPU、右侧为 GPU 风扇曲线。横轴是该模式风扇表的温度档位（办公 9 档、游戏/自定义 10 档、狂暴 11 档），纵轴为占空比 0–100%。
   - 实线为草稿曲线，虚线为该模式官方基准（下限），琥珀色点线为当前实际生效的曲线（来自实时风扇表；该槽位未生效时不显示）。拖动节点只能落在官方基准之上；按“官方基准 / 温和 +10 / 性能 +20 / 全速 100”可一键生成预设后再微调。
   - 编辑当前供电时点击“应用自定义挡位并保持”会立即写入硬件；编辑其他供电时按钮变为“保存到…（切换后生效）”，只保存到 `state.json`，不会提前改写硬件。
   - 曲线下方“固定最低转速”滑块 + 按钮：开启后把当前曲线中低于该百分比的地方抬到该值，更高的地方不变；再点一次可关闭并恢复原曲线。
4. **目标温度**页：
   - 拖动 CPU / GPU 目标温度（45–95°C），点击“启用目标温度控制”。
   - 温度达到或超过目标时自动抬高曲线（每轮询最多 +20%），低于目标 2°C 以上时缓慢回落（每轮询 1–4%）；写入节流为 4 秒一次。
   - 已保存自定义曲线时以其为基准，否则以官方基准为下限；点击“停止目标温度控制”后恢复自定义曲线，未保存自定义曲线时恢复改动前的原曲线。
   - 勾选“自适应模式（温度平滑 + 渐变限速）”后，温度采样先做 EMA 平滑，每次写入升速最多 +8%、降速最多 -3%，并保留 1°C 回差，风扇过渡更平滑。
5. **设置与状态**页：
   - 供电策略默认勾选“Type-C 供电”和“电池供电”，不勾选“圆口交流电”。未勾选的供电类型下自动暂停并恢复原曲线，设定会记住，切回已勾选供电时自动应用。
   - 其余行为设置（退出还原、外部修改后自动重新固定、关闭最小化到托盘、登录后静默自启动）与旧版一致。
6. 不再使用时点击“恢复当前模式原曲线”或“OEM 默认曲线”。退出程序默认也会还原风扇曲线；设置页另有“恢复全部模式原曲线”，会清除所有模式已保存的曲线与目标温度设定。

目标占空比可以设为 0–100%，但每个点最终都不低于官方基准。EC 会平滑调整转速，大幅调整后等待数十秒属于正常现象。显式点击恢复按钮会清除自定义曲线与目标温度设定。

## 命令行

```powershell
.\fan.cmd status       # 查看温度、占空比、转速和风扇曲线
.\fan.cmd boost on     # 原厂强冷
.\fan.cmd boost off
.\fan.cmd duty 80      # 当前风扇表固定为 80%
.\fan.cmd restore      # 恢复当前表的 OEM 默认曲线
```

命令行入口不经过 GUI 的官方下限钳制、目标温度控制与改动前备份，仅作为底层调试工具使用。GUI 才是推荐入口。

## 关闭与重启

- 点窗口关闭按钮：默认最小化到托盘继续运行；关闭“关闭窗口后最小化到托盘”后才会退出，并按“退出时还原”恢复。
- 退出后再次启动：若已保存自定义曲线或启用了目标温度，且当前供电已勾选，会重新应用到当前风扇表；未勾选的供电保持 OEM/控制台曲线。
- 未退出直接重启：程序不额外执行关机还原，状态已实时保存；重启后由登录自启动按当前供电与设定处理。存在供电限定时必须保留“登录后静默启动”，否则重启后无法执行供电策略。
- 自启动只认用户显式保存在 `state.json` 的 `autostart` 设置。仅存在旧启动项不会让新版自动开机启动；程序启动时会清理旧版 `.lnk`/直接 exe 启动项。
- 实际入口是启动文件夹 `MechrevoFanGUI.vbs` 加 `HKCU\...\Run` 备份。VBS 会同时检查 exe 和 `%LOCALAPPDATA%\MechrevoFanGUI\autostart.on` 标记；软件目录被删或标记被关时，脚本静默删除自身、标记和注册表项，下次开机不报错。
- 若重启中断了曲线写入，程序会识别半写入状态并保留原备份，不会把残缺曲线当成新的还原基准。

## 兼容旧版状态

`%LOCALAPPDATA%\MechrevoFanGUI\state.json` 会自动从 v2 / v3 迁移到 v4（无需手工处理；v3.1.0 新增的 `desired.fixed` 与 `desired.temp.adaptive` 在旧状态中缺省为关闭）：

- v3 的单条全局 `desired.curve` 会归到最近一次活动的风扇表（`desired.curves.<表名>`），不会复制到所有模式；
- 旧的“固定占空比”工作设定会转换为一条平直的自定义曲线，并在首次应用时按该模式官方基准抬升；
- 旧的 `only_type_c=true` 迁移为“Type-C + 电池生效、圆口不生效”，旧的 `only_type_c=false` 迁移为三类供电全部生效；
- 原曲线备份（`backup`）按表保存，继续作为该模式的官方基准与还原依据。

## 温度显示

- CPU 温度来自原厂 `GCUService`
- GPU0、GPU1 通过 Windows 自带 `D3DKMT` 接口读取，无需下载组件、无需管理员权限，不按硬件名称匹配
- 固定显示两个 GPU 槽位：混合模式下 GPU0 为核显、GPU1 为独显；核显模式或独显直连时未启用的槽位显示 `0`，不隐藏
- 目标温度控制中，GPU 温度取 GPU0/GPU1 的较高值；两个 GPU 温度都不可用时回退使用 CPU 温度

## 性能占用

- 状态每 2 秒读取一次，完整风扇曲线每 10 秒读取一次，避免高频请求 OEM 服务
- GPU0/GPU1 温度最多每 2 秒读取一次，复用同一轮询节奏
- 目标温度控制仅在温度越界时写入，并且两次写入至少间隔 4 秒
- 窗口可见时每 200ms 处理一次界面消息，最小化到托盘后降到 500ms
- 托盘隐藏时只保留最新状态快照、不重绘控件，从托盘显示时一次性刷新
- 托盘隐藏且没有任何控制策略时，状态轮询从 2 秒降到 10 秒；重新显示时立即补一次
- 模式槽位按钮、固定转速按钮只在文本/颜色变化时更新；每个槽位的 OEM 表每次快照最多读取一次
- 不扫描网卡等无关硬件，不使用第三方运行时

## 从源码打包

需要 Python 3.10+（带 Tk）和 PyInstaller：

```powershell
python -m pip install pyinstaller
.\build_fan_gui.ps1
```

生成的 `MechrevoFanGUI.exe` 位于项目根目录。exe、原始 ACPI 表和本机逆向分析产物不会提交到仓库。

## 常见检索词

机械革命 翼龙15Pro 风扇控制、翼龙 15 Pro Type-C 供电卡顿、USB-C PD 掉帧、100W PD 玩游戏卡、风扇调度保守、风扇转速低、自定义风扇曲线、目标温度、FAN_BOOST 强冷、GM5HG7A 风扇曲线、双显三模、GCUService、电竞控制台 5.17.51.15、MECHREVO Yilong 15 Pro fan control。

## English

Windows fan control utility for the MECHREVO Yilong 15 Pro (GM5HG7A), intended for MECHREVO dual-GPU, triple-mode laptops. It addresses stuttering and frame drops on Type-C / USB-C PD power caused by overly conservative fan scheduling. Since v3.0.0 it keeps a separate custom curve for each operating-mode fan table (gaming M1T*, office M2T*, turbo M3T*, custom M4T*), clamps every point to that mode's own official baseline, and applies inactive modes only after they become active. v3.1.0 adds a fixed-minimum duty mode (raise only the low points to a target percentage) and an adaptive target-temperature mode (EMA-smoothed samples with ramp-limited up/down steps). v3.2.0 overlays the live effective curve on the chart and skips UI redraws while the window is hidden in the tray. It also provides a closed-loop target-temperature mode and per-power-source policies (round jack / Type-C / battery). Tested only with MECHREVO Control Center 5.17.51.15. It controls fans through the OEM `GCUService` local interface and does not bypass the Type-C power limit.

## 文档

- [使用与控制说明](FAN_CONTROL.md)
- [开发与交接说明](HANDOFF.md)
- [供电、功耗与风扇调度机理](docs/翼龙15Pro-功耗与风扇调度机理.md)
- [公开资料与实测证据](docs/mechrevo-yll15pro-dual-power-evidence.md)

## 注意

风扇设置会影响温度与硬件保护策略。固件风扇保护生效时，程序会禁用手动控制。出现异常高温、风扇异响或控制状态不一致时，立即点击“OEM 默认曲线”并退出程序。

设置、原曲线备份和日志保存在 `%LOCALAPPDATA%\MechrevoFanGUI\`。`state.json` 和 `actions.log` 可读取 UTF-8（含 BOM）或 GBK，写回时统一为 UTF-8。公开问题或日志前，请再次检查其中是否包含本机路径或设备标识。
