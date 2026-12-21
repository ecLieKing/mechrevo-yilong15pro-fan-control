# 交接说明

本文对应 **v4.0.0**（按供电独立挡位 + 固定最低转速 + 自适应目标温度 + 实际生效曲线叠加 + 三页签界面）。先看“快速接手”和“不能破坏的约束”，再看具体实现。

## 1. 项目做什么

机械革命双显三模机型用 Type-C（USB-C PD）或电池供电时，原厂风扇调度偏保守，容易在温度上来后卡顿。本工具通过原厂 `GCUService` 的本机 MQTT 接口调整 CPU/GPU 风扇曲线，不解除功耗限制，不直接写 EC。

v4.0.0 新增：

- 状态 **v5**：`desired.sources` 下按 `ac`（240W）、`type_c`（PD 100W）、`battery` 分别保存挡位列表 `profiles`、当前挡位 `profile`、固定最低转速与目标温度；`desired.curves` / `desired.temp` / `desired.fixed` 降级为当前供电的**物化缓存**，供现有应用/温控代码使用。
- 曲线页重构：第一行供电切换，第二行自定义挡位（新建 / 重命名 / 删除），第三行“快速基准”（游戏 / 办公 / 狂暴只复制官方曲线到草稿）。可在任意供电下编辑另外两个供电，保存后切换供电自动应用。
- 切换供电：`_evaluate()` 检测 `classify_power()` 变化 → `_materialize_source()` 重新按该供电挡位计算所有表的钳制曲线 → 排队 `_apply_desired`；没有挡位/固定/目标温度时恢复原曲线。
- 新增命令：`save_profile` / `select_profile` / `delete_profile` / `rename_profile` / `restore_source`；`fixed` / `set_temp` / `set_adaptive` 增加可选 `source` 参数。旧 `save_curve` / `clear_curve` 保留兼容。
- 测试 83 → 88（挡位按供电保存、切换供电物化并应用、固定/目标温度按供电、重命名/删除、v4→v5 迁移）。

v3.2.2 新增：

- 模式判定修正：目标温度已启用但动态偏移为 0 时，不再显示“目标温度控制中”；有固定最低转速则显示“固定最低转速保持中”，目标温度重新产生偏移后回到“目标温度控制中”。`snapshot()` 的 `mode` 新增 `"fixed"`。
- 槽位状态行补充“固定 40%”“目标温度 +18%”等当前生效信息；曲线页底部说明会区分“目标温度正在提速 / 偏移 0% 暂未提速”。
- 界面润色：更深的背景与卡片层次、标题下青色渐变分隔线、状态标题左侧动态色条、按钮悬停反馈；README 截图同步更新。
- 测试 80 → 83（固定模式、提温模式、仅目标温度模式）。

v3.2.1 新增（性能）：

- 快照去重：OEM 表缓存不再每次 `deepcopy`；活动表温度点/档位/标签按 `self._table` 对象缓存；槽位直接复用缓存引用；`_desired_curve_for()` 读路径不再逐点 `int()`。
- GUI 控件写入缓存 `_set()`：按控件记录最近一次 text/fg/state，仅变化时调用 Tk `configure`。
- `("visibility", bool)` 命令：GUI 在托盘隐藏/显示时通知引擎；隐藏且没有任何控制策略时使用 `IDLE_POLL_INTERVAL = 10.0`，重新显示立即补一次轮询；有曲线/目标温度/固定最低转速/强冷时仍 2 秒。
- 最新基准（300 次）：`snapshot()` 1.33 → 0.46 ms；隐藏 `_apply_state()` 2.45 → ~0 ms；可见 3.01 → 0.19 ms。

v3.2.0 新增：

- 曲线页叠加“实际生效”曲线：`CurveEditor.set_data(..., actual=...)`，GUI 取活动槽位的实时 `Fan/Table` 曲线（缺失时回退 `applied`），以琥珀色点线 + 方形节点显示；草稿/官方基准保持不变。
- 性能：托盘隐藏时 `_apply_state()` 只保存最新快照并直接返回，显示时重绘；模式槽位按钮、固定转速按钮缓存上次状态，仅在变化时 `configure`；`_slot_entries()` 每个槽位最多读一次 OEM 表。
- 基准测量（300 次循环）：`snapshot()` 1.33 → 0.79 ms；隐藏状态 `_apply_state()` 2.45 → ~0 ms；可见状态 3.01 → 2.17 ms。

v3.1.0 新增：

- **固定最低转速**：`desired.fixed = {enabled, percent}`，逐点 `max(曲线, percent)`；低于目标百分比的点抬到目标值，更高的点不变；全局作用于当前活动表，切换模式后按新表曲线重新计算；
- **自适应模式**：`desired.temp.adaptive`，目标温度闭环前对 CPU/GPU 采样做 EMA 平滑，并按每次写入限幅（升 ≤+8%、降 ≤-3%、1°C 回差、趋势微调），减少风扇抖动；
- 曲线页新增固定最低转速滑块/开关；目标温度页新增自适应复选框。

v3.0.0 新增：

- **按操作模式 / 档位分别保存曲线**：游戏 `M1T*`、办公 `M2T*`、狂暴 `M3T*`、自定义 `M4T*` 共 11 个有效档位，槽位以 `FAN_TableName` 为键；
- 挡位按供电保存；编辑非当前供电只写入 `state.json`，切换供电后自动应用；应用时按当前模式官方基准钳制（办公 9 档/最高 55%、游戏与自定义 10 档/最高 95%、狂暴 11 档/最高 100%）；
- 曲线页顶部新增模式/档位选择条，非当前槽位显示“保存（切换后生效）”。

