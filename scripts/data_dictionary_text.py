"""Persian chapter text of docs/DATA_DICTIONARY.md, merged from the three part files (keeps every file short enough to review):

    data_dictionary_text_basics.py    header, §1 conventions, §2 coordinates, §3 units, §4 pose, §5 statuses
    data_dictionary_text_quality.py   §6 quality, §7 fusion / measurements / calibration, WARNING_CONDITIONS
    data_dictionary_text_files.py     §8 table legend, per-file intro + validator rules, §9-§11 intros, §12 files, §13 privacy, §14 versions

`@@NAME@@` placeholders are filled by gen_data_dictionary.py from the code, so no number can drift from the implementation.
"""
from __future__ import annotations

from data_dictionary_text_basics import HEADER, S1, S2, S3, S4, S5
from data_dictionary_text_files import (CATALOGUE_INTRO, FILE_INTRO, FILE_RULES, S12, S13, S14, TABLES_INTRO,
                                        THRESHOLDS_INTRO)
from data_dictionary_text_quality import S6, S7, WARNING_CONDITIONS

STATIC = {"S1": S1, "S2": S2, "S3": S3, "S4": S4, "S5": S5, "S6": S6, "S7": S7, "S12": S12, "S13": S13, "S14": S14}

__all__ = ["HEADER", "STATIC", "TABLES_INTRO", "FILE_INTRO", "FILE_RULES", "CATALOGUE_INTRO", "THRESHOLDS_INTRO", "WARNING_CONDITIONS"]
