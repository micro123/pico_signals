#include <errno.h>

#include <zephyr/device.h>
#include <zephyr/drivers/clock_control.h>
#include <zephyr/drivers/dma.h>
#include <zephyr/drivers/misc/pio_rpi_pico/pio_rpi_pico.h>
#include <zephyr/dt-bindings/dma/rpi-pico-dma-rp2350.h>
#include <zephyr/kernel.h>
#include <zephyr/irq.h>
#include <zephyr/sys/atomic.h>
#include <hardware/gpio.h>

#include "wave_pio.h"

static const struct device *const pio_device = DEVICE_DT_GET(DT_ALIAS(signals_pio));
static const struct device *const dma_device = DEVICE_DT_GET(DT_NODELABEL(dma));
static const struct device *const clock_device = DEVICE_DT_GET(DT_CLOCKS_CTLR(DT_ALIAS(signals_pio)));
static PIO pio;
static int sm = -1;
static int channel = -1;
static uint32_t offset;
static struct wave_config config;
static struct wave_buffer buffers[2];
static unsigned int active_slot;
static bool active;
static k_timepoint_t deadline;
K_SEM_DEFINE(wave_event, 0, 2);
static atomic_t dma_done;
static atomic_t dma_error;

/* Same EXEC/delay engine as I2C scope, at 64 MHz and four SET pins. */
RPI_PICO_PIO_DEFINE_PROGRAM(wave_engine, 0, 3,
	0x80a0, 0x60f0, 0x6050, 0x0083
);

static void dma_complete(const struct device *dev, void *user, uint32_t ch, int status)
{
	ARG_UNUSED(dev);
	ARG_UNUSED(user);
	ARG_UNUSED(ch);
	atomic_set(&dma_error, status < 0 ? status : 0);
	atomic_set(&dma_done, 1);
	k_sem_give(&wave_event);
}

static void wave_interrupt(const void *arg)
{
	ARG_UNUSED(arg);
	if (sm >= 0 && pio_interrupt_get(pio, sm)) {
		/* Keep IRQ WAIT asserted until the SM is stopped by finish().
		 * Clearing here would resume it into an empty FIFO. */
		pio_set_irq0_source_enabled(pio, pis_interrupt0 + sm, false);
		k_sem_give(&wave_event);
	}
}

static int idle(void)
{
	pio_set_irq0_source_enabled(pio, pis_interrupt0 + sm, false);
	pio_sm_set_enabled(pio, sm, false);
	active = false;
	int error = dma_stop(dma_device, channel);
	struct dma_status status;

	for (unsigned int waited = 0; error == 0; waited++) {
		error = dma_get_status(dma_device, channel, &status);
		if (error != 0 || !status.busy) {
			break;
		}
		if (waited == 1000) {
			error = -ETIMEDOUT;
			break;
		}
		k_busy_wait(1);
	}
	pio_sm_restart(pio, sm);
	pio_interrupt_clear(pio, sm);
	pio_sm_set_pindirs_with_mask(pio, sm, 0, wave_input_mask(&config));
	pio_sm_set_pins_with_mask(pio, sm, wave_idle(&config), wave_pin_mask(&config));
	pio_sm_clear_fifos(pio, sm);
	return error;
}

int wave_pio_release(void)
{
	if (sm < 0) {
		return 0;
	}
	int error = idle();
	if (error != 0) {
		return error;
	}
	pio_sm_set_pindirs_with_mask(pio, sm, 0, wave_pin_mask(&config));
	for (unsigned int pin = 0; pin < 4; pin++) {
		if (wave_input_mask(&config) & (1U << pin)) {
			gpio_set_pulls(pin, false, false);
		}
	}
	dma_release_channel(dma_device, channel);
	pio_remove_program(pio, RPI_PICO_PIO_GET_PROGRAM(wave_engine), offset);
	pio_sm_unclaim(pio, sm);
	sm = channel = -1;
	return 0;
}

int wave_pio_configure(const struct wave_config *requested)
{
	int error = wave_config_check(requested);
	if (error != 0) {
		return error;
	}
	error = wave_pio_release();
	if (error != 0) {
		return error;
	}
	if (!device_is_ready(pio_device) || !device_is_ready(dma_device)) {
		return -ENODEV;
	}
	pio = pio_rpi_pico_get_pio(pio_device);
	IRQ_CONNECT(DT_IRQ_BY_IDX(DT_ALIAS(signals_pio), 0, irq),
		    DT_IRQ_BY_IDX(DT_ALIAS(signals_pio), 0, priority), wave_interrupt, NULL, 0);
	irq_enable(DT_IRQ_BY_IDX(DT_ALIAS(signals_pio), 0, irq));
	size_t allocated;
	error = pio_rpi_pico_allocate_sm(pio_device, &allocated);
	if (error != 0) {
		return error;
	}
	if (!pio_can_add_program(pio, RPI_PICO_PIO_GET_PROGRAM(wave_engine))) {
		pio_sm_unclaim(pio, allocated);
		return -ENOSPC;
	}
	channel = dma_request_channel(dma_device, NULL);
	if (channel < 0) {
		pio_sm_unclaim(pio, allocated);
		return channel;
	}
	sm = allocated;
	config = *requested;
	offset = pio_add_program(pio, RPI_PICO_PIO_GET_PROGRAM(wave_engine));
	uint32_t clock_hz;
	error = clock_control_get_rate(clock_device,
		(clock_control_subsys_t)DT_CLOCKS_CELL(DT_ALIAS(signals_pio), clk_id), &clock_hz);
	if (error != 0) {
		wave_pio_release();
		return error;
	}
	pio_sm_config settings = pio_get_default_sm_config();
	sm_config_set_set_pins(&settings, 0, 4);
	sm_config_set_out_shift(&settings, true, false, 32);
	sm_config_set_wrap(&settings, offset + wave_engine_wrap_target, offset + wave_engine_wrap);
	sm_config_set_clkdiv(&settings, (float)clock_hz / WAVE_CLOCK_HZ);
	pio_sm_init(pio, sm, offset, &settings);
	pio_sm_set_pins_with_mask(pio, sm, wave_idle(&config), 15);
	pio_sm_set_pindirs_with_mask(pio, sm,
		wave_pin_mask(&config) & ~wave_input_mask(&config), 15);
	for (unsigned int pin = 0; pin < 4; pin++) {
		if (wave_pin_mask(&config) & (1U << pin)) {
			gpio_set_pulls(pin, (wave_input_mask(&config) & (1U << pin)) &&
				       wave_weak_pullups(&config), false);
			gpio_set_input_enabled(pin, true);
			pio_gpio_init(pio, pin);
		}
	}
	buffers[0].count = buffers[1].count = 0;
	buffers[0].cycles = buffers[1].cycles = 0;
	active_slot = 0;
	return 0;
}

