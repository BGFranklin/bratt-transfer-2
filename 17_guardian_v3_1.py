#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 17_guardian.py · v3.1 · 07-ago-2026
# GUARDIAN DE RIESGO de la cuenta manual. NO OPERA NADA. Solo-lectura + alertas.
# v3 (spec bitacora v2.8 §4, nacida de la crisis Hetzner + estado fantasma):
#   (a) FALLO RUIDOSO: sin precio de un simbolo con posicion, o Telegram
#       indisponible cuando hay mensaje -> print ERROR + exit 1 (systemd Failed,
#       visible en journal y checklist). Nunca mas ceguera silenciosa.
#   (b) El estado JSON se escribe SIEMPRE (incluso cuenta plana) -> fix del
#       "guardian fantasma" (estado congelado 6 dias con la cuenta ya plana).
#   (c) Dead-man 2o nivel: el resumen diario (>=12:00 UTC) solo se marca como
#       enviado si Telegram confirmo; si falla, REINTENTA cada corrida el resto
#       del dia dejando ERROR en journal.
#   (d) Registro diario de equity (out/equity_diaria.csv: fecha, realized_neto,
#       unrealized, equity) -> serie para g-realizado (Enmienda Geometrica (b)).
# Umbrales v2 sin cambios (5 alertas). Anti-spam por transicion. --test.
# v3.1 (auditoria pre-deploy 07-ago): (i) la fila de equity diaria NO se
#   escribe en corrida degradada (sin precios) -> la escribe la siguiente
#   corrida sana del dia (serie g-realizado sin filas incompletas);
#   (ii) exit 1 ante ERRORES sin excepcion alguna (tambien en --test).
# Uso: PG* en entorno (EnvironmentFile del service); venv research.

import json
import math
import os
import sys
import time
from datetime import datetime, timezone

import psycopg2
import requests

# ================= UMBRALES (EDITAR AQUI; Franklin decide) =================
EXPO_MAX            = 40_000   # USDT exposicion total (pico historico: 37,630)
UNREAL_TOTAL_MIN    = -3_500   # USDT perdida flotante total (peor hist.: -3,348)
UNREAL_SIMBOLO_MIN  = -2_000   # USDT perdida flotante por simbolo
AVG_DROP_7D         = 0.05     # avg de un simbolo bajo >5% en 7d (promediando en caida)
NOTIONAL_ADD_24H    = 8_000    # notional de un simbolo crecio >8k USDT en 24h
# ===========================================================================

PG_DSN = os.getenv("POSTGRES_URI") or "dbname=bratt_trading"
STATE = "/opt/bratt-analysis/out/guardian_state.json"
EQ_CSV = "/opt/bratt-analysis/out/equity_diaria.csv"
ENV_BOT = "/root/bratt_bot/.env"
TEST = "--test" in sys.argv
ERRORES = []


def err(msg):
    print(f"ERROR: {msg}")
    ERRORES.append(msg)


def load_env(path):
    env = {}
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def telegram(msg):
    """True si el mensaje fue ACEPTADO por Telegram; False en cualquier otro caso."""
    env = load_env(ENV_BOT)
    tok = next((env[k] for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN", "BOT_TOKEN")
                if env.get(k)), None)
    cid = next((env[k] for k in ("TELEGRAM_CHAT_ID", "CHAT_ID") if env.get(k)), None)
    print(msg)
    if not tok or not cid:
        err("Telegram sin credenciales en .env")
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          json={"chat_id": cid, "text": msg}, timeout=10)
        if r.status_code == 200:
            return True
        err(f"Telegram HTTP {r.status_code}")
        return False
    except Exception as e:
        err(f"Telegram fallo: {e}")
        return False


def fetch_fills(cur):
    cur.execute("""SELECT symbol, side, price::float8, qty::float8,
                          extract(epoch from ts)
                   FROM binance_fills ORDER BY ts, trade_id""")
    return [dict(sym=s, side=sd, px=p, qty=q, ts=int(t))
            for s, sd, p, q, t in cur.fetchall()]


def realized_neto(cur):
    cur.execute("SELECT COALESCE(SUM(realized_pnl),0)::float8 - "
                "COALESCE(SUM(commission),0)::float8 FROM binance_fills")
    return float(cur.fetchone()[0])


def posiciones(fills, hasta=None):
    pos = {}
    for f in fills:
        if hasta and f["ts"] > hasta:
            break
        p = pos.setdefault(f["sym"], dict(qty=0.0, avg=0.0))
        if f["side"] == "BUY":
            if p["qty"] >= 0:
                tot = p["qty"] + f["qty"]
                p["avg"] = (p["qty"] * p["avg"] + f["qty"] * f["px"]) / tot if tot else 0.0
                p["qty"] = tot
            else:
                p["qty"] += f["qty"]
                if p["qty"] > 0: p["avg"] = f["px"]
        else:
            p["qty"] -= f["qty"]
    return {s: p for s, p in pos.items() if p["qty"] > 1e-9}


def precios(simbolos):
    import ccxt
    ex = ccxt.binance({"options": {"defaultType": "future"}, "enableRateLimit": True})
    out = {}
    for s in simbolos:
        try:
            out[s] = float(ex.fetch_ticker(s.replace("USDT", "/USDT"))["last"])
        except Exception as e:
            err(f"sin precio {s}: {e}")
    return out


