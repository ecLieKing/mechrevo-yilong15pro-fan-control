# 机械革命 / 同方（Tongfang / Uniwill）模具 风扇与功耗控制：公开实现与已知接口盘点

> 定位：机理研究旁证。只记录「公开代码/文档里存在什么、怎么访问、写到哪个地址」，不提供任何针对具体机型的修复或操作步骤。
> 检索时间：2026-11-30（Asia/Shanghai）。所有条目附 URL；确实没有检索到的，明确写「未检索到」。

## 0. 关键结论（先看这五条）

1. **NBFC 系没有 GM5HG7A / 翼龙（Yilong）配置**：上游 NBFC 的 `Configs/` 共 210 个 XML，无 MECHREVO / Tongfang / GM5HG7A / Yilong 条目；nbfc-linux 的 `share/nbfc/configs` 里只有 `MECHREVO Jiaolong Series GK5NR0O` 和 `Tongfang_X6RP57TW_AIstone` 两个同方系配置（另有 Xiaomi Mi Book，ODM 未核验）。
2. **同方 EC 的寄存器窗口在公开代码里高度一致**：`0x07xx` 是设置窗口、`0x04xx` 是实时回读窗口、`0x0F00–0x0F5F` 是 4 段×16 字节风扇曲线表、`0x1804/0x1809` 是「只能经 WMI 邮箱」的直写 PWM。主线上游 `uniwill-laptop` 驱动与 TUXEDO 出树驱动给出的是同一套地址。
3. **访问通道有三条**：ACPI EC 标准端口 `0x66`(EC_SC)/`0x62`(EC_DATA)（NBFC/ec_sys 路线）；ACPI 方法 `ECRR`/`ECRW`（`INOU0000` 设备，主线 `uniwill-laptop`、TUXEDO、HydroControl 路线）；厂商 WMI（`ABBC0F6F…` 读 EC RAM；`B60BFB48…` MIFS 控制接口）。
4. **PD 限制在固件接口层就能看到**：同方 MIFS 驱动的 v9 补丁明确写着「Performance / Full-Speed 档需要 DC 供电，USB-C/PD 下不支持」，实现上读 `SystemAcType`（命令 19）等于 1（Type-C）就直接返回 `-EOPNOTSUPP`。这解释了「PD 下档位/风扇策略被锁」这一类现象的上游机理。
5. **「PD 下直写 EC 寄存器能不能把转速拉上去」没有公开实测**：未检索到 GM5HG7A 在 PD 下的 EC 直写对照实验；能查到的是 EC 的自主性证据（写 0 转速会被 EC 自行抬到 30% 维持 3 分钟、`0x1804/0x1809` 在部分机型不稳、风扇异常位 `0x0741.bit5`），以及唯一一个 GM5HG7A 开源项目自己承认「切档期间插拔电源」未做验证。

---

## A. 工具 / 项目清单表

