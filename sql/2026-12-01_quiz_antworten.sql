-- LernArena DEV · Quiz-Antworten: 2 Antworten erlaubt, genau eine richtige Antwort
-- Nur in DEV (vtpcakapdamdvxdlgjwi) ausführen.
begin;

-- Vorprüfung: Gibt es schon Fragen mit mehr als einer richtigen Antwort?
do $$
begin
  if exists (select 1 from public.quiz_answers group by question_id having count(*) filter (where is_correct) > 1) then
    raise exception 'Abbruch: Es gibt Fragen mit mehreren richtigen Antworten. Bitte zuerst bereinigen.';
  end if;
end $$;

-- 1) Antwortanzahl: 2, 4, 6 oder 8
alter table public.quiz_questions drop constraint quiz_questions_answer_count_check;
alter table public.quiz_questions add constraint quiz_questions_answer_count_check
  check (answer_count = any (array[2, 4, 6, 8]));

-- 2) Höchstens eine richtige Antwort pro Frage
create unique index if not exists quiz_answers_one_correct_per_question
  on public.quiz_answers (question_id) where is_correct;

commit;
