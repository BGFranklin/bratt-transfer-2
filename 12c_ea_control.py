#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 12c_ea_control.py · v0.2 · 12-ago-2026
# ============================================================================
# E_A del BRAZO CONTROL (v6) y E_B (v6.2) con la MISMA convencion sellada que
# 12_fut_cp3.py, mas DISPERSION e INCERTIDUMBRE.
#
# v0.1 -> v0.2: media y suma no bastaban para saber si -0.236R del control es
# senal o ruido. v0.2 agrega sigma, error estandar, IC 95% bootstrap,
# p(media_verdadera >= 0R) por bootstrap, y el diferencial B-A con su IC.
#
# CONVENCION (identica a 12_fut_cp3.py L51-59, sellada):
#     R_bruto = pnl / |entry - sl| / qty ;  R_NETO = R_bruto - 0.1
# El 0.1R homogeneiza el coste con el pool bt63, que lo trae embebido.
#
# ESTATUS EPISTEMICO — LEER ANTES DE CITAR CUALQUIER NUMERO DE AQUI:
#   * Los tests de este script son EXPLORATORIOS, NO pre-registrados. El unico
#     test pre-declarado con autoridad es FUT-CP3 (12_fut_cp3.py): media neta de
#     v6.2 a n=60 >= 0R, alpha=1%, seed 20260714, primera lectura a n>=25.
#   * Regla anti-HARKing del proyecto: un p-valor exploratorio NO cierra ni abre
#     gates. Sirve para dimensionar una conversacion (p.ej. Rama C), no para
#     decidirla. Ningun numero de aqui altera CP2 (congelado, R-10) ni la
#     lectura FUT.
#   * Muestras no independientes entre si (mismo mercado, ventanas solapadas):
#     el IC real es probablemente MAS ancho que el reportado. Leer como cota
#     optimista de la precision, no como verdad.
#   * Bootstrap sobre la muestra observada: NO extrapola a regimenes de mercado
#     no vistos.
#
# SOLO LEE (sqlite3 mode=ro). No escribe, no toca bots, no emite veredictos.
#
# Uso: /opt/bratt-research/venv/bin/python3 /opt/bratt-analysis/12c_ea_control.py
#      --selftest  -> valida aritmetica y estadistica offline (sin DB, sin red)
# ============================================================================

import math
import sqlite3
import sys

import numpy as np

DB_A = "/opt/bratt-analysis/out/shadow_v6.db"      # control (brazo A)
DB_B = "/opt/bratt-analysis/out/shadow_v6_2.db"    # experimento (brazo B)
COSTE = 0.1            # R homogeneizado con pool bt63 (sellado)
SANIDAD = 3.0          # rango fisico de media, igual que 12_fut
NBOOT = 100_000
SEED = 20260812        # sellado: mismo seed => misma salida
GATE_CP2 = 0.25        # B-A minimo del gate CP2 (congelado, R-10)


def r_neto(pnl, entry, sl, qty):
    """Convencion sellada 12_fut_cp3.py L57. None si la fila es inutilizable."""
    if None in (pnl, entry, sl, qty) or qty == 0 or entry == sl:
        return None
    return pnl / abs(entry - sl) / qty - COSTE


