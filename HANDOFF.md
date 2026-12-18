# 交接说明

本文对应 **v1.2.0**（提交 `6ddda94`）。先看“快速接手”和“不能破坏的约束”，再看具体实现。

## 1. 项目做什么

机械革命双显三模机型用 Type-C（USB-C PD）供电时，原厂风扇调度偏保守，容易在温度上来后出现卡顿。本工具通过原厂 `GCUService` 的本机 MQTT 接口调整 CPU/GPU 风扇曲线，不解除 Type-C 功耗限制，不直接写 EC。

已验证环境只有一套：

- 机型：翼龙 15 Pro（GM5HG7A）
- 控制台：机械革命电竞控制台 5.17.51.15
- 基线：BIOS N.1.08MRO16，EC 1.15

其他机型、BIOS、EC、控制台版本不保证兼容。不要直接把本项目当作通用风扇工具发布。

## 2. 快速接手

1. 先运行测试，确认环境有 Tk 和 PyInstaller：

   ```powershell
   python -c "import tkinter, PyInstaller"
   python -m unittest discover -s tests -v
   ```

   当前应有 **24 个测试**。如果 Python 缺 `tkinter`，`tests/test_autostart.py` 会被跳过，不能算完整验证。

2. 读 `fan_core.py` 的 `FanEngine.snapshot()`、`_apply_desired()`、`_apply_manual()`、`_evaluate()`、`_restore_manual_overrides()`。这五个函数覆盖主要状态机。

3. 改界面前读 `fan_gui.py` 的 `_build()` 和 `_apply_state()`。界面只通过 `FanEngine.cmds` 发命令，不直接调 OEM 接口。

4. 没有原厂服务时只做单元测试和模拟界面，不能声称硬件验证通过。实机测试前先确认当前 `state.json` 没有重要手动曲线。

## 3. 运行结构

```text
fan_gui.py
  ├─ FanEngine（fan_core.py，后台线程）
  │    ├─ MQTT 127.0.0.1:13688
  │    ├─ OEM Fan/System Action
  │    ├─ state.json / actions.log
  │    └─ CPU/GPU 曲线写入、备份、恢复、供电门控
  ├─ TrayIcon（fan_tray.py）
  │    └─ 托盘图标、显示主界面、退出还原
  └─ 自启动管理
       ├─ 启动文件夹 MechrevoFanGUI.vbs
       ├─ HKCU Run 备份
       └─ autostart.on 标记

fan_ctl.py / fan.cmd
  └─ 同一 OEM 接口的命令行入口，无 GUI 备份能力
```

所有写操作交给 `GCUService`。只读探针 `tools/read-ec.ps1` 仅用于研究，不要接进主程序写路径。

## 4. 文件地图

| 路径 | 作用 |
|---|---|
| `fan_gui.py` | Tkinter 界面、单实例、托盘协作、自启动管理、开机启动 UI |
| `fan_core.py` | 状态机、OEM MQTT 客户端、CPU/GPU 曲线、恢复、编码兼容、日志 |
| `gpu_temp.py` | Windows 自带 D3DKMT 读取 GPU0/GPU1 温度，固定两个槽位、缺失为 0 |
| `fan_tray.py` | 托盘图标与菜单，纯 ctypes，无第三方依赖 |
| `fan_ctl.py` / `fan.cmd` | 命令行状态、强冷、固定占空比、恢复 OEM 表 |
| `build_fan_gui.ps1` | PyInstaller 单文件打包；根 exe 被占用时写 `MechrevoFanGUI.new.exe` |
| `tests/test_fan_core.py` | Type-C 门控、重启恢复、CPU/GPU 独立控制、半写入恢复 |
| `tests/test_encoding.py` | UTF-8 / UTF-8 BOM / GBK / GB18030 读取与规范化 |
| `tests/test_autostart.py` | VBS 启动器、显式授权、旧启动项拒绝 |
| `tests/test_gpu_temp.py` | D3DKMT 温度换算、双槽位、缺失补 0 |
| `tools/read-ec.ps1` | 只读 EC/MMIO 探针，需管理员权限 |
| `tools/acpi/` | ACPI dump 与命名空间分析；原始表不进仓库 |
| `docs/` | 机理、证据和上游资料 |
| `assets/gui.png` | 界面截图，当前展示 GPU 独立控制 |

仓库忽略：`MechrevoFanGUI.exe`、`*.exe`、`dist/`、`build/`、原始 ACPI 表、`analysis/`、`decompile/`、运行日志和状态文件。

## 5. 持久化数据

