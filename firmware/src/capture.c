/* Fixed 8-channel finite / continuous ring capture, independent of PIO1 output. */
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <zephyr/device.h>
#include <zephyr/drivers/clock_control.h>
#include <zephyr/drivers/dma.h>
#include <zephyr/drivers/misc/pio_rpi_pico/pio_rpi_pico.h>
#include <zephyr/dt-bindings/dma/rpi-pico-dma-rp2350.h>
#include <zephyr/kernel.h>
#include <zephyr/mgmt/mcumgr/mgmt/mgmt.h>
#include <zephyr/mgmt/mcumgr/mgmt/handlers.h>
#include <zephyr/mgmt/mcumgr/smp/smp.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/crc.h>
#include <mgmt/mcumgr/util/zcbor_bulk.h>
#include <zcbor_decode.h>
#include <zcbor_encode.h>
#include <hardware/gpio.h>
#include <hardware/dma.h>
#include "capture.h"
#include "capture_codec.h"
#include "capture_ring.h"
#include "capture_scope.h"
#include "generator.h"

#define CAPTURE_MAX 65536
#define CAPTURE_GROUP 0x5343
#define FIRST_PIN 10
static const struct device *const pio_device = DEVICE_DT_GET(DT_ALIAS(capture_pio));
static const struct device *const dma_device = DEVICE_DT_GET(DT_NODELABEL(dma));
static const struct device *const clock_device = DEVICE_DT_GET(DT_CLOCKS_CTLR(DT_ALIAS(capture_pio)));
/* Finite mode uses the first half as raw data and the second half as its
 * compressed result. Streaming reuses both halves as one 128 KiB ring. */
static uint32_t raw_words[CAPTURE_RING_BYTES / 4];
#define packed ((uint8_t *)raw_words + CAPTURE_MAX)
static uint8_t stream_raw[CAPTURE_BLOCK], stream_packed[CAPTURE_BLOCK];
static struct capture_ring ring;
static struct k_spinlock ring_lock;
static bool ring_mode, scope_mode;
static uint32_t pre_percent;
static struct capture_scope scope;
static atomic_t ring_running;
static uint32_t dma_sequence[2];
static int channel2 = -1;
static const uint32_t irq0_channels[] = DT_PROP_OR(DT_NODELABEL(dma), irq0_channels, {0});

static unsigned int dma_irq(uint32_t ch)
{
	for (size_t i = 0; i < ARRAY_SIZE(irq0_channels); i++) {
		if (irq0_channels[i] == ch) { return 0; }
	}
	return 1;
}
static uint16_t code[6];
static struct pio_program program = {.instructions = code, .length = 6, .origin = -1};
static PIO pio;
static int sm = -1, channel = -1;
static uint32_t offset;
static uint32_t requested_rate, clock_hz, divider256, sample_count, capture_id;
static uint32_t stored_bytes, checksum;
static int last_error;
static bool active, encoded;
static const char *state = "idle";
static const char *trigger_name = "immediate";
static const char *pull_name = "none";
static int trigger_channel = -1;
static int64_t deadline, duration_ms;
static atomic_t dma_done, dma_error;
K_MUTEX_DEFINE(capture_lock);
K_SEM_DEFINE(capture_wake, 0, 1);

/* Stop only on explicit stop or an actual DMA/PIO fault. Ring capacity never
 * stops sampling: the reservation cursor evicts old unread blocks instead. */
static void ring_halt_locked(int error)
{
	atomic_clear(&ring_running);
	if (error) { atomic_set(&dma_error, error); }
	pio_sm_set_enabled(pio, sm, false);
	if (channel >= 0) { dma_stop(dma_device, channel); }
	if (channel2 >= 0) { dma_stop(dma_device, channel2); }
}

