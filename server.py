"""Quiz Engine – Live-Quiz für den Unterricht.

Basiert auf dem Mülltrennung-Spiel. Python 3, keine zusätzlichen Pakete.
Lokal:  python server.py --lan
Render: Start Command `python server.py`, Umgebungsvariable ADMIN_KEY setzen.
"""
from contextlib import contextmanager
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote
from pathlib import Path
import json, time, secrets, threading, argparse, random, os, re, uuid

p = argparse.ArgumentParser(); p.add_argument('--lan', action='store_true'); args = p.parse_args()
BASE = Path(__file__).parent

# ---------------------------------------------------------------- Quizze laden
QUIZ_DIR = BASE / 'quizze'
IMAGE_DIR = QUIZ_DIR / 'bilder'
IMAGE_NAME = re.compile(r'^[A-Za-z0-9_.-]{1,80}\.(png|jpg|jpeg|webp|svg)$')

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
            ok = (isinstance(q.get('frage'), str) and q['frage'].strip()
                  and isinstance(q.get('antworten'), list) and 2 <= len(q['antworten']) <= 4
                  and all(isinstance(a, str) and a.strip() for a in q['antworten'])
                  and isinstance(q.get('richtig'), int) and 0 <= q['richtig'] < len(q['antworten'])
                  and (q.get('bild') is None or (isinstance(q['bild'], str) and IMAGE_NAME.match(q['bild']))))
            if ok:
                fragen.append({'frage': q['frage'].strip(), 'antworten': [a.strip() for a in q['antworten']],
                               'richtig': q['richtig'], 'bild': q.get('bild')})
            else:
                print(f'Hinweis: {f.name}, Frage {i} hat ein ungültiges Format und wird übersprungen.', flush=True)
        if fragen:
            out[f.stem] = {'titel': str(data.get('titel') or f.stem), 'klasse': str(data.get('klasse') or ''), 'fragen': fragen}
    return out

QUIZZES = load_quizzes()
if not QUIZZES: raise SystemExit('Keine Quizdateien in quizze/ gefunden.')
FIRST_QUIZ = next(iter(QUIZZES))
COUNTS = (5, 10, 15, 20, 30, 0)          # 0 = alle Fragen
DURATIONS = (10, 15, 20, 30, 45, 60)

# ---------------------------------------------------------------- Raumzustand
lock = threading.RLock()
pin = str(secrets.randbelow(900000) + 100000)
admin = os.environ.get('ADMIN_KEY') or secrets.token_urlsafe(24)
players = {}; phase = 'lobby'; idx = 0; end = 0
quiz = FIRST_QUIZ; questions = []; duration = 20; roundid = 0; paused = False; frozen = 0; distribution = []
teacher_last_seen = None; teacher_left_at = None
RESULT_TIME = 10; PLAYER_TIMEOUT = 15; TEACHER_TIMEOUT = 25; TEACHER_CLOSE_GRACE = 8; REJOIN_AFTER = 6
PAGE = (BASE / 'static' / 'spiel.html').read_text(encoding='utf8')

# All room state is switched only while holding the shared lock.
ROOM_FIELDS = 'pin admin players phase idx end quiz questions duration roundid paused frozen distribution teacher_last_seen teacher_left_at'.split()
MASTER_KEY = admin
rooms = {}
def snapshot(): return {k: globals()[k] for k in ROOM_FIELDS}
rooms[MASTER_KEY] = snapshot()
# Auf Render gibt es den festen Lehrerraum nur, wenn ADMIN_KEY gesetzt ist.
if os.environ.get('PORT') and not os.environ.get('ADMIN_KEY'): rooms.pop(MASTER_KEY, None)
room_owners = {}; pending_rooms = {}; join_tickets = {}

# ---------------------------------------------------------------- LernArena-Anbindung
SELF_URL = os.environ.get('PUBLIC_URL', 'https://quiz-engine.onrender.com').rstrip('/')
ORIGINS = {"https://oktay2737.github.io", "https://lernarena.onrender.com"}
SUPABASE = "https://eafdgykgsjhprwekxljt.supabase.co"
PUBLIC_KEY = "sb_publishable_glL6IE7kCYevg074jT0RkA_PDEpCZgZ"