目录：`%LOCALAPPDATA%\MechrevoFanGUI\`

### `state.json`

```json
{
  "version": 2,
  "settings": {
    "restore_on_exit": true,
    "auto_reapply": false,
    "last_percent": 80,
    "last_gpu_percent": 80,
    "only_type_c": true,
    "minimize_to_tray": true,
    "autostart": false
  },
  "desired": {
    "manual_pct": 80,
    "gpu_pct": null,
    "table": "M1T1",
    "boost": false
  },
  "tables": {
    "M1T1": {
      "backup": { "CPU": [30], "GPU": [35], "saved_at": "...", "FanControlRespective": false },
      "manual": 80,
      "manual_gpu": 65
    }
  }
}
```

字段约定：

- `desired.manual_pct`：CPU 目标转速。
- `desired.gpu_pct = null`：GPU 同步 CPU；整数：独立 GPU 目标。
- 表记录的 `manual` / `manual_gpu`：该表实际固定的 CPU / GPU 占空比。旧数据缺少 `manual_gpu` 时按 `manual` 兼容。
- `settings.autostart`：自启动的唯一授权来源，默认 `false`。
- `settings.last_percent` / `last_gpu_percent`：UI 恢复或未应用时的默认滑块值。

`load_state()` 对旧数据做容错和迁移；不要删除未知字段的兼容逻辑，除非确认不再需要读取旧版状态。

### `actions.log`

连接、应用、暂停、恢复、退出还原、错误记录。写入统一 UTF-8。

`state.json` 和 `actions.log` 读取顺序：UTF-8（含 BOM）→ GBK → GB18030；写回统一无 BOM UTF-8。`ActionLog` 启动时会把旧 GBK 或带 BOM 日志规范化，避免混合编码。

界面日志字体使用 `Microsoft YaHei UI`。不要改回 Consolas；它缺中文字形，打包版 Tk 可能把首行中文画乱。

## 6. 控制状态机

### 应用固定转速

`_apply_manual(pct, source, gpu_pct)`：

1. 校验 CPU/GPU 都在 20–100%。
2. 读取当前 `Fan/Status` 和 `Fan/Table`。
3. 首次接管某张表时备份当前 CPU/GPU 曲线和 `FanControlRespective`。
4. 关闭强冷，启用 `FanControlRespective`。
5. 分别写 `Type=CPU`、`Type=GPU` 各 16 个温度点，回读必须同时匹配两边目标。
6. 保存 `manual` / `manual_gpu`、`last_percent` / `last_gpu_percent`。

同步模式写成两张相同的平曲线；独立模式可以 CPU 80%、GPU 65%。

### 让位与恢复

默认“让位”：控制台或其他程序修改当前曲线后，结束手动固定，更新备份基准，不覆盖外部修改。`auto_reapply=True` 才自动重新固定。

`_restore_manual_overrides()` 恢复所有有 `manual` 记录的表：先恢复非活动表，最后恢复当前活动表，避免切表时 EC 读到另一张表。当前表恢复后写回备份曲线和原 `FanControlRespective`。

强制重启可能只写完 CPU 或 GPU 一边。`_partially_flat_curve(curve, cpu, gpu)` 识别“一边已压平、另一边仍是原曲线”的半写入状态，保留旧备份，不把残缺曲线当新基准。

### Type-C 门控

`only_type_c=True` 时：

- OEM `PowerMode == "1"` → 圆口。
- `PowerMode == "0"` 且 Windows AC 在线 → Type-C。
- `PowerMode == "0"` 且 Windows AC 离线 → 电池。
- 未知 → 按非 Type-C 处理。

限制：圆口和 Type-C 同时接入时 OEM 可能仍报 `0`，会被判为 Type-C。没有新的可靠判据前不要改成只看 Windows AC。

开启门控后，`desired.manual_pct` / `desired.gpu_pct` 属于供电策略，不绑定某张表：

- 启动、电脑重启或 Type-C 重新接入时，把上次 CPU/GPU 目标应用到当前活动表，即使风扇表名变了。
- 切到圆口或电池时 `_pause_overrides()` 恢复备份曲线/强冷，但保留 `desired`。
- 切 DC 往往同时触发“电源类型变化”和“风扇表变化”。`_evaluate()` 在非 Type-C 状态下不得因 `auto_reapply=False` 清掉 `desired.manual_pct` 或 `desired.gpu_pct`。
- 只有显式“恢复原曲线 / OEM 默认曲线”才清除 `desired`。

## 7. 关闭、退出和重启

- 默认点窗口关闭按钮：最小化到托盘，引擎继续运行，不触发退出还原。
- 关闭“关闭窗口后最小化到托盘”后，点关闭才等于退出；托盘菜单退出也走 `_on_close()`。
- 正常退出且 `restore_on_exit=True`：`_shutdown_session()` 还原硬件，但保留 `desired`，下次 Type-C 启动会重新应用。
- 未退出直接重启：不挂关机钩子，不做关机前 EC 写入。依赖每次操作后的原子状态保存和启动时对账。
- 外部强冷接管、固件风扇保护、OEM 服务断开、控制台改曲线，必须保持现有让位/保护逻辑。

## 8. 自启动

这是最容易改坏的部分，规则固定如下：

1. **唯一授权**：`state.json` 的 `settings.autostart`，默认 `False`。只看启动项文件是否存在不能决定是否自启。
2. **启动检查**：`main()` 遇到 `--background` 先 `load_state()`；`autostart` 非 `True` 就调用 `autostart_set(False)` 并直接退出，不创建窗口、不启动引擎。用于阻止旧版残留拉起新版。
3. **两个入口**：
   - Startup 文件夹：`MechrevoFanGUI.vbs`（UTF-16 带 BOM，支持中文用户名路径）。
   - `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MechrevoFanGUI` → `wscript.exe //B //Nologo "<vbs>"`。
   - 标记文件：`%LOCALAPPDATA%\MechrevoFanGUI\autostart.on`。
