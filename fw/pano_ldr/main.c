/*
 *  Copyright (C) 2022  Skip Hansen
 * 
 *  This program is free software; you can redistribute it and/or modify it
 *  under the terms and conditions of the GNU General Public License,
 *  version 2, as published by the Free Software Foundation.
 *
 *  This program is distributed in the hope it will be useful, but WITHOUT
 *  ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
 *  FITNESS FOR A PARTICULAR PURPOSE.  See the GNU General Public License for
 *  more details.
 *
 *  You should have received a copy of the GNU General Public License along
 *  with this program; if not, write to the Free Software Foundation, Inc.,
 *  51 Franklin St - Fifth Floor, Boston, MA 02110-1301 USA.
 *
 */

#include <stdio.h>
#include <stdint.h>
#include <unistd.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
#include <stdarg.h>

#include "gpio_defs.h"
#include "timer.h"
#include "pano_io.h"
#include "eth_io.h"
#include "spi_lite.h"
#include "spi_drv.h"
#include "cmd_parser.h"

/* lwIP core includes */
#include "lwip/opt.h"

#include "lwip/sys.h"
#include "lwip/timeouts.h"
#include "lwip/debug.h"
#include "lwip/stats.h"
#include "lwip/init.h"
#include "lwip/tcpip.h"
#include "lwip/netif.h"
#include "lwip/api.h"

#include "lwip/tcp.h"
#include "lwip/udp.h"
#include "lwip/dns.h"
#include "lwip/dhcp.h"
#include "lwip/autoip.h"
#include "lwip/snmp.h"

#include "lwip/apps/tftp_client.h"

/* lwIP netif includes */
#include "lwip/etharp.h"
#include "netif/ethernet.h"
#include "tftp_ldr.h"
// #define DEBUG_LOGGING         1
// #define VERBOSE_DEBUG_LOGGING 1
#include "log.h"

// How often to update LEDs in milliseconds
#define LED_BLINK_RATE     250

typedef enum {
   TAG_AUTO_BOOT = 449220, // A random number of no significance
   TAG_AUTO_BOOT_ADR,
   TAG_TFTP_SRV,
// Copied from the factory data block when the pano_ldr data block is empty
   TAG_BOARD_ID,        // uint32_t
   TAG_CHIP_ID,         // uint32_t
   TAG_SN,              // NUL terminated serial number string
   TAG_MAC              // 6 byte MAC address, first byte on the wire first
} Tag_t;


#define NET_PRINT_BUF_LEN  120
typedef struct {
   char PrintBuf[NET_PRINT_BUF_LEN];
   int Len;
   int BytesQueued;
   int BytesSent;
   int BytesOnLine;
} NetPrintInternal_t;

typedef struct {
   uint16_t Type;
   uint16_t Register;
   uint32_t Value;
} PanoInfoBlock_t;

// --- The following are in network order to save some code space ---
#define INFO_TYPE_CFG_WR   0x10        // network order
#define INFO_TYPE_WR       0x40        // network order

#define CFG_REG_BRD_ID     0x0000
#define CFG_REG_CHIP_ID    0x0100
#define CFG_REG_MAC_MSB    0x1000
#define CFG_REG_MAC_LSB    0x1100
// ---

#define BOARD_ID_G1        0x00050000
#define BOARD_ID_G1_PLUS   0x10010001
#define BOARD_ID_G2_B      0x08010000
#define BOARD_ID_G2_C      0x08010002
#define BOARD_ID_DZ22_2    0x08011000

#define REV_B_FLASH_SIZE   0x1000000
#define REV_B_PANO_DATA    0x8c0000
#define REV_C_PANO_DATA    0x6c0000
#define GOLDEN_IMAGE_ADR   0x40000

// DZ22-2 PWR_STATUS values, see UpdatePwrStatus()
#define PWR_STATUS_REBOOT  0  // Booting another bitstream
#define PWR_STATUS_NO_NET  1  // Switch flashes red, LCD: "no network available"
#define PWR_STATUS_HAVE_IP 2  // Switch flashes yellow fast, LCD: "connecting"
#define PWR_STATUS_CONNECTED 3 // Switch flashes yellow slowly, LCD: "connecting"

#define AUTOBOOT_OFF       0
#define AUTOBOOT_ON        1
#define AUTOBOOT_DELAYED   2

// How long to wait for a button press or a command line in milliseconds
#define AUTO_BOOT_DELAY    15000

NetPrintInternal_t gNetPrint;
struct tcp_pcb *gTcpCon;

#define REG_WR(reg, wr_data)       *((volatile uint32_t *)(reg)) = (wr_data)
#define REG_RD(reg)                *((volatile uint32_t *)(reg))
err_t TcpRecv(void *arg, struct tcp_pcb *tpcb, struct pbuf *p, err_t err);
err_t CloseCon(struct tcp_pcb *tpcb);
void EchoPuts(char *String);
void TcpError(void *arg, err_t err);
err_t TcpPoll(void *arg, struct tcp_pcb *tpcb);
err_t TcpSent(void *arg, struct tcp_pcb *tpcb, u16_t len);

#define MAX_ETH_FRAME_LEN     1518
#define RX_BUF_LEN            80

int gRxCount;
uint8_t gRxBuf[RX_BUF_LEN];

uint8_t gOurMac[] = {MAC_ADR};
// Board info from the pano_ldr data block, valid if the matching bHave flag is set
#define LDR_SN_LEN   16
uint32_t gLdrBoardId;
uint32_t gLdrChipId;
char gLdrSn[LDR_SN_LEN + 1];
bool gbHaveLdrBoardId;
bool gbHaveLdrChipId;
bool gbHaveLdrSn;
struct netif gNetif;
struct tcp_pcb *gTCP_pcb;
bool gSendWelcome;
bool gInputReady;
bool gHaveCommand;      // set by the first command line, never cleared
tftp_ldr_internal gTftp;
char gTemp[1024];
uint32_t gEthStatus;
int gAutoBoot;
uint32_t sys_now(void);
uint32_t gAutoBootAdr = GOLDEN_IMAGE_ADR;
uint32_t gBoardID;
bool gbIsDZ22;
const char DelayedStr[] = "delayed";
const char *Mode[] = { "off","on",DelayedStr};
const FlashInfo_t *gFlashInfo;
uint32_t gEraseSize;
uint32_t gFlashSize;
uint32_t gPageSize;
uint32_t gDataPageAdr;
uint8_t gSN[17];

void ClearRxFifo(void);
err_t pano_netif_init(struct netif *netif);
void init_default_netif(void);
void pano_netif_poll(void);
void netif_init(void);
err_t pano_netif_output(struct netif *netif, struct pbuf *p);
void TcpInit(void);
err_t TcpAccept(void *arg, struct tcp_pcb *newpcb, err_t err);
void NetPuts(char *String);
void NetWaitBufEmptyInternal(const char *funct,int Line);
#define NetWaitBufEmpty(x) NetWaitBufEmptyInternal(__FUNCTION__,__LINE__)
int NetDumpHex(void *Data,int Len,bool bWithAdr,int Adr);
int NetPrintFillPcb(struct tcp_pcb *tpcb);
void SendPrompt(void);
void UpdateLEDs(void);
int GetAdrAndLen(char **pCmdline,uint32_t *pAdr,uint32_t *pLen);
int GetTftpTransferVals(char **pCmdline,TransferType_t Type);
bool CheckEmpty(uint32_t Adr);
int TftpTranserWait(tftp_ldr_internal *p);
int FlashInternal(char *CmdLine,bool bAutoErase);
uint32_t ParseDataBlock(void);
void GetFactoryInfo(void);
void AddBoardInfo(Tag_t Tag,size_t Len,void *TagData);
int ButtonPressed(void);
void ReBoot(uint32_t SpiAdr);
bool IsDZ22(void);
void SetPwrStatus(uint32_t Value);
void UpdatePwrStatus(void);

