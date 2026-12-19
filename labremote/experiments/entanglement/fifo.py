"""Shared RE histogram and herald trailer, with and without the flip mirror."""

FIFO_PROTOCOL = 4
TRAILER_TAG = 108  # 101 is the v2/v3 trailer, 102..107 are ion checks.
DECAY_BINS = 120


def emit_trailer(s, overflow, herald, bin_a, address_c):
    """End the program after the same two setup clocks, one write and one stop."""
    # The two-clock branch replaces the two legacy one-clock immediate loads.
    # The winning trial's registers survive readout, end check and histogram
    # transfer. On exhaustion they can contain hits from unrelated trials.
    s.branch_if_equal('no_herald_trailer', herald, 0)
    s.write_to_fifo(overflow, bin_a, address_c, TRAILER_TAG)
    s.stop()
    s.no_herald_trailer = s.write_to_fifo(overflow, herald, herald, TRAILER_TAG)
    s.stop()


def decode_payload(rows, *, data_rows, legacy_version):
    """Validate framing and overflow before inspecting histogram counts."""
    if len(rows) != data_rows + 1 or any(
            not isinstance(row, (list, tuple)) or len(row) != 4 or
            any(type(v) is not int or not 0 <= v <= 65535 for v in row)
            for row in rows):
        raise ValueError('Incomplete or malformed entanglement FIFO')
    overflow, first, second, tag = rows[-1]
    if tag not in (101, TRAILER_TAG) or any(row[3] != 100 for row in rows[:-1]):
        raise ValueError('Unexpected entanglement FIFO tags')
    if overflow not in (0, 1) or (tag == 101 and (first, second) != (legacy_version, 0)):
        raise ValueError('Unknown entanglement FIFO version')
    if overflow:
        raise OverflowError('16-bit histogram saturated; reduce attempts per batch')
    return [v for row in rows[:-1] for v in row[:3]]


def attach_herald_bins(measurement, trailer, settings):
    """Store only confirmed SYNC-relative bins. Never infer a pair from v2/v3."""
    _, a, address_c, tag = trailer
    if tag != TRAILER_TAG:
        return
    if not measurement['heralded']:
        if a or address_c:
            raise ValueError('Unexpected decay bins without a herald')
        return

    # PMTC's register already includes its histogram memory offset.
    c = address_c - DECAY_BINS
    delta = c - a
    half = settings['coincidence_half_window_bins']
    if not (settings['decay_lower_a'] <= a < DECAY_BINS and
            settings['decay_lower_c'] <= c < DECAY_BINS and
            -half <= delta < half):
        raise ValueError('Herald decay bins outside acceptance window')
    if not (measurement['a'][a] and measurement['c'][c] and
            measurement['coincidence'][DECAY_BINS + delta] == 1):
        raise ValueError('Herald decay bins disagree with histograms')
    measurement['herald_decay_bins'] = dict(pmta=a, pmtc=c)
