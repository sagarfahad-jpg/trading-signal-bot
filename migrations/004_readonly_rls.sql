-- ============================================================================
-- 004 — قراءة فقط بالمفتاح العام (publishable = دور anon) للمختبر والداشبورد (2026-12-17)
-- يُنفَّذ يدوياً في Supabase SQL editor (المالك)، خطوة بخطوة بالترتيب.
--
-- ما يفعله: سياسات SELECT فقط لدور anon على الجداول التي يقرؤها المختبر والداشبورد.
-- ما لا يفعله: لا INSERT/UPDATE/DELETE لأحد، لا يشغّل RLS ولا يطفئه، لا يمس المفتاح السري.
-- البوت يكتب بالمفتاح السري (service_role يتجاوز RLS) — لا يتأثر.
--
-- لماذا لا يشغّل RLS هنا: لو كان RLS مطفأً على signals أو bot_config أو my_trades والداشبورد
-- يكتب بالمفتاح العام (أزرار الإيقاف والخروج)، فتشغيله يكسر أزرار الداشبورد. الخطوة 1 تبيّن
-- الحالة أولاً؛ تشغيله قرار منفصل بعد قراءتها.
-- ============================================================================

-- ── الخطوة 1 — فحص (قراءة فقط): حالة RLS والسياسات الموجودة ─────────────────────
select c.relname as table_name, c.relrowsecurity as rls_enabled
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'public'
  and c.relname in ('signals', 'talaria_events', 'bot_config', 'my_trades')
order by 1;

select tablename, policyname, roles, cmd, qual
from pg_policies
where schemaname = 'public'
  and tablename in ('signals', 'talaria_events', 'bot_config', 'my_trades')
order by 1, 2;

-- لو أظهر الاستعلام الأول أقل من 4 جداول: احذف أسطر الجدول الغائب من الخطوة 2 قبل تنفيذها.
-- مفاتيح bot_config الموجودة (للتأكد أن لا سرّ فيها قبل فتح القراءة):
select key from public.bot_config order by key;


-- ── الخطوة 2 — السياسات (قراءة فقط) ───────────────────────────────────────────
begin;

grant select on public.signals, public.talaria_events, public.bot_config, public.my_trades to anon;

-- signals: إشارات البوت ونتائجها (الداشبورد + المختبر)
drop policy if exists "readonly_anon_select" on public.signals;
create policy "readonly_anon_select" on public.signals
  for select to anon using (true);

-- talaria_events: سجل حالات تالاريا المرسلة والصامتة (المختبر)
drop policy if exists "readonly_anon_select" on public.talaria_events;
create policy "readonly_anon_select" on public.talaria_events
  for select to anon using (true);

-- bot_config: المفاتيح المعروفة من الكود فقط — أي مفتاح آخر يبقى محجوباً
drop policy if exists "readonly_anon_select" on public.bot_config;
create policy "readonly_anon_select" on public.bot_config
  for select to anon using (
    key in ('strategy', 'bot_paused', 'disabled_assets', 'max_contract_cost', 'max_daily_loss_r',
            'min_score', 'shadow_gate', 'talaria_symbols', 'account_size')
  );

-- my_trades: صفقات المالك اليدوية (الداشبورد يقرؤها)
drop policy if exists "readonly_anon_select" on public.my_trades;
create policy "readonly_anon_select" on public.my_trades
  for select to anon using (true);

commit;

notify pgrst, 'reload schema';


-- ── الخطوة 3 — تحقّق: يجب أن تظهر 4 سياسات، كلها cmd = SELECT و roles = {anon} ────
select tablename, policyname, roles, cmd
from pg_policies
where schemaname = 'public' and policyname = 'readonly_anon_select'
order by 1;

-- الرجوع (إن لزم):
-- drop policy if exists "readonly_anon_select" on public.signals;
-- drop policy if exists "readonly_anon_select" on public.talaria_events;
-- drop policy if exists "readonly_anon_select" on public.bot_config;
-- drop policy if exists "readonly_anon_select" on public.my_trades;
