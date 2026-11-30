# Quiz Engine – Architektur und Weg in die LernArena

Stand: 30.11.2026 (korrigiert nach Abgleich mit LernArena DEV) · Version der Quiz Engine: v1 (Render, Repository `Oktay2737/quiz-engine`)

Dieses Dokument beschreibt, was die Quiz Engine heute kann, was für die LernArena geändert werden muss und wie Lehrkräfte später Quizze mit einem Formular und KI erstellen. Es ist die Grundlage für **Phase VII (Universal Quiz Engine)**, **Phase VIII (Quiz Creator)**, **Phase XI (lehrereigene Spiele)** und **Phase XII (Inhalt, Recht, KI-Prüfung)** des LernArena-Masterplans V2.6.

---

## 1. Ist-Zustand (v1)

| Bereich | Heute | Für die LernArena geeignet? |
|---|---|---|
| Spielablauf (Räume, PIN, Timer, Punkte, Rangliste, Pause, Neustart) | `server.py`, Zustand im Arbeitsspeicher | Ja, bleibt |
| Teilnehmer-Freigabe durch die Lehrkraft | vorhanden | Ja, bleibt |
| Eigener Raum pro Lehrkraft | vorhanden (`ADMIN_KEY`, `TEACHER_KEY`, `/launch`) | Ja, bleibt |
| LernArena-Anmeldung (Supabase-Token, `teacher_profiles.approved`) | `/launch`, `/resolve-pin` vorhanden | Ja, bleibt |
| Oberfläche, Klänge, Hintergründe | `static/spiel.html` | Ja, bleibt |
| **Speicherort der Quizze** | JSON-Dateien in `quizze/`, Editor schreibt per GitHub-Token | **Nein** |
| **Rechte** | ein gemeinsames Editor-Passwort, keine Eigentümer | **Nein** |

**Folgerung:** Die Spiel-Engine kann weiterverwendet werden. Ausgetauscht wird nur die Datenschicht: Quizze kommen aus Supabase statt aus Dateien, Rechte kommen aus der Anmeldung statt aus einem Passwort.

---

## 2. Zielbild

```
Lehrkraft (LernArena, angemeldet)
   │  Quiz anlegen / bearbeiten / löschen  ──►  Supabase: quizzes (RLS: nur Eigentümer)
   │  Quiz starten (quiz_id)               ──►  Quiz Engine /launch  ──► liest Quiz per RPC
   ▼
Quiz Engine (Render)  ◄── Schüler: PIN oder QR, Spitzname, Freigabe durch Lehrkraft
```

- Quizze liegen in Supabase. Jedes Quiz hat genau eine Eigentümerin bzw. einen Eigentümer.
- Nur der Eigentümer darf ändern und löschen. Andere freigegebene Lehrkräfte dürfen geteilte Quizze **spielen** und **kopieren**, aber nicht ändern.
- Die Quiz Engine speichert nichts dauerhaft. Sie bekommt beim Start eine Kopie des Quiz (Momentaufnahme). Änderungen während eines laufenden Spiels wirken erst beim nächsten Start.

---

## 3. Datenmodell – vorhandene Tabellen in LernArena DEV nutzen

**Korrektur (30.11.2026):** Die DEV-Datenbank (`vtpcakapdamdvxdlgjwi`) enthält bereits passende Tabellen. Es wird **keine** neue Tabelle `quizzes` angelegt. Ein Quiz ist ein Eintrag in `games` mit `engine_type = 'quiz_engine'`.

