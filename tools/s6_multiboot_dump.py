#!/usr/bin/env python3
"""
s6_multiboot_dump.py - decode the configuration packet stream of a Xilinx Spartan-6
bitstream (.bit or .bin), with a focus on the MultiBoot / IPROG header.

Usage:
    python3 s6_multiboot_dump.py design.bit          # addresses + commands only
    python3 s6_multiboot_dump.py -v design.bit       # full packet-by-packet dump
    python3 s6_multiboot_dump.py *.bit *.bin         # several files, each labelled
    python3 s6_multiboot_dump.py flash_image.bin --all-syncs
    python3 s6_multiboot_dump.py --crc-only *.bit   # check the CRCs only
    python3 s6_multiboot_dump.py --selftest

Stdlib only, Python 3.6+.

Sources for the register definitions:
  * Xilinx UG380 "Spartan-6 FPGA Configuration User Guide", chapter 5
    (Configuration Packets / Configuration Registers) and chapter 7
    (Reconfiguration and MultiBoot, Table 7-1 IPROG sequence).
  * fpgatools (Wolfgang Spraul, public domain), libs/bit_regs.c and
    libs/bit.h, which decodes Spartan-6 bitstreams field by field
    following UG380.
Anything marked "GUESS" below could not be cross-checked against either
source and should be confirmed against UG380 before you rely on it.

Spartan-6 specifics (differ from Virtex/7-series):
  * Configuration words are 16 bits, big-endian.
  * Type 1 header: [15:13]=001, [12:11]=opcode (00 NOP, 01 read, 10 write),
    [10:5]=register address (6 bits), [4:0]=word count.
  * Type 2 header: [15:13]=010, [12:11]=opcode, [10:5]=register, [4:0]=0,
    followed by a 32-bit word count (two 16-bit words). Used for FDRI.
  * IDCODE, CRC, EXP_SIGN, RDBK_SIGN and FAR_MAJ/FAR_MIN are written as 2 words.
  * BitGen follows each Type 2 FDRI write with 2 auto-CRC words, no header.
  * The CRC is 22 bits and steps once per register write word (not in UG380;
    matches every check in ISE 14.7 images for the XC6SLX150 and XC6SLX100):
        crc = ((crc << 1) & 0x3FFFFF) ^ (0x9081 if bit 21 was set else 0)
        crc ^= (register << 16) | word
    RCRC resets it to 0. CRC register writes and NOPs are not included.
    Every auto-CRC and CRC register write is checked against it.
"""

import argparse
import struct
import sys

SYNC = b"\xAA\x99\x55\x66"

# --------------------------------------------------------------------------
# Register map (UG380 Table 5-30; same numbering as fpgatools bit.h)
# --------------------------------------------------------------------------
REGS = {
    0x00: "CRC", 0x01: "FAR_MAJ", 0x02: "FAR_MIN", 0x03: "FDRI",
    0x04: "FDRO", 0x05: "CMD", 0x06: "CTL", 0x07: "MASK",
    0x08: "STAT", 0x09: "LOUT", 0x0A: "COR1", 0x0B: "COR2",
    0x0C: "PWRDN_REG", 0x0D: "FLR", 0x0E: "IDCODE", 0x0F: "CWDT",
    0x10: "HC_OPT_REG", 0x12: "CSBO", 0x13: "GENERAL1", 0x14: "GENERAL2",
    0x15: "GENERAL3", 0x16: "GENERAL4", 0x17: "GENERAL5", 0x18: "MODE_REG",
    0x19: "PU_GWE", 0x1A: "PU_GTS", 0x1B: "MFWR", 0x1C: "CCLK_FREQ",
    0x1D: "SEU_OPT", 0x1E: "EXP_SIGN", 0x1F: "RDBK_SIGN", 0x20: "BOOTSTS",
    0x21: "EYE_MASK", 0x22: "CBC_REG",
}
REG = {v: k for k, v in REGS.items()}

CMDS = {
    0x0: "NULL", 0x1: "WCFG (write config data)", 0x2: "MFW (multiple frame write)",
    0x3: "LFRM (last frame / deassert GHIGH)", 0x4: "RCFG (read config data)",
    0x5: "START (begin startup sequence)", 0x7: "RCRC (reset CRC)",
    0x8: "AGHIGH (assert GHIGH)", 0xA: "GRESTORE", 0xB: "SHUTDOWN",
    0xD: "DESYNC (end of config stream)", 0xE: "IPROG (internal PROGRAM_B / reboot)",
}

OPCODES = {0: "NOP", 1: "READ", 2: "WRITE", 3: "RESERVED"}

SPI_READ_OPCODES = {
    0x03: "Read (x1)",
    0x0B: "Fast Read (x1)",
    0x3B: "Dual Output Fast Read (x2)",
    0x6B: "Quad Output Fast Read (x4)",
    0xBB: "Dual I/O Fast Read (x2)",
    0xEB: "Quad I/O Fast Read (x4)",
    0xE8: "Atmel Continuous Array Read",
    0x00: "none set (0x00)",
}

