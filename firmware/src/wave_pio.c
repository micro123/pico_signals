#include <errno.h>

#include <zephyr/device.h>
#include <zephyr/drivers/clock_control.h>
#include <zephyr/drivers/dma.h>
#include <zephyr/drivers/misc/pio_rpi_pico/pio_rpi_pico.h>
#include <zephyr/dt-bindings/dma/rpi-pico-dma-rp2350.h>
#include <zephyr/kernel.h>
#include <zephyr/irq.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/barrier.h>
#include <hardware/gpio.h>
#include <hardware/dma.h>

#include "wave_pio.h"

static const struct device *const pio_device = DEVICE_DT_GET(DT_ALIAS(signals_pio));
static const struct device *const dma_device = DEVICE_DT_GET(DT_NODELABEL(dma));
static const struct device *const clock_device = DEVICE_DT_GET(DT_CLOCKS_CTLR(DT_ALIAS(signals_pio)));
static PIO pio;
static int sm = -1;
static int channel = -1;
static int channel2 = -1;
static bool chain_requested = true, chain_mode;
static bool queued[2];
static atomic_t moved[2], wire_done[2], chain_fault;
static int queue_error;
static uint32_t chain_links, chain_underruns;
static const uint32_t irq0_channels[] = DT_PROP_OR(DT_NODELABEL(dma), irq0_channels, {0});

static unsigned int dma_irq(uint32_t ch)
{
	for (size_t i = 0; i < ARRAY_SIZE(irq0_channels); i++) {
		if (irq0_channels[i] == ch) { return 0; }
	}
	return 1;
}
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
	if (chain_mode) {
		atomic_set(&moved[ch == (uint32_t)channel ? 0 : 1], 1);
		if (status < 0) { atomic_set(&chain_fault, status); }
		k_sem_give(&wave_event);
		return;
	}
	atomic_set(&dma_error, status < 0 ? status : 0);
	atomic_set(&dma_done, 1);
	k_sem_give(&wave_event);
}

static void wave_interrupt(const void *arg)
{
	ARG_UNUSED(arg);
	if (chain_mode) {
		for (unsigned int slot = 0; slot < 2; slot++) {
			if (pio_interrupt_get(pio, slot)) {
				pio_interrupt_clear(pio, slot);
				atomic_set(&wire_done[slot], 1);
				k_sem_give(&wave_event);
			}
		}
		return;
	}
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
	if (chain_mode) {
		pio_set_irq0_source_enabled(pio, pis_interrupt0, false);
		pio_set_irq0_source_enabled(pio, pis_interrupt1, false);
	}
	pio_sm_set_enabled(pio, sm, false);
	active = false;
	queued[0] = queued[1] = false;
	int error = dma_stop(dma_device, channel);
	if (channel2 >= 0) {
		int other = dma_stop(dma_device, channel2);
		if (!error) { error = other; }
	}
	int channels[] = {channel, channel2};
	for (unsigned int n = 0; !error && n < ARRAY_SIZE(channels); n++) {
		if (channels[n] < 0) { continue; }
		for (unsigned int waited = 0; ; waited++) {
			struct dma_status status;
			error = dma_get_status(dma_device, channels[n], &status);
			if (error || !status.busy) { break; }
			if (waited == 1000) { error = -ETIMEDOUT; break; }
			k_busy_wait(1);
		}
	}
	pio_sm_restart(pio, sm);
	pio_interrupt_clear(pio, sm);
	if (chain_mode) { pio_interrupt_clear(pio, 0); pio_interrupt_clear(pio, 1); }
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
	if (channel2 >= 0) { dma_release_channel(dma_device, channel2); }
	pio_remove_program(pio, RPI_PICO_PIO_GET_PROGRAM(wave_engine), offset);
	pio_sm_unclaim(pio, sm);
	sm = channel = channel2 = -1;
	chain_mode = false;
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
	if (config.kind == WAVE_I2C_WRITE) {
		channel2 = dma_request_channel(dma_device, NULL);
		/* The single-channel path remains available if no peer is free. */
		if (channel2 < 0) { channel2 = -1; }
	}
	chain_mode = chain_requested && channel2 >= 0;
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
	if (slot >= ARRAY_SIZE(buffers) || (active && slot == active_slot) || (chain_mode && queued[slot])) { return -EBUSY; }
	int error = wave_build(&config, data, size, sm, &buffers[slot]);
	if (!error && chain_mode) {
		/* Nonblocking, distinct frame flags: the PIO immediately consumes the
		 * next frame already in its FIFO instead of waiting for the CPU. */
		wave_chain_footer(&buffers[slot], slot);
	}
	return error;
}

