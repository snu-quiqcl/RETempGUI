"""Offline QWP sequence, FIFO, Queue, Qt and result regression tests."""
import csv
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from checks.test_measurement_aux import APP, PROFILE, m
from checks.test_continuous_characterization import Controller
from labremote.configuration import experiment_settings
from labremote.experiments.qwp_align import config, sequence, analysis, acquisition, decay_reference
from labremote.experiments.decay import sequence as decay_sequence
from labremote.runtime.errors import OperationCancelled, AcquisitionTimeout


def settings(mode, chamber='EA', **values):
    with m.scope(PROFILE,'qwp_align'):
        return config.validate(dict(config.defaults(chamber,mode), **values))


def two_pmts(mode, *, decay=2, readout=2, **values):
    with m.scope(PROFILE,'qwp_align'):
        c = settings(mode, **values)
        c['decay_pmt_count'] = decay
        def second_pmt(primary, names):
            return next(token for token in (m.signal_token(m.DEFAULT_ROLES[name]) for name in names)
                        if token != c['roles'][primary])

        c['roles']['PMT2'] = second_pmt('PMT1', ('PMTC', 'PMTA')) if decay == 2 else None
        if mode == 'readout':
            c['readout_pmt_count'] = readout
            c['roles']['READOUT2'] = second_pmt('READOUT', ('PMTFC', 'PMTFA')) if readout == 2 else None
        return config.validate(c)


def simulate(c, program, pulses, *, trace=True):
    """Interpret the actual compiled instructions with scripted (delay, photons) per TRIG.
    None delay = no PMT, 'no_sync' = PMT alone. Start with dirty RAM/registers.
    """
    program.program(show=False, target=Mock())
    h = sequence.hardware(c)
    regs = [65535]*32
    memory = [65535]*1024
    ports = [0]*4
    rows, events = [], []
    pc = t = index = 0
    inputs = {}
    mw_bit = m.OUTPUTS[c['roles']['MW']][2]
    while True:
        if t > 10**11:
            raise AssertionError('QWP sequence failed to terminate')
        _, op, a,b,k,imm,target,comment = program.program_list[pc]
        pc += 1
        t += 1
        if op == 'loadi':
            regs[k] = imm
        elif op == 'addi':
            regs[k] = (regs[a]+imm)&65535
        elif op == 'sub':
            regs[k] = (regs[a]-regs[b])&65535
        elif op == 'subi':
            regs[k] = (regs[a]-imm)&65535
        elif op == 'load_word':
            regs[k] = memory[regs[a]]
        elif op == 'store_word':
            memory[regs[a]] = regs[k]
        elif op == 'waiti':
            t += b*256+k+1
        elif op in ('blti','beqi','blt','beq'):
            t += 1
            ref = b*256+k if op.endswith('i') else regs[b]
            if (regs[a] < ref if op.startswith('blt') else (regs[a]&imm) == (ref&imm)):
                pc = program.label_dict[target]
        elif op == 'jump':
            pc = program.label_dict[target]
        elif op == 'set':
            ports[k] = (ports[k]&~target) | (imm&target)
            if trace:
                events.append((t,comment,(ports[m.hd.external_slow_port]>>mw_bit)&1,
                               ports[m.hd.external_control_port],ports[m.hd.counter_control_port],
                               ports[m.hd.external_slow_port]))
            if comment == 'Optical pulse' or pc-1 == program.label_dict.get('trial'):
                dt, count = pulses[index]
                index += 1
                dt, dt2 = dt if isinstance(dt, tuple) else (dt, None)
                count, count2 = count if isinstance(count, tuple) else (count, 0)
                flags = 0
                if dt != 'no_sync':
                    flags |= 1<<h.SYNC_stopwatch_stopped_TLI
                if dt is not None:
                    flags |= 1<<h.PMT1_stopwatch_stopped_TLI
                inputs = {h.Trigger_level:flags, h.SYNC_stopwatch_result:30,
                          h.PMT1_stopwatch_result:30+(dt if type(dt) is int else 80)}
                if c['decay_pmt_count'] == 2:
                    if dt2 is not None:
                        inputs[h.Trigger_level] |= 1<<h.PMT2_stopwatch_stopped_TLI
                    inputs[h.PMT2_stopwatch_result] = 30+(dt2 or 0)
                if c['mode']=='readout':
                    inputs[getattr(m.hd,c['roles']['READOUT']+'_counter_result')] = count
                    if c['readout_pmt_count'] == 2:
                        inputs[getattr(m.hd,c['roles']['READOUT2']+'_counter_result')] = count2
        elif op == 'read':
            regs[k] = inputs[imm]
        elif op == 'write':
            rows.append([regs[a],regs[b],regs[k],imm])
        elif op == 'stop':
            return rows, events, index
        elif op not in ('trigger_out','nop'):
            raise AssertionError(op)