static void ring_complete(const struct device *dev, void *user, uint32_t ch, int error)
{
	ARG_UNUSED(dev); ARG_UNUSED(user);
	k_spinlock_key_t key = k_spin_lock(&ring_lock);
	if (!atomic_get(&ring_running)) { k_spin_unlock(&ring_lock, key); return; }
	unsigned int index = ch == (uint32_t)channel ? 0 : 1;
	uint32_t next;
	if (!error && (pio->fdebug & (1U << (PIO_FDEBUG_RXSTALL_LSB + sm)))) {
		error = -EOVERFLOW;
	}
	if (!error) { error = capture_ring_complete(&ring, dma_sequence[index], &next); }
	if (error) {
		ring_halt_locked(error);
	} else {
		dma_sequence[index] = next;
		/* Hardware has already started the peer. Rearm this idle channel without
		 * triggering it; the peer's CHAIN_TO starts it at the next boundary. */
		dma_channel_set_write_addr(ch, (uint8_t *)raw_words + (next % CAPTURE_SLOTS) * CAPTURE_BLOCK, false);
		dma_channel_set_trans_count(ch, CAPTURE_BLOCK / 4, false);
		dma_irqn_set_channel_enabled(dma_irq(ch), ch, true);
	}
	k_spin_unlock(&ring_lock, key);
	k_sem_give(&capture_wake);
}

static void dma_complete(const struct device *dev, void *user, uint32_t ch, int error)
{
	ARG_UNUSED(dev); ARG_UNUSED(user); ARG_UNUSED(ch);
	atomic_set(&dma_error, error < 0 ? error : 0);
	atomic_set(&dma_done, 1);
}

static int release(void)
{
	if (sm < 0) { return 0; }
	pio_sm_set_enabled(pio, sm, false);
	int error = 0;
	int channels[] = {channel, channel2};
	for (size_t n = 0; n < ARRAY_SIZE(channels); n++) {
		int ch = channels[n];
		if (ch < 0) { continue; }
		error = dma_stop(dma_device, ch);
		struct dma_status status;
		for (unsigned int i = 0; error == 0; i++) {
			error = dma_get_status(dma_device, ch, &status);
			if (error || !status.busy) { break; }
			if (i == 1000) { return -ETIMEDOUT; }
			k_busy_wait(1);
		}
		if (error) { return error; }
	}
	for (size_t n = 0; n < ARRAY_SIZE(channels); n++) {
		if (channels[n] >= 0) { dma_release_channel(dma_device, channels[n]); }
	}
	pio_remove_program(pio, &program, offset);
	pio_sm_unclaim(pio, sm);
	sm = channel = channel2 = -1;
	/* Inputs remain high impedance with the selected pulls after acquisition. */
	return 0;
}

static void finish(int error, bool complete)
{
	if (ring_mode && sm >= 0) {
		k_spinlock_key_t key = k_spin_lock(&ring_lock);
		ring_halt_locked(error);
		if (!error) { error = atomic_get(&dma_error); }
		k_spin_unlock(&ring_lock, key);
	}
	int stopped = release();
	if (stopped) { error = stopped; }
	if (!error && complete && scope_mode) {
		uint64_t first = scope.trigger - scope.pre;
		uint64_t oldest = ring.armed > CAPTURE_SLOTS ? (uint64_t)(ring.armed - CAPTURE_SLOTS) * CAPTURE_BLOCK : 0;
		if (first < oldest) { error = -EOVERFLOW; }
		else { capture_rotate((uint8_t *)raw_words, CAPTURE_RING_BYTES, first % CAPTURE_RING_BYTES); }
	}
	last_error = error;
	stored_bytes = 0;
	if (!error && complete && (!ring_mode || scope_mode)) {
		checksum = crc32_ieee((uint8_t *)raw_words, sample_count);
		stored_bytes = capture_pack((uint8_t *)raw_words, sample_count, packed, &encoded);
		state = "done";
	} else {
		state = error ? "error" : "stopped";
	}
	active = false;
	generator_capture_end();
}

/* Sample-domain edge detection retains prehistory at the same uniform timebase.
 * Inspect complete DMA blocks; freezing may be later than the desired end, but
 * only the exact requested window is published after checking it is retained. */
