-- ============================================================================
-- 003 — استراتيجية تالاريا: سجل الأحداث + مفتاح الاستراتيجية (2026-11-28)
-- يُنفَّذ يدوياً في Supabase SQL editor (المالك). جدول جديد فقط — لا يمس جدول signals
-- ولا shadow_watches. البوت يكتب بالمفتاح السري (sb_secret، دور service_role — يتجاوز RLS).
-- RLS مفعّل بلا سياسات = المفتاح العام محجوب عن الجدول.
--
-- ترتيب النشر: أي الترتيبين يصح.
--   • الكود أولاً: يبقى البوت على الاستراتيجية القديمة حتى تُنفَّذ هذه الهجرة.
--   • الهجرة أولاً: الكود القديم يتجاهل المفتاح، والجديد يبدأ على تالاريا من أول تشغيل.
-- آخر سطر في هذا الملف يضع strategy = 'talaria': من لحظتها (خلال دقيقتين) يتوقف المسح
-- القديم وتبدأ إشارات تالاريا. الرجوع: update public.bot_config set value='legacy' where key='strategy';
-- ============================================================================

create table if not exists public.talaria_events (
  id                    bigserial primary key,

  -- الحدث: صف واحد لكل (رمز، جلسة، حالة، اتجاه) — المرسَل وغير المرسَل
  symbol                text not null,
  session_date          date not null,              -- تاريخ جلسة نيويورك
  setup                 text not null,              -- 4.1 | 4.2 | 3.1 | TRAP | S2 | S3
  direction             text not null,              -- call | put
  label                 text,                       -- وسم المؤشر على الشارت (3.1▲ · IB▲½ · S2▼ · trap▲ …)
  trigger_ts            timestamptz not null,       -- إغلاق شمعة الزناد
  minutes_from_open     integer,                    -- دقائق من 9:30 حتى إغلاق شمعة الزناد
  state                 text not null default 'new',-- new | sent | shadow
  reason                text,                       -- سبب عدم الإرسال: against_bias | late | not_narrow | against_compass
                                                    -- | not_wide | no_context | no_room | stale | after_cutoff | paused | loss_limit
                                                    -- | correlated | open_signal | target_passed | stop_passed | drift
                                                    -- | contract_cost | no_price | send_failed
                                                    -- (وعلى صف sent: save_failed = الرسالة خرجت وصف signals لم يُحفظ)
  size                  text,                       -- full | half (قاعدة الحجم ※) — NULL لما لا يُرسل

  -- قراءة الافتتاح لحظة الحدث
  day_type              text,                       -- IN_NARROW | IN_NORMAL | IN_WIDE | OUT_FILL | OUT_MID | OUT_NOFADE | NA
  day_tag               text,                       -- وسم اليوم في المؤشر
  bias                  integer,                    -- اتجاه اليوم: 1 | -1 | 0
  c_dir                 integer,                    -- البوصلة
  col_ok                boolean,
  in_day                boolean,
  rr                    numeric,                    -- RANGE = نطاق الأمس ÷ متوسط 14 جلسة
  gr                    numeric,                    -- GAP
  g_dir                 integer,
  or_r                  numeric,                    -- نطاق OR ÷ المتوسط
  ib_r                  numeric,                    -- نطاق IB ÷ المتوسط (NULL قبل 10:30)
  avg_range             numeric,
  day_open              numeric,
  y_high                numeric,
  y_low                 numeric,
  y_close               numeric,

  -- خطة الصفقة على السهم
  entry_ref             numeric,                    -- إغلاق شمعة الزناد
  stop_kind             text,                       -- close (إغلاق عائد) | price (لمس)
  stop_level            numeric,
  stop_tf               integer,                    -- دقائق شمعة الحكم للوقف بالإغلاق
  hard_stop             numeric,                    -- مرجع المخاطرة = وحدة R (خلف الذيل · الجهة الثانية · منتصف الأمس)
  hard_touch            boolean,                    -- هل لمسه يُخرج الصفقة؟ false في 4.1 و S2 (وقفهما إغلاق عائد فقط)
  t1                    numeric,
  t2                    numeric,
  unit                  numeric,                    -- حجم الصندوق المرجعي (OR · IB · نطاق الأمس)
  reach                 numeric,                    -- المسافة المرسومة من حافة الزناد إلى T1 (لقاعدة «بقي ثلثها على الأقل»)
  rr_plan               numeric,

  -- الإرسال (للحالة sent)
  signal_id             bigint,                     -- signals.id (بلا FK: archive_and_clear_signals يحذف signals)
  detected_at           timestamptz,
  sent_at               timestamptz,
  lag_sec               integer,                    -- من إغلاق الشمعة حتى إرسال الرسالة
  price_at_send         numeric,                    -- آخر صفقة لحظة الإرسال
  drift_u               numeric,                    -- ما هرب به السعر قبل الإرسال، بوحدة الصندوق (+ مع الصفقة)
  expiry                text,
  strike                numeric,
  entry_option_price    numeric,
  is_scalp              boolean,
  vix                   numeric,

  -- أسعار العقد «ماذا لو» بعد الخروج (تُلتقط حيّاً، للمرسَل فقط)
  opt_at_t2             numeric,                    -- سعر العقد حين بلغ السعر T2 بعد الخروج عند T1
  t2_seen_at            timestamptz,
  opt_at_t1_after_stop  numeric,                    -- سعر العقد حين بلغ السعر T1 بعد أن ضُرب الوقف
  t1_after_stop_seen_at timestamptz,
  opt_at_eod            numeric,                    -- سعر العقد قبل نهاية الجلسة بربع ساعة

  -- النتيجة على السهم (تُحسب من شموع 5m بعد نهاية الجلسة — للمرسَل وغير المرسَل)
  settled               boolean not null default false,
  settled_at            timestamptz,
  u_status              text,                       -- hit_t1 | stopped | time_exit | no_room (لا مسافة إلى T1: لا صفقة) | no_data
  u_exit_reason         text,                       -- t1 | price_stop | hard_stop | close_stop | eod
  u_exit_price          numeric,
  u_exit_time           timestamptz,
  u_minutes             integer,
  u_r                   numeric,                    -- النتيجة بالـ R
  mfe_u                 numeric,                    -- أقصى حركة مع الصفقة قبل الخروج (بوحدة الصندوق)
  mae_u                 numeric,                    -- أقصى حركة ضدها قبل الخروج
  t1_any                boolean,                    -- لُمس T1 في أي وقت حتى نهاية الجلسة (للمقارنة بأرقام الدورة)
  t2_any                boolean,
  hard_any              boolean,                    -- بلغ السعر مرجع المخاطرة في أي وقت (في 4.1: زيارة الضفة الثانية)
  t2_after_t1           boolean,                    -- بعد الهدف: هل بلغ T2؟
  ext_after_t1_u        numeric,                    -- بعد الهدف: كم كمّل (بوحدة الصندوق)
  t1_after_stop         boolean,                    -- بعد الوقف: هل رجع وبلغ الهدف؟ (وقف مبكر)
  adv_after_stop_u      numeric,                    -- بعد الوقف: كم كمّل ضد الصفقة
  fav_after_stop_u      numeric,                    -- بعد الوقف: كم ارتد معها
  eod_close             numeric,
  eod_r                 numeric,                    -- لو بقيت الصفقة حتى آخر شمعة

  notes                 jsonb,
  created_at            timestamptz not null default now(),
  updated_at            timestamptz not null default now()
);

