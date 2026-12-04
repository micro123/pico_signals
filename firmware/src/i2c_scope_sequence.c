#include <errno.h>

#include "i2c_scope_sequence.h"

/* SET operates on GP0..GP2. SDA/SCL output latches always remain zero;
 * only their direction bits change. GP2 is a push-pull marker.
 */
#define SET_PINS(value) (0xe000U | (value))
#define SET_DIRS(value) (0xe080U | (value))
#define WAIT_SCL_HIGH 0x2081U
#define SAMPLE_SDA 0x4001U
#define CLEAR_ISR 0xa0c3U
#define PUSH_RESULT 0x8020U

static void emit(uint32_t *words, unsigned int *size, uint16_t instruction, uint32_t cycles)
{
	words[(*size)++] = instruction | ((cycles - I2C_SCOPE_COMMAND_CYCLES) << 16);
}

int i2c_scope_build(uint8_t address, uint32_t hz, uint32_t words[I2C_SCOPE_COMMAND_MAX])
{
	if (address < 0x08 || address > 0x77 || hz < 2000 || hz > 20000) {
		return -EINVAL;
	}
	unsigned int size = 0;
	uint32_t half = (I2C_SCOPE_CLOCK_HZ + hz) / (2U * hz);
	uint8_t byte = address << 1;

	emit(words, &size, CLEAR_ISR, 5);
	emit(words, &size, WAIT_SCL_HIGH, half);
	emit(words, &size, SET_PINS(4), I2C_SCOPE_CLOCK_HZ / 1000);
	emit(words, &size, SET_DIRS(5), half); /* START. */
	emit(words, &size, SET_DIRS(7), 5);
	for (unsigned int bit = 0; bit < 8; bit++) {
		uint32_t data_low = (byte & (0x80U >> bit)) ? 0 : 1;

		emit(words, &size, SET_DIRS(6 | data_low), half - 5);
		emit(words, &size, SET_DIRS(4 | data_low), 5);
		emit(words, &size, WAIT_SCL_HIGH, half - 10);
		emit(words, &size, SAMPLE_SDA, 5);
		emit(words, &size, SET_DIRS(6 | data_low), 5);
	}
	emit(words, &size, SET_DIRS(6), half - 5); /* Release SDA for target ACK. */
	emit(words, &size, SET_DIRS(4), 5);
	emit(words, &size, WAIT_SCL_HIGH, half - 10);
	emit(words, &size, SAMPLE_SDA, 5);
	emit(words, &size, SET_DIRS(6), 5);
	emit(words, &size, SET_DIRS(7), half - 5);
	emit(words, &size, SET_DIRS(5), 5);
	emit(words, &size, WAIT_SCL_HIGH, half - 5);
	emit(words, &size, SET_DIRS(4), half); /* STOP. */
	emit(words, &size, SET_PINS(0), 5);
	emit(words, &size, PUSH_RESULT, 5);
	return (int)size;
}

int i2c_scope_result(uint8_t address, uint32_t sampled)
{
	if ((sampled >> 1) != (uint32_t)(address << 1)) {
		return -EAGAIN;
	}
	return sampled & 1U ? -ENXIO : 0;
}
