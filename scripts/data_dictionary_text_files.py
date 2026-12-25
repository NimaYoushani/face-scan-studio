"""Hand-written chapters 8-14 of docs/DATA_DICTIONARY.md (Persian): how to read the tables, what each JSON file is, the
cross-field rules the validator enforces, the catalogue introductions, the non-JSON files, consent/privacy, versioning.
Every `@@...@@` placeholder is filled from the code by gen_data_dictionary.py."""
from __future__ import annotations

TABLES_INTRO = """
## 8. جدول فیلدهای هر فایل JSON

جدول‌ها از **طرح‌های JSON** (`schemas/*.schema.json`) و نمونه‌بسته‌ها ساخته شده‌اند؛ بنابراین هر فیلدِ موجود در بسته یک ردیف دارد. ستون‌ها:

| ستون | معنی |
|---|---|
| فیلد | مسیر نقطه‌دار از ریشهٔ فایل؛ `[]` یعنی «هر عنصر آرایه»، `*` یعنی «هر کلیدِ دیکشنری» |
| نوع | نوع JSON (`string`، `number`، `integer`، `boolean`، `array`، `object`، `null`)؛ `number \\| null` یعنی مقدار می‌تواند نامعلوم (`null`) باشد |
| الزامی | ✓ = طرح می‌گوید حتماً باید باشد؛ خالی = اختیاری؛ — = طرح آن را مقید نکرده |
| قید | محدودیت‌های طرح: `= مقدار ثابت`، `enum`، `≥` / `≤` / `>`، `pattern`، `minItems` / `maxItems` / `minLength` (حداکثر سه مورد نشان داده می‌شود) |
| تعریف | معنی، واحد، دستگاه مختصات و معنی `null` |

نکته‌ها:

- «واحد» و «دستگاه مختصات» هر مقدار در همان ردیف یا در فیلدهای `unit` / `coordinate_space` کنارش آمده است؛ مقدارهایی که واحد ندارند (شمارنده‌ها، شناسه‌ها) بی‌بعدند.
- قاعده‌های **شرطی** («اگر فیلد A چنین بود، B باید چنان باشد») و بررسی‌های **بین فایل‌ها** در جدول نمی‌آیند؛ زیر هر فایل در «قواعد وابسته بین فیلدها» آمده‌اند.
  «طرح JSON» فقط ساختار را می‌سنجد؛ کنترل کامل کار `validateScanPackage` است (§12.8).
- بلوک `thresholds` در `scan.json` و `quality.json` بسیار بلند است و در جدول جدا آمده (§11).
"""

