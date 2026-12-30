-- ============================================================================
-- 005 — تفاعلات المالك (👍/👎) على رسائل الإشارات — بطاقة المختبر 006 (2026-12-18)
-- يُنفَّذ يدوياً في Supabase SQL editor (المالك)، مرة واحدة، قبل دمج الـ PR أو بعده مباشرة.
--
-- ما يفعله: جدولان جديدان فقط.
--   tg_signal_messages : رقم رسالة كل إشارة في تيليجرام ← الإشارة والحدث (يكتبه البوت بعد الإرسال)
--   tg_reactions       : كل تغيّر في تفاعل المالك على رسالة، بوقته من تيليجرام (يكتبه مستمع الأوامر)
-- ما لا يفعله: لا يمس signals ولا talaria_events ولا أي جدول موجود.
--
-- الأمان: RLS مفعّل على الجدولين من أول لحظة. البوت يكتب بالمفتاح السري (يتجاوز RLS).
-- المفتاح العام (anon) يقرأ فقط — لا إدراج ولا تعديل ولا حذف.
-- لو نُفّذ مرتين لا يضر (if not exists / drop policy if exists).
-- ============================================================================

begin;

create table if not exists public.tg_signal_messages (
  id          bigserial primary key,
  chat_id     bigint      not null,
  message_id  bigint      not null,
  tg_date     timestamptz not null,               -- وقت الرسالة بساعة تيليجرام (نفس ساعة وقت التفاعل)
  signal_id   bigint,                             -- signals.id (بلا FK: الأرشفة تحذف signals)
  event_id    bigint,                             -- talaria_events.id
  symbol      text,
  setup       text,
  created_at  timestamptz not null default now(),
  unique (chat_id, message_id)
);

create table if not exists public.tg_reactions (
  id          bigserial primary key,
  update_id   bigint      not null unique,        -- إعادة تسليم التحديث لا تكرّر الصف
  chat_id     bigint      not null,
  message_id  bigint      not null,
  user_id     bigint      not null,               -- المالك فقط (البوت يفلتر بـ TELEGRAM_OWNER_ID)
  new_emojis  text[]      not null default '{}',  -- الحالة بعد التغيير ('{}' = أزال تفاعله)
  old_emojis  text[]      not null default '{}',
  reacted_at  timestamptz not null,               -- وقت التغيير من تيليجرام
  received_at timestamptz not null default now()
);

create index if not exists tg_reactions_msg_idx on public.tg_reactions (chat_id, message_id, reacted_at);

alter table public.tg_signal_messages enable row level security;
alter table public.tg_reactions       enable row level security;

revoke insert, update, delete, truncate on public.tg_signal_messages, public.tg_reactions from anon, authenticated;
grant select on public.tg_signal_messages, public.tg_reactions to anon;

drop policy if exists "readonly_anon_select" on public.tg_signal_messages;
create policy "readonly_anon_select" on public.tg_signal_messages
  for select to anon using (true);

drop policy if exists "readonly_anon_select" on public.tg_reactions;
create policy "readonly_anon_select" on public.tg_reactions
  for select to anon using (true);

commit;

-- ── تحقق (قراءة فقط): لازم يطلع الجدولان و rls_enabled = true ────────────────
select c.relname as table_name, c.relrowsecurity as rls_enabled
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'public' and c.relname in ('tg_signal_messages', 'tg_reactions')
order by 1;
