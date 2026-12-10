"""Execute compiled Ion Check instructions offline, including overflow and cleanup."""
import unittest
from unittest.mock import Mock
from labremote.devices.fpga import mapping as m,routing
from labremote.devices.fpga.controller import OUTPUTS
from labremote.experiments.ion_check import config,sequence,acquisition
from labremote.sequences import ion_check_sequence as legacy


def execute(program,count=7):
    program.program(show=False,target=Mock())
    regs=[0]*32;ports={};events=[];fifo=[];waits=[];pc=0
    for _ in range(1000):
        _,op,a,b,c,imm,target,_=program.program_list[pc];nxt=pc+1
        if op=='loadi':regs[c]=imm
        elif op=='add':regs[c]=(regs[a]+regs[b])&65535
        elif op=='read':regs[c]=count
        elif op=='set':
            ports[c]=(ports.get(c,65535)&~target)|(imm&target)
            events.append((pc,dict(ports)))
        elif op in ('blt','beqi'):
            reference=b*256+c if op=='beqi' else regs[b]
            if (regs[a]<reference if op=='blt' else (regs[a]&imm)==(reference&imm)):nxt=program.label_dict[target]
        elif op=='jump':nxt=program.label_dict[target]
        elif op=='waiti':waits.append(b*256+c+2)
        elif op=='write':fifo.append([regs[a],regs[b],regs[c],imm])
        elif op=='stop':return events,fifo,waits
        elif op not in ('trigger_out','nop'):raise AssertionError('Unhandled instruction: '+op)
        pc=nxt
    raise AssertionError('Program did not stop')


class CoolingTests(unittest.TestCase):
    def setUp(self):
        doc=m.default_document('ion_cooling_test')
        pins=dict(m.DEFAULT_ROLES,MW_A='jc_0',MW_C='jc_2')
        doc['role_bindings']={'ion_check':{role:doc['pins'][pin] for role,pin in pins.items() if pin}}
        self.profile=m.Profile(doc)
        self.scope=m.scope(self.profile,'ion_check');self.scope.__enter__();self.addCleanup(self.scope.__exit__,None,None,None)
        self.c=routing.normalize(config.defaults(),'ion_check',profile=self.profile)
        self.c.update(exposure_us=20,settle_us=10)

    def outputs(self,ports):
        names=[self.c['mapping']['laser_'+k] for k in 'abc']
        names += ['EOM_7GA1','EOM_7GA2','EOM_7GC1','EOM_7GC2','EOM_2GA','EOM_2GC','MW_A','MW_C']
        return tuple((ports.get(OUTPUTS[n][1],65535)>>OUTPUTS[n][2])&1 for n in names)

    def enabled(self,ports):
        mask=sum(1<<getattr(m.hd,name+'_counter_enable') for name in config.pmt_names(self.c))
        return ports.get(m.hd.counter_control_port,65535)&mask

    def assert_measurement(self,builder,count=7,tag=0x10):
        program=builder(self.c);events,fifo,waits=execute(program,count)
        cooling=(1,1,1,1,1,1,1,0,0,0,0)
        gates=[];was_enabled=False
        for pc,ports in events:
            active=bool(self.enabled(ports))
            if active and not was_enabled:gates.append((pc,ports))
            was_enabled=active
        self.assertEqual([self.outputs(p) for _,p in gates],[
            (0,1,0,0,0,0,0,0,0,0,0),
            (1,0,0,1,1,0,0,0,0,0,0),
            (0,0,1,0,0,1,1,0,0,0,0)])
        self.assertTrue(any(pc<gates[0][0] and self.outputs(p)==cooling and not self.enabled(p) for pc,p in events))
        self.assertEqual(self.outputs(events[-1][1]),cooling)
        self.assertEqual(self.enabled(events[-1][1]),0)
        self.assertEqual(waits,[1000,2000]*3)  # Only existing settling and exposure waits.
        total=count*len(config.pmt_names(self.c))&65535
        self.assertEqual(fifo,[[total,total,total,tag]])

    def test_start_exposures_and_end(self):self.assert_measurement(sequence.build_program)

    def test_overflow_still_returns_to_cooling(self):self.assert_measurement(sequence.build_program,40000,0x11)

    def test_remapped_aom_and_single_pmt(self):
        mapping=self.c['mapping'];mapping['laser_a'],mapping['laser_b']=mapping['laser_b'],mapping['laser_a']
        mapping['pmt_2']=None
        self.assert_measurement(sequence.build_program)

    def test_legacy_queue_sequence_also_starts_and_ends_in_cooling(self):self.assert_measurement(legacy.build_program)

    def test_cleanup_restores_b_and_disables_counters(self):
        controller=Mock();programs=[];controller._run.side_effect=lambda p,*args:programs.append(p)
        acquisition.cleanup(controller,self.c)
        events,fifo,waits=execute(programs[0])
        self.assertEqual(self.outputs(events[-1][1]),(1,1,1,1,1,1,1,0,0,0,0))
        self.assertEqual(self.enabled(events[-1][1]),0)
        self.assertFalse(fifo);self.assertFalse(waits)


if __name__=='__main__':unittest.main()
