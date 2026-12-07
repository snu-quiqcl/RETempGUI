"""Fluorescence-only timing for the existing 100 MHz Seq v4_05 engine.

Legacy settings retain their original sequence. Fixed-period acquisition uses
one WAIT and seven single-cycle instructions per sample. In the shipped RTL,
WAIT takes N+3 clocks (RUN, WAIT, RETURN), so period = N+10 clocks.
Counter gate time is period-6 clocks; exposure and sample spacing are distinct.
"""
import math

CLOCK_US = .01
FIXED_TAG = 11
FIXED_MAX_SAMPLES = 1024


def fixed_clocks(settings):
    value = settings.get('sample_interval_us')
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Sample interval must be a finite number')
    clocks = round(value / CLOCK_US)
    if not 10 <= value <= 655.35 or not math.isclose(value / CLOCK_US, clocks, abs_tol=1e-7):
        raise ValueError('Fixed sample interval must be 10..655.35 us in 0.01 us steps')
    if settings['num_average'] > FIXED_MAX_SAMPLES:
        raise ValueError('Fixed-period fluorescence is limited to 1024 samples/batch by the FPGA FIFO; UART cannot sustain this rate')
    return clocks


def interval_ms(settings):
    clocks = fixed_clocks(settings)
    # Preserve the documented nominal timebase of legacy result files/settings.
    return clocks * CLOCK_US / 1000 if clocks is not None else settings['exposure_ms']


def fifo_signature(settings):
    clocks = fixed_clocks(settings)
    return (clocks, FIXED_TAG) if clocks is not None else (round(settings['exposure_ms'] * 10), 10)


def describe(settings):
    clocks = fixed_clocks(settings)
    if clocks is None:
        return dict(mode='legacy_exposure', sample_interval_us=settings['exposure_ms']*1000,
                    timebase='Nominal exposure spacing; inter-batch host gaps excluded')
    return dict(mode='fixed_period', sample_interval_us=clocks*CLOCK_US,
                counter_gate_us=(clocks-6)*CLOCK_US, period_clocks=clocks,
                wait_argument_clocks=clocks-10, clock_ns=10,
                timebase='Seq v4_05 instruction-cycle sample spacing; inter-batch host gaps excluded')
