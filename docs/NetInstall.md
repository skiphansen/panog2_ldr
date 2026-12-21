## Installation without a JTAG programmer

Thanks to David Kuder and his artificial interns the need run Pano's 
legacy 32 bit Linux program for flashing has been replaced by a Python script.

The install_pano_ldr.py script provided here is based on David's 
awesome [panoflash.py](https://github.com/dkgrizzly/panotune/blob/master/tools/panoflash.py).

> [!NOTE]  
> Since pano_ldr is installed as the "multiboot bitstream" an unexpected power
> failures during the installation should **NOT** brick the Pano.

The installation procedure is:

* Plug the Pano into your local LAN.
* Turn it on.
* Wait for it to obtain an IP address via DHCP
* Run install_pano_ldr.py
* Verify that you want to proceed
* Cross your fingers and wait as the Pano is updated.  (Go get coffee, you have time)
* Power cycle the Pano 

### Step 1: Connect the Pano to your LAN then turn it on.  

When installing on Pano G2 Wait for the Pano button to turn amber and stop 
flashing before running the install script.  

When installing on a DZ22-2 Wait until the power switch blinks amber slowly.

It takes about 6 minutes to install pano_ldr on a G2 Rev B and about 4 minutes
on a Rev C.

**NB:** If installation is takes considerably longer than expected there could firewall issues  **EVEN** on 
a local network.  See [ticket #5](https://github.com/skiphansen/panog2_ldr/issues/5) for details.

```
skip@Dell-7040:~/pano/working/panog2_ldr$ python install_pano_ldr.py
Searching for Panos...
  IP:            192.168.123.118
  Board:         Pano G2 Rev B
  Serial number: 1172404366-2PLC0
  FPGA:          XC6SLX150
  Flash at:      0x480000
  MAC:           00:1C:02:70:43:66
  Gateware Rev:  2049.20 (0x08010014)
Backup factory image first? [y/N] y
Backing up multiboot header backups/1172404366-2PLC0/multiboot_hdr.bin...
Complete in 1 second.                                        
Backing up multiboot image backups/1172404366-2PLC0/multiboot_image.bin...
  Complete in 1 min, 16 seconds.                                        
Backing up pano data backups/1172404366-2PLC0/pano_data.bin...
  Complete in 1 second.                                        
Total backup time: 1 min, 16 seconds.
Install pano_ldr on Pano G2 Rev B? [y/N] y
Flashing Pano with pano-g2.bit...
  Erasing gateware: 100%, 10 x 256 KB sectors in 30 seconds.                    
  Programming gateware: 100% in 4 mins, 38 seconds.                    
  Verifying gateware: 100% in 45 seconds.                    
Total erase, program and verify time: 5 mins, 53 seconds.
Programming and verification complete, power cycle device to restart.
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

DZ22-2 note: The DZ22-2 has a power switch LED controlled by the LCD controller
instead of a Pano button LED:

| State | Power switch LED |
| - | - |
| Ethernet link down or IP address not assigned | Flashing red |
| IP address assigned by DHCP, not connected | Fast flashing yellow |
| User connected | Slow flashing yellow |

