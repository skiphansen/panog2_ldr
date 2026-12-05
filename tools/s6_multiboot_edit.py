#!/usr/bin/env python3
"""
s6_multiboot_edit.py - change the MultiBoot and/or Golden image address in a Xilinx
Spartan-6 bitstream (.bit or .bin). Companion to s6_multiboot_dump.py.

Usage:
    python3 s6_multiboot_edit.py --multiboot 0x050000 header.bin             # edit in place
    python3 s6_multiboot_edit.py --golden 0x000000 in.bin out.bin            # write a new file
    python3 s6_multiboot_edit.py --selftest

One path:  the file is edited in place; the original is first renamed to
           <path>.bak (refused if that backup already exists).
Two paths: the first file is read and left untouched; the modified result is
           written to the second path, overwriting it if it exists.

Addresses must be hex with a 0x prefix and fit the 24-bit address field
(0x000000-0xFFFFFF). The MultiBoot address lives in GENERAL1 (bits 15:0) and
GENERAL2 (bits 7:0 = address 23:16); the Golden address in GENERAL3/GENERAL4.
The SPI read opcode in GENERAL2/4 bits 15:8 is kept as it is.

The file is refused (and nothing is written) when:
  * no sync word / MultiBoot header is found,
  * the stream does not write the needed GENERAL registers,
  * a later CRC check in the stream covers those writes (BitGen's full
    images do this). Changing the value would make the FPGA reject the image,
    and this script does not compute the Spartan-6 CRC.

Only the first configuration stream is edited unless --all-syncs is given.
Bit-reversed images are written back bit-reversed. Stdlib only, Python 3.6+.
"""

import argparse
import os
import re
import struct
import sys

SYNC = b"\xAA\x99\x55\x66"
REG_CRC, REG_CMD, REG_COR1 = 0x00, 0x05, 0x0A
REG_GENERAL1, REG_GENERAL2, REG_GENERAL3, REG_GENERAL4 = 0x13, 0x14, 0x15, 0x16
REG_NAMES = {REG_GENERAL1: "GENERAL1", REG_GENERAL2: "GENERAL2",
             REG_GENERAL3: "GENERAL3", REG_GENERAL4: "GENERAL4"}
CMD_RCRC, CMD_DESYNC = 0x7, 0xD

_REV = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))


class EditError(Exception):
    pass


def hex_address(text):
    """argparse type: only 0x-prefixed hex that fits 24 bits."""
    if not re.fullmatch(r"0[xX][0-9a-fA-F]+", text):
        raise argparse.ArgumentTypeError(
            "%r is not a hex address; use the form 0x050000" % text)
    v = int(text, 16)
    if v > 0xFFFFFF:
        raise argparse.ArgumentTypeError(
            "%s does not fit the 24-bit address field (max 0xFFFFFF)" % text)
    return v


def bit_header_end(data):
    """Offset of the raw config data in a .bit file, or 0 for a raw .bin."""
    if len(data) < 13 or data[0:2] != b"\x00\x09":
        return 0
    pos = 13
    while pos < len(data):
        key = data[pos:pos + 1]
        pos += 1
        if key == b"e":
            return pos + 4
        if key not in (b"a", b"b", b"c", b"d") or pos + 2 > len(data):
            return 0
        (n,) = struct.unpack(">H", data[pos:pos + 2])
        pos += 2 + n
    return 0


def scan_writes(data, pos):
    """Walk 16-bit packets after a sync word. Returns (list of register writes
    as (reg, payload offset, words), end offset)."""
    writes = []
    n = len(data)
    while pos + 2 <= n:
        (h,) = struct.unpack(">H", data[pos:pos + 2])
        hdr = pos
        pos += 2
        ptype, op = h >> 13, (h >> 11) & 3
        reg, wc = (h >> 5) & 0x3F, h & 0x1F
        if h == 0xFFFF:
            break
        if ptype == 2:
            if pos + 4 > n:
                break
            hi, lo = struct.unpack(">HH", data[pos:pos + 4])
            pos += 4 + 2 * ((hi << 16) | lo)
            continue
        if ptype != 1:
            break
        if op == 0:
            continue
        words = [struct.unpack(">H", data[p:p + 2])[0]
                 for p in range(pos, min(pos + 2 * wc, n - 1), 2)]
        pos += 2 * wc
        if op == 2 and words:
            writes.append((reg, hdr + 2, words))
            if reg == REG_CMD and words[0] & 0x1F == CMD_DESYNC:
                break
    return writes, pos


def crc_covers(writes, idx):
    """True if writes[idx] is checked by a later CRC write (before any RCRC).
    Assumption: COR1.CRC_BYPASS=1 anywhere in the stream disables the check."""
    if any(r == REG_COR1 and w[0] & 0x0010 for r, _, w in writes):
        return False
    for reg, _, words in writes[idx + 1:]:
        if reg == REG_CMD and words[0] & 0x1F == CMD_RCRC:
            return False
        if reg == REG_CRC:
            return True
    return False


