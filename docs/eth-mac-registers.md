# Runtime MAC address registers for the Pano G2 Ethernet bridge

Dec 8, 2026 · @skip

## Summary

Firmware now sets the Ethernet station MAC address at runtime through two new registers in the Ethernet AXI4-Lite bridge, `ETH_MAC0` and `ETH_MAC1`. Until now the address was a fixed parameter (`MAC_ADDRESS = 48'h5d1d70021c00`) built into the bitstream. So every board ran the same MAC, and changing it meant rebuilding the FPGA.

The registers reset to the old parameter value, so a board whose firmware never writes them behaves as before. The loader firmware (`pano_ldr`) now writes its `gOurMac` value to the registers before the network interface comes up. This is the hook for a later change that reads each board's real MAC from its config block or flash.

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

## Constraints and risks

- **The MAC is quasi-static.** `mac_address_q` lives in the 32 MHz bus clock domain. `framing.vhd` reads it in the MII clock domain with no synchronizer. Writing it while frames are moving could put a mixed old/new address on a TX frame or make the RX filter drop a frame. The core's original comment says the MAC "must not change after reset is deasserted". The design relaxes that to "change only while idle", and firmware meets it by writing before the interface comes up.
- **Full-word writes only.** The bridge ignores `wstrb`, like the other registers in this block. Byte or halfword stores to `ETH_MAC0`/`ETH_MAC1` write the whole register with whatever the bus carries in the other lanes.
- **Two writes are not atomic.** Between the `ETH_MAC0` and `ETH_MAC1` writes the hardware holds a mix of old and new bytes. This is harmless under the idle rule above.
- **Resource cost.** 48 flip-flops plus two read-mux cases.

## Verification

Tested on a rev B Pano G2 on Dec 8, 2026: the loader boots, logs `ETH_MAC0: 0x2701d5d ETH_MAC1: 0x1c`, brings the link up at 1000BaseT, gets an address from DHCP, and answers ping with no loss.

- [x] Firmware (`fw/pano_ldr`) builds cleanly with the new header and `main.c` change
- [x] FPGA synthesis, place and route and bitstream generation complete
- [x] On hardware, the boot log shows `ETH_MAC0: 0x2701d5d ETH_MAC1: 0x1c` (needs DEBUG_LOGGING)
- [x] The loader gets a DHCP address and answers ping at the default MAC address
- [ ] Change `MAC_ADR`, rebuild the firmware, and confirm `arp -a` on the host shows the new address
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

- Read the per-board MAC from the Pano's config data (`CFG_REG_MAC_MSB`/`CFG_REG_MAC_LSB` in `main.c` suggest where it lives) instead of the compiled-in `MAC_ADR`.
- Regenerate `prebuilt/pano-g2.bit` and `prebuilt/pano-g2-c.bit` once the hardware tests pass.