4. **自清理**：VBS 每次启动同时检查 exe 和 marker。任一缺失时静默删除 Run 值、marker、自身。删除软件目录后下次登录不报错、不留失效入口。
5. **迁移**：旧版 `.lnk` 和直接指向 exe 的 Run 项在 `autostart_set(True/False)` 中会被覆盖或删除。不要改回直接启动 exe 的机制。
6. **GUI 联动**：开启 Type-C 限定时自动启用自启动，限定开启期间禁止关闭自启动。关闭 Type-C 限定后才能关闭自启动。
7. **单实例**：双入口同时触发时由 `MechrevoFanGUI.singleton` 互斥，第二个实例在 `--background` 下静默退出，不能弹窗。

`autostart_is_enabled()` 只表示 VBS + marker 是否存在，不能作为授权判断。

## 9. 界面约束

- 顶部保持紧凑：标题一行、状态条一条，右侧固定显示 CPU、GPU0、GPU1 三个温度块。GPU0/GPU1 缺失或未启用显示 0，不隐藏槽位；不要再加网卡温度或其他指标。
- 左栏：状态摘要、CPU 目标、快捷档位、GPU 同步开关、可展开 GPU 滑块、应用/强冷、恢复、日志。
- 右栏：运行信息、曲线摘要、偏好设置、退出。
- GPU 同步默认勾选；取消后显示 GPU 滑块，窗口高度不足时自动增高，不能把日志/底部裁掉。
- 界面状态更新统一从引擎队列进入 `_apply_state()`。滑块只在 `_desired_ui_key` 对应目标变化时回填，避免每 2 秒刷新覆盖用户正在拖动但未应用的值。
- 新增控件沿用 `_sp()` 缩放；改完必须用模拟状态检查，别连真实 OEM 服务。

## 10. 性能约束

当前参数：

- `POLL_INTERVAL = 2.0`
- `TABLE_POLL_INTERVAL = 10.0`
- `UI_PUMP_MS = 200`
- `HIDDEN_PUMP_MS = 500`

`_poll()` 每 2 秒只发 `GETSTATUS`；完整曲线每 10 秒发一次 `GET_FAN_SPEED_CURVE_SETTING`。GPU0/GPU1 通过 `gpu_temp.py` 的 Windows D3DKMT 接口读取，`FanEngine._refresh_gpu_temps()` 缓存 2 秒，不新增第三方依赖。不要恢复 1 秒全量轮询或 120ms 常驻 UI 泵。不要引入第三方监控库、网卡温度扫描或高频 WMI 查询。

模拟状态空闲界面实测约 0.16% 单核占用、38 MB 内存；实际值随系统/显卡驱动变化。

## 11. 常见改动指南

### 改曲线或恢复逻辑

先看 `_apply_manual()`、`_restore_manual_overrides()`、`_evaluate()`，确保同步/独立 GPU 都覆盖。改完至少跑：

```powershell
python -m unittest discover -s tests -v
```

再实机验证：应用同步、应用独立 GPU、恢复原曲线、恢复 OEM 默认曲线、退出还原、Type-C/DC 切换。

### 加界面功能

控件只向 `FanEngine.cmds` 投放命令；需要新状态时在 `snapshot()` 增加字段，在 `_apply_state()` 消费。不要在 GUI 线程直接连接 OEM 服务或读写 EC。

### 改自启动

保持 `settings.autostart` 唯一授权、VBS 自清理、双入口、旧 `.lnk` 清理这四条。改完在临时环境检查：

```powershell
python -m unittest discover -s tests -v
python -c "import fan_gui; print(fan_gui.autostart_command()); print(fan_gui._build_autostart_vbs('C:/path/app.exe', 'C:/path/autostart.on'))"
```

不要在测试里实际删除当前用户的启动项。

## 12. 构建与发布

