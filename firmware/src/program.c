#include <errno.h>
#include <string.h>

#include "program.h"

int program_append(struct program *program, const struct program_instruction *instruction)
{
	if (program->size == PROGRAM_MAX) {
		return -ENOSPC;
	}
	program->instructions[program->size++] = *instruction;
	return 0;
}

int program_validate(const struct program *program)
{
	if (program->size == 0) {
		return -ENODATA;
	}
	for (size_t i = 0; i < program->size; i++) {
		const struct program_instruction *instruction = &program->instructions[i];

		switch (instruction->op) {
		case PROGRAM_SEND:
		case PROGRAM_STEP:
			break;
		case PROGRAM_WAIT:
			if (instruction->argument > 60000) {
				return -ERANGE;
			}
			break;
		case PROGRAM_JUMP:
			if (instruction->argument >= program->size || instruction->count > 65535) {
				return -ERANGE;
			}
			break;
		case PROGRAM_DATA:
			if (instruction->data_size == 0 || instruction->data_size > PROGRAM_DATA_MAX) {
				return -ERANGE;
			}
			break;
		default:
			return -EINVAL;
		}
	}
	return 0;
}

void program_rewind(struct program *program)
{
	program->pc = 0;
	program->executed = 0;
	memset(program->remaining, 0, sizeof(program->remaining));
	for (size_t i = 0; i < program->size; i++) {
		program->remaining[i] = program->instructions[i].count;
	}
}

static const struct program_instruction *next_at(const struct program *program, size_t *pc,
						uint64_t *executed, uint32_t *remaining)
{
	if (*pc >= program->size) {
		return NULL;
	}
	const struct program_instruction *instruction = &program->instructions[*pc];

	(*executed)++;
	if (instruction->op == PROGRAM_JUMP && instruction->count == 0) {
		*pc = instruction->argument;
	} else if (instruction->op == PROGRAM_JUMP && remaining[*pc] > 0) {
		remaining[*pc]--;
		*pc = instruction->argument;
	} else {
		/* Re-arm exhausted finite jumps when an enclosing loop returns. */
		remaining[*pc] = instruction->count;
		(*pc)++;
	}
	return instruction;
}

const struct program_instruction *program_next(struct program *program)
{
	return next_at(program, &program->pc, &program->executed, program->remaining);
}

void program_advance_counter(uint8_t *data, const struct program_counter *counter)
{
	uint32_t value = 0;
	for (unsigned int i = 0; i < counter->width; i++) {
		unsigned int index = counter->big_endian ? i : counter->width - i - 1;
		value = (value << 8) | data[counter->offset + index];
	}
	value += (uint32_t)counter->step;
	for (unsigned int i = 0; i < counter->width; i++) {
		unsigned int index = counter->big_endian ? counter->width - i - 1 : i;
		data[counter->offset + index] = (uint8_t)(value >> (8 * i));
	}
}

bool program_preview_send(const struct program *program, const uint8_t *data, size_t size,
			  const struct program_counter *counter, uint8_t *next_data)
{
	size_t pc = program->pc;
	uint64_t executed = program->executed;
	uint32_t remaining[PROGRAM_MAX];
	memcpy(remaining, program->remaining, sizeof(remaining));
	memcpy(next_data, data, size);
	for (unsigned int scanned = 0; scanned < 256; scanned++) {
		const struct program_instruction *instruction = next_at(program, &pc, &executed, remaining);
		if (!instruction || (instruction->op == PROGRAM_WAIT && instruction->argument)) {
			return false;
		}
		if (instruction->op == PROGRAM_SEND) { return true; }
		if (instruction->op == PROGRAM_STEP && counter) {
			program_advance_counter(next_data, counter);
		} else if (instruction->op == PROGRAM_DATA) {
			memcpy(next_data, instruction->data, size);
		}
	}
	return false;
}
