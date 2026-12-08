# Runtime MAC address registers for the Pano G2 Ethernet bridge

Dec 8, 2026 · @skip

## Summary

Firmware now sets the Ethernet station MAC address at runtime through two new registers in the Ethernet AXI4-Lite bridge, `ETH_MAC0` and `ETH_MAC1`. Until now the address was a fixed parameter (`MAC_ADDRESS = 48'h5d1d70021c00`) built into the bitstream. So every board ran the same MAC, and changing it meant rebuilding the FPGA.

The registers reset to the old parameter value, so a board whose firmware never writes them behaves as before. The loader firmware (`pano_ldr`) reads each board's factory MAC address from SPI flash at startup and writes it to the registers before the network interface comes up. If the factory block has no MAC, it uses the copy saved in its own settings block, then the compiled-in default. On first boot it also copies the factory board ID, chip ID, serial number and MAC into its settings block.

## Register map

Both registers sit in the Ethernet block at `ETH_BASE` = `0x95000000`, after the existing RX, TX and STATUS registers. Both can be read and written. They hold the address in its normal written order as one 48-bit number: for `00:1c:02:70:1d:5d` that is `0x001c02701d5d`, with `ETH_MAC0` holding the lower 4 bytes and `ETH_MAC1` the upper 2.

| Offset | Name | Bits | Contents | Reset value |
| --- | --- | --- | --- | --- |
| `0x00` | `ETH_RX` | 7:0 | RX FIFO data (existing) | — |
| `0x04` | `ETH_TX` | 7:0 | TX FIFO data (existing) | — |
| `0x08` | `ETH_STATUS` | 7:0 | Link and FIFO status (existing) | — |
| `0x0C` | `ETH_MAC0` | 31:0 | MAC lower 4 bytes (octets 2–5; octet 5 in 7:0) | `0x02701d5d` |
| `0x10` | `ETH_MAC1` | 15:0 | MAC upper 2 bytes (octets 0–1; octet 0 in 15:8); bits 31:16 read as 0 | `0x0000001c` |

The reset values encode `00:1c:02:70:1d:5d`, the address previously hard-coded in both the bitstream and `MAC_ADR` in `fw/include/eth_io.h`. Octet 0 is the first byte sent on the wire. The Ethernet core wants the opposite order (octet 0 in bits 7:0), so the bridge reverses the bytes once, between the register and the core.

## Hardware design

The change is confined to `fpga/eth_axi4lite.v` and `fpga/eth_defs.v`. The Ethernet MAC core itself (`cores/ethernet_mac`) is unchanged.

- **Storage.** A 48-bit register, `mac_address_q`, replaces the constant wire `mac_address`. It holds the address in normal order and resets to the `MAC_ADDRESS` parameter, now `48'h001c02701d5d`, on `rst_i`.
- **Write path.** A write to `ETH_MAC0` loads `mac_address_q[31:0]`, and a write to `ETH_MAC1` loads `mac_address_q[47:32]`. Address decode uses the same `write_en_w` and `wr_addr_w` signals as `ETH_TX` and `ETH_STATUS`.
- **Write-data timing.** The registers take their data from `wr_data_w = wvalid_q ? wr_data_q : cfg_wdata_i`. When the address and data phases arrive in the same cycle, `wr_data_q` still holds the previous write, so reading it directly would store stale data. `ETH_TX` avoids this by delaying its strobe one cycle; the MAC registers instead pick the live bus data.
- **Read path.** Two new cases in the read mux return `mac_address_q[31:0]` and `mac_address_q[47:32]`, so firmware can read back what it wrote.
- **Byte reversal.** `mac_address_core_w` reverses the six bytes of `mac_address_q`, because the core's `t_mac_address` wants octet 0 in bits 7:0 (see `reverse_bytes` in `ethernet_types.vhd`). For the default address this yields `48'h5d1d70021c00`, the value the core received before this change. It is wiring only, with no logic cost.
- **Core connection.** `mac_address_core_w` drives `mac_address_i` on `ethernet_with_fifos`. Inside the core, `framing.vhd` uses it for the TX source address and the RX destination filter.

The SoC interconnect passes the full 32-bit address to the bridge, and the bridge decodes 8 bits, so offsets `0x0C` and `0x10` need no interconnect change.

## Firmware

`fw/include/eth_io.h` adds `ETH_MAC0_OFFSET` (`0xc`) and `ETH_MAC1_OFFSET` (`0x10`). It also adds `ETH_MAC0` and `ETH_MAC1` accessors, 32-bit volatile like `ETH_STATUS`.

`pano_netif_init()` in `fw/pano_ldr/main.c` programs the registers right after copying `gOurMac` into `netif->hwaddr`:

```c
ETH_MAC0 = ((uint32_t) gOurMac[2] << 24) | (gOurMac[3] << 16) |
           (gOurMac[4] << 8) | gOurMac[5];
