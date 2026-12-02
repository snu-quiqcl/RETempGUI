"""Fixed-trial, simultaneous-start first-hit correlation at 1.25 ns resolution.

Only stopwatch triggers are written. External output ports and manual/auto
selection are untouched. Every trial, including empty trials, is counted.
"""
from labremote.devices.fpga.vendor.SequencerProgram_v1_09 import SequencerProgram, reg
from . import config

HISTOGRAM_TAG = 200
COUNTS_TAG = 201
PROTOCOL_TAG = 202
PROTOCOL_VERSION = 1


def build_program(settings):
    c = config.validate(settings)
    h = config.hardware(c)
    m, size = config.radius(c), config.bin_count(c)
    words = config.padded_words(c)
    lower = config.GATE_ORIGIN_TICKS
    upper = lower + round(c['gate_ns'] / config.TICK_NS)
    s = SequencerProgram()
    for i in range(20):
        s.load_immediate(reg[i], 0)
    s.clear = s.store_word_to_memory(reg[10], reg[11])
    s.add(reg[10], reg[10], 1)
    s.branch_if_less_than('clear', reg[10], words)
    s.trial = s.trigger_out([h.PMTA_stopwatch_reset, h.PMTC_stopwatch_reset])
    s.nop()
    s.arm = s.trigger_out([h.PMTA_stopwatch_start, h.PMTC_stopwatch_start])
    # Wait beyond the accepted timestamp upper bound so both latched values
    # have settled; timestamp cuts, not sequential register reads, define W.
    s.wait_n_clocks(round(c['gate_ns'] / config.CLOCK_NS) + 2)
    s.read_counter(reg[2], h.Trigger_level)
    s.read_counter(reg[4], h.PMTA_stopwatch_result)
    s.read_counter(reg[5], h.PMTC_stopwatch_result)
    s.load_immediate(reg[6], 0)

    def detector(role, timing, count, following):
        s.branch_if_equal_with_mask(following, reg[2], 0, 1 << getattr(h, role + '_stopwatch_stopped_TLI'))
        s.branch_if_less_than(following, timing, lower)
        label = role + '_within_gate'
        s.branch_if_less_than(label, timing, upper)
        s.jump(following)
        setattr(s, label, s.add(count, count, 1))
        s.add(reg[6], reg[6], 1)

    detector('PMTA', reg[4], reg[7], 'check_c')
    s.check_c = s.nop()
    detector('PMTC', reg[5], reg[8], 'pair')
    s.pair = s.branch_if_less_than('next_trial', reg[6], 2)
    s.add(reg[9], reg[9], 1)
    s.add(reg[15], reg[5], m)
    s.subtract(reg[15], reg[15], reg[4])
    s.branch_if_less_than('accept', reg[15], size)
    s.jump('next_trial')
    s.accept = s.load_word_from_memory(reg[11], reg[15])
    s.add(reg[11], reg[11], 1)
    s.store_word_to_memory(reg[15], reg[11])
    s.add(reg[16], reg[16], 1)
    s.next_trial = s.add(reg[0], reg[0], 1)
    s.branch_if_less_than('trial', reg[0], c['trials_per_batch'])
    s.load_immediate(reg[10], 0)
    s.transfer = s.load_word_from_memory(reg[12], reg[10])
    s.add(reg[10], reg[10], 1)
    s.load_word_from_memory(reg[13], reg[10])
    s.add(reg[10], reg[10], 1)
    s.load_word_from_memory(reg[14], reg[10])
    s.add(reg[10], reg[10], 1)
    s.write_to_fifo(reg[12], reg[13], reg[14], HISTOGRAM_TAG)
    s.branch_if_less_than('transfer', reg[10], words)
    s.write_to_fifo(reg[0], reg[7], reg[8], COUNTS_TAG)
    s.load_immediate(reg[17], PROTOCOL_VERSION)
    s.write_to_fifo(reg[9], reg[16], reg[17], PROTOCOL_TAG)
    s.stop()
    return s