const char gVerStr[] = "Pano LDR v0.06 compiled " __DATE__ " " __TIME__ "\r\n";

int AutoBootCmd(char *CmdLine);
int AutoEraseCmd(char *CmdLine);
int BootAdrCmd(char *CmdLine);
int FlashCmd(char *CmdLine);
int InfoCmd(char *CmdLine);
int ExitCmd(char *CmdLine);
int RebootCmd(char *CmdLine);
int DumpCmd(char *CmdLine);
int EraseCmd(char *CmdLine);
int MapCmd(char *CmdLine);
int SaveCmd(char *CmdLine);
int TftpCmd(char *CmdLine);
int VerifyCmd(char *CmdLine);

const CommandTable_t gCmdTable[] = {
   { "autoboot ", "[ on | off | delayed ]",NULL,AutoBootCmd},
   { "autoerase", "[ on | off]",NULL,AutoEraseCmd},
   { "bootadr  ",  "<flash adr>",NULL,BootAdrCmd},
   { "dump     ",  "<flash adr> <length>",NULL,DumpCmd},
   { "erase    ",  "<start adr> <end adr>",NULL,EraseCmd},
   { "flash    ",  "<filename> <flash adr>",NULL,FlashCmd},
   { "info     ",  "Display board info",NULL,InfoCmd},
   { "map      ",  "Display blank regions in flash",NULL,MapCmd},
   { "exit     ",  "Close connection",NULL,ExitCmd},
   { "reboot   ",  "<flash adr>",NULL,RebootCmd},
   { "save     ",  "<filename> <flash adr> <length>",NULL,SaveCmd},
   { "tftp     ",  "<IP adr of tftp server>",NULL,TftpCmd},
   { "verify   ",  "<filename> <flash adr>",NULL,VerifyCmd},
   { "?", NULL, NULL, HelpCmd},
   { "help",NULL, NULL, HelpCmd},
   { NULL }  // end of table
};

//-----------------------------------------------------------------
// main
//-----------------------------------------------------------------
int main(int argc, char *argv[])
{
   int i;
   unsigned char Buf[256];
   int Id = 0;
   uint32_t Temp;
   uint32_t NewEthStatus;
   uint8_t Byte;
   uint16_t Count;
   bool bHaveIP = false;
   bool bRanTest = false;
   bool bAutoBootWait = false;
   bool bButtonReleased = false;
   uint32_t AutoBootStart;

   gTftp.bAutoErase = true;
   ALOG_R(gVerStr);
   CmdParserInit(gCmdTable,NetPrintf);

// Set LED GPIO's to output
   Temp = REG_RD(GPIO_BASE + GPIO_DIRECTION);
   Temp |= GPIO_BIT_RED_LED|GPIO_BIT_GREEN_LED|GPIO_BIT_BLUE_LED;
   REG_WR(GPIO_BASE + GPIO_DIRECTION,Temp);
   REG_WR(GPIO_BASE + GPIO_OUTPUT,0);

   spi_init(CONFIG_SPILITE_BASE);
   spi_chip_init();

// Saving the following in globals (yuck) reduces code size a bit
   gFlashInfo = spi_get_flashinfo();
   gFlashSize = gFlashInfo->FlashSize;
   gEraseSize = gFlashInfo->EraseSize;
   gPageSize = gFlashInfo->PageSize;
   gDataPageAdr = gFlashSize - gEraseSize;
   ParseDataBlock();
   ALOG_R(gVerStr);
   ALOG_R("Autoboot %s\n",Mode[gAutoBoot]);

   if(CheckEmpty(gDataPageAdr)) {
      LOG("Pano_ldr data page is empty\n");
      GetFactoryInfo();
   }
   gbIsDZ22 = IsDZ22();
   if(gAutoBoot == AUTOBOOT_ON && !ButtonPressed()) {
   // auto boot now
      ReBoot(gAutoBootAdr);
   }
   bAutoBootWait = (gAutoBoot == AUTOBOOT_DELAYED);
   AutoBootStart = sys_now();

   lwip_init();
   init_default_netif();
   TcpInit();
   ClearRxFifo();

   for(; ; ) {
      UpdateLEDs();
      UpdatePwrStatus();
      pano_netif_poll();
      if(bAutoBootWait) {
      // a received command line or a new button press ends the wait for good
         bool bPressed = ButtonPressed();

         if(gHaveCommand || (bButtonReleased && bPressed)) {
            bAutoBootWait = false;
         }
         else if(sys_now() - AutoBootStart > AUTO_BOOT_DELAY) {
            ReBoot(gAutoBootAdr);
         }
         if(!bPressed) {
            bButtonReleased = true;
         }
      }
      NewEthStatus = ETH_STATUS & (ETH_STATUS_LINK_UP | ETH_STATUS_LINK_SPEED);
      if(gEthStatus != NewEthStatus) {
         VLOG_R("Ethernet Status: 0x%x\n",ETH_STATUS);
         gEthStatus = NewEthStatus;
         ALOG_R("Ethernet link is %s",
                (gEthStatus & ETH_STATUS_LINK_UP) ? "up" : "down");
         if(gEthStatus & ETH_STATUS_LINK_UP) {
            ALOG_R(", ");
            switch(gEthStatus & ETH_STATUS_LINK_SPEED) {
               case SPEED_1000MBPS:
                  ALOG_R("1000BaseT");
                  break;

               case SPEED_100MBPS:
                  ALOG_R("100BaseT");
                  break;

               case SPEED_10MBPS:
                  ALOG_R("10BaseT");
                  break;

               case SPEED_UNSPECIFIED:
                  ALOG_R("?");
                  break;

               default:
                  ALOG_R("WTF?");
                  break;
            }
            netif_set_link_up(&gNetif);
         }
         else {
            netif_set_link_down(&gNetif);
         }
         ALOG_R("\n");
      }

      if(!bHaveIP && (gEthStatus & ETH_STATUS_LINK_UP)) {
         if(dhcp_supplied_address(&gNetif)) {
            bHaveIP = true;
            ALOG_R("IP address assigned %s\n",ip4addr_ntoa(&gNetif.ip_addr));
         }
      }

      if(gSendWelcome) {
         gSendWelcome = false;
         NetPrintf(gVerStr);
         SendPrompt();
      }
      if(gInputReady) {
         gInputReady = false;
         LOG("Parsing command '%s'\n",gRxBuf);
         ParseCmd(gRxBuf);
         gRxCount = 0;
         SendPrompt();
      }
   }

   return 0;
}

void ClearRxFifo()
{
   int i;
   uint8_t Byte;

   if(!(ETH_STATUS & ETH_STATUS_RXEMPTY)) {
      VLOG("Clearing Rx FIFO\n");
      for(i = 0; i < 2048; i++) {
         if(ETH_STATUS & ETH_STATUS_RXEMPTY) {
            break;
         }
         Byte = ETH_RX();
      }
      VLOG("FIFO %scleared after %d reads\n",i == 2048 ? "not " : "",i);
   }
}

void lwip_pano_assert(const char *msg, int line, const char *file);
void lwip_pano_assert(const char *msg, int line, const char *file)
{
   ALOG_R("Assertion \"%s\" failed %s#%d\n",msg,file,line);
   for( ; ; );
}


/**
 * @ingroup sys_time
 * Returns the current time in milliseconds,
 * may be the same as sys_jiffies or at least based on it.
 * Don't care for wraparound, this is only used for time diffs.
 * Not implementing this function means you cannot use some modules (e.g. TCP
 * timestamps, internal timeouts for NO_SYS==1).
 */
