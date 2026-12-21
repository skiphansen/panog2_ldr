# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

pano_ldr is a loader bitstream for Pano Logic G2 (rev B: xc6slx150, rev C: xc6slx100) and Fujitsu DZ22-2 thin clients. It sits in SPI flash next to the user's own bitstream and offers a telnet CLI (`flash`, `save`, `verify`, `erase`, `dump`, `map`, `autoboot`, `bootadr`, `tftp`, `info`, `reboot`, ...) for writing flash over TFTP and booting other images through Spartan-6 MultiBoot. It is an Ultraembedded RISC-V SoC (`core_soc`) plus Yol's Ethernet MAC, running firmware built on lwIP (NO_SYS).

## Build and run

Needs the RISC-V GCC (RV32IM) in `PATH` and `XILINX_ISE` set for ISE 14.7 (e.g. `/opt/Xilinx/14.7/ISE_DS/ISE/bin/lin64`). Pick the board with `PLATFORM=pano-g2` (rev B, the default) or `PLATFORM=pano-g2-c` (rev C). It sets `-DPANO_G2` / `-DPANO_G2_C` for C code and the FPGA part for ISE.

Top-level targets (`Makefile`):
- `make build_all`: builds the firmware, turns it into `fpga/firmware.mem` (`init_image`), then runs the ISE build. Output: `fpga/build/fpga_routed.bit`.
- `make release`: clean builds of both revs, copied to `prebuilt/pano-g2.bit` / `prebuilt/pano-g2-c.bit`. Both revs share `fpga/build/`, so building one rev overwrites the other.
- `make load` (JTAG, xc3sprog, `CABLE ?= jtaghs2`), `make prog_fpga` (writes the bit to SPI flash at `PROG_FPGA_OFFSET` from `project.mk`), `make reset`.
- `make run`: builds `fw/pano_ldr` and loads the ELF straight into CPU RAM over the serial debug bridge (`pano/tools/dbg_bridge/run.py`, `TARGET_PORT ?= /dev/ttyUSB1`, 1 Mbaud), then attaches a console. `make start_console` attaches only.

Firmware only: `make -C fw/pano_ldr` (add `PLATFORM=...`); `V=1` shows the compiler commands. There is no test suite or linter; testing means running on hardware.

**An ISE build takes about 10 minutes and the user does not want it for firmware-only changes.** Test firmware with `make run` against the bitstream already loaded. Rebuild the `.bit` only when Verilog, UCF or cores change, and ask if you are unsure. (`firmware.mem` is baked into the bitstream, but that alone is no reason to rebuild.)

## Layout and how the pieces connect

- `project.mk` is included by every Makefile. It sets the CPU clock (40 MHz), RAM size (128 KB), and the peripheral bases, then pulls in `pano/make/common.mk`. It also runs `git submodule init/update` on its own the first time if `pano/` is empty.
- `pano/` (submodule `pano_blocks`) holds the shared build system (`pano/make/c_prog.mk` for firmware, `ise.mk` for the FPGA), shared firmware (`pano/fw/common`: SPI flash driver, command parser, logging; `pano/fw/lwip`), and the debug-bridge tools. Most build behavior lives there, not in this repo.
- `cores/` holds third-party submodules. `fpga/Makefile` patches them from `patches/cores/...` before building (riscv: 128 KB RAM and Xilinx regfile; ethernet_mac: BUFGMUX routing fix). It does `git reset --hard` in the submodule and marks it with a `.patched` file. Never edit files in those submodules directly: change or add a patch in `patches/` instead.
- `fpga/` holds the top level and glue: `top.v` / `fpga_top.v`, the local `core_soc.v` and `gpio.v` (the upstream copies are excluded), and `eth_axi4lite.v`, the AXI4-Lite bridge to the Ethernet MAC's FIFOs.
- `fw/pano_ldr/` is the firmware. `main.c` holds almost everything: the main poll loop, the lwIP netif glue, the telnet server, the command table (`gCmdTable`) and handlers, autoboot, and the flash data block code. `tftp_ldr.c` connects lwIP's TFTP client to flash reads and writes. `fw/include/` holds register definitions shared with the hardware.
- `tools/` holds host Python scripts (standard library only) for decoding flash data blocks and editing Spartan-6 MultiBoot addresses. See `tools/README.md`.
- `docs/` holds design notes (e.g. `docs/eth-mac-registers.md`).

### Firmware/hardware contract

Peripheral bases: UART `0x92000000`, SPI `0x93000000`, GPIO `0x94000000`, Ethernet `0x95000000` (`fw/include/pano_io.h`, `eth_io.h`). The Ethernet block has `ETH_RX`, `ETH_TX` and `ETH_STATUS` byte FIFOs/status, plus `ETH_MAC0` / `ETH_MAC1`, the station MAC set at runtime, at `0x0C` / `0x10`. Register offsets must match between `fpga/eth_defs.v` and `fw/include/eth_io.h`. GPIO bits 8-11 are the DZ22-2's PWR_STATUS lines to its LCD controller (`GPIO_PWR_STATUS_*` in `pano_io.h`), high-Z until `UpdatePwrStatus()` in `main.c` drives them on a DZ22-2.

### Flash data

- The factory data block is at `0x8c0000` (rev B) or `0x6c0000` (rev C). pano_ldr's own settings block (autoboot, boot address, TFTP server, plus a copy of the factory board ID, chip ID, serial number and MAC) is the last erase block of flash. The factory block is a list of 8-byte big-endian records. The settings block is a list of little-endian `<u32 tag><u32 length><data padded to 4 bytes>` entries (`Tag_t` in `main.c`) ending at `0xffffffff`; new entries are appended, the last one for a tag wins, and only the first 1 KB is used.
- At startup `main()` parses the settings block, then `GetFactoryInfo()` picks the MAC: factory block first, then the saved copy, then the compiled-in default. That MAC goes to both lwIP and the hardware registers.
- Erase blocks are 256 KB (rev B, 16 MB flash) and 64 KB (rev C, 8 MB). `flash` and `erase` addresses must start on an erase boundary.

## Conventions

- Bump the version string `gVerStr` in `fw/pano_ldr/main.c` when releasing user-visible firmware changes.
- `install_pano_ldr.py` installs on a stock Pano from `prebuilt/` and identifies the board by board ID; add new board IDs there.

## External references
- Pano Wiki: https://github.com/tomverbeure/panologic-g2/wiki