| 名称 | 平台 | 支持机型（公开声明） | 接口 | 关键寄存器或方法 | 链接 |
|---|---|---|---|---|---|
| NoteBook FanControl (NBFC) | Windows（含 Linux 移植前身） | 210 个 XML 配置；**无** MECHREVO/Tongfang/GM5HG7A/Yilong | 自实现 ACPI EC 协议：`CommandPort=0x66`、`DataPort=0x62`，命令 `Read=0x80 / Write=0x81 / Burst=0x82,0x83 / Query=0x84`；Windows 侧经 `HardwareMonitor`→`WriteIoPort/ReadIoPort`（随仓库带 `WinRing0.sys`/`WinRing0x64.sys`） | 配置里的 `ReadRegister/WriteRegister` 是 EC RAM 地址；Windows EC 访问见 `StagWare.Hardware.LPC/EmbeddedControllerBase.cs`、`StagWare.Plugins.ECWindows/ECWindows.cs` | [repo](https://github.com/hirschmann/nbfc) · [Configs](https://github.com/hirschmann/nbfc/tree/master/Configs) · [EC 探测 wiki](https://github.com/hirschmann/nbfc/wiki/Probe-the-EC's-registers) |
| nbfc-linux | Linux | 312+ JSON 配置；MECHREVO GK5NR0O、Tongfang X6RP57TW_AIstone | `EmbeddedControllerType` ∈ `ec_sys`（debugfs）/`acpi_ec`（MusiKid 模块）/`dev_port`；另有 `acpi_call` 支持 ACPI 方法 | 见 B 节 NBFC 两例 | [repo](https://github.com/nbfc-linux/nbfc-linux) · [configs](https://github.com/nbfc-linux/nbfc-linux/tree/main/share/nbfc/configs) · [配置检索](https://nbfc-linux.github.io/configs/) · [acpi_ec](https://github.com/MusiKid/acpi_ec) |
| 主线 `uniwill-laptop`（`drivers/platform/x86/uniwill/`） | Linux 主线 | DMI 表：AiStone X4SP4NAL、MACHENIKE L16P、Schenker/XMG LAPQC71A/B、TUXEDO 多款、PCSpecialist、Intel NUC x15、Avell A60 MUV；**无 MECHREVO/GM5HG7A** | ACPI `ECRR`（读）/`ECRW`（写）于 `INOU0000`；regmap 16bit 地址/8bit 值；每次访问后 sleep 6 ms | 见 B 节 | [uniwill-acpi.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/drivers/platform/x86/uniwill/uniwill-acpi.c) · [uniwill-wmi.c](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/drivers/platform/x86/uniwill/uniwill-wmi.c) |
| tuxedo-drivers（`uniwill_keyboard.h`） | Linux 出树驱动 | TUXEDO / Uniwill 同方系多款 | 同一 `ECRR/ECRW`（经 `uniwill_wmi` 接口层）；`acpi_call` 亦可 | 风扇曲线/全速位/直写 PWM 的完整序列，见 B 节 | [repo](https://github.com/tuxedocomputers/tuxedo-drivers) · [uniwill_keyboard.h](https://github.com/tuxedocomputers/tuxedo-drivers/blob/master/src/uniwill_keyboard.h) |
| `tongfang-mifs-wmi`（主线评审中，v9） | Linux（待合并） | Mechrevo / XMG / Eluktronics 等采用 MIFS 的同方机型 | WMI：控制 `B60BFB48-3E5B-49E4-A0E9-8CFFE1B3434B`（`MiInterface` 方法 1，输入 32B/输出 30B，操作码 Get `0xFA`/Set `0xFB`）；事件 `46C93E13-EE9B-4262-8488-563BCA757FEF` | 命令 ID：8 SystemPerMode(0/1/2/3)、9 GPUMode、13 三风扇转速、19 SystemAcType(1=Type-C,2=DC)、20 MaxFanSpeedSwitch、21 MaxFanSpeed、22 CPUThermometer；hwmon fan1..3 + platform_profile + `fan_boost` | [lore v9 补丁](https://lore.kernel.org/all/20260206035447.778876-1-qby140326@gmail.com/) |
| GM5HG7A Control Center（`Duskriver`） | Linux | **MECHREVO GM5HG7A / Yilong15Pro Series**，BIOS `N.1.09MRO19`、EC `1.15` | 自写内核模块 `gm5hg7a_backend` + debugfs（`snapshot`/`fan_table`/`command`/`mode_status`）；WMI 事件 `ABBC0F72-8EA1-11D1-00A0-C90629100000`（仅 B0 模式键）；系统档位经 power-profiles-daemon D-Bus | 风扇：`0x0741/0x0751/0x07c5/0x07c6/0x078e`、表 `0x0F00`、`0x0F20/0x0F50`；模式：`0x0751 & 0x90`；充电：`0x0740/0x0742/0x074c/0x06e6/0x07c3/0x07c4/0x07b9/0x087f` | [repo](https://github.com/Duskriver/gm5hg7a-control-center) · [PROTOCOL.txt](https://github.com/Duskriver/gm5hg7a-control-center/blob/main/%E7%A1%AC%E4%BB%B6%E7%BB%9F%E4%B8%80%E5%90%8E%E5%8F%B0/kernel/PROTOCOL.txt) |
| `uniwill-ec-hwmon` | Linux（DKMS/AUR） | Avell A62 LIV（Tongfang/Uniwill），声称通用 | 只读 WMI：`ABBC0F6F-8EA1-11D1-00A0-C90629100000` 方法 4（`AcpiTest_MULong`）读 EC RAM；绑定未被占用的 GUID | temp `0x043E/0x044F`、fan `0x0464/0x046C`（大端）、pwm 读 `0x075B/0x075C` | [repo](https://github.com/renanbs/uniwill-ec-hwmon) |
| `tongfang-gm7mg7p-re`（ElDavoo） | 逆向工程（Linux/Windows 工件） | PCSpecialist 版 TongFang GM7MG7P（Uniwill GM5MG7Y），ITE 8051 EC `V14.6` | 厂商 `GCUService.exe` + BIOS + EC 固件全栈逆向；`ECRR/ECRW` 与 EC 直读工具 | `0x07B9` 限充、`0x0742`、`0x07C3`、`0x087F`；`0x04xx` 为只读回读窗口、`0x07xx` 为设置窗口 | [repo](https://github.com/ElDavoo/tongfang-gm7mg7p-re) · [related-projects](https://github.com/ElDavoo/tongfang-gm7mg7p-re/blob/main/docs/related-projects.md) |
| HydroControl | Linux | Eluktronics HYDROC-16 G1（i9-14900HX/RTX4090，较新 Uniwill EC） | 改版 `uniwill-laptop` + `acpi_call` → `ECRR`/`ECRW` | 报告：经 `ECRR` 连续读 `0x0464/0x046C` 风扇转速会让风扇停转（需 6 ms 节流）；`0x0741.bit0` 为 TDP 锁之上的总开关 | [repo](https://github.com/Gumwars/HydroControl) |
| mech-forza-control | Linux/Windows（Python） | MECHREVO 无界 14XA（Forza 14X，8845HS） | `/proc/acpi/call`（ACPI 方法）+ Windows 侧；EC 窗口基址 `0xFED50000` | `0x0522` 充电目标电压、`0x030E` 电池基准电压、`0x0770/0x077E/0x077F`；`docs/ec-register-map.md`、`src/registers.py` | [repo](https://github.com/minortex/mech-forza-control) |
| `Wer-Wolf/uniwill-laptop` | Linux 出树 | 同方/Uniwill 多款（上游补丁来源） | `ECRR/ECRW` | 主线驱动的社区前置版本；issue #7 记录限充仅在 Intel Project 板验证 | [repo](https://github.com/Wer-Wolf/uniwill-laptop) |
| `Mechrevo-Fan-Control`（z0brk，Go） | Windows | 机械革命 无界 14/16 | 依赖 **WinIO**（`WINIOSetup.exe`）端口 I/O；CLI `--turbo/--stop/--left/--right` | 未公开具体 EC 地址（封装在 WinIO 端口读写里） | [repo](https://github.com/z0brk/Mechrevo-Fan-Control) |
| `mechrevo-wujie14-kmod`（xuwd1） | Linux 内核模块 | 机械革命 无界 14 | 内核模块提供 powermode + 键盘背光 | 具体寄存器未逐文件核验 | [repo](https://github.com/xuwd1/mechrevo-wujie14-kmod) |
| `tongfang-fan-controller`（methyl，Rust） | Linux | Schenker VIA 15 Pro / Mechrevo Code 01 / TUXEDO Pulse（PF5NU1G） | 直接读写 EC（读 RPM、写占空比） | 未逐文件核验（README 仅描述用法） | [repo](https://github.com/methyl/tongfang-fan-controller) |
| `fan-control`（vindeckyy） | Linux | Clevo/Tongfang | 守护进程 + Web 面板 | 未逐文件核验 | [repo](https://github.com/vindeckyy/fan-control) |
| `tongfang-uniwill-dkms`（arbitrary-string） | Linux DKMS | Uniwill/TongFang（tuxedo-drivers 独立分支） | WMI（`uniwill_wmi`）→ EC | 未逐文件核验 | [repo](https://github.com/arbitrary-string/tongfang-uniwill-dkms) |
| `tongfang-kbd-backlight` | macOS | 同方/机械革命 | ACPI EC kext + SwiftUI；寄存器调试 | RGB 相关 EC 寄存器（`0x0749–0x074B` 一族） | [repo](https://github.com/wangyuesa666-web/tongfang-kbd-backlight) |
| `mechrevo-charge-limit`（Leo-stro） | Windows | 机械革命/同方（Uniwill） | 写固件持久生效的充电上限（无后台/无管理员） | 限充寄存器族（`0x07B9/0x087F/0x07C3`） | [repo](https://github.com/Leo-stro/mechrevo-charge-limit) |
| `TongfangEnhancer`（kirainmoe） | macOS kext | 同方机型 | 热键 + 风扇控制 | 未逐文件核验 | [repo](https://github.com/kirainmoe/TongfangEnhancer) |
| `TongFangFanSwitcher`（trup40，C#） | Windows | Tongfang | Normal/Turbo 两档风扇模式切换 | 未逐文件核验 | [repo](https://github.com/trup40/TongFangFanSwitcher) |
| `tongfang-ec-turbo-fan-toggle` | Windows（PowerShell+WMI） | Monster/Tongfang | 不经 Control Center，一键 Turbo Fan | 未逐文件核验 | [repo](https://github.com/muguruyar/tongfang-ec-turbo-fan-toggle) |
| `gk5nr0v-fan-control`（Juanpase27） | Linux | EVOO EG-LP7 / TongFang GK5NR0V | EC 寄存器逆向 + nbfc-linux 配置（WIP） | 未逐文件核验 | [repo](https://github.com/Juanpase27/gk5nr0v-fan-control) |
| `MEV蛟龙控制台`（.NET 8 WPF） | Windows | 机械革命 蛟龙 | 厂商 WMI/EC 封装（社区重实现） | 未逐文件核验 | [gitcode 镜像](https://gitcode.com/duzhaoming/MEV-Jiaolong-Control-Center) |
| RWEverything | Windows | 通用 | 自带内核驱动做 PCI/EC/MMIO 读写 | 直接访问 EC 端口/内存窗口 | [官网](http://rweverything.com/) · [Win11 不可用报告](https://github.com/BeardOverflow/msi-ec/issues/188) |
| WinRing0 / WinRing0x64 | Windows | 通用 | 端口 I/O + MSR + PCI | 被 Defender 判为 `HackTool:Win32/Winring0`/`VulnerableDriver` | [微软支持页](https://support.microsoft.com/sl-si/windows/security/threat-malware-protection/microsoft-defender-antivirus-alert-vulnerabledriver-winnt-winring0) · [CVE-2020-14979](https://nvd.nist.gov/vuln/detail/CVE-2020-14979) · [IT之家报道](https://www.ithome.com/0/837/797.htm) |
| PawnIO | Windows | 通用（WinRing0 替代） | 签名内核驱动 + 模块化「功能模块」 | LHM 已提交替换 PR | [PawnIO](https://github.com/namazso/PawnIO) · [Modules](https://github.com/namazso/PawnIO.Modules) · [LHM PR #1857](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/pull/1857) · [OpenRGB MR !2833](https://gitlab.com/CalcProgrammer1/OpenRGB/-/merge_requests/2833) |
| inpout32 / inpoutx64 | Windows | 通用 | 用户态 `inpout32.dll` + 内核驱动做端口读写 | 需驱动签名/测试签名；社区常与 WinIO 并列 | [LHM 内置 InpOut](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) · [驱动签名讨论](https://www.shuzhiduo.com/A/kjdw6klw5N/) |
| WinIO | Windows | 通用 | 端口 I/O 驱动 | 机械革命第三方风扇工具的实际依赖 | [z0brk/Mechrevo-Fan-Control](https://github.com/z0brk/Mechrevo-Fan-Control) |
| LibreHardwareMonitor | Windows | 通用 PC；笔电风扇依赖厂商 EC 实现 | 传感器库 + 内置 InpOut/PawnIO 通道 | 有「EC 传感器」框架（PR #648 与 Linux HWMON 对齐）；是否覆盖同方 EC 未检索到证据 | [repo](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) · [PR #648](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/pull/648) |

> 说明：标注「未逐文件核验」的仓库，只依据其公开描述与检索摘要登记，未核对具体寄存器写入值。

---

## B. EC 寄存器级线索汇总

### B.1 访问方式（先确定「怎么读写」，再谈地址）

| 通道 | 说明 | 证据 |
|---|---|---|
| ACPI EC 端口 | `EC_SC=0x66`、`EC_DATA=0x62`；命令 `0x80` 读、`0x81` 写、`0x82/0x83` burst、`0x84` query；状态位 OBF/IBF/CMD/BURST/SCI_EVT/SMI_EVT | NBFC `EmbeddedControllerBase.cs`（[repo](https://github.com/hirschmann/nbfc)）；Linux 侧 `ec_sys` 暴露 `/sys/kernel/debug/ec/ec0/io`（[debugfs-ec ABI](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/Documentation/ABI/testing/debugfs-ec)） |
| ACPI 方法 `ECRR`/`ECRW` | 对 `INOU0000` 设备 `acpi_evaluate_object(handle,"ECRW",[addr,val])` / `acpi_evaluate_integer(handle,"ECRR",[addr])`；每次访问后 `usleep_range(6000,12000)` | 主线 `uniwill-acpi.c`（[链接](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/drivers/platform/x86/uniwill/uniwill-acpi.c)）；TUXEDO `uniwill_keyboard.h` |
| WMI `ABBC0F6F-8EA1-11D1-00A0-C90629100000` 方法 4 | `AcpiTest_MULong`：读 EC RAM（只读驱动用它拿转速/温度） | [uniwill-ec-hwmon README](https://github.com/renanbs/uniwill-ec-hwmon) |
| WMI `B60BFB48-3E5B-49E4-A0E9-8CFFE1B3434B`（MIFS） | `MiInterface` 方法 1；32B 输入/30B 输出；byte1 操作码 `0xFA` Get / `0xFB` Set，byte3 命令 ID | [tongfang-mifs-wmi v9](https://lore.kernel.org/all/20260206035447.778876-1-qby140326@gmail.com/) |
| WMI `ABBC0F72-8EA1-11D1-00A0-C90629100000` | 通用 ACPI Notify 事件 GUID；GM5HG7A 用它接机身模式键（`0xB0`），并明确「D2 通知不当命令」 | GM5HG7A [PROTOCOL.txt](https://github.com/Duskriver/gm5hg7a-control-center/blob/main/%E7%A1%AC%E4%BB%B6%E7%BB%9F%E4%B8%80%E5%90%8E%E5%8F%B0/kernel/PROTOCOL.txt) |
| EC RAM 直映射窗口 | 无 `INOU0000` 时，`/proc/acpi/call` 走 ACPI 方法；某 AMD 板 EC 窗口基址 `0xFED50000`（GM7MG7P 为 `0xFE410000`） | [mech-forza-control](https://github.com/minortex/mech-forza-control)、[ElDavoo related-projects](https://github.com/ElDavoo/tongfang-gm7mg7p-re/blob/main/docs/related-projects.md) |

### B.2 寄存器表

| 地址 | 含义 | 证据 | 置信度 |
|---|---|---|---|
| `0x043E` | CPU 温度（°C） | 主线 `uniwill-acpi.c`；uniwill-ec-hwmon | 高 |
| `0x044F` | GPU 温度（°C） | 同上 | 高 |
| `0x0456` | System ID，bit7=`HAS_GPU` | 主线 `uniwill-acpi.c` | 高 |
| `0x0464/0x0465` | 主风扇转速 RPM（16bit 大端） | 主线 + hwmon 驱动 | 高 |
| `0x046C/0x046D` | 第二风扇转速 RPM（16bit 大端） | 同上 | 高 |
| `0x0400–0x0439` | 电池块（功率单位/设计容量/满容量/电压/状态/电流/剩余/电压） | 主线 `uniwill-acpi.c` | 高 |
| `0x0740` | 项目/机型 ID（`PROJECT_ID_*`；GM5HG7A 协议原文记作 `19`，未标注进制） | 主线 + GM5HG7A PROTOCOL | 高（含义）/中（具体机型值） |
| `0x0741` | bit0 `ENABLE_MANUAL_CTRL`（TDP/风扇手动总开关）；bit2 被固件自刷；bit3 ITE 键盘 reactive；bit5 `FAN_ABNORMAL` | 主线；TUXEDO（写 `0x01` 进入、`0x00` 退出）；HydroControl（「TDP 锁之上的总开关」） | 高 |
| `0x0742` | bit4 `FAN_TURBO_SUPPORTED`、bit5 `FAN_SUPPORT`；GM5HG7A 记录 bit2 为充电「gate」 | 主线；GM5HG7A | 高/中 |
| `0x0743` | `CTGP_DB_CTRL`：bit0 总开、bit1 DB、bit2 CTGP（主线）；**TUXEDO 注释把 `0x0743–0x0747` 当「手动曲线 5 字节」** —— 两处来源冲突，见 B.5 | 主线；TUXEDO | 中（存在冲突） |
| `0x0744/0x0745/0x0746` | CTGP / TPP / DB 偏置 | 主线 | 高 |
| `0x0748` | 灯条 AC 控制（bit0 应用存在、bit1 省电、bit2 S0 关、bit3 S3 关、bit6 现代待机呼吸、bit7 欢迎动画） | 主线；TUXEDO | 高 |
| `0x0749/0x074A/0x074B` | 灯条 R/G/B | 主线；TUXEDO | 高 |
| `0x074E` | bit4 FnLock 状态 | 主线 | 高 |
| `0x0751` | 手动风扇控制字节：bit[2:0] 档位、bit4 turbo、bit5 high、**bit6 boost（全速）**、bit7 user | 主线；TUXEDO `set_full_fan_mode()`；GM5HG7A（读 `&0x90` 判档、写只动 `0xb0`、保留 `0x40`） | 高 |
| `0x075B/0x075C` | CPU/GPU 风扇 PWM **回读**（0–200 对应 0–100%，驱动的 `PWM_MAX=200`） | 主线（`hwmon_pwm`，线性插值到 0–255）；hwmon 只读驱动 | 高 |
| `0x0765` | 支持位（bit0 飞行模式…bit6 灯条、bit7 FAN_BOOST）；驱动注释「不可靠」 | 主线 | 高（存在）/中（语义） |
| `0x0766` | 支持位 2（bit0 silent、bit2 RGB 键盘、bit5 China、bit6 MyBattery） | 主线 | 高 |
| `0x0767` | 触发位（bit0 super key、bit1 灯条、bit2 fan boost、bit3 silent、bit4 USB 充电、bit5 应用 RGB…） | 主线 | 高 |
| `0x0768` | 状态回读（bit0 super key、bit1 灯条、bit2 fan boost、bit3 macro、bit4 MyBattery） | 主线 | 高 |
| `0x0769/0x076A/0x076B` | 键盘 RGB R/G/B | 主线；TUXEDO | 高 |
| `0x0770` | ROMID 起始（长 14B）；EC 固件把它当板型/状态选择子比较 | 主线；ElDavoo/mech-forza | 中 |
| `0x0782` | BIOS OEM 2：bit0 `FAN_V2_NEW`、bit1 `FAN_QKEY`、bit2 `FAN_TABLE_OFFICE_MODE`、bit3 `FAN_V3`、bit4 默认模式、bit6 China | 主线 | 高 |
| `0x0783/0x0784/0x0785` | PL1 / PL2 / PL4 设置 | 主线（名称确定，语义中等） | 中 |
| `0x0786–0x078A` | 默认/办公风扇曲线（5 字节，TUXEDO 用来初始化手动曲线 `0x0743–0x0747`） | 主线；TUXEDO | 高 |
| `0x078E` | bit1 `FAN3P5`、bit3 `CHARGING_PROFILE`、**bit6 `UNIVERSAL_FAN_CTRL`** | 主线；TUXEDO（`has_universal_ec_fan_control()`）；GM5HG7A（bit6 不置则 `-EOPNOTSUPP`） | 高 |
| `0x07A3` | bit5 降占空比、bit6 风扇常转 | 主线 | 高 |
| `0x07A5` | bit2 `FAN_QUIET`、bit4 `OVERBOOST`、bit7 `HIGH_POWER` | 主线 | 高 |
| `0x07A6` | bit1 overboost 动态温度关；bit[5:4] 充电档（0 高容量/1 均衡/2 常驻）；bit6 触摸板关 | 主线；TUXEDO（同映射） | 高 |
| `0x07B9` | 充电控制：bit[6:0] 限值、bit7 `CHARGE_CTRL_REACHED`；GM5HG7A：bit7 由固件持有，需保留 | 主线；GM5HG7A PROTOCOL；HydroControl（报告 bit7 从未置起） | 高/中（是否真正生效因机型而异） |
| `0x07C3/0x07C4` | 平台选择子/邻位（GM5HG7A 写 `0x07C3`，捕获 `0x07C4`） | GM5HG7A PROTOCOL | 中 |
| `0x07C5` | **bit7 `SPLIT_TABLES`**（CPU/GPU 用不同曲线表） | 主线；TUXEDO；GM5HG7A | 高 |
| `0x07C6` | **bit2 `ENABLE_UNIVERSAL_FAN_CTRL`**（启用 `0x0Fxx` 表）；bit3 24h 满充；bit4 ERM | 主线；TUXEDO；GM5HG7A | 高 |
| `0x07CC` | bit7 `USB_C_POWER_PRIORITY`（0=充电优先 / 1=性能优先） | 主线（`USB_C_POWER_PRIORITY_CHARGING/PERFORMANCE`） | 高 |
| `0x0F00–0x0F0F` | CPU 曲线「结束温度」16 字节 | 主线；TUXEDO；GM5HG7A | 高 |
| `0x0F10–0x0F1F` | CPU 曲线「起始温度」16 字节 | 同上 | 高 |
| `0x0F20–0x0F2F` | CPU 曲线占空比（`percent*2`，即 0–200） | 同上 | 高 |
| `0x0F30/0x0F40/0x0F50` | GPU 曲线三段（同结构） | 同上 | 高 |
| `0x1804/0x1809` | 风扇 0/1 **直写 PWM**；主线注释：技术上可手动控速，但部分机型不稳，且「只能经 WMI 接口访问」 | 主线 `EC_ADDR_PWM_1_WRITEABLE/2`；TUXEDO `direct_fan_control()` | 高（存在）/中（稳定性） |
| GM5HG7A 限充旁证：`0x074C=d5`、`0x06E6=01`、`0x0D41` 低字节 `15`、`0x08EB.bit0=0`、`0x1615` 低字节 `40`、`0x1807` 低字节 `0`、`0x087F` 存储限值、`0x07B9` 低位 | 限充事务的前置条件/存储镜像（原文部分数值未标注进制） | GM5HG7A PROTOCOL.txt | 中 |

### B.3 公开实现里的风扇写入序列（供机理核对，不是操作指引）

**序列 ①「全速位」最小写（TUXEDO / GM5HG7A 都采用）**
1. 读 `0x0741`、`0x0751`、`0x07C5`、`0x07C6`、`0x078E`，并整块读 `0x0F00` 起 96 字节做备份（GM5HG7A `fan_capture()`）。
2. 读 `0x0751` → 置 bit6（`|0x40`）→ 写回 → 再读回比对。
3. 恢复时对 `0x0751` 做「读-改-写」，只清 bit6，保留其它位（GM5HG7A 特别要求保留固件自刷的 bit2）。
来源：[tuxedo `set_full_fan_mode()`](https://github.com/tuxedocomputers/tuxedo-drivers/blob/master/src/uniwill_keyboard.h)、GM5HG7A `kernel/fan_ops.h`。

**序列 ②自定义曲线（通用表）**
1. 校验 `0x078E` bit6 为 1，否则不支持。
2. 清 `0x0751` bit6（离开全速位）。
3. 若表已激活：直接写 `0x0F20 = cpu%*2`、`0x0F50 = gpu%*2`；否则：
   - 清 `0x07C6` bit2（先让表失活，避免半成品曲线被选中）；
   - 置 `0x07C5` bit7（分离双表）；
   - 逐字节写 `0x0F00 + i`（96 字节：结束温度递推、起始温度递推、占空比 `percent*2`）；
   - 置 `0x07C6` bit2 激活。
4. 恢复：清 `0x07C6` bit2 → 清 `0x07C5` bit7 → 清 `0x0751` bit6 → 回写备份表 → 还原 `0x07C5/0x07C6` 原值。
来源：GM5HG7A `fan_ops.h`（`fan_apply()`/`fan_restore()`）；TUXEDO `uw_init_fan()`（先写 `115/0/0x01`，循环写 `116+i / 115+i / 0xC8`）。

**序列 ③直写 PWM（不推荐但公开存在）**
`direct_fan_control()` 直接写 `0x1804`（fan0）/`0x1809`（fan1），配合「先全速位 on 再 off」以避免 EC 斜坡（ramp-up）。
来源：TUXEDO `uniwill_keyboard.h`；主线注释指出该地址「只能经 WMI 访问且部分机型不稳」。

**序列 ④TUXEDO 的 `uw_set_fan()` 分支**
- 有通用风扇控制（`0x078E.bit6`）：写 `0x0F20/0x0F50`；`0` 会被改写成 `1`（注释：写 `0` 会让 EC 自行以 30% 转 3 分钟）。
- 无通用控制：走 `direct_fan_control()`（`0x1804/0x1809`）+ 全速位切换。
来源：同上。

### B.4 NBFC / nbfc-linux 里同方系配置的具体数值

**`MECHREVO Jiaolong Series GK5NR0O`（nbfc-linux JSON）**
- `ReadRegister = 62`（= **0x3E**）、`WriteRegister = 62`；`ReadWriteWords = false`（单字节）
- `MinSpeedValue = 31`、`MaxSpeedValue = 78`（原始值域，不是百分比）
- `EcPollInterval = 3000`、`CriticalTemperature = 88`、`ResetRequired = false`
- 无 `RegisterWriteConfigurations`（即**没有**先置位「手动/所有权」寄存器的步骤，直接写占空比寄存器）
- 温度阈值：40→0%、45→6.5%、50→10%、60→30%、65→50%、87→100%
- 来源：[JSON](https://github.com/nbfc-linux/nbfc-linux/blob/main/share/nbfc/configs/MECHREVO%20Jiaolong%20Series%20GK5NR0O.json)

**`Tongfang / AIstone X6RP57TW`（nbfc-linux JSON，作者标注「社区逆向」）**
- `ReadRegister = 96`（= **0x60**）、`WriteRegister = 96`；`ReadWriteWords = true`（16bit）
- `MinSpeedValue = 0`、`MaxSpeedValue = 100`；`MinSpeedValueRead = 0`、`MaxSpeedValueRead = 100`（读写各自独立标定）
- 初始化写：`Register 96 = 40`（`WriteMode: Set`，`OnInitialization`），`FanSpeedResetValue = 40`
- 温度阈值：35→0%、45→25%、55→40%、65→55%、75→70%、82→85%、90→100%
- 来源：[JSON](https://github.com/nbfc-linux/nbfc-linux/blob/main/share/nbfc/configs/Tongfang_X6RP57TW_AIstone.json)
- **注意**：`0x60` 与主线驱动里的风扇寄存器（`0x0Fxx`/`0x0751`）完全不在同一族，属「厂商私有占空比寄存器」一类；该配置为社区提交，未在主线或 TUXEDO 代码中得到交叉验证，**置信度低**。

**结论**：两份配置都说明「NBFC 路线只需要一个可写占空比寄存器」，而同方 2024+ 模具（GM5HG7A 一类）的风扇控制已经变成「能力位 + 所有权位 + 96 字节曲线表」的多步事务，所以 NBFC 式单寄存器配置在新模具上大概率不成立 —— 这也是 GM5HG7A 项目要自写内核模块的原因。

### B.5 公开来源之间的冲突（必须实测才能裁决）

| 冲突点 | 说法 A | 说法 B | 影响 |
|---|---|---|---|
| `0x0743–0x0747` | 主线：`0x0743` 是 `CTGP_DB_CTRL`（bit0/1/2），`0x0744–0x0746` 是 CTGP/TPP/DB 偏置 | TUXEDO：把 `0x0743–0x0747` 当「手动模式风扇曲线 5 字节」，默认值从 `0x0786–0x078A` 复制 | 决定「自定义曲线」到底写哪一段；两者不可能同时对同一机型成立 |
| 风扇「全速」实现 | TUXEDO/GM5HG7A：置 `0x0751.bit6` | TUXEDO 另有 `0x1804/0x1809` 直写路径（并需先切全速位避免斜坡） | 决定「绕过曲线表」是否可行 |
| 读转速是否会扰动风扇 | HydroControl：经 `ECRR` 连续读 `0x0464/0x046C` 会让风扇停转 | ElDavoo：在其机器上未复现，但仍按 6 ms 节流 | 影响任何高频采样方案的可行性 |
| `0x07B9` 限充是否生效 | 主线/TUXEDO：提供限充接口 | HydroControl：阈值被存储但从未被执行（bit7 从未置起） | 说明同方 EC 各机型行为差异大，不能跨机型推断 |

---

## C. Linux / AMD PMF 相关接口

### C.1 EC 访问与用户态
- **`acpi_ec`**：内核 ACPI EC 驱动，负责 GPE/全局锁；用户态一般通过 **`ec_sys`** 的 debugfs 节点 `/sys/kernel/debug/ec/ec0/io` 读写 256 字节 EC RAM（需 `ec_sys.write_support=1`）。内核文档原文警告：「写错可能导致风扇不再启动」。→ [debugfs-ec ABI](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/Documentation/ABI/testing/debugfs-ec)
- **nbfc-linux**：三种 EC 后端 `ec_sys` / `acpi_ec`（第三方模块，支持 Secure Boot + Lockdown）/ `dev_port`；另有 `acpi_call` 支持直接调 ACPI 方法。→ [README](https://github.com/nbfc-linux/nbfc-linux)
- **`thinkpad_acpi` 类比**：把「EC 中介的风扇档位 + 传感器」暴露成 `/proc/acpi/ibm/fan`（`level 0–7`、`disengaged`）与 hwmon；是「内核态统一风扇接口」的范式。→ [thinkpad-acpi 文档](https://docs.kernel.org/admin-guide/laptops/thinkpad-acpi.html)
- **`platform_profile`**：`/sys/firmware/acpi/platform_profile` + `platform_profile_choices`；多驱动时只暴露交集，取值分歧时显示 `custom`；每个驱动另有自己的 class 设备（`name`/`choices`/`profile`）。→ [sysfs-platform_profile](https://docs.kernel.org/userspace-api/sysfs-platform_profile.html)

### C.2 AMD PMF（Platform Management Framework）
- 静态滑杆（static slider）与 **CnQF（Cool n Quiet Framework）互斥**；CnQF 由 BIOS 通过 ACPI 方法声明，按 AC/DC 分别取表（`APMF_FUNC_DYN_SLIDER_AC=11`、`DC=12`），在 **quiet / balanced / performance / turbo** 四档间按移动平均功率自动迁移。
- 每次迁移下发的控制量：`SET_SPL`、`SET_FPPT`、`SET_SPPT`、`SET_SPPT_APU_ONLY`、`SET_STT_MIN_LIMIT`、`SET_STT_LIMIT_APU`、`SET_STT_LIMIT_HS2`，并在 `APMF_FUNC_SET_FAN_IDX`（=7）可用时下发 **fan_id**（`FAN_INDEX_AUTO` 表示自动）。
- 用户态开关：sysfs `cnqf`（开/关会注册/注销 platform_profile provider，power-profiles-daemon 需重启才能看到变化）。
→ 补丁与讨论：[lore: AMD PMF CnQF 系列](https://lore.kernel.org/platform-driver-x86/a5ac5eb7-6a8e-aafd-10ca-b3049a7a74f4@amd.com/)

### C.3 同方专用 hwmon / DMI 匹配
- **主线**：`drivers/platform/x86/uniwill/`（`uniwill-acpi.c` + `uniwill-wmi.c`），模块 `uniwill-laptop`；hwmon 暴露 `temp1/2`（CPU/GPU）、`fan1/2`（Main/Secondary）、`pwm1/2`（**只读**，`0444`）；DMI 表含 AiStone、MACHENIKE L16P、Schenker/XMG、TUXEDO、PCSpecialist、Intel NUC x15、Avell A60 MUV —— **无 MECHREVO / GM5HG7A / Yilong**。→ [源码](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/drivers/platform/x86/uniwill/uniwill-acpi.c)
- **出树**：`uniwill-ec-hwmon`（只读、WMI `ABBC0F6F` 方法 4）；`tuxedo-drivers`（可写，`ECRR/ECRW`）。
- **评审中**：`tongfang-mifs-wmi`（WMI 控制/事件双 GUID，hwmon 三风扇 + platform_profile + `fan_boost`，`SystemAcType` 门控）。
- **无**「MECHREVO 专用 hwmon 驱动」进入主线；GM5HG7A 的唯一开源实现是自写模块 + debugfs，并做 DMI/DSDT/ko 三重身份校验（`sys_vendor=MECHREVO`、`board_name=GM5HG7A`、`product_name=Yilong15Pro Series GM5HG7A`、BIOS `N.1.09MRO19`、EC `1.15`、DSDT SHA256）。

---

## D. PD 模式限制：社区证据与机理

### D.1 固件接口层的直接证据（最强）
- `tongfang-mifs-wmi` v9 文档原文：**「Full-speed 和 Performance 档（1、3）通常只在 DC 供电时可用（不是 USB-C/PD）」**；实现里 `tongfang_check_performance_capability()`：`power_supply_is_system_supplied()` 为假 → `-EOPNOTSUPP`；`SystemAcType`（命令 19）返回 `1`（Type-C）→ 同样 `-EOPNOTSUPP`。
  → [lore v9 补丁](https://lore.kernel.org/all/20260206035447.778876-1-qby140326@gmail.com/)
- 同类接口在别家也复现：`bitland-mifs-wmi` 的 bug 报告「USB-C-only 机型无法进入性能档」。
  → [LKML 报告](https://lkml.iu.edu/2609.0/00294.html)
- 同方 EC 自身还提供 `0x07CC.bit7`「USB-C 功率优先级（充电优先 / 性能优先）」，说明「PD 口供电时如何在充电与性能间分配」是 EC 的显式策略位，而不是 OS 侧自由发挥。
  → 主线 `uniwill-acpi.c` 的 `EC_ADDR_USB_C_POWER_PRIORITY`。

### D.2 用户侧现象（跨品牌，机理同源）
- **联想 来酷斗战者 战7000 2025 锐龙版**：用户实测「接 PD 充电时只能维持安静模式」，官方答复口径为「部分支持 PD 的机型因功耗限制，用 PD 适配器时仅允许安静/安静均衡，无法开高性能，属硬件设计层面限制」。→ [联想社区](https://club.lenovo.com.cn/thread-9605784-1-1.html)
- **荣耀 16 独显版**：第三方 140W 氮化镓「只能智能模式，无法选择静音/性能模式」。→ [荣耀社区](https://club.honor.com/cn/thread-28786036-1-1.html)
- **机械革命 耀世 15 Pro（同方模具）**：Chiphell 讨论「用便携充电器尽可能接近满血」——4060 版官方最高 100W PD、50 系 140W，但 140W 也只能带到约 40+40W 双烤；跟帖判断「调 BIOS 也不能在 140W 上跑满」。→ [Chiphell](https://www.chiphell.com/thread-2759525-1-1.html)
- **翼龙 15 Pro PD 充电问题**（NGA 帖，游客 403，仅标题与检索摘要可证）：→ [NGA](https://bbs.nga.cn/read.php?tid=43168850)
- **钛坦 Plus 3060 诱骗 PD 100W**（贴吧，403）：→ [贴吧](https://tieba.baidu.com/p/7369872656)

### D.3 机理归纳（为什么「PD 下风扇不可调/性能受限」）
1. **限制发生在「档位」而不是「PWM 通道」**：所有公开实现里，性能档写入只改 `0x0751` 的模式位或走 MIFS 的 `SystemPerMode`；风扇执行器（`0x0751.bit6`、`0x0F20/0x0F50`、`0x1804/0x1809`）在代码层面**没有** AC 类型判断。也就是说：**门控在固件/上层策略，EC 的风扇寄存器本身不区分 PD 与否**（这是代码结构推断，不是实测）。
2. **PD 的真正硬约束是功率预算**：100W/140W 适配器要同时喂 CPU+GPU+充电，EC 会把 PL/档位压到「安静/均衡」，此时即使把风扇拉到 100%，也只是「用更多电吹更冷的风」，不会把 PL 抬回去 —— 这与 Chiphell 的 40+40W 观察一致。
3. **EC 有自主权，会覆盖主机写入**：
   - 写占空比 `0` 时，EC 会把风扇抬到 `0x3c`（约 30%）维持约 3 分钟再降到 0（TUXEDO 注释，属 EC 内部逻辑，不是驱动行为）。
   - `0x1804/0x1809` 被主线注释为「部分机型不稳、且只能经 WMI 访问」。
   - `0x0741.bit5` 是 `FAN_ABNORMAL` 状态位，说明 EC 自己也在判定风扇异常。
   - HydroControl 报告：经 `ECRR` 连续扫 `0x0464/0x046C` 会让风扇停转（故其工具默认 6 ms 节流并跳过该页）；同方 OEM 软件同样每次 EC 访问睡 6 ms。
4. **电源事件会触发 EC 重算**：同方 WMI 事件表里有 `0xAB DC_ADAPTER_CHANGED`；GM5HG7A 的模式联动明确「外部模式/机身按键的变化要作为新基线，恢复时不能覆盖最新选择」。含义是：插拔 PD 会导致 EC 重新套用其档位对应的曲线，主机此前写入的自定义表可能被「档位切换」这一步覆盖（**是否会覆盖取决于固件，公开资料未给出结论**）。
5. **是否有「直写 EC 绕过厂商限制」的公开案例**：有「绕开厂商软件」的实现（`z0brk/Mechrevo-Fan-Control` 走 WinIO；GM5HG7A 项目直接写 `0x0F20/0x0F50`；TUXEDO 直接写 `0x1804/0x1809`），但**没有**任何一份公开记录给出「PD 供电下直写后 RPM 实测提升 / 触发 EC 保护」的对照数据 —— 见 F 节。

> 明确不写：任何「如何解除 PD 限制」的步骤。以上只描述限制发生在哪一层、由谁执行。

---

## E. 缺口：必须本机实测才能确认

1. **GM5HG7A 在 PD 下是否接受风扇写入**：需在 PD 供电时写 `0x0F20/0x0F50`（以及 `0x0751.bit6`），读回 `0x0464/0x046C` 的 RPM 变化曲线；公开资料为零。
2. **PD 下的档位门控究竟在哪一层**：是 MIFS 的 `SystemPerMode` 拒绝、EC 内部按 AC 类型换表、还是 BIOS 把 `0x078E.bit6`（通用风扇控制）关掉。三者表现不同，需读 DSDT + EC 固件行为才能区分。
3. **EC 是否会周期性重写 `0x0Fxx` 表**：需要长时间采样（例如 1–10 s 周期读 `0x0F00–0x0F5F`）才能判断「直写被覆盖」的机制；GM5HG7A 项目自带租约/看门狗，但没有对外发布这类采样数据。
4. **`0x07CC.bit7` 的实际语义**：主线只给了「充电优先/性能优先」两个枚举，PD 下它是否自动翻转、翻转后是否影响 PL 与风扇曲线，公开代码无说明。
5. **`0x1804/0x1809` 在 GM5HG7A 上是否可用**：GM5HG7A 项目明确「这两个地址需要邮箱传输，绝不能当作 ECRW/MMIO 偏移」；其邮箱协议（WMI 子命令/长度/应答）未被公开。
6. **风扇转速与占空比的标定**：`percent*2` 只是占空比，RPM 与占空比的关系随机型/风扇单体变化；「30% 起转」是项目策略值（`fan_min_percent:30`），不是 EC 规格。
7. **第三风扇（SYS）**：MIFS 命令 13 返回 CPU/GPU/SYS 三路，但只有 CPU/GPU 有事件；GM5HG7A 只暴露 CPU/GPU 两路。第三路是否存在、映射到哪个 RPM 寄存器需实测。
8. **DSDT/固件差异**：GM5HG7A 项目对 DSDT 做 SHA256 白名单（`75659965…`），说明同型号不同 BIOS/EC 版本的 ACPI 方法集可能不同；跨版本可移植性必须逐机核对。
9. **PD 下的实际功耗墙**：需要同时读 SMU 的 STAPM/FAST/SLOW 与整机输入功率，才能把「风扇拉满但分数不涨」归因到功率墙而不是散热。
10. **LHM 在同方机型上能否读到风扇 RPM**：LHM 的 EC 传感器框架存在，但未检索到 Tongfang/Uniwill 的 EC 风扇映射实现；需在目标机上看 `Motherboard → Fans` 是否为空、以及是否只在 PawnIO/InpOut 加载成功时出现。

---

## F. 未检索到 / 无公开证据的条目

- **「UnlockFan」**：以 `UnlockFan`、`UnlockFan 机械革命`、`UnlockFan github` 检索均无相关项目 → **未检索到**。
- **NBFC / nbfc-linux 中的 GM5HG7A 或 Yilong 配置**：**未检索到**（上游 210 个 XML、nbfc-linux 312+ JSON 均无）。
- **GM5HG7A 在 PD 下直写 EC 的 RPM 实测或 EC 保护记录**：**未检索到**。
- **同方专用主线 hwmon 的 MECHREVO DMI 条目**：**未检索到**（只有 MACHENIKE/AiStone/TUXEDO/Schenker/PCSpecialist/Intel/Avell）。
- **`0x1804/0x1809` 的 WMI 邮箱协议文档**：**未检索到**（只有「必须走邮箱」的注释）。
- **翼龙 15 Pro / GM5HG7A 的 EC 固件反汇编公开版本**：**未检索到**（GM7MG7P 有 ITE 8051 反汇编工程，GM5HG7A 没有）。
- **RWEverything 在 AMD 平台上被 HVCI/内存完整性拦截的官方说明**：**未检索到官方文档**；只有社区报告「Win11 下不可用」（[msi-ec issue #188](https://github.com/BeardOverflow/msi-ec/issues/188)）。WinRing0 的封禁则有微软官方页与 CVE 记录（见 A 表）。

---

## G. 一页速查（给后续实测用）

- 读转速：`ECRR(0x0464/0x0465)`、`ECRR(0x046C/0x046D)`，大端 16bit，读之间保持 ≥6 ms。
- 读占空比：`ECRR(0x075B)`、`ECRR(0x075C)`，0–200。
- 读能力位：`ECRR(0x078E)`（bit6 通用风扇控制）、`ECRR(0x0742)`（bit4/5）、`ECRR(0x0782)`（FAN_V2/V3）。
- 读档位：`ECRR(0x0751) & 0x90`（GM5HG7A：`0x00` 均衡 / `0x80` 节能 / `0x10` 性能）。
- 读 AC 类型（MIFS 机型）：WMI `B60BFB48…` 命令 19，返回 `1`=Type-C、`2`=DC。
- 读 PD 优先级位：`ECRR(0x07CC)` bit7。
