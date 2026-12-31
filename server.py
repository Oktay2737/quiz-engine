"""Quiz Engine – Live-Quiz für den Unterricht.

Basiert auf dem Mülltrennung-Spiel. Python 3, keine zusätzlichen Pakete.
Lokal:  python server.py --lan
Render: Start Command `python server.py`, Umgebungsvariable ADMIN_KEY setzen.
"""
from contextlib import contextmanager
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote, quote
from pathlib import Path
import json, time, secrets, threading, argparse, random, os, re, uuid, base64, unicodedata, hashlib
from collections import OrderedDict
from datetime import datetime, timezone

p = argparse.ArgumentParser(); p.add_argument('--lan', action='store_true'); args = p.parse_args()
BASE = Path(__file__).parent

# ---------------------------------------------------------------- Quizze laden
QUIZ_DIR = BASE / 'quizze'
IMAGE_DIR = QUIZ_DIR / 'bilder'
STUFEN = ('leicht', 'mittel', 'schwer')
LEVELS = ('gemischt',) + STUFEN
IMAGE_NAME = re.compile(r'^[A-Za-z0-9_.-]{1,80}\.(png|jpg|jpeg|webp|svg)$')
DD_TYPES = ('zuordnen', 'sortieren', 'paare', 'luecke')   # Drag-and-Drop-Fragen (Format quiz-engine/2); luecke = Lückentext
GAP_RE = re.compile(r'\[([^\[\]]*)\]')

def gap_parts(text):
    """Lückentext zerlegen: 'A [x] B [y] C' -> (['A ', ' B ', ' C'], ['x', 'y'])."""
    parts, words, pos = [], [], 0
    for m in GAP_RE.finditer(text):
        parts.append(text[pos:m.start()]); words.append(' '.join(m.group(1).split())); pos = m.end()
    parts.append(text[pos:])
    return parts, words

def parse_dd(typ, d, image=None):
    """Prüft die Daten einer Drag-and-Drop-Frage. Gibt die bereinigten Daten zurück oder None.
    image(name) liefert den internen Bildnamen oder None."""
    image = image or (lambda b: b if isinstance(b, str) and IMAGE_NAME.match(b) and (IMAGE_DIR / b).is_file() else None)
    txt = lambda x: ' '.join(str(x).split())[:60] if isinstance(x, (str, int, float)) else ''
    if not isinstance(d, dict): return None
    if typ == 'zuordnen':
        cats = [txt(c) for c in (d.get('kategorien') or [])]
        cards = []
        for k in d.get('karten') or []:
            if not isinstance(k, dict): return None
            c = k.get('kategorie')
            if type(c) != int or not 0 <= c < len(cats): return None
            cards.append({'text': txt(k.get('text')), 'bild': image(k.get('bild')), 'kategorie': c})
        if not 2 <= len(cats) <= 3 or not all(cats) or len(set(c.casefold() for c in cats)) != len(cats): return None
        if not 3 <= len(cards) <= 6 or not all(k['text'] for k in cards): return None
        if len({(k['text'].casefold(), k['bild']) for k in cards}) != len(cards): return None
        if any(not any(k['kategorie'] == i for k in cards) for i in range(len(cats))): return None
        return {'kategorien': cats, 'karten': cards}
    if typ == 'sortieren':
        cards = [{'text': txt(k.get('text') if isinstance(k, dict) else k), 'bild': image(k.get('bild')) if isinstance(k, dict) else None}
                 for k in (d.get('karten') or [])]
        if not 3 <= len(cards) <= 5 or not all(k['text'] for k in cards): return None
        if len({k['text'].casefold() for k in cards}) != len(cards): return None
        return {'karten': cards}
    if typ == 'paare':
        pairs = []
        for x in d.get('paare') or []:
            if not isinstance(x, (list, tuple)) or len(x) != 2: return None
            pairs.append((txt(x[0]), txt(x[1])))
        if not 3 <= len(pairs) <= 4 or not all(a and b for a, b in pairs): return None
        if len({a.casefold() for a, _ in pairs}) != len(pairs) or len({b.casefold() for _, b in pairs}) != len(pairs): return None
        return {'paare': pairs}
    if typ == 'luecke':
        t = ' '.join(str(d.get('text') or '').split())
        if not t or len(t) > 300: return None
        if '[' in GAP_RE.sub('', t) or ']' in GAP_RE.sub('', t): return None
        parts, words = gap_parts(t)
        if not 3 <= len(words) <= 6 or not all(0 < len(w) <= 30 for w in words): return None
        if len(''.join(parts).strip()) < 5: return None
        return {'text': t, 'luecken': words}
    return None


EG_TYPE = 'eingabe'   # Eingabefrage: Zahl oder Text eintippen
MF_TYPE = 'mehrfach'  # Mehrfachauswahl: 3–8 Antworten, mindestens 2 richtig, mindestens 1 falsch; Punkte nur, wenn alles stimmt

def parse_mf(antworten, richtig):
    """Prüft eine Mehrfachauswahl. Gibt (antworten, sortierte richtige Indizes) oder None zurück."""
    if not isinstance(antworten, list) or not isinstance(richtig, list): return None
    a = [str(x).strip()[:120] for x in antworten]
    if not 3 <= len(a) <= 8 or not all(a) or len({x.casefold() for x in a}) != len(a): return None
    if not all(type(r) == int and 0 <= r < len(a) for r in richtig): return None
    r = sorted(set(richtig))
    if len(r) != len(richtig) or not 2 <= len(r) <= len(a) - 1: return None
    return a, r

def eg_num(x):
    """Zahl aus einer Lösung (Datei/LernArena) als float, sonst None."""
    try:
        t = str(x).replace(' ', '').replace('\u00a0', '').replace(',', '.')
        return float(t) if re.fullmatch(r'-?\d{1,15}(\.\d{1,10})?', t) else None
    except (TypeError, ValueError): return None

def parse_eg(d):
    """Prüft die Daten einer Eingabefrage: art 'zahl' oder 'text', 1–5 Lösungen, Toleranz (nur Zahl), Einheit (optional)."""
    if not isinstance(d, dict): return None
    art = str(d.get('art') or 'zahl').strip().lower()
    if art not in ('zahl', 'text'): return None
    sol = d.get('loesungen') if isinstance(d.get('loesungen'), list) else ([d['loesung']] if 'loesung' in d else [])
    sol = [' '.join(str(x).split())[:40] for x in sol if isinstance(x, (str, int, float)) and str(x).strip()]
    if not 1 <= len(sol) <= 5: return None
    if art == 'zahl':
        nums = [eg_num(x) for x in sol]
        if any(n is None for n in nums): return None
        try: tol = abs(float(str(d.get('toleranz') or 0).replace(',', '.')))
        except ValueError: return None
    else: nums, tol = None, 0
    einheit = ' '.join(str(d.get('einheit') or '').split())[:12]
    return {'art': art, 'loesungen': sol, 'zahlen': nums, 'toleranz': tol, 'einheit': einheit}

def eg_norm_text(t):
    t = unicodedata.normalize('NFKC', str(t)).casefold()
    t = t.replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
    t = ' '.join(t.split()).strip(' .!?"\'„“”«»')
    return t

def eg_candidates(raw, einheit=''):
    """Mögliche Zahlen aus einer Schülereingabe. Komma und Punkt werden als Dezimal- oder Tausendertrennzeichen versucht."""
    t = unicodedata.normalize('NFKC', str(raw)).strip()
    if einheit and t.casefold().endswith(einheit.casefold()): t = t[:-len(einheit)]
    t = re.sub(r'[\s\u00a0\'’]', '', t).rstrip('.')
    t = re.sub(r'[A-Za-zÄÖÜäöüß%€$]+$', '', t)
    if not re.fullmatch(r'[-+]?[\d.,]+', t or 'x'): return []
    out = set()
    def add(x):
        try:
            if re.fullmatch(r'[-+]?\d+(\.\d+)?', x): out.add(float(x))
        except ValueError: pass
    if ',' in t and '.' in t:
        dec = ',' if t.rfind(',') > t.rfind('.') else '.'; th = '.' if dec == ',' else ','
        add(t.replace(th, '').replace(dec, '.'))
    elif ',' in t or '.' in t:
        sep = ',' if ',' in t else '.'
        if re.fullmatch(r'[-+]?\d{1,3}(\%s\d{3})+' % sep, t): add(t.replace(sep, ''))   # Tausendertrennzeichen
        if t.count(sep) == 1: add(t.replace(sep, '.'))                                     # Dezimaltrennzeichen
    else: add(t)
    return list(out)

def eg_check(q, ans):
    """True, wenn die Eingabe zu einer Lösung passt."""
    e = q['eg']
    if not isinstance(ans, str) or not ans.strip(): return False
    if e['art'] == 'text':
        a = eg_norm_text(ans); u = eg_norm_text(e['einheit']) if e['einheit'] else ''
        if u and a.endswith(' ' + u): a = a[:-len(u) - 1]
        return any(a == eg_norm_text(x) for x in e['loesungen'])
    tol = e['toleranz']
    return any(abs(c - z) <= tol + 1e-9 * max(1, abs(z)) for c in eg_candidates(ans, e['einheit']) for z in e['zahlen'])

def eg_show(q):
    """Erste Lösung zum Anzeigen (Zahl mit Dezimalkomma) samt Einheit."""
    e = q['eg']; t = e['loesungen'][0]
    if e['art'] == 'zahl': t = t.replace('.', ',')
    return (t + ' ' + e['einheit']).strip()

def eg_stats(q):
    right = wrong = none = 0; wrongs = {}
    for v in players.values():
        if v.get('waiting') or not v.get('ok') or v.get('solo'): continue
        if v['answer'] is None: none += 1
        elif eg_check(q, v['answer']): right += 1
        else:
            wrong += 1; k = ' '.join(str(v['answer']).split())[:40]; wrongs[k.casefold()] = (wrongs.get(k.casefold(), (k, 0))[0], wrongs.get(k.casefold(), (k, 0))[1] + 1)
    top = sorted(wrongs.values(), key=lambda x: -x[1])[:3]
    return {'right': right, 'wrong': wrong, 'none': none, 'total': right + wrong + none, 'top': top}

def load_quizzes():
    """Liest alle quizze/*.json und prüft das Format. Fehlerhafte Fragen werden mit Hinweis übersprungen."""
    out = {}
    for f in sorted(QUIZ_DIR.glob('*.json')):
        try:
            data = json.loads(f.read_text(encoding='utf8'))
        except ValueError as e:
            print(f'FEHLER in {f.name}: {e}', flush=True); continue
        fragen = []
        for i, q in enumerate(data.get('fragen', []), 1):
            if q.get('typ') == EG_TYPE:
                eg = parse_eg(q); bild = q.get('bild') if isinstance(q.get('bild'), str) and IMAGE_NAME.match(q['bild']) else None
                if eg and isinstance(q.get('frage'), str) and q['frage'].strip():
                    fragen.append({'typ': EG_TYPE, 'eg': eg, 'frage': q['frage'].strip(), 'antworten': [], 'richtig': None, 'bild': bild,
                                   'stufe': q.get('stufe') if q.get('stufe') in STUFEN else None})
                else: print(f'Hinweis: {f.name}, Frage {i} (eingabe) hat ein ungültiges Format und wird übersprungen.', flush=True)
                continue
            if q.get('typ') == MF_TYPE:
                mf = parse_mf(q.get('antworten'), q.get('richtig'))
                bild = q.get('bild') if isinstance(q.get('bild'), str) and IMAGE_NAME.match(q['bild']) else None
                if mf and isinstance(q.get('frage'), str) and q['frage'].strip():
                    fragen.append({'typ': MF_TYPE, 'frage': q['frage'].strip(), 'antworten': mf[0], 'richtig': mf[1], 'bild': bild,
                                   'stufe': q.get('stufe') if q.get('stufe') in STUFEN else None})
                else: print(f'Hinweis: {f.name}, Frage {i} (mehrfach) hat ein ungültiges Format und wird übersprungen.', flush=True)
                continue
            if q.get('typ') in DD_TYPES:
                dd = parse_dd(q['typ'], q)
                bild = q.get('bild') if isinstance(q.get('bild'), str) and IMAGE_NAME.match(q['bild']) else None
                if dd and isinstance(q.get('frage'), str) and q['frage'].strip():
                    fragen.append({'typ': q['typ'], 'dd': dd, 'frage': q['frage'].strip(), 'antworten': [], 'richtig': None, 'bild': bild,
                                   'stufe': q.get('stufe') if q.get('stufe') in STUFEN else None})
                else: print(f'Hinweis: {f.name}, Frage {i} ({q["typ"]}) hat ein ungültiges Format und wird übersprungen.', flush=True)
                continue
            ok = (isinstance(q.get('frage'), str) and q['frage'].strip()
                  and isinstance(q.get('antworten'), list) and 2 <= len(q['antworten']) <= 8
                  and all(isinstance(a, str) and a.strip() for a in q['antworten'])
                  and isinstance(q.get('richtig'), int) and 0 <= q['richtig'] < len(q['antworten'])
                  and (q.get('bild') is None or (isinstance(q['bild'], str) and IMAGE_NAME.match(q['bild']))))
            if ok:
                fragen.append({'frage': q['frage'].strip(), 'antworten': [a.strip() for a in q['antworten']],
                               'richtig': q['richtig'], 'bild': q.get('bild'),
                               'stufe': q.get('stufe') if q.get('stufe') in STUFEN else None})
            else:
                print(f'Hinweis: {f.name}, Frage {i} hat ein ungültiges Format und wird übersprungen.', flush=True)
        if fragen:
            out[f.stem] = {'titel': str(data.get('titel') or f.stem), 'klasse': str(data.get('klasse') or ''), 'fragen': fragen}
    return out

