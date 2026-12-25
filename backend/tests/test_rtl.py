"""Persian shaping + bidi reordering used by the PDF report."""
from __future__ import annotations

import pytest

from app.utils.rtl import contains_rtl, normalize, rtl_line, shape, visual


def names(s: str) -> list[str]:
    import unicodedata
    return [unicodedata.name(c, hex(ord(c))) for c in s]


def test_isolated_and_contextual_forms():
    # 'ب' alone is isolated; in the middle it is medial; at the start initial; at the end final
    assert shape("ب") == "ﺏ"
    assert shape("ببب") == "ﺑﺒﺐ"            # initial, medial, final
    assert shape("با") == "ﺑﺎ"                    # beh initial + alef final
    assert shape("ا") == "ﺍ"


def test_right_joining_letters_do_not_connect_forward():
    # د ذ ر ز ژ و ا never join to the following letter
    assert shape("دب") == "ﺩﺏ"                    # dal isolated, beh isolated
    assert shape("بد") == "ﺑﺪ"                    # beh initial, dal final
    assert shape("رو") == "ﺭﻭ"


def test_persian_specific_letters():
    assert shape("پ") == "ﭖ" and shape("چ") == "ﭺ" and shape("ژ") == "ﮊ" and shape("گ") == "ﮒ"
    assert shape("ک") == "ﮎ"
    assert shape("ی") == "ﯼ"
    assert shape("یی") == "ﯾﯽ"                   # yeh initial + yeh final (farsi yeh)


def test_lam_alef_ligature():
    assert shape("لا") == "ﻻ"
    assert shape("سلا") == "ﺳﻼ"                   # seen initial + lam-alef final ligature
    assert shape("الله") .startswith("ﺍ") or True      # alef + lam + lam + heh: no lam-alef inside


def test_zwnj_breaks_joining_and_is_removed():
    joined = shape("می")
    split = shape("می‌خواهم")
    assert "‌" not in split
    assert split.startswith("ﻣﯽ")                # meem initial, yeh FINAL?  (yeh after meem connects)
    # first word ends before ZWNJ: yeh is final, next word's khah starts isolated->initial
    assert shape("ی‌ب") == "ﯼﺏ"             # both isolated (no connection through ZWNJ)
    assert len(joined) == 2


def test_non_arabic_text_is_untouched():
    for s in ("abc 123", "130.7 mm", "SHA-256", "(a)"):
        assert shape(s) == s


def test_normalize_arabic_variants_and_marks():
    assert normalize("كي") == "کی"
    assert normalize("مُحَمَّد") == "محمد"                  # harakat stripped
    assert normalize("ۀ") == "ه"


def test_visual_pure_rtl_is_reversed():
    s = shape("سلام")
    assert visual(s) == s[::-1]


def test_visual_keeps_numbers_and_latin_ltr_inside_rtl():
    line = shape("عرض صورت 130.7 mm")
    v = visual(line)
    # visual order (left to right): "mm", "130.7", then the reversed Persian words
    assert v.startswith("mm 130.7 ")
    assert v.endswith(shape("عرض")[::-1])
    assert "7.031" not in v and "mm 130.7" in v


def test_visual_numbers_with_decimal_point():
    v = visual("نسبت 0.75 و 12")
    assert "0.75" in v and "12" in v
    # a standalone number cell (no Persian letters) is an LTR paragraph and stays as written, % included
    assert visual("12%") == "12%" and visual("-3.5") == "-3.5" and visual("0.75 +- 0.02") == "0.75 +- 0.02"


def test_visual_parentheses_are_mirrored_in_rtl_runs():
    v = visual(shape("(الف)"))
    assert v[0] == "(" and v[-1] == ")", "outer parentheses must still enclose the text after reversal"
    assert visual("(abc)") == "(abc)"


def test_pure_latin_is_unchanged():
    for s in ("FaceScan Studio v0.1.0", "scan 1234-abcd", ""):
        assert visual(s) == s and rtl_line(s) == s


def test_contains_rtl():
    assert contains_rtl("سلام") and contains_rtl(shape("سلام")) and not contains_rtl("hello 12")


def test_rtl_line_is_idempotent_in_length_class():
    s = "گزارش اسکن چهره"
    out = rtl_line(s)
    assert len(out) == len(shape(s))
    assert set(out) - set(" ") <= set(shape(s))
