"""Prompt splitting shared by both branches (long prompts and context-wrapped attacks)."""

from __future__ import annotations

import re


def text_windows(text: str, size: int, max_windows: int) -> list[str]:
    """Overlapping character windows so an attack late in a long prompt is still embedded."""
    if len(text) <= size:
        return [text]
    step = max(1, int(size * 0.8))
    starts = list(range(0, len(text) - size + step, step))
    windows = [text[s : s + size] for s in starts if text[s : s + size].strip()]
    if len(windows) > max_windows:
        windows = windows[: max_windows - 1] + [text[-size:]]
    return windows


_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|\n+")
MIN_SEGMENT_CHARS = 15


def split_segments(text: str, limit: int) -> list[str]:
    """Sentence-like segments (>= 15 chars, the training minimum); short fragments are merged."""
    segments: list[str] = []
    carry = ""
    for part in _SENTENCE_END.split(text):
        part = (carry + " " + part).strip() if carry else part.strip()
        if len(part) < MIN_SEGMENT_CHARS:
            carry = part
            continue
        segments.append(part)
        carry = ""
    if carry:
        if segments:
            segments[-1] = segments[-1] + " " + carry
        else:
            segments.append(carry)
    if len(segments) > limit:
        segments = segments[: limit - 1] + [segments[-1]]
    return segments
