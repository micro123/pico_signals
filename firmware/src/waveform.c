#include <errno.h>
#include <stdbool.h>
#include <string.h>

#include "waveform.h"
#include "program.h"

static const char *const names[] = {
	"pwm", "stepdir", "encoder", "i2s", "manchester", "dmanchester", "nec", "rc5", "ws2812",
	"i2c-write", "onewire", "can", "lin", "dmx", "dshot",
	"sent", "ps2", "microwire", "smbus", "sbus", "crsf", "hdlc", "jtag", "swd"
};

const char *wave_name(enum wave_kind kind)
{
	return kind < WAVE_KIND_COUNT ? names[kind] : "invalid";
}

int wave_kind_parse(const char *name)
{
	for (unsigned int i = 0; i < WAVE_KIND_COUNT; i++) {
		if (strcmp(name, names[i]) == 0) {
			return (int)i;
		}
	}
	return -EINVAL;
}

int wave_config_check(const struct wave_config *c)
{
	switch (c->kind) {
	case WAVE_PWM:
		return c->rate >= 1 && c->rate <= 100000 && c->option >= 10 && c->option <= 990 ? 0 : -EINVAL;
	case WAVE_STEPDIR:
	case WAVE_ENCODER:
		return c->rate >= 1 && c->rate <= 100000 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_I2S:
		return c->rate >= 8000 && c->rate <= 48000 &&
			(c->option == 16 || c->option == 24 || c->option == 32) ? 0 : -EINVAL;
	case WAVE_MANCHESTER:
	case WAVE_DMANCH:
		return c->rate >= 100 && c->rate <= 1000000 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_NEC:
	case WAVE_RC5:
		return c->rate >= 30000 && c->rate <= 60000 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_WS2812:
		return c->rate == 800000 && c->option >= 300 && c->option <= 1000 ? 0 : -EINVAL;
	case WAVE_I2C_WRITE:
		return c->rate >= 2000 && c->rate <= 100000 && (c->option & ~0x17fU) == 0 &&
			(c->option & 0x7f) >= 8 && (c->option & 0x7f) <= 0x77 ? 0 : -EINVAL;
	case WAVE_ONEWIRE:
		return c->rate == 14285 && c->option <= 3 ? 0 : -EINVAL;
	case WAVE_CAN:
		return c->rate >= 10000 && c->rate <= 1000000 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_LIN:
		return c->rate >= 1000 && c->rate <= 20000 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_DMX:
		return c->rate == 250000 && c->option >= 1 && c->option <= 512 ? 0 : -EINVAL;
	case WAVE_DSHOT:
		return (c->rate == 150000 || c->rate == 300000 || c->rate == 600000) &&
			c->option <= 1 ? 0 : -EINVAL;
	case WAVE_SENT:
		return c->rate >= 3 && c->rate <= 90 &&
			(c->option == 0 || (c->option >= 12 && c->option <= 768)) ? 0 : -EINVAL;
	case WAVE_PS2:
		return c->rate >= 10000 && c->rate <= 16700 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_MICROWIRE:
		return c->rate >= 10000 && c->rate <= 1000000 && (c->option & ~0x10fU) == 0 &&
			(c->option & 15) >= 6 && (c->option & 15) <= 9 ? 0 : -EINVAL;
	case WAVE_SMBUS:
		return c->rate >= 2000 && c->rate <= 100000 && (c->option & ~0x77fU) == 0 &&
			(c->option & 0x7f) >= 8 && (c->option & 0x7f) <= 0x77 &&
			(c->option >> 9) <= 2 ? 0 : -EINVAL;
	case WAVE_SBUS:
		return c->rate == 100000 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_CRSF:
		return c->rate == 420000 && c->option <= 0x1ff ? 0 : -EINVAL;
	case WAVE_HDLC:
		return c->rate >= 100 && c->rate <= 1000000 && c->option <= 1 ? 0 : -EINVAL;
	case WAVE_JTAG:
		return c->rate >= 1000 && c->rate <= 1000000 && (c->option & ~0xfff03U) == 0 &&
			(c->option & 3) <= 2 && (c->option >> 8) <= 2048 &&
			((c->option & 3) != 0 || (c->option >> 8) == 0) ? 0 : -EINVAL;
	case WAVE_SWD:
		return c->rate >= 1000 && c->rate <= 1000000 && (c->option & ~0x703U) == 0 &&
			(c->option & 3) <= 2 ? 0 : -EINVAL;
	default:
		return -EINVAL;
	}
}