-- مانع الازدواج: الحالة الواحدة تُسجَّل مرة واحدة في الجلسة لكل اتجاه
create unique index if not exists talaria_events_dedupe_idx
  on public.talaria_events (symbol, session_date, setup, direction);
create index if not exists talaria_events_date_idx    on public.talaria_events (session_date desc);
create index if not exists talaria_events_state_idx   on public.talaria_events (state);
create index if not exists talaria_events_signal_idx  on public.talaria_events (signal_id);
create index if not exists talaria_events_pending_idx on public.talaria_events (session_date) where not settled;

alter table public.talaria_events enable row level security;

comment on table public.talaria_events is
  'سجل استراتيجية تالاريا: كل حالة من الحالات الست تظهر على أي رمز — المرسَل منها (state=sent، مرتبط بـ signals عبر signal_id) وغير المرسَل (state=shadow مع reason). النتيجة على السهم تُحسب من الشموع بعد نهاية الجلسة لكل الصفوف.';

-- تحديث ذاكرة مخطط PostgREST فوراً
notify pgrst, 'reload schema';

-- تحقّق بعد التنفيذ: يجب أن يعيد صفاً واحداً فيه عدد الأعمدة (77)
select count(*) as talaria_events_columns
from information_schema.columns
where table_schema = 'public' and table_name = 'talaria_events';

-- ── المفتاح: من هنا يبدأ البوت على تالاريا ويتوقف المسح القديم ──────────────────
-- (لا يغيّر قيمة موجودة: لو رجعت يدوياً إلى 'legacy' فإعادة تنفيذ الملف لا تقلبها)
insert into public.bot_config (key, value, updated_at)
select 'strategy', 'talaria', now()
where not exists (select 1 from public.bot_config where key = 'strategy');

select key, value from public.bot_config where key = 'strategy';
