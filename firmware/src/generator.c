#include <errno.h>
#include <string.h>

#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/i2c.h>
#include <zephyr/drivers/pinctrl.h>
#include <zephyr/drivers/spi.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/mgmt/mcumgr/grp/img_mgmt/img_mgmt.h>
#include <zephyr/mgmt/mcumgr/mgmt/callbacks.h>
#include <zephyr/mgmt/mcumgr/grp/img_mgmt/img_mgmt_callbacks.h>
#include <zephyr/mgmt/mcumgr/mgmt/mgmt.h>
#include <zephyr/sys/util.h>
#include <zephyr/sys/printk.h>
#include <hardware/gpio.h>

#include "generator.h"
#include "i2c_scope.h"
#include "program.h"
#include "serial_pio.h"
#include "wave_pio.h"
#include "modbus_frame.h"

#define FRAME_MAX 256
#define I2C_NODE DT_NODELABEL(i2c0)

PINCTRL_DT_DEFINE(I2C_NODE);

static const struct device *const i2c_output = DEVICE_DT_GET(I2C_NODE);
static const struct device *const control = DEVICE_DT_GET(DT_CHOSEN(zephyr_shell_uart));
static const struct device *const gpio = DEVICE_DT_GET(DT_NODELABEL(gpio0));
static const struct pinctrl_dev_config *const i2c_pins = PINCTRL_DT_DEV_CONFIG_GET(I2C_NODE);

enum protocol_mode { MODE_NONE, MODE_UART, MODE_SPI, MODE_I2C, MODE_WAVE, MODE_MODBUS };
static enum protocol_mode mode;
static bool capture_active;
static const char *const mode_names[] = {"none", "uart", "spi", "i2c", "wave", "modbus"};

K_MUTEX_DEFINE(state_lock);
K_MUTEX_DEFINE(status_output_lock);
static char status_text[2048];
K_SEM_DEFINE(start_signal, 0, 1);
K_SEM_DEFINE(stopped, 0, 1);
K_SEM_DEFINE(delay_wake, 0, 1);

static bool configured;
static bool running;
static bool stop_requested;
static bool loop;
static bool standalone;
static bool updating;
static bool image_writing;
static bool upload_in_progress;
static int last_error;
static struct uart_config config;
static uint32_t spi_frequency;
static unsigned int spi_mode;
static struct wave_config wave_config;
static uint32_t modbus_baud;
static uint8_t modbus_packet[256];
static uint8_t last_rx[FRAME_MAX];
static size_t last_rx_size;
static uint32_t i2c_frequency;
static uint16_t i2c_address;
static bool scope_enabled;
static uint32_t scope_hz;
static uint32_t scope_nacks;
static uint32_t scope_acks;
static uint32_t scope_errors;
static uint8_t frame[FRAME_MAX];
static size_t frame_size;
static uint32_t gap_ms;
static uint32_t frames_sent;
static uint64_t bytes_sent;
static uint32_t attempts;
static bool counter_enabled;
static uint8_t counter_offset;
static uint8_t counter_width;
static bool counter_big_endian;
static int32_t counter_step;
static uint32_t wave_prefetch_hits;
static uint32_t wave_prefetch_ready;
static struct program flow;
enum program_state { FLOW_EMPTY, FLOW_READY, FLOW_RUNNING, FLOW_DONE, FLOW_STOPPED, FLOW_ERROR };
static enum program_state flow_state;
static const char *const flow_state_names[] = {"empty", "ready", "running", "done", "stopped", "error"};

static void clear_program(void)
{
	flow.size = 0;
	program_rewind(&flow);
	flow_state = FLOW_EMPTY;
}

static uint32_t counter_value(void)
{
	uint32_t value = 0;

	for (unsigned int i = 0; i < counter_width; i++) {
		unsigned int index = counter_big_endian ? i : counter_width - i - 1;

		value = (value << 8) | frame[counter_offset + index];
	}
	return value;
}

static void counter_advance(void)
{
	const struct program_counter counter = {counter_offset, counter_width, counter_big_endian, counter_step};
	program_advance_counter(frame, &counter);
}

static int release_pins(void)
{
	int error = wave_pio_release();

	if (error == 0) {
		error = serial_pio_release();
	}

	if (error == 0) {
		error = i2c_scope_release();
	}

	if (error != 0) {
		return error;
	}
	for (unsigned int pin = 0; pin < 4; pin++) {
		int error = gpio_pin_configure(gpio, pin, GPIO_DISCONNECTED);

		if (error != 0) {
			return error;
		}
	}
	return 0;
}

/* Caller holds state_lock; only mode explicitly switches an existing owner. */
static int select_mode(enum protocol_mode requested)
{
	if (running || updating) {
		return -EBUSY;
	}
	if (mode != MODE_NONE && mode != requested) {
		return -EACCES;
	}
	mode = requested;
	return 0;
}

static int command_mode(const char *name)
{
	for (size_t i = MODE_UART; i <= MODE_MODBUS; i++) {
		if (strcmp(name, mode_names[i]) == 0) {
			return i;
		}
	}
	return MODE_NONE;
}

static bool control_connected(void)
{
	uint32_t dtr = 0;

	return uart_line_ctrl_get(control, UART_LINE_CTRL_DTR, &dtr) == 0 && dtr != 0;
}

struct wave_prefetch {
	bool ready;
	unsigned int slot, frames;
	size_t size;
	uint8_t data[FRAME_MAX];
};

