#ifndef SIGNALS_WAVE_PIO_H
#define SIGNALS_WAVE_PIO_H

#include "waveform.h"

int wave_pio_configure(const struct wave_config *config);
int wave_pio_send(const uint8_t *data, size_t size);
int wave_pio_prepare(unsigned int slot, const uint8_t *data, size_t size);
int wave_pio_start(unsigned int slot);
int wave_pio_finish(void);
int wave_pio_release(void);
int wave_pio_sm(void);
int wave_pio_dma(void);
size_t wave_pio_words(void);
uint64_t wave_pio_cycles(void);

#endif
