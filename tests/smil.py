"""A small SMIL evaluator for the subset of SVG animation the encoder emits."""

from bisect import bisect_right
import re
import xml.etree.ElementTree as ET

SVG = "{http://www.w3.org/2000/svg}"


def parse(markup: bytes) -> ET.Element:
    root = ET.fromstring(markup.decode("utf-8"))
    assert root.tag == f"{SVG}svg"
    return root


def _seconds(text: str) -> float:
    return float(text.removesuffix("s"))


def _local_time(animation: ET.Element, now: float, loop: float) -> float | None:
    """Progress in 0..1 at ``now`` within the first loop, or None when inactive."""
    repeat = animation.get("repeatCount") == "indefinite"
    starts: list[float] = []
    for item in animation.get("begin", "0").split(";"):
        item = item.removeprefix("m.begin").removeprefix("+")
        if item != "m.end":
            starts.append(_seconds(item or "0"))
    begin = max((start for start in starts if start <= now + 1e-9), default=None)
    if begin is None:
        return None
    end = loop if animation.get("end") == "m.end" else float("inf")
    duration = _seconds(animation.get("dur", str(loop - begin)))
    elapsed = now - begin
    if now >= end:
        return None
    if repeat:
        return elapsed / duration % 1
    if elapsed < duration - 1e-9:
        return max(0.0, elapsed / duration)
    return 1.0 if animation.get("fill") == "freeze" else None


def value_at(
    element: ET.Element, attribute: str, now: float, loop: float, kind: str | None = None
) -> str | None:
    """Animated value of an attribute, falling back to its static value."""
    result = None if kind else element.get(attribute)
    for animation in element:
        if animation.get("attributeName") != attribute or animation.get("type") != kind:
            continue
        progress = _local_time(animation, now, loop)
        if progress is None:
            continue
        if animation.tag == f"{SVG}set":
            result = animation.get("to")
            continue
        values = animation.get("values", "").split(";")
        discrete = animation.get("calcMode") == "discrete"
        times = [float(t) for t in animation.get("keyTimes", "").split(";") if t]
        if not times:
            steps = len(values) if discrete else max(1, len(values) - 1)
            times = [i / steps for i in range(len(values))]
        assert len(times) == len(values)
        assert times == sorted(times) and times[0] == 0 and times[-1] <= 1
        index = bisect_right(times, progress) - 1
        if discrete or index >= len(values) - 1:
            result = values[index]
            continue
        share = (progress - times[index]) / (times[index + 1] - times[index])
        result = " ".join(
            str(a + (b - a) * share)
            for a, b in zip(numbers(values[index]), numbers(values[index + 1]))
        )
    return result


def numbers(text: str) -> list[float]:
    return [float(number) for number in re.findall(r"-?(?:\d+\.?\d*|\.\d+)(?:e-?\d+)?", text)]


def motion_at(element: ET.Element, now: float, loop: float) -> tuple[float, float] | None:
    """Position along the active animateMotion, travelled at constant speed."""
    position = None
    for motion in element.findall(f"{SVG}animateMotion"):
        progress = _local_time(motion, now, loop)
        if progress is not None:
            target = motion.get("to")
            if target is not None:
                x, y = numbers(target)
                position = x * progress, y * progress
            else:
                position = _along(motion.get("path", ""), progress)
    return position


def _along(path: str, progress: float) -> tuple[float, float]:
    segments: list[tuple[float, float, float, float]] = []
    x = y = 0.0
    for command, arguments in re.findall(r"([MmVvHh])([^MmVvHh]*)", path):
        values = numbers(arguments)
        nx, ny = x, y
        if command == "M":
            x, y = values
            continue
        if command == "m":
            x, y = x + values[0], y + values[1]
            continue
        if command == "V":
            ny = values[0]
        elif command == "H":
            nx = values[0]
        elif command == "v":
            ny = y + values[0]
        else:
            nx = x + values[0]
        segments.append((x, y, nx, ny))
        x, y = nx, ny
    rest = progress * sum(abs(c - a) + abs(d - b) for a, b, c, d in segments)
    for a, b, c, d in segments:
        length = abs(c - a) + abs(d - b)
        if rest < length:
            share = rest / length
            return a + (c - a) * share, b + (d - b) * share
        rest -= length
    return segments[-1][2], segments[-1][3]


def dots(path: str) -> list[tuple[float, float]]:
    """Points of a path made of ``Mx yz`` and ``mx yz`` dots."""
    points: list[tuple[float, float]] = []
    for command, arguments in re.findall(r"([Mm])([^Mmz]*)z", path):
        x, y = numbers(arguments)
        if command == "m":
            x, y = points[-1][0] + x, points[-1][1] + y
        points.append((x, y))
    return points


def star_dots(path: str) -> list[tuple[float, float]]:
    """Top left corners of the squares in a path."""
    points: list[tuple[float, float]] = []
    for command, arguments in re.findall(r"([Mm])([^Mmhvz]*)h", path):
        x, y = numbers(arguments)
        if command == "m":
            x, y = points[-1][0] + x, points[-1][1] + y
        points.append((x, y))
    return points
