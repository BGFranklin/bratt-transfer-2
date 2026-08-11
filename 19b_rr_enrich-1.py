#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 19b_rr_enrich.py · v0.1 · 07-ago-2026
# ============================================================================
# RR-01 F0 · MODULO DOC (OBJ-B, descriptivo) — enriquece cada senal RR con el
# MISMO vector de features que ya usamos internamente, para comparar la logica
# de RR contra v6/v6.2 y H-HUMANO con el mismo lenguaje (manzanas con manzanas).
#
# FUENTE: klines PUBLICAS de Binance via ccxt (config.get_client(private=False),
# fallback spot). CERO claves de trading, CERO ordenes. M3 intacto.
#
# CONVENCIONES (pre-declaradas en ficha RR-01-F0 v1.1 RATIFICADA):
#   - TF 4h, periodo 14 — identicas a 14_enrich_manual (manual_trades).
#   - Indicadores (ADX14, ATR14, RSI14, EMA20/50, vol_z20) en la vela 4h QUE
#     CONTIENE el ts de la senal — misma convencion que 14b para poder comparar
#     1:1 con manual_trades.
#   - px_ref = close de la vela ANTERIOR (ultima cerrada al momento de la
#     senal, cero lookahead) — para dist_entry y estilo de entrada.
#   - ts_senal = ts_fwd (fecha original del post) si existe, si no ts_rx.
#   - estilo: |dist| < 0.15% -> MERCADO; LONG bajo px_ref / SHORT sobre px_ref
#     -> PULLBACK; al reves -> BREAKOUT. Umbral pre-declarado.
#   - MAE/MFE post-senal = FASE 1 (fuera de este modulo, por ficha).
#
# SALIDA: tabla rr_features en rr_signals.db + resumen. Idempotente (solo
# senales sin fila; --force recalcula). --dist imprime SOLO las 4
# distribuciones pre-declaradas (D1 SLxATR, D2 TP1 en R, D3 %ADX>=25,
# D4 dist media a EMA50) etiquetadas DESCRIPTIVO mientras n<30.
#
# Uso (VPS, a demanda o en checklist jueves):
#   /opt/bratt-research/venv/bin/python3 /opt/bratt-analysis/19b_rr_enrich.py [--dry|--force|--dist]
#   --selftest: matematica pura offline (sin red, sin talib).
# ============================================================================

import bisect
import json
import os
import sqlite3
import sys
import time

DB = os.getenv("RR_DB", "/opt/bratt-analysis/out/rr_signals.db")
TF = "4h"
TF_MS = 4 * 3600 * 1000
PERIOD = 14
WARMUP = 220          # velas hacia atras (EMA50 + margen)
UMBRAL_ESTILO = 0.15  # % pre-declarado
DRY = "--dry" in sys.argv
FORCE = "--force" in sys.argv

SCHEMA = """
CREATE TABLE IF NOT EXISTS rr_features(
  sig_id INTEGER PRIMARY KEY,
  ts_senal INTEGER, fuente TEXT,
  px_ref REAL, dist_entry_pct REAL, estilo TEXT,
  sl_pct REAL, sl_atr REAL,
  tp1_r REAL, tp2_r REAL, tp3_r REAL,
  adx REAL, atr REAL, atr_pct REAL, rsi REAL,
  d_ema20_pct REAL, d_ema50_pct REAL, vol_z REAL,
  calc_ts INTEGER);
"""


# ------------------------------------------------ matematica pura (selftest)
def dirsign(d):
    return 1 if d == "LONG" else (-1 if d == "SHORT" else 0)


def r_mult(tp, entry, sl, d):
    if not (tp and entry and sl):
        return None
    risk = abs(entry - sl)
    if risk <= 0:
        return None
    return round((tp - entry) / risk * dirsign(d), 3)


def sl_en_atr(entry, sl, atr):
    if not (entry and sl and atr) or atr <= 0:
        return None
    return round(abs(entry - sl) / atr, 3)


def estilo_entrada(dist_pct, d):
    if dist_pct is None or d not in ("LONG", "SHORT"):
        return None
    if abs(dist_pct) < UMBRAL_ESTILO:
        return "MERCADO"
    if d == "LONG":
        return "PULLBACK" if dist_pct < 0 else "BREAKOUT"
    return "PULLBACK" if dist_pct > 0 else "BREAKOUT"


def idx_contiene(ts_ms_list, t_ms):
    """Indice de la vela cuyo openTime <= t (convencion 14b)."""
    i = bisect.bisect_right(ts_ms_list, t_ms) - 1
    return i if 0 <= i < len(ts_ms_list) else None


