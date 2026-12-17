# 机械革命 翼龙 15 Pro（GM5HG7A）双供电模式：功耗分配与风扇调度 · 可核查证据摘要

检索时间：2026-11-30（Asia/Shanghai）。方法：`web_search` + `web_fetch` 逐页抓取，只记录能实际打开的页面；打不开的页面在 E.2 单列，不据其内容下结论。

证据强度口径：
- **高**：厂商/ODM 文档、铭牌参数、可复现的仪器实测原始数据。
- **中**：单一来源实测，或多来源相互印证但无原始仪器数据。
- **低**：单一用户口径、标题级线索、推断。

---

## A. 关键结论表

| # | 结论 | 证据强度 | 来源 |
|---|---|---|---|
| 1 | 标配 240W 适配器铭牌型号 **G2A240-20V12A-SiC**，输出 **20.0V/12.0A 240W**，DC 头 **5.5×2.5mm（5525）**，适配器+线约 **612.4g**，出品商为**智通智能技术（苏州）有限公司**（同方系整机厂） | 高 | [充电头网拆测](https://www.chongdiantou.com/archives/400230.html)；[苏宁参数页](https://www.suning.com/itemcanshu/0000000000/000000012435813759.html) |
| 2 | 翼龙 15 Pro（4060/80Wh 版）官方口径为 **支持 100W PD 充电**；公开资料只写 100W，**未检索到 28V/PD3.1 EPR 档位**的任何证据 | 中 | [PChome/搜狐](https://m.sohu.com/a/758033657_115088/)；[快科技](https://m.mydrivers.com/newsview/989994.html)；[充电头网 99Wh 盘点](https://www.chongdiantou.com/archives/1735808589891.html) |
| 3 | 圆口 240W 下满血：FPU 峰值 100W→稳定 **70W**，FurMark **140W**，双烤 **CPU 50–55W + GPU 115–120W（合计 170W+）**，插座输入 **>215W**，满载噪音 **58dB** | 高 | [什么值得买评测](https://post.smzdm.com/p/a6pg3e5e/) |
| 4 | PD 供电下整机被压到 **不足 50W**（CPU **17W**、GPU **25W**），换多家 100/120W 充电头、切独显直连/混合/办公/游戏/狂飙均无差异 | 中 | [贴吧原帖](https://tieba.baidu.com/p/8995648919) |
| 5 | 同一用户口径：**纯电池模式的性能约为 PD 供电的 2 倍**，且机器不会向电池借电补峰 | 低 | [贴吧原帖](https://tieba.baidu.com/p/8995648919) |
| 6 | 同代同方 15 寸兄弟机型（耀世 15 Pro，13700HX+4060）：官方 100W PD，用户实测 140W 私有 PD 头**只能带到 40+40W 双烤** | 中 | [Chiphell](https://www.chiphell.com/thread-2759525-1-111.html) |
| 7 | 同代同方 16 寸（耀世 16 Pro）：雷电 4 支持 PD 100W，**关机充电实测约 69W（20.2V/3.41A）**；圆口双烤可达 210W | 中 | [充电头网（腾讯转载）](https://browser.qq.com/mobile/news?doc_id=521676c2d4984052) |
| 8 | PD 限功是 **EC 级策略**：CPU 优先、GPU 可被砍到 10W 级、EC 只有“减半”式粗调档位、厂商明确不把电池当峰值缓冲（避免微循环） | 高（ODM 技术说明，非本机） | [XMG 技术 FAQ](https://help.xmg.gg/hc/en-gb/articles/17841505884445-What-performance-limitations-may-I-have-to-take-into-account-when-using-USB-C-chargers) |
| 9 | 控制台承载“双显三模/狂暴模式”等开关；翼龙 15 Pro 2024 对应 **ControlCenter 5.17.51.27**，安装目录含 `UniwillService`、`BIOS_OTA.exe` | 中 | [博客园](https://www.cnblogs.com/6543x1/p/19528959)；[rezedge](https://blog.rezedge.com/posts/c85af7bf/) |
| 10 | “PD 时风扇锁死/不可调”**未获得直接证据**；只有标题级线索（“控制台调风扇问题和 C 口接口问题”），正文因反爬未读到 | 低 | [贴吧标题](https://tieba.baidu.com/p/8955238024) |
| 11 | 本机 BIOS 基线确证为 **N.1.08MRO16（2024-08-21）**、板号 **GM5HG7A**；是否有改善 PD 风扇策略的 BIOS/EC 更新，**未检索到**官方 changelog | 中 / 未检索到 | [linux-hardware dmidecode](http://linux-hardware.org/?probe=ad455330b3&log=dmidecode) |
| 12 | 同代同方 16 寸（雷神猎刃 16）已上 **28V PD3.1**（实测 27.7V/4.47A≈124W），翼龙 15 Pro 无对应证据 → 28V 不是该模具的必配能力 | 中 | [充电头网](https://www.chongdiantou.com/archives/329387.html) |

---

## B. 官方口径

### B.1 供电与散热硬件

- 适配器铭牌（实拍）：**“型号：G2A240-20V12A-SiC；输入：100-240V-3.5A；输出：20.0V-12.0A 240W；出品商：智通智能技术（苏州）有限公司”**，DC 端子 **5.5×2.5mm**，整套约 **612.4g** —— [充电头网](https://www.chongdiantou.com/archives/400230.html)。
- 电商参数页同样标注 **“电源适配器：240W SIC 电源”**，生产者 **智通智能技术（苏州）有限公司** —— [苏宁](https://www.suning.com/itemcanshu/0000000000/000000012435813759.html)。
- 官方/厂商稿：**“配备 80Wh 大电池并支持 100W PD 快充”**、**“双拷性能释放可达 170W”**、**“RTX 4060 支持 140W 性能释放”**、**“双风扇五热管”** —— [PChome/搜狐](https://m.sohu.com/a/758033657_115088/)。
- 4070 版厂商稿：**“提供了新一代 Slim 移动适配器，支持 100W PD 充电”**；风扇为 **89 片 0.2mm 扇叶、液态滑动轴承**，双风扇五热管四出风口 —— [快科技](https://m.mydrivers.com/newsview/989994.html)。
- 第三方汇总同样写 **“USB-C 口可支持 PD 100W 快充”**（翼龙 15 Pro 长续航版）—— [充电头网](https://www.chongdiantou.com/archives/1735808589891.html)。

### B.2 关于 PD 档位

- 100W 在 USB PD 里的含义被 ODM 明文写死：**“Power input over Thunderbolt and USB-C is limited to 100 watts (20V*5A)”** —— [XMG](https://help.xmg.gg/hc/en-gb/articles/17841504503325-Which-XMG-and-SCHENKER-laptops-can-be-charged-over-USB-C-or-Thunderbolt)。
- 翼龙 15 Pro 的 **实际 PD 握手电压/电流**：**未检索到**仪器实测（没有 POWER-Z 级别的公开数据）。
- **28V/PD3.1 EPR**：翼龙 15 Pro **未检索到**任何支持证据；同代同方猎刃 16 倒是有 28V 实测 —— [充电头网](https://www.chongdiantou.com/archives/329387.html)。

### B.3 厂商对“PD 为什么必须限功”的官方技术说明（ODM 级，可迁移到同方模具）

XMG（申克，同方/蓝天生态品牌）的官方 FAQ 把机理写得很直白，逐条引用：

1. **“laptops will generally have to throttle at least one component in the system.”**（PD 峰值能力不足，必须砍至少一个部件）
2. **“Since the CPU plays the more important role for the system's usability, it is prioritised over the GPU… a laptop powered by a 90-watt USB-C charger may be able to max out the CPU at up to 60 watts, but slows down the graphics card to just 10 watts.”**（CPU 优先，GPU 可被砍到 10W 级）
3. EC 的调节粒度很粗：**“only rudimentary control with fixed limits… by cutting power supply in half (reducing by 50%) as the first step and then cutting it again for each step of throttling.”**（先砍半，再逐级砍半）
4. 明确否定“拿电池补峰”：**“Using the battery as power peak buffer is not a solution… Micro-cycles… should always be avoided.”**
5. 也解释了为什么用户切模式没用：EC 的新增供电场景需要 **“disproportionately high development and validation effort”**，厂商通常不做。

来源：[XMG 技术 FAQ](https://help.xmg.gg/hc/en-gb/articles/17841505884445-What-performance-limitations-may-I-have-to-take-into-account-when-using-USB-C-chargers)。

行业侧的同向口径：**“多数笔记本最高只支持到 100W PD 供电，实际能提供给芯片的功耗在 65W 左右”** —— [笔吧评测室（网易号）](https://www.163.com/dy/article/JMDU6FLC0511CEBF_pdya11y.html)。

### B.4 明确“未检索到”的官方表述

- 机械革命官网/说明书/FAQ 中，**没有检索到**“PD 供电时性能受限”“PD 时风扇不可调/锁死”的明文条款。官网产品页与下载页是 Nuxt 前端渲染，`web_fetch` 只拿到标题壳（见 E.2）。
- 也**没有检索到**官方对“PD 下 CPU/GPU 具体瓦数”的承诺值。
- 也**没有检索到**官方对“PD 下控制台功能降级/风扇曲线禁用”的任何说明。
- 控制台版本线：翼龙 15 Pro 2024 可确认 **5.17.51.27**（[博客园](https://www.cnblogs.com/6543x1/p/19528959)、[rezedge](https://blog.rezedge.com/posts/c85af7bf/)）；第三方下载站另见 **5.17.49** 与极光 X 的 **5.17.51.15**（[CSDN 下载页](https://download.csdn.net/download/qq_40957277/92573935)、[CSDN 文库页](https://wenku.csdn.net/doc/8g2yi2jo19bk)），但**均无官方 changelog 条目**。

---

## C. 用户实测数据点

| 机型 / 供电 | 功耗 | 温度 | 转速 / 噪音 | 现象 | 来源 |
|---|---|---|---|---|---|
| 翼龙 15 Pro 4060 80Wh / **PD**（手机品牌 100–120W 头，20V/5A 线） | 整机 **<50W**；CPU **17W**；GPU **25W** | 未记录 | 未记录 | 《原神》**卡成幻灯片**；独显直连/混合/办公/游戏/狂飙切换**均无差异**；作者称电池模式性能约为 PD 的 **2 倍**，并质疑“为什么不去电池借电” | [贴吧 8995648919](https://tieba.baidu.com/p/8995648919) |
| 翼龙 15 Pro 4060 80Wh / **圆口 240W**（狂暴 + 独显直连，25℃） | FPU 峰值 **100W**→稳 **70W**；FurMark **140W**；双烤 **50–55W + 115–120W**，合计 **170W+**，插座 **>215W** | 单烤 CPU **80℃**；双烤 CPU **87℃** / GPU **82℃**；单烤 GPU **83℃** | 近机位 **58dB**，用户侧约 **50dB**；未给 RPM | 正常满血 | [什么值得买](https://post.smzdm.com/p/a6pg3e5e/) |
| 翼龙 15 Pro 4070 99Wh / **圆口 240W** | 双烤 **46W + 141W = 187W**；单烤 GPU **140W** | 未给 | 未给 | 对照：圆口可满血 | [deali 开箱](https://blog.deali.cn/blog/mechrevo-dragon-15-pro-unboxing) |
| 翼龙 15 Pro 4070 99Wh / **联想 170W GaN + 8.5A 圆口头** | “功耗基本跑满” | 未给 | 未给 | 说明**圆口不受 PD 策略约束**，瓶颈在接口/EC 而不在砖头体积 | [Chiphell](https://www.chiphell.com/thread-2664366-1-1.html) |
| 耀世 15 Pro（13700HX+4060，同代同方 15 寸）/ **PD 100W** | 140W 私有 PD 头**只能 40+40W 双烤** | 未给 | 未给 | 用户想用 C170+诱骗线冲满血；被回“不能” | [Chiphell](https://www.chiphell.com/thread-2759525-1-111.html) |
| 耀世 16 Pro / **PD 100W（TB4）** | 关机充电 **69W（20.2V/3.41A）**；圆口双烤 **210W** | 未给 | 未给 | PD 定位为补电，不是游戏供电 | [充电头网（腾讯转载）](https://browser.qq.com/mobile/news?doc_id=521676c2d4984052) |
| 雷神猎刃 16（不同模具，同方同代）/ **PD3.1 28V** | 输入 **124W（27.7V/4.47A）**；C 口 **35+80W**，电池同时 **放电约 30W** | 未给 | 未给 | 用电池补峰，与机械革命策略相反 | [充电头网](https://www.chongdiantou.com/archives/329387.html)；[笔吧](https://www.163.com/dy/article/JMDU6FLC0511CEBF_pdya11y.html) |

### C.1 把数据并排看（机理解释，非本机结论）

- 圆口：EC 允许 **CPU+GPU ≈170W** 同时跑（[smzdm](https://post.smzdm.com/p/a6pg3e5e/)）。
- PD：整机被压到 **≈50W**（[贴吧](https://tieba.baidu.com/p/8995648919)），约为圆口双烤的 **三成**。
- 这与 XMG 描述的策略完全同构：**先保 CPU，再砍 GPU，EC 只有 50% 级粗调**（[XMG](https://help.xmg.gg/hc/en-gb/articles/17841505884445-What-performance-limitations-may-I-have-to-take-into-account-when-using-USB-C-chargers)）。
- 因此“切狂飙/独显直连没用”是**可预期的**：模式开关改的是 EC 目标档位，PD 源会把总预算整体下压；这也是贴吧作者观察到“模式全试了没区别”的最简解释（原帖：[tieba](https://tieba.baidu.com/p/8995648919)）。

### C.2 风扇侧能说到什么程度

- 圆口满载 **58dB** 有实测（[smzdm](https://post.smzdm.com/p/a6pg3e5e/)）；**PD 下没有任何 RPM 或温度数据**。
- 从功耗下降推，PD 下发热更低、风扇目标转速应更低；用户描述的是“卡”，不是“吵”，与“功耗墙被下调”一致，**不支持**“风扇被锁死”的说法。
- 唯一沾边的线索是贴吧标题《翼龙 15pro 控制台调风扇问题和 c 口接口问题》（[链接](https://tieba.baidu.com/p/8955238024)），正文被反爬挡住，不能作为事实引用。

---

## D. 同模具横向对比

1. **同机型存在两个板号**：`GM5HG7A`（[linux-hardware dmidecode](http://linux-hardware.org/?probe=ad455330b3&log=dmidecode)）与 `GM5HG0A`（[掘金 CPU-Z 截图](https://juejin.cn/post/7471968780881674290)）。比较功耗/风扇策略时必须先对齐板号与 BIOS，否则会把“批次差异”误判成“个体故障”。
2. **制造归属**：电商参数页生产者写的是 **智通智能技术（苏州）有限公司**（[苏宁](https://www.suning.com/itemcanshu/0000000000/000000012435813759.html)），与适配器铭牌的出品商一致（[充电头网](https://www.chongdiantou.com/archives/400230.html)），即同方系整机厂；这与“同方 GM5HG7A 准系统”说法方向一致，但**同方官网对该板号的公开页面未检索到**。
3. **同代同方 15 寸（耀世 15 Pro）**：同为 2kg 级轻薄游戏本、100W PD，实测 PD 下 40+40W（[Chiphell](https://www.chiphell.com/thread-2759525-1-111.html)）——与翼龙 15 Pro 的“PD 下 <50W”同一量级，**支持“模具/平台级策略”而非单机故障**。
4. **同代同方 16 寸（耀世 16 Pro）**：PD 100W、关机充电 69W、圆口 210W（[充电头网转载](https://browser.qq.com/mobile/news?doc_id=521676c2d4984052)）——同样把 PD 定位为补电。
5. **同代但不同模具（雷神猎刃 16）**：上了 28V PD3.1，C 口能给到 35+80W，并允许电池放电 30W 补峰（[充电头网](https://www.chongdiantou.com/archives/329387.html)；[笔吧](https://www.163.com/dy/article/JMDU6FLC0511CEBF_pdya11y.html)）。这说明“PD 能给多少”取决于**模具与 EC 设计**，不是 USB-C 标准本身。
6. **ODM 级证据**：XMG 的官方 FAQ 把“PD 必须限功、CPU 优先、GPU 砍到 10W 级、电池不做缓冲、EC 只能粗调”写成了通例（[XMG](https://help.xmg.gg/hc/en-gb/articles/17841505884445-What-performance-limitations-may-I-have-to-take-into-account-when-using-USB-C-chargers)）。
7. **结论**：现有证据足以支持“**PD 下大幅限功是模具/EC 级策略**”（中—高）；**不足以支持“风扇被锁死是模具级通病”**（低）——后者只有标题级线索，且与“功耗下降→发热下降”的物理方向相反，需要本机 RPM 数据才能定案。

---

## E. 不确定项与需要本机验证的点

### E.1 不确定项（按影响排序）

1. **PD 实际协商档位**：是 20V/3A（60W）还是 20V/5A（100W）？翼龙 15 Pro 无公开仪器数据；同门耀世 16 Pro 关机充电只到 69W（[来源](https://browser.qq.com/mobile/news?doc_id=521676c2d4984052)），不能直接外推到翼龙。
2. **EC 版本读取路径**：未检索到官方说明（BIOS 界面哪一页、控制台是否显示）。可核查的只有 BIOS 基线 `N.1.08MRO16`（[linux-hardware](http://linux-hardware.org/?probe=ad455330b3&log=dmidecode)）与维修圈流传的 ROM 版本串 `GMXHGXX MB V1.1`（[迅维网](https://www.chinafix.com/forum.php?mod=viewthread&action=printable&tid=1400541)，来源为进水机备份，**低可信**）。
3. **PD 下风扇 RPM / 温度曲线**：完全没有数据；58dB 那条是圆口满载（[smzdm](https://post.smzdm.com/p/a6pg3e5e/)）。
4. **PD 下控制台是否灰化“性能模式/风扇曲线/独显超频”**：没有截图级证据；只能确认用户切模式“无差异”（[tieba](https://tieba.baidu.com/p/8995648919)），这可能是“UI 可选但不生效”，也可能是“UI 直接禁用”，两者未区分。
5. **BIOS/EC 更新是否改善 PD 风扇策略**：**未检索到**任何官方 changelog；官网下载页为 JS 渲染，抓不到列表（E.2）。社区侧只见到“官网有更新 BIOS”的泛述（[水木](https://m.newsmth.net/article/Notebook/1995371)）和“降级 BIOS 与 EC”的标题（[B站专栏](https://www.bilibili.com/opus/1021255798942072849)，正文验证码）。
6. **28V/PD3.1 EPR**：无支持证据；同代同方其它模具已有 28V（[充电头网](https://www.chongdiantou.com/archives/329387.html)），不能反推翼龙支持。
7. **双显三模在 PD 下是否真正生效**：用户称切换无差异，但未提供 MUX 实际状态（[tieba](https://tieba.baidu.com/p/8995648919)）。
8. **适配器批次**：`G2A240-20V12A-SiC` 是 240W SiC 款（[充电头网](https://www.chongdiantou.com/archives/400230.html)）；不同批次/配置是否换供应商，未检索到。
9. **同模具其它品牌采用 GM5HG7A 的直接证据**：**未检索到**（神舟/机械师/雷神均无该板号公开记录）；目前只有“同方同代兄弟机型”与“ODM 通例”两类旁证。
10. **“电池模式性能≈PD 两倍”**：单一用户口径（[tieba](https://tieba.baidu.com/p/8995648919)），无第二来源。

### E.2 抓取失败清单（影响上述强度判定）

- NGA：`bbs.nga.cn` / `ngabbs.com` 全部返回 403「访客不能直接访问」（帖 43168850、41628093、41603694 等）。
- 知乎：`zhihu.com/question/...`、`zhuanlan.zhihu.com/p/...` 返回 403。
- 小红书：目标帖 404 或跳验证页。
- 京东：`item.jd.com` / `item.m.jd.com` 只返回壳页。
- B 站：`opus` 与视频页返回验证码（标题、BV 号可核，正文不可核）。
- 贴吧：首帖成功一次，之后翻页与其它帖均触发「百度安全验证」。
- 机械革命官网：产品页/下载页为 Nuxt 前端渲染，`web_fetch` 只得到标题；`_payload.json` 被重定向到首页。
- GitHub：`raw.githubusercontent.com` 超时、`api.github.com` 触发限流；`YYplus/Mechrevo-BIOS` 仓库未能读取。

### E.3 本机验证的最小数据集（只列要测什么，不含处置）

| 项目 | 采什么 | 用途 |
|---|---|---|
| 供电识别 | 圆口 / PD 分别记录 Windows 电源状态、控制台顶部供电标识 | 确认 EC 是否把 PD 识别为“受限源” |
| PD 协商 | POWER-Z 类表记 PDO、实际 V/A | 判定 20V/3A 还是 5A |
| 功耗 | HWiNFO64 记录 CPU Package、GPU Power、整机电池充放电功率 | 复现“<50W / 17W / 25W” |
| 风扇 | HWiNFO 风扇 RPM + 控制台转速档 | 判定“锁死”还是“随温度下降” |
| 温度 | CPU/GPU 温度曲线 | 与圆口 80/83/87℃ 对照 |
| 固件 | BIOS 版本页、EC 版本（若可见）、ControlCenter 版本 | 对齐 `N.1.08MRO16` / `5.17.51.27` 基线 |
| 显示通路 | 控制台双显三模实际状态、GPU-Z 的 MUX/PCIe 链路 | 确认 PD 下模式切换是否生效 |
| 适配器 | 铭牌照片（型号/输出） | 排除批次差异 |
