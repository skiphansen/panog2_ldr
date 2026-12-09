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

Full BitGen images carry CRC checks: a 2-word auto-CRC after every FDRI
(frame data) packet and a CRC register write near the end. After the edit,
every check value in the stream is recomputed, so the FPGA accepts the image.
The Spartan-6 CRC is 22 bits and steps once per register write word:
    crc = ((crc << 1) & 0x3FFFFF) ^ (0x9081 if bit 21 was set else 0)
    crc ^= (register << 16) | word
RCRC resets it to 0 and a check doesn't change it. Writes to the CRC register
and NOPs are not included. Not in UG380; checked against every CRC check in
ISE 14.7 BitGen images for the XC6SLX150 and XC6SLX100.

The file is refused (and nothing is written) when:
  * no sync word / MultiBoot header is found,
  * the stream does not write the needed GENERAL registers,
  * a CRC check in the original stream doesn't match the CRC computed by this
    script (unknown stream format, or a corrupt file), unless COR1.CRC_BYPASS
    is set.

Only the first configuration stream is edited unless --all-syncs is given.
Bit-reversed images are written back bit-reversed. Stdlib only, Python 3.6+.
"""

import argparse
import os
import re
import struct
import sys

SYNC = b"\xAA\x99\x55\x66"
REG_CRC, REG_FDRI, REG_CMD, REG_COR1 = 0x00, 0x03, 0x05, 0x0A
REG_GENERAL1, REG_GENERAL2, REG_GENERAL3, REG_GENERAL4 = 0x13, 0x14, 0x15, 0x16
REG_NAMES = {REG_GENERAL1: "GENERAL1", REG_GENERAL2: "GENERAL2",
             REG_GENERAL3: "GENERAL3", REG_GENERAL4: "GENERAL4"}
CMD_RCRC, CMD_DESYNC = 0x7, 0xD
COR1_CRC_BYPASS = 0x0010
CRC_MASK, CRC_POLY = 0x3FFFFF, 0x9081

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


def crc_step(crc, reg, word):
    """Add one 16-bit word written to register reg to the 22-bit CRC."""
    crc = ((crc << 1) & CRC_MASK) ^ (CRC_POLY if crc >> 21 else 0)
    return crc ^ (reg << 16) ^ word


def walk_stream(data, pos, fix=False):
    """Walk the 16-bit packets after a sync word; pos is the offset just past it.

    Returns (writes, checks, end offset):
      writes  Type 1 register writes as (reg, payload offset, words)
      checks  CRC checks as (offset of the 2 CRC words, value in the stream,
              value computed from the stream)
    With fix=True data must be a bytearray, and each check is overwritten
    with the computed value, so the stream's CRCs match its contents.
    """
    writes, checks = [], []
    n = len(data)
    crc = 0

    def check(off):
        stored = ((data[off] << 24) | (data[off + 1] << 16) |
                  (data[off + 2] << 8) | data[off + 3]) & CRC_MASK
        checks.append((off, stored, crc))
        if fix:
            struct.pack_into(">HH", data, off, crc >> 16, crc & 0xFFFF)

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
            pos += 4
            count = (hi << 16) | lo
            if op == 2:
                end = min(pos + 2 * count, n)
                for (w,) in struct.iter_unpack(">H", data[pos:end - (end - pos) % 2]):
                    crc = crc_step(crc, reg, w)
            pos += 2 * count
            # BitGen follows each FDRI write with a 2-word auto-CRC, no header
            if op == 2 and reg == REG_FDRI and pos + 4 <= n:
                check(pos)
                pos += 4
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
            if reg == REG_CRC:
                if len(words) == 2:
                    check(hdr + 2)
                continue
            for w in words:
                crc = crc_step(crc, reg, w)
            if reg == REG_CMD and words[0] & 0x1F == CMD_RCRC:
                crc = 0
            if reg == REG_CMD and words[0] & 0x1F == CMD_DESYNC:
                break
    return writes, checks, pos


def edit_data(orig, new_mb, new_golden, all_syncs):
    """Return (new bytes, list of change descriptions). Raises EditError."""
    off = bit_header_end(orig)
    data, reversed_ = orig, False
    if data.find(SYNC, off) < 0:
        rev = orig.translate(_REV)
        if rev.find(SYNC, off) >= 0:
            data, reversed_ = rev, True
    streams = []          # (offset past the sync word, writes, checks, CRC bypassed)
    s = data.find(SYNC, off)
    while s >= 0 and len(streams) < 16:
        writes, checks, end = walk_stream(data, s + 4)
        bypass = any(r == REG_COR1 and w[0] & COR1_CRC_BYPASS for r, _, w in writes)
        streams.append((s + 4, writes, checks, bypass))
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
    for n, (_, w, checks, bypass) in enumerate(streams, 1):
        bad = [c for c in checks if c[1] != c[2]]
        if bad and not bypass:
            off, stored, computed = bad[0]
            raise EditError("stream %d: the CRC at offset 0x%X is 0x%06X but this script"
                            " computes 0x%06X, so it can't recompute the CRCs after the edit"
                            % (n, off, stored, computed))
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
            old = ((w[hi_idx[-1]][2][0] & 0xFF) << 16) | w[lo_idx[-1]][2][0]
            for i in lo_idx:
                struct.pack_into(">H", buf, w[i][1], addr & 0xFFFF)
            for i in hi_idx:
                struct.pack_into(">H", buf, w[i][1], (w[i][2][0] & 0xFF00) | (addr >> 16))
            changes.append("stream %d: %s image address 0x%06X -> 0x%06X"
                           % (n, label, old, addr))
    if not changes:
        raise EditError("no stream writes the requested registers")
    # Recompute every CRC check after the edit
    for n, (start, _, checks, bypass) in enumerate(streams, 1):
        if bypass or not checks:
            continue
        _, new_checks, _ = walk_stream(buf, start, fix=True)
        updated = sum(1 for old, new in zip(checks, new_checks) if old[1] != new[2])
        changes.append("stream %d: %d of %d CRC values updated"
                       % (n, updated, len(checks)))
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

    def full_image(cor1):
        # Like a BitGen image: FDRI packets each followed by a 2-word auto-CRC,
        # and a CRC register write at the end. CRC values filled in below.
        fdri = struct.pack(">HI", 0x5060, 8) + b"\x12\x34" * 8 + b"\0" * 4
        img = bytearray(b"\xFF" * 16 + SYNC + _t1w(REG_CMD, CMD_RCRC) + _t1w(REG_COR1, cor1) +
                        _t1w(REG_GENERAL1, 0) + _t1w(REG_GENERAL2, 0) + _t1w(REG_GENERAL3, 0) +
                        _t1w(REG_GENERAL4, 0) + _t1w(REG_CMD, 1) + fdri + _t1w(0x01, 0, 1) +
                        fdri + _t1w(REG_CMD, 0x0A) + _t1w(REG_CRC, 0, 0) +
                        _t1w(REG_CMD, CMD_DESYNC) + nop * 4)
        walk_stream(img, img.find(SYNC) + 4, fix=True)
        return bytes(img)
    return hdr, full_image(0x3D00), full_image(0x3D00 | COR1_CRC_BYPASS)


def selftest():
    import tempfile
    ok = True
    log = []
    out = log.append
    hdr, full, bypassed = _samples()
    tmp = tempfile.mkdtemp()

    def p(name, content=None):
        path = os.path.join(tmp, name)
        if content is not None:
            with open(path, "wb") as f:
                f.write(content)
        return path

    def regs(data):
        w, _, _ = walk_stream(data, data.find(SYNC) + 4)
        return {r: v[0] for r, _, v in w}

    def crcs(data):
        """[(stored, computed)] for each CRC check in the stream"""
        _, checks, _ = walk_stream(data, data.find(SYNC) + 4)
        return [(c[1], c[2]) for c in checks]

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
    # CRC checks after the GENERAL writes: all recomputed and valid
    ok &= len(crcs(full)) == 3 and all(a == b for a, b in crcs(full))
    c = p("c.bin", full)
    new = edit_file(c, p("c_out.bin"), 0x050000, 0x000000, False, out)
    ok &= regs(new)[REG_GENERAL2] == 0x0005
    ok &= all(a == b for a, b in crcs(new))
    ok &= all(a != b for (a, _), (b, _) in zip(crcs(full), crcs(new)))
    # a CRC that doesn't match the stream: refused, nothing written
    bad = bytearray(full)
    off = bad.rfind(_t1w(REG_CRC, 0, 0)[:2]) + 2
    bad[off + 3] ^= 1
    try:
        edit_file(p("e.bin", bytes(bad)), p("e_out.bin"), 1, None, False, out)
        ok = False
    except EditError as e:
        ok &= "CRC" in str(e) and not os.path.exists(p("e_out.bin"))
    # COR1.CRC_BYPASS set: edited, CRCs left alone
    new = edit_file(p("f.bin", bypassed), p("f_out.bin"), 0x050000, None, False, out)
    stored = lambda d: [a for a, _ in crcs(d)]
    ok &= regs(new)[REG_GENERAL2] == 0x0005 and stored(new) == stored(bypassed)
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
