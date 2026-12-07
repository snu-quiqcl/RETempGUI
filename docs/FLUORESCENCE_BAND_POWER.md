# Fluorescence: batch band power

EA/EC Fluorescence now displays an independent PSD for each completed batch,
integrated power for any number of enabled frequency bands, and mean photon
count per sample. The FPGA worker, operation queue, common sequencer library,
hardware definition and FPGA firmware are unchanged.

## Acquisition timing

The UI initially selects **Fixed sample interval = 10 µs**. This option changes
only the fluorescence instruction program, using the existing 100 MHz
Seq v4_05 engine. The full sample period includes reset, counter enable/disable,
read, FIFO write, index increment and branch. At 10 µs the period is 1,000 clocks,
WAIT's argument is 990, and the counter gate is 994 clocks (9.94 µs).
The FPGA RTL's WAIT transition takes N+3 clocks, despite the vendor Python
docstring's N+2 wording. Seven other single-cycle instructions make the full
period N+10. The FFT uses the full sample period, not the counter gate time.

Fixed intervals support 10..655.35 µs in 0.01 µs steps. A 16-bit FIFO timing word
stores the period in 10 ns clocks, with event tag 11. Existing exposure-mode
settings retain their original program, 100 µs timing word, tag 10 and nominal
exposure timebase. Explicitly loading an old settings file selects legacy mode;
unchecking Fixed sample interval also enables the existing Exposure control.

Fixed-period batches are limited to **1,024 samples**, the output FIFO capacity.
The existing UART cannot sustain these acquisition rates indefinitely. This is
burst acquisition with host/transfer gaps between batches. No firmware is
uploaded by this change. Timing has been checked against the local v4_05 RTL;
the loaded board firmware, detector response and physical gate/read timing
still require hardware verification.

10 µs corresponds to 100 kSa/s and a 50 kHz Nyquist boundary, not a guaranteed
alias-free measurement bandwidth. At 500 samples the batch duration is 5 ms and
FFT spacing is 200 Hz. At 1,024 samples the spacing is about 97.66 Hz. A 50–70 Hz
band therefore cannot be resolved well in these short batches. The UI warns
when a band's width is less than twice the FFT spacing. Longer legacy exposure
settings can be used for low-frequency work; long, fast acquisitions require
a separate buffering/transport design.

## Analysis and display

Each batch has its own mean subtraction, Hann window and one-sided density
normalization. Even-N Nyquist and DC bins are not doubled; for odd N, every
positive bin is doubled. The integral is computed on **linear PSD**, using
trapezoidal quadrature with interpolated band boundaries. For odd N, the final
PSD value is held to Nyquist. Interpolation does not increase frequency
resolution. No noise floor is subtracted.

PSD units are counts²/Hz; band integrals are counts²; mean is counts/sample.
Changing the gate time changes count statistics, so compare runs with the same
timing or explicitly normalize externally. Bands may overlap and are integrated
independently; their sum need not be a disjoint total. Enabled bands must satisfy
0 ≤ lower < upper ≤ Nyquist and have unique names. Disabled bands are retained
in settings but omitted from plots/CSV columns.

Use Selected batch or click a result row to inspect an earlier batch. Follow
latest advances as new batches complete. Histogram / Poisson shows only the
selected completed batch. The Matplotlib toolbar supports zooming the PSD.
Settings are frozen while acquiring. Incomplete batches are retained as raw
data and counted in the status, but do not contribute a band-power observation.

## Files and compatibility

- `raw_fifo.csv`: all received rows, including invalid rows for diagnosis;
  batch numbers are the existing zero-based raw indices.
- `batch_results.csv`: one-based batch number, host completion elapsed seconds,
  sample count, mean, standard deviation, and each enabled band integral.
  Flushed after every completed batch; also exportable from the UI.
- `batch_psd.csv`: one-sided PSD for every completed batch, flushed per batch.
- `analysis.npz`: format version 2, all valid raw counts, completed-batch offsets,
  timing, band definitions and per-batch measurements; no pickled objects.
- `fft.csv`, `histogram.csv`: the last completed batch, not a cumulative FFT.
- `time_trace.csv`: nominal time excluding host gaps and all valid counts.
- `configuration.json`, `result.json`: timing/analysis metadata and incomplete
  sample counts. `analysis.png` shows the final batch and batch trends.

Old NPZ/result files remain readable as explicitly labeled legacy cumulative
results. Optional `sample_interval_us` and `frequency_bands` extend the existing
settings schema; old workflow calls remain on their original exposure mode.
New GUI settings become workflow defaults only after the user saves them.

## Verification

Run `python -m unittest checks.test_fluorescence_bands -v` with the normal client
dependencies. The checks use a fake FPGA and cover known tone power, boundary
integration, odd/even normalization, archive/CSV round trips, invalid settings,
timing markers, cancellation and UI selection/export/legacy loading.

Validation on 2026-12-07: the nine new checks and eight existing fluorescence
checks passed, as did all ten tab-settings persistence checks. Vivado 2017.3
simulation of the generated instruction program against the unchanged local
Seq v4_05 RTL confirmed three consecutive samples at each requested period:
10,000 ns (gate 9,940 ns), 10,010 ns (gate 9,950 ns), and 655,350 ns
(gate 655,290 ns), including FIFO indices/timing words/tags and termination.
This was an offline simulation, not a connected-board measurement.

An additional routing/workspace suite passed 15 of 19 checks. Three unrelated
phase-shifter/Rabi/queue-routing errors also reproduce when the fluorescence
modules are loaded from HEAD. The fourth failure is an unchanged workspace
test expecting nine top-level tabs where the existing workspace has twelve.
