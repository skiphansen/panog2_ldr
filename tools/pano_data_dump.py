#!/usr/bin/env python3
"""
Decode the Pano Logic "data block" from a binary file.

Format reference:
  https://github.com/tomverbeure/panologic-g2/wiki/Pano-Data-Block

Where the data block is looked for:
  * --offset, if given.
  * A file of 64 KB or less is taken to be just the data block.
  * A full flash image: the last erase block first, since the modified
    pano_ldr only writes there and its copy wins:
        0xfc0000  Pano G2 Rev B (16 MB flash, M25P128, 256 KB blocks)
        0x7f0000  Pano G2 Rev C (8 MB flash, M25P64, 64 KB blocks)
    If the last block is empty, the factory block for that size is used:
        0x8c0000  Pano G2 Rev B
        0x6c0000  Pano G2 Rev C (the wiki says 0x6b0000, which is wrong)
        0x0e0000  Pano G1 (1 MB flash; no pano_ldr block)
  * Anything else: the file is scanned for a block.

The block starts with factory records, 8 bytes each, big-endian:
    bytes 0-1  Type      0x1000 = CFG WR opcode, 0x4000 = WR opcode
    bytes 2-3  Register  (configuration register number / write address)
    bytes 4-7  Value     32 bit
Register names come from docs/TNP.md.

pano_ldr entries follow the factory records (or start the block, in
pano_ldr's own block), using its <u32 tag><u32 len><data, padded to 4 bytes>
layout, ending at 0xffffffff:
    0x6DAC4  AUTO_BOOT      u32 0 = off, 1 = on, 2 = delayed
    0x6DAC5  AUTO_BOOT_ADR  u32 flash address
    0x6DAC6  TFTP_SRV       IPv4 address, network byte order
    0x6DAC7  BOARD_ID       u32 board ID       \
    0x6DAC8  CHIP_ID        u32 chip ID         | copied from the factory
    0x6DAC9  SN             NUL-terminated      | block on the first boot
                            serial number       | with an empty pano_ldr
    0x6DACA  MAC            6 bytes, first      | block
                            byte on the wire   /
pano_ldr runs on a little-endian CPU, so tag and length are read as
little-endian; big-endian is also accepted if the tag only matches that way.
When a field appears more than once, the summary shows its last value.

By default only a summary is printed; -v also lists every record.
"""

import argparse
import ipaddress
import struct
import sys

TYPE_CFG_WR = 0x1000
TYPE_WR = 0x4000
FACTORY_TYPES = (TYPE_CFG_WR, TYPE_WR)
END_MARK = 0xFFFFFFFF
MAX_LDR_LEN = 1024  # pano_ldr reads the block into a 1 KB buffer

BLOCK_ONLY_MAX = 64 * 1024

# flash image size -> (model, last erase block offset or None, factory block offsets)
FLASH_LAYOUTS = {
    1 * 1024 * 1024: ("G1", None, (0x0E0000,)),
    8 * 1024 * 1024: ("G2 Rev C", 8 * 1024 * 1024 - 64 * 1024, (0x6C0000,)),
    16 * 1024 * 1024: ("G2 Rev B", 16 * 1024 * 1024 - 256 * 1024, (0x8C0000,)),
}

BOARD_IDS = {
    0x00050000: "G1",
    0x10010001: "G1+",
    0x08010000: "G2 (Rev B)",
    0x08010002: "G2_C (Rev C)",
    0x08011000: "DZ22-2",
}

CFG_REG_NAMES = {
    0x00: "Board ID",
    0x01: "Chip ID",
    0x02: "Scratch (guess)",
    0x04: "Serial 3210",
    0x05: "Serial 7654",
    0x06: "Serial BA98",
    0x07: "Serial FEDC",
    0x10: "MAC upper 2 bytes",
    0x11: "MAC lower 4 bytes",
    0x12: "IP address",
    0x13: "Netmask",
    0x16: "Gateway",
    0x18: "Peer IP address",
    0x20: "Progress timeout",
    0x21: "TNP ACK timeout",
    0x22: "TNP NACK timeout",
    0x23: "TNP pkt timeout",
    0x25: "TNP TX con timeout",
    0x26: "TNP con timeout",
    0x27: "Watchdog",
    0x28: "Reply disable",
    0x29: "TNP RST timeout",
    0x30: "ncp_ctrl",
    0xFF: "SPI lock",
}
CFG_IP_REGS = (0x12, 0x13, 0x16, 0x18)

