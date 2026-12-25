# قرارداد API — FaceScan Studio

| مورد | مقدار |
|---|---|
| نسخهٔ پروتکل گوشی ↔ سرور (`protocol` در `hello`) | `1` |
| نسخهٔ قالب باینری فریم (`envelope`) | `1` |
| قالب پاسخ‌ها | JSON، UTF-8، بدون `NaN` و `Infinity`، عددهای اعشاری با حداکثر ۶ رقم اعشار |
| زمان‌ها | ISO-8601 به UTC با میلی‌ثانیه و `Z` (مثلاً `2026-11-21T16:20:05.123Z`) |

این سند همهٔ مسیرهای REST، دو WebSocket و قالب باینری فریم را شرح می‌دهد. سرور با Starlette ساخته شده و OpenAPI خودکار ندارد؛ این سند جای آن را می‌گیرد.
منبع حقیقت **کد** است (`backend/app/api/`، `backend/app/websocket/`، `backend/app/protocol.py`). تست `backend/tests/test_api_contract.py`
می‌شکند اگر مسیری، کد خطایی یا حدی در کد باشد که اینجا نیامده یا مقدارش فرق کرده باشد.
فیلدهای فایل‌های بستهٔ خروجی (`scan.json`، `landmarks.json` …) در [DATA_DICTIONARY.md](DATA_DICTIONARY.md) آمده‌اند، نه اینجا.

## فهرست

1. اصول و امنیت انتقال
2. نقش‌ها و احراز هویت
3. قالب خطا و کدهای خطا
4. REST — سامانه و ورود
5. REST — اسکن‌ها
6. REST — خروجی (بستهٔ ZIP)
7. REST — دوربین (گوشی)
8. WebSocket دوربین `/ws/camera/{session_id}`
9. WebSocket داشبورد `/ws/dashboard/{session_id}`
10. قالب باینری فریم (نسخهٔ ۱)
11. چرخهٔ عمر اسکن
12. حدها و مقدارهای پیش‌فرض
13. سازگاری و نسخه‌گذاری

## 1. اصول و امنیت انتقال

- **یک origin.** سرور PC همه‌چیز را از یک نشانی می‌دهد: داشبورد `/`، صفحهٔ گوشی `/mobile`، REST زیر `/api/`، WebSocket زیر `/ws/` و فایل‌های ایستا زیر `/assets/`.
  هر مسیر `GET` دیگری که با `api/` یا `ws/` شروع نشود همان `index.html` برنامه را برمی‌گرداند (مسیریابی سمت مرورگر)؛ مسیر ناشناختهٔ زیر `/api/` یا `/ws/` خطای JSON با کد `not_found` می‌دهد.
- **HTTPS.** مرورگر گوشی روی HTTP ساده اجازهٔ دوربین نمی‌دهد؛ برای گوشی باید `https://` و `wss://` به کار برود (README را ببینید). `GET /api/info` اگر سرور روی HTTP باشد هشدار `insecure_origin` می‌دهد.
- **فهرست مجاز Host.** هدر `Host` باید یکی از اینها باشد: نشانی IP، `localhost`، نامی که به `.local` ختم شود، نام همین رایانه، یا `FACESCAN_PUBLIC_HOST`. غیر از این‌ها پاسخ `400` با کد `bad_host` است
  (WebSocket بدون پذیرش بسته می‌شود، کد `4400`). این کار جلوی DNS-rebinding را می‌گیرد.
- **هم‌مبدأ بودن مرورگر.** اگر هدر `Origin` باشد باید با `Host` یکی باشد. درخواست‌های `POST`/`PUT`/`PATCH`/`DELETE` با Origin بیگانه `403` با کد `bad_origin` می‌گیرند و دست‌دادن WebSocket با Origin بیگانه با کد `4403` رد می‌شود.
  درخواست بدون `Origin` (curl، اسکریپت، شبیه‌ساز دوربین) رد نمی‌شود، ولی هنوز به کلید مدیر یا توکن اتصال نیاز دارد.
- **هدرهای امنیتی** روی همهٔ پاسخ‌های HTTP: `Content-Security-Policy` (`default-src 'self'`، `connect-src 'self' ws: wss:`)، `X-Content-Type-Options: nosniff`، `X-Frame-Options: DENY`، `Referrer-Policy: no-referrer`،
  `Cross-Origin-Opener-Policy: same-origin`، `Cross-Origin-Resource-Policy: same-origin`، `Permissions-Policy: camera=(self), microphone=(), geolocation=()…`.
  فایل‌های `/assets/*` (نام‌شان هش محتوا دارد) `Cache-Control: public, max-age=31536000, immutable` می‌گیرند.
- **بدون ذخیرهٔ میانی.** پاسخ‌هایی که داده یا راز دارند `Cache-Control: no-store` دارند.
- **بدنهٔ درخواست.** `Content-Type: application/json` (در غیر این صورت `415` با `unsupported_media_type`)؛ حداکثر `max_json_body_bytes` بایت (`413` با `payload_too_large`، هم از `Content-Length` و هم هنگام خواندن بررسی می‌شود)؛
  JSON نامعتبر یا غیر شیء `400` با `bad_json`. بدنهٔ خالی فقط جایی پذیرفته می‌شود که در این سند «بدنه اختیاری» نوشته شده باشد (ساخت اسکن و گرفتن خروجی).
- **هیچ سرویس ابری وجود ندارد.** `cloud_sync` همیشه `false` است و هیچ مسیری داده را به بیرون از این رایانه نمی‌فرستد.

## 2. نقش‌ها و احراز هویت

| نقش | اثبات هویت | چه چیزی را می‌بیند |
|---|---|---|
| **اپراتور** (داشبورد روی PC) | **کلید مدیر**: متن تصادفی که در `data/admin_key` ذخیره و در بنر سرور چاپ می‌شود. با `POST /api/auth/login` به کوکی نشست تبدیل می‌شود، یا برای اسکریپت‌ها در هدر `X-Admin-Key` می‌آید. | همهٔ `/api/*` جز `/api/camera/*` و `/ws/dashboard/*` |
| **گوشی** (دوربین) | **توکن اتصال** همان اسکن: ۱۹۲ بیت تصادفی، فقط SHA-256 آن نگه داشته می‌شود. در REST در هدر `Authorization: Bearer <token>` و در WebSocket در فیلد `token` پیام `hello` می‌آید. | فقط `GET /api/camera/{session_id}/config`، `POST /api/camera/{session_id}/consent` و `/ws/camera/{session_id}` **همان اسکن** |
| **همه** | بدون احراز هویت | `GET /api/health`، ورود/خروج/وضعیت نشست، فایل‌های ایستا و صفحه‌های برنامه (`/`، `/mobile`) |

