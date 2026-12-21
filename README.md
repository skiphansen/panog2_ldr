# Pano_ldr

[https://github.com/skiphansen/panog2_ldr](https://github.com/skiphansen/panog2_ldr)

The purpose of this project is to allow a user to flash and run their own
projects on [Pano G2](https://github.com/tomverbeure/panologic-g2/wiki/Identifying-different-Pano-generations-and-revisions#second-generation-rev-b-g2_b)
and [Fujitsu DZ22-2](https://github.com/tomverbeure/panologic-g2/wiki/Identifying-different-Pano-generations-and-revisions#fujitsu-zero-client-dz22-2)
thin clients without a JTAG programer. 

Unlike my [pano_progfpga](https://github.com/skiphansen/pano_progfpga) project
pano_ldr is a bitstream for the Pano which can be co-resident with the user's
bitstream. This means that pano_ldr may be used to update the Pano over and
over as many times as desired.

An install script is provided that can install pano_ldr on a factory stock 
Pano G2 without opening the case.  This is particularly important for owners of 
the DZ22-2 since it's  almost impossible to open the case without damage to the 
case, the user or both.

Once pano_ldr has been installed the user can telnet into the Pano and issue 
commands to read and write Pano's SPI flash and load FPGA applications.

Unlike Pano's original progfpga utility pano_ldr is fast, limited only by the 
speed of the flash chip itself.  Flashing with pano_ldr over the network is just 
as fast or faster than as using a JTAG programmer.

## Support

If you have questions or need help or just encouragement please join us on 
[Discord](https://discord.gg/DsxYY4Mxjz) !

## HW Requirements

* A Pano Logic G2 (the one with a DVI port) or a DZ22-2
* A suitable 5 volt power supply

## Software Requirements

* DHCP server somewhere on the LAN
* TFTP server somewhere on the LAN

## Installation

> [!NOTE]  
> New for 2026: a Linux host or VM is not longer required to install pano_ldr 
> over the network.  The old install_pano_ldr.sh script has been replaced 
> by install_pano_ldr.py which can run on Linux, MacOS or Windows.

There are two way to install the loader, using a JTAG programmer or over the 
network.

[Using a JTAG programmer](docs/JtagInstall.md) 
is the fastest way for a developer who already has a JTAG programmer connected. 

If you don't have a JTAG programmer or want to avoid opening the case and
connecting it then [installing over the network](docs/NetInstall.md)
is the way to go.

# Usage

Pano_ldr provides the user with a command line interface (CLI) via a 
[telnet](https://en.wikipedia.org/wiki/Telnet) connection.  Commands are 
provided for reading and writing flash as well as configuring Pano_ldr to
automatically boot the user's application on power on or reset.

Files are transferred to and from a specified TFTP server on your network.

```
skip@Dell-7040:~/pano/working/panog2_ldr$ telnet pano_ldr
Trying 192.168.123.196...
Connected to pano_ldr.lan.
Escape character is '^]'.
Pano LDR v0.06 compiled Dec 14 2026 07:23:16
ldr> help
Commands:
  autoboot  - [ on | off | delayed ]
  autoerase - [ on | off]
  bootadr   - <flash adr>
  dump      - <flash adr> <length>
  erase     - <start adr> <end adr>
  flash     - <filename> <flash adr>
  info      - Display board info
  map       - Display blank regions in flash
  exit      - Close connection
  reboot    - <flash adr>
  save      - <filename> <flash adr> <length>
  tftp      - <IP adr of tftp server>
  verify    - <filename> <flash adr>
ldr> flash my_project.bin 0x40000
..............................
flashed 1974219 bytes
ldr>

```

See the [Command Reference](docs/CommandReference.md)
for more details.

# TFTP server

There are MANY choices for a TFTP servers, personally I use tftpd-hpa on 
Ubuntu 20.04.  

Please refer to the Internet for instructions on how to install and configure 
a TFTP server of your choice.

# Auto boot

Once pano_ldr has been installed it is the default bitstream that is loaded 
following power on or reset.  With the default configuration pano_ldr will 
initialize the network and then wait for a telnet connection.

Once an application has been installed pano_ldr can be configured to start
the application automatically (autoboot) if desired.  

When autoboot is enabled pano_ldr will wait for telnet connection for 15
seconds pano_ldr checks if the Pano button is pressed.  If the button 
is pressed pano_ldr will enter normal operation, otherwise it will load the 
application bitstream.

The autoboot and bootadr commands are used to configure the auto bootmode.

If you have a DZ22-2 see [notes](#dz22-2-notes).

## Erase Boundaries

Flash chips can be read and written in single byte increments, however they
can only be erased in blocks.  

As a consequence of this the flash commands and erase commands must start
on an erase boundary

| Pano | flash size | erase block size | number of blocks |
| - | - | - | - |
| rev B | 16 MBytes | 256k | 64 |
| rev C | 8 MBytes | 64k | 128 |

## Rev B erase blocks

| Block number | Address range |
| - | - |
| 0 | 0x000000 -> 0x03ffff |
| 1 | 0x040000 -> 0x07ffff |
| 2 | 0x080000 -> 0x0bffff |
| ... |
| 62 | 0xf80000 -> 0xfbffff |
| 63 | 0xfc0000 -> 0xffffff |

## Rev C erase blocks

| Block number | Address range |
| - | - |
| 0 | 0x000000 -> 0x00ffff |
| 1 | 0x010000 -> 0x01ffff |
| 2 | 0x020000 -> 0x02ffff |
| ... |
| 126 | 0x7e0000 -> 0x7effff |
| 127 | 0x7f0000 -> 0x7fffff |

## Persistant Data storage

Pano_ldr saves its configuration in the flash's last erase block. This a
convenient location and it has been empty on every Pano which I have seen.

# Building everything from sources

**NB:** While it may be possible to use Windows for development I haven't 
tried it and don't recommend it.

1. Clone the https://github.com/skiphansen/panog2_ldr repository
2. cd into .../panog2_ldr
3. Make sure the RISC-V GCC (built for RV32IM) is in the PATH.
4. Run "make build_all" or "make PLATFORM=pano-g2-c build_all".

The output from the build will be in the prebuilt subdirectory name
pano-g2.bit or pano-g2-c.bit.

## Serial port (Optional)

Pano_ldr is based on Ultraembedded's SOC platform which includes the ability to 
load firmware over a serial port which is VERY HANDY for code development.  I 
strongly suggest building a serial cable to allow the capability to be used if
you are interested in modifying the firmware.

Please see the [fpga_test_soc](https://github.com/skiphansen/fpga_test_soc/tree/master/fpga/panologic_g2#serial-port) for more information.

# DZ22-2 Notes

A delayed autoboot mode is provided for the DZ22-2 which lacks a dedicated Pano 
button.  When the delayed mode is enabled pano_ldr will wait for 15 seconds for 
a command to be received via a telnet connection before autobooting the application.  

The DZ22-2's LED and screen reflect status during boot.

| Power Switch | LCD |
| - | - |
| solid yellow | After timeout "no signal, going to sleep" | This should not happen, if it does please open an issue |
| flashing red | "no network available, please check network connection"| Unable to get IP address via DHCP |
| fast flashing yellow | "connecting please wait"| Waiting for telnet connection |
| slow flashing yellow | "connecting please wait"| Telnet client connected |
| solid green | Prior screen cleared, if no video "no signal, going to sleep" | The loaded application did't generated video or the scan rate converter was unable to sync to the generated video|

# Acknowledgement and Thanks
This project uses code from several other projects including:
 - [ultraembedded's fpga_test_soc](https://github.com/ultraembedded/fpga_test_soc.git)
 - [Yol's Ethernet MAC](https://github.com/yol/ethernet_mac.git)
 - [The Light Weight IP project](https://savannah.nongnu.org/projects/lwip)

# Pano Links                          

Links to other Pano logic information can be found on the 
[Pano Logic Hackers wiki](https://github.com/tomverbeure/panologic-g2/wiki)

# LEGAL 

My original work (the Pano ethernet_mac glue code and pano_ldr firmware) is 
released under the GNU General Public License, version 2.