v2.0.0 已有：

- 可视化自定义 16 点 CPU/GPU 风扇曲线，**每点强制不低于该模式官方基准（backup）**；
- 目标温度闭环控制（CPU/GPU 独立目标，温度越界时抬高曲线，低于目标 2°C 以上时缓慢回落）；
- 供电策略从“仅 Type-C”扩展为圆口 / Type-C / 电池三类可分别勾选（默认 Type-C + 电池开启，圆口关闭）；
- 三页签界面重做（曲线调节 / 目标温度 / 设置与状态）。

已验证环境只有一套：

- 机型：翼龙 15 Pro（GM5HG7A）
- 控制台：机械革命电竞控制台 5.17.51.15
- 基线：BIOS N.1.08MRO16，EC 1.15

其他机型、BIOS、EC、控制台版本不保证兼容。不要直接把本项目当作通用风扇工具发布。

> v3.0.0 的按模式曲线保存、非活动表 OEM 基准读取与槽位界面已完成单元测试、状态机模拟与模拟 UI 验证，**尚未做多模式实机写入回归**；v2.0.0 的曲线/目标温度写入也仍缺少实机回归，旧版 v1.3.0 的平坦占空比写入路径曾实机验证。

## 2. 快速接手

1. 先运行测试，确认环境有 Tk 和 PyInstaller：

   ```powershell
   python -c "import tkinter, PyInstaller"
   python -m unittest discover -s tests -v
   ```

   当前应有 **88 个测试**（含按供电挡位、OEM 表读取、状态 v5 迁移、固定最低转速、自适应限幅、隐藏空闲轮询、模式判定）。如果 Python 缺 `tkinter`，`tests/test_autostart.py` 会被跳过，不能算完整验证。

2. 读 `fan_core.py` 的 `FanEngine.snapshot()`、`_command_save_curve()`、`_apply_curve()`、`_apply_desired()`、`_evaluate()`、`_temp_control_step()`、`_restore_original()` / `_restore_all()`、`_restore_manual_overrides()`、`_restore_for_exit()`。这些函数覆盖主要状态机。

3. 改界面前读 `fan_gui.py` 的 `CurveEditor`、`FanGUI._build()`、`_apply_state()`、`_sync_curve_draft()`、`_sync_temp_widgets()`。界面只通过 `FanEngine.cmds` 发命令，不直接调 OEM 接口。

4. 没有原厂服务时只做单元测试和模拟界面，不能声称硬件验证通过。实机测试前先确认当前 `state.json` 没有重要手动曲线。

5. 可以用模拟快照驱动 `FanGUI`（传入假 `engine`，并设置 `init_autostart=False, init_tray=False`）并截图检查界面，不要启动真实引擎写硬件。

## 3. 运行结构

```text
fan_gui.py
  ├─ FanEngine（fan_core.py，后台线程）
  │    ├─ MQTT 127.0.0.1:13688
  │    ├─ OEM Fan/System Action
  │    ├─ state.json / actions.log
  │    ├─ 自定义 CPU/GPU 曲线（16 点下限钳制、备份、恢复、供电门控）
  │    └─ 目标温度闭环（2s 轮询、4s 写节流、动态偏移）
  ├─ TrayIcon（fan_tray.py）
  │    └─ 托盘图标、显示主界面、退出还原
  └─ 自启动管理
       ├─ 启动文件夹 MechrevoFanGUI.vbs
       ├─ HKCU Run 备份
       └─ autostart.on 标记

fan_ctl.py / fan.cmd
  └─ 同一 OEM 接口的命令行入口，无下限钳制/目标温度/GUI 备份能力
```

所有写操作交给 `GCUService`。只读探针 `tools/read-ec.ps1` 仅用于研究，不要接进主程序写路径。

## 4. 文件地图

| 路径 | 作用 |
|---|---|
| `fan_gui.py` | Tkinter 三页签界面、`CurveEditor` 曲线编辑器、目标温度面板、单实例、托盘协作、自启动管理 |
| `fan_core.py` | 状态机 v4、按风扇表保存的曲线、只读 OEM 表加载器（`read_oem_table`）、OEM MQTT 客户端、曲线下限钳制、备份/恢复、目标温度控制器、供电策略、编码兼容、日志 |
| `gpu_temp.py` | Windows 自带 D3DKMT 读取 GPU0/GPU1 温度，固定两个槽位、缺失为 0 |
| `fan_tray.py` | 托盘图标与菜单，纯 ctypes，无第三方依赖 |
| `fan_ctl.py` / `fan.cmd` | 命令行状态、强冷、固定占空比、恢复 OEM 表（底层调试，不钳制下限） |
| `build_fan_gui.ps1` | PyInstaller 单文件打包；根 exe 被占用时写 `MechrevoFanGUI.new.exe` |
| `tests/test_fan_core.py` | 曲线下限、目标温度偏移、供电策略、迁移、让位、半写入恢复、退出还原 |
| `tests/test_encoding.py` | UTF-8 / UTF-8 BOM / GBK / GB18030 读取与规范化（含 v2 迁移断言） |
| `tests/test_autostart.py` | VBS 启动器、显式授权、旧启动项拒绝 |
| `tests/test_gpu_temp.py` | D3DKMT 温度换算、双槽位、缺失补 0 |
| `tools/read-ec.ps1` | 只读 EC/MMIO 探针，需管理员权限 |
| `tools/acpi/` | ACPI dump 与命名空间分析；原始表不进仓库 |
| `docs/` | 机理、证据和上游资料 |
| `assets/gui.png` | 主界面截图（曲线调节页含模式选择条，v3.0.0） |
| `assets/gui_temp.png` | 目标温度页截图（v2.0.0，待随 v3.0.0 重截） |
| `assets/gui_settings.png` | 设置与状态页截图（v2.0.0，待随 v3.0.0 重截） |