# IDCODE values with the 4-bit revision nibble masked off.
# GUESS: from memory of the Spartan-6 data sheet (DS160) / BSDL files;
# not cross-checked here. Unknown values are still printed in hex.
IDCODES = {
    0x04000093: "XC6SLX4", 0x04001093: "XC6SLX9", 0x04002093: "XC6SLX16",
    0x04004093: "XC6SLX25", 0x04024093: "XC6SLX25T", 0x04008093: "XC6SLX45",
    0x04028093: "XC6SLX45T", 0x0400E093: "XC6SLX75", 0x0402E093: "XC6SLX75T",
    0x04011093: "XC6SLX100", 0x04031093: "XC6SLX100T", 0x0401D093: "XC6SLX150",
    0x0403D093: "XC6SLX150T",
}

# Spartan-6 mode pin encoding M[1:0], also used by MODE_REG BOOTMODE.
BOOTMODES = {
    0b00: "Master SelectMAP / BPI",
    0b01: "Master Serial / SPI",
    0b10: "Slave SelectMAP",
    0b11: "Slave Serial",
}


def bits(v, hi, lo):
    return (v >> lo) & ((1 << (hi - lo + 1)) - 1)


# --------------------------------------------------------------------------
# Field decoders: each takes the list of 16-bit words written and returns a
# list of strings describing the fields.
# --------------------------------------------------------------------------
def cycle_name(v, kind):
    # Encoding matches BitGen defaults: COR2 default 0x09EE gives
    # DONE=4, LCK=NoWait(7), GTS=5, GWE=6, so the field is the cycle number.
    if v == 7:
        return {"LCK": "NoWait", "DONE": "7 (unexpected)"}.get(kind, "Done (sync to DONE)")
    if v == 0:
        return "0 (unexpected)"
    return "startup cycle %d" % v


def dec_cmd(w):
    c = w[0] & 0x1F
    return ["%s" % CMDS.get(c, "unknown command 0x%X" % c)]


def dec_cor1(w):
    v = w[0]
    out = [
        "DRIVE_AWAKE[15]=%d" % bits(v, 15, 15),
        "CRC_BYPASS[4]=%d%s" % (bits(v, 4, 4), " (CRC check disabled!)" if bits(v, 4, 4) else ""),
        "DONE_PIPE[3]=%d" % bits(v, 3, 3),
        "DRIVE_DONE[2]=%d" % bits(v, 2, 2),
    ]
    ss = bits(v, 1, 0)
    out.append("SSCLKSRC[1:0]=%s (%s)" % (format(ss, "02b"),
               {0: "CCLK", 1: "UserClk", 2: "JTAGClk/TCK", 3: "JTAGClk/TCK? (11 unexpected)"}[ss]))
    out.append("reserved[14:5]=0x%03X" % bits(v, 14, 5))
    return out


def dec_cor2(w):
    v = w[0]
    return [
        "RESET_ON_ERR[15]=%d (%s)" % (bits(v, 15, 15),
                                      "reboot to golden on CRC error" if bits(v, 15, 15) else "off"),
        "DONE_CYCLE[11:9]=%s" % cycle_name(bits(v, 11, 9), "DONE"),
        "LCK_CYCLE[8:6]=%s" % cycle_name(bits(v, 8, 6), "LCK"),
        "GTS_CYCLE[5:3]=%s" % cycle_name(bits(v, 5, 3), "GTS"),
        "GWE_CYCLE[2:0]=%s" % cycle_name(bits(v, 2, 0), "GWE"),
        "reserved[14:12]=%d" % bits(v, 14, 12),
    ]


def dec_ctl(w, name="CTL"):
    v = w[0]
    sb = bits(v, 5, 4)
    out = [
        "DECRYPT[6]=%d" % bits(v, 6, 6),
        "SBITS[5:4]=%s (%s)" % (format(sb, "02b"),
                               {0: "read/write OK", 1: "ICAP read only",
                                2: "no readback", 3: "no read/write"}[sb]),
        "PERSIST[3]=%d" % bits(v, 3, 3),
        "USE_EFUSE_KEY[2]=%d" % bits(v, 2, 2),
        "CRC_EXTSTAT_DISABLE[1]=%d" % bits(v, 1, 1),
    ]
    rest = v & ~0x007E
    out.append("other bits=0x%04X (0x0081 normal)" % rest)
    if name == "MASK":
        out.insert(0, "(bit mask for the following CTL write)")
    return out


def dec_mode_reg(w):
    v = w[0]
    bw = bits(v, 12, 11)
    bm = bits(v, 10, 8)
    out = [
        "NEW_MODE[13]=%d (%s)" % (bits(v, 13, 13),
                                  "reboot uses BOOTMODE/BUSWIDTH below"
                                  if bits(v, 13, 13) else "reboot uses mode pins"),
        "BUSWIDTH[12:11]=%s (%s)" % (format(bw, "02b"),
                                     {0: "x1", 1: "x2", 2: "x4", 3: "11 unexpected"}[bw]),
        "BOOTMODE[10:8]=%s (%s)" % (format(bm, "03b"),
                                    BOOTMODES.get(bm & 3, "?") +
                                    (" ; bit10 set, GUESS: reserved" if bm & 4 else "")),
    ]
    rest = v & ~0x3F00
    if rest:
        out.append("reserved bits=0x%04X" % rest)
    return out


