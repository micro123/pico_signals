#ifndef SIGNALS_SERIAL_PIO_H
#define SIGNALS_SERIAL_PIO_H

#include <stddef.h>
#include <stdint.h>

int serial_pio_uart_config(uint32_t baud, unsigned int bits, char parity, unsigned int stop);
int serial_pio_spi_config(uint32_t hz, unsigned int mode);
int serial_pio_transfer(const uint8_t *tx, uint8_t *rx, size_t size);
int serial_pio_release(void);
int serial_pio_sm(void);
int serial_pio_tx_dma(void);
int serial_pio_rx_dma(void);

#endif