```powershell
python -m pip install pyinstaller
.\build_fan_gui.ps1
```

- 根 `MechrevoFanGUI.exe` 被运行时，脚本输出 `MechrevoFanGUI.new.exe`，不会杀进程。
- 关闭旧程序要用托盘“退出程序（还原风扇设置）”，不要直接 `taskkill`；否则可能跳过退出还原。
- 构建脚本已开 `--optimize 2`，并显式打包 Conda 的 Tcl/Tk/运行时 DLL。

发布前检查：

```powershell
python -m py_compile fan_core.py fan_ctl.py fan_gui.py fan_tray.py tools\acpi\aml_ns.py tools\acpi\aml_report.py
python -m unittest discover -s tests -v
.\build_fan_gui.ps1
git status --short
git diff --check
```

发布步骤：

1. 提交并推送源码，记录提交 SHA。
2. `gh release create vX.Y.Z dist\MechrevoFanGUI.exe --target <sha> --title ... --notes-file -`。
3. 离线包放到 `dist\vX.Y.Z\`：exe + `git archive` 导出的源码 zip。
4. 发布说明写清测试范围、未签名提示、SHA-256，不夸大“已支持所有机型”。

仓库和发布附件都不能包含：本机用户名、完整本机路径、SN、内网 IP/MAC/SSID、原始 ACPI 表、运行状态/日志、厂商二进制。

## 13. 已知问题与限制

- 只在一台翼龙 15 Pro + 控制台 5.17.51.15 上验证；GPU 独立控制、自启动自清理等新改动目前主要是状态机/模拟验证，缺少多机实机回归。
- Type-C 双供电同时接入时判定不完全可靠。
- 固件风扇保护触发后停止手动控制，这是设计行为。
- 原厂 `GCUService` 的 `GpuFanRpm` 计算为 `(EC[0x46C]<<8)|EC[0x46B]`，但 `0x46B` 是 PL2 值，不是 GPU 转速低字节。当前界面沿用原厂 RPM，可能比实际低约 3–4%；实际 GPU 转速应看 `0x46C/0x46D` 大端。尚未在 UI 修正。
- 同占空比不等于同 RPM/风量。实测 80% 时 CPU 约 4083 RPM、GPU 约 4022 RPM，原厂服务会报 GPU 约 3875 RPM。
- GPU0/GPU1 使用 D3DKMT `KMTQAITYPE_ADAPTERPERFDATA`（类型 62）按物理 PCI 适配器顺序读取，过滤虚拟显示适配器；缺失/未启用槽位返回 0。不同 Windows 版本或驱动若不支持该查询，显示 0 而不是报错。不要改成按硬件名称匹配，也不要引入需要下载的传感器库。
- 命令行 `fan_ctl.py` 没有 GUI 的改动前备份，恢复只调用 OEM 默认表。
- 仓库不含原始 ACPI 表和完整反编译产物，机理结论在 `docs/翼龙15Pro-功耗与风扇调度机理.md` 中可复核。

## 14. 禁止事项

- 不要绕过 `GCUService` 直接写 EC。
- 不要向 `Fan/Control` 发手写拼接的非法 JSON，旧版测试服务会崩溃。
- 不要删掉 `FanControlRespective` 的设置/恢复。
- 不要在非 Type-C 状态因 `auto_reapply=False` 清空待应用 CPU/GPU 目标。
- 不要把自启动改回 `.lnk` 或直接指向 exe 的 Run 项。
- 不要把 `--background` 的无条件启动恢复回来。
- 不要恢复 1 秒全量轮询、120ms UI 泵或 4 指标顶部状态栏。
- 不要在文档、日志样例或测试数据里写入本机隐私信息。

## 15. 版本记录

| 版本 | 提交 | 内容 |
|---|---|---|
| v1.0.0 | `a8f95b2` | 初始公开版：双栏界面、隐私清理、文档 |
| v1.1.0 | `b352b02` | 顶部紧凑化、仅 CPU 温度、Type-C 重启恢复与 DC 还原 |
| v1.1.1 | `7d83b75` | 轮询降到 2s/10s、隐藏界面降频、优化打包 |
| v1.1.2 | `b7200ef` | 日志字体修复、UTF-8/GBK 兼容 |
| v1.1.3 | `7bc09b5` | 关闭/重启流程、半写入恢复、自启动与 Type-C 联动 |
| v1.1.4 | `081c533` | 自启动双入口与自修复 |
| v1.1.5 | `763ab1d` | 自启动显式授权、VBS 自清理、旧启动项拒绝 |
| v1.2.0 | `6ddda94` | GPU 风扇独立控制、默认同步 CPU |
| v1.3.0 | `ce9b101` | 原生 D3DKMT 显示 GPU0/GPU1 温度，缺失槽位为 0 |
