# Quiz Engine – Architektur und Weg in die LernArena

Stand: 30.11.2026 · Version der Quiz Engine: v1 (Render, Repository `Oktay2737/quiz-engine`)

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

## 3. Datenmodell (Entwurf für Supabase)

Die Fragen werden als `jsonb` im Quiz gespeichert. Ein Quiz wird immer als Ganzes geladen und gespeichert, deshalb ist eine eigene Fragentabelle nicht nötig. Das Format entspricht 1:1 den heutigen JSON-Dateien, so dass die Migration einfach bleibt.

```sql
create table public.quizzes (
  id            uuid primary key default gen_random_uuid(),
  owner_id      uuid not null references auth.users(id) on delete cascade,
  title         text not null check (char_length(title) between 1 and 80),
  content_lang  text not null default 'de',          -- Sprache des Inhalts (unabhängig von der Oberfläche)
  country_code  text references public.countries(code),
  questions     jsonb not null,                      -- [{frage, antworten[], richtig, bild?}]
  visibility    text not null default 'private'
                check (visibility in ('private','shared','public')),
  review_status text not null default 'draft'
                check (review_status in ('draft','pending','approved','rejected')),
  source        text not null default 'manual'
                check (source in ('manual','import','ai_prompt','ai_api')),
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  constraint questions_is_array check (jsonb_typeof(questions) = 'array'),
  constraint questions_limit check (jsonb_array_length(questions) between 1 and 200)
);

-- Zuordnungen wie bei anderen Spielen (mehrere möglich, ohne Duplikate)
create table public.quiz_assignments (
  quiz_id       uuid references public.quizzes(id) on delete cascade,
  subject_id    uuid references public.subjects(id),
  grade_id      uuid references public.grades(id),
  topic_id      uuid,
  primary key (quiz_id, subject_id, grade_id)
);
```

Hinweis: Tabellen- und Spaltennamen für `countries`, `subjects`, `grades` müssen an die vorhandene LernArena-Datenbank angepasst werden.

### Format einer Frage

```json
{ "frage": "Wie viele Bits sind 1 Byte?", "antworten": ["8", "2", "10", "100"], "richtig": 0, "bild": null }
```

- v1 erlaubt 2–4 Antworten. Der LernArena-Plan sieht 2–9 vor. Die Engine-Oberfläche (Farben, Formen) muss dafür erweitert werden.
- Mehrsprachige Inhalte: zunächst ein Quiz pro Inhaltssprache (`content_lang`). Übersetzte Fassungen als eigene Quizze mit Verweis (`translation_of`) sind später möglich.

### RLS-Regeln (Entwurf)

```sql
alter table public.quizzes enable row level security;

-- Lesen: eigene Quizze immer; geteilte/öffentliche nur für freigegebene Lehrkräfte und nur, wenn geprüft
create policy quizzes_select on public.quizzes for select using (
  owner_id = auth.uid()
  or (visibility in ('shared','public') and review_status = 'approved' and public.is_approved_teacher())
);

-- Anlegen: nur freigegebene Lehrkräfte, nur für sich selbst
create policy quizzes_insert on public.quizzes for insert with check (
  owner_id = auth.uid() and public.is_approved_teacher()
);

-- Ändern und Löschen: nur der Eigentümer
create policy quizzes_update on public.quizzes for update
  using (owner_id = auth.uid()) with check (owner_id = auth.uid());
create policy quizzes_delete on public.quizzes for delete using (owner_id = auth.uid());
```

- `public.is_approved_teacher()` ist eine `security definer`-Funktion, die `teacher_profiles.approved` prüft (wie heute in `/launch`).
- Ändert der Eigentümer ein geteiltes Quiz, wird `review_status` wieder auf `pending` gesetzt (Trigger), damit geänderte Inhalte erneut geprüft werden.
- Administratoren bekommen eigene Policies für Prüfung und Freigabe (Phase XII).

### Laden durch die Quiz Engine

Die Engine bekommt **keinen** Service-Role-Schlüssel. Stattdessen:

1. Die LernArena ruft `/launch` mit dem Supabase-Token der Lehrkraft und der `quiz_id` auf.
2. Die Engine ruft mit diesem Token eine RPC `get_quiz_for_play(quiz_id)` auf. Die RLS-Regeln entscheiden, ob die Lehrkraft das Quiz lesen darf.
3. Die Engine prüft das Format (wie heute `validate_quiz`) und legt den Raum an.

---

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
2. Format prüfen wie `validate_quiz`: Fragetext vorhanden, 2–4 (später 2–9) Antworten, genau eine richtige.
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
| 1 | Tabellen `quizzes`, `quiz_assignments`, RLS, RPC `get_quiz_for_play` in **DEV** anlegen, Sicherheitstests (Eigentümer, Fremde, Schüler, anonym) | VII |
| 2 | Quiz Engine: `/launch` nimmt `quiz_id`, lädt per RPC; Dateien in `quizze/` bleiben als Fallback für lokale Tests | VII |
| 3 | Vorhandene JSON-Quizze einmalig importieren (Eigentümer: Oktay Öztürk) | VII |
| 4 | LernArena-Oberfläche: Meine Quizze (anlegen, bearbeiten, löschen, kopieren, teilen) | VIII / XI |
| 5 | Import (Excel, CSV, JSON) mit Vorschau | VIII |
| 6 | KI-Formular, kostenloser Weg | VIII |
| 7 | Prüf- und Freigabeablauf für geteilte Quizze | XII |
| 8 | Optional: direkter KI-Weg mit Limits | VIII / XII |
| 9 | Editor-Passwort (`ADMIN_KEY`) und GitHub-Speicherung abschalten | XIII |

Bis Schritt 9 läuft die heutige Version unverändert weiter.
