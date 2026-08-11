#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 19_rr_tracker.py · v0.3 · 11-ago-2026
# ============================================================================
# RR-01 · FASE 0 (FEASIBILITY) — TRACKER SHADOW de senales "RR" (Circle de X),
# reenviadas MANUALMENTE por Franklin a un bot de Telegram DEDICADO.
#
# QUE HACE: recibe el post reenviado (texto y/o foto) -> parse best-effort
# (simbolo, direccion, mercado, entry, SL, TPs) -> guarda en SQLite + foto a
# disco -> responde resumen con comandos de correccion (/set) y confirmacion
# (/ok). El dato "bueno" es el CONFIRMADO por humano; el parse automatico solo
# ahorra tipeo, y su tasa de correccion ES una metrica de la fase.
#
# QUE NO HACE (por diseno; M3 intacto): NO se conecta a ningun exchange, NO
# tiene claves de trading, NO calcula tamanos de posicion, NO ejecuta ni
# recomienda nada. No importa ccxt/binance. Un bug aqui no puede tocar capital.
#
# GATE F0 (pre-declarado; lo sella Franklin): ventana = 21 dias desde la
# senal #1 registrada. PASA si >= 9 senales COMPLETAS (sym + direccion + E +
# SL + >=1 TP, tras confirmacion humana). PASA -> se redacta ficha RR-01
# Fase 1 (medicion de E[R], pre-registro propio, activable solo con slot
# post-lectura FUT). NO PASA -> RR-01 se archiva con memo (patron PM-ARB:
# cadencia insuficiente = inviable, mejor saberlo en 3 semanas que en 3 meses).
#
# INSTALACION (cuando Franklin decida; NO desplaza guardian v3 ni P-14):
#   1) BotFather: bot NUEVO (no reusar el del guardian) -> RR_BOT_TOKEN.
#   2) /opt/bratt-analysis/rr.env :
#        RR_BOT_TOKEN=123456:AA...
#        RR_CHAT_ID=999999999        (obtenerlo con --whoami tras escribirle)
#   3) systemd /etc/systemd/system/rr-tracker.service :
#        [Unit]
#        Description=RR-01 F0 tracker (shadow, solo registro)
#        After=network-online.target
#        [Service]
#        EnvironmentFile=/opt/bratt-analysis/rr.env
#        ExecStart=/opt/bratt-research/venv/bin/python3 /opt/bratt-analysis/19_rr_tracker.py
#        Restart=on-failure
#        RestartSec=10
#        [Install]
#        WantedBy=multi-user.target
#   Smoke offline: --selftest (parser) · Online: --whoami (imprime chat_id 60s)
# v0.2 (contra-auditoria externa 07-ago, 3 obs no bloqueantes incorporadas):
#   (1) completa() exige len(tps)>=1 explicito; (2) /ok responde ademas el
#   estado corto del gate; (3) /resumen reporta latencia media de reenvio
#   (ts_rx - ts_fwd) como metrica secundaria de F0.
# v0.3 (Adenda 1 BACKFILL, ratificada 11-ago): senal con ts_fwd presente y
#   ts_rx - ts_fwd > 48h = BACKFILL -> solo DOC (D1-D4), NO cuenta para el
#   gate F0 ni inicia su ventana; sin ts_fwd = EN VIVO. Gate, ritmo y
#   latencia se calculan SOLO sobre EN VIVO. Backfill se reenvia como
#   forward nativo de Telegram (conserva la fecha original del canal).
# ============================================================================

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone

DB      = os.getenv("RR_DB", "/opt/bratt-analysis/out/rr_signals.db")
PHOTOS  = os.getenv("RR_PHOTOS", "/opt/bratt-analysis/out/rr_photos")
STATE   = os.getenv("RR_STATE", "/opt/bratt-analysis/out/rr_state.json")
F0_DIAS = 21          # ventana feasibility desde senal #1 (pre-declarado)
F0_MIN  = 9           # minimo de senales COMPLETAS para PASAR F0
TOKEN   = os.getenv("RR_BOT_TOKEN", "")
CHATID  = os.getenv("RR_CHAT_ID", "")