def guardar_estado(prev, now_al, expo, untot, npos):
    json.dump({"alertas": sorted(now_al), "resumen_dia": prev.get("resumen_dia"),
               "equity_dia": prev.get("equity_dia"),
               "ts": int(time.time()), "expo": round(expo, 2),
               "unreal_total": round(untot, 2), "posiciones": npos,
               "v": 3}, open(STATE, "w"))


def main():
    con = psycopg2.connect(PG_DSN); cur = con.cursor()
    fills = fetch_fills(cur)
    rneto = realized_neto(cur)
    con.close()
    now_ts = int(time.time())
    pos = posiciones(fills)
    pos7 = posiciones(fills, hasta=now_ts - 7 * 86400)
    pos24 = posiciones(fills, hasta=now_ts - 86400)

    prev = {}
    if os.path.exists(STATE):
        try: prev = json.load(open(STATE))
        except Exception: prev = {}

    hoy = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    hora = datetime.now(timezone.utc).hour

    # ---- precios y metricas (solo si hay posiciones)
    px = precios(list(pos)) if pos else {}
    faltan = [s for s in pos if s not in px]
    expo = untot = 0.0
    lineas = []; alertas = {}
    for s, p in sorted(pos.items()):
        if s not in px:
            continue
        e = p["qty"] * px[s]; u = p["qty"] * (px[s] - p["avg"])
        expo += e; untot += u
        pct = (px[s] / p["avg"] - 1) * 100 if p["avg"] else 0
        lineas.append(f"{s}: {e:,.0f} USDT · unreal {u:+,.0f} ({pct:+.1f}%)")
        if u < UNREAL_SIMBOLO_MIN:
            alertas[f"sym:{s}"] = f"⚠️ {s} flotante {u:+,.0f} < {UNREAL_SIMBOLO_MIN:,}"
        p7 = pos7.get(s)
        if p7 and p7["avg"] > 0 and p["avg"] < p7["avg"] * (1 - AVG_DROP_7D) \
                and p["qty"] >= p7["qty"]:
            alertas[f"avg:{s}"] = (f"⚠️ {s} promediando en caida: avg "
                                   f"{p7['avg']:.6f}->{p['avg']:.6f} (-{(1-p['avg']/p7['avg'])*100:.1f}% en 7d)")
        p24 = pos24.get(s, dict(qty=0.0, avg=0.0))
        add = p["qty"] * px[s] - p24["qty"] * px[s]
        if add > NOTIONAL_ADD_24H:
            alertas[f"add:{s}"] = f"⚠️ {s} +{add:,.0f} USDT notional en 24h (> {NOTIONAL_ADD_24H:,})"
    if expo > EXPO_MAX:
        alertas["expo"] = f"⚠️ EXPOSICION {expo:,.0f} USDT > limite {EXPO_MAX:,}"
    if untot < UNREAL_TOTAL_MIN:
        alertas["untot"] = f"🚨 FLOTANTE TOTAL {untot:+,.0f} USDT < {UNREAL_TOTAL_MIN:,}"

    resumen = (f"Guardian v3 · pos {len(pos)} · expo {expo:,.0f} USDT · "
               f"flotante {untot:+,.0f} USDT · realized neto {rneto:+,.0f}\n"
               + ("\n".join(lineas) if lineas else "(cuenta plana)"))

    # (a) sin precio de un simbolo CON posicion -> degradado (el estado igual se escribe)
    now_al = set(alertas) if not faltan else set(prev.get("alertas", []))
    prev_al = set(prev.get("alertas", []))

    ok_envios = True
    if TEST:
        ok_envios &= telegram("🧪 TEST guardian v3\n" + resumen)
    elif not faltan:
        for k in sorted(now_al - prev_al):
            ok_envios &= telegram(alertas[k] + "\n" + resumen)
        for k in sorted(prev_al - now_al):
            ok_envios &= telegram(f"✅ recuperado: {k}\n" + resumen)

    # (c) resumen diario >=12:00 UTC con REINTENTO hasta confirmar
    if hora >= 12 and prev.get("resumen_dia") != hoy and not TEST:
        if telegram("📊 resumen diario\n" + resumen):
            prev["resumen_dia"] = hoy
        else:
            ok_envios = False   # reintentara la proxima corrida

    # (d) registro diario de equity para g-realizado (1a corrida de cada dia)
    if prev.get("equity_dia") != hoy and not faltan:
        nuevo = not os.path.exists(EQ_CSV)
        with open(EQ_CSV, "a") as f:
            if nuevo:
                f.write("fecha,realized_neto,unrealized,equity\n")
            f.write(f"{hoy},{rneto:.2f},{untot:.2f},{rneto + untot:.2f}\n")
        prev["equity_dia"] = hoy

    # (b) estado SIEMPRE
    guardar_estado(prev, now_al, expo, untot, len(pos))

    if faltan:
        err(f"DEGRADADO: sin precio de {faltan} (con posicion) — metricas no confiables")
    if ERRORES:
        sys.exit(1)          # (a) FALLO RUIDOSO — sin excepciones (v3.1)
    print("OK v3 · " + resumen.replace("\n", " | "))


if __name__ == "__main__":
    main()