class SequenceTests(unittest.TestCase):
    def setUp(self):
        ctx = m.scope(PROFILE, 'qwp_align')
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None,None,None)

    def test_decay_reference_uses_legacy_loops_and_tag_100(self):
        for chamber in ('EA', 'EC'):
            with self.subTest(chamber=chamber):
                self.check_decay_reference(chamber)
        for c in (settings('mw_decay'), settings('mw_decay','EC'),
                  settings('readout',batch_trials=4,wo_cooling_number=5)):
            with self.assertRaises(ValueError):
                decay_reference.settings(c)

    def check_decay_reference(self, chamber):
        for n in (1, 2):
            c = two_pmts('readout', chamber=chamber, decay=n, readout=1, batch_trials=9, max_attempts=7,
                         wo_cooling_number=3, DECAY_THRESHOLD=70, MAX_TIME_DIFFERENCE=102)
            ref = decay_reference.settings(c)
            self.assertEqual(ref['chamber'], chamber)
            self.assertEqual(ref['mode'], '171_single' if n == 1 else '171_dual')
            self.assertEqual((ref['run_number'], ref['outer_loop_in_fpga'], ref['outer_loop']), (2,1,1))
            self.assertEqual(ref['roles']['SYNC'],c['roles']['SYNC'])
            self.assertNotIn('MW',ref['roles'])
            self.assertNotIn('READOUT',ref['roles'])
            pulses = [(69,0),((70,71),0),('no_sync',0),(None,0),(101,0),(102,0)]
            original, _, _ = simulate(c,decay_sequence.build_program(ref),pulses)
            p = sequence.build_reference(c,ref)
            rows, _, count = simulate(c,p,pulses)
            self.assertEqual(rows[1:], original)
            self.assertEqual(rows[0],[6,0,5,115])
            self.assertEqual(count,6)
            data = decay_reference.decode(c,rows)
            stats = analysis.summarize(data,70)
            self.assertEqual(stats['decay_channels'],[2,1][:n])
            self.assertEqual(stats['prompt_channels'],[1,0][:n])
            self.assertEqual(data['valid_sync'],5)
            self.assertEqual(analysis.progress(c,data),(6,6))
            self.assertIn('SYNC 검출 5 / 6회 (83.33%) · 미검출 1회', analysis.summary_text(data,stats))
            legacy = dict(data,valid_sync=None)
            analysis.validate_result(c,legacy)
            self.assertIn('검출 횟수 기록 없음',analysis.summary_text(legacy,stats))
            with self.assertRaises(ValueError):
                decay_reference.decode(c,original)
            with self.assertRaises(ValueError):
                decay_reference.decode(c,[[6,0,0,115]]+original)
            with self.assertRaises(ValueError):
                decay_reference.decode(c,rows[:-1])
            rows[-1][3] = 115
            with self.assertRaises(ValueError):
                decay_reference.decode(c,rows)
            empty = decay_reference.decode(c,[[6,0,0,115]]+[[0,0,0,100]]*len(original))
            self.assertIn('미검출 6회',analysis.summary_text(empty,analysis.summarize(empty,70)))
            empty['valid_sync'] = 7
            with self.assertRaises(ValueError):
                analysis.validate_result(c,empty)

    def test_readout_matches_decay_bytes_including_sync_branch(self):
        for chamber in ('EA', 'EC'):
            with self.subTest(chamber=chamber):
                self.check_readout_bytes(chamber)

    def check_readout_bytes(self, chamber):
        def upload(program):
            target = Mock()
            program.program(show=False, target=target)
            return [call.args for call in target.load_prog.call_args_list]

        for decay in (1, 2):
            for readout in (1, 2):
                for aux in (False, True):
                    with self.subTest(decay=decay, readout=readout, aux=aux):
                        c = two_pmts('readout', chamber=chamber, decay=decay, readout=readout,
                                     waiting_time_for_AOM_off=30, waiting_time_for_AOM_on=50,
                                     waiting_time_for_stopwatch=21, wo_cooling_number=3,
                                     batch_trials=11, max_attempts=11, goal=4)
                        if not aux:
                            c['roles'].update(AUX1=None, AUX2=None)
                        original = decay_sequence.build_program(decay_reference.settings(c))
                        batch = sequence.readout_batch(c,0,0)
                        program = sequence.build_program(c,batch)
                        end = next(row[0]+1 for row in original.program_list if row[1]=='beqi')
                        self.assertEqual(upload(program)[:end],upload(original)[:end])
                        comparison = sequence.build_reference(c,decay_reference.settings(c))
                        self.assertEqual(upload(comparison)[:end+1],upload(program)[:end+1])
                        self.assertEqual(program.decide_init[0], original.decide_init[0])
                        self.assertEqual(program.program_list[end-1][2:6],
                                         [2,0,0,1 << sequence.hardware(c).SYNC_stopwatch_stopped_TLI])
                        self.assertEqual(program.program_list[program.decide_init[0]+1][1:5],
                                         ['waiti',0,0,c['waiting_time_for_AOM_on']-3])
                        # Dirty registers at entry and a partial last cooling group.
                        rows, _, n = simulate(c,program,[('no_sync',0)]*11)
                        self.assertEqual((n,rows),(11,[[11,0,0,115]]))

    def test_readout_50000_sync_and_one_gate_per_valid_trial(self):
        for chamber in ('EA', 'EC'):
            with self.subTest(chamber=chamber):
                self.check_readout_gates(chamber)

    def check_readout_gates(self, chamber):
        c = two_pmts('readout', chamber=chamber, batch_trials=50000, max_attempts=50000,
                     wo_cooling_number=10, DECAY_THRESHOLD=70, MAX_TIME_DIFFERENCE=120)
        c['roles'].update(READOUT=c['roles']['PMT1'], READOUT2=c['roles']['PMT2'])
        batch = sequence.readout_batch(c,0,0)
        program = sequence.build_program(c,batch)
        pulses = [(None,0)]*49997 + [((69,120),0), ((70,119),(3,4)), ((None,82),(2,0))]
        rows, _, n = simulate(c,program,pulses,trace=False)
        self.assertEqual(n,50000)
        self.assertEqual(rows[-1],[50000,2,50000,115])
        self.assertEqual(acquisition.decode(c,batch,rows)['events'],
                         [(49999,70,119,3,4),(50000,None,82,2,0)])

        # No cooling, new trigger or initialization between coincidence and readout.
        c['goal'] = 1
        batch = sequence.readout_batch(c,0,0)
        rows, events, n = simulate(c,sequence.build_program(c,batch),[('no_sync',0),((70,71),(0,1))])
        self.assertEqual((n,rows[-1]),(2,[2,1,1,115]))
        h = sequence.hardware(c)
        trigger = max(i for i,e in enumerate(events) if e[3] & (1 << h.TRIG_out))
        gate, = [i for i,e in enumerate(events) if e[1]=='Readout']
        self.assertGreater(gate,trigger)
        self.assertTrue(all(not e[3] & (1 << h.AOM_out) for e in events[trigger:gate]))
        self.assertEqual(events[gate][3] & ((1<<h.EOM_7G1_out)|(1<<h.EOM_7G2_out)|(1<<h.EOM_2G_out)),0)
        self.assertTrue(events[gate][4])
        self.assertFalse(events[gate+1][4])

    def test_readout_aux_only_during_accepted_fluorescence(self):
        for chamber in ('EA', 'EC'):
            for decay, readout in ((1,1),(1,2),(2,1),(2,2)):
                with self.subTest(chamber=chamber, decay=decay, readout=readout):
                    c = two_pmts('readout', chamber=chamber, decay=decay, readout=readout,
                                 aux1_start=1, aux1_detection=0, aux1_end=0,
                                 aux2_start=0, aux2_detection=1, aux2_end=0,
                                 max_attempts=5, goal=2, wo_cooling_number=1)
                    batch = sequence.readout_batch(c,0,0)
                    a, b = (1 << m.OUTPUTS[c['roles'][key]][2] for key in ('AUX1','AUX2'))
                    pulses = [('no_sync',0),(69,0),((70,71),(1,2)),(None,0),(80,0)]
                    program = sequence.build_program(c,batch)
                    rows, events, n = simulate(c,program,pulses)
                    self.assertEqual((n,rows[-1]),(5,[5,2,4,115]))
                    moves = [(e[1],e[5]) for e in events if e[1] in ('AUX detection','AUX restore')]
                    self.assertEqual(moves,[('AUX detection',b),('AUX restore',a)]*2)
                    trig = 1 << sequence.hardware(c).TRIG_out
                    self.assertEqual([e[5] for e in events if e[3] & trig],[a]*5)
                    self.assertEqual([e[5] for e in events if e[4]],[b]*4)
                    self.assertEqual(events[-1][5],a)
                    # Exactly one masked write on each side of the unchanged gate.
                    ops = program.program_list
                    begin = next(i for i,r in enumerate(ops) if r[-1]=='AUX detection')
                    end = next(i for i,r in enumerate(ops) if r[-1]=='AUX restore')
                    self.assertEqual([r[1] for r in ops[begin+1:end]],
                                     ['trigger_out','set','set','waiti','set']+['read']*readout)
                    self.assertEqual(ops[end+1][-1],'Cooling after readout')
                    self.assertEqual([ops[i][6] for i in (begin,end)],[a | b]*2)
                    _, cleanup, _ = simulate(c,sequence.cleanup_program(c),[])
                    self.assertEqual(cleanup[-1][5],0)
                    ref = sequence.build_reference(c,decay_reference.settings(c))
                    _, reference, _ = simulate(c,ref,pulses)
                    self.assertTrue(all(e[5]==a for e in reference if e[3] & trig))
                    self.assertFalse(any(e[1]=='AUX detection' for e in reference))

    def test_readout_aux_legacy_levels_and_unused_outputs(self):
        c = settings('readout',aux1_start=0,aux2_start=1)
        del c['aux1_detection'], c['aux2_detection']
        upgraded = config.validate(c)
        self.assertEqual((upgraded['aux1_detection'],upgraded['aux2_detection']),(0,1))
        self.assertNotIn('aux1_detection',c)
        for invalid in (-1,2,True,0.5):
            with self.assertRaises(ValueError):
                config.validate(dict(upgraded,aux1_detection=invalid))
        with self.assertRaises(ValueError):
            config.validate(dict(settings('mw_decay'),aux1_detection=0))
        batch = sequence.readout_batch(upgraded,0,0)
        for enabled in (True,False):
            c = dict(upgraded,roles=dict(upgraded['roles']))
            if not enabled:
                c['roles']['AUX1'] = None
                c['aux1_detection'] = 1
            ops = sequence.build_program(c,batch).program_list
            self.assertFalse(any(r[-1] in ('AUX detection','AUX restore') for r in ops))
            c['aux2_detection'] = 0
            ops = sequence.build_program(c,batch).program_list
            mask = 1 << m.OUTPUTS[c['roles']['AUX2']][2]
            self.assertEqual([(r[5],r[6]) for r in ops if r[-1] in ('AUX detection','AUX restore')],
                             [(0,mask),(mask,mask)])

    def test_dual_mw_counts_and_reanalysis(self):
        for block, limit in ((2,8),(4,3),(0,8)):
            c = two_pmts('mw_decay', shots=8, block_size=block, batch_trials=limit)
            data = analysis.empty(c)
            delays = [(70,80), (90,85), (None,71), (74,None), (69,100), (102,-1), ('no_sync',79), (95,95)]
            pos = [0,0]
            for batch in sequence.mw_batches(c):
                pulses = []
                for _ in range(batch.repeats):
                    for level in batch.levels:
                        for _ in range(batch.pulses):
                            pulses.append((delays[pos[level]] if level else (76,None), 0))
                            pos[level] += 1
                rows,_,_ = simulate(c,sequence.build_program(c,batch),pulses)
                decoded = acquisition.decode(c,batch,rows)
                analysis.accumulate(data,decoded)
                rows[0][2] = 42
                with self.assertRaises(ValueError):
                    acquisition.decode(c,batch,rows)
            analysis.validate_result(c,data)
            self.assertEqual(data['on']['valid_sync'],7)
            self.assertEqual(data['on']['histogram'][95],2)
            self.assertEqual(analysis.summarize(data,70)['on'],
                             dict(counts=6,rate=.75,pmt1=4,pmt2=5,both=3,photons=9))
            for cut in range(70,102):
                expected = sum(a != 'no_sync' and any(t is not None and cut<=t<102 for t in (a,b))
                               for a,b in delays)
                stats = analysis.summarize(data,cut)
                self.assertEqual(stats['on']['counts'],expected)
                self.assertEqual(stats['off']['counts'],8 if cut<=76 else 0)
            self.assertEqual(analysis.summarize(analysis.channel_view(data,'pmt2'),70)['on']['counts'],5)

    def test_independent_pmt_counts_and_simultaneous_readout(self):
        for decay,readout in ((1,2),(2,1),(2,2)):
            c = two_pmts('readout', decay=decay, readout=readout, goal=3, max_attempts=6)
            batch = sequence.readout_batch(c,0,0)
            pulses = [((69,102), (7,9)), (('no_sync',70), (3,4)), ((70,None), (0,0)),
                      ((-1,80), (0,2)), ((80,95), (1,1)), ((101,None), (65535,65535))]
            program = sequence.build_program(c,batch)
            rows, events, n = simulate(c,program,pulses)
            h = sequence.hardware(c)
            watches = ['SYNC','PMT1'] + (['PMT2'] if decay == 2 else [])
            masks = [sum(1 << getattr(h, role+'_stopwatch_'+action) for role in watches)
                     for action in ('reset','start')]
            masks.append(sum(1 << bit for bit in sequence.counter_bits(c,'reset')))
            self.assertEqual([op[5] for op in program.program_list if op[1]=='trigger_out'],masks)
            self.assertEqual(n, 5 if decay == 2 else 6)
            self.assertEqual(len(rows),7)
            counters = sum(1<<bit for bit in sequence.counter_bits(c,'enable'))
            self.assertEqual([e[4] for e in events if e[1]=='Readout'],[counters]*3)
            self.assertFalse(events[-1][4])
            decoded = acquisition.decode(c,batch,rows)
            self.assertEqual(decoded['valid_sync'],n-1)
            data = analysis.empty(c)
            analysis.accumulate(data,decoded)
            analysis.validate_result(c,data)
            stats = analysis.summarize(data,2)
            self.assertEqual(stats['p1'],2/3 if readout==2 else 0)
            if decay == 2:
                self.assertEqual(data['heralds'],dict(pmt1_only=1,pmt2_only=1,both=1))
                self.assertEqual(decoded['events'][1][1:3],(None,80))
            else:
                self.assertEqual(data['histogram']['131070'],1)
            if readout == 2:
                self.assertEqual(stats['per_channel']['readout2']['p1'],1/3)
                self.assertEqual(sum(data['readout1'].values()),3)
                with self.assertRaises(ValueError):
                    analysis.validate_result(c,dict(data,readout2={'0':3}))
            for bad in (rows[:-2]+rows[-1:], [rows[0],rows[3],*rows[2:]],
                        [[3,65535,65535,116],*rows[1:]], [rows[0],[3,1,2,114],*rows[2:]]):
                with self.assertRaises(ValueError):
                    acquisition.decode(c,batch,bad)

    def test_dual_limits_mapping_and_legacy_settings(self):
        for mode in config.MODES:
            old = settings(mode)
            for key, role in config.detector_options(mode).items():
                del old[key], old['roles'][role]
            self.assertEqual(config.validate(old), settings(mode))
            c = two_pmts(mode)
            self.assertEqual(experiment_settings.unpack(experiment_settings.pack(c)),c)
            for key in config.detector_options(mode):
                with self.assertRaises(ValueError):
                    config.validate(dict(c,**{key:True}))
            for key, role in config.detector_options(mode).items():
                for pin in (None,c['roles']['SYNC'],c['roles']['PMT1' if role=='PMT2' else 'READOUT']):
                    with self.assertRaises(ValueError):
                        config.validate(dict(c,roles=dict(c['roles'],**{role:pin})))
        c['roles'].update(READOUT=c['roles']['PMT2'], READOUT2=c['roles']['PMT1'])
        config.validate(c)
        b = sequence.readout_batch(c,0,0)
        self.assertEqual(b.event_limit,499)
        rows,_,n = simulate(c,sequence.build_program(c,b), [((70,80),(3,5))]*499)
        self.assertEqual((n,len(rows)),(499,999))
        self.assertEqual(acquisition.decode(c,b,rows)['events'][-1],(499,70,80,3,5))
        c = two_pmts('mw_decay', shots=1, MAX_TIME_DIFFERENCE=240)
        b, = sequence.mw_batches(c)
        rows,_,_ = simulate(c,sequence.build_program(c,b), [((239,239),0)]*2)
        self.assertEqual(acquisition.decode(c,b,rows)['channels']['off']['both_min'][239],1)

    def test_wide_mw_window_preserves_blocks_and_counts(self):
        for block in (1, 1000):
            c = two_pmts('mw_decay',shots=1000,block_size=block,MAX_TIME_DIFFERENCE=510)
            data = analysis.empty(c)
            for b in sequence.mw_batches(c):
                self.assertLessEqual(b.trials,499)
                pulses = [((509,80) if level else (None,81),0)
                          for _ in range(b.repeats) for level in b.levels for _ in range(b.pulses)]
                rows,_,_ = simulate(c,sequence.build_program(c,b),pulses,trace=False)
                self.assertLessEqual(len(rows),1000)
                analysis.accumulate(data,acquisition.decode(c,b,rows))
                with self.assertRaises(ValueError):
                    acquisition.decode(c,b,rows[1:])
            analysis.validate_result(c,data)
            self.assertEqual(analysis.summarize(data,80)['on']['both'],1000)
            self.assertEqual(analysis.summarize(data,81)['ratio'],1.)
            self.assertEqual(analysis.summarize(data,509)['on']['counts'],1000)
            self.assertEqual(analysis.summarize(data,509)['off']['counts'],0)

    def test_block_order_exact_totals_delay_and_edges(self):
        for block, batch_size in [(1,7),(3,7),(5,3),(0,3),(0,50)]:
            c = settings('mw_decay', shots=13, block_size=block, batch_trials=batch_size,
                         T_MW=6789, wo_cooling_number=2, DECAY_THRESHOLD=74)
            data = analysis.empty(c)
            levels = []
            for b in sequence.mw_batches(c):
                order = [v for _ in range(b.repeats) for v in b.levels for _ in range(b.pulses)]
                pulses = [(74 if level else 73, 0) for level in order]
                rows, events, n = simulate(c,sequence.build_program(c,b),pulses)
                self.assertEqual(n, len(pulses))
                starts = [(t,level) for t,name,level,*_ in events if name=='MW slot']
                levels.extend(v for t,v in starts)
                ends = [t for t,name,*_ in events if name=='End MW slot']
                self.assertEqual([e-s[0] for e,s in zip(ends,starts)], [6789]*n)
                self.assertEqual([v for _,name,v,*_ in events if name=='Optical pulse'], [0]*n)
                init = [t for t,name,*_ in events if name=='Initialization']
                trig = [t for t,name,*_ in events if name=='Optical pulse']
                self.assertEqual(len(set(t-i for t,i in zip(trig,init))), 1)
                analysis.accumulate(data, acquisition.decode(c,b,rows))
            expected = []
            for i in range(0,13,block or 13):
                count = min(13-i,block or 13)
                expected.extend([1]*count + [0]*count)
            self.assertEqual(levels, expected)
            self.assertEqual([data[k]['attempts'] for k in ('on','off')],[13,13])
            self.assertEqual(analysis.summarize(data,74)['off']['counts'],0)
            self.assertIsNone(analysis.summarize(data,74)['ratio'])
            self.assertEqual(analysis.summarize(data,73)['ratio'],1.)

    def test_100000_trials_and_bounded_16_bit_histograms(self):
        c = settings('mw_decay',batch_trials=65535,block_size=1000)
        b, = sequence.mw_batches(c)
        rows,_,n = simulate(c,sequence.build_program(c,b), [(70,0)]*100000,trace=False)
        d = acquisition.decode(c,b,rows)
        self.assertEqual(n, 100000)
        for channel in d['channels'].values():
            self.assertEqual(channel['histogram'][70],50000)
            self.assertEqual(channel['valid_sync'],50000)
        rows[0][3] = 999
        with self.assertRaises(ValueError):
            acquisition.decode(c,b,rows)
        c.update(shots=1000000,block_size=0)
        self.assertTrue(all(b.trials<=65535 for b in sequence.mw_batches(c)))

    def test_same_trial_readout_and_threshold_boundaries(self):
        c = settings('readout','EC',DECAY_THRESHOLD=75,goal=3,max_attempts=11)
        b = sequence.readout_batch(c,0,0)
        pulses = [(None,8),('no_sync',4),(-1,4),(74,3),(102,2),(75,0),(101,2),(76,1),(78,8)]
        rows, events, n = simulate(c,sequence.build_program(c,b),pulses)
        self.assertEqual(n,8)
        result = acquisition.decode(c,b,rows)
        self.assertEqual(result['events'],[(6,75,0),(7,101,2),(8,76,1)])
        self.assertEqual(result['valid_sync'],7)
        h = sequence.hardware(c)
        self.assertFalse(any(e[2] for e in events))
        readouts = [i for i,e in enumerate(events) if e[1]=='Readout']
        self.assertEqual(len(readouts),3)
        for i in readouts:
            previous = next(j for j in range(i-1,-1,-1) if events[j][3] & (1 << h.TRIG_out))
            self.assertTrue(all(not (e[3] & 1<<h.AOM_out) for e in events[previous:i]))
            self.assertEqual(events[i][3] & ((1<<h.EOM_7G1_out)|(1<<h.EOM_7G2_out)|(1<<h.EOM_2G_out)),0)
            self.assertTrue(events[i][4])
            self.assertFalse(events[i+1][4])
        data = analysis.empty(c)
        self.assertIsNone(analysis.summarize(data,2)['p1'])
        analysis.accumulate(data,result)
        self.assertEqual(analysis.summarize(data,2)['p1'],1/3)
        self.assertEqual(analysis.summarize(data,1)['p1'],2/3)
        for bad in (rows[:-1],rows[::-1], [rows[0],rows[0],*rows[2:]],[[6,74,0,114],*rows[1:]]):
            with self.assertRaises(ValueError):
                acquisition.decode(c,b,bad)

    def test_mapping_and_settings(self):
        for mode in config.MODES:
            for chamber in ('EA','EC'):
                c = settings(mode,chamber)
                self.assertEqual(experiment_settings.unpack(experiment_settings.pack(c)),c)
                for k,v in [('batch_trials',65536), ('TIME_INIT',4), ('DECAY_THRESHOLD',102),
                            ('MAX_TIME_DIFFERENCE',103), ('angle_deg',float('nan'))]:
                    with self.assertRaises(ValueError):
                        config.validate(dict(c,**{k:v}))
                for role, duplicate in [('MW','AUX1'),('TRIG','AOM'),('PMT1','SYNC'),('MW','PMT1')]:
                    routes = dict(c['roles'], **{role:c['roles'][duplicate]})
                    with self.assertRaises(ValueError):
                        config.validate(dict(c,roles=routes))
                if mode=='readout':
                    c['roles']['READOUT'] = c['roles']['PMT1']
                    config.validate(c)
                    c['roles']['READOUT'] = c['roles']['SYNC']
                    with self.assertRaises(ValueError):
                        config.validate(c)
                c = settings(mode,chamber)
                s = sequence.cleanup_program(c)
                _,events,_ = simulate(c,s,[])
                self.assertFalse(events[-1][2])
                self.assertFalse(events[-1][4])
                self.assertFalse(events[-1][3] & (1<<sequence.hardware(c).TRIG_out))

    def test_readout_fifo_cap_and_shared_pmt(self):
        c = settings('readout',goal=503,max_attempts=2000)
        c['roles']['READOUT'] = c['roles']['PMT1']
        data = analysis.empty(c)
        for expected in (500,3):
            b = sequence.readout_batch(c,data['attempts'],data['readouts'])
            self.assertEqual(b.event_limit,expected)
            rows,_,n = simulate(c,sequence.build_program(c,b),[(70,0)]*expected)
            self.assertEqual(len(rows),expected+1)
            self.assertEqual(n,expected)
            analysis.accumulate(data, acquisition.decode(c,b,rows))
        self.assertEqual(data['readouts'],503)
        self.assertEqual(analysis.summarize(data,2)['dark'],503)

    def test_inherit_once_without_mutating_other_tabs(self):
        from labremote.experiments.decay import config as decay
        from labremote.experiments.characterization.rabi import model as rabi
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            operations = Path(folder)
            fpga = operations/'fpga'/PROFILE.device_id
            dfile = fpga/'decay'/'EA_171_single.json'
            rfile = fpga/'characterization'/'rabi_EA.json'
            d = dict(decay.defaults('EA','171_single'),TIME_INIT=167,DECAY_THRESHOLD=79)
            r = dict(rabi.defaults('EA'),T_det=7821,N_threshold=4)
            experiment_settings.save(dfile,d)
            experiment_settings.save(rfile,r,'rabi')
            prior = dfile.read_bytes(),rfile.read_bytes()
            with patch.object(config,'ROOT',operations/'qwp_align'):
                c = config.load('EA','readout')
                self.assertEqual((c['TIME_INIT'],c['DECAY_THRESHOLD'],c['T_DET'],c['N_threshold']),
                                 (167,79,7821,4))
                experiment_settings.save(config.path('EA','readout'),dict(c,N_threshold=9))
                self.assertEqual(config.load('EA','readout')['N_threshold'],9)
                self.assertEqual(config.load('EA','mw_decay')['DECAY_THRESHOLD'],79)
                self.assertEqual((dfile.read_bytes(),rfile.read_bytes()),prior)