# ----------------------------------------------------------------- fetch ---
def clientes():
    sys.path.insert(0, "/opt/bratt-analysis")
    import ccxt
    import config as C
    fut = C.get_client(private=False)
    spot = ccxt.binance({"enableRateLimit": True})
    return fut, spot


def fetch_4h(ex, uni, since_ms, until_ms):
    out, cursor = [], since_ms
    while cursor < until_ms:
        batch = ex.fetch_ohlcv(uni, TF, since=cursor, limit=1000)
        if not batch:
            break
        out += batch
        cursor = batch[-1][0] + TF_MS
        if len(batch) < 1000:
            break
        time.sleep(ex.rateLimit / 1000.0)
    seen, uniq = set(), []
    for c in sorted(out, key=lambda x: x[0]):
        if c[0] not in seen:
            seen.add(c[0]); uniq.append(c)
    return uniq


def velas_simbolo(fut, spot, sym, since_ms, until_ms):
    uni = sym.replace("USDT", "") + "/USDT"
    try:
        v = fetch_4h(fut, uni, since_ms, until_ms)
        if v:
            return v, "FUT"
    except Exception as e:
        print(f"  {sym}: futuros fallo ({type(e).__name__}) -> pruebo spot")
    try:
        v = fetch_4h(spot, uni, since_ms, until_ms)
        if v:
            return v, "SPOT"
    except Exception as e:
        print(f"  ERROR {sym}: spot tambien fallo ({e})")
    return [], None


# ---------------------------------------------------------------- enrich ---
def enrich():
    import numpy as np
    import talib
    if not os.path.exists(DB):
        sys.exit(f"ERROR: no existe {DB} — fallo ruidoso")
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    q = ("SELECT s.* FROM rr_signals s WHERE s.status='OPEN' AND s.sym IS NOT NULL"
         + ("" if FORCE else
            " AND NOT EXISTS(SELECT 1 FROM rr_features f WHERE f.sig_id=s.id)"))
    rows = con.execute(q).fetchall()
    if not rows:
        print("Nada que enriquecer.")
        return
    print(f"Senales a enriquecer: {len(rows)}")
    fut, spot = clientes()

    by_sym = {}
    for r in rows:
        by_sym.setdefault(r["sym"], []).append(r)

    hechos, omitidos = 0, 0
    for sym, items in by_sym.items():
        tss = [int((r["ts_fwd"] or r["ts_rx"])) * 1000 for r in items]
        since = min(tss) - WARMUP * TF_MS
        until = max(tss) + 2 * TF_MS
        velas, fuente = velas_simbolo(fut, spot, sym, since, until)
        if len(velas) < 60:
            print(f"  {sym}: velas insuficientes ({len(velas)}) -> omito {len(items)}")
            omitidos += len(items)
            continue
        ts = [c[0] for c in velas]
        high = np.array([c[2] for c in velas], float)
        low = np.array([c[3] for c in velas], float)
        close = np.array([c[4] for c in velas], float)
        vol = np.array([c[5] for c in velas], float)
        adx = talib.ADX(high, low, close, timeperiod=PERIOD)
        atr = talib.ATR(high, low, close, timeperiod=PERIOD)
        rsi = talib.RSI(close, timeperiod=PERIOD)
        e20 = talib.EMA(close, timeperiod=20)
        e50 = talib.EMA(close, timeperiod=50)
        print(f"  {sym}: {len(velas)} velas 4h [{fuente}] · {len(items)} senal(es)")
        for r in items:
            t_ms = int((r["ts_fwd"] or r["ts_rx"])) * 1000
            i = idx_contiene(ts, t_ms)
            if i is None or i < 1 or np.isnan(adx[i]) or np.isnan(atr[i]):
                print(f"    #{r['id']}: sin indicador valido -> omito")
                omitidos += 1
                continue
            px_ref = float(close[i - 1])
            entry, sl, d = r["entry"], r["sl"], r["direction"]
            tps = json.loads(r["tps"] or "[]")
            dist = round((entry / px_ref - 1) * 100, 3) if entry else None
            vz = None
            if i >= 20:
                w = vol[i - 20:i]
                sd = float(np.std(w))
                vz = round(float((vol[i] - np.mean(w)) / sd), 2) if sd > 0 else None
            fila = dict(
                sig_id=r["id"], ts_senal=t_ms // 1000, fuente=fuente,
                px_ref=round(px_ref, 8), dist_entry_pct=dist,
                estilo=estilo_entrada(dist, d),
                sl_pct=round(abs(entry - sl) / entry * 100, 3) if entry and sl else None,
                sl_atr=sl_en_atr(entry, sl, float(atr[i])),
                tp1_r=r_mult(tps[0], entry, sl, d) if len(tps) > 0 else None,
                tp2_r=r_mult(tps[1], entry, sl, d) if len(tps) > 1 else None,
                tp3_r=r_mult(tps[2], entry, sl, d) if len(tps) > 2 else None,
                adx=round(float(adx[i]), 2), atr=round(float(atr[i]), 8),
                atr_pct=round(float(atr[i] / close[i] * 100), 3),
                rsi=round(float(rsi[i]), 2),
                d_ema20_pct=round(float((close[i] / e20[i] - 1) * 100), 3)
                if not np.isnan(e20[i]) else None,
                d_ema50_pct=round(float((close[i] / e50[i] - 1) * 100), 3)
                if not np.isnan(e50[i]) else None,
                vol_z=vz, calc_ts=int(time.time()))
            if DRY:
                print(f"    [DRY] #{r['id']} {sym} adx={fila['adx']} "
                      f"sl_atr={fila['sl_atr']} tp1_r={fila['tp1_r']} estilo={fila['estilo']}")
            else:
                cols = ",".join(fila)
                con.execute(
                    f"INSERT OR REPLACE INTO rr_features({cols}) "
                    f"VALUES({','.join(':' + k for k in fila)})", fila)
            hechos += 1
        con.commit()
    print(f"{'[DRY] ' if DRY else ''}OK: {hechos} enriquecidas · {omitidos} omitidas")
    if hechos == 0 and omitidos > 0:
        sys.exit(1)   # fallo ruidoso: habia trabajo y no se pudo hacer nada


