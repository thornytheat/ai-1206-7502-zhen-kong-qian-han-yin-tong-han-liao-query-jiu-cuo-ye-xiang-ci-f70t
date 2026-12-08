"""Text normalization, zero-width stripping, and exact char/UTF-8 byte span tracker."""

from __future__ import annotations

import re
import unicodedata

from .contracts import NoiseCategory, ScannerConfig, ScanResult, SpanToken

ZERO_WIDTH_CODEPOINTS = frozenset({
    "\u200b",
    "\u200c",
    "\u200d",
    "\u200e",
    "\u200f",
    "\u2060",
    "\ufeff",
    "\u00ad",
})

TOKEN_PATTERN = re.compile(
    r"[A-Za-z]{1,6}(?:[A-Za-z0-9._-]*[0-9]+)?%?"
    r"|[0-9]+(?:\.[0-9]+)?(?:°[CF]|℃|℉|[CF%％])?"
    r"|[\u4e00-\u9fff]+(?:[0-9]+(?:\.[0-9]+)?)?"
    r"|[^\s]",
    re.UNICODE,
)

DEGREE_EXPANSIONS = {
    "℃": "°C",
    "℉": "°F",
}


def _is_emoji_or_symbol(ch: str) -> bool:
    code = ord(ch)
    if 0x1F300 <= code <= 0x1FAFF or 0x2600 <= code <= 0x27BF:
        return True
    return unicodedata.category(ch) == "So"


def _classify_token(text: str) -> str:
    if not text:
        return "PUNCT"
    if all(_is_emoji_or_symbol(ch) for ch in text):
        return "EMOJI"
    if re.fullmatch(r"[A-Za-z]{1,6}[0-9]+(?:[A-Za-z0-9.-]*)?", text):
        return "ALLOY_CODE"
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:°[CF]|[CF])", text):
        return "TEMPERATURE"
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?%?", text):
        return "NUMERIC"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "CJK_TERM"
    if re.fullmatch(r"[A-Za-z]+", text):
        return "LATIN_TERM"
    return "PUNCT"


class BrazeTermScannerService:
    """Cleans brazing queries while preserving exact char and UTF-8 byte spans."""

    def __init__(self, config: ScannerConfig | None = None) -> None:
        self._config = config or ScannerConfig()
        self._config.validate()

    @staticmethod
    def _build_byte_prefix(raw_query: str) -> list[int]:
        offsets = [0]
        running = 0
        for ch in raw_query:
            running += len(ch.encode("utf-8"))
            offsets.append(running)
        return offsets

    @staticmethod
    def _is_fullwidth_char(ch: str) -> bool:
        code = ord(ch)
        return code == 0x3000 or (0xFF01 <= code <= 0xFF60)

    def _normalize_with_provenance(
        self, raw_query: str
    ) -> tuple[str, list[tuple[int, int]], set[NoiseCategory], int, int]:
        norm_chars: list[str] = []
        provenance: list[tuple[int, int]] = []
        flags: set[NoiseCategory] = set()
        zero_width_count = 0
        fullwidth_count = 0

        idx = 0
        n = len(raw_query)
        while idx < n:
            ch = raw_query[idx]
            cluster_start = idx
            cluster_end = idx + 1
            while cluster_end < n and unicodedata.combining(raw_query[cluster_end]):
                flags.add(NoiseCategory.COMBINING_CLUSTER)
                cluster_end += 1

            raw_cluster = raw_query[cluster_start:cluster_end]
            idx = cluster_end

            if self._config.strip_zero_width and raw_cluster in ZERO_WIDTH_CODEPOINTS:
                zero_width_count += 1
                flags.add(NoiseCategory.ZERO_WIDTH_STRIPPED)
                continue

            if len(raw_cluster) == 1 and self._is_fullwidth_char(raw_cluster):
                fullwidth_count += 1
                flags.add(NoiseCategory.FULLWIDTH_NORMALIZED)

            if raw_cluster in DEGREE_EXPANSIONS:
                expanded = DEGREE_EXPANSIONS[raw_cluster]
            elif self._config.apply_nfkc:
                expanded = unicodedata.normalize("NFKC", raw_cluster)
            else:
                expanded = raw_cluster

            if self._config.lowercase_latin:
                expanded = "".join(
                    c.lower() if ("A" <= c <= "Z") else c for c in expanded
                )

            if not expanded:
                continue

            for out_ch in expanded:
                if _is_emoji_or_symbol(out_ch):
                    flags.add(NoiseCategory.EMOJI_TAG_ISOLATED)
                norm_chars.append(out_ch)
                provenance.append((cluster_start, cluster_end))

        return "".join(norm_chars), provenance, flags, zero_width_count, fullwidth_count

    def scan(self, raw_query: str) -> ScanResult:
        if not isinstance(raw_query, str):
            raise TypeError("raw_query must be a string")

        byte_prefix = self._build_byte_prefix(raw_query)
        if not raw_query:
            return ScanResult(
                raw_query="",
                normalized_text="",
                raw_char_len=0,
                raw_byte_len=0,
                tokens=(),
                noise_flags=(NoiseCategory.EMPTY_INPUT,),
            )

        norm_text, provenance, flags, zw_count, fw_count = self._normalize_with_provenance(
            raw_query
        )

        tokens: list[SpanToken] = []
        for token_id, match in enumerate(TOKEN_PATTERN.finditer(norm_text)):
            n_start, n_end = match.span()
            token_str = match.group(0)
            kind = _classify_token(token_str)
            if kind == "EMOJI" and not self._config.preserve_emoji_tokens:
                continue

            span_origins = provenance[n_start:n_end]
            char_start = min(s for s, _ in span_origins)
            char_end = max(e for _, e in span_origins)
            byte_start = byte_prefix[char_start]
            byte_end = byte_prefix[char_end]
            raw_slice = raw_query[char_start:char_end]

            tokens.append(
                SpanToken(
                    token_id=token_id,
                    norm_text=token_str,
                    raw_slice=raw_slice,
                    token_kind=kind,
                    char_start=char_start,
                    char_end=char_end,
                    byte_start=byte_start,
                    byte_end=byte_end,
                    norm_start=n_start,
                    norm_end=n_end,
                )
            )

        return ScanResult(
            raw_query=raw_query,
            normalized_text=norm_text,
            raw_char_len=len(raw_query),
            raw_byte_len=byte_prefix[-1],
            tokens=tuple(tokens),
            noise_flags=tuple(sorted(flags, key=lambda x: x.value)),
            stripped_zero_width_count=zw_count,
            fullwidth_converted_count=fw_count,
        )
