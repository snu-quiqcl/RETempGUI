"""One serialized FPGA operation, with bounded transfers and checked trailers."""
import threading
import time

from labremote.runtime.errors import AcquisitionTimeout, OperationCancelled
from . import sequence as seq


def decode(c, batch, rows):
    if not rows or any(not isinstance(row, (tuple, list)) or len(row) != 4 or
                       any(type(x) is not int or not 0 <= x <= 65535 for x in row) for row in rows):
        raise ValueError('Malformed or missing QWP FIFO data')
    if not batch.levels:
        attempts, hits, sync, tag = rows[-1]
        if (tag != seq.READOUT_TAG or hits != len(rows)-1 or
                not 0 <= hits <= sync <= attempts <= batch.pulses or hits > batch.event_limit or
                (hits < batch.event_limit and attempts != batch.pulses)):
            raise ValueError('Inconsistent QWP readout totals')
        events = []
        previous = 0
        for shot, dt, count, tag in rows[:-1]:
            if (tag != seq.EVENT_TAG or not previous < shot <= attempts or
                    not c['DECAY_THRESHOLD'] <= dt < c['MAX_TIME_DIFFERENCE']):
                raise ValueError('Invalid QWP event index, time or tag')
            previous = shot
            events.append((shot, dt, count))
        if hits == batch.event_limit and previous != attempts:
            raise ValueError('Readout did not stop at the requested event')
        return dict(attempts=attempts, valid_sync=sync, events=events)

    size = c['MAX_TIME_DIFFERENCE'] // 3
    if len(rows) != (size + 1) * len(batch.levels):
        raise ValueError('Missing QWP histogram or trailer')
    channels = {}
    for i, level in enumerate(batch.levels):
        offset = i * (size + 1)
        packet = rows[offset:offset+size]
        total, sync, repeats, tag = rows[offset+size]
        histogram = [x for row in packet for x in row[:3]]
        if (any(r[3] != seq.HIST_TAG[level] for r in packet) or tag != seq.TOTAL_TAG[level] or
                repeats != batch.repeats or total != batch.trials or not sum(histogram) <= sync <= total or
                any(histogram[:c['SIGNAL_THRESHOLD']])):
            raise ValueError('Inconsistent QWP MW histogram or trial totals')
        channels['on' if level else 'off'] = dict(attempts=total, valid_sync=sync, histogram=histogram)
    return dict(channels=channels)


def cleanup(controller, c):
    d = controller.device
    d.stop_sequencer()
    if d.sequencer_running_status() != 'stopped':
        raise ConnectionError('FPGA STOP was not confirmed')
    d.auto_mode()
    controller._run(seq.cleanup_program(c), 0, threading.Event())


def run(controller, c, cancelled, on_raw, on_batch):
    controller._idle()
    d = controller.device
    mw = c['mode'] == 'mw_decay'
    batches = seq.mw_batches(c) if mw else None
    attempts = events = index = 0
    uploaded = None

    def check(deadline=None):
        if cancelled.is_set():
            raise OperationCancelled('QWP Align cancelled')
        if deadline is not None and time.monotonic() >= deadline:
            raise AcquisitionTimeout('QWP Align batch timeout')

    def length():
        n = d.fifo_data_length()
        if type(n) is not int or not 0 <= n <= 65535:
            raise ValueError('Invalid QWP FIFO length')
        return n

    try:
        check()
        cleanup(controller, c)
        while True:
            check()
            if mw:
                batch = next(batches, None)
                if batch is None:
                    break
            else:
                if attempts >= c['max_attempts'] or events >= c['goal']:
                    break
                batch = seq.readout_batch(c, attempts, events)
            maximum = ((c['MAX_TIME_DIFFERENCE']//3 + 1) * len(batch.levels)
                       if mw else batch.event_limit + 1)
            stale = length()
            while stale:
                check()
                size = min(256, stale)
                old = d.read_fifo_data(size)
                if not isinstance(old, list) or len(old) != size:
                    raise ValueError('QWP FIFO flush failed')
                stale -= size
            if batch != uploaded:
                seq.build_program(c, batch).program(show=False, target=d)
                uploaded = batch
            check()
            started = time.monotonic()
            deadline = started + c['timeout_s']
            d.start_sequencer()
            rows = []
            while True:
                check(deadline)
                state = d.sequencer_running_status()
                if state not in ('running', 'stopped'):
                    raise ValueError('Invalid QWP sequencer status')
                available = length()
                while available:
                    check(deadline)
                    size = min(256, available)
                    part = d.read_fifo_data(size)
                    on_raw(index, len(rows), part)
                    if not isinstance(part, list) or len(part) != size or len(rows)+size > maximum:
                        raise ValueError('Unexpected QWP FIFO packet length')
                    rows.extend(part)
                    available -= size
                check(deadline)
                if state == 'stopped':
                    break
                time.sleep(.002)
            data = decode(c, batch, rows)
            on_batch(index, data, time.monotonic()-started)
            if not mw:
                attempts += data['attempts']
                events += len(data['events'])
            index += 1
    finally:
        try:
            cleanup(controller, c)
        except Exception as exc:
            raise ConnectionError(f'QWP Align cleanup failed: {exc}') from exc