# LED state n: pattern at 0x8010 + n, "off" color at 0x8080 + 2n, "on" at 0x8081 + 2n
LED_STATES = ("Startup", "No link", "No IP", "Has IP", "Btn pending", "Connected", "Btn down")
LED_PATTERN = 0x8010
LED_COLOR = 0x8080
WR_REG_NAMES = {
    0xFF: "SPI lock",
    0x8000: "LED enable",
}
for _n, _state in enumerate(LED_STATES):
    WR_REG_NAMES[LED_PATTERN + _n] = _state + " blink"
    WR_REG_NAMES[LED_COLOR + 2 * _n] = _state + " off"
    WR_REG_NAMES[LED_COLOR + 2 * _n + 1] = _state + " on"

LDR_TAGS = {
    0x6DAC4: "AUTO_BOOT",
    0x6DAC5: "AUTO_BOOT_ADR",
    0x6DAC6: "TFTP_SRV",
    0x6DAC7: "BOARD_ID",
    0x6DAC8: "CHIP_ID",
    0x6DAC9: "SN",
    0x6DACA: "MAC",
}
AUTO_BOOT_MODES = {0: "Off", 1: "On", 2: "Delayed"}


def parse_records(data, offset):
    """Factory records: return ([(offset, type, reg, value)], end offset)."""
    records = []
    pos = offset
    while pos + 8 <= len(data):
        rtype, reg, value = struct.unpack_from(">HHI", data, pos)
        if rtype not in FACTORY_TYPES:
            break
        records.append((pos, rtype, reg, value))
        pos += 8
    return records, pos


def parse_ldr(data, pos):
    """pano_ldr tag entries: return [(offset, tag, value bytes, endian)]."""
    entries = []
    while pos + 8 <= len(data):
        endian = "<"
        tag, length = struct.unpack_from("<II", data, pos)
        if tag == END_MARK:
            break
        if tag not in LDR_TAGS:
            be_tag, be_len = struct.unpack_from(">II", data, pos)
            if be_tag in LDR_TAGS:
                endian, tag, length = ">", be_tag, be_len
        if length > MAX_LDR_LEN or pos + 8 + length > len(data):
            entries.append((pos, None, data[pos:pos + 8], endian))  # garbage, stop
            break
        entries.append((pos, tag, data[pos + 8:pos + 8 + length], endian))
        pos += 8 + ((length + 3) & ~3)
    return entries


def looks_like_block(data, offset):
    """A data block starts with a CFG WR of the Board ID register."""
    if offset + 8 > len(data):
        return False
    rtype, reg, _ = struct.unpack_from(">HHI", data, offset)
    return rtype == TYPE_CFG_WR and reg == 0x00


def has_data(data, offset):
    """True if the block holds factory records or pano_ldr entries."""
    if looks_like_block(data, offset):
        return True
    if offset + 8 > len(data):
        return False
    return any(struct.unpack_from(e + "I", data, offset)[0] in LDR_TAGS for e in "<>")


def find_block(data):
    """Return (offset, description) of the data block, or (None, None)."""
    if len(data) <= BLOCK_ONLY_MAX:
        return 0, "file is the data block"
    layout = FLASH_LAYOUTS.get(len(data))
    if layout:
        model, last, factory = layout
        if last is not None and has_data(data, last):
            return last, "last block of %s flash image" % model
        for off in factory:
            if looks_like_block(data, off):
                return off, "factory block of %s flash image" % model
        print("warning: no data at the usual %s offsets, scanning" % model, file=sys.stderr)
    for off in range(0, len(data) - 16, 8):
        if looks_like_block(data, off) and len(parse_records(data, off)[0]) >= 3:
            return off, "scan"
    return None, None