uint32_t sys_now(void)
{
   static uint32_t LastTimerNow;
   static uint32_t UptimeMillsecs;
   uint32_t TimerNow;

// timer_now is millisecionds, but it's based on the CPU clock so it wraps
// pretty quickly (14 minutes @ 50 Mhz) so use it to update a local up time

   TimerNow = (uint32_t) timer_now();
   UptimeMillsecs += TimerNow - LastTimerNow;
   LastTimerNow = TimerNow;

   return UptimeMillsecs;
}


unsigned int lwip_port_rand(void)
{
  return (unsigned int) rand();
}

err_t pano_netif_init(struct netif *netif)
{
   VLOG("%s: called\n",__FUNCTION__);

   netif->linkoutput = pano_netif_output;
   netif->output     = etharp_output;
   netif->mtu        = 1500;
   netif->flags      = NETIF_FLAG_BROADCAST | NETIF_FLAG_ETHARP | NETIF_FLAG_ETHERNET | NETIF_FLAG_IGMP | NETIF_FLAG_MLD6;
   MIB2_INIT_NETIF(netif, snmp_ifType_ethernet_csmacd, 100000000);

   memcpy(netif->hwaddr,gOurMac,ETH_HWADDR_LEN);
   netif->hwaddr_len = ETH_HWADDR_LEN;

// Program the MAC's station address in canonical order: for
// 00:1c:02:70:1d:5d, ETH_MAC0 = 0x02701d5d and ETH_MAC1 = 0x001c.
// Done here, before the interface is up, since the MAC must not change
// while traffic is flowing.
   ETH_MAC0 = ((uint32_t) gOurMac[2] << 24) | (gOurMac[3] << 16) |
              (gOurMac[4] << 8) | gOurMac[5];
   ETH_MAC1 = (gOurMac[0] << 8) | gOurMac[1];
   LOG("ETH_MAC0: 0x%x ETH_MAC1: 0x%x\n",ETH_MAC0,ETH_MAC1);

   return ERR_OK;
}


void init_default_netif()
{
   err_t Err;

   do {
      if(netif_add(&gNetif,IP4_ADDR_ANY,IP4_ADDR_ANY,IP4_ADDR_ANY,NULL,pano_netif_init,netif_input) == NULL) {
         ELOG("netif_add failed\n");
         break;
      }
      gNetif.name[0] = 'e';
      gNetif.name[1] = 't';
      gNetif.hostname = "pano_ldr";
      netif_set_default(&gNetif);
      netif_set_up(&gNetif);
      if((Err = dhcp_start(&gNetif)) != ERR_OK) {
         ELOG("dhcp_start failed: %d\n",Err);
         break;
      }
   } while(false);
}

/**
 * This function should do the actual transmission of the packet. The packet is
 * contained in the pbuf that is passed to the function. This pbuf
 * might be chained.
 *
 * @param netif the lwip network interface structure for this ethernetif
 * @param p the MAC packet to send (e.g. IP packet including MAC addresses and type)
 * @return ERR_OK if the packet could be sent
 *         an err_t value if the packet couldn't be sent
 *
 * @note Returning ERR_MEM here if a DMA queue of your MAC is full can lead to
 *       strange results. You might consider waiting for space in the DMA queue
 *       to become available since the stack doesn't retry to send a packet
 *       dropped because of memory failure (except for the TCP timers).
 */
err_t pano_netif_output(struct netif *netif, struct pbuf *p)
{
   uint8_t *cp = (uint8_t *) p->payload;
   u16_t TxLen = p->tot_len;
   u16_t ThisBufLen = p->len;
   struct pbuf *pNext = p->next;
   int i;

#ifdef LOG_RAW_ETH
   VLOG("called tot_len: %d, len: %d: \n",p->tot_len,p->len);
   VLOG_HEX(p->payload,p->len);
#endif

   ETH_TX = (uint8_t) ((TxLen >> 8) & 0xff);
   ETH_TX = (uint8_t) (TxLen & 0xff);
   for(i = 0; i < TxLen; i++) {
      if(ThisBufLen == 0) {
         p = p->next;
         if(p == NULL) {
            ELOG("Error - Ran out of buffers before data\n");
            break;
         }
         ThisBufLen = p->len;
         LOG("Next buf in chain tot_len: %d, len: %d: \n",p->tot_len,p->len);
         LOG_HEX(p->payload,p->len);
         cp = (uint8_t *) p->payload;
      }
      ETH_TX = *cp++;
      ThisBufLen--;
   }

   return ERR_OK;
}

void pano_netif_poll()
{
   struct pbuf *p = NULL;
   struct pbuf *q;
   u16_t len;
   ssize_t readlen;
   uint16_t Count;
   uint8_t *cp;
   int i;

   if(!(ETH_STATUS & ETH_STATUS_RXEMPTY)) do {
      Count = ETH_RX() << 8;
      Count += ETH_RX();
      if(Count == 0 || Count > MAX_ETH_FRAME_LEN) {
         ELOG("Invalid rx frame length %d\n",Count);
         ClearRxFifo();
         break;
      }
      len = (u16_t)Count;
      MIB2_STATS_NETIF_ADD(&gNetif,ifinoctets,len);

      /* We allocate a pbuf chain of pbufs from the pool. */
      p = pbuf_alloc(PBUF_RAW,len,PBUF_POOL);
      if(p != NULL) {
      // A frame longer than PBUF_POOL_BUFSIZE is spread over several pbufs
         for(q = p; q != NULL; q = q->next) {
            cp = (uint8_t *) q->payload;
            for(i = 0; i < q->len; i++) {
               *cp++ = ETH_RX();
            }
         }

#ifdef LOG_RAW_ETH
         LOG_R("Rx #%d: Read %d (0x%x) bytes from Rx Fifo:\n",gRxCount,Count,Count);
         LOG_HEX(p->payload,p->len);
#endif
         if(gNetif.input(p,&gNetif) != ERR_OK) {
           LWIP_DEBUGF(NETIF_DEBUG,("%s: netif input error\n",__FUNCTION__));
           pbuf_free(p);
         }
      }
      else {
         /* drop packet(); */
         MIB2_STATS_NETIF_INC(gNetif,ifindiscards);
         LWIP_DEBUGF(NETIF_DEBUG,("%s: could not allocate pbuf\n",__FUNCTION__));
         for(i = 0; i < Count; i++) {
            (void) ETH_RX();
         }
      }
   } while(false);
   /* Cyclic lwIP timers check */
   sys_check_timeouts();

}

void TcpInit()
{
   err_t err;
   if((gTCP_pcb = tcp_new_ip_type(IPADDR_TYPE_ANY)) != NULL) {

     if((err = tcp_bind(gTCP_pcb,IP_ANY_TYPE,23)) == ERR_OK) {
       gTCP_pcb = tcp_listen_with_backlog(gTCP_pcb,1);
       tcp_accept(gTCP_pcb,TcpAccept);
     }
     else {
        ELOG("tcp_bind failed: %d\n",err);
     }
   }
   else {
     ELOG("tcp_new_ip_type failed\n");
   }
}

err_t TcpAccept(void *arg, struct tcp_pcb *newpcb, err_t err)
{
   err_t ret_err = ERR_VAL;
   err_t Err;
   struct tcpecho_raw_state *es;

   VLOG("Called, err: %d, newpcb: %p\n",err,newpcb);
   if(err == ERR_OK && newpcb != NULL) {
      if(gTcpCon != NULL) {
      // The new connection replaces the old one, its client may be long gone
         ELOG("gTcpCon not NULL\n");
         tcp_abort(gTcpCon);
         gTcpCon = NULL;
      }
      gTcpCon = newpcb;
      tcp_arg(newpcb,newpcb);
      tcp_recv(newpcb,TcpRecv);
      tcp_err(newpcb,TcpError);
      tcp_poll(newpcb,TcpPoll,0);
      tcp_sent(newpcb,TcpSent);
   // Reset everything for a new connection
      gNetPrint.BytesSent = gNetPrint.Len = gNetPrint.BytesQueued = 0;
      gInputReady = false;
      gSendWelcome = true;
      gRxCount = 0;
      if(gTftp.ServerIP.addr == 0) {
      // Assume tftp server is on the same host as the incoming telnet connection
         gTftp.ServerIP = newpcb->remote_ip;
      }
      ret_err = ERR_OK;
   }

   return ret_err;
}