- **کوکی نشست** `fs_session`: `HttpOnly`، `SameSite=Strict`، `Secure` روی HTTPS، عمر `session_ttl_s`. سرور فقط SHA-256 مقدار آن را در حافظه نگه می‌دارد؛ با راه‌اندازی دوباره سرور همهٔ نشست‌ها باطل می‌شوند.
- **توکن اتصال** یک‌اسکنی است: با `POST /api/scans` یا `POST /api/scans/{id}/pairing` ساخته می‌شود، `pair_code_ttl_s` ثانیه اعتبار دارد، با چرخاندن (`pairing`) قبلی باطل می‌شود و با شروع اسکن (`start_scan`) **مصرف** می‌شود.
  پس از شروع، گوشی دیگر نمی‌تواند رضایت را تغییر بدهد و نمی‌شود دوباره وصل شد.
- **لینک اتصال**: `https://<host>:<port>/mobile#s=<session_id>&t=<token>`. توکن عمداً در **fragment** (بعد از `#`) است؛ مرورگر آن را به سرور نمی‌فرستد، در گزارش دسترسی و هدر `Referer` نمی‌آید.
  صفحهٔ گوشی آن را می‌خواند و بلافاصله از نوار نشانی پاک می‌کند؛ یک نسخه تا بستن همان تب در `sessionStorage` می‌ماند تا رفرش صفحه آن را از دست ندهد (بیش از ۳۰ دقیقه نادیده گرفته می‌شود و با پایان اسکن یا وقتی سرور بگوید پیوند دیگر کار نمی‌کند پاک می‌شود). `session_id` (که در مسیرها می‌آید) به‌تنهایی دسترسی نمی‌دهد.
  توجه: سرور با پایان مهلت، توکن را فراموش می‌کند؛ پس پیوندِ **منقضی‌شده** معمولاً `401 bad_token` می‌گیرد (و `404 unknown_session` وقتی اسکن از حافظه رفته باشد)، نه `410 pairing_expired`.
- **محدودیت تلاش ناموفق**: بیش از `login_attempts_per_minute` کلید مدیر غلط در دقیقه از یک نشانی، و بیش از `pair_attempts_per_minute` توکن/نشست غلط، پاسخ `429` با `rate_limited` و هدر `Retry-After` می‌گیرد؛ تا پایان بازه حتی کلید درست هم رد می‌شود.
- مقایسهٔ کلید و توکن با زمان ثابت انجام می‌شود (`secrets_equal`).

## 3. قالب خطا و کدهای خطا

همهٔ خطاهای REST یک شکل دارند:

```json
{"error": {"code": "scan_not_found", "message": "اسکن پیدا نشد.", "detail": "اختیاری"}}
```

`message` فارسی و برای نمایش به کاربر است؛ منطق برنامه باید فقط روی `code` تکیه کند. `detail` فقط وقتی هست که اطلاعات کمکی دارد (مثلاً کد خطای ثبت‌شدهٔ اسکن).
در WebSocket همین کدها در پیام `{"type":"error","code","message"}` می‌آیند؛ اگر خطا اتصال را می‌بندد، `"fatal": true` هم دارد و بعد از آن کد بستن (بخش ۸) می‌آید.

| کد | HTTP | معنی |
|---|---|---|
| `unauthorized` | 401 | کلید مدیر یا کوکی نشست نیست/نادرست است |
| `bad_key` | 401 | کلید مدیر در `POST /api/auth/login` درست نیست |
| `bad_token` | 401 | توکن اتصال نیست، نادرست است یا مصرف شده (اسکن شروع شده) |
| `rate_limited` | 429 | تلاش‌های ناموفق زیاد؛ `Retry-After` را ببینید |
| `bad_host` | 400 | هدر `Host` مجاز نیست |
| `bad_origin` | 403 | `Origin` با `Host` یکی نیست |
| `bad_request` | 400 | پارامتر یا فیلد نامعتبر |
| `bad_json` | 400 | بدنه JSON معتبر یا شیء نیست |
| `unsupported_media_type` | 415 | `Content-Type` باید `application/json` باشد |
| `payload_too_large` | 413 | بدنه بزرگ‌تر از `max_json_body_bytes` |
| `not_found` | 404 | مسیر یا مورد وجود ندارد |
| `method_not_allowed` | 405 | متد برای این مسیر مجاز نیست |
| `http_error` | — | هر خطای HTTP دیگرِ فریم‌ورک (کد وضعیت همان است) |
| `scan_not_found` | 404 | شناسهٔ اسکن وجود ندارد |
| `unknown_session` | 404 | شناسهٔ نشست وجود ندارد |
| `scan_active` | 409 | حذف اسکنی که هنوز در حال اجراست |
| `no_results` | 409 | اسکن نتیجه ندارد (نیمه‌کاره ماند یا داده کافی نبود) |
| `file_missing` | 404 | فایل نتیجه روی دیسک نیست |
| `preview_not_found` | 404 | نام پیش‌نمایش مجاز نیست یا فایل نیست |
| `no_active_pairing` | 404 | کد اتصال فعالی برای QR نیست |
| `qr_failed` | 500 | ساخت QR ناموفق بود |
| `invalid_calibration` | 400 | روش کالیبراسیون `none` یا `iris_prior` نیست |
| `demo_unavailable` | 409 | حالت نمایشی فقط با ارائه‌دهندهٔ `synthetic` ممکن است |
| `model_unavailable` | 503 | مدل MediaPipe آماده نیست |
| `busy` | 429 | تعداد اسکن‌های فعال به `max_active_scans` رسیده |
| `session_closed` | 409 | اسکن دیگر در وضعیت مناسب نیست (شروع شده، تمام شده، لغو شده) |
| `pairing_expired` | 410 | عمر توکن اتصال تمام شده |
| `camera_already_connected` | 409 | یک دوربین دیگر به این اسکن وصل است |
| `policy_version_mismatch` | 409 | `policy_version` رضایت با نسخهٔ سرور فرق دارد |
| `consent_required` | 403 | رضایت پردازش ثبت نشده (شروع اسکن) یا رضایت بخشی از خروجی ثبت نشده (فریم‌ها/آموزش) |
| `not_scanning` | 409 | اسکن در حال اجرا نیست (فریم یا فرمان زودهنگام) |
| `not_running` | 409 | اسکن در وضعیتی نیست که بشود متوقف/لغو کرد |
| `scan_mismatch` | 400 | `scan_id` پیام با نشست یکی نیست |
| `unknown_command` | 400 | فرمان داشبورد ناشناخته است |
| `export_failed` | 409 | ساخت بستهٔ ZIP ناموفق بود (`detail` دلیل را می‌گوید) |
| `export_not_found` | 404 | شناسهٔ خروجی وجود ندارد |
| `export_missing` | 410 | فایل ZIP دیگر روی دیسک نیست |
| `hello_timeout` | — | (WebSocket) پیام `hello` در `hello_timeout_s` نرسید |
| `internal_error` | — | (WebSocket) خطای پیش‌بینی‌نشدهٔ سرور؛ جزئیات هرگز به گوشی نمی‌رسد |
| `frame_too_large` | — | (فریم) بزرگ‌تر از `max_frame_bytes` |
| `bad_envelope` | — | (فریم) جادو/نوع/طول نادرست یا پیام خیلی کوتاه |
| `unsupported_version` | — | (فریم) نسخهٔ envelope پشتیبانی نمی‌شود |
| `bad_header` | — | (فریم) سرایند JSON فریم نامعتبر است |
| `mirrored_frame` | — | (فریم) `mirrored: true` پذیرفته نمی‌شود |
| `bad_jpeg` | — | (فریم) JPEG ناقص، نادرست یا رمزگشایی‌نشدنی |
| `bad_dimensions` | — | (فریم) اندازهٔ تصویر خارج از بازه یا ناهمخوان با سرایند |
| `inference_failed` | — | (فریم) مدل برای این فریم خطا داد |

