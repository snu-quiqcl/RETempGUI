"""Portable g2 snapshots and recovery of completed, journalled batches."""
import csv
import json
from pathlib import Path
from labremote.runtime.json_storage import read_json, save_json
from . import config
from .analysis import Accumulator, evaluate


def validate_data(data, c):
    keys = {'histogram', 'trials', 'singles', 'pairs', 'completed_batches'}
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError('Invalid g2 measurement schema')
    h, singles, n, batches, pairs = (data[k] for k in ('histogram', 'singles', 'trials', 'completed_batches', 'pairs'))
    if not isinstance(h, list) or len(h) != config.bin_count(c) or not isinstance(singles, list) or len(singles) != 2:
        raise ValueError('Invalid g2 measurement shape')
    if any(type(v) is not int or v < 0 for v in [*h, *singles, n, batches, pairs]):
        raise ValueError('Invalid g2 measurement counts')
    if n != batches * c['trials_per_batch'] or batches > c['batches'] or not sum(h) <= pairs <= min(singles) <= max(singles) <= n:
        raise ValueError('Inconsistent g2 measurement counts')
    return data


def load_result(path):
    path = Path(path)
    doc = read_json(path)
    if doc.get('experiment') != 'g2' or doc.get('schema_version') != 1 or doc.get('document_type') != 'measurement':
        raise ValueError('This is not a g2 measurement result')
    c = config.validate(doc['configuration']['settings'], mapping=False)
    data = validate_data(doc['data'], c)
    report = {k: v for k, v in doc.items() if k not in ('configuration', 'data', 'analysis')}
    if report['completed_batches'] != data['completed_batches']:
        raise ValueError('Inconsistent g2 result checkpoint')
    if report['status'] == 'running':
        # A process crash can leave the atomic snapshot behind the journal.
        journal = path.with_name('batches.jsonl')
        if journal.exists():
            acc = Accumulator(c)
            with journal.open(encoding='utf-8') as stream:
                for line in stream:
                    if not line.endswith('\n'):
                        break  # Only an incomplete last write may be ignored.
                    b = json.loads(line)
                    if b.get('run_id') != doc['run_id']:
                        raise ValueError('g2 journal run ID mismatch')
                    acc.add(b)
            if acc.completed < data['completed_batches']:
                raise ValueError('g2 journal is shorter than the checkpoint')
            data = validate_data(acc.data(), c)
        report.update(status='interrupted', completed_batches=data['completed_batches'])
    return report, c, data


def save_histogram(path, data, c):
    m = evaluate(data, c)
    with Path(path).open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['delay_ns', 'counts', 'gate_overlap', 'g2'])
        writer.writerows(zip(m['delay_ns'], m['counts'], m['overlap'],
                            m['g2'] if m['g2'] is not None else [''] * len(m['counts'])))


def save_analysis(path, data, c, source=None):
    """Keep reanalysis parameters with the data; never overwrite run metadata."""
    validate_data(data, c)
    save_json(path, dict(schema_version=1, document_type='g2_analysis', experiment='g2',
                         source=source, settings=c, data=data, analysis=evaluate(data, c)))