| Tabelle | Inhalt | Bemerkung |
|---|---|---|
| `games` | Titel, Slug, Beschreibung, `game_type`, `engine_type`, `status` (draft/published/archived), `active`, `created_by` | Eigentümer = `created_by` |
| `quiz_questions` | `game_id`, `difficulty`, `question_text`, `question_image_url`, `explanation`, `answer_count` (4/6/8), `time_seconds`, `points`, `sort_order`, `active` | eine Zeile pro Frage |
| `quiz_answers` | `question_id`, `answer_text`, `answer_image_url`, `is_correct`, `sort_order` (1–8) | eine Zeile pro Antwort |
| `quiz_settings` | Standardzeit, Fragenanzahl, Ergebniszeit, Mischen, Musik, Speed-Bonus, Nachzügler | eine Zeile pro Quiz |
| `game_subjects`, `game_grades`, `game_countries`, `game_languages` | Zuordnungen | mehrere möglich |
| `active_rooms` | laufende Räume mit PIN, Lehrkraft, Heartbeat, Ablaufzeit | für zentralen PIN-Beitritt |
| `media_assets` | Bilder mit Lizenz und Quelle | für Fragen- und Antwortbilder |

### Abgleich mit der Quiz Engine v1

| Thema | Datenbank | Quiz Engine v1 | Anpassung |
|---|---|---|---|
| Antworten pro Frage | `answer_count` 4, 6 oder 8 | 2–4 | Engine: 6 und 8 Kacheln ergänzen; Frage mit 2 Antworten (Richtig/Falsch) in der DB erlauben oder als 4 speichern – **Entscheidung nötig** |
| Mehrere richtige Antworten | `is_correct` pro Antwort möglich | genau eine | Prüfung „genau eine richtige Antwort“ per Constraint/Trigger oder Engine erweitern – **Entscheidung nötig** |
| Zeit pro Frage | `time_seconds` je Frage, sonst `quiz_settings` | eine Zeit pro Spiel | Engine übernimmt Zeit je Frage |
| Punkte | `points` je Frage, Speed-Bonus in Settings | 500–1000 je nach Zeit | Engine: `points` als Höchstwert, Bonus nach Setting |
| Schwierigkeit | `difficulty` je Frage, `active_rooms.difficulty` | keine | Engine filtert Fragen nach gewählter Schwierigkeit |
| Erklärung | `explanation` | keine | nach der Auflösung anzeigen |
| Bilder | URLs in Frage und Antwort | Datei in `quizze/bilder` | Engine zeigt URLs aus Supabase Storage |

### Fehlende RLS-Regeln für lehrereigene Quizze (Phase XI)

Heute dürfen nur Administratoren in `games`, `quiz_questions`, `quiz_answers`, `quiz_settings` schreiben. Lehrkräfte lesen nur veröffentlichte Spiele. Ergänzt werden müssen (Entwurf, erst in DEV testen):

```sql
-- Hilfsfunktion: freigegebene Lehrkraft
create or replace function public.is_approved_teacher() returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from teacher_profiles where id = auth.uid() and approved = true)
$$;

-- games: eigene Quiz-Spiele lesen, anlegen, ändern, löschen
create policy "Teachers read own games" on public.games for select
  using (created_by = auth.uid());
create policy "Teachers create own quiz games" on public.games for insert
  with check (created_by = auth.uid() and public.is_approved_teacher()
              and engine_type = 'quiz_engine' and status = 'draft');
create policy "Teachers update own games" on public.games for update
  using (created_by = auth.uid()) with check (created_by = auth.uid());
create policy "Teachers delete own games" on public.games for delete
  using (created_by = auth.uid());

-- quiz_questions / quiz_answers / quiz_settings: Zugriff über das Spiel des Eigentümers
create policy "Teachers manage own quiz questions" on public.quiz_questions for all
  using (exists (select 1 from games g where g.id = game_id and g.created_by = auth.uid()))
  with check (exists (select 1 from games g where g.id = game_id and g.created_by = auth.uid()));
-- quiz_answers analog über quiz_questions -> games; quiz_settings analog über games
```