def validate_quiz(data):
    """Prüft ein Quiz aus dem Editor. Gibt das bereinigte Quiz zurück oder wirft ValueError."""
    if not isinstance(data, dict): raise ValueError('Ungültiges Spiel.')
    titel = str(data.get('titel') or '').strip()[:80]; klasse = str(data.get('klasse') or '').strip()[:10]
    if not titel: raise ValueError('Bitte einen Titel eingeben.')
    fragen = []
    for i, q in enumerate(data.get('fragen') or [], 1):
        frage = str(q.get('frage') or '').strip()[:300]
        antworten = [str(a).strip()[:120] for a in (q.get('antworten') or [])][:4]
        richtig = q.get('richtig')
        if not frage: raise ValueError(f'Frage {i}: Der Fragetext fehlt.')
        if not isinstance(richtig, int) or not 0 <= richtig < len(antworten) or not antworten[richtig]:
            raise ValueError(f'Frage {i}: Bitte die richtige Antwort markieren.')
        keep = [j for j, a in enumerate(antworten) if a]
        if len(keep) < 2: raise ValueError(f'Frage {i}: Mindestens zwei Antworten eingeben.')
        bild = q.get('bild') or None
        if bild is not None and not (isinstance(bild, str) and IMAGE_NAME.match(bild)): bild = None
        stufe = q.get('stufe') if q.get('stufe') in STUFEN else None
        fragen.append({'frage': frage, 'antworten': [antworten[j] for j in keep], 'richtig': keep.index(richtig), 'bild': bild, 'stufe': stufe})
    if not fragen: raise ValueError('Das Spiel braucht mindestens eine Frage.')
    if len(fragen) > 200: raise ValueError('Höchstens 200 Fragen.')
    return {'titel': titel, 'klasse': klasse, 'fragen': fragen}