def edit_data(orig, new_mb, new_golden, all_syncs):
    """Return (new bytes, list of change descriptions). Raises EditError."""
    off = bit_header_end(orig)
    data, reversed_ = orig, False
    if data.find(SYNC, off) < 0:
        rev = orig.translate(_REV)
        if rev.find(SYNC, off) >= 0:
            data, reversed_ = rev, True
    streams = []
    s = data.find(SYNC, off)
    while s >= 0 and len(streams) < 16:
        writes, end = scan_writes(data, s + 4)
        streams.append(writes)
        if not all_syncs:
            break
        s = data.find(SYNC, end)
    if not streams:
        raise EditError("Multiboot header not found")

    targets = []
    if new_mb is not None:
        targets.append(("MultiBoot", REG_GENERAL1, REG_GENERAL2, new_mb))
    if new_golden is not None:
        targets.append(("Golden", REG_GENERAL3, REG_GENERAL4, new_golden))

    buf = bytearray(data)
    changes = []
    for n, w in enumerate(streams, 1):
        for label, lo_reg, hi_reg, addr in targets:
            lo_idx = [i for i, (r, _, _) in enumerate(w) if r == lo_reg]
            hi_idx = [i for i, (r, _, _) in enumerate(w) if r == hi_reg]
            if not lo_idx or not hi_idx:
                if len(streams) > 1:
                    continue          # this image doesn't set it; another may
                raise EditError("%s/%s not written in the stream; cannot set the %s address"
                                % (REG_NAMES[lo_reg], REG_NAMES[hi_reg], label))
            for i in lo_idx + hi_idx:
                if len(w[i][2]) != 1:
                    raise EditError("%s is written with %d words (expected 1)"
                                    % (REG_NAMES[w[i][0]], len(w[i][2])))
                if crc_covers(w, i):
                    raise EditError("stream %d has a CRC check covering %s; changing it would"
                                    " make the FPGA reject this image (CRC not computed by"
                                    " this script)" % (n, REG_NAMES[w[i][0]]))
            old = ((w[hi_idx[-1]][2][0] & 0xFF) << 16) | w[lo_idx[-1]][2][0]
            for i in lo_idx:
                struct.pack_into(">H", buf, w[i][1], addr & 0xFFFF)
            for i in hi_idx:
                struct.pack_into(">H", buf, w[i][1], (w[i][2][0] & 0xFF00) | (addr >> 16))
            changes.append("stream %d: %s image address 0x%06X -> 0x%06X"
                           % (n, label, old, addr))
    if not changes:
        raise EditError("no stream writes the requested registers")
    new = bytes(buf)
    return (new.translate(_REV) if reversed_ else new), changes


def edit_file(src, dst, new_mb, new_golden, all_syncs, out=print):
    """dst None: edit src in place, keeping <src>.bak. Otherwise write to dst."""
    with open(src, "rb") as f:
        orig = f.read()
    new, changes = edit_data(orig, new_mb, new_golden, all_syncs)
    if dst is None:
        bak = src + ".bak"
        if os.path.exists(bak):
            raise EditError("backup %s already exists; move it away first"
                            % os.path.basename(bak))
        os.rename(src, bak)
        try:
            with open(src, "wb") as f:
                f.write(new)
        except OSError:
            os.rename(bak, src)
            raise
    else:
        with open(dst, "wb") as f:
            f.write(new)
    for c in changes:
        out("  " + c)
    if dst is None:
        out("  original saved as %s" % os.path.basename(src + ".bak"))
    else:
        out("  written to %s" % dst)
    return new


# --------------------------------------------------------------------------
# Self-test with synthetic bitstreams
# --------------------------------------------------------------------------
def _t1w(reg, *vals):
    return struct.pack(">H", (1 << 13) | (2 << 11) | (reg << 5) | len(vals)) + \
        b"".join(struct.pack(">H", v) for v in vals)


def _samples():
    nop = struct.pack(">H", 0x2000)
    hdr = b"\xFF" * 16 + SYNC + _t1w(0x0F, 0xFFFF) + _t1w(REG_GENERAL1, 0x0000) + \
        _t1w(REG_GENERAL2, 0x0B05) + _t1w(REG_GENERAL3, 0x0000) + \
        _t1w(REG_GENERAL4, 0x0B00) + _t1w(0x17, 0) + _t1w(0x18, 0x2100) + \
        _t1w(REG_CMD, 0x000E) + nop * 4
    full = b"\xFF" * 16 + SYNC + _t1w(REG_CMD, CMD_RCRC) + _t1w(REG_COR1, 0x3D00) + \
        _t1w(REG_GENERAL1, 0) + _t1w(REG_GENERAL2, 0) + _t1w(REG_GENERAL3, 0) + \
        _t1w(REG_GENERAL4, 0) + _t1w(REG_CMD, 1) + \
        struct.pack(">HI", 0x5060, 8) + b"\x12\x34" * 8 + \
        _t1w(REG_CRC, 0x00AB, 0xCDEF) + _t1w(REG_CMD, CMD_DESYNC) + nop * 4
    return hdr, full


