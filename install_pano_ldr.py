#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later

"""
# This script was derived from https://github.com/dkgrizzly/panotune
#
# Network discovery and installer to install pano_ldr onto stock factory 
# thin clients without JTAG.
"""

from __future__ import annotations

import argparse
import pathlib
import select
import socket
import struct
import sys
import time

# The pre-commit hook (.githooks/pre-commit) rewrites VERSION_DATE and VERSION_TIME,
# in the formats of gcc's __DATE__ and __TIME__, whenever this file is committed.
VERSION = "0.01"
VERSION_DATE = "Dec 18 2026"
VERSION_TIME = "16:26:34"

# Panologic factory TNP / EP0 constants (:8320 source -> :8321 target)
TNP_DISCOVER_SRC_PORT = 8320
TNP_STREAM_PORT = 8321
TNP_DISCOVER_PORT = TNP_STREAM_PORT

TNP_FLAG_SYN = 0x80
TNP_FLAG_ACK = 0x40
TNP_FLAG_NACK = 0x20
TNP_FLAG_RST = 0x10
TNP_FLAG_DGRAM = 0x08

EP0_OP_CFG_READ = 0
EP0_OP_CFG_WRITE = 1
EP0_OP_CFG_READ_RESP = 2
EP0_OP_MEM_READ = 3
EP0_OP_MEM_WRITE = 4
EP0_OP_MEM_READ_RESP = 5

# -q / --quiet: no progress reports during flash and backup.
QUIET = False

GATEWARE_BYTE_OFF = 0x000000
GATEWARE_MAX_BYTES = 0x0C0000


def fmt_ip(u32: int) -> str:
    return ".".join(str((u32 >> s) & 0xFF) for s in (24, 16, 8, 0))


def fmt_mac(b: bytes) -> str:
    return ":".join(f"{x:02X}" for x in b[:6])


def parse_bit_header(data: bytes):
    """Parse a Xilinx .bit file header (from tools/s6_multiboot_dump.py).

    Return (info dict, offset of raw config data), or (None, 0) if data has no
    valid .bit header. info holds design/part/date/time and data_length."""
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
            if pos + 4 > len(data):
                return None, 0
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


def validate_gateware(data: bytes, max_bytes: int = GATEWARE_MAX_BYTES, hdr_len: int = 0) -> None:
    if len(data) < 64 or len(data) > max_bytes:
        raise ValueError(f"Gateware size {len(data)} out of range [64, {max_bytes}]")
    if b"\xaa\x99\x55\x66" not in data[hdr_len:hdr_len + 256]:
        raise ValueError("Gateware image missing Xilinx sync word 0xAA995566 (pass build/gateware.bin, not .bit)")


# ---------------------------------------------------------------------------
# Panologic TNP / EP0 Codec
# ---------------------------------------------------------------------------
def tnp_pack_hdr(flags: int, seq: int, ack: int, param: int = 0) -> bytes:
    w1 = ((seq & 0xFFF) << 4) | ((ack >> 8) & 0xF)
    w2 = ((ack & 0xFF) << 8) | ((param >> 16) & 0xFF)
    w3 = param & 0xFFFF
    return struct.pack(">BBHHH", 1, flags & 0xFF, w1, w2, w3)


def tnp_unpack_hdr(pkt: bytes) -> tuple[int, int, int, int, bytes]:
    if len(pkt) < 8:
        raise ValueError("Short TNP packet")
    ver, flags, w1, w2, w3 = struct.unpack(">BBHHH", pkt[:8])
    if ver != 1:
        raise ValueError(f"Unsupported TNP version {ver}")
    seq = (w1 >> 4) & 0xFFF
    ack = ((w1 & 0xF) << 8) | ((w2 >> 8) & 0xFF)
    param = ((w2 & 0xFF) << 16) | w3
    return flags, seq, ack, param, pkt[8:]


def tnp_seq_sub(a: int, b: int) -> int:
    d = (a - b) & 0xFFF
    return d - 0x1000 if d > 0x7FF else d


def tnp_pack_ep_msg(ep: int, payload: bytes) -> bytes:
    hdr = ((ep & 0x1F) << 11) | (len(payload) & 0x7FF)
    return struct.pack(">H", hdr) + payload


def tnp_unpack_ep_msgs(buf: bytes) -> list[tuple[int, bytes]]:
    out = []
    pos = 0
    while pos + 2 <= len(buf):
        hdr = struct.unpack(">H", buf[pos:pos + 2])[0]
        pos += 2
        ep = (hdr >> 11) & 0x1F
        mlen = hdr & 0x7FF
        if pos + mlen > len(buf):
            break
        out.append((ep, buf[pos:pos + mlen]))
        pos += mlen
    return out


def ep0_pack_msg(op: int, addr: int, tid: int, words: list[int] | None = None) -> bytes:
    nwords = len(words) if words else 1
    if nwords < 1 or nwords > 16:
        raise ValueError("EP0 nwords must be 1..16")
    b0 = ((op & 0xF) << 4) | ((nwords - 1) & 0xF)
    hdr = struct.pack(
        ">BBBBH",
        b0,
        (addr >> 16) & 0xFF,
        (addr >> 8) & 0xFF,
        addr & 0xFF,
        tid & 0xFFFF,
    )
    if words and op in (EP0_OP_CFG_WRITE, EP0_OP_MEM_WRITE):
        hdr += struct.pack(f">{len(words)}I", *(w & 0xFFFFFFFF for w in words))
    return hdr


def ep0_unpack_msg(msg: bytes) -> tuple[int, int, int, list[int]]:
    if len(msg) < 6:
        raise ValueError("Short EP0 message")
    b0, a2, a1, a0, tid = struct.unpack(">BBBBH", msg[:6])
    op = (b0 >> 4) & 0xF
    nwords = (b0 & 0xF) + 1
    addr = (a2 << 16) | (a1 << 8) | a0
    words: list[int] = []
    pos = 6
    while len(words) < nwords and pos + 4 <= len(msg):
        words.append(struct.unpack(">I", msg[pos:pos + 4])[0])
        pos += 4
    return op, addr, tid, words