**نگاشت HTTP برای خطاهای دیدنی در REST:** `scan_not_found`/`unknown_session`/`not_found` → 404؛ `bad_token`/`unauthorized`/`bad_key` → 401؛ `session_closed`/`not_running`/`not_scanning`/`no_results`/`scan_active`/`export_failed`/`policy_version_mismatch`/`camera_already_connected`/`demo_unavailable` → 409؛ `pairing_expired`/`export_missing` → 410.

## 4. REST — سامانه و ورود

### `GET /api/health` — عمومی
زنده‌بودن سرور؛ هیچ مسیر یا نشانی‌ای را فاش نمی‌کند.
```json
{"status": "ok", "app": "FaceScan Studio", "version": "…", "provider": {"name": "mediapipe", "ready": true, "synthetic": false}, "time": "…Z"}
```

### `GET /api/info` — اپراتور
نسخه‌ها، وضعیت ارائه‌دهندهٔ لندمارک، شبکه، پیش‌فرض‌ها و هشدارهای راه‌اندازی.

| فیلد | معنی |
|---|---|
| `app`, `version`, `package_version`, `protocol_version`, `policy_version`, `time` | نسخه‌ها و ساعت سرور |
| `provider` | `{name, ready, synthetic, error, model: {name, sha256, mediapipe_version} \| null}` |
| `network` | `{scheme, tls, port, lan_addresses[], phone_origin}`؛ `phone_origin` نشانی‌ای است که گوشی باید باز کند |
| `defaults` | `{calibration, preview_to_dashboard, capture, limits, pairing_ttl_s, frame_timeout_s, max_scan_s}` |
| `runtime` | نسخهٔ Python، سیستم‌عامل و کتابخانه‌ها و `schema_version` پایگاه داده |
| `warnings[]` | `{code, severity, message}`؛ کدها: `insecure_origin` (error)، `model_unavailable` (error)، `frontend_not_built` (error)، `synthetic_provider` (warning)، `experimental_calibration` (warning) |

### `POST /api/auth/login` — عمومی (با محدودیت تلاش)
بدنه (الزامی): `{"key": "<کلید مدیر>"}` (حداکثر ۲۰۴۸ بایت). موفق: `200 {"ok": true}` و کوکی `fs_session`. کلید غلط: `401 bad_key`. زیاد: `429 rate_limited`.

### `POST /api/auth/logout` — عمومی
نشست را باطل و کوکی را پاک می‌کند؛ همیشه `200 {"ok": true}`.

### `GET /api/auth/session` — عمومی
`{"authenticated": true|false}`؛ هر دو حالت `200`.

## 5. REST — اسکن‌ها (همه فقط اپراتور)

### شکل توصیف اسکن (`scan`)
در پاسخ همهٔ مسیرهای اسکن و در پیام‌های WebSocket داشبورد یکسان است:

| فیلد | معنی |
|---|---|
| `id`, `session_id` | شناسهٔ اسکن (UUID) و شناسهٔ نشست (در مسیرهای گوشی و WebSocket به کار می‌رود) |
| `status` | `waiting_for_camera`، `scanning`، `processing` (فعال)؛ `completed`، `interrupted`، `failed`، `cancelled`، `expired` (پایانی) — بخش ۱۱ |
| `created_at`, `started_at`, `ended_at`, `updated_at` | زمان‌ها؛ `null` تا وقتی رخ نداده‌اند |
| `provider`, `synthetic` | ارائه‌دهندهٔ لندمارک و اینکه نمایشی است |
| `calibration_provider` | `none` یا `iris_prior` (درخواست‌شده) |
| `calibration_status`, `quality_status` | وضعیت‌های ثبت‌شده در پایان (فرهنگ داده‌ها §5)؛ `null` تا پایان |
| `has_results` | آیا نتیجهٔ قابل‌خواندن (و خروجی) دارد |
| `finalize_reason` | `completed`، `stopped_by_user`، `interrupted` یا `null` |
| `end_reason` | دلیل پایان: `completed`، `stopped_by_user`، `camera_disconnected`، `frame_timeout`، `max_duration`، `server_shutdown`، `inference_failed`، `server_restarted`، `cancelled`، `expired` |
| `summary` | پس از پایان: `{status, quality_status, calibration_status, provider, synthetic, measurement_status_counts, selected_frames, stages_done[]}` |
| `device` | `{kind, user_agent_summary, facing_mode, requested{resolution, fps, encoding, jpeg_quality}, actual{width, height, frame_rate}}` — فقط خانوادهٔ مرورگر/سیستم‌عامل و تنظیمات واقعی دوربین |
| `metrics` | شمارنده‌ها و نرخ‌های ثبت‌شده در پایان اسکن (فرهنگ داده‌ها §6.5)؛ زندهٔ آن‌ها از WebSocket می‌آید |
| `error` | `{code, message}` یا `null`؛ کدها: `no_front_view`، `fusion_failed`، `finalize_failed`، `server_restarted` |
| `consent` | `{processing, store_frames, training_export, cloud_sync: false, policy_version, granted_at}` یا `null` |
| `camera_connected` | آیا گوشی همین الان وصل است |
| `pairing` | `{active, expires_at}` |
| `live` | فقط هنگام `scanning`: `{guidance}` (آخرین راهنمای مرحله، بخش ۸.۳) |
| `links` | وقتی `has_results` درست است: نشانی نتیجه‌ها (`landmarks`، `measurements`، `quality`، `calibration`، `model`، `model_glb`، `geometry_ply`، `previews`، `export`) وگرنه `null` |

### `GET /api/scans`
پارامترها: `limit` (پیش‌فرض ۵۰، حداکثر `max_scans_listed`)، `offset`، `status` (یکی از وضعیت‌های بالا؛ مقدار ناشناخته `400 bad_request`).
نتیجه: `{"items": [scan…], "total": n, "limit": n, "offset": n}`، جدیدترین اول.

