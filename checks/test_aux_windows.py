"""Execute real sequencer instructions for each selectable AUX OFF window."""
import unittest
from importlib import import_module
from checks import test_measurement_aux as base
from labremote.devices.fpga.auxiliary import EXPERIMENTS


class WindowTests(unittest.TestCase):
    def test_all_windows_preserve_mw_and_detection_widths(self):
        for exp in EXPERIMENTS:
            for mode in ('mw','detection','both'):
                for condition in (0,1):
                    with self.subTest(exp=exp,mode=mode,condition=condition),base.m.scope(base.PROFILE,exp):
                        c=base.settings(exp,base.AUX);c['aux_off']=mode
                        if exp.startswith('entanglement'):
                            c['basis']='zz' if condition==0 else 'mw_detuned'
                            c['ion_check']=dict(enabled=True,ea_us=10.,ec_us=20.,threshold_ea=10,threshold_ec=10)
                        c=base.validate(exp,c)
                        events,rows=base.simulate(base.build(exp,c,condition))
                        old=dict(c,aux_off='both');baseline,expected=base.simulate(base.build(exp,old,condition))
                        self.assertEqual(rows,expected)
                        output=base.m.OUTPUTS[base.AUX]
                        if exp.startswith('entanglement'):
                            mw=[base.m.OUTPUTS[r] for r in ('MW_A','MW_C')]
                            counters=[base.m.hd.PMTFA_counter_enable,base.m.hd.PMTFC_counter_enable]
                            port=base.m.hd.counter_control_port
                        else:
                            mw=[base.m.OUTPUTS[c['roles']['MW']]]
                            h=base.rabi.hardware(c['roles']);counters=[h.PMT_counter_enable];port=h.counter_control_port
                        for event in events:
                            if any(base.level(event,p) for p in mw):
                                self.assertEqual(base.level(event,output),int(mode=='detection'),event[3])
                            if event[2].get(port,0)&sum(1<<bit for bit in counters):
                                self.assertEqual(base.level(event,output),int(mode=='mw'),event[3])
                        def widths(es,p,b):
                            edges=base.edges(es,p,b)
                            return [end[0]-start[0] for start,end in zip(edges[::2],edges[1::2])]
                        for p,b in [(p[1],p[2]) for p in mw]+[(port,b) for b in counters]:
                            self.assertEqual(widths(events,p,b),widths(baseline,p,b))
                        self.assertEqual(base.level(events[-1],output),1)
                        if exp in ('rabi','spam') and condition==0 and mode=='mw':
                            self.assertEqual([level for _,level in base.edges(events,output[1],output[2])],[1])

    def test_ramsey_aux_stays_off_across_free_evolution(self):
        with base.m.scope(base.PROFILE,'ramsey'):
            for mode in ('mw','both'):
                c=base.settings('ramsey',base.AUX);c['aux_off']=mode
                program=base.build('ramsey',c);events,_=base.simulate(program)
                mw=base.m.OUTPUTS[c['roles']['MW']];aux=base.m.OUTPUTS[base.AUX]
                firsts=[e[0] for e in events if e[1]==program.label_dict['first_microwave']]
                seconds=[e[0] for e in events if e[1]==program.label_dict['second_microwave']]
                for first,second in zip(firsts,seconds):
                    self.assertTrue(all(base.level(e,aux)==0 for e in events if first<=e[0]<=second))

    def test_legacy_defaults_and_queue_modes(self):
        from labremote.configuration.experiment_settings import pack,unpack
        for exp in EXPERIMENTS:
            with base.m.scope(base.PROFILE,exp):
                c=base.settings(exp,base.AUX);c.pop('aux_off',None)
                self.assertEqual(base.validate(exp,c)['aux_off'],'both')
                for mode in ('mw','detection','both'):
                    c['aux_off']=mode
                    editor=__import__('labremote.ui.experiment_mapping',fromlist=['MappingEditor']).MappingEditor(
                        base.SimpleNamespace(profile=base.PROFILE),exp,c)
                    self.addCleanup(editor.deleteLater)
                    self.assertEqual(editor.aux_off.currentData(),mode)
                    saved=unpack(pack(editor.apply(c)))
                    self.assertEqual(saved['aux_off'],mode)
                c['aux_off']='invalid'
                with self.assertRaises(ValueError):base.validate(exp,c)

    def test_continuous_rabi_spam_modes_include_zero_mw_branch(self):
        for exp in ('rabi','spam'):
            with base.m.scope(base.PROFILE,exp):
                module=import_module('labremote.experiments.characterization.'+exp+'.sequence')
                for mode in ('mw','detection','both'):
                    c=base.settings(exp,base.AUX);c['aux_off']=mode;h=base.rabi.hardware(c['roles'])
                    events,_=base.simulate(module.build_sweep_program(c,h));aux=base.m.OUTPUTS[base.AUX];mw=base.m.OUTPUTS[c['roles']['MW']]
                    for e in events:
                        if base.level(e,mw):self.assertEqual(base.level(e,aux),int(mode=='detection'))
                        if e[2].get(h.counter_control_port,0)&(1<<h.PMT_counter_enable):self.assertEqual(base.level(e,aux),int(mode=='mw'))


if __name__=='__main__':unittest.main()