def dec_cwdt(w):
    # UG380: number of clock cycles the FPGA waits for SYNCWORD before the
    # watchdog times out. Default 64k cycles (0xFFFF), minimum 0x0201.
    v = w[0]
    out = ["watchdog: wait %d clock cycles for SYNCWORD (0x%04X)" % (v, v)]
    if v == 0xFFFF:
        out.append("(default, 64k cycles)")
    if v < 0x0201:
        out.append("WARNING: below the UG380 minimum of 0x0201")
    return out


def dec_general_lo(w, which):
    return ["%s start address[15:0]=0x%04X" % (which, w[0])]


def dec_general_hi(w, which):
    v = w[0]
    op = bits(v, 15, 8)
    return [
        "SPI read opcode[15:8]=0x%02X (%s)" % (op, SPI_READ_OPCODES.get(op, "unrecognised")),
        "%s start address[23:16]=0x%02X" % (which, bits(v, 7, 0)),
    ]


def dec_hc_opt(w):
    v = w[0]
    return ["INIT_SKIP[6]=%d (%s)" % (bits(v, 6, 6),
                                    "skip housecleaning/INIT wait" if bits(v, 6, 6) else "normal"),
            "reserved[5:0]=0x%02X (0x1F normal)" % bits(v, 5, 0)]


def dec_pwrdn(w):
    v = w[0]
    return ["EN_EYES[14]=%d" % bits(v, 14, 14), "FILTER_B[5]=%d" % bits(v, 5, 5),
            "EN_PGSR[4]=%d" % bits(v, 4, 4), "EN_PWRDN[2]=%d (suspend enable)" % bits(v, 2, 2),
            "KEEP_SCLK[0]=%d" % bits(v, 0, 0),
            "reserved[13:6]=0x%02X" % bits(v, 13, 6)]


def dec_cclk(w):
    v = w[0]
    return ["EXT_MCLK[14]=%d (%s)" % (bits(v, 14, 14),
                                     "external CCLK on USERCCLK" if bits(v, 14, 14) else "internal oscillator"),
            "MCLK_FREQ[9:0]=0x%03X (%d) - GUESS: divider code, not MHz" % (bits(v, 9, 0), bits(v, 9, 0)),
            "reserved[13:10]=0x%X" % bits(v, 13, 10)]


def dec_seu(w):
    v = w[0]
    return ["SEU_FREQ[13:4]=0x%03X" % bits(v, 13, 4),
            "SEU_RUN_ON_ERR[3]=%d" % bits(v, 3, 3),
            "GLUT_MASK[1]=%d" % bits(v, 1, 1),
            "SEU_ENABLE[0]=%d" % bits(v, 0, 0)]


def dec_far(w):
    if len(w) < 2:
        return ["FAR_MAJ=0x%04X" % w[0]] if w else []
    maj, mnr = w[0], w[1]
    return ["BLK=%d ROW=%d MAJOR=%d" % (bits(maj, 15, 12), bits(maj, 11, 8), bits(maj, 7, 0)),
            "BRAM=%d MINOR=%d" % (bits(mnr, 15, 14), bits(mnr, 9, 0))]


def dec_idcode(w):
    if len(w) < 2:
        return ["(short IDCODE write)"]
    v = (w[0] << 16) | w[1]
    part = IDCODES.get(v & 0x0FFFFFFF, "unknown part")
    return ["IDCODE=0x%08X (%s, rev %d)" % (v, part, v >> 28)]


def dec_32(w, label):
    if len(w) == 2:
        return ["%s=0x%08X" % (label, (w[0] << 16) | w[1])]
    return ["%s words=%s" % (label, " ".join("%04X" % x for x in w))]


def dec_flr(w):
    return ["frame length register=%d (GUESS: frame length in words minus 1 -> %d words)"
            % (w[0], w[0] + 1)]


def dec_pu(w, name):
    return ["%s=%d" % (name, w[0])]


def dec_bootsts(w):
    # GUESS: BOOTSTS is read-only and normally never written in a bitstream.
    # Layout assumed from the Virtex-6/7-series style (two status sets,
    # _0 = most recent configuration, _1 = previous). Verify against UG380.
    v = w[0]
    names = ["VALID", "FALLBACK", "IPROG", "WTO_ERROR", "ID_ERROR", "CRC_ERROR"]
    out = []
    for s, base in ((0, 0), (1, 8)):
        flags = [n + "_%d" % s for i, n in enumerate(names) if v & (1 << (base + i))]
        out.append("set %d: %s" % (s, ", ".join(flags) or "none"))
    out.append("GUESS: BOOTSTS bit layout not verified")
    return out


