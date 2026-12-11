# Pano_ldr Command Reference.

All arguments can be specified in either decimal or hex.  For hex prefix the hex value
with '0x'.  

To save typing commands may be abbreviated as much as desired as long
as the abbreviation is unique.  For example "f" instead of "flash" since
no other command starts with "f" or "autob" for "autoboot" to distinguish
it from "autoerase".

The "help" command lists available commands.

```
Pano LDR v0.04 compiled Dec 10 2026 11:04:04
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
ldr>
```


## Autoboot [on | off | delayed]

The autoboot command displays or sets the autoboot mode.

| Mode | Action |
| - | - |
| Off | Pano_ldr initializes the network and waits for a connection. |
| On | If the Pano button is not pressed pano_ldr initializes the network and waits for a connection. |
| Delayed | Wait for 15 seconds for a "button" press or a command to be received before loading the application.  |


For example:
```
ldr> autoboot
Autoboot off
ldr> autoboot on
Autoboot on
ldr> autoboot delayed
Autoboot delayed
ldr> autoboot off
Autoboot off
ldr>
```

## Autoerase [on | off]

The autoerase command displays or turns the autoerase feature ON and OFF.

By default autoerase is ON allowing the flash command to erase flash as needed.

By turning autoerase OFF it is possible to flash multiple data blocks into the
one erase block.  For example firmware for a project might be stored past 
the end of a bitimage but before the end of the erase block to save some space.

Another usage would be to flash a multiboot header along with pano_ldr at
the beginning of flash to save almost 256K of flash on a Rev B or almost
64k on a Rev C.

**NB:** It is strongly advised that the verify command be used after 
flashing with autoerase turned OFF to ensure that flash is in the desired state.
Flash write operations can only turn '1' bits into '0' so programming the
same byte with conflicting value **WILL** result in errors.

**NB:** Even if flash is completely corrupted it is always possible to fix it
as long as you have backups of the data and you have not power cycled the Pano.
If you power cycle the Pano while flash is corrupted enough to prevent both
pano_ldr and the "Golden" from starting you will need to use a JTAG programmer 
to recover.

For example:
```
ldr> autoerase
AutoErase on
ldr> autoerase off
AutoErase off
ldr>
```

## Bootadr [\<flash adr>]

The bootadr command displays or sets the address of the auto boot bitstream.
By default bootadr is set to 0x40000 which is the location of the "golden"
image on a stock Pano.

For example:
```
ldr> bootadr
Autoboot @0x40000
ldr> bootadr 0x380000
ldr> bootadr
Autoboot @0x380000
ldr>
```

## Dump \<flash adr> \<length>

The dump command displays the specified range of flash in hex.

For example:
```
ldr> dump 0x40000 128
00040000  ff ff ff ff ff ff ff ff ff ff ff ff ff ff ff ff
00040010  aa 99 55 66 30 a1 00 07 20 00 31 a1 09 60 31 41
00040020  3d 00 31 61 09 ee 31 c2 04 01 d0 93 30 e1 00 cf
00040030  30 c1 00 81 20 00 20 00 20 00 20 00 20 00 20 00
00040040  20 00 20 00 20 00 20 00 20 00 20 00 20 00 20 00
00040050  20 00 20 00 20 00 33 81 3c 18 31 81 08 81 34 21
00040060  00 00 32 01 00 1f 31 e1 ff ff 33 21 00 05 33 41
00040070  00 04 33 01 01 00 32 61 00 00 32 81 00 00 32 a1
ldr>
```

## Erase  \<start adr> \<end adr>

The erase command erases the specified range of flash.  This command does not
need be used before using the flash command unless autoerase is turned OFF.

The start address must be on an [erase boundary](https://github.com/skiphansen/panog2_ldr#erase-boundaries)
and the end address must be one byte less than the next erase boundary.  

For a rev B the erase size is 
256k or 0x40000, for a rev C it is 64K or 0x10000.

For example on a rev b:
```
ldr> map
M25P128: 16 MB, 256 KB sectors
0x000000 -> 0x8fffff 9216 K not empty
0x900000 -> 0xffffff 7168 K empty
ldr> erase 0x480000 0x4bffff
.
Erased 256K
ldr> map
M25P128: 16 MB, 256 KB sectors
0x000000 -> 0x47ffff 4608 K not empty
0x480000 -> 0x4bffff  256 K empty
0x4c0000 -> 0x8fffff 4352 K not empty
0x900000 -> 0xffffff 7168 K empty
ldr>
```

## Flash \<filename> \<flash adr>

The flash command programs flash with the specified file from the TFTP server.
The start address should be on an [erase boundary](https://github.com/skiphansen/panog2_ldr#erase-boundaries)
unless autoerase is turned OFF.

If autoerase is on flash is erased automatically as needed.

For compatibility with the stock Pano flash partitioning it is suggested that
user applications be flashed at address 0x900000 for rev B and at address 0x40000 for rev C. 

Please see [SPI-Flash-memory-maps](https://github.com/tomverbeure/panologic-g2/wiki/SPI-Flash-memory-maps)
for details.

For example:
```
ldr> flash pano-g2-c.bin 0x40000
..............................

flashed 1974219 bytes
ldr>
```


## Info
The info command displays board info and current settings.

For example:
```
ldr> info
 Autoboot: off
AutoErase: on
  Bootadr: 0x40000
  BoardID: 0x08010000 (G2 Rev B)
      MAC: 00:1c:02:70:43:66
   Serial: 1172404366-2PLC0
ldr>
```

## Map

The map command scans flash displaying the regions of flash which are
empty and not empty.

For example on a Rev C Pano with stock partitioning:

```
ldr> map
M25P64: 8 MB, 64 KB sectors
0x000000 -> 0x00ffff   64 K not empty
0x010000 -> 0x03ffff  192 K empty
0x040000 -> 0x36ffff 3264 K not empty
0x370000 -> 0x37ffff   64 K empty
0x380000 -> 0x6affff 3264 K not empty
0x6b0000 -> 0x6bffff   64 K empty
0x6c0000 -> 0x6cffff   64 K not empty
0x6d0000 -> 0x7fffff 1216 K empty
```

## Exit

This exit command closes the telnet connection from the server's side.
This command makes it easier to use pano_ldr from scripts.  A control-D also
causes the connection to be closed.

For example:

```
ldr> exit
Connection closed by foreign host.
skip@Dell-7040:~/pano/working/panog2_ldr$
```

## Reboot \<flash adr>

The reboot command initiates a FPGA reconfiguration using the bitstream at the 
specified address.

For example:
```
ldr> reboot 0x380000
Booting bitstream @ 0x380000
```

## save \<filename> \<flash adr> \<length>

The save command saves a region of flash as a file on the TFTP sever.

For example:
```
ldr> save pano-g2-c.bin 0x40000 1974219
..............................
Saved 1974219 bytes
ldr>
```

## tftp [\<IP adr>]

Note:  TFTP server address is set to the IP address of the telnet connection 
unless it has been set previously.  Hence if the TFTP server is running on the
same host as the the client there is no need to set it.

The tftp command is used display or set the IP address of the TFTP server.  
The TFTP server MUST be on the same subnet as the Pano.  The TFTP server address 
is saved in flash.


For example:
```
ldr> tftp
192.168.123.170
ldr> tftp 1.2.3.4
ldr> tftp
1.2.3.4
ldr>
```

## verify \<filename> \<flash adr>

The verify command compares flash with the specified file from the TFTP server.

For example:
```
ldr> verify pano-g2-c.bit 0x40000
..............................
1974219 bytes verified
ldr>
```