def selftest():
    import tempfile
    ok = True
    log = []
    out = log.append
    hdr, full = _samples()
    tmp = tempfile.mkdtemp()

    def p(name, content=None):
        path = os.path.join(tmp, name)
        if content is not None:
            with open(path, "wb") as f:
                f.write(content)
        return path

    def regs(data):
        w, _ = scan_writes(data, data.find(SYNC) + 4)
        return {r: v[0] for r, _, v in w}

    # in place: .bak keeps the original, opcode byte kept
    a = p("a.bin", hdr)
    edit_file(a, None, 0x123456, 0x0ABCDE, False, out)
    with open(a + ".bak", "rb") as f:
        ok &= f.read() == hdr
    with open(a, "rb") as f:
        r = regs(f.read())
    ok &= (r[REG_GENERAL1], r[REG_GENERAL2]) == (0x3456, 0x0B12)
    ok &= (r[REG_GENERAL3], r[REG_GENERAL4]) == (0xBCDE, 0x0B0A)
    # in place again: refused because .bak exists
    try:
        edit_file(a, None, 1, None, False, out)
        ok = False
    except EditError:
        pass
    # two paths: input untouched, existing output overwritten, no .bak
    b_in, b_out = p("b.bin", hdr), p("b_out.bin", b"old")
    edit_file(b_in, b_out, 0x070000, None, False, out)
    with open(b_in, "rb") as f:
        ok &= f.read() == hdr
    with open(b_out, "rb") as f:
        ok &= regs(f.read())[REG_GENERAL2] == 0x0B07
    ok &= not os.path.exists(b_in + ".bak") and not os.path.exists(b_out + ".bak")
    # CRC covers the GENERAL writes: refused, nothing written
    c = p("c.bin", full)
    try:
        edit_file(c, p("c_out.bin"), 1, None, False, out)
        ok = False
    except EditError as e:
        ok &= "CRC" in str(e) and not os.path.exists(p("c_out.bin"))
    # bit-reversed stays bit-reversed
    d = p("d.bin", hdr.translate(_REV))
    new = edit_file(d, None, 0x010000, None, False, out)
    ok &= new.find(SYNC) < 0 and regs(new.translate(_REV))[REG_GENERAL2] == 0x0B01
    # no header
    try:
        edit_data(b"\x00" * 64, 1, None, False)
        ok = False
    except EditError as e:
        ok &= "not found" in str(e)
    # address validation
    for v in ("0x1000000", "12345", "0xZZ", "0x"):
        try:
            hex_address(v)
            ok = False
        except argparse.ArgumentTypeError:
            pass
    ok &= hex_address("0x050000") == 0x050000
    return ok, log


def main():
    ap = argparse.ArgumentParser(
        description="Set the MultiBoot and/or Golden image address in a Spartan-6"
                    " .bit/.bin file.")
    ap.add_argument("paths", nargs="*", metavar="file",
                    help="input file; optionally an output file (overwritten if it"
                         " exists). With one file it is edited in place and the"
                         " original renamed to <file>.bak")
    ap.add_argument("--multiboot", type=hex_address, metavar="0xADDR",
                    help="new MultiBoot image address (GENERAL1/2)")
    ap.add_argument("--golden", type=hex_address, metavar="0xADDR",
                    help="new Golden image address (GENERAL3/4)")
    ap.add_argument("--all-syncs", action="store_true",
                    help="edit every configuration stream in the file, not only the first")
    ap.add_argument("--selftest", action="store_true",
                    help="run built-in tests on synthetic files")
    a = ap.parse_args()

    if a.selftest:
        ok, log = selftest()
        print("\n".join(log))
        print("SELFTEST %s" % ("PASSED" if ok else "FAILED"))
        sys.exit(0 if ok else 1)
    if not 1 <= len(a.paths) <= 2:
        ap.error("give one file (edit in place) or two files (input, output)")
    if a.multiboot is None and a.golden is None:
        ap.error("give --multiboot and/or --golden")

    src = a.paths[0]
    dst = a.paths[1] if len(a.paths) == 2 else None
    print("file %s:" % os.path.basename(src))
    try:
        edit_file(src, dst, a.multiboot, a.golden, a.all_syncs)
    except EditError as e:
        print("  ERROR: %s; nothing written" % e)
        sys.exit(1)
    except OSError as e:
        print("  ERROR: %s: %s" % (e.strerror, e.filename or ""))
        sys.exit(1)


if __name__ == "__main__":
    main()
