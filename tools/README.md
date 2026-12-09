# Tools

Host-side Python scripts for inspecting Pano flash contents and bitstreams.
Each needs only Python 3 and its standard library, and prints full help with `-h`.

| Script | What it does |
| --- | --- |
| [`pano_data_dump.py`](#pano_data_dumppy) | Decode the factory data block and pano_ldr's settings from a flash image or block dump |
| [`s6_multiboot_dump.py`](#s6_multiboot_dumppy) | Decode a Spartan-6 configuration stream, showing its MultiBoot and Golden image addresses |
| [`s6_multiboot_edit.py`](#s6_multiboot_editpy) | Change the MultiBoot and/or Golden image address in a Spartan-6 bitstream |

## Getting flash contents from a Pano

The loader's `save` command uploads a flash range to the TFTP server set with `tftp`:

```
ldr> save flash.bin 0x0 0x1000000       # whole 16 MB flash (rev B); 0x800000 for rev C
ldr> save ldr_blk.bin 0xfc0000 0x400    # pano_ldr data block, rev B
ldr> save factory_blk.bin 0x8c0000 0x400  # factory data block, rev B
```

A full image works with all three scripts. For a quick look without saving
a file, `dump <flash adr> <length>` prints the same bytes as hex.

## pano_data_dump.py

Decodes the Pano "data block": the board ID, chip ID, serial number, MAC
address and other records written at the factory, plus the settings pano_ldr
keeps in its own block (auto boot, boot address, TFTP server). On first boot
with an empty block, pano_ldr also copies the board ID, chip ID, serial number
and MAC there. See the
[Pano Data Block](https://github.com/tomverbeure/panologic-g2/wiki/Pano-Data-Block)
wiki page and `docs/eth-mac-registers.md` for the formats.

```
pano_data_dump.py [-v] [--offset OFFSET] file
```

- `file`: a full flash image or a dump of just the block.
- `-v`: also list every record with its offset, not just the summary.
- `--offset`: where the block starts, for files where it can't be found on its own.

Where the block is looked for:

- A file of 64 KB or less is taken to be the block itself.
- A 16 MB (rev B) or 8 MB (rev C) image: pano_ldr's block in the last erase
  block (`0xfc0000` / `0x7f0000`) if it has entries, otherwise the factory
  block (`0x8c0000` / `0x6c0000`). A 1 MB (G1) image: the factory block at `0x0e0000`.
- Anything else is scanned for a block.

Example, on a rev B image whose pano_ldr block holds the factory copy:

```
$ tools/pano_data_dump.py flash.bin
  Board ID : 0x08010000  G2 (Rev B)
  Serial   : 1172404366-2PLC0
  MAC      : 00:1c:02:70:43:66

$ tools/pano_data_dump.py -v flash.bin
Pano data block at 0xfc0000 (last block of G2 Rev B flash image): 0 factory records, 3 pano_ldr entries

  Offset   Type    Reg/Adr  Value      Name               Decoded
  ----------------------------------------------------------------------------
  0xfc0000 LDR     0x6dac7  len 4      BOARD_ID           0x08010000  G2 (Rev B)
  0xfc000c LDR     0x6dac9  len 17     SN                 1172404366-2PLC0
  0xfc0028 LDR     0x6daca  len 6      MAC                00:1c:02:70:43:66
...
```

To see the factory block of the same image instead, use `--offset 0x8c0000`.

## s6_multiboot_dump.py

Decodes the configuration packet stream of a Spartan-6 `.bit` or `.bin` file,
with a focus on the MultiBoot (IPROG) header. Use it to check which addresses
a MultiBoot header or a bitstream will jump to, and that a bitstream's CRCs
are intact: every auto-CRC and CRC register write is checked against the CRC
computed from the stream (the algorithm is in the script's docstring).

```
s6_multiboot_dump.py [-v] [--all-syncs] [--show-data] file [file ...]
s6_multiboot_dump.py --selftest [--write-samples DIR]
```

- By default it prints the MultiBoot and Golden image addresses, the
  commands the stream issues and the result of the CRC checks.
- `-v`: the `.bit` header, every packet with decoded fields, and a full
  summary. This is long for a full image (about 72,000 lines for rev B).
- `--all-syncs`: decode every sync word in the file, for example the header,
  golden and MultiBoot images in one flash image.
- `--show-data`: print all words of long Type 1 packets.
- `--crc-only`: only check the CRCs. For each file it prints
  `<file>: Multiboot CRC header check passed.` or `... failed.`, or
  `<file>: No multiboot header found.` if the file has no sync word. Every
  configuration stream in the file is checked, so a flash image with a
  MultiBoot header, golden and MultiBoot bitstreams is checked as a whole.
  A file fails if any CRC doesn't match. A file holding only a MultiBoot
  header, which never has a CRC, prints
  `<file>: Only multiboot header present, no CRC to check.` A bitstream that
  is cut off partway through a packet prints
  `<file>: File truncated, CRC not checked.`, unless a CRC before the cut
  already failed. The exit status is 1 unless every file passes or holds only
  a MultiBoot header.
- `--selftest`: decode built-in synthetic samples and check the results;
  `--write-samples DIR` also writes those samples out.

```
$ tools/s6_multiboot_dump.py prebuilt/pano-g2.bit
file pano-g2.bit:
  MultiBoot image address: 0x000000
  Golden image address:    0x000000
  Commands issued: RCRC, WCFG x136, MFW x135, GRESTORE x2, LFRM, START, DESYNC
  CRC checks: 1175, all match

$ tools/s6_multiboot_dump.py --all-syncs flash.bin

$ tools/s6_multiboot_dump.py --crc-only prebuilt/*.bit
prebuilt/pano-g2.bit: Multiboot CRC header check passed.
prebuilt/pano-g2-c.bit: Multiboot CRC header check passed.
```

Register definitions follow Xilinx UG380, chapters 5 and 7. Fields marked
"GUESS" in the source could not be cross-checked.

## s6_multiboot_edit.py

Changes the MultiBoot and/or Golden image address in a Spartan-6 `.bit` or
`.bin` file, such as a MultiBoot header. Companion to `s6_multiboot_dump.py`.

```
s6_multiboot_edit.py [--multiboot 0xADDR] [--golden 0xADDR] [--all-syncs] in [out]
s6_multiboot_edit.py --selftest
```

- One file: edited in place, with the original first renamed to `<file>.bak`
  (refused if that backup already exists).
- Two files: the first is read and left untouched; the result is written to
  the second, overwriting it.
- Addresses are hex with a `0x` prefix, `0x000000`–`0xffffff`. The SPI read
  opcode stored with each address is kept.
- `--all-syncs`: edit every configuration stream in the file, not only the first.

```
$ tools/s6_multiboot_edit.py --multiboot 0x040000 header.bin            # in place
$ tools/s6_multiboot_edit.py --golden 0x000000 in.bin out.bin           # new file
$ tools/s6_multiboot_dump.py header.bin                                 # check the result
```

Full BitGen images are protected by CRC checks: a 2-word auto-CRC after each
frame data (FDRI) packet, and a CRC register write near the end. The script
recomputes all of them after the edit, so the FPGA still accepts the image:

```
$ tools/s6_multiboot_edit.py --multiboot 0x040000 prebuilt/pano-g2.bit /tmp/pano-g2-mb.bit
file pano-g2.bit:
  stream 1: MultiBoot image address 0x000000 -> 0x040000
  stream 1: 1175 of 1175 CRC values updated
  written to /tmp/pano-g2-mb.bit
```

The Spartan-6 CRC algorithm isn't in UG380. The script's version is described
in its docstring, and it matches every CRC check in this project's rev B
(XC6SLX150) and rev C (XC6SLX100) bitstreams. Before editing, the script checks
that every CRC in the original matches what it computes.

The file is refused, and nothing is written, if it has no MultiBoot header,
doesn't write the needed GENERAL registers, or has a CRC that doesn't match the
script's computation (an unknown format or a corrupt file). Streams with
`COR1.CRC_BYPASS` set are edited without touching their CRC values.
