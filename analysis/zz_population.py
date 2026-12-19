"""Offline ZZ population analysis (no GUI or hardware imports).

실행 (프로젝트 루트에서):
    python analysis/zz_population.py
    python analysis/zz_population.py --windows-ns 2.5 5 10 20 37.5
    python analysis/zz_population.py --batch-size 20 --batch-window-ns 10

기본 데이터: labremote/data/re/261130, 출력: analysis/output/zz_261130.
상태 순서: EA, EC / 0=dark, 1=bright / PMT1+PMT2 > RE threshold.
Parity population: odd=P01+P10, even=P00+P11. 두 합과 각각의 불확실성을
윈도우별/배치별 그래프 및 CSV에 함께 저장한다.
time window는 광자 시간차 dt=t_C-t_A에 대한 [-W, W), W는 half width(ns).
FPGA와 같은 왼쪽 포함/오른쪽 제외 규칙을 쓰며 full width는 2W이다.
각 성공 배치의 hardware window 안에 coincidence가 정확히 하나일 때만
그 bin을 herald 시간차로 복원한다. 개별 광자 도착시간의 gate는 복원 불가.

SPAM: 같은 회차의 spam_ea/ec에서 shot별 PMT 합계를 다시 판정하고
M = M_EA (Kronecker) M_EC, M[observed, prepared]를 구성한다.
각 회차의 서로 다른 M을 사용하는 multinomial likelihood를 p>=0, sum(p)=1
조건으로 최대화한다. 두 이온의 SPAM 독립성, 선택된 표본의 공통 population,
SPAM 조건 0/1이 각각 dark/bright 준비를 뜻한다는 가정을 사용한다.
이는 preparation+readout의 유효 보정이며 두 오차를 분리하지 않는다.
raw 구간은 Wilson, 보정 구간은 RE multinomial 및 calibration binomial
재표집을 포함한 parametric percentile bootstrap (기본 95%, 500회)이다.
작은 표본 및 경계 population에서 bootstrap 구간은 근사값이다.
서로 겹치는 time window의 점들과 오차 구간은 독립적이지 않다.

배치 그래프: 시간순으로 완료된 FPGA 배치를 N개씩 묶는다(기본 10).
실패/중단 배치는 제외하고 herald 없는 완료 배치는 시간순 위치에 유지한다.
population 분모는 선택된 herald 수이다. herald 없는 묶음은 결측값이다.
추가로 저장 회차별 결과와 개별 FPGA 배치도 CSV로 남긴다.
Decay는 모든 완료 배치(herald 없는 배치 포함)의 각 PMT cutoff..119 bin을
합산하며 counts와 실제 시도당 counts를 함께 표시한다. 광자 시간차의
postselection은 decay counts와 SPAM calibration에는 적용하지 않는다.
SPAM 추이는 실제 측정 단위인 RE 저장 회차별로 표시한다(내부 배치별 측정 아님).
ZZ population만으로 얽힘 fidelity를 결정하지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath
from statistics import NormalDist

import numpy as np
from scipy.optimize import minimize

ROOT = Path(__file__).resolve().parents[1]
STATES = ("00", "01", "10", "11")
COLORS = ("#5378a8", "#df8b28", "#299384", "#b95d88")
POPULATION_GROUPS = tuple((state, (k,)) for k, state in enumerate(STATES)) + (
    ("odd", (1, 2)), ("even", (0, 3)))
PARITY_SERIES = (("odd", "Odd: P01 + P10", "#299384"),
                 ("even", "Even: P00 + P11", "#b95d88"))


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def integer_counts(values, context):
    arr = np.asarray(values)
    if arr.ndim != 1 or not np.issubdtype(arr.dtype, np.number):
        raise ValueError(f"{context}: expected a one-dimensional count array")
    if not np.all(np.isfinite(arr)) or np.any(arr < 0) or np.any(arr != np.floor(arr)):
        raise ValueError(f"{context}: invalid counts")
    return arr.astype(np.int64)


def herald_delay(measurement, half_bins):
    """Reject ambiguous data; out-of-window coincidences are NOT state readouts."""
    coin = integer_counts(measurement["coincidence"], "coincidence")
    if len(coin) != 240 or not 1 <= half_bins <= 120:
        raise ValueError("Expected 240 coincidence bins and half width in 1..120")
    accepted = coin[120 - half_bins:120 + half_bins]
    herald = measurement["heralded"]
    if not isinstance(herald, bool) or accepted.sum() != int(herald):
        raise ValueError("Herald flag and in-window coincidence count disagree")
    return int(np.flatnonzero(accepted)[0] - half_bins) if herald else None


def in_window(delay_ns, half_window_ns):
    return -half_window_ns <= delay_ns < half_window_ns


def response_matrices(bright_prob):
    """Input (..., ion[EA,EC], prepared[0,1]); output (..., observed, true)."""
    prob = np.asarray(bright_prob, dtype=float)
    single = np.stack((1.0 - prob, prob), axis=-2)
    # EA is the most significant bit: 00, 01, 10, 11.
    product = np.einsum("...ab,...cd->...acbd", single[..., 0, :, :], single[..., 1, :, :])
    return product.reshape(prob.shape[:-2] + (4, 4))


@dataclass
class Dataset:
    runs: list
    batches: list
    events: list
    bright: np.ndarray
    shots: np.ndarray
    matrices: np.ndarray
    calibration: list
    sources: list
    ignored: list
    excluded: list
    bin_ns: float
    max_window_ns: float


def load_calibration(folder, ion, result, sources):
    config_path = folder / "configuration.json"
    points_path = folder / "points.json"
    status_path = folder / "result.json"
    conf, points, status = map(read_json, (config_path, points_path, status_path))
    sources.extend((config_path, points_path, status_path))
    settings = conf["settings"]
    re_settings = result["configuration"]["settings"]
    if status["status"] != "completed" or status.get("error"):
        raise ValueError(f"{folder}: incomplete SPAM calibration")
    if settings.get("detector_count") != 2:
        raise ValueError(f"{folder}: dual-PMT calibration required")
    if PureWindowsPath(conf["directory"]).parent.parent != PureWindowsPath(result["folder"]).parent.parent:
        raise ValueError(f"{folder}: SPAM and RE originate from different groups")
    if PureWindowsPath(conf["directory"]).name != PureWindowsPath(result["folder"]).name:
        raise ValueError(f"{folder}: SPAM and RE run numbers do not match")
    duration_us = settings["T_det"] * conf["clock_ns"] / 1000.0
    if not np.isclose(duration_us, re_settings[f"detection_{ion}_us"]):
        raise ValueError(f"{folder}: SPAM/RE detection durations differ")
    roles, mapping = settings["roles"], re_settings["fpga_mapping"]
    if (roles["PMT"], roles["PMT2"]) != (mapping["PMTFA"], mapping["PMTFC"]):
        raise ValueError(f"{folder}: SPAM/RE detector mappings differ")
    threshold = re_settings[f"threshold_{ion}"]
    bright, shots = np.zeros(2, dtype=int), np.zeros(2, dtype=int)
    for point in points:
        state = point["condition"]
        if state not in (0, 1) or point.get("complete") is not True:
            raise ValueError(f"{folder}: incomplete or unknown calibration condition")
        first = integer_counts(point["counts"]["PMT"], str(folder))
        second = integer_counts(point["counts"]["PMT2"], str(folder))
        if len(first) != len(second) or len(first) != point["received_rows"]:
            raise ValueError(f"{folder}: unpaired detector shots")
        bright[state] += np.count_nonzero(first + second > threshold)
        shots[state] += len(first)
    if np.any(shots == 0):
        raise ValueError(f"{folder}: missing prepared state")
    if bright[1] / shots[1] - bright[0] / shots[0] < 0.05:
        raise ValueError(f"{folder}: poorly distinguishable SPAM states")
    return bright, shots, dict(ion=ion, path=str(folder), threshold=threshold,
        detection_us=duration_us, dark_shots=int(shots[0]), bright_shots=int(shots[1]),
        n_error_0=int(bright[0]), n_error_1=int(shots[1] - bright[1]),
        p_bright_given_0=float(bright[0] / shots[0]),
        p_dark_given_1=float(1 - bright[1] / shots[1]))


def load_dataset(data_dir):
    data_dir = Path(data_dir).resolve()
    paths = sorted((data_dir / "re").glob("*/results.json"))
    if not paths:
        raise ValueError(f"No re/*/results.json under {data_dir}")
    selected, ignored, sources = [], [], []
    for path in paths:
        result = read_json(path)
        basis = str(result["configuration"]["settings"]["basis"]).lower()
        if basis != "zz":
            ignored.append(dict(path=str(path), basis=basis))
            continue
        selected.append((path, result))
    if not selected:
        raise ValueError("No explicitly labelled ZZ runs found")
    selected.sort(key=lambda item: datetime.fromisoformat(item[1]["started_at"]))
    runs, batches, events, calibration, excluded, bright, shots = [], [], [], [], [], [], []
    seen_ids, timing = set(), None
    for run_index, (path, result) in enumerate(selected):
        sources.append(path)
        conf, run_id = result["configuration"], result["run_id"]
        settings = conf["settings"]
        if run_id in seen_ids:
            raise ValueError(f"Duplicate RE run_id: {run_id}")
        seen_ids.add(run_id)
        protocol, order = conf.get("fifo_protocol"), conf.get("readout_order")
        if not ((protocol in (3, 4) and order == ["ea", "ec"]) or
                (protocol == 5 and order in (["ea", "ec"], ["ec", "ea"]) and
                 order == settings.get("readout_order"))):
            raise ValueError(f"{path}: inconsistent RE FIFO protocol or readout order")
        current_timing = (float(conf["stopwatch_bin_ns"]), int(settings["coincidence_half_window_bins"]),
                          settings["decay_lower_a"], settings["decay_lower_c"])
        if timing is not None and current_timing != timing:
            raise ValueError("ZZ runs have different acquisition windows/cutoffs; analyze separately")
        timing = current_timing
        bin_ns, half_bins = timing[:2]
        if not np.isfinite(bin_ns) or bin_ns <= 0:
            raise ValueError("Invalid stopwatch bin width")
        run = dict(run_index=run_index, run=path.parent.name, run_id=run_id,
                   started_at=result["started_at"], status=result["status"])
        runs.append(run)
        run_bright, run_shots = [], []
        for ion in ("ea", "ec"):
            b, n, row = load_calibration(data_dir / f"spam_{ion}" / path.parent.name,
                                         ion, result, sources)
            calibration.append(dict(run=run["run"], run_index=run_index,
                                    calibration_index=run_index + 1, **row))
            run_bright.append(b)
            run_shots.append(n)
        bright.append(run_bright)
        shots.append(run_shots)
        seen_batches = set()
        for batch in result["batches"]:
            number = int(batch["batch"])
            if number in seen_batches:
                raise ValueError(f"{path}: duplicate batch {number}")
            seen_batches.add(number)
            if batch["status"] != "completed":
                excluded.append(dict(run=run["run"], batch=number, status=batch["status"]))
                continue
            measurement = batch["measurement"]
            delay = herald_delay(measurement, half_bins)
            row = dict(run_index=run_index, run=run["run"], run_id=run_id, batch=number,
                       started_at=batch["started_at"], heralded=delay is not None,
                       attempts=int(measurement["attempts"]), delay_bins=delay,
                       delay_ns=None if delay is None else delay * bin_ns,
                       state=None, ea_counts=None, ec_counts=None)
            if row["attempts"] <= 0:
                raise ValueError(f"{path}, batch {number}: nonpositive attempt count")
            for channel in ("a", "c"):
                arrivals = integer_counts(measurement[channel], f"{path}, decay {channel}")
                lower = settings[f"decay_lower_{channel}"]
                if len(arrivals) != 120 or not 0 <= lower < 120 or arrivals.sum() > row["attempts"]:
                    raise ValueError(f"{path}, batch {number}: invalid decay histogram/cutoff")
                row[f"decay_lower_{channel}"] = lower
                row[f"decay_counts_{channel}"] = int(arrivals[lower:].sum())
            row["decay_counts_total"] = row["decay_counts_a"] + row["decay_counts_c"]
            for channel in ("a", "c", "total"):
                value = row[f"decay_counts_{channel}"]
                if "decay_counts" in batch and value != batch["decay_counts"][channel]:
                    raise ValueError(f"{path}, batch {number}: saved decay count mismatch")
                row[f"decay_per_attempt_{channel}"] = value / row["attempts"]
            if delay is not None:
                state = ""
                for ion in ("ea", "ec"):
                    channels = measurement["state_counts_by_pmt"][ion]
                    total = channels["PMT1"] + channels["PMT2"]
                    if total != measurement["state_counts"][ion]:
                        raise ValueError(f"{path}, batch {number}: PMT sum mismatch")
                    row[f"{ion}_counts"] = total
                    state += str(int(total > settings[f"threshold_{ion}"]))
                if state != measurement["state_label"]:
                    raise ValueError(f"{path}, batch {number}: state label mismatch")
                row["state"] = state
                events.append(row)
            batches.append(row)
        observed = [sum(e["run_index"] == run_index and e["state"] == s for e in events) for s in STATES]
        if observed != result["final"]["state_counts"]:
            raise ValueError(f"{path}: reconstructed counts disagree with saved final counts")
        if "decay_counts" in result["final"]:
            for channel in ("a", "c", "total"):
                count = sum(b[f"decay_counts_{channel}"] for b in batches if b["run_index"] == run_index)
                if count != result["final"]["decay_counts"][channel]:
                    raise ValueError(f"{path}: reconstructed decay counts disagree with final counts")
    batches.sort(key=lambda b: (datetime.fromisoformat(b["started_at"]), b["run_index"], b["batch"]))
    for index, batch in enumerate(batches, 1):
        batch["global_batch"] = index
    bright, shots = np.asarray(bright), np.asarray(shots)
    matrices = response_matrices(bright / shots)
    if np.any(np.linalg.cond(matrices) > 1e4):
        raise ValueError("Ill-conditioned joint SPAM matrix")
    return Dataset(runs, batches, events, bright, shots, matrices, calibration, sources,
                   ignored, excluded, timing[0], timing[0] * timing[1])


def fit_population(counts, matrices):
    """Joint multinomial MLE with separate response matrix for each RE run."""
    counts, matrices = np.asarray(counts), np.asarray(matrices)
    active = counts.sum(axis=1) > 0
    if not np.any(active):
        return np.full(4, np.nan)
    counts, matrices = counts[active], matrices[active]
    weights = counts / counts.sum()
    # Exact solution when one response matrix is used and inversion is physical.
    if len(counts) == 1:
        linear = np.linalg.solve(matrices[0], weights[0])
        if np.all(linear >= -1e-12):
            return np.maximum(linear, 0) / np.maximum(linear, 0).sum()

    def objective(population):
        observed = np.maximum(np.einsum("rij,j->ri", matrices, population), 1e-15)
        loss = -np.sum(weights * np.log(observed))
        grad = -np.einsum("ri,rij->j", weights / observed, matrices)
        return loss, grad

    fit = minimize(objective, np.full(4, 0.25), jac=True, method="SLSQP",
                   bounds=[(0.0, 1.0)] * 4,
                   constraints={"type": "eq", "fun": lambda p: p.sum() - 1,
                                "jac": lambda p: np.ones(4)},
                   options={"ftol": 1e-11, "maxiter": 150})
    if not fit.success or not np.isfinite(fit.fun):
        raise RuntimeError(f"SPAM likelihood fit failed: {fit.message}")
    population = np.maximum(fit.x, 0)
    return population / population.sum()


def wilson(successes, total, confidence):
    if total == 0:
        return np.nan, np.nan
    p = successes / total
    z = NormalDist().inv_cdf((1 + confidence) / 2)
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    radius = z * np.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, center - radius), min(1.0, center + radius)


def count_events(events, n_runs, half_window_ns):
    counts = np.zeros((n_runs, 4), dtype=int)
    for event in events:
        if event["heralded"] and in_window(event["delay_ns"], half_window_ns):
            counts[event["run_index"], STATES.index(event["state"])] += 1
    return counts


def summarize(counts, matrices, bootstrap_matrices, rng, confidence):
    total = int(counts.sum())
    pooled = counts.sum(axis=0)
    raw = pooled / total if total else np.full(4, np.nan)
    corrected = fit_population(counts, matrices)
    intervals = np.full((2, len(POPULATION_GROUPS)), np.nan)
    active = counts.sum(axis=1) > 0
    if total and len(bootstrap_matrices):
        trial_counts = counts.sum(axis=1)[active]
        probabilities = np.einsum("rij,j->ri", matrices[active], corrected)
        probabilities = np.maximum(probabilities, 0)
        probabilities /= probabilities.sum(axis=1, keepdims=True)
        sampled = np.stack([rng.multinomial(int(n), q, size=len(bootstrap_matrices))
                            for n, q in zip(trial_counts, probabilities)], axis=1)
        estimates = np.array([fit_population(c, m[active])
                              for c, m in zip(sampled, bootstrap_matrices)])
        # Sum within each bootstrap replicate to preserve state covariances.
        # Adding individual state interval endpoints would be incorrect.
        estimates = np.column_stack([estimates[:, indices].sum(axis=1)
                                     for _, indices in POPULATION_GROUPS])
        tail = (1 - confidence) / 2
        intervals = np.quantile(estimates, [tail, 1 - tail], axis=0)
    row = dict(n_heralds=total)
    for k, (state, indices) in enumerate(POPULATION_GROUPS):
        n = int(pooled[list(indices)].sum())
        value = raw[list(indices)].sum()
        corrected_value = corrected[list(indices)].sum()
        low, high = wilson(n, total, confidence)
        row.update({f"count_{state}": n, f"raw_{state}": float(value),
                    f"raw_{state}_low": low, f"raw_{state}_high": high,
                    f"spam_{state}": float(corrected_value),
                    f"spam_{state}_low": float(intervals[0, k]),
                    f"spam_{state}_high": float(intervals[1, k])})
    row["raw_zz"] = 1 - 2 * row["raw_odd"]
    row["spam_zz"] = 1 - 2 * row["spam_odd"]
    return row


def clean_json(value):
    if isinstance(value, dict):
        return {k: clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(v) for v in value]
    if isinstance(value, (float, np.floating)) and not np.isfinite(value):
        return None
    if isinstance(value, np.generic):
        return value.item()
    return value


def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(clean_json(rows))


def summarize_decay(batches):
    """Pool counts and exposure before normalization; never average batch ratios."""
    attempts = sum(b["attempts"] for b in batches)
    row = dict(n_completed_batches=len(batches), attempts=attempts,
               n_heralds_acquired=sum(b["heralded"] for b in batches))
    for channel in ("a", "c", "total"):
        count = sum(b[f"decay_counts_{channel}"] for b in batches)
        row[f"decay_counts_{channel}"] = count
        row[f"decay_per_attempt_{channel}"] = count / attempts if attempts else np.nan
    return row


def summarize_calibrations(dataset, batch_size, confidence):
    """One row per actually measured ion/run, irrespective of plotting group size."""
    rows = []
    for calibration in dataset.calibration:
        row = dict(calibration)
        batches = [b for b in dataset.batches if b["run_index"] == row["run_index"]]
        first = min((b["global_batch"] for b in batches), default=None)
        last = max((b["global_batch"] for b in batches), default=None)
        row.update(first_global_batch=first, last_global_batch=last,
                   first_batch_group=None if first is None else (first - 1) // batch_size + 1,
                   last_batch_group=None if last is None else (last - 1) // batch_size + 1,
                   n_completed_batches=len(batches))
        conservative_bounds = []
        for error_key, count_key, shot_key in (
            ("p_bright_given_0", "n_error_0", "dark_shots"),
            ("p_dark_given_1", "n_error_1", "bright_shots")):
            low, high = wilson(row[count_key], row[shot_key], confidence)
            row[f"{error_key}_low"], row[f"{error_key}_high"] = low, high
            # Bonferroni joint coverage for the two prepared-state error rates.
            conservative_bounds.append(wilson(row[count_key], row[shot_key], (1 + confidence) / 2))
        row["average_spam_error"] = (row["p_bright_given_0"] + row["p_dark_given_1"]) / 2
        row["average_spam_error_low"], row["average_spam_error_high"] = np.mean(conservative_bounds, axis=0)
        row["spam_fidelity"] = 1 - row["average_spam_error"]
        row["spam_fidelity_low"] = 1 - row["average_spam_error_high"]
        row["spam_fidelity_high"] = 1 - row["average_spam_error_low"]
        rows.append(row)
    return rows


def make_diagnostic_plots(output, decay_rows, spam_rows, batch_size, confidence):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator, PercentFormatter

    fig, axes = plt.subplots(3, 1, figsize=(11, 8), sharex=True,
                             gridspec_kw={"height_ratios": [2, 2, 1]}, layout="constrained")
    x = [r["batch_group"] for r in decay_rows]
    for channel, label, color in (("a", "PMTA", "#5378a8"), ("c", "PMTC", "#df8b28"),
                                  ("total", "PMTA + PMTC", "#299384")):
        axes[0].plot(x, [r[f"decay_counts_{channel}"] for r in decay_rows], ".-", color=color, label=label)
        axes[1].plot(x, [1e3 * r[f"decay_per_attempt_{channel}"] for r in decay_rows], ".-", color=color)
    axes[0].set_ylabel("Decay counts / group")
    axes[0].legend(ncol=3, loc="best")
    axes[1].set_ylabel("Counts per 1,000 attempts")
    axes[2].plot(x, [r["attempts"] / 1e6 for r in decay_rows], ".-", color="#465367")
    axes[2].set_ylabel("Attempts (million)")
    axes[2].set_xlabel(f"Group of {batch_size} completed FPGA batches")
    axes[2].xaxis.set_major_locator(MaxNLocator(integer=True))
    for ax in axes:
        ax.set_ylim(bottom=0)
    first = decay_rows[0]
    fig.suptitle(f"ZZ decay counts by batch | {batch_size} FPGA batches/group\n"
                 f"PMTA bins [{first['decay_lower_a']}, 120); PMTC bins [{first['decay_lower_c']}, 120); "
                 "all completed attempts, including nonheralded batches")
    fig.savefig(output / "zz_decay_by_batch.png", dpi=180)
    plt.close(fig)

    fig, axes = plt.subplots(2, 2, figsize=(12, 8), layout="constrained")

    def plot_interval(ax, rows, key, label, color):
        x = [r["calibration_index"] for r in rows]
        ax.plot(x, [r[key] for r in rows], ".-", color=color, label=label)
        ax.fill_between(x, [r[f"{key}_low"] for r in rows], [r[f"{key}_high"] for r in rows],
                        color=color, alpha=0.14)

    for index, (ion, color) in enumerate((("ea", "#5378a8"), ("ec", "#df8b28"))):
        rows = [r for r in spam_rows if r["ion"] == ion]
        for ax, key in ((axes[0, 0], "average_spam_error"), (axes[0, 1], "spam_fidelity")):
            plot_interval(ax, rows, key, ion.upper(), color)
        ax = axes[1, index]
        plot_interval(ax, rows, "p_bright_given_0", "0 -> bright (1)", "#299384")
        plot_interval(ax, rows, "p_dark_given_1", "1 -> dark (0)", "#b95d88")
        ax.set_title(f"{ion.upper()}: prepared-state errors")
        ax.set_ylabel("Misclassification probability")
    axes[0, 0].set_title("Mean SPAM error: (e0 + e1) / 2")
    axes[0, 0].set_ylabel("Mean error")
    axes[0, 1].set_title("SPAM fidelity: 1 - mean error")
    axes[0, 1].set_ylabel("Fidelity")
    for ax in axes.flat:
        ax.set_xlabel("RE run / measured calibration pair")
        ax.xaxis.set_major_locator(MaxNLocator(integer=True))
        ax.yaxis.set_major_formatter(PercentFormatter(1.0))
        ax.legend(loc="best", fontsize=9)
        if ax is not axes[0, 1]:
            ax.set_ylim(bottom=0)
    low, high = axes[0, 1].get_ylim()
    axes[0, 1].set_ylim(max(0, low), min(1, high))
    fig.suptitle(f"ZZ matched EA / EC SPAM | PMT1 + PMT2, same threshold as RE\n"
                 f"One measurement per ion per RE run; {confidence:.0%} intervals "
                 "(mean/fidelity: conservative Wilson combination)")
    fig.savefig(output / "zz_spam_by_batch.png", dpi=180)
    plt.close(fig)


def make_plots(output, window_rows, batch_rows, confidence, batch_size, batch_window):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.size": 10, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.grid": True,
                         "grid.alpha": 0.18, "figure.dpi": 130})
    ci = f"{confidence:.0%} intervals"

    def population_panel(ax, rows, x_key, mode, *, parity=False):
        x = np.array([r[x_key] for r in rows])
        series = PARITY_SERIES if parity else tuple((s, f"P{s}", c) for s, c in zip(STATES, COLORS))
        for state, label, color in series:
            y, lo, hi = (np.array([r[f"{mode}_{state}{suffix}"] for r in rows])
                         for suffix in ("", "_low", "_high"))
            ax.plot(x, y, ".-", ms=4, color=color, label=label)
            ax.fill_between(x, lo, hi, color=color, alpha=0.13, linewidth=0)
        ax.set_ylim(-0.025, 1.025)
        ax.set_ylabel("Parity population" if parity else "Population (EA, EC)")
        if parity:
            ax.legend(ncol=2, loc="lower center", bbox_to_anchor=(0.5, 1.0), fontsize=9)
        else:
            ax.legend(ncol=4, loc="upper center", fontsize=9)

    for mode, title, parity in (("raw", "ZZ populations", False),
                                ("spam", "ZZ populations with SPAM correction", False),
                                ("raw", "ZZ odd / even parity populations", True),
                                ("spam", "ZZ odd / even parity with SPAM correction", True)):
        fig, axes = plt.subplots(2, 1, figsize=(10, 7), sharex=True,
                                 gridspec_kw={"height_ratios": [3, 1]}, layout="constrained")
        population_panel(axes[0], window_rows, "half_window_ns", mode, parity=parity)
        axes[0].set_title(f"{title} | {ci}", pad=32 if parity else 6)
        x = [r["half_window_ns"] for r in window_rows]
        axes[1].plot(x, [r["n_heralds"] for r in window_rows], "o-", ms=3, color="#465367")
        axes[1].set_ylabel("Heralds N")
        axes[1].set_xlabel("Half width W (ns); accepted photon delay: -W <= t_C - t_A < W")
        prefix = "zz_parity" if parity else "zz"
        fig.savefig(output / f"{prefix}_window_{mode}.png", dpi=180)
        plt.close(fig)

    fig, axes = plt.subplots(2, 2, figsize=(12, 8), sharex=True, sharey=True, layout="constrained")
    x = [r["batch_group"] for r in batch_rows]
    for ax, state in zip(axes.flat, STATES):
        for mode, color, label in (("raw", "#5378a8", "Raw"), ("spam", "#df8b28", "SPAM corrected")):
            values = [[r[f"{mode}_{state}{suffix}"] for r in batch_rows] for suffix in ("", "_low", "_high")]
            ax.plot(x, values[0], ".-", color=color, label=label)
            ax.fill_between(x, values[1], values[2], color=color, alpha=0.14)
        ax.set_title(f"P{state}")
        ax.set_ylim(-0.025, 1.025)
        ax.set_xlabel(f"Batch group ({batch_size} completed FPGA batches/group)")
        ax.set_ylabel("Population")
    axes[0, 0].legend(loc="upper right")
    fig.suptitle(f"ZZ population by batch | W = {batch_window:g} ns | {ci}\n"
                 f"Heralds/group: {min(r['n_heralds'] for r in batch_rows)}"
                 f"-{max(r['n_heralds'] for r in batch_rows)}; 0=dark, 1=bright")
    fig.savefig(output / "zz_by_batch.png", dpi=180)
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(12, 5), sharey=True, layout="constrained")
    for ax, mode, title in zip(axes, ("raw", "spam"), ("Raw", "SPAM corrected")):
        population_panel(ax, batch_rows, "batch_group", mode, parity=True)
        ax.set_title(title, pad=32)
        ax.set_xlabel(f"Group of {batch_size} completed FPGA batches")
    fig.suptitle(f"ZZ odd / even parity by batch | W={batch_window:g} ns | {ci}\n"
                 f"Heralds/group: {min(r['n_heralds'] for r in batch_rows)}"
                 f"-{max(r['n_heralds'] for r in batch_rows)}")
    fig.savefig(output / "zz_parity_by_batch.png", dpi=180)
    plt.close(fig)

    for parity in (False, True):
        fig, axes = plt.subplots(2, 2, figsize=(13, 8), layout="constrained")
        for ax, rows, key, mode, title in (
            (axes[0, 0], window_rows, "half_window_ns", "raw", "Time window: raw"),
            (axes[0, 1], window_rows, "half_window_ns", "spam", "Time window: SPAM corrected"),
            (axes[1, 0], batch_rows, "batch_group", "raw", "By batch: raw"),
            (axes[1, 1], batch_rows, "batch_group", "spam", "By batch: SPAM corrected")):
            population_panel(ax, rows, key, mode, parity=parity)
            ax.set_title(title, pad=32 if parity else 6)
            ax.set_xlabel("Half width W (ns)" if key == "half_window_ns" else f"Group of {batch_size} FPGA batches")
        title = "ZZ odd / even parity" if parity else "ZZ analysis | EA, EC: 0=dark, 1=bright"
        fig.suptitle(f"{title} | {ci}\n"
                     f"Delay gate [-W, W); batch plot W={batch_window:g} ns; shaded bands are approximate")
        prefix = "zz_parity" if parity else "zz"
        fig.savefig(output / f"{prefix}_summary.png", dpi=180)
        plt.close(fig)


def validate_window(value, dataset):
    if not np.isfinite(value) or value <= 0 or value > dataset.max_window_ns + 1e-9:
        raise ValueError(f"Window half width must be >0 and <= {dataset.max_window_ns:g} ns")
    if not np.isclose(value / dataset.bin_ns, round(value / dataset.bin_ns), atol=1e-9, rtol=0):
        raise ValueError(f"Window half width must be a multiple of {dataset.bin_ns:g} ns")
    return float(round(value / dataset.bin_ns) * dataset.bin_ns)


def analyze(data_dir, output_dir, *, windows_ns=None, batch_window_ns=None,
            batch_size=10, bootstrap=500, seed=261130, confidence=0.95):
    if batch_size < 1 or bootstrap < 0 or (0 < bootstrap < 100) or not 0 < confidence < 1:
        raise ValueError("Require batch_size >= 1, bootstrap = 0 or >= 100, and 0 < confidence < 1")
    dataset = load_dataset(data_dir)
    if not dataset.batches:
        raise ValueError("No completed ZZ batches")
    windows = (np.arange(1, round(dataset.max_window_ns / dataset.bin_ns) + 1) * dataset.bin_ns
               if windows_ns is None else windows_ns)
    windows = sorted(set(validate_window(float(w), dataset) for w in windows))
    if not windows:
        raise ValueError("Select at least one window")
    batch_window = validate_window(dataset.max_window_ns if batch_window_ns is None else batch_window_ns, dataset)
    output = Path(output_dir).resolve()
    # Input files are only read; generated artifacts have fixed, distinct names.
    output.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    sampled_bright = rng.binomial(dataset.shots, dataset.bright / dataset.shots,
                                 size=(bootstrap,) + dataset.shots.shape)
    boot_matrices = response_matrices(sampled_bright / dataset.shots)
    cache = {}

    def summary(events, window):
        counts = count_events(events, len(dataset.runs), window)
        key = counts.tobytes()
        if key not in cache:
            cache[key] = summarize(counts, dataset.matrices, boot_matrices, rng, confidence)
        return dict(cache[key])

    window_rows = []
    for window in windows:
        window_rows.append(dict(half_window_ns=window, full_window_ns=2 * window,
                                **summary(dataset.events, window)))
    print(f"Window scan complete: {len(windows)} windows", flush=True)
    batch_rows, decay_rows = [], []
    for start in range(0, len(dataset.batches), batch_size):
        group = dataset.batches[start:start + batch_size]
        batch_rows.append(dict(batch_group=len(batch_rows) + 1,
            first_global_batch=group[0]["global_batch"], last_global_batch=group[-1]["global_batch"],
            first_run=group[0]["run"], last_run=group[-1]["run"], n_completed_batches=len(group),
            half_window_ns=batch_window, **summary(group, batch_window)))
        decay_rows.append(dict(batch_group=len(decay_rows) + 1,
            first_global_batch=group[0]["global_batch"], last_global_batch=group[-1]["global_batch"],
            first_run=group[0]["run"], last_run=group[-1]["run"],
            decay_lower_a=group[0]["decay_lower_a"], decay_lower_c=group[0]["decay_lower_c"],
            **summarize_decay(group)))
    run_rows = [dict(run=r["run"], run_id=r["run_id"], started_at=r["started_at"],
                     half_window_ns=batch_window,
                     **summary([e for e in dataset.events if e["run_index"] == r["run_index"]], batch_window))
                for r in dataset.runs]
    full_summary = summary(dataset.events, dataset.max_window_ns)
    spam_rows = summarize_calibrations(dataset, batch_size, confidence)
    for name, rows in (("window_populations.csv", window_rows), ("batch_populations.csv", batch_rows),
                       ("run_populations.csv", run_rows), ("fpga_batches.csv", dataset.batches),
                       ("herald_events.csv", dataset.events), ("spam_calibrations.csv", spam_rows),
                       ("batch_decay_counts.csv", decay_rows)):
        write_csv(output / name, rows)
    report = dict(data_dir=str(Path(data_dir).resolve()), zz_runs=len(dataset.runs),
        completed_fpga_batches=len(dataset.batches), heralds=len(dataset.events),
        ignored_non_zz=dataset.ignored, excluded_batches=dataset.excluded,
        state_order=list(STATES), state_definition="EA, EC; 0=dark, 1=bright; PMT1+PMT2 > RE threshold",
        parity_definition="Odd=P01+P10; even=P00+P11; odd+even=1; <ZZ>=even-odd",
        window_definition="-W <= t_C-t_A < W; W=half width; full width=2W",
        bin_ns=dataset.bin_ns, acquisition_half_width_ns=dataset.max_window_ns,
        windows_ns=windows, batch_size=batch_size, batch_window_ns=batch_window,
        confidence=confidence, bootstrap=bootstrap, seed=seed,
        correction="Joint multinomial MLE; individual run matrices M_EA x M_EC; p>=0, sum(p)=1",
        uncertainty="Raw: Wilson. Corrected: parametric percentile bootstrap of RE multinomial and SPAM binomial counts.",
        decay_definition="Sum PMTA/PMTC arrivals from each channel cutoff through bin 119; all completed batches, no delay postselection. Normalization: pooled counts / pooled actual attempts.",
        spam_trend_definition="One measured EA/EC calibration pair per RE run; not a separate measurement per FPGA batch. Mean error=(P(bright|0)+P(dark|1))/2; fidelity=1-mean error.",
        spam_trend_uncertainty="Conditional errors: Wilson intervals. Mean error/fidelity: conservative combination of Bonferroni-adjusted Wilson intervals; approximate coverage.",
        decay_totals=summarize_decay(dataset.batches),
        assumptions=["Independent EA/EC SPAM errors; preparation and detection errors are not separated.",
                     "The selected events share a common underlying population in each fit.",
                     "Calibration for each RE run is its matching numbered SPAM run, measured after RE.",
                     "Postselection changes herald delay only; individual photon arrival times cannot be recovered.",
                     "Nested window estimates are correlated; bootstrap intervals are approximate, especially at boundaries.",
                     "ZZ populations alone do not determine entanglement fidelity."],
        full_window=full_summary,
        response_matrices=[dict(run=r["run"], matrix=m.tolist()) for r, m in zip(dataset.runs, dataset.matrices)],
        sources=[dict(path=str(p), sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in dataset.sources])
    (output / "analysis_report.json").write_text(json.dumps(clean_json(report), ensure_ascii=False,
                                                indent=2, allow_nan=False), encoding="utf-8")
    make_plots(output, window_rows, batch_rows, confidence, batch_size, batch_window)
    make_diagnostic_plots(output, decay_rows, spam_rows, batch_size, confidence)
    print(f"ZZ runs={len(dataset.runs)}, completed FPGA batches={len(dataset.batches)}, heralds={len(dataset.events)}")
    print(f"Full window [-{dataset.max_window_ns:g}, {dataset.max_window_ns:g}) ns:")
    for state, _ in POPULATION_GROUPS:
        print(f"  P{state}: raw={full_summary[f'raw_{state}']:.6f}, SPAM={full_summary[f'spam_{state}']:.6f}")
    print(f"Saved: {output}")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("data_dir", nargs="?", type=Path, default=ROOT / "labremote/data/re/261130")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--windows-ns", type=float, nargs="+", help="Coincidence half widths in ns (multiples of the stopwatch bin)")
    parser.add_argument("--batch-window-ns", type=float, help="Coincidence half width for batch/run plots; default: acquisition width")
    parser.add_argument("--batch-size", type=int, default=10, help="Completed FPGA batches per group (default: 10)")
    parser.add_argument("--bootstrap", type=int, default=500, help="Corrected CI samples, >=100; 0 disables corrected intervals")
    parser.add_argument("--seed", type=int, default=261130)
    parser.add_argument("--confidence", type=float, default=0.95)
    args = parser.parse_args()
    output = args.output_dir or ROOT / "analysis/output" / f"zz_{args.data_dir.name}"
    try:
        analyze(args.data_dir, output, windows_ns=args.windows_ns, batch_window_ns=args.batch_window_ns,
                batch_size=args.batch_size, bootstrap=args.bootstrap, seed=args.seed, confidence=args.confidence)
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        parser.exit(1, f"ZZ analysis failed: {exc}\n")


if __name__ == "__main__":
    main()
