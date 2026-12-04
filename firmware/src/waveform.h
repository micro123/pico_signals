#ifndef SIGNALS_WAVEFORM_H
#define SIGNALS_WAVEFORM_H

#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>

#define WAVE_CLOCK_HZ 64000000U
#define WAVE_WORD_MAX 20000
#define WAVE_MAX_CYCLES WAVE_CLOCK_HZ
#define WAVE_MIN_TICKS 5U
#define WAVE_MAX_TICKS 65540U

enum wave_kind { WAVE_PWM, WAVE_STEPDIR, WAVE_ENCODER, WAVE_I2S, WAVE_MANCHESTER,
	WAVE_DMANCH, WAVE_NEC, WAVE_RC5, WAVE_WS2812, WAVE_I2C_WRITE,
	WAVE_ONEWIRE, WAVE_CAN, WAVE_LIN, WAVE_DMX, WAVE_DSHOT,
	WAVE_SENT, WAVE_PS2, WAVE_MICROWIRE, WAVE_SMBUS, WAVE_SBUS, WAVE_CRSF,
	WAVE_HDLC, WAVE_JTAG, WAVE_SWD, WAVE_KIND_COUNT };
struct wave_config { enum wave_kind kind; uint32_t rate; uint32_t option; };
struct wave_buffer { uint32_t words[WAVE_WORD_MAX]; size_t count; uint64_t cycles; int error; };
struct program_counter;

const char *wave_name(enum wave_kind kind);
int wave_kind_parse(const char *name);
int wave_config_check(const struct wave_config *config);
int wave_data_check(const struct wave_config *config, const uint8_t *data, size_t size);
uint32_t wave_idle(const struct wave_config *config);
uint32_t wave_pin_mask(const struct wave_config *config);
uint32_t wave_open_drain_mask(const struct wave_config *config);
uint32_t wave_input_mask(const struct wave_config *config);
bool wave_weak_pullups(const struct wave_config *config);
int wave_build(const struct wave_config *config, const uint8_t *data, size_t size,
	       unsigned int sm, struct wave_buffer *buffer);
/* A chain footer signals a frame boundary without pausing the PIO engine. */
void wave_chain_footer(struct wave_buffer *buffer, unsigned int slot);
unsigned int wave_i2c_batch_limit(const struct wave_config *config, size_t size);
int wave_build_i2c_batch(const struct wave_config *config, const uint8_t *data, size_t size,
	unsigned int sm, struct wave_buffer *buffer, unsigned int frames,
	const struct program_counter *counter);

#endif
