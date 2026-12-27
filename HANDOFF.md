# 开发与交接说明

本工具通过原厂 `GCUService` 的本机 MQTT 接口上调风扇占空比，适用于翼龙 15 Pro 的 Type-C 或电池散热场景。历史实机基线为 GM5HG7A、电竞控制台 5.17.51.15、BIOS N.1.08MRO16、EC 1.15。最近发布标签为 v4.0.2（`cb32596`）。

## 快速接手

```powershell
python -c "import tkinter"
python -m unittest discover -s tests -v
```

`fan_gui.py` 负责 Tk 界面、托盘协作和登录启动。界面通过 `FanEngine.cmds` 向后台线程投放命令，从事件队列读取快照、日志和配置命令结果。硬件写入和持久化由 `fan_core.py` 的 `FanEngine` 处理。测试用临时 `state_path`、模拟 OEM 客户端和临时 OEM 表夹具。界面预览可传入模拟引擎，关闭实际托盘及启动项初始化。

| 文件 | 作用 |
|---|---|
| `fan_gui.py` | 总览、配置、设置与诊断、`CurveEditor`、单实例、自启动 |
| `fan_core.py` | 供电分类、状态 v6、配置命令、OEM 请求、控制和备份恢复 |
| `gpu_temp.py` | Windows D3DKMT 读取 GPU0/GPU1 温度，缺失槽位返回 0 |
| `fan_tray.py` | 原生 Windows 托盘图标及菜单 |
| `fan_ctl.py` / `fan.cmd` | OEM 状态、强冷、固定占空比、当前 OEM 表恢复的调试入口 |
| `tools/read-ec.ps1` / `tools/acpi/` | 只读 EC/MMIO 研究与 ACPI 分析 |
| `build_fan_gui.ps1` | 使用 PyInstaller 构建单文件程序 |

## 状态 v6

在 `%LOCALAPPDATA%\MechrevoFanGUI\state.json` 中，`desired.sources` 下有 `ac`（圆口 240W）、`type_c`（Type-C 100W）和 `battery` 三项。每项包含两个主要字段。

| 字段 | 含义 |
|---|---|
| `profiles` | 该供电的配置库。条目有 `id`、`name`、`curve_enabled`、可选的 `CPU` / `GPU` 曲线、`fixed` 和 `temp`。启用曲线时需要 CPU/GPU 各 16 点。 |
| `active` | 显式指定时深拷贝的配置。值为 `null` 时跟随控制台。配置库与该快照独立，修改库项后需再次指定，才能替换快照。 |

`fixed` 包含 `enabled` 和 `percent`。 `temp` 包含 `enabled`、`cpu_target`、`gpu_target`、`adaptive`。配置中的 `offset_cpu` / `offset_gpu` 初始化为 0，运行中的偏移由引擎计算。旧 `profile`、`fixed`、`temp` 等字段可继续保存以兼容旧命令，v6 调度以 `active` 为准。顶层 `desired.curves`、`desired.fixed`、`desired.temp` 由当前供电和活动表计算后供已有的写入及温控逻辑使用。

`tables[表名].backup` 保存接管前的 CPU/GPU 曲线、`FanControlRespective` 原值和时间。`applied` 记录最近一次通过回读验证的曲线、写入类型、时间和动态偏移。`pending_write` 在写硬件前记录两侧的写入前值和目标值，供部分写入或中断后保留原备份。保存状态使用临时文件与替换，`state.json` 和 `actions.log` 兼容 UTF-8（含 BOM）、GBK、GB18030，写入统一为无 BOM UTF-8。

### 迁移

- v5 的每条挡位继承所在供电的旧 `fixed` / `temp`，旧选择复制为 `active`。当供电只有最低转速或温控启用时，迁移创建相应配置并指定使用。
- v2–v4 沿用旧链路迁移。固定占空比转为平直曲线，旧单曲线归到最近活动表，无法归表时保留旧曲线供后续迁移。旧逐表曲线转换为可复用的配置。原表备份和应用记录保留。
- `only_type_c=true` 映射为 Type-C 和电池允许、圆口禁用，`false` 映射为三类均允许。默认策略为 `{"ac": false, "type_c": true, "battery": true}`。