def quiz_id_from_title(titel):
    t = unicodedata.normalize('NFKD', titel.lower().replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss'))
    t = re.sub(r'[^a-z0-9]+', '_', t.encode('ascii', 'ignore').decode()).strip('_')[:50] or 'quiz'
    base, n = t, 2
    while t in QUIZZES: t = f'{base}_{n}'; n += 1
    return t

def quiz_file_content(q):
    out = {'titel': q['titel'], 'klasse': q['klasse'], 'fragen': []}
    for f in q['fragen']:
        if f.get('typ') == EG_TYPE:
            e = f['eg']; item = {'typ': EG_TYPE, 'frage': f['frage'], 'art': e['art'], 'loesungen': e['loesungen']}
            if e['art'] == 'zahl' and e['toleranz']: item['toleranz'] = e['toleranz']
            if e['einheit']: item['einheit'] = e['einheit']
            if f.get('bild'): item['bild'] = f['bild']
            if f.get('stufe'): item['stufe'] = f['stufe']
            out['fragen'].append(item); continue
        if f.get('typ') == MF_TYPE:
            item = {'typ': MF_TYPE, 'frage': f['frage'], 'antworten': f['antworten'], 'richtig': f['richtig']}
            if f.get('bild'): item['bild'] = f['bild']
            if f.get('stufe'): item['stufe'] = f['stufe']
            out['fragen'].append(item); continue
        if f.get('typ') in DD_TYPES:
            item = {'typ': f['typ'], 'frage': f['frage'], **{k: v for k, v in f['dd'].items()}}
            if f.get('bild'): item['bild'] = f['bild']
            if f.get('stufe'): item['stufe'] = f['stufe']
            out['fragen'].append(item); continue
        item = {'frage': f['frage'], 'antworten': f['antworten'], 'richtig': f['richtig']}
        if f.get('bild'): item['bild'] = f['bild']
        if f.get('stufe'): item['stufe'] = f['stufe']
        out['fragen'].append(item)
    return json.dumps(out, ensure_ascii=False, indent=1) + '\n'

GITHUB_TOKEN = os.environ.get('GITHUB_TOKEN', '').strip()
GITHUB_REPO = os.environ.get('GITHUB_REPO', 'Oktay2737/quiz-engine').strip()
GITHUB_BRANCH = os.environ.get('GITHUB_BRANCH', 'main').strip()
github_status = {}   # quiz_id -> letzter Speicherstatus

def save_to_github(quiz_id, content):
    """Schreibt quizze/<id>.json ins Repository. '[skip render]' verhindert einen Neustart des Servers."""
    path = f'quizze/{quiz_id}.json'; url = f'https://api.github.com/repos/{GITHUB_REPO}/contents/{path}'
    headers = {'Authorization': 'Bearer ' + GITHUB_TOKEN, 'Accept': 'application/vnd.github+json', 'User-Agent': 'quiz-engine'}
    sha = None
    try:
        with urlopen(Request(url + '?ref=' + GITHUB_BRANCH, headers=headers), timeout=15) as r: sha = json.load(r).get('sha')
    except HTTPError as e:
        if e.code != 404: raise
    body = {'message': f'Quiz {quiz_id} im Lehrer-Editor geändert [skip render]', 'branch': GITHUB_BRANCH,
            'content': base64.b64encode(content.encode('utf8')).decode()}
    if sha: body['sha'] = sha
    req = Request(url, data=json.dumps(body).encode(), headers={**headers, 'Content-Type': 'application/json'}, method='PUT')
    with urlopen(req, timeout=20) as r: r.read()

def persist_quiz(quiz_id):
    content = quiz_file_content(QUIZZES[quiz_id])
    try: (QUIZ_DIR / f'{quiz_id}.json').write_text(content, encoding='utf8')
    except OSError: pass
    if not GITHUB_TOKEN:
        github_status[quiz_id] = 'Gespeichert – aber nur bis zum nächsten Neustart (GITHUB_TOKEN fehlt).'; return
    github_status[quiz_id] = 'Wird in GitHub gespeichert …'
    def work():
        try: save_to_github(quiz_id, content); msg = 'Dauerhaft in GitHub gespeichert.'
        except HTTPError as e:
            msg = 'GitHub-Speichern fehlgeschlagen: ' + ('Token ungültig oder ohne Schreibrecht.' if e.code in (401, 403, 404) else f'Fehler {e.code}.') + ' Änderung gilt nur bis zum Neustart.'
        except Exception as e: msg = 'GitHub-Speichern fehlgeschlagen (' + (str(e) or e.__class__.__name__) + '). Änderung gilt nur bis zum Neustart.'
        with lock: github_status[quiz_id] = msg
        print(f'[{quiz_id}] {msg}', flush=True)
    threading.Thread(target=work, daemon=True).start()

QUIZZES = load_quizzes()
if not QUIZZES: raise SystemExit('Keine Quizdateien in quizze/ gefunden.')
FIRST_QUIZ = next(iter(QUIZZES))
COUNTS = (5, 10, 15, 20, 30, 0)          # 0 = alle Fragen
DURATIONS = (10, 15, 20, 30, 45, 60)
BOARD_MINUTES = (3, 5, 8, 10, 15, 20, 30)   # Tafelspiel als Wettbewerb: Spielzeit in Minuten
BOARD_MAX_BYTES = 2 * 1024 * 1024
BOARD_SCORE_RE = re.compile(r"lernarena['\"]?\s*:\s*['\"]score['\"]")   # Punkte-Meldung im Spiel (Protokoll v1)

# ---------------------------------------------------------------- Raumzustand
lock = threading.RLock()
pin = str(secrets.randbelow(900000) + 100000)
admin = os.environ.get('ADMIN_KEY') or secrets.token_urlsafe(24)   # Lehrkraft mit Fragen-Editor
TEACHER_KEY = os.environ.get('TEACHER_KEY', '').strip()            # Kolleginnen und Kollegen: nur spielen
ENTRY_KEYS = {admin: True, **({TEACHER_KEY: False} if TEACHER_KEY and TEACHER_KEY != admin else {})}
editor = False
board = None   # Tafelspiel-Wettbewerb: {'title', 'html'}; None = normales Quiz
own = {}   # raumeigene Quizze (aus LernArena geladen); leer = Quizze aus quizze/*.json
KICKED = {}   # Token -> Zeitpunkt: von der Lehrkraft entfernt (raumübergreifend)
CLOSED = {}   # Token -> Zeitpunkt: Lehrkraft hat den Tafelspiel-Wettbewerb verlassen (Schüler sieht „Spiel schließen“)
players = {}; rejected = {}; phase = 'lobby'; idx = 0; end = 0
quiz = FIRST_QUIZ; questions = []; duration = 20; roundid = 0; paused = False; frozen = 0; distribution = []
teacher_last_seen = None; teacher_active_at = None; teacher_left_at = None
SOLO = '__solo__'   # Platz der Lehrkraft im Solo-Test (nur über den Lehrerschlüssel erreichbar)
RESULT_TIME = 10; PLAYER_TIMEOUT = 15
TEACHER_TIMEOUT = 600   # Lehrkraft: 10 Minuten ohne echte Aktivität (in der Lobby und nach dem Spiel)
TEACHER_CLOSE_GRACE = 8; REJOIN_AFTER = 6
BOARD_CLOSE_GRACE = 30   # laufendes Tafelspiel: Lehrer-Tab geschlossen -> erst nach 30 s für alle beenden (F5 und Versehen sind kein Ende)
LOBBY_TIMEOUT = 60   # Warteraum: erst nach 60 s ohne Verbindung entfernen (langsame Schulrechner)
NAME_OK = re.compile(r'^[^\W_][\w .-]{0,10}[^\W_]$')   # 2–12 Zeichen

def nice_name(n):
    """Spitzname einheitlich schreiben: jeder Namensteil mit großem Anfangsbuchstaben, Rest klein (ali can -> Ali Can, ANNA-LENA -> Anna-Lena)."""
    def part(p):
        if not p: return p
        first = p[0].upper() if len(p[0].upper()) == 1 else p[0]
        rest = ''.join('i' if c == 'İ' else (c.lower() if len(c.lower()) == 1 else c) for c in p[1:])
        return first + rest
    return ''.join(x if x in (' ', '-', '.') else part(x) for x in re.split(r'([ .-])', n))
PAGE = (BASE / 'static' / 'spiel.html').read_text(encoding='utf8')
REPORT_PAGE = (BASE / 'static' / 'bericht.html').read_text(encoding='utf8')
# Avatare (selbst gezeichnete SVGs). Jeder Avatar darf in einem Raum nur einmal vergeben sein.
AVATARS = json.loads((BASE / 'static' / 'avatare.json').read_text(encoding='utf8'))
AVATAR_IDS = [a['id'] for a in AVATARS]
PAGE = PAGE.replace('/*AVATARE*/', 'const AVATARS=' + json.dumps(AVATARS, ensure_ascii=False) + ';')
import hashlib
BUILD = hashlib.sha1(PAGE.encode()).hexdigest()[:10]   # Version der Seite: alte, noch offene Seiten laden sich neu
PAGE = PAGE.replace('/*BUILD*/', 'const BUILD=' + json.dumps(BUILD) + ';')

# All room state is switched only while holding the shared lock.
ROOM_FIELDS = 'pin admin editor own board players rejected phase idx end quiz questions duration roundid paused frozen distribution teacher_last_seen teacher_active_at teacher_left_at report exam join_num'.split()
join_num = 0   # 0 = Spitzname; N > 0 = Schüler wählen eine Nummer 1..N (Prüfung immer mit Nummer, Datenschutz)
NUM_NAME = re.compile(r'^Nr\. (\d{2})$')
def num_name(n): return 'Nr. %02d' % n
exam = None   # Prüfung: siehe exam_new()
report = {}   # Bericht für die Lehrkraft: Ergebnis je Frage (nur im Speicher, solange der Raum offen ist)
MASTER_KEY = admin
rooms = {}
def snapshot(): return {k: globals()[k] for k in ROOM_FIELDS}
# Jeder Aufruf des Lehrerlinks (ADMIN_KEY oder TEACHER_KEY) öffnet einen eigenen Raum mit eigener PIN.
room_owners = {}; pending_rooms = {}; join_tickets = {}

# ---------------------------------------------------------------- LernArena-Anbindung
SELF_URL = os.environ.get('PUBLIC_URL', 'https://quiz-engine.onrender.com').rstrip('/')
# Jede LernArena-Umgebung hat ihr eigenes Supabase-Projekt. Öffentliche Schlüssel (publishable), keine Geheimnisse.
PROJECTS = {
    "https://oktay2737.github.io":       ("https://eafdgykgsjhprwekxljt.supabase.co", "sb_publishable_glL6IE7kCYevg074jT0RkA_PDEpCZgZ"),
    "https://lernarena.onrender.com":    ("https://eafdgykgsjhprwekxljt.supabase.co", "sb_publishable_glL6IE7kCYevg074jT0RkA_PDEpCZgZ"),
    "https://lernarena-dev.onrender.com": ("https://vtpcakapdamdvxdlgjwi.supabase.co", "sb_publishable_uV6GSm_eBZ3WOiDXOEj-gQ_LAywVL8k"),
}
ORIGINS = set(PROJECTS)

def approved_teacher(token, project):
    if not token or len(token) > 8192: return None
    base, key = project
    headers = {"apikey": key, "Authorization": "Bearer " + token}
    try:
        with urlopen(Request(base + "/auth/v1/user", headers=headers), timeout=10) as r: user = json.load(r)
        uid = str(uuid.UUID(user["id"]))
        if not user.get("email_confirmed_at"): return None
        with urlopen(Request(base + "/rest/v1/teacher_profiles?select=approved&id=eq." + uid, headers=headers), timeout=10) as r: rows = json.load(r)
        return uid if len(rows) == 1 and rows[0].get("approved") is True else None
    except (HTTPError, URLError, ValueError, KeyError, TimeoutError): return None

def fetch_lernarena_quiz(token, project, game_id):
    """Lädt ein Quiz über die RPC get_quiz_for_play mit dem Token der Lehrkraft (Rechte prüft die Datenbank)."""
    base, key = project
    req = Request(base + "/rest/v1/rpc/get_quiz_for_play", data=json.dumps({"p_game_id": game_id}).encode(), method="POST",
                  headers={"apikey": key, "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=15) as r: return quiz_from_lernarena(json.load(r), base)
    except HTTPError as e:
        raise ValueError("Keine Berechtigung für dieses Spiel." if e.code in (401, 403) else "Spiel nicht gefunden." if e.code == 404 else "Spiel konnte nicht geladen werden.")
    except (URLError, TimeoutError): raise ValueError("LernArena ist gerade nicht erreichbar.")

def fetch_exam_quiz(token, project, game_id, exam_id, ex_token):
    """Prüfung: Fragen aus der Kopie, die beim Anlegen der Prüfung gespeichert wurde (nicht aus dem Live-Spiel).
    Prüfungen ohne Kopie (ältere) laden wie bisher die Live-Fragen."""
    base, key = project
    try: snap = la_rpc(base, key, "exam_questions", {"p_exam": exam_id, "p_token": ex_token})
    except Exception: snap = None
    if isinstance(snap, dict) and isinstance(snap.get("fragen"), list):
        return quiz_from_lernarena(snap, base)
    if game_id is None: raise ValueError("Diese Prüfung hat keine Fragenkopie.")
    return fetch_lernarena_quiz(token, project, game_id)

def fetch_lernarena_board(token, project, game_id):
    """Lädt ein Tafelspiel (HTML) für den Wettbewerb. Die Datenbank entscheidet über die Rechte (RLS):
    sichtbar sind veröffentlichte Spiele und eigene Entwürfe der Lehrkraft."""
    base, key = project
    headers = {"apikey": key, "Authorization": "Bearer " + token}
    url = base + "/rest/v1/games?select=id,title,game_type,html_path,locked_at&id=eq." + game_id
    try:
        with urlopen(Request(url, headers=headers), timeout=15) as r: rows = json.load(r)
    except HTTPError as e: raise ValueError("Keine Berechtigung für dieses Spiel." if e.code in (401, 403) else "Spiel konnte nicht geladen werden.")
    except (URLError, TimeoutError, ValueError): raise ValueError("LernArena ist gerade nicht erreichbar.")
    if len(rows) != 1: raise ValueError("Spiel nicht gefunden.")
    g = rows[0]; path = g.get("html_path") or ""
    if g.get("game_type") != "board_game" or not path: raise ValueError("Dieses Spiel ist kein Tafelspiel.")
    if g.get("locked_at"): raise ValueError("Dieses Spiel ist gesperrt.")
    if len(path) > 300 or ".." in path or path.startswith("/") or not re.fullmatch(r"[A-Za-z0-9._/\-]+", path): raise ValueError("Spieldatei ungültig.")
    try:
        with urlopen(Request(base + "/storage/v1/object/public/board-games/" + quote(path), headers={"User-Agent": "quiz-engine"}), timeout=15) as r:
            data = r.read(BOARD_MAX_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, ValueError): raise ValueError("Spieldatei konnte nicht geladen werden.")
    if len(data) > BOARD_MAX_BYTES: raise ValueError("Spieldatei ist zu groß.")
    html = data.decode("utf-8", errors="replace")
    if not BOARD_SCORE_RE.search(html):
        raise ValueError("Dieses Spiel meldet keine Punkte und kann nicht als Wettbewerb gespielt werden.")
    return {"title": str(g.get("title") or "Tafelspiel")[:80], "html": with_storage_shim(html)}

# Im abgeschotteten iframe gibt es kein localStorage/sessionStorage. Viele Spiele speichern dort z. B. einen Rekord
# und würden sonst abbrechen. Ersatz: Speicher im Arbeitsspeicher, nur solange die Seite offen ist.
STORAGE_SHIM = ("<script>(function(){function mk(){var m={};return{getItem:function(k){k=String(k);return Object.prototype.hasOwnProperty.call(m,k)?m[k]:null},"
                "setItem:function(k,v){m[String(k)]=String(v)},removeItem:function(k){delete m[String(k)]},clear:function(){m={}},"
                "key:function(i){return Object.keys(m)[i]||null},get length(){return Object.keys(m).length}}}"
                "['localStorage','sessionStorage'].forEach(function(n){try{window[n].length}catch(e){try{Object.defineProperty(window,n,{value:mk(),configurable:true})}catch(_){}}})})();</script>")

def with_storage_shim(html):
    m = re.search(r'<head[^>]*>', html, re.I) or re.search(r'<html[^>]*>', html, re.I) or re.search(r'<!doctype[^>]*>', html, re.I)
    return html[:m.end()] + STORAGE_SHIM + html[m.end():] if m else STORAGE_SHIM + html

# Bilder aus LernArena (Supabase Storage, Bucket quiz-images): einmal pro Spiel laden und hier zwischenspeichern,
# damit nicht jedes Schülergerät die Datei bei Supabase abruft (spart Datenvolumen im kostenlosen Tarif).
LA_IMAGES = OrderedDict(); LA_IMAGES_BYTES = [0]; LA_IMAGES_LOCK = threading.Lock()
LA_IMAGES_MAX = 60 * 1024 * 1024
IMAGE_TYPES = {'image/webp': 'webp', 'image/jpeg': 'jpg', 'image/png': 'png'}

def cache_lernarena_image(url, base):
    """Lädt ein Fragebild aus dem öffentlichen Bucket des Projekts und gibt den internen Dateinamen zurück (oder None)."""
    prefix = base + '/storage/v1/object/public/quiz-images/'
    if not isinstance(url, str) or not url.startswith(prefix) or len(url) > 500 or any(c in url for c in ' "<>\\'): return None
    key = 'la_' + hashlib.sha256(url.encode()).hexdigest()[:24]
    with LA_IMAGES_LOCK:
        for name in LA_IMAGES:
            if name.startswith(key + '.'): LA_IMAGES.move_to_end(name); return name
    try:
        with urlopen(Request(url, headers={'User-Agent': 'quiz-engine'}), timeout=10) as r:
            ctype = (r.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            data = r.read(300 * 1024 + 1)
    except (HTTPError, URLError, TimeoutError, ValueError): return None
    if ctype not in IMAGE_TYPES or len(data) > 300 * 1024: return None
    name = key + '.' + IMAGE_TYPES[ctype]
    with LA_IMAGES_LOCK:
        LA_IMAGES[name] = (data, ctype); LA_IMAGES_BYTES[0] += len(data)
        while LA_IMAGES_BYTES[0] > LA_IMAGES_MAX and len(LA_IMAGES) > 1:
            _, (old, _) = LA_IMAGES.popitem(last=False); LA_IMAGES_BYTES[0] -= len(old)
    return name

TEXT_TYPES = ('freitext', 'textaufgabe')   # nur Prüfung, Bewertung durch die Lehrkraft

def parse_text_task(typ, d):
    d = d if isinstance(d, dict) else {}
    lim = lambda v, dflt: (lambda n: n if 50 <= n <= 5000 else dflt)(int(v) if str(v).strip().isdigit() else dflt)
    if typ == 'freitext': return {'max': lim(d.get('max_zeichen'), 1000), 'erwartung': str(d.get('erwartung') or '')[:2000]}
    text = str(d.get('text') or '').strip()[:5000]; tf = []
    for t in (d.get('teilfragen') if isinstance(d.get('teilfragen'), list) else [])[:8]:
        if isinstance(t, dict) and str(t.get('frage') or '').strip():
            tf.append({'frage': str(t['frage']).strip()[:300], 'max': lim(t.get('max_zeichen'), 500), 'erwartung': str(t.get('erwartung') or '')[:2000]})
    return {'text': text, 'teilfragen': tf} if text and tf else None

def quiz_from_lernarena(data, base=''):
    """Wandelt die Antwort von get_quiz_for_play in das Quiz-Format der Engine um. Ungeeignete Fragen werden übersprungen."""
    if not isinstance(data, dict): raise ValueError("Spiel konnte nicht geladen werden.")
    fragen = []
    img = lambda b: (cache_lernarena_image(b, base) if isinstance(b, str) and b.startswith('https://')
                     else b if isinstance(b, str) and IMAGE_NAME.match(b) and (IMAGE_DIR / b).is_file() else None)
    for q in data.get("fragen") or []:
        if q.get("typ") in TEXT_TYPES:
            frage = str(q.get("frage") or "").strip(); tt = parse_text_task(q["typ"], q.get("daten"))
            if frage and tt:
                fragen.append({"id": q.get("id"), "typ": q["typ"], "tt": tt, "frage": frage[:300], "antworten": [], "richtig": None, "bild": img(q.get("bild")),
                               "abilder": None, "stufe": q.get("stufe") if q.get("stufe") in STUFEN else None, "nurPruefung": True})
            continue
        if q.get("typ") == EG_TYPE:
            frage = str(q.get("frage") or "").strip(); eg = parse_eg(q.get("daten"))
            if frage and eg:
                fragen.append({"id": q.get("id"), "typ": EG_TYPE, "eg": eg, "frage": frage[:300], "antworten": [], "richtig": None, "bild": img(q.get("bild")),
                               "abilder": None, "stufe": q.get("stufe") if q.get("stufe") in STUFEN else None})
            continue
        if q.get("typ") == MF_TYPE:
            frage = str(q.get("frage") or "").strip(); d = q.get("daten") if isinstance(q.get("daten"), dict) else {}
            mf = parse_mf(d.get("antworten"), d.get("richtig"))
            if frage and mf:
                bl = d.get("bilder") if isinstance(d.get("bilder"), list) else []
                abilder = [img(bl[j]) if j < len(bl) else None for j in range(len(mf[0]))]
                fragen.append({"id": q.get("id"), "typ": MF_TYPE, "frage": frage[:300], "antworten": mf[0], "richtig": mf[1], "bild": img(q.get("bild")),
                               "abilder": abilder if any(abilder) else None, "stufe": q.get("stufe") if q.get("stufe") in STUFEN else None})
            continue
        if q.get("typ") in DD_TYPES:
            frage = str(q.get("frage") or "").strip(); dd = parse_dd(q["typ"], q.get("daten"), img)
            if frage and dd:
                fragen.append({"id": q.get("id"), "typ": q["typ"], "dd": dd, "frage": frage[:300], "antworten": [], "richtig": None, "bild": img(q.get("bild")),
                               "abilder": None, "stufe": q.get("stufe") if q.get("stufe") in STUFEN else None})
            continue
        antworten = [str(a).strip() for a in (q.get("antworten") or [])]
        richtig = q.get("richtig"); frage = str(q.get("frage") or "").strip()
        if not frage or not 2 <= len(antworten) <= 8 or not all(antworten) or not isinstance(richtig, int) or not 0 <= richtig < len(antworten): continue
        bild = q.get("bild")
        if isinstance(bild, str) and bild.startswith('https://'): bild = cache_lernarena_image(bild, base)
        elif not (isinstance(bild, str) and IMAGE_NAME.match(bild) and (IMAGE_DIR / bild).is_file()): bild = None
        ab = q.get("antwort_bilder") if isinstance(q.get("antwort_bilder"), list) else []
        abilder = [cache_lernarena_image(ab[j], base) if j < len(ab) and isinstance(ab[j], str) and ab[j].startswith('https://') else None for j in range(len(antworten))]
        fragen.append({"id": q.get("id"), "frage": frage[:300], "antworten": [a[:120] for a in antworten], "richtig": richtig, "bild": bild,
                       "abilder": abilder if any(abilder) else None,
                       "stufe": q.get("stufe") if q.get("stufe") in STUFEN else None})
    if not fragen: raise ValueError("Dieses Spiel hat noch keine spielbaren Fragen.")
    return {"titel": str(data.get("titel") or "Spiel")[:80], "klasse": "", "fragen": fragen}

def room_quizzes():
    """Quizze des aktuellen Raums: aus LernArena geladene Quizze, sonst die Quizze aus quizze/*.json."""
    return own or QUIZZES

def unique_pin():
    used = {r['pin'] for r in rooms.values()} | {pin}
    while True:
        p = str(secrets.randbelow(900000) + 100000)
        if p not in used: return p

room_la = {}   # Raum-Schlüssel -> LernArena-Adresse (nur aus /launch, nur vertrauenswürdige Herkunft)
room_lang = {}   # Raum-Schlüssel -> (Sprache des Spiels für Schüler, Oberflächensprache der Lehrkraft)
def lang_code(x, default='de'):
    x = str(x or '').strip().lower()[:2]
    return x if len(x) == 2 and x.isascii() and x.isalpha() else default

@contextmanager
def room_context(key):
    globals().update(rooms[key])
    try: yield
    finally: rooms[key] = snapshot()

def locate(key='', token='', join_pin=''):
    if isinstance(key, str) and key in rooms: return key
    for k, r in rooms.items():
        if isinstance(token, str) and token and (token in r['players'] or token in r['rejected']): return k
        if join_pin and join_pin == r['pin']: return k
    return None

def new_room(can_edit=False, quizzes=None, board_game=None, exam_data=None):
    if len(rooms) >= 50: raise ValueError('Zu viele Spielräume.')
    k = secrets.token_urlsafe(32)
    rooms[k] = dict(report={}, exam=exam_data, join_num=30 if exam_data else 0, pin=unique_pin(), admin=k, editor=can_edit and not quizzes and not board_game, own=quizzes or {}, board=board_game, players={}, rejected={}, phase='lobby', idx=0, end=0, quiz=next(iter(quizzes)) if quizzes else FIRST_QUIZ, questions=[],
                    duration=600 if board_game else 20, roundid=0, paused=False, frozen=0, distribution=[],
                    teacher_last_seen=time.monotonic(), teacher_active_at=time.monotonic(), teacher_left_at=None)
    return k

def active(v, now=None):
    """Spieler zählt für 'alle haben geantwortet', wenn er verbunden ist und nicht auf die nächste Frage wartet."""
    return v.get('ok') and not v.get('waiting') and (now or time.monotonic()) - v['last_seen'] <= PLAYER_TIMEOUT

def player_status(v, now):
    """offline: keine Verbindung | away: anderes Fenster/Programm | nofs: kein Vollbild | '': alles in Ordnung"""
    count_leave(v, now)
    if now - v['last_seen'] > PLAYER_TIMEOUT: return 'offline'
    if v.get('away'): return 'away'
    if phase in ('question', 'result', 'playing', 'exam') and v.get('fs') is False: return 'nofs'
    return ''

LEAVE_MIN_SECONDS = 5     # kürzere Abwesenheit (Benachrichtigung, kurzer Klick daneben) zählt nicht als „verlassen“

def count_leave(v, now=None):
    """Zählt eine Abwesenheit erst, wenn sie mindestens LEAVE_MIN_SECONDS dauert – und nur einmal pro Abwesenheit."""
    since = v.get('away_since')
    if v.get('away') and since is not None and not v.get('away_counted') and (now or time.monotonic()) - since >= LEAVE_MIN_SECONDS:
        v['left'] = v.get('left', 0) + 1; v['away_counted'] = True

def set_away(v, away, ago=0):
    """Merkt, ob ein Schüler das Spielfenster verlassen hat. Gezählt wird nur während eines laufenden Spiels
    und nur, wenn die Abwesenheit mindestens LEAVE_MIN_SECONDS dauert. ago = Sekunden, die der Browser schon weg war."""
    now = time.monotonic()
    if away and not v.get('away'):
        try: ago = min(max(float(ago or 0), 0), 10)
        except (TypeError, ValueError): ago = 0
        running = phase in ('question', 'result', 'playing', 'exam')
        v['away_since'] = now - ago if running else None; v['away_counted'] = False
    elif not away and v.get('away'):
        count_leave(v, now); v['away_since'] = None
    v['away'] = away
    if away: count_leave(v, now)

def build_questions(quiz_id, count, level='gemischt'):
    """Wählt Fragen zufällig aus. 'gemischt' verteilt die Fragen möglichst gleichmäßig auf die Stufen."""
    pool = room_quizzes()[quiz_id]['fragen']
    if level in STUFEN and any(q['stufe'] == level for q in pool):
        pool = [q for q in pool if q['stufe'] == level]
    n = len(pool) if count == 0 else min(count, len(pool))
    groups = [g for g in ([q for q in pool if q['stufe'] == st] for st in STUFEN + (None,)) if g]
    if level == 'gemischt' and len(groups) > 1 and n < len(pool):
        for g in groups: random.shuffle(g)
        chosen = []
        while len(chosen) < n:                 # reihum aus jeder Stufe eine Frage
            for g in groups:
                if g and len(chosen) < n: chosen.append(g.pop())
        random.shuffle(chosen)
    else:
        chosen = random.sample(pool, n)
    result = []
    for q in chosen:                      # Antworten mischen, richtige Antwort mitführen
        if q.get('typ') in DD_TYPES: result.append({**shuffle_dd(q), 'stufe': q.get('stufe')}); continue
        if q.get('typ') == EG_TYPE: result.append({'typ': EG_TYPE, 'frage': q['frage'], 'bild': q['bild'], 'eg': q['eg'], 'antworten': [], 'richtig': None, 'abilder': None, 'stufe': q.get('stufe')}); continue
        order = list(range(len(q['antworten']))); random.shuffle(order)
        ab = q.get('abilder')
        if q.get('typ') == MF_TYPE:
            result.append({'typ': MF_TYPE, 'frage': q['frage'], 'bild': q['bild'], 'antworten': [q['antworten'][i] for i in order],
                           'richtig': sorted(order.index(r) for r in q['richtig']), 'abilder': [ab[i] for i in order] if ab else None, 'stufe': q.get('stufe')})
            continue
        result.append({'frage': q['frage'], 'bild': q['bild'],
                       'antworten': [q['antworten'][i] for i in order], 'richtig': order.index(q['richtig']),
                       'abilder': [ab[i] for i in order] if ab else None, 'stufe': q.get('stufe')})
    return result

def shuffle_dd(q):
    """Mischt die Karten einer Drag-and-Drop-Frage. 'loesung' bleibt auf dem Server, bis die Frage aufgelöst wird.
    zuordnen: loesung[i] = Feld der Karte i | sortieren: loesung = Kartenindizes in richtiger Reihenfolge (nie schon sortiert)
    paare: links in fester (gemischter) Reihenfolge, loesung[i] = Index der rechten Karte zu links[i]"""
    t, d = q['typ'], q['dd']; out = {'typ': t, 'frage': q['frage'], 'bild': q['bild'], 'antworten': [], 'richtig': None, 'abilder': None}
    if t == 'zuordnen':
        order = list(range(len(d['karten']))); random.shuffle(order)
        cards = [d['karten'][i] for i in order]
        out.update(kategorien=list(d['kategorien']), karten=[{'text': k['text'], 'bild': k['bild']} for k in cards], loesung=[k['kategorie'] for k in cards])
    elif t == 'sortieren':
        n = len(d['karten']); order = list(range(n))
        while order == list(range(n)): random.shuffle(order)   # nie schon richtig sortiert zeigen
        out.update(karten=[d['karten'][i] for i in order], loesung=[order.index(i) for i in range(n)])
    elif t == 'luecke':
        parts, words = gap_parts(d['text']); n = len(words); order = list(range(n))
        while n > 1 and [words[i].casefold() for i in order] == [w.casefold() for w in words]: random.shuffle(order)   # Karten nie schon in richtiger Reihenfolge
        out.update(teile=parts, karten=[{'text': words[i], 'bild': None} for i in order], loesung=[order.index(i) for i in range(n)])
    else:
        pairs = list(d['paare']); random.shuffle(pairs)
        right = list(range(len(pairs)))
        while len(pairs) > 1 and right == list(range(len(pairs))): random.shuffle(right)
        out.update(links=[a for a, _ in pairs], rechts=[pairs[i][1] for i in right], loesung=[right.index(i) for i in range(len(pairs))])
    return out

def dd_public(q):
    img = lambda b: ('/bild/' + b) if b else None
    if q['typ'] == 'zuordnen': return {'kategorien': q['kategorien'], 'karten': [{'text': k['text'], 'bild': img(k['bild'])} for k in q['karten']]}
    if q['typ'] == 'sortieren': return {'karten': [{'text': k['text'], 'bild': img(k['bild'])} for k in q['karten']]}
    if q['typ'] == 'luecke': return {'teile': q['teile'], 'karten': [{'text': k['text'], 'bild': None} for k in q['karten']]}
    return {'links': q['links'], 'rechts': q['rechts']}

def dd_stats(q):
    """Für die Lehrkraft: wie viele Schüler ganz richtig / teilweise / falsch / ohne Antwort."""
    full = part = wrong = none = 0
    for v in players.values():
        if v.get('waiting') or not v.get('ok') or v.get('solo'): continue
        if v['answer'] is None: none += 1
        else:
            frac, _ = dd_check(q, v['answer'])
            if frac == 1: full += 1
            elif frac > 0: part += 1
            else: wrong += 1
    return {'full': full, 'part': part, 'wrong': wrong, 'none': none, 'total': full + part + wrong + none}

def dd_slots(q):
    return len(q['loesung'])

def dd_check(q, ans):
    """Prüft eine Drag-and-Drop-Antwort. Gibt (Anteil richtig 0..1, je Platz richtig/falsch) zurück."""
    sol = q['loesung']
    if q['typ'] == 'luecke':   # gleiche Wörter sind austauschbar
        w = lambda k: q['karten'][k]['text'].casefold()
        ok = [isinstance(ans, list) and i < len(ans) and type(ans[i]) == int and 0 <= ans[i] < len(q['karten']) and w(ans[i]) == w(sol[i]) for i in range(len(sol))]
    else: ok = [isinstance(ans, list) and i < len(ans) and ans[i] == sol[i] for i in range(len(sol))]
    return (sum(ok) / len(sol) if sol else 0), ok

def dd_valid(q, ans):
    """Form der Antwort: zuordnen -> Feld je Karte (-1 = nicht gelegt); sortieren -> Kartenindex je Platz (-1 = leer);
    paare -> Index der rechten Karte je linker Karte (-1 = leer). Jede Karte höchstens einmal (außer bei zuordnen)."""
    n = dd_slots(q)
    if not isinstance(ans, list) or len(ans) != n or not all(type(x) == int for x in ans): return False
    if q['typ'] == 'zuordnen': return all(-1 <= x < len(q['kategorien']) for x in ans)
    used = [x for x in ans if x != -1]
    return all(0 <= x < n for x in used) and len(set(used)) == len(used)


# ---------------------------------------------------------------- Prüfung
# Jeder Schüler bekommt seine eigene Reihenfolge (fest aus Prüfungs-ID + Spitzname, damit sie nach einem Neustart gleich bleibt).
# Antworten werden sofort bewertet und in Paketen in die LernArena-Datenbank geschrieben (RPC exam_save mit Prüfungs-Schlüssel).
EXAM_QUEUE = {}            # exam_id -> {'cfg': (base, key, token), 'students': {name: row}, 'answers': {(name, qid): row}}
EXAM_QUEUE_LOCK = threading.Lock()

def la_rpc(base, key, fn, args, bearer=None, timeout=15):
    req = Request(base + "/rest/v1/rpc/" + fn, data=json.dumps(args).encode(), method="POST",
                  headers={"apikey": key, "Authorization": "Bearer " + (bearer or key), "Content-Type": "application/json"})
    with urlopen(req, timeout=timeout) as r: return json.load(r)

def exam_present(q, rnd):
    """Eine Frage für einen Schüler mischen (Antworten / Karten). Gibt die gezeigte Fassung mit Lösung zurück."""
    t = q.get('typ') or 'auswahl'
    base = {'qid': q.get('id'), 'pts': q['pts'], 'stufe': q.get('stufe'), 'typ': t, 'frage': q['frage'], 'bild': q.get('bild')}
    if t in ('auswahl', MF_TYPE):
        order = list(range(len(q['antworten']))); rnd.shuffle(order)
        ab = q.get('abilder')
        base.update(antworten=[q['antworten'][i] for i in order], abilder=[ab[i] for i in order] if ab else None,
                    richtig=sorted(order.index(r) for r in q['richtig']) if t == MF_TYPE else order.index(q['richtig']))
    elif t == EG_TYPE:
        base.update(eg=q['eg'], antworten=[], richtig=None, abilder=None)
    elif t in TEXT_TYPES:
        base.update(tt=q['tt'], subpts=q.get('subpts'), antworten=[], richtig=None, abilder=None)
    else:
        st = random.getstate(); random.seed(rnd.random())
        try: base.update(shuffle_dd(q))
        finally: random.setstate(st)
        base['typ'] = t
    return base

def exam_paper(name):
    key = name.casefold()
    if key not in exam['papers']:
        rnd = random.Random(exam['id'] + ':' + key)
        order = list(range(len(exam['questions']))); rnd.shuffle(order)
        exam['papers'][key] = {'paper': [exam_present(exam['questions'][i], rnd) for i in order], 'ans': {}, 'pts': {}, 'finished': False}
    return exam['papers'][key]

def exam_valid(pq, c):
    t = pq['typ']
    if t in DD_TYPES: return dd_valid(pq, c)
    if t == 'freitext': return isinstance(c, str) and len(c) <= pq['tt']['max']
    if t == 'textaufgabe':
        tf = pq['tt']['teilfragen']
        return isinstance(c, list) and len(c) == len(tf) and all(isinstance(x, str) and len(x) <= tf[k]['max'] for k, x in enumerate(c))
    if t == EG_TYPE: return isinstance(c, str) and len(c) <= 60
    n = len(pq['antworten'])
    if t == MF_TYPE: return isinstance(c, list) and len(c) <= n and all(type(x) == int and 0 <= x < n for x in c) and len(set(c)) == len(c)
    return type(c) == int and 0 <= c < n

def exam_score(pq, c):
    t = pq['typ']; p = pq['pts']
    if t in TEXT_TYPES: return None   # bewertet die Lehrkraft
    if c is None or c == '' or c == []: return 0.0
    if t == 'auswahl': f = 1.0 if c == pq['richtig'] else 0.0
    elif t == MF_TYPE:
        r = set(pq['richtig']); a = set(c); f = max(0.0, (len(a & r) - len(a - r)) / len(r))
    elif t == EG_TYPE: f = 1.0 if eg_check(pq, c) else 0.0
    else: f, _ = dd_check(pq, c)
    return round(f * p * 2) / 2 if f in (0.0, 1.0) else round(f * p, 2)

def exam_texts(pq, c):
    """Antwort und Lösung als lesbarer Text für den Bericht."""
    t = pq['typ']
    card = lambda i: (pq['karten'][i].get('text') or '🖼') if isinstance(pq['karten'][i], dict) else str(pq['karten'][i])
    if t == 'auswahl':
        return ([pq['antworten'][c]] if type(c) == int else []), [pq['antworten'][pq['richtig']]]
    if t == MF_TYPE:
        return ([pq['antworten'][i] for i in sorted(c)] if isinstance(c, list) else []), [pq['antworten'][i] for i in pq['richtig']]
    if t == EG_TYPE: return ([c] if isinstance(c, str) and c.strip() else []), [eg_show(pq)]
    if t == 'zuordnen':
        mine = [card(i) + ' → ' + pq['kategorien'][x] for i, x in enumerate(c or []) if x != -1]
        return mine, [card(i) + ' → ' + pq['kategorien'][x] for i, x in enumerate(pq['loesung'])]
    if t == 'sortieren':
        return [card(i) for i in (c or []) if i != -1], [card(i) for i in pq['loesung']]
    if t == 'luecke': return gap_texts(pq, c)
    if t == 'freitext':
        return ([c.strip()] if isinstance(c, str) and c.strip() else []), ([pq['tt']['erwartung']] if pq['tt']['erwartung'] else [])
    if t == 'textaufgabe':
        tf = pq['tt']['teilfragen']; cc = c if isinstance(c, list) else []
        mine = [f'{k + 1}. ' + (cc[k].strip() if k < len(cc) and cc[k].strip() else '—') for k in range(len(tf))] if any(isinstance(x, str) and x.strip() for x in cc) else []
        return mine, [f'{k + 1}. ' + t['erwartung'] for k, t in enumerate(tf) if t['erwartung']]
    mine = [pq['links'][i] + ' – ' + pq['rechts'][x] for i, x in enumerate(c or []) if x != -1]
    return mine, [pq['links'][i] + ' – ' + pq['rechts'][x] for i, x in enumerate(pq['loesung'])]

def exam_queue_student(v):
    pp = exam_paper(v['name'])
    with EXAM_QUEUE_LOCK:
        qd = EXAM_QUEUE.setdefault(exam['id'], {'cfg': exam['cfg'], 'students': {}, 'answers': {}})
        qd['students'][v['name']] = {'student': v['name'], 'avatar': v.get('avatar', ''), 'finished': pp['finished']}

def exam_queue_answer(v, i):
    pp = exam_paper(v['name']); pq = pp['paper'][i]; c = pp['ans'].get(i)
    mine, sol = exam_texts(pq, c)
    with EXAM_QUEUE_LOCK:
        qd = EXAM_QUEUE.setdefault(exam['id'], {'cfg': exam['cfg'], 'students': {}, 'answers': {}})
        qd['answers'][(v['name'], pq['qid'])] = {'student': v['name'], 'question_id': pq['qid'], 'points': None if pq['typ'] in TEXT_TYPES else pp['pts'].get(i, 0), 'max_points': pq['pts'],
                                                 'answer': {'raw': c, 'text': mine, 'solution': sol, 'nr': i + 1}}
    exam_queue_student(v)

def exam_queue_all(v):
    """Bei Abgabe/Ende alle Fragen speichern, auch unbeantwortete (für den Bericht mit Nummer und Lösung)."""
    for i in range(len(exam_paper(v['name'])['paper'])): exam_queue_answer(v, i)

def exam_flush(exam_id=None):
    """Schreibt wartende Antworten in die Datenbank. Bei einem Fehler bleiben sie in der Warteschlange."""
    with EXAM_QUEUE_LOCK:
        ids = [exam_id] if exam_id else list(EXAM_QUEUE)
        jobs = [(i, EXAM_QUEUE.pop(i)) for i in ids if i in EXAM_QUEUE]
    for i, qd in jobs:
        base, key, token = qd['cfg']
        try: la_rpc(base, key, 'exam_save', {'p_exam': i, 'p_token': token, 'p_students': list(qd['students'].values()), 'p_answers': list(qd['answers'].values())})
        except Exception as e:
            print('Prüfung speichern fehlgeschlagen:', i, e, flush=True)
            with EXAM_QUEUE_LOCK:
                cur = EXAM_QUEUE.setdefault(i, {'cfg': qd['cfg'], 'students': {}, 'answers': {}})
                for k, r in qd['students'].items(): cur['students'].setdefault(k, r)
                for k, r in qd['answers'].items(): cur['answers'].setdefault(k, r)

def exam_writer():
    while True:
        time.sleep(3)
        try: exam_flush()
        except Exception as e: print('exam_writer:', e, flush=True)

def exam_end_now():
    global phase
    if phase != 'exam': return
    phase = 'finished'; exam['status'] = 'ended'
    for v in players.values():
        if v.get('ok') and not v.get('solo'): exam_queue_all(v)
    cfg = exam['cfg']; eid = exam['id']
    def fin():
        exam_flush(eid)
        try: la_rpc(cfg[0], cfg[1], 'exam_finish', {'p_exam': eid, 'p_token': cfg[2]})
        except Exception as e: print('exam_finish:', e, flush=True)
    threading.Thread(target=fin, daemon=True).start()

def exam_restore(loaded):
    """Stand aus der Datenbank übernehmen (nach Neustart oder erneutem Öffnen)."""
    by_name = {}
    for a in loaded.get('answers') or []: by_name.setdefault(a['student'], []).append(a)
    fin = {st['student']: bool(st.get('finished_at')) for st in loaded.get('students') or []}
    for name in set(by_name) | set(fin):
        pp = exam_paper(name); idx_of = {pq['qid']: i for i, pq in enumerate(pp['paper'])}
        for a in by_name.get(name, []):
            i = idx_of.get(a['question_id'])
            raw = (a.get('answer') or {}).get('raw') if isinstance(a.get('answer'), dict) else None
            if i is not None and raw is not None and exam_valid(pp['paper'][i], raw):
                pp['ans'][i] = raw; pp['pts'][i] = exam_score(pp['paper'][i], raw)
        pp['finished'] = fin.get(name, False)

def exam_resume(loaded):
    global phase, end, duration, roundid
    duration = exam['duration'] * 60
    exam_restore(loaded)
    if loaded.get('status') == 'ended': phase = 'finished'; exam['status'] = 'ended'
    elif loaded.get('status') == 'running' and loaded.get('started_at'):
        try:
            started = datetime.fromisoformat(str(loaded['started_at']).replace('Z', '+00:00'))
            left = duration - (datetime.now(timezone.utc) - started).total_seconds()
        except ValueError: left = duration
        if left > 0: phase = 'exam'; end = time.monotonic() + left; roundid += 1; exam['status'] = 'running'
        else: phase = 'exam'; end = time.monotonic(); exam_end_now()

def exam_public(pq):
    out = {'typ': pq['typ'], 'frage': pq['frage'], 'image': ('/bild/' + pq['bild']) if pq.get('bild') else None}
    if pq['typ'] in ('auswahl', MF_TYPE):
        out.update(answers=pq['antworten'], answerImages=[('/bild/' + x) if x else None for x in pq['abilder']] if pq.get('abilder') else None)
        if pq['typ'] == MF_TYPE: out['mfCount'] = len(pq['richtig'])
    elif pq['typ'] == EG_TYPE: out['eg'] = {'art': pq['eg']['art'], 'einheit': pq['eg']['einheit']}
    elif pq['typ'] == 'freitext': out['tt'] = {'max': pq['tt']['max'], 'pts': pq['pts']}
    elif pq['typ'] == 'textaufgabe':   # ohne Erwartung (nur für die Lehrkraft)
        sp = pq.get('subpts') or []
        out['tt'] = {'text': pq['tt']['text'], 'teilfragen': [{'frage': t['frage'], 'max': t['max'], 'pts': sp[k] if k < len(sp) else None} for k, t in enumerate(pq['tt']['teilfragen'])]}
    else: out['dd'] = dd_public(pq)
    return out

# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'   # Verbindungen offen halten, spart Rechenzeit
    def log_message(self, format, *args): pass

    def reply(self, obj, status=200, html=False):
        data = (obj if html else json.dumps(obj, ensure_ascii=False)).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store'); self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Build', BUILD)
        self.cors(); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    def cors(self):
        if self.headers.get("Origin") in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin")); self.send_header("Vary", "Origin")

    def do_OPTIONS(self):
        if self.path not in ("/launch", "/resolve-pin") or self.headers.get("Origin") not in ORIGINS: return self.reply({}, 403)
        self.send_response(204); self.cors()
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type"); self.send_header("Content-Length", "0"); self.end_headers()

    def launch(self):
        if self.headers.get("Origin") not in ORIGINS: return self.reply({"error": "Keine Berechtigung."}, 403)
        project = PROJECTS[self.headers.get("Origin")]
        auth = self.headers.get("Authorization", ""); token = auth[7:] if auth.startswith("Bearer ") else ""
        uid = approved_teacher(token, project)
        if not uid: return self.reply({"error": "Konto nicht freigeschaltet oder Anmeldung abgelaufen."}, 403)
        try:
            n = int(self.headers.get("Content-Length", 0) or 0); body = json.loads(self.rfile.read(n)) if 0 < n < 32768 else {}
        except ValueError: body = {}
        game_id = body.get("game_id") if isinstance(body, dict) else None
        langs = (lang_code(body.get('lang')), lang_code(body.get('ui'))) if isinstance(body, dict) else ('de', 'de')
        if body.get("mode") == "exam":   # Prüfung (auch ohne Spiel, wenn das Spiel gelöscht wurde)
            ex = body.get("exam") if isinstance(body.get("exam"), dict) else {}
            try:
                game_id = str(uuid.UUID(str(game_id))) if game_id is not None else None; exam_id = str(uuid.UUID(str(ex.get("exam_id"))))
                ex_token = str(ex.get("token") or ""); assert re.fullmatch(r"[0-9a-f]{32,128}", ex_token)
                pts = ex.get("points"); assert isinstance(pts, dict)
                dur = int(ex.get("duration_min")); assert 1 <= dur <= 240
                scale = ex.get("grade_scale"); assert isinstance(scale, list) and len(scale) == 5
            except Exception: return self.reply({"error": "Ungültiges Spiel."}, 400)
            try: qz = fetch_exam_quiz(token, project, game_id, exam_id, ex_token)
            except ValueError as e: return self.reply({"error": str(e)}, 403)
            base, key = project
            with lock:   # Prüfung fortsetzen: läuft der Raum noch, denselben Raum (gleiche PIN) mit dem neuen Schlüssel weiterverwenden
                for k0, r0 in rooms.items():
                    if r0.get('exam') and r0['exam'].get('id') == exam_id and room_owners.get(k0) == uid:
                        r0['exam']['cfg'] = (base, key, ex_token); room_lang[k0] = langs
                        return self.reply({"url": "/lehrer?key=" + k0, "pin": r0["pin"]})
            try: extra = la_rpc(base, key, "exam_extra", {"p_exam": exam_id, "p_token": ex_token})   # Zusatzfragen nur für diese Prüfung
            except Exception: return self.reply({"error": "Keine Berechtigung."}, 403)
            try: extra_q = quiz_from_lernarena(extra if isinstance(extra, dict) else {}, base)["fragen"]
            except ValueError: extra_q = []
            qs = []
            for f in qz["fragen"] + extra_q:
                raw = pts.get(str(f.get("id")), 0)
                if f.get("typ") == "textaufgabe":
                    try: sub = [float(x) for x in raw] if isinstance(raw, list) else []
                    except (TypeError, ValueError): sub = []
                    if len(sub) == len(f["tt"]["teilfragen"]) and all(0 <= x <= 100 for x in sub) and sum(sub) > 0:
                        qs.append({**f, "pts": sum(sub), "subpts": sub})
                    continue
                try: pv = float(raw)
                except (TypeError, ValueError): pv = 0
                if f.get("id") and 0 < pv <= 100: qs.append({**f, "pts": pv})
            if not qs: return self.reply({"error": "Dieses Spiel hat noch keine spielbaren Fragen."}, 400)
            try: loaded = la_rpc(base, key, "exam_load", {"p_exam": exam_id, "p_token": ex_token})
            except Exception: return self.reply({"error": "Keine Berechtigung."}, 403)
            ex_title = " ".join(str(ex.get("title") or "").split())[:80]
            ed = {"id": exam_id, "cfg": (base, key, ex_token), "title": ex_title if len(ex_title) >= 2 else qz["titel"], "scale": scale, "total": sum(q["pts"] for q in qs),
                  "duration": dur, "questions": qs, "papers": {}, "status": loaded.get("status") or "open"}
            with lock:
                try: k = new_room(exam_data=ed)
                except ValueError as e: return self.reply({"error": str(e)}, 503)
                room_owners[k] = uid; pending_rooms[k] = time.monotonic() + 300
                room_la[k] = self.headers.get("Origin"); room_lang[k] = langs
                try: cs = int(ex.get("class_size") or 0)   # Klassengröße aus der Klassenliste der Lehrkraft (nur die Anzahl, keine Namen)
                except (TypeError, ValueError): cs = 0
                if 2 <= cs <= 60: rooms[k]["join_num"] = cs
                with room_context(k): exam_resume(loaded)
                return self.reply({"url": "/lehrer?key=" + k, "pin": rooms[k]["pin"]})
        if game_id is not None and body.get("mode") == "board":   # Tafelspiel als Wettbewerb
            try: game_id = str(uuid.UUID(str(game_id)))
            except ValueError: return self.reply({"error": "Ungültiges Spiel."}, 400)
            try: bg = fetch_lernarena_board(token, project, game_id)
            except ValueError as e: return self.reply({"error": str(e)}, 403)
            with lock:
                try: k = new_room(board_game=bg)
                except ValueError as e: return self.reply({"error": str(e)}, 503)
                room_owners[k] = uid; pending_rooms[k] = time.monotonic() + 300
                room_la[k] = self.headers.get("Origin"); room_lang[k] = langs
                return self.reply({"url": "/lehrer?key=" + k, "pin": rooms[k]["pin"]})
        if game_id is not None:
            try: game_id = str(uuid.UUID(str(game_id)))
            except ValueError: return self.reply({"error": "Ungültiges Spiel."}, 400)
            try: qz = fetch_lernarena_quiz(token, project, game_id)
            except ValueError as e: return self.reply({"error": str(e)}, 403)
            qz = {**qz, "fragen": [f for f in qz["fragen"] if not f.get("nurPruefung")]}   # freie Antworten nur in Prüfungen
            if not qz["fragen"]: return self.reply({"error": "Dieses Spiel hat nur Prüfungsfragen mit freier Antwort. Starte es als Prüfung."}, 400)
            with lock:
                try: k = new_room(quizzes={"la_" + game_id.replace("-", ""): qz})
                except ValueError as e: return self.reply({"error": str(e)}, 503)
                room_owners[k] = uid; pending_rooms[k] = time.monotonic() + 300
                room_la[k] = self.headers.get("Origin"); room_lang[k] = langs   # „Zurück zur LernArena“
                return self.reply({"url": "/lehrer?key=" + k, "pin": rooms[k]["pin"]})
        with lock:
            k = next((k for k, v in room_owners.items() if v == uid and k in rooms and not rooms[k]['own']), None)
            if k is None:
                try: k = new_room()
                except ValueError as e: return self.reply({"error": str(e)}, 503)
                room_owners[k] = uid; pending_rooms[k] = time.monotonic() + 300
            return self.reply({"url": "/lehrer?key=" + k, "pin": rooms[k]["pin"]})

    def resolve_pin(self):
        origin = self.headers.get('Origin')
        if origin not in ORIGINS: return self.reply({'error': 'Keine Berechtigung.'}, 403)
        try:
            n = int(self.headers.get('Content-Length', 0)); assert 0 < n < 4096
            d = json.loads(self.rfile.read(n)); p = d.get('pin'); name = d.get('name')
            assert isinstance(p, str) and len(p) == 6 and p.isascii() and p.isdigit() and isinstance(name, str) and 0 < len(name.strip()) <= 24
        except Exception: return self.reply({'error': 'Bitte Spiel-PIN und Spitzname prüfen.'}, 400)
        with lock:
            now = time.monotonic()
            for t, v in list(join_tickets.items()):
                if v[0] < now: join_tickets.pop(t, None)
            k = locate(join_pin=p)
            if not k or rooms[k]['phase'] not in ('lobby', 'question', 'result', 'playing') or (k not in pending_rooms and rooms[k]['teacher_last_seen'] is None):
                return self.reply({'error': 'Ungültige Spiel-PIN. Kein offener Spielraum gefunden.'}, 404)
            if len(join_tickets) >= 1000: return self.reply({'error': 'Bitte versuche es gleich erneut.'}, 429)
            t = secrets.token_urlsafe(32); join_tickets[t] = (now + 60, k, p, name.strip())
            return self.reply({'url': SELF_URL + '/schueler#ticket=' + t + '&portal=' + ('github' if origin == 'https://oktay2737.github.io' else 'render')})

    def send_file(self, path, ctype):
        data = path.read_bytes(); self.send_response(200)
        self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'public, max-age=3600'); self.end_headers(); self.wfile.write(data)

    def do_GET(self):
        u = urlsplit(self.path); q = parse_qs(u.query); key = q.get('key', [''])[0]; token = q.get('token', [''])[0]
        if u.path.startswith('/bild/'):
            name = unquote(u.path[len('/bild/'):])
            with LA_IMAGES_LOCK: cached = LA_IMAGES.get(name)
            if cached:
                data, ctype = cached; self.send_response(200)
                self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'public, max-age=86400'); self.send_header('X-Content-Type-Options', 'nosniff'); self.end_headers(); self.wfile.write(data); return
            if not IMAGE_NAME.match(name) or not (IMAGE_DIR / name).is_file(): return self.reply({}, 404)
            ext = name.rsplit('.', 1)[1].lower()
            return self.send_file(IMAGE_DIR / name, {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'webp': 'image/webp', 'svg': 'image/svg+xml'}[ext])
        raum = q.get('raum', [''])[0]
        if u.path == '/lehrer' and raum and raum in rooms: return self.reply(PAGE, html=True)   # laufender Raum (z. B. nach F5)
        if u.path == '/lehrer' and key in ENTRY_KEYS:
            # Lehrerlink: neuen Raum öffnen. Der Lehrerschlüssel bleibt in der Adresse, damit ein Lesezeichen
            # auch nach dem Schließen des Browsers funktioniert (alter Raum -> automatisch neuer Raum).
            with lock:
                try: k = new_room(ENTRY_KEYS[key])
                except ValueError as e: return self.reply('<h1>' + str(e) + '</h1>', 503, html=True)
            self.send_response(303); self.send_header('Location', '/lehrer?key=' + quote(key) + '&raum=' + k); self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', '0'); self.end_headers(); return
        if u.path == '/lehrer' and key not in rooms:
            return self.reply('<meta charset="utf-8"><body style="font:20px Arial;padding:30px"><h1>Spielraum beendet</h1><p>Dieser Spielraum ist geschlossen. Bitte öffne deinen Lehrerlink erneut, dann bekommst du einen neuen Raum.</p></body>', 403, html=True)
        if u.path in ('/', '/schueler', '/lehrer'): return self.reply(PAGE, html=True)
        if u.path == '/health': return self.reply({'ok': True, 'quizze': len(QUIZZES)})
        if u.path == '/avatars':
            p = q.get('pin', [''])[0]
            with lock:
                rk = next((k for k, r in rooms.items() if r['pin'] == p), None); r = rooms.get(rk) if rk else None
                nums = sorted(int(m.group(1)) for v in r['players'].values() for m in [NUM_NAME.match(v['name'])] if m) if r else []
                return self.reply({'taken': sorted({v.get('avatar') for v in r['players'].values()} - {None, ''}) if r else [], 'lang': room_lang.get(rk, ('de', 'de'))[0] if r else None,
                                   'num': r.get('join_num', 0) if r else 0, 'nums': nums, 'exam': bool(r and r.get('exam'))})
        if u.path == '/quiz':
            with lock:
                if key not in rooms or not rooms[key]['editor']: return self.reply({'error': 'Keine Berechtigung.'}, 403)
                qid = q.get('id', [''])[0]
                if qid not in QUIZZES: return self.reply({'error': 'Spiel nicht gefunden.'}, 404)
                return self.reply({'id': qid, **QUIZZES[qid], 'status': github_status.get(qid, ''), 'github': bool(GITHUB_TOKEN)})
        if u.path == '/bericht' and key in rooms: return self.reply(REPORT_PAGE, html=True)
        if u.path == '/bericht-daten':   # nur die Lehrkraft des Raums
            with lock:
                r = rooms.get(key)
                if not r: return self.reply({'error': 'Keine Berechtigung.'}, 403)
                rep_ = r.get('report') or {}
                ranking = sorted(({'name': v['name'], 'score': v.get('score', 0)} for v in r['players'].values() if v.get('ok') and not v.get('solo')), key=lambda x: -x['score'])
                return self.reply({'title': rep_.get('title', ''), 'date': rep_.get('date', ''), 'n': rep_.get('n', 0),
                                   'questions': [rep_['q'][i] for i in sorted(rep_.get('q', {}))], 'ranking': ranking,
                                   'lang': room_lang.get(key, ('de', 'de'))[1]})
        if u.path == '/brett':   # Tafelspiel-Datei des Raums (nur für Teilnehmende während des Spiels und die Lehrkraft)
            with lock:
                room = locate(key, token)
                r = rooms.get(room) if room else None
                ok = r and r['board'] and (key == r['admin'] or (token in r['players'] and r['players'][token].get('ok') and r['phase'] == 'playing'))
                html = r['board']['html'] if ok else None
            if not html: return self.reply('<meta charset="utf-8"><p style="font:20px Arial">Das Spiel ist gerade nicht verfügbar.</p>', 403, html=True)
            data = html.encode(); self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Cache-Control', 'no-store')
            # eigener, abgeschotteter Ursprung: das Spiel kann nicht auf Quiz-Engine-Daten zugreifen
            self.send_header('Content-Security-Policy', 'sandbox allow-scripts allow-modals')
            self.send_header('Referrer-Policy', 'no-referrer'); self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data); return
        if u.path != '/state': return self.reply({}, 404)
        with lock:
            room = locate(key, token)
            if room is None:
                return self.reply(dict(phase='lobby', roundid=0, total=0, idx=0, pin='', players=[], valid=False, kicked=KICKED.pop(token, None) is not None, closed=token in CLOSED, mine=None, answered=0, eligible=0,
                                       waiting=False, distribution=[], question='', answers=[], image=None, paused=False, timerTotal=20, remaining=0,
                                       correct=None, quizTitle='', quizzes=[], quiz=''))
            with room_context(room):
                me = players.get(token)
                if me and q.get('away', [''])[0] in ('0', '1'): set_away(me, q['away'][0] == '1', q.get('ago', ['0'])[0])
                if me and q.get('fs', [''])[0] in ('0', '1'): me['fs'] = q['fs'][0] == '1'
                if q.get('key', [''])[0] == admin and q.get('active', [''])[0] == '1': globals()['teacher_active_at'] = time.monotonic()
                self.want_paper = q.get('paper', [''])[0] == '1'
                return self.room_state(key, token)

    def room_state(self, key, token):
        global teacher_last_seen, teacher_left_at
        tick(); me = players.get(token); now = time.monotonic()
        if me: me['last_seen'] = now
        if not me and token in rejected: rejected.pop(token, None); was_rejected = True
        else: was_rejected = False
        is_teacher = key == admin
        if is_teacher:
            teacher_last_seen = now; teacher_left_at = None; pending_rooms.pop(key, None)
            if SOLO in players: players[SOLO]['last_seen'] = now
        if board: return self.board_state(is_teacher, me, now, was_rejected, token in CLOSED)
        if exam: return self.exam_state(is_teacher, me, now, was_rejected)
        solo = players.get(SOLO) if is_teacher else None
        roster = sorted([{'id': v['id'], 'name': v['name'], 'avatar': v.get('avatar', ''), 'score': v['score'], 'status': player_status(v, now), 'left': v.get('left', 0)} for v in players.values() if v.get('ok')], key=lambda x: -x['score'])
        pending = [{'id': v['id'], 'name': v['name'], 'avatar': v.get('avatar', '')} for v in players.values() if not v.get('ok')] if is_teacher else []
        q = questions[idx] if questions and phase != 'lobby' else None
        show_result = phase in ('result', 'finished')
        self.reply(dict(
            phase=phase, roundid=roundid, total=len(questions), idx=idx, pin=pin if is_teacher else '', players=roster, joinNum=join_num,
            valid=me is not None, myPoints=me.get('dd_points') if me and show_result else None, myAuto=bool(me.get('dd_auto')) if me and show_result else False, myName=me['name'] if me else '', myAvatar=me.get('avatar', '') if me else '', mine=me['answer'] if me else None, pendingMe=bool(me and not me.get('ok')), rejected=was_rejected, pending=pending,
            answered=sum(v['answer'] is not None for v in players.values() if active(v, now)),
            eligible=sum(active(v, now) for v in players.values()),
            waiting=bool(me and me.get('waiting')),
            distribution=distribution if is_teacher and show_result else [],
            question=q['frage'] if q else '', answers=q['antworten'] if q else [], image=('/bild/' + q['bild']) if q and q['bild'] else None,
            answerImages=[('/bild/' + x) if x else None for x in q['abilder']] if q and q.get('abilder') else None,
            paused=paused, timerTotal=RESULT_TIME if phase == 'result' else duration,
            remaining=max(0, frozen if paused else end - now),
            correct=q['richtig'] if q and show_result else None,
            qtype=q.get('typ', 'auswahl') if q else 'auswahl', mfCount=len(q['richtig']) if q and q.get('typ') == MF_TYPE else None,
            dd=dd_public(q) if q and q.get('typ') in DD_TYPES else None,
            ddSolution=q['loesung'] if q and q.get('typ') in DD_TYPES and show_result else None,
            ddStats=dd_stats(q) if q and q.get('typ') in DD_TYPES and show_result else None,
            eg={'art': q['eg']['art'], 'einheit': q['eg']['einheit']} if q and q.get('typ') == EG_TYPE else None,
            egSolution=eg_show(q) if q and q.get('typ') == EG_TYPE and show_result else None,
            egStats=eg_stats(q) if q and q.get('typ') == EG_TYPE and show_result and is_teacher else None,
            myOk=(eg_check(q, me['answer']) if q and q.get('typ') == EG_TYPE and me and me['answer'] is not None else None) if show_result else None,
            soloOk=(eg_check(q, solo['answer']) if q and q.get('typ') == EG_TYPE and solo and solo['answer'] is not None else None) if show_result else None,
            solo=solo is not None, soloMine=solo['answer'] if solo else None, untimed=phase in ('question', 'result') and (frozen if paused else end - now) > UNTIMED / 2,
            canEdit=bool(is_teacher and editor), la=(room_la.get(key) if is_teacher else None), lang=room_lang.get(admin, ('de', 'de'))[0], uiLang=room_lang.get(admin, ('de', 'de'))[1], quiz=quiz, quizTitle=room_quizzes()[quiz]['titel'] if quiz in room_quizzes() else '',
            quizzes=[{'id': k, 'titel': v['titel'], 'klasse': v['klasse'], 'anzahl': len(v['fragen']),
                      'stufen': {st: sum(1 for f in v['fragen'] if f['stufe'] == st) for st in STUFEN}} for k, v in room_quizzes().items()] if is_teacher and phase == 'lobby' else []))

    def exam_state(self, is_teacher, me, now, was_rejected):
        """Prüfung: Lehrkraft sieht Fortschritt (keine Punkte), Schüler seinen eigenen Bogen."""
        okp = [v for v in players.values() if v.get('ok') and not v.get('solo')]
        def prog(v):
            pp = exam_paper(v['name']); return sum(1 for c in pp['ans'].values() if c not in (None, '', [])), pp['finished']
        roster = []
        if is_teacher:
            for v in sorted(okp, key=lambda v: v['name'].casefold()):
                a, f = prog(v)
                roster.append({'id': v['id'], 'name': v['name'], 'avatar': v.get('avatar', ''), 'answered': a, 'done': f, 'score': 0,
                               'status': player_status(v, now), 'left': v.get('left', 0)})
        pending = [{'id': v['id'], 'name': v['name'], 'avatar': v.get('avatar', '')} for v in players.values() if not v.get('ok')] if is_teacher else []
        out = dict(mode='exam', phase=phase, roundid=roundid, pin=pin if is_teacher else '', players=roster, pending=pending, joinNum=join_num,
                   valid=me is not None, myName=me['name'] if me else '', myAvatar=me.get('avatar', '') if me else '',
                   pendingMe=bool(me and not me.get('ok')), rejected=was_rejected, paused=False,
                   remaining=max(0, end - now) if phase == 'exam' else 0, timerTotal=duration, total=len(exam['questions']),
                   totalPoints=exam['total'], examTitle=exam['title'], quizTitle=exam['title'], done=sum(1 for v in okp if exam_paper(v['name'])['finished']),
                   count=len(okp), la=(room_la.get(admin) if is_teacher else None), lang=room_lang.get(admin, ('de', 'de'))[0],
                   uiLang=room_lang.get(admin, ('de', 'de'))[1], quizzes=[], canEdit=False, question='', answers=[], idx=0, solo=False, untimed=False, waiting=False)
        if me and me.get('ok') and not is_teacher:
            pp = exam_paper(me['name'])
            out.update(myFinished=pp['finished'], answeredIdx=sorted(i for i, c in pp['ans'].items() if c not in (None, '', [])))
            if self.want_paper and phase == 'exam':
                out.update(paper=[exam_public(pq) for pq in pp['paper']], myAnswers={str(i): c for i, c in pp['ans'].items()})
        return self.reply(out)

    def exam_action(self, d, a):
        global phase, end, roundid
        now = time.monotonic()
        if a in ('exam_answer', 'exam_finish'):
            v = players.get(d.get('token'))
            assert v and v.get('ok') and phase == 'exam' and now < end, 'Aktion nicht möglich.'
            pp = exam_paper(v['name']); v['last_seen'] = now; set_away(v, False)
            assert not pp['finished'], 'Aktion nicht möglich.'
            if a == 'exam_finish':
                pp['finished'] = True; exam_queue_all(v); return self.reply({'ok': True})
            i = d.get('i'); c = d.get('choice')
            assert type(i) == int and 0 <= i < len(pp['paper']), 'Aktion nicht möglich.'
            pq = pp['paper'][i]
            assert c is None or exam_valid(pq, c), 'Ungültige Anfrage.'
            pp['ans'][i] = c; pp['pts'][i] = exam_score(pq, c); exam_queue_answer(v, i)
            return self.reply({'ok': True})
        assert d.get('key') == admin, 'Keine Berechtigung.'
        if a == 'start' and phase == 'lobby':
            phase = 'exam'; end = now + duration; roundid += 1; exam['status'] = 'running'
            cfg = exam['cfg']; eid = exam['id']
            threading.Thread(target=lambda: la_rpc(cfg[0], cfg[1], 'exam_save', {'p_exam': eid, 'p_token': cfg[2], 'p_students': [], 'p_answers': []}), daemon=True).start()
        elif a == 'exam_end' and phase == 'exam': exam_end_now()
        elif a == 'exam_extend' and phase == 'exam': end += 300
        else: raise ValueError('Aktion nicht möglich.')
        return self.reply({'ok': True})

    def board_state(self, is_teacher, me, now, was_rejected, closed=False):
        """Zustand für den Tafelspiel-Wettbewerb. Schüler sehen während des Spiels nur ihre eigenen Punkte und ihren eigenen Platz."""
        rank = sorted([v for v in players.values() if v.get('ok')], key=lambda v: (-v['score'], v.get('done_at') if v.get('done') else 1e9, v['name'].casefold()))
        show_all = is_teacher or phase in ('lobby', 'finished')
        my_rank = None
        if me and me in rank:
            if phase == 'finished': my_rank = rank.index(me) + 1
            elif phase == 'playing' and (me['score'] > 0 or me.get('done')):   # vorher hätte jeder nur zufällig einen Platz
                place = lambda v: (-v['score'], v.get('done_at') if v.get('done') else 1e9)
                my_rank = 1 + sum(place(v) < place(me) for v in rank)   # Gleichstand: gleicher Platz
        roster = [{'id': v['id'], 'name': v['name'], 'avatar': v.get('avatar', ''), 'score': v['score'] if phase != 'lobby' else 0, 'max': v.get('bmax', 0),
                   'done': bool(v.get('done')), 'status': player_status(v, now), 'left': v.get('left', 0)} for v in rank] if show_all else []
        pending = [{'id': v['id'], 'name': v['name'], 'avatar': v.get('avatar', '')} for v in players.values() if not v.get('ok')] if is_teacher else []
        okp = [v for v in players.values() if v.get('ok')]
        self.reply(dict(mode='board', boardTitle=board['title'], phase=phase, roundid=roundid, pin=pin if is_teacher else '', players=roster, joinNum=join_num,
                        valid=me is not None, closed=closed and me is None, myName=me['name'] if me else '', myAvatar=me.get('avatar', '') if me else '',
                        myScore=me['score'] if me else 0, myMax=me.get('bmax', 0) if me else 0, myDone=bool(me and me.get('done')),
                        myRank=my_rank,
                        pendingMe=bool(me and not me.get('ok')), rejected=was_rejected, pending=pending,
                        done=sum(1 for v in okp if v.get('done')), total=len(okp), paused=False,
                        remaining=max(0, end - now) if phase == 'playing' else 0, timerTotal=duration,
                        la=(room_la.get(admin) if is_teacher else None), lang=room_lang.get(admin, ('de', 'de'))[0], uiLang=room_lang.get(admin, ('de', 'de'))[1], quizTitle=board['title'], quizzes=[], canEdit=False,
                        question='', answers=[], idx=0, solo=False, untimed=False, waiting=False))

    def board_action(self, d, a):
        global phase, end, duration, roundid, teacher_last_seen, teacher_left_at
        if a == 'board_score':
            v = players.get(d.get('token')); sc = d.get('score'); mx = d.get('max')
            if not (v and v.get('ok') and phase == 'playing' and d.get('roundid') == roundid and not v.get('done')): return self.reply({'ok': False})
            assert type(sc) in (int, float) and type(mx) in (int, float) and 0 < mx <= 10 ** 6 and 0 <= sc <= mx, 'Ungültige Punkte.'
            v['score'] = int(round(sc)); v['bmax'] = int(round(mx)); set_away(v, False); v['last_seen'] = time.monotonic()
            if d.get('done'): v['done'] = True; v['done_at'] = round(time.monotonic() - (end - duration), 1)
            return self.reply({'ok': True})
        assert d.get('key') == admin, 'Keine Berechtigung.'
        if a == 'start' and phase == 'lobby':
            m = d.get('minutes'); assert m in BOARD_MINUTES, 'Ungültige Spielzeit.'
            assert any(v.get('ok') for v in players.values()), 'Bitte zuerst mindestens einen Teilnehmer zulassen.'
            duration = m * 60; roundid += 1; end = time.monotonic() + duration; phase = 'playing'
            for v in players.values(): v.update(score=0, bmax=0, done=False, done_at=None, left=0, waiting=False)
        elif a == 'board_finish' and phase == 'playing':
            phase = 'finished'
        elif (a == 'again' and phase == 'finished') or (a == 'restart' and phase in ('playing', 'finished')):
            phase = 'lobby'; end = 0; roundid += 1
            for v in players.values(): v.update(score=0, bmax=0, done=False, done_at=None)
        elif a == 'kickall':
            clear_game(); teacher_last_seen = time.monotonic(); teacher_left_at = None
        else: raise ValueError('Aktion nicht möglich.')
        return self.reply({'ok': True})

    def do_POST(self):
        if self.path == '/launch': return self.launch()
        if self.path == '/resolve-pin': return self.resolve_pin()
        if self.path != '/api': return self.reply({}, 404)
        try:
            n = int(self.headers.get('Content-Length', 0)); assert 0 < n < 300000
            d = json.loads(self.rfile.read(n)); a = d['action']
            assert n < 4096 or a == 'save_quiz' or (a == 'exam_answer' and n < 200000), 'Anfrage zu groß.'   # freie Antworten dürfen lang sein
            with lock:
                if a == 'join_ticket':
                    ticket = join_tickets.pop(d.get('ticket', ''), None)
                    if not ticket or ticket[0] < time.monotonic() or ticket[1] not in rooms or rooms[ticket[1]]['pin'] != ticket[2]:
                        return self.reply({'error': 'Spiel-PIN nicht mehr gültig.'}, 400)
                    room = ticket[1]; d.update(pin=ticket[2], name=ticket[3]); a = 'join'
                else:
                    room = locate(d.get('key'), d.get('token'), d.get('pin') if a == 'join' else '')
                if room is None: return self.reply({'error': 'PIN oder Sitzung ungültig.'}, 400)
                with room_context(room): return self.room_action(d, a)
        except Exception as e: self.reply({'error': str(e) or 'Ungültige Anfrage.'}, 400)

    def join(self, d):
        if join_num:
            try: n = int(d.get('number'))
            except (TypeError, ValueError): n = 0
            assert 1 <= n <= join_num, 'Bitte wähle deine Nummer.'
            name = num_name(n)
        else: name = nice_name(' '.join(str(d.get('name', '')).split()))
        assert phase in ('lobby', 'question', 'result', 'playing', 'exam') and d.get('pin') == pin, 'Spiel-PIN ungültig.'
        assert NAME_OK.match(name), 'Spitzname: 2 bis 12 Buchstaben oder Ziffern, keine Emojis.'
        device = d.get('device'); assert isinstance(device, str) and len(device) == 48, 'Browserkennung fehlt.'
        now = time.monotonic()
        # Wiedereinstieg: gleicher Browser, oder gleicher Name nach Verbindungsabbruch -> Punkte bleiben erhalten.
        # Wichtig: gleicher Browser zählt nur bei gleichem Namen als Wiedereinstieg. In Schulen teilen sich
        # mehrere Rechner oft ein Benutzerkonto und damit dieselbe Browserkennung.
        old = next((t for t, v in players.items() if v.get('device') == device and v['name'].casefold() == name.casefold()), None)
        if old is None:
            old = next((t for t, v in players.items() if v['name'].casefold() == name.casefold() and now - v['last_seen'] > REJOIN_AFTER), None)
        if any(v['name'].casefold() == name.casefold() for t, v in players.items() if t != old):
            raise AssertionError('Diese Nummer ist schon vergeben.' if join_num else 'Name bereits vergeben.')
        av = d.get('avatar') or ''
        assert av == '' or av in AVATAR_IDS, 'Unbekannter Avatar.'
        taken = {v.get('avatar') for t, v in players.items() if t != old}
        if old is not None and not av: av = players[old].get('avatar', '')
        if av and av in taken: raise AssertionError('Dieser Avatar ist schon vergeben. Bitte wähle einen anderen.')
        if not av:
            free = [a for a in AVATAR_IDS if a not in taken]
            av = random.choice(free or AVATAR_IDS)
        t = secrets.token_urlsafe(24)
        if old is not None:
            v = players.pop(old); v['avatar'] = av
            v.update(name=name, device=device, last_seen=now)
            if phase == 'question' and v['answer'] is None: v['waiting'] = False
            players[t] = v
        else:
            assert len(players) < 60, 'Spiel voll.'
            # Nachzügler dürfen sofort mitspielen, wenn die Frage noch läuft.
            players[t] = {'id': secrets.token_hex(6), 'name': name, 'score': 0, 'answer': None, 'answer_points': 0, 'last_seen': now,
                          'device': device, 'waiting': phase == 'result', 'ok': False, 'avatar': av}
        return self.reply({'token': t})

    def room_action(self, d, a):
        global phase, idx, end, pin, quiz, questions, duration, roundid, paused, frozen, teacher_last_seen, teacher_left_at, report, join_num
        try:
            tick()
            if a == 'save_quiz': return self.save_quiz(d)
            if a == 'focus':                      # Schüler hat das Spielfenster verlassen / ist zurück
                v = players.get(d.get('token'))
                if v:
                    set_away(v, bool(d.get('away')), d.get('ago', 0)); v['last_seen'] = time.monotonic()
                    if 'fs' in d: v['fs'] = bool(d.get('fs'))
                return self.reply({'ok': True})
            if a == 'leave':
                v = players.get(d.get('token'))
                if v: v['last_seen'] = 0 if phase != 'lobby' else v['last_seen']
                if v and phase == 'lobby': players.pop(d.get('token'), None)
                return self.reply({'ok': True})
            if a == 'teacher_leave':
                assert d.get('key') == admin, 'Keine Berechtigung.'
                if d.get('final') and board:      # „Zurück zur LernArena“: Tafelspiel sofort für alle schließen
                    close_board(); teacher_last_seen = None; teacher_left_at = None
                else: teacher_left_at = time.monotonic()
                return self.reply({'ok': True})
            if a == 'join': return self.join(d)
            if a == 'join_mode':                  # Lehrkraft: Spitzname oder Nummer (nur im Warteraum)
                assert d.get('key') == admin and phase == 'lobby', 'Aktion nicht möglich.'
                try: n = int(d.get('num'))
                except (TypeError, ValueError): n = -1
                assert (n == 0 and not exam) or 2 <= n <= 60, 'Ungültige Einstellungen.'
                join_num = n; return self.reply({'ok': True})
            if board and a in ('board_score', 'start', 'board_finish', 'again', 'restart', 'kickall'): return self.board_action(d, a)
            if exam and a not in ('focus', 'leave', 'teacher_leave', 'join', 'approve', 'approve_all', 'reject', 'kick'): return self.exam_action(d, a)
            if a in ('dd_draft', 'solo_dd_draft'):   # gelegte Karten zwischenspeichern; zählen, wenn die Zeit abläuft
                if a == 'solo_dd_draft': assert d.get('key') == admin, 'Keine Berechtigung.'
                v = players.get(SOLO if a == 'solo_dd_draft' else d.get('token')); c = d.get('choice'); cq = questions[idx] if questions else {}
                if v and v.get('ok') and not v.get('waiting') and phase == 'question' and not paused and d.get('idx') == idx \
                        and d.get('roundid') == roundid and v['answer'] is None and ((cq.get('typ') in DD_TYPES and dd_valid(cq, c)) or (cq.get('typ') == EG_TYPE and isinstance(c, str) and len(c) <= 60)):
                    v['dd_draft'] = c; set_away(v, False)
                return self.reply({'ok': True})
            if a in ('answer', 'solo_answer'):
                if a == 'solo_answer': assert d.get('key') == admin, 'Keine Berechtigung.'
                v = players.get(SOLO if a == 'solo_answer' else d.get('token')); c = d.get('choice'); cq = questions[idx] if questions else {}
                n_ans = len(cq.get('antworten') or [])
                ok_choice = dd_valid(cq, c) if cq.get('typ') in DD_TYPES else (isinstance(c, str) and 0 < len(c.strip()) <= 60) if cq.get('typ') == EG_TYPE \
                    else (isinstance(c, list) and 1 <= len(c) <= n_ans and all(type(x) == int and 0 <= x < n_ans for x in c) and len(set(c)) == len(c)) if cq.get('typ') == MF_TYPE \
                    else (type(c) == int and 0 <= c < n_ans)
                if cq.get('typ') == MF_TYPE and isinstance(c, list): c = sorted(c)
                if cq.get('typ') == EG_TYPE and isinstance(c, str): c = ' '.join(c.split())[:40]
                assert v and v.get('ok') and not v.get('waiting') and phase == 'question' and not paused and d.get('idx') == idx and v['answer'] is None \
                    and ok_choice and d.get('roundid') == roundid, 'Antwort nicht möglich.'
                v['answer'] = c; set_away(v, False)
                rest = max(0, end - time.monotonic())
                v['answer_points'] = 1000 if rest > duration + 1 else 500 + int(500 * rest / duration)
                if all(x['answer'] is not None for x in players.values() if active(x)): reveal()
            else:
                assert d.get('key') == admin, 'Keine Berechtigung.'
                if a == 'kickall':
                    clear_game(); teacher_last_seen = time.monotonic(); teacher_left_at = None
                elif a == 'kick':                   # einzelnen Schüler entfernen (auch während des Spiels)
                    t = next((t for t, v in players.items() if v['id'] == d.get('id')), None)
                    assert t, 'Teilnehmer nicht gefunden.'
                    players.pop(t); KICKED[t] = time.monotonic()
                elif a in ('approve', 'reject'):
                    t = next((t for t, v in players.items() if v['id'] == d.get('id')), None)
                    assert t, 'Teilnehmer nicht gefunden.'
                    if a == 'approve':
                        players[t]['ok'] = True
                        if phase == 'question': players[t]['waiting'] = False
                    else:
                        players.pop(t); rejected[t] = time.monotonic()
                elif a == 'approve_all':
                    for v in players.values():
                        if not v.get('ok'): v['ok'] = True; v['waiting'] = v['waiting'] and phase != 'question'
                elif a == 'start' and phase == 'lobby':
                    if d.get('solo'):           # Lehrkraft testet allein (oder spielt mit)
                        players[SOLO] = {'id': 'solo', 'name': 'Lehrkraft (Test)', 'score': 0, 'answer': None, 'answer_points': 0,
                                         'last_seen': time.monotonic(), 'ok': True, 'solo': True, 'avatar': '', 'device': ''}
                    else:
                        players.pop(SOLO, None)
                    assert any(v.get('ok') for v in players.values()), 'Bitte zuerst mindestens einen Teilnehmer zulassen.'
                    qz = d.get('quiz'); count = d.get('count'); dur = d.get('duration'); level = d.get('level') or 'gemischt'
                    assert qz in room_quizzes() and count in COUNTS and dur in DURATIONS and level in LEVELS, 'Ungültige Einstellungen.'
                    quiz = qz; duration = dur; questions = build_questions(qz, count, level); idx = 0; report = {'title': room_quizzes()[qz]['titel'], 'date': time.strftime('%d.%m.%Y %H:%M', time.localtime()), 'q': {}, 'n': len(questions)};
                    roundid += 1
                    for v in players.values(): v['left'] = 0; v['away_since'] = None; v['away_counted'] = False
                    begin()
                elif (a == 'again' and phase == 'finished') or (a == 'restart' and phase in ('question', 'result', 'finished')):
                    idx = 0; phase = 'lobby'; paused = False; frozen = 0; end = 0; roundid += 1
                    for v in players.values(): v['score'] = 0; v['answer'] = None; v['waiting'] = False; v.pop('hist', None)
                    players.pop(SOLO, None)   # Lehrkraft (Test) verlässt die Liste; erneutes „Solo“ fügt sie wieder hinzu
                elif a == 'solo_next' and phase in ('question', 'result') and not paused and solo_only():
                    if idx >= len(questions) - 1: phase = 'finished'
                    else: idx += 1; begin()
                elif a == 'solo_prev' and phase in ('question', 'result') and not paused and solo_only() and idx > 0:
                    idx -= 1; begin()
                elif a == 'skip' and phase == 'question' and not paused:
                    reveal()
                elif a == 'pause' and phase in ('question', 'result') and not paused:
                    frozen = max(0, end - time.monotonic()); paused = True
                elif a == 'resume' and paused:
                    end = time.monotonic() + frozen; paused = False
                else:
                    raise ValueError('Aktion nicht möglich.')
            self.reply({'ok': True})
        except Exception as e: self.reply({'error': str(e) or 'Ungültige Anfrage.'}, 400)

    def save_quiz(self, d):
        assert d.get('key') == admin and editor, 'Keine Berechtigung.'
        data = validate_quiz(d.get('quiz'))
        qid = d.get('id')
        if qid not in QUIZZES: qid = quiz_id_from_title(data['titel'])
        QUIZZES[qid] = data; persist_quiz(qid)
        return self.reply({'ok': True, 'id': qid, 'status': github_status.get(qid, '')})

