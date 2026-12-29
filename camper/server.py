"""Unser Camper: kleiner Server für Home Assistant.
Port 8099: nur Home Assistant (Ingress). Port 8080: nur mit gültiger Cloudflare-Access-Anmeldung."""
import base64, http.client, json, os, re, secrets, signal, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CAMPER_DATA", "/data")
INGRESS = os.environ.get("CAMPER_INGRESS", "172.30.32.2")
STATE = os.path.join(DATA, "camper.json")
VAPID = os.path.join(DATA, "vapid.pem")
CONTACT = "https://github.com/hanni300790/camper"  # Pflichtangabe für die Mitteilungsdienste
LOCK = threading.Lock()
POOL = ThreadPoolExecutor(4)
MAX_USERS, MAX_OPEN, MAX_DEVICES = 50, 20, 10
try:
    with open(os.path.join(DATA, "options.json"), encoding="utf8") as f:
        OPT = json.load(f)
except FileNotFoundError:
    OPT = {}
opt = lambda k: str(OPT.get(k) or "").strip()
TEAM = re.sub(r"^https?://|/.*$", "", opt("access_team"))
if TEAM and "." not in TEAM:
    TEAM += ".cloudflareaccess.com"
AUD = opt("access_aud")
OWNER, PAPA = opt("email_ich").lower(), opt("email_papa").lower()
PAPA_KEY = "owner" if PAPA and PAPA == OWNER else PAPA
KEYS = jwt.PyJWKClient(f"https://{TEAM}/cdn-cgi/access/certs", cache_keys=True) if TEAM and AUD else None


def read(name):
    with open(os.path.join(HERE, name), "rb") as f:
        return f.read()


MANIFEST = json.dumps({"name": "Unser Camper", "short_name": "Camper", "lang": "de", "id": "./", "start_url": "./", "scope": "./", "display": "standalone",
                       "background_color": "#ffffff", "theme_color": "#ffffff", "icons": [{"src": "icon.png", "sizes": "512x512", "type": "image/png"}]}, ensure_ascii=False).encode()
FILES = {"/": (read("index.html"), "text/html; charset=utf-8"), "/sw.js": (read("sw.js"), "text/javascript; charset=utf-8"),
         "/manifest.webmanifest": (MANIFEST, "application/manifest+json")}
for n in os.listdir(os.path.join(HERE, "static")):
    FILES["/" + n] = (read("static/" + n), "font/woff2" if n.endswith("woff2") else "image/png")
FILES["/index.html"] = FILES["/"]


def changes():
    """Versionshinweise aus CHANGELOG.md, neueste zuerst."""
    out = []
    for line in read("CHANGELOG.md").decode().splitlines():
        if m := re.match(r"## (\d+\.\d+\.\d+)(?: \((.+)\))?\s*$", line):
            out.append({"v": m[1], "date": m[2] or "", "items": []})
        elif out and line.startswith("- "):
            out[-1]["items"].append(line[2:].strip())
    return out


CHANGES = changes()


# ---- Daten: p = Personen (Anmeldung -> Kennung und Name), b = Fahrten, push = Geräte je Anmeldung

def load():
    if not os.path.exists(STATE):  # defekte Datei soll auffallen, nicht überschrieben werden
        return {"p": {}, "b": [], "push": {}}
    with open(STATE, encoding="utf8") as f:
        return json.load(f)