static int scope_process(void)
{
	while (true) {
		k_spinlock_key_t key = k_spin_lock(&ring_lock);
		if (scope.triggered) {
			uint64_t available = (uint64_t)ring.produced * CAPTURE_BLOCK;
			k_spin_unlock(&ring_lock, key);
			return available >= scope.trigger + sample_count - scope.pre ? 1 : 0;
		}
		if (scope.next < ring.consumed) { k_spin_unlock(&ring_lock, key); return -EOVERFLOW; }
		if (scope.next >= ring.produced) { k_spin_unlock(&ring_lock, key); return 0; }
		memcpy(stream_raw, (uint8_t *)raw_words + (scope.next % CAPTURE_SLOTS) * CAPTURE_BLOCK, CAPTURE_BLOCK);
		int error = capture_ring_ack(&ring, scope.next + 1);
		k_spin_unlock(&ring_lock, key);
		if (error) { return error; }
		error = capture_scope_scan(&scope, stream_raw, CAPTURE_BLOCK);
		scope.next++;
		if (error) { return error; }
		state = scope.triggered ? "sampling" : scope.position >= scope.pre ? "armed" : "prefill";
	}
}

static void capture_worker(void *a, void *b, void *c)
{
	ARG_UNUSED(a); ARG_UNUSED(b); ARG_UNUSED(c);
	while (true) {
		k_sem_take(&capture_wake, K_FOREVER);
		while (true) {
			k_mutex_lock(&capture_lock, K_FOREVER);
			if (active) {
				uint32_t stalled = 1U << (PIO_FDEBUG_RXSTALL_LSB + sm);
				if (atomic_get(&dma_error)) {
					finish(atomic_get(&dma_error), false);
				} else if (pio->fdebug & stalled) {
					/* A stalled autopush introduces a gap: never publish it as uniform samples. */
					finish(-EOVERFLOW, false);
				} else if (scope_mode) {
				int result = scope_process();
				if (result < 0) { finish(result, false); }
				else if (result > 0) { finish(0, true); }
			} else if (!ring_mode && atomic_get(&dma_done) && pio_interrupt_get(pio, sm)) {
					finish(0, true);
				} else {
					uint pc = pio_sm_get_pc(pio, sm);
					if (!strcmp(state, "armed") && pc >= offset + 2) {
						state = "sampling";
						deadline = k_uptime_get() + duration_ms + 100;
					}
					if ((!ring_mode || !strcmp(state, "armed")) && k_uptime_get() > deadline) { finish(-ETIMEDOUT, false); }
				}
			}
			bool again = active;
			k_mutex_unlock(&capture_lock);
			if (!again) { break; }
			k_sleep(K_MSEC(1));
		}
	}
}
K_THREAD_DEFINE(capture_thread, 2304, capture_worker, NULL, NULL, NULL, 6, 0, 0);