DECODERS = {
    "CMD": dec_cmd, "COR1": dec_cor1, "COR2": dec_cor2,
    "CTL": lambda w: dec_ctl(w, "CTL"), "MASK": lambda w: dec_ctl(w, "MASK"),
    "MODE_REG": dec_mode_reg, "CWDT": dec_cwdt,
    "GENERAL1": lambda w: dec_general_lo(w, "MultiBoot"),
    "GENERAL2": lambda w: dec_general_hi(w, "MultiBoot"),
    "GENERAL3": lambda w: dec_general_lo(w, "Golden/fallback"),
    "GENERAL4": lambda w: dec_general_hi(w, "Golden/fallback"),
    "GENERAL5": lambda w: ["user data=0x%04X" % w[0]],
    "HC_OPT_REG": dec_hc_opt, "PWRDN_REG": dec_pwrdn, "CCLK_FREQ": dec_cclk,
    "SEU_OPT": dec_seu, "FAR_MAJ": dec_far, "IDCODE": dec_idcode,
    "EXP_SIGN": lambda w: dec_32(w, "expected signature"),
    "RDBK_SIGN": lambda w: dec_32(w, "readback signature"),
    "FLR": dec_flr, "PU_GWE": lambda w: dec_pu(w, "PU_GWE"),
    "PU_GTS": lambda w: dec_pu(w, "PU_GTS"), "BOOTSTS": dec_bootsts,
}


# --------------------------------------------------------------------------
# .bit file header
# --------------------------------------------------------------------------
def parse_bit_header(data):
    """Return (info dict, offset of raw config data) or (None, 0) if not .bit."""
    if len(data) < 13 or data[0:2] != b"\x00\x09":
        return None, 0
    pos = 2 + 9          # 16-bit length 9, then 9 bytes of magic
    pos += 2             # 16-bit 0x0001
    info = {}
    names = {b"a": "design", b"b": "part", b"c": "date", b"d": "time"}
    while pos < len(data):
        key = data[pos:pos + 1]
        pos += 1
        if key == b"e":
            (n,) = struct.unpack(">I", data[pos:pos + 4])
            pos += 4
            info["data_length"] = n
            return info, pos
        if key not in names or pos + 2 > len(data):
            return None, 0
        (n,) = struct.unpack(">H", data[pos:pos + 2])
        pos += 2
        info[names[key]] = data[pos:pos + n].rstrip(b"\x00").decode("latin-1")
        pos += n
    return None, 0


_REV = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))


def find_sync(data, start=0):
    return data.find(SYNC, start)


# --------------------------------------------------------------------------
# Packet stream decoder
# --------------------------------------------------------------------------
CRC_MASK, CRC_POLY = 0x3FFFFF, 0x9081


def crc_step(crc, reg, word):
    """Add one 16-bit word written to register reg to the 22-bit CRC."""
    crc = ((crc << 1) & CRC_MASK) ^ (CRC_POLY if crc >> 21 else 0)
    return crc ^ (reg << 16) ^ word


class Summary:
    def __init__(self):
        self.vals = {}
        self.cmds = []
        self.fdri_words = 0
        self.fdri_packets = 0
        self.checks = []        # (offset, value in the stream, computed value)
        self.truncated = False  # the file ends inside a packet

    def cmd_list(self):
        """Commands in order of first use, with a count if used more than once."""
        counts = {}
        for c in self.cmds:
            name = c.split(" ")[0]
            counts[name] = counts.get(name, 0) + 1
        return ", ".join(n if k == 1 else "%s x%d" % (n, k)
                         for n, k in counts.items()) or "none"

    def crc_line(self):
        if not self.checks:
            return None
        bad = [c for c in self.checks if c[1] != c[2]]
        line = "CRC checks: %d, " % len(self.checks)
        if not bad:
            return line + "all match"
        line += "%d MISMATCH (first at 0x%X: 0x%06X, computed 0x%06X)" % (
            len(bad), bad[0][0], bad[0][1], bad[0][2])
        if self.vals.get("COR1", 0) & 0x0010:
            line += "; ignored, COR1.CRC_BYPASS is set"
        return line

    def report(self, out, verbose=True):
        v = self.vals
        if verbose:
            out("\n=== MultiBoot summary ===")
        def addr(lo, hi):
            if lo in v or hi in v:
                a = ((v.get(hi, 0) & 0xFF) << 16) | v.get(lo, 0)
                op = (v.get(hi, 0) >> 8) & 0xFF
                return "0x%06X  (SPI read opcode 0x%02X: %s)" % (
                    a, op, SPI_READ_OPCODES.get(op, "unrecognised"))
            return "not set"
        if not verbose:
            def plain(lo, hi):
                if lo in v or hi in v:
                    return "0x%06X" % (((v.get(hi, 0) & 0xFF) << 16) | v.get(lo, 0))
                return "not set"
            out("  MultiBoot image address: " + plain("GENERAL1", "GENERAL2"))
            out("  Golden image address:    " + plain("GENERAL3", "GENERAL4"))
            out("  Commands issued: " + self.cmd_list())
            if self.crc_line():
                out("  " + self.crc_line())
            return
        out("  MultiBoot image address (GENERAL1/2): " + addr("GENERAL1", "GENERAL2"))
        out("  Golden image address    (GENERAL3/4): " + addr("GENERAL3", "GENERAL4"))
        out("  Note: for BPI the opcode byte is not an SPI command; GUESS: treat"
            " GENERAL2/4[15:8] per UG380 BPI addressing.")
        if "MODE_REG" in v:
            out("  MODE_REG: " + "; ".join(dec_mode_reg([v["MODE_REG"]])))
        if "CWDT" in v:
            out("  Watchdog (CWDT): 0x%04X" % v["CWDT"])
        if "COR2" in v:
            out("  RESET_ON_ERR: %s" % ("on" if v["COR2"] & 0x8000 else "off"))
        if "IDCODE" in v:
            out("  " + dec_idcode([v["IDCODE"] >> 16, v["IDCODE"] & 0xFFFF])[0])
        out("  Commands issued: " + self.cmd_list())
        if any(c.startswith("IPROG") for c in self.cmds):
            out("  -> This stream issues IPROG: it is a MultiBoot header that reboots"
                " the FPGA from the MultiBoot address above.")
        if self.fdri_words:
            out("  Frame data (FDRI): %d words (%d bytes) in %d packets"
                % (self.fdri_words, self.fdri_words * 2, self.fdri_packets))
        if self.crc_line():
            out("  " + self.crc_line())