# ---------------------------------------------------------------- parse ----
RE_SYM1 = re.compile(r"\$([A-Za-z0-9]{2,10})\b")
RE_SYM2 = re.compile(r"\b([A-Z]{2,10})\s*/?\s*USDT\b")
RE_SPOT = re.compile(r"\bspot\b", re.I)
RE_SHRT = re.compile(r"\bshort(ing|s)?\b|\bsell\s*setup\b", re.I)
RE_LONG = re.compile(r"\blong(\s+position)?\b|\bbuy(ing)?\b|\bbullish\b|\bcompra\b", re.I)
RE_ENT  = re.compile(r"\b(entry|entrada|buy\s*zone|open|entro?)\b\s*[:=@]?\s*\$?([0-9]+(?:[.,][0-9]+)?)", re.I)
RE_SL   = re.compile(r"\b(sl|stop\s*-?\s*loss|stop|invalidat\w+|invalidaci\w+)\b\s*[:=@]?\s*\$?([0-9]+(?:[.,][0-9]+)?)", re.I)
RE_TP   = re.compile(r"\b(tp\s*\d?|target(?:s)?\s*\d?|take\s*profit\s*\d?|objetivo\s*\d?)\b\s*[:=@]?\s*\$?([0-9]+(?:[.,][0-9]+)?)", re.I)


def num(s):
    s = s.strip()
    if s.count(",") == 1 and "." not in s:
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def parse_signal(text):
    t = text or ""
    sym = None
    m = RE_SYM1.search(t) or RE_SYM2.search(t)
    if m:
        sym = m.group(1).upper()
        if not sym.endswith("USDT"):
            sym += "USDT"
    market, dirn = None, None
    if RE_SPOT.search(t):
        market, dirn = "SPOT", "LONG"
    if RE_SHRT.search(t):
        market, dirn = "FUT", "SHORT"
    elif dirn is None and RE_LONG.search(t):
        market, dirn = "FUT", "LONG"
    ent = RE_ENT.search(t)
    slm = RE_SL.search(t)
    tps = [num(v) for _, v in RE_TP.findall(t)]
    tps = [v for v in tps if v is not None]
    return dict(sym=sym, direction=dirn, market=market,
                entry=num(ent.group(2)) if ent else None,
                sl=num(slm.group(2)) if slm else None,
                tps=tps)


BACKFILL_H = 48   # horas (Adenda 1, pre-declarado)


def es_backfill(r):
    return bool(r["ts_fwd"] and (r["ts_rx"] - r["ts_fwd"]) > BACKFILL_H * 3600)


def completa(r):
    tps = json.loads(r["tps"] or "[]")
    return bool(r["sym"] and r["direction"] in ("LONG", "SHORT")
                and r["entry"] and r["sl"] and len(tps) >= 1)


# ------------------------------------------------------------------- db ----
SCHEMA = """
CREATE TABLE IF NOT EXISTS rr_signals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_rx INTEGER NOT NULL, ts_fwd INTEGER,
  sym TEXT, direction TEXT, market TEXT,
  entry REAL, sl REAL, tps TEXT DEFAULT '[]',
  raw_text TEXT, photo TEXT, media_group TEXT,
  parse_status TEXT DEFAULT 'AUTO',
  confirmed INTEGER DEFAULT 0,
  status TEXT DEFAULT 'OPEN',
  dup_hash TEXT);
CREATE TABLE IF NOT EXISTS rr_edits(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sig_id INTEGER, ts INTEGER, campo TEXT, antes TEXT, despues TEXT);
"""


def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


# ------------------------------------------------------------- telegram ----
def tg(method, **params):
    import requests
    r = requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}",
                      json=params, timeout=60)
    if r.status_code == 401:
        sys.exit("ERROR: token invalido (401) — fallo ruidoso")
    if r.status_code == 409:
        sys.exit("ERROR: otro proceso hace polling con este token (409)")
    return r.json() if r.status_code == 200 else None


def enviar(txt):
    return tg("sendMessage", chat_id=CHATID, text=txt) is not None


def bajar_foto(file_id, dest):
    import requests
    j = tg("getFile", file_id=file_id)
    if not j or not j.get("ok"):
        return None
    path = j["result"]["file_path"]
    r = requests.get(f"https://api.telegram.org/file/bot{TOKEN}/{path}", timeout=120)
    if r.status_code != 200:
        return None
    open(dest, "wb").write(r.content)
    return dest


# ------------------------------------------------------------- formato -----
def g(v):
    return f"{v:g}" if v is not None else "—"