int wave_pio_prepare_batch(unsigned int slot, const uint8_t *data, size_t size,
	unsigned int frames, const struct program_counter *counter)
{
	if (frames == 1) { return wave_pio_prepare(slot, data, size); }
	if (!chain_mode || slot > 1 || (active && active_slot == slot) || queued[slot]) { return -EBUSY; }
	int error = wave_build_i2c_batch(&config, data, size, sm, &buffers[slot], frames, counter);
	if (!error) { wave_chain_footer(&buffers[slot], slot); }
	return error;
}

static int arm_chain(unsigned int slot)
{
	int ch = slot ? channel2 : channel;
	struct wave_buffer *buffer = &buffers[slot];
	struct dma_block_config block = {
		.source_address = (uintptr_t)buffer->words, .dest_address = (uintptr_t)&pio->txf[sm],
		.block_size = buffer->count * sizeof(uint32_t), .source_addr_adj = DMA_ADDR_ADJ_INCREMENT,
		.dest_addr_adj = DMA_ADDR_ADJ_NO_CHANGE,
	};
	struct dma_config transfer = {
		.channel_direction = MEMORY_TO_PERIPHERAL, .source_data_size = 4, .dest_data_size = 4,
		.source_burst_length = 1, .dest_burst_length = 1, .block_count = 1, .head_block = &block,
		.dma_slot = RPI_PICO_DMA_DREQ_TO_SLOT(pio_get_dreq(pio, sm, true)), .dma_callback = dma_complete,
	};
	int error = dma_config(dma_device, ch, &transfer);
	if (error) { return error; }
	dma_channel_config cfg = dma_channel_get_default_config(ch);
	channel_config_set_transfer_data_size(&cfg, DMA_SIZE_32);
	channel_config_set_read_increment(&cfg, true);
	channel_config_set_write_increment(&cfg, false);
	channel_config_set_dreq(&cfg, pio_get_dreq(pio, sm, true));
	/* A newly published frame has no successor until the producer arms it.
	 * Never trigger an exhausted channel with an old read address. */
	channel_config_set_chain_to(&cfg, ch);
	atomic_clear(&moved[slot]); atomic_clear(&wire_done[slot]);
	dma_irqn_acknowledge_channel(dma_irq(ch), ch);
	dma_channel_configure(ch, &cfg, &pio->txf[sm], buffer->words, buffer->count, false);
	dma_irqn_set_channel_enabled(dma_irq(ch), ch, true);
	queued[slot] = true;
	return 0;
}

int wave_pio_queue(unsigned int slot)
{
	if (!chain_mode) { return 0; }
	if (!active || slot > 1 || slot == active_slot || queued[slot]) { return -EBUSY; }
	int previous = active_slot ? channel2 : channel;
	int ch = slot ? channel2 : channel;
	int error = arm_chain(slot);
	if (!error) {
		/* AL1_CTRL does not trigger the channel. The live DMA's CHAIN_TO is
		 * published only after the peer's address/count/IRQ are fully ready. */
		hw_write_masked(&dma_hw->ch[previous].al1_ctrl,
			ch << DMA_CH0_CTRL_TRIG_CHAIN_TO_LSB, DMA_CH0_CTRL_TRIG_CHAIN_TO_BITS);
		barrier_dmem_fence_full();
		if (!dma_channel_is_busy(previous) && !dma_channel_is_busy(ch) && !atomic_get(&moved[slot])) {
			k_busy_wait(1);
			if (!dma_channel_is_busy(ch) && !atomic_get(&moved[slot])) { error = -EPIPE; }
		}
	}
	if (error) {
		chain_underruns++;
		/* A late producer must not abort the current valid I2C transaction.
		 * The peer never triggered in this case; report after current STOP. */
		queue_error = error;
		queued[slot] = false;
	} else { chain_links++; }
	return error;
}