### `POST /api/scans` — بدنه اختیاری
`{"calibration": "none" | "iris_prior", "demo": true | false}`. `calibration` پیش‌فرض از تنظیم سرور می‌آید. `demo: true` فقط با ارائهٔ‌دهندهٔ `synthetic` کار می‌کند و بدون گوشی یک اسکن نمایشی اجرا می‌کند.
پاسخ `201`:
```json
{"scan": {…}, "pairing": {"session_id": "…", "token": "…", "expires_at": "…Z", "url": "https://192.168.1.20:8000/mobile#s=…&t=…", "qr_png": "/api/scans/<id>/qr.png"}}
```
در حالت `demo` مقدار `pairing` برابر `null` است. خطاها: `400 invalid_calibration`، `409 demo_unavailable`، `503 model_unavailable`.
**توکن فقط همین‌جا و در `pairing` برمی‌گردد** و هیچ‌وقت ذخیره‌شدهٔ خام نیست؛ اگر داشبورد صفحه را دوباره بارگذاری کرد، باید `POST …/pairing` بزند.

### `GET /api/scans/{scan_id}`
`{"scan": {…}}`. `404 scan_not_found`.

### `DELETE /api/scans/{scan_id}`
اسکن و **همهٔ مشتقات آن** را پاک می‌کند: پوشهٔ نتیجه، همهٔ بسته‌های ZIP ساخته‌شده، گزارش رضایت‌ها و رویدادها.
اسکن فعال (`waiting_for_camera`/`scanning`/`processing`) `409 scan_active` می‌دهد؛ اول باید `stop` یا `cancel` شود.
پاسخ: `{"deleted": true, "scan_id": "…", "files_removed": n, "exports_removed": n, "database_rows_removed": true}`. هیچ مهلت نگهداری خودکاری وجود ندارد: داده تا وقتی اپراتور حذف نکند می‌ماند.

### `POST /api/scans/{scan_id}/pairing`
کد اتصال تازه می‌سازد (قبلی بی‌اعتبار می‌شود). فقط وقتی `waiting_for_camera` است (وگرنه `409 session_closed`). پاسخ: `{"scan": {…}, "pairing": {…}}` مثل ساخت اسکن.

### `GET /api/scans/{scan_id}/qr.png`
تصویر PNG مربعی QR لینک اتصال. بدون کد فعال: `404 no_active_pairing`.

### `POST /api/scans/{scan_id}/stop`
- `scanning` → اسکن همان‌جا نهایی می‌شود (دادهٔ معتبر گرفته‌شده نگه داشته می‌شود) و پاسخ بعد از پایان نهایی‌سازی می‌آید؛ `finalize_reason = stopped_by_user`.
- `waiting_for_camera` → لغو می‌شود (چیزی نوشته نمی‌شود).
- `processing` → منتظر پایان نهایی‌سازی می‌ماند.
- غیر از این `409 not_running` (یا `409 session_closed` اگر اسکن دیگر در حافظه نیست). پاسخ: `{"scan": {…}}`.

### `POST /api/scans/{scan_id}/cancel`
اسکنِ `waiting_for_camera` یا `scanning` را **دور می‌ریزد**؛ هیچ نتیجه‌ای نوشته نمی‌شود (`status = cancelled`، `has_results = false`). غیر از این `409 not_running`/`session_closed`.

### نتیجه‌ها (فقط وقتی `has_results` درست است، وگرنه `409 no_results`)
| مسیر | پاسخ |
|---|---|
| `GET …/landmarks` | `landmarks.json` همان‌طور که در بسته است (فشرده، بدون تورفتگی). با `?layer=raw\|fused\|semantic\|derived` فقط همان لایه؛ لایهٔ ناشناخته `400 bad_request` (`detail` لایه‌های موجود را می‌گوید) |
| `GET …/measurements` | `measurements.json` |
| `GET …/quality` | `quality.json` |
| `GET …/calibration` | `calibration.json` |
| `GET …/model` | شرح مدل: `{scan_id, mesh, calibration_status, approximate: true, note, formats: {glb, ply}}`. با `?format=glb` یا `Accept: model/gltf-binary` خود GLB برمی‌گردد |
| `GET …/model.glb` | `face_model.glb` (`model/gltf-binary`) |
| `GET …/geometry.ply` | `geometry.ply` (`application/octet-stream`) |
| `GET …/preview/{name}` | PNG؛ `name` یکی از `front.png`، `left.png`، `right.png`، `landmarks_front.png`، `model_3d.png` (فهرست سفید؛ غیر از این `404 preview_not_found`) |
| `GET …/files` | `{scan_id, files: [مسیر نسبی…]}` — فایل‌های روی دیسک |
| `GET …/consent` | `{scan_id, consent, log: [{item, granted, granted_at, policy_version, source}]}` — گزارش فقط‌افزودنیِ رضایت‌ها (`source` ∈ `phone`، `demo`) |
| `GET …/events` | `{scan_id, events: [{ts, type, data}]}` (حداکثر ۲۰۰) — فقط کد وضعیت و شمارنده؛ هرگز تصویر یا نقطه |

`files`، `consent` و `events` برای اسکن بدون نتیجه هم کار می‌کنند. اگر فایل روی دیسک نبود: `404 file_missing`.

## 6. REST — خروجی (بستهٔ ZIP)

### `POST /api/scans/{scan_id}/export` — بدنه اختیاری
`{"include_frames": true|false, "include_training": true|false}`. بستهٔ `face_scan_<scan_id>_<yyyymmdd>.zip` را از پوشهٔ اسکن می‌سازد و **همان فایل** را با اعتبارسنج مستقل (`validate_scan_package`) بررسی می‌کند.
- `frames/` فقط با رضایت جدا و درخواست صریح (`include_frames: true`) می‌آید؛ `training/` فقط با رضایت `training_export` **و** واجد شرایط بودن (غیر نمایشی، کیفیت `acceptable`، مرحله‌های اجباری کامل). نبود رضایت: `403 consent_required`.
- بستهٔ نامعتبر **پنهان نمی‌شود**: با `valid: false` و فهرست یافته‌ها برمی‌گردد تا اپراتور ببیند.
- خطاها: `404 scan_not_found`، `409 no_results`، `409 export_failed` (`detail`).

پاسخ `201`:
```json
{"export": {"id": "…", "scan_id": "…", "filename": "face_scan_<id>_20261121.zip", "size": 123456, "sha256": "…", "created_at": "…Z",
            "contains_frames": false, "contains_training": false, "valid": true,
            "validation": {"errors": [], "warnings": [], "error_count": 0, "warning_count": 0},
            "download_url": "/api/exports/<id>"}}
```
هر عنصر `errors`/`warnings` شکل `{severity, code, message, file?, path?}` دارد؛ کدها در فرهنگ داده‌ها §12.8 فهرست شده‌اند.

### `GET /api/scans/{scan_id}/exports`
`{"items": [export…]}` با همان شکل بالا.

