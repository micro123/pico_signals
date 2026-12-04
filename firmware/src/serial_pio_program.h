#ifndef SIGNALS_SERIAL_PIO_PROGRAM_H
#define SIGNALS_SERIAL_PIO_PROGRAM_H

#include <stdint.h>

#define SERIAL_PIO_MAX_BYTES 256
#define SERIAL_PIO_PROGRAM_MAX 8
#define SERIAL_PIO_SPI_CYCLES 5
#define SERIAL_PIO_UART_CYCLES 8

/* PIO words are assembled here so native tests exercise the same programs. */
int serial_pio_spi_program(unsigned int mode, unsigned int sm, uint16_t words[8]);
int serial_pio_uart_program(unsigned int bits, char parity, unsigned int stop,
			   unsigned int sm, uint16_t words[8]);
uint32_t serial_pio_uart_word(uint8_t data, unsigned int bits, char parity, unsigned int stop);

#endif