def store(s):
    with open(STATE + ".tmp", "w", encoding="utf8") as f:
        json.dump(s, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(STATE + ".tmp", STATE)


def clash(x, y):
    """Überschneidung. Der letzte Tag einer Fahrt darf der erste der nächsten sein, außer bei Tagesfahrten."""
    if x["von"] > y["bis"] or x["bis"] < y["von"]:
        return False
    multi = x["von"] < x["bis"] and y["von"] < y["bis"]
    return not (multi and (x["bis"] == y["von"] or y["bis"] == x["von"]))


def taken(s, x):
    return any(y["st"] == "ja" and y["id"] != x["id"] and clash(x, y) for y in s["b"])


def view(s, me):
    """Was eine Person sehen darf: alle Fahrten und Namen, aber keine E-Mail-Adressen."""
    p = s["p"].get(me) or {"id": "", "name": ""}
    since = (date.today() - timedelta(days=60)).isoformat()
    return {"me": p["id"], "name": p["name"], "papa": me == PAPA_KEY, "papaSet": bool(PAPA_KEY), "papaPush": bool(s["push"].get(PAPA_KEY)),
            "names": {q["id"]: q["name"] for q in s["p"].values()}, "b": [x for x in s["b"] if x["bis"] >= since], "key": public_key(), "version": CHANGES[0]["v"]}


class Refuse(Exception):
    """Antwort an die Seite mit verständlichem Grund."""
    def __init__(self, code, text):
        self.code, self.text = code, text


def text(x, n, need=False):
    if not isinstance(x, str) or len(x) > n or need and not x.strip():
        raise ValueError("Text")
    return re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", x).strip()


def day(x):
    if not (isinstance(x, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", x)):
        raise ValueError("Tag")
    return date.fromisoformat(x)


WD, MO = "Mo Di Mi Do Fr Sa So".split(), "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split()


def when(x):
    f = lambda i: f"{WD[i.weekday()]} {i.day}. {MO[i.month - 1]}"
    a, b = date.fromisoformat(x["von"]), date.fromisoformat(x["bis"])
    return f(a) if a == b else f"{f(a)} bis {f(b)}"


def key_of(s, pid):
    return next((k for k, p in s["p"].items() if p["id"] == pid), None)


def find(s, i):
    for x in s["b"]:
        if x["id"] == i:
            return x
    raise Refuse(404, "Diese Fahrt gibt es nicht mehr.")


def act(s, me, what, q):
    """Führt eine Änderung aus. Gibt Mitteilungen als Liste (Empfänger, Titel, Text) zurück."""
    today = date.today()
    if what == "name":
        name = text(q["name"], 30, True)
        if me not in s["p"]:
            if len(s["p"]) >= MAX_USERS:
                raise Refuse(403, "Zu viele Personen.")
            s["p"][me] = {"id": secrets.token_hex(6), "name": name}
        s["p"][me]["name"] = name
        return []
    if what == "push":
        sub = clean_sub(q["sub"])
        for k in s["push"]:
            s["push"][k] = [d for d in s["push"][k] if d["endpoint"] != sub["endpoint"]]
        s["push"][me] = (s["push"].get(me, []) + [sub])[-MAX_DEVICES:]
        return [(me, "Unser Camper", "Mitteilungen sind eingeschaltet.")] if q.get("neu") is True else []
    if what == "pushoff":
        s["push"][me] = [d for d in s["push"].get(me, []) if d["endpoint"] != q["endpoint"]]
        return []
    if me not in s["p"]:
        raise Refuse(403, "Bitte zuerst deinen Namen eintragen.")
    pid, name, papa = s["p"][me]["id"], s["p"][me]["name"], me == PAPA_KEY
    if what == "book":
        a, b = day(q["von"]), day(q["bis"])
        # Ein Tag Spielraum, falls jemand kurz nach Mitternacht in einer anderen Zeitzone ist
        if not (today - timedelta(days=1) <= a <= b <= today + timedelta(days=800)) or (b - a).days > 60:
            raise Refuse(400, "Bitte prüfe die Tage.")
        x = {"id": secrets.token_hex(8), "who": pid, "von": a.isoformat(), "bis": b.isoformat(), "ziel": text(q["ziel"], 60), "text": text(q["text"], 300), "st": "ja" if papa else "offen", "re": ""}
        if taken(s, x):
            raise Refuse(409, "Diese Tage sind inzwischen vergeben.")
        if not papa and sum(y["who"] == pid and y["st"] == "offen" and y["bis"] >= today.isoformat() for y in s["b"]) >= MAX_OPEN:
            raise Refuse(429, "Du hast schon sehr viele offene Anfragen.")
        s["b"].append(x)
        return [] if papa else [(PAPA_KEY, f"{name} fragt den Camper an", when(x) + (f", {x['ziel']}" if x["ziel"] else ""))]
    x = find(s, q["id"])
    who = key_of(s, x["who"])
    if what == "decide":
        if not papa:
            raise Refuse(403, "Nur Papa darf entscheiden.")
        if q["st"] not in ("ja", "nein"):
            raise ValueError("Status")
        if x["st"] != "offen":
            raise Refuse(409, "Diese Anfrage ist schon entschieden.")
        if q["st"] == "ja" and taken(s, x):
            raise Refuse(409, "Diese Tage sind inzwischen vergeben.")
        x["st"], x["re"] = q["st"], text(q["re"], 300)
        return [(who, "Papa hat zugesagt" if x["st"] == "ja" else "Papa hat abgesagt", when(x) + (f". {x['re']}" if x["re"] else ""))]
    if what == "cancel":
        if x["who"] == pid:
            s["b"].remove(x)
            return [] if papa or x["st"] == "nein" else [(PAPA_KEY, f"{name} braucht den Camper nicht mehr", when(x))]
        if not papa:
            raise Refuse(403, "Das ist nicht deine Fahrt.")
        x["st"], x["re"] = "nein", ""
        return [(who, "Papa hat abgesagt", when(x))]
    raise Refuse(404, "Nicht gefunden.")


# ---- Mitteilungen (Web Push nach RFC 8291 und RFC 8292)

b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
unb64 = lambda t: base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))
raw = lambda k: k.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
PUSH_HOSTS = re.compile(r"([a-z0-9-]+\.)*(push\.apple\.com|push\.services\.mozilla\.com|notify\.windows\.com)|fcm\.googleapis\.com")


def signing_key():
    if not os.path.exists(VAPID):
        pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        with open(os.open(VAPID, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(pem)
    with open(VAPID, "rb") as f:
        return serialization.load_pem_private_key(f.read(), None)


KEY = signing_key()
public_key = lambda: b64(raw(KEY.public_key()))


def clean_sub(d):
    u = urlsplit(d["endpoint"])
    if not (len(d["endpoint"]) < 1000 and u.scheme == "https" and u.port in (None, 443) and PUSH_HOSTS.fullmatch(u.hostname or "")):
        raise ValueError("Gerät")
    p, a = unb64(d["keys"]["p256dh"]), unb64(d["keys"]["auth"])
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p)
    if len(a) != 16:
        raise ValueError("Gerät")
    return {"endpoint": d["endpoint"], "p256dh": b64(p), "auth": b64(a)}


def encrypt(sub, data, eph=None, salt=None):
    eph, salt = eph or ec.generate_private_key(ec.SECP256R1()), salt or secrets.token_bytes(16)
    ua, me = unb64(sub["p256dh"]), raw(eph.public_key())
    shared = eph.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua))
    kdf = lambda n, s, i, k: HKDF(hashes.SHA256(), n, s, i).derive(k)
    ikm = kdf(32, unb64(sub["auth"]), b"WebPush: info\0" + ua + me, shared)
    body = AESGCM(kdf(16, salt, b"Content-Encoding: aes128gcm\0", ikm)).encrypt(kdf(12, salt, b"Content-Encoding: nonce\0", ikm), data + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(me)]) + me + body