## 配置命令

```python
("save_config", source, config_dict, request_id)
("activate_config", source, profile_id_or_none, request_id)
("delete_config", source, profile_id, request_id)
```

每个请求对应 `{"type": "config_result", "request_id": ..., "ok": ..., "profile_id": ..., "message": ...}`。请求 ID 用于匹配界面当前操作。新建时由引擎分配 ID，编辑时使用库中现有 ID。保存只更新配置库，指定则保存一个深拷贝。指定 `None` 或删除正在选用的库项时，该供电回到跟随控制台。更新可离线进行，成功应答表示配置写入成功。连接、供电切换、策略、保护和回读结果共同决定硬件生效状态，界面应从状态快照读取该结果。

### 总览、配置与诊断

- 总览展示当前供电、活动表、温度、转速和状态，以及三种供电分别指定的配置。跟随控制台和临时全局强冷在这里操作。
- 配置页选中的供电独立于当前供电。分别编辑可叠加的自定义曲线、最低占空比、目标温度和自适应选项。展开曲线显示 CPU/GPU 编辑器，保存和指定是两个动作。
- 设置与诊断显示行为设置、供电策略、恢复按钮、详细状态及运行日志。日志使用 `Microsoft YaHei UI`。
- 状态轮询期间保留未保存草稿和正在等待确认的编辑值。硬件动作受连接、保护、忙碌和关闭状态控制，配置库读写及离线指定使用各自的可用条件。

## 调度与恢复

- `classify_power()` 结合 OEM `PowerMode` 和 Windows AC 在线状态识别圆口、Type-C、电池或未知。圆口与 Type-C 同时接入时，OEM 可能上报 Type-C。未知供电暂停配置干预。供电限定通过 `settings.power_policy` 管理，切换来源或风扇表时按当前配置重新计算。
- `_materialize_source()` 将当前来源的冻结配置交给 `_apply_desired()`。应用时读取最新 `Fan/Status` 和 `Fan/Table`，判断活动表、供电门控和固件保护。逐点钳制使用活动表自己的备份或实时基准。基础曲线先叠加最低占空比，再叠加闭环的 CPU/GPU 动态偏移，最终最高 100%。
- `_apply_curve()` 写前保存接管备份，设置 `FanControlRespective`，写入并回读 CPU/GPU 的 16 个 `Duty` 点。温度阈值 `UpT` / `DownT` 由原厂表保持。办公通常 9 档、游戏和自定义 10 档、狂暴 11 档。控制台切表后用新活动表自己的基准。
- `_temp_control_step()` 复用状态轮询。GPU 目标取 GPU0/GPU1 较高温度，均缺失时回退 CPU。自适应使用 EMA、回差和升降限速。实际动态写入最少间隔 4 秒。暂停、切换供电或表时重置动态偏移。
- 原厂强冷和固件保护优先于配置调度。临时强冷是会话动作。关闭后根据当前供电和策略重新判断配置。外部曲线变更时默认让位。`auto_reapply` 打开后可按新基准重新应用。
- **跟随控制台**清除指定供电的 `active`。当该供电当前使用时释放活动表，其他遗留覆盖在其表重新激活时对账。
- **恢复当前 OEM 默认**以当前 `FAN_TableName` 调用 `RESTORE_FAN_SPEED_CURVE_SETTING`，清除当前供电的指定。其他供电及其他表的记录按各自状态继续管理。
- **恢复全部原曲线**走已有的全部覆盖恢复路径，恢复保有备份的表，并清除三个供电的指定。两个恢复入口均保留库条目。
- 常规应用路径只写当前活动表。OEM 表操作可能激活目标表，因此编辑配置时只可读取 OEM `UserFanTables`。恢复全部和退出还原沿用现有的备份恢复路径。M4 单表 OEM 默认恢复与 OEM 默认 JSON 存在历史差异，仍需实机复核。
- 外部曲线、正常还原及写入中断都需保留正确的备份。`_partially_matched()` 识别 CPU/GPU 恰好一侧与 `applied` 匹配的情形，避免把半写入曲线当接管基准。

