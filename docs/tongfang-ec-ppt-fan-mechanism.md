# 同方（Tongfang）模具游戏本：240W 圆口 DC vs 100W USB‑C PD 下的 EC 功耗墙 / 风扇曲线机理说明

> 范围：只做**机理与观测**说明，不含任何修复、改机、改表步骤。
> 证据分级：**【一手】**＝可抓取的源码/补丁/规范原文；**【索引】**＝检索命中但正文未能抓取的页面（标题可核实）；**【待验证假设】**＝合理推断但无一手证据支撑，需本机实测确认。
> 术语提醒：PL1/PL2 是 Intel 语汇；AMD 侧对应的是 **SPL（≈STAPM）/SPPT（slow）/FPPT（fast）**，见 [D 节](#d-amd-功耗墙术语与相互作用)。

---

## 0. 结论摘要

1. 决定"功耗墙 + 风扇曲线"的不是 Windows，而是 **EC 固件里的一组策略表**；OS 只能通过 ACPI/WMI 去**选索引**（性能模式、是否手动风扇），不能直接改表。同方 MIFS 接口的补丁正文明确写："Changing the performance mode via Command ID 0x08 (SystemPerMode) affects the power limits (PL1/PL2) and fan curves managed by the Embedded Controller (EC)"——【一手】[lore.kernel.org · tongfang-mifs-wmi v3](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)
2. 同一份补丁给出 EC 侧的**适配器类型枚举**：`SystemAcType` 返回 `1 = Type‑C`、`2 = 圆形 DC 口`；且 `Full‑speed` 性能模式被**硬门控**为"必须有 DC，USB‑C 供电时不可用"——【一手】同上；驱动代码里 `if (ac_type_res.data[0] == WMI_SYSTEM_AC_TYPEC) return -EOPNOTSUPP;`
3. AMD 平台的 OEM 策略表在 **APMF** 里就是二维的：`prop[POWER_SOURCE_MAX][POWER_MODE_MAX]`，每个格子含 `fppt / sppt / sppt_apu_only / spl / stt_min / stt_skin_temp[2] / fan_id`——即 **"AC/DC × 性能模式"各一套功耗与风扇索引**——【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h)
4. 联想 Legion 的"Fan Method"线程进一步证明**风扇曲线是固件里的多张表**，并且**按 power tier 选表**："based on this power tier, the respective Fan Table GUID table is accessed. FanTable_Len for that table determines the range of each point"——【一手】[lkml.iu.edu](https://lkml.iu.edu/2608.3/12947.html)
5. 因此 PD 模式下"风扇手动控制消失"**最可能是三层叠加**：(a) 固件把性能模式/风扇表换成 PD 专用的一套（上限更低，但**不是关风扇**）；(b) 厂商 UI 依据 `AcType=1` 隐藏滑杆；(c) 个别机型 EC 直接拒绝手动风控命令。哪一层是主因**必须本机用 F 节观测点判定**，本文把它标为候选机制。

---

## A. 分层机理图（文字版）

```
┌──────────────────────────────────────────────────────────────────────────┐
│ L0 能量入口                                                              │
│  · 240W 圆口 DC：中心 ID 针/分压/1‑Wire/PSID 类识别 → EC 读"适配器等级"   │
│  · 100W USB‑C PD：PDO 协商，EC/PD 控制器只拿到"合同功率 + 口类型"         │
│    → 对 EC 而言二者都是"一个枚举值 + 一个功率预算"，不是"电压高低"        │
└───────────────┬──────────────────────────────────────────────────────────┘
                │  (适配器类型/功率预算写入 EC RAM 的"状态字节")
┌───────────────▼──────────────────────────────────────────────────────────┐
│ L1 EC 固件（策略中枢，跑在自己的 MCU 上，OS 不可见内部逻辑）              │
│  ├─ 适配器/电源状态寄存器   (如 0x0741 位域、AcType 枚举)                 │
│  ├─ 性能模式寄存器          (如 0x0751 的模式位)                          │
│  ├─ 功耗表 TDP0/1/2         (如 0x0783/0x0784/0x0785，含 PL4 加倍标志)    │
│  ├─ 风扇表：温度点[] → duty[]（每个"电源×模式"一张）                       │
│  ├─ 手动风控使能 + duty 写入口 (如 0x1804/0x1809)                         │
│  ├─ 温度输入 (CPU 0x043E / GPU 0x044F) + tach 反馈 (RPM 寄存器)           │
│  └─ 回差(hysteresis)、最小启转 duty、爬升步进/延时、过温锁存              │
└───────────────┬──────────────────────────────────────────────────────────┘
                │  (EC RAM / EC 内部寄存器 ←→ ACPI 方法 / WMI 方法)
┌───────────────▼──────────────────────────────────────────────────────────┐
│ L2 ACPI 命名空间 + WMI 映射                                              │
│  · \_SB.PCI0.LPCB.EC0 之类 EC 设备 + ECRR/ECRW/ECRD/ECWT 读写字方法       │
│  · PNP0C14 设备 + _WDG：把 WMI GUID/方法号映射成 WMxx/WQxx/WExx 方法      │
│  · ThermalZone(_TMP/_PSV/_CRT/_ACx/_ALx)、Fan(_FIF/_FPS/_FSL/_FST)        │
│  · AMD APMF 设备：fn 7=设风扇索引, fn 8=OS 滑杆, fn 9/11/12=取 OEM 表      │
└───────────────┬──────────────────────────────────────────────────────────┘
                │
┌───────────────▼──────────────────────────────────────────────────────────┐
│ L3 OS 功耗/散热框架                                                       │
│  · Windows：PPM（PROCTHROTTLEMAX / PERFBOOSTMODE）、电源滑杆、          │
│    Battery Saver→Constrained 配置档、厂商 WMI 服务                        │
│  · Linux：platform_profile、hwmon(pwm/fan)、acpi_ec/ec_sys、amd_pmf      │
└───────────────┬──────────────────────────────────────────────────────────┘
                │
┌───────────────▼──────────────────────────────────────────────────────────┐
│ L4 厂商应用（Control Center 类）                                          │
│  · 只做三件事：读状态（AcType/模式/RPM）→ 写模式索引 → 写手动 duty      │
│  · "PD 下没有手动风扇"通常发生在这里：UI 依据 AcType 隐藏控件            │
└──────────────────────────────────────────────────────────────────────────┘
```

**为什么必须分层**：L1 的表是固件私有数据，L2 只是"索引通道"，L4 只是"索引选择器"。任何"为什么 PD 下锁风扇"的问题，答案只可能落在 L1 的表选择、L1 的拒绝逻辑、或 L4 的 UI 门控三者之一。【一手依据：EC 表由模式命令改写的表述见 [MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)；APMF 二维表见 [pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h)】

---

## B. EC 策略表的结构（字段 / 索引维度 / 常见默认值）

### B.1 索引维度（关键结论）

EC 里的功耗与风扇策略**不是一条曲线**，而是**按索引取表**。可核实到的索引维度有三类：

| 维度 | 取值 | 证据 |
|---|---|---|
| 电源来源 | AC（圆口 DC） / DC（电池） / USB‑C PD（被单独识别） | APMF 表维 `prop[POWER_SOURCE_MAX][POWER_MODE_MAX]`；`APMF_FUNC_DYN_SLIDER_AC=11` / `_DC=12` 两套默认值分别下发 【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h) |
| 适配器类型 | `1=Type‑C`、`2=圆形 DC 口` | MIFS `SystemAcType`（cmd 19）【一手】[MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/) |
| 性能模式 | `0 Balance / 1 Performance / 2 Quiet / 3 Full‑speed` | MIFS `SystemPerMode`（cmd 8）【一手】同上；APMF/Linux 侧对应 `quiet/balanced/balanced_performance/performance` 【一手】[uniwill 驱动文档](https://docs.kernel.org/admin-guide/laptops/uniwill-laptop.html) |
| 设备通道 | CPU 风扇 / GPU 风扇 / SYS 风扇 | MIFS `CPUGPUSYSFanSpeed`（cmd 13）返回 12 字节，CPU RPM 在 byte4‑5、GPU 在 6‑7、SYS 在 10‑11【一手】[MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/) |
| 时间窗 | fast(ms) / slow(s) / sustained(十秒~分钟) | `SET_FPPT / SET_SPPT / SET_SPL`，其中 SPL 在 metrics 里归到 "Throttlers - STAPM" 组【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h) |