def push(sub, title, body):
    u = urlsplit(sub["endpoint"])
    token = jwt.encode({"aud": f"https://{u.hostname}", "exp": int(time.time()) + 12 * 3600, "sub": CONTACT}, KEY, algorithm="ES256")
    data = encrypt(sub, json.dumps({"title": title, "body": body[:600]}, ensure_ascii=False).encode())
    c = http.client.HTTPSConnection(u.hostname, 443, timeout=20)
    try:
        c.request("POST", u.path + (f"?{u.query}" if u.query else ""), data, {"Authorization": f"vapid t={token}, k={public_key()}", "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": "604800", "Urgency": "high"})
        r = c.getresponse()
        return r.status, r.read(300).decode("utf8", "replace")
    finally:
        c.close()


def deliver(to, title, body):
    try:
        with LOCK:
            subs = load()["push"].get(to, [])
        for d in subs:
            try:
                code, why = push(d, title, body)
            except OSError as e:
                code, why = 0, type(e).__name__
            print("Mitteilung:", "zugestellt" if code in (200, 201, 202) else f"fehlgeschlagen ({code} {why})")
            if code in (404, 410):  # Gerät hat Mitteilungen abgeschaltet
                with LOCK:
                    s = load()
                    s["push"][to] = [x for x in s["push"].get(to, []) if x["endpoint"] != d["endpoint"]]
                    store(s)
    except Exception as e:
        print("Mitteilung fehlgeschlagen:", type(e).__name__)


# ---- Kalender