static int begin(uint32_t rate, uint32_t samples, int trigger, bool rising,
		 uint32_t timeout_ms, int pulls, bool continuous, uint32_t pre)
{
	if (active) { return -EBUSY; }
	int error = generator_capture_begin();
	if (error) { return error; }
	active = true;
	scope_mode = pre != 0; pre_percent = pre;
	ring_mode = continuous || scope_mode;
	capture_ring_init(&ring);
	atomic_clear(&ring_running);
	capture_id++;
	stored_bytes = 0; checksum = 0; last_error = 0; encoded = false;
	requested_rate = rate; sample_count = samples;
	trigger_channel = trigger;
	trigger_name = trigger < 0 ? "immediate" : rising ? "rising" : "falling";
	pull_name = pulls > 0 ? "up" : pulls < 0 ? "down" : "none";
	if (!device_is_ready(pio_device) || !device_is_ready(dma_device)) {
		error = -ENODEV; goto failed;
	}
	pio = pio_rpi_pico_get_pio(pio_device);
	size_t allocated;
	error = pio_rpi_pico_allocate_sm(pio_device, &allocated);
	if (error) { goto failed; }
	/* Two WAITs require an actual edge after arming. First sample follows the edge;
	 * there is no pretrigger history and synchronizer/PIO latency is not zero. */
	code[0] = trigger < 0 || scope_mode ? pio_encode_nop() : pio_encode_wait_gpio(!rising, FIRST_PIN + trigger);
	code[1] = trigger < 0 || scope_mode ? pio_encode_nop() : pio_encode_wait_gpio(rising, FIRST_PIN + trigger);
	code[2] = pio_encode_in(pio_pins, 8) | pio_encode_delay(1);
	code[3] = ring_mode ? pio_encode_jmp(2) : pio_encode_jmp_x_dec(2);
	code[4] = pio_encode_irq_set(false, allocated);
	code[5] = pio_encode_jmp(5);
	if (!pio_can_add_program(pio, &program)) {
		pio_sm_unclaim(pio, allocated); error = -ENOSPC; goto failed;
	}
	offset = pio_add_program(pio, &program);
	sm = allocated;
	channel = dma_request_channel(dma_device, NULL);
	if (channel < 0) { error = channel; goto failed; }
	if (ring_mode) {
		channel2 = dma_request_channel(dma_device, NULL);
		if (channel2 < 0) { error = channel2; goto failed; }
	}
	error = clock_control_get_rate(clock_device,
		(clock_control_subsys_t)DT_CLOCKS_CELL(DT_ALIAS(capture_pio), clk_id), &clock_hz);
	if (error) { goto failed; }
	/* IN with one delay + JMP = three PIO cycles/sample. Round the divider up, never exceed request. */
	divider256 = DIV_ROUND_UP((uint64_t)clock_hz * 256, (uint64_t)rate * 3);
	if (scope_mode) {
		uint64_t wait = DIV_ROUND_UP((uint64_t)clock_hz * 256 * timeout_ms,
			(uint64_t)divider256 * 3 * 1000);
		error = capture_scope_init(&scope, samples, pre, trigger, rising, wait);
		if (error) { goto failed; }
	}
	pio_sm_config config = pio_get_default_sm_config();
	sm_config_set_in_pins(&config, FIRST_PIN);
	sm_config_set_in_shift(&config, true, true, 32);
	sm_config_set_clkdiv_int_frac8(&config, divider256 >> 8, divider256 & 255);
	sm_config_set_wrap(&config, offset, offset + 5);
	pio_sm_init(pio, sm, offset + (trigger < 0 || scope_mode ? 2 : 0), &config);
	pio_sm_put(pio, sm, samples - 1);
	pio_sm_exec(pio, sm, pio_encode_pull(false, true));
	pio_sm_exec(pio, sm, pio_encode_mov(pio_x, pio_osr));
	sm_config_set_fifo_join(&config, PIO_FIFO_JOIN_RX);
	pio_sm_set_config(pio, sm, &config);
	pio_sm_set_pindirs_with_mask(pio, sm, 0, 0xffU << FIRST_PIN);
	for (uint pin = FIRST_PIN; pin < FIRST_PIN + 8; pin++) {
		gpio_set_pulls(pin, pulls > 0, pulls < 0);
		gpio_set_input_enabled(pin, true);
		pio_gpio_init(pio, pin);
	}
	pio_interrupt_clear(pio, sm);
	pio->fdebug = 1U << (PIO_FDEBUG_RXSTALL_LSB + sm);
	struct dma_block_config block = {
		.source_address = (uintptr_t)&pio->rxf[sm], .dest_address = (uintptr_t)raw_words,
		.block_size = samples, .source_addr_adj = DMA_ADDR_ADJ_NO_CHANGE,
		.dest_addr_adj = DMA_ADDR_ADJ_INCREMENT,
	};
	struct dma_config transfer = {
		.channel_direction = PERIPHERAL_TO_MEMORY, .source_data_size = 4, .dest_data_size = 4,
		.source_burst_length = 1, .dest_burst_length = 1, .block_count = 1, .head_block = &block,
		.dma_slot = RPI_PICO_DMA_DREQ_TO_SLOT(pio_get_dreq(pio, sm, false)),
		.dma_callback = dma_complete,
	};
	atomic_set(&dma_done, 0); atomic_set(&dma_error, 0);
	if (ring_mode) {
		/* Keep Zephyr's allocator and IRQ dispatcher so Wi-Fi and the output
		 * engine retain their own DMA channels. SDK registers supply CHAIN_TO,
		 * which this Zephyr driver's single-block API does not expose. */
		transfer.dma_callback = ring_complete;
		block.block_size = CAPTURE_BLOCK;
		int channels[] = {channel, channel2};
		for (unsigned int n = 0; n < 2; n++) {
			error = dma_config(dma_device, channels[n], &transfer);
			if (error) { goto failed; }
			dma_channel_config config = dma_channel_get_default_config(channels[n]);
			channel_config_set_transfer_data_size(&config, DMA_SIZE_32);
			channel_config_set_read_increment(&config, false);
			channel_config_set_write_increment(&config, true);
			channel_config_set_dreq(&config, pio_get_dreq(pio, sm, false));
			channel_config_set_chain_to(&config, channels[1 - n]);
			dma_sequence[n] = n;
			dma_channel_configure(channels[n], &config,
				(uint8_t *)raw_words + n * CAPTURE_BLOCK, &pio->rxf[sm], CAPTURE_BLOCK / 4, false);
			dma_irqn_acknowledge_channel(dma_irq(channels[n]), channels[n]);
			dma_irqn_set_channel_enabled(dma_irq(channels[n]), channels[n], true);
		}
		atomic_set(&ring_running, 1);
		dma_start_channel_mask(1U << channel);
	} else {
		error = dma_config(dma_device, channel, &transfer);
		if (!error) { error = dma_start(dma_device, channel); }
		if (error) { goto failed; }
	}
	duration_ms = DIV_ROUND_UP((uint64_t)samples * divider256 * 3 * 1000,
				 (uint64_t)clock_hz * 256);
	state = scope_mode ? "prefill" : trigger < 0 ? "sampling" : "armed";
	deadline = k_uptime_get() + (trigger < 0 ? duration_ms + 100 : timeout_ms);
	pio_sm_clkdiv_restart(pio, sm);
	pio_sm_set_enabled(pio, sm, true);
	k_sem_give(&capture_wake);
	return 0;
failed:
	finish(error, false);
	return error;
}