class PipelineTests(unittest.TestCase):
    def setUp(self):
        from labremote.devices.fpga.worker import FPGAWorker
        from labremote.devices.fpga.adapter import FPGAAdapter
        from labremote.runtime.parameters import DeviceProxy
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()
        for p in (patch('labremote.runtime.recording.RunRecord'),
                  patch('labremote.data_paths.DATA_ROOT',self.path/'data'),
                  patch.object(m,'load_profile',return_value=PROFILE),
                  patch.object(config,'ROOT',self.path/'operations'/'qwp_align'),
                  patch('labremote.ui.mapping_persistence.destination',
                        side_effect=lambda v:config.path(v.chamber,v.mode))):
            p.start()
            self.addCleanup(p.stop)
        self.worker = FPGAWorker(PROFILE.device_id)
        self.controller = Controller()
        self.device = self.controller.device
        self.device.start_sequencer = self.start
        self.worker.raw_device = self.worker.cli = raw = FPGAAdapter(self.controller)
        self.worker._execution_device = ('serial','OFFLINE_QWP')
        self.worker.ps = DeviceProxy(raw,self.worker._execution_device,'fpga')
        self.worker.start()
        self.addCleanup(self.finish)
        self.pulses = []
        self.real_build = sequence.build_program
        builder = patch.object(sequence,'build_program',side_effect=self.build)
        builder.start()
        self.addCleanup(builder.stop)

    def finish(self):
        self.worker.shutdown()
        self.assertTrue(self.worker.wait(5000))
        APP.processEvents()

    def build(self,c,b):
        self.c, self.program = c,self.real_build(c,b)
        return self.program

    def start(self):
        self.device.starts += 1
        rows,_,n = simulate(self.c,self.program,self.pulses)
        self.pulses = self.pulses[n:]
        self.device.rows = rows

    def test_offline_ui_queue_and_results(self):
        self.check_workspace(dual=False)

    def test_dual_ui_queue_and_results(self):
        self.check_workspace(dual=True)

    def test_ea_decay_button_preserves_qwp_transport_and_regular_run(self):
        self.check_decay_button('EA')

    def test_ec_decay_button_preserves_qwp_transport_and_regular_run(self):
        self.check_decay_button('EC')

    def check_decay_button(self, chamber):
        from PyQt5.QtCore import Qt
        from labremote.experiments.qwp_align.tab import QWPAlignTab, W
        v = QWPAlignTab(self.worker,chamber,'readout')
        self.addCleanup(v.deleteLater)
        self.addCleanup(v.close)
        v.setAttribute(Qt.WA_DontShowOnScreen)
        v.show()
        v.directory.setText(str(self.path))
        c = two_pmts('readout', chamber=chamber, goal=1, batch_trials=10, max_attempts=20, wo_cooling_number=5,
                     DECAY_THRESHOLD=70, MAX_TIME_DIFFERENCE=102)
        v.populate(c)
        self.assertEqual(v.value(),c)
        self.assertIn('10회',v.reference_button.text())
        with m.scope(PROFILE,'decay'):
            expected = Mock()
            sequence.build_reference(c,decay_reference.settings(c)).program(show=False,target=expected)
        self.device.load_prog = Mock()
        def send_reference():
            self.device.starts += 1
            self.device.rows = [[0,0,0,100] for _ in range(68)]
            self.device.rows[23] = [1,2,3,100]
            self.device.rows[34+24] = [4,0,0,100]
            self.device.rows.insert(0,[10,0,8,115])
        self.device.start_sequencer = send_reference
        v.reference_button.click()
        self.assertIsNotNone(v.own_handle,v.status.text())
        report = v.own_handle.wait(15)
        APP.processEvents()
        v.result_updates.flush()
        self.assertIn('FIFO 합계 10',v.summary.text())
        self.assertEqual(v.progress_bar.value(),1000)
        self.assertEqual(self.device.starts,1)
        self.assertEqual(self.device.load_prog.call_args_list,expected.load_prog.call_args_list)
        self.assertEqual(report['summary']['decay_channels'],[5,4])
        self.assertEqual(report['summary']['valid_sync'],8)
        self.assertEqual(report['summary']['missed_sync'],2)
        self.assertEqual(report['decay_reference']['mode'],'171_dual')
        self.assertEqual(report['decay_reference']['chamber'],chamber)
        folder = Path(report['folder'])
        self.assertFalse((folder/'events.csv').exists())
        self.assertTrue((folder/'qwp.png').exists())
        self.assertIn(',1,2,3,100,',(folder/'raw_fifo.csv').read_text())
        file = folder/'results.json'
        with patch.object(W.QFileDialog,'getOpenFileName',return_value=(str(file),'')):
            v.open_result()
        self.assertIn('FIFO 합계 10',v.summary.text())
        self.assertIn('SYNC 검출 8 / 10회 (80.00%) · 미검출 2회',v.summary.text())
        self.assertTrue(v.source.isHidden())
        v.cut.setValue(72)
        self.assertIn('Decay 0',v.summary.text())
        v.render_plot()
        self.assertTrue(v.figure.axes[0].get_title().startswith(chamber))
        self.assertEqual(v.value(),c)
        self.device.start_sequencer = self.start
        self.pulses = [(80,3)]
        v.start()
        report = v.own_handle.wait(15)
        APP.processEvents()
        self.assertNotIn('decay_reference',report)
        v.result_updates.flush()
        self.assertIn(f'{chamber} Readout',v.summary.text())
        self.assertEqual(report['summary']['valid_sync'],1)
        self.assertEqual(report['summary']['missed_sync'],0)
        self.assertEqual(report['summary']['sync_fraction'],1.)
        self.assertIn('SYNC 검출 1 / 1회 (100.00%)',v.summary.text())
        self.assertIn('직전 기존 Decay · SYNC 검출 8 / 10회',v.summary.text())
        self.assertEqual(report['summary']['p1'],1.)
        self.assertEqual(v.cut.value(),c['N_threshold'])
        self.assertFalse(v.source.isHidden())

    def test_bad_reference_fifo_is_saved_without_a_false_sync_result(self):
        from labremote.api.devices import device_api
        c = settings('readout',batch_trials=100,wo_cooling_number=10,MAX_TIME_DIFFERENCE=102)
        self.device.start_sequencer = lambda: setattr(self.device, 'rows', [[100,0,0,115]])
        handle = device_api(self.worker).run_qwp_align('EA','readout',settings=c,directory=self.path,
                                                       decay_reference=True)
        with self.assertRaises(ValueError):
            handle.wait(15)
        file, = self.path.rglob('results.json')
        saved = json.loads(file.read_text(encoding='utf8'))
        self.assertEqual(saved['status'],'failed')
        self.assertEqual(saved['completed_batches'],0)
        self.assertIsNone(saved['data']['valid_sync'])
        self.assertIn('100,0,0,115,',(file.parent/'raw_fifo.csv').read_text(encoding='utf8'))
        self.assertEqual(self.controller.cleanups,2)

    def check_workspace(self, dual):
        from labremote.ui.experiment_workspace import ExperimentWorkspace
        from labremote.runtime.experiment_jobs import make_job,execute
        from labremote.runtime.workflow_runner import run_workflow
        from labremote.ui.queue_fpga import QueueFPGASettings
        from labremote.ui.queue_experiment_parameters import ExperimentParameters
        from PyQt5 import QtWidgets as W
        w = self.worker
        bindings = {w.name:('fpga',SimpleNamespace(worker=w))}
        host = W.QWidget()
        host.family_tabs = {'fpga':{w.name:SimpleNamespace(worker=w)}}
        host._bindings = lambda:bindings
        host.queue_tab = SimpleNamespace(still_running=lambda:False)
        workspace = ExperimentWorkspace(host)
        self.addCleanup(workspace.shutdown)
        slots = [v for v in workspace.slots if v.settings_id.startswith('qwp_align/')]
        self.assertEqual(len(slots),4)
        for slot in slots:
            slot.choice.setCurrentIndex(slot.choice.findData(w.name))
            v = slot.current
            self.assertIsNotNone(v,slot.info.text())
            self.assertEqual(v.reference_button is not None, v.mode == 'readout')
            if dual:
                self.assertEqual(set(v.mapping.qwp_counts),set(config.detector_options(v.mode)))
                for key,(box,path) in v.mapping.qwp_counts.items():
                    self.assertNotIn(path, v.mapping.choices)
                    box.setCurrentIndex(box.findData(2))
                    selector = v.mapping.choices[path]
                    primary, second = ('PMT1','PMTC') if path[-1]=='PMT2' else ('READOUT','PMTFC')
                    if v.mapping.choices[('roles',primary)].currentData()==m.DEFAULT_ROLES[second]:
                        second = second.replace('C','A')
                    pin = m.DEFAULT_ROLES[second]
                    selector.setCurrentIndex(selector.findData(pin))
                    box.setCurrentIndex(0)
                    self.assertNotIn(path, v.mapping.choices)
                    self.assertIsNone(v.value()['roles'][path[-1]])
                    box.setCurrentIndex(1)
                    self.assertEqual(v.mapping.choices[path].currentData(),pin)
                    self.assertEqual(v.value()[key],2)
                self.assertIn('Decay PMT 2개',v.plan.text())
                if not v.mw:
                    self.assertEqual(v.fields['N_threshold'].maximum(),131070)
            v.fields['angle_deg'].setValue(12.5)
            v.fields['batch_trials'].setValue(3)
            if v.mw:
                self.assertNotIn('aux1_detection',v.fields)
                v.fields['shots'].setValue(4)
                v.fields['block_size'].setValue(2)
                v.fields['T_MW'].setValue(12.34)
                self.assertEqual(v.value()['T_MW'],1234)
            else:
                self.assertEqual(v.fields['aux1_detection'].currentIndex(),v.fields['aux1_start'].currentIndex())
                aux_pin = v.value()['roles']['AUX1']
                v.mapping.optional['AUX1'][0].setChecked(False)
                self.assertFalse(v.fields['aux1_detection'].isEnabled())
                v.mapping.optional['AUX1'][0].setChecked(True)
                v.mapping.choices[('roles','AUX1')].setCurrentText(aux_pin)
                self.assertEqual(v.value()['roles']['AUX1'],aux_pin)
                self.assertTrue(v.fields['aux1_detection'].isEnabled())
                v.fields['aux1_detection'].setCurrentIndex(0)
                self.assertEqual(v.value()['aux1_detection'],0)
                v.fields['goal'].setValue(3)
                v.fields['max_attempts'].setValue(7)
            v.save()
            self.assertEqual(v.value(),config.load(v.chamber,v.mode,editing=True))
            job = make_job(v,w,slot.title)
            self.assertEqual(experiment_settings.plan(experiment_settings.plan(job,encode=True),encode=False),job)
            combo = W.QComboBox()
            combo.addItem(w.name,w.name)
            editor = QueueFPGASettings(job,combo,lambda:bindings)
            form = ExperimentParameters(job['parameters'])
            self.assertFalse(set(form.fields) & set(config.detector_options(v.mode)))
            edited = form.parameters(job['parameters'])
            self.assertEqual(editor.value(edited)[0]['settings'],v.value())
            if dual:
                for key, (box,path) in editor.editors[0][1].qwp_counts.items():
                    box.setCurrentIndex(0)
                    one = editor.value(edited)[0]['settings']
                    self.assertEqual(one[key],1)
                    self.assertIsNone(one['roles'][path[-1]])
                    box.setCurrentIndex(1)
                self.assertEqual(editor.value(edited)[0]['settings'],v.value())
            if v.mw:
                self.assertEqual(form.fields['T_MW'].text(),'12.34')
                form.fields['T_MW'].setText('1.001')
                with self.assertRaises(ValueError):
                    form.parameters(job['parameters'])
            form.deleteLater()
            self.assertEqual(len(editor.rows),len(v.mapping.choices))
            self.assertEqual(editor.parameters['settings'],v.value())
            self.pulses = [(70,i) for i in range(10)] if v.mw else [(None,1),(70,0),(69,3),(71,2),(80,9)]
            if dual:
                self.pulses = ([((70,70),0)]*8 if v.mw else
                               [(None,1),((70,None),(0,0)),(69,3),((None,71),(1,1)),((80,79),(0,9))])
            if v.chamber == 'EA':
                v.start()
                self.assertIsNotNone(v.own_handle,v.status.text())
                report = v.own_handle.wait(15)
            else:
                report = run_workflow(bindings,execute,fpga_id=w.name,fpga_profiles=job['fpga_profiles'],
                                      parameters=job['parameters'],run_directory=self.path).value
            folder = Path(report['folder'])
            self.assertTrue((folder/'qwp.png').exists())
            self.assertTrue((folder/'raw_fifo.csv').exists())
            file = folder/'results.json'
            result = json.loads(file.read_text(encoding='utf8'))
            self.assertEqual(result['status'],'completed')
            self.assertTrue(result['goal_reached'])
            self.assertEqual(result['completed_batches'],2)
            self.assertEqual(result['settings']['angle_deg'],12.5)
            with patch.object(W.QFileDialog,'getOpenFileName',return_value=(str(file),'')):
                v.open_result()
            self.assertIn(str(file),v.status.text())
            v.cut.setValue(71 if v.mw else 3)
            v.render_plot()
            self.assertEqual(v.source.isHidden(),not dual)
            if dual:
                v.source.setCurrentIndex(2)
                v.render_plot()
                self.assertIn('PMT2' if v.mw else 'READOUT2',v.figure._suptitle.get_text())
                v.source.setCurrentIndex(0)
            if v.mw:
                self.assertEqual(result['summary']['ratio'],1.)
                self.assertIn('0 hits' if dual else '0 counts',v.summary.text())
                if dual:
                    self.assertEqual(result['summary']['on']['both'],4)
                    self.assertEqual(result['summary']['on']['photons'],8)
            else:
                self.assertEqual(result['settings']['aux1_detection'],0)
                self.assertEqual(result['summary']['p1'],2/3)
                self.assertIn('33.33%',v.summary.text())
                with (folder/'events.csv').open() as stream:
                    events = list(csv.DictReader(stream))
                    self.assertEqual([int(r['pulse_1based']) for r in events],[2,4,5])
                    if dual:
                        self.assertEqual(result['summary']['per_channel']['readout2']['p1'],1/3)
                        self.assertEqual([r['dt1_bin'] for r in events],['70','','80'])
                        self.assertEqual([r['dt2_bin'] for r in events],['','71','79'])
                        self.assertEqual([r['readout2'] for r in events],['0','1','9'])
                        self.assertEqual([r['photons'] for r in events],['0','2','9'])
            editor.deleteLater()
        self.assertEqual(self.controller.cleanups,8)

    def test_max_attempts_no_false_dark(self):
        from labremote.api.devices import device_api
        c = settings('readout',max_attempts=7,batch_trials=3)
        self.pulses = [(None,0)]*7
        report = device_api(self.worker).run_qwp_align('EA','readout',settings=c,directory=self.path).wait(15)
        self.assertEqual(report['outcome'],'limit_reached')
        self.assertIsNone(report['summary']['p0'])
        self.assertEqual(report['completed_batches'],3)
        self.assertEqual(self.device.uploads,2)

    def test_bad_fifo_preserves_checkpoint_and_raw_but_not_invalid_counts(self):
        from labremote.api.devices import device_api
        c = settings('readout',max_attempts=6,batch_trials=3)
        self.pulses = [(70,1)]*6
        def broken():
            self.start()
            if self.device.starts == 2:
                self.device.rows[-1][3] = 999
        self.device.start_sequencer = broken
        handle = device_api(self.worker).run_qwp_align('EA','readout',settings=c,directory=self.path)
        with self.assertRaises(ValueError):
            handle.wait(15)
        file, = self.path.rglob('results.json')
        saved = json.loads(file.read_text(encoding='utf8'))
        self.assertEqual(saved['status'],'failed')
        self.assertEqual(saved['data']['readouts'],3)
        self.assertIn(',999,',(file.parent/'raw_fifo.csv').read_text(encoding='utf8'))
        self.assertEqual(self.controller.cleanups,2)

    def test_timeout_and_stop_clean_up(self):
        with m.scope(PROFILE,'qwp_align'):
            c = settings('mw_decay', shots=2, batch_trials=1, block_size=1,timeout_s=.1)
            stop = threading.Event()
            self.pulses = [(75,1)]*10
            completed = []
            def cancel(index,batch,elapsed):
                completed.append(batch)
                stop.set()
            with self.assertRaises(OperationCancelled):
                acquisition.run(self.controller,c,stop,Mock(),cancel)
            self.assertEqual(len(completed),1)
            stop.clear()
            def hang():
                self.device.stopped=False
            self.device.start_sequencer=hang
            with self.assertRaises(AcquisitionTimeout):
                acquisition.run(self.controller,c,stop,Mock(),Mock())
            self.assertTrue(self.device.stopped)
            self.assertEqual(self.controller.cleanups,4)


if __name__=='__main__':
    unittest.main()
