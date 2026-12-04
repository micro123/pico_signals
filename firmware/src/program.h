#ifndef SIGNALS_PROGRAM_H
#define SIGNALS_PROGRAM_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define PROGRAM_MAX 64
#define PROGRAM_DATA_MAX 256

enum program_op { PROGRAM_SEND, PROGRAM_WAIT, PROGRAM_STEP, PROGRAM_JUMP, PROGRAM_DATA };

struct program_instruction {
	enum program_op op;
	uint32_t argument;
	uint32_t count;
	size_t data_size;
	uint8_t data[PROGRAM_DATA_MAX];
};

struct program {
	struct program_instruction instructions[PROGRAM_MAX];
	uint32_t remaining[PROGRAM_MAX];
	size_t size;
	size_t pc;
	uint64_t executed;
};

struct program_counter {
	uint8_t offset, width;
	bool big_endian;
	int32_t step;
};

int program_append(struct program *program, const struct program_instruction *instruction);
int program_validate(const struct program *program);
void program_rewind(struct program *program);
/* Returns the next instruction and advances the cursor. NULL means completion.
 * Jump count is the number of branches taken; zero means unconditional.
 */
const struct program_instruction *program_next(struct program *program);
void program_advance_counter(uint8_t *data, const struct program_counter *counter);
/* Preview the next SEND without changing live PC, jump counts or payload.
 * Positive WAIT is a barrier; instruction-only loops have a bounded scan.
 */
bool program_preview_send(const struct program *program, const uint8_t *data, size_t size,
			  const struct program_counter *counter, uint8_t *next_data);

#endif