int wave_pio_start(unsigned int slot)
{
	if (sm < 0) { return -EACCES; }
	if (active || slot >= ARRAY_SIZE(buffers)) { return -EBUSY; }
	struct wave_buffer *buffer = &buffers[slot];
	if (buffer->error || !buffer->count) { return buffer->error ? buffer->error : -EINVAL; }
	if (chain_mode && queued[slot]) {
		/* Hardware already handed this frame over; claim its completion only. */
		active_slot = slot; active = true;
		deadline = sys_timepoint_calc(K_USEC(DIV_ROUND_UP(buffer->cycles, 64U) + 20000U));
		return 0;
	}
	for (unsigned int pin = 0; pin < 2; pin++) {
		if ((wave_open_drain_mask(&config) & (1U << pin)) && !gpio_get(pin)) {
			return -EBUSY; /* Never start a frame on a line already held low. */
		}
	}
	int error;
	if (chain_mode) {
		pio_sm_restart(pio, sm); pio_sm_clear_fifos(pio, sm);
		pio_interrupt_clear(pio, 0); pio_interrupt_clear(pio, 1);
		pio_sm_exec(pio, sm, pio_encode_jmp(offset));
		k_sem_reset(&wave_event); atomic_clear(&chain_fault); queue_error = 0;
		error = arm_chain(slot);
		if (error) { idle(); return error; }
		dma_start_channel_mask(1U << (slot ? channel2 : channel));
		int64_t until = k_uptime_get() + 10;
		while (pio_sm_is_tx_fifo_empty(pio, sm) && k_uptime_get() < until) { k_busy_wait(1); }
		if (pio_sm_is_tx_fifo_empty(pio, sm)) { idle(); return -ETIMEDOUT; }
		pio->fdebug = 1U << (PIO_FDEBUG_TXSTALL_LSB + sm);
		active_slot = slot; active = true;
		deadline = sys_timepoint_calc(K_USEC(DIV_ROUND_UP(buffer->cycles, 64U) + 20000U));
		pio_set_irq0_source_enabled(pio, pis_interrupt0, true);
		pio_set_irq0_source_enabled(pio, pis_interrupt1, true);
		pio_sm_set_enabled(pio, sm, true);
		return 0;
	}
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
	if (chain_mode) {
		while (!atomic_get(&wire_done[active_slot]) || !atomic_get(&moved[active_slot])) {
			error = atomic_get(&chain_fault);
			if (error) { break; }
			if (k_sem_take(&wave_event, sys_timepoint_timeout(deadline))) { error = -ETIMEDOUT; break; }
		}
		if (!error) { error = atomic_get(&chain_fault); }
		if (!error) { error = queue_error; }
		queued[active_slot] = false; active = false;
		/* At a terminal/barrier frame PULL intentionally waits on an empty
		 * FIFO, holding I2C idle. Continuing frames must never starve. */
		if (!error && queued[active_slot ^ 1U] && !atomic_get(&wire_done[active_slot ^ 1U]) &&
		    (pio->fdebug & (1U << (PIO_FDEBUG_TXSTALL_LSB + sm)))) { error = -EPIPE; }
		if (error || !queued[active_slot ^ 1U]) {
			int stopped = idle();
			if (stopped) { error = stopped; }
		}
		return error;
	}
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
bool wave_pio_pending(void) { return chain_mode && (queued[0] || queued[1]); }
bool wave_pio_chained(void) { return chain_mode; }
int wave_pio_dma2(void) { return channel2; }
uint32_t wave_pio_links(void) { return chain_links; }
uint32_t wave_pio_underruns(void) { return chain_underruns; }
int wave_pio_set_chain(bool enabled)
{
	if (active || wave_pio_pending()) { return -EBUSY; }
	if (enabled && (sm < 0 || config.kind != WAVE_I2C_WRITE || channel2 < 0)) { return -ENOTSUP; }
	chain_requested = enabled;
	chain_mode = enabled && sm >= 0 && config.kind == WAVE_I2C_WRITE && channel2 >= 0;
	return 0;
}
