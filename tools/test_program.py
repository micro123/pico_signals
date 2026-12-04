"""Validate the real C program cursor and the host-side document boundary."""

import copy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from program import compile_flow


ROOT = Path(__file__).resolve().parent.parent


class ProgramTests(unittest.TestCase):
    def test_native_cursor_loops_and_validation(self):
        compiler = shutil.which('cc')
        self.assertIsNotNone(compiler)
        with tempfile.TemporaryDirectory(prefix='signals-program-') as directory:
            source = Path(directory) / 'test.c'
            source.write_text(r'''
#include <assert.h>
#include <errno.h>
#include "program.h"
static struct program p;
static void add(enum program_op op, unsigned int argument, unsigned int count) {
    struct program_instruction i = {.op=op, .argument=argument, .count=count};
    assert(program_append(&p, &i) == 0);
}
int main(void) {
    assert(program_validate(&p) == -ENODATA);
    add(PROGRAM_SEND,0,0); add(PROGRAM_JUMP,0,2);
    assert(program_validate(&p) == 0);
    program_rewind(&p);
    int sends=0;
    const struct program_instruction *i;
    while ((i=program_next(&p))) if(i->op==PROGRAM_SEND) sends++;
    assert(sends==3 && p.executed==6 && p.pc==2);
    program_rewind(&p);
    assert(p.pc==0 && p.executed==0);
    /* Exhausted inner jumps re-arm when an outer loop returns. */
    p.size=0;
    add(PROGRAM_SEND,0,0); add(PROGRAM_JUMP,0,1); add(PROGRAM_JUMP,0,2);
    program_rewind(&p); sends=0;
    while ((i=program_next(&p))) if(i->op==PROGRAM_SEND) sends++;
    assert(sends==6 && p.pc==3);
    /* Forward jumps, including a finite jump to a later instruction. */
    p.size=0;
    add(PROGRAM_JUMP,2,1); add(PROGRAM_SEND,0,0); add(PROGRAM_WAIT,60000,0);
    assert(program_validate(&p)==0);
    program_rewind(&p);
    assert(program_next(&p)->op==PROGRAM_JUMP && p.pc==2);
    assert(program_next(&p)->op==PROGRAM_WAIT && !program_next(&p));
    p.instructions[0].argument=3;
    assert(program_validate(&p)==-ERANGE);
    p.size=0;
    add(PROGRAM_JUMP,0,0); program_rewind(&p);
    for(int n=0;n<10000;n++) assert(program_next(&p)->op==PROGRAM_JUMP && p.pc==0);
    assert(p.executed==10000);
    p.instructions[0].count=65536;
    assert(program_validate(&p)==-ERANGE);
    p.size=0; add(PROGRAM_WAIT,60001,0);
    assert(program_validate(&p)==-ERANGE);
    p.size=0; add(PROGRAM_DATA,0,0);
    assert(program_validate(&p)==-ERANGE);
    p.instructions[0].data_size=256;
    assert(program_validate(&p)==0);
    p.instructions[0].data_size=257;
    assert(program_validate(&p)==-ERANGE);
    p.size=0;
    for(int n=0;n<PROGRAM_MAX;n++) add(PROGRAM_SEND,0,0);
    struct program_instruction extra={.op=PROGRAM_SEND};
    assert(program_append(&p,&extra)==-ENOSPC && p.size==PROGRAM_MAX);
    p.instructions[0].op=(enum program_op)99;
    assert(program_validate(&p)==-EINVAL);
    return 0;
}
''')
            executable = Path(directory) / 'test'
            subprocess.run([compiler, '-std=c11', '-Wall', '-Wextra', '-Werror',
                            '-I', str(ROOT / 'firmware/src'), str(source),
                            str(ROOT / 'firmware/src/program.c'), '-o', str(executable)],
                           check=True, capture_output=True)
            subprocess.run([str(executable)], check=True, capture_output=True)

    def test_example_documents_and_step_semantics(self):
        source = json.loads((ROOT / 'examples/uart-counter-loop.json').read_text())
        protocol, config, instructions = compile_flow(source)
        self.assertEqual(protocol, 'uart')
        self.assertIn('signals counter set 0 2 le 1', config)
        self.assertEqual(instructions, ['send', 'step', 'wait 100', 'jump 0 0'])
        source['counter']['step'] = -1
        self.assertIn('signals counter set 0 2 le -1', compile_flow(source)[1])
        protocol, config, instructions = compile_flow(json.loads(
            (ROOT / 'examples/i2c-address-loop.json').read_text()))
        self.assertEqual(protocol, 'i2c-scope')
        self.assertIn('signals i2c config 100000 50', config)
        self.assertEqual(instructions, ['send', 'wait 10', 'jump 0 0'])

    def test_preview_uses_private_cursor_and_counter(self):
        with tempfile.TemporaryDirectory(prefix='signals-preview-') as directory:
            source=Path(directory)/'test.c'
            source.write_text(r'''
#include <assert.h>
#include <string.h>
#include "program.h"
static struct program p, original;
static unsigned char data[4]={0xff,0xff,0xaa,0x55}, next[4];
static struct program_counter counter={0,2,false,1};
static void add(enum program_op op, unsigned int argument, unsigned int count) {
    struct program_instruction i={.op=op,.argument=argument,.count=count};
    assert(!program_append(&p,&i));
}
int main(void) {
    add(PROGRAM_SEND,0,0); add(PROGRAM_STEP,0,0); add(PROGRAM_JUMP,0,2);
    program_rewind(&p); assert(program_next(&p)->op==PROGRAM_SEND);
    original=p;
    assert(program_preview_send(&p,data,4,&counter,next));
    assert(!memcmp(&p,&original,sizeof(p)) && !memcmp(data,"\xff\xff\xaa\x55",4));
    assert(!memcmp(next,"\0\0\xaa\x55",4));
    counter.step=-1;counter.big_endian=true;data[0]=data[1]=0;
    assert(program_preview_send(&p,data,4,&counter,next));
    assert(!memcmp(next,"\xff\xff\xaa\x55",4));
    /* A positive WAIT is never speculatively crossed; WAIT 0 can be. */
    p.size=0;add(PROGRAM_WAIT,10,0);add(PROGRAM_SEND,0,0);program_rewind(&p);
    assert(!program_preview_send(&p,data,4,&counter,next));
    p.instructions[0].argument=0;
    assert(program_preview_send(&p,data,4,&counter,next));
    /* DATA is local, and finite nested jumps follow the real cursor. */
    p.size=0;add(PROGRAM_DATA,0,0);p.instructions[0].data_size=4;
    memcpy(p.instructions[0].data,"\x10\x20\x30\x40",4);
    add(PROGRAM_SEND,0,0);add(PROGRAM_JUMP,0,1);add(PROGRAM_JUMP,0,2);program_rewind(&p);
    unsigned int sends=0;
    while(p.pc<p.size) {
        struct program saved=p;
        bool available=program_preview_send(&p,data,4,NULL,next);
        assert(!memcmp(&p,&saved,sizeof(p)));
        const struct program_instruction *i=program_next(&p);
        if(i->op==PROGRAM_DATA)memcpy(data,i->data,4);
        if(i->op==PROGRAM_SEND){assert(available && !memcmp(next,data,4));sends++;}
    }
    assert(sends==6);
    p.size=0;add(PROGRAM_JUMP,0,0);program_rewind(&p);
    assert(!program_preview_send(&p,data,4,NULL,next));
    assert(!p.executed && !p.pc);
    p.size=0;add(PROGRAM_STEP,0,0);program_rewind(&p);
    assert(!program_preview_send(&p,data,4,&counter,next));
    assert(!p.executed);
    return 0;
}
''')
            executable=Path(directory)/'test'
            subprocess.run([shutil.which('cc'),'-std=c11','-Wall','-Wextra','-Werror',
                            '-I',str(ROOT/'firmware/src'),str(source),str(ROOT/'firmware/src/program.c'),
                            '-o',str(executable)],check=True,capture_output=True)
            subprocess.run([str(executable)],check=True,capture_output=True)

    def test_document_rejected_before_device_access(self):
        baseline = json.loads((ROOT / 'examples/uart-counter-loop.json').read_text())
        invalid = [
            {'steps': []}, {'steps': [{'op': 'wait', 'ms': -1}]},
            {'steps': [{'op': 'jump', 'target': 1, 'count': 0}]},
            {'steps': [{'op': 'jump', 'target': 0, 'count': 65536}]},
            {'steps': [{'op': 'data', 'hex': '00'}]},
            {'steps': [{'op': 'send\rsignals reboot'}]},
            {'steps': [{'op': 'send'}] * 65},
            {'counter': None}, {'data': ''},
            {'config': {'baud': True}},
        ]
        for changes in invalid:
            source = copy.deepcopy(baseline)
            source.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                compile_flow(source)


if __name__ == '__main__':
    unittest.main()
