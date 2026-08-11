#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 19_rr_tracker.py · v0.2.1 · 10-ago-2026
# RR-01-F0: REGISTRO de senales de la fuente externa "RR" (ficha RATIFICADA
# 07-ago, pre-registro v1.1). Reconstruccion fiel al contrato de la ficha y
# del 19b_rr_enrich (v0.2 original bc6a071f... no disponible en biblioteca;
# esta v0.2.1 se sella con custodia propia y nota en bitacora).
# QUE HACE: bot Telegram dedicado (long-polling). Franklin reenvia la senal
# de RR -> el tracker guarda el crudo + parsea sym/LONG-SHORT/entry/SL/TPs ->
# responde el parse -> Franklin confirma con /ok (status OPEN = COMPLETA para
# el gate F0) o corrige con /set campo valor. La ventana F0 (21 dias, >=9
# completas) arranca con la senal #1 REGISTRADA.
# QUE NO HACE: cero exchange, cero ordenes, cero claves de trading. M3 intacto.
# Storage: sqlite /opt/bratt-analysis/out/rr_signals.db tabla rr_signals
# (columnas que 19b consume: id, sym, direction, entry, sl, tps JSON,
#  ts_rx, ts_fwd, status). Solo atiende al chat autorizado.
# Env (/root/bratt_bot/.env): RR_BOT_TOKEN=... (bot NUEVO de @BotFather)
#                             TELEGRAM_CHAT_ID=... (el chat de Franklin, ya existe)
# Uso: systemd service (Type=simple, Restart=always) o manual para probar.

import json
import os
import re
import sqlite3
import time

import requests

DB = os.getenv("RR_DB", "/opt/bratt-analysis/out/rr_signals.db")
ENV_BOT = "/root/bratt_bot/.env"

SCHEMA = """
CREATE TABLE IF NOT EXISTS rr_signals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_rx INTEGER NOT NULL,
  ts_fwd INTEGER,
  fuente TEXT DEFAULT 'RR',
  raw TEXT,
  sym TEXT,
  direction TEXT,
  entry REAL,
  sl REAL,
  tps TEXT DEFAULT '[]',
  status TEXT DEFAULT 'DRAFT',
  confirmed_ts INTEGER
);
"""


def load_env(path):
    env = {}
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


ENV = load_env(ENV_BOT)
TOKEN = ENV.get("RR_BOT_TOKEN")
CHAT = ENV.get("RR_CHAT_ID") or ENV.get("TELEGRAM_CHAT_ID") or ENV.get("CHAT_ID")
API = f"https://api.telegram.org/bot{TOKEN}"


def send(txt):
    try:
        requests.post(f"{API}/sendMessage", json={"chat_id": CHAT, "text": txt},
                      timeout=10)
    except Exception as e:
        print(f"ERROR send: {e}")


# ---------------- parser (mejor esfuerzo; el humano confirma) ----------------
NUM = r"[0-9]+(?:[.,][0-9]+)?"


def fnum(s):
    return float(s.replace(",", ".").replace("$", ""))


def parse_senal(texto):
    t = " " + texto.upper().replace("\n", " ") + " "
    out = dict(sym=None, direction=None, entry=None, sl=None, tps=[])
    m = re.search(r"\b([A-Z0-9]{2,15})[/\s]?USDT\b", t)
    if m:
        out["sym"] = m.group(1).replace("/", "") + "USDT"
    else:
        m2 = re.search(r"\$([A-Z0-9]{2,10})\b", t)
        if m2:
            out["sym"] = m2.group(1) + "USDT"
    if re.search(r"\b(LONG|BUY|COMPRA)\b", t):
        out["direction"] = "LONG"
    elif re.search(r"\b(SHORT|SELL|VENTA)\b", t):
        out["direction"] = "SHORT"
    m = re.search(rf"\b(?:ENTRY|ENTRADA|E)\s*[:=@]?\s*\$?({NUM})", t)
    if not m:
        m = re.search(rf"@\s*\$?({NUM})", t)   # formato "@ 0.165"
    if m:
        out["entry"] = fnum(m.group(1))
    m = re.search(rf"\b(?:SL|STOP\s?LOSS?|STOP)\s*[:=@]?\s*\$?({NUM})", t)
    if m:
        out["sl"] = fnum(m.group(1))
    seg = re.findall(rf"\b(?:TP\d?|TARGETS?|OBJETIVOS?)\s*[:=@]?\s*((?:\$?{NUM}"
                     rf"(?:\s*[/,-]\s*)?)+)", t)
    tps = []
    for s in seg:
        tps += [fnum(x) for x in re.findall(NUM, s)]
    out["tps"] = (sorted(set(tps), reverse=(out["direction"] == "SHORT"))[:3]
                  if tps else [])
    return out


def resumen(row):
    tps = json.loads(row["tps"] or "[]")
    falta = [c for c, v in (("sym", row["sym"]), ("dir", row["direction"]),
                            ("entry", row["entry"]), ("sl", row["sl"]))
             if not v] + ([] if tps else ["tp"])
    est = "COMPLETA - /ok para confirmar" if not falta else f"FALTA: {','.join(falta)} - usa /set"
    return (f"#{row['id']} [{row['status']}] {row['sym'] or '?'} "
            f"{row['direction'] or '?'} entry={row['entry']} sl={row['sl']} "
            f"tps={tps}\n{est}")


