#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 12c_ea_control.py · v0.1 · 12-ago-2026
# ============================================================================
# E_A del BRAZO CONTROL (v6) con la MISMA convencion sellada que 12_fut_cp3.py.
#
# POR QUE EXISTE: 12_fut_cp3.py esta cableado a shadow_v6_2.db (brazo B) y no
# tiene flag de control. 05_checkpoint2.py NO sirve para esto: lee JSON con PnL
# BRUTO y aplica su propio haircut editable -> produciria un E_A incomparable
# con el B-A sellado (-0.813R). Este script replica LITERALMENTE las lineas
# 51-59 de 12_fut_cp3.py:
#     R_bruto = pnl / |entry - sl| / qty ;  R_NETO = R_bruto - 0.1
# (el 0.1R homogeneiza el coste con el pool bt63, que lo trae embebido).
#
# SOLO LEE (sqlite3 en modo ro). No escribe, no toca bots, no emite veredictos:
# CP2 sigue congelado (R-10) y la lectura FUT se ancla en la media neta de v6.2,
# no en el diferencial. Este numero es TELEMETRIA INFORMATIVA.
#
# Uso: /opt/bratt-research/venv/bin/python3 /opt/bratt-analysis/12c_ea_control.py
#      --selftest  -> valida la aritmetica offline (sin DB, sin red)
# ============================================================================

import sqlite3
import sys

DB_A = "/opt/bratt-analysis/out/shadow_v6.db"      # control (brazo A)
DB_B = "/opt/bratt-analysis/out/shadow_v6_2.db"    # experimento (brazo B)
COSTE = 0.1        # R homogeneizado con pool bt63 (sellado)
SANIDAD = 3.0      # rango fisico de media, igual que 12_fut


def r_neto(pnl, entry, sl, qty):
    """Convencion sellada 12_fut_cp3.py L57. None si la fila es inutilizable."""
    if None in (pnl, entry, sl, qty) or qty == 0 or entry == sl:
        return None
    return pnl / abs(entry - sl) / qty - COSTE


def leer(db, etiqueta):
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
    n, s = len(vals), sum(vals)
    media = s / n if n else 0.0
    if n and not (-SANIDAD <= media <= SANIDAD):
        sys.exit(f"ABORT sanidad {etiqueta}: media {media:+.2f}R fuera de "
                 f"[-{SANIDAD:.0f},+{SANIDAD:.0f}] — revisar unidades.")
    print(f"{etiqueta}: n={n} · suma={s:+.2f}R · media={media:+.3f}R · {modo}"
          + (f" · omitidos {omit}" if omit else ""))
    return n, media


def main():
    print("12c · E_A control v6 · convencion identica a 12_fut_cp3 (read-only)")
    n_a, e_a = leer(DB_A, "A control v6 ")
    n_b, e_b = leer(DB_B, "B exp   v6.2")
    print(f"\nDiferencial B-A = {e_b - e_a:+.3f}R   (B {e_b:+.3f} n={n_b} · "
          f"A {e_a:+.3f} n={n_a})")
    print("INFORMATIVO. CP2 congelado (R-10): requiere n>=60 ∧ minoria>=25% ∧ "
          "B-A >= 0.25R. La lectura FUT se ancla en la media neta de B, no aqui.")


def selftest():
    ok = True

    def chk(nombre, got, esp):
        nonlocal ok
        good = (got == esp) if esp is None else (abs(got - esp) < 1e-9)
        ok &= good
        print(f"[{'OK ' if good else 'FAIL'}] {nombre}: {got} (esp {esp})")

    # ganador 2R: riesgo 0.25/u, 10u -> riesgo 2.5 USDT; pnl +5 -> 2R bruto, 1.9 neto
    chk("ganador 2R bruto -> 1.9 neto", r_neto(5.0, 4.30, 4.05, 10), 1.9)
    # perdedor exacto en SL: pnl -2.5 -> -1R bruto, -1.1 neto
    chk("SL -1R bruto -> -1.1 neto", r_neto(-2.5, 4.30, 4.05, 10), -1.1)
    chk("breakeven -> -0.1 (solo coste)", r_neto(0.0, 4.30, 4.05, 10), -0.1)
    chk("qty=0 -> None", r_neto(5.0, 4.30, 4.05, 0), None)
    chk("entry==sl -> None", r_neto(5.0, 4.30, 4.30, 10), None)
    chk("None en fila -> None", r_neto(None, 4.30, 4.05, 10), None)
    # short: entry 34, sl 36.1 -> riesgo 2.1/u, 5u = 10.5; pnl +21 -> 2R, 1.9 neto
    chk("short 2R -> 1.9 neto", r_neto(21.0, 34.0, 36.1, 5), 1.9)
    print("SELFTEST", "OK — aritmetica identica a 12_fut L57" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else main()
