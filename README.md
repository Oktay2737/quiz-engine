# Quiz Engine

Live-Quiz für den Unterricht (wie Kahoot): Die Lehrkraft startet ein Quiz, die Schülerinnen und Schüler treten mit PIN und Spitzname bei und antworten auf Handy, Tablet oder PC. Basiert auf dem Spiel Mülltrennung.

## Start

Python 3, keine zusätzlichen Pakete.

- Lokal: `python server.py --lan`
- Render: Web Service, Runtime Python 3, Build Command `echo Ready`, Start Command `python server.py`
- Umgebungsvariable `ADMIN_KEY`: langes, zufälliges, geheimes Passwort. Niemals in GitHub speichern.
- Optional `GITHUB_TOKEN`: Fine-grained Token mit Schreibrecht (Contents: Read and write) nur für dieses Repository. Damit speichert der Fragen-Editor dauerhaft in GitHub. Ohne Token gelten Änderungen nur bis zum nächsten Neustart.
- Optional `PUBLIC_URL`: Adresse des Dienstes (Standard `https://quiz-engine.onrender.com`), wird für den Beitritt über LernArena gebraucht.

- Optional `TEACHER_KEY`: Passwort für Kolleginnen und Kollegen. Damit können sie spielen, aber keine Fragen ändern.

Lehrkraft mit Editor: `/lehrer?key=ADMIN_KEY` · Kollegen: `/lehrer?key=TEACHER_KEY` · Schüler: `/schueler`

Jeder Aufruf eines Lehrerlinks öffnet einen eigenen Spielraum mit eigener PIN. Mehrere Klassen können gleichzeitig spielen (getestet: 3 Klassen × 30 Schüler).

## Fragen bearbeiten

Im Lehrerbereich: **Fragen ansehen / bearbeiten** oder **Neues Quiz**. Gespeichert wird in `quizze/` im Repository (Commit mit `[skip render]`, der Server startet dabei nicht neu).

## Teilnehmer freigeben

Neue Teilnehmer erscheinen bei der Lehrkraft unter **Wartet auf Freigabe**. ✓ lässt zu, ✗ lehnt ab. Abgelehnte Schüler sehen einen Hinweis und können einen anderen Spitznamen wählen. Spitznamen: 2 bis 16 Buchstaben oder Ziffern, keine Emojis.

## Eigenes Quiz als Datei anlegen

Eine Datei `quizze/<name>.json` anlegen:

```json
{
  "titel": "Bits, Speicher und Netzwerke",
  "klasse": "5",
  "fragen": [
    {"frage": "Wie viele Bits sind 1 Byte?", "antworten": ["8", "2", "10", "100"], "richtig": 0},
    {"frage": "Was zeigt das Bild?", "antworten": ["Router", "Maus"], "richtig": 0, "bild": "router.png"}
  ]
}
```

- 2 bis 4 Antworten pro Frage, `richtig` ist die Nummer der richtigen Antwort (ab 0).
- Die Antworten werden im Spiel automatisch gemischt.
- Bilder (optional) liegen in `quizze/bilder/` (png, jpg, webp, svg).
- Nach dem Hochladen startet Render neu und das Quiz erscheint in der Auswahl.

## Hinweise

- Der Spielstand liegt nur im Arbeitsspeicher und geht bei einem Neustart verloren.
- Schüler, die die Verbindung verlieren, können mit demselben Spitznamen wieder beitreten. Ihre Punkte bleiben erhalten.
- Für Schülernamen bitte Pseudonyme verwenden.

## Weiterentwicklung

Plan für die LernArena (Supabase, eigene Quizze pro Lehrkraft, Quiz-Formular mit KI): [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md)