def fmt_mac(upper, lower):
    raw = struct.pack(">HI", upper & 0xFFFF, lower)
    return ":".join("%02x" % b for b in raw)


def decode_serial(regs):
    """Registers 4..7 hold a 16 char ASCII serial, 'byte swapped'.

    Following the wiki's names (register 4 = chars 3,2,1,0) the least
    significant byte of each register is the lowest-numbered character.
    """
    raw = b"".join(struct.pack("<I", regs.get(r, 0)) for r in range(4, 8))
    return raw.rstrip(b"\x00\xff").decode("ascii", errors="replace")


def describe_cfg(reg, value):
    if reg == 0x00:
        return BOARD_IDS.get(value, "unknown board")
    if reg == 0x01:
        return "FPGA major 0x%04x, minor 0x%04x (guess: upper/lower 16 bits)" % (
            value >> 16, value & 0xFFFF)
    if 0x04 <= reg <= 0x07:
        return repr(struct.pack(">I", value).decode("ascii", errors="replace"))
    if reg in CFG_IP_REGS:
        return str(ipaddress.IPv4Address(value))
    if reg == 0x30:
        return "DHCP start bit (LSB) %s" % ("set" if value & 1 else "clear")
    if reg == 0x27:
        return "%s, %d ms" % ("on" if value & 0x10000 else "off", value & 0xFFFF)
    if reg == 0x28:
        return "connectionless replies %s, broadcast replies %s" % (
            "off" if value & 1 else "on", "off" if value & 2 else "on")
    if reg == 0xFF:
        return "locked" if value & 1 else "unlocked"
    return ""


def describe_led_color(value):
    """LED color: 3 enable bits and a level for each of red, green and blue.
    The green level has 7 bits, the others 8; all are shown as a percentage."""
    parts = []
    for name, en_shift, shift, top in (("red", 29, 21, 0xFF), ("green", 18, 11, 0x7F), ("blue", 8, 0, 0xFF)):
        enable, level = (value >> en_shift) & 7, (value >> shift) & top
        if enable and level:
            text = "%s %d%%" % (name, round(level * 100 / top))
            parts.append(text if enable == 7 else text + " (enable %d)" % enable)
    return ", ".join(parts) or "dark"


def describe_wr(reg, value):
    if reg == 0xFF:
        return "locked" if value & 1 else "unlocked"
    if reg == 0x8000:
        return "on" if value & 1 else "off"
    if LED_PATTERN <= reg < LED_PATTERN + len(LED_STATES):
        return "pattern 0x%x" % value if value else "steady (off color)"
    if LED_COLOR <= reg < LED_COLOR + 2 * len(LED_STATES):
        return describe_led_color(value)
    return ""


def describe_ldr(tag, value, endian):
    name = LDR_TAGS.get(tag)
    if name == "SN":
        return value.split(b"\x00")[0].decode("ascii", errors="replace")
    if name == "MAC" and len(value) == 6:
        return ":".join("%02x" % b for b in value)
    if len(value) != 4 or name is None:
        return value.hex()
    v = struct.unpack(endian + "I", value)[0]
    if name == "BOARD_ID":
        return "0x%08x  %s" % (v, BOARD_IDS.get(v, "unknown"))
    if name == "CHIP_ID":
        return "0x%08x" % v
    if name == "AUTO_BOOT":
        return "%s (%d)" % (AUTO_BOOT_MODES.get(v, "unknown"), v)
    if name == "AUTO_BOOT_ADR":
        return "0x%06x" % v
    # TFTP_SRV: lwIP keeps IPv4 addresses in network byte order in memory
    return str(ipaddress.IPv4Address(bytes(value)))