err_t TcpRecv(void *arg, struct tcp_pcb *tpcb, struct pbuf *p, err_t err)
{
   uint8_t *cp;
   int i;

   VLOG("called err: %d, p: %p\n",err,p);
   if(p != NULL) {
      VLOG("called err: %d, pbuf->tot_len: %d, pbuf->len: %d: \n",err,
           p->tot_len,p->len);
      VLOG_HEX(p->payload,p->len);
      cp = (uint8_t *) p->payload;
      for(i = 0; i < p->len; i++) {
         if(gInputReady) {
         // The last hasn't been processed yet
            break;
         }
         if(*cp == 0xff) {
         // Skip telnet command
            if(cp[1] == 0xec) {
            // RFC 1184 EOF: dissconnect
               ExitCmd(NULL);
            }
            else {
               cp += 3;
               i += 2;
               if(i + 1 > p->len) {
                  ELOG("Internal error\n");
               }
            }
         }
         else {
            if(*cp == '\b' || *cp == 127) {
            // back space or delete
               if(gRxCount > 0) {
                  gRxCount--;
                  EchoPuts("\b \b"); // Send back space, space, back space
               }
               else {
                  EchoPuts("\a"); // beep
               }
            }
            else if(*cp == '\r') {
               gInputReady = true;
               gHaveCommand = true;
               gRxBuf[gRxCount] = 0;
            }
            else {
               gRxBuf[gRxCount] = *cp++;
            }

            if(gRxCount < sizeof(gRxBuf) - 1) {
               gRxCount++;
            }
         }
      }
      tcp_recved(tpcb, p->len);
      pbuf_free(p);

      VLOG("tcp_sndbuf: %d\n",tcp_sndbuf(tpcb));
   }
   else {
      LOG("connection closed\n");
      return CloseCon(tpcb);
   }
   return ERR_OK;
}

// Echo from a lwIP callback: NetPuts() polls the network when the buffer is
// full, which would reenter lwIP. Drop the echo instead.
void EchoPuts(char *String)
{
   if(gNetPrint.Len + strlen(String) <= sizeof(gNetPrint.PrintBuf)) {
      NetPuts(String);
   }
}

// Close a connection and make sure lwIP doesn't call us for it any more.
// The return value is what a tcp_recv callback must return.
err_t CloseCon(struct tcp_pcb *tpcb)
{
   if(tpcb == NULL) {
   // Already closed or reset by the client
      return ERR_OK;
   }
   if(gTcpCon == tpcb) {
      gTcpCon = NULL;
   }
   tcp_arg(tpcb,NULL);
   tcp_recv(tpcb,NULL);
   tcp_sent(tpcb,NULL);
   tcp_err(tpcb,NULL);
   tcp_poll(tpcb,NULL,0);
   if(tcp_close(tpcb) != ERR_OK) {
   // No memory for the FIN, free the pcb with a RST instead
      tcp_abort(tpcb);
      return ERR_ABRT;
   }
   return ERR_OK;
}

void TcpError(void *arg, err_t err)
{
   ELOG("Called, err: %d\n",err);
// lwIP has already freed the pcb
   if(gTcpCon == arg) {
      gTcpCon = NULL;
   }
}

err_t TcpPoll(void *arg, struct tcp_pcb *tpcb)
{
   err_t Err;

   VLOG("tpcb: %p\n",tpcb);
   NetPrintFillPcb(tpcb);
   return ERR_OK;
}

err_t TcpSent(void *arg, struct tcp_pcb *tpcb, u16_t len)
{
   err_t Err;
   NetPrintInternal_t *p = &gNetPrint;

   VLOG("len %d",len);

   gNetPrint.BytesSent += len;
   if(p->BytesSent == p->Len) {
      p->BytesSent = p->Len = p->BytesQueued = 0;
      VLOG_R(" done");
   }
   else {
   // Send some more
      NetPrintFillPcb(tpcb);
   }
   VLOG_R("\n");
   return ERR_OK;
}

int NetPrintf(const char *Format, ...)
{
   NetPrintInternal_t *p = &gNetPrint;
   va_list Args;

   NetWaitBufEmpty();
   va_start(Args,Format);

   p->Len = vsnprintf(p->PrintBuf,sizeof(p->PrintBuf),Format,Args);
   VLOG("Sending:\n---\n%s\n",p->PrintBuf);
   VLOG_R("\n---\n");
   NetPrintFillPcb(gTcpCon);
}

void NetPuts(char *String)
{
   NetPrintInternal_t *p = &gNetPrint;
   char *cp = &p->PrintBuf[p->Len];

   while(gTcpCon != NULL && *String) {
      if(p->Len >= sizeof(p->PrintBuf)) {
      // Flush buffer
         NetPrintFillPcb(gTcpCon);
         NetWaitBufEmpty();
         cp = p->PrintBuf;
      }
      *cp++ = *String++;
      p->Len++;
   }
}

void NetWaitBufEmptyInternal(const char *funct,int Line)
{
   NetPrintInternal_t *p = &gNetPrint;
   if(gTcpCon != NULL && p->Len != p->BytesSent) {
      // LOG_R("%s#%d: Waiting Len %d, BytesSent %d\n",funct,Line,p->Len,p->BytesSent);
      while(gTcpCon != NULL && p->Len != p->BytesSent) {
      // Can't while until the previous buffer has been sent.
         pano_netif_poll();
      }
      VLOG("Finished waiting\n");
   }
}

int NetDumpHex(void *Data,int Len,bool bWithAdr,int Adr)
{
   NetPrintInternal_t *p = &gNetPrint;
   int i;
   char Hex[9];
   unsigned char *cp = Data;

   if(Len == 0) {
   // Dump complete
      if(p->BytesOnLine > 0) {
         NetPuts("\n");
      }
      p->BytesOnLine = 0;
      NetPrintFillPcb(gTcpCon);
   }
   else {
      for(i = 0; i < Len; i++) {
         if(p->BytesOnLine == 0) {
            if(bWithAdr) {
               sprintf(Hex,"%08x",i + Adr);
               NetPuts(Hex);
               NetPuts("  ");
            }
         }
         else {
            NetPuts(" ");
         }

         sprintf(Hex,"%02x",*cp++);
         NetPuts(Hex);

         if(++p->BytesOnLine == 16) {
            NetPuts("\n");
            p->BytesOnLine = 0;
         }
      }
   }
}


int NetPrintFillPcb(struct tcp_pcb *tpcb)
{
   err_t Err;
   NetPrintInternal_t *p = &gNetPrint;
   int Byte2Write;
   int CanSend = tcp_sndbuf(tpcb);

   if(gTcpCon != NULL && (Byte2Write = p->Len - p->BytesQueued) > 0) {
   // Have data to send
      if(Byte2Write > CanSend) {
         LOG("Reduced Byte2Write from %d to %d\n",Byte2Write,CanSend);
         Byte2Write = CanSend;
      }

      VLOG("Calling tcp_write BytesSent %d, Byte2Write %d\n",
           p->BytesSent,Byte2Write);
      Err = tcp_write(tpcb,&p->PrintBuf[p->BytesSent],Byte2Write,
                      TCP_WRITE_FLAG_COPY);
      if(Err != ERR_OK) {
         ELOG("tcp_write failed - %d\n",Err);
      }
      else {
         p->BytesQueued += Byte2Write;
         if((Err = tcp_output(tpcb)) != ERR_OK) {
            ELOG("tcp_output failed - %d\n",Err);
         }
      }
   }
   return 0;
}