int capture_stop(void)
{
	k_mutex_lock(&capture_lock, K_FOREVER);
	int error = 0;
	if (active) { finish(0, false); error = last_error; }
	k_mutex_unlock(&capture_lock);
	return error;
}

void capture_status(const struct shell *shell)
{
	k_mutex_lock(&capture_lock, K_FOREVER);
	shell_print(shell, "capture=%s capture_id=%u capture_error=%d capture_channels=8 capture_pins=GP10-GP17",
		    state, capture_id, last_error);
	shell_print(shell, "capture_rate=%u capture_clock=%u capture_div256=%u capture_cycles=3 capture_samples=%u capture_bytes=%u capture_codec=%s capture_crc=%u",
		    requested_rate, clock_hz, divider256, sample_count, stored_bytes,
		    encoded ? "rle8" : "raw8", checksum);
	shell_print(shell, "capture_trigger=%s capture_trigger_channel=%d capture_pull=%s capture_pio=2 capture_sm=%d capture_dma=%d capture_max=65536",
		    trigger_name, trigger_channel, pull_name, sm, channel);
	k_spinlock_key_t key = k_spin_lock(&ring_lock);
	struct capture_ring snapshot = ring;
	k_spin_unlock(&ring_lock, key);
	shell_print(shell, "capture_mode=%s capture_ring_bytes=%u capture_block=%u capture_produced=%u capture_consumed=%u capture_queued=%u capture_dma2=%d capture_policy=overwrite capture_overwritten_blocks=%u",
		scope_mode ? "scope" : ring_mode ? "ring" : "finite", CAPTURE_RING_BYTES, CAPTURE_BLOCK,
		snapshot.produced, snapshot.consumed, snapshot.produced - snapshot.consumed, channel2, snapshot.overwritten);
	shell_print(shell, "capture_pre_percent=%u capture_trigger_index=%u", pre_percent, scope_mode ? scope.pre : 0);
	k_mutex_unlock(&capture_lock);
}

