"""QWP sequences. All conditional operations happen within one FPGA program."""
from typing import NamedTuple

from labremote.devices.fpga.mapping import OUTPUTS, hd
from labremote.devices.fpga.vendor.SequencerProgram_v1_09 import SequencerProgram, reg
from labremote.experiments.decay.config import hardware as decay_hardware, set_auxiliary
from .config import MAX_PAIRED_EVENTS, dual_event, max_events

HIST_TAG = {1: 110, 0: 111}
TOTAL_TAG = {1: 112, 0: 113}
EVENT_TAG = 114
READOUT_TAG = 115
DELAY_TAG = 116
COUNTS_TAG = 117
DUAL_HIST_TAG = {1: 118, 0: 119}
MW_DELAYS_TAG = {1: 120, 0: 121}
NO_CLICK = 65535


def hardware(c):
    return decay_hardware(dict(c, mode='171_dual' if c['decay_pmt_count'] == 2 else '171_single'))


def counter_bits(c, suffix):
    roles = ('READOUT', 'READOUT2')[:c['readout_pmt_count']]
    return [getattr(hd, c['roles'][role] + '_counter_' + suffix) for role in roles]


def histogram_rows(c):
    bins = c['MAX_TIME_DIFFERENCE']
    return bins - c['SIGNAL_THRESHOLD'] if c['decay_pmt_count'] == 2 else bins // 3


def stream_mw_delays(c):
    # The paired ON/OFF histograms need three 16-bit words per row per level.
    # For wider dual windows, transfer the delays and bin them on the host.
    return c['mode'] == 'mw_decay' and 6 * histogram_rows(c) > 1024


class Batch(NamedTuple):
    levels: tuple  # Empty for heralded readout, otherwise (ON, OFF), (ON,) or (OFF,)
    pulses: int
    repeats: int = 1
    event_limit: int = 0

    @property
    def trials(self):
        return self.pulses * self.repeats


