# TNP: the stock Pano Logic network protocol

TNP is the UDP protocol the stock Pano Logic FPGA image uses to talk to its server.
`install_pano_ldr.py` uses a small part of it to find a Pano, identify it, and read
and write its SPI flash. This document covers that part first, then the other
commands and registers found in Pano's own test code.

No official specification is known. Each fact below comes from one of these sources:

| Tag | Source |
| --- | --- |
| **I** | `install_pano_ldr.py`, which is known to work on real hardware |
| **T** | `tnptest.cc`, Pano's bring-up test source, in `pano_progfpga/archaeology/` |
| **P** | Disassembly and debug info of `series2/lx150/progfpga_multiboot` in `pano_progfpga` (it isn't stripped) |
| **F** | Factory data blocks in six flash dumps: two G1, three G2 rev B, one G2 rev C |

**T** and **P** show what the host sends. They don't prove that every FPGA revision
implements it, and most of these registers have not been tried for this document.
The other files in `archaeology/` have no protocol details: `prototest.py` and
`protousbtest.py` only run a missing `usbtest` binary against port 8321,
`RACdevice.py` controls a power switch, and `burnInGUI` has empty button handlers.

## Layers

```
UDP (port 8321 on the Pano)
└── TNP header, 8 bytes
    └── one or more endpoint messages: 2 byte header + payload
        └── endpoint 0 payload: EP0 register read/write message
```

Everything is big-endian. The Pano listens on UDP port 8321. Discovery uses source
port 8320 on the host.

## TNP header

| Bytes | Bits | Field |
| --- | --- | --- |
| 0 | 7:0 | Version, always 1 |
| 1 | 7:0 | Flags |
| 2-3 | 15:4 | Sequence number, 12 bits |
| 2-4 | | Acknowledge number, 12 bits: byte 3 bits 3:0, then byte 4 |
| 5-7 | 23:0 | Security parameter, 0 for unencrypted packets |

| Flag | Name | Meaning |
| --- | --- | --- |
| `0x80` | SYN | Open a connection |
| `0x40` | ACK | The acknowledge number is valid. Set on all data packets |
| `0x20` | NACK | Resend, starting at the acknowledge number |
| `0x10` | RST | Close or reject the connection. It does **not** reset the board |
| `0x08` | DGRAM | Connectionless packet |

Security parameter (**P**): bit 23 = encrypted, bit 22 = encrypted with the key
exchange key, bit 21 or 20 = which of two symmetric keys was used, and the low bits
hold a security sequence number. The installer always sends 0.

## Endpoint messages

The header is 16 bits: endpoint number in bits 15:11, payload length in bits 10:0
(not counting the header). Several messages can be packed into one packet.

| Endpoint | Use | Source |
| --- | --- | --- |
| 0 | EP0 register access | I T P |
| 1 | Video, host to Pano | T P |
| 3 | Audio, both directions | T P |
| 4 | USB: access to the ISP1760 host controller | P |

The installer uses only endpoint 0.

## EP0 messages

| Bytes | Field |
| --- | --- |
| 0 | Bits 7:4 = opcode, bits 3:0 = number of data words - 1 |
| 1-3 | Register address, 24 bits |
| 4-5 | Transaction ID, copied into the response |
| 6... | 1 to 16 data words of 32 bits. Not present in read requests |

| Opcode | Name | Direction | Used by the installer |
| --- | --- | --- | --- |
| 0 | CfgRead | to Pano | yes |
| 1 | CfgWrite | to Pano | no (defined only) |
| 2 | CfgReadReturn | from Pano | yes |
| 3 | Read | to Pano | yes |
| 4 | Write | to Pano | yes |
| 5 | ReadReturn | from Pano | yes |
| 6 | Interrupt | from Pano | no |
| 7 | Error | from Pano | no |

Opcodes 6 and 7 are named in **P** only. There are two separate address spaces:
*configuration* registers (opcodes 0-2) and *memory* registers (opcodes 3-5).
Address `0x10` is the MAC address in one and the video clock synthesizer in the other.

Writes get no EP0 response, only the TNP acknowledge.

### Interrupt message

The first data word is a bit mask (**P**):

| Bit | Event |
| --- | --- |
| 0 | Pano button pressed |
| 1 | Key generation finished |
| 2 | Video token. The token value is in bits 31:20 |

## Discovery

Broadcast this DGRAM packet from UDP port 8320 to port 8321. It is a CfgRead of
register 0 (board ID) with transaction ID 1:

```
01 08 12 30 00 00 00 00   TNP header: DGRAM, sequence 0x123 (any value)
00 06                     endpoint 0, 6 bytes
00 00 00 00 00 01         CfgRead, register 0, transaction 1
```

Each Pano answers with a DGRAM packet holding a CfgReadReturn, here from a G2 rev B:

```
00 0a                     endpoint 0, 10 bytes
20 00 00 00 00 01         CfgReadReturn, register 0, transaction 1
08 01 00 00               board ID
```

The installer repeats the probe every 0.5 s. Pano's `progfpga -d` sends the same
request, then reads configuration registers `0x12`, `0x13`, `0x16`, `0x01`, `0x10`
and `0x11` from each Pano that answers, also with DGRAM packets. That is how it lists
the netmask, gateway, MAC address and revision without opening a connection.

## Connections

1. The host sends SYN with its sequence number *n*.
2. The Pano answers SYN+ACK with its own sequence number.
3. The host sends ACK with sequence *n+1*, acknowledging the Pano's number.
4. Each data packet has ACK set and uses the next sequence number. A packet that only
   acknowledges doesn't use one up.
5. The host closes the connection with RST.

- Sequence numbers are 12 bits and wrap. Compare them as signed 12 bit differences.
- Acknowledges are cumulative and carry the last sequence number received in order.
- After a gap, send NACK with the first missing sequence number (last good one + 1).
- After a duplicate, send the last ACK again.
- The installer resends an unacknowledged packet every 0.25 s.
- If something other than SYN+ACK or RST answers a SYN, the Pano still has an old
  session open. The installer sends RST and tries again.

## What the installer does

| Step | Operation |
| --- | --- |
| Identify | CfgRead `0x00` (board ID), `0x01` (FPGA revision), `0x10` and `0x11` (MAC) |
| Read flash | Write `0x5001` = `0x80000000 \| word address`, then Read `0x5000` |
| Erase sector | Write `0x5001` = `0x80000000 \| word address`, Write `0x5002` = 0, wait 3 s, then poll until the first word reads `0xffffffff` |
| Start programming | Write `0xfc` = 1 |
| Program word | Write `0x5001` = `0x80000000 \| word address`, Write `0x5000` = data |
| Finish programming | Write `0xfc` = 0 |

- Flash addresses are **word** addresses: the byte address divided by 4.
- The installer reads up to 64 words per packet, by packing that many pairs of
  `0x5001` writes and `0x5000` reads into it and matching replies by transaction ID.
- It pauses 10 ms after each 64 words (256 byte flash page).
- It refuses FPGA revisions up to `0x0003000c`. Pano's code also treats anything older
  than 3.13 as having an older, slower SPI controller.
- It never writes a configuration register.

**About `0xfc`:** the installer treats this as a write enable. Pano's code sets it only
around bulk programming on 3.13 and later. Its other tests erase and write flash without
it, so it may instead select a fast programming mode. Don't count on `0xfc` = 0 to
protect the flash.

**Faster programming (P):** Pano's Series 2 code writes `0x5001` once, then writes up to
64 words to `0x5000`, then waits 5 ms. So the address appears to advance by itself. The
installer sends the address with every word. This could speed up installing, but it needs
testing, including that a block never crosses a 256 byte page.

## Configuration registers

Use opcodes 0 and 1.

| Register | Contents | Source |
| --- | --- | --- |
| `0x00` | Board ID | I T P F |
| `0x01` | FPGA revision: major in 31:16, minor in 15:0 | I T P |
| `0x02` | Unknown. A timing test writes walking 1s to it, so probably scratch | T P |
| `0x04`-`0x07` | Serial number, in G2 flash blocks | F |
| `0x04` | 1 = enable packet scrambling. **Conflicts** with the serial number use above | P |
| `0x10` | MAC address, upper 2 bytes | I T P F |
| `0x11` | MAC address, lower 4 bytes | I T P F |
| `0x12` | IP address | P |
| `0x13` | Netmask | P |
| `0x16` | Gateway address | P |
| `0x18` | Peer (server) IP address | T P |
| `0x20` | Forward progress timeout | P |
| `0x21` | TNP ACK timeout | P |
| `0x22` | TNP NACK timeout | P |
| `0x23` | TNP packet timeout | P |
| `0x25` | TNP transmit connection timeout | P |
| `0x26` | TNP connection timeout | P |
| `0x27` | Watchdog: bit 16 = enable, low bits = time in ms (Pano's code allows up to 32767, default 22000) | T P |
| `0x28` | Bit 0 = 1 turns off replies to connectionless requests. Bit 1 = 1 turns off replies to broadcasts | P |
| `0x29` | TNP RST connection timeout | P |
| `0x30` | `ncp_ctrl`. Bit 0 starts DHCP; the `dhcpStart` test toggles it | T |
| `0x32` | Unknown. Set to 10000 whenever the watchdog is set | P |
| `0xff` | SPI lock, when written from the flash data block. See below | T |

Setting bit 1 of `0x28` should hide a Pano from discovery. `tnptest` writes `0x27` = 0
right after connecting, because the watchdog otherwise disturbed later tests.

Board IDs that appear only in `tnptest.cc`: `0x54447020` = P1, `0x54435032` and
`0x00020001` = P2, `0x00040001` = P4, `0x00040100` = P5, `0x00040200` = P6,
`0x00040400` = P7, `0x00040401` = P8. A blank data block gives `0xffffffff`.

## Memory registers

Use opcodes 3 and 4.

### System, flash and LEDs

| Register | Contents | Source |
| --- | --- | --- |
| `0x0002` | Saved Num Lock state, 0 or 1 | P |
| `0x0010` | Video clock synthesizer: bit 0 = data, bit 8 = clock, bit 16 = strobe | T P |
| `0x0011` | Read during I2C access to the older (P3) clock synthesizer | P |
| `0x00f0` | Bit 0 = 0 holds USB in reset, 1 releases it. **Bit 8 = 1 resets the board** | T P |
| `0x00f1` | USB interrupt control and status. Bit 1 reads 0 when an interrupt is pending | P |
| `0x00f2`-`0x00f4` | USB buffer encryption controls | P |
| `0x00f6` | USB PTD acceleration | P |
| `0x00fc` | 1 before bulk flash programming, 0 after | I T P |
| `0x00ff` | Read: a value that goes up as the button is pressed and released. Also read as "SPI protect status". Write: SPI lock, bit 0 = 1 locks | T P |
| `0x5000` | SPI flash data | I T P |
| `0x5001` | SPI flash word address, with bit 31 set | I T P |
| `0x5002` | Write 0 to erase the sector at the address in `0x5001` | I T P |
| `0x8000` | LED control: 1 = enable | T P F |
| `0x8010`-`0x8016` | LED blink pattern, one per state | T P F |
| `0x8080`-`0x808d` | LED colors, two per state | T P F |

**Rebooting a Pano:** the `resetOutTest` test writes `0xf0` = 0, waits 1 s, then writes
`0xf0` = `0x100`. The connection is lost, so the second write may never be acknowledged.
On a G2 this loads the **golden** image, not the MultiBoot image that a power cycle
loads (`pano_progfpga/TestCommands.md`).

### LED registers

State *n* uses pattern register `0x8010 + n`, "off" color `0x8080 + 2n` and "on" color
`0x8081 + 2n`:

| State | Meaning | Pattern | Colors | Factory setting |
| --- | --- | --- | --- | --- |
| 0 | Startup | `0x8010` | `0x8080`, `0x8081` | dark |
| 1 | No link | `0x8011` | `0x8082`, `0x8083` | blinking red |
| 2 | No IP address | `0x8012` | `0x8084`, `0x8085` | blinking amber |
| 3 | Has IP address | `0x8013` | `0x8086`, `0x8087` | steady amber |
| 4 | Button pending | `0x8014` | `0x8088`, `0x8089` | steady blue |
| 5 | Connected | `0x8015` | `0x808a`, `0x808b` | steady blue |
| 6 | Button down | `0x8016` | `0x808c`, `0x808d` | steady green-white |

Pattern 0 shows the "off" color all the time. The factory uses 9 for blinking, and
`progfpga` uses `0xc` to blink green and blue after a successful flash. How the pattern
value sets the timing isn't known.

| Color bits | Field |
| --- | --- |
| 31:29 | Red enable, 0 or 7 |
| 28:21 | Red level |
| 20:18 | Green enable |
| 17:11 | Green level (7 bits) |
| 10:8 | Blue enable |
| 7:0 | Blue level |

### USB mouse

The Pano can track the mouse by itself. These registers tell it how to read the mouse's
reports (all **P**). Settings are per channel *c*: two channels share a register, at the
base address + *c*/2, with odd channels in the upper 16 bits.

| Register | Contents |
| --- | --- |
| `0xd0` | Acceleration enable, one bit per channel |
| `0xd1`-`0xd2` | Report ID |
| `0xd3`-`0xd4` | Scale: low byte / 2^(next byte) |
| `0xd5` | Frequency |
| `0xd7`-`0xd8` | X position field in the report |
| `0xd9`-`0xda` | Y position field |
| `0xdb`-`0xdc` | Z (wheel) field |
| `0xdd` + 2*b* | Field for button *b* |
| `0xe7`, `0xe8` | Maximum and minimum screen position, two 16 bit values |
| `0xe9` | Pointer hotspot |

### Video and DRAM

| Register | Contents | Source |
| --- | --- | --- |
| `0x1001` | Video decoder (VDC) control: 0 = off, 1 = on. `0x21`, `0x23` and `0x31` are also used; `0x23` turns on "VDC 1.5" commands | T P |
| `0x1010`, `0x1011` | DRAM write data, low and high 32 bits | T P |
| `0x1012` | DRAM write command: bank in 29:28, address in 23:0 | T P |
| `0x1021` | VDC debug (commented out in the source) | T |
| `0x2004`, `0x2005` | Write-to-data and read-to-data delay | T P |
| `0x2008` | Number of column bits | T P |
| `0x2009` | DRAM mode register | T P |
| `0x2040` | DRAM extended mode register | T |
| `0x200a`-`0x200f` | DRAM command spacing: read-read, read-write, read-refresh, write-write, write-read, write-refresh | T P |
| `0x2010` | Bit 0 = start DRAM initialization, bit 2 = don't optimize for bursts of 6 | T P |
| `0x2012` | Newer DRAM debug read: write the address, then read 4 words | T |
| `0x2013` | Newer DRAM debug write: address, `0xffff`, then 4 data words | T |
| `0x201c` | DRAM status | T |
| `0x2020` | DRAM error status | T P |
| `0x201d` | DRAM read command. Bit 31 = busy | T P |
| `0x2030` | DRAM clock select | T P |
| `0x3000` | DRAM line increment | T |
| `0x3001` | VGA control: 0 = off, 1 = on, 2 and 3 = test pattern modes | T P |
| `0x3002`-`0x300c` | Timing: line pixels, visible pixels, visible lines, hsync start, hsync end, vsync start, vsync end, frame lines, horizontal visible start, vertical visible start, sync polarity | T P |
| `0x300d` | Display page | T P |
| `0x3010`, `0x3011` | DRAM read data, low and high 32 bits | T P |
| `0x3012` | DRAM error counter. Bit 31 = enable | T P |
| `0x3013` | Byte lanes with errors | T P |
| `0x3014`, `0x3015` | Expected data for the error counter, low and high | T P |
| `0x3020` | VGA error status | T |
| `0x3021` | Pointer position | T P |
| `0x3022`, `0x3023` | Screen CRC, and CRC color selection | T |

### Audio, I2C, random numbers and encryption

| Register | Contents | Source |
| --- | --- | --- |
| `0x4000` | Audio control: bit 0 = codec reset, bit 30 = transmit enable, bit 31 = receive enable. `0xc8000000` is used for full duplex | T P |
| `0x4001` | LM4550 codec command (older boards): bit 31 = read, 22:16 = register, 15:0 = data | T P |
| `0x4002` | LM4550 status: bit 31 = busy, bit 30 = data valid, 22:16 = register, 15:0 = data | T P |
| `0x4003` | Audio trigger level | T P |
| `0x4004` | Audio status. Write 1 to clear | T P |
| `0x6000` | I2C device address. `0x00a1a060` for monitor EDID, `0x00340000` for the Wolfson codec | T P |
| `0x6004` | I2C offset, in bits 15:8 | T P |
| `0x6008` | I2C data | T P |
| `0x600c` | I2C control: 28:20 = byte count, 19:8 = clock divider, 5 = enable codec clock and data, 4 = address 1 valid, 3 = address 0 valid, 2 = segment valid, 1 = read, 0 = start | T P |
| `0x6010` | I2C status. Bit 0 = done, write 0 to clear | T P |
| `0x7080`-`0x7083` | Random number | T P |
| `0x7084` | Random number generator enable | T P |
| `0x708a`-`0x7091` | Session key exchange, two groups of 4 words | P |
| `0x70a0` | Encryption. The host writes 1 both to turn it on and to turn it off | P |
| `0x7100`-`0x713f` | RSA input. The host zeroes it, then writes one value to `0x713f` | P |
| `0x7140`-`0x717f` | RSA result, read after the key generation interrupt | P |
| `0x7180`-`0x71bf` | RSA key, 64 words | P |

To read 4 bytes of EDID: write `0x6000` = `0x00a1a060`, `0x6004` = offset << 8 and
`0x600c` = `0x0043ff1f`, read `0x6008`, then write 0 to `0x600c` and `0x6010`.

## Video and audio endpoints

**Endpoint 1** takes drawing commands (**T**). With VDC 1.5 on (`0x1001` = `0x23`), the
first byte is the command. Tiles are 8 x 8 pixels and tile positions are in tiles.
Multi-byte values are big-endian and colors are sent blue, green, red.

| Command | Data after the command byte |
| --- | --- |
| `0x01` | Run-length tile: x, y, then runs of (`0x80` \| length - 1), color |
| `0x14` | 2 color tile: 2 colors, then 8 bytes of pixels |
| `0x24` | 4 color tile: 4 colors, then 16 bytes of pixels |
| `0x90` | Set destination: origin (4 bytes), stride (2) |
| `0xa0` | Copy: origin (4), stride (2), then source x, source y, width, height, destination x, destination y (2 each) |
| `0xb0` | Copy pointer image: origin (4) |
| `0xc0` | Fill rectangle: x, y, width, height (2 each), then 1 color. `0xc8` takes 2 colors |

For the tile commands, bit 0 adds x and y, bit 1 adds the x and y of the last tile to
repeat to, and bit 3 selects 16 bit color. The `0xa0` layout is from `vdcMemBlit()`;
`vdcCheckerBoardTest()` sends one more, unexplained, byte.

**Endpoint 3** carries raw audio samples, up to 1024 bytes per message. Received
messages have one extra byte at the end that the test code ignores.

## Commands the installer doesn't use

| `progfpga` / `tnptest` test | What it does over TNP |
| --- | --- |
| `chipIdRd`, `getMacAddr`, `i2cBasic` | Read identity, MAC and peer IP address |
| `dhcpStart` | Toggle bit 0 of configuration register `0x30` |
| `resetOutTest` | Reboot into the golden image |
| `ledTest`, `ledRed`, `ledGreenBlue`, ... | Set LED colors and patterns |
| `buttontest`, `attoButton` | Poll `0xff`, or wait for the button interrupt |
| `i2cEdidTest` | Read the monitor's EDID |
| `randnumgen` | Read the random number generator |
| `oobBasic` | Read the board ID without a connection |
| `spiPStat` | Read `0xff` |
| `setMacAddr` | **Erases the factory data block** and writes a new board ID and MAC address |
| `setSpiLock` | Adds an SPI lock record to the factory data block |
| `spiledburn`, `spiledbutt` | Add LED records to the factory data block |
| `spiUserErase` | **Erases the factory data block** |
| `spiEraseChk` | **Erases and writes** the sector at byte address `0xf0000` |

> **Don't run the last six on a G2.** In `tnptest.cc` they use the G1 flash layout, where
> the data block is at word address `0x38000` (byte `0xe0000`). On a G2 that address is
> inside the golden image. `setSpiLock` is a risk on any model: nothing in the sources
> shows how to undo it.

The `usb*`, `vga*`, `vdc*`, `ddr*` and `audio*` tests use the registers and endpoints
listed above.

## The factory data block

The data block is a list of register writes that the FPGA applies at power-up.
`tools/pano_data_dump.py` reads each record as a 16 bit type, a 16 bit register and a
32 bit value. The first word looks like the start of an EP0 message, with no transaction
ID:

| Bits | EP0 message | `0x10000011` | `0x40008080` |
| --- | --- | --- | --- |
| 31:28 | Opcode | 1 = CfgWrite | 4 = Write |
| 27:24 | Number of words - 1 | 0 | 0 |
| 23:0 | Register address | `0x11` = MAC | `0x8080` = LED |

The opcodes match exactly, and `tnptest.cc` builds the word as `opcode << 28 | address`.
The word count and 24 bit address are inferred; every record seen so far has one word
and an address below `0x10000`. If this is right, any register above could be set from
the data block.

### Records and `pano_data_dump.py`

`pano_data_dump.py -v` names all the records below and decodes the LED colors.

**Found in real flash.** All six dumps have the same 22 `TYPE_WR` records, with the same
values, and all are LED registers:

| Records | Name |
| --- | --- |
| `0x8080`-`0x808d` | LED colors for states 0-6 |
| `0x8010`-`0x8016` | LED patterns for states 0-6 |
| `0x8000` | LED enable |

The only `TYPE_CFG_WR` registers in the dumps are `0x00`, `0x10`, `0x11` and, on the G2,
`0x04`-`0x07`.

**Written by `tnptest.cc`, but not in any dump:**

| Type | Register | Value | Written by |
| --- | --- | --- | --- |
| `TYPE_WR` | `0x00ff` | 1 = SPI lock | `setSpiLock` |
| `TYPE_CFG_WR` | `0x00ff` | 1 = SPI lock | `spiInit()` and `spiInitAjit()` with `locken` set. Nothing sets it, and `setSpiLock` uses `TYPE_WR`, so this form may be a mistake |

The tool also names the other [configuration registers](#configuration-registers) known
from TNP, in case one turns up in a block. `0x32` still shows as "unknown", because its
purpose isn't known.

The tool labels `0x01` "Chip ID" and guesses that it holds the FPGA major and minor
revision. `tnptest.cc` confirms the guess.
