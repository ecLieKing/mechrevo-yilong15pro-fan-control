# 机械革命 翼龙 15 Pro（GM5HG7A）供电—功耗—风扇调度机理

> 机型实测：MECHREVO Yilong15Pro Series **GM5HG7A** / Ryzen 7 8845H / RTX 4070 Laptop / BIOS **N.1.08MRO16**（AMI，2024-08-21）/ 32 GB
> OEM 软件：机械革命电竞控制台 **5.17.51.15**（Uniwill `GCUService.exe` + `GCUBridge.exe` + `UWACPIDriver.sys`）
> 本文只做机制取证与原理说明，不含任何修改动作。所有"实测值"都是只读探针读回的，未写入 EC。

---

## 0. 一句话结论

这台机器的功耗墙和风扇曲线**不是由 Windows、也不是由 BIOS 静态写死的，而是由 EC 固件里的一组"策略表"决定，OEM 软件只是往 EC 的固定寄存器里"上传表 + 选索引"**。索引有三个维度：**电源类型（DC 圆口 / PD Type-C / 电池）× 性能模式（办公/均衡/狂暴/自定义）× 档位（Profile）**。PD 供电时系统被判定成"非满血电源"，于是落到另一套（更保守的）功耗档和另一套风扇表上，同时 OEM 软件的图形界面按"电池态"裁剪功能——这就是"PD 下不让调风扇"的直接来源。

---

## 1. 本机基线（可复核）

| 项目 | 实测值 |
|---|---|
| 主板 / 模具 | MECHREVO GM5HG7A（Uniwill 系，`UWACPIDriver.sys` 由 Uniwill Technology 签名） |
| EC 在 ACPI 中的位置 | `\_SB.PCI0.SBRG.EC0`（`_HID=PNP0C09`，`_CRS` = IO 0x62/0x66）。子对象：`ECXP`（真 EC RAM，0x00–0xFF）、`ECMP`（0x00–0xFF）、**`ECMG`（MMIO `0xFED50000`，4 KB）** |
| 寄存器地址空间的真相 | 本文里说的"EC 地址 0x7xx / 0xFxx"其实落在 **`ECMG` 这块 MMIO 窗口**（`0xFED50000 + offset`），不是 0x62/0x66 的 EC RAM 索引。两者内容一致，但通路不同 |
| EC 访问通道（Windows） | 厂商内核驱动 `\\.\ACPIDriver`（`UWACPIDriver.sys`）提供 EC 读/写、SMAPC 表、端口 IO 的 IOCTL |
| IOCTL | EC 读 `0x9C4060A8`、EC 写 `0x9C4060AC`、SMAPC 表 `0x9C4060C0`（输入 4/8 字节 `{addr,data}`） |
| ACPI 有没有风扇设备 | **没有**。DSDT 里无 `PNP0C0B` 风扇设备、无 `_FST/_FSL/_FPS`；唯一 ThermalZone 是 `\_SB.ECTZ`，**只有 `_CRT`/`_TMP`，没有 `_PSV/_FSL/_AC0/_AL0`** → 无 OS 主动风扇策略 |
| ACPI 有没有厂商控制面 | **有，而且不止一条**（见 §1.1）：PNP0C14 `\_SB.AMW0` + 10 条 GUID（含 `ABBC0F6F` 读 RAM、`ABBC0F72` 事件）；`\_SB.INOU.T1WR` 这条 ACPI 方法写 `ECMG`；`EC0.PLIM` 这条 EC 命令通道（走未 dump 的 SSDT 里的 `\_SB.ALIB`） |
| UCSI | 存在 `ACPI\USBC000`（UCM-UCSI），说明 Type-C 的 PD 协商由 UCSI 固件侧完成，Windows 只拿到"AC 在线"这一层信息 |
| 注册表能力位 | `HKLM\SOFTWARE\OEM\GamingCenter2\ItemSupport`：`RamFan1p5Support=1`、`TurboModeSupport=1`、**`TypeCSupport=0`**、`IsAMDPlatform=1`、`FanSettingsSupport=1` |

> `TypeCSupport=0` 的含义：本机不支持"Type-C 优先供电"（即插着 240W 圆口时永远优先圆口）。代码里 `GetTypeCAdaptorPrioritySupport()` 直接 `return false`，不是读 EC。

### 1.1 ACPI 侧真正的四条通路

DSDT 解析（125 设备 / 368 方法 / 462 字段 / 0 告警）之后，控制面比"只有驱动 IOCTL"复杂：

| 通路 | 形态 | 用途 |
|---|---|---|
| **MMIO 直写** | `\_SB.INOU.T1WR(cmd, val, extra)` → `ECMG`（`0xFED50000`） | 命令表：`0x81→APL1`、`0x82→APL2`、`0x84→APL4`、`0x85→APTC/APTN`、`0x86→NPCF.CTGP`、`0x71→CTWA`、`0x72/0x73→NPCF.DBAC`、`0x2273→NPCF.ATPP`、`0x75→WHMS` |
| **EC 命令通道** | `EC0.PLIM(sub, dword)` → 7 字节 `XX11{7,sub,dword}` → `\_SB.ALIB(0x0C, …)` | 老式 EC 命令，实体在未 dump 的 SSDT |
| **ACPI-WMI** | `\_SB.AMW0`（PNP0C14），`_WDG` 10 条 GUID，方法 `WMBA(3)/WED0/WED1/WED2` | `ABBC0F6F…`（读 EC RAM，社区 hwmon 用它）、`ABBC0F72…`（事件，GM5HG7A 社区项目用它）、`ABBC0F70/71`（method/event） |
| **NVIDIA NPCF** | `\_SB.NPCF.CTGP / DBAC / ATPP / WMEN / ACBT / AMAT…`（实体在未 dump 的 SSDT） | GPU 的 TGP / Dynamic Boost / 目标温度；EC 在 `_Q83/_Q84/_Q85` 里用 `Notify(NPCF, 0xC0/0xC1)` 通知它 |