def leer(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cols = [c[1] for c in con.execute("PRAGMA table_info(shadow_trades)")]
    rcol = next((c for c in ("pnl_R", "r_neto", "pnl_r") if c in cols), None)
    if rcol:
        vals = [x[0] for x in con.execute(
            f"SELECT {rcol} FROM shadow_trades WHERE status='CLOSED'")
            if x[0] is not None]
        modo, omit = f"columna={rcol}", 0
    else:
        vals, omit = [], 0
        for row in con.execute("SELECT pnl, entry, sl, qty FROM shadow_trades "
                               "WHERE status='CLOSED'"):
            v = r_neto(*row)
            if v is None:
                omit += 1
            else:
                vals.append(v)
        modo = "R reconstruido NETO (pnl/|entry-sl|/qty - 0.1)"
    con.close()
    return np.array(vals, float), modo, omit


def stats(x):
    """Descriptivos + IC bootstrap + p(media >= 0) bootstrap."""
    n = len(x)
    if n == 0:
        return None
    media = float(x.mean())
    sd = float(x.std(ddof=1)) if n > 1 else float("nan")
    se = sd / math.sqrt(n) if n > 1 else float("nan")
    t = media / se if n > 1 and se > 0 else float("nan")
    rng = np.random.default_rng(SEED)
    bs = rng.choice(x, size=(NBOOT, n), replace=True).mean(axis=1)
    lo, hi = (float(v) for v in np.percentile(bs, [2.5, 97.5]))
    p_ge0 = float((bs >= 0).mean())
    wins = int((x > 0).sum())
    return dict(n=n, media=media, sd=sd, se=se, t=t, lo=lo, hi=hi,
                p_ge0=p_ge0, winrate=wins / n, suma=float(x.sum()),
                mejor=float(x.max()), peor=float(x.min()))


def linea(etiqueta, s, modo, omit):
    print(f"\n{etiqueta}  (n={s['n']} · {modo}"
          + (f" · omitidos {omit}" if omit else "") + ")")
    print(f"  media neta  {s['media']:+.3f}R · suma {s['suma']:+.2f}R · "
          f"sigma {s['sd']:.3f}R · SE {s['se']:.3f}R")
    print(f"  IC95 boot   [{s['lo']:+.3f}R, {s['hi']:+.3f}R] · t vs 0R = "
          f"{s['t']:+.2f}")
    print(f"  p(media>=0) {s['p_ge0']*100:.2f}%  ← EXPLORATORIO, no gate")
    print(f"  winrate     {s['winrate']*100:.1f}% · mejor {s['mejor']:+.2f}R · "
          f"peor {s['peor']:+.2f}R")


def diferencial(xa, xb):
    """B-A con IC bootstrap independiente por brazo."""
    rng = np.random.default_rng(SEED + 1)
    ba = (rng.choice(xb, size=(NBOOT, len(xb)), replace=True).mean(axis=1)
          - rng.choice(xa, size=(NBOOT, len(xa)), replace=True).mean(axis=1))
    lo, hi = (float(v) for v in np.percentile(ba, [2.5, 97.5]))
    punto = float(xb.mean() - xa.mean())
    p_gate = float((ba >= GATE_CP2).mean())
    print(f"\nDiferencial B-A = {punto:+.3f}R · IC95 boot [{lo:+.3f}R, {hi:+.3f}R]")
    print(f"  distancia al gate CP2 (B-A >= +{GATE_CP2:.2f}R): "
          f"{GATE_CP2 - punto:.3f}R · p(B-A >= gate) = {p_gate*100:.2f}%")


def main():
    print("12c v0.2 · E_A control v6 + E_B v6.2 · convencion 12_fut_cp3 "
          f"(read-only · boot {NBOOT:,} seed {SEED})")
    xa, modo_a, om_a = leer(DB_A)
    xb, modo_b, om_b = leer(DB_B)
    for x, et in ((xa, "A control"), (xb, "B v6.2")):
        if len(x) and not (-SANIDAD <= x.mean() <= SANIDAD):
            sys.exit(f"ABORT sanidad {et}: media {x.mean():+.2f}R fuera de "
                     f"[-{SANIDAD:.0f},+{SANIDAD:.0f}] — revisar unidades.")
    sa, sb = stats(xa), stats(xb)
    if sa:
        linea("A · control v6   (EMA+MACD+RSI)", sa, modo_a, om_a)
    if sb:
        linea("B · exp v6.2     (Order Block + Momentum)", sb, modo_b, om_b)
    if sa and sb:
        diferencial(xa, xb)
    print("\n--- ESTATUS ---")
    print("EXPLORATORIO / INFORMATIVO. No pre-registrado: no cierra ni abre "
          "gates (anti-HARKing).")
    print("Autoridad de veredicto: solo FUT-CP3 (12_fut_cp3.py, n>=25, "
          "alpha=1%, seed 20260714). CP2 congelado (R-10).")
    print("Muestras no independientes (mercado comun, ventanas solapadas): "
          "el IC real es probablemente mas ancho.")


def selftest():
    ok = True

    def chk(nombre, got, esp, tol=1e-9):
        nonlocal ok
        good = (got == esp) if esp is None else (abs(got - esp) <= tol)
        ok &= good
        print(f"[{'OK ' if good else 'FAIL'}] {nombre}: {got} (esp {esp})")

    # --- aritmetica R (identica a v0.1, convencion 12_fut L57)
    chk("ganador 2R bruto -> 1.9 neto", r_neto(5.0, 4.30, 4.05, 10), 1.9)
    chk("SL -1R bruto -> -1.1 neto", r_neto(-2.5, 4.30, 4.05, 10), -1.1)
    chk("breakeven -> -0.1 (solo coste)", r_neto(0.0, 4.30, 4.05, 10), -0.1)
    chk("qty=0 -> None", r_neto(5.0, 4.30, 4.05, 0), None)
    chk("entry==sl -> None", r_neto(5.0, 4.30, 4.30, 10), None)
    chk("None en fila -> None", r_neto(None, 4.30, 4.05, 10), None)
    chk("short 2R -> 1.9 neto", r_neto(21.0, 34.0, 36.1, 5), 1.9, 1e-9)

    # --- estadistica sobre muestra conocida: [-1,-1,-1,1,2] n=5
    x = np.array([-1.0, -1.0, -1.0, 1.0, 2.0])
    s = stats(x)
    chk("media", s["media"], 0.0)
    # desviaciones vs media 0: cuadrados 1,1,1,1,4 = 8 -> var ddof=1 = 8/4 = 2
    chk("sigma ddof=1", s["sd"], math.sqrt(2.0), 1e-9)
    chk("SE = sd/raiz(n)", s["se"], math.sqrt(2.0 / 5), 1e-9)
    chk("t = media/SE", s["t"], 0.0)
    chk("winrate 2/5", s["winrate"], 0.4)
    chk("suma", s["suma"], 0.0)
    chk("peor", s["peor"], -1.0)
    chk("mejor", s["mejor"], 2.0)
    # media 0 y simetria imperfecta: p(media>=0) debe caer en rango sensato
    p = s["p_ge0"]
    good = 0.35 <= p <= 0.65
    ok &= good
    print(f"[{'OK ' if good else 'FAIL'}] p(media>=0) en [0.35,0.65]: {p:.3f}")
    # IC debe contener la media puntual
    good = s["lo"] <= s["media"] <= s["hi"]
    ok &= good
    print(f"[{'OK ' if good else 'FAIL'}] IC contiene la media: "
          f"[{s['lo']:+.3f},{s['hi']:+.3f}]")
    # reproducibilidad con seed sellado
    chk("bootstrap reproducible (mismo seed)", stats(x)["lo"], s["lo"])
    # muestra claramente negativa: p(media>=0) ~ 0
    neg = stats(np.full(40, -0.9))
    chk("constante -0.9 -> p(media>=0)=0", neg["p_ge0"], 0.0)
    chk("constante -> sigma 0", neg["sd"], 0.0)

    print("SELFTEST", "OK — aritmetica 12_fut L57 + estadistica verificada"
          if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else main()