def decode_stream(data, pos, out, summary, show_data=False):
    """Decode 16-bit packets starting right after a sync word at data[pos].
    Returns the byte offset where decoding stopped."""
    nop_run = 0
    crc = 0

    def check_crc(off, w0, w1, label):
        stored = ((w0 << 16) | w1) & CRC_MASK
        summary.checks.append((off, stored, crc))
        out("            %s 0x%06X: %s" % (label, stored, "OK" if stored == crc else
                                           "MISMATCH, computed 0x%06X" % crc))

    def flush_nops():
        nonlocal nop_run
        if nop_run:
            out("            NOP x%d" % nop_run)
            nop_run = 0

    n = len(data)
    while pos + 2 <= n:
        off = pos
        (h,) = struct.unpack(">H", data[pos:pos + 2])
        pos += 2
        ptype = h >> 13
        op = bits(h, 12, 11)
        reg = bits(h, 10, 5)
        wc = bits(h, 4, 0)
        rname = REGS.get(reg, "REG_0x%02X" % reg)

        if ptype == 1 and op == 0:
            nop_run += 1
            continue
        flush_nops()

        if ptype == 2:
            if pos + 4 > n:
                out("0x%08X  %04X  truncated Type 2 header" % (off, h))
                summary.truncated = True
                return pos
            hi, lo = struct.unpack(">HH", data[pos:pos + 4])
            pos += 4
            count = (hi << 16) | lo
            out("0x%08X  %04X  Type2 %s %s, %d words (%d bytes) [data skipped]"
                % (off, h, OPCODES[op], rname, count, count * 2))
            if op == 2:
                end = min(pos + count * 2, n)
                for (w,) in struct.iter_unpack(">H", data[pos:end - (end - pos) % 2]):
                    crc = crc_step(crc, reg, w)
            if rname == "FDRI" and op == 2:
                summary.fdri_words += count
                summary.fdri_packets += 1
            pos += count * 2
            if pos > n:
                out("            WARNING: Type 2 payload runs past end of file")
                summary.truncated = True
                return n
            if rname == "FDRI" and op == 2:
                if pos + 4 > n:
                    out("            WARNING: file ends before the auto-CRC")
                    summary.truncated = True
                    return n
                w0, w1 = struct.unpack(">HH", data[pos:pos + 4])
                check_crc(pos, w0, w1, "auto-CRC")
                pos += 4
            continue

        if h == 0xFFFF:
            out("0x%08X  FFFF  0xFF padding / erased flash: end of this stream" % off)
            return pos
        if ptype != 1:
            out("0x%08X  %04X  not a Type 1/2 header (type=%d); stopping"
                " this stream" % (off, h, ptype))
            return pos

        payload = []
        for _ in range(wc):
            if pos + 2 > n:
                break
            payload.append(struct.unpack(">H", data[pos:pos + 2])[0])
            pos += 2
        truncated_t1 = len(payload) < wc
        if truncated_t1:
            summary.truncated = True

        words = " ".join("%04X" % x for x in payload)
        out("0x%08X  %04X  Type1 %-5s %-10s wc=%d  %s"
            % (off, h, OPCODES[op], rname, wc, words if (len(payload) <= 4 or show_data) else
               words[:24] + " ..."))
        if truncated_t1:
            out("            WARNING: packet runs past end of file (%d of %d words)"
                % (len(payload), wc))

        if op == 2 and payload:
            if rname == "CRC":
                if len(payload) == 2:
                    check_crc(off + 2, payload[0], payload[1], "CRC")
            else:
                for w in payload:
                    crc = crc_step(crc, reg, w)
            dec = DECODERS.get(rname)
            if dec and rname not in ("FDRI",):
                for line in dec(payload):
                    out("            " + line)
            if len(payload) == 1:
                summary.vals[rname] = payload[0]
            elif len(payload) == 2:
                summary.vals[rname] = (payload[0] << 16) | payload[1]
            if rname == "FDRI":
                summary.fdri_words += len(payload)
            if rname == "CMD":
                c = CMDS.get(payload[0] & 0x1F, "0x%X" % payload[0])
                summary.cmds.append(c)
                if payload[0] & 0x1F == 0x7:
                    crc = 0
                if payload[0] & 0x1F == 0xD:
                    out("            -- DESYNC: end of this configuration stream --")
                    return pos
                if payload[0] & 0x1F == 0xE:
                    out("            -- IPROG: device reboots here; later words in this"
                        " stream are not used by the FPGA --")
    flush_nops()
    return pos


