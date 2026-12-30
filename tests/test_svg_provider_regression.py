"""Regression tests for SVG provider internals and structural output behavior."""

from dataclasses import replace
import xml.etree.ElementTree as ET

from gh_space_shooter.game.svg_timeline import (
    BulletFrameState,
    SvgTimelineFrame,
)
from gh_space_shooter.game import ColumnStrategy
from gh_space_shooter.game.animator import Animator
from gh_space_shooter.output import SvgOutputProvider
from gh_space_shooter.animation_pipeline import encode_animation
from gh_space_shooter.output._svg_entity_minifier import _tl_entity_minify


def _assert_valid_svg_xml(markup: str | bytes) -> ET.Element:
    text = markup.decode("utf-8") if isinstance(markup, bytes) else markup
    root = ET.fromstring(text)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    return root


def _xml_semantic_signature(markup: str) -> tuple[str, tuple[tuple[str, str], ...], tuple[object, ...]]:
    root = ET.fromstring(markup)

    def walk(node: ET.Element) -> tuple[str, tuple[tuple[str, str], ...], tuple[object, ...]]:
        children = tuple(walk(child) for child in list(node))
        return (node.tag, tuple(sorted(node.attrib.items())), children)

    return walk(root)


def test_entity_minifier_only_applies_when_savings_positive() -> None:
    svg_with_short_values = (
        '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg">'
        '<g x="0"/><g x="0"/></svg>'
    )
    unchanged = _tl_entity_minify(svg_with_short_values)

    assert unchanged == svg_with_short_values
    _assert_valid_svg_xml(unchanged)
    assert _xml_semantic_signature(unchanged) == _xml_semantic_signature(svg_with_short_values)

    long_values = ";".join(str(index) for index in range(1, 61))
    svg_with_repeated_long_values = (
        '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg">'
        f'<g values="{long_values}"/><g values="{long_values}"/><g values="{long_values}"/></svg>'
    )
    minimized = _tl_entity_minify(svg_with_repeated_long_values)

    assert "<!DOCTYPE svg [" in minimized
    assert "&" in minimized and ";" in minimized
    assert len(minimized) < len(svg_with_repeated_long_values)
    assert minimized != svg_with_repeated_long_values
    _assert_valid_svg_xml(minimized)
    assert _xml_semantic_signature(minimized) == _xml_semantic_signature(
        svg_with_repeated_long_values
    )


def test_entity_minifier_expands_named_entities_and_drops_unused_ones() -> None:
    shape = "h11v1h1v11h-1v1h-11v-1h-1v-11h1z"
    markup = (
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<path d="M1 0&z;"/><path d="M9 0&z;"/><path d="M1 0&z;"/><path d="M1 0&z;"/></svg>'
    )
    expanded = markup.replace("&z;", shape)

    minimized = _tl_entity_minify(markup, {"z": shape, "unused": "value"})

    assert "unused" not in minimized
    assert len(minimized) < len(expanded)
    assert _xml_semantic_signature(minimized) == _xml_semantic_signature(expanded)


def test_timeline_svg_linear_bullet_track_compresses_size() -> None:
    provider = SvgOutputProvider()
    frames: list[SvgTimelineFrame] = []

    for index in range(1000):
        time_ms = index * 25
        bullets: tuple[BulletFrameState, ...] = ()
        phase = index % 80
        if phase < 60:
            sequence = index // 80
            bullets = (
                BulletFrameState(
                    id=sequence,
                    x=10 + (sequence % 5),
                    y=9.0 - phase * 0.2,
                ),
            )

        frames.append(
            SvgTimelineFrame(
                width=100,
                height=100,
                time_ms=time_ms,
                watermark=False,
                ship_x=0.0,
                stars=(),
                enemies=(),
                bullets=bullets,
                explosions=(),
            )
        )

    optimized = provider.encode(iter(frames), frame_duration=25)
    without_bullets = provider.encode(
        iter([replace(frame, bullets=()) for frame in frames]), frame_duration=25
    )

    # 13 straight flights of 60 frames each: a few dozen bytes per shot.
    shots = 13
    fixed_markup = 1200
    assert len(optimized) - len(without_bullets) < fixed_markup + shots * 40


def test_svg_provider_uses_timeline_frames_in_shared_pipeline(empty_contribution_data) -> None:
    encoded = encode_animation(
        data=empty_contribution_data,
        strategy=ColumnStrategy(),
        output_path="output.svg",
        fps=20,
        watermark=False,
        max_frames=2,
    )

    root = _assert_valid_svg_xml(encoded)
    assert root.attrib["width"]


def test_svg_frame_stream_yields_timeline_snapshots(empty_contribution_data) -> None:
    animator = Animator(empty_contribution_data, ColumnStrategy(), fps=20)
    frames = list(SvgOutputProvider().frame_stream(animator, max_frames=2))

    assert len(frames) == 2
    assert isinstance(frames[0], SvgTimelineFrame)
    assert len(frames[0].star_templates) == len(frames[0].stars)
    assert frames[1].star_templates == ()
    assert not hasattr(frames[0].stars[0], "brightness")