int wave_pio_prepare(unsigned int slot, const uint8_t *data, size_t size)
{
	if (sm < 0) { return -EACCES; }
	if (slot >= ARRAY_SIZE(buffers) || (active && slot == active_slot)) { return -EBUSY; }
	return wave_build(&config, data, size, sm, &buffers[slot]);
}

int wave_pio_start(unsigned int slot)
{
	if (sm < 0) { return -EACCES; }
	if (active || slot >= ARRAY_SIZE(buffers)) { return -EBUSY; }
	struct wave_buffer *buffer = &buffers[slot];
	if (buffer->error || !buffer->count) { return buffer->error ? buffer->error : -EINVAL; }
	for (unsigned int pin = 0; pin < 2; pin++) {
		if ((wave_open_drain_mask(&config) & (1U << pin)) && !gpio_get(pin)) {
			return -EBUSY; /* Never start a frame on a line already held low. */
		}
	}
	int error;
	struct dma_block_config block = {
		.source_address = (uintptr_t)buffer->words,
		.dest_address = (uintptr_t)&pio->txf[sm],
		.block_size = buffer->count * sizeof(uint32_t),
		.source_addr_adj = DMA_ADDR_ADJ_INCREMENT,
		.dest_addr_adj = DMA_ADDR_ADJ_NO_CHANGE,
	};
	struct dma_config transfer = {
		.channel_direction = MEMORY_TO_PERIPHERAL,
		.source_data_size = 4, .dest_data_size = 4,
		.source_burst_length = 1, .dest_burst_length = 1,
		.block_count = 1, .head_block = &block,
		.dma_slot = RPI_PICO_DMA_DREQ_TO_SLOT(pio_get_dreq(pio, sm, true)),
		.dma_callback = dma_complete,
	};
	pio_sm_restart(pio, sm);
	pio_sm_clear_fifos(pio, sm);
	pio_interrupt_clear(pio, sm);
	pio_sm_exec(pio, sm, pio_encode_jmp(offset));
	k_sem_reset(&wave_event);
	atomic_set(&dma_done, 0);
	atomic_set(&dma_error, 0);
	error = dma_config(dma_device, channel, &transfer);
	if (error == 0) {
		error = dma_start(dma_device, channel);
	}
	if (error == 0) {
		int64_t deadline = k_uptime_get() + 10;
		while (pio_sm_is_tx_fifo_empty(pio, sm) && !atomic_get(&dma_error) &&
		       k_uptime_get() < deadline) {
			k_busy_wait(1);
		}
		if (pio_sm_is_tx_fifo_empty(pio, sm)) {
			error = atomic_get(&dma_error);
			error = error != 0 ? error : -ETIMEDOUT;
		}
	}
	if (error == 0) {
		uint32_t stalled = 1U << (PIO_FDEBUG_TXSTALL_LSB + sm);
		pio->fdebug = stalled;
		active_slot = slot;
		active = true;
		deadline = sys_timepoint_calc(K_USEC(DIV_ROUND_UP(buffer->cycles, 64U) + 20000U));
		pio_set_irq0_source_enabled(pio, pis_interrupt0 + sm, true);
		pio_sm_set_enabled(pio, sm, true);
		return 0;
	}
	int stop_error = idle();
	return stop_error != 0 ? stop_error : error;
}

int wave_pio_finish(void)
{
	if (!active) { return -EACCES; }
	int error = 0;
	while (!pio_interrupt_get(pio, sm) || !atomic_get(&dma_done)) {
		error = atomic_get(&dma_error);
		if (error) { break; }
		if (k_sem_take(&wave_event, sys_timepoint_timeout(deadline)) != 0) {
			error = -ETIMEDOUT;
			break;
		}
	}
	if (!error) { error = atomic_get(&dma_error); }
	if (!error && (pio->fdebug & (1U << (PIO_FDEBUG_TXSTALL_LSB + sm)))) { error = -EPIPE; }
	int stop_error = idle();
	return stop_error ? stop_error : error;
}

int wave_pio_send(const uint8_t *data, size_t size)
{
	int error = wave_pio_prepare(0, data, size);
	if (!error) { error = wave_pio_start(0); }
	return error ? error : wave_pio_finish();
}

int wave_pio_sm(void) { return sm; }
int wave_pio_dma(void) { return channel; }
size_t wave_pio_words(void) { return buffers[active_slot].count; }
uint64_t wave_pio_cycles(void) { return buffers[active_slot].cycles; }
