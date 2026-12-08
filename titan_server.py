#!/usr/bin/env python3
"""NordikRE · TITAN server tunggal.

Satu alamat, satu port: WebSocket (AUTH/PING/POSITION) + HTTP (panel, /api, /ping).
Panel lisensi disimpan di SQLite lokal, jadi tidak perlu host lain.
"""
import asyncio, base64, hashlib, hmac, json, math, os, secrets, sqlite3, ssl, subprocess, sys, time
from urllib.parse import urlparse, parse_qs

from websockets.asyncio.server import serve

HERE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(HERE, "public")
DB_PATH = os.environ.get("DB_PATH", os.path.join(HERE, "nordikre.db"))
PORT = int(os.environ.get("PORT", 8769))
HOST = os.environ.get("HOST", "0.0.0.0")
CERT = os.environ.get("TLS_CERT", os.path.join(HERE, "cert.pem"))
KEY = os.environ.get("TLS_KEY", os.path.join(HERE, "key.pem"))
ENGINE = os.environ.get("STOCKFISH", "/usr/games/stockfish")
MOVETIME = int(os.environ.get("MOVETIME_MS", 300))
MAX_CAND = 4
KEY_PREFIX = "NordikRE"
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
DAY = 86400000
RECOVERY = os.environ.get("NORDIKRE_RECOVERY", "NordikRE-RECOVERY-2026-b7f1c9")