FILE_INTRO = {
    "manifest.json": """فهرست و صحت‌سنجیِ بسته. برای هر فایلِ دیگر اندازه، SHA-256، نوع محتوا و نقش را می‌گوید، نسخهٔ هر طرح را ثبت می‌کند و برای هر فایل اختیاریِ غایب دلیل می‌دهد.
`manifest.json` خودش در `files[]` **نیست** (فایل نمی‌تواند SHA-256 خودش را در خود داشته باشد).""",
    "scan.json": """سندِ اصلی اسکن: برنامه و موتور (`app`، `engine`)، دستگاه و نرخ‌ها (`capture`)، مرحله‌های اسکن هدایت‌شده (`guided_scan`)، فریم‌های منتخب (`selected_frames`)،
خلاصهٔ کیفیت/کالیبراسیون/مش، **رضایت‌ها** (`consent`) و **آستانه‌هایی که اسکن با آن‌ها انجام شد** (`thresholds`). تصویر ندارد. دادهٔ تصنیعی با `engine.synthetic` مشخص است.""",
    "landmarks.json": """همهٔ نقاط، در چهار لایهٔ **جدا و نامخلوط**: `raw` (خروجی خام مدل برای هر فریم منتخب؛ `mediapipe_relative_3d`، واحد `normalized`)، `fused` (نقاط ترکیبی در `face_local_3d` به
`relative_unit` با σ و اطمینان)، `semantic` (نام‌های پایدار روی نقاط مش؛ §9.1) و `derived` (نقاط محاسبه‌شده؛ §9.2). **۴۷۸ نقطه = ۴۶۸ رأس مش + ۱۰ نقطهٔ عنبیه (اندیس ۴۶۸ تا ۴۷۷).**
برای پیدا کردن موقعیت یک نقطهٔ نام‌دار: `layers.semantic[].index` همان اندیس در `layers.fused.points` است. «چپ/راست» همیشه سمتِ خودِ سوژه است (`naming_note`).
این فایل برای کم‌کردن حجم **فشرده** (بدون فاصله و خط‌شکنی) نوشته می‌شود.""",
    "measurements.json": """اندازه‌گیری‌ها (کاتالوگ: §10). هر اندازه‌گیری هم‌زمان `value`، `unit`، `status`، `confidence`، `uncertainty`، نقاط ورودی و تعریف خودش را دارد. **نبودِ مقدار** همیشه با `null` و
یک `status` توضیح‌دهنده می‌آید، نه با ۰. بدون کالیبراسیون، همهٔ مقدارهای `mm` برابر `null` هستند ولی نسبت‌ها و اندازهٔ نسبی (`relative`) موجودند. فرمول‌ها و بازه‌ها: §7.2.""",
    "calibration.json": """نمایهٔ کالیبراسیونی که مقدارهای `mm` با آن ساخته شد (§7.3). حالت پیش‌فرض `not_calibrated` است و `scale` برابر `null`. روش `iris_prior` **آزمایشی** است و هرگز `validated_metric` نمی‌شود.""",
    "quality.json": """کیفیت اسکن: شاخص‌های جدا از هم (§6.6)، محدودیت‌ها (§6.7)، شمارنده‌ها و نرخ‌ها (§6.5)، فریم‌های منتخب با شاخص‌هایشان، نماهای ترکیب و آستانه‌ها. **هیچ امتیاز کلی‌ای وجود ندارد.**""",
    "training/training_record.json": """فقط وقتی در بسته می‌آید که کاربر **جداگانه** رضایتِ `training_export` را داده و اسکن **واجد شرایط** باشد (واقعی، `quality.status = acceptable`، مرحله‌های اجباری کامل؛ §12.7، §13).
رکورد مبدأ، رضایت و مجوز استفاده است؛ هندسهٔ آموزشی کنارش در `training/landmarks_training.json` است. **هیچ تصویری در آن نیست.** این فایل در نمونه‌بسته‌ها نیست (نمونه‌ها تصنیعی‌اند و
تصنیعی هرگز واجد شرایط نیست)؛ ستون‌هایش از طرح و کد ساخته شده‌اند.""",
}