def ficha(row):
    tps = json.loads(row["tps"] or "[]")
    falt = []
    if not row["sym"]: falt.append("sym")
    if row["direction"] not in ("LONG", "SHORT"): falt.append("dir")
    if not row["entry"]: falt.append("entry")
    if not row["sl"]: falt.append("sl")
    if not tps: falt.append("tp")
    est = "COMPLETA ✅" if not falt else "faltan: " + ",".join(falt)
    bftag = "[BACKFILL · solo DOC]\n" if es_backfill(row) else ""
    return (bftag + f"#{row['id']} · {row['sym'] or '?'} · {row['direction'] or '?'}"
            f" ({row['market'] or '?'})\n"
            f"E {g(row['entry'])} · SL {g(row['sl'])} · "
            f"TP {','.join(g(t) for t in tps) if tps else '—'}\n{est}\n"
            f"/set {row['id']} entry=.. sl=.. tp=..,..  ·  /ok {row['id']}")


# ------------------------------------------------------------- comandos ----
def gate_corto(con):
    q = con.execute("SELECT * FROM rr_signals WHERE status='OPEN'").fetchall()
    vivo = [r for r in q if not es_backfill(r)]
    if not vivo:
        return "gate F0: aun no iniciado (solo backfill)" if q else ""
    dias = (time.time() - min(r["ts_rx"] for r in vivo)) / 86400
    comp = sum(1 for r in vivo if completa(r))
    return f"gate F0: dia {dias:.1f}/{F0_DIAS} · completas {comp}/{F0_MIN}"


def cmd_resumen(con):
    q = con.execute("SELECT * FROM rr_signals WHERE status='OPEN'").fetchall()
    if not q:
        return "Sin senales registradas todavia. La ventana F0 arranca con la #1 EN VIVO."
    vivo = [r for r in q if not es_backfill(r)]
    bf = len(q) - len(vivo)
    if not vivo:
        return (f"backfill: {bf} registradas (solo DOC, no cuentan al gate).\n"
                "Gate F0 aun no iniciado: arranca con la primera senal EN VIVO.")
    first = min(r["ts_rx"] for r in vivo)
    dias = (time.time() - first) / 86400
    comp = sum(1 for r in vivo if completa(r))
    edit = sum(1 for r in vivo if r["parse_status"] == "EDITED")
    tasa = comp / max(dias, 0.1) * 7
    lat = [r["ts_rx"] - r["ts_fwd"] for r in vivo if r["ts_fwd"]]
    out = (f"RR-01 F0 · dia {dias:.1f}/{F0_DIAS} (solo EN VIVO)\n"
           f"vivo: {len(vivo)} · completas: {comp}/{F0_MIN} · "
           f"corregidas: {edit}/{len(vivo)} · backfill DOC: {bf}\n"
           f"ritmo: {tasa:.1f} completas/sem")
    if lat:
        out += f"\nlatencia reenvio media: {sum(lat) / len(lat) / 60:.0f} min"
    if dias >= F0_DIAS:
        out += ("\nVENTANA CERRADA → " +
                ("GATE F0: PASA (redactar ficha Fase 1)" if comp >= F0_MIN
                 else "GATE F0: NO PASA (archivar RR-01 con memo)") +
                " — informativo; sella Franklin.")
    else:
        out += f"\nfaltan {F0_DIAS - dias:.1f} dias de ventana"
    return out

def cmd_set(con, args):
    try:
        sid = int(args[0])
    except (IndexError, ValueError):
        return "Uso: /set <id> sym=.. dir=LONG|SHORT mkt=SPOT|FUT entry=.. sl=.. tp=..,.."
    row = con.execute("SELECT * FROM rr_signals WHERE id=?", (sid,)).fetchone()
    if not row:
        return f"#{sid} no existe"
    cambios = 0
    for tok in args[1:]:
        if "=" not in tok:
            continue
        k, v = tok.split("=", 1)
        k = k.lower().strip()
        campo, nuevo = None, None
        if k in ("sym", "s"):
            campo, nuevo = "sym", v.upper() + ("" if v.upper().endswith("USDT") else "USDT")
        elif k in ("dir", "d"):
            campo, nuevo = "direction", v.upper()
        elif k in ("mkt", "m"):
            campo, nuevo = "market", v.upper()
        elif k in ("entry", "e"):
            campo, nuevo = "entry", num(v)
        elif k == "sl":
            campo, nuevo = "sl", num(v)
        elif k in ("tp", "tps"):
            vals = [num(x) for x in v.split(",")]
            campo, nuevo = "tps", json.dumps([x for x in vals if x is not None])
        if campo is None or nuevo in (None, "", "USDT"):
            continue
        con.execute("INSERT INTO rr_edits(sig_id,ts,campo,antes,despues) VALUES(?,?,?,?,?)",
                    (sid, int(time.time()), campo, str(row[campo]), str(nuevo)))
        con.execute(f"UPDATE rr_signals SET {campo}=?, parse_status='EDITED' WHERE id=?",
                    (nuevo, sid))
        cambios += 1
    con.commit()
    row = con.execute("SELECT * FROM rr_signals WHERE id=?", (sid,)).fetchone()
    return (f"{cambios} campo(s) actualizados\n" + ficha(row)) if cambios else \
        "Nada que actualizar\n" + ficha(row)