# ---------------------------------------------------------------- storage
def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          username TEXT PRIMARY KEY, role TEXT, salt TEXT, hash TEXT, created_at INTEGER);
        CREATE TABLE IF NOT EXISTS keys(
          key TEXT PRIMARY KEY, plan TEXT, trial INTEGER, lifetime INTEGER, unlimited INTEGER,
          days INTEGER, created_at INTEGER, created_by TEXT, expires_at INTEGER, status TEXT,
          note TEXT, hwid TEXT, first_used INTEGER, last_seen INTEGER);
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """)

def secret():
    s = os.environ.get("NORDIKRE_SECRET")
    if s:
        return s
    with db() as con:
        row = con.execute("SELECT v FROM meta WHERE k='secret'").fetchone()
        if row:
            return row["v"]
        s = secrets.token_hex(32)
        con.execute("INSERT INTO meta(k,v) VALUES('secret',?)", (s,))
    return s

def hash_pw(password, salt):
    return hashlib.scrypt(str(password).encode(), salt=salt.encode(), n=16384, r=8, p=1, dklen=64).hex()

def b64(b): return base64.urlsafe_b64encode(b).decode().rstrip("=")

def make_token(username):
    payload = b64(json.dumps({"u": username, "exp": int(time.time() * 1000) + 7 * DAY}).encode())
    sig = b64(hmac.new(secret().encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"

def read_token(raw):
    if not raw or "." not in raw:
        return None
    payload, sig = raw.split(".", 1)
    want = b64(hmac.new(secret().encode(), payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception:
        return None
    if data.get("exp", 0) < time.time() * 1000:
        return None
    with db() as con:
        row = con.execute("SELECT * FROM users WHERE username=?", (data["u"],)).fetchone()
    return dict(row) if row else None

def new_key():
    g = lambda: "".join(secrets.choice(ALPHABET) for _ in range(4))
    return f"{KEY_PREFIX}-{g()}-{g()}-{g()}"

def key_state(rec, now=None):
    now = now or time.time() * 1000
    if rec["status"] == "revoked":
        return "revoked"
    if rec["expires_at"] and rec["expires_at"] < now:
        return "expired"
    return "active"

def brief(row):
    return {"username": row["username"], "role": row["role"], "createdAt": row["created_at"]} if row else None

def counts():
    with db() as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM keys").fetchall()]
        users = con.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    now = time.time() * 1000
    c = {"total": len(rows), "active": 0, "expired": 0, "revoked": 0, "trial": 0,
         "lifetime": 0, "bound": 0, "unlimited": 0}
    for r in rows:
        c[key_state(r, now)] += 1
        if r["trial"]: c["trial"] += 1
        if r["lifetime"]: c["lifetime"] += 1
        if r["hwid"]: c["bound"] += 1
        if r["unlimited"]: c["unlimited"] += 1
    return c, users

def validate_key(key, hwid=None):
    key = str(key or "").strip().upper()
    if not key.startswith(KEY_PREFIX.upper() + "-"):
        return {"valid": False, "reason": "format"}
    with db() as con:
        row = con.execute("SELECT * FROM keys WHERE UPPER(key)=?", (key,)).fetchone()
        if not row:
            return {"valid": False, "reason": "not-found"}
        rec = dict(row)
        now = time.time() * 1000
        if rec["status"] == "revoked":
            return {"valid": False, "reason": "revoked"}
        if rec["expires_at"] and rec["expires_at"] < now:
            return {"valid": False, "reason": "expired", "expiresAt": rec["expires_at"]}
        if hwid and not rec["unlimited"]:
            if not rec["hwid"]:
                con.execute("UPDATE keys SET hwid=?, first_used=? WHERE UPPER(key)=?", (str(hwid), now, key))
            elif rec["hwid"] != str(hwid):
                return {"valid": False, "reason": "device-mismatch"}
        con.execute("UPDATE keys SET last_seen=? WHERE UPPER(key)=?", (now, key))
    exp = rec["expires_at"]
    return {"valid": True, "key": rec["key"], "plan": rec["plan"], "trial": bool(rec["trial"]),
            "lifetime": bool(rec["lifetime"]), "unlimited": bool(rec["unlimited"]),
            "expiresAt": exp, "daysLeft": None if not exp else max(0, math.ceil((exp - now) / DAY))}

# ---------------------------------------------------------------- panel API (Starlette)

def api(route, method, body, query, headers):
    body = body or {}
    tok = headers.get("authorization", "")
    user = read_token(tok[7:]) if tok.lower().startswith("bearer ") else None
    now = time.time() * 1000

    if route == "/api/brand":
        return (200, {"name": "NordikRE Panel", "developer": "NordikRE", "prefix": KEY_PREFIX, "version": "2.0.0"})

    if route == "/api/register" and method == "POST":
        u = str(body.get("username", "")).strip().lower()
        p = str(body.get("password", ""))
        if not (3 <= len(u) <= 24) or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for ch in u):
            return (400, {"error": "username-invalid"})
        if len(p) < 6:
            return (400, {"error": "password-too-short"})
        with db() as con:
            if con.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
                return (400, {"error": "username-taken"})
            role = "owner" if con.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] == 0 else "admin"
            salt = secrets.token_hex(16)
            con.execute("INSERT INTO users VALUES(?,?,?,?,?)", (u, role, salt, hash_pw(p, salt), now))
            row = con.execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
        return (200, {"token": make_token(u), "profile": brief(row)})

    if route == "/api/login" and method == "POST":
        u = str(body.get("username", "")).strip().lower()
        with db() as con:
            row = con.execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
        if not row or not hmac.compare_digest(hash_pw(body.get("password", ""), row["salt"]), row["hash"]):
            return (401, {"error": "invalid-credentials"})
        return (200, {"token": make_token(u), "profile": brief(row)})

    if route == "/api/recover" and method == "POST":
        if body.get("secret") != RECOVERY:
            return (403, {"error": "recovery-denied"})
        with db() as con:
            users = [{"username": r["username"], "role": r["role"], "createdAt": r["created_at"]}
                     for r in con.execute("SELECT * FROM users").fetchall()]
            if not body.get("username"):
                return (200, {"users": users})
            u = str(body["username"]).strip().lower()
            np = str(body.get("newPassword", ""))
            if len(np) < 6:
                return (400, {"error": "password-too-short"})
            salt = secrets.token_hex(16)
            if con.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
                con.execute("UPDATE users SET salt=?, hash=? WHERE username=?", (salt, hash_pw(np, salt), u))
            else:
                role = "owner" if not users else "admin"
                con.execute("INSERT INTO users VALUES(?,?,?,?,?)", (u, role, salt, hash_pw(np, salt), now))
            row = con.execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
        return (200, {"token": make_token(u), "profile": brief(row)})

    if route == "/api/validate" and method == "POST":
        r = validate_key(body.get("key"), body.get("hwid"))
        return (200 if r.get("valid") else 403, r)

    if not user:
        return (401, {"error": "unauthorized"})

    if route == "/api/me":
        return (200, {"profile": brief(user)})

    if route == "/api/profile" and method == "POST":
        u = str(body.get("username", user["username"])).strip().lower()
        if not (3 <= len(u) <= 24) or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for ch in u):
            return (400, {"error": "username-invalid"})
        with db() as con:
            if u != user["username"] and con.execute("SELECT 1 FROM users WHERE username=?", (u,)).fetchone():
                return (400, {"error": "username-taken"})
            salt, h = user["salt"], user["hash"]
            if body.get("newPassword"):
                if len(str(body["newPassword"])) < 6:
                    return (400, {"error": "password-too-short"})
                if not hmac.compare_digest(hash_pw(body.get("currentPassword", ""), user["salt"]), user["hash"]):
                    return (400, {"error": "current-password-wrong"})
                salt = secrets.token_hex(16)
                h = hash_pw(body["newPassword"], salt)
            if u != user["username"]:
                con.execute("DELETE FROM users WHERE username=?", (user["username"],))
            con.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?,?)", (u, user["role"], salt, h, user["created_at"]))
            row = con.execute("SELECT * FROM users WHERE username=?", (u,)).fetchone()
        return (200, {"token": make_token(u), "profile": brief(row)})

    if route == "/api/stats":
        c, users = counts()
        return (200, {"counts": c, "users": users, "prefix": KEY_PREFIX})

    if route == "/api/keys" and method == "GET":
        q = (query.get("q", [""])[0] or "").strip().upper()
        status = query.get("status", ["all"])[0]
        limit = min(max(int(query.get("limit", ["200"])[0] or 200), 1), 1000)
        now2 = time.time() * 1000
        with db() as con:
            rows = [dict(r) for r in con.execute("SELECT * FROM keys ORDER BY created_at DESC").fetchall()]
        out = []
        for r in rows:
            st = key_state(r, now2)
            item = {"key": r["key"], "plan": r["plan"], "trial": bool(r["trial"]), "lifetime": bool(r["lifetime"]),
                    "unlimited": bool(r["unlimited"]), "days": r["days"], "createdAt": r["created_at"],
                    "createdBy": r["created_by"], "expiresAt": r["expires_at"], "state": st,
                    "note": r["note"] or "", "hwid": r["hwid"], "lastSeenAt": r["last_seen"],
                    "daysLeft": None if not r["expires_at"] else max(0, math.ceil((r["expires_at"] - now2) / DAY))}
            if q and q not in item["key"] and q not in (item["hwid"] or "").upper() and q not in item["note"].upper():
                continue
            if status != "all" and st != status:
                continue
            out.append(item)
        c, _ = counts()
        return (200, {"keys": out[:limit], "counts": c})

    if route == "/api/keys/export" and method == "GET":
        with db() as con:
            rows = [dict(r) for r in con.execute("SELECT * FROM keys ORDER BY created_at").fetchall()]
        return 200, {"exportedAt": int(time.time() * 1000), "count": len(rows), "keys": rows}

    if route == "/api/keys/import" and method == "POST":
        items = body.get("keys") if isinstance(body, dict) else None
        if not isinstance(items, list):
            return 400, {"error": "payload-invalid"}
        imported = skipped = 0
        with db() as con:
            for r in items:
                if not isinstance(r, dict) or not str(r.get("key", "")).startswith(KEY_PREFIX):
                    skipped += 1; continue
                if con.execute("SELECT 1 FROM keys WHERE UPPER(key)=?", (str(r["key"]).upper(),)).fetchone():
                    skipped += 1; continue
                con.execute("INSERT OR REPLACE INTO keys VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    r["key"], r.get("plan") or "custom", int(bool(r.get("trial"))), int(bool(r.get("lifetime"))),
                    int(bool(r.get("unlimited"))), r.get("days"), r.get("created_at") or r.get("createdAt") or int(time.time() * 1000),
                    r.get("created_by") or r.get("createdBy") or user["username"], r.get("expires_at") if "expires_at" in r else r.get("expiresAt"),
                    r.get("status") or "active", r.get("note") or "", r.get("hwid"),
                    r.get("first_used"), r.get("last_seen")))
                imported += 1
        return 200, {"imported": imported, "skipped": skipped}

    if route == "/api/keys" and method == "POST":
        count = min(max(int(body.get("count", 1) or 1), 1), 100)
        trial, lifetime = bool(body.get("trial")), bool(body.get("lifetime"))
        unlimited = bool(body.get("unlimited"))
        days = body.get("days")
        days = None if days in (None, "", 0) else int(days)
        if trial and not days:
            days = 1
        if not lifetime and (not days or days <= 0 or days > 3650):
            return (400, {"error": "duration-invalid"})
        created = []
        with db() as con:
            for _ in range(count):
                k = new_key()
                while con.execute("SELECT 1 FROM keys WHERE UPPER(key)=?", (k,)).fetchone():
                    k = new_key()
                plan = "lifetime" if lifetime else ("trial" if trial else f"{days}d")
                rec = (k, plan, int(trial), int(lifetime), int(unlimited), None if lifetime else days,
                       now, user["username"], None if lifetime else now + days * DAY, "active",
                       str(body.get("note", ""))[:120], str(body.get("bind")) if body.get("bind") else None, None, None)
                con.execute("INSERT INTO keys VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rec)
                created.append({"key": k, "plan": plan, "trial": trial, "lifetime": lifetime, "unlimited": unlimited,
                                "days": None if lifetime else days, "createdAt": now,
                                "expiresAt": None if lifetime else now + days * DAY, "status": "active",
                                "note": rec[10], "hwid": rec[11], "state": "active",
                                "daysLeft": None if lifetime else days})
        return (200, {"keys": created})

    if route.startswith("/api/keys/") and method == "POST":
        action = route.rsplit("/", 1)[1]
        key = str(body.get("key", "")).strip().upper()
        if action != "purge" and not key.startswith(KEY_PREFIX.upper() + "-"):
            return (400, {"error": "key-invalid"})
        with db() as con:
            row = con.execute("SELECT * FROM keys WHERE UPPER(key)=?", (key,)).fetchone()
            if not row and action != "purge":
                return (400, {"error": "key-not-found"})
            if action == "revoke":
                con.execute("UPDATE keys SET status='revoked' WHERE UPPER(key)=?", (key,))
            elif action == "restore":
                con.execute("UPDATE keys SET status='active' WHERE UPPER(key)=?", (key,))
            elif action == "reset-device":
                con.execute("UPDATE keys SET hwid=NULL WHERE UPPER(key)=?", (key,))
            elif action == "unlimited":
                con.execute("UPDATE keys SET unlimited=1 WHERE UPPER(key)=?", (key,))
            elif action == "limited":
                con.execute("UPDATE keys SET unlimited=0 WHERE UPPER(key)=?", (key,))
            elif action == "delete":
                con.execute("DELETE FROM keys WHERE UPPER(key)=?", (key,))
                return (200, {"deleted": key})
            elif action == "purge":
                scope = str(body.get("scope", "all"))
                if scope not in ("all", "expired", "revoked", "trial", "unused", "filtered"):
                    return (400, {"error": "scope-invalid"})
                if str(body.get("confirm", "")).upper() != "HAPUS":
                    return (400, {"error": "confirm-required"})
                rows = [dict(r) for r in con.execute("SELECT * FROM keys").fetchall()]
                term = str(body.get("q", "")).strip().upper()
                victims = []
                for r in rows:
                    st = key_state(r)
                    if scope == "all" or (scope == "expired" and st == "expired") or \
                       (scope == "revoked" and st == "revoked") or (scope == "trial" and r["trial"]) or \
                       (scope == "unused" and not r["last_seen"]) or \
                       (scope == "filtered" and (not term or term in r["key"] or term in (r["note"] or "").upper())):
                        victims.append(r["key"])
                con.executemany("DELETE FROM keys WHERE key=?", [(v,) for v in victims])
                return (200, {"deleted": len(victims), "scope": scope})
            else:
                return (400, {"error": "action-invalid"})
            row = con.execute("SELECT * FROM keys WHERE UPPER(key)=?", (key,)).fetchone()
        return (200, {"key": dict(row)})

    return (404, {"error": "not-found"})


# ---------------------------------------------------------------- transport

class Engine:
    def __init__(self):
        self.p = subprocess.Popen([ENGINE], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.cmd("uci"); self.read_until("uciok")
        self.cmd("setoption name MultiPV value %d" % MAX_CAND)
        self.cmd("setoption name UCI_ShowWDL value true")
        self.cmd("isready"); self.read_until("readyok")
    def cmd(self, c): self.p.stdin.write(c + "\n"); self.p.stdin.flush()
    def read_until(self, prefix):
        while True:
            ln = self.p.stdout.readline()
            if not ln or ln.startswith(prefix): return
    def analyse(self, fen, movetime=MOVETIME):
        self.cmd("position fen %s" % fen); self.cmd("go movetime %d" % movetime)
        rows = {}
        while True:
            ln = self.p.stdout.readline()
            if not ln or ln.startswith("bestmove"): break
            if not ln.startswith("info") or " pv " not in ln: continue
            try:
                t = ln.split()
                rank = int(t[t.index("multipv") + 1]) if "multipv" in t else 1
                pv = t[t.index("pv") + 1]
                cp, wdl = 0, None
                if "score" in t:
                    k = t.index("score")
                    if t[k + 1] == "cp": cp = int(t[k + 2])
                    elif t[k + 1] == "mate":
                        m = int(t[k + 2]); cp = 10000 * (1 if m > 0 else -1)
                if "wdl" in t:
                    k = t.index("wdl"); wdl = [int(t[k + 1]), int(t[k + 2]), int(t[k + 3])]
                rows[rank] = (pv, cp, wdl)
            except Exception:
                continue
        return [rows[r] for r in sorted(rows)][:MAX_CAND]

def sq(s): return (int(s[1]) - 1) * 8 + (ord(s[0]) - 97)

def shape(raw):
    items = [r for r in raw if len(r[0]) >= 4]
    if not items: return [], []
    ws = []
    for _, cp, wdl in items:
        ws.append((wdl[0] + wdl[1] / 2.0) / sum(wdl) if wdl and sum(wdl) else 1.0 / (1.0 + math.exp(-cp / 250.0)))
    mx = max(ws) or 1.0
    ws = [math.exp((w - mx) * 25.0) for w in ws]
    tot = sum(ws) or 1.0
    moves, cands = [], []
    for i, (pv, cp, wdl) in enumerate(items, start=1):
        w = ws[i - 1]; pct = round(100.0 * w / tot, 2)
        f, t = sq(pv[0:2]), sq(pv[2:4])
        moves.append({"from": f, "to": t, "rank": i, "pct": int(round(pct)), "uci": pv})
        cands.append({"from": f, "to": t, "rank": i, "pct": pct, "uci": pv, "logit": round(math.log(max(w, 1e-6)), 3)})
    return moves, cands

ENG = None

async def ws_handler(ws):
    peer = getattr(ws, "remote_address", None)
    print("[ws] klien", peer, flush=True)
    try:
        async for raw in ws:
            try: m = json.loads(raw)
            except Exception: continue
            t = m.get("type")
            if t == "AUTH":
                r = validate_key(m.get("key"), m.get("hwid"))
                print("[AUTH] key=%s hwid=%s db=%s" % (m.get("key"), m.get("hwid"), r), flush=True)
                if r.get("valid"):
                    exp = r.get("expiresAt")
                    expiry = "lifetime" if not exp else time.strftime("%Y-%m-%d", time.localtime(exp / 1000))
                    await ws.send(json.dumps({"type": "AUTH_OK", "plan": r.get("plan") or "lifetime",
                                              "expiry": expiry, "region": "sg"}))
                else:
                    await ws.send(json.dumps({"type": "AUTH_FAIL", "reason": str(r.get("reason"))}))
            elif t == "PING":
                await ws.send(json.dumps({"type": "PONG"}))
            elif t == "CAPS":
                print("[CAPS] %s" % {k: m.get(k) for k in ("stream_mode", "model", "sdk")}, flush=True)
            elif t == "POSITION":
                want = int(m.get("moves", 0) or 0)
                fen = (m.get("fen") or "").strip()
                if want <= 0 or " " not in fen: continue
                t0 = time.time()
                try:
                    raw_rows = await asyncio.get_running_loop().run_in_executor(None, ENG.analyse, fen)
                except Exception as e:
                    print("[!] engine:", e, flush=True); continue
                ms = int((time.time() - t0) * 1000)
                moves, cands = shape(raw_rows)
                if not moves: continue
                out = {"type": "ARROWS", "gen": m.get("gen", 0), "moves": moves[:want], "compute_ms": ms}
                if m.get("engine") in ("atlas", "marvin") and cands: out["candidates"] = cands
                await ws.send(json.dumps(out))
                print("[ARROWS] gen=%s eng=%s want=%d best=%s %dms" % (m.get("gen"), m.get("engine"), want, moves[0]["uci"], ms), flush=True)
    except Exception as e:
        print("[-] putus:", type(e).__name__, e, flush=True)


from starlette.applications import Starlette
from starlette.responses import JSONResponse, FileResponse, Response as SResponse
from starlette.routing import Route, Mount, WebSocketRoute
from starlette.staticfiles import StaticFiles

ENG = None
ENG_LOCK = asyncio.Lock()

def get_engine():
    global ENG
    if ENG is None:
        ENG = Engine()
    return ENG

async def ping(request):
    return JSONResponse({"pong": True, "t": int(time.time() * 1000)})

async def api_http(request):
    route = "/api/" + request.path_params.get("rest", "").strip("/")
    body = None
    if request.method in ("POST", "PUT", "DELETE"):
        try:
            body = await request.json()
        except Exception:
            body = None
    query = {k: [v] for k, v in request.query_params.multi_items()}
    headers = {k.lower(): v for k, v in request.headers.items()}
    status, out = api(route, request.method, body, query, headers)
    return JSONResponse(out, status_code=status)

async def not_found(request):
    return SResponse("not found", status_code=404)

async def ws_endpoint(ws):
    await ws.accept()
    peer = ws.client
    print("[ws] klien", peer, flush=True)
    try:
        while True:
            raw = await ws.receive_text()
            try:
                m = json.loads(raw)
            except Exception:
                continue
            t = m.get("type")
            if t == "AUTH":
                r = validate_key(m.get("key"), m.get("hwid"))
                print("[AUTH] key=%s hwid=%s db=%s" % (m.get("key"), m.get("hwid"), r), flush=True)
                if r.get("valid"):
                    exp = r.get("expiresAt")
                    expiry = "lifetime" if not exp else time.strftime("%Y-%m-%d", time.localtime(exp / 1000))
                    await ws.send_text(json.dumps({"type": "AUTH_OK", "plan": r.get("plan") or "lifetime",
                                                   "expiry": expiry, "region": "sg"}))
                else:
                    await ws.send_text(json.dumps({"type": "AUTH_FAIL", "reason": str(r.get("reason"))}))
            elif t == "PING":
                await ws.send_text(json.dumps({"type": "PONG"}))
            elif t == "CAPS":
                print("[CAPS] %s" % {k: m.get(k) for k in ("stream_mode", "model", "sdk")}, flush=True)
            elif t == "POSITION":
                want = int(m.get("moves", 0) or 0)
                fen = (m.get("fen") or "").strip()
                if want <= 0 or " " not in fen:
                    continue
                t0 = time.time()
                try:
                    async with ENG_LOCK:
                        raw_rows = await asyncio.get_running_loop().run_in_executor(None, get_engine().analyse, fen)
                except Exception as e:
                    print("[!] engine:", e, flush=True); continue
                ms = int((time.time() - t0) * 1000)
                moves, cands = shape(raw_rows)
                if not moves:
                    continue
                out = {"type": "ARROWS", "gen": m.get("gen", 0), "moves": moves[:want], "compute_ms": ms}
                if m.get("engine") in ("atlas", "marvin") and cands:
                    out["candidates"] = cands
                await ws.send_text(json.dumps(out))
                print("[ARROWS] gen=%s eng=%s want=%d best=%s %dms" % (m.get("gen"), m.get("engine"), want, moves[0]["uci"], ms), flush=True)
    except Exception as e:
        print("[-] putus:", type(e).__name__, e, flush=True)

routes = [
    Route("/ping", ping),
    Route("/api/{rest:path}", api_http, methods=["GET", "POST", "DELETE"]),
    WebSocketRoute("/", ws_endpoint),
    WebSocketRoute("/{path:path}", ws_endpoint),
    Mount("/", app=StaticFiles(directory=PUBLIC, html=True)),
]
app = Starlette(routes=routes)

if __name__ == "__main__":
    import uvicorn
    init_db()
    kw = {}
    use_tls = os.environ.get("USE_TLS", "0") == "1"
    if use_tls and os.path.exists(CERT) and os.path.exists(KEY):
        kw = {"ssl_certfile": CERT, "ssl_keyfile": KEY}
    print("NordikRE TITAN server tunggal di %s:%d (ws+http%s)" % (HOST, PORT, ", tls" if kw else ", tanpa tls"), flush=True)
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning", **kw)
