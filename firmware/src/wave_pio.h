#ifndef SIGNALS_WAVE_PIO_H
#define SIGNALS_WAVE_PIO_H

#include "waveform.h"

int wave_pio_configure(const struct wave_config *config);
int wave_pio_send(const uint8_t *data, size_t size);
int wave_pio_prepare(unsigned int slot, const uint8_t *data, size_t size);
int wave_pio_prepare_batch(unsigned int slot, const uint8_t *data, size_t size,
	unsigned int frames, const struct program_counter *counter);
int wave_pio_start(unsigned int slot);
int wave_pio_finish(void);
int wave_pio_queue(unsigned int slot);
bool wave_pio_pending(void);
bool wave_pio_chained(void);
int wave_pio_set_chain(bool enabled);
int wave_pio_dma2(void);
uint32_t wave_pio_links(void);
uint32_t wave_pio_underruns(void);
int wave_pio_release(void);
int wave_pio_sm(void);
int wave_pio_dma(void);
size_t wave_pio_words(void);
uint64_t wave_pio_cycles(void);

#endif