static bool integer(const char *text, uint32_t *value)
{
	char *end;
	if (!text[0] || text[0] == '-') { return false; }
	unsigned long parsed = strtoul(text, &end, 10);
	if (*end || parsed > UINT32_MAX) { return false; }
	*value = parsed;
	return true;
}
static bool rate_supported(uint32_t rate)
{
	static const uint32_t rates[] = {1000, 2000, 5000, 10000, 20000, 50000, 100000,
		200000, 500000, 1000000, 2000000, 5000000, 10000000};
	for (size_t i = 0; i < ARRAY_SIZE(rates); i++) {
		if (rate == rates[i]) { return true; }
	}
	return false;
}

static int cmd_start(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	uint32_t rate, samples, timeout;
	int trigger = -1;
	bool rising = true;
	int pulls = !strcmp(argv[6], "up") ? 1 : !strcmp(argv[6], "down") ? -1 : 0;
	if (strcmp(argv[3], "immediate")) {
		uint32_t index;
		if (!integer(argv[4], &index) || index > 7 ||
		    (strcmp(argv[3], "rising") && strcmp(argv[3], "falling"))) { goto invalid; }
		trigger = index; rising = !strcmp(argv[3], "rising");
	}
	if (!integer(argv[1], &rate) || !rate_supported(rate) ||
	    !integer(argv[2], &samples) || samples < 4 || samples > CAPTURE_MAX || samples % 4 ||
	    !integer(argv[5], &timeout) || timeout < 100 || timeout > 60000 ||
	    (strcmp(argv[6], "none") && !pulls)) { goto invalid; }
	k_mutex_lock(&capture_lock, K_FOREVER);
	int error = begin(rate, samples, trigger, rising, timeout, pulls, false, 0);
	k_mutex_unlock(&capture_lock);
	if (error) { shell_error(shell, "Capture start rejected: %d", error); return error; }
	shell_print(shell, "accepted=capture"); capture_status(shell); return 0;
invalid:
	shell_error(shell, "Capture start rejected: invalid preset rate/count/trigger/pull"); return -EINVAL;
}
static int cmd_stream(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	uint32_t rate, timeout, index;
	int trigger = -1;
	bool rising = !strcmp(argv[2], "rising");
	int pulls = !strcmp(argv[5], "up") ? 1 : !strcmp(argv[5], "down") ? -1 : 0;
	if (!integer(argv[1], &rate) || !rate_supported(rate) || rate > 20000 ||
	    !integer(argv[3], &index) || index > 7 ||
	    (!rising && strcmp(argv[2], "falling") && strcmp(argv[2], "immediate")) ||
	    !integer(argv[4], &timeout) || timeout < 100 || timeout > 60000 ||
	    (strcmp(argv[5], "none") && !pulls)) {
		shell_error(shell, "Capture stream rejected: invalid preset rate (1..20 kS/s)/trigger/pull");
		return -EINVAL;
	}
	if (strcmp(argv[2], "immediate")) { trigger = index; }
	k_mutex_lock(&capture_lock, K_FOREVER);
	int error = begin(rate, 0, trigger, rising, timeout, pulls, true, 0);
	k_mutex_unlock(&capture_lock);
	if (error) { shell_error(shell, "Capture stream rejected: %d", error); return error; }
	shell_print(shell, "accepted=capture"); capture_status(shell); return 0;
}
static int cmd_scope(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	uint32_t rate, samples, pre, index, timeout;
	bool rising = !strcmp(argv[4], "rising");
	int pulls = !strcmp(argv[7], "up") ? 1 : !strcmp(argv[7], "down") ? -1 : 0;
	struct capture_scope check;
	if (!integer(argv[1], &rate) || !rate_supported(rate) || rate > 1000000 ||
	    !integer(argv[2], &samples) || !integer(argv[3], &pre) ||
	    !integer(argv[5], &index) || index > 7 || (!rising && strcmp(argv[4], "falling")) ||
	    !integer(argv[6], &timeout) || timeout < 100 || timeout > 60000 ||
	    (strcmp(argv[7], "none") && !pulls) ||
	    capture_scope_init(&check, samples, pre, index, rising, 1)) {
		shell_error(shell, "Capture scope rejected: invalid rate/count/pretrigger/edge/pull");
		return -EINVAL;
	}
	k_mutex_lock(&capture_lock, K_FOREVER);
	int error = begin(rate, samples, index, rising, timeout, pulls, false, pre);
	k_mutex_unlock(&capture_lock);
	if (error) { shell_error(shell, "Capture scope rejected: %d", error); return error; }
	shell_print(shell, "accepted=capture"); capture_status(shell); return 0;
}
static int cmd_status(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc); ARG_UNUSED(argv); capture_status(shell); return 0;
}
static int cmd_stop(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc); ARG_UNUSED(argv);
	int error = capture_stop();
	if (error) { shell_error(shell, "Capture stop rejected: %d", error); return error; }
	capture_status(shell); return 0;
}
static const struct shell_static_entry capture_entries[] = {
	SHELL_CMD_ARG(start, NULL, "<rate Hz> <samples multiple of 4> <immediate|rising|falling> <channel 0..7> <timeout ms> <none|up|down>", cmd_start, 7, 0),
	SHELL_CMD_ARG(scope, NULL, "<rate> <samples> <pre 10|50 percent> <rising|falling> <channel> <timeout ms> <pull>", cmd_scope, 8, 0),
	SHELL_CMD_ARG(stream, NULL, "<rate 1..20 kS/s preset> <immediate|rising|falling> <channel> <timeout ms> <none|up|down>", cmd_stream, 6, 0),
	SHELL_CMD_ARG(status, NULL, "Show capture state and stored result", cmd_status, 1, 0),
	SHELL_CMD_ARG(stop, NULL, "Stop capture only; output continues", cmd_stop, 1, 0),
	SHELL_SUBCMD_SET_END
};
const union shell_cmd_entry signals_capture_commands = {.entry = capture_entries};

