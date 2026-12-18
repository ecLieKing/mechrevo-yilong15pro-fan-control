# 开发与交接说明

## 项目范围

这个项目解决一个具体问题：机械革命双显三模机型在 Type-C 供电时风扇调度过于保守，容易造成卡顿。工具通过原厂控制服务调整风扇曲线，不解除 Type-C 的功耗限制。

已验证环境只有一套：机械革命翼龙 15 Pro（GM5HG7A）、机械革命电竞控制台 5.17.51.15。接手新机型或新控制台版本时，不要假设寄存器、风扇表结构或 Action 行为完全一致。

## 运行结构

```text
fan_gui.py
  ├─ FanEngine（fan_core.py）
  │    ├─ MQTT over 127.0.0.1:13688
  │    ├─ OEM Fan/System Action
  │    ├─ state.json / actions.log
  │    └─ 风扇曲线备份与恢复
  └─ TrayIcon（fan_tray.py）
       └─ Shell_NotifyIcon / 单实例唤醒

fan_ctl.py
  └─ 同一 OEM 本机接口的命令行控制入口
```

所有写风扇操作都交给 `GCUService`。不要新增直接写 EC 的路径；这会绕过原厂服务状态机，也会和现有恢复逻辑冲突。

## 文件说明

| 文件 | 用途 |
|---|---|
| `fan_gui.py` | Tkinter 主界面、单实例、托盘协作、开机启动设置 |
| `fan_core.py` | 状态机、OEM MQTT 客户端、曲线应用/恢复、供电门控、日志 |
| `fan_tray.py` | Windows 托盘图标和菜单，不依赖第三方包 |
| `fan_ctl.py` / `fan.cmd` | 命令行状态、强冷、固定占空比、恢复默认表 |
| `build_fan_gui.ps1` | PyInstaller 单文件打包；根 exe 被占用时输出 `MechrevoFanGUI.new.exe` |
| `tools/read-ec.ps1` | 只读 EC/MMIO 探针，需管理员权限，仅用于研究 |
| `tools/acpi/` | ACPI dump 与命名空间分析工具；原始表不进公开仓库 |
| `docs/` | 机型机理、证据和上游资料 |
| `assets/` | 图标和界面截图 |

## 状态与恢复

运行状态保存在 `%LOCALAPPDATA%\MechrevoFanGUI\`：

- `state.json`：设置、目标转速、各风扇表备份、`FanControlRespective` 原值。`desired.manual_pct` 是 CPU 目标，`desired.gpu_pct=None` 表示 GPU 同步 CPU，整数表示独立 GPU 目标；每张表的 `manual`/`manual_gpu` 保存实际固定值，旧状态缺少 `manual_gpu` 时按 CPU 值兼容；
- `actions.log`：连接、应用、恢复和错误记录。

两者读取时都按 UTF-8（含 BOM）→ GBK → GB18030 顺序解码，写回统一为无 BOM UTF-8。`ActionLog` 启动时会把旧的 GBK/带 BOM 日志一次性规范化，避免混合编码。界面日志使用 `Microsoft YaHei UI`，不要改回 Consolas；后者缺少中文字形，打包版 Tk 可能出现首行乱码。对应测试在 `tests/test_encoding.py`。

固定曲线前先备份当前表。退出还原优先写回这份备份；没有备份时只能恢复 OEM 默认表。修改恢复逻辑时，必须同时覆盖以下场景：

1. 用户主动退出；
2. 托盘菜单退出；
3. 供电从 Type-C 切走；
4. OEM 服务断开；
5. 固件风扇保护触发；
6. 控制台或其他程序改曲线。

默认策略是“让位”：外部程序改变曲线后，本工具不自动覆盖。`auto_reapply` 必须由用户显式开启。

开启 `only_type_c` 时还有一条独立规则：记住的 `desired.manual_pct` 属于供电策略，不绑定某一张风扇表。启动、重启或 Type-C 重新接入时，自动应用到当前活动表；切到圆口或电池时走 `_pause_overrides()` 恢复备份曲线，并保留目标转速。切到 DC 往往同时触发电源类型变化和风扇表变化，`_evaluate()` 在非 Type-C 状态下不得因 `auto_reapply=False` 清掉 `desired.manual_pct`。显式恢复曲线才会清除该目标。对应回归测试在 `tests/test_fan_core.py`。

关闭与重启约束：

- 默认关闭窗口仅隐藏到托盘，不退出引擎；只有关闭“最小化到托盘”或托盘菜单退出才走 `_shutdown_session()`。
- 正常退出且 `restore_on_exit=True` 会还原硬件，但不清除 `desired.manual_pct`；下次启动在 Type-C 下仍可自动应用。
- 未退出直接重启时不挂关机钩子、不做关机前 EC 写入；依赖每次操作后的原子状态保存和启动时对账。
- `only_type_c` 与登录自启动绑定：开启 Type-C 限定时自动启用自启动，限定开启期间禁止关闭自启动；旧配置启动后会自动补齐。否则重启后无人执行门控，OEM JSON 中的固定曲线可能留在圆口/电池模式。
- 自启动的唯一真相是 `settings.autostart`（默认 False）。`autostart_is_enabled()` 只表示文件是否存在，不能用于决定是否自启；`_init_autostart_var()` 必须读引擎 state，False 时调用 `autostart_set(False)` 清理旧入口。`--background` 启动时 `main()` 先检查 state，`autostart` 非 True 立即清理并退出，防止旧版残留拉起新版。
- 实际入口：Startup 文件夹 `MechrevoFanGUI.vbs`（UTF-16 写，支持中文用户名路径）+ HKCU Run 指向 `wscript.exe //B //Nologo <vbs>` 备份 + `%LOCALAPPDATA%\MechrevoFanGUI\autostart.on` 标记。VBS 同时检查 exe 与标记；任一缺失时 `RegDelete` Run 值、删标记、删自身。不要改回直接指向 exe 的 Run 项或 `.lnk`，否则删除软件后会弹找不到目标。旧 `.lnk` 和旧 Run 值在 `autostart_set(True/False)` 中都会被覆盖或清理。
- 双入口同时触发时依赖 `MechrevoFanGUI.singleton` 互斥，第二个实例在 `--background` 下静默退出。
- 强制重启可能中断 CPU/GPU 两次曲线写入。`_partially_flat_curve()` 识别“一边已压平、一边仍是原曲线”的半写入状态，保留原备份，不把残缺曲线覆盖成新基准。