仓库忽略：`MechrevoFanGUI.exe`、`*.exe`、`dist/`、`build/`、原始 ACPI 表、`analysis/`、`decompile/`、运行日志和状态文件。

## 5. 持久化数据

目录：`%LOCALAPPDATA%\MechrevoFanGUI\`

### `state.json`（version 5）

```json
{
  "version": 5,
  "settings": {
    "restore_on_exit": true,
    "auto_reapply": false,
    "last_percent": 40,
    "last_gpu_percent": 40,
    "minimize_to_tray": true,
    "autostart": true,
    "power_policy": {"ac": false, "type_c": true, "battery": true}
  },
  "desired": {
    "table": "M1T1",
    "source": "type_c",
    "sources": {
      "ac": {
        "profiles": [
          {"id": "a1", "name": "性能", "CPU": ["...16 个..."], "GPU": ["...16 个..."]}
        ],
        "profile": "a1",
        "fixed": {"enabled": true, "percent": 50},
        "temp": {"enabled": true, "cpu_target": 72, "gpu_target": 70,
                 "offset_cpu": 0, "offset_gpu": 0, "adaptive": true}
      },
      "type_c": {
        "profiles": [
          {"id": "t1", "name": "平衡", "CPU": ["...16 个..."], "GPU": ["...16 个..."]}
        ],
        "profile": "t1",
        "fixed": {"enabled": false, "percent": 40},
        "temp": {"enabled": false, "cpu_target": 80, "gpu_target": 75,
                 "offset_cpu": 0, "offset_gpu": 0, "adaptive": false}
      },
      "battery": {"profiles": [], "profile": null,
                  "fixed": {"enabled": false, "percent": 40},
                  "temp": {"enabled": false, "cpu_target": 80, "gpu_target": 75,
                           "offset_cpu": 0, "offset_gpu": 0, "adaptive": false}}
    },
    "curves": {
      "M1T1": {
        "CPU": [40, 40, 40, 40, 45, 55, 65, 75, 85, 95, 95, 95, 95, 95, 95, 95],
        "GPU": [40, 40, 40, 40, 45, 55, 65, 75, 85, 95, 95, 95, 95, 95, 95, 95]
      }
    },
    "temp": {"enabled": false, "cpu_target": 80, "gpu_target": 75,
             "offset_cpu": 0, "offset_gpu": 0, "adaptive": false},
    "fixed": {"enabled": false, "percent": 40},
    "boost": false
  },
  "tables": {
    "M1T1": {
      "backup": {
        "CPU": [0, 30, 30, 35, 45, 55, 65, 75, 85, 95, 95, 95, 95, 95, 95, 95],
        "GPU": [0, 0, 30, 35, 45, 55, 65, 75, 85, 95, 95, 95, 95, 95, 95, 95],
        "saved_at": "2026-12-21 10:07:45",
        "FanControlRespective": false
      },
      "applied": {
        "CPU": [40, 40, 40, "...16 个..."],
        "GPU": [40, 40, 40, "...16 个..."],
        "kind": "curve",
        "at": "2026-12-21 13:39:30",
        "offset": {"CPU": 0, "GPU": 0}
      }
    }
  }
}
```

字段约定：

- `settings.power_policy`：圆口 `ac` / `type_c` / `battery` 是否生效；未知供电永不生效。
- `desired.sources[ac|type_c|battery]`：每个供电的挡位列表与当前选择；`profiles[].CPU/GPU` 为 16 点 0–100 曲线，`profile` 为选中的挡位 id（可为 `null`）。挡位可重命名/删除，数量不限。
- `desired.sources[*].fixed`：该供电的固定最低转速；开启时对应用后的曲线逐点取 `max(curve, percent)`。
- `desired.sources[*].temp`：该供电的目标温度、自适应与动态偏移；切换供电/模式时偏移归零。
- `desired.source`：当前已物化的供电（`ac` / `type_c` / `battery`）。
- `desired.curves` / `desired.temp` / `desired.fixed`：**当前供电的物化缓存**，由 `_materialize_source()` 生成，现有应用/温控代码只读这些字段；不要把它们当作唯一数据源。
- `desired.boost`：记忆的强冷设定；`null` 表示未指定。
- `tables[name].backup`：该表首次被接管前的原曲线，既用于还原，也作为**该表自己的官方基准 / 下限**（不要用其他模式的曲线代替）。
- `tables[name].applied`：当前本程序在该表上保持的曲线（含实际写入的 CPU/GPU 数组、`kind`、动态偏移记录）。暂停/恢复后移除，备份保留。
- `settings.last_percent` / `last_gpu_percent`：保存最近写入曲线的平均占空比，仅兼容旧字段；新界面不依赖它们恢复滑块。
- `settings.autostart`：自启动唯一授权来源，默认 `false`。

### v2 / v3 / v4 → v5 迁移（`load_state()`）

- v4 的每条 `desired.curves[table]` 变成一个挡位（`id=legacy-<table>`，名称取该表简称）；相同曲线去重。三个供电各复制一份挡位列表，并选中 `desired.table` 对应的挡位；`fixed` / `temp` 复制到三个供电。`desired.source` 初始为 `type_c`，首次轮询按实际供电重新物化。
- v3 的单条 `desired.curve` → `desired.curves[desired.table]`；`desired.table` 为空时优先归到唯一有 `applied` 的表；仍无法确定则保留为 `desired.legacy_curve`，不要复制到所有模式。
- `settings.only_type_c=true` → `power_policy={"ac":false,"type_c":true,"battery":true}`；`false` → 三类全部 `true`。
- `desired.manual_pct` / `gpu_pct` → 目标表的一条平直曲线（旧 `gpu_pct=null` 时 GPU 同步 CPU）。
- `tables[*].manual` / `manual_gpu` → `tables[*].applied` 平直曲线。
- 旧 `desired` 缺失时从首个带 applied 的表记录采纳曲线。
- 旧数据兼容逻辑不要删除，除非确认不再需要读取 v1/v2/v3 状态。

### `actions.log`

连接、应用曲线、目标温度调整（节流日志）、暂停、恢复、退出还原、错误记录。写入统一 UTF-8。

`state.json` 和 `actions.log` 读取顺序：UTF-8（含 BOM）→ GBK → GB18030；写回统一无 BOM UTF-8。`ActionLog` 启动时会把旧 GBK 或带 BOM 日志规范化，避免混合编码。

界面日志字体使用 `Microsoft YaHei UI`。不要改回 Consolas；它缺中文字形，打包版 Tk 可能把首行中文画乱。

## 6. 控制状态机

### 自定义曲线保存 `_command_save_curve(table, cpu, gpu)`

- 校验 16×2 后读取最新 `Fan/Status` 确定当前活动表；`table` 省略时用活动表。
- 官方基准来源：该表 `backup` → 活动表 live 曲线 → OEM `UserFanTables\<table>.json`（只读）→ 未知则拒绝保存并提示先切换到该模式。
- 逐点 `max(floor, requested)` 后写入 `desired.curves[table]`；`desired.boost=False`。
- `table == 活动表`：排队 `_apply_desired("user")` 立即写硬件；否则只保存并记录“切换到该模式后自动应用”。
- 旧命令 `("apply_curve", cpu, gpu)` 仍保留，等价于对活动表保存。

`("clear_curve", table)`：删除该表保存的曲线；若该表是活动表且有 `applied`，写回该表 `backup` 并恢复 `FanControlRespective`，关闭目标温度；非活动表只清除保存值，不动硬件。`("restore_all",)` 恢复所有被覆盖表并清空 `desired`。

### 自定义曲线应用 `_apply_curve(curve, kind, source, announce)`

1. 校验曲线为 CPU/GPU 各 16 个 0–100 整数。
2. 读取最新 `Fan/Status`、`Fan/Table`；固件保护生效或当前供电不允许时直接放弃写入。
3. `live = 当前表曲线`；`rec.applied = 上次本程序写入的曲线`。
4. 备份规则：
   - 没有 `backup`，或 `rec.applied` 为空（首次接管/外部改过），或 `live` 与 `applied` 既不相同也不是“只写了一边”的半写入 → `rec.backup = make_backup(live, FanControlRespective)`；
   - `live == applied` 或半写入匹配 → 保留旧 `backup`。
5. `floor = backup 曲线`；`target = max(requested[i], floor[i])`（每点钳制，记录抬升点数用于日志）。
6. 先关闭强冷（若开），`SET_FAN_CONTROL_RESPECTIVE(... FanControlRespective=True)`。
7. `_write_curve_verified()` 依次写 CPU、GPU 各 16 点 `T0..T15`，回读不一致会重试一次。
8. 成功后写 `rec.applied={CPU,GPU,kind,at,offset}`，清除旧 `manual*` 字段，更新 `_seen_curves[name]`，保存状态并日志（含被抬升点数）。

注意：`SET_FAN_SPEED_CURVE_SETTING` 只改 `Duty`（`T0..T15`），不改温度阈值点 `UpT/DownT`；当前固件的控制台接口也只支持改 Duty。`Fan/Table` 的有效档位数由 `UpT != 255` 计算（本机 CPU/GPU 各 10 个），末尾 6 个哨兵点保持基准值。

### 固定最低转速 `_command_fixed(enabled, percent)`

1. 读取最新 `Fan/Status`，写入 `desired.fixed`，归零动态偏移并清空平滑缓存，`desired.boost=False`。
2. `_apply_desired()` 计算基准时：先 `clamp(自定义或原厂, 该表官方基准)`，再逐点 `max(percent)`；目标温度开启时偏移叠加在这个固定基准上，因此有效曲线始终 ≥ percent。
3. 关闭时：若当前表还有自定义曲线或目标温度，重新应用它们；否则写回该表 `backup`（等价于恢复原曲线），不会把抬高的曲线留在 EC 上。
4. 切换模式由 `_evaluate` 的 switch 分支按新表曲线重新计算；只写活动表。

### 自适应模式 `_command_set_adaptive(want)` / `adaptive_next_offset()`

- `desired.temp.adaptive` 只改变目标温度的闭环算法，不单独下发曲线。
- 每次允许写入（距上次 ≥ `TEMP_WRITE_INTERVAL` 4 秒）时：
  - 采样先做 EMA（α=`ADAPTIVE_SMOOTHING`=0.5），CPU/GPU 各自缓存平滑值与趋势；
  - `adaptive_next_offset()`：超目标 ≥6°C +8、≥3°C +6、≥1°C +3；低于目标 ≥6°C -3、≥3°C -2、≥2°C -1；±1°C 不动；趋势上升且在目标附近再 +2，趋势下降且低于目标再 -1；
  - 偏移写入后照旧由 `_apply_temp_curve()` 记录 `applied.offset`。
- 关闭自适应、切换模式、恢复/让位/暂停时清空平滑缓存；非自适应路径仍是原来的 `temp_next_offset()`（最多 +20/次）。

### 目标温度 `_temp_control_step()`

在主循环 `run()` 中每次 `_poll()` 之后调用（不在 `_run`/`_evaluate` 内递归调用）：

1. 条件：已连接、`_gate_allowed is True`、非 `_safety`、`desired.temp.enabled`、当前状态无 `FAN_SafetyProtect`、**无 `FanBoostEnable`**、当前表 `rec.applied` 存在。
2. 采样：`cpu_temp = System/CpuInfo.CpuTemperature`（1–150 有效）；`gpu_meas = max(GPU0, GPU1 中 >0 的有效值)`，都无效时回退 `cpu_temp`。
3. `temp_next_offset(current, temp, target)`：
   - `temp >= target`：`inc = max(2, min(20, 2 + (temp-target+1)*2))`（目标本身 +4%，每高 1°C 再多 2%，单步上限 +20）；
   - `temp <= target - 2`：`dec = max(1, min(4, 1 + ((target-2)-temp)//3))`；
   - `temp == target - 1`：保持（1°C 回差）；
   - 温度缺失：保持。
4. 基准 `base = clamp(desired.curves[当前表], floor)` 若该表存在自定义曲线，否则 `floor = 该表 backup`；有效曲线 `effective = min(100, base + offset)`。
5. 若 `effective == rec.applied`：只更新内存中的偏移并保存状态，不写 EC。
6. 若 `now - _temp_last_write < TEMP_WRITE_INTERVAL(4.0s)`：仅更新内存偏移，等待下次轮询后再写；但内存偏移持续按温度累积/回落，间隔到了会一次写入。
7. 写入：`_apply_temp_curve()` → `_apply_curve(effective, kind="temp", announce=False)`，再写回 `rec.applied.offset` 与 `desired.temp.offset_*`；日志至少间隔 `TEMP_LOG_INTERVAL(12.0s)` 或偏移归零时打印。
8. 写完后 `_poll(emit=True)` 刷新界面。写入异常会断开连接，由主循环重连。

暂停 / 退出还原 / 关闭目标温度都会把 `offset_cpu/gpu` 归零；启动时若目标温度已启用则沿用保存的偏移立即冷却，再按温度回落。

### 让位与恢复

默认“让位”：

- 同一张表曲线被控制台或其他程序修改（`live != _seen_curves` 且 `live != applied`）：若 `auto_reapply=True` 且无强冷/保护/允许供电 → 排队 `_apply_desired("auto")` 重新固定（外部曲线会成为新 backup / 新官方基准）；否则结束覆盖、把外部曲线作为新 backup、清除自定义曲线并关闭目标温度，记录警告日志。
- 外部开启强冷：结束覆盖，恢复该表 backup 曲线与原 `FanControlRespective`，清除自定义曲线、关闭目标温度；外部关闭强冷且 `desired.boost=True` 时清除强冷意图。
- 本程序自己写曲线后同步更新 `_seen_curves`，不会误判为外部修改。

`_restore_manual_overrides(keep_backups, prefix)` 恢复所有有 `applied` 的表：先非活动表，最后活动表，避免切表时 EC 读到另一张表。活动表若曲线已被外部修改则保留现状、更新备份并结束覆盖。半写入识别 `_partially_matched(curve, applied)` 只看 CPU/GPU 两边是否恰好一边相同。

- `_pause_overrides()`：`keep_backups=True`，保留备份并归零偏移。
- `_restore_for_exit()`：`keep_backups=False`，只移除本次会话覆盖；保留全部 `desired.curves` / `desired.temp.enabled`（下次重启可在允许供电下重新应用），偏移归零。
- `_restore_original()`：显式恢复原备份，`keep_backups=False`，清除 `desired` 全部内容。
- `_restore_oem()`：调用原厂 `RESTORE_FAN_SPEED_CURVE_SETTING`，同时恢复其它仍被覆盖的非活动表备份，清除 `desired`。

### 供电策略

`power_allowed(kind, policy)`：

- `PowerMode == "1"` → `ac`；
- `PowerMode == "0"` 且 Windows AC 在线 → `type_c`；
- `PowerMode == "0"` 且 Windows AC 离线 → `battery`；
- 未知 → 不生效。

限制：圆口和 Type-C 同时接入时 OEM 可能仍报 `0`，会被判为 Type-C。

- 开启门控（未勾选全部三类供电）时，`desired` 属于供电策略，不绑定某张表。
- 当前供电不允许：`_apply_desired()` 调 `_pause_overrides("gate")` 恢复所有覆盖，保留 `desired` 并记录待应用提示。
- 供电从允许变为不允许：`_evaluate` 排队 `("_pause","power")`。
- 供电从不允许变为允许：排队 `("_apply_desired","power")`。
- 类型变化但两者都允许（如 Type-C ↔ 电池）：不触发 pause；若同时表名变化，走表切换逻辑。
- 只有显式“恢复原曲线 / OEM 默认曲线”才清除 `desired`。

### 表切换 / 操作模式切换

`_evaluate` 检测 `FAN_TableName` 变化时打印“操作模式切换：游戏模式 · 档位1（M1T1）→ 办公模式 · 档位1（M2T1 / Mode2_Profile1）”，并把 `desired.temp.offset_cpu/gpu` 归零。

- 新表在 `desired.curves` 中有曲线，或目标温度启用：允许供电且无保护时排队 `("_apply_desired","switch")`；
- 新表没有保存曲线但遗留 `tables[new].applied`：排队 `("_revert_table", new)`，激活时把该表备份写回，避免旧版迁移或清除后的残留覆盖；
- 新表既无曲线也无残留：保持该模式原厂曲线，不下发任何写入；
- 当前供电不允许：只记录“设定保持待应用”。

非活动表绝不提前通过 MQTT 写入；只有切到该表成为活动表后才应用。

### 强冷与曲线优先级

- 应用曲线/开启目标温度会把 `desired.boost` 置 `False`，`_apply_curve` 会先关闭当前强冷。
- 目标温度控制器在 `FanBoostEnable` 为真时跳过，不会覆盖用户的原厂强冷。
- 强冷开启时顶部状态显示“强冷 100%”，自定义曲线 / 目标温度状态暂停显示。

## 7. 关闭、退出和重启

- 默认点窗口关闭按钮：最小化到托盘，引擎继续运行，不触发退出还原。
- 关闭“关闭窗口后最小化到托盘”后，点关闭才等于退出；托盘菜单退出也走 `_on_close()`。
- 正常退出且 `restore_on_exit=True`：`_shutdown_session()` → `_restore_for_exit()` 还原硬件并归零动态偏移，但保留全部 `desired.curves` / `desired.temp.enabled`，下次启动在允许供电下重新应用。
- 未退出直接重启：不挂关机钩子，不做关机前 EC 写入。依赖每次操作后的原子状态保存和启动时对账。
- 外部强冷接管、固件风扇保护、OEM 服务断开、控制台改曲线，必须保持现有让位/保护逻辑。

## 8. 自启动

规则与 v1.3.0 相同，必须保留：

1. **唯一授权**：`state.json` 的 `settings.autostart`，默认 `False`。只看启动项文件是否存在不能决定是否自启。
2. **启动检查**：`main()` 遇到 `--background` 先 `load_state()`；`autostart` 非 `True` 就调用 `autostart_set(False)` 并直接退出，不创建窗口、不启动引擎。用于阻止旧版残留拉起新版。
3. **两个入口**：
   - Startup 文件夹：`MechrevoFanGUI.vbs`（UTF-16 带 BOM，支持中文用户名路径）。
   - `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MechrevoFanGUI` → `wscript.exe //B //Nologo "<vbs>"`。
   - 标记文件：`%LOCALAPPDATA%\MechrevoFanGUI\autostart.on`。
4. **自清理**：VBS 每次启动同时检查 exe 和 marker。任一缺失时静默删除 Run 值、marker、自身。删除软件目录后下次登录不报错、不留失效入口。
5. **迁移**：旧版 `.lnk` 和直接指向 exe 的 Run 项在 `autostart_set(True/False)` 中会被覆盖或删除。不要改回直接启动 exe 的机制。
6. **GUI 联动**：`snapshot().gate_on` 现在表示“存在任一供电限定”（`power_policy` 未全为 true，默认圆口未勾选因此为 true）。限定开启期间自动开启并要求保留自启动，禁止关闭自启动（日志提示需先勾选全部三类供电）；关闭全部限定后才能关闭自启动。
7. **单实例**：双入口同时触发时由 `MechrevoFanGUI.singleton` 互斥，第二个实例在 `--background` 下静默退出，不能弹窗。

`autostart_is_enabled()` 只表示 VBS + marker 是否存在，不能作为授权判断。

## 9. 界面约束

- 顶部保持紧凑：标题一行、状态条一条，右侧固定显示 CPU、GPU0、GPU1 三个温度块。GPU0/GPU1 缺失或未启用显示 0，不隐藏槽位；不要再加网卡温度或其他指标。
- 三个页签：
  1. **曲线调节**：顶部 11 个模式/档位胶囊（`●` 当前、`◆` 已自定义）；CPU/GPU 两个 `CurveEditor` 并排；虚线为该槽位官方基准 + 实线草稿 + 琥珀色点线“实际生效”；节点拖动/↑↓/←→；预设按钮；曲线下方“固定最低转速”滑块 + 开关（开启/更新/关闭，状态行显示当前百分比）；底部“应用/保存”、恢复当前模式原曲线、OEM 默认曲线、强冷及状态行。草稿按槽位分别保存（`drafts` / `dirty_tables`），切换槽位不丢失。
  2. **目标温度**：CPU/GPU 两张卡（当前温度、目标滑块 `FanSlider` 45–95°C、目标标签、状态/偏移）；底部启用/更新、停止按钮；其下“自适应模式（温度平滑 + 渐变限速）”复选框；启用状态行显示“已启用（自适应）”；下方工作方式说明。
  3. **设置与状态**：左侧运行信息/曲线摘要/备份时间；右侧供电策略 3 个复选框 + 行为设置 4 个复选框 + 退出按钮。
- 底部固定运行日志（可折叠）+ 页脚说明。
- 曲线草稿逻辑：
  - `_slot_sig[table]` 由表名、是否活动、官方曲线、档位标签、档位数、该表 `desired.curves[table]` 组成；签名不变不覆盖草稿。
  - 用户拖动/预设后 `draft_dirty=True`，后续 2 秒轮询的 `_apply_state()` 不会覆盖未应用草稿；表/基准变化时保留草稿并按新官方下限重新钳制。
  - 应用/保存后从 `dirty_tables` 移除该槽位；引擎返回的 `desired.curves[table]` 会同步回该槽位编辑器（已被该表下限钳制）。
- 目标温度滑块显式应用：`_temp_dirty` 保护拖动值不被轮询覆盖；`_temp_pending` 在引擎返回新目标前保持滑块值，避免命令往返闪烁。
- 设置复选框使用 `_pending_settings` 防止“引擎 busy 旧快照”把用户刚切换的复选框弹回。
- 控件只在 `connected && !busy && !safety && !closing` 时启用；曲线编辑器与目标温度滑块同样受此控制。
- 新增控件沿用 `_sp()` 缩放；改完必须用模拟状态检查，别连真实 OEM 服务写硬件。
- 状态更新统一从引擎队列进入 `_apply_state()`；不要在 GUI 线程读写 OEM/EC。

## 10. 性能约束

当前参数：

- `POLL_INTERVAL = 2.0`
- `TABLE_POLL_INTERVAL = 10.0`
- `UI_PUMP_MS = 200`
- `HIDDEN_PUMP_MS = 500`
- `TEMP_WRITE_INTERVAL = 4.0`
- `TEMP_LOG_INTERVAL = 12.0`

`_poll()` 每 2 秒只发 `GETSTATUS`；完整曲线每 10 秒发一次 `GET_FAN_SPEED_CURVE_SETTING`。GPU0/GPU1 通过 `gpu_temp.py` 的 Windows D3DKMT 接口读取，`FanEngine._refresh_gpu_temps()` 缓存 2 秒，不新增第三方依赖。目标温度复用 2 秒轮询采样温度，仅在偏移变化且距上次写入 ≥4 秒时才写曲线。

GUI 侧（v3.2.x）：
- 托盘隐藏/最小化时 `_apply_state()` 仅记录 `self.snap` 并返回，显示窗口时由 `_show_window()` 触发一次完整渲染；日志仍实时追加。
- `_set()` 统一缓存控件选项，`_refresh_slot_buttons()` / `_refresh_fixed_button()` 另有独立缓存，只在变化时 `configure`。
- `_slot_entries()` 每个槽位最多读取一次 OEM JSON；OEM 缓存与活动表温度点均为只读复用，不再逐次深拷贝。
- `_pump()` 检测 `root.state()` 变化并发送 `("visibility", bool)`；引擎据此在隐藏空闲时把轮询降到 10 秒，显示时立即刷新。

性能基准（300 次循环，本机 Python 3.13）：`snapshot()` 约 0.46 ms；可见状态 `_apply_state()` 约 0.19 ms；隐藏状态约 0.001 ms。

不要恢复 1 秒全量轮询、120ms 常驻 UI 泵、每 2 秒写 EC，或引入第三方监控库、网卡温度扫描、高频 WMI 查询。

## 11. 常见改动指南

### 改曲线、供电策略或目标温度逻辑

先看 `_apply_curve()`、`_apply_desired()`、`_evaluate()`、`_temp_control_step()`、`_restore_manual_overrides()`、`_restore_for_exit()`。改完至少跑：

```powershell
python -m unittest discover -s tests -v
```

再实机验证（需先确认 state.json 无重要手动曲线）：应用自定义曲线（高于/等于官方基准）、尝试低于基准确认被钳制、恢复原曲线、OEM 默认曲线、目标温度使能后的升速与回落、关闭目标温度、Type-C ↔ 电池 ↔ 圆口切换、退出还原。

### 加界面功能

控件只向 `FanEngine.cmds` 投放命令；需要新状态时在 `snapshot()` 增加字段，在 `_apply_state()` 消费。不要直接连 OEM。新增曲线编辑/温度相关控件时同步考虑禁用条件与 `_sp()` 缩放。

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
4. 发布说明写清测试范围、未签名提示、SHA-256，不夸大“已支持所有机型”或“目标温度已在全机型实机验证”。

仓库和发布附件都不能包含：本机用户名、完整本机路径、SN、内网 IP/MAC/SSID、原始 ACPI 表、运行状态/日志、厂商二进制。

## 13. 已知问题与限制

- 只在一台翼龙 15 Pro + 控制台 5.17.51.15 上验证；v3.0.0 的按模式曲线、非活动表读取与槽位界面目前完成状态机单测与模拟 UI 验证，缺少实机多模式写入回归。
- 非活动模式的官方基准依赖只读 OEM `UserFanTables\<table>.json`。OEM 目录定位失败或文件缺失时，该槽位显示“官方基准未知”，编辑器与保存按钮禁用，需要先切换到该模式读取一次。
- 不同模式档位数不同（办公 9、游戏/自定义 10、狂暴 11），不要假设固定 10 档；尾点 Duty 也不统一（55/95/100）。
- 目标温度偏移步长、4 秒写节流与 1°C 回差是经验参数；不同散热环境若出现风扇来回摆动或收敛过慢，可在 `temp_next_offset()`、`TEMP_WRITE_INTERVAL` 调参。
- 自定义曲线只允许上调、不能低于官方基准（`backup`）；若需要低于官方的自定义，需先明确放弃该安全约束。命令行 `fan_ctl.py duty` 仍可写低于官方的平坦占空比，且无 GUI 备份。
- “官方基准”是首次接管该表前保存的原曲线或控制台当前曲线，不保证等于出厂 OEM 默认表；点击“OEM 默认曲线”会清除备份并重新以恢复后的曲线为基准。
- Type-C 双供电同时接入时判定不完全可靠；未知供电永不生效。
- 固件风扇保护触发后停止手动/目标温度控制，这是设计行为。
- 原厂 `GCUService` 的 `GpuFanRpm` 计算为 `(EC[0x46C]<<8)|EC[0x46B]`，但 `0x46B` 是 PL2 值，不是 GPU 转速低字节。当前界面沿用原厂 RPM，可能比实际低约 3–4%；实际 GPU 转速应看 `0x46C/0x46D` 大端。尚未在 UI 修正。
- 同占空比不等于同 RPM/风量。实测 80% 时 CPU 约 4083 RPM、GPU 约 4022 RPM，原厂服务会报 GPU 约 3875 RPM。
- GPU0/GPU1 使用 D3DKMT `KMTQAITYPE_ADAPTERPERFDATA`（类型 62）按物理 PCI 适配器顺序读取，过滤虚拟显示适配器；缺失/未启用槽位返回 0。不同 Windows 版本或驱动若不支持该查询，显示 0 而不是报错。
- 目标温度在 GPU 温度全不可用时回退使用 CPU 温度；若 CPU 温度也缺失则保持当前偏移、不写入。
- 仓库不含原始 ACPI 表和完整反编译产物，机理结论在 `docs/翼龙15Pro-功耗与风扇调度机理.md` 中可复核。

## 14. 禁止事项

- 不要绕过 `GCUService` 直接写 EC。
- 不要向 `Fan/Control` 发手写拼接的非法 JSON，旧版测试服务会崩溃。
- 不要删除曲线 `backup` 的保存/恢复逻辑与每点 official floor 钳制（`_clamp_curve` / `_offset_curve`）。
- 不要删除 `FanControlRespective` 的设置/恢复。
- 不要取消目标温度的 4 秒写节流或 1°C 回差；不要每 2 秒写 EC。
- 目标温度控制器不得在 `FanBoostEnable` 时覆盖强冷。
- 不要在非允许供电状态因 `auto_reapply=False` 清空待应用的 `desired.curves` / `desired.temp`。
- 不要对非活动风扇表调用 `SET_FAN_SPEED_CURVE_SETTING` / `RESTORE_FAN_SPEED_CURVE_SETTING`；非活动模式只存 `state.json`，切到该表成为活动表后再写。
- 不要用其他模式的官方基准或档位数给某个槽位做下限（Office 9 档/55%、Turbo 11 档/100%、Gaming 10 档/95%）。
- 不要把自启动改回 `.lnk` 或直接指向 exe 的 Run 项。
- 不要把 `--background` 的无条件启动恢复回来。
- 不要恢复 1 秒全量轮询、120ms UI 泵或 4 指标顶部状态栏。
- 不要在文档、日志样例或测试数据里写入本机隐私信息。
- 不要在测试/预览中调用真实 `autostart_set(True/False)` 或写真实 EC（除非明确要做实机验证）。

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
| v2.0.0 | 待提交 | 三页签界面重做、自定义 16 点 CPU/GPU 曲线与官方下限钳制、目标温度闭环、三供电策略、状态 v3 迁移 |
| v3.0.0 | 待提交 | 按操作模式/档位（`FAN_TableName`）分别保存与应用曲线、只读 OEM 表基准、曲线页模式选择条、按表草稿、恢复当前模式/全部模式、状态 v4 迁移 |
| v3.1.0 | 待提交 | 固定最低转速（低点抬到目标百分比、高点不变）、自适应目标温度（EMA 平滑 + 升/降速限幅）、对应界面与测试 |
| v3.2.0 | 待提交 | 曲线图叠加实际生效曲线（琥珀色点线）、托盘隐藏时跳过重绘、槽位/按钮更新缓存、OEM 表读取去重 |
| v3.2.1 | 待提交 | 快照去重与控件写入缓存、隐藏空闲轮询降到 10 秒、显示时立即刷新；80 项测试 |
| v3.2.2 | 待提交 | 修正固定最低转速被误报为目标温度、槽位状态补充生效信息、界面润色与截图更新；83 项测试 |
| v4.0.0 | 待提交 | 状态 v5：240W/PD 100W/电池独立挡位、固定与目标温度；曲线页重构（供电 + 挡位 + 快速基准）；88 项测试 |