- Veröffentlichen (`status = 'published'`) dürfen Lehrkräfte **nicht** selbst; das bleibt Administratoren vorbehalten (Phase XII). Ein Trigger verhindert, dass Lehrkräfte `status`, `active`, `required_plan` oder `created_by` ändern.
- Ändert der Eigentümer ein veröffentlichtes Quiz, fällt es per Trigger auf `draft` zurück, bis es erneut geprüft ist.
- Speichern eines ganzen Quiz (Fragen + Antworten) über eine RPC `save_own_quiz(p_game_id, p_quiz jsonb)`, damit alles in einer Transaktion passiert und die Engine-Regeln (genau eine richtige Antwort, Antwortanzahl) serverseitig geprüft werden.

### Laden durch die Quiz Engine

Die Engine bekommt **keinen** Service-Role-Schlüssel:

1. Die LernArena ruft `/launch` mit dem Supabase-Token der Lehrkraft und der `game_id` auf.
2. Die Engine ruft mit diesem Token eine RPC `get_quiz_for_play(p_game_id, p_difficulty)` auf. Sie liefert Fragen, Antworten und Einstellungen, wenn die Lehrkraft das Spiel lesen darf (eigenes Spiel oder veröffentlicht).
3. Die Engine trägt den Raum in `active_rooms` ein (PIN, Heartbeat), damit der zentrale PIN-Beitritt funktioniert.

## 4. Rechte im Überblick

| Aktion | Eigentümer | Andere freigegebene Lehrkraft | Schüler | Administrator |
|---|---|---|---|---|
| Quiz spielen | ✓ | ✓ (wenn geteilt und geprüft) | nur über PIN | ✓ |
| Quiz ändern | ✓ | – | – | nur Prüfstatus |
| Quiz löschen | ✓ | – | – | ✓ (Moderation) |
| Quiz kopieren | ✓ | ✓ (Kopie gehört dann ihr/ihm) | – | ✓ |
| Teilnehmer freigeben | Lehrkraft des Raums | Lehrkraft des Raums | – | – |

---

## 5. Quiz Creator (Phase VIII)

### 5.1 Wege zum Quiz

1. **Editor:** Fragen direkt eingeben (wie heute „Fragen ansehen / bearbeiten“).
2. **Import:** Excel, CSV, JSON mit Import-Vorschau (neu / geändert / Fehler, Farben wie in der Übersetzungsverwaltung).
3. **KI-Formular, kostenloser Weg (zuerst umsetzen):** Formular erzeugt einen Prompt, die Lehrkraft fügt ihn in ChatGPT oder Claude ein und kopiert die Antwort zurück.
4. **KI-Formular, direkter Weg (später):** Die Seite ruft selbst eine KI-API auf.

Bei Weg 3 und 4 öffnet sich das Ergebnis **immer zuerst im Editor**. Gespeichert wird erst, wenn die Lehrkraft geprüft hat. Status danach: `draft`.

### 5.2 Formularfelder

| Feld | Art | Pflicht |
|---|---|---|
| Thema | Text, z. B. „Bits und Bytes“ | ja |
| Fach, Klassenstufe | Auswahl aus LernArena-Daten | ja |
| Sprache des Inhalts | Auswahl, Standard Deutsch | ja |
| Anzahl Fragen | 5 / 10 / 15 / 20 / 30 | ja |
| Schwierigkeit | leicht / mittel / schwer / gemischt | ja |
| Sprachniveau | z. B. A2, B1, B2 | nein |
| Antwortanzahl | 2 / 3 / 4 | ja |
| Lernziele oder Lehrplanbezug | Text | nein |
| Quelltext | Text einfügen oder Datei (z. B. Arbeitsblatt) | nein |
| Was vermeiden? | Text | nein |

### 5.3 Prompt-Vorlage (Weg 3)