# ------------------------------------------------- distribuciones D1-D4 ----
def dist_predeclaradas():
    import statistics as st
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    f = con.execute("SELECT f.* FROM rr_features f JOIN rr_signals s "
                    "ON s.id=f.sig_id WHERE s.status='OPEN'").fetchall()
    n = len(f)
    print(f"RR-01 F0 · DOC · n={n}" + (" · DESCRIPTIVO (n<30)" if n < 30 else ""))
    if not n:
        return

    def resumen(vals, nombre, unidad):
        v = [x for x in vals if x is not None]
        if len(v) >= 2:
            qs = st.quantiles(v, n=4)
            print(f"  {nombre}: mediana {st.median(v):.2f}{unidad} · "
                  f"IQR [{qs[0]:.2f}, {qs[2]:.2f}] · n={len(v)}")
        elif v:
            print(f"  {nombre}: {v[0]:.2f}{unidad} · n=1")
        else:
            print(f"  {nombre}: sin datos")

    resumen([r["sl_atr"] for r in f], "D1 SL en xATR14", "x")
    resumen([r["tp1_r"] for r in f], "D2 TP1 en R", "R")
    adxs = [r["adx"] for r in f if r["adx"] is not None]
    if adxs:
        p = sum(1 for a in adxs if a >= 25) / len(adxs) * 100
        print(f"  D3 %ADX>=25: {p:.0f}% ({sum(1 for a in adxs if a >= 25)}/{len(adxs)})")
    resumen([r["d_ema50_pct"] for r in f], "D4 dist a EMA50", "%")
    print("(cualquier otro corte = post-hoc y se etiqueta como tal — ficha v1.1)")


# -------------------------------------------------------------- selftest ---
def selftest():
    ok = True

    def chk(nombre, got, esp):
        nonlocal ok
        good = (got == esp)
        ok &= good
        print(f"[{'OK ' if good else 'FAIL'}] {nombre}: {got} (esp {esp})")

    chk("r_mult LONG tp>e", r_mult(4.8, 4.3, 4.05, "LONG"), 2.0)
    chk("r_mult SHORT tp<e", r_mult(29.8, 34.0, 36.1, "SHORT"), 2.0)
    chk("r_mult sin sl", r_mult(5.0, 4.3, None, "LONG"), None)
    chk("sl_en_atr", sl_en_atr(4.3, 4.05, 0.125), 2.0)
    chk("estilo mercado", estilo_entrada(0.05, "LONG"), "MERCADO")
    chk("estilo long pullback", estilo_entrada(-0.8, "LONG"), "PULLBACK")
    chk("estilo long breakout", estilo_entrada(0.8, "LONG"), "BREAKOUT")
    chk("estilo short pullback", estilo_entrada(0.8, "SHORT"), "PULLBACK")
    chk("estilo short breakout", estilo_entrada(-0.8, "SHORT"), "BREAKOUT")
    ts = [0, 100, 200, 300]
    chk("idx contiene exacto", idx_contiene(ts, 200), 2)
    chk("idx contiene medio", idx_contiene(ts, 250), 2)
    chk("idx antes de rango", idx_contiene(ts, -5), None)
    print("SELFTEST", "OK" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--dist" in sys.argv:
        dist_predeclaradas()
    else:
        enrich()