温度链路：唯一 ThermalZone `\_SB.ECTZ` 的 `_TMP` 直接读 EC 字段 `ECXP.XHPP`（EC RAM byte 62，7 bit），换算 `_TMP = 2732 + 10 × XHPP`（0.1 K）。`_CRT` = 3872 → **114.0 ℃**。

⚠️ 这里还埋了一个**过温闩锁**：`_TMP` 里有

```asl
If (LNotEqual(EC0.THOT, 0)) { Store(0, EC0.THOT); Return (0x0FA0) }   // 400.0 K = 127 ℃
```

也就是 EC 一旦置起 `THOT`，ACPI 会**向 Windows 报一次 127 ℃**（随后清零）。Windows 收到这种读数会立刻施加最严格的 thermal constraint —— 这是一条**独立于风扇曲线**的"突然极卡"来源，见 §7 的 M2b。

---

## 2. 供电链路：两路输入怎么被识别

```
  240W 圆口(5525) ──┐
                    ├─→ 充电/供电选择电路 ─→ 电池充电器 + 系统 VSYS ─→ EC 采样
  100W USB-C PD ────┘                          │
                                               └─→ UCSI 固件 ←→ PD 控制器（协商 20V/5A）
                                                        │
                                              EC 把结果写进两个字段
```

EC 只把结论暴露成两个字节，OEM 软件靠它们判断"我现在吃的是哪种电"：

| ACPI 字段 | EC 地址 | 位宽 | 含义 | 本机实测 |
|---|---|---|---|---|
| **`ADPT`** | `0x49F` bit3 | 4 bit | 适配器功率等级代码 | `0x0A` → `0x0A & 0x78 = 0x08` → **230 W 档** |
| **`PDIN`** | `0x74C` | 4 bit | PD/Type-C 输入状态 | 未取（见 §9 待验证） |
| （厂商私有）Type-C 状态 | `0x7CC` | byte | OEM 软件判 DC 的依据，取 `& 0x36` | `0x92` → `0x92 & 0x36 = 0x12`（=18） |

`ADPT` 的完整码表（从 `GCUService.GetAdapterWattFromEC()` 反编译得到，掩码 `0x78`）：

| 掩码值 | 0 | 8 | 16 | 24 | 32 | 40 | 48 | 56 | 64 |
|---|---|---|---|---|---|---|---|---|---|
| 判定功率 | 330 W | **230 W** | 180 W | 150 W | 120 W | 90 W | 65 W | 40 W | 280 W |

也就是说：**"240W 适配器"在 EC 里就是 230 W 档**；PD 100W 会落到 90 W 档（或 65 W 档，取决于 PD 协商结果）。OEM 软件用这个值参与"机型/SKU 判定"（`GetProject2ExID` 里用 `adapterWatt != 150` 区分 150W 与 240W 两个 SKU 分支）。

### 判定"我是不是满血供电"的真实代码（原文）

`GCUService.PowerModeEvent.RefreshACLineStatus()`：

```csharp
m_TypeCstatus = EcCtrl.GetTypeCsatusFromEC();          // = EC[0x7CC] & 0x36
if (BatteryStatus.PowerLineStatus == Offline)      g_ACLineStatus = 0;
else if (BatteryStatus.PowerLineStatus == Online) {
    if (m_TypeCstatus == 18 || m_TypeCstatus == 36) g_ACLineStatus = 0;   // ← 判成 DC！
    else                                            g_ACLineStatus = 1;
}
```

**关键点：Windows 的"AC 在线"并不等于这台机器认为自己在"满血 AC"。** 只要 EC 报的 `0x7CC & 0x36` 命中 `0x12` 或 `0x24`，整个控制台（以及它下发的所有策略）就切到 DC 分支，哪怕 Windows 显示"已接通电源"。

> 实测冲突点（值得你亲手确认一次）：本机当前 `0x7CC = 0x92` → 命中 `0x12` → 软件判 DC；但 `ADPT` 同时报 230 W 档（圆口在）。二者同时成立的唯一自洽解释是**圆口和 Type-C 同时插着**（本机不支持 Type-C 优先，所以功率来自圆口，但 Type-C 附着状态仍被 EC 记录）。见 §9 的两分钟验证法。

---

## 3. 控制栈：四层，谁在真正管风扇

```
┌─ L4 界面层  GamingCenter3_Cross.UWP（WinUI）
│     只负责显示/开关；能不能点，取决于 GCUService 下发的状态位
├─ L3 服务层  GCUService.exe（.NET，7 MB，可完整反编译）
│     决定：模式、PL 值、上传哪张风扇表、什么时候回滚默认表
├─ L2 驱动层  UWACPIDriver.sys（\\.\ACPIDriver）
│     提供 EC 读写 / SMAPC 表 / 端口 IO 的 IOCTL
└─ L1 固件层  EC（ITE 系）+ BIOS
      EC 内部：策略表（功耗档、风扇表槽位、回差、保护状态机）+ PWM 输出 + tach 反馈
```

**风扇没有 ACPI 设备、没有 ThermalZone**：所以 Windows 的"散热策略"、`powercfg`、第三方 `NBFC` 之类都碰不到它——只有两条路能改风扇：(a) 走 `UWACPIDriver` 往 EC 的表槽里写；(b) 改 BIOS NVRAM 让 EC 上电就用另一套。这也解释了为什么"用 Windows 电源计划调风扇"完全无效。

---

## 4. 功耗分配机制

### 4.1 三个维度的索引

| 维度 | 载体 | 本机取值 |
|---|---|---|
| 电源类型 | EC `0x7CC`（+`ADPT`/`PDIN`） | AC（圆口）/ DC（PD 或电池） |
| 性能模式 | EC `0x751` bit4/bit7；同时写 NVRAM 变量 `PowerMode` | 0=办公 1=均衡 2=狂暴 3=自定义 |
| 档位 Profile | `UserPofiles\Mode{N}_Profile{M}.json` | 每模式 2~5 档 |

模式字节编码（`ECSpec.MyFanCTLByteFlag`）：

