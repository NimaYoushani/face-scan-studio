"""Persian PDF report (RTL) for one scan, built from the package JSON files + preview PNGs.

Rules this report follows (spec §30, §31):
  * a number is printed with its unit and its uncertainty, or not at all - never a bare number;
  * no millimetre value appears unless the scan has a metric calibration profile; uncalibrated scans show "-"
    and the relative values (ratio to face width) instead;
  * demo (synthetic) data, experimental calibration and interrupted scans are announced in banners on page 1
    and a watermark on every page for demo data;
  * previews are labelled approximate; the report says it is not a medical/diagnostic/identification tool.

Text layout: reportlab only draws glyphs, so every line goes through utils.rtl (shaping + bidi) after wrapping.
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Optional

from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas

from ..utils.rtl import contains_rtl, rtl_line, shape
from ..version import APP_NAME, APP_VERSION

FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
REGULAR, BOLD = "FSans", "FSans-Bold"
PAGE_W, PAGE_H = A4
MARGIN, TOP, BOTTOM = 40.0, 74.0, 52.0
X_RIGHT, X_LEFT = PAGE_W - MARGIN, MARGIN
CONTENT_W = PAGE_W - 2 * MARGIN

INK, MUTED, ACCENT = (0.12, 0.16, 0.20), (0.42, 0.45, 0.50), (0.06, 0.46, 0.43)
BAND_BG, ZEBRA, BORDER = (0.90, 0.92, 0.94), (0.97, 0.975, 0.98), (0.80, 0.82, 0.85)
KIND = {"info": ((0.90, 0.95, 1.0), (0.10, 0.30, 0.55)), "warn": ((1.0, 0.95, 0.80), (0.55, 0.32, 0.02)),
        "danger": ((1.0, 0.90, 0.90), (0.65, 0.10, 0.10))}

FA = {
    "scan_status": {"completed": "کامل شد", "interrupted": "ناتمام (قطع اتصال یا توقف)"},
    "quality_status": {"acceptable": "قابل‌قبول", "limited": "محدود", "insufficient": "ناکافی"},
    "band": {"ok": "خوب", "limited": "محدود", "poor": "ضعیف", "unknown": "نامشخص"},
    "calibration": {"not_calibrated": "بدون کالیبراسیون متریک", "scale_calibrated": "مقیاس‌دار",
                    "metric_estimated": "متریک تخمینی (آزمایشی، اعتبارسنجی‌نشده)", "validated_metric": "متریک اعتبارسنجی‌شده"},
    "meas_status": {"available": "معتبر", "estimated": "تخمینی", "not_calibrated": "کالیبره نشده",
                    "not_visible": "دیده نمی‌شود", "low_confidence": "اطمینان کم", "not_available": "در دسترس نیست",
                    "failed_validation": "ردشده در اعتبارسنجی"},
    "dim": {"face_detection": "تشخیص چهره", "landmark_visibility": "دیده‌شدن نقاط", "pose_coverage": "پوشش زاویه‌ها",
            "sharpness": "وضوح تصویر", "exposure": "نوردهی", "occlusion": "پوشیدگی", "temporal_stability": "پایداری زمانی",
            "multi_view_consistency": "سازگاری چندنما"},
    "dim_note": {
        "face_detection": "سهم فریم‌هایی که دقیقاً یک چهره در آن‌ها یافت شد",
        "landmark_visibility": "سهم نقاط چهره که داخل کادر دیده شدند",
        "pose_coverage": "سهم مراحل راهنما که کامل شدند (روبه‌رو، چرخش‌ها، بالا/پایین)",
        "sharpness": "وضوح فریم‌های منتخب (لاپلاسین)",
        "exposure": "روشنایی و بریدگی نور در فریم‌های منتخب",
        "occlusion": "نقاط پوشیده؛ اگر مدل گزارش نکند «نامشخص» است",
        "temporal_stability": "تکان کم چهره بین فریم‌های پیاپی",
        "multi_view_consistency": "هم‌خوانی نماها پس از هم‌ترازی (۱ = کامل)"},
    "stage": {"front": "روبه‌رو", "turn_left": "چرخش به چپ", "turn_right": "چرخش به راست", "look_up": "سر بالا",
              "look_down": "سر پایین", "final_check": "بررسی نهایی"},
    "limits": {
        "EXPERIMENTAL": "آزمایشی: مقیاس از میانگین جمعیتی قطر عنبیه (11.7 mm با انحراف 0.5 mm) به دست آمده؛ قطر واقعی عنبیهٔ هر فرد "
                        "متفاوت است و مستقیماً همهٔ مقادیر میلی‌متری را مقیاس می‌دهد.",
        "Not validated": "با اندازهٔ مرجع مستقل اعتبارسنجی نشده است (validation_status = not_validated).",
        "Landmark z": "مقدار z نقاط نسبی است؛ فاصله‌های سه‌بعدی خطای عمق مدل نقطه‌یاب را به ارث می‌برند.",
        "Not a medical": "اندازه‌گیری پزشکی، تشخیصی یا هویت‌سنجی نیست.",
        "No metric": "هیچ کالیبراسیون متریکی انجام نشده؛ مقدار mm گزارش نمی‌شود.",
    },
}


class ReportError(RuntimeError):
    pass


def _register_fonts() -> None:
    for name, file in ((REGULAR, "DejaVuSans.ttf"), (BOLD, "DejaVuSans-Bold.ttf")):
        if name in pdfmetrics.getRegisteredFontNames():
            continue
        path = FONT_DIR / file
        if not path.exists():
            raise ReportError(f"font file missing: {path} (put a Persian-capable TTF there)")
        pdfmetrics.registerFont(TTFont(name, str(path)))


def _sw(text: str, font: str, size: float) -> float:
    return pdfmetrics.stringWidth(shape(text), font, size)


def wrap_text(text: str, font: str, size: float, max_w: float) -> list[str]:
    """Greedy word wrap in LOGICAL order (call rtl_line on each returned line)."""
    out: list[str] = []
    for para in str(text).split("\n"):
        words, line = para.split(" "), ""
        for w in words:
            cand = w if not line else f"{line} {w}"
            if _sw(cand, font, size) <= max_w or not line:
                line = cand
                while _sw(line, font, size) > max_w and len(line) > 1:          # a single over-long token
                    cut = len(line) - 1
                    while cut > 1 and _sw(line[:cut], font, size) > max_w:
                        cut -= 1
                    out.append(line[:cut])
                    line = line[cut:]
            else:
                out.append(line)
                line = w
        out.append(line)
    return out


class _NumberedCanvas(rl_canvas.Canvas):
    """Canvas that knows the total page count so the footer can say 'page X of Y' and stamp the demo watermark."""

    footer_left = ""
    footer_note = ""
    watermark: Optional[str] = None

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._pages: list[dict] = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self._decorate(total)
            super().showPage()
        super().save()

    def _decorate(self, total: int) -> None:
        self.setStrokeColorRGB(*BORDER)
        self.setLineWidth(0.6)
        self.line(X_LEFT, BOTTOM - 8, X_RIGHT, BOTTOM - 8)
        self.setFillColorRGB(*MUTED)
        self.setFont(REGULAR, 7.5)
        self.drawString(X_LEFT, BOTTOM - 20, self.footer_left)
        self.drawRightString(X_RIGHT, BOTTOM - 20, rtl_line(f"صفحه {self._pageNumber} از {total}"))
        self.drawCentredString(PAGE_W / 2, BOTTOM - 32, rtl_line(self.footer_note))
        if self.watermark:
            self.saveState()
            self.setFillColorRGB(0.75, 0.15, 0.15)
            self.setFillAlpha(0.10)
            self.setFont(BOLD, 58)
            self.translate(PAGE_W / 2, PAGE_H / 2)
            self.rotate(35)
            self.drawCentredString(0, 0, self.watermark)
            self.restoreState()


class _Doc:
    def __init__(self, *, title: str, header_id: str, meta: dict, footer_left: str, footer_note: str, watermark: Optional[str]):
        _register_fonts()
        self.buf = io.BytesIO()
        self.c = _NumberedCanvas(self.buf, pagesize=A4, invariant=1, pageCompression=1)
        self.c.footer_left, self.c.footer_note, self.c.watermark = footer_left, footer_note, watermark
        self.c.setTitle(meta.get("title", title))
        self.c.setAuthor(APP_NAME)
        self.c.setCreator(f"{APP_NAME} {APP_VERSION}")
        self.c.setSubject(meta.get("subject", ""))
        self.c.setKeywords(meta.get("keywords", ""))
        self.title, self.header_id = title, header_id
        self.y = 0.0
        self._first = True
        self.new_page()

    # ------------------------------------------------------------------------------------------- page
    def new_page(self) -> None:
        if not self._first:
            self.c.showPage()
        self._first = False
        c = self.c
        c.setFillColorRGB(*ACCENT)
        c.rect(X_LEFT, PAGE_H - 54, CONTENT_W, 3, stroke=0, fill=1)
        c.setFillColorRGB(*INK)
        c.setFont(BOLD, 15)
        c.drawRightString(X_RIGHT, PAGE_H - 44, rtl_line(self.title))
        c.setFont(BOLD, 10)
        c.setFillColorRGB(*ACCENT)
        c.drawString(X_LEFT, PAGE_H - 44, APP_NAME)
        c.setFont(REGULAR, 7.5)
        c.setFillColorRGB(*MUTED)
        c.drawString(X_LEFT, PAGE_H - 66, self.header_id)
        self.y = PAGE_H - TOP - 10

    def ensure(self, h: float) -> None:
        if self.y - h < BOTTOM:
            self.new_page()

    def space(self, h: float) -> None:
        self.y -= h

    # ------------------------------------------------------------------------------------------- text
    def _draw(self, text: str, x: float, y: float, font: str, size: float, color, align: str) -> None:
        s = rtl_line(text)
        w = pdfmetrics.stringWidth(s, font, size)
        self.c.setFillColorRGB(*color)
        self.c.setFont(font, size)
        self.c.drawString(x if align == "left" else x - w if align == "right" else x - w / 2, y, s)

    def paragraph(self, text: str, *, size: float = 9.5, font: str = REGULAR, color=INK, indent: float = 0.0,
                  bullet: bool = False, leading: float = 1.55, width: Optional[float] = None) -> None:
        width = (width or CONTENT_W) - indent - (12 if bullet else 0)
        rtl = contains_rtl(text)
        lines = wrap_text(text, font, size, width)
        lh = size * leading
        for i, ln in enumerate(lines):
            self.ensure(lh)
            self.y -= lh
            if rtl:
                if bullet and i == 0:
                    self._draw("•", X_RIGHT - indent, self.y, font, size, ACCENT, "right")
                self._draw(ln, X_RIGHT - indent - (12 if bullet else 0), self.y, font, size, color, "right")
            else:
                if bullet and i == 0:
                    self._draw("•", X_LEFT + indent, self.y, font, size, ACCENT, "left")
                self._draw(ln, X_LEFT + indent + (12 if bullet else 0), self.y, font, size, color, "left")

    def heading(self, text: str) -> None:
        self.ensure(34)
        self.y -= 20
        self._draw(text, X_RIGHT, self.y, BOLD, 12, ACCENT, "right")
        self.c.setStrokeColorRGB(*BORDER)
        self.c.setLineWidth(0.6)
        self.c.line(X_LEFT, self.y - 5, X_RIGHT, self.y - 5)
        self.y -= 10

    def banner(self, text: str, kind: str = "info") -> None:
        bg, fg = KIND[kind]
        size, pad = 9.5, 7.0
        lines = wrap_text(text, BOLD, size, CONTENT_W - 2 * pad)
        h = len(lines) * size * 1.5 + 2 * pad
        self.ensure(h + 6)
        self.c.setFillColorRGB(*bg)
        self.c.setStrokeColorRGB(*fg)
        self.c.setLineWidth(0.8)
        self.c.roundRect(X_LEFT, self.y - h, CONTENT_W, h, 4, stroke=1, fill=1)
        yy = self.y - pad - size * 1.1
        for ln in lines:
            self._draw(ln, X_RIGHT - pad, yy, BOLD, size, fg, "right")
            yy -= size * 1.5
        self.y -= h + 8

    def kv(self, rows: list[tuple[str, str]], *, label_w: Optional[float] = None, size: float = 9.5) -> None:
        widest = max((_sw(k, BOLD, size) for k, _ in rows), default=0.0) + 14
        label_w = min(max(label_w or 0.0, widest), CONTENT_W * 0.55)
        total = sum(max(1, len(wrap_text(v, REGULAR, size, CONTENT_W - label_w - 8))) * size * 1.5 + 4 for _, v in rows)
        if total < 240:
            self.ensure(total)             # a short block stays together with its heading
        for k, v in rows:
            lines = wrap_text(v, REGULAR, size, CONTENT_W - label_w - 8)
            h = max(1, len(lines)) * size * 1.5 + 4
            self.ensure(h)
            top = self.y
            self._draw(k, X_RIGHT, top - size * 1.2, BOLD, size, MUTED, "right")
            yy = top - size * 1.2
            for ln in lines:
                self._draw(ln, X_RIGHT - label_w, yy, REGULAR, size, INK, "right")
                yy -= size * 1.5
            self.y -= h

    # ------------------------------------------------------------------------------------------- table
    def table(self, columns: list[dict], rows: list[list[str]], *, size: float = 8.5, pad: float = 4.0) -> None:
        """columns: [{'title','width','align'}] in READING order (first = rightmost)."""
        widths = [col["width"] for col in columns]
        total = sum(widths)
        scale = CONTENT_W / total if total > CONTENT_W else 1.0
        widths = [w * scale for w in widths]
        rights = []
        x = X_RIGHT
        for w in widths:
            rights.append(x)
            x -= w

        def row_height(cells: list[str], font: str) -> tuple[float, list[list[str]]]:
            wrapped = [wrap_text(txt, font, size, w - 2 * pad) for txt, w in zip(cells, widths)]
            return max(len(wl) for wl in wrapped) * size * 1.4 + 2 * pad, wrapped

        def draw_row(cells: list[str], y_top: float, font: str, fill) -> float:
            h, wrapped = row_height(cells, font)
            if fill is not None:
                self.c.setFillColorRGB(*fill)
                self.c.rect(X_LEFT, y_top - h, CONTENT_W, h, stroke=0, fill=1)
            self.c.setStrokeColorRGB(*BORDER)
            self.c.setLineWidth(0.4)
            self.c.line(X_LEFT, y_top - h, X_RIGHT, y_top - h)
            for col, r, w, lines in zip(columns, rights, widths, wrapped):
                yy = y_top - pad - size * 1.05
                for ln in lines:
                    al = col.get("align", "right")
                    anchor = r - pad if al == "right" else r - w + pad if al == "left" else r - w / 2
                    self._draw(ln, anchor, yy, font, size, INK, al)
                    yy -= size * 1.4
            return h

        header_cells = [col["title"] for col in columns]
        hh, _ = row_height(header_cells, BOLD)
        self.ensure(hh + 30)
        self.y -= draw_row(header_cells, self.y, BOLD, BAND_BG)
        for i, cells in enumerate(rows):
            h, _ = row_height(cells, REGULAR)
            if self.y - h < BOTTOM:
                self.new_page()
                self.y -= draw_row(header_cells, self.y, BOLD, BAND_BG)
            self.y -= draw_row(cells, self.y, REGULAR, ZEBRA if i % 2 else None)
        self.y -= 6

    # ------------------------------------------------------------------------------------------- images
    def image_row(self, items: list[tuple[Optional[bytes], str]], *, height: float = 190.0) -> None:
        items = [it for it in items if it[0]]
        if not items:
            return
        n = len(items)
        gap = 10.0
        cell_w = (CONTENT_W - gap * (n - 1)) / n
        img_h = height
        self.ensure(img_h + 28)
        top = self.y
        for i, (blob, caption) in enumerate(items):                    # right to left
            right = X_RIGHT - i * (cell_w + gap)
            img = ImageReader(io.BytesIO(blob))
            iw, ih = img.getSize()
            w = min(cell_w, img_h * iw / ih)
            h = w * ih / iw
            x = right - cell_w + (cell_w - w) / 2
            self.c.drawImage(img, x, top - h, width=w, height=h, mask=None)
            self.c.setStrokeColorRGB(*BORDER)
            self.c.rect(x, top - h, w, h, stroke=1, fill=0)
            self._draw(caption, right - cell_w / 2, top - h - 11, REGULAR, 8, MUTED, "center")
        self.y = top - img_h - 24

    def finish(self) -> bytes:
        self.c.showPage()                  # commit the page being drawn, otherwise its content would be lost
        self.c.save()
        return self.buf.getvalue()


# ============================================================================================ content
def _num(v: Optional[float], nd: int = 1) -> str:
    return "-" if v is None else f"{v:.{nd}f}"


def _limit_fa(text: str) -> str:
    for prefix, fa in FA["limits"].items():
        if text.startswith(prefix):
            return fa
    return text


def build_report_pdf(*, scan: dict, measurements: dict, quality: dict, calibration: dict,
                     previews: Optional[dict[str, bytes]] = None) -> bytes:
    """Return the PDF bytes. All inputs are the already-written package documents (as parsed JSON)."""
    previews = previews or {}
    synthetic = bool(scan["engine"]["synthetic"])
    cal_status = calibration["profile"]["status"]
    experimental = bool(calibration["profile"]["experimental"])
    metric = cal_status != "not_calibrated"
    interrupted = scan["status"] == "interrupted"
    sid = scan["scan_id"]
    meta = {"title": f"FaceScan Studio report {sid}",
            "subject": f"scan_id={sid}; calibration_status={cal_status}; synthetic={str(synthetic).lower()}; "
                       f"quality_status={quality['status']}",
            "keywords": f"facescan,scan_id:{sid},calibration:{cal_status}"}
    doc = _Doc(title="گزارش اسکن چهره", header_id=f"scan_id {sid}", meta=meta,
               footer_left=f"{APP_NAME} v{APP_VERSION} | scan {sid[:8]}",
               footer_note="مدل تقریبی مبتنی بر نقاط چهره است؛ ابزار پزشکی، تشخیصی یا هویت‌سنجی نیست.",
               watermark="DEMO / SYNTHETIC" if synthetic else None)

    if synthetic:
        doc.banner("داده تصنیعی (دمو): این گزارش از یک چهرهٔ مصنوعی ساخته شده و به هیچ فرد واقعی مربوط نیست.", "danger")
    if not metric:
        doc.banner("کالیبراسیون متریک انجام نشده است. فقط نسبت‌ها و اندازه‌های نسبی (عرض صورت = 1) گزارش می‌شوند؛ "
                   "هیچ مقدار میلی‌متری در این گزارش وجود ندارد.", "warn")
    elif experimental or cal_status != "validated_metric":
        doc.banner("کالیبراسیون آزمایشی است (بر پایهٔ میانگین قطر عنبیه) و اعتبارسنجی نشده؛ مقادیر mm تخمینی‌اند "
                   "و همراه با عدم‌قطعیت گزارش می‌شوند، نه به‌عنوان اندازهٔ دقیق.", "warn")
    if interrupted:
        doc.banner("اسکن ناتمام ماند (قطع اتصال یا توقف دستی)؛ مدل فقط از داده‌های معتبر دریافت‌شده ساخته شد.", "warn")

    # ------------------------------------------------------------------ summary
    doc.heading("خلاصه")
    stages_done = [s["key"] for s in scan["guided_scan"]["stages"] if s["status"] == "done"]
    engine = scan["engine"]
    doc.kv([
        ("شناسهٔ اسکن", sid),
        ("تاریخ ایجاد (UTC)", scan["created_at"]),
        ("وضعیت اسکن", FA["scan_status"].get(scan["status"], scan["status"])),
        ("وضعیت کیفیت", FA["quality_status"].get(quality["status"], quality["status"])),
        ("وضعیت کالیبراسیون", FA["calibration"].get(cal_status, cal_status)),
        ("مرحله‌های انجام‌شده", "، ".join(FA["stage"].get(k, k) for k in stages_done) or "-"),
        ("نماهای استفاده‌شده در مدل", str(engine["fusion"]["views"])),
        ("موتور تشخیص نقاط", f"{engine['model']['name']} ({engine['provider']})"),
    ])

    # ------------------------------------------------------------------ previews
    doc.heading("پیش‌نمایش مدل (تقریبی، از روی هندسه؛ عکس نیست)")
    doc.image_row([(previews.get("front.png"), "روبه‌رو"), (previews.get("left.png"), "سمت چپ چهره"),
                   (previews.get("right.png"), "سمت راست چهره")])

    # ------------------------------------------------------------------ distances
    by_kind = {"metric_distance": [], "ratio": [], "symmetry": []}
    for m in measurements["measurements"]:
        by_kind[m["kind"]].append(m)
    doc.heading("اندازه‌های فاصله‌ای")
    cols = [{"title": "اندازه", "width": 150, "align": "right"}, {"title": "مقدار (mm)", "width": 62, "align": "center"},
            {"title": "عدم‌قطعیت (۱σ)", "width": 70, "align": "center"},
            {"title": "نسبت به عرض صورت", "width": 90, "align": "center"},
            {"title": "اطمینان", "width": 50, "align": "center"}, {"title": "وضعیت", "width": 93, "align": "right"}]
    rows = []
    for m in by_kind["metric_distance"]:
        rel = m.get("relative") or {}
        ru = (rel.get("uncertainty") or {}).get("value")
        u = (m.get("uncertainty") or {}).get("value")
        rows.append([m["name_fa"], _num(m["value"]) if m["value"] is not None else "-",
                     f"± {_num(u)}" if u is not None else "-",
                     (f"{rel['value']:.3f}" + (f" ± {ru:.3f}" if ru is not None else "")) if rel.get("value") is not None else "-",
                     _num(m["confidence"], 2), FA["meas_status"].get(m["status"], m["status"])])
    doc.table(cols, rows)
    doc.paragraph("«نسبت به عرض صورت» بدون نیاز به کالیبراسیون معتبر است. ستون mm فقط با پروفایل کالیبراسیون متریک پر می‌شود؛ "
                  "در غیر این صورت «-» است.", size=8.2, color=MUTED)

    # ------------------------------------------------------------------ ratios
    doc.heading("نسبت‌ها و تناسب‌ها")
    cols = [{"title": "شاخص", "width": 200, "align": "right"}, {"title": "مقدار", "width": 70, "align": "center"},
            {"title": "عدم‌قطعیت (۱σ)", "width": 80, "align": "center"}, {"title": "اطمینان", "width": 55, "align": "center"},
            {"title": "وضعیت", "width": 110, "align": "right"}]
    rows = []
    for m in by_kind["ratio"] + by_kind["symmetry"]:
        u = (m.get("uncertainty") or {}).get("value")
        rows.append([m["name_fa"], "-" if m["value"] is None else f"{m['value']:.3f}",
                     f"± {u:.3f}" if u is not None else "-", _num(m["confidence"], 2),
                     FA["meas_status"].get(m["status"], m["status"])])
    doc.table(cols, rows)

    # ------------------------------------------------------------------ quality
    doc.heading("کیفیت اسکن (شاخص‌های مستقل؛ بدون امتیاز کلی)")
    cols = [{"title": "شاخص", "width": 110, "align": "right"}, {"title": "مقدار", "width": 55, "align": "center"},
            {"title": "وضعیت", "width": 60, "align": "right"}, {"title": "توضیح", "width": 290, "align": "right"}]
    rows = []
    for key, d in quality["dimensions"].items():
        rows.append([FA["dim"].get(key, key), "-" if d["value"] is None else f"{d['value']:.2f}",
                     FA["band"].get(d["status"], d["status"]), FA["dim_note"].get(key, "")])
    doc.table(cols, rows)
    c = quality["frame_counts"]
    doc.paragraph(f"فریم‌ها: دریافت‌شده {c.get('frames_received', 0)}، پردازش‌شده {c.get('frames_processed', 0)}، "
                  f"حذف‌شده برای جلوگیری از صف {c.get('frames_dropped', 0)}، ردشدهٔ پروتکل {c.get('frames_rejected_protocol', 0)}.",
                  size=8.5, color=MUTED)

    # ------------------------------------------------------------------ calibration
    doc.heading("کالیبراسیون")
    prof = calibration["profile"]
    method_fa = {"none": "هیچ (none)", "iris_prior": "پیش‌فرض قطر عنبیه (iris_prior)"}
    rows = [("روش", method_fa.get(prof["method"], prof["method"])), ("وضعیت", FA["calibration"].get(prof["status"], prof["status"])),
            ("آزمایشی", "بله" if prof["experimental"] else "خیر"),
            ("اعتبارسنجی", "انجام نشده" if prof["validation_status"] != "validated" else f"گزارش {prof['validation_report_id']}")]
    if prof.get("scale"):
        sc = prof["scale"]
        rows += [("مقیاس", f"1 relative_unit = {sc['mm_per_relative_unit']:.2f} mm"),
                 ("عدم‌قطعیت نسبی مقیاس (۱σ)", f"{sc['relative_uncertainty_1sigma']:.3f}")]
    else:
        rows.append(("مقیاس", "تعریف نشده؛ واحد مدل = عرض صورت"))
    doc.kv(rows, label_w=170)

    # ------------------------------------------------------------------ limitations
    doc.heading("محدودیت‌ها و هشدارها")
    seen = set()
    for lim in quality["limitations"]:
        if lim["message"] not in seen:
            seen.add(lim["message"])
            doc.paragraph(lim["message"], bullet=True, size=9)
    for text in calibration["limitations"]:
        t = _limit_fa(text)
        if t not in seen:
            seen.add(t)
            doc.paragraph(t, bullet=True, size=9)

    # ------------------------------------------------------------------ privacy / provenance
    doc.heading("حریم خصوصی و منشأ داده")
    items = scan["consent"]["items"]
    yes = lambda b: "بله" if b else "خیر"  # noqa: E731
    doc.kv([
        ("فریم‌های خام در بسته", yes(items["store_frames"]["granted"])),
        ("خروجی آموزشی/پژوهشی", yes(items["training_export"]["granted"])),
        ("همگام‌سازی ابری", "غیرفعال (MVP محلی)"),
        ("نسخهٔ برنامه", f"{scan['app']['name']} {scan['app']['version']} (package {scan['app']['package_version']})"),
        ("نسخهٔ تعریف اندازه‌ها", engine["measurement_definition_version"]),
        ("نسخهٔ نگاشت نقاط", engine["mapping_version"]),
    ], label_w=170)
    doc.paragraph("صحت هر فایل با SHA-256 در manifest.json ثبت شده و با ابزار validateScanPackage قابل بررسی است. "
                  "هندسهٔ چهره حتی بدون نام قابل شناسایی دوباره است؛ با این بسته مثل داده شخصی رفتار کنید.", size=8.5, color=MUTED)
    return doc.finish()