/* SMP binary result reads share the existing USB transport, without HEX expansion. */
static int read_data(struct smp_streamer *ctxt)
{
	uint32_t id = UINT32_MAX, off = UINT32_MAX, length = 0;
	size_t decoded;
	struct zcbor_map_decode_key_val keys[] = {
		ZCBOR_MAP_DECODE_KEY_DECODER("id", zcbor_uint32_decode, &id),
		ZCBOR_MAP_DECODE_KEY_DECODER("off", zcbor_uint32_decode, &off),
		ZCBOR_MAP_DECODE_KEY_DECODER("len", zcbor_uint32_decode, &length),
	};
	if (zcbor_map_decode_bulk(ctxt->reader->zs, keys, ARRAY_SIZE(keys), &decoded) ||
	    decoded != 3 || !length || length > 2048) { return MGMT_ERR_EINVAL; }
	k_mutex_lock(&capture_lock, K_FOREVER);
	if (active) { k_mutex_unlock(&capture_lock); return MGMT_ERR_EBUSY; }
	if (strcmp(state, "done") || id != capture_id || off >= stored_bytes) {
		k_mutex_unlock(&capture_lock); return MGMT_ERR_EINVAL;
	}
	length = MIN(length, stored_bytes - off);
	zcbor_state_t *zse = ctxt->writer->zs;
	bool ok = zcbor_tstr_put_lit(zse, "id") && zcbor_uint32_put(zse, capture_id) &&
		zcbor_tstr_put_lit(zse, "off") && zcbor_uint32_put(zse, off) &&
		zcbor_tstr_put_lit(zse, "data") && zcbor_bstr_encode_ptr(zse, packed + off, length);
	k_mutex_unlock(&capture_lock);
	return ok ? MGMT_ERR_EOK : MGMT_ERR_EMSGSIZE;
}
/* Return the next retained block. While it is retained, retry is idempotent.
 * An overwritten request advances to the oldest safe block and reports the
 * exact sequence gap relative to the request, not an inferred time delay. */