def approved_teacher(token):
    if not token or len(token) > 8192: return None
    headers = {"apikey": PUBLIC_KEY, "Authorization": "Bearer " + token}
    try:
        with urlopen(Request(SUPABASE + "/auth/v1/user", headers=headers), timeout=10) as r: user = json.load(r)
        uid = str(uuid.UUID(user["id"]))
        if not user.get("email_confirmed_at"): return None
        with urlopen(Request(SUPABASE + "/rest/v1/teacher_profiles?select=approved&id=eq." + uid, headers=headers), timeout=10) as r: rows = json.load(r)
        return uid if len(rows) == 1 and rows[0].get("approved") is True else None
    except (HTTPError, URLError, ValueError, KeyError, TimeoutError): return None

def unique_pin():
    used = {r['pin'] for r in rooms.values()} | {pin}
    while True:
        p = str(secrets.randbelow(900000) + 100000)
        if p not in used: return p

@contextmanager
def room_context(key):
    globals().update(rooms[key])
    try: yield
    finally: rooms[key] = snapshot()

def locate(key='', token='', join_pin=''):
    if isinstance(key, str) and key in rooms: return key
    for k, r in rooms.items():
        if isinstance(token, str) and token and token in r['players']: return k
        if join_pin and join_pin == r['pin']: return k
    return None

def new_room():
    if len(rooms) >= 50: raise ValueError('Zu viele Spielräume.')
    k = secrets.token_urlsafe(32)
    rooms[k] = dict(pin=unique_pin(), admin=k, players={}, phase='lobby', idx=0, end=0, quiz=FIRST_QUIZ, questions=[],
                    duration=20, roundid=0, paused=False, frozen=0, distribution=[],
                    teacher_last_seen=time.monotonic(), teacher_left_at=None)
    return k

def active(v, now=None):
    """Spieler zählt für 'alle haben geantwortet', wenn er verbunden ist und nicht auf die nächste Frage wartet."""
    return not v.get('waiting') and (now or time.monotonic()) - v['last_seen'] <= PLAYER_TIMEOUT

def build_questions(quiz_id, count):
    pool = QUIZZES[quiz_id]['fragen']
    chosen = random.sample(pool, len(pool) if count == 0 else min(count, len(pool)))
    result = []
    for q in chosen:                      # Antworten mischen, richtige Antwort mitführen
        order = list(range(len(q['antworten']))); random.shuffle(order)
        result.append({'frage': q['frage'], 'bild': q['bild'],
                       'antworten': [q['antworten'][i] for i in order], 'richtig': order.index(q['richtig'])})
    return result

# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args): pass

    def reply(self, obj, status=200, html=False):
        data = (obj if html else json.dumps(obj, ensure_ascii=False)).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store'); self.send_header('Referrer-Policy', 'no-referrer')
        self.cors(); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    def cors(self):
        if self.headers.get("Origin") in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin")); self.send_header("Vary", "Origin")

    def do_OPTIONS(self):
        if self.path not in ("/launch", "/resolve-pin") or self.headers.get("Origin") not in ORIGINS: return self.reply({}, 403)
        self.send_response(204); self.cors()
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type"); self.end_headers()

    def launch(self):
        if self.headers.get("Origin") not in ORIGINS: return self.reply({"error": "Keine Berechtigung."}, 403)
        auth = self.headers.get("Authorization", "")
        uid = approved_teacher(auth[7:]) if auth.startswith("Bearer ") else None
        if not uid: return self.reply({"error": "Konto nicht freigeschaltet oder Anmeldung abgelaufen."}, 403)
        with lock:
            k = next((k for k, v in room_owners.items() if v == uid and k in rooms), None)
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
            if not k or rooms[k]['phase'] not in ('lobby', 'question', 'result') or (k not in pending_rooms and rooms[k]['teacher_last_seen'] is None):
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
            if not IMAGE_NAME.match(name) or not (IMAGE_DIR / name).is_file(): return self.reply({}, 404)
            ext = name.rsplit('.', 1)[1].lower()
            return self.send_file(IMAGE_DIR / name, {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'webp': 'image/webp', 'svg': 'image/svg+xml'}[ext])
        if u.path == '/lehrer' and key not in rooms: return self.reply('<h1>Lehrerlink ungültig</h1><p>Bitte den Lehrerlink mit dem richtigen Schlüssel verwenden.</p>', 403, html=True)
        if u.path in ('/', '/schueler', '/lehrer'): return self.reply(PAGE, html=True)
        if u.path == '/health': return self.reply({'ok': True, 'quizze': len(QUIZZES)})
        if u.path != '/state': return self.reply({}, 404)
        with lock:
            room = locate(key, token)
            if room is None:
                return self.reply(dict(phase='lobby', roundid=0, total=0, idx=0, pin='', players=[], valid=False, mine=None, answered=0, eligible=0,
                                       waiting=False, distribution=[], question='', answers=[], image=None, paused=False, timerTotal=20, remaining=0,
                                       correct=None, quizTitle='', quizzes=[], quiz=''))
            with room_context(room): return self.room_state(key, token)

    def room_state(self, key, token):
        global teacher_last_seen, teacher_left_at
        tick(); me = players.get(token); now = time.monotonic()
        if me: me['last_seen'] = now
        is_teacher = key == admin
        if is_teacher: teacher_last_seen = now; teacher_left_at = None; pending_rooms.pop(key, None)
        roster = sorted([{'name': v['name'], 'score': v['score'], 'online': now - v['last_seen'] <= PLAYER_TIMEOUT} for v in players.values()], key=lambda x: -x['score'])
        q = questions[idx] if questions and phase != 'lobby' else None
        show_result = phase in ('result', 'finished')
        self.reply(dict(
            phase=phase, roundid=roundid, total=len(questions), idx=idx, pin=pin if is_teacher else '', players=roster,
            valid=me is not None, mine=me['answer'] if me else None,
            answered=sum(v['answer'] is not None for v in players.values() if active(v, now)),
            eligible=sum(active(v, now) for v in players.values()),
            waiting=bool(me and me.get('waiting')),
            distribution=distribution if is_teacher and show_result else [],
            question=q['frage'] if q else '', answers=q['antworten'] if q else [], image=('/bild/' + q['bild']) if q and q['bild'] else None,
            paused=paused, timerTotal=RESULT_TIME if phase == 'result' else duration,
            remaining=max(0, frozen if paused else end - now),
            correct=q['richtig'] if q and show_result else None,
            quiz=quiz, quizTitle=QUIZZES[quiz]['titel'] if quiz in QUIZZES else '',
            quizzes=[{'id': k, 'titel': v['titel'], 'klasse': v['klasse'], 'anzahl': len(v['fragen'])} for k, v in QUIZZES.items()] if is_teacher and phase == 'lobby' else []))

    def do_POST(self):
        if self.path == '/launch': return self.launch()
        if self.path == '/resolve-pin': return self.resolve_pin()
        if self.path != '/api': return self.reply({}, 404)
        try:
            n = int(self.headers.get('Content-Length', 0)); assert 0 < n < 4096
            d = json.loads(self.rfile.read(n)); a = d['action']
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
        name = str(d.get('name', '')).strip()[:24]
        assert phase in ('lobby', 'question', 'result') and d.get('pin') == pin and name, 'PIN oder Name ungültig.'
        device = d.get('device'); assert isinstance(device, str) and len(device) == 48, 'Browserkennung fehlt.'
        now = time.monotonic()
        # Wiedereinstieg: gleicher Browser, oder gleicher Name nach Verbindungsabbruch -> Punkte bleiben erhalten.
        old = next((t for t, v in players.items() if v.get('device') == device), None)
        if old is None:
            old = next((t for t, v in players.items() if v['name'].casefold() == name.casefold() and now - v['last_seen'] > REJOIN_AFTER), None)
        if any(v['name'].casefold() == name.casefold() for t, v in players.items() if t != old):
            raise AssertionError('Name bereits vergeben.')
        t = secrets.token_urlsafe(24)
        if old is not None:
            v = players.pop(old); v.update(name=name, device=device, last_seen=now)
            if phase == 'question' and v['answer'] is None: v['waiting'] = False
            players[t] = v
        else:
            assert len(players) < 60, 'Spiel voll.'
            # Nachzügler dürfen sofort mitspielen, wenn die Frage noch läuft.
            players[t] = {'name': name, 'score': 0, 'answer': None, 'answer_points': 0, 'last_seen': now, 'device': device, 'waiting': phase == 'result'}
        return self.reply({'token': t})

    def room_action(self, d, a):
        global phase, idx, end, pin, quiz, questions, duration, roundid, paused, frozen, teacher_last_seen, teacher_left_at
        try:
            tick()
            if a == 'leave':
                v = players.get(d.get('token'))
                if v: v['last_seen'] = 0 if phase != 'lobby' else v['last_seen']
                if v and phase == 'lobby': players.pop(d.get('token'), None)
                return self.reply({'ok': True})
            if a == 'teacher_leave':
                assert d.get('key') == admin, 'Keine Berechtigung.'
                teacher_left_at = time.monotonic(); return self.reply({'ok': True})
            if a == 'join': return self.join(d)
            if a == 'answer':
                v = players.get(d.get('token')); c = d.get('choice')
                assert v and not v.get('waiting') and phase == 'question' and not paused and d.get('idx') == idx and v['answer'] is None \
                    and type(c) == int and 0 <= c < len(questions[idx]['antworten']) and d.get('roundid') == roundid, 'Antwort nicht möglich.'
                v['answer'] = c
                v['answer_points'] = 500 + int(500 * max(0, end - time.monotonic()) / duration)
                if all(x['answer'] is not None for x in players.values() if active(x)): reveal()
            else:
                assert d.get('key') == admin, 'Keine Berechtigung.'
                if a == 'kickall':
                    clear_game(); teacher_last_seen = time.monotonic(); teacher_left_at = None
                elif a == 'start' and phase == 'lobby' and players:
                    qz = d.get('quiz'); count = d.get('count'); dur = d.get('duration')
                    assert qz in QUIZZES and count in COUNTS and dur in DURATIONS, 'Ungültige Einstellungen.'
                    quiz = qz; duration = dur; questions = build_questions(qz, count); idx = 0; roundid += 1; begin()
                elif (a == 'again' and phase == 'finished') or (a == 'restart' and phase in ('question', 'result', 'finished')):
                    idx = 0; phase = 'lobby'; paused = False; frozen = 0; end = 0; roundid += 1
                    for v in players.values(): v['score'] = 0; v['answer'] = None; v['waiting'] = False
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