FILE_RULES = {
    "manifest.json": """- `files[]` شامل **همهٔ** فایل‌های ZIP به‌جز `manifest.json` است؛ هر مسیر یک بار (`manifest.duplicate_path`، `manifest.undeclared_file`، `manifest.self_listed`، `manifest.missing_file`).
- برای هر فایل، `size` و `sha256` با محتوای واقعی می‌خوانند (`manifest.size_mismatch`، `manifest.checksum_mismatch`) و `content_type` با پسوند سازگار است (هشدار `manifest.content_type`).
- مسیرها نسبی و نرمال‌اند؛ بدون `..`، بدون مسیر مطلق/درایو، بدون بک‌اسلش `\\` (`manifest.unsafe_path`، `zip.unsafe_path`).
- فایل‌های لازم: `scan.json`، `landmarks.json`، `measurements.json`، `calibration.json`، `quality.json`، `face_model.glb`، `geometry.ply`، `preview/front.png` (`manifest.required_missing`). نبودِ چهار پیش‌نمایش دیگر هشدار است (`preview.missing`).
- `report.pdf` یا در بسته است، یا `optional_files[]` ← ورودی `report_pdf` با `included: false` و `reason` دلیلش را می‌گوید (وگرنه خطای `report.missing`؛ در حالت توضیح‌داده‌شده هشدار `report.absent_explained`).
- `schema_versions` با `schema_version` هر فایل برابر است (`schema.version_mismatch`) و نسخه‌ای را که اعتبارسنج نمی‌شناسد رد می‌کند (`schema.unsupported_version`).
- `scan_id` در `manifest.json`، `scan.json`، `landmarks.json`، `quality.json` و (اگر باشد) `training_record.json` یکی است (`xref.scan_id`)؛ `calibration_status` در `manifest.json`، `scan.json`، `measurements.json` و `calibration.json` یکی است
  (`xref.calibration_status`)؛ `synthetic` برابر `scan.json` ← `engine.synthetic` است (`xref.synthetic`).
- `contains.frames` و `contains.training_data` با وجود واقعی پوشه‌های `frames/` و `training/` می‌خوانند؛ هر پوشه فقط با رضایتِ مربوط می‌آید (§13).""",
    "scan.json": """- `mesh.metric = true` ⇒ `unit_glb = "m"` و `unit_ply = "mm"`؛ `mesh.metric = false` ⇒ هر دو `relative_unit` (طرح).
- `calibration.status = not_calibrated` ⇒ `mesh.metric = false` (طرح).
- `selected_frames[].image_file` یا `null` است یا مسیری در `frames/` که واقعاً در بسته هست (`xref.frame_file_missing`)؛ فایل در `frames/` که هیچ فریمی به آن اشاره نکند هشدار `xref.frame_unreferenced` می‌گیرد.
- `frames/` فقط با `consent.items.store_frames.granted = true` در بسته است (`policy.frames_without_consent`) و فقط تصویر دارد (`policy.frames_not_images`)؛ `training/` فقط با `training_export` (`policy.training_without_consent`).
- `consent.items.cloud_sync.granted` همیشه `false` است؛ نسخهٔ محلی همگام‌سازی ابری ندارد (`policy.cloud_sync`).
- تعداد `selected_frames` = تعداد `landmarks.json` ← `layers.raw.frames` (`xref.frame_count`)؛ `mesh.landmark_count` = تعداد `layers.fused.points` (`xref.landmark_count`)؛ تعداد رأس و مثلث GLB و PLY با `mesh` می‌خواند (`model.*`؛ §12.2، §12.3).""",
    "landmarks.json": """- هر لایه و هر ورودی، هم‌زمان `coordinate_space` و `unit` دارد (طرح): `raw` ← `mediapipe_relative_3d` / `normalized`؛ `fused`، `semantic`، `derived` ← `face_local_3d` / `relative_unit`.
- ورودی‌ای که `position = null` دارد، `position_mm = null` هم دارد (طرح).
- `layers.fused.sigma` هرگز منفی نیست؛ نامعلوم `null` است، نه ۰ (`policy.negative_sigma`).
- هر شناسه در `input_landmark_ids` به یک نقطهٔ معنایی یا مشتقِ موجود اشاره می‌کند (`xref.unknown_landmark`).
- تعداد `layers.fused.points` = `scan.json` ← `mesh.landmark_count` (`xref.landmark_count`)؛ تعداد `layers.raw.frames` = تعداد `selected_frames` (`xref.frame_count`).
- هندسهٔ GLB و PLY با `layers.fused.points` می‌خواند (حداکثر انحراف ۰٫۰۰۱ عرض صورت؛ `model.geometry_mismatch`).""",
    "measurements.json": """- `kind = metric_distance` ⇒ `unit = "mm"`؛ `kind = ratio` یا `symmetry` ⇒ `unit = "ratio"` (طرح).
- `status ∈ {not_calibrated, not_visible, not_available, failed_validation}` ⇒ `value = null` (طرح؛ `policy.value_with_empty_status`).
- `unit = "mm"` و `value` عددی ⇒ `uncertainty` (شیء) و `calibration_profile_id` (رشته) الزامی‌اند و `status` یکی از `estimated`، `available`، `low_confidence` است (طرح؛ `policy.mm_without_uncertainty`، `policy.mm_without_profile`).
- `calibration_status = not_calibrated` ⇒ هر اندازهٔ `mm` دارای `value`، `uncertainty` و `calibration_profile_id` برابر `null` است (طرح؛ `policy.mm_without_calibration`).
- با کالیبراسیون **آزمایشی** هیچ مقدار `mm` وضعیت `available` نمی‌گیرد (`policy.experimental_marked_available`).
- مقدار `mm` برابر `relative.value × calibration.json ← profile.scale.mm_per_relative_unit` است (تا ۰٫۱٪؛ `policy.mm_scale_inconsistent`).
- `confidence` در بازهٔ ۰ تا ۱ (`policy.confidence_range`)؛ `status_counts` با شمارش واقعی وضعیت‌ها می‌خواند (`xref.status_counts`)؛ `input_landmark_ids` شناخته‌شده‌اند (`xref.unknown_landmark`).""",
    "calibration.json": """- `profile.status = not_calibrated` ⇒ `profile.scale = null` و `profile.method = "none"` (طرح)؛ در غیر این صورت `scale` شیء است.
- `profile.method = iris_prior` ⇒ `experimental = true`، `status = metric_estimated`، `validation_status = not_validated` (طرح).
- `profile.status = validated_metric` ⇒ `validation_status = validated`، `validation_report_id` (رشته) و `experimental = false` (طرح؛ `policy.validated_without_report`). این نسخه هرگز چنین نمایه‌ای نمی‌سازد.
- `profile.id` با `scan.json` ← `calibration.profile_id` و `measurements.json` ← `calibration_profile_id` یکی است (`xref.calibration_profile_id`).
- مقیاس باید معقول باشد: عرض صورتِ برآمده (فاصلهٔ نقاط ۲۳۴ و ۴۵۴ در مدل) بین ۹۰ و ۲۲۰ میلی‌متر (`policy.implausible_metric_scale`).""",
    "quality.json": """- `dimensions.*.value = null` ⇔ `status = "unknown"`؛ در غیر این صورت `status ∈ {ok, limited, poor}` (طرح). مقدار نامعلوم ۰ نوشته نمی‌شود (`policy.unknown_is_zero`).
- هیچ کلیدی شبیه امتیاز کل (`overall`، `aggregate`، `total_score`، `quality_score`) در فایل نیست (`policy.aggregate_quality_score`).
- `scan_id` با فایل‌های دیگر یکی است (`xref.scan_id`).""",
    "training/training_record.json": """- اسکن تصنیعی (`provenance.synthetic = true`) ⇒ `eligible = false` (طرح؛ `policy.synthetic_training`)؛ `eligible = false` ⇒ `ineligible_reasons` غیرخالی (طرح).
- `consent.training_export.granted` همیشه `true` است (طرح) و `policy.training_without_consent` بدون آن خطاست.
- پوشهٔ `training/` تصویر ندارد (`policy.training_images`) و بدون این رکورد وجود ندارد (`policy.training_record_missing`).""",
}

