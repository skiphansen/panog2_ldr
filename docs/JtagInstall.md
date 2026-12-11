## Installation using a JTAG programmer

If you already know how to flash .bit files you can find them in the prebuilt 
subdirectory, otherwise read on.

Install xc3sprog for your system.  If a binary install isn't available for your
system the original project can be found here: https://sourceforge.net/projects/xc3sprog/.
Sources can be checked out using subversion from https://svn.code.sf.net/p/xc3sprog/code/trunk.

As an alternate if you don't have subversion a fork of the original project
can be found here: https://github.com/Ole2mail/xc3sprog.git .

If your JTAG cable is not a Digilent JTAG-HS2 then you will need to set the
"CABLE" environment variable to your cable type before loading the bit file.

Refer to the supported hardware [web page](http://xc3sprog.sourceforge.net/hardware.php) page or run  xc3sprog -c 
to find the correct cable option for your device.

**IMPORTANT: There are 2 versions of the Pano Logic G2: some use a Spartan 6 
LX150 while others use an LX100. You should be able to distinguish between the 
two by the revision code: LX150 is rev B and LX100 is rev C.  

The bit file and the embedded firmware must be generated for the correct device, 
the binary images are NOT compatible.  The build system uses the PLATFORM 
environment variable to determine the target device.  If the PLATFORM environment 
variable is not set a revision A or B device is assumed.

Set the PLATFORM environment variable to "pano-g2-c" if your device is a 
revision C before running make or specify it on the make command line.

Once xc3sprog has been in installed the bit file can be programmed into the 
Pano's SPI flash by running "make prog_fpga".

## Determine the Pano's IP address

Pano_ldr's MAC address is written on labels attached to the Pano and stored
in SPI flash.  Pano_ldr uses the factory assigned MAC address if possible,
otherwise the MAC address is set to 00:1c:02:70:1d:5d. 

The DHCP client provides a host name of "pano_ldr" to the DHCP server
when an IP address is requested.  IF your router provides DNS service for 
local clients you should be able to telnet into your pano by host name. 
I use an OpenWRT based router and it provides this service.

If your router doesn't provide DNS for local clients you will need to use 
determine the Pano's IP address manually.  All routers should have some way
of viewing active DHCP leases.  