### `GET /api/exports/{export_id}`
خود ZIP (`application/zip`، `Content-Disposition` با نام فایل). `404 export_not_found`، `410 export_missing`.

### `GET /api/exports/{export_id}/validation`
`{"export_id": "…", "valid": true, "report": {valid, error_count, warning_count, issues[], checked, package}}` — گزارش کامل اعتبارسنج در زمان ساخت.

## 7. REST — دوربین (گوشی)

هر دو مسیر فقط توکن اتصال همان اسکن را می‌پذیرند (`Authorization: Bearer <token>`)؛ کلید مدیر اینجا کار نمی‌کند. توکن نبودن `401 bad_token`.
خطاهای مشترک: `401 bad_token`، `404 unknown_session`، `409 session_closed` (اسکن شروع شده یا تمام شده)، `410 pairing_expired`، `429 rate_limited` (با `Retry-After: 60`).

### `GET /api/camera/{session_id}/config`
```json
{"scan_id": "…", "session_id": "…", "status": "waiting_for_camera", "protocol": 1, "policy_version": "2026-11-v1",
 "capture": {"requested_resolution": "1280x720", "requested_fps": 15, "send_fps": 10, "jpeg_quality": 0.75, "max_in_flight": 1, "encoding": "jpeg"},
 "limits": {"max_frame_bytes": 2097152, "min_dimension": 160, "max_dimension": 4096, "max_text_message_bytes": 65536},
 "synthetic": false, "consent": {…}|null, "websocket": "/ws/camera/<session_id>", "expires_at": "…Z"}
```
گوشی با همین پاسخ صفحهٔ رضایت را نشان می‌دهد و نشانی WebSocket را می‌سازد (`wss://<همان host>` + `websocket`).

### `POST /api/camera/{session_id}/consent`
کسی که جلوی دوربین است به صفحهٔ رضایت پاسخ می‌دهد. بدنه (الزامی):
```json
{"policy_version": "2026-11-v1", "processing": true, "store_frames": false, "training_export": false}
```
هر کدام از سه گزینه باید `true`/`false` باشد (نبودن = `false`؛ غیر بولی `400 bad_request`). `policy_version` باید با نسخهٔ سرور برابر باشد وگرنه `409 policy_version_mismatch` (متن رضایت قدیمی است؛ صفحه را دوباره باز کنید).
پاسخ: `{"consent": {processing, store_frames, training_export, cloud_sync: false, policy_version, granted_at}}`.
- `processing` الزامی است: بدون آن `start_scan` با `consent_required` رد می‌شود.
- می‌شود پیش از شروع اسکن چند بار فرستاد؛ هر بار در گزارش فقط‌افزودنی ثبت می‌شود (آخرین مقدار هر گزینه معتبر است). پس از شروع اسکن توکن مصرف شده و تغییر ممکن نیست.
- `cloud_sync` در بدنه نادیده گرفته می‌شود و همیشه `false` است.

## 8. WebSocket دوربین `/ws/camera/{session_id}`

### 8.1 ترتیب کار صفحهٔ گوشی
1. اپراتور `POST /api/scans` می‌زند و لینک/QR را می‌دهد.
2. گوشی `/mobile#s=…&t=…` را باز می‌کند، fragment را می‌خواند و از نوار نشانی پاک می‌کند (نسخه‌ای برای رفرش در `sessionStorage` همان تب می‌ماند)، `GET /api/camera/{session_id}/config` را می‌زند.
3. صفحهٔ رضایت؛ `POST …/consent`. **مجوز دوربین مرورگر فقط بعد از رضایت خواسته می‌شود.**
4. `getUserMedia` (دوربین جلو، بدون صدا)، اتصال WebSocket، پیام `hello`، دریافت `hello_ack`.
5. `start_scan` → `scan_started`.
6. فریم‌های باینری (بخش ۱۰) و دریافت `ack` و `frame_result`.
7. پایان: `scan_finished` و بستن اتصال از سمت سرور با کد `1000`. گوشی هر زمان می‌تواند `stop_scan` بفرستد.

### 8.2 پیام‌ها
**گوشی ← سرور (متنی):**

| پیام | فیلدها |
|---|---|
| `hello` | `{"type":"hello","protocol":1,"token":"…"}` — **اولین پیام**، حداکثر تا `hello_timeout_s` |
| `start_scan` | `{"type":"start_scan","scan_id"?,"device":"mobile-camera-client","requested_resolution":"1280x720","requested_fps":15,"jpeg_quality"?,"encoding":"jpeg","actual":{"width","height","frame_rate","facing_mode":"user"\|"environment"}}`. `actual` همان تنظیمات واقعی دوربین است و در `scan.json` ثبت می‌شود؛ مقدار نامعتبر `null` ثبت می‌شود. `scan_id` اگر بیاید باید با اسکن بخواند (`scan_mismatch`) |
| `stop_scan` | `{"type":"stop_scan","scan_id"?}` — اسکن را همان‌جا نهایی می‌کند (`finalize_reason = stopped_by_user`) |
| `ping` | `{"type":"ping","t":<عدد>}` — پاسخ `pong` |

**گوشی ← سرور (باینری):** فریم، قالب بخش ۱۰. **هیچ Base64 وجود ندارد.**

**سرور ← گوشی:**

| پیام | فیلدها |
|---|---|
| `hello_ack` | `{type, protocol, scan_id, status, consent, capture, limits, synthetic, server_time}` |
| `scan_started` | `{type, scan_id, started_at, capture, limits}` |
| `ack` | `{type:"ack", seq, frame_id, replaced_older}` — برای هر فریمِ پذیرفته‌شده، **بلافاصله بعد از صف‌کردن** (نه بعد از پردازش). `seq` شمارندهٔ خودِ گوشی؛ `frame_id` شمارهٔ سرور (از ۱، پیاپی)؛ `replaced_older: true` یعنی فریم قدیمیِ منتظر دور ریخته شد |
| `frame_result` | نتیجهٔ یک فریم: `{type, seq, scan_id, frame_id, received_at, face_detected, landmark_count, pose, quality, latency_ms, inference_ms, guidance}` — بخش ۸.۳. **«آخرینش می‌ماند»**: اگر گوشی کند باشد فقط تازه‌ترین می‌رسد |
| `error` | `{type:"error", code, message, fatal?, frame_id?, seq?}` — بخش ۸.۵ |
| `scan_finished` | `{type, scan_id, status, reason, has_results, error: {code, message} \| null}` — آخرین پیام؛ `status` ∈ `completed`/`interrupted`/`failed`/`cancelled`؛ `reason` دلیل پایان (بخش ۱۱) |
| `pong` | `{type:"pong", t, server_time}` |