| 值 | 含义 |
|---|---|
| `0x00` | Normal（办公/普通） |
| `0x10` | Turbo |
| `0x40` | FanBoost（风扇加速键） |
| `0x80` / `0x81`–`0x85` | User Fan 模式 / 用户固定档 1–5 |
| `0xA0` | User Fan HiMode（自定义曲线） |

### 4.2 三个数字层：EC 默认表、ACPI 表、软件 Profile

**(a) EC 固件自带默认功耗表**（只读实测，单位 W）：

| EC 地址 | 含义 | 实测 |
|---|---|---|
| `0x730–0x733` | 均衡默认 PL1 / PL2 / PL4 / DState | **65 / 65 / 100 / 1** |
| `0x734–0x737` | 办公默认 PL1 / PL2 / PL4 / DState | **35 / 35 / 70 / 1** |
| `0x7A7–0x7AA` | 狂暴默认 PL1 / PL2 / PL4 / DState | **90 / 90 / 100 / 1** |
| `0x738` | tau（0 表示取默认） | `0` → **56 s** |

`tau = 56 s` 是 AMD STAPM 的滑动窗口时间常数——这一点在后面"为什么卡住不回"里是主角之一。

**(b) ACPI 暴露给 OS 的 9 字节表（SMAPC）**

`ACPI` 里叫 SMAPC（`AcpiCtrl` → `IOCTL_GPD_ACPI_SMAPCTABLE`），结构 `SMAPCTABLE_STRUCT`：

```
PL1, PL2, PL4, TccOffset, ConfigurableTGP, DynamicBoost, TargetTemperature, DefaultTGP, DynamicBoostCpuTdp
```

本机开机日志原样取出（事件查看器 → Application，源 `GCUService`）：

```
Buffer Finish ! OutValue: 5a5a646400195773ffbbbbbb
                          └ PL1=90  PL2=90  PL4=100  Tcc=100  CTGP=0  DB=25  TjT=87  DefTGP=115  CTCpuTdp=255
```

对照 `Mode3_Profile1.json`（狂暴）：`PL1 90 / PL2 90 / PL4 100 / DynamicBoost 25 / TargetTemperature 87 / TGP 115` —— **完全一致**。说明这张 ACPI 表就是"当前模式的目标功耗"，EC/BIOS 与 OEM 软件共用同一份数据。

**(c) 软件 Profile（`UserPofiles`）给出的四套目标值**

| 模式 | SPL(PL1) | SPPT(PL2) | FPPT(PL4) | GPU TGP | DynamicBoost | 风扇表 |
|---|---|---|---|---|---|---|
| 办公 Mode2 | 35 | 35 | 70 | 关闭 | 0 | M2Tn（duty 上限 **55%**） |
| 均衡 Mode1 | 65 | 65 | 100 | 115 W | 0 | M1Tn（duty 上限 **95%**） |
| 狂暴 Mode3 | 90 | 90 | 100 | 140 W（+核心 105 MHz / 显存 500 MHz） | 0 | M3Tn（duty 上限 **100%**） |
| 自定义 Mode4 | 65 | 65 | 100 | 115 W | 25 W | M4Tn（duty 上限 95%） |

### 4.3 这些瓦数怎么落到芯片上

