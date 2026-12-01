-- Test (ändert nichts dauerhaft: am Ende wird absichtlich alles zurückgerollt)
do $$
declare g uuid; q uuid; ok_two boolean := false; blocked_second boolean := false; blocked_three boolean := false;
begin
  insert into public.games (title, slug, game_type, engine_type)
    values ('TEST Quiz', 'test-quiz-' || substr(md5(random()::text), 1, 8), 'live_competition', 'quiz_engine') returning id into g;
  -- a) Frage mit 2 Antworten
  insert into public.quiz_questions (game_id, question_text, answer_count) values (g, 'TEST: 1 TB > 1 GB?', 2) returning id into q;
  insert into public.quiz_answers (question_id, answer_text, is_correct, sort_order) values (q, 'Richtig', true, 1), (q, 'Falsch', false, 2);
  ok_two := true;
  -- b) zweite richtige Antwort muss scheitern
  begin
    update public.quiz_answers set is_correct = true where question_id = q and sort_order = 2;
  exception when unique_violation then blocked_second := true;
  end;
  -- c) Antwortanzahl 3 muss scheitern
  begin
    insert into public.quiz_questions (game_id, question_text, answer_count) values (g, 'TEST', 3);
  exception when check_violation then blocked_three := true;
  end;
  raise exception 'TESTERGEBNIS (wird zurückgerollt) – 2 Antworten möglich: %, zweite richtige blockiert: %, Anzahl 3 blockiert: %',
    ok_two, blocked_second, blocked_three;
end $$;