void SendPrompt()
{
   NetPrintf("ldr> ");
}

/* 
   Ethernet link down: flashing red
   Ethernet link up, no IP address: flashing blue
   IP address assigned: flashing green
   User connected: solid green
*/
void UpdateLEDs()
{
   static t_time LastUpdate;
   t_time Now = timer_now();
   static uint32_t Led = GPIO_LED_BITS;

   if((Now - LastUpdate) > LED_BLINK_RATE) {
      LastUpdate = Now;
      if(gTcpCon != NULL) {
      // User connected: solid green
         REG_WR(GPIO_BASE + GPIO_OUTPUT_CLR,Led);
         Led = GPIO_BIT_GREEN_LED;
      }
      else if(Led != 0) {
      // Turn off last LED
         REG_WR(GPIO_BASE + GPIO_OUTPUT_CLR,Led);
         Led = 0;
      }
      else if(!(gEthStatus & ETH_STATUS_LINK_UP)) {
      // Ethernet link down, flashing red
         Led = GPIO_BIT_RED_LED;
      }
      else if(!dhcp_supplied_address(&gNetif)) {
      // Ethernet link up, no IP address: flashing blue
         Led = GPIO_BIT_BLUE_LED;
      }
      else {
         Led = GPIO_BIT_GREEN_LED;
      }

      if(Led != 0) {
      // Turn on LED
         REG_WR(GPIO_BASE + GPIO_OUTPUT_SET,Led);
      }
   }
}

int DumpCmd(char *CmdLine)
{
   int Ret = RESULT_BAD_ARG;
   uint32_t Adr;
   uint32_t Len;
   uint32_t Bytes2Read;
   uint32_t BytesRead = 0;
   char *cp = CmdLine;
   
   do {
      if((Ret = GetAdrAndLen(&cp,&Adr,&Len)) != RESULT_OK) {
         break;
      }
      while(gTcpCon != NULL && BytesRead < Len) {
         Bytes2Read = Len;
         if(Bytes2Read > sizeof(gTemp)) {
            Bytes2Read = sizeof(gTemp);
         }
         spi_read(Adr,gTemp,Bytes2Read);
         NetDumpHex(gTemp,Bytes2Read,true,Adr);
         Adr += Bytes2Read;
         BytesRead += Bytes2Read;
      }
   } while(false);
   NetDumpHex(NULL,0,false,0);
   return Ret;
}

int EraseCmd(char *CmdLine)
{
   int Ret;
   uint32_t Adr;
   uint32_t EndAdr;
   uint32_t Len;
   uint32_t BytesErased;
   char *cp = CmdLine;
   
   do {
      if((Ret = GetAdrAndLen(&cp,&Adr,NULL)) != RESULT_OK) {
         break;
      }
      if((Ret = GetAdrAndLen(&cp,&EndAdr,NULL)) != RESULT_OK) {
         break;
      }

      Len = EndAdr - Adr + 1;
      if((Adr % gEraseSize) != 0) {
         Ret = RESULT_ERR;
         NetPrintf("Error - address not at erase boundary\n");
         break;
      }
      if((Len % gEraseSize) != 0) {
         Ret = RESULT_ERR;
         NetPrintf("Error - length not a multiple of the erase size\n");
         break;
      }
      LOG("Calling spi_erase Adr 0x%x Len 0x%x\n",Adr,Len);
      while(Adr < EndAdr) {
         spi_erase(Adr,gEraseSize);
         NetPrintf(".");
         Adr += gEraseSize;
      }
      NetPrintf("\nErased %dK\n",Len / 1024);
   } while(false);

   return Ret;
}

// <filename> <flash adr>
int FlashCmd(char *CmdLine)
{
   int Ret = RESULT_BAD_ARG;  // Assume the worse
   err_t Err;
   char *cp = CmdLine;
   tftp_ldr_internal *p = &gTftp;

   do {
      if((Ret = GetTftpTransferVals(&cp,TFTP_TYPE_FLASH)) != RESULT_OK) {
         break;
      }
      if((Err = ldr_tftp_init(p)) != ERR_OK) {
         NetPrintf("tftp transfer failed %d\n",Err);
         Ret = RESULT_ERR;
         break;
      }

      Ret = TftpTranserWait(p);
      if(Ret == RESULT_OK) {
         NetPrintf("\nFlashed %d bytes\n",p->BytesTransfered);
      }
   } while(false);

   return Ret;
}

// <filename> <flash adr> <length>
int SaveCmd(char *CmdLine)
{
   int Ret = RESULT_BAD_ARG;  // Assume the worse
   err_t Err;
   char *cp = CmdLine;
   tftp_ldr_internal *p = &gTftp;

   do {
      if((Ret = GetTftpTransferVals(&cp,TFTP_TYPE_SAVE)) != RESULT_OK) {
         break;
      }
      if((Err = ldr_tftp_init(p)) != ERR_OK) {
         NetPrintf("tftp transfer failed %d\n",Err);
         Ret = RESULT_ERR;
         break;
      }

      Ret = TftpTranserWait(p);
      if(Ret == RESULT_OK) {
         NetPrintf("\nSaved %d bytes\n",p->BytesTransfered);
      }
   } while(false);

   return Ret;
}

int VerifyCmd(char *CmdLine)
{
   int Ret;
   err_t Err;
   tftp_ldr_internal *p = &gTftp;

   do {
      if((Ret = GetTftpTransferVals(&CmdLine,TFTP_TYPE_COMPARE)) != RESULT_OK) {
         break;
      }
      if((Err = ldr_tftp_init(p))!= ERR_OK) {
         NetPrintf("tftp transfer failed %d:%d\n",Err,gTftp.Error);
      }
      Ret = TftpTranserWait(p);
      if(Ret == RESULT_OK) {
         NetPrintf("%d bytes verified\n",p->BytesTransfered);
      }
   } while(false);

   return Ret;
}


int TftpCmd(char *CmdLine)
{
   int Ret = RESULT_OK;
   ip_addr_t ServerIP;

   if(!*CmdLine) {
      if(gTftp.ServerIP.addr != 0) {
      // Address set, display it
         NetPrintf("%s\n",ip4addr_ntoa(&gTftp.ServerIP));
      }
      else {
      // display usage
         Ret = RESULT_USAGE;
      }
   }
   else if(!ipaddr_aton(CmdLine,&ServerIP)) {
      Ret = RESULT_BAD_ARG;
   }
   else {
      AddBoardInfo(TAG_TFTP_SRV,sizeof(ServerIP),&ServerIP);
   }

   return Ret;
}

int MapCmd(char *CmdLine)
{
   uint32_t Adr = 0;
   uint32_t LastAdr = 0;
   int Ret = RESULT_OK;
   char *pEmpty;
   bool bWasEmpty;
   bool bEmpty;
   bool bPrintStart = true;
   
   do {
      if(gFlashInfo == NULL) {
         Ret = RESULT_INTERNAL_ERR;
         break;
      }

      spi_read(Adr,gTemp,gPageSize);
      bEmpty = CheckEmpty(Adr);
      bWasEmpty = bEmpty;

      NetPrintf("%s: %d MB, %d KB sectors\n",
                gFlashInfo->Desc,
                gFlashSize /(1024 * 1024),
                gEraseSize / 1024);

      while(Adr < gFlashSize) {
         if(bPrintStart) {
            bPrintStart = false;
            NetPrintf("0x%06x -> ",Adr);
            NetWaitBufEmpty();
         }
         Adr += gEraseSize;
         bEmpty = CheckEmpty(Adr);
         if(bWasEmpty == bEmpty && Adr == gFlashSize) {
         // force display if entire flash is erased or in use
            bEmpty = !bEmpty;
         }
         if(bWasEmpty != bEmpty) {
         // End of region
            bWasEmpty = bEmpty;
            bPrintStart = true;
            NetPrintf("0x%06x %4d K %sempty\n",Adr-1,(Adr - LastAdr) / 1024,
                      !bWasEmpty ? "" : "not ");
            LastAdr = Adr;
         }
      }
   } while(false);
   return Ret;
}

