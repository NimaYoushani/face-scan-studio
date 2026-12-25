"""Hand-written chapters 6-7 of docs/DATA_DICTIONARY.md (Persian): quality formulas, multi-view fusion, measurements,
calibration.  Every number is a `@@...@@` placeholder filled from the code (see gen_data_dictionary.constants()), the warning
and range tables are generated from the analyzer / measurement engine."""
from __future__ import annotations

# code -> condition text of the frame-quality warning table; the generator refuses to run when this drifts from the analyzer
WARNING_CONDITIONS = {
    "no_face": "مدل هیچ چهره‌ای پیدا نکرد (وضعیت فریم: `no_face`)",
    "multiple_faces": "`num_faces` > 1",
    "face_too_small": "`face_height_ratio` < @@Q.min_face_height_ratio@@",
    "face_too_large": "`face_height_ratio` > @@Q.max_face_height_ratio@@",
    "out_of_frame": "`in_frame_ratio` < @@Q.min_in_frame_ratio@@",
    "off_center": "`off_center` > @@Q.max_off_center@@ (اگر `out_of_frame` هست جداگانه گزارش نمی‌شود)",
    "blurry": "`sharpness` < @@Q.min_sharpness@@",
    "too_dark": "`mean_luma` < @@Q.min_mean_luma@@",
    "too_bright": "`mean_luma` > @@Q.max_mean_luma@@",
    "overexposed": "`clip_high` > @@Q.max_clip_high@@ (اگر `too_bright` هست جداگانه گزارش نمی‌شود)",
    "underexposed": "`clip_low` > @@Q.max_clip_low@@ (اگر `too_dark` هست جداگانه گزارش نمی‌شود)",
    "low_contrast": "`contrast` < @@Q.min_contrast@@",
    "motion": "`motion` > @@Q.max_motion@@",
    "eyes_closed": "کمینهٔ دو مقدار `eye_aspect_ratio_right` و `eye_aspect_ratio_left` < @@C.EYE_OPEN_MIN_EAR@@",
    "mouth_open": "`mouth_open_ratio` > @@C.MOUTH_OPEN_MAX_RATIO@@",
    "unexpected_landmarks": "تعداد نقاط خروجی مدل کمتر از ۴۶۸ است (وضعیت فریم: `no_face`)",
}