CATALOGUE_INTRO = {
    "semantic": """## 9. فهرست نقاط (landmarks)

### 9.1 نقاط معنایی (`layers.semantic`)

نقاط معنایی نام‌های **پایدار** (`id`) روی نقاط مش MediaPipe‌اند؛ نگاشت نسخه‌دار است (`mapping_version` = `@@MAPPING_VERSION@@`) تا با تغییر مدل، نام‌ها و اندازه‌گیری‌ها قابل‌تفسیر بمانند.
`index` شمارهٔ نقطه در مش MediaPipe (۰ تا ۴۶۷؛ عنبیه ۴۶۸ تا ۴۷۷) و همان اندیس در `layers.fused.points` است. «راست» و «چپ» سمتِ **خودِ سوژه** است. جدول زیر از نمونه‌بسته خوانده شده است:""",
    "derived": """### 9.2 نقاط مشتق (`layers.derived`)

نقاطی که از نقاط معنایی محاسبه می‌شوند (نه مستقیم از مدل). `derivation` نوع محاسبه، `formula` فرمول خوانا و `input_landmark_ids` ورودی‌ها را می‌گوید؛ σ آن‌ها از σ ورودی‌ها به‌دست می‌آید و اطمینان‌شان
کمینهٔ اطمینان ورودی‌هاست.""",
    "measurements": """## 10. فهرست اندازه‌گیری‌ها

هر اندازه‌گیری با `key` پایدار شناخته می‌شود (`definition_version` = `@@DEFINITION_VERSION@@`؛ تغییر هندسهٔ یک اندازه‌گیری نسخه را بالا می‌برد). `kind` و `unit` ثابت‌اند (§7.2). فرمول‌های کلی،
بازهٔ معقول و رفتار وضعیت‌ها در §7.2 و §5.4 آمده است. جدول از نمونه‌بسته خوانده شده است:""",
}

THRESHOLDS_INTRO = """## 11. بلوک `thresholds`

`scan.json` ← `thresholds` (و همان بلوک در `quality.json`) نسخهٔ **کامل** آستانه‌ها و محدودیت‌هایی است که هنگام این اسکن در کار بودند؛ هر بسته خودش می‌گوید با چه قاعده‌هایی ساخته شده. گروه‌ها:
`quality` (آستانهٔ هشدارهای فریم، §6.2)، `guided` (مرحله‌های اسکن هدایت‌شده، §4.4، و حدّ اطمینانِ اندازه‌گیری، §5.4)، `limits` (محدودیت‌های سرور و پروتکل) و `capture_defaults` (پیش‌فرض‌های ضبط گوشی).
ثابت‌های الگوریتمیِ فصل ۷ (مثل `SIGMA_REF` = @@C.SIGMA_REF@@ در §7.1 و `MODEL_ERROR_FLOOR` = @@C.MODEL_ERROR_FLOOR@@ در §7.3) در این بلوک نیستند؛ در کد و در همین سند آمده‌اند و با `mapping_version` / `definition_version` نسخه‌گذاری می‌شوند.
ستون «مقدار در نمونه» مقدار نمونه‌بستهٔ آزمایشی است؛ مقدار هر بستهٔ دیگر در خودش ذخیره است. همهٔ مقدارها «نقطهٔ شروع»اند و روی دستگاه‌های واقعی تنظیم نشده‌اند."""

