"""Offline AUX control-flow, timing, cleanup and Queue settings checks."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import threading
import unittest
from copy import deepcopy
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PyQt5 import QtWidgets as W
from labremote.devices.fpga import mapping as m, routing
from labremote.devices.fpga.auxiliary import EXPERIMENTS
from labremote.configuration.experiment_settings import pack, unpack, plan
from labremote.experiments.characterization.rabi import model as rabi
from labremote.experiments.characterization.shared import pulse_model
from labremote.runtime.errors import OperationCancelled

APP = W.QApplication.instance() or W.QApplication([])
document = m.default_document('aux_test')
pins = dict(m.DEFAULT_ROLES, TRIG='ja_7', MW_A='jc_0', MW_C='jc_2')
bindings = {role:document['pins'][pin] for role,pin in pins.items() if pin}
document['role_bindings'] = {exp:dict(bindings) for exp in m.EXPERIMENTS}
PROFILE = m.Profile(document)
AUX = 'signal:' + document['pins']['jd_7']


def settings(exp, aux=None):
    if exp == 'rabi':
        c = rabi.defaults('EA')
        c.update(N_average=2, N_qubit_control=3)
    elif exp in ('ramsey', 'spam'):
        c = pulse_model.defaults(exp, 'EA')
        c.update(N_average=2)
        c.update(dict(max_precession_count=3, precession_time=65541) if exp=='ramsey' else dict(N_repeat=1))
    else:
        c = import_module('labremote.experiments.'+exp+'.config').defaults()
        c.update(groups_per_loop=2, fpga_loops=1, inner_trials=2, batches=1)
        if exp=='entanglement': c['mirror_wait_ms'] = .5
    c = routing.normalize(c, exp, profile=PROFILE)
    c['fpga_mapping' if exp.startswith('entanglement') else 'roles']['AUX'] = aux
    return c


def build(exp, c, condition=1):
    if exp.startswith('entanglement'):
        return import_module('labremote.experiments.'+exp+'.sequence').build_program(c)
    h = rabi.hardware(c['roles'])
    module = import_module('labremote.experiments.characterization.'+exp+'.sequence')
    if exp=='rabi': return module.setup_rabi_program(condition,c,h)
    if exp=='spam': return module.build_program(condition,c,h)
    return module.build_program(c,h)


def validate(exp,c):
    if exp.startswith('entanglement'):
        return import_module('labremote.experiments.'+exp+'.config').validate(c)
    return rabi.validate(c) if exp=='rabi' else pulse_model.validate(exp,c)


def simulate(program, herald=2, guard_counts=None, *, arrivals=None, transfer_clocks=None,
             missing_sync=(), readout_counts=None):
    """Execute compiled branches. Optional raw (SYNC, PMTA, PMTC) by 1-based trial."""
    program.program(show=False, target=Mock())
    registers=[0]*32;memory=[0]*1024;ports={};events=[];fifo=[]
    pc=clock=trials=0
    readout_iter=iter(readout_counts or ())
    h=m.hd
    for _ in range(100000):
        _,op,a,b,c,imm,target,comment=program.program_list[pc]
        nxt=pc+1;cost=1
        if transfer_clocks is not None and op in ('write','stop'):
            transfer_clocks.append((op,clock))
        if pc==program.label_dict.get('trial'):trials+=1
        if op=='loadi':registers[c]=imm
        elif op=='addi':registers[c]=(registers[a]+imm)&65535
        elif op=='add':registers[c]=(registers[a]+registers[b])&65535
        elif op=='sub':registers[c]=(registers[a]-registers[b])&65535
        elif op=='store_word':memory[registers[a]]=registers[c]
        elif op=='load_word':registers[c]=memory[registers[a]]
        elif op in ('blti','beqi','blt','beq'):
            cost=2
            reference=b*256+c if op.endswith('i') else registers[b]
            yes=registers[a]<reference if op.startswith('blt') else (registers[a]&imm)==(reference&imm)
            if yes:nxt=program.label_dict[target]
        elif op=='jump':nxt=program.label_dict[target]
        elif op=='waiti':cost=b*256+c+2
        elif op=='set':
            ports[c]=(ports.get(c,0)&~target)|(imm&target)
            events.append((clock,pc,dict(ports),comment,c,imm,target))
        elif op=='read':
            values={h.Trigger_level:((1<<h.PMTA_stopwatch_stopped_TLI)|(1<<h.PMTC_stopwatch_stopped_TLI)) if trials==herald else 0,
                    h.SYNC_stopwatch_result:0,h.PMTA_stopwatch_result:100,h.PMTC_stopwatch_result:100}
            if arrivals is not None:
                sync,ta,tc=arrivals.get(trials,(0,None,None))
                values[h.Trigger_level]=((ta is not None)<<h.PMTA_stopwatch_stopped_TLI |
                                         (tc is not None)<<h.PMTC_stopwatch_stopped_TLI)
                values[h.SYNC_stopwatch_result]=sync
                values[h.PMTA_stopwatch_result]=ta or 0
                values[h.PMTC_stopwatch_result]=tc or 0
            if trials not in missing_sync:
                values[h.Trigger_level] |= 1 << h.SYNC_stopwatch_stopped_TLI
            registers[c]=values.get(imm,7)
            if readout_counts is not None and c in (23,24) and program.label_dict['detect'] <= pc < program.label_dict['decide_init']:
                registers[c]=next(readout_iter)
            if guard_counts is not None and c in (27,28,29,30):
                stage='end' if pc>=program.label_dict['transfer_statistics'] else 'start'
                counts=guard_counts[stage] if isinstance(guard_counts,dict) else guard_counts
                registers[c]=counts[(c-27)//2][(c-27)%2]
        elif op=='write':fifo.append([registers[a],registers[b],registers[c],imm])
        elif op=='stop':return events,fifo
        elif op not in ('trigger_out','nop'):raise AssertionError(op)
        pc=nxt;clock+=cost
    raise AssertionError('Sequence failed to terminate')


def level(event, output):
    _,port,bit=output
    return (event[2].get(port,0)>>bit)&1


def edges(events, port, bit):
    state=0;result=[]
    for event in events:
        new=(event[2].get(port,0)>>bit)&1
        if new!=state:result.append((event[0],new));state=new
    return result


class SequenceTests(unittest.TestCase):
    def test_disabled_matches_previous_program_exactly(self):
        # Load each builder from HEAD into a separate module; compare real opcodes.
        import subprocess, types
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp),m.scope(PROFILE,exp):
                path=('labremote/experiments/'+exp if exp.startswith('entanglement') else
                      'labremote/experiments/characterization/'+exp)+'/sequence.py'
                source=subprocess.check_output(['git','show','HEAD:'+path],text=True,encoding='utf-8')
                old=types.ModuleType('old_aux_sequence')
                old.__package__=path.rsplit('/',1)[0].replace('/','.')
                exec(compile(source,path,'exec'),old.__dict__)
                if exp.startswith('entanglement') and hasattr(old,'emit_trailer'):
                    fifo_path='labremote/experiments/entanglement/fifo.py'
                    fifo_source=subprocess.check_output(['git','show','HEAD:'+fifo_path],text=True,encoding='utf-8')
                    fifo=types.ModuleType('old_fifo')
                    exec(compile(fifo_source,fifo_path,'exec'),fifo.__dict__)
                    old.emit_trailer=fifo.emit_trailer
                c=settings(exp)
                current=build(exp,c)
                if exp.startswith('entanglement'):previous=old.build_program(c)
                elif exp=='rabi':previous=old.setup_rabi_program(1,c,rabi.hardware(c['roles']))
                elif exp=='spam':previous=old.build_program(1,c,rabi.hardware(c['roles']))
                else:previous=old.build_program(c,rabi.hardware(c['roles']))
                if exp.startswith('entanglement') and not hasattr(previous,'missing_sync'):
                    # v5 adds a SYNC counter write after all experimental outputs.
                    for arrivals in ({2:(0,100,100)}, {}, {1:(1,0,122),2:(0,83,87),
                                      3:(2,121,None),4:(0,None,100)}):
                        now,old_times=[],[]
                        events,rows=simulate(current,arrivals=arrivals,transfer_clocks=now)
                        old_events,old_rows=simulate(previous,arrivals=arrivals,transfer_clocks=old_times)
                        self.assertEqual(events,old_events)
                        self.assertEqual(rows[-2],[0,0,0,109])
                        self.assertEqual(rows[:-2],old_rows[:-1])
                        if old_rows[-1][-1]==108:self.assertEqual(rows[-1],old_rows[-1])
                        self.assertEqual(now[:-3],old_times[:-2])
                        self.assertEqual(now[-2:],[(op,t+1) for op,t in old_times[-2:]])
                else:
                    self.assertEqual(current.program_list,previous.program_list)
                    self.assertEqual(current.label_dict,previous.label_dict)

    def test_mw_detection_initialization_and_timing(self):
        for exp in EXPERIMENTS:
            for condition in (0,1):
                auxiliaries=(AUX, 'signal:'+document['pins']['jc_7'])
                if not exp.startswith('entanglement'):auxiliaries+=('signal:'+document['pins']['ja_0'],)
                for aux in auxiliaries:
                    with self.subTest(exp=exp,condition=condition,aux=aux),m.scope(PROFILE,exp):
                        c=settings(exp,aux);original=settings(exp)
                        if exp.startswith('entanglement'):
                            c['basis']=original['basis']='zz' if condition==0 else 'mw_detuned'
                        validate(exp,c)
                        program=build(exp,c,condition)
                        events,rows=simulate(program)
                        baseline,oldrows=simulate(build(exp,original,condition))
                        self.assertEqual(rows,oldrows)
                        output=m.OUTPUTS[aux]
                        mw=[m.OUTPUTS[x] for x in ('MW_A','MW_C')] if exp.startswith('entanglement') else [m.OUTPUTS[c['roles']['MW']]]
                        init=[m.OUTPUTS[x] for x in ('EOM_2GA','EOM_2GC')] if exp.startswith('entanglement') else [m.OUTPUTS[c['roles']['EOM_2G']]]
                        counters=[m.hd.PMTFA_counter_enable,m.hd.PMTFC_counter_enable] if exp.startswith('entanglement') else [rabi.hardware(c['roles']).PMT_counter_enable]
                        mask=sum(1<<bit for bit in counters);counter_port=m.hd.counter_control_port
                        started=False
                        for event in events:
                            if event[4]==output[1] and event[6]&(1<<output[2]):started=True
                            if not started:continue
                            if any(level(event,x) for x in mw) or event[2].get(counter_port,0)&mask:
                                self.assertEqual(level(event,output),0, (exp,event[3]))
                            if any(level(event,x) for x in init):
                                self.assertEqual(level(event,output),1,(exp,event[3]))
                        self.assertEqual(level(events[-1],output),1)
                        # AUX commands may shift a shot's start, never MW widths/gaps or count windows.
                        for port,bit in [(x[1],x[2]) for x in mw]+[(counter_port,b) for b in counters]:
                            on=edges(events,port,bit);off=edges(baseline,port,bit)
                            self.assertEqual([v for _,v in on],[v for _,v in off])
                            self.assertEqual([on[i+1][0]-on[i][0] for i in range(0,len(on),2)],
                                             [off[i+1][0]-off[i][0] for i in range(0,len(off),2)])
                        if exp=='ramsey':
                            # Every inter-pulse gap stays OFF, including long-delay loop branches.
                            lo=program.label_dict['first_microwave'];hi=program.label_dict['second_microwave']
                            for event in events:
                                if lo<=event[1]<=hi:self.assertEqual(level(event,output),0)
                            e=edges(events,mw[0][1],mw[0][2]);base=edges(baseline,mw[0][1],mw[0][2])
                            self.assertEqual([e[i+1][0]-e[i][0] for i in (5,9,13,17)],
                                             [base[i+1][0]-base[i][0] for i in (5,9,13,17)])

    def test_re_exhaustion_never_turns_aux_off_and_no_mirror_preserves_ccd(self):
        for exp in ('entanglement','entanglement_no_mirror'):
            with m.scope(PROFILE,exp):
                c=settings(exp,AUX);events,_=simulate(build(exp,c),herald=None)
                output=m.OUTPUTS[AUX]
                self.assertTrue(all(level(e,output)==1 for e in events[1:]))
                if exp=='entanglement_no_mirror':
                    for e in simulate(build(exp,c))[0]:
                        for role in ('CCD_EA','CCD_EC'):
                            _,port,bit=m.OUTPUTS[role]
                            self.assertFalse(e[4]==port and e[6]&(1<<bit))


class SettingsTests(unittest.TestCase):
    def test_roundtrip_old_settings_and_invalid_pins(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp),m.scope(PROFILE,exp):
                c=settings(exp,AUX)
                self.assertEqual(unpack(pack(c)),c)
                key='fpga_mapping' if exp.startswith('entanglement') else 'roles'
                old=deepcopy(c);old[key].pop('AUX')
                self.assertIsNone(unpack(pack(old))[key]['AUX'])
                validate(exp,old)
                for bad in ('','signal:Missing', 'signal:'+document['pins']['jb_0'],
                            c[key]['AOMA' if exp.startswith('entanglement') else 'AOM']):
                    invalid=deepcopy(c);invalid[key]['AUX']=bad
                    with self.assertRaises((ValueError,AttributeError)):validate(exp,invalid)

    def test_ui_toggle_and_queue_conditions_share_one_editor(self):
        from labremote.ui.queue_fpga import QueueFPGASettings
        for exp in EXPERIMENTS:
            c=settings(exp)
            params=dict(fpga=PROFILE.device_id,settings=c)
            if exp=='rabi':params['kind']='RabiTab'
            elif exp=='ramsey':params.update(kind='PulseExperimentTab',experiment_kind='ramsey')
            kind=exp if exp!='ramsey' else None
            job=dict(parameters=params,fpga_profiles={PROFILE.device_id:PROFILE.document()})
            target=W.QComboBox();target.addItem('Test FPGA',PROFILE.device_id)
            panel=QueueFPGASettings(job,target,None,kind)
            host=W.QWidget();layout=W.QVBoxLayout(host)
            panel.attach_auxiliary_conditions(layout)
            self.addCleanup(panel.deleteLater);self.addCleanup(host.deleteLater)
            editor=panel.editors[0][1];box,path=editor.optional['AUX']
            self.assertFalse(box.isChecked())
            self.assertIs(editor.auxiliary_panel.parent(),panel.auxiliary_conditions)
            box.setChecked(True)
            with self.assertRaises(ValueError):panel.value(params)
            editor.choices[path].setCurrentText(AUX)
            saved,profile=panel.value(params)
            self.assertEqual(routing.get(saved,('settings',)+path),AUX)
            frozen=dict(job,parameters=saved,fpga_profiles={PROFILE.device_id:profile})
            decoded=plan(plan(frozen,encode=True),encode=False)
            self.assertEqual(routing.get(decoded['parameters'],('settings',)+path),AUX)
            panel.set_parameters(decoded['parameters'],replace_mapping=True)
            editor=panel.editors[0][1];box,path=editor.optional['AUX']
            self.assertTrue(box.isChecked());box.setChecked(False)
            saved,_=panel.value(decoded['parameters'])
            self.assertIsNone(routing.get(saved,('settings',)+path))
        APP.processEvents()

    def test_spam_scan_propagates_aux_to_every_point(self):
        from labremote.experiments.characterization.spam_scan import model
        with m.scope(PROFILE,'spam'):
            axis=lambda parameter,a,b:dict(family='spam',device='',channel='',parameter=parameter,start=a,stop=b,points=2,settle_s=0)
            c=dict(schema_version=1,experiment='spam_2d',spam=settings('spam',AUX),
                   x=axis('T_PI',10,20),y=axis('T_det',20,30),restore=False)
            model.validate(c)
            for x in (10,20):
                for y in (20,30):
                    point=model.settings_at(c,x,y)
                    self.assertEqual(point['roles']['AUX'],AUX)
                    build('spam',point)

    def test_workflow_dialog_conditions_save_and_reopen(self):
        from pathlib import Path
        from labremote.runtime.workflow_queue import freeze_job
        from labremote.ui.workflow_parameters import WorkflowJobDialog
        root=Path(__file__).resolve().parents[1]
        for exp in ('spam','entanglement','entanglement_no_mirror'):
            with self.subTest(exp=exp):
                source=root/('labremote/workflow/spam.py' if exp=='spam' else 'labremote/experiments/'+exp+'/workflow.py')
                job=freeze_job(source,parameters=dict(fpga=PROFILE.device_id,settings=settings(exp)))
                job['fpga_profiles']={PROFILE.device_id:PROFILE.document()}
                dialog=WorkflowJobDialog(job)
                self.addCleanup(dialog.deleteLater)
                self.assertEqual(dialog.error.text(),'')
                editor=dialog.pin_settings.editors[0][1]
                checkbox,path=editor.optional['AUX']
                checkbox.setChecked(True);editor.choices[path].setCurrentText(AUX)
                dialog.tabs.setCurrentIndex(dialog.mapping_index)
                dialog.tabs.setCurrentIndex(0)
                dialog.tabs.setCurrentIndex(dialog.json_index)
                dialog.tabs.setCurrentIndex(0)
                dialog.accept()
                self.assertEqual(dialog.result(),W.QDialog.Accepted,dialog.error.text())
                self.assertEqual(routing.get(dialog.job['parameters'],('settings',)+path),AUX)
                reopened=WorkflowJobDialog(dialog.job)
                self.addCleanup(reopened.deleteLater)
                editor=reopened.pin_settings.editors[0][1]
                self.assertTrue(editor.optional['AUX'][0].isChecked())
                self.assertEqual(editor.choices[path].route(),AUX)


class CleanupTests(unittest.TestCase):
    def test_cleanup_stop_and_error_restore_aux(self):
        for exp in EXPERIMENTS:
            with self.subTest(exp=exp),m.scope(PROFILE,exp):
                c=settings(exp,AUX);controller=Mock();programs=[]
                if exp in ('rabi','spam'):c.update(T_cool=50000,T_cool_repeat=7)
                controller._run.side_effect=lambda program,*args:programs.append(program)
                if exp.startswith('entanglement'):
                    module=import_module('labremote.experiments.'+exp+'.acquisition')
                    clean=lambda:module.cleanup(controller,c)
                    run=lambda token:module.run(controller,c,token,Mock(),Mock())
                elif exp=='rabi':
                    module=import_module('labremote.experiments.characterization.rabi.acquisition')
                    clean=lambda:module.cleanup(controller,c['roles'])
                    run=lambda token:module.run(controller,c,token,Mock(),Mock())
                else:
                    from labremote.experiments.characterization.shared import pulse_acquisition as module
                    from labremote.experiments.characterization.rabi.acquisition import cleanup
                    clean=lambda:cleanup(controller,c['roles'])
                    run=lambda token:module.run(controller,exp,c,token,Mock(),Mock())
                clean()
                token=threading.Event();token.set()
                with self.assertRaises(OperationCancelled):run(token)
                controller.device.fifo_data_length.return_value=0
                controller.device.start_sequencer.side_effect=TimeoutError('injected start failure')
                with self.assertRaises(TimeoutError):run(threading.Event())
                self.assertGreaterEqual(len(programs),4)
                for p in programs:
                    events,_=simulate(p)
                    self.assertEqual(level(events[-1],m.OUTPUTS[AUX]),1)


if __name__=='__main__':
    unittest.main()
