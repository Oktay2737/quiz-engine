# Quiz Engine

Live-Quiz für den Unterricht (wie Kahoot): Die Lehrkraft startet ein Quiz, die Schülerinnen und Schüler treten mit PIN und Spitzname bei und antworten auf Handy, Tablet oder PC. Basiert auf dem Spiel Mülltrennung.

## Start

Python 3, keine zusätzlichen Pakete.

- Lokal: `python server.py --lan`
- Render: Web Service, Runtime Python 3, Build Command `echo Ready`, Start Command `python server.py`
- Umgebungsvariable `ADMIN_KEY`: langes, zufälliges, geheimes Passwort. Niemals in GitHub speichern.
- Optional `PUBLIC_URL`: Adresse des Dienstes (Standard `https://quiz-engine.onrender.com`), wird für den Beitritt über LernArena gebraucht.

Lehrkraft: `/lehrer?key=DEIN_ADMIN_KEY` · Schüler: `/schueler`

## Eigenes Quiz anlegen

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