def dump(data, offset, how, verbose):
    records, end = parse_records(data, offset)
    ldr = parse_ldr(data, end)

    if verbose:
        print("Pano data block at 0x%06x (%s): %d factory records, %d pano_ldr entries"
              % (offset, how, len(records), len(ldr)))
        print()
        print("  %-8s %-7s %-8s %-10s %-18s %s" % ("Offset", "Type", "Reg/Adr", "Value", "Name", "Decoded"))
        print("  " + "-" * 76)

    cfg = {}  # register -> value; a later CFG WR overrides an earlier one
    for pos, rtype, reg, value in records:
        if rtype == TYPE_CFG_WR:
            cfg[reg] = value
            tname, name, dec = "CFG WR", CFG_REG_NAMES.get(reg, "unknown"), describe_cfg(reg, value)
        else:
            tname, name, dec = "WR", WR_REG_NAMES.get(reg, "unknown"), describe_wr(reg, value)
        if verbose:
            print("  0x%06x %-7s 0x%04x   0x%08x %-18s %s" % (pos, tname, reg, value, name, dec))

    settings = {}  # name -> decoded; a later entry overrides an earlier one
    for pos, tag, value, endian in ldr:
        if tag is None:
            print("warning: bad pano_ldr entry at 0x%06x, stopped there" % pos, file=sys.stderr)
            continue
        name = LDR_TAGS.get(tag, "tag 0x%x" % tag)
        dec = describe_ldr(tag, value, endian)
        settings[name] = dec
        if verbose:
            print("  0x%06x %-7s 0x%05x  %-10s %-18s %s" % (
                pos, "LDR", tag, "len %d" % len(value), name, dec))

    # label -> value. pano_ldr's copies of the factory values use the same
    # labels and, coming later in the block, override the factory records.
    summary = {}
    if 0x00 in cfg:
        summary["Board ID"] = "0x%08x  %s" % (cfg[0x00], BOARD_IDS.get(cfg[0x00], "unknown"))
    if 0x01 in cfg:
        summary["Chip ID"] = "0x%08x" % cfg[0x01]
    if 0x10 in cfg or 0x11 in cfg:
        summary["MAC"] = fmt_mac(cfg.get(0x10, 0), cfg.get(0x11, 0))
    if any(r in cfg for r in range(4, 8)):
        summary["Serial"] = decode_serial(cfg)
    if 0x18 in cfg:
        summary["Peer IP"] = str(ipaddress.IPv4Address(cfg[0x18]))
    if 0x30 in cfg:
        summary["ncp_ctrl"] = "0x%08x" % cfg[0x30]
    labels = {"AUTO_BOOT": "Auto boot", "AUTO_BOOT_ADR": "Boot adr", "TFTP_SRV": "TFTP srv",
              "BOARD_ID": "Board ID", "CHIP_ID": "Chip ID", "SN": "Serial", "MAC": "MAC"}
    for name, dec in settings.items():
        summary[labels.get(name, name)] = dec

    if verbose:
        print()
        print("Summary")
    for label, dec in summary.items():
        print("  %-9s: %s" % (label, dec))


def main():
    ap = argparse.ArgumentParser(description="Decode the Pano Logic data block from a binary file.")
    ap.add_argument("file", help="flash image or data block dump")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="show every record and the block offset, not just the summary")
    ap.add_argument("--offset", type=lambda s: int(s, 0),
                    help="offset of the data block (e.g. 0x8c0000)")
    args = ap.parse_args()

    with open(args.file, "rb") as f:
        data = f.read()

    if args.offset is not None:
        offset, how = args.offset, "--offset"
        if not has_data(data, offset):
            print("warning: no data block found at 0x%x" % offset, file=sys.stderr)
    else:
        offset, how = find_block(data)
        if offset is None:
            sys.exit("error: no Pano data block found in %s (try --offset)" % args.file)
        if not has_data(data, offset):
            sys.exit("error: no Pano data found in %s" % args.file)

    dump(data, offset, how, args.verbose)


if __name__ == "__main__":
    main()
