#ifndef _PANIO_IO_H_
#define _PANIO_IO_H_

#define GPIO_BASE             0x94000000
#define ETH_BASE              0x95000000

#define GPIO_BIT_PANO_BUTTON  0x02
#define GPIO_BIT_RED_LED      0x04
#define GPIO_BIT_GREEN_LED    0x08
#define GPIO_BIT_BLUE_LED     0x10
#define GPIO_BIT_CODEC_SDA    0x20
#define GPIO_BIT_CODEC_SCL    0x40

// DZ22-2 only: 4 bit status code to the LCD controller
#define GPIO_PWR_STATUS_SHIFT 8
#define GPIO_PWR_STATUS_MASK  0xf
#define GPIO_PWR_STATUS_BITS  (GPIO_PWR_STATUS_MASK << GPIO_PWR_STATUS_SHIFT)

#define GPIO_LED_BITS         (GPIO_BIT_RED_LED  | \
                              GPIO_BIT_GREEN_LED | \
                              GPIO_BIT_BLUE_LED)


#endif   // _PANIO_IO_H_