### 8.3 `frame_result` و `guidance`
- `face_detected`: دست‌کم یک چهره دیده شد. `landmark_count`: ۴۷۸ یا `0`.
- `pose`: `{"yaw","pitch","roll","unit":"degree"}` یا `null` وقتی چهره نیست. علامت‌ها: `yaw > 0` سر به سمت **چپِ شخص**، `pitch > 0` نگاه به بالا، `roll > 0` پادساعت‌گرد (فرهنگ داده‌ها §4).
- `quality`: `{"status": "acceptable"|"warning"|"rejected"|"no_face", "warnings": [{code, severity: "blocking"|"advisory", message}]}`؛ کدها در فرهنگ داده‌ها §6.2.
- `latency_ms`: از رسیدن فریم به سرور تا پایان پردازش؛ `inference_ms`: فقط زمان مدل.
- `guidance` (همان شیء در پیام `guidance` داشبورد):
```json
{"phase": "turn_left", "stage_index": 1, "stage_count": 6,
 "instruction": {"code": "turn_left", "text": "سر را آرام به سمت چپ خودتان بچرخانید", "arrow": "left", "target_deg": 35},
 "hint": {"code": "turn_more", "text": "کمی بیشتر بچرخید"},
 "hold": {"current": 2, "required": 6}, "acceptable": true,
 "stages": [{"key": "front", "status": "done", "required": true, "hold_required": 12}, …],
 "ready_to_finish": false, "finished": false}
```
  - `phase` ∈ `prepare`، `front`، `turn_left`، `turn_right`، `look_up`، `look_down`، `final_check`، `done`.
  - `instruction.arrow` ∈ `left`، `right`، `up`، `down`، `null`؛ `hint` می‌تواند `null` باشد یا یکی از کدهای راهنما (`no_face`، `turn_more`، `turn_less`، `face_forward`، `look_up_more`، `look_up_less`، `look_down_more`، `look_down_less`، `raise_chin`، `lower_chin`، `level_head`، `hold_still`، `stage_slow`) یا به شکل `quality:<کد هشدار>` (مثل `quality:blurry`) وقتی دلیلِ نپذیرفتن فریم یک هشدار کیفیت است.
  - `stages[].status` ∈ `pending`، `active`، `done`، `skipped`.
  - وقتی `finished` درست شد سرور خودش اسکن را با دلیل `completed` نهایی می‌کند و `scan_finished` می‌فرستد.

### 8.4 شارش فریم و فشار برگشتی
- گوشی **حداکثر یک فریمِ بی‌تأیید** در پرواز دارد (`max_in_flight = 1`) و تا `ack` نیامده فریم بعدی را نمی‌فرستد؛ فریم‌های خارج از ظرفیت را دور می‌ریزد، نه صف می‌کند.
- سرور **حداکثر یک فریم منتظر پردازش** نگه می‌دارد (`max_queue = 1`)؛ فریم تازه جای قدیمی را می‌گیرد (`replaced_older: true`، شمرده در `frames_dropped`). تأخیر هرگز با صف‌شدن انباشته نمی‌شود.
- شمارهٔ فریم (`frame_id`) و زمان دریافت (`received_at`) را **سرور** می‌دهد؛ ساعت و `seq` گوشی هرگز مبنای ترتیب یا زمان‌بندی نیست.
- فریم‌های رسیده در حالت `processing` (اسکن در حال نهایی‌شدن) بی‌صدا نادیده گرفته می‌شوند و `scan_finished` پشت‌سر می‌آید.

### 8.5 خطاهای WebSocket و کدهای بستن
یک فریم نامعتبر (کدهای `frame_too_large`، `bad_envelope`، `unsupported_version`، `bad_header`، `mirrored_frame`، `bad_jpeg`، `bad_dimensions`) **اتصال را نمی‌بندد و سرور را از کار نمی‌اندازد**:
شمرده می‌شود (`frames_rejected_protocol`) و یک پیام `error` می‌گیرد (برای هر کد حداکثر هر نیم‌ثانیه یک‌بار). فقط وقتی `max_protocol_errors` فریم نامعتبر **پشت‌سرهم** برسد (شمارنده با اولین فریم پردازش‌شدهٔ سالم صفر می‌شود)، اتصال با `bad_request` بسته می‌شود.
خطای مدل برای یک فریم `inference_failed` است؛ اگر ۲۵ بار پشت‌سرهم تکرار شود اسکن با دلیل `inference_failed` نهایی و `interrupted` می‌شود.

خطاهایی که اتصال را می‌بندند ابتدا یک `error` با `"fatal": true` می‌فرستند؛ پیش از احراز هویت جز کد چیزی فاش نمی‌شود. کدهای بستن:

| کد | معنی |
|---|---|
| `1000` | پایان عادی (بعد از `scan_finished`) |
| `1011` | `internal_error` — خطای پیش‌بینی‌نشدهٔ سرور |
| `4400` | درخواست نامعتبر: `hello` نیست، پروتکل پشتیبانی نمی‌شود، JSON نادرست، فریم‌های نامعتبر پشت‌سرهم، یا `Host` غیرمجاز |
| `4401` | `bad_token` |
| `4403` | `bad_origin` |
| `4404` | `unknown_session` |
| `4408` | `hello_timeout` |
| `4409` | `camera_already_connected` |
| `4410` | `session_closed` یا `pairing_expired` |
| `4413` | پیام متنی بزرگ‌تر از `max_text_message_bytes` |
| `4429` | `rate_limited` — تلاش ناموفق زیاد یا سیل پیام متنی (بیش از `max_text_per_second` در ثانیه، با رگباری تا دو برابر) |

خطاهای غیر کشنده (`consent_required`، `scan_mismatch`، `busy`، `model_unavailable`، `not_scanning`، `bad_request` برای نوع پیام ناشناخته) فقط یک `error` می‌آورند و اتصال می‌ماند.
**قطع اتصال گوشی** (بستن، قطع Wi-Fi، خاموشی) هنگام `scanning` اسکن را با دلیل `camera_disconnected` به `interrupted` می‌برد؛ دادهٔ معتبر (دست‌کم یک نمای روبه‌رو) نگه داشته و نهایی می‌شود، وگرنه بدون نتیجه ثبت می‌شود. سرور هرگز از کار نمی‌افتد.
اگر در `scanning` به مدت `frame_timeout_s` هیچ فریمی نرسد، اسکن با دلیل `frame_timeout` `interrupted` می‌شود.

## 9. WebSocket داشبورد `/ws/dashboard/{session_id}`

**احراز هویت:** کوکی نشست یا هدر `X-Admin-Key`، و فقط هم‌مبدأ. بدون احراز هویت دست‌دادن پیش از پذیرش بسته می‌شود (کد `4401`؛ مرورگر آن را HTTP 403 می‌بیند). نشست ناشناخته `4404`.
هر داشبورد صندوق خروجی مخصوص خودش دارد؛ پیام‌های «زنده» ادغام می‌شوند (آخرینش می‌ماند) تا مرورگر کند فقط تعداد به‌روزرسانی کمتر ببیند و اسکن یا سرور کند نشود. اگر مرورگر آن‌قدر عقب بیفتد که پیام‌های ترتیبی از `512` بگذرد، اتصال با `1013` بسته می‌شود.