void ReBoot(uint32_t SpiAdr)
{
   ALOG_R("Rebooting @0x%x\n",SpiAdr);
   if(gbIsDZ22) {
      SetPwrStatus(PWR_STATUS_REBOOT);
   }

   REG_WR(GPIO_BASE + BOOT_SPI_ADR,SpiAdr);
   REG_WR(GPIO_BASE + REBOOT_ADR,1);
   timer_sleep_us(100);
   REG_WR(GPIO_BASE + REBOOT_ADR,0);
   ALOG_R("Reboot failed\n");
}

int GetOnOff(char *CmdLine,bool *pOnOff)
{
   int Ret = RESULT_OK;

   *pOnOff = false;
   if(strcasecmp(CmdLine,"on") == 0) {
      *pOnOff = true;
   }
   else if(strcasecmp(CmdLine,"off") != 0) {
      Ret = RESULT_BAD_ARG;
   }

   return Ret;
}

int AutoBootCmd(char *CmdLine)
{
   int Ret = RESULT_BAD_ARG;  // assume the worse
   int AutoBoot = 0;
   bool On;
   char *cp;

   do {
      if(!*CmdLine) {
         Ret = RESULT_OK;
         break;
      }
      if(strcasecmp(CmdLine,DelayedStr) == 0) {
         AutoBoot = AUTOBOOT_DELAYED;
      }
      else if(GetOnOff(CmdLine,(bool *) &AutoBoot)) {
         break;
      }
      Ret = RESULT_OK;
      AddBoardInfo(TAG_AUTO_BOOT,sizeof(int),&AutoBoot);
   } while(false);

   if(Ret == RESULT_OK) {
      NetPrintf("Autoboot %s\n",Mode[gAutoBoot]);
   }

   return Ret;
}

int AutoEraseCmd(char *CmdLine)
{
   int Ret = RESULT_BAD_ARG;  // assume the worse
   bool On = false;

   do {
      if(!*CmdLine) {
         Ret = RESULT_OK;
         break;
      }

      if(GetOnOff(CmdLine,&On)) {
         break;
      }
      Ret = RESULT_OK;
      gTftp.bAutoErase = On;
   } while(false);

   if(Ret == RESULT_OK) {
      NetPrintf("AutoErase o%s\n",gTftp.bAutoErase ? "n":"ff");
   }

   return Ret;
}

int BootAdrCmd(char *CmdLine)
{
   int Ret = RESULT_OK;
   int On;
   uint32_t AutoBootAdr;

   if(*CmdLine) {
      if(ConvertValue(&CmdLine,&AutoBootAdr)) {
         Ret = RESULT_BAD_ARG;
      }
      else {
         AddBoardInfo(TAG_AUTO_BOOT_ADR,sizeof(AutoBootAdr),&AutoBootAdr);
      }
   }
      
   if(Ret == RESULT_OK) {
      NetPrintf("Bootadr 0x%x\n",gAutoBootAdr);
   }
   return Ret;
}

// Display the board ID, chip ID and serial number from the pano_ldr data
// block and the MAC address the Ethernet MAC is programmed with
int InfoCmd(char *CmdLine)
{
   const char *Board;
   uint32_t Mac0 = ETH_MAC0;
   uint32_t Mac1 = ETH_MAC1;

   ParseDataBlock();

   NetPrintf(" Autoboot: %s\n",Mode[gAutoBoot]);
   NetPrintf("AutoErase: o%s\n",gTftp.bAutoErase ? "n":"ff");
   NetPrintf("  Bootadr: 0x%x\n",gAutoBootAdr);
   if(gbHaveLdrBoardId) {
      switch(gLdrBoardId) {
         case BOARD_ID_G1:
            Board = "G1"; 
            break;
         case BOARD_ID_G1_PLUS:
            Board = "G1+";
            break;
         case BOARD_ID_G2_B:
            Board = "G2 Rev B";
            break;
         case BOARD_ID_G2_C:
            Board = "G2 Rev C";
            break;
         case BOARD_ID_DZ22_2:
            Board = "DZ22-2";
            break;
         default:
            Board = "unknown";
            break;
      }
      NetPrintf("  BoardID: 0x%08x (%s)\n",gLdrBoardId,Board);
   }

   if(gbHaveLdrChipId) {
      NetPrintf("  Chip ID: 0x%08x",gLdrChipId);
   }

   NetPrintf("      MAC: %02x:%02x:%02x:%02x:%02x:%02x\n",
             (Mac1 >> 8) & 0xff,Mac1 & 0xff,
             Mac0 >> 24,(Mac0 >> 16) & 0xff,(Mac0 >> 8) & 0xff,Mac0 & 0xff);

   if(gbHaveLdrSn) {
      NetPrintf("   Serial: %s\n",gLdrSn);
   }

   return RESULT_OK;
}

int ExitCmd(char *CmdLine)
{
   NetWaitBufEmpty();
   CloseCon(gTcpCon);

   return RESULT_OK;
}

int RebootCmd(char *CmdLine)
{
   int Ret;
   uint32_t Adr;
   char *cp = CmdLine;
   
   if((Ret = GetAdrAndLen(&cp,&Adr,NULL)) == RESULT_OK) {
      NetPrintf("Booting bitstream @ 0x%x\n",Adr);
      NetWaitBufEmpty();
      CloseCon(gTcpCon);
      ReBoot(Adr);
   }

   return Ret;
}


int GetAdrAndLen(char **pCmdline,uint32_t *pAdr,uint32_t *pLen)
{
   int Ret = RESULT_BAD_ARG;

   do {
      if(gFlashInfo == NULL) {
         Ret = RESULT_INTERNAL_ERR;
         break;
      }

      if(ConvertValue(pCmdline,pAdr)) {
         break;
      }
      if(*pAdr > gFlashSize) {
         NetPrintf("Error 0x%x is past end of flash (0x%x).\n",*pAdr,gFlashSize);
         break;
      }

      if(pLen == NULL) {
      // Len not requested
         Ret = RESULT_OK;
         break;
      }

      if(ConvertValue(pCmdline,pLen)) {
         break;
      }

      if((*pAdr + *pLen) > gFlashSize) {
         *pLen = gFlashSize - *pAdr;
         NetPrintf("Note: Length reduced to 0x%x to stay within flash\n",*pLen);
      }
      Ret = RESULT_OK;
   } while(false);

   return Ret;
}

// Parse command line: <filename> <flash adr>
// Saving filename and flash adr in gTftp
int GetTftpTransferVals(char **pCmdLine,TransferType_t Type)
{
   int Ret = RESULT_BAD_ARG;
   char *cp = *pCmdLine;
   tftp_ldr_internal *p = &gTftp;

   do {
      if(!*cp) {
      // No arguments given
         Ret = RESULT_USAGE;
         break;
      }

      if(p->ServerIP.addr == 0) {
         NetPrintf("Error - TFTP server address not set\n");
         Ret = RESULT_ERR;
         break;
      }

      cp = Skip2Space(cp);
      *cp++ = 0;

      if(strlen(*pCmdLine) > MAX_FILENAME_LEN) {
         NetPrintf("Filename too long, max %d characters\n",MAX_FILENAME_LEN);
         Ret = RESULT_ERR;
         break;
      }
      strcpy(p->Filename,*pCmdLine);
      if(Ret = GetAdrAndLen(&cp,&gTftp.FlashAdr,NULL)) {
         break;
      }

      if(Type == TFTP_TYPE_SAVE) {
         if(ConvertValue(&cp,&gTftp.SendLen)) {
            break;
         }
      }
      p->MaxBytes = sizeof(gTemp);
      p->Ram = gTemp;
      p->TransferType = Type;
      Ret = RESULT_OK;
   } while(false);

   return Ret;
}