OEM 请求使用 `127.0.0.1:13688` 和结构化的 Action 数据。风扇写入经 `GCUService`，研究用 EC/MMIO 探针保持只读。在历史测试机上，服务报告的 GPU RPM 与实际转速有几百分点差异，界面显示的是该服务报告的数值。

## 托盘、自启动与性能

- 默认关窗收至托盘，关闭相应选项后关窗变为退出。托盘退出与窗口退出都由引擎完成还原。退出还原保留选用配置供下次启动。机器直接重启时由启动后的状态对账处理。
- `settings.autostart` 决定是否登录后启动。`--background` 启动时若该设置关闭，则清理启动入口并直接退出。界面可独立切换登录启动和供电策略。
- 双入口为 Startup 文件夹的 `MechrevoFanGUI.vbs` 与 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MechrevoFanGUI`。VBS 支持中文路径，同时检查 exe 和 `autostart.on` 标记，缺失时清理两项启动入口和标记。旧 `.lnk` 和直接 exe 入口由启动项管理代码迁移或删除。命名互斥量处理双入口同时触发。
- 状态轮询默认 2 秒，完整表读取间隔 10 秒。托盘隐藏且空闲时状态轮询降到 10 秒。界面消息泵可见 200 ms、隐藏 500 ms，托盘显示时补一次快照和完整渲染。GPU 温度随状态读取缓存 2 秒。避免高频硬件请求及无关硬件扫描。

## 验证和构建

本次交付通过 102 项单测，并在 Windows 上用模拟引擎检查界面、托盘收起及快照恢复。翼龙 15 Pro 实机验证覆盖圆口供电下的 `M1T1`。使用独立状态保存曲线，确认硬件曲线保持原值，再显式启用，回读核对 CPU/GPU 曲线和分表开关。切回跟随控制台后再次核对原曲线和分表开关，随后重新启动旧版。PD、电池、跨表切换、OEM 恢复和温控收敛仍待实机回归。

```powershell
python -m py_compile fan_core.py fan_ctl.py fan_gui.py fan_tray.py
python -m unittest discover -s tests -v
.\build_fan_gui.ps1
git diff --check
```

构建脚本使用 Conda 环境的 Tcl/Tk 和运行时 DLL。根目录 exe 正在运行时，脚本改写 `MechrevoFanGUI.new.exe`。发布附件使用 `dist\MechrevoFanGUI.exe` 并注明对应提交、历史及本次验证范围、未签名状态和 SHA-256。仓库与附件应排除机器标识、完整本机路径、原始 ACPI 表、运行状态或日志以及厂商二进制。

## 历史版本

| 版本 | 提交 | 内容 |
|---|---|---|
| v1.0.0 | `a8f95b2` | 初始公开版 |
| v1.1.0–v1.1.5 | `b352b02` 至 `763ab1d` | 供电与重启恢复、轮询、编码、托盘和自启动 |
| v1.2.0 | `6ddda94` | GPU 风扇独立控制 |
| v1.3.0 | `ce9b101` | D3DKMT 的 GPU0/GPU1 温度 |
| v3.1.0 | `70bbca7` | 按风扇表区分曲线、最低占空比、自适应模式 |
| v3.2.0–v3.2.2 | `73f189c` 至 `c68378e` | 实际曲线叠加、性能优化、最低占空比状态 |
| v4.0.0 | `44bbbbc` | 按供电独立档位与状态 v5 |
| v4.0.1 | `9d32ac8` | 托盘恢复窗口时立即渲染 |
| v4.0.2 | `cb32596` | 恢复按供电读取官方基准的辅助方法 |