ETH_MAC1 = (gOurMac[0] << 8) | gOurMac[1];
LOG("ETH_MAC0: 0x%x ETH_MAC1: 0x%x\n",ETH_MAC0,ETH_MAC1);
```

`gOurMac` holds the address in wire order (`0x00,0x1c,0x02,0x70,0x1d,0x5d`), so the firmware packs it big-endian into the two words. With the default address the boot log prints `ETH_MAC0: 0x2701d5d ETH_MAC1: 0x1c`. Because lwIP and the hardware take the address from the same `gOurMac` copy, ARP replies and the MAC's RX filter always agree.

`netif_add()` calls this function before the interface is set up, so no frames are in flight while the address changes.

### Factory MAC address

The factory programs a data block into SPI flash with board-specific settings, including the MAC address ([Pano Data Block](https://github.com/tomverbeure/panologic-g2/wiki/Pano-Data-Block)). `GetFactoryInfo()` in `main.c` runs right after `ParseDataBlock()` at startup and reads the board ID, chip ID, serial number and MAC from it. The chosen MAC goes into `gOurMac`, so lwIP and the MAC registers both use it.

The block is a list of 8-byte records, all fields big-endian: a 16-bit type, a 16-bit register number and a 32-bit value. It ends at a type of `0xffff`. The rev B board tested here starts:

| Offset | Type | Register | Value | Meaning |
| --- | --- | --- | --- | --- |
| `0x00` | `0x1000` | `0x0000` | `0x08010000` | Board ID (G2 rev B) |
| `0x08` | `0x1000` | `0x0011` | `0x02704366` | MAC lower 4 bytes |
| `0x10` | `0x1000` | `0x0010` | `0x0000001c` | MAC upper 2 bytes |
| `0x18`–`0x30` | `0x1000` | `0x0004`–`0x0007` | ASCII | Serial number, 4 characters per register with their order reversed (`2711` for `1172`) |

So this board's MAC is `00:1c:02:70:43:66` and its serial number `1172404366-2PLC0`. The two MAC values use the same layout as `ETH_MAC0` and `ETH_MAC1`. This board has no chip ID record (register `0x01`).

- **Location.** `0x8c0000` on 16 MB flash (G2 rev B). The wiki gives both `0x6b0000` and `0x6c0000` for 8 MB flash (G2 rev C), so the firmware tries both in that order.
- **Validation.** A block is accepted only if its first record is the board ID (type `0x1000`, register `0x00`). Its MAC is used only if both MAC records are present, the upper value fits in 16 bits, and the address is unicast and non-zero (`IsValidMac()`).
- **MAC order of preference.** The factory block's MAC; then `TAG_MAC` from the pano_ldr data block (below), if it is 6 bytes long and valid; then the compiled-in `MAC_ADR` (`00:1c:02:70:1d:5d`). The fallback applies both when no factory block is found and when it has no valid MAC.
- **Buffer.** `ReadFactoryInfo()` reads the first 256 bytes of the block into `gTemp`; the rev B block uses 232. `ParseDataBlock()` has already copied its settings out of `gTemp` by then.

The boot log names the source of the MAC:

| Source | Boot log |
| --- | --- |
| Factory block | `GetFactoryInfo: factory MAC 00:1c:02:70:43:66 @ 0x8c0000` |
| pano_ldr data block | `GetFactoryInfo: no factory data block found` (or `no factory MAC @ 0x8c0000`), then `UseLdrMac: pano_ldr MAC 00:1c:02:70:43:66` |
| Default | The same first line, then `GetFactoryInfo: using default MAC` |

### Copy into the pano_ldr data block

The loader keeps its own settings (autoboot, boot address, TFTP server) in the last erase sector of flash, `0xfc0000` on a rev B. Entries are `<32 bit tag> <32 bit length> <data>`, little-endian, with each entry padded to a multiple of 4 bytes. `ParseDataBlock()` reads them at startup.

When that block has no entries (`ParseDataBlock()` returns the start of the block), `GetFactoryInfo()` copies the factory values into it with `AddBoardInfo()`, one tag each. Only values found in the factory block are written. The new tags follow `TAG_TFTP_SRV`, so existing blocks still parse:

| Tag | Value | Length | Contents |
| --- | --- | --- | --- |
| `TAG_BOARD_ID` | 449223 | 4 | Board ID, `uint32_t` |
| `TAG_CHIP_ID` | 449224 | 4 | Chip ID, `uint32_t` |
| `TAG_SN` | 449225 | 17 | Serial number in normal character order, NUL-terminated |
| `TAG_MAC` | 449226 | 6 | MAC address, first byte on the wire first |

The copy happens once, on the first boot with an empty block. `ParseDataBlock()` loads `TAG_MAC` into `gLdrMac`, which is the MAC fallback described above. The other three tags are saved but not read yet. On the rev B board tested, the copy wrote:

```
00fc0000  c7 da 06 00 04 00 00 00 00 00 01 08 c9 da 06 00
00fc0010  11 00 00 00 31 31 37 32 34 30 34 33 36 36 2d 32
00fc0020  50 4c 43 30 00 ff ff ff ca da 06 00 06 00 00 00
00fc0030  00 1c 02 70 43 66 ff ff ff ff ff ff ff ff ff ff
```

That is `TAG_BOARD_ID` `0x08010000`, `TAG_SN` `"1172404366-2PLC0"` and `TAG_MAC` `00:1c:02:70:43:66`. There is no `TAG_CHIP_ID`, because the factory block has no chip ID record.

## Constraints and risks

- **The MAC is quasi-static.** `mac_address_q` lives in the 40 MHz bus clock domain. `framing.vhd` reads it in the MII clock domain with no synchronizer. Writing it while frames are moving could put a mixed old/new address on a TX frame or make the RX filter drop a frame. The core's original comment says the MAC "must not change after reset is deasserted". The design relaxes that to "change only while idle", and firmware meets it by writing before the interface comes up.
- **Full-word writes only.** The bridge ignores `wstrb`, like the other registers in this block. Byte or halfword stores to `ETH_MAC0`/`ETH_MAC1` write the whole register with whatever the bus carries in the other lanes.
- **Two writes are not atomic.** Between the `ETH_MAC0` and `ETH_MAC1` writes the hardware holds a mix of old and new bytes. This is harmless under the idle rule above.
- **Resource cost.** 48 flip-flops plus two read-mux cases.

## Verification

Tested on a rev B Pano G2 on Dec 8, 2026: with the default MAC the loader boots, logs `ETH_MAC0: 0x2701d5d ETH_MAC1: 0x1c`, brings the link up at 1000BaseT, gets an address from DHCP, and answers ping with no loss.

- [x] Firmware (`fw/pano_ldr`) builds cleanly with the new header and `main.c` change
- [x] FPGA synthesis, place and route and bitstream generation complete
- [x] On hardware with the default MAC, the boot log shows `ETH_MAC0: 0x2701d5d ETH_MAC1: 0x1c` (needs DEBUG_LOGGING)
- [x] The loader gets a DHCP address and answers ping at the default MAC address
- [x] With the firmware loaded into RAM, the loader logs `GetFactoryInfo: factory MAC 00:1c:02:70:43:66 @ 0x8c0000` and `ETH_MAC0: 0x2704366 ETH_MAC1: 0x1c`, gets a DHCP address, and the host's ARP table shows `00:1c:02:70:43:66`
- [ ] Factory MAC on a G2 rev C (8 MB flash, `0x6b0000` or `0x6c0000`)
- [x] With the pano_ldr data block erased, the loader logs `data block empty, copying factory info` and writes `TAG_BOARD_ID`, `TAG_SN` and `TAG_MAC` (dump above); with entries in the block it writes nothing
- [x] With a test build that looks for the factory block at a blank address (`0x8c0100`), the loader logs `no factory data block found` and `UseLdrMac: pano_ldr MAC 00:1c:02:70:43:66`, and gets a DHCP address
- [ ] Fallback to the default MAC when neither the factory block nor the pano_ldr data block has a MAC
- [ ] Multiboot into an application still works with the 10 MHz ICAP clock

## Timing

The design failed timing before this change (score 1,995,410), and the new CPU-to-TX crossing from `mac_address_q` added 96 hold failures. Two fixes bring the score to 14,224:

- `fpga/top_g2.ucf` marks paths between the CPU clock (`clk50`, 40 MHz) and the Ethernet TX/RX clocks as TIG. These crossings go through the core's independent-clock FIFOs and synchronizers, or carry quasi-static signals such as the MAC address. With them excluded, the CPU clock and the Ethernet TX clock both meet timing.
- `fpga/top.v` lowers the multiboot ICAP clock from 20 MHz to 10 MHz (PLL `CLKOUT1_DIVIDE` 30 to 60); the Spartan-6 ICAP limit is 12 MHz.

Two related clock fixes: `CPU_KHZ` in `project.mk` is now 40000 to match the 40 MHz CPU clock (it was 50000, so firmware delays ran 25% long), and `MIIM_CLOCK_DIVIDER` is now 18, giving a 2.22 MHz MDC (13 gave 3.08 MHz, above the 2.5 MHz IEEE limit).

Two Ethernet RX constraints still fail; both did before this change:

| Constraint | Worst slack | Note |
| --- | --- | --- |
| RX FIFO, 125 MHz | -0.88 ns, 14 paths | Write address to block RAM inside the core; varies between runs |
| `mii_in` input hold | -0.74 ns, 10 paths | The 2 ns valid window is narrower than the fixed IODELAY's spread across process corners |

## Follow-ups

- Confirm the factory data block address on a G2 rev C and drop the address that is wrong.
- Rebuild `pano-g2.bit` and `pano-g2-c.bit` so the firmware built into them has factory MAC support; so far it has only run loaded into RAM.