static int read_stream(struct smp_streamer *ctxt)
{
	uint32_t id = UINT32_MAX, ack = UINT32_MAX;
	size_t decoded;
	struct zcbor_map_decode_key_val keys[] = {
		ZCBOR_MAP_DECODE_KEY_DECODER("id", zcbor_uint32_decode, &id),
		ZCBOR_MAP_DECODE_KEY_DECODER("ack", zcbor_uint32_decode, &ack),
	};
	if (zcbor_map_decode_bulk(ctxt->reader->zs, keys, ARRAY_SIZE(keys), &decoded) || decoded != 2) {
		return MGMT_ERR_EINVAL;
	}
	k_mutex_lock(&capture_lock, K_FOREVER);
	if (!ring_mode || scope_mode || id != capture_id) { k_mutex_unlock(&capture_lock); return MGMT_ERR_EINVAL; }
	k_spinlock_key_t key = k_spin_lock(&ring_lock);
	if (capture_ring_ack(&ring, ack)) {
		k_spin_unlock(&ring_lock, key); k_mutex_unlock(&capture_lock); return MGMT_ERR_EINVAL;
	}
	uint32_t sequence = ring.consumed, queued = ring.produced - ring.consumed;
	uint32_t overwritten = ring.overwritten;
	if (queued) {
		memcpy(stream_raw, (uint8_t *)raw_words + (sequence % CAPTURE_SLOTS) * CAPTURE_BLOCK, CAPTURE_BLOCK);
	}
	int error = atomic_get(&dma_error);
	k_spin_unlock(&ring_lock, key);
	bool rle = false;
	size_t size = queued ? capture_pack(stream_raw, CAPTURE_BLOCK, stream_packed, &rle) : 0;
	uint32_t crc = queued ? crc32_ieee(stream_raw, CAPTURE_BLOCK) : 0;
	const char *status = error ? "error" : state;
	zcbor_state_t *zse = ctxt->writer->zs;
	bool ok = zcbor_tstr_put_lit(zse, "id") && zcbor_uint32_put(zse, capture_id) &&
		zcbor_tstr_put_lit(zse, "seq") && zcbor_uint32_put(zse, sequence) &&
		zcbor_tstr_put_lit(zse, "first") && zcbor_uint64_put(zse, (uint64_t)sequence * CAPTURE_BLOCK) &&
		zcbor_tstr_put_lit(zse, "lost") && zcbor_uint32_put(zse, sequence - ack) &&
		zcbor_tstr_put_lit(zse, "overwritten") && zcbor_uint32_put(zse, overwritten) &&
		zcbor_tstr_put_lit(zse, "data") && zcbor_bstr_encode_ptr(zse, stream_packed, size) &&
		zcbor_tstr_put_lit(zse, "codec") && zcbor_tstr_put_term(zse, rle ? "rle8" : "raw8", 5) &&
		zcbor_tstr_put_lit(zse, "crc") && zcbor_uint32_put(zse, crc) &&
		zcbor_tstr_put_lit(zse, "clock") && zcbor_uint32_put(zse, clock_hz) &&
		zcbor_tstr_put_lit(zse, "div256") && zcbor_uint32_put(zse, divider256) &&
		zcbor_tstr_put_lit(zse, "rate") && zcbor_uint32_put(zse, requested_rate) &&
		zcbor_tstr_put_lit(zse, "state") && zcbor_tstr_put_term(zse, status, 10) &&
		zcbor_tstr_put_lit(zse, "error") && zcbor_int32_put(zse, error ? error : last_error) &&
		zcbor_tstr_put_lit(zse, "queued") && zcbor_uint32_put(zse, queued);
	k_mutex_unlock(&capture_lock);
	return ok ? MGMT_ERR_EOK : MGMT_ERR_EMSGSIZE;
}
static const struct mgmt_handler capture_handlers[] = {{.mh_read = read_data}, {.mh_read = read_stream}};
static struct mgmt_group capture_group = {
	.mg_handlers = capture_handlers, .mg_handlers_count = ARRAY_SIZE(capture_handlers),
	.mg_group_id = CAPTURE_GROUP,
};
static void register_capture(void) { mgmt_register_group(&capture_group); }
MCUMGR_HANDLER_DEFINE(signals_capture, register_capture);