- **CPU 侧**：EC 把 PL1/PL2/PL4 写进 `0x783/0x784/0x785`（ACPI 里这三个字段就叫 **`APL1` / `APL2` / `APL4`**，即 "Adapter PL1/2/4"，8 bit，单位 W）。AMD 平台对应 **SPL（≈STAPM）/ SPPT（slow PPT）/ FPPT（fast PPT）**；空值 `0` 表示"不覆盖，用 EC 自己的默认表"。
- **为什么叫 APL**：命名本身就说明 EC 的设计意图是**"按适配器给不同的 PL"**——这正是 PD 模式和 240 W 模式功耗分配不同的硬件级原因。
- **GPU 侧**：NVIDIA TGP 通过 `NVPCF`/NVAPI 设置，Dynamic Boost 通过 `DBEN`(0x7C4.3)/`DBD1`(0x7D0)/`DBD2`(0x7D1)/`DBAP`(0x7D5)/`DBSP`(0x7D6) 这一组 EC 字段与 GPU 固件协作。
- **总预算算术**：240 W 模式下 90(CPU) + 140(GPU) = 230 W，加屏幕/内存/硬盘 ≈ 240 W 顶格，所以 Dynamic Boost 必须让位。
- **PD 100 W 的真实落点（同机型第三方实测，本机待复测）**：整机 < 50 W，其中 **CPU ≈ 17 W、GPU ≈ 25 W**；换 100 W / 120 W 充电头、切独显直连/混合/办公/游戏/狂飙**全部无差异**（[贴吧实测](https://tieba.baidu.com/p/8995648919)）。也就是说 100 W 输入并没有变成 100 W 可用，而是被 EC 压到 50 W 级——**留了整整一半给"充电 + 峰值缓冲 + 安全余量"**。
- 同一口径：**纯电池模式性能约为 PD 模式的 2 倍**，且本机策略是"不向电池借电补峰"（`EC` 明确禁止 micro-cycle 补峰，见附录 B 的 ODM 说明）。
- 所以"PD 下卡"的第一因是**预算本身只有 50 W 级**，不是风扇不转。风扇只是让"这 50 W 怎么用"变得更难看的第二因。

---

## 5. 风扇调度机制

### 5.1 风扇表的物理形态：6 段 × 16 点、双阈值、带回差

EC 里风扇曲线是**连续 6 段、每段 16 字节**的数组（本机实测 0xF00–0xF5F 全部有数据，0xF60 之后与 0xFA0 全为 0）：

| 地址段 | 内容 | 单位 |
|---|---|---|
| `0xF00` | CPU 升温阈值 UpT ×16 | °C |
| `0xF10` | CPU 降温阈值 DownT ×16 | °C |
| `0xF20` | **CPU Duty ×16**（写入值 = 百分比 × 2，0–200） | 0.5 % |
| `0xF30` | GPU 升温阈值 UpT ×16 | °C |
| `0xF40` | GPU 降温阈值 DownT ×16 | °C |
| `0xF50` | **GPU Duty ×16** | 0.5 % |

> 注：同一份 `GCUService` 里存在**两种写表实现**。较老的 `FanTable_Manager2.SetFanTable_F1/2/3` 按"3 张表 × 80 字节"写（0xF00/0xF50/0xFA0，CPU/GPU 共用一条 Duty）；本机实际生效的是 `MyFanManager_RamFan1p5` 的 `SetCpuFanTable / SetGpuFanTable` 两条独立写入，即上表的 6 段形态——**实测数据证实了这一点**（0xF50 里是占空比曲线，不是第二张表的温度阈值）。

关键设计细节（反编译 `SetFanTable_F1/2/3` 得到）：

- **UpT 与 DownT 错位一格写入**：`UpT[i] ← Table[i+1].UpT`，`DownT[i+1] ← Table[i].DownT`，最后一格填 `0xFF` 作哨兵。
- **是否共用 Duty 由 `FanControlRespective` 决定**；本机三张表该值都是 `false`，所以 0xF20 与 0xF50 内容是同一条曲线（相位差一格），表现为"CPU 一热，两个风扇一起拉"。
- **双阈值 = 回差（hysteresis）**：例如均衡表第 1 点 `UpT 48 / DownT 58`，意思是"升到 48 °C 才提速，降回 58 °C 以上才保持"——DownT 普遍高于 UpT，这是**防抖**，代价是降温后"舍不得降速"、升温时"反应迟钝"。

**本机实测（F1 = 当前生效）**：

| 点 | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
|---|---|---|---|---|---|---|---|---|---|---|
| CPU UpT | 48 | 57 | 60 | 64 | 68 | 72 | 75 | 78 | 81 | — |
| CPU DownT | 48 | 58 | 61 | 65 | 69 | 73 | 76 | 79 | 82 | — |
| Duty %（0xF20） | 0 | 30 | 30 | 35 | 45 | 55 | 65 | 75 | 85 | 95 |
| GPU UpT | 53 | 53 | 56 | 59 | 62 | 65 | 68 | 71 | 74 | — |
| GPU DownT | 48 | 48 | 57 | 60 | 63 | 66 | 69 | 72 | 75 | — |
| Duty %（0xF50） | 0 | 0 | 30 | 30 | 35 | 45 | 55 | 65 | 75 | 85 |

### 5.1b 本机实时回读（同一时刻，只读）

> 下表的"地址"都在 `ECMG` MMIO 窗口内（`0xFED50000 + addr`）；`ECXP` 那 256 字节才是 0x62/0x66 口的传统 EC RAM。

| 项目 | 地址 | 实测 | 解读 |
|---|---|---|---|
| CPU 温度 | `0x43E` | `0x3E` = 62 ℃ | — |
| GPU 温度 | `0x44F` | `0x27` = 39 ℃ | — |
| 主风扇 RPM | `0x464–0x465`（大端 16 位） | `0x083F` = **2111 RPM** | 与"62 ℃ / 30–35 % 档"吻合 |
| 副风扇 RPM | `0x46C–0x46D` | `0x07FB` = **2043 RPM** | — |
| PWM 回读 | `0x75B` / `0x75C` | `0x3F` / `0x3F` = 63/200 ≈ **31.5 %** | 风扇确实在低速区 |
| 手动总开关 | `0x741`.bit0 | **1** | 手动通道是开的 |
| 风扇异常位 | `0x741`.bit5 | **0** | 当前没有保护锁存 |
| 风扇支持位 | `0x742`.bit5 | **1** | — |
| Universal Fan Ctrl 支持 | `0x78E`.bit6 | **1** | EC 支持"统一风扇控制" |
| Universal Fan Ctrl 使能 | `0x7C6`.bit2 | **1** | 已使能 |
| **SPLIT_TABLES** | `0x7C5`.bit7 | **0** | **EC 侧没有启用"分表"——AC/DC 两套表是软件换的，不是固件内置的** |
| ProjectID | `0x740` | 25 | 与注册表 `ProjectID=25` 一致 |

### 5.2 AC / DC 是两套表，不是一套

`FanTable_Manager1p5.SetFanTable(fanMode, powerMode)`（本机 `RamFan1p5Support=1`，走的就是这条）：

```csharp
if (_powerMode == 1) { SetCpuFanTable(m_F1CpuFanTable);    ... }   // AC → AC 表
else                 { SetCpuFanTable(m_F1CpuFanTable_DC); ... }   // DC → DC 表
```

即：**同一时刻 EC 里只有一套表在跑，切电源时会整体覆盖**。DC 表（`*_DC`）在首次生成时是 AC 表的拷贝，但此后是**独立演进**的——如果你只在插着 240 W 的时候改过曲线，DC 表就还是出厂那份。

这与本机 `0x7C5.bit7 SPLIT_TABLES = 0` 相互印证：**EC 固件本身不维护 AC/DC 两套曲线**，"两套表"完全是 Windows 侧软件的约定。换句话说，PD 下的风量上限**主要由软件决定**——这对"PD 下能不能调风扇"是决定性的。

### 5.3 三个额外的"旁路"开关

| EC 地址 | 位 | 作用 | 实测 |
|---|---|---|---|
| `0x7A5` | bit7 | `PowerStatus`（高功率标志） | 0 |
| `0x7A5` | bit4 | `OverBoost`（强制超增压） | 0 |
| `0x7A5` | bit2 | `FanQuietMode`（静音模式） | 0 |
| `0x7A5` | bit3 | **`FAN_ABNORMAL` / 风扇安全保护标志** | 0 |
| `0x7A6` | bit0/bit1 | `ApExist` / `OverBoostByDynamicTemp` | 0 / 0 |
| `0x787` | — | `FanSwitchSpeed`（转速变化率，`值/100 | 0x80` 使能） | 0 |
| `0x460` | 0–3 | `FFAN`（强制风扇 nibble） | 未取 |

`FanSwitchSpeed`（默认档 `300`）是**转速爬升速率**——它决定了"温度上去了，风扇多久才跟上"，是主观上"风扇不跟手"的直接参数之一。

### 5.4 保护状态机（这条最重要）

`GCUService` 里有一整套"安全保护"逻辑：

```csharp
m_FanSafetyProtect = GetFanSafetyProtectStatus();      // EC[0x7A5].bit3
if (m_FanSafetyProtect == 1) {
    // 用户曲线作废，强制回滚到 DefaultFanTable_*
    FanTable.SetFanTable("DefaultFanTable_Gaming" / "_Office" / "_Turbo");
} else {
    FanTable.SetFanTable(currentProfile.FAN.TableName);
}
```

还有第二层：`Define.Profile.FAN.SkipSafetyAbnormalProtection`（配置文件里叫 `SkipSafetyAbnormalProtection`，默认 0）——**厂商自己留了一个"跳过异常保护"的开关**，说明这个保护是已知会"粘住"的。

以及第三层 `BALANCED_PROTECT`：EC `0x726` 的 bit4–5 是保护等级、bit6 是"热保护已触发"，软件据此把 PL 从 `PL1/PL2` 换成更低的 `PL1_S2/PL2_S2`（本机 S2 未启用，值为 0）。EC 触发时会发 **WMI 事件 ID 203**，软件收到后重新下发整套策略（`Ph6PG0X_Protect_Event`）。

---

## 6. 为什么 PD 模式下限制这么多（分层解释，含置信度）

| # | 机制 | 证据 | 置信度 |
|---|---|---|---|
| **P1** | **物理预算**：100 W 输入要同时供系统 + 充电，EC 把整机压到 **50 W 级**（同机型实测 CPU≈17 W / GPU≈25 W） | 同机型第三方实测 <https://tieba.baidu.com/p/8995648919>；240 W 侧 90+140=230 W 对照 | **高** |
| **P2** | **EC 有按适配器分档的 PL 表**：字段就叫 `APL1/APL2/APL4`，`ADPT` 4 bit 功率码 | 本机 ACPI 字段表 + EC 实测 | **高** |
| **P3** | **OEM 软件把 PD 判成 DC**：`0x7CC & 0x36 ∈ {0x12,0x24}` → `g_ACLineStatus=0` → 走 DC 分支（DC 风扇表、DC 功耗档、UI 按电池态裁剪） | `RefreshACLineStatus()` 原文 | **高**（判据本身）；**中**（本机当前究竟命中哪一种电源） |
| **P4** | **"满血模式"在 Type-C 下被固件门控**：同方/Uniwill 系 EC 有 `SystemAcType`（cmd 19，1=Type-C，2=圆口），"性能/全速"要求圆口；上游驱动在 `AcType==TYPEC` 时直接 `-EOPNOTSUPP` | Linux `tongfang-mifs-wmi` v9：<https://lore.kernel.org/all/20260206035447.778876-1-qby140326@gmail.com/>（v3：<https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/>） | **中**（同方一手；本机是 Uniwill，且本机 `0x7C5.bit7 SPLIT_TABLES=0`，说明**本机 EC 没有内置 AC/DC 双表**——门控若存在只可能在"模式"这一级，不在"表"这一级） |
| **P5** | **AMD 侧策略表天然是二维的**：`prop[POWER_SOURCE_MAX][POWER_MODE_MAX] → {fppt, sppt, sppt_apu_only, spl, stt_min, stt_skin_temp, fan_id}`，`fan_id == FAN_INDEX_AUTO` 时 `manual=false`（"该组合只有自动风扇"） | 内核 `amd/pmf/pmf.h` <https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h> | **高**（结构）；**中**（本机是否用 APMF 表驱动，需读 SSDT 的 AMD 部分确认） |
| **P6** | **UI 层裁剪**：界面按 `PowerMode` 字段决定能不能点风扇页 | 服务通过 MQTT `Fan/Status` 把 `PowerMode` 推给 UWP；本机 `TypeCSupport=0` 已在注册表 | **中高**（服务侧已证；UWP 那侧未逐行反编译） |

**为什么不是"EC 直接把风扇关小"**：上游补丁显示手动风控命令（`MaxFanSpeedSwitch` / `MaxFanSpeed`）**没有**加电源类型判断，被门控的是"性能模式"这一级。所以更准确的描述是：**PD 下不是风扇被锁死，而是"你被切到了一个不允许自定义的档位组合"**，而那个档位组合自带的曲线本身就更保守。

---

## 7. 为什么"高负载一段时间后卡、而且回不去"

这是七个机制叠加的结果，按可能性排序：

### M0｜PD 的"先给甜头再抽走"（最贴合"一开始还行，一会儿就卡死"）
EC 的 PD 策略不是一开始就 17 W，而是先允许 `FPPT` 短时冲刺（本机 FPPT=100 W 档，狂暴 90/90/100），约 **28–56 s** 后 STAPM 生效，把 CPU 压到 ~17 W、GPU 压到 ~25 W。用户的主观体验正是：**开机/刚开游戏很流畅 → 一分钟后掉到幻灯片 → 再也回不去**（因为只要还在 PD 供电，EC 的预算就是 50 W 级，没有恢复空间）。同机型第三方实测（<50 W、切模式无差异）与这条完全吻合。

### M1｜STAPM 慢窗口 + 温度正反馈（必然发生，置信度高）
`tau = 56 s`（EC `0x738`）。CPU 持续贴 SPL 运行约 1 分钟后，SMU 的滑动平均生效，频率被压到"长期可持续点"。此时如果风扇没能把温度压回阈值以下，**功耗与温度互相锁定**：降频→温度略降但不足以让风扇降档→风扇维持高档但热阻没变→继续贴着温度墙。表现出来就是"卡住了"。恢复要靠温度显著低于阈值，通常是几十秒到几分钟。

### M2｜EC 热保护锁存（最像"回不去"的那个，置信度中高）
`0x726.bit6`（thermal protected）/ `0x7A5.bit3`（FAN_ABNORMAL）/ `0x7C8.bit4`（thermal protect status）三个标志任意一个被 EC 置起，软件就会：
1. 把 PL 降到 `PL1_S2/PL2_S2`（更低一档）；
2. 把风扇表**强制回滚**到 `DefaultFanTable_*`（你的自定义曲线当场作废）；
3. 通过 WMI 事件 203 通知，重下发。

EC 清标志需要温度**低于带回差的下阈值**。如果曲线被换成保守默认表、风量上不去，温度就永远回不到那个下阈值 → **自锁**。这正好对应"卡且无法恢复，只有断电/换电源才恢复"的主观描述。

### M2b｜EC 过温闩锁 → ACPI 向 Windows 报 127 ℃（最"硬"的一条，置信度高）
`\_SB.ECTZ._TMP` 里有 `If (EC0.THOT != 0) { Store(0, THOT); Return 400.0K }`。EC 只要置起 `THOT`，操作系统就会看到一次 **127 ℃** 的合法温度读数。Windows 的 thermal framework 收到这种值会**立刻把处理器拉到最低性能状态并保持到重新评估**，而且这条路径**完全不经过厂商控制台、不经过风扇表**——风扇曲线调得再好也拦不住。若 `THOT` 被周期性置起，表现就是"每隔一阵子突然卡一下再缓一点"，或者干脆一直卡着。

### M3｜换表竞态（置信度中）
切电源时软件要把整套风扇表重写进 EC（每次写 1 字节、每字节 `Thread.Sleep(10)`，单表 ~80 字节，EC 读超时 2000 ms）。如果此时 EC 忙（正在处理 SMI/电池/键盘），写入可能失败或被丢弃，而 `SetFanTableThread` 的重试机制有限（`LastCommand2` 只补一次）。**失败的结果是 EC 里留下的是上一套表**——比如切到 PD 后仍跑着办公表（duty 上限 55%）。

### M4｜PD 下"狂暴模式"可能根本没生效（置信度中）
见 P4：Type-C 供电时"全速"被固件拒绝。用户按了狂暴，UI 显示狂暴，EC 仍在均衡/办公档 → 表现就是"怎么调都没用"。

### M5｜OS 侧叠加（已基本排除）
`powercfg` 当前 `PROCTHROTTLEMAX` 交流/直流都是 `0x64 = 100%`，`PROCTHROTTLEMIN` 交流 80%/直流 5%。**OS 没有限频**，所以问题不在 Windows 电源计划。

---

## 8. 观测台账（只读，不改任何东西）

想自己确认上面哪条在你机器上成立，只需要这四个读数，插拔电源各测一次：

| 读数 | 怎么取 | 看什么 |
|---|---|---|
| `0x7CC` 与 `ADPT` | 上面的只读探针脚本 | 只有圆口 / 只有 PD / 两个都插，三种情况下的取值 → 确定 P3 的判据 |
| `0x783/0x784/0x785`（APL1/2/4） | 同上 | 是否为 0（0 = EC 用自带默认表；非 0 = 软件覆盖） |
| `0x730..0x737`、`0x7A7..0x7AA` | 同上 | EC 默认 PL 是否随电源变化（若变 → 证明 EC 内部有按源分档） |
| `0xF00` 起的 80 字节 | 同上 | 当前跑的是哪张曲线（与 M1T1/M2T1/M3T1 对照） |
| WMI 事件 203 | 事件查看器 / `root\WMI` | 是否在高温后触发 → 直接验证 M2 |

**判据表**：

- 若"只有 PD"时 `0x7CC&0x36 == 0x12` 且 `0x783..0x785 == 0`，而 EC 默认表（`0x730..`）也变了 → 换表在 **EC 固件层**（P2+P4）。
- 若默认表没变、只是软件不再允许写入 → 锁在 **软件层**（P3+P6）。
- 若高温后 `0x726.bit6 == 1` 且风扇表被换回 `DefaultFanTable_*` → 就是 **M2 自锁**。

---

## 9. 还没证实的三件事（诚实标注）

1. **`0x7CC` 的位语义**：只知道"`& 0x36` 命中 `0x12`/`0x24` 就判 DC"。同方系公开资料给出 **bit7 = USB-C 功率优先级（充电优先 / 性能优先）**（本机 `0x92` → bit7=1），但 bit1/bit2/bit4/bit5 的确切含义未定。ACPI 里另有 `PDIN`（`0x74C`，4 bit）更像"PD 输入状态"，软件却没读它。需要三种插法各读一次才能定。
2. **本机当前到底是圆口还是 PD**：`0x7CC` 说"命中 DC 判据"，`ADPT` 说"230 W 档"，二者同时成立最可能是两路都插着。
3. **EC 是否在 PD 下真的换了内置策略表**：`0x730..0x737` / `0x7A7..0x7AA` 是"当前值"，需要在两种供电下各读一次才能证明"EC 自己也分档"（而不只是软件在切）。
4. **PD 实际协商到的 PDO**：20 V/3 A（60 W）还是 20 V/5 A（100 W）？公开资料没有本机仪器数据；同门兄弟机 PD 关机充电只到 69 W，不能直接外推。
5. **PD 下的 RPM / 温度曲线**：公开数据里完全没有。只有圆口满载 58 dB 的实测。要判断"风扇被锁死"还是"随温度自然降低"，必须本机同时采 RPM 与温度。

---

## 附录 A：速查表

### A.1 EC 寄存器（本机实测）

| 地址 | 名称 | 含义 | 实测 |
|---|---|---|---|
| `0x460` | `FFAN` | 强制风扇 nibble | — |
| `0x49F` | `ADPT` bit3..6 | 适配器功率码 | `0x0A` → 230 W |
| `0x74C` | `PDIN` | PD 输入状态 | — |
| `0x751` | 风扇模式 | 0/0x10/0x40/0x80/0xA0/0x81-85 | `0x00` Normal |
| `0x726` | 保护 | bit4-5 等级 / bit6 热保护 | — |
| `0x730–0x733` | 均衡默认 | PL1/PL2/PL4/DState | 65/65/100/1 |
| `0x734–0x737` | 办公默认 | 同上 | 35/35/70/1 |
| `0x738` | tau | 0→56 s | 0 |
| `0x783` | **`APL1`** | CPU PL1/SPL 覆盖 | 0 |
| `0x784` | **`APL2`** | CPU PL2/SPPT 覆盖 | 0 |
| `0x785` | **`APL4`** | CPU PL4/FPPT 覆盖 | 0 |
| `0x786` | `APTC`/`APTN` | Tcc 偏移值 + 使能位 | 0 |
| `0x787` | FanSwitchSpeed | 爬升速率 | 0 |
| `0x788` | `CTWA` | CPU Tjmax/CTWA | — |
| `0x7A5` | 状态 | bit7 功率 / bit4 超增压 / bit2 静音 / **bit3 风扇异常** | 0 |
| `0x7A7–0x7AA` | 狂暴默认 | PL1/PL2/PL4/DState | 90/90/100/1 |
| `0x7C4` | `DBEN`/`DBST` | 动态加速 使能/状态 | — |
| `0x7C6` | `WMS0` | Whisper 状态 2 bit | 4 (`0x04`) |
| `0x7C7` | `LCSE`/`OCPL` | 液冷/OC 等级 | — |
| `0x7C8` | 保护 | bit4 热保护 / bit5 液冷风扇表 | `0x40` |
| `0x7CC` | Type-C 状态 | OEM 判 DC 依据 | `0x92` |
| `0x7D0/0x7D1` | `DBD1`/`DBD2` | 动态加速参数 | — |
| `0x7D4–0x7D7` | `CPUA`/`DBAP`/`DBSP`/`CGCT` | 动态加速参数 | — |
| `0x43E` | CPU 温度 | 8 bit | 62 ℃ |
| `0x44F` | GPU 温度 | 8 bit | 39 ℃ |
| `0x464/0x465` | 主风扇 RPM | 16 bit 大端 | 2111 |
| `0x46C/0x46D` | 副风扇 RPM | 16 bit 大端 | 2043 |
| `0x740` | ProjectID | 8 bit | 25 |
| `0x741` | bit0 手动总开关 / bit5 FAN_ABNORMAL | 8 bit | `0x81`（手动开、无异常） |
| `0x742` | bit4 涡轮支持 / bit5 风扇支持 | 8 bit | `0x22` |
| `0x75B/0x75C` | PWM 回读（0–200） | 8 bit | 63 / 63 |
| `0x78E` | bit6 UNIVERSAL_FAN_CTRL | 8 bit | `0xEC`（支持） |
| `0x7C5` | **bit7 SPLIT_TABLES** | 8 bit | **0**（EC 未启用分表） |
| `0x7C6` | **bit2 ENABLE_UNIVERSAL_FAN_CTRL** | 8 bit | **1**（已使能） |
| `0xF00` | CPU UpT ×16 | 16×8 bit | 见 §5.1 |
| `0xF10` | CPU DownT ×16 | 16×8 bit | 同上 |
| `0xF20` | CPU Duty ×16（×2） | 16×8 bit | 同上 |
| `0xF30` | GPU UpT ×16 | 16×8 bit | 同上 |
| `0xF40` | GPU DownT ×16 | 16×8 bit | 同上 |
| `0xF50` | GPU Duty ×16（×2） | 16×8 bit | 同上 |
| `0xF60` 起 / `0xFA0` | 备用表区 | — | 全 0 |

### A.2 产物清单（本次取证生成）

| 路径 | 内容 |
|---|---|
| `tools/acpi/tables/DSDT.bin` / `SSDT.bin` | 固件原始 ACPI 表（本机产物，不纳入公开仓库） |
| `tools/acpi/dsdt_namespace.txt` / `ssdt_namespace.txt` | DSDT/SSDT 命名空间解析（本机产物，不纳入公开仓库） |
| `tools/acpi/ec_fields.txt` / `acpi_report.txt` | EC 字段表与线索报告（本机产物，不纳入公开仓库） |
| `tools/acpi/aml_ns.py` / `aml_report.py` / `dump-acpi.ps1` | 自写 AML 命名空间解析器 + 线索分析 + ACPI dump 脚本 |
| `decompile/GCUService/GCUService.decompiled.cs` | 控制台服务反编译（本机研究产物，不纳入公开仓库） |
| `tools/read-ec.ps1` | 只读 EC/MMIO 探针（走 `\\.\ACPIDriver`，无写入分支） |
| `docs/tongfang-ec-ppt-fan-mechanism.md` | 上游/同方系一手资料汇编（含内核补丁、APMF 结构、Tuxedo 驱动） |
| `docs/mechrevo-yll15pro-dual-power-evidence.md` | 本机型规格/实测证据摘要（适配器、PD/圆口功耗、横向对比） |
| `research/tongfang_fan_power_survey.md` | 公开实现盘点（NBFC / nbfc-linux / uniwill-laptop / MIFS / 寄存器表） |

---

## 附录 B：外部一手资料

### B.0 硬件规格与实测对照

| 项目 | 事实 | 来源 |
|---|---|---|
| 240 W 适配器 | 型号 **G2A240-20V12A-SiC**，输出 **20.0 V / 12.0 A = 240 W**，DC 头 **5.5×2.5 mm**，整机重量 612 g，出品商 **智通智能技术（苏州）**（同方系） | [充电头网拆测](https://www.chongdiantou.com/archives/400230.html) / [苏宁参数页](https://www.suning.com/itemcanshu/0000000000/000000012435813759.html) |
| PD 支持 | 官方口径只写 **100 W PD**；**没有** 28 V / PD3.1 EPR 的证据 | [厂商稿](https://m.sohu.com/a/758033657_115088/) / [快科技](https://m.mydrivers.com/newsview/989994.html) |
| 圆口满载（4060 版，狂暴+独显直连） | FPU 峰值 100 W → 稳 **70 W**；FurMark **140 W**；双烤 **50–55 W + 115–120 W ≈ 170 W+**；插座 >215 W；近机位 **58 dB**；双烤 CPU 87 ℃ / GPU 82 ℃ | [什么值得买实测](https://post.smzdm.com/p/a6pg3e5e/) |
| PD 实测（同机型） | 整机 **<50 W**；CPU **17 W**；GPU **25 W**；切任何模式**无差异**；纯电池约为其 2 倍 | [贴吧实测](https://tieba.baidu.com/p/8995648919) |
| 同代同方兄弟机 | 耀世 15 Pro（13700HX+4060）PD 100 W 只能 40+40 W；耀世 16 Pro PD 关机充电 69 W / 圆口双烤 210 W | [Chiphell](https://www.chiphell.com/thread-2759525-1-111.html) / [充电头网](https://browser.qq.com/mobile/news?doc_id=521676c2d4984052) |
| 板号注意 | 同机型存在 **GM5HG7A** 与 **GM5HG0A** 两个板号，比较功耗/风扇前先对齐板号与 BIOS | [linux-hardware](http://linux-hardware.org/?probe=ad455330b3&log=dmidecode) |

### B.1 ODM 对"PD 为什么必须限功"的官方说法（XMG，同方系同代产品线）

1. "laptops will generally have to throttle at least one component in the system."
2. "Since the CPU plays the more important role… a laptop powered by a 90-watt USB-C charger may be able to max out the CPU at up to 60 watts, but slows down the graphics card to just 10 watts."
3. EC 只能粗调："cutting power supply in half (reducing by 50%) as the first step and then cutting it again for each step of throttling."
4. 明确**不用电池补峰**："Using the battery as power peak buffer is not a solution… Micro-cycles… should always be avoided."
5. 解释"切模式没用"：新增供电场景需要 "disproportionately high development and validation effort"。

来源：<https://help.xmg.gg/hc/en-gb/articles/17841505884445-What-performance-limitations-may-I-have-to-take-into-account-when-using-USB-C-chargers>

### B.2 技术一手资料

**同方 MIFS WMI 接口（上游驱动 v9，控制面在这里）**
- 控制 GUID `B60BFB48-3E5B-49E4-A0E9-8CFFE1B3434B`（方法 1；Get 用 `0xFA`、Set 用 `0xFB`）；事件 GUID `46C93E13-EE9B-4262-8488-563BCA757FEF`
- 命令号：`8` SystemPerMode(0/1/2/3)、`9` GPUMode、`13` 三风扇转速、`19` **SystemAcType**（1=Type-C、2=圆口）、`20` MaxFanSpeedSwitch、`21` MaxFanSpeed、`22` CPUThermometer
- 门控事实：`SystemAcType==1` 时"性能/全速"直接 `-EOPNOTSUPP`；**而 `20`/`21`（手动风扇）本身没有 AC 类型判断**
- 来源：<https://lore.kernel.org/all/20260206035447.778876-1-qby140326@gmail.com/>

**同方/Uniwill EC 的关键策略位（社区互证，本机部分已实测）**
- `0x741` bit0 = 手动通道总开关；bit5 = FAN_ABNORMAL
- `0x751` = bit[2:0] 档位 / bit4 turbo / bit5 high / **bit6 boost** / bit7 user
- `0x78E` bit6 = UNIVERSAL_FAN_CTRL 支持；`0x7C6` bit2 = 使能；`0x7C5` bit7 = SPLIT_TABLES
- `0x1804` / `0x1809` = 直写 PWM（只能走 WMI 邮箱，部分机型不稳）
- EC 有自主权：软件写 `0` 时 EC 会自己把转速抬到约 30 % 并维持约 3 分钟
- 来源：TUXEDO 驱动 <https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c>、主线 `uniwill-laptop` <https://docs.kernel.org/admin-guide/laptops/uniwill-laptop.html>

**唯一公开的 GM5HG7A 专用实现**：`Duskriver/gm5hg7a-control-center`（BIOS 白名单 N.1.09MRO19 / EC 1.15 / DSDT SHA256 校验；模式读 `0x751 & 0x90`；写只改 `0xb0` 保留 `0x40`）。可作为后续验证的参照，但它同样没有 PD 下的 RPM 实测。

**工具链现状**：`WinRing0` 已被 Defender 判为 `HackTool:Win32/Winring0`（CVE-2020-14979），LibreHardwareMonitor / OpenRGB 等已迁到 `PawnIO`；`inpout32` 需签名驱动；RWEverything 在 Win11 上有不可用报告。本机走的是厂商自己的 `\\.\ACPIDriver`，不依赖上述任何一个。

- 同方 `tongfang-mifs-wmi` 补丁（`SystemAcType`、`SystemPerMode` 会影响 EC 管理的 PL1/PL2 与风扇曲线、Full-speed 需 DC）：<https://lore.kernel.org/all/20260125071501.12616-1-qby140326@gmail.com/>
- AMD APMF 策略表结构 `prop[POWER_SOURCE_MAX][POWER_MODE_MAX]`、`FAN_INDEX_AUTO`：<https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/pmf.h>
- AMD APMF CNQF（`SET_SPL = Sustained Power Limit`）：<https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/plain/drivers/platform/x86/amd/pmf/cnqf.c>
- Uniwill 族 EC 寄存器表（0x751 模式、0x783-0x785 TDP、0x1804 手动 duty、25% 最小转速钳位）：<https://gitlab.com/tuxedocomputers/development/packages/tuxedo-drivers/-/raw/main/src/tuxedo_io/tuxedo_io.c>
- 内核文档：Uniwill 笔记本 EC 区分 USB-C 供电：<https://docs.kernel.org/admin-guide/laptops/uniwill-laptop.html>
- 联想 Legion 风扇方法线程（"按 power tier 选不同 Fan Table，10 点温度表"）：<https://lkml.iu.edu/2608.3/12947.html>