static int transmit_wave(struct wave_prefetch *next, uint32_t *sent)
{
	bool reuse = next->ready && next->size == frame_size && !memcmp(next->data, frame, frame_size);
	unsigned int slot = reuse ? next->slot : 0;
	k_mutex_lock(&state_lock, K_FOREVER);
	const struct program_counter counter = {counter_offset, counter_width, counter_big_endian, counter_step};
	bool scripted = flow_state == FLOW_RUNNING;
	bool simple = scripted && (flow.size == 2 || flow.size == 3) && flow.pc == 1 &&
		flow.instructions[0].op == PROGRAM_SEND &&
		flow.instructions[flow.size - 1].op == PROGRAM_JUMP && !flow.instructions[flow.size - 1].argument &&
		(flow.size == 2 || flow.instructions[1].op == PROGRAM_STEP);
	bool batch = wave_pio_chained() && wave_config.kind == WAVE_I2C_WRITE &&
		(simple || (!scripted && loop && !gap_ms));
	bool advance = counter_enabled && (!scripted || (simple && flow.size == 3));
	unsigned int available = simple && flow.instructions[flow.size - 1].count ?
		flow.remaining[flow.size - 1] + 1 : UINT32_MAX;
	unsigned int limit = batch ? wave_i2c_batch_limit(&wave_config, frame_size) : 1;
	unsigned int frames = reuse ? next->frames : MIN(limit, available);
	k_mutex_unlock(&state_lock);
	next->ready = false;
	int error = reuse ? 0 : wave_pio_prepare_batch(slot, frame, frame_size, frames, advance ? &counter : NULL);
	if (error) { return error; }
	error = wave_pio_start(slot);
	if (error) { return error; }

	/* Preview only. Actual PC/counter commits follow completed wire output.
	 * Simple loops pack up to 16 ms/16 frames into each existing buffer so
	 * cooperative network/USB tasks cannot exhaust a one-frame lookahead. */
	k_mutex_lock(&state_lock, K_FOREVER);
	if (reuse) { wave_prefetch_hits++; }
	bool prepare = false;
	next->frames = 1;
	if (!stop_requested) {
		if (batch) {
			prepare = available > frames;
			memcpy(next->data, frame, frame_size);
			if (advance) {
				for (unsigned int n = 0; n < frames; n++) { program_advance_counter(next->data, &counter); }
			}
			next->frames = MIN(limit, available - frames);
		} else if (scripted) {
			prepare = program_preview_send(&flow, frame, frame_size,
				counter_enabled ? &counter : NULL, next->data);
		} else if (loop && !gap_ms) {
			memcpy(next->data, frame, frame_size);
			if (counter_enabled) { program_advance_counter(next->data, &counter); }
			prepare = true;
		}
	}
	next->size = frame_size;
	k_mutex_unlock(&state_lock);
	if (prepare && !wave_pio_prepare_batch(slot ^ 1U, next->data, next->size,
			next->frames, advance ? &counter : NULL)) {
		next->slot = slot ^ 1U;
		next->ready = wave_pio_queue(next->slot) == 0;
		k_mutex_lock(&state_lock, K_FOREVER);
		wave_prefetch_ready++;
		k_mutex_unlock(&state_lock);
	}
	error = wave_pio_finish();
	if (!error) {
		k_mutex_lock(&state_lock, K_FOREVER);
		for (unsigned int n = 1; n < frames; n++) {
			if (scripted) {
				const struct program_instruction *instruction;
				do {
					instruction = program_next(&flow);
					if (instruction->op == PROGRAM_STEP) { counter_advance(); }
				} while (instruction->op != PROGRAM_SEND);
			} else if (counter_enabled) { counter_advance(); }
		}
		*sent = frames;
		k_mutex_unlock(&state_lock);
	}
	return error;
}

static int transmit_frame(enum protocol_mode current, uint8_t *rx, struct wave_prefetch *next, uint32_t *sent)
{
	if (current == MODE_WAVE) {
		return transmit_wave(next, sent);
	}
	if (current == MODE_MODBUS) {
		int count = modbus_frame(frame, frame_size, modbus_packet);
		if (count < 0) {
			return count;
		}
		uint32_t silence = modbus_silence_ms(modbus_baud);
		k_sleep(K_MSEC(silence));
		int error = serial_pio_transfer(modbus_packet, rx, count);
		k_sleep(K_MSEC(silence));
		return error;
	}
	if (current == MODE_UART || current == MODE_SPI) {
		return serial_pio_transfer(frame, rx, frame_size);
	}
	return scope_enabled ? i2c_scope_address(i2c_address, scope_hz) :
			       i2c_write(i2c_output, frame, frame_size, i2c_address);
}

static void sender(void *a, void *b, void *c)
{
	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	uint8_t rx[FRAME_MAX];

	while (true) {
		k_sem_take(&start_signal, K_FOREVER);
		struct wave_prefetch next = {0};
		unsigned int no_io = 0;
		while (true) {
			k_mutex_lock(&state_lock, K_FOREVER);
			if (!standalone && !control_connected()) { stop_requested = true; }
			/* A chained successor may already be on the wire. Drain the one
			 * published frame and execute its intervening control instructions;
			 * stop_requested prevents publishing any further successor. */
			if (stop_requested && !wave_pio_pending()) {
				running = false;
				if (flow_state == FLOW_RUNNING) {
					flow_state = FLOW_STOPPED;
				}
				k_sem_give(&stopped);
				k_mutex_unlock(&state_lock);
				break;
			}
			enum protocol_mode current = mode;
			bool scripted = flow_state == FLOW_RUNNING;
			bool transfer = true;
			uint32_t wait_ms = gap_ms;

			if (scripted) {
				const struct program_instruction *instruction = program_next(&flow);

				if (instruction == NULL) {
					flow_state = FLOW_DONE;
					stop_requested = true;
					k_mutex_unlock(&state_lock);
					continue;
				}
				transfer = instruction->op == PROGRAM_SEND;
				wait_ms = instruction->op == PROGRAM_WAIT ? instruction->argument : 0;
				if (instruction->op == PROGRAM_STEP) {
					counter_advance();
				} else if (instruction->op == PROGRAM_DATA) {
					memcpy(frame, instruction->data, frame_size);
				}
			}

			if (transfer) {
				attempts++;
			}
			k_mutex_unlock(&state_lock);
			uint32_t sent = 1;
			int error = transfer ? transmit_frame(current, rx, &next, &sent) : 0;

			k_mutex_lock(&state_lock, K_FOREVER);
			if (transfer && current == MODE_I2C && scope_enabled) {
				/* Diagnostic address attempts are not payload transactions. */
				last_error = error;
				if (error == -ENXIO) {
					scope_nacks++;
				} else if (error == 0) {
					scope_acks++;
				} else {
					scope_errors++;
					stop_requested = true;
					if (scripted) {
						flow_state = FLOW_ERROR;
					}
				}
			} else if (transfer && error != 0) {
				last_error = error;
				stop_requested = true;
				if (scripted) {
					flow_state = FLOW_ERROR;
				}
			} else if (transfer) {
				frames_sent += sent;
				attempts += sent - 1;
				bytes_sent += frame_size * sent;
				if (current == MODE_SPI) {
					memcpy(last_rx, rx, frame_size);
					last_rx_size = frame_size;
				}
				if (counter_enabled && !scripted) {
					counter_advance();
				}
			}
			if (!scripted && !loop) {
				stop_requested = true;
			}
			/* Only instruction-only loops need a periodic CPU budget. Normal
			 * SEND/STEP/JUMP paths have no artificial per-instruction delay. */
			bool backoff = scripted && !transfer && !wait_ms && ++no_io == 256;
			if (transfer || wait_ms || backoff) { no_io = 0; }
			k_timepoint_t deadline = sys_timepoint_calc(K_MSEC(wait_ms));

			k_mutex_unlock(&state_lock);
			if (backoff) { k_sem_take(&delay_wake, K_USEC(100)); }
			while (wait_ms) {
				k_mutex_lock(&state_lock, K_FOREVER);
				bool done = stop_requested || (!standalone && !control_connected());

				k_mutex_unlock(&state_lock);
				if (done || sys_timepoint_expired(deadline)) {
					break;
				}
				k_sem_take(&delay_wake, sys_timepoint_timeout(deadline));
			}
		}
	}
}