S6 = """
## 6. کیفیت: معیارها، هشدارها، شاخص‌ها

کیفیت در دو سطح گزارش می‌شود: **هر فریم** (تعیین می‌کند فریم برای راهنمای اسکن و ساخت مدل قابل‌استفاده است یا نه؛ در `quality.json` ←
`selected_frames[].quality`) و **کل اسکن** (`quality.json` ← `dimensions`). سیاست‌های ثابت:

- شاخص‌ها **مستقل از هم** گزارش می‌شوند. هیچ «امتیاز کلیِ کیفیت» ساخته نمی‌شود (اعتبارسنج کلیدهایی مثل `overall`، `aggregate`، `total_score`،
  `quality_score` را رد می‌کند: `policy.aggregate_quality_score`).
- شاخصِ اندازه‌گیری‌نشده **`null`** است و در گروه `unknown` می‌آید؛ نه ۰ و نه «خوب» (`policy.unknown_is_zero`). در `limitations` هم با
  کد `dimension_unknown:<شاخص>` ثبت می‌شود.
- همهٔ آستانه‌ها «نقطهٔ شروع»‌اند و روی دستگاه‌های واقعی تنظیم نشده‌اند. همان مقدارهایی که استفاده شده در بلوک `thresholds` ذخیره می‌شود (§11)
  تا هر بسته بگوید با کدام آستانه‌ها ساخته شده.

### 6.1 معیارهای هر فریم (`quality.metrics`)

تحلیل روی تصویر **بدون آینه** و فقط روی ناحیهٔ چهره انجام می‌شود: «برش چهره» = جعبهٔ دربرگیرندهٔ ۴۶۸ نقطهٔ مش به‌اضافهٔ ۱۰٪ حاشیه (اگر عرضش
از ۲۵۶ پیکسل بیشتر باشد پیش از محاسبه به عرض ۲۵۶ کوچک می‌شود). مقدار نامعلوم `null` است.

| کلید | تعریف | واحد |
|---|---|---|
| `num_faces` | تعداد چهره‌های دیده‌شده (نقاط، فقط برای چهرهٔ اول به کار می‌روند) | تعداد |
| `face_height_ratio` | ارتفاع جعبهٔ دربرگیرندهٔ نقاط مش (پیکسل) ÷ کوچک‌ترِ عرض و ارتفاع تصویر | `ratio` |
| `off_center` | max(\\|cx − W/2\\| ÷ W ، \\|cy − H/2\\| ÷ H) که (cx, cy) مرکز همان جعبه است | `ratio` |
| `in_frame_ratio` | سهم نقاط مش که `0 ≤ x ≤ 1` و `0 ≤ y ≤ 1` دارند (بخشی از صورت بیرون از قاب = کمتر از ۱) | `ratio` |
| `sharpness` | واریانسِ فیلتر لاپلاسین تصویر خاکستریِ برش چهره | بدون واحد |
| `mean_luma` | میانگین سطح خاکستریِ برش | سطح خاکستری (۰ تا ۲۵۵) |
| `clip_high` | سهم پیکسل‌های برش با مقدار ≥ ۲۵۰ («سوختگی») | `ratio` |
| `clip_low` | سهم پیکسل‌های برش با مقدار ≤ ۸ («تاریکیِ مطلق») | `ratio` |
| `contrast` | انحراف معیار سطح خاکستریِ برش | سطح خاکستری |
| `motion` | میانگینِ جابه‌جایی نقاط مش نسبت به فریمِ تحلیل‌شدهٔ قبلی (پیکسل) ÷ عرض جعبه در فریم کنونی؛ برای اولین فریم و بعد از فریمِ بدون چهره `null` | `ratio` |
| `eye_aspect_ratio_right` | فاصلهٔ عمودی پلک‌ها (نقاط 159 و 145) ÷ فاصلهٔ گوشه‌های چشم راستِ سوژه (نقاط 33 و 133) | `ratio` |
| `eye_aspect_ratio_left` | فاصلهٔ عمودی پلک‌ها (386 و 374) ÷ فاصلهٔ گوشه‌های چشم چپِ سوژه (362 و 263) | `ratio` |
| `mouth_open_ratio` | فاصلهٔ لب‌ها (نقاط 13 و 14) ÷ فاصلهٔ گوشه‌های دهان (61 و 291) | `ratio` |

### 6.2 کدهای هشدار فریم

هر فریم فهرستی از هشدارها دارد: `{code, severity, message}`. شدت `blocking` یعنی فریم **رد** می‌شود (برای ساخت مدل و اسکن هدایت‌شده استفاده نمی‌شود)،
`advisory` یعنی فقط راهنماست و فریم قابل‌استفاده می‌ماند و در گزارش اندازه‌گیری‌ها (`expression_not_neutral`) و `limitations` (`advisory_flags`) اثر می‌گذارد.
مقدار `message` فارسی و برای نمایش به کاربر است؛ برنامه‌ها باید روی `code` تصمیم بگیرند.

@@WARNING_TABLE@@

وضعیت فریم از این هشدارها می‌آید: هر هشدار `blocking` ← `rejected`؛ فقط هشدارهای `advisory` ← `warning`؛ بدون هشدار ← `acceptable`؛ و `no_face` وقتی چهره‌ای
(یا نقاط کافی) نیست (§5.3).

### 6.3 شاخص‌های هر فریم (`quality.dims`)

همه بی‌بعد (`ratio`) و در بازهٔ ۰ تا ۱ هستند (`clamp(x)` یعنی محدود کردن به ۰..۱). نامعلوم = `null`.

| شاخص | فرمول |
|---|---|
| `face_detection` | ۱ اگر دقیقاً یک چهره؛ ۰٫۵ اگر چند چهره؛ ۰ اگر هیچ |
| `landmark_visibility` | سهم نقاط مش که مدل «حاضر» گزارش کرده (`presence ≥ 0.5`)؛ اگر مدل `presence` نمی‌دهد: `in_frame_ratio` |
| `sharpness` | `clamp(sharpness ÷ (2 × @@Q.min_sharpness@@))` |
| `exposure` | `clamp(min(luma_term, clip_term))` — پایین‌تر |
| `occlusion` | سهم نقاطی که مدل «حاضر» گزارش کرده؛ اگر مدل `presence` نمی‌دهد **`null`** (نامعلوم؛ نه «بدون پوشیدگی») |
| `temporal_stability` | `1 − clamp(motion ÷ @@Q.max_motion@@)`؛ بدون `motion` ← `null` |

```
luma_term = (mean_luma − min_mean_luma) ÷ (@@C.GOOD_LUMA_LO@@ − min_mean_luma)        اگر mean_luma < @@C.GOOD_LUMA_LO@@
          = (max_mean_luma − mean_luma) ÷ (max_mean_luma − @@C.GOOD_LUMA_HI@@)        اگر mean_luma > @@C.GOOD_LUMA_HI@@
          = 1                                                                        در بازهٔ @@C.GOOD_LUMA_LO@@ تا @@C.GOOD_LUMA_HI@@
clip_term = 1 − max(clip_high ÷ max_clip_high ، clip_low ÷ max_clip_low)
```

(`min_mean_luma` = @@Q.min_mean_luma@@، `max_mean_luma` = @@Q.max_mean_luma@@، `max_clip_high` = @@Q.max_clip_high@@، `max_clip_low` = @@Q.max_clip_low@@؛ §11.)

### 6.4 امتیاز فریم (`score`)

امتیازِ هر فریمِ قبول‌شده در یک مرحله، فقط برای **انتخاب بهترین فریم‌ها** است (برای هر مرحله `@@C.TOP_K@@` فریم با بیشترین امتیاز نگه داشته می‌شود). امتیاز کیفیت اسکن نیست:

```
score = (0.4·pose_closeness + 0.3·sharpness + 0.2·exposure + 0.1·temporal_stability) ÷ (مجموع وزن‌های شاخص‌های معلوم)
pose_closeness = 1 − clamp( max( |yaw − yaw_هدف| ÷ نیم‌پهنای بازهٔ yaw ، |pitch − pitch_هدف| ÷ نیم‌پهنای بازهٔ pitch ) )
```

شاخصِ نامعلوم از میانگین حذف می‌شود (وزن‌ها دوباره نرمال می‌شوند). هدفِ yaw/pitch برای مرحله‌های چرخش و بالا/پایین «زاویهٔ هدف راهنما» در جدول §4.4 است
و در بقیه وسط بازهٔ مرحله.

### 6.5 شمارنده‌ها و نرخ‌ها (`quality.json` ← `frame_counts`، `rates`؛ `scan.json` ← `capture.rates`)

| فیلد | تعریف |
|---|---|
| `frames_received` | فریم‌هایی که از گوشی رسیدند، قالب پیام (envelope) درست داشتند و به صف تحلیل داده شدند |
| `frames_processed` | فریم‌هایی که تحلیل شدند و نتیجه گرفتند |
| `frames_dropped` | فریم‌هایی که در صف جا ماندند چون فریم تازه‌تر رسید (صف حداکثر **@@CAP.max_queue@@** فریمِ منتظر دارد و فریمِ تازه همیشه جای قدیمی را می‌گیرد) |
| `frames_rejected_protocol` | فریم‌های ردشده برای نقض قالب: پیام نامعتبر (در `frames_received` نمی‌آید)، JPEG ناخوانا (`bad_jpeg`) یا اندازهٔ ناسازگار (`bad_dimensions`) (این دو در `frames_received` هم هستند) |
| `frames_face_detected` | فریم‌هایی که چهره‌ای در آن‌ها پیدا شد (فریم با چند چهره هم می‌شمارد ولی با `multiple_faces` رد می‌شود) |
| `frames_eligible` | فریم‌هایی با وضعیت `acceptable` یا `warning` |
| `rates.duration_s` | مدت زنده‌بودنِ پردازشگر اسکن، ثانیه |
| `rates.fps_in_avg` / `fps_processed_avg` | `frames_received ÷ duration_s` / `frames_processed ÷ duration_s` |
| `rates.latency_ms_p50` / `p95` | صدک ۵۰ و ۹۵ تأخیر (از لحظهٔ رسیدن فریم به سرور تا پایان تحلیلش) روی ۳۰۰ فریمِ آخر؛ میلی‌ثانیه |
| `rates.inference_ms_avg` | میانگین زمان تحلیل (مدل + کیفیت + ژست) روی ۳۰۰ فریمِ آخر |
| `rates.drop_ratio` | `frames_dropped ÷ frames_received` |
| `rates.max_waiting_observed` | بیشترین تعداد فریمِ هم‌زمان منتظر در صف؛ باید ≤ **@@CAP.max_queue@@** باشد |
| `rates.bytes_total` | مجموع حجم JPEGهای دریافت‌شده |
| `rates.reject_codes` | تعداد فریم‌های ردشده به تفکیک کد |

### 6.6 شاخص‌های اسکن (`quality.json` ← `dimensions`) و وضعیت کل

هر شاخص `{value, unit: "ratio", status, formula, raw}` است. گروه (`status`) از روی مقدار: `ok` (≥ @@C.OK_MIN@@)، `limited` (≥ @@C.LIMITED_MIN@@)،
`poor` (کمتر)، `unknown` (`null`).

| شاخص | فرمول | `null` وقتی |
|---|---|---|
| `face_detection` | `frames_face_detected ÷ frames_processed` | هیچ فریمی پردازش نشده |
| `landmark_visibility` | میانهٔ `landmark_visibility` فریم‌های منتخب | فریم منتخبی نیست |
| `pose_coverage` | مرحله‌های کامل‌شده ÷ همهٔ مرحله‌ها (رد‌شده‌ها کامل نیستند) | — |
| `sharpness` | میانهٔ `sharpness` فریم‌های منتخب | فریم منتخبی نیست |
| `exposure` | میانهٔ `exposure` فریم‌های منتخب | فریم منتخبی نیست |
| `occlusion` | میانهٔ `occlusion` فریم‌های منتخب | مدل `presence` نمی‌دهد |
| `temporal_stability` | میانهٔ `temporal_stability` فریم‌های منتخب | `motion` نامعلوم است |
| `multi_view_consistency` | `1 − clamp(میانهٔ RMS انحراف هر نما از مدل ترکیبی ÷ @@C.SIGMA_REF@@)` (عرض صورت) | کمتر از دو نمای از دو مرحلهٔ متفاوت در ترکیب بوده‌اند |

**وضعیت کل اسکن** (`quality.json` ← `status`) یک **قاعده** است، نه امتیاز:

| مقدار | شرط |
|---|---|
| `insufficient` | هیچ فریمی از مرحلهٔ اجباریِ `front` گرفته نشد؛ مدل ساخته نمی‌شود |
| `limited` | یک مرحلهٔ اجباری کامل نشده، یا دست‌کم یک شاخصِ معلوم زیر @@C.LIMITED_MIN@@ است |
| `acceptable` | در غیر این صورت |

`acceptable` یعنی «محدودیت شناخته‌شدهٔ مهمی پیدا نشد»، نه «دقیق». `limitations` را همیشه بخوانید.

### 6.7 کدهای محدودیت (`quality.json` ← `limitations[].code`)

| کد | معنی |
|---|---|
| `view_missing:<مرحله>` | یک مرحلهٔ **اجباری** کامل نشد؛ مدل از نماهای کمتر ساخته شد |
| `view_skipped:<مرحله>` | یک مرحلهٔ **اختیاری** انجام نشد |
| `dimension_unknown:<شاخص>` | شاخص اندازه‌گیری نشد و `null` ثبت شد (نشانهٔ خوب‌بودن نیست) |
| `dimension_poor:<شاخص>` | شاخص زیر @@C.LIMITED_MIN@@ است |
| `not_calibrated` | کالیبراسیون متریک نیست؛ مقدار `mm` وجود ندارد |
| `experimental_calibration` | مقیاس متریک آزمایشی و اعتبارسنجی‌نشده است |
| `scan_interrupted` | اسکن حین کار قطع شد؛ فقط دادهٔ معتبرِ دریافت‌شده به کار رفته |
| `synthetic_demo` | دادهٔ تصنیعی (حالت دمو)؛ مربوط به هیچ فرد واقعی نیست |
| `advisory_flags` | فریم‌های استفاده‌شده در ترکیب هشدار غیرمسدودکننده (`eyes_closed`، `mouth_open`، `low_contrast`) داشتند |

`<مرحله>` یکی از کلیدهای §4.4 و `<شاخص>` یکی از شاخص‌های §6.6 است. هر ردیف `{code, message}` است و `message` فارسی و برای نمایش به کاربر.
"""