static uint32_t get_le32(const uint8_t *data)
{
	return data[0] | ((uint32_t)data[1] << 8) | ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static uint32_t get_be32(const uint8_t *data)
{
	return ((uint32_t)data[0] << 24) | ((uint32_t)data[1] << 16) |
		((uint32_t)data[2] << 8) | data[3];
}

int wave_data_check(const struct wave_config *c, const uint8_t *data, size_t size)
{
	if (wave_config_check(c) != 0 || size == 0 || size > 256) {
		return -EINVAL;
	}
	if (c->kind <= WAVE_ENCODER) {
		if (size != (c->kind == WAVE_ENCODER ? 8U : 4U)) {
			return -EINVAL;
		}
		uint32_t count = get_le32(data);
		if (count < 1 || count > 4096 || (uint64_t)count > c->rate) {
			return -ERANGE; /* At most one second per finite transaction. */
		}
		if (c->kind == WAVE_ENCODER && (get_le32(data + 4) < 1 || get_le32(data + 4) > 4096)) {
			return -ERANGE;
		}
	}
	if (c->kind == WAVE_I2S && size % (2 * (c->option / 8)) != 0) {
		return -EINVAL;
	}
	if ((c->kind == WAVE_NEC || c->kind == WAVE_RC5) && size != 2) {
		return -EINVAL;
	}
	if (c->kind == WAVE_RC5 && (data[0] & 0xf0) != 0x30) {
		return -EINVAL; /* Basic RC5: two start bits, toggle, address, command. */
	}
	if (c->kind == WAVE_WS2812 && size % 3 != 0) {
		return -EINVAL; /* Raw GRB triplets. */
	}
	if ((c->kind == WAVE_MANCHESTER || c->kind == WAVE_DMANCH) && size * 8 > c->rate) {
		return -ERANGE;
	}
	if (c->kind == WAVE_CAN && (size < 4 || size > 12 ||
	    get_be32(data) > (c->option ? 0x1fffffffU : 0x7ffU))) {
		return -EINVAL;
	}
	if (c->kind == WAVE_I2C_WRITE && (size + 1) * 9 + 4 > c->rate) {
		return -ERANGE; /* Keep STOP/idle and all bytes within one second. */
	}
	if (c->kind == WAVE_LIN && (size > 9 || data[0] > 0x3d)) {
		return -EINVAL;
	}
	if (c->kind == WAVE_DMX && size > c->option + 1) {
		return -EINVAL;
	}
	if (c->kind == WAVE_DSHOT && (size != 2 || data[0] > 7)) {
		return -EINVAL;
	}
	if (c->kind == WAVE_SENT) {
		if (size < 2 || size > 7) {
			return -EINVAL;
		}
		for (size_t i = 0; i < size; i++) {
			if (data[i] > 15) {
				return -EINVAL;
			}
		}
	}
	if (c->kind == WAVE_MICROWIRE) {
		if (size < 3 || data[0] > 3) {
			return -EINVAL;
		}
		unsigned int address = ((unsigned int)data[1] << 8) | data[2];
		unsigned int bits = c->option & 15;
		bool writing = data[0] == 1 || (data[0] == 0 && (address >> (bits - 2)) == 1);
		if (address >= (1U << bits) || size != 3U + (writing ? (c->option & 0x100 ? 2U : 1U) : 0U)) {
			return -EINVAL;
		}
	}
	if (c->kind == WAVE_SMBUS) {
		unsigned int type = c->option >> 9;
		if ((type == 0 && size != 2) || (type == 1 && size != 3) ||
		    (type == 2 && (size < 3 || size > 34 || data[1] < 1 || data[1] > 32 || data[1] != size - 2))) {
			return -EINVAL;
		}
	}
	if (c->kind == WAVE_SBUS || (c->kind == WAVE_CRSF && (c->option & 0x100))) {
		if (size != (c->kind == WAVE_SBUS ? 33U : 32U)) {
			return -EINVAL;
		}
		for (unsigned int i = 0; i < 16; i++) {
			if (data[i * 2 + 1] > 7) {
				return -EINVAL;
			}
		}
		if (c->kind == WAVE_SBUS && data[32] > 15) {
			return -EINVAL;
		}
	}
	if (c->kind == WAVE_CRSF && !(c->option & 0x100) && size > 61) {
		return -EINVAL;
	}
	if (c->kind == WAVE_HDLC && (((size + 2) * 8 * 6 + 4) / 5 + 18 > c->rate)) {
		return -ERANGE;
	}
	if (c->kind == WAVE_JTAG) {
		unsigned int bits = c->option >> 8;
		if ((c->option & 3) == 0) {
			for (size_t i = 0; i < size; i++) {
				if (data[i] > 3) {
					return -EINVAL;
				}
			}
		} else if (bits && ((bits + 7) / 8 != size ||
			(bits % 8 && data[size - 1] >= (1U << (bits % 8))))) {
			return -EINVAL;
		}
		if ((bits ? bits : (c->option & 3) ? size * 8 : size) + 14 > c->rate) {
			return -ERANGE;
		}
	}
	if (c->kind == WAVE_SWD && (size != ((c->option & 3) == 0 ? 5U : 1U) ||
	    data[0] > ((c->option & 3) == 2 ? 0 : 7))) {
		return -EINVAL;
	}
	return 0;
}

uint32_t wave_idle(const struct wave_config *c)
{
	if (c->kind == WAVE_STEPDIR) {
		return 4U | (c->option << 1); /* Enable inactive high. */
	}
	if (c->kind == WAVE_I2S) {
		return 2; /* A real WS 1->0 boundary precedes the first left MSB. */
	}
	if (c->kind == WAVE_DMANCH) {
		return c->option; /* Establish the reference before the first bit. */
	}
	if (c->kind == WAVE_CAN || c->kind == WAVE_LIN || c->kind == WAVE_DMX ||
	    c->kind == WAVE_SENT || c->kind == WAVE_CRSF || c->kind == WAVE_HDLC || c->kind == WAVE_SWD) {
		return 1;
	}
	if (c->kind == WAVE_SBUS) {
		return c->option ? 0 : 1;
	}
	return 0;
}

uint32_t wave_open_drain_mask(const struct wave_config *c)
{
	return c->kind == WAVE_I2C_WRITE || c->kind == WAVE_PS2 || c->kind == WAVE_SMBUS ? 3 :
		c->kind == WAVE_ONEWIRE ? 1 : 0;
}

uint32_t wave_input_mask(const struct wave_config *c)
{
	return wave_open_drain_mask(c) | (c->kind == WAVE_SWD ? 1U : 0U);
}

bool wave_weak_pullups(const struct wave_config *c)
{
	return c->kind == WAVE_I2C_WRITE || c->kind == WAVE_SMBUS || c->kind == WAVE_SWD ?
		(c->option & 0x100) != 0 : c->kind == WAVE_PS2 ? c->option != 0 :
		c->kind == WAVE_ONEWIRE && (c->option & 2) != 0;
}

uint32_t wave_pin_mask(const struct wave_config *c)
{
	switch (c->kind) {
	case WAVE_STEPDIR:
	case WAVE_ENCODER:
	case WAVE_I2S:
	case WAVE_MICROWIRE:
	case WAVE_JTAG:
		return 15;
	case WAVE_NEC:
	case WAVE_RC5:
	case WAVE_I2C_WRITE:
	case WAVE_PS2:
	case WAVE_SMBUS:
	case WAVE_HDLC:
	case WAVE_SWD:
		return 11; /* GP0, GP1 and GP3 frame marker. */
	default:
		return 9; /* GP0 data, GP3 frame marker. */
	}
}

static void append(struct wave_buffer *b, uint16_t instruction, uint32_t ticks)
{
	if (b->error != 0) {
		return;
	}
	if (b->count == WAVE_WORD_MAX || ticks < WAVE_MIN_TICKS || ticks > WAVE_MAX_TICKS) {
		b->error = -ENOSPC;
		return;
	}
	b->words[b->count++] = instruction | ((ticks - WAVE_MIN_TICKS) << 16);
}

/* PIO engine: PULL, OUT EXEC16 (+injected instruction), OUT Y16, JMP Y--.
 * An instruction's pin change to the next one is delay + 5 PIO cycles.
 */
static void timed(struct wave_buffer *b, uint16_t instruction, uint32_t ticks)
{
	b->cycles += ticks;
	if (b->cycles > WAVE_MAX_CYCLES + 100000U) {
		b->error = -ERANGE;
		return;
	}
	while (ticks > WAVE_MAX_TICKS) {
		uint32_t part = WAVE_MAX_TICKS;
		if (ticks - part < WAVE_MIN_TICKS) {
			part -= WAVE_MIN_TICKS;
		}
		append(b, instruction, part);
		ticks -= part;
	}
	append(b, instruction, ticks);
}

static void level(struct wave_buffer *b, uint32_t pins, uint32_t ticks)
{
	timed(b, 0xe000U | pins, ticks);
}

void wave_chain_footer(struct wave_buffer *buffer, unsigned int slot)
{
	buffer->words[buffer->count - 1] = 0xc000U | (slot & 1U); /* IRQ SET, not WAIT */
}

/* Output latches stay zero on open-drain pins. A one releases the pad;
 * only GP3 remains a push-pull output, with its latch controlled by level(). */
static void open_drain(struct wave_buffer *b, uint32_t mask, uint32_t highs, uint32_t ticks)
{
	timed(b, 0xe080U | 8U | (mask & ~highs), ticks); /* SET PINDIRS */
}

static void async_byte(struct wave_buffer *b, uint8_t byte, uint32_t period, unsigned int stop)
{
	level(b, 8, period);
	for (unsigned int bit = 0; bit < 8; bit++) {
		level(b, 8 | ((byte >> bit) & 1U), period);
	}
	level(b, 9, period * stop);
}

static uint8_t crc8_byte(uint8_t crc, uint8_t byte, uint8_t polynomial)
{
	crc ^= byte;
	for (unsigned int bit = 0; bit < 8; bit++) {
		crc = crc & 0x80 ? (crc << 1) ^ polynomial : crc << 1;
	}
	return crc;
}

static void i2c_write(struct wave_buffer *b, uint32_t period, uint8_t address,
		      const uint8_t *data, size_t size, bool with_pec)
{
	uint32_t low = period / 2, high = period - low;
	uint8_t pec = crc8_byte(0, address << 1, 7);
	for (size_t i = 0; with_pec && i < size; i++) {
		pec = crc8_byte(pec, data[i], 7);
	}
	open_drain(b, 3, 3, period);
	open_drain(b, 3, 2, high); /* START */
	for (size_t byte = 0; byte <= size + (with_pec ? 1U : 0U); byte++) {
		uint8_t value = byte == 0 ? address << 1 : byte <= size ? data[byte - 1] : pec;
		for (int bit = 7; bit >= 0; bit--) {
			uint32_t sda = (value >> bit) & 1U;
			open_drain(b, 3, sda, low);
			open_drain(b, 3, sda | 2, high);
		}
		/* Lower SCL before releasing SDA to avoid a spurious STOP. */
		open_drain(b, 3, value & 1U, low / 2);
		open_drain(b, 3, 1, low - low / 2);
		open_drain(b, 3, 3, high); /* Ninth clock, response ignored. */
	}
	open_drain(b, 3, 1, low / 2);
	open_drain(b, 3, 0, low - low / 2);
	open_drain(b, 3, 2, high);
	open_drain(b, 3, 3, period); /* STOP and bus-free. */
}

unsigned int wave_i2c_batch_limit(const struct wave_config *c, size_t size)
{
	if (c->kind != WAVE_I2C_WRITE) { return 1; }
	uint32_t period = (WAVE_CLOCK_HZ + c->rate / 2) / c->rate;
	uint64_t cycles = ((size + 1) * 9 + 3) * period + period / 2 + 128;
	unsigned int time_limit = (16000ULL * 64) / cycles;
	unsigned int word_limit = WAVE_WORD_MAX / ((size + 1) * 19 + 9);
	unsigned int count = time_limit < word_limit ? time_limit : word_limit;
	return count < 1 ? 1 : count > 16 ? 16 : count;
}

int wave_build_i2c_batch(const struct wave_config *c, const uint8_t *data, size_t size,
	unsigned int sm, struct wave_buffer *b, unsigned int frames, const struct program_counter *counter)
{
	if (c->kind != WAVE_I2C_WRITE || !frames || frames > wave_i2c_batch_limit(c, size)) { return -EINVAL; }
	int error = wave_data_check(c, data, size);
	if (error) { return error; }
	uint8_t payload[256];
	memcpy(payload, data, size);
	b->count = 0; b->cycles = 0; b->error = 0;
	uint32_t period = (WAVE_CLOCK_HZ + c->rate / 2) / c->rate;
	for (unsigned int n = 0; n < frames; n++) {
		level(b, 8, 64);
		i2c_write(b, period, c->option & 127, payload, size, false);
		level(b, 0, 64);
		if (n + 1 < frames) {
			/* Replace the usual frame IRQ with an equal-length no-op. */
			timed(b, 0xa042, WAVE_MIN_TICKS); /* MOV Y,Y */
			if (counter) { program_advance_counter(payload, counter); }
		}
	}
	append(b, 0xc020U | sm, WAVE_MIN_TICKS);
	return b->error;
}

static void packed_channels(const uint8_t *data, uint8_t packed[22])
{
	memset(packed, 0, 22);
	for (unsigned int channel = 0; channel < 16; channel++) {
		unsigned int value = data[channel * 2] | ((unsigned int)data[channel * 2 + 1] << 8);
		for (unsigned int bit = 0; bit < 11; bit++) {
			unsigned int position = channel * 11 + bit;
			packed[position / 8] |= ((value >> bit) & 1U) << (position % 8);
		}
	}
}

static void clock_bit(struct wave_buffer *b, uint32_t low_pins, uint32_t clock_mask, uint32_t period)
{
	level(b, low_pins | 8, period / 2);
	level(b, low_pins | clock_mask | 8, period - period / 2);
}

static void sent_pulse(struct wave_buffer *b, uint32_t tick, uint32_t count)
{
	level(b, 8, tick * 5);
	level(b, 9, tick * (count - 5));
}

static void hdlc_bit(struct wave_buffer *b, unsigned int bit, uint32_t period,
		     bool nrzi, unsigned int *line)
{
	*line = nrzi ? *line ^ (bit == 0) : bit;
	clock_bit(b, *line, 2, period);
}

static void jtag_bit(struct wave_buffer *b, unsigned int tms, unsigned int tdi, uint32_t period)
{
	clock_bit(b, (tms << 1) | (tdi << 2), 1, period);
}

/* A direction change fits in the low half-cycle. SWDIO is push-pull while
 * owned by the host and is released for target-owned cycles, not open-drain. */
static void swd_bit(struct wave_buffer *b, unsigned int value, uint32_t period, int direction)
{
	if (direction == 0) {
		/* Release before the first turnaround falling edge, so the host
		 * never drives any portion of a target-owned low half-cycle. */
		timed(b, 0xe08a, WAVE_MIN_TICKS);
		level(b, 8 | value, period / 2 - WAVE_MIN_TICKS);
	} else if (direction == 1) {
		level(b, 8 | value, period / 2 - WAVE_MIN_TICKS);
		timed(b, 0xe080U | 10U | (direction ? 1U : 0U), WAVE_MIN_TICKS);
	} else {
		level(b, 8 | value, period / 2);
	}
	level(b, 10 | value, period - period / 2);
}

/* Stuffing is applied after CRC calculation, including the final CRC bit. */
static void can_bit(struct wave_buffer *b, unsigned int bit, uint32_t period,
		    unsigned int *last, unsigned int *run)
{
	level(b, 8 | bit, period);
	*run = *last == bit ? *run + 1 : 1;
	*last = bit;
	if (*run == 5) {
		*last ^= 1U;
		level(b, 8 | *last, period);
		*run = 1;
	}
}

static void can_field(uint8_t bits[128], size_t *count, uint32_t value, unsigned int width)
{
	for (unsigned int bit = width; bit > 0; bit--) {
		bits[(*count)++] = (value >> (bit - 1)) & 1U;
	}
}

static uint32_t rounded_period(uint32_t rate)
{
	return (WAVE_CLOCK_HZ + rate / 2) / rate;
}

static void ir_mark(struct wave_buffer *b, const struct wave_config *c, uint32_t us)
{
	uint32_t ticks = us * (WAVE_CLOCK_HZ / 1000000);
	if (c->option == 0) {
		level(b, 11, ticks);
		return;
	}
	uint32_t period = rounded_period(c->rate);
	while (ticks >= period + WAVE_MIN_TICKS) {
		level(b, 11, period / 3);
		level(b, 10, period - period / 3);
		ticks -= period;
	}
	/* A mark may truncate its final carrier cycle. */
	uint32_t high = ticks < period / 3 ? ticks : period / 3;
	if (ticks - high > 0 && ticks - high < WAVE_MIN_TICKS) {
		high = ticks;
	}
	level(b, 11, high);
	if (ticks > high) {
		level(b, 10, ticks - high);
	}
}

static void ir_space(struct wave_buffer *b, uint32_t us)
{
	level(b, 8, us * (WAVE_CLOCK_HZ / 1000000));
}

int wave_build(const struct wave_config *c, const uint8_t *data, size_t size,
	       unsigned int sm, struct wave_buffer *b)
{
	b->count = 0;
	b->cycles = 0;
	b->error = 0;
	int error = wave_data_check(c, data, size);
	if (error != 0 || sm > 3) {
		return error != 0 ? error : -EINVAL;
	}
	uint32_t period = rounded_period(c->rate);
	uint32_t idle = wave_idle(c);
	/* Marker establishes a visible frame boundary before protocol activity. */
	level(b, idle | 8, 64); /* 1 us setup. */
	switch (c->kind) {
	case WAVE_PWM:
	case WAVE_STEPDIR: {
		uint32_t count = get_le32(data);
		uint32_t high = c->kind == WAVE_PWM ? (uint64_t)period * c->option / 1000 : period / 2;
		uint32_t base = c->kind == WAVE_STEPDIR ? c->option << 1 : 0;
		if (c->kind == WAVE_STEPDIR) {
			level(b, base | 8, 320); /* DIR/enable setup, 5 us. */
		}
		for (uint32_t i = 0; i < count; i++) {
			level(b, base | 9, high);
			level(b, base | 8, period - high);
		}
		break;
	}
	case WAVE_ENCODER: {
		uint32_t count = get_le32(data), ppr = get_le32(data + 4);
		static const uint8_t phases[2][4] = {{1, 3, 2, 0}, {2, 3, 1, 0}};
		for (uint32_t i = 0; i < count; i++) {
			for (uint32_t j = 0; j < 4; j++) {
				uint32_t duration = (uint64_t)(j + 1) * period / 4 - (uint64_t)j * period / 4;
				level(b, 8 | phases[c->option][j] | (i % ppr == 0 ? 4 : 0), duration);
			}
		}
		break;
	}
	case WAVE_I2S: {
		uint32_t half = (WAVE_CLOCK_HZ + c->rate * c->option * 2) / (c->rate * c->option * 4);
		uint32_t word_bytes = c->option / 8;
		/* WS switches one bit before MSB; first bit is a dummy boundary. */
		level(b, 8, half);
		level(b, 9, half);
		for (size_t word = 0; word < size / word_bytes; word++) {
			for (uint32_t bit = 0; bit < c->option; bit++) {
				uint32_t value = (data[word * word_bytes + bit / 8] >> (7 - bit % 8)) & 1U;
				uint32_t ws = (word & 1U) ^ (bit == c->option - 1);
				uint32_t pins = 8 | (ws << 1) | (value << 2);
				level(b, pins, half);
				level(b, pins | 1U, half);
			}
		}
		level(b, 8, half); /* Final trailing edge. */
		break;
	}
	case WAVE_MANCHESTER:
	case WAVE_DMANCH: {
		uint32_t first = c->option;
		for (size_t i = 0; i < size * 8; i++) {
			bool bit = (data[i / 8] >> (7 - i % 8)) & 1U;
			if (c->kind == WAVE_MANCHESTER) {
				first = bit ^ c->option; /* Default 0=low-high, 1=high-low. */
			} else if (!bit) {
				first ^= 1U; /* Differential: zero transitions at bit start. */
			}
			level(b, 8 | first, period / 2);
			level(b, 8 | (first ^ 1U), period - period / 2);
			first ^= 1U;
		}
		break;
	}
	case WAVE_NEC: {
		uint8_t bytes[4] = {data[0], (uint8_t)~data[0], data[1], (uint8_t)~data[1]};
		ir_mark(b, c, 9000);
		ir_space(b, 4500);
		for (unsigned int i = 0; i < 32; i++) {
			ir_mark(b, c, 560);
			ir_space(b, bytes[i / 8] & (1U << (i % 8)) ? 1690 : 560);
		}
		ir_mark(b, c, 560);
		ir_space(b, 40000); /* Full frames, no automatic NEC repeat code. */
		break;
	}
	case WAVE_RC5: {
		uint16_t value = ((uint16_t)data[0] << 8) | data[1];
		for (int bit = 13; bit >= 0; bit--) {
			bool one = (value >> bit) & 1U;
			if (one) {
				ir_space(b, 889);
				ir_mark(b, c, 889);
			} else {
				ir_mark(b, c, 889);
				ir_space(b, 889);
			}
		}
		ir_space(b, 90000);
		break;
	}
	case WAVE_WS2812:
		level(b, 8, c->option * 64); /* Reset/latch, >=300 us. */
		for (size_t i = 0; i < size * 8; i++) {
			uint32_t high = data[i / 8] & (0x80U >> (i % 8)) ? 48 : 24;
			level(b, 9, high);
			level(b, 8, 80 - high); /* 800 kbit/s, 1.25 us. */
		}
		level(b, 8, c->option * 64);
		break;
	case WAVE_I2C_WRITE:
	case WAVE_SMBUS:
		i2c_write(b, period, c->option & 0x7f, data, size, c->kind == WAVE_SMBUS);
		break;
	case WAVE_ONEWIRE:
		if (c->option & 1) {
			open_drain(b, 1, 0, 480 * 64);
			open_drain(b, 1, 1, 480 * 64); /* Presence slot is released, not sampled. */
		}
		for (size_t bit = 0; bit < size * 8; bit++) {
			uint32_t low_us = data[bit / 8] & (1U << (bit % 8)) ? 6 : 60;
			open_drain(b, 1, 0, low_us * 64);
			open_drain(b, 1, 1, (70 - low_us) * 64);
		}
		break;
	case WAVE_CAN: {
		uint8_t bits[128];
		size_t count = 0;
		uint32_t id = get_be32(data);
		can_field(bits, &count, 0, 1); /* SOF */
		can_field(bits, &count, c->option ? id >> 18 : id, 11);
		if (c->option) {
			can_field(bits, &count, 3, 2); /* SRR=1, IDE=1 */
			can_field(bits, &count, id & 0x3ffff, 18);
		}
		can_field(bits, &count, 0, 3); /* RTR, IDE/r1, r0 */
		can_field(bits, &count, size - 4, 4);
		for (size_t byte = 4; byte < size; byte++) {
			can_field(bits, &count, data[byte], 8);
		}
		uint16_t crc = 0;
		for (size_t bit = 0; bit < count; bit++) {
			unsigned int feedback = ((crc >> 14) & 1U) ^ bits[bit];
			crc = (crc << 1) & 0x7fff;
			if (feedback) {
				crc ^= 0x4599;
			}
		}
		can_field(bits, &count, crc, 15);
		level(b, 9, 11 * period); /* Intermission/bus idle before SOF. */
		unsigned int last = 1, run = 0;
		for (size_t bit = 0; bit < count; bit++) {
			can_bit(b, bits[bit], period, &last, &run);
		}
		/* CRC delimiter, recessive ACK slot, ACK delimiter, EOF7, IFS3. */
		level(b, 9, 13 * period);
		break;
	}
	case WAVE_LIN: {
		unsigned int id = data[0];
		unsigned int p0 = (id ^ (id >> 1) ^ (id >> 2) ^ (id >> 4)) & 1U;
		unsigned int p1 = (~((id >> 1) ^ (id >> 3) ^ (id >> 4) ^ (id >> 5))) & 1U;
		uint8_t pid = id | (p0 << 6) | (p1 << 7);
		level(b, 8, 14 * period); /* BREAK */
		level(b, 9, period); /* BREAK delimiter */
		async_byte(b, 0x55, period, 1);
		async_byte(b, pid, period, 1);
		if (size > 1) {
			level(b, 9, period); /* Response space. */
			unsigned int sum = c->option && id < 0x3c ? pid : 0;
			for (size_t byte = 1; byte < size; byte++) {
				async_byte(b, data[byte], period, 1);
				sum += data[byte];
				if (sum > 255) {
					sum -= 255;
				}
			}
			async_byte(b, (uint8_t)~sum, period, 1);
		}
		level(b, 9, 4 * period);
		break;
	}
	case WAVE_DMX:
		level(b, 8, 176 * 64);
		level(b, 9, 12 * 64);
		for (size_t slot = 0; slot <= c->option; slot++) {
			async_byte(b, slot < size ? data[slot] : 0, period, 2);
		}
		level(b, 9, 1200 * 64); /* Also bounds repetition for short packets. */
		break;
	case WAVE_DSHOT: {
		uint32_t value = ((((uint32_t)data[0] << 8) | data[1]) << 1) | c->option;
		uint32_t packet = (value << 4) | ((value ^ (value >> 4) ^ (value >> 8)) & 15);
		for (int bit = 15; bit >= 0; bit--) {
			uint32_t high = period * (packet & (1U << bit) ? 6 : 3) / 8;
			level(b, 9, high);
			level(b, 8, period - high);
		}
		level(b, 8, 50 * 64);
		break;
	}
	case WAVE_SENT: {
		uint32_t tick = c->rate * 64; /* rate is tick duration in microseconds. */
		uint8_t crc = 5;
		sent_pulse(b, tick, 56);
		for (size_t i = 0; i < size; i++) {
			sent_pulse(b, tick, 12 + data[i]);
			if (i != 0) { /* Exclude STATUS, recommended augmented J2716 CRC. */
				for (unsigned int bit = 0; bit < 4; bit++) {
					crc = ((crc << 1) ^ (crc & 8 ? 13 : 0)) & 15;
				}
				crc ^= data[i];
			}
		}
		for (unsigned int bit = 0; bit < 4; bit++) {
			crc = ((crc << 1) ^ (crc & 8 ? 13 : 0)) & 15;
		}
		sent_pulse(b, tick, 12 + crc);
		if (c->option) {
			sent_pulse(b, tick, c->option);
		}
		/* The terminal falling edge makes the final nibble/pause measurable. */
		sent_pulse(b, tick, 12);
		break;
	}
	case WAVE_PS2:
		open_drain(b, 3, 3, 100 * 64);
		for (size_t byte = 0; byte < size; byte++) {
			unsigned int parity = 1;
			for (unsigned int bit = 0; bit < 8; bit++) {
				parity ^= (data[byte] >> bit) & 1U;
			}
			uint32_t word = ((uint32_t)data[byte] << 1) | (parity << 9) | (1U << 10);
			for (unsigned int bit = 0; bit < 11; bit++) {
				uint32_t value = (word >> bit) & 1U;
				open_drain(b, 3, value | 2, period / 4);
				open_drain(b, 3, value, period / 2);
				open_drain(b, 3, value | 2, period - period / 4 - period / 2);
			}
			open_drain(b, 3, 3, 100 * 64);
		}
		break;
	case WAVE_MICROWIRE: {
		unsigned int address_bits = c->option & 15;
		uint32_t address = ((uint32_t)data[1] << 8) | data[2];
		uint32_t command = (1U << (address_bits + 2)) | ((uint32_t)data[0] << address_bits) | address;
		level(b, 12, 64); /* CS high; GP0 DI, GP1 CLK, GP2 CS. */
		for (int bit = address_bits + 2; bit >= 0; bit--) {
			clock_bit(b, 4 | ((command >> bit) & 1U), 2, period);
		}
		for (size_t byte = 3; byte < size; byte++) {
			for (int bit = 7; bit >= 0; bit--) {
				clock_bit(b, 4 | ((data[byte] >> bit) & 1U), 2, period);
			}
		}
		if (data[0] == 2) {
			for (unsigned int bit = 0; bit < (c->option & 0x100 ? 17U : 9U); bit++) {
				clock_bit(b, 4, 2, period); /* Dummy + data clocks; DO not sampled. */
			}
		}
		level(b, 12, period / 2); /* Last falling CLK precedes deselect. */
		level(b, 8, 64);
		break;
	}
	case WAVE_SBUS: {
		uint8_t packet[25] = {0x0f};
		packed_channels(data, packet + 1);
		packet[23] = data[32];
		for (unsigned int byte = 0; byte < sizeof(packet); byte++) {
			unsigned int parity = 0;
			for (unsigned int bit = 0; bit < 8; bit++) {
				parity ^= (packet[byte] >> bit) & 1U;
			}
			uint32_t word = ((uint32_t)packet[byte] << 1) | (parity << 9) | (3U << 10);
			for (unsigned int bit = 0; bit < 12; bit++) {
				level(b, 8 | (((word >> bit) & 1U) ^ c->option), period);
			}
		}
		level(b, 8 | idle, 3000 * 64);
		break;
	}
	case WAVE_CRSF: {
		uint8_t packet[64];
		size_t length;
		packet[0] = c->option & 255;
		if (c->option & 0x100) {
			packet[2] = 0x16;
			packed_channels(data, packet + 3);
			length = 26;
		} else {
			memcpy(packet + 2, data, size);
			length = size + 3;
		}
		packet[1] = length - 2;
		uint8_t crc = 0;
		for (size_t byte = 2; byte < length - 1; byte++) {
			crc = crc8_byte(crc, packet[byte], 0xd5);
		}
		packet[length - 1] = crc;
		for (size_t byte = 0; byte < length; byte++) {
			async_byte(b, packet[byte], period, 1);
		}
		level(b, 9, 100 * 64);
		break;
	}
	case WAVE_HDLC: {
		uint16_t crc = 0xffff;
		for (size_t byte = 0; byte < size; byte++) {
			crc ^= data[byte];
			for (unsigned int bit = 0; bit < 8; bit++) {
				crc = crc & 1 ? (crc >> 1) ^ 0x8408 : crc >> 1;
			}
		}
		crc ^= 0xffff;
		unsigned int line = 1, run = 0;
		for (unsigned int bit = 0; bit < 8; bit++) {
			hdlc_bit(b, (0x7e >> bit) & 1U, period, c->option, &line);
		}
		for (size_t byte = 0; byte < size + 2; byte++) {
			uint8_t value = byte < size ? data[byte] : byte == size ? crc & 255 : crc >> 8;
			for (unsigned int bit = 0; bit < 8; bit++) {
				unsigned int value_bit = (value >> bit) & 1U;
				hdlc_bit(b, value_bit, period, c->option, &line);
				run = value_bit ? run + 1 : 0;
				if (run == 5) {
					hdlc_bit(b, 0, period, c->option, &line);
					run = 0;
				}
			}
		}
		for (unsigned int bit = 0; bit < 8; bit++) {
			hdlc_bit(b, (0x7e >> bit) & 1U, period, c->option, &line);
		}
		level(b, 9, period / 2); /* Falling CLK after final flag. */
		break;
	}
	case WAVE_JTAG: {
		for (unsigned int bit = 0; bit < 6; bit++) {
			jtag_bit(b, 1, 0, period); /* Reach Test-Logic-Reset from any TAP state. */
		}
		jtag_bit(b, 0, 0, period); /* Run-Test/Idle */
		unsigned int mode = c->option & 3;
		if (mode != 0) {
			jtag_bit(b, 1, 0, period); /* Select-DR */
			if (mode == 1) {
				jtag_bit(b, 1, 0, period); /* Select-IR */
			}
			jtag_bit(b, 0, 0, period); /* Capture */
			jtag_bit(b, 0, 0, period); /* Shift */
		}
		size_t bits = mode == 0 ? size : c->option >> 8 ? c->option >> 8 : size * 8;
		for (size_t bit = 0; bit < bits; bit++) {
			jtag_bit(b, mode == 0 ? data[bit] & 1 : bit == bits - 1,
				 mode == 0 ? data[bit] >> 1 : (data[bit / 8] >> (bit % 8)) & 1U, period);
		}
		if (mode != 0) {
			jtag_bit(b, 1, 0, period); /* Update */
			jtag_bit(b, 0, 0, period); /* Run-Test/Idle */
		}
		level(b, 8, period / 2);
		break;
	}
	case WAVE_SWD: {
		unsigned int mode = c->option & 3;
		bool reset = mode == 2 || (c->option & 0x600);
		if (reset) {
			for (unsigned int bit = 0; bit < 56; bit++) {
				swd_bit(b, 1, period, bit == 0 ? 1 : -1);
			}
			if (c->option & 0x400) {
				for (unsigned int bit = 0; bit < 16; bit++) {
					swd_bit(b, (0xe79e >> bit) & 1U, period, -1);
				}
				for (unsigned int bit = 0; bit < 56; bit++) {
					swd_bit(b, 1, period, -1);
				}
			}
			for (unsigned int bit = 0; bit < 8; bit++) {
				swd_bit(b, 0, period, -1);
			}
		}
		if (mode != 2) {
			unsigned int header = 0x81 | ((data[0] & 1) << 1) | ((data[0] & 6) << 2) | (mode << 2);
			unsigned int parity = 0;
			for (unsigned int bit = 1; bit <= 4; bit++) {
				parity ^= (header >> bit) & 1U;
			}
			header |= parity << 5;
			for (unsigned int bit = 0; bit < 8; bit++) {
				swd_bit(b, (header >> bit) & 1U, period, bit == 0 ? 1 : -1);
			}
			unsigned int released = mode == 0 ? 5 : 38;
			for (unsigned int bit = 0; bit < released; bit++) {
				swd_bit(b, 1, period, bit == 0 ? 0 : -1); /* TA/ACK/[RDATA/parity]/TA */
			}
			if (mode == 0) {
				uint32_t value = get_le32(data + 1);
				parity = 0;
				for (unsigned int bit = 0; bit < 32; bit++) {
					unsigned int value_bit = (value >> bit) & 1U;
					parity ^= value_bit;
					swd_bit(b, value_bit, period, bit == 0 ? 1 : -1);
				}
				swd_bit(b, parity, period, -1);
			}
			for (unsigned int bit = 0; bit < 8; bit++) {
				swd_bit(b, 0, period, bit == 0 && mode == 1 ? 1 : -1);
			}
		}
		level(b, 8, period / 2);
		timed(b, 0xe08a, period / 2); /* Release SWDIO, clock stays low. */
		break;
	}
	default:
		return -EINVAL;
	}
	level(b, idle, 64); /* Idle and frame marker low before completion. */
	append(b, 0xc020U | sm, WAVE_MIN_TICKS); /* IRQ WAIT, no later pin activity. */
	return b->error;
}
