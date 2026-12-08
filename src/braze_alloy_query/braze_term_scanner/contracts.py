"""Explicit data contracts for vacuum brazing query text scanning and span alignment."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class NoiseCategory(str, Enum):
    ZERO_WIDTH_STRIPPED = "ZERO_WIDTH_STRIPPED"
    FULLWIDTH_NORMALIZED = "FULLWIDTH_NORMALIZED"
    EMOJI_TAG_ISOLATED = "EMOJI_TAG_ISOLATED"
    COMBINING_CLUSTER = "COMBINING_CLUSTER"
    EMPTY_INPUT = "EMPTY_INPUT"


@dataclass(frozen=True)
class ScannerConfig:
    strip_zero_width: bool = True
    apply_nfkc: bool = True
    lowercase_latin: bool = False
    preserve_emoji_tokens: bool = True

    def validate(self) -> None:
        if not isinstance(self.strip_zero_width, bool):
            raise ValueError("strip_zero_width must be a boolean")
        if not isinstance(self.apply_nfkc, bool):
            raise ValueError("apply_nfkc must be a boolean")


@dataclass(frozen=True)
class SpanToken:
    token_id: int
    norm_text: str
    raw_slice: str
    token_kind: str
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    norm_start: int
    norm_end: int

    def verify_alignment(self, raw_query: str) -> bool:
        if self.char_start < 0 or self.char_end > len(raw_query) or self.char_start > self.char_end:
            return False
        if raw_query[self.char_start : self.char_end] != self.raw_slice:
            return False
        raw_bytes = raw_query.encode("utf-8")
        if self.byte_start < 0 or self.byte_end > len(raw_bytes) or self.byte_start > self.byte_end:
            return False
        return raw_bytes[self.byte_start : self.byte_end].decode("utf-8") == self.raw_slice

    def to_dict(self) -> dict[str, object]:
        return {
            "token_id": self.token_id,
            "norm_text": self.norm_text,
            "raw_slice": self.raw_slice,
            "token_kind": self.token_kind,
            "char_span": [self.char_start, self.char_end],
            "byte_span": [self.byte_start, self.byte_end],
            "norm_span": [self.norm_start, self.norm_end],
        }


@dataclass(frozen=True)
class ScanResult:
    raw_query: str
    normalized_text: str
    raw_char_len: int
    raw_byte_len: int
    tokens: tuple[SpanToken, ...]
    noise_flags: tuple[NoiseCategory, ...] = field(default_factory=tuple)
    stripped_zero_width_count: int = 0
    fullwidth_converted_count: int = 0

    def query_terms(self) -> list[str]:
        return [tok.norm_text for tok in self.tokens if tok.token_kind not in {"PUNCT", "EMOJI"}]

    def to_dict(self) -> dict[str, object]:
        return {
            "raw_query": self.raw_query,
            "normalized_text": self.normalized_text,
            "raw_char_len": self.raw_char_len,
            "raw_byte_len": self.raw_byte_len,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "noise_flags": [flag.value for flag in self.noise_flags],
            "stripped_zero_width_count": self.stripped_zero_width_count,
            "fullwidth_converted_count": self.fullwidth_converted_count,
        }