## Type-C 门控

`only_type_c=True` 是项目默认行为。当前判定组合：

- `Fan/Status.PowerMode == "1"`：圆口交流电；
- `PowerMode == "0"` 且 Windows 报告 AC 在线：Type-C；
- `PowerMode == "0"` 且 AC 离线：电池；
- 读取失败：未知，按非 Type-C 处理。

圆口和 Type-C 同时接入时，OEM 可能仍报告 `0`。这是已知限制，不要在没有新的可靠判据前改成只信 Windows AC 状态。

## 修改界面

界面只负责显示状态和把命令放进 `FanEngine.cmds`，不要在这里直接调 OEM 接口。状态更新统一从引擎队列进入 `_apply_state()`。新增控件时遵守三条：

1. 常用操作留在左栏；
2. 设置和上下文留在右栏；
3. 日志默认可见，但不能挤压主要控制。

界面修改后至少做：

```powershell
python -m py_compile fan_gui.py fan_core.py fan_tray.py fan_ctl.py
```

再用不连接 OEM 服务的模拟状态检查窗口，避免测试时误改真实风扇。

## 修改控制逻辑

重点风险在 `fan_core.py`。任何改动前先读这些行为：

- `FanControlRespective` 需要先启用，某些曲线才会生效；
- 强冷会覆盖手动曲线，应用工作转速前必须关闭；
- 风扇表包含 CPU/GPU 各 16 个温度点，二者可独立压平；`_write_curve_only()` 按 `Type=CPU/GPU` 分别写表，回读必须同时匹配两边的目标曲线；
- EC 平滑调速，写入后 PWM 不会立即到位；
- 监控流可能由原厂控制台先打开，退出时不能一律关闭；
- 不能向 `Fan/Control` 发手工拼接的非法 JSON，测试版 `GCUService` 可能因此崩溃。

改完后用 GUI 的“恢复原曲线”和“OEM 默认曲线”各验证一次。没有 OEM 服务时，只能做导入、语法和状态机级测试，不能声称硬件验证通过。

### 性能约束

不要恢复 1 秒全量轮询和 120ms 常驻界面泵。当前参数是 `POLL_INTERVAL=2.0`、`TABLE_POLL_INTERVAL=10.0`、`UI_PUMP_MS=200`、`HIDDEN_PUMP_MS=500`。`_poll()` 只在曲线周期到达时发送 `GET_FAN_SPEED_CURVE_SETTING`；其他轮询只发 `GETSTATUS`。不要引入 GPU/网卡温度扫描、第三方监控库或高频 WMI 查询。对应测试会检查曲线轮询间隔。

## 构建

```powershell
python -m pip install pyinstaller
.\build_fan_gui.ps1
```

脚本用项目目录定位资源，不包含机器绝对路径。Conda Python 的 Tcl/Tk 和部分运行时 DLL 需要显式加入打包参数。

如果旧 exe 正在运行，脚本会输出 `MechrevoFanGUI.new.exe`。关闭旧程序后替换即可；不要强行结束正在执行风扇恢复流程的进程。

## 发布前检查

```powershell
python -m py_compile fan_core.py fan_ctl.py fan_gui.py fan_tray.py tools\acpi\aml_ns.py tools\acpi\aml_report.py
python -m unittest discover -s tests -v
.\build_fan_gui.ps1
git status --short
git diff --check
```

再检查仓库内没有：

- 本机用户名、完整本机路径；
- 设备 SN、主板序列号；
- 内网 IP、MAC、Wi-Fi 名称；
- 原始 ACPI 表和运行状态文件；
- 没有说明来源的厂商二进制。

公开 exe 应通过 GitHub Release 上传，不提交到源码仓库。

## 已知限制

- 只在一台翼龙 15 Pro 和一个控制台版本上验证；
- Type-C 判定在双供电同时接入时不完全可靠；
- 风扇保护触发后，程序按设计停止手动控制；
- 命令行工具没有 GUI 的“改动前原曲线”备份；
- 仓库不包含原始 ACPI 表和完整反编译产物，相关结论在 `docs/翼龙15Pro-功耗与风扇调度机理.md` 中复现；
- 没有自动化硬件测试。硬件行为必须靠实机只读状态、应用、恢复三步人工验证。