S12 = """
## 12. فایل‌های غیر JSON

### 12.1 ساختار ZIP

```
face_scan_<scan_id>_<yyyymmdd>.zip
├── manifest.json                        فهرست + SHA-256 همهٔ فایل‌های دیگر
├── scan.json  landmarks.json  measurements.json  calibration.json  quality.json
├── face_model.glb                       مش تقریبی (glTF 2.0 دودویی)           §12.2
├── geometry.ply                         هندسهٔ تقریبی با نقاط عنبیه و اطمینان   §12.3
├── measurements.csv                     جدول تخت اندازه‌گیری‌ها                §12.4
├── report.pdf                           گزارش فارسی                           §12.5
├── preview/  front.png left.png right.png landmarks_front.png model_3d.png      §12.6
├── frames/<مرحله>_<frame_id>.jpg        فقط با رضایت store_frames            §12.6
└── training/                            فقط با رضایت training_export و اسکن واجد شرایط   §12.7
```

فقط فایل‌هایی که واقعاً ساخته شده‌اند داخل ZIP هستند؛ برای هر فایل اختیاریِ غایب، `manifest.json` ← `optional_files[]` دلیل را می‌نویسد. برای ورودی و زمان یکسان خروجی بایت‌به‌بایت یکسان است (تست `test_export_is_deterministic`).
هنگام خواندن بسته (اعتبارسنج): حداکثر @@C.ZIP_MAX_ENTRIES@@ ورودی، @@C.ZIP_MAX_TOTAL_MB@@ مگابایتِ بازشده در کل، @@C.ZIP_MAX_ENTRY_MB@@ مگابایت برای هر ورودی و نسبت فشرده‌سازی حداکثر @@C.ZIP_MAX_RATIO@@:1 (محافظ در برابر «بمب فشرده‌سازی»)؛ ورودیِ
رمزگذاری‌شده، پیوند نمادین (symlink)، نام تکراری یا مسیر ناامن (`..`، مطلق) رد می‌شود (`zip.*`).

### 12.2 `face_model.glb`

- glTF 2.0 دودویی؛ **یک** گره، **یک** مش، **یک** ابتدایی (primitive) مثلثی. صفت‌ها: `POSITION` (float32، ۴۶۸ رأس به ترتیب اندیس MediaPipe ۰ تا ۴۶۷)، `NORMAL`، `COLOR_0` (RGBA، uint8 نرمال‌شده)؛ اندیس‌ها uint16؛ جهت مثلث‌ها خلاف عقربه‌های ساعت از جلو.
  تعداد رأس و مثلث در `scan.json` ← `mesh.vertex_count` / `triangle_count`.
- **محورها:** `face_local_3d` (§2.3): X = چپِ سوژه، Y بالا، Z جلو؛ راست‌گرد؛ همان قرارداد glTF؛ مدل رو به بیننده دیده می‌شود.
- **واحد:** glTF متر می‌خواهد. با کالیبراسیون متریک مقدارها متر هستند (`extras.unit = "m"`، `extras.metric = true`، `extras.calibration_profile_id`). **بدون** آن مقدارها `relative_unit` هستند
  (عرض صورت = ۱؛ `extras.unit = "relative_unit"`، `extras.metric = false`) و نمایشگرها آن را «۱ متر» نشان می‌دهند: این فقط مقیاس نمایشی است، **نه اندازهٔ واقعی**.
- **رنگ رأس:** `COLOR_0` = اطمینان نقطه (روشن/خنثی = بالا، نارنجی/قرمز = پایین، خاکستری = نامعلوم).
- `asset.extras` (الزامی؛ اعتبارسنج بدون آن رد می‌کند: `model.glb_extras_missing`): `scan_id`، `approximate`، `synthetic`، `coordinate_space`، `axes`، `unit`، `metric`، `unit_note`، `calibration_status`، `calibration_profile_id`،
  `triangle_winding`، `vertex_order`، `vertex_colors`، `disclaimer`.
- بافت (texture) ندارد؛ **عکس صورت در آن نیست**.

### 12.3 `geometry.ply`

- PLY دودویی little-endian. سرصفحه شامل `comment`‌های `scan_id`، `coordinate_space`، `axes`، `unit`، `metric`، `approximate`، `synthetic`، `vertex_order`، `confidence`، `face_winding` است (اعتبارسنج حضور `unit`، `coordinate_space`، `metric` را می‌خواهد: `model.ply_comment_missing`).
- **رأس‌ها:** ۴۷۸ (۰ تا ۴۶۷ رأس مش؛ ۴۶۸ تا ۴۷۷ نقاط عنبیه که در هیچ مثلثی نیستند). ویژگی‌ها: `x y z` (float32)، `nx ny nz` (float32؛ برای ده نقطهٔ عنبیه صفر یعنی «تعریف‌نشده»)، `red green blue` (uchar؛ همان رنگ اطمینان GLB)،
  `confidence` (float32، ۰ تا ۱؛ **−۱ = نامعلوم**).
- **وجه‌ها:** `property list uchar int vertex_indices` (مثلث؛ خلاف عقربه‌های ساعت از جلو).
- **واحد:** با کالیبراسیون متریک `mm` (`comment unit mm`، `comment metric true`)، وگرنه `relative_unit` (`comment metric false`). دستگاه مختصات `face_local_3d` (§2.3).
- GLB و PLY یک هندسهٔ واحدند (`model.glb_ply_mismatch`) و با `layers.fused.points` می‌خوانند (`model.geometry_mismatch`).

### 12.4 `measurements.csv`

جدولِ تخت `measurements.json` برای Excel و ابزارهای دیگر: UTF-8 **با BOM**، جداکنندهٔ ویرگول، پایان خط `CRLF`. **`null` = سلول خالی** (نه ۰). ستون‌ها:
`key`، `name_fa`، `kind`، `group`، `value`، `unit`، `status`، `uncertainty`، `uncertainty_unit`، `relative_value`، `relative_uncertainty`، `confidence`، `calibration_profile_id`، `definition_version`.
اعداد در CSV با دقت کامل (بدون گرد کردن به ۶ رقم) نوشته می‌شوند. این فایل اختیاری و مکملِ `measurements.json` است؛ مرجع، همان JSON است.

### 12.5 `report.pdf`

گزارش فارسی (راست‌به‌چپ) برای خواندن توسط انسان، ساخته‌شده از همان JSONها و پیش‌نمایش‌ها. قواعد: هر عدد با واحد و عدم‌قطعیتش می‌آید یا اصلاً نمی‌آید؛ **بدون کالیبراسیون هیچ مقدار `mm` چاپ نمی‌شود**
(اعتبارسنج متن PDF را هم می‌خواند: `policy.pdf_mm_without_calibration`)؛ دادهٔ تصنیعی، کالیبراسیون آزمایشی و اسکن قطع‌شده در بنر صفحهٔ اول اعلام می‌شوند و دادهٔ تصنیعی روی هر صفحه واترمارک دارد.
فراداده (`Subject`) شامل `scan_id=…` و `calibration_status=…` است و با فایل‌های بسته می‌خواند (`report.scan_id_mismatch`، `report.calibration_mismatch`). گزارش ابزار تشخیصی، پزشکی یا هویت‌سنجی نیست.
اگر ساخت گزارش خطا بدهد، بسته بدون آن ساخته می‌شود و دلیل در `optional_files[]` می‌آید.

### 12.6 پیش‌نمایش‌ها و فریم‌ها

- `preview/*.png`: پنج تصویر **ساخته‌شده از هندسهٔ تقریبی** (نه عکس): `front`، `left`، `right` (نماهای مدل)، `landmarks_front` (نقاط روی نمای جلو) و `model_3d` (نمای سه‌چهارم با شبکهٔ مثلثی). دست‌کم ۶۴×۶۴ پیکسل (`preview.too_small`).
  دادهٔ تصنیعی با واترمارک «SYNTHETIC DEMO DATA» مشخص است. هیچ عکس واقعی در آن‌ها نیست.
- `frames/<مرحله>_<frame_id با ۶ رقم>.jpg`: **عکس‌های خام دوربین** (قابل‌شناسایی). فقط وقتی در ZIP هستند که کاربر **جداگانه** رضایتِ `store_frames` را داده **و** هنگام خروجی صریحاً درخواست شده باشد
  (بدون رضایت، درخواست رد می‌شود: `consent_required`). مسیرشان در `scan.json` ← `selected_frames[].image_file` است.

### 12.7 پوشهٔ `training/` (دادهٔ آموزشی)

- **فقط هندسه، هیچ تصویری.** `training/training_record.json` (مبدأ، رضایت، مجوز؛ جدول §8) و `training/landmarks_training.json` (`schema_version`، `scan_id`، `coordinate_space = face_local_3d`، `unit = relative_unit`،
  `scale_reference`، `points` [۴۷۸×۳]، `confidence`، `mapping_version`) — هر دو به **`relative_unit`**، حتی اگر اسکن کالیبراسیون متریک داشته باشد.
- **شرایط ورود به بسته (هم‌زمان):** رضایت `training_export`؛ اسکن واقعی (نه تصنیعی)؛ `quality.status = acceptable`؛ هر سه مرحلهٔ اجباری کامل. وگرنه `training_record.json` با `eligible: false` و `ineligible_reasons`
  (`synthetic_data`، `quality_<وضعیت>`، `required_stages_incomplete`) ثبت می‌شود ولی هیچ‌یک از فایل‌های `training/` در ZIP نمی‌آید و دلیلش در `manifest.json` ← `optional_files[]` است.
- هندسهٔ چهره حتی بدون نام و شناسه هم می‌تواند «بازشناسی‌پذیر» باشد (`reidentification_note`)؛ مجوز استفاده و محدودیت‌ها در `license` و `usage_limits` آمده است. این دادهٔ آموزشیِ **مدل بیرونی** نیست؛ هیچ آموزشی در این برنامه انجام نمی‌شود.

### 12.8 اعتبارسنج مستقل (`validateScanPackage`)

اعتبارسنج فقط از **قالب نوشته‌شده** (همین سند، `schemas/*.json`) استفاده می‌کند و هیچ کدِ صادرکننده را وارد نمی‌کند؛ بنابراین خطای صادرکننده را می‌گیرد. ورودی: ZIP یا پوشهٔ بازشده.
خروجی: فهرست مسئله‌ها `{severity: error|warning, code, message, file, path}`؛ بسته وقتی معتبر است که **هیچ error** نباشد (با `--strict` هشدارها هم خطا می‌شوند). خانوادهٔ کدها:

| خانواده | چه چیزی را می‌سنجد |
|---|---|
| `zip.*` | خواندنی‌بودن، مسیر ناامن، نام تکراری، رمزگذاری، symlink، اندازه و نسبت فشرده‌سازی، CRC |
| `manifest.*` | وجود، فهرست کامل و بدون تکرار، اندازه و SHA-256، نوع محتوا، فایل‌های لازم |
| `schema.*` | JSON «سخت‌گیر» (بدون NaN/Infinity)، سازگاری با طرح، نسخه‌ها |
| `xref.*` | سازگاری بین فایل‌ها: شناسهٔ اسکن، وضعیت و شناسهٔ کالیبراسیون، شمارش فریم/نقطه/وضعیت، ارجاع به نقاط و فریم‌ها |
| `policy.*` | سیاست‌ها: `mm` بدون کالیبراسیون، بدون عدم‌قطعیت یا نمایه، مقیاس نامعقول، امتیاز کل کیفیت، «نامعلوم = ۰»، رضایت و داده‌های حساس |
| `model.*` | GLB/PLY: ساختار، واحد و برچسب متریک، تعداد رأس/مثلث، یکی‌بودن هندسه با `landmarks.json` |
| `preview.*`، `report.*` | تصاویر PNG و گزارش PDF |

اجرا (از پوشهٔ `backend/`): `python -m app.validation <فایل.zip>`؛ گزینه‌ها: `--json` (گزارش ماشین‌خوان)، `--strict`، `--schemas <پوشه>`. کد خروج: `0` معتبر، `1` نامعتبر.
"""

