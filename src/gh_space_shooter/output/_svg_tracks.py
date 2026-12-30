"""Turn sampled tracks into minimal SMIL key times and breakpoints.

Times are in frames unless stated otherwise.
"""

from collections.abc import Callable, Sequence
import math
from typing import TypeVar

from ._svg_shared import _tl_num

_Item = TypeVar("_Item")

# A step may happen this many frames early, never late: sampling a frame at its
# exact start must already show its state.
_STEP_LEAD = 0.25
# Smallest lead, so that rounding in the browser cannot make a step late.
_MIN_STEP_LEAD = 0.002


def _tl_fraction(digits: int, places: int) -> str:
    text = f"{digits / 10**places:.{places}f}" if places else str(digits)
    return _tl_num(float(text)) if "." in text else text


def _tl_discrete_key_times(
    frames: Sequence[float], span: float, earliest: Sequence[float] | None = None
) -> str:
    """Pick the shortest decimal for each step that lands in its allowed window."""
    texts: list[str] = []
    for index, frame in enumerate(frames):
        if index == 0:
            texts.append("0")
            continue
        low = max(frame - _STEP_LEAD, 0) / span
        if earliest is not None:
            low = min(low, earliest[index] / span)
        high = (frame - _MIN_STEP_LEAD) / span
        for places in range(12):
            digits = math.floor(high * 10**places)
            if digits / 10**places >= low:
                break
        texts.append(_tl_fraction(digits, places))
    return ";".join(texts)


def _tl_linear_key_times(times: Sequence[float], span: float) -> str:
    """Key times precise to at least a hundredth of a frame."""
    places = max(3, math.ceil(math.log10(max(span, 1))) + 2)
    return ";".join(_tl_num(round(time / span, places)) for time in times)


def _tl_linear_breakpoints(values: Sequence[float], tolerance: float = 1e-3) -> list[int]:
    """Indices needed to rebuild evenly sampled values by linear interpolation."""
    last = len(values) - 1
    if last <= 0:
        return [0]
    keep = [0]
    for index in range(1, last):
        if abs(values[index + 1] - 2 * values[index] + values[index - 1]) > tolerance:
            keep.append(index)
    keep.append(last)
    return keep


def _tl_ship_breakpoints(xs: Sequence[float]) -> tuple[list[float], list[float]]:
    """Reduce ship samples to the start and arrival of each move.

    The last frame of a move is usually cut short by reaching the target.
    Arriving between two frames describes that with one point instead of two
    and leaves every sampled position unchanged.
    """
    times: list[float] = [0]
    positions: list[float] = [xs[0]]

    def add(time: float, position: float) -> None:
        if times[-1] == time:
            return
        times.append(time)
        positions.append(position)

    full_step = max((abs(b - a) for a, b in zip(xs, xs[1:])), default=0.0)
    index = 1
    while index < len(xs):
        step = xs[index] - xs[index - 1]
        if abs(step) < 1e-9:
            index += 1
            continue
        add(index - 1, xs[index - 1])
        pace = math.copysign(full_step, step)
        if abs(step - pace) < 1e-6:
            while index < len(xs) and abs(xs[index] - xs[index - 1] - pace) < 1e-6:
                index += 1
        arrival: float = index - 1
        if index < len(xs):
            rest = (xs[index] - xs[index - 1]) / pace
            settled = index + 1 == len(xs) or xs[index + 1] == xs[index]
            if 1e-6 < rest < 1 and (settled or (xs[index + 1] - xs[index]) * pace < 0):
                arrival += rest
                index += 1
            elif arrival == times[-1]:
                # Neither a full step nor an arrival: keep the sample as it is.
                arrival = index
                index += 1
        add(arrival, xs[index - 1])
    return times, positions


def _tl_pack_intervals(
    items: Sequence[_Item], interval: Callable[[_Item], tuple[int, int]]
) -> list[list[_Item]]:
    """Distribute items over as few slots as possible without overlaps."""
    slots: list[list[_Item]] = []
    for item in sorted(items, key=interval):
        start = interval(item)[0]
        for slot in slots:
            if interval(slot[-1])[1] <= start:
                slot.append(item)
                break
        else:
            slots.append([item])
    return slots