def cmd_simple(con, sid, campo, valor, msg):
    row = con.execute("SELECT id FROM rr_signals WHERE id=?", (sid,)).fetchone()
    if not row:
        return f"#{sid} no existe"
    con.execute(f"UPDATE rr_signals SET {campo}=? WHERE id=?", (valor, sid))
    con.commit()
    return msg.format(sid)


AYUDA = ("RR-01 F0 tracker (shadow, $0):\n"
         "Reenvia el post de la senal (texto y/o foto).\n"
         "/set <id> k=v.. corregir niveles\n/ok <id> confirmar\n"
         "/void <id> anular\n/ultimo ver ultima\n/resumen estado del gate F0")


# --------------------------------------------------------------- intake ----
MG = {}   # media_group_id -> sig_id (memoria de proceso)


def intake(con, msg):
    text = msg.get("text") or msg.get("caption") or ""
    ts_fwd = msg.get("forward_date")
    mg = msg.get("media_group_id")
    photo = msg.get("photo")
    fuid = photo[-1]["file_unique_id"] if photo else ""

    # foto adicional de un album ya registrado
    if mg and mg in MG and photo:
        sid = MG[mg]
        dest = os.path.join(PHOTOS, f"{sid}_{fuid[:6]}.jpg")
        bajar_foto(photo[-1]["file_id"], dest)
        if text:
            con.execute("UPDATE rr_signals SET raw_text=raw_text||' '||? WHERE id=?",
                        (text, sid))
            con.commit()
        return None   # sin respuesta extra por cada foto del album

    p = parse_signal(text)
    dh = hashlib.sha1((text.strip().lower() + fuid).encode()).hexdigest()[:16]
    dup = con.execute(
        "SELECT id FROM rr_signals WHERE dup_hash=? AND ts_rx>?",
        (dh, int(time.time()) - 72 * 3600)).fetchone()

    cur = con.execute(
        "INSERT INTO rr_signals(ts_rx,ts_fwd,sym,direction,market,entry,sl,tps,"
        "raw_text,media_group,dup_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (int(time.time()), ts_fwd, p["sym"], p["direction"], p["market"],
         p["entry"], p["sl"], json.dumps(p["tps"]), text, mg, dh))
    sid = cur.lastrowid
    if photo:
        dest = os.path.join(PHOTOS, f"{sid}.jpg")
        if bajar_foto(photo[-1]["file_id"], dest):
            con.execute("UPDATE rr_signals SET photo=? WHERE id=?", (dest, sid))
    con.commit()
    if mg:
        MG[mg] = sid
    row = con.execute("SELECT * FROM rr_signals WHERE id=?", (sid,)).fetchone()
    aviso = f"⚠️ posible duplicado de #{dup['id']}\n" if dup else ""
    nota = "" if text else "(sin texto: completa con /set)\n"
    return aviso + nota + ficha(row)


def handle(con, msg):
    text = (msg.get("text") or "").strip()
    if text.startswith("/"):
        parts = text.split()
        c = parts[0].lower().split("@")[0]
        if c in ("/start", "/ayuda", "/help"):
            return AYUDA
        if c in ("/resumen", "/gate"):
            return cmd_resumen(con)
        if c == "/set":
            return cmd_set(con, parts[1:])
        if c == "/ok" and len(parts) > 1 and parts[1].isdigit():
            r = cmd_simple(con, int(parts[1]), "confirmed", 1, "#{} confirmada ✅")
            gc = gate_corto(con)
            return r + ("\n" + gc if "confirmada" in r and gc else "")
        if c == "/void" and len(parts) > 1 and parts[1].isdigit():
            return cmd_simple(con, int(parts[1]), "status", "VOID", "#{} anulada")
        if c == "/ultimo":
            r = con.execute("SELECT * FROM rr_signals WHERE status='OPEN' "
                            "ORDER BY id DESC LIMIT 1").fetchone()
            return ficha(r) if r else "vacio"
        return "Comando no reconocido. /ayuda"
    return intake(con, msg)