S13 = """
## 13. رضایت و حریم خصوصی

- **پیش از روشن شدن دوربین** گوشی متن رضایت را نشان می‌دهد؛ دسترسی به دوربین فقط پس از تأیید کاربر درخواست می‌شود. نسخهٔ متن‌ها در `consent.policy_version` (= `@@POLICY_VERSION@@`) هر اسکن ثبت می‌شود.
- چهار مورد در `scan.json` ← `consent.items`:

| مورد | لازم؟ | معنی |
|---|:-:|---|
| `processing` | ✓ | پردازش تصویر چهره روی همین رایانه و ساخت نقاط/مدل؛ بدون آن اسکن شروع نمی‌شود |
| `store_frames` | — | ذخیرهٔ **عکس‌های خام** منتخب. پیش‌فرض: **ذخیره نمی‌شود**؛ فریم‌ها فقط در حافظه تحلیل و دور ریخته می‌شوند |
| `training_export` | — | اجازهٔ ساخت رکورد و هندسهٔ آموزشی در خروجی (§12.7) |
| `cloud_sync` | — | همگام‌سازی ابری؛ در نسخهٔ محلی **وجود ندارد** و همیشه `granted: false` است |

- هر مورد `{granted, granted_at, required}` است؛ `granted_at` زمان رضایت یا `null`. رضایت‌ها **جدا از هم** هستند: رضایت پردازش به معنی اجازهٔ ذخیرهٔ عکس یا خروجی آموزشی نیست.
- پیش‌فرض **حداقل داده**: بدون عکس، بدون نام، بدون حساب کاربری. هندسهٔ چهره (`landmarks.json`، GLB، PLY) به‌خودی‌خود می‌تواند بازشناسی‌پذیر باشد؛ بسته را مانند داده‌ٔ شخصی حساس نگه دارید و فقط با رضایت صاحبش به دیگران بدهید.
- دادهٔ تصنیعی (`synthetic: true`) هیچ فردی را نشان نمی‌دهد و هرگز برای آموزش واجد شرایط نیست.
- حذف: اپراتور می‌تواند اسکن را از داشبورد (یا `DELETE /api/scans/{id}`) حذف کند؛ اسکن و همهٔ مشتقاتش (فایل‌ها، خروجی‌های ZIP، گزارش رضایت و رویدادها) پاک می‌شود. اسکنِ در حال اجرا را اول باید متوقف یا لغو کرد.
  پوشهٔ داده‌ها (`data/`) روی همان رایانه است و هیچ‌چیز به بیرون فرستاده نمی‌شود؛ ZIPهایی که قبلاً دانلود یا کپی شده‌اند با حذف اسکن پاک نمی‌شوند.
- ابزار تشخیصی، پزشکی، زیبایی‌شناسی یا هویت‌سنجی **نیست**؛ هیچ اندازه‌گیری‌ای برای این کارها طراحی یا اعتبارسنجی نشده است (`disclaimer` در `measurements.json` و گزارش PDF).
"""