```
Erstelle ein Quiz als JSON für Schülerinnen und Schüler.
Thema: {thema}
Fach: {fach}, Klassenstufe: {klasse}
Sprache: {sprache}, Sprachniveau: {niveau}
Anzahl Fragen: {anzahl}, Schwierigkeit: {schwierigkeit}
Antworten pro Frage: {antwortanzahl}, genau eine ist richtig.
Lernziele: {lernziele}
Nutze nur diesen Text als Quelle (falls vorhanden): {quelltext}

Regeln:
- Kurze, klare Fragen (höchstens 20 Wörter), altersgerecht, keine Fangfragen.
- Falsche Antworten müssen plausibel, aber eindeutig falsch sein.
- Keine echten Namen von Personen, keine Gewalt, keine sensiblen Themen.
- Antworte NUR mit JSON in genau diesem Format, ohne weiteren Text:
{"titel": "...", "fragen": [{"frage": "...", "antworten": ["...", "..."], "richtig": 0}]}
```

### 5.4 Prüfung der KI-Antwort (Server)

1. JSON lesen. Bei Fehlern: verständliche Meldung („Die Antwort ist kein gültiges Quiz. Bitte erneut versuchen.“).
2. Format prüfen wie `validate_quiz`: Fragetext vorhanden, Antwortanzahl passend zu `answer_count`, genau eine richtige.
3. Doppelte Fragen und doppelte Antworten markieren.
4. Länge begrenzen (Frage 300, Antwort 120 Zeichen).
5. Ergebnis im Editor anzeigen, Auffälligkeiten orange markieren.

### 5.5 Direkter KI-Weg (Weg 4, später)

- API-Schlüssel nur auf dem Server (Umgebungsvariable), nie im Browser.
- Begrenzung pro Lehrkraft (z. B. 10 Erzeugungen pro Tag) und gesamt pro Monat, damit die Kosten planbar bleiben.
- Protokoll: wer, wann, wie viele Fragen (ohne Quelltext zu speichern).
- Quelltexte von Lehrkräften nicht dauerhaft speichern (Datenschutz).
- Kosten vor der Einführung mit aktuellen Preisen des Anbieters berechnen.

---

## 6. Inhalt, Recht und Kinderschutz (Phase XII)

- KI-Prüfung ist eine Hilfe, keine rechtliche Garantie. Verantwortlich bleibt die Lehrkraft, die das Quiz speichert, und bei geteilten Quizzen die Administrator-Freigabe.
- Beim Teilen: Lizenzerklärung, AGB-Zustimmung, Bestätigung, dass Bilder und Texte genutzt werden dürfen.
- Schüler-Spitznamen: Freigabe durch die Lehrkraft (vorhanden). v1 erlaubt 2–16 Zeichen; der LernArena-Plan sieht 2–12 vor – beim Umzug angleichen.
- Keine echten Schülernamen nötig, keine Speicherung von Spielständen über das Spiel hinaus.

---

## 7. Umzugsplan

| Schritt | Inhalt | Phase |
|---|---|---|
| 1 | Entscheidungen klären (2 Antworten, mehrere richtige), RLS-Regeln, Schutz-Trigger, RPCs `get_quiz_for_play` und `save_own_quiz` in **DEV**, Sicherheitstests (Eigentümer, Fremde, Schüler, anonym) | VII |
| 2 | Quiz Engine: `/launch` nimmt `quiz_id`, lädt per RPC; Dateien in `quizze/` bleiben als Fallback für lokale Tests | VII |
| 3 | Vorhandene JSON-Quizze einmalig in `games`/`quiz_questions`/`quiz_answers` importieren (Eigentümer: Oktay Öztürk) | VII |
| 4 | LernArena-Oberfläche: Meine Quizze (anlegen, bearbeiten, löschen, kopieren, teilen) | VIII / XI |
| 5 | Import (Excel, CSV, JSON) mit Vorschau | VIII |
| 6 | KI-Formular, kostenloser Weg | VIII |
| 7 | Prüf- und Freigabeablauf für geteilte Quizze | XII |
| 8 | Optional: direkter KI-Weg mit Limits | VIII / XII |
| 9 | Editor-Passwort (`ADMIN_KEY`) und GitHub-Speicherung abschalten | XIII |

Bis Schritt 9 läuft die heutige Version unverändert weiter.
