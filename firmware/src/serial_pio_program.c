#include <errno.h>

#include "serial_pio_program.h"

int serial_pio_spi_program(unsigned int mode, unsigned int sm, uint16_t words[8])
{
	if (mode > 3 || sm > 3) {
		return -EINVAL;
	}
	unsigned int idle = (mode >> 1) << 12;
	unsigned int active = idle ^ 0x1000;
	unsigned int change = mode & 1 ? active : idle;
	unsigned int sample = mode & 1 ? idle : active;

	words[0] = 0x80a0 | idle;   /* pull block, before asserting CS */
	words[1] = 0xe100 | idle;   /* set pins, 0 [1]: CS low */
	words[2] = 0x6101 | change; /* out pins, 1 [1]: MOSI */
	words[3] = 0x4101 | sample; /* in pins, 1 [1]: MISO */
	words[4] = 0x0042 | sample; /* jmp x--, 2 */
	words[5] = 0xa142 | idle;   /* nop [1]: final trailing edge and CS hold */
	words[6] = 0xe101 | idle;   /* set pins, 1 [1]: CS high */
	words[7] = 0xc020 | sm | idle; /* irq wait: completed on the wire */
	return 8;
}

int serial_pio_uart_program(unsigned int bits, char parity, unsigned int stop,
			   unsigned int sm, uint16_t words[8])
{
	if ((bits != 7 && bits != 8) || (parity != 'N' && parity != 'E' && parity != 'O') ||
	    stop < 1 || stop > 2 || sm > 3) {
		return -EINVAL;
	}
	unsigned int total = 1 + bits + (parity != 'N') + stop;

	words[0] = 0x80a0;         /* pull block: packed start/data/parity/stop */
	words[1] = 0xe020 | (total - 1); /* set x, total bits - 1 */
	words[2] = 0x6601;         /* out pins, 1 [6] */
	words[3] = 0x0042;         /* jmp x--, 2: eight cycles per bit */
	words[4] = 0x0080;         /* jmp y--, 0: frame byte counter */
	words[5] = 0xc020 | sm;    /* irq wait, after last full stop bit */
	return 6;
}

uint32_t serial_pio_uart_word(uint8_t data, unsigned int bits, char parity, unsigned int stop)
{
	uint32_t value = data & ((1U << bits) - 1U);
	unsigned int ones = 0;

	for (unsigned int bit = 0; bit < bits; bit++) {
		ones += (value >> bit) & 1U;
	}
	value <<= 1; /* Bit zero is START. */
	unsigned int index = bits + 1;

	if (parity != 'N') {
		value |= ((ones & 1U) ^ (parity == 'O')) << index++;
	}
	value |= ((1U << stop) - 1U) << index;
	return value;
}