# ---------------------------------------------------------------- Spielablauf
def clear_game():
    global phase, idx, end, pin, roundid, paused, frozen
    players.clear(); rejected.clear(); idx = 0; phase = 'lobby'; paused = False; frozen = 0; end = 0; roundid += 1; pin = unique_pin()

def close_board():
    """Lehrkraft ist weg: Schüler merken, damit sie „Spiel schließen“ statt der Anmeldung sehen."""
    if board: CLOSED.update((t, time.monotonic()) for t in players if t != SOLO)
    clear_game()

UNTIMED = 10 ** 7   # Solo-Test ohne Mitspieler: kein Zeitlimit, weiter per Knopf

def solo_only():
    return SOLO in players and not any(v.get('ok') for t, v in players.items() if t != SOLO)

def begin():
    global phase, end
    for v in players.values(): v['answer'] = None; v['answer_points'] = 0; v['waiting'] = False; v['dd_points'] = None; v['dd_draft'] = None; v['dd_auto'] = False
    phase = 'question'; end = time.monotonic() + (UNTIMED if solo_only() else duration)

def reveal():
    _reveal()
    try: record_report()
    except Exception as e: print('Bericht:', e, flush=True)

def _reveal():
    global phase, end, distribution
    q = questions[idx]
    if q.get('typ') in DD_TYPES:        # Drag-and-Drop: Punkte anteilig nach richtig gelegten Karten
        distribution = []
        for v in players.values():
            if v.get('waiting') or not v.get('ok'): continue
            pts = 0
            dr = v.get('dd_draft')
            if v['answer'] is None and isinstance(dr, list) and any(x != -1 for x in dr):   # Zeit abgelaufen: gelegte Karten werten
                v['answer'] = dr; v['answer_points'] = 500; v['dd_auto'] = True
            if v['answer'] is not None:
                frac, _ = dd_check(q, v['answer']); pts = int(round(v.get('answer_points', 0) * frac))
            if v.get('solo'):
                v.setdefault('hist', {})[idx] = pts; v['score'] = sum(v['hist'].values())
            else: v['score'] += pts
            v['dd_points'] = pts
        phase = 'result'; end = time.monotonic() + (UNTIMED if solo_only() else RESULT_TIME); return
    if q.get('typ') == EG_TYPE:          # Eingabe: richtig oder falsch; Entwurf zählt, wenn die Zeit abläuft
        distribution = []
        for v in players.values():
            if v.get('waiting') or not v.get('ok'): continue
            dr = v.get('dd_draft')
            if v['answer'] is None and isinstance(dr, str) and dr.strip():
                v['answer'] = ' '.join(dr.split())[:40]; v['answer_points'] = 500; v['dd_auto'] = True
            pts = v.get('answer_points', 0) if v['answer'] is not None and eg_check(q, v['answer']) else 0
            if v.get('solo'):
                v.setdefault('hist', {})[idx] = pts; v['score'] = sum(v['hist'].values())
            else: v['score'] += pts
            v['dd_points'] = pts
        phase = 'result'; end = time.monotonic() + (UNTIMED if solo_only() else RESULT_TIME); return
    if q.get('typ') == MF_TYPE:          # Mehrfachauswahl: Punkte nur, wenn genau die richtigen Antworten gewählt sind
        distribution = [0] * (len(q['antworten']) + 1)
        for v in players.values():
            if v.get('waiting') or not v.get('ok'): continue
            if isinstance(v['answer'], list):
                for x in v['answer']: distribution[x] += 1
            else: distribution[len(q['antworten'])] += 1
            pts = v.get('answer_points', 0) if v['answer'] == q['richtig'] else 0
            if v.get('solo'):
                v.setdefault('hist', {})[idx] = pts; v['score'] = sum(v['hist'].values())
            else: v['score'] += pts
        phase = 'result'; end = time.monotonic() + (UNTIMED if solo_only() else RESULT_TIME); return
    distribution = [0] * (len(q['antworten']) + 1)
    for v in players.values():
        if v.get('waiting') or not v.get('ok'): continue
        distribution[v['answer'] if v['answer'] is not None else len(q['antworten'])] += 1
        if v.get('solo'):            # Solo: Punkte je Frage merken, damit Zurückblättern nicht doppelt zählt
            v.setdefault('hist', {})[idx] = v.get('answer_points', 0) if v['answer'] == q['richtig'] else 0
            v['score'] = sum(v['hist'].values())
        elif v['answer'] == q['richtig']: v['score'] += v.get('answer_points', 0)
    phase = 'result'; end = time.monotonic() + (UNTIMED if solo_only() else RESULT_TIME)


