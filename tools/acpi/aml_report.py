#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aml_report.py -- 在 aml_ns.py 的命名空间结果上做线索分析

产物: acpi_report.txt (给人看的报告) + 控制台摘要
"""
import sys, os, json, argparse, struct
from collections import Counter, OrderedDict

import aml_ns as A

POWER_KEYS = ("FAN", "PL1", "PL2", "PL3", "PL4", "PWR", "TDP", "THRM", "THM",
              "TMP", "EC", "SMAP", "APC", "GPU", "CPU", "TCC", "TURB", "DBST",
              "DBEN", "APL1", "APL4", "APTC", "APTN", "WHMS", "CPUA", "CGCT",
              "CTWA", "DBD1", "DBD2", "XHPP", "THOT", "EIST", "MDTP", "VGTP")


def parse_table(path, verbose=False):
    data = open(path, "rb").read()
    hdr = A.parse_header(data, path)
    p = A.build_parser(data, hdr, verbose=verbose)
    return data, hdr, p


def ec_regions(p):
    return [n for n, r in p.regions.items() if r["space"] == 3]


def is_ec_field(p, f):
    r = p.regions.get(f["region"])
    return bool(r) and r["space"] == 3


def field_refs(p):
    """EC 字段 -> 引用它的方法列表 (基于方法体字节里的 NameSeg 扫描)"""
    ec_names = set()
    for f in p.fields:
        if is_ec_field(p, f):
            ec_names.add(f["field_name_disp"])
            ec_names.add(f["field_name"])
    refs = {}
    for m in p.method_bodies:
        for t in m["tokens"]:
            if t["seg"] in ec_names:
                refs.setdefault(t["seg"], []).append((m["path"], t["offset"]))
    return refs


def guid_table(buf):
    """解析 _WDG Buffer: 每 20 字节 = GUID(16) + ObjectId(2) + InstanceCount(1) + Flags(1)"""
    out = []
    for i in range(0, len(buf) - 19, 20):
        e = buf[i:i + 20]
        g = A.guid_str(e[0:16])
        obj = struct.unpack_from("<H", e, 16)[0]
        inst = e[18]
        flags = e[19]
        out.append({"offset": i, "guid": g, "object_id": obj,
                    "instance_count": inst, "flags": flags,
                    "guid_hex": " ".join("%02X" % c for c in e[0:16])})
    return out


def name_freq(data, start, end, keys=POWER_KEYS):
    """表内 4 字符 NameSeg 扫描 + 首次出现偏移"""
    toks = A.scan_name_tokens(data, start, end)
    freq = Counter()
    first = {}
    for off, s in toks:
        freq[s] += 1
        first.setdefault(s, off)
    hits = [(s, freq[s], first[s]) for s in freq if any(k in s for k in keys)]
    hits.sort(key=lambda x: (-x[1], x[0]))
    return hits, len(toks)


def t1wr_map(dsdt, data, known):
    """从 \\_SB.INOU.T1WR 方法体里抽 (cmd, field) 对应关系 (启发式:
    找 If(LEqual(Arg0, cmd)) 之后第一个 Store 的目标 NameSeg)"""
    bym = {m["path"]: m for m in dsdt.method_bodies}
    m = bym.get("\\_SB.INOU.T1WR")
    if not m:
        return []
    raw = data[m["start"]:m["end"]]
    out = []
    i = 0
    while i < len(raw) - 6:
        if raw[i] == 0x93 and raw[i + 1] == 0x68:      # LEqual(Arg0, const)
            j = i + 2
            cmd = None
            if raw[j] == 0x0A:
                cmd = raw[j + 1]
                j += 2
            elif raw[j] == 0x0B:
                cmd = int.from_bytes(raw[j + 1:j + 3], "little")
                j += 3
            if cmd is not None:
                got = None
                for k in range(j, min(j + 120, len(raw) - 8)):
                    if raw[k] == 0x70:                 # Store
                        for off, tok in A.scan_name_tokens(
                                data, m["start"] + k + 1,
                                min(m["end"], m["start"] + k + 48)):
                            if tok in known:
                                got = tok
                                break
                        if got:
                            break
                out.append({"cmd": cmd, "field": got,
                            "offset": m["start"] + i})
        i += 1
    # 去重保序
    seen = set()
    uniq = []
    for r in out:
        k = (r["cmd"], r["field"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=".")
    ap.add_argument("--out", default="acpi_report.txt")
    args = ap.parse_args(argv)

    ddir = args.dir
    dsdt_data, dsdt_hdr, dsdt = parse_table(os.path.join(ddir, "tables", "DSDT.bin"))
    ssdt_path = os.path.join(ddir, "tables", "SSDT.bin")
    ssdt = None
    if os.path.exists(ssdt_path):
        ssdt_data, ssdt_hdr, ssdt = parse_table(ssdt_path)

    L = []
    a = L.append
    a("# ACPI 命名空间分析报告 (只解析命名空间, 方法体按 PkgLength 跳过)")
    a("")
    a("DSDT: %s rev%d  %dB  OEM=%s/%s  creator=%s  节点=%d 设备=%d 方法=%d region=%d field=%d 解析告警=%d"
      % (dsdt_hdr["signature"], dsdt_hdr["revision"], dsdt_hdr["length"],
         dsdt_hdr["oemid"], dsdt_hdr["oem_table_id"].strip(),
         dsdt_hdr["creator_id"], len(dsdt.nodes),
         sum(1 for n in dsdt.nodes if n["kind"] == "Device"),
         sum(1 for n in dsdt.nodes if n["kind"] == "Method"),
         len(dsdt.regions), len(dsdt.fields), len(dsdt.errors)))
    if ssdt:
        a("SSDT: %s rev%d  %dB  OEM=%s/%s  节点=%d 设备=%d 方法=%d region=%d field=%d 解析告警=%d"
          % (ssdt_hdr["signature"], ssdt_hdr["revision"], ssdt_hdr["length"],
             ssdt_hdr["oemid"], ssdt_hdr["oem_table_id"].strip(), len(ssdt.nodes),
             sum(1 for n in ssdt.nodes if n["kind"] == "Device"),
             sum(1 for n in ssdt.nodes if n["kind"] == "Method"),
             len(ssdt.regions), len(ssdt.fields), len(ssdt.errors)))
    a("")

    # ---------------- A. EC 设备
    a("## A. EC 设备 与 OperationRegion")
    a("")
    ecs = [n for n in dsdt.nodes if n["kind"] == "Device" and
           any(k in n["path"] for k in ("EC0", "H_EC", "ECDV"))]
    ec_hid = {}
    for n in dsdt.nodes:
        if n["kind"] == "Name" and n["path"].endswith("._HID"):
            ec_hid[n["path"][:-5]] = n.get("value_preview", "")
    for n in ecs:
        a("- 设备: `%s`   _HID = %s" % (n["path"], ec_hid.get(n["path"], "(未在本表定义)")))
    for n in dsdt.nodes:
        if n["kind"] == "Name" and n["path"].endswith("._HID"):
            v = n.get("value_preview", "")
            if "PNP0C09" in v:
                a("- PNP0C09 (EC) 命中: `%s` 值=%s" % (n["path"], v))
    a("")
    a("EC 相关 OperationRegion (region space = 3 / EmbeddedControl):")
    for rn in ec_regions(dsdt):
        r = dsdt.regions[rn]
        nf = sum(1 for f in dsdt.fields if f["region"] == rn)
        a("- `%s`  space=%s(%d)  base=%s  length=%s  命名域=%d  @0x%05X"
          % (rn, r["space_name"], r["space"], A.fmt_num(r["offset"]),
             A.fmt_num(r["length"]), nf, r["node_offset"]))
    for rn in ec_regions(dsdt):
        r = dsdt.regions[rn]
        if not isinstance(r["length"], int):
            continue
        mx = max((f["bit_offset"] + f["width_bits"]) for f in dsdt.fields
                 if f["region"] == rn)
        a("- `%s` 字段表覆盖 0..%d bit (%.1f 字节), region 声明 %d 字节 -> %s"
          % (rn, mx, mx / 8.0, r["length"],
             "一致" if mx <= r["length"] * 8 else "字段超出 region 声明长度!"))
    a("")

    # ---------------- B. 功耗/风扇相关 EC 字段
    a("## B. EC 字段表里与 功耗/风扇 相关的字段")
    a("")
    refs = field_refs(dsdt)
    power_fields = []
    for f in dsdt.fields:
        if not is_ec_field(dsdt, f):
            continue
        nm = f["field_name_disp"]
        if any(k in nm for k in ("PL1", "PL2", "PL3", "PL4", "TDP", "TURB",
                                 "TCC", "TCOS", "FAN", "TEMP", "THOT", "THRM",
                                 "XHPP", "EIST", "MDTP", "VGTP", "FGPT",
                                 "DBST", "DBEN", "APC", "SMAP", "PWR")):
            power_fields.append(f)
    power_fields.sort(key=lambda f: f["bit_offset"])
    a("| byte | bit | width | field | 路径 | DSDT 方法引用 |")
    a("|---|---|---|---|---|---|")
    for f in power_fields:
        rs = refs.get(f["field_name_disp"]) or refs.get(f["field_name"]) or []
        rr = ", ".join(sorted({r[0] for r in rs})) or "-"
        a("| %d (0x%02X) | %d | %d | %s | `%s` | %s |"
          % (f["byte_offset"], f["byte_offset"], f["bit_in_byte"],
             f["width_bits"], f["field_name_disp"], f["path"], rr))
    a("")

    # ---------------- B2. ECMG 内存窗口
    a("### B2. EC 设备下的 ECMG 内存窗口 (非 IO/EC, 是 MMIO)")
    a("")
    for k, v in sorted(dsdt.regions.items()):
        if "EC0" in k:
            a("- `%s`  %s(%d)  base=%s (0x%X)  length=%s"
              % (k, v["space_name"], v["space"], A.fmt_num(v["offset"]),
                 v["offset"] if isinstance(v["offset"], int) else 0,
                 A.fmt_num(v["length"])))
    a("")
    ecmg = [f for f in dsdt.fields
            if dsdt.regions.get(f["region"], {}).get("space") == 0
            and "EC0" in f["region"]]
    a("ECMG 窗口里与 功耗/风扇 相关的字段 (%d 个):" % len(ecmg))
    a("")
    a("| byte | bit | width | field | 路径 |")
    a("|---|---|---|---|---|")
    for f in sorted(ecmg, key=lambda x: x["bit_offset"]):
        nm = f["field_name_disp"]
        if any(k in nm for k in ("APL", "APTC", "APTN", "CTWA", "DB", "CPUA",
                                 "WHMS", "CGCT", "CTVA", "FFAN", "PDIN",
                                 "OCPL", "CGLM", "MXDB", "MIDB", "TPID")):
            a("| %d | %d | %d | %s | `%s` |"
              % (f["byte_offset"], f["bit_in_byte"], f["width_bits"], nm, f["path"]))
    a("")
    known = {f["field_name_disp"] for f in dsdt.fields}
    known |= {n["path"].split(".")[-1] for n in dsdt.nodes
              if n["kind"] == "External" and "NPCF" in n["path"]}
    tmap = t1wr_map(dsdt, dsdt_data, known)
    a("`\\_SB.INOU.T1WR(Arg0=命令, Arg1=值, Arg2=附加)` 命令分发表 (启发式抽取, %d 条):"
      % len(tmap))
    a("")
    a("| Arg0 | 目标字段 | LEqual 位置 |")
    a("|---|---|---|")
    for r in tmap:
        a("| 0x%02X (%d) | `%s` | 0x%05X |"
          % (r["cmd"], r["cmd"], r["field"] or "?", r["offset"]))
    a("")
    a("### B3. EC 命令通路 PLIM / ALIB")
    a("")
    bym2 = {m["path"]: m for m in dsdt.method_bodies}
    for mp in ("\\_SB.PCI0.SBRG.EC0.PLIM",):
        m = bym2.get(mp)
        if m:
            raw = dsdt_data[m["start"]:m["end"]]
            a("- `%s(Arg0, Arg1)` body 0x%X..0x%X:" % (mp, m["start"], m["end"]))
            a("  `%s`" % " ".join("%02X" % c for c in raw))
            a("  解: CreateWordField(XX11,0,SSZE)/CreateByteField(XX11,2,SMUF)/"
              "CreateDWordField(XX11,3,SMUD); Store(7,SSZE); Store(Arg0,SMUF); "
              "Store(Arg1,SMUD); ALIB(0x0C, XX11)")
    a("- `\\_SB.ALIB` 在本 DSDT 中没有定义 (只有调用) -> 定义在未 dump 的 SSDT 里")
    a("- 调用 ALIB 的方法: " + ", ".join(
        "`%s`" % m["path"] for m in dsdt.method_bodies
        if any(t["seg"] == "ALIB" for t in m["tokens"])))
    a("")

    # ---------------- C. _DSM / PNP0C14 / _WDG
    a("## C. _DSM 与 ACPI-WMI (PNP0C14 / _WDG)")
    a("")
    a("_DSM 方法 (所属设备路径):")
    for n in dsdt.nodes:
        if n["kind"] == "Method" and n["path"].endswith("._DSM"):
            owner = n["path"].rsplit(".", 1)[0]
            a("- `%s`  (设备 `%s`, %d 参数, @0x%05X)"
              % (n["path"], owner, n["args"], n["offset"]))
    a("")
    wmi_devs = []
    for n in dsdt.nodes:
        if n["kind"] == "Name" and n["path"].endswith("._HID"):
            if "PNP0C14" in n.get("value_preview", ""):
                wmi_devs.append(n["path"].rsplit(".", 1)[0])
    a("PNP0C14 (ACPI-WMI mapper) 设备: %s"
      % (", ".join("`%s`" % x for x in wmi_devs) if wmi_devs else "未发现"))
    a("")
    for dev in wmi_devs:
        for n in dsdt.nodes:
            if n["kind"] == "Name" and n["path"] == dev + "._WDG":
                raw = n.get("value_raw_hex")
                a("`%s._WDG` 原始值: %s" % (dev, n.get("value_preview")))
                # 取 buffer 数据: 重新解析该 Name 的值
                off = n.get("value_at")
                if off:
                    sub = A.AmlParser(dsdt_data, off, min(len(dsdt_data), off + 4096))
                    try:
                        kind, val, _ = sub.parse_dataobject()
                        if kind == "buffer":
                            a("")
                            a("| # | offset | GUID | ObjectId | Instances | Flags |")
                            a("|---|---|---|---|---|---|")
                            for i, e in enumerate(guid_table(val)):
                                a("| %d | 0x%02X | `%s` | 0x%04X | %d | 0x%02X |"
                                  % (i, e["offset"], e["guid"], e["object_id"],
                                     e["instance_count"], e["flags"]))
                            a("")
                            a("GUID 十六进制 (按 _WDG 里的原始字节序):")
                            for i, e in enumerate(guid_table(val)):
                                a("  %2d  %s  obj=0x%04X inst=%d flags=0x%02X"
                                  % (i, e["guid_hex"], e["object_id"],
                                     e["instance_count"], e["flags"]))
                    except Exception as exc:
                        a("  (buffer 二次解析失败: %s)" % exc)
            if n["kind"] == "Method" and n["path"] in (
                    dev + "._WDG", dev + ".WMBA", dev + ".WQBA", dev + ".WSBA",
                    dev + ".WED0"):
                a("`%s` 存在: %s (%d 参数)"
                  % (n["path"], n["kind"], n.get("args", 0)))
    a("")
    wdg_methods = [n["path"] for n in dsdt.nodes
                   if n["kind"] == "Method" and any(
                       seg in n["path"].split(".")[-1]
                       for seg in ("WDG", "WQBA", "WSBA", "WMBA", "WED"))]
    a("WMI 相关方法: %s" % (", ".join("`%s`" % x for x in wdg_methods) or "-"))
    a("")

    # ---------------- D. ThermalZone
    a("## D. ThermalZone 与 _TMP 来源")
    a("")
    bym = {m["path"]: m for m in dsdt.method_bodies}
    ec_names = {}
    for f in dsdt.fields:
        if is_ec_field(dsdt, f):
            ec_names[f["field_name_disp"]] = f
    for n in dsdt.nodes:
        if n["kind"] != "ThermalZone":
            continue
        a("- ThermalZone `%s`  @0x%05X" % (n["path"], n["offset"]))
        kids = [x for x in dsdt.nodes
                if x["path"].startswith(n["path"] + ".") and x["kind"] == "Method"]
        for k in kids:
            m = bym.get(k["path"])
            toks = [t["seg"] for t in m["tokens"]] if m else []
            used = [t for t in toks if t in ec_names]
            a("  - `%s` args=%d body=0x%X..0x%X  引用 EC 字段: %s"
              % (k["path"], k["args"], k["body_start"], k["body_end"],
                 ", ".join(used) if used else "-"))
            if m:
                raw = dsdt_data[m["start"]:m["end"]]
                a("    字节: %s" % " ".join("%02X" % c for c in raw))
                # 常量抽取
                consts = []
                i = 0
                while i < len(raw) - 1:
                    if raw[i] == 0x0A:
                        consts.append(("Byte", raw[i + 1])); i += 2; continue
                    if raw[i] == 0x0B and i + 2 < len(raw):
                        consts.append(("Word", int.from_bytes(raw[i + 1:i + 3], "little"))); i += 3; continue
                    if raw[i] == 0x0C and i + 4 < len(raw):
                        consts.append(("DWord", int.from_bytes(raw[i + 1:i + 5], "little"))); i += 5; continue
                    i += 1
                interesting = [c for c in consts if 2000 <= c[1] <= 5000 or c[1] in (10, 100)]
                a("    常量(可能温度): %s" % ", ".join(
                    "%s(0x%X=%d)" % (k2, v, v) for k2, v in interesting))
        a("")

    # ---------------- E. NameSeg 频次
    a("## E. 与 电源/风扇 相关的 4 字符 NameSeg 频次 (含首次出现偏移)")
    a("")
    hits, total = name_freq(dsdt_data, 36, len(dsdt_data))
    a("表内共扫到 %d 个 4 字符 NameSeg 实例; 命中关键词的:" % total)
    a("")
    a("| NameSeg | 次数 | 首次偏移 |")
    a("|---|---|---|")
    for s, c, o in hits:
        a("| `%s` | %d | 0x%05X |" % (s, c, o))
    a("")

    # ---------------- 额外: SMAP / APC
    a("## F. SMAP / APC 及 PLx 相关名字")
    a("")
    for key in ("SMAP", "APC", "APL1", "APL4", "APTC", "APTN", "DBST", "DBEN",
                "WHMS", "CPUA", "CGCT", "CTWA", "DBD1", "DBD2"):
        nodes = [n for n in dsdt.nodes if key in n["path"]]
        flds = [f for f in dsdt.fields if key in f["field_name_disp"]]
        refs_ = [m["path"] for m in dsdt.method_bodies
                 if any(t["seg"].startswith(key[:4]) for t in m["tokens"])]
        a("- `%s`: 命名空间节点=%d, Field=%d, 方法引用=%s"
          % (key, len(nodes), len(flds),
             ", ".join("`%s`" % x for x in refs_[:8]) or "-"))
        for f in flds:
            a("    field `%s` byte=%d bit=%d width=%d"
              % (f["path"], f["byte_offset"], f["bit_in_byte"], f["width_bits"]))
        for n in nodes[:6]:
            if n["kind"] in ("Method", "Device", "OperationRegion"):
                a("    %s `%s` @0x%05X %s" % (n["kind"], n["path"], n["offset"],
                                              n.get("value_preview", "")))
    a("")

    # 额外: SSDT 里的 EC/WMI
    if ssdt:
        a("## G. SSDT 概况 (AMD AmdTable)")
        a("")
        for rn, r in sorted(ssdt.regions.items()):
            a("- region `%s` %s off=%s len=%s" % (rn, r["space_name"],
                                                  A.fmt_num(r["offset"]),
                                                  A.fmt_num(r["length"])))
        a("")
        a("- 设备: " + ", ".join("`%s`" % n["path"] for n in ssdt.nodes
                                 if n["kind"] == "Device"))
        a("")

    txt = "\n".join(L) + "\n"
    with open(os.path.join(ddir, args.out), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(txt)
    sys.stdout.write(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