bool CheckEmpty(uint32_t Adr)
{
   bool Ret = true;
   int Pages2Check = gEraseSize / gPageSize;
   char *pEmpty = &gTemp[gPageSize];
   int i;

// NB: all known flash chips used on the Pano have a page size of 256 bytes
// so two copies should fit in gTemp
   memset(pEmpty,0xff,gPageSize);

   for(i = 0; i < Pages2Check; i++) {
      memset(gTemp,0xaa,gPageSize);
      spi_read(Adr,gTemp,gPageSize);
      if(memcmp(gTemp,pEmpty,gPageSize) != 0) {
      // not empty
         Ret = false;
         break;
      }
      Adr += gPageSize;
   }

   return Ret;
}

int TftpTranserWait(tftp_ldr_internal *p)
{
   int Ret = RESULT_OK;
   int BytesOnLine = 0;

   while(p->Error == TFTP_IN_PROGRESS) {
      pano_netif_poll();
      if((p->BytesTransfered - p->LastProgress) > PROGRESS_SIZE) {
         p->LastProgress += PROGRESS_SIZE;
         if(BytesOnLine++ > 64) {
            BytesOnLine = 0;
            NetPrintf("\n");
         }
         NetPrintf(".");
      }
   }
   if(BytesOnLine > 0) {
      BytesOnLine = 0;
      NetPrintf("\n");
   }
   tftp_cleanup();
   if(p->ErrMsg[0]) {
      NetPrintf("%s\n",p->ErrMsg);
      Ret = RESULT_ERR;
   }
   else if(p->Error == TFTP_ERR_COMPARE_FAIL) {
      NetPrintf("Compare failed @ 0x%0lx\n",p->FlashAdr + p->BytesTransfered);
   }
   else if(p->Error != TFTP_OK) {
      NetPrintf("Failed %d\n",p->Error);
      Ret = RESULT_ERR;
   }

   return Ret;
}

// read Pano data block into gTemp, return flash adr of first free word
uint32_t ParseDataBlock()
{
   uint32_t *pU32 = (uint32_t *) gTemp;
   uint32_t Tag;
   uint32_t ValueLen;
   void *pValue;
   const FlashInfo_t *p = spi_get_flashinfo();
   uint32_t Ret = 0;

   gbHaveLdrBoardId = false;
   gbHaveLdrChipId = false;
   gbHaveLdrSn = false;

   do {
      spi_read(gDataPageAdr,gTemp,sizeof(gTemp));

// <32 bit tag> <32 bit length> <variable length data>...<tag><len><data>...
      while((Tag = *pU32) != 0xffffffff) {
         pU32++;
         ValueLen = *pU32++;
         pValue = pU32;
         LOG("Tag %ld Len %ld\n",Tag,ValueLen);
         if((ValueLen & 0x3) != 0) {
         // round up to prevent unaligned accesses
            ValueLen += 4 - (ValueLen & 0x3);
         }
      // Skip to the next tag
         pU32 = (uint32_t *) (((uint8_t *) pU32) + ValueLen); 

         if(((char *) pU32) - gTemp > sizeof(gTemp) - sizeof(uint32_t)) {
         // Invalid length, ignore block
            pU32 = NULL;
            break;
         }

         switch(Tag) {
            case TAG_AUTO_BOOT:
               gAutoBoot = *((int *) pValue);
               break;

            case TAG_AUTO_BOOT_ADR:
               gAutoBootAdr = *((uint32_t *) pValue);
               break;

            case TAG_TFTP_SRV:
               gTftp.ServerIP.addr = *((uint32_t *) pValue);
               break;

            case TAG_BOARD_ID:
               gLdrBoardId = *((uint32_t *) pValue);
               gbHaveLdrBoardId = true;
               break;

            case TAG_CHIP_ID:
               gLdrChipId = *((uint32_t *) pValue);
               gbHaveLdrChipId = true;
               break;

            case TAG_SN:
               memcpy(gLdrSn,pValue,LDR_SN_LEN);
               gLdrSn[LDR_SN_LEN + 1] = 0;
               gbHaveLdrSn = true;
               break;

            case TAG_MAC:
               memcpy(gOurMac,pValue,ETH_HWADDR_LEN);
               break;

            default:
               break;
         }
      }
   } while(false);

   if(pU32 != NULL) {
      Ret = gDataPageAdr + ((char *) pU32 - gTemp);
   }
   else {
   // Not a valid data block, is it empty?
      if(CheckEmpty(gDataPageAdr)) {
      // block is empty, use it
         Ret = gDataPageAdr;
      }
   }

   return Ret;
}

// Factory data block, see
// https://github.com/tomverbeure/panologic-g2/wiki/Pano-Data-Block
// 8 byte records, all fields big-endian:
//   <16 bit type> <16 bit register> <32 bit value>
// The block starts with the board ID record and ends at a type of 0xffff.
// Register 0x10 holds the upper 2 bytes of the MAC, 0x11 the lower 4, e.g.
// 00:1c:02:70:43:66 is stored as 0x0000001c and 0x02704366.
// Registers 0x04 - 0x07 hold the 16 character ASCII serial number, with the
// bytes of each register reversed ("2711" for "1172").
#define FACTORY_TYPE_CFG_WR      0x1000
#define FACTORY_TYPE_WR          0x4000
#define FACTORY_REG_BRD_ID       0x00
#define FACTORY_REG_CHIP_ID      0x01
#define FACTORY_REG_SN_FIRST     0x04
#define FACTORY_REG_SN_LAST      0x07
#define FACTORY_REG_MAC_UPPER    0x10
#define FACTORY_REG_MAC_LOWER    0x11
#define FACTORY_BLOCK_LEN        256   // 232 bytes are used on a rev B, <= sizeof(gTemp)
#define FACTORY_SN_LEN           16

#define BE16(p) (((uint16_t) (p)[0] << 8) | (p)[1])
#define BE32(p) (((uint32_t) (p)[0] << 24) | ((uint32_t) (p)[1] << 16) | \
                 ((uint32_t) (p)[2] << 8) | (p)[3])

typedef struct {
   uint32_t Adr;                    // flash address of the factory block
   uint32_t BoardId;
   uint32_t ChipId;
   char Sn[FACTORY_SN_LEN + 1];     // NUL terminated
   uint8_t Mac[ETH_HWADDR_LEN];
   bool bHaveBoardId;
   bool bHaveChipId;
   bool bHaveSn;
} FactoryInfo_t;

// A station MAC address must be unicast and not all zero
static bool IsValidMac(const uint8_t *Mac)
{
   return !(Mac[0] & 1) &&
          (Mac[0] | Mac[1] | Mac[2] | Mac[3] | Mac[4] | Mac[5]) != 0;
}