K_THREAD_DEFINE(sender_thread, 3072, sender, NULL, NULL, NULL, 2, 0, 0);

/* Share only the flash/reboot gate. Output and capture may run concurrently. */
int generator_capture_begin(void)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = updating || capture_active ? -EBUSY : 0;
	if (!error) { capture_active = true; }
	k_mutex_unlock(&state_lock);
	return error;
}
void generator_capture_end(void)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	capture_active = false;
	k_mutex_unlock(&state_lock);
}

int generator_stop(void)
{
	k_mutex_lock(&state_lock, K_FOREVER);
	if (!running) {
		k_mutex_unlock(&state_lock);
		return 0;
	}
	stop_requested = true;
	k_sem_give(&delay_wake);
	k_mutex_unlock(&state_lock);
	/* At 1200 baud, the largest 8E2 frame takes under 2.6 seconds. */
	return k_sem_take(&stopped, K_SECONDS(4));
}

void generator_status(const struct shell *shell)
{
	/* Format under state_lock, then release it before USB backpressure.
	 * The second mutex owns only the shared text buffer, never the sender. */
	k_mutex_lock(&status_output_lock, K_FOREVER);
	size_t used = 0;
#define STATUS(fmt, ...) do { \
	size_t space = sizeof(status_text) - used; \
	if (space > 1) { \
		int count = snprintk(status_text + used, space, fmt "\n", ##__VA_ARGS__); \
		used += MIN((size_t)MAX(count, 0), space - 1); \
	} \
} while (0)
	k_mutex_lock(&state_lock, K_FOREVER);
	const char *state = updating ? "updating" : running ? "running" :
			    configured ? "configured" : "idle";

	STATUS("output=%s mode=%s frame_bytes=%u frames_sent=%u bytes_sent=%llu error=%d",
		    state, mode_names[mode], (unsigned int)frame_size,
		    frames_sent, (unsigned long long)bytes_sent, last_error);
	STATUS("attempts=%u loop=%u gap_ms=%u", attempts, (unsigned int)loop, gap_ms);
	STATUS("standalone=%s", standalone ? "on" : "off");
	STATUS("program=%s program_steps=%u program_pc=%u program_executed=%llu",
		    flow_state_names[flow_state], (unsigned int)flow.size,
		    (unsigned int)flow.pc, (unsigned long long)flow.executed);
	if (counter_enabled) {
		STATUS("counter=on offset=%u width=%u order=%s step=%ld next=0x%08x",
			    counter_offset, counter_width, counter_big_endian ? "be" : "le",
			    (long)counter_step, counter_value());
	} else {
		STATUS("counter=off");
	}
	if (configured && mode == MODE_UART) {
		char parity = config.parity == UART_CFG_PARITY_NONE ? 'N' :
			      config.parity == UART_CFG_PARITY_EVEN ? 'E' : 'O';

		STATUS("baud=%u bits=%u parity=%c stop=%u loop=%u gap_ms=%u",
			    config.baudrate, config.data_bits + 5, parity,
			    config.stop_bits == UART_CFG_STOP_BITS_2 ? 2U : 1U,
			    (unsigned int)loop, gap_ms);
	} else if (configured && mode == MODE_SPI) {
		STATUS("hz=%u spi_mode=%u bits=8 order=MSB cs_active=low miso=GP0 cs=GP1 sck=GP2 mosi=GP3 rx_bytes=%u",
			    spi_frequency, spi_mode,
			    (unsigned int)last_rx_size);
	} else if (configured && mode == MODE_I2C) {
		STATUS("hz=%u address=0x%02x address_bits=7 sda=GP0 scl=GP1 ack=required",
			    i2c_frequency, i2c_address);
		STATUS("sda_level=%u scl_level=%u internal_pullups=%s",
			    (unsigned int)gpio_get(0), (unsigned int)gpio_get(1),
			    gpio_is_pulled_up(0) && gpio_is_pulled_up(1) ? "on" : "off");
		STATUS("backend=%s scope_hz=%u scope_nacks=%u scope_acks=%u scope_errors=%u trigger=%s",
			    scope_enabled ? "pio-address-scope" : "hardware-i2c",
			    scope_enabled ? scope_hz : 0U, scope_nacks, scope_acks, scope_errors,
			    scope_enabled ? "GP2" : "none");
		if (scope_enabled) {
			STATUS("scope_pio=1 scope_sm=%d scope_dma=%d",
				    i2c_scope_state_machine(), i2c_scope_dma_channel());
		}
	}
	if (configured && mode == MODE_WAVE) {
		STATUS("wave_chain=%s wave_dma2=%d wave_chain_links=%u wave_chain_underruns=%u",
			    wave_pio_chained() ? "on" : "off", wave_pio_dma2(),
			    wave_pio_links(), wave_pio_underruns());
		STATUS("wave_buffers=2 wave_completion=pio-irq wave_prefetch_ready=%u wave_prefetch_hits=%u",
			    wave_prefetch_ready, wave_prefetch_hits);
		STATUS("backend=pio-wave protocol=%s rate=%u option=%u wave_pio=1 wave_sm=%d wave_dma=%d wave_words=%u wave_cycles=%llu",
			    wave_name(wave_config.kind), wave_config.rate, wave_config.option,
			    wave_pio_sm(), wave_pio_dma(), (unsigned int)wave_pio_words(),
			    (unsigned long long)wave_pio_cycles());
		if (wave_config.kind == WAVE_I2C_WRITE || wave_config.kind == WAVE_ONEWIRE ||
		    wave_config.kind == WAVE_CAN || wave_config.kind == WAVE_PS2 ||
		    wave_config.kind == WAVE_MICROWIRE || wave_config.kind == WAVE_SMBUS ||
		    wave_config.kind == WAVE_CRSF || wave_config.kind == WAVE_JTAG || wave_config.kind == WAVE_SWD) {
			STATUS("response=ignored open_drain_mask=%u internal_pullups=%s",
				    wave_open_drain_mask(&wave_config),
				    wave_weak_pullups(&wave_config) ? "on" : "off");
			if (wave_config.kind == WAVE_SWD) {
				STATUS("swdio=push-pull-tristate receive=not-sampled");
			}
		}
	} else if (configured && mode == MODE_MODBUS) {
		STATUS("backend=pio-modbus baud=%u format=8E1 crc=automatic silence_ms=%u tx=GP0 body_bytes=%u wire_bytes=%u",
			    modbus_baud, modbus_silence_ms(modbus_baud), (unsigned int)frame_size,
			    frame_size ? (unsigned int)frame_size + 2 : 0);
	}
	if (configured && (mode == MODE_UART || mode == MODE_SPI || mode == MODE_MODBUS)) {
		STATUS("backend=%s serial_pio=1 serial_sm=%d tx_dma=%d rx_dma=%d",
			    mode == MODE_UART ? "pio-uart" : mode == MODE_SPI ? "pio-spi" : "pio-modbus", serial_pio_sm(),
			    serial_pio_tx_dma(), serial_pio_rx_dma());
	}
	k_mutex_unlock(&state_lock);
#undef STATUS
	shell_fprintf(shell, SHELL_NORMAL, "%s", status_text);
	k_mutex_unlock(&status_output_lock);
}

