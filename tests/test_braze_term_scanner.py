"""Unit tests for braze_term_scanner subpackage."""

from __future__ import annotations

import unittest

from braze_alloy_query.braze_term_scanner import (
    BrazeTermScannerService,
    NoiseCategory,
    ScannerConfig,
)


class TestBrazeTermScanner(unittest.TestCase):
    def setUp(self) -> None:
        self.scanner = BrazeTermScannerService()

    def test_mixed_emoji_fullwidth_span_alignment(self) -> None:
        raw = "🔥\u200bＢＡｇ－８　银铜共晶72 1434℉"
        result = self.scanner.scan(raw)

        self.assertGreaterEqual(result.stripped_zero_width_count, 1)
        self.assertGreaterEqual(result.fullwidth_converted_count, 5)
        self.assertIn(NoiseCategory.ZERO_WIDTH_STRIPPED, result.noise_flags)
        self.assertIn(NoiseCategory.FULLWIDTH_NORMALIZED, result.noise_flags)
        self.assertIn(NoiseCategory.EMOJI_TAG_ISOLATED, result.noise_flags)

        for tok in result.tokens:
            self.assertTrue(tok.verify_alignment(raw), f"Misaligned token: {tok}")

        alloy_tokens = [t for t in result.tokens if t.norm_text == "BAg-8"]
        self.assertEqual(len(alloy_tokens), 1)
        self.assertEqual(raw[alloy_tokens[0].char_start : alloy_tokens[0].char_end], alloy_tokens[0].raw_slice)

    def test_combining_diacritics_and_utf8_bytes(self) -> None:
        raw = "Cafe\u0301\u200d银铜磷15(HL204)"
        result = self.scanner.scan(raw)
        self.assertIn(NoiseCategory.COMBINING_CLUSTER, result.noise_flags)
        self.assertEqual(result.raw_byte_len, len(raw.encode("utf-8")))
        for tok in result.tokens:
            self.assertTrue(tok.verify_alignment(raw))

    def test_empty_input_handling(self) -> None:
        result = self.scanner.scan("")
        self.assertEqual(result.normalized_text, "")
        self.assertEqual(result.tokens, ())
        self.assertEqual(result.noise_flags, (NoiseCategory.EMPTY_INPUT,))

    def test_degree_symbols_and_temperature_classification(self) -> None:
        raw = "643-802℃ 1434℉"
        result = self.scanner.scan(raw)
        temps = [t for t in result.tokens if t.token_kind == "TEMPERATURE"]
        self.assertEqual([t.norm_text for t in temps], ["802°C", "1434°F"])
        for tok in result.tokens:
            self.assertTrue(tok.verify_alignment(raw))

    def test_bom_and_soft_hyphen_stripping(self) -> None:
        raw = "\ufeffAg15\u00adCu80P5"
        result = self.scanner.scan(raw)
        self.assertEqual(result.stripped_zero_width_count, 2)
        self.assertIn("Ag15Cu80P5", result.normalized_text)
        for tok in result.tokens:
            self.assertTrue(tok.verify_alignment(raw))

    def test_hide_emoji_option_and_validation(self) -> None:
        cfg = ScannerConfig(preserve_emoji_tokens=False, lowercase_latin=True)
        scanner = BrazeTermScannerService(cfg)
        raw = "🧪BAg-8"
        result = scanner.scan(raw)
        self.assertTrue(all(t.token_kind != "EMOJI" for t in result.tokens))
        self.assertIn("bag-8", result.normalized_text)
        with self.assertRaises(TypeError):
            scanner.scan(12345)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