**سرور ← داشبورد:**

| پیام | معنی |
|---|---|
| `snapshot` | اولین پیام: `{type, scan, live: {guidance, metrics} \| null, server_time, preview_enabled}`. برای اسکنی که دیگر زنده نیست فقط یک `snapshot` ایستا می‌آید و اتصال با `1000` بسته می‌شود |
| `scan_update` | `{type, scan}` — با هر تغییر وضعیت، اتصال/قطع دوربین یا ثبت رضایت |
| `guidance` | `{type, scan_id, guidance}` — هر بار که راهنما عوض شد (بخش ۸.۳) |
| `frame` | `{type, scan_id, frame_id, received_at, face_detected, landmark_count, pose, quality, latency_ms, inference_ms, image: {width, height}, overlay}` — زنده، آخرینش می‌ماند |
| (باینری) | پیش‌نمایش کوچک (JPEG، عرض ≤ ۴۸۰ px، کیفیت ۶۰، حداکثر `preview_max_fps` در ثانیه) در **همان envelope** فریم با `seq = frame_id`؛ فقط اگر `preview_to_dashboard` روشن باشد |
| `metrics` | `{type, scan_id, metrics}` — حدود هر نیم‌ثانیه (و هر ثانیه حتی بدون فریم) |
| `error` | `{type, code, message}` برای فرمان ناپذیرفته |
| `pong` | `{type, t, server_time}` |

**`overlay`**: نقطه‌های روی تصویر برای رسم، یا `null` (چهره نیست یا پیش‌نمایش خاموش):
`{"coordinate_space": "image_normalized", "unit": "fraction_of_image", "scale": 10000, "points": [x0, y0, x1, y1, …]}` — عددهای **صحیح**؛ هر مقدار را بر `scale` تقسیم کنید تا کسری از عرض/ارتفاع تصویر (۰ تا ۱) شود. تصویر هرگز آینه‌ای نیست؛ آینه‌کردن فقط انتخاب نمایشی داشبورد است.

**`metrics`** (همان شیء `live.metrics` در `snapshot`):
```json
{"elapsed_s": 12.5, "fps_in": 9.8, "fps_processed": 9.1,
 "latency_ms": {"last": 41.2, "p50": 38.0, "p95": 55.3}, "inference_ms": {"last": 22.0, "avg": 21.4, "p95": 30.1},
 "bytes_per_s": 412000, "queue": {"max_waiting_allowed": 1, "waiting": 0, "max_waiting_observed": 1},
 "totals": {"frames_received": 122, "frames_processed": 114, "frames_dropped": 8, "frames_rejected_protocol": 0,
            "frames_face_detected": 110, "frames_eligible": 80, "inference_errors": 0},
 "drop_ratio": 0.0656}
```
FPS ورودی/پردازش‌شده، تأخیر (آخرین، میانه، صدک ۹۵ روی ۳۰۰ فریم اخیر)، فریم‌های دورریخته‌شده و عمق صف همیشه برای اپراتور دیدنی‌اند (معیار پذیرش §35.1). نرخ‌ها روی پنجرهٔ `5` ثانیه‌ای حساب می‌شوند.

**داشبورد ← سرور (متنی):**

| فرمان | اثر |
|---|---|
| `{"type":"stop_scan"}` | نهایی‌کردن اسکن (نتیجهٔ جاری نگه داشته می‌شود)؛ به پایان نهایی‌سازی صبر نمی‌کند — وضعیت از `scan_update` می‌آید |
| `{"type":"cancel_scan"}` | دورریختن اسکن |
| `{"type":"skip_stage"}` | رد کردن مرحلهٔ **اختیاری** جاری؛ مرحلهٔ اجباری رد نمی‌شود (بی‌اثر) |
| `{"type":"restart_stage"}` | شروع دوبارهٔ مرحلهٔ جاری |
| `{"type":"ping","t":…}` | `pong` |

فرمان ناشناخته `error` با `unknown_command`؛ `skip_stage`/`restart_stage` بیرون از `scanning` با `not_scanning`. داشبورد هرگز باینری نمی‌فرستد (نادیده گرفته می‌شود). فرمان‌ها هم مثل پیام‌های گوشی سقف نرخ و اندازه دارند: بیش از `max_text_per_second` پیام در ثانیه اتصال را با `4429` می‌بندد و پیام بزرگ‌تر از `max_text_message_bytes` با `4413`؛ JSON نامعتبر فقط یک `error` با `bad_json` می‌گیرد و اتصال می‌ماند.

## 10. قالب باینری فریم (نسخهٔ ۱)

فریم گوشی و پیش‌نمایش داشبورد هر دو در یک قالب‌اند. همهٔ عددهای چندبایتی **little-endian** هستند:

| بایت | اندازه | فیلد |
|---|---|---|
| 0 | 2 | جادو: `46 53` (`"FS"`) |
| 2 | 1 | نسخهٔ envelope: `1` |
| 3 | 1 | نوع: `1` = فریم JPEG |
| 4 | 4 | `uint32` طول سرایند (`header_len`)، بین ۱ و `2048` |
| 8 | `header_len` | سرایند JSON (UTF-8) |
| 8+`header_len` | بقیه | بایت‌های JPEG |

سرایند: `{"seq": int ≥ 0, "t_ms": عدد|null, "w": int, "h": int, "mirrored": false, "orient": 0}`

- `seq` شمارندهٔ خودِ فرستنده است و فقط برای `ack`/شارش به کار می‌رود؛ `t_ms` ساعت فرستنده است و **فقط اطلاعاتی** — سرور زمان را خودش می‌زند.
- `w` و `h` اختیاری‌اند، ولی اگر بیایند باید با ابعاد خودِ JPEG (خوانده‌شده از SOF) برابر باشند.
- `mirrored` باید `false` یا نبودنی باشد؛ `true` رد می‌شود چون چپ و راستِ نقاط بی‌صدا برعکس می‌شد. تصویر همیشه همان‌طور که دوربین داده فرستاده می‌شود.
- `orient` فعلاً رزرو (`0`) و نادیده گرفته می‌شود.
- JPEG باید با `FF D8 FF` شروع و با `FF D9` تمام شود (صفرهای انتهایی تحمل می‌شوند)؛ حداقل و حداکثر ضلع `min_dimension` و `max_dimension`، و `w × h ≤ 16 000 000`؛ کل پیام ≤ `max_frame_bytes`.
- بردار طلایی دو زبانه: `tests/golden/frame_envelope_v1.bin` و `.json`؛ هم `backend/tests/test_protocol.py` و هم `frontend/tests/envelope.test.ts` آن را بررسی می‌کنند تا دو پیاده‌سازی (Python و TypeScript) از هم جدا نشوند.

## 11. چرخهٔ عمر اسکن

