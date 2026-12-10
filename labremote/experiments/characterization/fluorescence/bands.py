"""Independent batch spectra and fixed-band power; no instrument ownership."""
import csv
import math
from copy import deepcopy

import numpy as np
from scipy.integrate import trapezoid


DEFAULT_BANDS = [dict(name=f'B{i}', low_hz=lo, high_hz=hi, enabled=True)
                 for i, (lo, hi) in enumerate(((50., 70.), (110., 130.), (170., 190.)), 1)]


def validate_bands(bands, nyquist_hz):
    if not isinstance(bands, list):
        raise ValueError('Frequency bands must be a list')
    names = set()
    for band in bands:
        if not isinstance(band, dict) or set(band) != {'name', 'low_hz', 'high_hz', 'enabled'}:
            raise ValueError('Each band needs name, low_hz, high_hz and enabled')
        name = band['name']
        if not isinstance(name, str) or not name.strip() or name != name.strip() or name in names:
            raise ValueError('Band names must be nonempty and unique')
        names.add(name)
        if type(band['enabled']) is not bool:
            raise ValueError('Band enabled must be true or false')
        for key in ('low_hz', 'high_hz'):
            value = band[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError('Band frequencies must be finite numbers')
        if not 0 <= band['low_hz'] < band['high_hz']:
            raise ValueError(f'{name}: require 0 <= lower < upper frequency')
        if band['enabled'] and band['high_hz'] > nyquist_hz:
            raise ValueError(f'{name}: upper frequency exceeds Nyquist ({nyquist_hz:g} Hz)')
    return deepcopy(bands)


def integrate_band(frequency, psd, low, high):
    """Integrate linear PSD with interpolated endpoints, including single-bin bands.

    Interpolation defines the quadrature, not additional spectral resolution.
    The final odd-N bin is extended to Nyquist by the caller when necessary.
    """
    frequency = np.asarray(frequency, dtype=float)
    psd = np.asarray(psd, dtype=float)
    if len(frequency) < 2:
        return float('nan')
    if low < frequency[0] or high > frequency[-1] or low >= high:
        raise ValueError('Integration band lies outside the PSD frequency range')
    inside = (frequency > low) & (frequency < high)
    x = np.r_[low, frequency[inside], high]
    y = np.r_[np.interp(low, frequency, psd), psd[inside], np.interp(high, frequency, psd)]
    return float(trapezoid(y, x))


def powers(data, bands, sample_interval_ms):
    frequency, psd = data['frequency_hz'], data['power']
    nyquist = 500. / sample_interval_ms
    if len(frequency) and frequency[-1] < nyquist:
        frequency = np.r_[frequency, nyquist]
        psd = np.r_[psd, psd[-1]]
    return np.array([integrate_band(frequency, psd, b['low_hz'], b['high_hz'])
                     if b['enabled'] else np.nan for b in bands], dtype=float)


class BatchHistory:
    def __init__(self, sample_interval_ms, bands):
        self.sample_interval_ms = sample_interval_ms
        self.bands = deepcopy(bands)
        self.records = []
        self.offsets = [0]

    def complete(self, number, counts, elapsed_s):
        from .model import analyze
        data = analyze(counts, self.sample_interval_ms)
        record = dict(number=number, elapsed_s=elapsed_s, samples=len(counts),
                      mean=data['summary']['mean_count'], std=data['summary']['std_count'],
                      powers=powers(data, self.bands, self.sample_interval_ms))
        self.records.append(record)
        self.offsets.append(self.offsets[-1] + len(counts))
        return data

    def snapshot(self, counts):
        from .model import count_histogram
        values = np.asarray(counts, dtype=np.int64)
        distribution = count_histogram(values)
        summary = dict(distribution['summary'], peak_hz=None,
                       completed_batches=len(self.records), incomplete_samples=len(values)-self.offsets[-1],
                       sample_interval_ms=self.sample_interval_ms, analysis_scope='independent completed batches',
                       histogram_scope='all valid acquired samples, including incomplete batches')
        return dict(format_version=np.array(2), counts=values,
                    histogram_x=distribution['histogram_x'],histogram=distribution['histogram'],poisson=distribution['poisson'],
                    sample_interval_ms=np.array(self.sample_interval_ms), summary=summary,
                    batch_offsets=np.array(self.offsets, dtype=np.int64),
                    batch_numbers=np.array([r['number'] for r in self.records], dtype=np.int64),
                    batch_elapsed_s=np.array([r['elapsed_s'] for r in self.records]),
                    batch_mean_count=np.array([r['mean'] for r in self.records]),
                    batch_std_count=np.array([r['std'] for r in self.records]),
                    batch_band_power=np.array([r['powers'] for r in self.records], dtype=float).reshape(len(self.records), len(self.bands)),
                    band_names=np.array([b['name'] for b in self.bands], dtype=str),
                    band_low_hz=np.array([b['low_hz'] for b in self.bands]),
                    band_high_hz=np.array([b['high_hz'] for b in self.bands]),
                    band_enabled=np.array([b['enabled'] for b in self.bands], dtype=bool))


def archive_bands(data):
    return [dict(name=str(name), low_hz=float(lo), high_hz=float(hi), enabled=bool(enabled))
            for name, lo, hi, enabled in zip(data['band_names'], data['band_low_hz'],
                                            data['band_high_hz'], data['band_enabled'])]


def selected_batch(data, index=-1):
    from .model import analyze
    total = len(data['batch_numbers'])
    if not total:
        return None
    index = index % total
    start, end = data['batch_offsets'][index:index+2]
    return analyze(data['counts'][start:end], float(data['sample_interval_ms']))


def csv_header(bands):
    return ['batch', 'completed_elapsed_s', 'samples', 'mean_count', 'std_count'] + [
        f"{b['name']} [{b['low_hz']:g}-{b['high_hz']:g} Hz] (counts^2)" for b in bands if b['enabled']]


def csv_row(history, record):
    return [record['number'], record['elapsed_s'], record['samples'], record['mean'], record['std']] + [
        value for band, value in zip(history.bands, record['powers']) if band['enabled']]


def export_csv(path, data):
    bands = archive_bands(data)
    with open(path, 'w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(csv_header(bands))
        for i, number in enumerate(data['batch_numbers']):
            writer.writerow([number, data['batch_elapsed_s'][i],
                             data['batch_offsets'][i+1]-data['batch_offsets'][i],
                             data['batch_mean_count'][i], data['batch_std_count'][i]] + [
                power for band, power in zip(bands, data['batch_band_power'][i]) if band['enabled']])
