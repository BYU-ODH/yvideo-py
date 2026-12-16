#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "lingua-language-detector>=2.0,<3",
# ]
# ///
"""Guess the language of legacy subtitle text for the import_legacy_data report.

Reads a JSON object of {subtitle id: text} on stdin and writes JSON to stdout:
{"supported": [ISO codes lingua knows], "detected": {subtitle id: {"iso639_1",
"iso639_3", "confidence"}}}. Texts lingua can't place are left out of "detected".
"""

import json
import sys

from lingua import Language
from lingua import LanguageDetectorBuilder


def codes(language):
    return language.iso_code_639_1.name.lower(), language.iso_code_639_3.name.lower()


def main():
    texts = json.load(sys.stdin)
    # Low-accuracy mode confidently misreads long English text as e.g. Esperanto.
    detector = LanguageDetectorBuilder.from_all_languages().build()
    detected = {}
    for identifier, text in texts.items():
        values = detector.compute_language_confidence_values(text)
        if values and values[0].value > 0:
            iso639_1, iso639_3 = codes(values[0].language)
            detected[identifier] = {
                "iso639_1": iso639_1,
                "iso639_3": iso639_3,
                "confidence": round(values[0].value, 3),
            }
    supported = sorted(
        {code for language in Language.all() for code in codes(language)}
    )
    json.dump({"supported": supported, "detected": detected}, sys.stdout)


if __name__ == "__main__":
    main()