```
waiting_for_camera ──start_scan──► scanning ──پایان──► processing ──► completed | interrupted | failed
        │                              │
        ├──► expired  (عمر کد تمام شد)  └──► cancelled (دورریخته شد؛ چیزی نوشته نمی‌شود)
        └──► cancelled
```

| وضعیت | معنی |
|---|---|
| `waiting_for_camera` | ساخته شده و منتظر گوشی؛ لینک فعال است |
| `scanning` | فریم‌ها در حال پردازش‌اند |
| `processing` | نهایی‌سازی (ترکیب، اندازه‌گیری، نوشتن فایل‌ها) |
| `completed` | همهٔ مرحله‌ها تمام شد (`guidance.finished`) و نتیجه نوشته شد |
| `interrupted` | کار قبل از پایان قطع شد؛ هر داده‌ای که معتبر بود نگه داشته می‌شود |
| `failed` | نهایی‌سازی نشد (مثلاً نمای روبه‌رو هرگز گرفته نشد، یا خطای پیش‌بینی‌نشده) |
| `cancelled` | کاربر دور ریخت |
| `expired` | پیش از اتصال گوشی عمر کد تمام شد |

**علت‌های پایان‌یافتن (`end_reason`) و نتیجه‌شان:**

| `end_reason` | وضعیت نتیجه |
|---|---|
| `completed` | `completed` |
| `stopped_by_user` | `completed` (اگر مرحله‌های اجباری کامل نبودند کیفیت حداکثر `limited` است)؛ اگر هیچ نمای روبه‌رویی نبود `failed` با `error.code = no_front_view` |
| `camera_disconnected`، `frame_timeout`، `max_duration`، `server_shutdown`، `inference_failed` | `interrupted` (با نتیجه اگر دست‌کم یک نمای روبه‌رو داشتیم، وگرنه `has_results: false` و `error.code = no_front_view`) |
| `server_restarted` | `interrupted` بدون نتیجه؛ پس از راه‌اندازی دوبارهٔ سرور، اسکن‌های `scanning`/`processing` این‌گونه بسته می‌شوند (داده در حافظه بود و از دست رفته) و `waiting_for_camera` ها `expired` می‌شوند |
| `cancelled`، `expired` | همان‌ها؛ بدون نتیجه |

`status` بسته با `manifest.status` (فقط `completed` یا `interrupted`) و `scan.json` ← `interruption.reason` هم‌خوان است (فرهنگ داده‌ها §5). با خاموش‌شدن مرتب سرور، اسکن در جریان با `server_shutdown` نهایی می‌شود و چیزی نیمه‌نوشته نمی‌ماند.

## 12. حدها و مقدارهای پیش‌فرض

مقدارها از `backend/app/config.py` می‌آیند (نقطهٔ شروع؛ باید روی دستگاه واقعی تنظیم شوند) و در هر `scan.json` ← `thresholds` ثبت می‌شوند. ستون اول همان نام فیلد است.
تست قرارداد این جدول‌ها را با کد مقایسه می‌کند.

### حدهای سرور (`Limits`)
| فیلد | مقدار | یادداشت |
|---|---|---|
| `max_frame_bytes` | `2097152` | ۲ MiB؛ بزرگ‌تر `frame_too_large` |
| `min_dimension` | `160` | کوچک‌ترین ضلع مجاز فریم (px) |
| `max_dimension` | `4096` | بزرگ‌ترین ضلع مجاز فریم (px) |
| `max_text_message_bytes` | `65536` | پیام متنی WebSocket |
| `max_json_body_bytes` | `65536` | بدنهٔ JSON در REST |
| `max_scans_listed` | `200` | سقف `limit` در فهرست اسکن‌ها |
| `pair_code_ttl_s` | `900` | عمر کد اتصال (۱۵ دقیقه) |
| `pair_attempts_per_minute` | `8` | تلاش ناموفق توکن در دقیقه برای هر نشانی |
| `login_attempts_per_minute` | `8` | تلاش ناموفق کلید مدیر در دقیقه برای هر نشانی |
| `session_ttl_s` | `43200` | عمر کوکی نشست (۱۲ ساعت) |
| `hello_timeout_s` | `10.0` | مهلت رسیدن `hello` |
| `frame_timeout_s` | `15.0` | بی‌فریمی که اسکن را `interrupted` می‌کند |
| `max_scan_s` | `600.0` | سقف مدت اسکن (توقف ایمنی) |
| `max_active_scans` | `2` | اسکن‌های همزمانِ `scanning`/`processing` |
| `max_protocol_errors` | `40` | فریم نامعتبرِ پشت‌سرهم تا بستن اتصال |
| `max_text_per_second` | `40` | پیام متنی در ثانیه (رگبار تا دو برابر) |

### پیش‌فرض دوربین (`CaptureDefaults`) — به گوشی در `config` و `hello_ack` داده می‌شود
| فیلد | مقدار | یادداشت |
|---|---|---|
| `width` | `1280` | عرض درخواستی (`requested_resolution = 1280x720`؛ مقدار واقعی را مرورگر می‌گوید و ثبت می‌شود) |
| `height` | `720` | ارتفاع درخواستی |
| `capture_fps` | `15` | نرخ درخواستی دوربین |
| `send_fps` | `10` | سقف نرخ ارسال |
| `jpeg_quality` | `0.75` | کیفیت JPEG |
| `max_in_flight` | `1` | فریم بی‌تأییدِ همزمان در گوشی |
| `max_queue` | `1` | فریم منتظرِ پردازش در سرور |

ثابت‌های دیگر: سرایند envelope ≤ `2048` بایت؛ ابعاد ≤ `16 000 000` پیکسل؛ پیش‌نمایش داشبورد عرض ۴۸۰ px با کیفیت ۶۰؛ `preview_max_fps = 6`؛ پایان اسکن پس از ۲۵ خطای مدلِ پشت‌سرهم.

## 13. سازگاری و نسخه‌گذاری

- `hello.protocol` باید دقیقاً با نسخهٔ سرور برابر باشد؛ نسخهٔ ناسازگار `4400` می‌گیرد. تغییر ناسازگار (حذف یا معنی‌تغییر فیلد) نسخهٔ پروتکل و envelope را بالا می‌برد؛ افزودن فیلد اختیاری نه.
- **مصرف‌کننده‌ها باید فیلدهای ناشناخته را نادیده بگیرند** (هم در REST و هم در پیام‌های WebSocket).
- نسخهٔ envelope جدا از نسخهٔ پروتکل است (`unsupported_version` برای فریم).
- نسخهٔ متن رضایت `policy_version` است؛ تغییرش صفحهٔ گوشی را وادار می‌کند رضایت را دوباره بگیرد (`policy_version_mismatch`).
- قالب فایل‌های بسته و طرح‌های JSON نسخهٔ جدا دارند؛ جزئیاتش در [DATA_DICTIONARY.md](DATA_DICTIONARY.md) §14 است.
