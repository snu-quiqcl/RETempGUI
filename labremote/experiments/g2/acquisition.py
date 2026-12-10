from labremote.runtime.errors import AcquisitionTimeout
"""Strict FIFO batches; preserve all external outputs and control mode."""
import time
from labremote.runtime.errors import OperationCancelled
from . import config
from .sequence import build_program, HISTOGRAM_TAG, COUNTS_TAG, PROTOCOL_TAG, PROTOCOL_VERSION


class CleanupError(ConnectionError):
    pass


def decode(rows, c):
    n = config.padded_words(c) // 3
    if not isinstance(rows, list) or any(not isinstance(r, (list, tuple)) or len(r) != 4 or
            any(type(v) is not int or not 0 <= v <= 65535 for v in r) for r in rows):
        raise ValueError('Invalid g2 FIFO payload')
    if len(rows) != n + 2 or [r[3] for r in rows] != [HISTOGRAM_TAG] * n + [COUNTS_TAG, PROTOCOL_TAG]:
        raise ValueError('Incomplete or unordered g2 FIFO tags')
    trials, first, second, _ = rows[-2]
    pairs, accepted, version, _ = rows[-1]
    flat = [v for row in rows[:n] for v in row[:3]]
    histogram = flat[:config.bin_count(c)]
    if version != PROTOCOL_VERSION or any(flat[config.bin_count(c):]):
        raise ValueError('Invalid g2 protocol or histogram padding')
    if trials != c['trials_per_batch'] or not 0 <= accepted <= pairs <= min(first, second) <= max(first, second) <= trials or sum(histogram) != accepted:
        raise ValueError('Inconsistent g2 trial/coincidence counts')
    return dict(histogram=histogram, trials=trials, singles=[first, second], pairs=pairs)


def run(controller, c, cancelled, on_rows, on_batch, on_cleanup=lambda status: None):
    controller._idle()
    device = controller.device
    expected = config.padded_words(c) // 3 + 2
    program = build_program(c)

    def check():
        if cancelled.is_set():
            raise OperationCancelled('g2 cancelled')

    def length():
        n = device.fifo_data_length()
        if type(n) is not int or not 0 <= n <= 65535:
            raise ValueError('Invalid g2 FIFO length')
        return n

    def stopped():
        device.stop_sequencer()
        if device.sequencer_running_status() != 'stopped':
            raise CleanupError('g2 STOP not confirmed')

    try:
        check()
        # Upload once; all registers/histogram are initialized on every start.
        program.program(show=False, target=device)
        for batch in range(c['batches']):
            check()
            stale = length()
            while stale:
                check()
                size = min(stale, 256)
                old = device.read_fifo_data(size)
                if not isinstance(old, list) or len(old) != size:
                    raise ValueError('g2 FIFO flush failed')
                stale -= size
            check()
            start = time.monotonic()
            # Running the sequencer does not require auto_mode. Leaving both
            # this selector and external output registers alone preserves CW.
            device.start_sequencer()
            rows = []
            while True:
                check()
                if time.monotonic() - start > c['timeout_s']:
                    raise AcquisitionTimeout('g2 batch timeout')
                status = device.sequencer_running_status()
                if status not in ('running', 'stopped'):
                    raise ValueError('Invalid g2 sequencer status')
                available = length()
                while available:
                    check()
                    if time.monotonic() - start > c['timeout_s']:
                        raise AcquisitionTimeout('g2 FIFO timeout')
                    size = min(available, 256)
                    part = device.read_fifo_data(size)
                    on_rows(batch, part)
                    if not isinstance(part, list) or len(part) != size or len(rows) + size > expected:
                        raise ValueError('Invalid g2 FIFO packet length')
                    rows.extend(part)
                    available -= size
                if status == 'stopped':
                    break
                time.sleep(.002)
            data = decode(rows, c)
            on_batch(dict(data, batch=batch, elapsed_s=time.monotonic() - start))
    except BaseException as original:
        try:
            stopped()
        except Exception as cleanup:
            on_cleanup('failed')
            raise CleanupError(f'g2 STOP failed: {cleanup}; original: {original}') from cleanup
        on_cleanup('completed')
        raise
    else:
        try:
            stopped()
        except Exception as cleanup:
            on_cleanup('failed')
            raise CleanupError(f'g2 STOP failed: {cleanup}') from cleanup
        on_cleanup('completed')