def mw_batches(c):
    """Keep every requested block boundary, even for an uneven last pair."""
    remaining, limit = c['shots'], c['batch_trials']
    if stream_mw_delays(c):
        limit = min(limit, MAX_PAIRED_EVENTS)
    block = c['block_size'] or remaining
    while remaining:
        size = min(block, remaining)
        if size <= limit:
            repeats = min(remaining // size, limit // size)
            yield Batch((1, 0), size, repeats)
            remaining -= size * repeats
        else:
            for level in (1, 0):
                for offset in range(0, size, limit):
                    yield Batch((level,), min(limit, size - offset))
            remaining -= size


def readout_batch(c, attempts, events):
    return Batch((), min(c['batch_trials'], c['max_attempts'] - attempts),
                 event_limit=min(max_events(c), c['goal'] - events))


def _idle(s, c, h, *, start):
    s.set_output_port(hd.external_slow_port, [(OUTPUTS[c['roles']['MW']][2], 0)], 'MW low')
    if c['mode'] == 'readout':
        s.set_output_port(hd.counter_control_port, [(bit, 0) for bit in counter_bits(c,'enable')], 'Counter off')
    s.set_output_port(h.external_control_port, [(h.TRIG_out, 0), (h.AOM_out, 1),
                      (h.EOM_7G1_out, 1), (h.EOM_7G2_out, 1), (h.EOM_2G_out, 0)], 'Cooling')
    set_auxiliary(s, c, start=start)


def cleanup_program(c):
    s = SequencerProgram()
    _idle(s, c, hardware(c), start=False)
    s.stop()
    return s


def _gate_delay(s, label, flags, bit, stamp, sync, delay, low, high):
    """Latch a valid delay or a sentinel that cannot coincide with any bin."""
    s.load_immediate(delay, NO_CLICK)
    s.branch_if_equal_with_mask(label, flags, 0, 1 << bit)
    s.branch_if_less_than(label, stamp, sync)
    s.subtract(stamp, stamp, sync)
    s.branch_if_less_than(label, stamp, low)
    s.branch_if_less_than(label + '_valid', stamp, high)
    s.jump(label)
    setattr(s, label + '_valid', s.add(delay, stamp, 0))
    setattr(s, label, s.nop())


def _dual_histogram(s, prefix, delays, pointer, value, index, low, width, done):
    # Each condition has three banks. A double click survives a new lower
    # threshold iff min(dt1, dt2) survives, so keep that distribution too.
    def increment(delay, bank):
        offset = (3*index + bank)*width - low
        if offset < 0:
            s.subtract(pointer, delay, -offset)
        else:
            s.add(pointer, delay, offset)
        s.load_word_from_memory(value, pointer)
        s.add(value, value, 1)
        s.store_word_to_memory(pointer, value)

    first, second = delays
    s.branch_if_equal(prefix + '_second', first, NO_CLICK)
    increment(first, 0)
    setattr(s, prefix + '_second', s.branch_if_equal(done, second, NO_CLICK))
    increment(second, 1)
    s.branch_if_equal(done, first, NO_CLICK)
    s.branch_if_less_than(prefix + '_min', first, second)
    s.add(first, second, 0)
    setattr(s, prefix + '_min', s.nop())
    increment(first, 2)


def build_program(c, batch):
    h = hardware(c)
    s = SequencerProgram()
    readout = c['mode'] == 'readout'
    bins = c['MAX_TIME_DIFFERENCE']
    dual = c['decay_pmt_count'] == 2
    stream = stream_mw_delays(c)
    width = 0 if readout else histogram_rows(c)
    mw = OUTPUTS[c['roles']['MW']][2]
    if not 1 <= batch.trials <= 65535 or not 1 <= batch.pulses <= 65535:
        raise ValueError('Invalid QWP batch size')
    if readout:
        if batch.levels or batch.repeats != 1 or not 1 <= batch.event_limit <= max_events(c):
            raise ValueError('Invalid readout batch')
        enables = counter_bits(c, 'enable')
    elif batch.levels not in ((1, 0), (1,), (0,)) or (stream and batch.trials > MAX_PAIRED_EVENTS):
        raise ValueError('Invalid MW batch')

    # No register state survives logically between start commands.
    repeat, shot, group, flags, sync, pmt, dt, pointer, value, hits, photons = [reg[i] for i in range(11)]
    valid_sync = {0: reg[11], 1: reg[12]}
    totals = {0: reg[13], 1: reg[14]}
    words = [reg[i] for i in (15, 16, 17)]
    pmt2, dt2, photons2 = reg[18], reg[19], reg[20]
    _idle(s, c, h, start=True)
    s.load_immediate(repeat, 0)
    s.load_immediate(hits, 0)
    if readout and dual_event(c):
        if not dual:
            s.load_immediate(dt2, NO_CLICK)
        if c['readout_pmt_count'] == 1:
            s.load_immediate(photons2, 0)
    for level in batch.levels or (0,):
        s.load_immediate(valid_sync[level], 0)
        s.load_immediate(totals[level], 0)
    if not readout and not stream:
        s.load_immediate(pointer, 0)
        s.load_immediate(value, 0)
        s.zero_histograms = s.store_word_to_memory(pointer, value)
        s.add(pointer, pointer, 1)
        s.branch_if_less_than('zero_histograms', pointer, 3 * width * len(batch.levels))

    cooling = [(h.EOM_7G1_out, 1), (h.EOM_7G2_out, 1), (h.AOM_out, 1)]
    s.pair = s.load_immediate(group, 0)
    for index, level in enumerate(batch.levels or (0,)):
        prefix = 'block' + str(index)
        again, init, miss, end = (prefix + k for k in ('_cool', '_init', '_miss', '_end'))
        s.load_immediate(shot, 0)
        setattr(s, again, s.load_immediate(group, 0))
        s.set_output_port(h.external_control_port, cooling, 'Start Cooling')
        s.wait_n_clocks(c['TIME_COOL'])
        # Match 171_single initialization, optical trigger and stopwatch timing.
        setattr(s, init, s.set_output_port(h.external_control_port, [
            (h.EOM_7G1_out, 0), (h.EOM_7G2_out, 0), (h.EOM_2G_out, 1)], 'Initialization'))
        s.wait_n_clocks(c['TIME_INIT'] - 5)
        s.set_output_port(h.external_control_port, [(h.AOM_out, 0)])
        s.wait_n_clocks(c['waiting_time_for_AOM_off'] - 3)
        s.set_output_port(h.external_control_port, [(h.EOM_2G_out, 0)])
        if not readout:
            # Same instructions for both conditions. One set + wait(n+2)
            # gives exactly T_MW sequencer clocks between nominal gate edges.
            s.set_output_port(hd.external_slow_port, [(mw, level)], 'MW slot')
            s.wait_n_clocks(c['T_MW'] - 3)
            s.set_output_port(hd.external_slow_port, [(mw, 0)], 'End MW slot')
        s.set_output_port(h.external_control_port, [(h.TRIG_out, 1)], 'Optical pulse')
        s.set_output_port(h.external_control_port, [(h.TRIG_out, 0)])
        s.trigger_out([h.PMT1_stopwatch_reset, h.SYNC_stopwatch_reset] + ([h.PMT2_stopwatch_reset] if dual else []))
        s.nop()
        s.trigger_out([h.PMT1_stopwatch_start, h.SYNC_stopwatch_start] + ([h.PMT2_stopwatch_start] if dual else []))
        s.wait_n_clocks(c['waiting_time_for_stopwatch'] - 3)
        s.read_counter(flags, h.Trigger_level)
        s.read_counter(sync, h.SYNC_stopwatch_result)
        s.read_counter(pmt, h.PMT1_stopwatch_result)
        if dual:
            s.read_counter(pmt2, h.PMT2_stopwatch_result)
        s.add(shot, shot, 1)
        s.add(totals[level], totals[level], 1)
        s.branch_if_equal_with_mask(miss, flags, 0, 1 << h.SYNC_stopwatch_stopped_TLI)
        s.add(valid_sync[level], valid_sync[level], 1)
        low = c['DECAY_THRESHOLD'] if readout else c['SIGNAL_THRESHOLD']
        if dual:
            _gate_delay(s, prefix+'_p1', flags, h.PMT1_stopwatch_stopped_TLI, pmt, sync, dt, low, bins)
            _gate_delay(s, prefix+'_p2', flags, h.PMT2_stopwatch_stopped_TLI, pmt2, sync, dt2, low, bins)
            if readout:
                s.branch_if_less_than(prefix + '_hit', dt, bins)
                s.branch_if_equal(miss, dt2, NO_CLICK)
        else:
            s.branch_if_equal_with_mask(miss, flags, 0, 1 << h.PMT1_stopwatch_stopped_TLI)
            s.branch_if_less_than(miss, pmt, sync)
            s.subtract(dt, pmt, sync)
            s.branch_if_less_than(miss, dt, low)
            s.branch_if_less_than(prefix + '_hit', dt, bins)
            s.jump(miss)

        if readout:
            # No cooling, initialization, host interaction or MW between click
            # and fluorescence. Latch both timestamps before any counter reset.
            setattr(s, prefix + '_hit', s.trigger_out(counter_bits(c, 'reset')))
            s.set_output_port(hd.counter_control_port, [(bit, 1) for bit in enables])
            s.set_output_port(h.external_control_port, [(h.AOM_out, 1)], 'Readout')
            s.wait_n_clocks(c['T_DET'])
            s.set_output_port(hd.counter_control_port, [(bit, 0) for bit in enables])
            for dest, source in zip((photons, photons2), counter_bits(c, 'result')):
                s.read_counter(dest, source)
            s.set_output_port(h.external_control_port, cooling, 'Cooling after readout')
            if dual_event(c):
                s.write_to_fifo(shot, dt, dt2, DELAY_TAG)
                s.write_to_fifo(shot, photons, photons2, COUNTS_TAG)
            else:
                s.write_to_fifo(shot, dt, photons, EVENT_TAG)
            s.add(hits, hits, 1)
            s.branch_if_equal(end, hits, batch.event_limit)
            s.branch_if_less_than(again, shot, batch.pulses)
            s.jump(end)
        elif stream:
            s.write_to_fifo(totals[level], dt, dt2, MW_DELAYS_TAG[level])
        elif dual:
            _dual_histogram(s, prefix, (dt, dt2), pointer, value, index, low, width, miss)
        else:
            setattr(s, prefix + '_hit', s.add(pointer, dt, index * bins))
            s.load_word_from_memory(value, pointer)
            s.add(value, value, 1)
            s.store_word_to_memory(pointer, value)

        setattr(s, miss, s.set_output_port(h.external_control_port, cooling, 'Short cooling'))
        s.wait_n_clocks(c['waiting_time_for_AOM_on'] - 3)
        s.branch_if_equal(end, shot, batch.pulses)
        s.add(group, group, 1)
        s.branch_if_less_than(init, group, c['wo_cooling_number'])
        s.jump(again)
        setattr(s, end, s.nop())

    if readout:
        s.write_to_fifo(shot, hits, valid_sync[0], READOUT_TAG)
    else:
        s.add(repeat, repeat, 1)
        s.branch_if_less_than('pair', repeat, batch.repeats)
        s.load_immediate(pointer, 0)
        for index, level in enumerate(batch.levels):
            if stream:
                s.write_to_fifo(totals[level], valid_sync[level], repeat, TOTAL_TAG[level])
                continue
            label = 'send' + str(index)
            for i, word in enumerate(words):
                if dual and i:
                    s.add(value, pointer, i * width)
                line = s.load_word_from_memory(word, value if dual and i else pointer)
                if i == 0:
                    setattr(s, label, line)
                if not dual:
                    s.add(pointer, pointer, 1)
            if dual:
                s.add(pointer, pointer, 1)
                s.write_to_fifo(*words, DUAL_HIST_TAG[level])
                s.branch_if_less_than(label, pointer, (3*index + 1) * width)
                s.add(pointer, pointer, 2*width)
            else:
                s.write_to_fifo(*words, HIST_TAG[level])
                s.branch_if_less_than(label, pointer, (index + 1) * bins)
            s.write_to_fifo(totals[level], valid_sync[level], repeat, TOTAL_TAG[level])
    s.stop()
    return s