def gap_fill(q, ks):
    """Lückentext mit eingesetzten Karten (Index je Lücke, -1 = leer) als lesbarer Text."""
    out = q['teile'][0]
    for i, k in enumerate(ks): out += ('[' + q['karten'][k]['text'] + ']' if type(k) == int and k >= 0 else '[___]') + q['teile'][i + 1]
    return ' '.join(out.split())

def gap_texts(q, c):
    mine = [gap_fill(q, c)] if isinstance(c, list) and any(x != -1 for x in c) else []
    return mine, [gap_fill(q, q['loesung'])]

def dd_card_text(q, i):
    k = q['karten'][i] if q['typ'] != 'paare' else None
    return (k.get('text') or '🖼') if isinstance(k, dict) else str(k) if k is not None else ''

def record_report():
    """Merkt sich das Ergebnis der aktuellen Frage für den Bericht (Schüler ohne Solo-Test der Lehrkraft)."""
    q = questions[idx]; t = q.get('typ') or 'auswahl'
    img = lambda b: (b if str(b).startswith('https://') else '/bild/' + b) if b else None
    rows = []; opts = None; extra = {}
    act = [(tk, v) for tk, v in players.items() if v.get('ok') and not v.get('waiting') and not v.get('solo')]
    if t in ('auswahl', MF_TYPE):
        opts = [{'text': a, 'count': 0, 'correct': (i in q['richtig']) if t == MF_TYPE else i == q['richtig'],
                 'bild': img(q['abilder'][i]) if q.get('abilder') and q['abilder'][i] else None} for i, a in enumerate(q['antworten'])]
    missed = {}; wrongs = {}
    for tk, v in act:
        a = v['answer']
        if a is None: st = 'none'
        elif t == 'auswahl':
            opts[a]['count'] += 1; st = 'right' if a == q['richtig'] else 'wrong'
        elif t == MF_TYPE:
            for x in a: opts[x]['count'] += 1
            hit = set(a) & set(q['richtig'])
            st = 'right' if a == q['richtig'] else ('part' if hit else 'wrong')
        elif t == EG_TYPE:
            st = 'right' if eg_check(q, a) else 'wrong'
            if st == 'wrong':
                k = ' '.join(str(a).split())[:40]; c = wrongs.setdefault(k.casefold(), [k, 0]); c[1] += 1
        else:
            frac, ok = dd_check(q, a)
            st = 'right' if frac == 1 else ('part' if frac > 0 else 'wrong')
            for i, good in enumerate(ok):
                if not good:
                    name = q['links'][i] if t == 'paare' else dd_card_text(q, q['loesung'][i] if t in ('sortieren', 'luecke') else i)
                    missed[name] = missed.get(name, 0) + 1
        rows.append({'name': v['name'], 'status': st})
    if t == EG_TYPE:
        extra['solution'] = [eg_show(q)]
        extra['topWrong'] = sorted(wrongs.values(), key=lambda x: -x[1])[:3]
    elif t in DD_TYPES:
        if t == 'zuordnen': extra['solution'] = [dd_card_text(q, i) + ' → ' + q['kategorien'][c] for i, c in enumerate(q['loesung'])]
        elif t == 'sortieren': extra['solution'] = [f'{n + 1}. ' + dd_card_text(q, i) for n, i in enumerate(q['loesung'])]
        elif t == 'luecke': extra['solution'] = [gap_fill(q, q['loesung'])]
        else: extra['solution'] = [q['links'][i] + ' – ' + q['rechts'][r] for i, r in enumerate(q['loesung'])]
        extra['missed'] = sorted(([k, c] for k, c in missed.items()), key=lambda x: -x[1])[:3]
    report.setdefault('q', {})[idx] = {'typ': t, 'frage': q['frage'], 'bild': img(q.get('bild')), 'stufe': q.get('stufe'), 'options': opts, 'rows': rows, **extra}
    report['n'] = len(questions)