# ---------------- comandos ----------------
def cmd_set(con, args):
    cur = con.execute("SELECT * FROM rr_signals WHERE status='DRAFT' "
                      "ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    if not row:
        return "No hay borrador activo."
    try:
        campo, valor = args[0].lower(), " ".join(args[1:])
    except Exception:
        return "Uso: /set campo valor (sym|dir|entry|sl|tp)"
    if campo == "sym":
        con.execute("UPDATE rr_signals SET sym=? WHERE id=?",
                    (valor.upper().replace("/", ""), row["id"]))
    elif campo in ("dir", "direction"):
        v = "LONG" if valor.upper().startswith(("L", "B", "C")) else "SHORT"
        con.execute("UPDATE rr_signals SET direction=? WHERE id=?", (v, row["id"]))
    elif campo == "entry":
        con.execute("UPDATE rr_signals SET entry=? WHERE id=?", (fnum(valor), row["id"]))
    elif campo == "sl":
        con.execute("UPDATE rr_signals SET sl=? WHERE id=?", (fnum(valor), row["id"]))
    elif campo in ("tp", "tps"):
        tps = sorted({fnum(x) for x in re.findall(NUM, valor)})[:3]
        con.execute("UPDATE rr_signals SET tps=? WHERE id=?",
                    (json.dumps(tps), row["id"]))
    else:
        return "Campo invalido (sym|dir|entry|sl|tp)"
    con.commit()
    row = con.execute("SELECT * FROM rr_signals WHERE id=?", (row["id"],)).fetchone()
    return resumen(row)


def cmd_ok(con):
    row = con.execute("SELECT * FROM rr_signals WHERE status='DRAFT' "
                      "ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return "No hay borrador que confirmar."
    tps = json.loads(row["tps"] or "[]")
    if not all([row["sym"], row["direction"], row["entry"], row["sl"]]) or not tps:
        return "Incompleta - completa con /set antes de /ok.\n" + resumen(row)
    con.execute("UPDATE rr_signals SET status='OPEN', confirmed_ts=? WHERE id=?",
                (int(time.time()), row["id"]))
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM rr_signals WHERE status='OPEN'").fetchone()[0]
    return f"CONFIRMADA #{row['id']} -> OPEN. Completas del gate F0: {n}/9"


def cmd_list(con):
    rows = con.execute("SELECT * FROM rr_signals ORDER BY id DESC LIMIT 10").fetchall()
    if not rows:
        return "Sin senales registradas."
    n = con.execute("SELECT COUNT(*) FROM rr_signals WHERE status='OPEN'").fetchone()[0]
    primera = con.execute("SELECT MIN(ts_rx) FROM rr_signals WHERE status='OPEN'").fetchone()[0]
    dias = f" - dia {int((time.time()-primera)/86400)+1}/21" if primera else ""
    return f"Gate F0: {n}/9 completas{dias}\n" + "\n".join(
        f"#{r['id']} [{r['status']}] {r['sym'] or '?'} {r['direction'] or '?'}"
        for r in rows)


def cmd_del(con):
    row = con.execute("SELECT id FROM rr_signals WHERE status='DRAFT' "
                      "ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return "No hay borrador que descartar."
    con.execute("UPDATE rr_signals SET status='DESCARTADA' WHERE id=?", (row["id"],))
    con.commit()
    return f"Descartada #{row['id']}."


def main():
    if not TOKEN or not CHAT:
        print("ERROR: falta RR_BOT_TOKEN o TELEGRAM_CHAT_ID en .env")
        raise SystemExit(1)
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    print(f"RR tracker v0.2.1 activo · DB {DB} · chat {CHAT}")
    offset = 0
    while True:
        try:
            r = requests.get(f"{API}/getUpdates",
                             params={"offset": offset, "timeout": 50}, timeout=60)
            for u in r.json().get("result", []):
                offset = u["update_id"] + 1
                msg = u.get("message") or u.get("channel_post") or {}
                if str(msg.get("chat", {}).get("id")) != str(CHAT):
                    continue
                texto = msg.get("text") or msg.get("caption") or ""
                if not texto:
                    continue
                if texto.startswith("/ok"):
                    send(cmd_ok(con))
                elif texto.startswith("/set"):
                    send(cmd_set(con, texto.split()[1:]))
                elif texto.startswith("/list"):
                    send(cmd_list(con))
                elif texto.startswith("/del"):
                    send(cmd_del(con))
                elif texto.startswith("/"):
                    send("Comandos: /ok /set campo valor /list /del")
                else:
                    p = parse_senal(texto)
                    ts_fwd = msg.get("forward_date")
                    con.execute(
                        "INSERT INTO rr_signals(ts_rx, ts_fwd, raw, sym, direction,"
                        " entry, sl, tps, status) VALUES(?,?,?,?,?,?,?,?,'DRAFT')",
                        (int(time.time()), ts_fwd, texto[:2000], p["sym"],
                         p["direction"], p["entry"], p["sl"], json.dumps(p["tps"])))
                    con.commit()
                    row = con.execute("SELECT * FROM rr_signals ORDER BY id DESC "
                                      "LIMIT 1").fetchone()
                    send("Registrada como borrador:\n" + resumen(row))
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(f"loop: {e}")
            time.sleep(5)


if __name__ == "__main__":
    main()