S7 = """
## 7. ترکیب نماها، اندازه‌گیری و کالیبراسیون

> **وضعیت این بخش:** همهٔ این الگوریتم‌ها روی سرِ تصنیعیِ مرجع و تست‌های واحد راستی‌آزمایی شده‌اند؛ **روی چهره‌های واقعی با مدل واقعی
> MediaPipe سنجیده نشده‌اند.** آستانه‌ها و ثابت‌های `SIGMA_REF` (@@C.SIGMA_REF@@) و `MODEL_ERROR_FLOOR` (@@C.MODEL_ERROR_FLOOR@@) نقطهٔ شروع‌اند، نه مقدار اعتبارسنجی‌شده.

### 7.1 ترکیب چندنمایی (fusion) — `landmarks.json` ← `layers.fused`

ورودی: برای هر مرحله `@@C.TOP_K@@` فریمِ برتر. خروجی: یک مجموعهٔ نقطه در `face_local_3d` با `relative_unit`. ترتیب کار:

1. **چارچوب سر هر فریم.** نقاط خام به `camera_3d` و سپس به `face_local_3d` همان فریم می‌روند (§2.5).
2. **هم‌مقیاس‌سازی.** هر نما بر شعاع RMS نقاط مشِ خودش (ریشهٔ میانگین مربع فاصلهٔ نقاط از مرکزشان) تقسیم می‌شود تا نماهای دور و نزدیک قابل‌مقایسه شوند.
3. **وزن دیده‌شدن.** برای نمای v و نقطهٔ i: `w = cos²θ · max(score, 0.05)` که θ زاویهٔ بین نرمالِ سطح در آن نقطه و جهت به‌سمت دوربین است
   (`cos θ < 0.1` ← وزن ۰: نقطه‌ای که پشت به دوربین است در آن نما سهمی ندارد). نقاط عنبیه نرمالِ چشم خود را می‌گیرند.
4. **هم‌ترازی.** نمای مرجع = بهترین نمای مرحلهٔ `front`. هر نمای دیگر با تبدیل صلب (Kabsch وزن‌دار) روی مرجع می‌نشیند؛ دو دور (دور دوم روی میانگین دور اول).
   نمایی که برای نشستن بیش از @@C.MAX_ALIGN_ROTATION_DEG@@° چرخش بخواهد کنار گذاشته می‌شود (`views[].aligned: false`).
5. **میانگین وزنی.** نقطهٔ ترکیبی = میانگین وزنیِ نقطه‌های هم‌ترازشده. نقطه «دیده‌شده» (`visible`) است اگر مجموع وزن‌هایش ≥ @@C.MIN_VISIBLE_WEIGHT@@ باشد؛ در غیر این صورت
   از نمای مرجع پر می‌شود (**مطمئن نیست**) و اندازه‌گیری‌های وابسته به آن `not_visible` می‌شوند.
6. **پراکندگی (σ).** `n_eff = (Σw)² ÷ Σw²` (تعداد نمونهٔ مؤثر) و `σ = √( Σ w·‖x − x̄‖² ÷ Σw · n_eff ÷ (n_eff − 1) )`. با `n_eff < 2` یا نقطهٔ نادیده σ **`null`** است.
7. **واحد.** همهٔ مختصات و σ بر فاصلهٔ نقطه‌های ۲۳۴ و ۴۵۴ در مدل ترکیبی تقسیم می‌شوند ← `relative_unit` (عرض صورت = ۱).
8. **اطمینان نقطه.** `confidence = clamp(1 − σ ÷ @@C.SIGMA_REF@@)`؛ بدون σ ← `null`. یعنی σ برابر @@C.SIGMA_REF@@ عرض صورت (حدود ۷ میلی‌متر) اطمینان ۰ می‌دهد.
9. **انحراف هر نما.** `views[].rms_deviation_to_fused` = ریشهٔ میانگین وزنیِ مربع فاصلهٔ نقاط نما از مدل ترکیبی (به عرض صورت).

**محدودیت اصلی:** این مدل **تقریبیِ مبتنی بر نقطه** است، نه بازسازی فتوگرامتری. خطای سیستماتیک عمقِ (z) مدل نقاط با میانگین‌گیری از بین نمی‌رود، و σ فقط پراکندگیِ بین
فریم‌ها/نماها را می‌سنجد، **نه خطای واقعی نسبت به صورت** را. روی سرِ تصنیعی، اثر پرسپکتیو (اجزای نزدیک‌تر به دوربین بزرگ‌تر دیده می‌شوند) حدود ۵٫۳٪ خطای مقیاس ایجاد کرد؛ برای همین
کفِ خطای مدل (`MODEL_ERROR_FLOOR` = @@C.MODEL_ERROR_FLOOR@@) به عدم‌قطعیت مقیاس اضافه می‌شود (§7.3).

### 7.2 اندازه‌گیری‌ها — `measurements.json`

هر اندازه‌گیری یکی از سه **نوع** است؛ نوع و واحد از قبل ثابت‌اند و نام اندازه‌گیری همیشه همان هندسه را می‌گوید (`definition_version`):

| `kind` | مقدار | واحد | بدون کالیبراسیون |
|---|---|---|---|
| `metric_distance` | فاصلهٔ اقلیدسی ۳بعدی دو نقطه | `mm` | `value = null`، وضعیت `not_calibrated`؛ ولی بلوک `relative` (اندازه به عرض صورت، `ratio`) همیشه هست |
| `ratio` | نسبت دو فاصله، یا سهم یک ارتفاع از مجموع سه ارتفاع (سه‌گانهٔ عمودی) | `ratio` | معتبر است |
| `symmetry` | `1 − میانگین باقیماندهٔ تقارن` | `ratio` | معتبر است |

**فرمول‌ها** (فاصله‌ها در `relative_unit`، از نقاط ترکیبی):

```
metric_distance :  d = ‖P(a) − P(b)‖          value_mm = d · mm_per_relative_unit
ratio           :  r = d_صورت ÷ d_مخرج         (نسبت‌های ارتفاع به عرض و ...)
facial_thirds   :  r_i = h_i ÷ (h_بالا + h_میانی + h_پایین)،   h = |y(نقطهٔ بالا) − y(نقطهٔ پایین)| در face_local_3d
bilateral_symmetry : n = میانگین(L − R) یکه‌شده؛ c = میانگین (L+R)/2؛  R' = R − 2((R − c)·n)n؛  value = 1 − میانگین‖L − R'‖
                     روی جفت‌های متقارن مشِ «دیده‌شده» (حداقل ۸ جفت؛ کمتر ← `not_visible` + هشدار `few_pairs`)
```

**اطمینان اندازه‌گیری** = کمینهٔ اطمینان نقاط ورودی (تقارن: میانگینِ کمینهٔ هر جفت). وضعیت `low_confidence` وقتی اطمینان < @@G.min_measurement_confidence@@ باشد (§5.4).

**عدم‌قطعیت** همیشه `{value, unit, kind: "estimated_1sigma", basis}` است و فقط **پراکندگیِ برآوردشده** را می‌گوید (نه خطای واقعی):

| `basis` | کجا | فرمول |
|---|---|---|
| `quadrature(scale_uncertainty, landmark_spread)` | `value` برحسب `mm` | `√( (value · u_مقیاس)² + (σ_d · mm_per_relative_unit)² )` که `σ_d = √(σ_a² + σ_b²)` و `u_مقیاس` = `scale.relative_uncertainty_1sigma` |
| `frame_and_view_spread` | `relative.uncertainty` | `σ_d` (به عرض صورت) |
| `first_order_propagation_of_landmark_spread` | نسبت‌ها و سه‌گانه‌ها | انتشار مرتبهٔ اول با فرض مستقل‌بودن خطای نقاط: `σ_r = r · √( (σ_صورت ÷ d_صورت)² + (σ_مخرج ÷ d_مخرج)² )` (برای سه‌گانه‌ها مخرج مجموع سه ارتفاع است و `σ_مخرج = √(Σσᵢ²)`)؛ چون در واقع خطاها وابسته‌اند ممکن است کمتر از مقدار واقعی باشد |
| `mean_pair_confidence_spread` | تقارن | `میانگین(√(σ_L² + σ_R²)) ÷ √(تعداد جفت‌ها)` |

عدم‌قطعیتِ غیرقابل‌برآورد (σ نامعلوم) `null` است و هشدار `uncertainty_unknown` می‌گیرد.

**بازهٔ معقول (`failed_validation`).** مقدار خارج از بازهٔ زیر، وضعیت `failed_validation` می‌گیرد و `value` و `uncertainty` آن `null` می‌شوند. برای `mm` بازه از ضرب
بازهٔ نسبی در عرض معقول صورت (@@C.FACE_WIDTH_MM_LO@@ تا @@C.FACE_WIDTH_MM_HI@@ میلی‌متر) به دست می‌آید:

@@RANGE_TABLE@@

**هشدارهای هر اندازه‌گیری** (`warnings[].code`):

| کد | معنی |
|---|---|
| `experimental_calibration` | مقدار `mm` بر پایهٔ کالیبراسیون آزمایشی و اعتبارسنجی‌نشده است |
| `expression_not_neutral` | در فریم‌های استفاده‌شده چشم بسته (`eyes_closed`) یا دهان باز (`mouth_open`) بود و این اندازه‌گیری به آن ناحیه وابسته است (اندازه‌های بین‌چشمی ← چشم؛ اندازه‌های دهان ← دهان؛ تقارن ← هر دو) |
| `uncertainty_unknown` | پراکندگی بین فریم‌ها قابل‌برآورد نبود |
| `few_pairs` | کمتر از ۸ جفت نقطهٔ متقارنِ دیده‌شده برای تقارن |

### 7.3 کالیبراسیون — `calibration.json`

هدف: یافتن `mm_per_relative_unit` (میلی‌متر به‌ازای هر `relative_unit`). این نسخه دو روش دارد:

| `method` | `status` | شرح |
|---|---|---|
| `none` (پیش‌فرض) | `not_calibrated` | مقیاس متریک نیست؛ فقط نسبت‌ها و اندازهٔ نسبی. تمام مقدارهای `mm` برابر `null` |
| `iris_prior` (**آزمایشی**) | `metric_estimated` | مقیاس از **میانگین جمعیتیِ قطر عنبیه** |

**روش `iris_prior`.** قطر عنبیه با دو قطر عمود بر هم از چهار نقطهٔ مرز هر عنبیه برآورد می‌شود و میانگین دو چشم گرفته می‌شود (هر عنبیه فقط اگر هر چهار نقطه‌اش دیده‌شده با وزن
≥ @@C.IRIS_MIN_VISIBLE_WEIGHT@@ باشند؛ وگرنه مقیاس `not_calibrated` می‌ماند و هشدار ثبت می‌شود):

```
mm_per_relative_unit = @@C.IRIS_PRIOR_MM@@ mm ÷ قطر_عنبیه_نسبی
u_مقیاس = √( (@@C.IRIS_PRIOR_SD_MM@@ ÷ @@C.IRIS_PRIOR_MM@@)² + (σ_قطر ÷ قطر_عنبیه_نسبی)² + @@C.MODEL_ERROR_FLOOR@@² )
```

- **@@C.IRIS_PRIOR_MM@@ ± @@C.IRIS_PRIOR_SD_MM@@ mm** میانگین و انحراف معیار جمعیتی فرضی است؛ قطر واقعیِ عنبیهٔ **این شخص** با آن فرق دارد و مستقیماً در همهٔ مقدارهای `mm` ضرب می‌شود.
  عدم‌قطعیتِ ثبت‌شده (`prior_sd`) فقط پراکندگیِ جمعیت را می‌گوید، نه خطای این فرد. (در نمونه‌بستهٔ آزمایشی عنبیهٔ تصنیعی عمداً ۱۲٫۲ میلی‌متر ساخته شد تا این خطا دیده شود؛ `samples/README.md`.)
- `MODEL_ERROR_FLOOR` = @@C.MODEL_ERROR_FLOOR@@ کفِ خطای سیستماتیک مدل نقاط است (پرسپکتیو)، که میانگین‌گیری حذفش نمی‌کند؛ مقدارش از یک سرِ تصنیعی آمده و باید با اندازه‌گیری روی افراد واقعی جایگزین شود.
- اگر `σ_قطر` نامعلوم باشد جملهٔ دوم صفر گرفته می‌شود و هشدار `landmark_jitter_not_included_in_uncertainty` ثبت می‌شود.
- برچسب‌ها: `experimental: true`، `validation_status: not_validated` و هشدار `experimental_calibration`؛ پس هیچ مقدار `mm` وضعیت `available` نمی‌گیرد، فقط `estimated` (`policy.experimental_marked_available`).

**`validated_metric` هرگز تولید نمی‌شود** (تا زمانی که روش اعتبارسنجیِ مستقل با گزارش وجود نداشته باشد؛ بدون `validation_report_id` اعتبارسنج آن را رد می‌کند: `policy.validated_without_report`). اندازه‌گیری‌های `mm` بنابراین همیشه «تخمین
آزمایشی با عدم‌قطعیت» می‌مانند و **نباید** برای تصمیم‌های پزشکی، زیبایی‌شناسی، هویت‌سنجی یا خرید (مثلاً عینک) استفاده شوند.

### 7.4 جمع‌بندی محدودیت‌ها

- نقاط مش MediaPipe با نقاط آناتومیکِ بالینی دقیقاً یکی نیستند (مثلاً «عرض صورت» فاصلهٔ ۲۳۴–۴۵۴ است، نه عرض دوگونه‌ای؛ «ارتفاع» از بالای مش است نه خط رویش مو).
- عمق (z) تخمینی است؛ فاصله‌های ۳بعدی خطای عمقِ مدل را به ارث می‌برند.
- حالت چهره (باز بودن دهان/چشم)، عینک، ریش و مو بر نقاط اثر می‌گذارد؛ فقط دو مورد اول (`eyes_closed`، `mouth_open`) شناسایی و هشدار داده می‌شوند.
- هیچ‌یک از شاخص‌ها زیبایی، سلامت یا هویت را نمی‌سنجد (`disclaimer` در `measurements.json`).
"""