// Check that a factory data block is at Adr and read the board ID, chip ID,
// serial number and MAC address from it. Returns false if there is no
// factory block at Adr, otherwise true with the bHave* flags set for the
// values that were found. Uses gTemp as the read buffer.
static bool ReadFactoryInfo(uint32_t Adr,FactoryInfo_t *pInfo)
{
   uint8_t *Buf = (uint8_t *) gTemp;
   uint8_t *p;
   uint8_t *pSn;
   uint16_t Type;
   uint16_t Register;
   uint32_t Value;
   uint32_t HaveMac = 0;
   int SnRegs = 0;
   uint8_t *Mac = pInfo->Mac;

   memset(pInfo,0,sizeof(*pInfo));
   spi_read(Adr,Buf,FACTORY_BLOCK_LEN);

   for(p = Buf; p < &Buf[FACTORY_BLOCK_LEN]; p += 8) {
      if((Type = BE16(p)) == 0xffff) {
         break;
      }

      Register = BE16(p + 2);
      Value = BE32(p + 4);

// All record types must be FACTORY_TYPE_WR or FACTORY_TYPE_CFG_WR
      switch(Type) {
         case FACTORY_TYPE_WR:
            break;

         case FACTORY_TYPE_CFG_WR:
            switch(Register) {
               case FACTORY_REG_BRD_ID:
                  pInfo->BoardId = Value;
                  pInfo->bHaveBoardId = true;
                  break;

               case FACTORY_REG_CHIP_ID:
                  pInfo->ChipId = Value;
                  pInfo->bHaveChipId = true;
                  break;

               case FACTORY_REG_MAC_UPPER:
                  Mac[0] = (uint8_t) (Value >> 8);
                  Mac[1] = (uint8_t) Value;
                  break;

               case FACTORY_REG_MAC_LOWER:
                  Mac[2] = (uint8_t) (Value >> 24);
                  Mac[3] = (uint8_t) (Value >> 16);
                  Mac[4] = (uint8_t) (Value >> 8);
                  Mac[5] = (uint8_t) Value;
                  break;

               default:
                  if(Register >= FACTORY_REG_SN_FIRST && 
                     Register <= FACTORY_REG_SN_LAST) 
                  {
                  // Undo the byte swap: the record's last byte is the first character
                     pSn = (uint8_t *) &pInfo->Sn[(Register - FACTORY_REG_SN_FIRST) * 4];
                     pSn[0] = p[7];
                     pSn[1] = p[6];
                     pSn[2] = p[5];
                     pSn[3] = p[4];
                     SnRegs |= 1 << (Register - FACTORY_REG_SN_FIRST);
                  }
                  break;
            }
            break;

         default:
            LOG("Got Type 0x%x, aborting\n",Type);
            return false;
      }
   }

   if(!IsValidMac(Mac)) {
   // MUST have MAC address or factory data block is invalid
      LOG("Invalid MAC address\n");
      return false;
   }
   memcpy(gOurMac,Mac,sizeof(gOurMac));
   pInfo->bHaveSn = (SnRegs == 0xf);
   return true;
}

// Read the board information programmed into flash at the factory.
// Set gOurMac from the first of these that has a valid MAC address:
//   1. the factory data block
//   2. TAG_MAC in the pano_ldr data block (ParseDataBlock() must run first)
//   3. the compiled-in default (MAC_ADR)
// If bLdrBlockEmpty is true, the pano_ldr data block has no entries yet:
// copy the board ID, chip ID, serial number and MAC address into it.
void GetFactoryInfo()
{
// The G2 rev B (16 MB flash) keeps it at 0x8c0000. The wiki gives both
// 0x6b0000 and 0x6c0000 for the G2 rev C (8 MB flash), so try both.
   static const uint32_t RevBAdr[] = {0x8c0000};
   static const uint32_t RevCAdr[] = {0x6b0000,0x6c0000};
   const FlashInfo_t *pFlash = spi_get_flashinfo();
   FactoryInfo_t Info;
   uint8_t *Mac = Info.Mac;
   int i;

   if(!ReadFactoryInfo(gFlashSize == REV_B_FLASH_SIZE ? 
                      REV_B_PANO_DATA : REV_C_PANO_DATA,
                      &Info))
   {
      return;
   }
   memcpy(gOurMac,Mac,ETH_HWADDR_LEN);
   ALOG("factory MAC %02x:%02x:%02x:%02x:%02x:%02x @ 0x%lx\n",
        Mac[0],Mac[1],Mac[2],Mac[3],Mac[4],Mac[5],Info.Adr);
   AddBoardInfo(TAG_MAC,sizeof(Info.Mac),Info.Mac);

   if(Info.bHaveBoardId) {
      AddBoardInfo(TAG_BOARD_ID,sizeof(Info.BoardId),&Info.BoardId);
   }
   if(Info.bHaveChipId) {
      AddBoardInfo(TAG_CHIP_ID,sizeof(Info.ChipId),&Info.ChipId);
   }
   if(Info.bHaveSn) {
      AddBoardInfo(TAG_SN,sizeof(Info.Sn),Info.Sn);
   }
}

void AddBoardInfo(Tag_t Tag,size_t Len,void *TagData)
{
   uint32_t *pFirstUnused;
   uint32_t *pU32;
   uint32_t BytesAvailable;
   uint32_t WriteOffset = ParseDataBlock();
   uint32_t BufOffset;
   uint32_t EntryLen = (sizeof(uint32_t) * 2) + Len;

   if(WriteOffset != 0) {
      BufOffset = WriteOffset - (gFlashInfo->FlashSize - gFlashInfo->EraseSize);
      pFirstUnused = pU32 = (uint32_t *) &gTemp[BufOffset];
      BytesAvailable = sizeof(gTemp) - BufOffset;
      if(BytesAvailable >= EntryLen + sizeof(uint32_t)) {
      // The new data fits, write it
         *pU32++ = (uint32_t) Tag;
         *pU32++ = (uint32_t) Len;
         memcpy(pU32,TagData,Len);
         // LOG_HEX(gTemp,WriteOffset + EntryLen);
         LOG("Write %d bytes of data @ 0x%x\n",EntryLen,WriteOffset);
         spi_write(WriteOffset,(uint8_t *)pFirstUnused,EntryLen);
         ParseDataBlock(); // reload with updated data
      }
   }
}

int ButtonPressed()
{
   return (REG_RD(GPIO_BASE + GPIO_INPUT) & GPIO_BIT_PANO_BUTTON) ? 0 : 1;
}

// Check the board ID in the pano_ldr data block. Blocks written by versions
// before v0.04 don't have one, use the first record of the factory block then
bool IsDZ22()
{
   uint8_t Buf[8];

   if(gbHaveLdrBoardId) {
      return gLdrBoardId == BOARD_ID_DZ22_2;
   }
   if(gFlashSize != REV_B_FLASH_SIZE) {
      return false;
   }
   spi_read(REV_B_PANO_DATA,Buf,sizeof(Buf));

   return BE16(Buf) == FACTORY_TYPE_CFG_WR &&
          BE16(Buf + 2) == FACTORY_REG_BRD_ID &&
          BE32(Buf + 4) == BOARD_ID_DZ22_2;
}

// Only call this on a DZ22-2, it enables the PWR_STATUS outputs.
// All 4 bits change in one write so the LCD controller never sees a mix
void SetPwrStatus(uint32_t Value)
{
   uint32_t Temp = REG_RD(GPIO_BASE + GPIO_OUTPUT) & ~GPIO_PWR_STATUS_BITS;

   REG_WR(GPIO_BASE + GPIO_OUTPUT,Temp | (Value << GPIO_PWR_STATUS_SHIFT));
   Temp = REG_RD(GPIO_BASE + GPIO_DIRECTION);
   REG_WR(GPIO_BASE + GPIO_DIRECTION,Temp | GPIO_PWR_STATUS_BITS);
}

// Tell the DZ22-2's LCD controller what we are doing. Only writes the pins
// when the state changes
void UpdatePwrStatus()
{
   static enum { ST_INIT, ST_NO_NET, ST_HAVE_IP, ST_CONNECTED } LastState;
   int State;

   if(!gbIsDZ22) {
      return;
   }

   if(gTcpCon != NULL) {
      State = ST_CONNECTED;
   }
   else if((gEthStatus & ETH_STATUS_LINK_UP) && dhcp_supplied_address(&gNetif)) {
      State = ST_HAVE_IP;
   }
   else {
      State = ST_NO_NET;
   }

   if(State != LastState) {
      LastState = State;
      SetPwrStatus(State == ST_CONNECTED ? PWR_STATUS_CONNECTED :
                   State == ST_HAVE_IP ? PWR_STATUS_HAVE_IP : PWR_STATUS_NO_NET);
   }
}