**也就是说**：所谓"风扇曲线表"至少是 `风扇曲线[电源来源或适配器类型][性能模式][风扇通道]` 的多张表；联想线程用另一种实现证实了同一结构："based on this power tier, the respective Fan Table GUID table is accessed"。【一手】[lkml.iu.edu](https://lkml.iu.edu/2608.3/12947.html)

### B.2 可核实的 EC 寄存器/字段（以 Uniwill/Tongfang 家族公开驱动为例）

| 地址 | 名称 | 字段/位 | 含义 | 来源 |
|---|---|---|---|---|
| 0x0741 | AP_OEM | bit0 `ENABLE_MANUAL_CTRL`；bit5 `FAN_ABNORMAL` | 手动控制使能位 / 风扇异常标志 | 【一手】[uniwill v6 补丁](https://lkml.iu.edu/2511.0/07755.html) |
| 0x0742 | SUPPORT_5 | bit4 `FAN_TURBO_SUPPORTED`；bit5 `FAN_SUPPORT` | 机型能力位（是否支持风扇/强冷） | 【一手】同上 |
| 0x0743–0x0746 | CTGP_DB_CTRL / CTGP_OFFSET / TPP_OFFSET / MAX_TGP | 位域 + 偏移 | 动态 TGP（GPU 功耗）配置，属同一张策略表的 GPU 分支 | 【一手】同上 |
| 0x0751 | 性能模式字节 | 位组合 `0xa0 / 0x00 / 0x10` | 三档性能模式编码（overboost/balanced/…） | 【一手】[tuxedo_io.c](https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c) |
| 0x0783 / 0x0784 / 0x0785 | TDP0 / TDP1 / TDP2 | 1 字节（W）；index2 有 `double_pl4` 机型需 ×2 | 功耗墙三元组（对应 PL1/PL2/PL4 语义） | 【一手】同上 |
| 0x043E / 0x044F | CPU_TEMP / GPU_TEMP | 摄氏度 | 风扇表的输入温度 | 【一手】同上；[uniwill v6](https://lkml.iu.edu/2511.0/07755.html) |
| 0x0464 / 0x046C（Uniwill） | FAN1/FAN2 RPM | 16 位 | tach 反馈 | 【一手】[uniwill v6](https://lkml.iu.edu/2511.0/07755.html) |
| 0x1804 / 0x1809 | FAN1/FAN2 手动 duty | 1 字节 | 手动风扇占空比写入点 | 【一手】[tuxedo_io.c](https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c) |

> 注意：0x0741/0x0751/0x0783/0x1804 这一组地址是 **Uniwill/该 ODM 家族**的公开驱动所使用；同方（Tongfang）机型是否完全一致**未见一手确认**，社区项目声称"很可能共享同一 EC 寄存器映射，但不确定"【索引】[monster-hw-ctrl](https://github.com/Cigilipuf/monster-hw-ctrl)。**待验证假设**：Tongfang 机型可直接套用上表地址，需 F 节实测比对。

### B.3 表的"元数据"字段（比表本身更容易被忽略）

| 字段 | 作用 | 证据 |
|---|---|---|
| 最小启转 duty | 低于阈值要么直接 0、要么抬到 25%（避免堵转/异响） | `FAN_ON_MIN_SPEED_PERCENT 25` + 写入前对每个风扇做钳位 【一手】[tuxedo_io.c](https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c) |
| 写入→生效延时 | EC 写入后需要时间追上，读回可能是旧值 | 同文件注释："Delay needed to let hardware catch up… 50ms is too low"，故 `msleep(100)` 【一手】同上 |
| EC 访问节流 | 每次 ACPI 读写后固定延时，避免灌爆 LPC | Uniwill：每次 `ECRR/ECRW` 后 6 ms【一手】[uniwill v6 补丁](https://lkml.iu.edu/2511.0/07755.html) |
| 风扇表点数 | 常见 10 点 | Legion 线程："SensorTable contains 10, 20, 30, ..., 100 exactly"（10 点、百分比刻度的温度表）【一手】[lkml.iu.edu](https://lkml.iu.edu/2608.3/12947.html) |
| duty 量程 | 由该表 `FanTable_Len` 决定，索引落在 1..Len | "FanTable_Len for that table determines the range of each point for Method 6" 【一手】同上 |
| 回差（hysteresis） | 升温/降温用不同阈值，防抖 | 同类风扇策略配置里可见成对阈值（升 55/75℃，降 45/65℃）【一手】[ArchWiki · Fan speed control](https://wiki.archlinux.org/title/Fan_speed_control)。EC 固件内部回差数值**无一手来源** → **待验证假设**：典型 2–5℃ |
| 爬升延迟 | 每档升速之间插入等待，避免"风扇啸叫" | 无一手固件来源；仅能观察到"写入后需 ~100 ms 才生效"的机制性延时【一手】同上 → **待验证假设**：数百 ms~2 s/档 |

### B.4 常见默认值（可核实的真实数字）

- 机型级功耗上下限在驱动里是**硬编码表**，说明 BIOS/EC 会按机型裁剪同一套策略：例如 `tdp_min_* = {0x05,0x05,0x00}`、`tdp_max_* = {0x32,0x32,0x00}`（=5 W 下限、50 W 上限）。【一手】[tuxedo_io.c](https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c)
- APMF 侧每个"电源×模式"格子里存的是**绝对毫瓦值**：`fppt/sppt/spl/stt_min_limit`，以及 `fan_id`（风扇表索引）。`fan_id == 0xFFFFFFFF (FAN_INDEX_AUTO)` 时驱动把 `manual` 置 false——**这就是"该模式只有自动风扇"的固件级表达**。【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h) + [cnqf.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c)
- 模式切换的**时间常数**也是表的一部分（`t_perf_to_turbo / t_balanced_to_perf / t_balanced_to_quiet / …`，单位 ms），并带 `pfloor` 功率阈值做迟滞。【一手】[cnqf.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c)

---

## C. ACPI / WMI 暴露接口清单

### C.1 EC 读写通道（厂商自定义方法）

| 接口 | 参数 | 返回 | 说明 | 来源 |
|---|---|---|---|---|
| `ECRR` | 1 个整数 = EC RAM 地址（≤ `0xFFF`） | 1 字节数据 | Uniwill `INOU0000` 设备下的读方法 | 【一手】[uniwill v6 补丁](https://lkml.iu.edu/2511.0/07755.html) |
| `ECRW` | 2 个整数：地址、数据 | 无 | 写方法；调用后固定 6 ms 延时 | 【一手】同上 |
| `ECRD` / `ECWT` | 地址 / 地址+数据 | 同上 | **通用命名习惯**，各 BIOS 命名不同（也有 `ECRR/ECRW`、`_Qxx` 事件 + 自定 helper） | **待验证假设**（命名层面）：同方机型实际方法名需 dump DSDT 确认；EC 区域与访问协议见 ACPI 规范第 12 章【规范】[ACPI_Spec_6.6.pdf](https://uefi.org/sites/default/files/resources/ACPI_Spec_6.6.pdf) |
| `GWMI`/`GetSetULong` 形态的 WMI-EC 隧道 | `Data` = 16 位地址 +16 位数据 +16 位操作(`0x0100` 读 / `0x0000` 写) +16 位保留 | 首字节为数据；`0xFEFEFEFE` = 通信失败 | 走 WMI 而不是 ACPI 方法；比 ACPI 方法慢 | 【一手】[uniwill v6 补丁](https://lkml.iu.edu/2511.0/07755.html) |

> 为什么两条通道并存：驱动作者明确写"uses this device to communicate with the EC because the ACPI control methods are faster than the WMI methods"。【一手】同上

### C.2 同方 MIFS（MiInterface）WMI 接口（本题最相关）

- 控制 GUID：`{B60BFB48-3E5B-49E4-A0E9-8CFFE1B3434B}`（`MICommonInterface`，`WmiMethodId(1)`，`InData[32]` / `OutData[30]`）
- 事件 GUID：`{46C93E13-EE9B-4262-8488-563BCA757FEF}`（`HID_EVENT20`，`EventDetail[8]`）
- 报文格式：`Byte1 = 0xFA(Get)/0xFB(Set)`，`Byte3 = 命令号`，`Byte4..31` 为参数或返回数据
- 全部来自【一手】[MIFS 补丁正文（含 bmof MOF 反编译）](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)

| 命令号 | 名称 | 参数 | 返回值含义 |
|---|---|---|---|
| 8 | `SystemPerMode` | 0 Balance / 1 Performance / 2 Quiet / 3 Full‑speed | 当前性能模式；**写它会改变 EC 管理的 PL1/PL2 与风扇曲线** |
| 9 | `GPUMode` | 0 Hybrid / 1 Discrete / 2 UMA | 显卡直连/混合，改动需重启 |
| 13 | `CPUGPUSYSFanSpeed` | 无 | 12 字节：CPU RPM(4‑5)、GPU RPM(6‑7)、SYS RPM(10‑11)，小端 |
| 19 | `SystemAcType` | 无 | **1 = Type‑C（PD）、2 = 圆形 DC 口** |
| 20 | `MaxFanSpeedSwitch` | byte4 风扇组(0 CPU/GPU, 1 SYS)、byte5 状态(0 off/1 on) | 手动风控开关 |
| 21 | `MaxFanSpeed` | duty 值 | 直接设定手动占空比 |
| 22 | `CPUThermometer` | 无 | CPU 温度（单字节） |
| 23 | `CPU_POWER` | — | 驱动枚举里存在但未在文档表内说明（**待验证**） |

事件（`HID_EVENT20`，byte0=1 表示 hotkey/notification，byte1=事件号，byte2=值）：`15` = 性能计划变更、`26`/`32` = CPU/GPU 风扇转速、`25` = 刷新率变更、`4/5/6/7/8/9/13/14/33/35` = 飞行模式/键盘亮度/触控板/FnLock/键盘模式/CapsLock/Num/Scroll/Win 锁/打开控制中心。【一手】同上

**同一节里的关键策略语句（原文）**：
> "the 'Full‑speed' mode (3) is typically only available when the system is connected to a DC power source (not USB‑C/PD)"
> 驱动实现：`platform_profile_probe()` 只有在 `res.data[0] != WMI_SYSTEM_AC_TYPEC` 时才 `set_bit(PLATFORM_PROFILE_PERFORMANCE, choices)`；`laptop_profile_set()` 在 `AcType == TYPEC` 时直接 `return -EOPNOTSUPP`。
【一手】同上

### C.3 PNP0C14 / ACPI‑WMI 映射层

| 对象 | 作用 | 来源 |
|---|---|---|
| `PNP0C14` 设备（可多个，需唯一 `_UID`） | WMI 对象的 ACPI 宿主 | 【一手】[Documentation/wmi/acpi-interface.rst](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/Documentation/wmi/acpi-interface.rst) |
| `_WDG` | 20 字节/块：16B GUID + 2B 方法号或通知号 + 1B 实例数 + 1B flags（0x2=含方法, 0x8=事件, 0x1=采集昂贵, 0x4=ASCIZ） | 【一手】同上 |
| `WMxx` | 执行 WMI 方法：参数=实例号、方法号、数据 buffer | 【一手】同上 |
| `WQxx` / `WSxx` | 读取 data block（可选带 buffer） | 【一手】同上 |
| `WExx` / `WCxx` | 使能/禁用事件、控制昂贵块采集 | 【一手】同上 |
| `_WED` | 取事件附加数据（队列会溢出，必须每次取） | 【一手】同上 |
| `_DSM` | 设备特定方法，WMI/功耗/风扇能力协商常见载体 | 【规范】[ACPI_Spec_6.6.pdf](https://uefi.org/sites/default/files/resources/ACPI_Spec_6.6.pdf)（第 9 章） |

### C.4 标准散热对象（尽量别指望它们承载游戏本风扇）

| 对象 | 语义 | 备注 |
|---|---|---|
| `ThermalZone`：`_TMP` / `_PSV` / `_CRT` / `_ACx` / `_ALx` / `_TZP` | 当前温度 / 被动阈值 / 临界阈值 / 主动冷却参考点 / 主动冷却列表 / 轮询周期 | 【规范】[ACPI_Spec_6.6.pdf](https://uefi.org/sites/default/files/resources/ACPI_Spec_6.6.pdf)（第 11 章 Thermal Management） |
| `Fan`（`PNP0C0B`）：`_FIF` / `_FPS` / `_FSL` / `_FST` | 风扇信息 / 能力列表（各档功率与噪声）/ 设速 / 状态（含是否被 firmware 接管） | 【规范】同上；`_FSL` 的语义在规范中被明确为"设定到某一档"（检索索引可见 `_FSL object` 条目）|
| 现实情况 | 游戏本风扇通常**不走** `PNP0C0B`，而是"EC 私有表 + 厂商 WMI" | **待验证假设**（对具体同方机型需 dump ACPI 确认；`_FST` 的 "firmware 接管" 位正是这类场景的规范预留） |

### C.5 AMD 侧 ACPI 接口（APMF）

| APMF 功能号 | 名称 | 用途 |
|---|---|---|
| 7 | `SET_FAN_IDX` | **设置风扇索引**（`apmf_update_fan_idx(manual, fan_id)`）——固件表选择通道 |
| 8 | `OS_POWER_SLIDER_UPDATE` | OS 电源滑杆事件上报（`DC_BEST_PERF=0 … AC_BETTER_BATTERY=6`） |
| 9 | `STATIC_SLIDER_GRANULAR` | 取"电源×模式"二维功耗表 |
| 11 / 12 | `DYN_SLIDER_AC` / `DYN_SLIDER_DC` | 分别取 **AC / DC** 两套动态策略默认值（含时间常数与 pfloor） |

全部【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h)；下发路径见 [cnqf.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c)

---

## D. AMD 功耗墙术语与相互作用

### D.1 术语（含"Intel 说法 → AMD 说法"映射）

| 概念 | AMD 名 | 时间尺度 | 证据 |
|---|---|---|---|
| 持续功耗墙（≈PL1） | **SPL**（Sustained Power Limit），metrics 里归入 **STAPM** 组 | 十秒~分钟级滑动 | `SET_SPL 0x03 /* SPL: Sustained Power Limit */`；`/* Throttlers - STAPM */ u32 spl_fused_limit; …` 【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h) |
| 慢速 PPT | **SPPT**（Slow Package Power Tracking） | 秒级 | `SET_SPPT 0x05` 【一手】同上 |
| 快速 PPT（≈PL2 瞬时） | **FPPT**（Fast Package Power Tracking） | 毫秒~百毫秒 | `SET_FPPT 0x07` 【一手】同上 |
| 峰值包功耗 | **P3T**（Peak Package Power Limit） | 峰值事件 | `SET_P3T 0x23 /* P3T: Peak Package Power Limit */` 【一手】同上 |
| 皮肤温度跟踪 | **STT**（Skin Temperature Tracking）：`stt_min_limit`、`stt_skin_temp[APU/HS2]` | 十秒级 | `SET_STT_MIN_LIMIT 0x18`、`SET_STT_LIMIT_APU 0x19`、`SET_STT_LIMIT_HS2 0x1A` 【一手】同上 |
| 电流墙 | **TDC**（持续电流）/ **EDC**（峰值电流），分 `VDDCR / SOC / NPU / LP / GFX` 多域 | ms~s | metrics 中成组的 `tdc_vddcr_limit`、`edc_vddcr_limit` 等 【一手】同上 |
| 温度墙 | **THM**（thermal limit）+ **PROCHOT** | 即时 | `thm_limit`、`prochot_residency_acc` 【一手】同上 |
| APU-only 变体 | `SPPT_APU_ONLY` / `pmf_ppt_apu_only` | 同 SPPT | `SET_SPPT_APU_ONLY 0x1D`、`SET_PMF_PPT_APU_ONLY 0x26` 【一手】同上 |

> 结论：**STAPM 就是"用皮肤温度做约束的滑动平均功耗上限"，其执行值即 SPL**。这不是"另一个墙"，而是 SPL 的计算方式；所以长时间负载下看到"先高后低并稳在低值"是 STAPM 的正常行为，而非故障。

### D.2 下发路径（谁在写这些墙）

```
用户选模式 / 插拔适配器
        │
        ├─(A) 厂商 App → WMI（如 MIFS cmd 8）→ EC 固件 → 改 PL1/PL2 + 风扇表
        │
        └─(B) OS（platform_profile / 电源滑杆）
                 → APMF ACPI 表(9/11/12) → amd_pmf 驱动
                 → SMU mailbox（msg/arg/resp 寄存器）→ PMFW 实际生效
```

- SMU 邮箱的物理路径：读 `AMD_PMC_BASE_ADDR_LO/HI` → 映射 → 写 arg 寄存器、写 msg 寄存器、轮询 resp 寄存器；返回码含 `CMD_REJECT_BUSY`、`CMD_UNKNOWN`、`CMD_REJECT_PREREQ`。【一手】[pmc.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmc/pmc.c)
- APMF 驱动把表值逐条下发：`SET_SPL / SET_FPPT / SET_SPPT / SET_SPPT_APU_ONLY / SET_STT_MIN_LIMIT / SET_STT_LIMIT_APU / SET_STT_LIMIT_HS2`，再 `apmf_update_fan_idx()` 切风扇索引。【一手】[cnqf.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c)
- 表是**按电源来源分套**的：`amd_pmf_load_defaults_cnqf()` 对 `POWER_SOURCE_AC` 与 `POWER_SOURCE_DC` 分别取 `apmf_get_dyn_slider_def_ac/dc()`，并有 `amd_pmf_get_power_source()` 依据 `power_supply_is_system_supplied()` 判定。【一手】同上

### D.3 Windows 侧参与的旋钮

| 旋钮 | 语义 | 与功耗墙的关系 | 来源 |
|---|---|---|---|
| `PROCTHROTTLEMAX`（= `MaxPerformance`） | 最大处理器性能状态，百分比 0–100 | 把上限压到 99% 以下即**禁掉 boost**；压得很低就是"全核低频" | 【一手】[MS Learn · MaxPerformance](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-maxperformance) |
| `PERFBOOSTMODE` | boost 选择策略（Disabled/Enabled/Aggressive；CPPC 与 autonomous CPPC 行为不同） | 与 PROCTHROTTLEMAX 叠加，决定"能不能冲上 FPPT" | 【一手】[MS Learn · PERFBOOSTMODE](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-perfboostmode) |
| 电源滑杆 / 覆盖层 | 用户可见的性能档 | 会驱动 `OS_POWER_SLIDER_UPDATE`（`AC_BEST_PERF…AC_BETTER_BATTERY`）与 `platform_profile` | 【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h) |
| Battery Saver → `Constrained` 配置档 | Windows PPM 的一个 profile，由省电模式激活 | 该档位可独立压制处理器状态，**与 EC 无关** | 【一手】[MS Learn · Processor power management options](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/configure-processor-power-management-options) |

### D.4 "热事件之后长期低频（全核 400 MHz–1.6 GHz）"的候选机制

| 机制 | 是否可核实 | 说明 |
|---|---|---|
| STAPM/STT 把 SPL 压到很低 | 机制可核实 | `stt_min_limit` 与 `stt_skin_temp` 直接参与限值；`throttle_residency_spl/sppt/fppt` 可读 【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h) |
| THM / PROCHOT 触发后残留 | 机制可核实 | 有 `thm_limit`、`prochot_residency_acc` 计数；残留时长策略不可见 【一手】同上 |
| SMU 跌到最低 P‑state | **待验证假设** | 未找到一手规范描述"跌到 400 MHz 并锁死"；观察到的极低频更可能是"墙极低 + 全部核抢同一预算"的结果 |
| EC 过温锁存直到断电/重新插拔 | **待验证假设** | 无一手固件证据；但 EC 拥有 `FAN_ABNORMAL` 之类状态位，说明其确实维护风扇/热异常状态 【一手】[uniwill v6](https://lkml.iu.edu/2511.0/07755.html) |
| OS 侧被写成 `PROCTHROTTLEMAX≈5%` | 机制可核实 | 值域 0–100%，语义就是百分比上限 【一手】[MS Learn](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-maxperformance) |
| 厂商 App 把模式切成 Quiet 后不再切回 | 机制可核实（结构上） | 模式命令直接改 PL1/PL2 与风扇表 【一手】[MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/) |

---

## E. "PD 模式锁风扇"的候选机制（逐条：支持证据 / 反证）

### E1. 适配器类型硬门控（EC/固件层） —— **证据最强**

- **支持**：MIFS 的 `SystemAcType` 明确区分 `1=Type‑C` 与 `2=圆形 DC 口`；`Full‑speed(3)` 模式在 Type‑C 下**被驱动直接拒绝**（`-EOPNOTSUPP`），且能力位在探测阶段就不暴露。【一手】[MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)
- **支持（间接）**：Uniwill 驱动文档专门提到 EC 提供"USB‑C 电源应优先给电池充电还是优先给 CPU 供电"的设置项——证明 EC 对 USB‑C 供电路径有**独立策略分支**，而不是与圆口同级。【一手】[kernel 文档](https://docs.kernel.org/admin-guide/laptops/uniwill-laptop.html)
- **反证/边界**：同一驱动里，手动风扇开关（cmd 20/21）**并没有**加 AC 类型判断——所以"门控"至少在这一实现里落在**性能模式**而非风控命令本身。若厂商 App 把"手动风扇"挂在 Full‑speed 模式之下，用户体验就是"PD 下风扇不可调"，但 EC 其实仍然接受手动命令。

### E2. PD 功率预算 → 总功耗上限下降 → 风扇表上限随之下降（换表，不是关风扇）

- **支持**：APMF 表按 `POWER_SOURCE_AC/DC` 分套，且每套内含 `fan_id`；即"不同供电源 → 不同风扇表索引"是固件设计模式。【一手】[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h)
- **支持**：Legion 的 Fan Method 明确"按 power tier 取对应 Fan Table"，说明**风扇表的多张化 + 按档选表**是该行业通行实现。【一手】[lkml.iu.edu](https://lkml.iu.edu/2608.3/12947.html)
- **支持（物理侧）**：100 W 与 240 W 的差距是"系统 + 充电"共用预算；PD 3.1 EPR 才把上限推到 240 W【索引】[TI E2E FAQ 标题](https://e2e.ti.com/support/interface-group/interface/f/interface-forum/1005232/faq-tps65987d-new-usb-type-c-pd-3-1-spec-enables-extended-power-range-up-to-240w-epr)。因此"低功率适配器 → 更低散热上限"在工程上必然存在。
- **反证/边界**：**没有一手证据**表明同方把 PD 表的最大 duty 限到 40–50%，也没有证据表明 PD 表被**删除**。若观察到 PD 下风扇仍随温度明显加转，则"换表"成立、"关风扇"不成立。→ **待验证假设：PD 表存在但 max duty 更低**（需 F 节对比 duty 读数）。

### E3. 非原装/非 DC 适配器 → 进入 safe/eco 策略表

- **支持**：业界确有"检测到低功率适配器即覆盖（override）系统功耗策略"的专利与实现思路【索引】[US10355505（adapter override system 检索命中）](https://patentimages.storage.googleapis.com/2b/34/a4/4f91b76268703b/US10355505.pdf)；社区层面，OEM 与非 OEM 适配器行为差异被长期讨论【一手（社区）】[Dell 社区帖](https://www.dell.com/community/en/conversations/locked-topics-laptops-general/dell-oem-ac-adapters-vs-universal-ac-adapters-howwhy-they-work-or-not/647f325ef4ccf8a8de8a0d7c)
- **反证/边界**：同方 MIFS 的 `AcType` 只有"Type‑C / 圆口"两值，**没有**"原装/非原装"或"功率等级"字段（至少 bmof 反编译出来的命令表里没有）。→ 对同方机型，"非原装"这条**证据不足**；更可能是"口类型"而非"是否原装"在起作用。

### E4. EC 固件策略："非 DC 供电不给用户可调风扇"

- **支持**：结构上与 E1 同源；`MaxFanSpeedSwitch` 存在本身就说明"手动风控"是一个**固件允许/禁止**的状态，而不是 OS 直写 duty。【一手】[MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)
- **支持（通用）**：EC 侧确有"手动控制使能位"（`ENABLE_MANUAL_CTRL` bit0）与"风扇异常"位，说明固件在管理"谁有权控制风扇"。【一手】[uniwill v6 补丁](https://lkml.iu.edu/2511.0/07755.html)
- **反证**：这些位文档化于 Uniwill 家族；同方是否用同一 bit，**未见一手证据** → **待验证假设**。

### E5. 厂商应用 UI 层锁（EC 并未禁止）

- **支持**：OEM 软件通过同一 WMI 接口读写；补丁作者明说 OEM 软件"not obfuscated"，可用 ILSpy 反编译查看调用序列——即 UI 行为可被完全解释为"读 cmd 19 → 若为 Type‑C 则不显示手动项"。【一手】[MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)
- **支持（旁证）**：Linux 驱动侧同样选择"在 Type‑C 下不暴露 performance profile"，说明这套门控是**接口契约层面**的共识，而不是某个 App 的随意行为。
- **反证/边界**：若在 PD 下用第三方工具直接发 cmd 20/21 仍无效，则说明门控在 EC 而非 UI。→ 这是 F 节最重要的判别实验。

### E6. OS 侧框架参与（DPTF / APMF / 电源模式）

- **支持**：APMF 的 `fan_id` 与模式表让"OS 选模式 → 固件换风扇表"成为标准链路；Windows 的 `Constrained` 档（Battery Saver 触发）会独立压制处理器状态。【一手】[cnqf.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c) + [MS Learn](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/configure-processor-power-management-options)
- **反证**：OS 框架**不区分**"圆口 240 W"与"PD 100 W"——它只知道 AC/DC 与用户档位。因此 E6 无法单独解释"只有 PD 才锁"；它只能解释"PD 下整体更保守"。

### E. 小结（按可解释力排序）

| 排序 | 机制 | 能否解释"仅 PD 锁定手动风扇" | 置信度 |
|---|---|---|---|
| 1 | E1 适配器类型门控（模式级） | 能（若手动风扇绑定在 Full‑speed 之下） | 高（一手） |
| 2 | E5 厂商 UI 依据 `AcType` 隐藏控件 | 能，且最省事 | 中高（结构可核实，具体 UI 待 RE） |
| 3 | E2 PD 表上限更低（换表不关风扇） | 部分（解释"转速上不去"，不解释"控件消失"） | 中（结构可核实，数值待测） |
| 4 | E4 EC 直接拒绝手动风控 | 能 | 低–中（同方无一手） |
| 5 | E3 非原装适配器 safe 表 | 不能（同方接口无此字段） | 低 |
| 6 | E6 OS 框架 | 不能单独解释 | 低（作为叠加项） |

---

## F. 本机可用的观测点（只观测，不含修复）

> 目标：把 E1–E6 用数据区分开。建议做"A/B 对照"：**圆口 240 W** vs **PD 100 W**，同一性能模式、同一负载。

### F.1 Windows：WMI 层（最直接）

1. 枚举同方 WMI 类并按 C.2 报文格式发 `Get`：
   ```powershell
   # 参考 uniwill 文档给出的 PowerShell 访问范式（同类 WMI-EC 设备通用）
   $obj = Get-CimInstance -Namespace root/wmi -ClassName MICommonInterface | Select-Object -First 1
   # InData[32]：Byte1=0xFA(Get)/0xFB(Set)，Byte3=命令号
   ```
   观测点：`cmd 19 → AcType`（1=Type‑C / 2=圆口）、`cmd 8 → 当前模式`、`cmd 13 → 三风扇 RPM`、`cmd 22 → CPU 温度`、`cmd 20/21 是否被接受`。【依据】[MIFS 补丁](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)、[uniwill 文档的 PowerShell 范式](https://lkml.iu.edu/2511.0/07755.html)
2. 监听事件：插拔适配器时应看到 `EventDetail[1]=15`（性能计划变更）；若切模式后 EC 侧模式字节变了但 `cmd 20` 仍被拒，则 E1/E4 成立而 E5 不成立。

### F.2 Windows：EC RAM 层（RWEverything 类工具，只读）

对比以下地址在两种供电下的值（地址来自 Uniwill 家族公开驱动，同方是否一致需先验证）：

| 地址 | 观察什么 | 判据 |
|---|---|---|
| 0x0741 | 手动控制使能位(bit0)、风扇异常位(bit5) | 若 PD 下 bit0 被清 → E4 成立 |
| 0x0742 | `FAN_TURBO_SUPPORTED`(bit4)/`FAN_SUPPORT`(bit5) | 能力位是否随供电变化 |
| 0x0751 | 性能模式字节 | 两种供电下的模式编码 |
| 0x0783–0x0785 | TDP0/1/2（PL1/PL2/PL4 语义） | **功耗墙是否被降**（E2 的直接证据） |
| 0x1804 / 0x1809 | 风扇手动 duty | 同一温度下 PD 的 duty 是否更低（E2） |
| 0x043E / 0x044F | CPU/GPU 温度 | 排除"温度不同导致转速不同"的混淆 |
| 0x0464 / 0x046C | tach RPM | 与 duty 一起看"到底是限 duty 还是限表" |

【地址依据】[uniwill v6 补丁](https://lkml.iu.edu/2511.0/07755.html) + [tuxedo_io.c](https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c)；**同方地址一致性：待验证假设**（社区项目称"很可能共享映射但不确定"【索引】[monster-hw-ctrl](https://github.com/Cigilipuf/monster-hw-ctrl)）

### F.3 ACPI 层：确认到底暴露了哪些对象

```bash
# Linux
sudo acpidump -b            # 生成 *.dat
iasl -d dsdt.dat ssdt*.dat  # 反编译
grep -nE 'EC0|LPCB|ECRR|ECRW|ECRD|ECWT|PNP0C14|_WDG|THERM|TZ0|PNP0C0B|_FSL|_FST' *.dsl
```
判据：
- 若存在 `PNP0C14` + `_WDG` 且有同方 GUID 片段 → 走 C.2 的 WMI 路径；
- 若存在 `ECRR/ECRW`（或 `ECRD/ECWT`）→ 有独立的 EC 读写字通道；
- 若 `ThermalZone` 只有 `_TMP` 而 `_PSV/_CRT` 为常量 → 说明 OS 热管理基本不参与，风扇完全由 EC 决定（**这会是重要判据**）。
【依据】[ACPI WMI 文档](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/Documentation/wmi/acpi-interface.rst)、[ACPI 规范](https://uefi.org/sites/default/files/resources/ACPI_Spec_6.6.pdf)、[uniwill 文档](https://docs.kernel.org/admin-guide/laptops/uniwill-laptop.html)

### F.4 Linux：EC 与风扇的原始读数

```bash
# EC 全 256 字节镜像（需 ec_sys，写支持默认关闭）
sudo modprobe ec_sys            # 只读即可
sudo xxd /sys/kernel/debug/ec/ec0/io | head -40
```
- `ec_sys` 的 debugfs 布局、256 字节窗口、`write_support` 参数及其风险提示见【一手】[drivers/acpi/ec_sys.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/acpi/ec_sys.c)
- 风扇/温度落到标准接口时：`/sys/class/hwmon/*/fan1_input`、`pwm1`、`temp1_input`；`uniwill-laptop` 驱动确实提供 temp/fan（最多 2 风扇）的 hwmon。【一手】[kernel 文档](https://docs.kernel.org/admin-guide/laptops/uniwill-laptop.html)
- 平台模式：`/sys/firmware/acpi/platform_profile`（若驱动注册）——注意 `uniwill-laptop` **明确未实现** platform profile，所以看不到不等于不存在。【一手】同上
- AMD 侧：`amd_pmf` 提供 `cnqf_enable`、metrics/debugfs（`smu_fw_info` 等在 `amd_pmc` 下）。【一手】[cnqf.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c)、[pmc.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmc/pmc.c)

### F.5 AMD 功耗墙读数（第三方工具，只读）

- `ryzenadj --info` 一类接口可读出 STAPM/PPT/TDC/EDC 当前生效值，用于**对比两种供电下的墙**。【索引】[RyzenAdj 仓库](https://github.com/FlyGoat/RyzenAdj)
- HWiNFO 类工具的对应观测项：`CPU Package Power`、`PPT`、`TDC/EDC`、`PROCHOT`、`STAPM`、`Throttle reason`。术语与字段名可与 [pmf.h 的 metrics 结构](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h) 一一对应（`stapm_cur_limit`、`throttle_residency_spl/sppt/fppt`、`throttle_residency_prochot`、`thm_limit`）。

### F.6 OS 策略读数（排除"其实是被 Windows 限了"）

```powershell
powercfg /q SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX
powercfg /q SCHEME_CURRENT SUB_PROCESSOR PERFBOOSTMODE
powercfg /getactivescheme
```
- 若两种供电下 `PROCTHROTTLEMAX` 一致，则"低频"不是 OS 造成；若 PD 下被改成低值（或切到 `Constrained`），则 E6 成立。【依据】[MaxPerformance/PROCTHROTTLEMAX](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-maxperformance)、[PERFBOOSTMODE](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-perfboostmode)、[PPM 配置档](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/configure-processor-power-management-options)

### F.7 判定表（把观测结果映射回机制）

| 观测结果 | 结论 |
|---|---|
| `cmd 19` = 1 且 `cmd 20` 仍返回成功、`0x1804` 可写且 RPM 跟随 | 锁在 **UI 层（E5）** |
| `cmd 19` = 1 且 `cmd 20` 被拒 / `0x0741.bit0` 被清 | 锁在 **EC 层（E4）** |
| `0x0783–0x0785` 在 PD 下显著降低，`0x1804` 上限也降低，但风扇仍随温度变化 | **换表（E2）**，非关闭 |
| 模式只能停在 0/1/2，`3 (Full‑speed)` 缺失 | **E1 门控**在起作用 |
| `PROCTHROTTLEMAX` 在 PD 下被改低 | **E6 叠加** |
| ACPI 里 `PNP0C0B`/`_FSL` 存在且能设速 | 存在规范通道，但多半不是厂商 App 用的那条路（需再比对） |

---

## G. 证据强度与未决问题清单

**一手可核实**
- 同方 MIFS WMI 接口全貌（GUID、命令号、事件号、AcType 枚举、Full‑speed 门控）——[补丁正文](https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/)
- EC RAM 读写字方法（`ECRR/ECRW`、0xFFF 上限、6 ms 节流）与 WMI-EC 隧道编码——[uniwill v6](https://lkml.iu.edu/2511.0/07755.html)、[kernel 文档](https://docs.kernel.org/admin-guide/laptops/uniwill-laptop.html)
- EC 寄存器级字段（0x0741/0x0742/0x0751/0x0783/0x1804/0x043E/0x044F/0x0464）——[tuxedo_io.c](https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c)
- AMD SPL/SPPT/FPPT/STT/TDC/EDC/P3T/THM 的命名与"AC/DC × 模式"二维表、`fan_id` 语义、SMU 邮箱时序——[pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h)、[cnqf.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c)、[pmc.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmc/pmc.c)
- ACPI‑WMI 映射机制（PNP0C14/_WDG/WMxx/WQxx/WExx/_WED）——[Documentation/wmi/acpi-interface.rst](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/Documentation/wmi/acpi-interface.rst)
- 固件风扇表按 power tier 选表、10 点温度表、`FanTable_Len` 决定量程——[Legion Fan Method 线程](https://lkml.iu.edu/2608.3/12947.html)
- 风扇控制的最小启转钳位与写入生效延时——[tuxedo_io.c](https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c)
- Windows 侧 `PROCTHROTTLEMAX`/`PERFBOOSTMODE`/`Constrained` 档语义——[MS Learn](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-maxperformance)

**待验证假设（必须本机确认）**
1. 同方机型 EC RAM 地址与 Uniwill 家族是否完全同构（0x0741/0x0751/0x0783/0x1804）。
2. PD 风扇表的**最大 duty 具体数值**（"40–50%"目前无一手来源）。
3. EC 是否在 PD 下清 `ENABLE_MANUAL_CTRL`。
4. EC 固件内部回差数值与爬升延迟。
5. 是否存在"非原装适配器 → safe 表"分支（同方 MIFS 命令表里没有对应字段）。
6. 热事件后长期 400 MHz–1.6 GHz 是否对应 SMU 最低 P‑state 锁存、EC 过温锁存、或 OS 侧 `PROCTHROTTLEMAX` 被改。
7. `Insyde H2O` setup 变量中的风扇/适配器相关项（未找到一手资料，谨慎对待网络上的变量名清单）。

**方法学提醒**：以上所有"门控"都应在**同一温度、同一负载、同一 OS 电源方案**下做 A/B 对比；否则 STT/STAPM 的滑动平均会污染结论（`stt_skin_temp` 与 `throttle_residency_*` 的作用见 [pmf.h](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h)）。