# ----------------------------------------------------------------- loop ----
def main_loop():
    if not TOKEN or not CHATID:
        sys.exit("ERROR: falta RR_BOT_TOKEN / RR_CHAT_ID en el entorno — fallo ruidoso")
    os.makedirs(PHOTOS, exist_ok=True)
    con = db()
    st = {}
    if os.path.exists(STATE):
        try:
            st = json.load(open(STATE))
        except Exception:
            st = {}
    offset = st.get("offset", 0)
    print(f"rr_tracker v0.3 · escuchando (gate F0: {F0_MIN} completas / {F0_DIAS} dias)")
    fallos = 0
    while True:
        try:
            j = tg("getUpdates", offset=offset, timeout=50,
                   allowed_updates=["message"])
            fallos = 0
        except SystemExit:
            raise
        except Exception as e:
            fallos += 1
            print(f"ERROR: red getUpdates ({e}) · reintento {fallos}")
            if fallos >= 20:
                sys.exit("ERROR: 20 fallos de red consecutivos — fallo ruidoso")
            time.sleep(10)
            continue
        if not j or not j.get("ok"):
            time.sleep(5)
            continue
        for u in j["result"]:
            offset = u["update_id"] + 1
            m = u.get("message")
            if not m or str(m.get("chat", {}).get("id")) != str(CHATID):
                continue
            try:
                resp = handle(con, m)
            except Exception as e:
                resp = f"ERROR procesando: {e}"
                print(f"ERROR handle: {e}")
            if resp:
                enviar(resp)
        json.dump({"offset": offset, "ts": int(time.time())}, open(STATE, "w"))


def whoami():
    if not TOKEN:
        sys.exit("ERROR: falta RR_BOT_TOKEN")
    print("Escribile algo al bot; 60s escuchando…")
    fin, off = time.time() + 60, 0
    while time.time() < fin:
        j = tg("getUpdates", offset=off, timeout=10)
        for u in (j or {}).get("result", []):
            off = u["update_id"] + 1
            c = u.get("message", {}).get("chat", {})
            print(f"chat_id={c.get('id')} · {c.get('first_name','')} {c.get('username','')}")


# ------------------------------------------------------------- selftest ----
MUESTRAS = [
    ("🚀 Long position $ATOM — entry 4.30, stop loss 4.05, TP1 4.80 TP2 5.20",
     dict(sym="ATOMUSDT", direction="LONG", market="FUT", entry=4.30, sl=4.05, ntp=2)),
    ("SPOT TRADE $ZIG buy zone 0.085 · invalidation 0.079 · target 0.101",
     dict(sym="ZIGUSDT", direction="LONG", market="SPOT", entry=0.085, sl=0.079, ntp=1)),
    ("Shorting this one $ZEC 👀",
     dict(sym="ZECUSDT", direction="SHORT", market="FUT", entry=None, sl=None, ntp=0)),
    ("$TIA looking bullish. Targets: 6.1 / 6.8. SL 4.85",
     dict(sym="TIAUSDT", direction="LONG", market="FUT", entry=None, sl=4.85, ntp=1)),
]


def selftest():
    ok = True
    for texto, esp in MUESTRAS:
        p = parse_signal(texto)
        checks = [p["sym"] == esp["sym"], p["direction"] == esp["direction"],
                  p["market"] == esp["market"], p["entry"] == esp["entry"],
                  p["sl"] == esp["sl"], len(p["tps"]) == esp["ntp"]]
        est = "OK " if all(checks) else "FAIL"
        ok &= all(checks)
        print(f"[{est}] {p['sym']} {p['direction']}/{p['market']} "
              f"E={g(p['entry'])} SL={g(p['sl'])} TP={p['tps']}  <- {texto[:48]}…")
    for nom, r, e in (("backfill sin fwd", {"ts_fwd": None, "ts_rx": 1000}, False),
                      ("backfill 1h", {"ts_fwd": 1000, "ts_rx": 1000 + 3600}, False),
                      ("backfill 72h", {"ts_fwd": 1000, "ts_rx": 1000 + 72 * 3600}, True)):
        got = es_backfill(r)
        est = "OK " if got == e else "FAIL"
        ok &= (got == e)
        print(f"[{est}] {nom}: {got} (esp {e})")
    print("SELFTEST", "OK — parse best-effort segun lo esperado (incluida la "
          "limitacion declarada: '6.8' tras '/' NO se captura sola -> /set)"
          if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--whoami" in sys.argv:
        whoami()
    else:
        main_loop()
