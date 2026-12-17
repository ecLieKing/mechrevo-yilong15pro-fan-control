#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aml_ns.py -- 只解析 ACPI 命名空间 (namespace-only) 的最小 AML 解析器

设计目标（刻意不做的事）:
  * 不做完整 AML 反编译: 不解析方法体内的 opcode 流, 方法体/If/Else/While 用 PkgLength 整体跳过
  * 不解析表达式语义, 只关心: Scope / Device / Method / Name / OperationRegion / Field /
    IndexField / BankField / ThermalZone / PowerRes / Processor / External / Alias
  * 方法体内的"名字引用"用原始字节扫描 (启发式) 得到, 够用来判断 _TMP 读了哪个 EC 字段

用法:
  python aml_ns.py --in C:\\AI\\DSH\\work\\acpi\\tables\\DSDT.bin --prefix dsdt --outdir C:\\AI\\DSH\\work\\acpi
  python aml_ns.py --in SSDT.bin --prefix ssdt --outdir . --no-ec

产物:
  <prefix>_namespace.txt   可读树状 + 设备/方法/Field/Name 列表
  <prefix>_ns.json         结构化结果 (给 aml_report.py 用)
  ec_fields.txt            (prefix=dsdt 或 --ec 时) EC Region 字段表
"""

import sys, os, json, argparse, struct

HEADER_LEN = 36

# ---------------------------------------------------------------- 常量表
SPACE_TYPES = {
    0x00: "SystemMemory", 0x01: "SystemIO", 0x02: "PCI_Config",
    0x03: "EmbeddedControl", 0x04: "SMBus", 0x05: "SystemCMOS",
    0x06: "PciBarTarget", 0x07: "IPMI", 0x08: "GeneralPurposeIo",
    0x09: "GenericSerialBus", 0x0A: "PCC", 0x7F: "FFixedHW",
}
ACCESS_TYPES = {0: "AnyAcc", 1: "ByteAcc", 2: "WordAcc", 3: "DWordAcc",
                4: "QWordAcc", 5: "BufferAcc"}
UPDATE_RULES = {0: "Preserve", 1: "WriteAsOnes", 2: "WriteAsZeros"}
LOCK_RULES = {0: "NoLock", 1: "Lock"}

K_SCOPE, K_DEVICE, K_METHOD, K_NAME, K_REGION, K_FIELD, K_TZ, K_PWR, K_PROC, K_EXT, K_ALIAS = (
    "Scope", "Device", "Method", "Name", "OperationRegion", "Field",
    "ThermalZone", "PowerResource", "Processor", "External", "Alias")

FIELD_KIND = {0x81: "Field", 0x86: "IndexField", 0x87: "BankField"}

# TermArg 表达式的操作数个数 (含 Target), 用于跳过偏移/长度里的表达式
OP_ARGS = {
    0x70: 2,  # Store
    0x71: 1,  # RefOf
    0x72: 3,  # Add
    0x73: 3,  # Concat
    0x74: 3,  # Subtract
    0x75: 1,  # Increment
    0x76: 1,  # Decrement
    0x77: 3,  # Multiply
    0x78: 4,  # Divide
    0x79: 3,  # ShiftLeft
    0x7A: 3,  # ShiftRight
    0x7B: 3,  # And
    0x7C: 3,  # Nand
    0x7D: 3,  # Or
    0x7E: 3,  # Nor
    0x7F: 3,  # Xor
    0x80: 2,  # Not
    0x81: 2,  # FindSetLeftBit
    0x82: 2,  # FindSetRightBit
    0x83: 1,  # DerefOf
    0x84: 3,  # ConcatRes
    0x85: 3,  # Mod
    0x86: 2,  # Notify
    0x87: 1,  # SizeOf
    0x88: 3,  # Index
    0x89: 6,  # Match
    0x8E: 1,  # ObjectType
    0x90: 2,  # LAnd
    0x91: 2,  # LOr
    0x92: 1,  # LNot
    0x93: 2,  # LEqual
    0x94: 2,  # LGreater
    0x95: 2,  # LLess
    0x96: 2,  # ToBuffer
    0x97: 2,  # ToDecimalString
    0x98: 2,  # ToHexString
    0x99: 2,  # ToInteger
    0x9C: 3,  # ToString
    0x9D: 2,  # CopyObject
    0x9E: 4,  # Mid
    0x9F: 0,  # Continue
    0xA3: 0,  # Noop
    0xA4: 1,  # Return
    0xA5: 0,  # Break
    0xCC: 0,  # BreakPoint
}


class AmlError(Exception):
    pass


def is_lead_name_char(b):
    return b == 0x5F or 0x41 <= b <= 0x5A          # '_' | 'A'-'Z'


def is_name_char(b):
    return is_lead_name_char(b) or 0x30 <= b <= 0x39   # + '0'-'9'


def seg_display(seg):
    """ASL 惯例: 去掉尾部 '_' 填充, 保留前导 '_'  (EC0_ -> EC0, _SB_ -> _SB)"""
    if not seg:
        return seg
    s = seg.rstrip("_")
    return s if s else seg


def display_path(segs):
    if not segs:
        return "\\"
    return "\\" + ".".join(seg_display(s) for s in segs)


def eisa_id_to_str(value):
    """ACPI DWord 里的 EISA ID (PNP0C09 之类) 解码, 同 ACPICA AcpiExEisaIdToString"""
    value &= 0xFFFFFFFF
    c1 = 0x40 + ((value >> 26) & 0x1F)
    c2 = 0x40 + ((value >> 21) & 0x1F)
    c3 = 0x40 + ((value >> 16) & 0x1F)
    if all(0x41 <= c <= 0x5A for c in (c1, c2, c3)):
        return "%c%c%c%04X" % (c1, c2, c3, value & 0xFFFF)
    return None


def eisa_variants(value):
    """本机 dump 里的 EISAID 是"大端书写"的 (41 D0 0C 09 而不是 09 0C D0 41),
    所以两个字节序都试一遍, 返回所有看起来合法的 ID。"""
    out = []
    v = value & 0xFFFFFFFF
    a = eisa_id_to_str(v)
    if a:
        out.append(a)
    sw = int.from_bytes(v.to_bytes(4, "little"), "big")
    b = eisa_id_to_str(sw)
    if b and b not in out:
        out.append(b)
    return out


def eisa_best(value):
    """优先返回看起来像标准 PNP/ACPI/APPLE id 的那个写法"""
    vs = eisa_variants(value)
    for v in vs:
        if v.startswith(("PNP", "ACPI", "APP", "AMD", "INT", "MSF", "PNP")):
            return v
    return vs[0] if vs else None


def guid_str(b):
    """Windows GUID 结构 (Data1/2/3 小端, Data4 原样) -> 字符串"""
    if len(b) < 16:
        return None
    d1 = struct.unpack_from("<I", b, 0)[0]
    d2 = struct.unpack_from("<H", b, 4)[0]
    d3 = struct.unpack_from("<H", b, 6)[0]
    d4 = b[8:16]
    return "{%08X-%04X-%04X-%02X%02X-%s}" % (
        d1, d2, d3, d4[0], d4[1], "".join("%02X" % x for x in d4[2:8]))


# ---------------------------------------------------------------- 解析器
class AmlParser(object):
    def __init__(self, data, offset=HEADER_LEN, limit=None, verbose=False):
        self.data = data
        self.start = offset
        self.pos = offset
        self.end = len(data) if limit is None else min(limit, len(data))
        self.verbose = verbose

        self.scope = []                 # 当前作用域 (原始 4 字符 seg 列表)
        self.nodes = []
        self.fields = []
        self.regions = {}               # display_path -> region dict
        self.errors = []
        self.skipped_blocks = []
        self.method_bodies = []         # {path, start, end}

    # -------- 低层读取
    def u8(self):
        if self.pos >= self.end:
            raise AmlError("EOF at 0x%X" % self.pos)
        v = self.data[self.pos]
        self.pos += 1
        return v

    def peek(self):
        if self.pos >= self.end:
            raise AmlError("EOF(peek) at 0x%X" % self.pos)
        return self.data[self.pos]

    def uN(self, n):
        if self.pos + n > self.end:
            raise AmlError("EOF(%d) at 0x%X" % (n, self.pos))
        v = int.from_bytes(self.data[self.pos:self.pos + n], "little")
        self.pos += n
        return v

    def pkg_length(self):
        """返回 (value, nbytes)。value 含 PkgLength 自身字节数 (ACPI 语义)"""
        start = self.pos
        if start >= self.end:
            raise AmlError("EOF(pkglen) at 0x%X" % start)
        lead = self.data[start]
        cnt = lead >> 6
        if cnt == 0:
            self.pos = start + 1
            return lead & 0x3F, 1
        if start + cnt >= self.end:
            raise AmlError("pkglen truncated at 0x%X" % start)
        val = lead & 0x0F
        for i in range(cnt):
            val |= self.data[start + 1 + i] << (4 + 8 * i)
        self.pos = start + 1 + cnt
        return val, self.pos - start

    def pkg_begin(self):
        """从当前 pos (必须是 PkgLength 的第一个字节) 读 PkgLength, 返回 (start, end)"""
        start = self.pos
        val, _ = self.pkg_length()
        end = start + val
        if end > self.end:
            raise AmlError("pkg end 0x%X beyond table end 0x%X (pkglen=%d at 0x%X)"
                           % (end, self.end, val, start))
        return start, end

    # -------- NameString
    def parse_namestring(self):
        at = self.pos
        root, parents, segs = False, 0, []
        b = self.peek()
        if b == 0x5C:                      # RootChar '\'
            root = True
            self.pos += 1
        else:
            while self.peek() == 0x5E:     # ParentPrefixChar '^'
                parents += 1
                self.pos += 1
        b = self.peek()
        if b == 0x00:                      # NullName
            self.pos += 1
        elif b == 0x2E:                    # DualNamePrefix
            self.pos += 1
            segs.append(self.read_seg())
            segs.append(self.read_seg())
        elif b == 0x2F:                    # MultiNamePrefix
            self.pos += 1
            n = self.u8()
            if n == 0:
                raise AmlError("MultiNamePrefix with 0 segs at 0x%X" % self.pos)
            for _ in range(n):
                segs.append(self.read_seg())
        elif is_lead_name_char(b):
            segs.append(self.read_seg())
        else:
            raise AmlError("bad NameString lead 0x%02X at 0x%X" % (b, self.pos))
        raw = self.data[at:self.pos]
        return {"segs": segs, "root": root, "parents": parents,
                "raw": raw, "at": at}

    def read_seg(self):
        if self.pos + 4 > self.end:
            raise AmlError("NameSeg truncated at 0x%X" % self.pos)
        b = self.data[self.pos:self.pos + 4]
        if not (is_lead_name_char(b[0]) and all(is_name_char(c) for c in b[1:])):
            raise AmlError("bad NameSeg %r at 0x%X" % (bytes(b), self.pos))
        self.pos += 4
        return b.decode("ascii")

    def resolve(self, ns):
        if ns["root"]:
            base = []
        elif ns["parents"]:
            base = self.scope[:max(0, len(self.scope) - ns["parents"])]
        else:
            base = list(self.scope)
        return base + list(ns["segs"])

    # -------- 数据对象 (只为主机侧 Name 取值服务)
    def parse_dataobject(self, depth=0):
        """返回 (kind, value, raw_bytes)。kind in int/str/buffer/package/name/revision"""
        if depth > 8:
            raise AmlError("dataobject nesting too deep at 0x%X" % self.pos)
        at = self.pos
        op = self.peek()
        if op == 0x00:
            self.pos += 1
            return ("int", 0, self.data[at:self.pos])
        if op == 0x01:
            self.pos += 1
            return ("int", 1, self.data[at:self.pos])
        if op == 0xFF:
            self.pos += 1
            return ("int", 0xFFFFFFFFFFFFFFFF, self.data[at:self.pos])
        if op == 0x0A:
            self.pos += 1
            return ("int", self.u8(), self.data[at:self.pos])
        if op == 0x0B:
            self.pos += 1
            return ("int", self.uN(2), self.data[at:self.pos])
        if op == 0x0C:
            self.pos += 1
            return ("int", self.uN(4), self.data[at:self.pos])
        if op == 0x0E:
            self.pos += 1
            return ("int", self.uN(8), self.data[at:self.pos])
        if op == 0x0D:                      # String
            self.pos += 1
            s = self.pos
            while self.pos < self.end and self.data[self.pos] != 0:
                self.pos += 1
            txt = self.data[s:self.pos].decode("latin-1")
            self.pos += 1
            return ("str", txt, self.data[at:self.pos])
        if op == 0x11:                      # Buffer
            self.pos += 1                   # 先跳过 opcode, pkg_begin 从 PkgLength 字节开始
            s, e = self.pkg_begin()
            size = None
            try:
                sk, sv, _ = self.parse_dataobject(depth + 1)
                if sk == "int":
                    size = sv
            except AmlError:
                pass
            if size is not None and self.pos + size <= e:
                buf = self.data[self.pos:self.pos + size]
            else:
                buf = self.data[self.pos:e]
            self.pos = e
            return ("buffer", buf, self.data[at:e])
        if op in (0x12, 0x13):              # Package / VarPackage
            self.pos += 1                   # 同上
            s, e = self.pkg_begin()
            elems = []
            if op == 0x12:
                self.u8()                   # NumElements
            else:
                try:
                    self.parse_dataobject(depth + 1)
                except AmlError:
                    pass
            while self.pos < e:
                try:
                    elems.append(self.parse_dataobject(depth + 1))
                except AmlError:
                    break
            self.pos = e
            return ("package", elems, self.data[at:e])
        if is_lead_name_char(op) or op in (0x5C, 0x5E, 0x2E, 0x2F):
            ns = self.parse_namestring()
            return ("name", ns, self.data[at:self.pos])
        if op == 0x5B:
            self.pos += 1
            ext = self.u8()
            if ext == 0x30:                 # RevisionOp
                return ("revision", 2, self.data[at:self.pos])
            raise AmlError("unsupported extended dataobject 0x5B%02X at 0x%X"
                           % (ext, at))
        raise AmlError("unsupported dataobject opcode 0x%02X at 0x%X" % (op, at))

    def dataobject_preview(self, kind, value):
        if kind == "int":
            v = value
            extra = ""
            if 0 < v <= 0xFFFFFFFF:
                vs = eisa_variants(v)
                best = eisa_best(v)
                if best:
                    raw = eisa_id_to_str(v)
                    if raw and best != raw:
                        extra = "  /* %s  (byte-swapped EISAID) */" % best
                    else:
                        extra = "  /* %s */" % best
            return "0x%X%s" % (v if v != 0xFFFFFFFFFFFFFFFF else -1, extra)
        if kind == "str":
            return '"%s"' % value
        if kind == "buffer":
            head = " ".join("%02X" % c for c in value[:16])
            more = " ...(%d bytes)" % len(value) if len(value) > 16 else ""
            return "Buffer(%d){%s%s}" % (len(value), head, more)
        if kind == "package":
            return "Package[%d]" % len(value)
        if kind == "name":
            return display_path(self.resolve(value))
        if kind == "revision":
            return "_REV"
        return "?"

    # -------- 顶层 term 分派
    def parse_termlist(self, stop):
        while self.pos < stop:
            p0 = self.pos
            try:
                self.parse_term(stop)
            except AmlError as exc:
                self.errors.append((p0, str(exc)))
                if self.verbose:
                    sys.stderr.write("  ! resync @0x%X: %s\n" % (p0, exc))
                self.pos = p0 + 1
            if self.pos <= p0:              # 保证前进
                self.pos = p0 + 1

    def add_node(self, kind, segs, **kw):
        path = display_path(segs)
        node = {"kind": kind, "path": path, "segs": list(segs),
                "depth": len(segs), "offset": kw.pop("offset", None)}
        node.update(kw)
        self.nodes.append(node)
        return node

    def parse_term(self, stop):
        off = self.pos
        op = self.u8()

        if op == 0x08:                              # NameOp
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            kind, value, raw = self.parse_dataobject()
            self.add_node(K_NAME, segs, offset=off, value_kind=kind,
                          value=(value if not isinstance(value, (bytes, bytearray))
                                 else None),
                          value_preview=self.dataobject_preview(kind, value),
                          value_raw_hex=(raw.hex() if len(raw) <= 1024 else None),
                          value_at=off + 1 + len(ns["raw"]))
            return

        if op == 0x10:                              # ScopeOp
            s, e = self.pkg_begin()
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            self.add_node(K_SCOPE, segs, offset=off, start=s, end=e)
            saved = self.scope
            self.scope = segs
            self.parse_termlist(e)
            self.scope = saved
            self.pos = e
            return

        if op == 0x14:                              # MethodOp
            s, e = self.pkg_begin()
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            flags = self.u8()
            body = self.pos
            self.add_node(K_METHOD, segs, offset=off, start=s, end=e,
                          args=flags & 0x07, serialized=(flags >> 3) & 1,
                          synclevel=(flags >> 4) & 0x0F,
                          body_start=body, body_end=e, body_len=max(0, e - body))
            self.method_bodies.append({"path": display_path(segs),
                                       "start": body, "end": e})
            self.pos = e                        # 方法体整体跳过
            return

        if op == 0x15:                              # ExternalOp
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            otype = self.u8()
            argc = self.u8()
            self.add_node(K_EXT, segs, offset=off, obj_type=otype, args=argc)
            return

        if op in (0x8A, 0x8B, 0x8C, 0x8D, 0x8F):    # CreateDWord/Word/Byte/Bit/QWordField
            width = {0x8A: 32, 0x8B: 16, 0x8C: 8, 0x8D: 1, 0x8F: 64}[op]
            sk, sv, _ = self.parse_dataobject()     # SourceBuffer
            src = display_path(self.resolve(sv)) if sk == "name" else sk
            ik, iv, _ = self.parse_dataobject()     # BitIndex/TermArg
            idx = iv if ik == "int" else ("name:" + display_path(self.resolve(iv))
                                         if ik == "name" else "?")
            ns = self.parse_namestring()
            self.add_node(K_NAME, self.resolve(ns), offset=off,
                          value_kind="createfield", value=None,
                          value_preview="Create%sField(%s, %s)" % (
                              {32: "DWord", 16: "Word", 8: "Byte", 1: "Bit",
                               64: "QWord"}[width], src, iv if isinstance(iv, int)
                              else idx),
                          value_raw_hex=None, value_at=None,
                          src=src, src_bit_index=idx, field_width=width)
            return

        if op == 0x06:                              # AliasOp
            src = self.parse_namestring()
            dst = self.parse_namestring()
            self.add_node(K_ALIAS, self.resolve(dst), offset=off,
                          alias_of=display_path(self.resolve(src)))
            return

        if op in (0xA0, 0xA1, 0xA2):                # If / Else / While (方法体外)
            s, e = self.pkg_begin()
            kind = {0xA0: "If", 0xA1: "Else", 0xA2: "While"}[op]
            self.skipped_blocks.append({"kind": kind, "start": s, "end": e,
                                        "offset": off})
            # 先记录, 再尽力解析: If/While 吃掉 Predicate 后把余下当 TermList
            save_pos = self.pos
            ok = False
            try:
                if op != 0xA1:
                    self.parse_dataobject()         # Predicate
                saved = self.scope
                self.parse_termlist(e)
                self.scope = saved
                ok = True
            except AmlError:
                ok = False
            if not ok:
                self.pos = e
            return

        if op == 0x5B:                              # ExtOpPrefix
            ext = self.u8()
            self.parse_ext_term(ext, off, stop)
            return

        raise AmlError("unknown top-level opcode 0x%02X at 0x%X" % (op, off))

    def parse_ext_term(self, ext, off, stop):
        if ext == 0x82:                             # DeviceOp
            s, e = self.pkg_begin()
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            self.add_node(K_DEVICE, segs, offset=off, start=s, end=e)
            saved = self.scope
            self.scope = segs
            self.parse_termlist(e)
            self.scope = saved
            self.pos = e
            return

        if ext == 0x83:                             # ProcessorOp
            s, e = self.pkg_begin()
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            proc_id = self.u8()
            pblk = self.uN(4)
            pblk_len = self.u8()
            self.add_node(K_PROC, segs, offset=off, start=s, end=e,
                          proc_id=proc_id, pblk=pblk, pblk_len=pblk_len)
            saved = self.scope
            self.scope = segs
            self.parse_termlist(e)
            self.scope = saved
            self.pos = e
            return

        if ext == 0x84:                             # PowerResOp
            s, e = self.pkg_begin()
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            sys_level = self.u8()
            res_order = self.uN(2)
            self.add_node(K_PWR, segs, offset=off, start=s, end=e,
                          sys_level=sys_level, res_order=res_order)
            saved = self.scope
            self.scope = segs
            self.parse_termlist(e)
            self.scope = saved
            self.pos = e
            return

        if ext == 0x85:                             # ThermalZoneOp
            s, e = self.pkg_begin()
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            self.add_node(K_TZ, segs, offset=off, start=s, end=e)
            saved = self.scope
            self.scope = segs
            self.parse_termlist(e)
            self.scope = saved
            self.pos = e
            return

        if ext == 0x80:                             # OperationRegionOp -- 注意: 没有 PkgLength
            # DefOpRegion := OpRegionOp NameString RegionSpace RegionOffset RegionLen
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            space = self.u8()
            roff = self.parse_region_arg()
            rlen = self.parse_region_arg()
            e = self.pos
            d = {"name": display_path(segs), "space": space,
                 "space_name": SPACE_TYPES.get(space, "Unknown(0x%02X)" % space),
                 "offset": roff, "length": rlen,
                 "start": off, "end": e, "node_offset": off}
            self.regions[d["name"]] = d
            self.add_node(K_REGION, segs, offset=off, start=off, end=e,
                          space=space, space_name=d["space_name"],
                          region_offset=roff, region_length=rlen)
            return

        if ext == 0x88:                             # DataRegionOp -- 也没有 PkgLength
            ns = self.parse_namestring()
            segs = self.resolve(ns)
            for _ in range(3):
                self.parse_region_arg()
            self.add_node(K_REGION, segs, offset=off, start=off, end=self.pos,
                          space=-1, space_name="DataTableRegion",
                          region_offset="?", region_length="?")
            return

        if ext in (0x81, 0x86, 0x87):               # Field / IndexField / BankField
            # Field      := 5B 81 PkgLength NameString(region) FieldFlags FieldList
            # IndexField := 5B 86 PkgLength NameString(index) NameString(data) FieldFlags FieldList
            # BankField  := 5B 87 PkgLength NameString(region) NameString(bank) BankValue FieldFlags FieldList
            s, e = self.pkg_begin()
            extra = {}
            if ext == 0x86:
                idx_ns = self.parse_namestring()
                dat_ns = self.parse_namestring()
                extra["index_name"] = display_path(self.resolve(idx_ns))
                extra["data_name"] = display_path(self.resolve(dat_ns))
                region_path = "<IndexField %s/%s>" % (extra["index_name"],
                                                      extra["data_name"])
            else:
                region_ns = self.parse_namestring()
                region_path = display_path(self.resolve(region_ns))
                if ext == 0x87:
                    bank_ns = self.parse_namestring()
                    extra["bank_name"] = display_path(self.resolve(bank_ns))
                    extra["bank_value"] = self.parse_region_arg()
            flags = self.u8()
            access = flags & 0x0F
            lock = (flags >> 4) & 1
            update = (flags >> 5) & 0x03
            self.parse_field_list(e, region_path, access, lock, update, extra,
                                  off, ext)
            self.pos = e
            return

        if ext == 0x01:                             # MutexOp (无 PkgLength)
            ns = self.parse_namestring()
            sync = self.u8()
            self.add_node(K_NAME, self.resolve(ns), offset=off,
                          value_kind="mutex", value=None,
                          value_preview="Mutex(SyncLevel=%d)" % (sync & 0x0F),
                          value_raw_hex=None, value_at=None)
            return

        if ext == 0x02:                             # EventOp
            ns = self.parse_namestring()
            self.add_node(K_NAME, self.resolve(ns), offset=off,
                          value_kind="event", value=None,
                          value_preview="Event", value_raw_hex=None,
                          value_at=None)
            return

        if ext == 0x13:                             # CreateFieldOp (无 PkgLength)
            for _ in range(3):
                self.parse_region_arg()
            ns = self.parse_namestring()
            self.add_node(K_NAME, self.resolve(ns), offset=off,
                          value_kind="createfield", value=None,
                          value_preview="CreateField", value_raw_hex=None,
                          value_at=None)
            return

        if ext == 0x32:                             # FatalOp
            self.u8()
            self.uN(4)
            self.parse_region_arg()
            return

        raise AmlError("unsupported ext opcode 0x5B%02X at 0x%X" % (ext, off))

    def skip_termarg(self, depth=0):
        """跳过任意 TermArg(含表达式)。返回 (kind, value, raw)。
        只对常量/名字给出值, 表达式返回 ('expr', opcode)。"""
        if depth > 24:
            raise AmlError("termarg nesting too deep at 0x%X" % self.pos)
        at = self.pos
        op = self.peek()
        if op in (0x00, 0x01, 0xFF, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E,
                  0x11, 0x12, 0x13):
            return self.parse_dataobject()
        if is_lead_name_char(op) or op in (0x5C, 0x5E, 0x2E, 0x2F):
            ns = self.parse_namestring()
            return ("name", ns, self.data[at:self.pos])
        if 0x60 <= op <= 0x6E or op in (0xA3, 0xCC):       # Local/Arg/Noop/BreakPoint
            self.pos += 1
            return ("op", op, self.data[at:self.pos])
        if op == 0x5B:
            self.pos += 1
            ext = self.u8()
            if ext in (0x30, 0x31, 0x33):                    # Revision/Debug/Timer
                return ("ext", ext, self.data[at:self.pos])
            if ext == 0x32:                                  # Fatal: Byte DWord TermArg
                self.u8()
                self.uN(4)
                self.skip_termarg(depth + 1)
                return ("ext", ext, self.data[at:self.pos])
            nargs = {0x12: 2, 0x1F: 6, 0x20: 2, 0x21: 2, 0x22: 2,
                     0x23: 2, 0x24: 1, 0x25: 2, 0x26: 1, 0x27: 1,
                     0x28: 2, 0x29: 2, 0x2A: 1}.get(ext)
            if nargs is None:
                raise AmlError("unsupported ext termarg 0x5B%02X at 0x%X"
                               % (ext, at))
            for _ in range(nargs):
                self.skip_termarg(depth + 1)
            return ("ext", ext, self.data[at:self.pos])
        nargs = OP_ARGS.get(op)
        if nargs is None:
            raise AmlError("unsupported termarg opcode 0x%02X at 0x%X" % (op, at))
        self.pos += 1
        for _ in range(nargs):
            self.skip_termarg(depth + 1)
        return ("expr", op, self.data[at:self.pos])

    def parse_region_arg(self):
        """OperationRegion 的 Offset/Length: 常量、名字引用, 或表达式"""
        kind, value, raw = self.skip_termarg()
        if kind == "int":
            return value
        if kind == "name":
            return display_path(self.resolve(value))
        return "<expr:0x%02X>" % value

    def parse_field_list(self, end, region_path, access, lock, update, extra,
                         node_off, ext):
        bitpos = 0
        named = 0
        while self.pos < end:
            b = self.peek()
            if b == 0x00:                            # ReservedField
                self.pos += 1
                n, _ = self.pkg_length()
                bitpos += n
            elif b == 0x01:                          # AccessField
                self.pos += 1
                self.pos += 2
            elif b == 0x03:                          # ExtendedAccessField
                self.pos += 1
                self.pos += 3
            elif b == 0x02:                          # ConnectField
                self.pos += 1
                nb = self.peek()
                if is_lead_name_char(nb) or nb in (0x5C, 0x5E, 0x2E, 0x2F):
                    self.parse_namestring()
                else:
                    self.parse_dataobject()
            elif is_lead_name_char(b):               # NamedField
                seg = self.read_seg()
                width, _ = self.pkg_length()
                if region_path == "\\":
                    full = "\\" + seg_display(seg)
                else:
                    full = region_path + "." + seg_display(seg)
                self.fields.append({
                    "field_name": seg, "field_name_disp": seg_display(seg),
                    "path": full, "region": region_path,
                    "bit_offset": bitpos,
                    "byte_offset": bitpos // 8,
                    "bit_in_byte": bitpos % 8,
                    "width_bits": width,
                    "access": ACCESS_TYPES.get(access, str(access)),
                    "lock": LOCK_RULES.get(lock, str(lock)),
                    "update": UPDATE_RULES.get(update, str(update)),
                    "kind": FIELD_KIND[ext],
                    "field_op_offset": node_off,
                })
                named += 1
                bitpos += width
            else:
                raise AmlError("bad FieldList element 0x%02X at 0x%X"
                               % (b, self.pos))
        self.add_node(K_FIELD, [], offset=node_off, region=region_path,
                      access=ACCESS_TYPES.get(access, str(access)),
                      lock=LOCK_RULES.get(lock, str(lock)),
                      update=UPDATE_RULES.get(update, str(update)),
                      total_bits=bitpos, named_fields=named, extra=extra,
                      kind_field=FIELD_KIND[ext], start=node_off, end=end)
        self.nodes[-1]["path"] = "%s(%s)" % (FIELD_KIND[ext], region_path)

    # -------- 驱动
    def parse(self):
        self.parse_termlist(self.end)
        return self

    def scan_method_bodies(self):
        out = []
        for mb in self.method_bodies:
            toks = scan_name_tokens(self.data, mb["start"], mb["end"])
            uniq = {}
            for off, s in toks:
                uniq.setdefault(s, off)
            out.append({"path": mb["path"], "start": mb["start"],
                        "end": mb["end"],
                        "tokens": [{"seg": k, "offset": v} for k, v in
                                   sorted(uniq.items(), key=lambda kv: kv[1])]})
        self.method_bodies = out
        return out


def scan_name_tokens(data, start, end):
    """在 [start,end) 里贪心扫 4 字节 ASCII NameSeg。返回 [(offset, 'ABCD'), ...]
    启发式: 不做 opcode 流解析, 可能把数据/字符串字节误当名字。
    """
    out = []
    i = start
    while i + 4 <= end:
        b = data[i]
        if is_lead_name_char(b):
            w = data[i:i + 4]
            if all(is_name_char(c) for c in w[1:]):
                out.append((i, w.decode("ascii")))
                i += 4
                continue
        i += 1
    return out


# ---------------------------------------------------------------- 表头 / 入口
def parse_header(data, path=""):
    if len(data) < HEADER_LEN:
        raise SystemExit("table too short: %s (%d bytes)" % (path, len(data)))

    def cstr(b):
        return b.split(b"\x00")[0].decode("latin-1")

    return {
        "path": path,
        "signature": cstr(data[0:4]),
        "length": struct.unpack_from("<I", data, 4)[0],
        "revision": data[8],
        "checksum": data[9],
        "oemid": cstr(data[10:16]),
        "oem_table_id": cstr(data[16:24]),
        "oem_revision": struct.unpack_from("<I", data, 24)[0],
        "creator_id": cstr(data[28:32]),
        "creator_revision": struct.unpack_from("<I", data, 32)[0],
        "file_size": len(data),
    }


def build_parser(data, hdr, verbose=False):
    limit = hdr["length"] if 0 < hdr["length"] <= len(data) else len(data)
    p = AmlParser(data, HEADER_LEN, limit, verbose=verbose)
    p.parse()
    p.scan_method_bodies()
    return p


def _json_default(o):
    if isinstance(o, (bytes, bytearray)):
        return o.hex()
    if isinstance(o, tuple):
        return list(o)
    return repr(o)


def nodes_to_json(p):
    return {
        "nodes": p.nodes,
        "fields": p.fields,
        "regions": p.regions,
        "errors": p.errors,
        "skipped_blocks": p.skipped_blocks,
        "method_bodies": p.method_bodies,
    }


def fmt_num(v):
    if isinstance(v, int):
        return "0x%X" % v
    return str(v)


# ---------------------------------------------------------------- 文本输出
def write_tree(p, hdr, path, ec_regions):
    L = []
    a = L.append
    a("=" * 108)
    a("ACPI table: %s   sig=%s  length=%d  rev=%d  OEMID=%s  TABLEID=%s  OEMREV=0x%X  CREATOR=%s"
      % (hdr["path"], hdr["signature"], hdr["length"], hdr["revision"],
         hdr["oemid"], hdr["oem_table_id"], hdr["oem_revision"], hdr["creator_id"]))
    a("TermList 起点: 0x%X (表头 36 字节之后)   解析结束: 0x%X" % (HEADER_LEN, p.end))
    a("节点=%d  设备=%d  方法=%d  Name=%d  OperationRegion=%d  Field 条目=%d"
      % (len(p.nodes),
         sum(1 for n in p.nodes if n["kind"] == K_DEVICE),
         sum(1 for n in p.nodes if n["kind"] == K_METHOD),
         sum(1 for n in p.nodes if n["kind"] == K_NAME),
         len(p.regions), len(p.fields)))
    a("解析告警/重同步: %d     方法体外被跳过的 If/Else/While: %d"
      % (len(p.errors), len(p.skipped_blocks)))
    a("=" * 108)
    a("")

    a("### 一、命名空间树 (声明顺序, 缩进 = 路径深度)")
    a("")
    for n in p.nodes:
        if n["kind"] == K_FIELD:
            continue
        ind = "  " * max(0, n["depth"] - 1)
        extra = ""
        if n["kind"] == K_METHOD:
            extra = ", %d args%s, body 0x%X..0x%X (%d B)" % (
                n["args"], ", Serialized" if n.get("serialized") else "",
                n["body_start"], n["body_end"], n["body_len"])
        elif n["kind"] == K_NAME:
            extra = " = " + n.get("value_preview", "?")
        elif n["kind"] == K_REGION:
            extra = " space=%s(%s) offset=%s length=%s" % (
                n["space_name"], n["space"], fmt_num(n["region_offset"]),
                fmt_num(n["region_length"]))
        elif n["kind"] == K_TZ:
            extra = "   [ThermalZone]"
        elif n["kind"] == K_PWR:
            extra = " SystemLevel=%d ResourceOrder=%d" % (n["sys_level"], n["res_order"])
        elif n["kind"] == K_PROC:
            extra = " ProcID=%d PBlk=0x%X len=%d" % (n["proc_id"], n["pblk"], n["pblk_len"])
        elif n["kind"] == K_EXT:
            extra = "   (External objtype=%d argc=%d)" % (n["obj_type"], n["args"])
        elif n["kind"] == K_ALIAS:
            extra = " alias_of %s" % n["alias_of"]
        if n["kind"] == K_SCOPE:
            a("%s[Scope] %s" % (ind, n["path"]))
        else:
            a("%s%-15s %-56s @0x%05X%s" % (ind, n["kind"], n["path"], n["offset"], extra))
    a("")

    a("### 二、Device 路径列表")
    a("")
    devs = [n for n in p.nodes if n["kind"] == K_DEVICE]
    for n in devs:
        a("  %-62s @0x%05X  pkg=0x%X..0x%X"
          % (n["path"], n["offset"], n["start"], n["end"]))
    a("  合计 %d 个 Device" % len(devs))
    a("")

    a("### 三、Method 路径 / 参数个数")
    a("")
    meths = [n for n in p.nodes if n["kind"] == K_METHOD]
    for n in meths:
        a("  %-58s args=%d%s  @0x%05X  body=0x%X..0x%X (%d B)"
          % (n["path"], n["args"], " ser" if n.get("serialized") else "",
             n["offset"], n["body_start"], n["body_end"], n["body_len"]))
    a("  合计 %d 个 Method" % len(meths))
    a("")

    a("### 四、OperationRegion (名称 / 空间类型 / 偏移 / 长度)")
    a("")
    for name in sorted(p.regions):
        r = p.regions[name]
        a("  %-56s %-16s(%3d)  offset=%-12s length=%-12s @0x%05X"
          % (name, r["space_name"], r["space"], fmt_num(r["offset"]),
             fmt_num(r["length"]), r["node_offset"]))
    a("")
    if ec_regions:
        a("  >> EC (EmbeddedControl, space=3): " +
          "; ".join("%s base=%s len=%s" % (e, fmt_num(p.regions[e]["offset"]),
                                           fmt_num(p.regions[e]["length"]))
                    for e in ec_regions))
        a("")

    a("### 五、Field 元素 (相对所属 region 起点; bit_offset 为 region 内位偏移)")
    a("")
    by_region = {}
    for f in p.fields:
        by_region.setdefault(f["region"], []).append(f)
    for reg in sorted(by_region):
        fl = by_region[reg]
        a("  -- region %s  (%s, access=%s, %d 个命名域, 共 %d bit)"
          % (reg, fl[0]["kind"], fl[0]["access"], len(fl),
             max(f["bit_offset"] + f["width_bits"] for f in fl)))
        for f in fl:
            a("     byte 0x%04X.%d  bit %5d  width %4d  %-12s %s"
              % (f["byte_offset"], f["bit_in_byte"], f["bit_offset"],
                 f["width_bits"], f["field_name_disp"], f["path"]))
        a("")

    a("### 六、Name (路径 = 值)")
    a("")
    for n in p.nodes:
        if n["kind"] == K_NAME:
            a("  %-58s = %s  @0x%05X"
              % (n["path"], n.get("value_preview", "?"), n["offset"]))
    a("")

    if p.errors:
        a("### 解析告警 (offset, message) -- 前 60 条")
        a("")
        for off, msg in p.errors[:60]:
            a("  0x%05X  %s" % (off, msg))
        a("")
    if p.skipped_blocks:
        a("### 方法体外被跳过的 If/Else/While 块")
        a("")
        for b in p.skipped_blocks:
            a("  %-6s pkg=0x%X..0x%X @0x%05X"
              % (b["kind"], b["start"], b["end"], b["offset"]))
        a("")

    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L) + "\n")
    return path


def write_ec_fields(p, ec_regions, path):
    rows = [f for f in p.fields if f["region"] in ec_regions]
    rows.sort(key=lambda f: (f["bit_offset"], f["region"]))
    L = []
    L.append("# EC (EmbeddedControl / region space=3) Field 表 -- 偏移相对 region 起点")
    for e in ec_regions:
        r = p.regions[e]
        L.append("# region: %s  base=%s  length=%s  (%d 个命名域)"
                 % (e, fmt_num(r["offset"]), fmt_num(r["length"]),
                    sum(1 for f in rows if f["region"] == e)))
    L.append("# byte_off  bit_off  width  field_name  full_path")
    for f in rows:
        L.append("%d  %d  %d  %s  %s"
                 % (f["byte_offset"], f["bit_in_byte"], f["width_bits"],
                    f["field_name_disp"], f["path"]))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L) + "\n")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="namespace-only AML parser")
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--prefix", default=None)
    ap.add_argument("--outdir", default=".")
    ap.add_argument("--ec", dest="ec", action="store_true",
                    help="写 ec_fields.txt (prefix=dsdt 时自动开)")
    ap.add_argument("--no-ec", dest="no_ec", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    data = open(args.inp, "rb").read()
    hdr = parse_header(data, args.inp)
    prefix = args.prefix or os.path.splitext(os.path.basename(args.inp))[0].lower()

    print("[*] %s: sig=%s len=%d/%d rev=%d oem=%s/%s" %
          (args.inp, hdr["signature"], hdr["length"], len(data),
           hdr["revision"], hdr["oemid"], hdr["oem_table_id"]))

    p = build_parser(data, hdr, verbose=args.verbose)
    ec_regions = [n for n, r in p.regions.items() if r["space"] == 3]

    os.makedirs(args.outdir, exist_ok=True)
    tree_path = os.path.join(args.outdir, "%s_namespace.txt" % prefix)
    json_path = os.path.join(args.outdir, "%s_ns.json" % prefix)
    write_tree(p, hdr, tree_path, ec_regions)
    with open(json_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"header": hdr, "ec_regions": ec_regions,
                   "data": nodes_to_json(p)}, fh, ensure_ascii=False,
                  indent=1, default=_json_default)

    want_ec = (not args.no_ec) and (args.ec or prefix == "dsdt")
    if want_ec and ec_regions:
        ecp = os.path.join(args.outdir, "ec_fields.txt")
        write_ec_fields(p, ec_regions, ecp)
        print("[*] EC fields -> %s (%d 条)"
              % (ecp, sum(1 for f in p.fields if f["region"] in ec_regions)))

    print("[*] tree -> %s" % tree_path)
    print("[*] json -> %s" % json_path)
    print("[*] nodes=%d devices=%d methods=%d names=%d regions=%d fields=%d errors=%d skipped=%d"
          % (len(p.nodes),
             sum(1 for n in p.nodes if n["kind"] == K_DEVICE),
             sum(1 for n in p.nodes if n["kind"] == K_METHOD),
             sum(1 for n in p.nodes if n["kind"] == K_NAME),
             len(p.regions), len(p.fields), len(p.errors), len(p.skipped_blocks)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