def calendar(x, name):
    """Ganztägiger Termin. Gleiche Kennung bei erneutem Übernehmen."""
    esc = lambda t: re.sub(r"([\\;,])", r"\\\1", t).replace("\n", "\\n")
    plain = lambda i: i.replace("-", "")
    end = (date.fromisoformat(x["bis"]) + timedelta(days=1)).isoformat()
    note = " ".join(t for t in (x["text"], f"Papa: {x['re']}" if x["re"] else "") if t)
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Unser Camper//DE", "METHOD:PUBLISH", "BEGIN:VEVENT", f"UID:{x['id']}@camper",
           f"DTSTAMP:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}", f"DTSTART;VALUE=DATE:{plain(x['von'])}", f"DTEND;VALUE=DATE:{plain(end)}",
           "SUMMARY:" + esc(f"Camper: {x['ziel'] or name}"), "DESCRIPTION:" + esc(note), "TRANSP:TRANSPARENT", "END:VEVENT", "END:VCALENDAR"]
    lines = []
    for line in out:  # höchstens 75 Bytes je Zeile
        part = ""
        for ch in line:
            if len((part + ch).encode()) > 73:
                lines.append(part)
                part = " "
            part += ch
        lines.append(part)
    return ("\r\n".join(lines) + "\r\n").encode()


# ---- Zugang

CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; object-src 'none'; frame-ancestors 'self'"


class Base(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json; charset=utf-8", extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
                     "X-Frame-Options": "SAMEORIGIN", "Content-Security-Policy": CSP, **(extra or {})}.items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def person(self):
        try:
            me = self.who()
        except Exception as e:
            print("Zugang abgelehnt:", type(e).__name__)
            me = None
        if me is None:
            self.close_connection = True
            self.send(403, "Kein Zugang.".encode(), "text/plain; charset=utf-8")
        return me

    def do_GET(self):
        me = self.person()
        if me is None:
            return
        path, _, query = self.path.partition("?")
        path = "/" + path.strip("/")
        if path in FILES:
            body, kind = FILES[path]
            return self.send(200, body, kind, {"Cache-Control": "private, max-age=604800"} if kind == "font/woff2" else None)
        if path == "/api/state":
            with LOCK:
                return self.send(200, view(load(), me))
        if path == "/api/changes":
            return self.send(200, CHANGES)
        if path == "/api/fahrt.ics":
            i = parse_qs(query).get("id", [""])[0]
            with LOCK:
                s = load()
            x = next((x for x in s["b"] if x["id"] == i and x["st"] == "ja"), None)
            if x:
                name = next((p["name"] for p in s["p"].values() if p["id"] == x["who"]), "")
                return self.send(200, calendar(x, name), "text/calendar; charset=utf-8", {"Content-Disposition": 'inline; filename="camper.ics"'})
        self.send(404, {"error": "Nicht gefunden."})

    def do_POST(self):
        me = self.person()
        if me is None:
            return
        self.close_connection = True
        m = re.fullmatch(r"/api/(name|push|pushoff|book|decide|cancel)", "/" + self.path.split("?")[0].strip("/"))
        if not m:
            return self.send(404, {"error": "Nicht gefunden."})
        try:
            n = int(self.headers.get("Content-Length", 0))
            if self.headers.get("X-Camper") != "1" or not 0 < n <= 8000:
                raise ValueError("Anfrage")
            q = json.loads(self.rfile.read(n))
            with LOCK:
                s = load()
                before = json.dumps(s)
                mail = act(s, me, m[1], q)
                if json.dumps(s) != before:
                    store(s)
                answer = view(s, me)
        except Refuse as e:
            return self.send(e.code, {"error": e.text})
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.send(400, {"error": "Das hat nicht geklappt. Bitte prüfe deine Angaben."})
        self.send(200, answer)
        for to, title, body in mail:
            if to:
                POOL.submit(deliver, to, title, body)


class Ingress(Base):
    def who(self):
        return "owner" if self.client_address[0] == INGRESS else None


class Access(Base):
    def who(self):
        token = self.headers.get("Cf-Access-Jwt-Assertion")
        if not (KEYS and token):
            return None
        key = KEYS.get_signing_key_from_jwt(token).key
        c = jwt.decode(token, key, algorithms=["RS256"], audience=AUD, issuer=f"https://{TEAM}", options={"require": ["exp", "iss", "aud"]})
        mail = str(c.get("email") or "").strip().lower()
        if "@" not in mail or len(mail) > 254:  # z. B. Dienst-Token ohne Person
            return None
        return "owner" if mail == OWNER else mail


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))  # sauber beenden, wenn Home Assistant die App stoppt
    ext = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("CAMPER_EXT", 8080))), Access)
    threading.Thread(target=ext.serve_forever, daemon=True).start()
    print("Camper läuft. Zugang von außen:", "eingerichtet" if KEYS else "gesperrt (noch nicht eingerichtet)")
    print("Papas Adresse:", "eingetragen" if PAPA_KEY else "fehlt noch")
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("CAMPER_INT", 8099))), Ingress).serve_forever()