def dump(data, out, all_syncs=False, show_data=False, max_streams=16, verbose=True):
    """verbose=False prints only the MultiBoot/Golden addresses and the
    commands issued for each stream (plus errors)."""
    brief_out = out
    if not verbose:
        out = lambda *_: None
    info, off = parse_bit_header(data)
    if info:
        out("=== .bit file header ===")
        for k in ("design", "part", "date", "time"):
            if k in info:
                out("  %-6s: %s" % (k, info[k]))
        out("  data  : %d bytes at file offset 0x%X" % (info["data_length"], off))
        if off + info["data_length"] != len(data):
            out("  WARNING: header length says %d, file has %d bytes after header"
                % (info["data_length"], len(data) - off))
    else:
        out("=== raw .bin (no .bit header found) ===")

    s = find_sync(data, off)
    if s < 0:
        rev = data.translate(_REV)
        if find_sync(rev, off) >= 0:
            out("  Sync word found only after bit-reversing each byte (SelectMAP"
                " .bin / bit-swapped image). Decoding the bit-reversed data.")
            data = rev
            s = find_sync(data, off)
    if s < 0:
        if verbose:
            out("ERROR: sync word AA995566 not found.")
        else:
            brief_out("  Multiboot header not found.")
        return []

    summaries = []
    stream = 0
    while s >= 0 and stream < max_streams:
        stream += 1
        pad = data[off:s]
        out("\n=== configuration stream %d: sync word at file offset 0x%X ===" % (stream, s))
        if pad:
            ff = pad.count(0xFF)
            out("  %d bytes before sync (%d are 0xFF dummy/padding)" % (len(pad), ff))
        summ = Summary()
        end = decode_stream(data, s + 4, out, summ, show_data)
        if not verbose and all_syncs:
            brief_out("stream %d (sync at file offset 0x%X):" % (stream, s))
        summ.report(brief_out, verbose)
        summaries.append(summ)
        if not all_syncs:
            nxt = find_sync(data, end)
            if nxt >= 0:
                out("\n(another sync word at 0x%X; use --all-syncs to decode it,"
                    " e.g. a header + golden image in one flash file)" % nxt)
            break
        off = end
        s = find_sync(data, end)
    return summaries


# --------------------------------------------------------------------------
# Synthetic samples for --selftest
# --------------------------------------------------------------------------
def t1w(reg, *vals):
    h = (1 << 13) | (2 << 11) | (REG[reg] << 5) | len(vals)
    return struct.pack(">H", h) + b"".join(struct.pack(">H", v) for v in vals)


NOP = struct.pack(">H", 0x2000)


def sample_multiboot_header():
    """MultiBoot header in the shape BitGen writes with -g next_config_addr,
    and as in UG380 Table 7-1: watchdog, GENERAL1-5, MODE_REG, then IPROG."""
    s = b"\xFF" * 16 + SYNC
    s += t1w("CWDT", 0xFFFF)
    s += t1w("GENERAL1", 0x0000)            # MultiBoot addr low
    s += t1w("GENERAL2", 0x0B05)            # opcode 0x0B, addr hi 0x05 -> 0x050000
    s += t1w("GENERAL3", 0x0000)            # golden addr low
    s += t1w("GENERAL4", 0x0B00)            # golden addr 0x000000
    s += t1w("GENERAL5", 0x0000)
    s += t1w("CMD", 0x0000) + t1w("MODE_REG", 0x2100) + t1w("HC_OPT_REG", 0x001F)
    s += t1w("CMD", 0x000E) + NOP * 4
    return s