int generator_standalone_command(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	bool enabled = strcmp(argv[1], "on") == 0;

	if (!enabled && strcmp(argv[1], "off") != 0) {
		shell_error(shell, "Expected: standalone on|off");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY : 0;

	if (error == 0) {
		standalone = enabled;
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Standalone change rejected: %d; stop output first", error);
		return error;
	}
	shell_print(shell, "standalone=%s; reboot clears output configuration", enabled ? "on" : "off");
	return 0;
}

static int cmd_config(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int error = 0;
	unsigned long baud = shell_strtoul(argv[1], 10, &error);
	unsigned long bits = shell_strtoul(argv[2], 10, &error);
	unsigned long stop = shell_strtoul(argv[4], 10, &error);

	if (error || baud < 1200 || baud > 1000000 || (bits != 7 && bits != 8) ||
	    stop < 1 || stop > 2 || strlen(argv[3]) != 1 || strchr("NEO", argv[3][0]) == NULL) {
		shell_error(shell, "Expected: config <1200..1000000> <7|8> <N|E|O> <1|2>");
		return -EINVAL;
	}
	struct uart_config requested = {
		.baudrate = baud,
		.parity = argv[3][0] == 'N' ? UART_CFG_PARITY_NONE :
			  argv[3][0] == 'E' ? UART_CFG_PARITY_EVEN : UART_CFG_PARITY_ODD,
		.stop_bits = stop == 2 ? UART_CFG_STOP_BITS_2 : UART_CFG_STOP_BITS_1,
		.data_bits = bits == 8 ? UART_CFG_DATA_BITS_8 : UART_CFG_DATA_BITS_7,
		.flow_ctrl = UART_CFG_FLOW_CTRL_NONE,
	};

	k_mutex_lock(&state_lock, K_FOREVER);
	error = select_mode(MODE_UART);
	if (error != 0) {
		goto end;
	}
	if (counter_enabled && bits != 8) {
		error = -ENOTSUP;
		goto end;
	}
	error = serial_pio_uart_config(baud, bits, argv[3][0], stop);
	configured = error == 0;
	if (error == 0) {
		config = requested;
		configured = true;
	}
end:
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "UART configuration rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int payload_check(enum protocol_mode owner, const uint8_t *data, size_t size)
{
	if (owner == MODE_WAVE) {
		return wave_data_check(&wave_config, data, size);
	}
	if (owner == MODE_MODBUS) {
		return modbus_data_check(data, size);
	}
	return 0;
}

static int cmd_data(const struct shell *shell, size_t argc, char **argv,
		    enum protocol_mode expected)
{
	ARG_UNUSED(argc);
	uint8_t data[FRAME_MAX];
	size_t length = strlen(argv[1]);

	if (length == 0 || length > FRAME_MAX * 2 || length % 2 != 0 ||
	    hex2bin(argv[1], length, data, sizeof(data)) != length / 2) {
		shell_error(shell, "Expected 1..256 bytes as contiguous hex pairs");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY : mode != expected ? -EACCES : 0;

	if (error == 0 && configured) {
		error = payload_check(expected, data, length / 2);
	}
	if (error == 0) {
		memcpy(frame, data, length / 2);
		frame_size = length / 2;
		counter_enabled = false;
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Protocol data change rejected: %d", error);
		return error;
	}
	shell_print(shell, "frame_bytes=%u", (unsigned int)(length / 2));
	return 0;
}

static int cmd_send(const struct shell *shell, size_t argc, char **argv,
		    enum protocol_mode expected)
{
	int error = 0;
	bool repeat = strcmp(argv[0], "loop") == 0;
	unsigned long gap = repeat ? shell_strtoul(argv[1], 10, &error) : 0;

	ARG_UNUSED(argc);
	if (error || gap > 60000) {
		shell_error(shell, "Expected gap_ms in 0..60000");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	if (running || updating) {
		error = -EBUSY;
	} else if (mode != expected || !configured || frame_size == 0 || !control_connected() ||
		   (mode == MODE_I2C && scope_enabled)) {
		error = -EACCES;
	} else {
		error = payload_check(expected, frame, frame_size);
		for (size_t i = 0; error == 0 && i < frame_size; i++) {
			if (mode == MODE_UART && config.data_bits == UART_CFG_DATA_BITS_7 &&
			    frame[i] > 0x7f) {
				error = -ERANGE;
				break;
			}
		}
	}
	if (error == 0) {
		running = true;
		if (flow_state != FLOW_EMPTY) {
			flow_state = FLOW_READY;
		}
		stop_requested = false;
		loop = repeat;
		gap_ms = gap;
		last_error = 0;
		k_sem_reset(&stopped);
		k_sem_reset(&delay_wake);
		k_sem_give(&start_signal);
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Protocol start rejected: %d", error);
		return error;
	}
	shell_print(shell, "accepted=%s", repeat ? "loop" : "send");
	return 0;
}

static int cmd_stop(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	int error = generator_stop();

	if (error != 0) {
		shell_error(shell, "Protocol stop timed out: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_release(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY : release_pins();

	if (error == 0) {
		configured = false;
		mode = MODE_NONE;
		frame_size = 0;
		last_rx_size = 0;
		counter_enabled = false;
		scope_enabled = false;
		clear_program();
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Protocol release rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_status(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	generator_status(shell);
	return 0;
}

int generator_mode_command(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int requested = command_mode(argv[1]);

	if (requested == MODE_NONE && strcmp(argv[1], "none") != 0) {
		shell_error(shell, "Expected mode uart|spi|i2c|wave|modbus|none");
		return -EINVAL;
	}
	int error = generator_stop();

	if (error != 0) {
		shell_error(shell, "Cannot drain current frame: %d", error);
		return error;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	error = updating ? -EBUSY : release_pins();
	if (error == 0) {
		mode = requested;
		configured = false;
		frame_size = 0;
		last_rx_size = 0;
		last_error = 0;
		loop = false;
		gap_ms = 0;
		counter_enabled = false;
		scope_enabled = false;
		clear_program();
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Mode switch rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_spi_config(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int error = 0;
	unsigned long frequency = shell_strtoul(argv[1], 10, &error);
	unsigned long requested_mode = shell_strtoul(argv[2], 10, &error);

	if (error || frequency < 10000 || frequency > 8000000 || requested_mode > 3) {
		shell_error(shell, "Expected: config <10000..8000000 Hz> <mode 0..3>");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	error = select_mode(MODE_SPI);
	if (error != 0) {
		goto end;
	}
	error = serial_pio_spi_config(frequency, requested_mode);
	if (error == 0) {
		spi_frequency = frequency;
		spi_mode = requested_mode;
		/* Store protocol mode separately from the PIO's internal state. */
		configured = true;
		last_rx_size = 0;
	}
end:
	if (error != 0 && mode == MODE_SPI && !running && !updating) {
		release_pins();
		configured = false;
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "SPI configuration rejected: %d; use signals mode spi to switch", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_i2c_config(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int error = 0;
	unsigned long frequency = shell_strtoul(argv[1], 10, &error);
	unsigned long address = shell_strtoul(argv[2], 16, &error);

	if (error || (frequency != 100000 && frequency != 400000) ||
	    address < 0x08 || address > 0x77) {
		shell_error(shell, "Expected: config <100000|400000 Hz> <7-bit address hex 08..77>");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	error = select_mode(MODE_I2C);
	if (error != 0) {
		goto end;
	}
	if (!device_is_ready(i2c_output)) {
		error = device_init(i2c_output);
		if (error != 0) {
			goto end;
		}
	}
	error = i2c_scope_release();
	if (error != 0) {
		goto end;
	}
	error = i2c_configure(i2c_output, I2C_MODE_CONTROLLER |
		I2C_SPEED_SET(frequency == 100000 ? I2C_SPEED_STANDARD : I2C_SPEED_FAST));
	if (error == 0) {
		error = pinctrl_apply_state(i2c_pins, PINCTRL_STATE_DEFAULT);
	}
	if (error == 0) {
		i2c_frequency = frequency;
		i2c_address = address;
		configured = true;
		scope_enabled = false;
		gpio_pin_configure(gpio, 2, GPIO_DISCONNECTED);
	}
end:
	if (error != 0 && mode == MODE_I2C && !running && !updating) {
		release_pins();
		configured = false;
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "I2C configuration rejected: %d; use signals mode i2c to switch", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_spi_rx(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	char text[FRAME_MAX * 2 + 1];

	k_mutex_lock(&state_lock, K_FOREVER);
	if (mode != MODE_SPI) {
		k_mutex_unlock(&state_lock);
		shell_error(shell, "SPI is not selected");
		return -EACCES;
	}
	bin2hex(last_rx, last_rx_size, text, sizeof(text));
	shell_print(shell, "rx_bytes=%u rx=%s", (unsigned int)last_rx_size, text);
	k_mutex_unlock(&state_lock);
	return 0;
}

/* Each protocol's control path verifies the owner before changing shared data. */
#define PROTOCOL_WRAPPERS(name, value) \
	static int name##_data(const struct shell *s, size_t n, char **v) \
	{ return cmd_data(s, n, v, value); } \
	static int name##_send(const struct shell *s, size_t n, char **v) \
	{ return cmd_send(s, n, v, value); }

PROTOCOL_WRAPPERS(uart, MODE_UART)
PROTOCOL_WRAPPERS(spi, MODE_SPI)
PROTOCOL_WRAPPERS(i2c, MODE_I2C)
PROTOCOL_WRAPPERS(wave, MODE_WAVE)
PROTOCOL_WRAPPERS(modbus, MODE_MODBUS)

static int cmd_wave_config(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int error = 0;
	int kind = wave_kind_parse(argv[1]);
	unsigned long rate = shell_strtoul(argv[2], 10, &error);
	unsigned long option = shell_strtoul(argv[3], 10, &error);
	struct wave_config requested = {.kind = kind, .rate = rate, .option = option};

	if (kind < 0 || error || rate > UINT32_MAX || option > UINT32_MAX ||
	    wave_config_check(&requested) != 0) {
		shell_error(shell, "Expected: config <protocol from signals info> <rate> <option>; see docs/outputs.md");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	error = select_mode(MODE_WAVE);
	if (error == 0) {
		error = wave_pio_configure(&requested);
		configured = error == 0;
		if (error == 0) {
			wave_config = requested;
			frame_size = 0;
			counter_enabled = false;
			clear_program();
		}
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Wave configuration rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_modbus_config(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int error = 0;
	unsigned long baud = shell_strtoul(argv[1], 10, &error);
	if (error || baud < 1200 || baud > 115200) {
		shell_error(shell, "Expected: config <1200..115200 baud>, fixed 8E1");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	error = select_mode(MODE_MODBUS);
	if (error == 0) {
		error = serial_pio_uart_config(baud, 8, 'E', 1);
		configured = error == 0;
		if (error == 0) {
			modbus_baud = baud;
		}
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Modbus configuration rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_modbus_frame(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	uint8_t packet[256];
	char text[513];
	k_mutex_lock(&state_lock, K_FOREVER);
	int size = mode == MODE_MODBUS ? modbus_frame(frame, frame_size, packet) : -EACCES;
	k_mutex_unlock(&state_lock);
	if (size < 0) {
		shell_error(shell, "Modbus frame rejected: %d", size);
		return size;
	}
	bin2hex(packet, size, text, sizeof(text));
	shell_print(shell, "wire_bytes=%u next_wire=%s", (unsigned int)size, text);
	return 0;
}

static int cmd_wave_chain(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	if (strcmp(argv[1], "on") && strcmp(argv[1], "off")) {
		shell_error(shell, "Expected chain on|off"); return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY : mode != MODE_WAVE ? -EACCES :
		wave_pio_set_chain(!strcmp(argv[1], "on"));
	k_mutex_unlock(&state_lock);
	if (error) { shell_error(shell, "Wave chain change rejected: %d", error); return error; }
	generator_status(shell); return 0;
}

static const struct shell_static_entry wave_entries[] = {
	SHELL_CMD_ARG(config, NULL, "<protocol> <rate> <option>", cmd_wave_config, 4, 0),
	SHELL_CMD_ARG(data, NULL, "<hex>, payload layout depends on protocol", wave_data, 2, 0),
	SHELL_CMD_ARG(send, NULL, "Send one finite transaction", wave_send, 1, 0),
	SHELL_CMD_ARG(loop, NULL, "<gap_ms>, repeat finite transactions", wave_send, 2, 0),
	SHELL_CMD_ARG(stop, NULL, "Finish transaction and stop", cmd_stop, 1, 0),
	SHELL_CMD_ARG(release, NULL, "Release protocol pins", cmd_release, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show waveform configuration and counters", cmd_status, 1, 0),
	SHELL_CMD_ARG(chain, NULL, "<on|off>, I2C-write hardware chaining, while stopped", cmd_wave_chain, 2, 0),
	SHELL_SUBCMD_SET_END
};
const union shell_cmd_entry signals_wave_commands = {.entry = wave_entries};

static const struct shell_static_entry modbus_entries[] = {
	SHELL_CMD_ARG(config, NULL, "<baud>, 8E1, automatic CRC and silent intervals", cmd_modbus_config, 2, 0),
	SHELL_CMD_ARG(data, NULL, "<address+function+PDU hex>, CRC excluded", modbus_data, 2, 0),
	SHELL_CMD_ARG(frame, NULL, "Read next complete RTU frame including CRC", cmd_modbus_frame, 1, 0),
	SHELL_CMD_ARG(send, NULL, "Send one RTU frame without waiting for a response", modbus_send, 1, 0),
	SHELL_CMD_ARG(loop, NULL, "<gap_ms>, repeat generated RTU frames", modbus_send, 2, 0),
	SHELL_CMD_ARG(stop, NULL, "Finish frame and stop", cmd_stop, 1, 0),
	SHELL_CMD_ARG(release, NULL, "Release protocol pins", cmd_release, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show RTU transmitter and counters", cmd_status, 1, 0),
	SHELL_SUBCMD_SET_END
};
const union shell_cmd_entry signals_modbus_commands = {.entry = modbus_entries};

static const struct shell_static_entry uart_entries[] = {
	SHELL_CMD_ARG(config, NULL, "<baud> <7|8> <N|E|O> <1|2>", cmd_config, 5, 0),
	SHELL_CMD_ARG(data, NULL, "<hex pairs>, 1..256 bytes", uart_data, 2, 0),
	SHELL_CMD_ARG(send, NULL, "Send one frame asynchronously", uart_send, 1, 0),
	SHELL_CMD_ARG(loop, NULL, "<gap_ms>, 0..60000 after each frame", uart_send, 2, 0),
	SHELL_CMD_ARG(stop, NULL, "Finish current frame and stop", cmd_stop, 1, 0),
	SHELL_CMD_ARG(release, NULL, "Release GP0 to high impedance", cmd_release, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show UART configuration and counters", cmd_status, 1, 0),
	SHELL_SUBCMD_SET_END
};

const union shell_cmd_entry signals_uart_commands = {.entry = uart_entries};

static const struct shell_static_entry spi_entries[] = {
	SHELL_CMD_ARG(config, NULL, "<frequency Hz> <mode 0..3>, 8-bit MSB first", cmd_spi_config, 3, 0),
	SHELL_CMD_ARG(data, NULL, "<hex pairs>, 1..256 bytes", spi_data, 2, 0),
	SHELL_CMD_ARG(send, NULL, "Transceive one frame asynchronously", spi_send, 1, 0),
	SHELL_CMD_ARG(loop, NULL, "<gap_ms>, 0..60000", spi_send, 2, 0),
	SHELL_CMD_ARG(stop, NULL, "Finish current frame and stop", cmd_stop, 1, 0),
	SHELL_CMD_ARG(release, NULL, "Release GP0..GP3", cmd_release, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show active protocol and counters", cmd_status, 1, 0),
	SHELL_CMD_ARG(rx, NULL, "Last complete SPI frame received on MISO", cmd_spi_rx, 1, 0),
	SHELL_SUBCMD_SET_END
};

const union shell_cmd_entry signals_spi_commands = {.entry = spi_entries};

static int cmd_i2c_pullups(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	bool enabled = strcmp(argv[1], "on") == 0;

	if (!enabled && strcmp(argv[1], "off") != 0) {
		shell_error(shell, "Expected: pullups on|off");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY :
		    mode != MODE_I2C || !configured ? -EACCES : 0;

	if (error == 0) {
		/* Pico SDK changes pad pulls without replacing I2C's open-drain mux.
		 * Only for short scope tests; real buses need external pull-ups.
		 */
		gpio_set_pulls(0, enabled, false);
		gpio_set_pulls(1, enabled, false);
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "I2C pull-up change rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_i2c_scope(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int error = 0;
	unsigned long frequency = shell_strtoul(argv[1], 10, &error);
	unsigned long gap = shell_strtoul(argv[2], 10, &error);

	if (error || frequency < 2000 || frequency > 20000 || gap < 5 || gap > 1000) {
		shell_error(shell, "Expected: scope <2000..20000 Hz> <gap_ms 5..1000>");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	if (running || updating) {
		error = -EBUSY;
	} else if (mode != MODE_I2C || !configured || !control_connected()) {
		error = -EACCES;
	} else {
		bool pullups = gpio_is_pulled_up(0) && gpio_is_pulled_up(1);

		error = i2c_scope_prepare(pullups);
		if (error == 0) {
			scope_enabled = true;
			scope_hz = frequency;
			scope_nacks = 0;
			scope_acks = 0;
			scope_errors = 0;
			running = true;
			if (flow_state != FLOW_EMPTY) {
				flow_state = FLOW_READY;
			}
			stop_requested = false;
			loop = true;
			gap_ms = gap;
			last_error = 0;
			k_sem_reset(&stopped);
			k_sem_reset(&delay_wake);
			k_sem_give(&start_signal);
		}
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "I2C scope start rejected: %d", error);
		return error;
	}
	shell_print(shell, "accepted=scope backend=pio-address-scope trigger=GP2 address_only=1");
	return 0;
}

static const struct shell_static_entry i2c_entries[] = {
	SHELL_CMD_ARG(config, NULL, "<100000|400000 Hz> <address hex 08..77>", cmd_i2c_config, 3, 0),
	SHELL_CMD_ARG(data, NULL, "<hex pairs>, 1..256 bytes", i2c_data, 2, 0),
	SHELL_CMD_ARG(send, NULL, "Write one frame; requires target ACK", i2c_send, 1, 0),
	SHELL_CMD_ARG(loop, NULL, "<gap_ms>, stops on transfer error", i2c_send, 2, 0),
	SHELL_CMD_ARG(stop, NULL, "Finish current transfer and stop", cmd_stop, 1, 0),
	SHELL_CMD_ARG(release, NULL, "Release GP0..GP3", cmd_release, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show active protocol and counters", cmd_status, 1, 0),
	SHELL_CMD_ARG(pullups, NULL, "<on|off>, internal weak pulls for scope tests only",
		      cmd_i2c_pullups, 2, 0),
	SHELL_CMD_ARG(scope, NULL, "<2000..20000 Hz> <gap_ms 5..1000>, address only, PIO open drain",
		      cmd_i2c_scope, 3, 0),
	SHELL_SUBCMD_SET_END
};

const union shell_cmd_entry signals_i2c_commands = {.entry = i2c_entries};

static int cmd_counter_set(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	int error = 0;
	unsigned long offset = shell_strtoul(argv[1], 10, &error);
	unsigned long width = shell_strtoul(argv[2], 10, &error);
	long step = shell_strtol(argv[4], 10, &error);

	if (error || offset >= FRAME_MAX || width < 1 || width > 4 || step == 0 ||
	    (strcmp(argv[3], "le") != 0 && strcmp(argv[3], "be") != 0)) {
		shell_error(shell, "Expected: set <offset 0..255> <width 1..4> <le|be> <nonzero signed step>");
		return -EINVAL;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	if (running || updating) {
		error = -EBUSY;
	} else if (!configured || offset + width > frame_size ||
		   (mode == MODE_UART && config.data_bits != UART_CFG_DATA_BITS_8)) {
		error = -EINVAL;
	} else {
		counter_offset = offset;
		counter_width = width;
		counter_big_endian = strcmp(argv[3], "be") == 0;
		counter_step = step;
		counter_enabled = true;
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Counter configuration rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_counter_off(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY : 0;

	if (error == 0) {
		counter_enabled = false;
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Counter change rejected: %d", error);
		return error;
	}
	generator_status(shell);
	return 0;
}

static int cmd_counter_status(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	char text[FRAME_MAX * 2 + 1];

	generator_status(shell);
	k_mutex_lock(&state_lock, K_FOREVER);
	bin2hex(frame, frame_size, text, sizeof(text));
	k_mutex_unlock(&state_lock);
	shell_print(shell, "next_data=%s", text);
	return 0;
}

static const struct shell_static_entry counter_entries[] = {
	SHELL_CMD_ARG(set, NULL, "<offset> <bytes 1..4> <le|be> <signed step>", cmd_counter_set, 5, 0),
	SHELL_CMD_ARG(off, NULL, "Disable mutation, keep current payload", cmd_counter_off, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show next payload and counter", cmd_counter_status, 1, 0),
	SHELL_SUBCMD_SET_END
};

const union shell_cmd_entry signals_counter_commands = {.entry = counter_entries};

/* Caller holds state_lock. Program data uses the configured frame length so
 * counter bounds remain valid through every possible jump path.
 */
static int check_program(void)
{
	int error = program_validate(&flow);

	if (error != 0) {
		return error;
	}
	if (!configured || mode == MODE_NONE || (!scope_enabled && frame_size == 0)) {
		return -EACCES;
	}
	error = scope_enabled ? 0 : payload_check(mode, frame, frame_size);
	if (error != 0) {
		return error;
	}
	for (size_t i = 0; i < flow.size; i++) {
		const struct program_instruction *instruction = &flow.instructions[i];

		if (instruction->op == PROGRAM_STEP && (!counter_enabled || scope_enabled)) {
			return -EACCES;
		}
		if (instruction->op == PROGRAM_DATA &&
		    (scope_enabled || instruction->data_size != frame_size)) {
			return -EINVAL;
		}
		if (instruction->op == PROGRAM_DATA &&
		    payload_check(mode, instruction->data, instruction->data_size) != 0) {
			return -EINVAL;
		}
		if (mode == MODE_UART && config.data_bits == UART_CFG_DATA_BITS_7) {
			const uint8_t *data = instruction->op == PROGRAM_DATA ? instruction->data : frame;

			for (size_t j = 0; j < frame_size; j++) {
				if (data[j] > 0x7f) {
					return -ERANGE;
				}
			}
		}
	}
	return 0;
}

static int cmd_program_clear(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY : 0;

	if (error == 0) {
		clear_program();
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Program clear rejected: %d", error);
		return error;
	}
	shell_print(shell, "program=empty program_steps=0");
	return 0;
}

static int cmd_program_add(const struct shell *shell, size_t argc, char **argv)
{
	struct program_instruction instruction = {0};
	int error = 0;

	if (strcmp(argv[1], "send") == 0 && argc == 2) {
		instruction.op = PROGRAM_SEND;
	} else if (strcmp(argv[1], "step") == 0 && argc == 2) {
		instruction.op = PROGRAM_STEP;
	} else if (strcmp(argv[1], "wait") == 0 && argc == 3) {
		instruction.op = PROGRAM_WAIT;
		unsigned long delay = shell_strtoul(argv[2], 10, &error);

		if (error != 0 || delay > 60000) {
			goto invalid;
		}
		instruction.argument = delay;
	} else if (strcmp(argv[1], "jump") == 0 && argc == 4) {
		instruction.op = PROGRAM_JUMP;
		unsigned long target = shell_strtoul(argv[2], 10, &error);
		unsigned long count = shell_strtoul(argv[3], 10, &error);

		if (error != 0 || target >= PROGRAM_MAX || count > 65535) {
			goto invalid;
		}
		instruction.argument = target;
		instruction.count = count;
	} else if (strcmp(argv[1], "data") == 0 && argc == 3) {
		instruction.op = PROGRAM_DATA;
		size_t length = strlen(argv[2]);

		if (length == 0 || length > PROGRAM_DATA_MAX * 2 || length % 2 != 0 ||
		    hex2bin(argv[2], length, instruction.data, sizeof(instruction.data)) != length / 2) {
			goto invalid;
		}
		instruction.data_size = length / 2;
	} else {
		goto invalid;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	error = running || updating ? -EBUSY : program_append(&flow, &instruction);
	if (error == 0) {
		flow_state = FLOW_READY;
		program_rewind(&flow);
	}
	size_t size = flow.size;

	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Program append rejected: %d", error);
		return error;
	}
	shell_print(shell, "program=ready program_steps=%u", (unsigned int)size);
	return 0;
invalid:
	shell_error(shell, "Expected: add send | step | wait <0..60000 ms> | jump <0..63> <0..65535 branches> | data <hex>");
	return -EINVAL;
}

static int cmd_program_check_run(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	bool start = strcmp(argv[0], "run") == 0;

	k_mutex_lock(&state_lock, K_FOREVER);
	int error = running || updating ? -EBUSY : check_program();

	if (error == 0 && start && !control_connected()) {
		error = -EACCES;
	}
	if (error == 0 && start) {
		program_rewind(&flow);
		flow_state = FLOW_RUNNING;
		standalone = true;
		running = true;
		stop_requested = false;
		loop = false;
		gap_ms = 0;
		last_error = 0;
		k_sem_reset(&stopped);
		k_sem_reset(&delay_wake);
		k_sem_give(&start_signal);
	}
	k_mutex_unlock(&state_lock);
	if (error != 0) {
		shell_error(shell, "Program validation/start rejected: %d", error);
		return error;
	}
	shell_print(shell, start ? "accepted=program standalone=on" : "program_check=ok");
	return 0;
}

static int cmd_program_list(const struct shell *shell, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	char data[PROGRAM_DATA_MAX * 2 + 1];

	k_mutex_lock(&state_lock, K_FOREVER);
	size_t size = flow.size;

	k_mutex_unlock(&state_lock);
	for (size_t i = 0; i < size; i++) {
		/* Shell commands serialize table edits. Copy one instruction so USB
		 * backpressure during a long listing cannot stall the sender lock.
		 */
		k_mutex_lock(&state_lock, K_FOREVER);
		struct program_instruction copy = flow.instructions[i];

		k_mutex_unlock(&state_lock);
		const struct program_instruction *instruction = &copy;

		switch (instruction->op) {
		case PROGRAM_SEND:
			shell_print(shell, "%u send", (unsigned int)i);
			break;
		case PROGRAM_STEP:
			shell_print(shell, "%u step", (unsigned int)i);
			break;
		case PROGRAM_WAIT:
			shell_print(shell, "%u wait %u", (unsigned int)i, instruction->argument);
			break;
		case PROGRAM_JUMP:
			shell_print(shell, "%u jump %u %u", (unsigned int)i,
				    instruction->argument, instruction->count);
			break;
		case PROGRAM_DATA:
			bin2hex(instruction->data, instruction->data_size, data, sizeof(data));
			shell_print(shell, "%u data %s", (unsigned int)i, data);
			break;
		}
	}
	shell_print(shell, "program_steps=%u", (unsigned int)size);
	return 0;
}

static const struct shell_static_entry program_entries[] = {
	SHELL_CMD_ARG(clear, NULL, "Clear instruction table while stopped", cmd_program_clear, 1, 0),
	SHELL_CMD_ARG(add, NULL, "send | step | wait <ms> | jump <index> <branches, 0=forever> | data <hex>",
		      cmd_program_add, 2, 2),
	SHELL_CMD_ARG(list, NULL, "Read back the instruction table", cmd_program_list, 1, 0),
	SHELL_CMD_ARG(check, NULL, "Validate table and current protocol/counter configuration",
		      cmd_program_check_run, 1, 0),
	SHELL_CMD_ARG(run, NULL, "Start at instruction 0; continue after USB disconnect",
		      cmd_program_check_run, 1, 0),
	SHELL_CMD_ARG(stop, NULL, "Stop after current transaction", cmd_stop, 1, 0),
	SHELL_CMD_ARG(status, NULL, "Show program state, next cursor and next payload", cmd_counter_status, 1, 0),
	SHELL_SUBCMD_SET_END
};

const union shell_cmd_entry signals_program_commands = {.entry = program_entries};

static void upload_timeout(struct k_work *work)
{
	ARG_UNUSED(work);
	k_mutex_lock(&state_lock, K_FOREVER);
	/* Inactivity can only release the gate between complete flash operations. */
	if (!image_writing) {
		upload_in_progress = false;
		updating = false;
	}
	k_mutex_unlock(&state_lock);
}

K_WORK_DELAYABLE_DEFINE(upload_expiry, upload_timeout);

static enum mgmt_cb_return upload_event(uint32_t event, enum mgmt_cb_return previous,
				       int32_t *rc, uint16_t *group, bool *abort_more,
				       void *data, size_t data_size)
{
	ARG_UNUSED(previous);
	ARG_UNUSED(rc);
	ARG_UNUSED(group);
	ARG_UNUSED(abort_more);
	ARG_UNUSED(data);
	ARG_UNUSED(data_size);
	k_mutex_lock(&state_lock, K_FOREVER);
	upload_in_progress = event == MGMT_EVT_OP_IMG_MGMT_DFU_CHUNK;
	updating = image_writing || upload_in_progress;
	k_mutex_unlock(&state_lock);
	return MGMT_CB_OK;
}

/* Hold the output gate across each image WRITE handler, including erase and
 * confirmation (which can also write flash), on both USB and UDP transports.
 * A loop must be explicitly stopped; never silently interrupt its frame.
 */
static enum mgmt_cb_return image_command(uint32_t event, enum mgmt_cb_return previous,
					int32_t *rc, uint16_t *group, bool *abort_more,
					void *data, size_t data_size)
{
	struct mgmt_evt_op_cmd_arg *command = data;

	ARG_UNUSED(group);
	ARG_UNUSED(abort_more);
	ARG_UNUSED(data_size);
	if (command->group == MGMT_GROUP_ID_OS && command->id == 5) {
		k_mutex_lock(&state_lock, K_FOREVER);
		if (event == MGMT_EVT_OP_CMD_RECV && previous == MGMT_CB_OK) {
			if (running || updating || capture_active) {
				*rc = MGMT_ERR_EBUSY;
				k_mutex_unlock(&state_lock);
				return MGMT_CB_ERROR_RC;
			}
			/* Keep starts blocked until the scheduled MCUboot reboot. */
			updating = true;
		} else if (event == MGMT_EVT_OP_CMD_DONE && command->err != MGMT_ERR_EOK) {
			updating = upload_in_progress;
		}
		k_mutex_unlock(&state_lock);
		return MGMT_CB_OK;
	}
	if (command->group != MGMT_GROUP_ID_IMAGE) {
		return MGMT_CB_OK;
	}
	k_mutex_lock(&state_lock, K_FOREVER);
	if (event == MGMT_EVT_OP_CMD_RECV && command->op == MGMT_OP_WRITE &&
	    previous == MGMT_CB_OK) {
		if (running || capture_active) {
			*rc = MGMT_ERR_EBUSY;
			k_mutex_unlock(&state_lock);
			return MGMT_CB_ERROR_RC;
		}
		image_writing = true;
		updating = true;
	} else if (event == MGMT_EVT_OP_CMD_DONE) {
		image_writing = false;
		updating = upload_in_progress;
		if (upload_in_progress) {
			k_work_reschedule(&upload_expiry, K_SECONDS(30));
		}
	}
	k_mutex_unlock(&state_lock);
	return MGMT_CB_OK;
}

static struct mgmt_callback image_callback = {
	.callback = image_command,
	.event_id = MGMT_EVT_OP_CMD_RECV | MGMT_EVT_OP_CMD_DONE,
};

static struct mgmt_callback upload_callback = {
	.callback = upload_event,
	.event_id = MGMT_EVT_OP_IMG_MGMT_DFU_CHUNK | MGMT_EVT_OP_IMG_MGMT_DFU_PENDING |
		    MGMT_EVT_OP_IMG_MGMT_DFU_STOPPED,
};

static int generator_init(void)
{
	mgmt_callback_register(&image_callback);
	mgmt_callback_register(&upload_callback);
	return 0;
}

SYS_INIT(generator_init, APPLICATION, 90);