def tick():
    global phase, idx, teacher_last_seen, teacher_left_at
    now = time.monotonic()
    for t, at in list(rejected.items()):
        if now - at > 120: rejected.pop(t, None)
    for t, at in list(KICKED.items()):
        if now - at > 600: KICKED.pop(t, None)
    for t, at in list(CLOSED.items()):
        if now - at > 600: CLOSED.pop(t, None)
    if phase == 'lobby':   # Nur in der Lobby werden getrennte Spieler entfernt; im Spiel bleiben ihre Punkte.
        for t, v in list(players.items()):
            if now - v['last_seen'] > LOBBY_TIMEOUT: players.pop(t, None)
    if exam and phase == 'exam' and now >= end: exam_end_now()
    running = phase in ('question', 'result', 'playing', 'exam')   # Spiel/Prüfung läuft: keine Zeitüberschreitung
    last_act = teacher_active_at if teacher_active_at is not None else teacher_last_seen
    if not running and ((teacher_left_at is not None and now - teacher_left_at > TEACHER_CLOSE_GRACE)
                        or (last_act is not None and now - last_act > TEACHER_TIMEOUT)) \
            or (board and running and teacher_left_at is not None and now - teacher_left_at > BOARD_CLOSE_GRACE):
        close_board(); teacher_last_seen = None; teacher_left_at = None
    if paused or exam: return
    if board:
        if phase == 'playing':
            okp = [v for v in players.values() if v.get('ok')]
            act = [v for v in okp if not v.get('done') and now - v['last_seen'] <= PLAYER_TIMEOUT]
            if now >= end or (not act and any(v.get('done') for v in okp)): phase = 'finished'   # Zeit um oder alle verbundenen fertig
        return
    if phase == 'question':
        act = [v for v in players.values() if active(v, now)]
        if (act and all(v['answer'] is not None for v in act)) or now >= end: reveal()
    elif phase == 'result' and now >= end:
        if idx == len(questions) - 1: phase = 'finished'
        else: idx += 1; begin()

