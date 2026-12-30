"""SVG output provider."""

from typing import TYPE_CHECKING, Iterator

from ..game.svg_animation import generate_svg_timeline_frames
from ..game.svg_timeline import SvgTimelineFrame
from ._svg_timeline_encoder import encode_svg_timeline_sequence
from .base import OutputProvider

if TYPE_CHECKING:
    from ..game.animator import Animator


class SvgOutputProvider(OutputProvider[SvgTimelineFrame]):
    """Output provider for animated timeline SVG format."""

    def frame_stream(
        self, animator: "Animator", max_frames: int | None
    ) -> Iterator[SvgTimelineFrame]:
        return generate_svg_timeline_frames(animator, max_frames)

    def encode(self, frames: Iterator[SvgTimelineFrame], frame_duration: int) -> bytes:
        frame_list = list(frames)
        if not frame_list:
            return b""

        for index, frame in enumerate(frame_list):
            if isinstance(frame, SvgTimelineFrame):
                continue
            raise TypeError(
                "SVG output only supports timeline frames "
                f"(got {type(frame).__name__} at index {index})"
            )

        return encode_svg_timeline_sequence(frame_list, max(1, frame_duration))