# ---------------------------------------------------------------- Spielablauf
def clear_game():
    global phase, idx, end, pin, roundid, paused, frozen
    players.clear(); idx = 0; phase = 'lobby'; paused = False; frozen = 0; end = 0; roundid += 1; pin = unique_pin()

def begin():
    global phase, end
    for v in players.values(): v['answer'] = None; v['answer_points'] = 0; v['waiting'] = False
    phase = 'question'; end = time.monotonic() + duration

def reveal():
    global phase, end, distribution
    q = questions[idx]; distribution = [0] * (len(q['antworten']) + 1)
    for v in players.values():
        if v.get('waiting'): continue
        distribution[v['answer'] if v['answer'] is not None else len(q['antworten'])] += 1
        if v['answer'] == q['richtig']: v['score'] += v.get('answer_points', 0)
    phase = 'result'; end = time.monotonic() + RESULT_TIME

def tick():
    global phase, idx, teacher_last_seen, teacher_left_at
    now = time.monotonic()
    if phase == 'lobby':   # Nur in der Lobby werden getrennte Spieler entfernt; im Spiel bleiben ihre Punkte.
        for t, v in list(players.items()):
            if now - v['last_seen'] > PLAYER_TIMEOUT: players.pop(t, None)
    if admin not in pending_rooms and ((teacher_left_at is not None and now - teacher_left_at > TEACHER_CLOSE_GRACE)
                                       or (teacher_last_seen is not None and now - teacher_last_seen > TEACHER_TIMEOUT)):
        clear_game(); teacher_last_seen = None; teacher_left_at = None
    if paused: return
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
                if k != MASTER_KEY and rooms[k]['teacher_last_seen'] is None:
                    del rooms[k]; room_owners.pop(k, None); pending_rooms.pop(k, None)
        time.sleep(.05)

if __name__ == '__main__':
    threading.Thread(target=clock, daemon=True).start()
    port = int(os.environ.get('PORT', '8080')); host = '0.0.0.0' if args.lan or os.environ.get('PORT') else '127.0.0.1'
    server = ThreadingHTTPServer((host, port), Handler)
    print(f'Server gestartet auf Port {port} – {len(QUIZZES)} Quiz(ze) geladen', flush=True)
    if not os.environ.get('PORT'):
        print(f'Lehrer (lokal): http://localhost:{port}/lehrer?key={admin}', flush=True)
        print(f'Schüler (lokal): http://localhost:{port}/schueler', flush=True)
    server.serve_forever()
