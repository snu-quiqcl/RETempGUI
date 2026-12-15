"""One serialized FPGA operation, with bounded transfers and checked trailers."""
import threading
import time

from labremote.runtime.errors import AcquisitionTimeout, OperationCancelled
from labremote.experiments.decay import sequence as decay_sequence
from . import analysis, decay_reference
from . import sequence as seq
from .config import dual_event


def _decode_mw_delays(c, batch, rows):
    levels = batch.levels
    if len(rows) < len(levels):
        raise ValueError('Missing MW delay trailer')
    channels = analysis.empty(c)
    by_tag = {}
    previous = {}
    for level, trailer in zip(levels, rows[-len(levels):]):
        total, sync, repeats, tag = trailer
        if (tag != seq.TOTAL_TAG[level] or repeats != batch.repeats or
                total != batch.trials or sync > total):
            raise ValueError('Inconsistent MW delay trailer')
        channel = channels['on' if level else 'off']
        channel['attempts'] = total
        by_tag[seq.MW_DELAYS_TAG[level]] = (channel, sync)
        previous[seq.MW_DELAYS_TAG[level]] = 0
    for shot, first, second, tag in rows[:-len(levels)]:
        if tag not in by_tag or not previous[tag] < shot <= batch.trials:
            raise ValueError('Invalid MW delay index or tag')
        previous[tag] = shot
        channel, _ = by_tag[tag]
        channel['valid_sync'] += 1
        for key, dt in (('pmt1',first), ('pmt2',second)):
            if dt != seq.NO_CLICK:
                if not c['SIGNAL_THRESHOLD'] <= dt < c['MAX_TIME_DIFFERENCE']:
                    raise ValueError('Invalid MW delay')
                channel[key][dt] += 1
                channel['histogram'][dt] += 1
        if seq.NO_CLICK not in (first,second):
            channel['both_min'][min(first,second)] += 1
    if any(row['valid_sync'] != sync for row,sync in by_tag.values()):
        raise ValueError('Missing MW delay records')
    return dict(channels={k:row for k,row in channels.items() if row['attempts']})


def decode(c, batch, rows):
    if not rows or any(not isinstance(row, (tuple, list)) or len(row) != 4 or
                       any(type(x) is not int or not 0 <= x <= 65535 for x in row) for row in rows):
        raise ValueError('Malformed or missing QWP FIFO data')
    if not batch.levels:
        attempts, hits, sync, tag = rows[-1]
        step = 2 if dual_event(c) else 1
        if (tag != seq.READOUT_TAG or hits*step != len(rows)-1 or
                not 0 <= hits <= sync <= attempts <= batch.pulses or hits > batch.event_limit or
                (hits < batch.event_limit and attempts != batch.pulses)):
            raise ValueError('Inconsistent QWP readout totals')
        events = []
        previous = 0
        for i in range(0, len(rows)-1, step):
            shot, dt, third, tag = rows[i]
            if not previous < shot <= attempts:
                raise ValueError('Invalid QWP event index')
            previous = shot
            if step == 1:
                if tag != seq.EVENT_TAG or not c['DECAY_THRESHOLD'] <= dt < c['MAX_TIME_DIFFERENCE']:
                    raise ValueError('Invalid QWP event time or tag')
                events.append((shot, dt, third))
            else:
                other_shot, first, second, count_tag = rows[i+1]
                delays = [None if t == seq.NO_CLICK else t for t in (dt, third)]
                if (tag != seq.DELAY_TAG or count_tag != seq.COUNTS_TAG or other_shot != shot or
                        delays == [None, None] or (c['decay_pmt_count'] == 1 and delays[1] is not None) or
                        (c['readout_pmt_count'] == 1 and second != 0) or
                        any(not c['DECAY_THRESHOLD'] <= t < c['MAX_TIME_DIFFERENCE']
                            for t in delays if t is not None)):
                    raise ValueError('Invalid paired QWP delay or readout data')
                events.append((shot, *delays, first, second))
        if hits == batch.event_limit and previous != attempts:
            raise ValueError('Readout did not stop at the requested event')
        return dict(attempts=attempts, valid_sync=sync, events=events)

    if seq.stream_mw_delays(c):
        return _decode_mw_delays(c,batch,rows)
    size = seq.histogram_rows(c)
    if len(rows) != (size + 1) * len(batch.levels):
        raise ValueError('Missing QWP histogram or trailer')
    channels = {}
    for i, level in enumerate(batch.levels):
        offset = i * (size + 1)
        packet = rows[offset:offset+size]
        total, sync, repeats, tag = rows[offset+size]
        dual = c['decay_pmt_count'] == 2
        hist_tag = (seq.DUAL_HIST_TAG if dual else seq.HIST_TAG)[level]
        if (any(r[3] != hist_tag for r in packet) or tag != seq.TOTAL_TAG[level] or
                repeats != batch.repeats or total != batch.trials or sync > total):
            raise ValueError('Inconsistent QWP MW histogram or trial totals')
        row = dict(attempts=total, valid_sync=sync)
        if dual:
            for i, name in enumerate(('pmt1','pmt2','both_min')):
                row[name] = [0]*c['SIGNAL_THRESHOLD'] + [r[i] for r in packet]
            row['histogram'] = [a+b for a,b in zip(row['pmt1'],row['pmt2'])]
        else:
            row['histogram'] = [x for r in packet for x in r[:3]]
        analysis.validate_mw_histogram(c, row)
        channels['on' if level else 'off'] = row
    return dict(channels=channels)


def cleanup(controller, c):
    d = controller.device
    d.stop_sequencer()
    if d.sequencer_running_status() != 'stopped':
        raise ConnectionError('FPGA STOP was not confirmed')
    d.auto_mode()
    controller._run(seq.cleanup_program(c), 0, threading.Event())


def run(controller, c, cancelled, on_raw, on_batch, *, reference=None):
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
            if reference is not None:
                maximum = c['decay_pmt_count'] * c['MAX_TIME_DIFFERENCE'] // 3
            elif mw:
                batch = next(batches, None)
                if batch is None:
                    break
                size = batch.trials if seq.stream_mw_delays(c) else seq.histogram_rows(c)
                maximum = (size + 1) * len(batch.levels)
            else:
                if attempts >= c['max_attempts'] or events >= c['goal']:
                    break
                batch = seq.readout_batch(c, attempts, events)
                maximum = batch.event_limit * (2 if dual_event(c) else 1) + 1
            stale = length()
            while stale:
                check()
                size = min(256, stale)
                old = d.read_fifo_data(size)
                if not isinstance(old, list) or len(old) != size:
                    raise ValueError('QWP FIFO flush failed')
                stale -= size
            if reference is not None:
                decay_sequence.build_program(reference).program(show=False, target=d)
            elif batch != uploaded:
                seq.build_program(c, batch).program(show=False, target=d)
                uploaded = batch
            check()
            started = time.monotonic()
            deadline = started + c['timeout_s']
            if not mw:
                d.auto_mode()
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
            if reference is not None:
                on_batch(index, decay_reference.decode(c, rows), time.monotonic()-started)
                break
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