def clock():
    while True:
        with lock:
            for k in list(rooms):
                if k in pending_rooms:
                    if time.monotonic() < pending_rooms[k]: continue
                    pending_rooms.pop(k, None)
                with room_context(k): tick()
                if rooms[k]['teacher_last_seen'] is None:
                    del rooms[k]; room_owners.pop(k, None); pending_rooms.pop(k, None); room_la.pop(k, None); room_lang.pop(k, None)
        time.sleep(.05)

if __name__ == '__main__':
    threading.Thread(target=clock, daemon=True).start()
    threading.Thread(target=exam_writer, daemon=True).start()
    port = int(os.environ.get('PORT', '8080')); host = '0.0.0.0' if args.lan or os.environ.get('PORT') else '127.0.0.1'
    ThreadingHTTPServer.request_queue_size = 128   # viele Schüler treten gleichzeitig bei
    server = ThreadingHTTPServer((host, port), Handler)
    print(f'Server gestartet auf Port {port} – {len(QUIZZES)} Quiz(ze) geladen', flush=True)
    if not os.environ.get('PORT'):
        print(f'Lehrer (lokal): http://localhost:{port}/lehrer?key={admin}', flush=True)
        if TEACHER_KEY: print(f'Kollegen (lokal): http://localhost:{port}/lehrer?key={TEACHER_KEY}', flush=True)
        print(f'Schüler (lokal): http://localhost:{port}/schueler', flush=True)
    server.serve_forever()