S14 = """
## 14. نسخه‌گذاری و سازگاری

- هر فایل `schema_version` دارد (`MAJOR.MINOR`) و `manifest.json` ← `schema_versions` آن‌ها را فهرست می‌کند. اعتبارسنج نسخه‌ای را که نمی‌شناسد رد می‌کند (`schema.unsupported_version`) و نسخهٔ فایل را با فهرست manifest تطبیق می‌دهد.
- **افزودن** فیلد اختیاری = بالا بردن `MINOR`؛ **حذف/تغییر معنی/تغییر واحد** = بالا بردن `MAJOR`. خواننده باید فیلدهای ناشناختهٔ اختیاری را نادیده بگیرد و روی `code`ها (نه متن فارسی) تصمیم بگیرد.
- `package_version` (@@PACKAGE_VERSION@@) قالب ZIP را نسخه‌گذاری می‌کند؛ `mapping_version` (@@MAPPING_VERSION@@) نگاشت نام‌های نقاط؛ `definition_version` (@@DEFINITION_VERSION@@) هندسهٔ اندازه‌گیری‌ها؛
  `policy_version` (@@POLICY_VERSION@@) متن رضایت‌ها؛ پروتکل گوشی ↔ سرور (@@PROTOCOL_VERSION@@) در `docs/API_CONTRACT.md` شرح داده شده است.
- اندازه‌گیری‌ها فقط وقتی میان دو بسته قابل‌مقایسه‌اند که `definition_version`، `mapping_version` و `calibration` یکی باشد.
- این سند از طرح‌ها و کد ساخته می‌شود: `python scripts/gen_data_dictionary.py` (به‌روزرسانی) و `python scripts/gen_data_dictionary.py --check` (بررسی). تست `test_data_dictionary.py` نبودِ تعریف یا کهنه‌شدن را می‌گیرد.
"""
