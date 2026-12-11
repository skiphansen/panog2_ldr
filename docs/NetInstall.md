## Installation without a JTAG programmer

A script that uses patched Pano update utilities is provide to install pano_ldr 
over the network.  

The Pano update utilities are 32  bit Linux x86 programs that can be run on
ny OS that can run 32 bit Linux binaries.  

You should be able to run these programs on a modern X86 Linux by installing
[32 bit libraries](https://linuxconfig.org/unable-to-find-a-suitable-destination-to-install-32-bit-compatibility-libraries-on-ubuntu-18-04-bionic-beaver-linux).
Alternately they can be run in a VM running a 32 bit version of Linux. 
If you want to go the VM route start [here](https://www.youtube.com/watch?v=DPkF5EisGDQ), 
or create a 32 bit Linux VM of your choice.

The pano_ldr is installed as the "multiboot bitstream" so unexpected power
failures during the installation should **NOT** brick the Pano.

The installation procedure is:

* Plug the Pano into your local LAN.
* Turn it on.
* Wait for it to obtain an IP address via DHCP
* Run install_pano_ldr.sh
* Verify that you want to proceed
* Cross your fingers and wait as the Pano is updated.  (Go get coffee, you have time)
* Power cycle the Pano 

Connect the Pano to your LAN then power it on.  

When installing on Pano G2 Wait for the Pano button to turn amber and stop 
flashing before running the install script.  

When installing on a DZ22-2 Wait until the power switch blinks amber slowly.

It takes about 6 minutes to install pano_ldr on a G2 Rev B and about 4 minutes
on a Rev C.

**NB:** If installation is takes considerably longer than expected there could firewall issues  **EVEN** on 
a local network.  See [ticket #5](https://github.com/skiphansen/panog2_ldr/issues/5) for details.

```
skip@Dell-7040:~/pano/working/panog2_ldr$ ./install_pano_ldr.sh 
Pano IP: 192.168.123.118

Install pano_ldr on Rev B Pano G2 (y/n) ?y
answer: 'y'
Running Test = flashFPGA_Series2_Multiboot
Client connected : IP Addr = 192.168.123.118:8321
READ CFG reg 0: 0x08010000
TESTING with board Type = SERIES_II
FPGA Major Rev = 0801, Minor Rev = 0014 
SPI ERASE SECTOR 00120000 
Flash type : LX150look for lx150/multiboot.9nimgSPI ERASE SECTOR 00124000 
SPI ERASE SECTOR 00128000 
SPI ERASE SECTOR 0012c000 
...
SPI ERASE SECTOR 0022c000 
Erase took 204.816864 seconds
finish writing addr=0x00123fc0, 0x00004000 words and 1 sectors
finish writing addr=0x00127fc0, 0x00008000 words and 2 sectors
...
finish writing addr=0x0021ffc0, 0x00100000 words and 64 sectors
Writing the Start writing multiboot image! consumed 89.843155 seconds
reading flash & verifing 
Test has PASSED 
Disconnecting audio...
Start writing multiboot image! Image Verified, validation consumed 154.612976 seconds
Disconnected
Pano_ldr installed, power cycle the Pano to start it
skip@Dell-7040:~/pano/working/panog2_ldr$ 
```


After power cycling the Pano, pano_ldr should run and initialize the network.

The Pano button's LEDs are used to show pano_ldr's network state.

| State | LED |
| - | - |
| Ethernet link down | Flashing red |
| Ethernet link up, IP address not assigned | Flashing blue |
| IP address assigned by DHCP, not connected | Flashing green |
| User connected | Solid green |

Once the Pano button begins blinking green you should be able to telnet into
pano_ldr.

DZ22-2 note: The LED on the DZ22-2 is not directly controlled by the Pano so no 
useful status will be displayed.