def sample_full_image():
    s = b"\xFF" * 16 + SYNC
    s += t1w("CMD", 0x0007) + t1w("FLR", 0x0380) + t1w("COR1", 0x3D00)
    s += t1w("COR2", 0x89EE) + t1w("IDCODE", 0x0400, 0x1093)
    s += t1w("MASK", 0x00CF) + t1w("CTL", 0x0081) + NOP * 17
    s += t1w("CCLK_FREQ", 0x3CC8) + t1w("PWRDN_REG", 0x0881) + t1w("EYE_MASK", 0x0000)
    s += t1w("HC_OPT_REG", 0x001F) + t1w("CWDT", 0xFFFF) + t1w("PU_GWE", 0x0005)
    s += t1w("PU_GTS", 0x0004) + t1w("MODE_REG", 0x0100)
    s += t1w("GENERAL1", 0) + t1w("GENERAL2", 0) + t1w("GENERAL3", 0)
    s += t1w("GENERAL4", 0) + t1w("GENERAL5", 0) + t1w("SEU_OPT", 0x1BE2)
    s += t1w("EXP_SIGN", 0, 0) + NOP * 2 + t1w("FAR_MAJ", 0x0000, 0x0000)
    s += t1w("CMD", 0x0001)
    frames = b"\x12\x34" * 64
    s += struct.pack(">H", (2 << 13) | (2 << 11) | (REG["FDRI"] << 5))
    s += struct.pack(">I", len(frames) // 2) + frames + b"\0" * 4   # auto-CRC
    s += t1w("CMD", 0x000A) + t1w("CMD", 0x0003) + NOP * 4
    s += t1w("CMD", 0x0005) + NOP + t1w("FAR_MAJ", 0xFFFF, 0xFFFF)
    s += t1w("MASK", 0x00CF) + t1w("CTL", 0x0081) + t1w("CRC", 0, 0)
    s += NOP + t1w("CMD", 0x000D) + NOP * 16
    # Fill in the CRC values: a check doesn't change the running CRC, so the
    # values computed in one pass are the right ones
    summ = Summary()
    decode_stream(s, s.find(SYNC) + 4, lambda *_: None, summ)
    s = bytearray(s)
    for off, _, crc in summ.checks:
        struct.pack_into(">HH", s, off, crc >> 16, crc & 0xFFFF)
    return bytes(s)


def make_bit(payload, design="sample.ncd;UserID=0xFFFFFFFF", part="6slx9tqg144",
             date="2026/12/05", time="12:00:00"):
    def field(k, txt):
        b = txt.encode() + b"\x00"
        return k + struct.pack(">H", len(b)) + b
    h = b"\x00\x09\x0f\xf0\x0f\xf0\x0f\xf0\x0f\xf0\x00\x00\x01"
    h += field(b"a", design) + field(b"b", part) + field(b"c", date) + field(b"d", time)
    h += b"e" + struct.pack(">I", len(payload))
    return h + payload



HEADER_ONLY = "header-only"
TRUNCATED = "truncated"


def crc_passes(data):
    """Check the CRCs of every configuration stream in the file (a flash image
    can hold a MultiBoot header, a golden and a MultiBoot bitstream).
    True if at least one stream has CRC checks and every check matches; a
    MultiBoot header has none, so it neither passes nor fails a file.
    False if any check doesn't match, even in a truncated file.
    TRUNCATED if the file ends inside a packet (a cut-off bitstream).
    HEADER_ONLY if no stream has CRC checks and one issues IPROG (the file
    holds only a MultiBoot header). None if there is no sync word."""
    summaries = dump(data, lambda *_: None, all_syncs=True, verbose=False)
    if not summaries:
        return None
    checks = [c for sm in summaries for c in sm.checks]
    if any(c[1] != c[2] for c in checks):
        return False
    if any(sm.truncated for sm in summaries):
        return TRUNCATED
    if not checks and any(c.startswith("IPROG") for sm in summaries for c in sm.cmds):
        return HEADER_ONLY
    return bool(checks) and all(c[1] == c[2] for c in checks)


def selftest(write_dir=None):
    ok = True
    lines = []
    out = lines.append

    hdr = sample_multiboot_header()
    full = sample_full_image()
    flash = hdr + b"\xFF" * 64 + full          # header + golden in one .bin
    bit = make_bit(full)

    # 1. .bit file with full image
    sm = dump(bit, out, verbose=True)
    v = sm[0].vals
    ok &= v.get("IDCODE") == 0x04001093 and v.get("COR2") == 0x89EE
    ok &= sm[0].fdri_words == 64 and sm[0].cmds[-1].startswith("DESYNC")
    ok &= len(sm[0].checks) == 2 and all(c[1] == c[2] for c in sm[0].checks)
    ok &= sm[0].crc_line() == "CRC checks: 2, all match"

    # 1b. a corrupted CRC is reported
    bad = bytearray(full)
    bad[bad.rfind(t1w("CRC", 0, 0)[:2]) + 5] ^= 1
    sm = dump(bytes(bad), out, verbose=True)
    ok &= "MISMATCH" in sm[0].crc_line()
    ok &= any("CRC 0x" in l and "MISMATCH, computed" in l for l in lines)
    ok &= any("part  : 6slx9tqg144" in l for l in lines)

    # 2. .bin flash image: MultiBoot header followed by golden image
    sm = dump(flash, out, all_syncs=True, verbose=True)
    ok &= len(sm) == 2
    v = sm[0].vals
    ok &= v.get("GENERAL2") == 0x0B05 and v.get("MODE_REG") == 0x2100
    ok &= sm[0].cmds[-1].startswith("IPROG")
    ok &= any("0x050000" in l and "Fast Read" in l for l in lines)

    # 3. bit-reversed .bin
    sm = dump(hdr.translate(_REV), out, verbose=True)
    ok &= len(sm) == 1 and sm[0].vals.get("GENERAL2") == 0x0B05

    # 4. default (non-verbose) output: only addresses and commands
    brief = []
    dump(flash, brief.append, verbose=False)
    ok &= brief[0].strip() == "MultiBoot image address: 0x050000"
    ok &= brief[1].strip() == "Golden image address:    0x000000"
    ok &= brief[2].strip() == "Commands issued: NULL, IPROG"

    # 5. --crc-only: good image passes; corrupt image fails; a MultiBoot
    #    header alone has no CRC to check
    ok &= crc_passes(bit) is True and crc_passes(bytes(bad)) is False
    ok &= crc_passes(hdr) == HEADER_ONLY and crc_passes(flash) is True
    ok &= crc_passes(hdr + b"\xFF" * 64 + bytes(bad)) is False
    ok &= crc_passes(b"\x00" * 64) is None
    #    cut off before the first auto-CRC, and inside the FDRI data
    i = full.find(struct.pack(">H", (2 << 13) | (2 << 11) | (REG["FDRI"] << 5)))
    ok &= crc_passes(full[:i + 20]) == TRUNCATED
    ok &= crc_passes(full[:i + 6 + 128 + 2]) == TRUNCATED
    #    a bad auto-CRC before the cut still fails
    cut = bytearray(full)
    cut[i + 6 + 128 + 3] ^= 1                         # first auto-CRC
    cut = bytes(cut[:cut.rfind(t1w("CRC", 0, 0)[:2]) + 4])   # cut in the CRC write
    ok &= crc_passes(cut) is False

    if write_dir:
        os.makedirs(write_dir, exist_ok=True)
        with open(os.path.join(write_dir, "sample_full.bit"), "wb") as f:
            f.write(bit)
        with open(os.path.join(write_dir, "sample_flash_multiboot.bin"), "wb") as f:
            f.write(flash)
    return ok, lines


def main():
    ap = argparse.ArgumentParser(description="Decode a Spartan-6 .bit/.bin configuration"
                                 " stream, including the MultiBoot header.")
    ap.add_argument("files", nargs="*", metavar="file",
                    help=".bit or .bin file(s); wildcards like *.bit are accepted")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="full dump: .bit header, every packet with decoded fields,"
                         " and the full summary (default: only the MultiBoot/Golden"
                         " addresses and the commands issued)")
    ap.add_argument("--all-syncs", action="store_true",
                    help="decode every sync word in the file (e.g. header + golden + multiboot"
                         " images in one flash dump)")
    ap.add_argument("--show-data", action="store_true",
                    help="print all words of long Type 1 packets")
    ap.add_argument("--crc-only", action="store_true",
                    help="only check the CRCs; for each file print '<file>: Multiboot CRC"
                         " header check passed.' or '... failed.', or '<file>: No multiboot"
                         " header found.' if it has no sync word. Every configuration"
                         " stream in the file is checked (no need for --all-syncs). A file"
                         " holding only a MultiBoot header prints '<file>: Only multiboot"
                         " header present, no CRC to check.'; a cut-off bitstream prints"
                         " '<file>: File truncated, CRC not checked.' Exits 1 unless every"
                         " file passes or holds only a MultiBoot header")
    ap.add_argument("--selftest", action="store_true",
                    help="decode built-in synthetic samples and check the results")
    ap.add_argument("--write-samples", metavar="DIR",
                    help="with --selftest, also write the sample files to DIR")
    a = ap.parse_args()

    if a.selftest:
        ok, lines = selftest(a.write_samples)
        print("\n".join(lines))
        print("\nSELFTEST %s" % ("PASSED" if ok else "FAILED"))
        sys.exit(0 if ok else 1)
    if not a.files:
        ap.error("give one or more .bit/.bin files, or --selftest")

    # Expand wildcards here too, for patterns the shell passed through unexpanded.
    import glob
    import os
    files = []
    for name in a.files:
        if not os.path.exists(name) and glob.has_magic(name):
            files.extend(sorted(glob.glob(name)) or [name])
        else:
            files.append(name)

    status = 0
    if a.crc_only:
        for name in files:
            try:
                with open(name, "rb") as f:
                    good = crc_passes(f.read())
            except OSError as e:
                print("%s: ERROR: cannot read file: %s." % (name, e.strerror))
                status = 1
                continue
            if good is None:
                print("%s: No multiboot header found." % name)
            elif good == HEADER_ONLY:
                print("%s: Only multiboot header present, no CRC to check." % name)
            elif good == TRUNCATED:
                print("%s: File truncated, CRC not checked." % name)
            else:
                print("%s: Multiboot CRC header check %s."
                      % (name, "passed" if good else "failed"))
            status |= good is not True and good != HEADER_ONLY
        sys.exit(status)

    for i, name in enumerate(files):
        if i:
            print()
        print("file %s:" % os.path.basename(name))
        try:
            with open(name, "rb") as f:
                data = f.read()
        except OSError as e:
            print("  ERROR: cannot read file: %s" % e.strerror)
            status = 1
            continue
        dump(data, print, all_syncs=a.all_syncs, show_data=a.show_data, verbose=a.verbose)
    sys.exit(status)


if __name__ == "__main__":
    main()