def _udp_socket() -> socket.socket:
    """A UDP socket. On Windows an ICMP port unreachable makes the next recvfrom()
    raise ConnectionResetError (WinError 10054); turn that off so a stray ICMP reply
    is ignored as it is on Linux, and the read just times out."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if hasattr(socket, "SIO_UDP_CONNRESET"):
        sock.ioctl(socket.SIO_UDP_CONNRESET, False)
    return sock


class FactoryTnpClient:
    """Clean-room Panologic TNP stream + EP0 register client (UDP :8321)."""

    def __init__(self, host: str, port: int = TNP_STREAM_PORT, timeout: float = 2.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = _udp_socket()
        self.sock.settimeout(0.25)
        self.tx_seq = 0
        self.rx_seq = 0
        self.tid = 1
        self.connected = False
        self._stash: list[tuple[int, bytes]] = []

    def close(self) -> None:
        if self.connected:
            try:
                pkt = tnp_pack_hdr(TNP_FLAG_RST, self.tx_seq, self.rx_seq)
                self.sock.sendto(pkt, (self.host, self.port))
            except OSError:
                pass
            self.connected = False
        self.sock.close()

    def connect(self) -> None:
        deadline = time.monotonic() + self.timeout
        syn_seq = self.tx_seq
        while time.monotonic() < deadline:
            pkt = tnp_pack_hdr(TNP_FLAG_SYN, syn_seq, 0)
            self.sock.sendto(pkt, (self.host, self.port))
            try:
                raw, _ = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            try:
                flags, rseq, _rack, _, _ = tnp_unpack_hdr(raw)
            except ValueError:
                continue
            if (flags & (TNP_FLAG_SYN | TNP_FLAG_ACK)) == (TNP_FLAG_SYN | TNP_FLAG_ACK):
                self.tx_seq = (syn_seq + 1) & 0xFFF
                self.rx_seq = rseq
                ack_pkt = tnp_pack_hdr(TNP_FLAG_ACK, self.tx_seq, self.rx_seq)
                self.sock.sendto(ack_pkt, (self.host, self.port))
                self.connected = True
                return
            if flags & TNP_FLAG_RST:
                raise RuntimeError("Peer rejected TNP connection (RST)")
            # Clear stale session state if a non-SYN, non-RST packet arrives in SYN_SENT
            self.sock.sendto(tnp_pack_hdr(TNP_FLAG_RST, syn_seq, 0), (self.host, self.port))
        raise TimeoutError(f"TNP SYN timeout connecting to {self.host}:{self.port}")

    def _recv_tnp_step(self, pkt_seq: int, acked: bool, wait_until: float) -> tuple[bool, list[tuple[int, bytes]]]:
        """Receive one UDP packet and update cumulative ACK / rx_seq state."""
        self.sock.settimeout(max(0.02, wait_until - time.monotonic()))
        raw, _ = self.sock.recvfrom(2048)
        flags, rseq, rack, _, payload = tnp_unpack_hdr(raw)
        if flags & TNP_FLAG_RST:
            self.connected = False
            raise RuntimeError("Peer sent TNP RST")
        if not acked and (flags & TNP_FLAG_ACK) and tnp_seq_sub(rack, pkt_seq) >= 0:
            acked = True
        if not payload:
            return acked, []
        diff = tnp_seq_sub(rseq, self.rx_seq)
        if diff == 1:
            self.rx_seq = rseq
            self.sock.sendto(tnp_pack_hdr(TNP_FLAG_ACK, self.tx_seq, self.rx_seq), (self.host, self.port))
            return acked, tnp_unpack_ep_msgs(payload)
        if diff <= 0:
            # Duplicate packet: re-ack with last contiguous rx_seq
            self.sock.sendto(tnp_pack_hdr(TNP_FLAG_ACK, self.tx_seq, self.rx_seq), (self.host, self.port))
        else:
            # Out-of-order packet: request retransmission starting after rx_seq
            self.sock.sendto(
                tnp_pack_hdr(TNP_FLAG_NACK, self.tx_seq, (self.rx_seq + 1) & 0xFFF),
                (self.host, self.port),
            )
        return acked, []

    def _ep0_tx_rx(self, op: int, addr: int, words: list[int] | None = None, want_resp: bool = False) -> list[int]:
        if not self.connected:
            raise RuntimeError("Not connected")
        tid = self.tid
        self.tid = (self.tid + 1) & 0xFFFF
        req = ep0_pack_msg(op, addr, tid, words)
        seq = self.tx_seq
        self.tx_seq = (seq + 1) & 0xFFF
        pkt = tnp_pack_hdr(TNP_FLAG_ACK, seq, self.rx_seq) + tnp_pack_ep_msg(0, req)

        deadline = time.monotonic() + self.timeout
        acked = False
        matched_rwords: list[int] | None = None
        while time.monotonic() < deadline:
            if not acked:
                self.sock.sendto(pkt, (self.host, self.port))
            wait_until = min(deadline, time.monotonic() + 0.25)
            while time.monotonic() < wait_until:
                if want_resp:
                    if matched_rwords is None:
                        for idx, (ep, emsg) in enumerate(self._stash):
                            if ep != 0:
                                continue
                            rop, _raddr, rtid, rwords = ep0_unpack_msg(emsg)
                            if rtid == tid and rop in (EP0_OP_CFG_READ_RESP, EP0_OP_MEM_READ_RESP):
                                self._stash.pop(idx)
                                matched_rwords = rwords
                                break
                    if acked and matched_rwords is not None:
                        return matched_rwords
                elif acked:
                    return []

                try:
                    acked, msgs = self._recv_tnp_step(seq, acked, wait_until)
                except socket.timeout:
                    break
                except ValueError:
                    continue

                for ep, emsg in msgs:
                    if ep != 0:
                        self._stash.append((ep, emsg))
                        continue
                    rop, _raddr, rtid, rwords = ep0_unpack_msg(emsg)
                    if want_resp and matched_rwords is None and rtid == tid and rop in (
                        EP0_OP_CFG_READ_RESP, EP0_OP_MEM_READ_RESP
                    ):
                        matched_rwords = rwords
                    else:
                        self._stash.append((ep, emsg))

                if want_resp:
                    if acked and matched_rwords is not None:
                        return matched_rwords
                elif acked:
                    return []
        raise TimeoutError(f"EP0 timeout op={op} addr=0x{addr:X} tid={tid}")

    def cfg_read(self, reg: int) -> int:
        res = self._ep0_tx_rx(EP0_OP_CFG_READ, reg, want_resp=True)
        return res[0] if res else 0

    def mem_read(self, addr: int) -> int:
        res = self._ep0_tx_rx(EP0_OP_MEM_READ, addr, want_resp=True)
        return res[0] if res else 0

    def mem_write(self, addr: int, val: int) -> None:
        self._ep0_tx_rx(EP0_OP_MEM_WRITE, addr, [val & 0xFFFFFFFF], want_resp=False)

    def get_mac(self) -> bytes:
        hi = self.cfg_read(0x10)
        lo = self.cfg_read(0x11)
        return struct.pack(">HI", hi & 0xFFFF, lo & 0xFFFFFFFF)

    def spi_read_word(self, word_addr: int) -> int:
        self.mem_write(0x5001, 0x80000000 | (word_addr & 0xFFFFFF))
        return self.mem_read(0x5000)

    def spi_read_words(self, start_word: int, count: int, batch: int = 32) -> list[int]:
        if not self.connected:
            raise RuntimeError("Not connected")
        batch = max(1, min(64, int(batch)))
        out: list[int] = []
        pos = 0
        while pos < count:
            n = min(batch, count - pos)
            tid_to_idx: dict[int, int] = {}
            ep_chunks = bytearray()
            for i in range(n):
                waddr = 0x80000000 | ((start_word + pos + i) & 0xFFFFFF)
                tid_w = self.tid
                self.tid = (self.tid + 1) & 0xFFFF
                tid_r = self.tid
                self.tid = (self.tid + 1) & 0xFFFF
                tid_to_idx[tid_r] = i
                ep_chunks.extend(tnp_pack_ep_msg(0, ep0_pack_msg(EP0_OP_MEM_WRITE, 0x5001, tid_w, [waddr])))
                ep_chunks.extend(tnp_pack_ep_msg(0, ep0_pack_msg(EP0_OP_MEM_READ, 0x5000, tid_r, None)))

            seq = self.tx_seq
            self.tx_seq = (seq + 1) & 0xFFF
            pkt = tnp_pack_hdr(TNP_FLAG_ACK, seq, self.rx_seq) + bytes(ep_chunks)
            results: list[int | None] = [None] * n
            remaining = n
            deadline = time.monotonic() + max(self.timeout, 3.0)
            acked = False
            while (remaining > 0 or not acked) and time.monotonic() < deadline:
                if not acked:
                    self.sock.sendto(pkt, (self.host, self.port))
                wait_until = min(deadline, time.monotonic() + 0.25)
                while (remaining > 0 or not acked) and time.monotonic() < wait_until:
                    try:
                        acked, msgs = self._recv_tnp_step(seq, acked, wait_until)
                    except socket.timeout:
                        break
                    except ValueError:
                        continue
                    for ep, emsg in msgs:
                        if ep != 0:
                            self._stash.append((ep, emsg))
                            continue
                        rop, _raddr, rtid, rwords = ep0_unpack_msg(emsg)
                        if rop == EP0_OP_MEM_READ_RESP and rtid in tid_to_idx and rwords:
                            ridx = tid_to_idx[rtid]
                            if results[ridx] is None:
                                results[ridx] = rwords[0]
                                remaining -= 1
                        else:
                            self._stash.append((ep, emsg))
            if remaining > 0:
                raise TimeoutError(f"Batched SPI read timeout at word 0x{start_word + pos:06X} (missing {remaining}/{n})")
            out.extend(int(x) for x in results)  # type: ignore[arg-type]
            pos += n
        return out

    def _ep0_send_writes(self, writes: list[tuple[int, int]]) -> None:
        if not self.connected:
            raise RuntimeError("Not connected")
        ep_chunks = bytearray()
        for addr, val in writes:
            tid = self.tid
            self.tid = (self.tid + 1) & 0xFFFF
            ep_chunks.extend(tnp_pack_ep_msg(0, ep0_pack_msg(EP0_OP_MEM_WRITE, addr, tid, [val & 0xFFFFFFFF])))
        seq = self.tx_seq
        self.tx_seq = (seq + 1) & 0xFFF
        pkt = tnp_pack_hdr(TNP_FLAG_ACK, seq, self.rx_seq) + bytes(ep_chunks)

        deadline = time.monotonic() + self.timeout
        acked = False
        while not acked and time.monotonic() < deadline:
            self.sock.sendto(pkt, (self.host, self.port))
            wait_until = min(deadline, time.monotonic() + 0.25)
            while not acked and time.monotonic() < wait_until:
                try:
                    acked, msgs = self._recv_tnp_step(seq, acked, wait_until)
                except socket.timeout:
                    break
                except ValueError:
                    continue
                if msgs:
                    self._stash.extend(msgs)
        if not acked:
            raise TimeoutError(f"EP0 batched write ACK timeout ({len(writes)} writes)")

    def spi_write_word(self, word_addr: int, word_val: int) -> None:
        self._ep0_send_writes([
            (0x5001, 0x80000000 | (word_addr & 0xFFFFFF)),
            (0x5000, word_val & 0xFFFFFFFF),
        ])

    def spi_erase_sector(self, word_addr: int, wait_s: float = 6.0) -> None:
        self.mem_write(0x5001, 0x80000000 | (word_addr & 0xFFFFFF))
        self.mem_write(0x5002, 0x00000000)
        time.sleep(0.02 if self.host == "127.0.0.1" else 3.0)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if self.spi_read_word(word_addr) == 0xFFFFFFFF:
                return
            time.sleep(0.1)
        raise TimeoutError(f"Factory SPI erase timeout at word 0x{word_addr:06X}")


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------
def _local_ipv4_addrs() -> list[str]:
    """This host's IPv4 addresses, loopback left out: the host name's addresses
    (every adapter's, on Windows) plus the one with the default route."""
    addrs: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM):
            addrs.append(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks a route
            addrs.append(s.getsockname()[0])
    except OSError:
        pass
    return [a for a in dict.fromkeys(addrs) if not a.startswith("127.") and a != "0.0.0.0"]


def discover_panos(args: argparse.Namespace) -> list[tuple[str, str]]:
    """Broadcast a TNP discovery probe for args.timeout seconds; return
    (IP, board name) of every stock factory Pano that answers, in order of reply."""
    tnp_sock = _udp_socket()
    tnp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if args.tnp_discover_src_port > 0 and args.broadcast != "127.0.0.1":
        try:
            tnp_sock.bind(("", args.tnp_discover_src_port))
        except OSError as e:
            print(f"Warning: can't bind UDP port {args.tnp_discover_src_port} ({e}); Panos that "
                  f"reply to that port won't be found", file=sys.stderr)
    tnp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    tnp_sock.settimeout(0.05)
    socks = [tnp_sock]
    # Windows sends 255.255.255.255 out of one adapter only (the lowest metric one,
    # often a Hyper-V, WSL or VPN adapter). Also send it from a socket bound to each
    # local address: such a socket broadcasts out of that address's adapter.
    if args.broadcast == "255.255.255.255":
        for ip in _local_ipv4_addrs():
            sock = _udp_socket()
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                try:
                    sock.bind((ip, args.tnp_discover_src_port))
                except OSError:
                    sock.bind((ip, 0))
            except OSError:
                sock.close()
                continue
            socks.append(sock)

    tnp_pkt = tnp_pack_hdr(TNP_FLAG_DGRAM, 0x123, 0) + tnp_pack_ep_msg(0, b"\x00\x00\x00\x00\x00\x01")

    seen_factory: list[tuple[str, str]] = []
    now = time.monotonic()
    end = now + args.timeout
    next_probe = now
    while now < end:
        if now >= next_probe:
            for sock in socks:
                try:
                    sock.sendto(tnp_pkt, (args.broadcast, args.tnp_discover_port))
                except OSError:
                    pass  # e.g. an adapter that is down: the others still probe
            next_probe = now + 0.5
        wait_s = min(0.05, max(0.005, end - now))
        readable, _, _ = select.select(socks, [], [], wait_s)
        for sock in readable:
            try:
                data, addr = sock.recvfrom(2048)
            except OSError:
                continue
            ip = addr[0]
            if ip not in (f[0] for f in seen_factory):
                try:
                    flags, _seq, _ack, _p, pay = tnp_unpack_hdr(data)
                except ValueError:
                    continue
                if not (flags & TNP_FLAG_DGRAM):
                    continue
                for ep, emsg in tnp_unpack_ep_msgs(pay):
                    if ep != 0:
                        continue
                    try:
                        rop, _raddr, _rtid, rwords = ep0_unpack_msg(emsg)
                    except ValueError:
                        continue
                    if rop == EP0_OP_CFG_READ_RESP:
                        name = factory_board_name(rwords[0]) if rwords else "unknown board"
                        seen_factory.append((ip, name))
                        break
        now = time.monotonic()

    for sock in socks:
        sock.close()
    return seen_factory


def print_panos(panos: list[tuple[str, str]]) -> None:
    for ip, name in panos:
        print(f"{ip:15s}  {name}")


def cmd_discover(args: argparse.Namespace) -> int:
    found = discover_panos(args)
    print_panos(found)
    return 0 if found else 1


def _probe_factory_strict(host: str, port: int = TNP_STREAM_PORT, timeout: float = 2.0) -> dict:
    cli = FactoryTnpClient(host, port=port, timeout=timeout)
    try:
        cli.connect()
        board_id = cli.cfg_read(0)
        fpga_rev = cli.cfg_read(1)
        mac = cli.get_mac()
        spi0 = cli.spi_read_word(0)
        spi1 = cli.spi_read_word(1)
        serial = None
        entry = FACTORY_BOARDS.get(board_id)
        data_off = FACTORY_DATA_OFF.get(entry[1]) if entry else None
        if data_off is not None:
            words = cli.spi_read_words(data_off >> 2, FACTORY_DATA_BYTES // 4)
            serial = parse_factory_serial(b"".join(struct.pack(">I", w) for w in words))
        return {
            "proto": "factory",
            "board_id": board_id,
            "fpga_rev": fpga_rev,
            "mac": fmt_mac(mac),
            "spi0": spi0,
            "spi1": spi1,
            "serial": serial,
        }
    finally:
        cli.close()


def cmd_probe(args: argparse.Namespace, fail_msg: str | None = None) -> int:
    """Probe args.host and show what it reports. On failure print fail_msg if
    given, else the probe error, and return 1."""
    try:
        res_fac = _probe_factory_strict(args.host, args.tnp_port)
    except Exception as e:
        print(fail_msg or f"ERROR: Failed to probe {args.host} via factory: {e}", file=sys.stderr)
        return 1
    maj = (res_fac["fpga_rev"] >> 16) & 0xFFFF
    minr = res_fac["fpga_rev"] & 0xFFFF
    print(f"  IP:            {args.host}")
    print(f"  Board:         {factory_board_name(res_fac['board_id'])}")
    print(f"  Serial number: {res_fac['serial'] or 'unknown'}")
    print(f"  FPGA:          {factory_board_fpga(res_fac['board_id'])}")
    err = check_supported(res_fac["board_id"])
    if err:
        print(err, file=sys.stderr)
        return 1
    # Program pano_ldr at the MultiBoot image address of the Pano's MultiBoot header.
    try:
        addrs = read_multiboot_addrs(args)
    except Exception as e:
        print(f"Error: Can't read the MultiBoot header from {args.host}: {e}", file=sys.stderr)
        return 1
    if addrs is None:
        print("Error: No MultiBoot header found at 0x000000.", file=sys.stderr)
        return 1
    offset, golden = addrs
    args.gateware_offset = offset
    args.golden_offset = GOLDEN_OFF_DEFAULT if golden is None else golden
    args.mac = res_fac["mac"]
    args.gateware = str(prebuilt_bitfile(factory_board_fpga(res_fac["board_id"])))
    args.board_name = factory_board_name(res_fac["board_id"])
    args.serial = res_fac["serial"]
    args.flash_bytes = FACTORY_BOARDS[res_fac["board_id"]][1]
    args.gateware_max_bytes = board_gateware(res_fac["board_id"])[0]
    std_off = board_gateware(res_fac["board_id"])[1]
    note = "" if offset == std_off else " (non-standard)"
    print(f"  Flash at:      0x{offset:06X}{note}")
    print(f"  MAC:           {res_fac['mac']}")
    print(f"  Gateware Rev:  {maj}.{minr} (0x{res_fac['fpga_rev']:08X})")
    return 0


MULTIBOOT_HDR_BYTES = 256  # flash bytes read from 0x000000 to find the MultiBoot header

# Copied from the packet decoder in tools/s6_multiboot_dump.py (UG380 ch. 5 and 7),
# cut down to what finding the MultiBoot image address needs.
S6_SYNC = b"\xAA\x99\x55\x66"
S6_REG_CMD, S6_REG_GENERAL1, S6_REG_GENERAL2 = 0x05, 0x13, 0x14
S6_REG_GENERAL3, S6_REG_GENERAL4 = 0x15, 0x16  # golden (fallback) image address
GOLDEN_OFF_DEFAULT = 0x040000  # stock golden image address (pano_progfpga/Series2.md)
S6_CMD_DESYNC, S6_CMD_IPROG = 0x0D, 0x0E
_BITREV = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


def parse_multiboot_addrs(data: bytes) -> tuple[int, int | None] | None:
    """(MultiBoot image address (GENERAL1/2), golden image address (GENERAL3/4) or
    None if the header doesn't set it) of the Spartan-6 MultiBoot header at the
    start of data, or None if data doesn't start with one."""
    regs = _parse_multiboot_regs(data)
    if regs is None:
        return None
    mb = ((regs.get(S6_REG_GENERAL2, 0) & 0xFF) << 16) | regs.get(S6_REG_GENERAL1, 0)
    golden = None
    if S6_REG_GENERAL3 in regs or S6_REG_GENERAL4 in regs:
        golden = ((regs.get(S6_REG_GENERAL4, 0) & 0xFF) << 16) | regs.get(S6_REG_GENERAL3, 0)
    return mb, golden


def _parse_multiboot_regs(data: bytes) -> dict[int, int] | None:
    """Registers written by the Spartan-6 MultiBoot header at the start of data, up to
    its IPROG, or None if data doesn't start with one (no sync word, no IPROG, or
    no MultiBoot address).
    16-bit big-endian words; Type 1 header [15:13]=001, [12:11]=opcode (10 = write),
    [10:5]=register, [4:0]=word count; Type 2 header is followed by a 32-bit count."""
    pos = data.find(S6_SYNC)
    if pos < 0:
        data = data.translate(_BITREV)  # bit-swapped (SelectMAP style) image
        pos = data.find(S6_SYNC)
        if pos < 0:
            return None
    pos += len(S6_SYNC)
    regs: dict[int, int] = {}
    while pos + 2 <= len(data):
        (h,) = struct.unpack_from(">H", data, pos)
        pos += 2
        ptype, op, reg, wc = h >> 13, (h >> 11) & 3, (h >> 5) & 0x3F, h & 0x1F
        if ptype == 2:  # skip the payload
            if pos + 4 > len(data):
                break
            (count,) = struct.unpack_from(">I", data, pos)
            pos += 4 + count * 2
            continue
        if ptype != 1 or h == 0xFFFF:  # end of the stream (padding / erased flash)
            break
        if op != 2 or wc == 0:  # NOP or read
            pos += wc * 2
            continue
        if pos + wc * 2 > len(data):
            break
        payload = struct.unpack_from(f">{wc}H", data, pos)
        pos += wc * 2
        if reg == S6_REG_CMD:
            cmd = payload[0] & 0x1F
            if cmd == S6_CMD_IPROG:
                if S6_REG_GENERAL1 not in regs and S6_REG_GENERAL2 not in regs:
                    return None
                return regs
            if cmd == S6_CMD_DESYNC:
                break
        elif wc == 1:
            regs[reg] = payload[0]
    return None


def read_multiboot_addrs(args: argparse.Namespace) -> tuple[int, int | None] | None:
    """Read the MultiBoot header at flash 0x000000 of args.host and return its
    (MultiBoot image address, golden image address or None), or None if there is
    no MultiBoot header."""
    cli = FactoryTnpClient(args.host, port=args.tnp_port, timeout=3.0)
    try:
        cli.connect()
        words = cli.spi_read_words(0, MULTIBOOT_HDR_BYTES // 4, batch=args.batch)
    finally:
        cli.close()
    return parse_multiboot_addrs(b"".join(struct.pack(">I", w) for w in words))


def _pad_words_ff(data: bytes) -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + (b"\xFF" * (4 - rem))


def _fmt_secs(t: float) -> str:
    """'X mins, Y seconds' (minutes omitted under one minute). Under a second
    rounds up to 1 second, never '0 seconds'."""
    t = max(1, int(t + 0.5))
    m, sec = divmod(t, 60)
    s_txt = f"{sec} second" + ("" if sec == 1 else "s")
    return f"{m} min" + ("" if m == 1 else "s") + f", {s_txt}" if m else s_txt


class _Eta:
    """Remaining-time estimate from the running average time per finished block."""

    def __init__(self, total_blocks: int):
        self.total = total_blocks
        self.done = 0
        self.t0 = time.monotonic()

    def block_done(self) -> None:
        self.done += 1

    def text(self) -> str:
        if self.done == 0:
            return ""
        avg = (time.monotonic() - self.t0) / self.done
        return f", {_fmt_secs(avg * (self.total - self.done))} remaining"


def _factory_program_region(cli: FactoryTnpClient, byte_off: int, data: bytes, label: str,
                            erase_size: int = 0x10000, erase_head: bool = True) -> None:
    """Erase the sectors the region touches, then program it. erase_head=False skips
    erasing a partially covered first sector (the region there must already read 0xFF)."""
    padded = _pad_words_ff(data)
    start_sec = byte_off - (byte_off % erase_size)
    end_sec = (byte_off + len(padded) - 1) // erase_size * erase_size
    sectors = list(range(start_sec, end_sec + 1, erase_size))
    if sectors and sectors[0] != byte_off and not erase_head:
        print(f"  Not erasing SPI sector 0x{sectors[0]:06X} for {label} (partial head sector)")
        sectors = sectors[1:]
    eta = _Eta(len(sectors))
    for i, sec in enumerate(sectors):
        if not QUIET:
            print(f"  Erasing {label}: {i * 100 // len(sectors)}%{eta.text()}" + " " * 10,
                  end="\r", flush=True)
        cli.spi_erase_sector(sec >> 2)
        eta.block_done()
    if sectors:
        print(f"  Erasing {label}: 100%, {len(sectors)} x {erase_size // 1024} KB sectors in "
              f"{_fmt_secs(time.monotonic() - eta.t0)}." + " " * 20)

    total_words = len(padded) // 4
    base_word = byte_off >> 2
    # Blocks are the 256-byte SPI pages (64 words) the region touches.
    eta = _Eta((base_word + total_words - 1) // 64 - base_word // 64 + 1 if total_words else 0)
    last_pct, last_t = -1, 0.0
    for idx in range(total_words):
        w = struct.unpack_from(">I", padded, idx * 4)[0]
        waddr = base_word + idx
        cli.spi_write_word(waddr, w)
        if (waddr & 0x3F) == 0x3F:
            time.sleep(0.01)
        if (waddr & 0x3F) == 0x3F or idx + 1 == total_words:
            eta.block_done()
        pct = (idx + 1) * 100 // total_words
        now = time.monotonic()
        if not QUIET and (pct != last_pct or now - last_t >= 0.5):
            last_pct, last_t = pct, now
            print(f"  Programming {label}: {pct}%{eta.text() if pct < 100 else ''}" + " " * 10,
                  end="\r", flush=True)
    time.sleep(0.01)
    if total_words:
        print(f"  Programming {label}: 100% in {_fmt_secs(time.monotonic() - eta.t0)}." + " " * 20)


def _factory_verify_region(cli: FactoryTnpClient, byte_off: int, data: bytes, label: str, batch: int = 32) -> None:
    padded = _pad_words_ff(data)
    total_words = len(padded) // 4
    base_word = byte_off >> 2
    chunk_words = max(1, min(64, int(batch))) * 16
    eta = _Eta((total_words + chunk_words - 1) // chunk_words)
    done = 0
    while done < total_words:
        nwords = min(chunk_words, total_words - done)
        words = cli.spi_read_words(base_word + done, nwords, batch=batch)
        for i, got in enumerate(words):
            w_idx = done + i
            exp = struct.unpack_from(">I", padded, w_idx * 4)[0]
            if got != exp:
                raise RuntimeError(
                    f"Verify mismatch {label} word 0x{base_word + w_idx:06X}: got=0x{got:08X} exp=0x{exp:08X}"
                )
        done += nwords
        eta.block_done()
        if not QUIET and done < total_words:
            pct = (done * 100) // total_words
            print(f"  Verifying {label}: {pct}%{eta.text()}" + " " * 10, end="\r", flush=True)
    if total_words:
        print(f"  Verifying {label}: 100% in {_fmt_secs(time.monotonic() - eta.t0)}." + " " * 20)


def flash_via_factory(args: argparse.Namespace, gw_data: bytes,
                      gw_off: int = GATEWARE_BYTE_OFF, erase_size: int = 0x10000,
                      gw_erase_head: bool = True) -> int:
    # Head-sector bytes the gateware will program without an erase: [gw_off, end of sector or image).
    blank_check = None
    if not gw_erase_head and gw_off % erase_size:
        sec_end = gw_off - (gw_off % erase_size) + erase_size
        blank_check = (gw_off, min(sec_end, gw_off + len(gw_data)))
    if gw_off % 4:
        # SPI writes are word-granular: pad the head with 0xFF (erased state, a no-op to program).
        lead = gw_off % 4
        gw_data = b"\xFF" * lead + gw_data
        gw_off -= lead
    cli = FactoryTnpClient(args.host, port=args.tnp_port, timeout=3.0)
    try:
        cli.connect()
        board_id = cli.cfg_read(0)
        fpga_rev = cli.cfg_read(1)
        if fpga_rev <= 0x3000C:
            raise RuntimeError(f"Unsupported legacy FPGA rev 0x{fpga_rev:08X} (need > 0x3000C)")
        mac = fmt_mac(cli.get_mac())

        if blank_check is not None:
            b_start, b_end = blank_check
            w_start = b_start & ~3
            nwords = (b_end - w_start + 3) // 4
            raw = b"".join(struct.pack(">I", w)
                           for w in cli.spi_read_words(w_start >> 2, nwords, batch=args.batch))
            span = raw[b_start - w_start:b_end - w_start]
            bad = next((i for i, b in enumerate(span) if b != 0xFF), None)
            if bad is not None:
                print(f"ERROR: SPI 0x{b_start + bad:06X} reads 0x{span[bad]:02X}, not erased: cannot program "
                      f"0x{b_start:06X}..0x{b_end - 1:06X} without erasing its sector. Aborted, nothing written.",
                      file=sys.stderr)
                return 1

        if args.dry_run:
            print(f"Dry run OK (factory TNP): MAC={mac} "
                  f"gateware={len(gw_data)} B @0x{gw_off:06X}")
            return 0

        t_start = time.monotonic()
        cli.mem_write(0xFC, 1)
        try:
            _factory_program_region(cli, gw_off, gw_data, "gateware", erase_size, erase_head=gw_erase_head)
        finally:
            cli.mem_write(0xFC, 0)

        _factory_verify_region(cli, gw_off, gw_data, "gateware", batch=args.batch)

        print(f"Total erase, program and verify time: {_fmt_secs(time.monotonic() - t_start)}.")
        print(f"Programming and verification complete, power cycle device to restart.")
        return 0
    finally:
        cli.close()


FACTORY_SPI_MAX_BYTES = 0x1000000  # 24-bit SPI addressing limit

# Full uncompressed bitstream size per FPGA part (largest gateware image it can take).
GATEWARE_BYTES_G1 = GATEWARE_MAX_BYTES  # XC3S1600E: 786432 (G1 0x000000..0x0BFFFF slot)
GATEWARE_BYTES_LX150 = 4220212          # XC6SLX150
GATEWARE_BYTES_LX100 = 3317908          # XC6SLX100

# Gateware SPI offset per FPGA type (GATEWARE_OFF_BOARD overrides it per board).
GATEWARE_OFF_XC3S1600E = GATEWARE_BYTE_OFF  # 0x000000 (G1)
GATEWARE_OFF_LX150 = 0x480000               # G2_GATEWARE_FLASH_OFFSET (MultiBoot, after factory Golden)
GATEWARE_OFF_LX100 = 0x380000               # G2 Rev C, G1+ (pano_progfpga/Series2.md)

# FPGA type -> (max gateware bytes, gateware SPI offset).
FPGA_GATEWARE = {
    "XC3S1600E": (GATEWARE_BYTES_G1,    GATEWARE_OFF_XC3S1600E),
    "XC6SLX150": (GATEWARE_BYTES_LX150, GATEWARE_OFF_LX150),
    "XC6SLX100": (GATEWARE_BYTES_LX100, GATEWARE_OFF_LX100),
}

# Factory board ID (TNP cfg reg 0, as reported by discovery) -> (name, SPI flash bytes, FPGA).
# FPGA types from https://github.com/tomverbeure/panologic-g2/wiki/Identifying-different-Pano-generations-and-revisions
FACTORY_BOARDS = {
    0x00050000: ("Pano G1",        0x0100000, "XC3S1600E"),  # 1 MB
    0x10010001: ("Pano G1+",       0x0800000, "XC6SLX100"),  # 8 MB
    0x08010000: ("Pano G2 Rev B",  0x1000000, "XC6SLX150"),  # 16 MB
    0x08010002: ("Pano G2 Rev C",  0x0800000, "XC6SLX100"),  # 8 MB
    0x08011000: ("Fujitsu DZ22-2", 0x1000000, "XC6SLX150"),  # 16 MB
}

# Boards whose MultiBoot image address differs from their FPGA type's.
GATEWARE_OFF_BOARD = {
}


# SPI flash size -> offset of the factory data block
# (https://github.com/tomverbeure/panologic-g2/wiki/Pano-Data-Block).
FACTORY_DATA_OFF = {
    0x0100000: 0x0E0000,  # G1
    0x0800000: 0x6C0000,  # G2 Rev C
    0x1000000: 0x8C0000,  # G2 Rev B, DZ22-2
}
FACTORY_DATA_BYTES = 256
BACKUP_SLACK_BYTES = 64  # read this many bytes past the expected end of each backup region
PANO_DATA_END_FF = 64    # a Pano data backup stops after this many consecutive 0xFF bytes
FACTORY_TYPE_CFG_WR = 0x1000
FACTORY_TYPE_WR = 0x4000
FACTORY_REG_SN_FIRST = 0x04
FACTORY_REG_SN_LAST = 0x07


def parse_factory_serial(data: bytes) -> str | None:
    """Serial number from a factory data block: 8 byte big-endian records
    <type16><reg16><value32>, ending at type 0xFFFF. CFG WR registers 0x04-0x07
    hold the 16 character ASCII serial number, each register's bytes reversed.
    None if the block is invalid or has no complete serial number."""
    sn = bytearray(16)
    have = 0
    for pos in range(0, len(data) - 7, 8):
        rtype, reg = struct.unpack_from(">HH", data, pos)
        if rtype == 0xFFFF:
            break
        if rtype not in (FACTORY_TYPE_CFG_WR, FACTORY_TYPE_WR):
            return None
        if rtype == FACTORY_TYPE_CFG_WR and FACTORY_REG_SN_FIRST <= reg <= FACTORY_REG_SN_LAST:
            i = (reg - FACTORY_REG_SN_FIRST) * 4
            sn[i:i + 4] = data[pos + 4:pos + 8][::-1]
            have |= 1 << (reg - FACTORY_REG_SN_FIRST)
    if have != 0xF:
        return None
    text = sn.split(b"\0", 1)[0].decode("ascii", "replace").strip()
    # The serial becomes a file name: keep only safe characters.
    text = "".join(c for c in text if c.isalnum() or c in "-_.")
    return text or None


def board_gateware(board_id: int) -> tuple[int, int]:
    """(max gateware bytes, expected gateware SPI offset) for a known board ID."""
    gw_max, gw_off = FPGA_GATEWARE[FACTORY_BOARDS[board_id][2]]
    return gw_max, GATEWARE_OFF_BOARD.get(board_id, gw_off)


PREBUILT_DIR = pathlib.Path(__file__).resolve().parent / "prebuilt"
BACKUP_DIR = pathlib.Path(__file__).resolve().parent / "backups"


def prebuilt_bitfile(fpga: str) -> pathlib.Path:
    """The prebuilt pano_ldr bitstream for an FPGA type: rev C build for the
    XC6SLX100, rev B build otherwise."""
    return PREBUILT_DIR / ("pano-g2-c.bit" if fpga == "XC6SLX100" else "pano-g2.bit")


# FPGAs pano_ldr is built for: installing is allowed only on boards with one of these.
SUPPORTED_FPGAS = {"XC6SLX100", "XC6SLX150"}


def check_supported(board_id: int) -> str | None:
    """Return None if pano_ldr can be installed on board_id, else an error message."""
    entry = FACTORY_BOARDS.get(board_id)
    if entry is None:
        return (f"Error: Unknown board ID 0x{board_id:08X}. Pano_ldr only supports Panos "
                f"based on the {' and '.join(sorted(SUPPORTED_FPGAS))}.")
    name, fpga = entry[0], entry[2]
    if fpga in SUPPORTED_FPGAS:
        return None
    if fpga == "XC3S1600E":
        return "Error: Pano_ldr does not support the G1 model."
    return f"Error: Pano_ldr does not support the {name} ({fpga})."

def flash_erase_size(flash_bytes: int | None) -> int:
    """SPI erase sector size: 256 KB on 16 MB parts (M25P128), 64 KB on smaller ones.
    Unknown size: assume the larger sector."""
    if flash_bytes is None or flash_bytes >= 0x1000000:
        return 0x40000
    return 0x10000


def ask_yes_no(args: argparse.Namespace, question: str) -> bool | None:
    """Ask a y/N question. --yes or --dry-run answers yes; None if no terminal to ask on."""
    if args.yes or args.dry_run:
        return True
    if not sys.stdin.isatty():
        print(f"ERROR: Need an answer to \"{question}\" but stdin is not a terminal; "
              "pass --yes to answer yes", file=sys.stderr)
        return None
    try:
        ans = input(f"{question} [y/N] ")
    except EOFError:
        return None
    return ans.strip().lower() in ("y", "yes")


def confirm(args: argparse.Namespace, warnings: list[str]) -> bool:
    """Print warnings and ask to continue. --yes or --dry-run skips the prompt."""
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    if not warnings:
        return True
    return bool(ask_yes_no(args, "Continue?"))


def factory_board_name(board_id: int) -> str:
    entry = FACTORY_BOARDS.get(board_id)
    return entry[0] if entry else "unknown board"


def factory_board_fpga(board_id: int) -> str:
    entry = FACTORY_BOARDS.get(board_id)
    return entry[2] if entry else "unknown"


def _write_backup_report(out_path: pathlib.Path, data: bytes, host: str, mac: str, proto: str,
                         elapsed: float) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    msg = f"Complete in {_fmt_secs(elapsed)}."
    # Replace the progress line, padded to clear what's left of it.
    print(msg if QUIET else "\r" + msg + " " * 40)


def backup_via_factory(args: argparse.Namespace, out_path: pathlib.Path,
                       offset: int, size: int, batch: int, label: str = "flash",
                       stop_ff: int = 0) -> int:
    """Back up size bytes of SPI flash from offset to out_path. With stop_ff, stop
    early once stop_ff consecutive 0xFF bytes have been read (erased flash past the
    end of the data); the file then ends with those 0xFF bytes."""
    if (offset % 4) != 0 or (size % 4) != 0:
        raise ValueError("Factory SPI backup requires 4-byte aligned offset and size")
    cli = FactoryTnpClient(args.host, port=args.tnp_port, timeout=3.0)
    try:
        cli.connect()
        board_id = cli.cfg_read(0)
        fpga_rev = cli.cfg_read(1)
        if fpga_rev <= 0x3000C:
            raise RuntimeError(f"Unsupported legacy FPGA rev 0x{fpga_rev:08X} (need > 0x3000C)")
        mac = fmt_mac(cli.get_mac())
        cli.mem_write(0xFC, 0)  # Read-only guarantee: keep SPI write lock disabled
        try:
            shown = out_path.resolve().relative_to(BACKUP_DIR.parent)
        except ValueError:
            shown = out_path
        print(f"Backing up {label} {shown}...")

        buf = bytearray()
        word_off = offset >> 2
        total_words = size >> 2
        done = 0
        chunk_words = max(1, min(64, batch)) * 16
        if stop_ff:
            chunk_words = max(1, stop_ff // 4)  # read little past the end of the data
        eta = _Eta((total_words + chunk_words - 1) // chunk_words)
        ff_run = 0
        while done < total_words:
            nwords = min(chunk_words, total_words - done)
            words = cli.spi_read_words(word_off + done, nwords, batch=batch)
            for w in words:
                buf.extend(struct.pack(">I", w))
            done += nwords
            if stop_ff:
                for i in range(len(buf) - nwords * 4, len(buf)):
                    ff_run = ff_run + 1 if buf[i] == 0xFF else 0
                    if ff_run >= stop_ff:
                        del buf[i + 1:]
                        break
                if ff_run >= stop_ff:
                    break
            eta.block_done()
            if not QUIET:
                pct = (done * 100) // total_words
                print(f"  {pct}%{eta.text() if pct < 100 else ''}" + " " * 10,
                      end="\r", flush=True)

        _write_backup_report(out_path, bytes(buf), args.host, mac, "factory TNP",
                             time.monotonic() - eta.t0)
        return 0
    finally:
        cli.close()


def target_flash_bytes(args: argparse.Namespace, probe: dict | None = None) -> int | None:
    """SPI flash size of the target, or None if it cannot be determined (unknown
    factory board ID). probe is an earlier factory probe result, reused to avoid
    probing again. Factory TNP has no RDID query: the size comes from the board ID."""
    fac = probe
    if fac is None:
        try:
            fac = _probe_factory_strict(args.host, args.tnp_port)
        except Exception as e:
            raise RuntimeError(f"Factory probe of {args.host} failed: {e}") from e
    board_id = int(fac["board_id"])
    entry = FACTORY_BOARDS.get(board_id)
    if entry is None:
        print(f"Factory board ID 0x{board_id:08X} is not a known board", file=sys.stderr)
        return None
    name, fbytes = entry[0], entry[1]
    print(f"Factory board ID 0x{board_id:08X} ({name}): {fbytes // 0x100000} MB SPI flash")
    return fbytes


def cmd_backup(args: argparse.Namespace) -> int:
    offset = int(args.offset)
    size = None if args.size is None else int(args.size)
    if offset < 0 or (size is not None and size <= 0):
        print("ERROR: Backup offset must be >= 0 and size > 0", file=sys.stderr)
        return 1
    try:
        max_bytes = target_flash_bytes(args)
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if max_bytes is None:
        if size is None:
            print("ERROR: Flash size cannot be determined, specify --size", file=sys.stderr)
            return 1
        max_bytes = FACTORY_SPI_MAX_BYTES
    if size is None:
        size = max_bytes - offset
        if size <= 0:
            print(f"ERROR: Backup offset 0x{offset:X} is beyond flash size 0x{max_bytes:X}", file=sys.stderr)
            return 1
    if (offset + size) > max_bytes:
        print(f"ERROR: Backup range [0x{offset:X}, 0x{offset + size:X}) exceeds flash size 0x{max_bytes:X}", file=sys.stderr)
        return 1
    return backup_via_factory(args, pathlib.Path(args.output), offset, size, args.batch)


def cmd_flash(args: argparse.Namespace) -> int:
    gw_max = GATEWARE_MAX_BYTES
    gw_off = GATEWARE_BYTE_OFF
    gw_erase_head = True
    flash_bytes_fac = None
    multiboot = True  # flash layout keeps a MultiBoot header at 0x000000 (G2 family / unknown)
    # Gateware limit and SPI offset come from the board (board_gateware()), erase size from its flash size.
    try:
        probe = _probe_factory_strict(args.host, args.tnp_port)
    except Exception as e:
        print(f"ERROR: Factory probe of {args.host} failed: {e}", file=sys.stderr)
        return 1
    board_id = int(probe["board_id"])
    entry = FACTORY_BOARDS.get(board_id)
    if entry is not None:
        _, flash_bytes_fac, _ = entry
        gw_max, gw_off = board_gateware(board_id)
        multiboot = gw_off != 0
    elif args.gateware_max is None or args.gateware_offset is None:
        print(f"ERROR: Factory board ID 0x{board_id:08X} is not a known board.",
              file=sys.stderr)
        return 1
    erase_size = flash_erase_size(flash_bytes_fac)
    if args.gateware_max is not None:
        gw_max = int(args.gateware_max)
    if args.gateware_offset is not None:
        gw_off = int(args.gateware_offset)
        if gw_off < 0:
            print(f"ERROR: --gateware-offset 0x{gw_off:X} must not be negative", file=sys.stderr)
            return 1

    gw_data = pathlib.Path(args.gateware).read_bytes()
    hdr_len = 0
    if pathlib.Path(args.gateware).suffix.lower() == ".bit":
        info, hdr_len = parse_bit_header(gw_data)
        if info is None:
            print("ERROR: Failed to parse bit file header.", file=sys.stderr)
            return 1
        gw_max += hdr_len
    validate_gateware(gw_data, gw_max, hdr_len)

    gw_raw_end = gw_off + len(gw_data)
    limit = flash_bytes_fac if flash_bytes_fac is not None else FACTORY_SPI_MAX_BYTES
    if gw_raw_end > limit:
        print(f"ERROR: Gateware at 0x{gw_off:06X} ({len(gw_data)} B) runs past end of flash 0x{limit:X}",
              file=sys.stderr)
        return 1
    er_start = gw_off - (gw_off % erase_size)

    if gw_off == 0 and multiboot:
        if not confirm(args, ["Gateware offset 0x000000 overwrites the MultiBoot header; "
                              "the board will no longer boot through it"]):
            print("Aborted.", file=sys.stderr)
            return 1
    if gw_off % erase_size:
        print(f"WARNING: Gateware offset 0x{gw_off:06X} is not a multiple of the "
              f"{erase_size // 1024} KB erase size. Erasing sector 0x{er_start:06X} first also wipes "
              f"the {gw_off - er_start} B before the gateware; not erasing it only works if the "
              f"gateware's part of that sector already reads 0xFF.", file=sys.stderr)
        if args.no_erase:
            ans = False
            print(f"--no-erase: not erasing sector 0x{er_start:06X}")
        else:
            ans = ask_yes_no(args, f"Erase sector 0x{er_start:06X} first?")
            if ans is None:
                return 1
            if args.dry_run:
                print(f"Dry run: would erase sector 0x{er_start:06X} first "
                      "(pass --no-erase to check the skip path; asked when not a dry run)")
        gw_erase_head = ans

    if getattr(args, "backup", None):
        bpath = pathlib.Path(args.backup)
        try:
            flash_bytes = target_flash_bytes(args, probe)
        except RuntimeError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
        if args.backup_size is not None:
            bk_size = int(args.backup_size)
            limit = flash_bytes if flash_bytes is not None else FACTORY_SPI_MAX_BYTES
            if bk_size <= 0 or bk_size > limit:
                print(f"ERROR: --backup-size 0x{bk_size:X} must be in 1..0x{limit:X} (flash size)", file=sys.stderr)
                return 1
        elif flash_bytes is None:
            print("ERROR: Flash size cannot be determined, specify --backup-size", file=sys.stderr)
            return 1
        else:
            bk_size = flash_bytes
        if args.dry_run:
            print(f"Dry run OK: would back up {bk_size} B SPI flash to {bpath} before flashing")
        else:
            rc = backup_via_factory(args, bpath, 0, bk_size, args.batch)
            if rc != 0:
                return rc

    return flash_via_factory(args, gw_data, gw_off, erase_size, gw_erase_head)


def backup_mode(args: argparse.Namespace) -> str:
    """What the command line asks to back up: "pano_data", "quick" or "full"."""
    if args.backup_pano_data:
        return "pano_data"
    return "full" if args.backup_full else "quick"


def backup_regions(args: argparse.Namespace, mode: str | None = None) -> list[tuple[str, pathlib.Path, int, int]]:
    """(label, file, flash offset, length) of each backup file. In "full" mode the whole
    flash goes to flash.bin (--backup-full); "quick" (the default) saves only the
    MultiBoot header, MultiBoot image and Pano data, each its expected length plus
    BACKUP_SLACK_BYTES, and --backup-golden adds the golden image; "pano_data"
    (--backup-pano-data) saves only the Pano data. The Pano data length is at most
    the rest of its erase sector: the backup stops at the end of the data (see
    PANO_DATA_END_FF). All files go in BACKUP_DIR/<serial>, created when the first
    file is saved. mode defaults to backup_mode(args)."""
    name = args.serial or args.mac.replace(":", "-")
    bdir = BACKUP_DIR / name
    if mode is None:
        mode = backup_mode(args)
    if mode == "full":
        return [("entire flash", bdir / "flash.bin", 0, args.flash_bytes)]
    erase = flash_erase_size(args.flash_bytes)
    data_off = FACTORY_DATA_OFF[args.flash_bytes]
    data_len = erase - data_off % erase
    pano_data = ("pano data", bdir / "pano_data.bin", data_off, data_len)
    if mode == "pano_data":
        return [pano_data]
    img_off = args.gateware_offset
    img_len = min(args.gateware_max_bytes + BACKUP_SLACK_BYTES, args.flash_bytes - img_off)
    regions = [
        ("multiboot header", bdir / "multiboot_hdr.bin", 0,
         MULTIBOOT_HDR_BYTES + BACKUP_SLACK_BYTES),
        ("multiboot image", bdir / "multiboot_image.bin", img_off, img_len),
        pano_data,
    ]
    if args.backup_golden:
        gold_off = args.golden_offset
        # Same size as the MultiBoot image, but not past the start of the next region.
        gold_end = min([args.flash_bytes] + [o for o in (img_off, data_off) if o > gold_off])
        gold_len = min(args.gateware_max_bytes + BACKUP_SLACK_BYTES, gold_end - gold_off)
        regions.insert(1, ("golden image", bdir / "golden_image.bin", gold_off, gold_len))
    return regions


def backup_factory_image(args: argparse.Namespace) -> int:
    t_total = 0.0  # time spent backing up, not waiting at the overwrite prompts
    n_done = 0
    for label, bpath, off, size in backup_regions(args):
        if bpath.exists() and not args.overwrite and not args.dry_run:
            try:
                ans = input(f"{bpath} exists. Overwrite? [y/N] ")
            except EOFError:
                ans = ""
            if ans.strip().lower() not in ("y", "yes"):
                print(f"Skipping {label}")
                continue
        if args.dry_run:
            limit = " (up to the end of the data)" if label == "pano data" else ""
            print(f"Dry run: would back up {size} B{limit} SPI flash from 0x{off:06X} to {bpath}")
            continue
        t0 = time.monotonic()
        try:
            rc = backup_via_factory(args, bpath, off, size, args.batch, label,
                                    stop_ff=PANO_DATA_END_FF if label == "pano data" else 0)
        except Exception as e:
            print(f"\nError: Backup failed: {e}", file=sys.stderr)
            return 1
        if rc != 0:
            return rc
        t_total += time.monotonic() - t0
        n_done += 1
        for w in check_backup(args, label, bpath.read_bytes(), off):
            print(f"Warning: {w}", file=sys.stderr)
    if n_done > 1:
        print(f"Total backup time: {_fmt_secs(t_total)}.")
    return 0


SYNC_SEARCH_BYTES = 256  # a bitstream's sync word must be this close to its start


def check_backup(args: argparse.Namespace, label: str, data: bytes, off: int) -> list[str]:
    """Sanity checks of a saved backup region (data, saved from flash offset off):
    the MultiBoot header parses to the addresses the Pano reported, the MultiBoot and
    golden images start with a sync word, and the Pano data holds the serial number.
    A whole-flash backup gets all the checks. Returns the warnings."""
    if label == "entire flash":
        def part(o: int, n: int) -> bytes:
            return data[o:o + n]
        erase = flash_erase_size(args.flash_bytes)
        data_off = FACTORY_DATA_OFF[args.flash_bytes]
        parts = [("multiboot header", part(0, MULTIBOOT_HDR_BYTES), 0),
                 ("multiboot image", part(args.gateware_offset, SYNC_SEARCH_BYTES), args.gateware_offset),
                 ("golden image", part(args.golden_offset, SYNC_SEARCH_BYTES), args.golden_offset),
                 ("pano data", part(data_off, erase - data_off % erase), data_off)]
        return [w for lbl, d, o in parts for w in check_backup(args, lbl, d, o)]
    if label == "multiboot header":
        addrs = parse_multiboot_addrs(data[:MULTIBOOT_HDR_BYTES])
        if addrs is None:
            return ["The saved MultiBoot header at 0x000000 can't be parsed."]
        mb, golden = addrs
        golden = GOLDEN_OFF_DEFAULT if golden is None else golden
        if (mb, golden) != (args.gateware_offset, args.golden_offset):
            return [f"The saved MultiBoot header points at 0x{mb:06X} (golden 0x{golden:06X}), "
                    f"not at 0x{args.gateware_offset:06X} (golden 0x{args.golden_offset:06X}) "
                    f"as read before the backup."]
        return []
    if label in ("multiboot image", "golden image"):
        head = data[:SYNC_SEARCH_BYTES]
        if S6_SYNC not in head:
            what = "erased" if head.count(0xFF) == len(head) else "not a bitstream"
            name = label.replace("multiboot", "MultiBoot")
            return [f"The {name} at 0x{off:06X} has no sync word ({what}): "
                    f"the backup can't restore it."]
        return []
    if label == "pano data":
        sn = parse_factory_serial(data)
        if sn is None:
            return [f"The Pano data at 0x{off:06X} has no serial number."]
        if args.serial and sn != args.serial:
            return [f"The Pano data at 0x{off:06X} has serial number {sn}, "
                    f"not {args.serial} as read before the backup."]
        return []
    return []


def main() -> int:
    ap = argparse.ArgumentParser(description="Install pano_ldr on a stock Pano Logic thin client over Ethernet")
    ap.add_argument("-v", "--version", action="version",
                    version=f"install_pano_ldr v{VERSION} as of {VERSION_DATE} {VERSION_TIME}.")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="Don't show progress during flash and backup")
    ap.add_argument("--ip", default=None,
                    help="IP address of the target Pano (optional)")
    bk = ap.add_mutually_exclusive_group()
    ap.add_argument("--backup-full", action="store_true",
                    help="Back up the entire flash contents")
    ap.add_argument("--backup-pano-data", action="store_true",
                    help="Back up only the Pano data sector")
    ap.add_argument("--backup-golden", action="store_true",
                    help="Include golden image in backup")
    ap.add_argument("--overwrite", action="store_true",
                    help="Overwrite existing backup files without asking")
    bk.add_argument("--backup", dest="auto_backup", action="store_true",
                    help="Back without asking")
    bk.add_argument("--no-backup", action="store_true",
                    help="Don't back up the and don't ask")
    ap.add_argument("--timeout", type=float, default=2.0, help="Discovery time in seconds")
    ap.add_argument("--dry-run", action="store_true")
    # Settings that used to be command line options, at their former defaults.
    ap.set_defaults(
        tnp_port=TNP_STREAM_PORT,
        tnp_discover_port=TNP_DISCOVER_PORT,
        tnp_discover_src_port=TNP_DISCOVER_SRC_PORT,
        broadcast="255.255.255.255",
        gateware=None,
        gateware_offset=None,
        gateware_max=None,
        no_erase=False,
        yes=False,
        batch=32,
    )

    args = ap.parse_args()
    if args.backup_pano_data and (args.backup_full or args.backup_golden):
        ap.error("--backup-pano-data can't be used with --backup-full or --backup-golden")
    if args.backup_full and args.backup_golden:
        ap.error("--backup-full can't be used with --backup-golden (the full backup "
                 "already has the golden image)")
    if args.no_backup and (args.backup_pano_data or args.backup_full or args.backup_golden):
        ap.error("--no-backup can't be used with --backup-pano-data, --backup-full "
                 "or --backup-golden")
    if args.backup_pano_data or args.backup_full or args.backup_golden:
        args.auto_backup = True  # asked for a backup: don't ask again
    global QUIET
    QUIET = args.quiet
    if args.ip is None:
        print("Searching for Panos...")
        found = discover_panos(args)
        if not found:
            print("No Panos found on network.", file=sys.stderr)
            return 1
        if len(found) > 1:
            print_panos(found)
            print("Error: multiple Panos discovered.\nUse --ip to select which to flash.", file=sys.stderr)
            return 1
        args.host = found[0][0]
        rc = cmd_probe(args)
    else:
        args.host = args.ip
        rc = cmd_probe(args, fail_msg=f"Error: Pano at {args.ip} is not responding.")
    if rc != 0:
        return rc
    args.ip = args.host
    bitfile = pathlib.Path(args.gateware)
    if not bitfile.is_file():
        print(f"Error: {bitfile} not found.", file=sys.stderr)
        return 1
    # No need to ask if a full backup or every quick backup file is already there
    # (with --backup-full only a full backup counts; with --backup-pano-data, the
    # Pano data backup).
    if args.backup_pano_data:
        modes = ("pano_data",)
    elif args.backup_full:
        modes = ("full",)
    else:
        modes = ("full", "quick")
    have_backup = any(all(bpath.exists() for _, bpath, _, _ in backup_regions(args, mode))
                      for mode in modes)
    if args.no_backup:
        ans = ""
    elif have_backup:
        print("Backup already exists, skipping")
        ans = ""
    elif args.auto_backup:
        ans = "y"
    else:
        try:
            ans = input("Backup factory image first? [y/N] ")
        except EOFError:
            ans = ""
    if ans.strip().lower() in ("y", "yes"):
        rc = backup_factory_image(args)
        if rc != 0:
            return rc
    try:
        ans = input(f"Install pano_ldr on {args.board_name}? [y/N] ")
    except EOFError:
        ans = ""
    if ans.strip().lower() not in ("y", "yes"):
        print("Aborted.", file=sys.stderr)
        return 1
    print(f"Flashing Pano with {bitfile.name}...")
    return cmd_flash(args)


if __name__ == "__main__":
    sys.exit(main())
