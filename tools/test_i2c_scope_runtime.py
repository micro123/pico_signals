"""Compile the real PIO/DMA wrapper against fault-injecting hardware stubs.

This validates lifecycle and bounded cleanup, not electrical behaviour.
"""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class ScopeRuntimeTests(unittest.TestCase):
    def test_resources_results_dma_errors_and_stalled_wait_cleanup(self):
        root = Path(__file__).resolve().parent.parent
        compiler = shutil.which('cc')
        self.assertIsNotNone(compiler)
        with tempfile.TemporaryDirectory(prefix='signals-pio-runtime-') as directory:
            temp = Path(directory)
            headers = ['zephyr/device.h', 'zephyr/drivers/clock_control.h',
                       'zephyr/drivers/dma.h', 'zephyr/drivers/misc/pio_rpi_pico/pio_rpi_pico.h',
                       'zephyr/dt-bindings/dma/rpi-pico-dma-rp2350.h',
                       'zephyr/kernel.h', 'zephyr/sys/atomic.h', 'hardware/gpio.h']
            for name in headers:
                p = temp / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('#include "stub.h"\n')
            (temp / 'stub.h').write_text(r'''
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <assert.h>
#include <errno.h>
#define ARG_UNUSED(x) (void)(x)
#define DT_ALIAS(x) 1
#define DT_NODELABEL(x) 2
#define DT_CLOCKS_CTLR(x) 3
#define DT_CLOCKS_CELL(x,y) 1
struct device {int id;};
extern struct device devices[4];
#define DEVICE_DT_GET(x) (&devices[x])
typedef void *clock_control_subsys_t;
int device_is_ready(const struct device *d);
int clock_control_get_rate(const struct device*,clock_control_subsys_t,uint32_t*);
struct fake_pio {uint32_t txf[4];};
typedef struct fake_pio *PIO;
typedef struct {int unused;} pio_sm_config;
struct pio_program {const uint16_t *instructions; unsigned int length; int origin;};
#define RPI_PICO_PIO_DEFINE_PROGRAM(name, target, wrap, ...) \
 static const uint32_t name##_wrap_target=target, name##_wrap=wrap; \
 static const uint16_t name##_instructions[]={__VA_ARGS__}; \
 static const struct pio_program name##_program={name##_instructions,4,-1}
#define RPI_PICO_PIO_GET_PROGRAM(name) (&name##_program)
enum {pio_pins=0,pio_pindirs=4};
static inline unsigned int pio_encode_set(unsigned int dest,unsigned int value){return 0xe000|(dest<<5)|value;}
static inline unsigned int pio_encode_jmp(unsigned int addr){return addr;}
PIO pio_rpi_pico_get_pio(const struct device*);
int pio_rpi_pico_allocate_sm(const struct device*,size_t*);
bool pio_can_add_program(PIO,const struct pio_program*);
unsigned int pio_add_program(PIO,const struct pio_program*);
void pio_remove_program(PIO,const struct pio_program*,unsigned int);
void pio_sm_unclaim(PIO,int);
void pio_sm_set_enabled(PIO,int,bool);
void pio_sm_restart(PIO,int);
void pio_sm_exec(PIO,int,unsigned int);
void pio_sm_clear_fifos(PIO,int);
pio_sm_config pio_get_default_sm_config(void);
void sm_config_set_set_pins(pio_sm_config*,unsigned int,unsigned int);
void sm_config_set_in_pins(pio_sm_config*,unsigned int);
void sm_config_set_out_shift(pio_sm_config*,bool,bool,unsigned int);
void sm_config_set_in_shift(pio_sm_config*,bool,bool,unsigned int);
void sm_config_set_wrap(pio_sm_config*,unsigned int,unsigned int);
void sm_config_set_clkdiv(pio_sm_config*,float);
void pio_sm_init(PIO,int,unsigned int,const pio_sm_config*);
void pio_sm_set_pins_with_mask(PIO,int,unsigned int,unsigned int);
void pio_sm_set_pindirs_with_mask(PIO,int,unsigned int,unsigned int);
void pio_gpio_init(PIO,unsigned int);
bool pio_sm_is_rx_fifo_empty(PIO,int);
uint32_t pio_sm_get(PIO,int);
unsigned int pio_get_dreq(PIO,int,bool);
void gpio_set_input_enabled(unsigned int,bool);
void gpio_set_pulls(unsigned int,bool,bool);
bool gpio_get(unsigned int);
struct dma_block_config {uintptr_t source_address,dest_address;size_t block_size;int source_addr_adj,dest_addr_adj;};
struct dma_config {int channel_direction,source_data_size,dest_data_size,source_burst_length,dest_burst_length,block_count,dma_slot;struct dma_block_config *head_block;void (*dma_callback)(const struct device*,void*,uint32_t,int);};
struct dma_status {bool busy;};
enum {DMA_ADDR_ADJ_INCREMENT,DMA_ADDR_ADJ_NO_CHANGE,MEMORY_TO_PERIPHERAL};
#define RPI_PICO_DMA_DREQ_TO_SLOT(x) (~(x)&63)
int dma_request_channel(const struct device*,void*);
void dma_release_channel(const struct device*,int);
int dma_stop(const struct device*,int);
int dma_get_status(const struct device*,int,struct dma_status*);
int dma_config(const struct device*,int,struct dma_config*);
int dma_start(const struct device*,int);
typedef int atomic_t;
static inline void atomic_set(atomic_t *p,int x){*p=x;}
static inline int atomic_get(atomic_t *p){return *p;}
#define K_MSEC(x) (x)
int64_t k_uptime_get(void);
void k_sleep(int);
void k_busy_wait(unsigned int);
''')
            (temp / 'check.c').write_text(r'''
#include "stub.h"
#include "i2c_scope.c"
struct device devices[4];
static struct fake_pio hw;
static int unavailable,no_sm,no_space,no_dma,fail_config,fail_start,fail_dma,stuck,sda_low;
static int claims,channels,programs,enabled,outputs,directions,stalled,rx_ready,dma_busy,starts;
static int64_t now;
static uint32_t result=0x141;
static void (*callback)(const struct device*,void*,uint32_t,int);
int device_is_ready(const struct device*d){(void)d;return !unavailable;}
int clock_control_get_rate(const struct device*d,clock_control_subsys_t s,uint32_t *r){(void)d;(void)s;*r=150000000;return 0;}
PIO pio_rpi_pico_get_pio(const struct device*d){(void)d;return &hw;}
int pio_rpi_pico_allocate_sm(const struct device*d,size_t *s){(void)d;if(no_sm)return -EBUSY;assert(!claims);claims++;*s=2;return 0;}
bool pio_can_add_program(PIO p,const struct pio_program*q){(void)p;(void)q;return !no_space;}
unsigned int pio_add_program(PIO p,const struct pio_program*q){(void)p;assert(q->length==4);assert(q->instructions[1]==0x60f0);programs++;return 28;}
void pio_remove_program(PIO p,const struct pio_program*q,unsigned int o){(void)p;(void)q;assert(o==28);programs--;}
void pio_sm_unclaim(PIO p,int s){(void)p;assert(s==2);claims--;}
void pio_sm_set_enabled(PIO p,int s,bool e){(void)p;assert(s==2);enabled=e;if(e){starts++;if(fail_dma)callback(&devices[2],NULL,3,-EIO);stalled=stuck;rx_ready=!stuck&&!fail_dma;}}
void pio_sm_restart(PIO p,int s){(void)p;(void)s;stalled=0;}
void pio_sm_exec(PIO p,int s,unsigned int i){(void)p;(void)s;assert(!stalled);if((i&0xffe0)==0xe000)outputs=i&31;else if((i&0xffe0)==0xe080)directions=i&31;else assert(i==28);}
void pio_sm_clear_fifos(PIO p,int s){(void)p;(void)s;rx_ready=0;}
pio_sm_config pio_get_default_sm_config(void){return (pio_sm_config){0};}
void sm_config_set_set_pins(pio_sm_config*c,unsigned int b,unsigned int n){(void)c;assert(b==0&&n==3);}
void sm_config_set_in_pins(pio_sm_config*c,unsigned int b){(void)c;assert(b==0);}
void sm_config_set_out_shift(pio_sm_config*c,bool r,bool a,unsigned int n){(void)c;assert(r&&!a&&n==32);}
void sm_config_set_in_shift(pio_sm_config*c,bool r,bool a,unsigned int n){(void)c;assert(!r&&!a&&n==32);}
void sm_config_set_wrap(pio_sm_config*c,unsigned int b,unsigned int t){(void)c;assert(b==28&&t==31);}
void sm_config_set_clkdiv(pio_sm_config*c,float f){(void)c;assert(f==37.5f);}
void pio_sm_init(PIO p,int s,unsigned int o,const pio_sm_config*c){(void)p;(void)s;(void)c;assert(o==28);enabled=0;}
void pio_sm_set_pins_with_mask(PIO p,int s,unsigned int v,unsigned int m){(void)p;(void)s;assert(m==7);outputs=v;}
void pio_sm_set_pindirs_with_mask(PIO p,int s,unsigned int v,unsigned int m){(void)p;(void)s;assert(m==7);directions=v;}
void pio_gpio_init(PIO p,unsigned int n){(void)p;assert(n<3);}
bool pio_sm_is_rx_fifo_empty(PIO p,int s){(void)p;(void)s;return !rx_ready;}
uint32_t pio_sm_get(PIO p,int s){(void)p;(void)s;assert(rx_ready);return result;}
unsigned int pio_get_dreq(PIO p,int s,bool tx){(void)p;assert(s==2&&tx);return 10;}
void gpio_set_input_enabled(unsigned int p,bool e){assert(p<3&&e);}
void gpio_set_pulls(unsigned int p,bool u,bool d){assert(p<3&&!d);if(p==2)assert(!u);}
bool gpio_get(unsigned int p){assert(p==0);return !sda_low;}
int dma_request_channel(const struct device*d,void*f){(void)d;(void)f;if(no_dma)return -ENOSPC;assert(!channels);channels++;return 3;}
void dma_release_channel(const struct device*d,int c){(void)d;assert(c==3&&!dma_busy);channels--;}
int dma_stop(const struct device*d,int c){(void)d;assert(c==3);dma_busy=0;return 0;}
int dma_get_status(const struct device*d,int c,struct dma_status*s){(void)d;assert(c==3);s->busy=dma_busy;return 0;}
int dma_config(const struct device*d,int c,struct dma_config*f){(void)d;assert(c==3&&!dma_busy);assert(f->head_block->block_size==56*4);assert(f->head_block->dest_address==(uintptr_t)&hw.txf[2]);assert(f->source_data_size==4);assert(f->dma_slot==RPI_PICO_DMA_DREQ_TO_SLOT(10));callback=f->dma_callback;return fail_config?-EIO:0;}
int dma_start(const struct device*d,int c){(void)d;assert(c==3);if(fail_start)return -EIO;dma_busy=1;return 0;}
int64_t k_uptime_get(void){return now;}
void k_sleep(int ms){now+=ms;}
void k_busy_wait(unsigned int us){(void)us;}
static void idle(void){assert(!enabled&&!dma_busy&&!stalled&&outputs==0&&directions==4);}
int main(void){
 unavailable=1;assert(i2c_scope_prepare(1)==-ENODEV);unavailable=0;
 no_sm=1;assert(i2c_scope_prepare(1)==-EBUSY);no_sm=0;
 no_space=1;assert(i2c_scope_prepare(1)==-ENOSPC&&!claims);no_space=0;
 no_dma=1;assert(i2c_scope_prepare(1)==-ENOSPC&&!claims);no_dma=0;
 assert(i2c_scope_prepare(1)==0);assert(claims==1&&channels==1&&programs==1);
 assert(i2c_scope_prepare(1)==0);assert(claims==1&&channels==1&&programs==1);
 assert(i2c_scope_state_machine()==2&&i2c_scope_dma_channel()==3);
 assert(i2c_scope_address(0x50,5000)==-ENXIO);idle();
 result=0x140;assert(i2c_scope_address(0x50,5000)==0);idle();
 result=0x100;assert(i2c_scope_address(0x50,5000)==-EAGAIN);idle();
 int old_starts=starts;sda_low=1;assert(i2c_scope_address(0x50,5000)==-EBUSY&&starts==old_starts);sda_low=0;
 stuck=1;now=0;assert(i2c_scope_address(0x50,5000)==-ETIMEDOUT&&now==20);idle();stuck=0;
 fail_config=1;assert(i2c_scope_address(0x50,5000)==-EIO);idle();fail_config=0;
 fail_start=1;assert(i2c_scope_address(0x50,5000)==-EIO);idle();fail_start=0;
 fail_dma=1;assert(i2c_scope_address(0x50,5000)==-EIO);idle();fail_dma=0;
 result=0x141;assert(i2c_scope_address(0x50,5000)==-ENXIO);idle();
 assert(i2c_scope_release()==0&&!claims&&!channels&&!programs);idle();
 assert(i2c_scope_state_machine()==-1&&i2c_scope_dma_channel()==-1);
 assert(i2c_scope_address(0x50,5000)==-EACCES);
 for(int n=0;n<10;n++){assert(i2c_scope_prepare(1)==0);assert(i2c_scope_release()==0);}
 assert(!claims&&!channels&&!programs);
 return 0;
}
''')
            executable = temp / 'check'
            build = subprocess.run([compiler, '-std=c11', '-Wall', '-Wextra', '-Werror',
                                    '-I', str(temp), '-I', str(root / 'firmware/src'),
                                    str(temp / 'check.c'), str(root / 'firmware/src/i2c_scope_sequence.c'),
                                    '-o', str(executable)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(executable)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == '__main__':
    unittest.main()
