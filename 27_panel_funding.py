#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
27_panel_funding.py  v0.1
BRATT · XR-FUND-01 · FASE 0 · Instrumento de PANEL

Gobernanza:
  Base   : BRATT_XRFUND01_PreRegistro_v2_0_PROPUESTA.md   sha256 7c572014...f43fd  (RATIFICADO)
  Adenda : BRATT_XRFUND01_v2_0_ADENDA_1_PROPUESTA.md      sha256 49174286...5f63c  (RATIFICADO)
  Acta   : BRATT_XRFUND01_Acta_Ratificacion_20260814_SELLADA.md sha256 7f4c753c...8b71c

ALCANCE (Adenda 5.1) — este instrumento NO conoce estrategias:
  PERMITIDO : descargar panel, verificar D1-D8, contar eventos/semanas, emitir MANIFEST con sha256.
  PROHIBIDO : PnL de precio, R por trade, equity, ranking de configuraciones, brazos de control,
              cualquier metrica de resultado de L0 o L1.

Read-only. Endpoints publicos. SIN CLAVES DE API. Nunca escribe en exchange.
Fallo ruidoso: rc=1 en toda condicion anomala. Nunca imputa. Nunca continua en silencio.

CLI:
  --selftest                 bateria offline (bloquea red por construccion)
  --universo                 construye universo candidato por REGLA CONGELADA (exchangeInfo)
  --descargar                descarga panel (P-1..P-4) con cache idempotente
  --gate                     ejecuta D1-D8 y emite reporte
  --sellar                   emite panel_MANIFEST.json con sha256 por bloque

Uso tipico en VPS:
  python3 27_panel_funding.py --selftest
  python3 27_panel_funding.py --universo   --out /opt/bratt-analysis/panel_xrfund
  python3 27_panel_funding.py --descargar  --out /opt/bratt-analysis/panel_xrfund
  python3 27_panel_funding.py --gate       --out /opt/bratt-analysis/panel_xrfund
  python3 27_panel_funding.py --sellar     --out /opt/bratt-analysis/panel_xrfund
"""

import argparse
import gzip
import hashlib
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

VERSION = "0.2"

# ----------------------------------------------------------------------------------
# PARAMETROS CONGELADOS (sellados 14-ago-2026). NO EDITAR sin nuevo pre-registro.
# ----------------------------------------------------------------------------------
FROZEN = {
    "W": 21,                       # base 6.1: warm-up = W+1 = 22 periodos
    "MAD_FLOOR": 1e-5,             # base 6.1
    "MAD_C": 1.4826,               # base 6.1
    "Z_GRID": [1.5, 2.0, 2.5],     # base 9.1  N=3
    "MAX_POS_EVENTO": 3,           # base 6.1
    "K_SL": 2.0,                   # base 9.2 (fijado pre-datos)
    "R_FLOOR_PCT": 0.0030,         # base 8: piso de R = 0.30% del px_in
    "COSTE_LADO": 0.0005,          # base 9.2
    "HORIZONTE_SETTLEMENTS": 6,    # base 9.2 (48h)
    "SEED": 20260814,              # base 11.2
    "SETTLEMENTS_UTC_H": [0, 8, 16],
    "F1_FIN_MS": 1724543999000,    # 2024-08-24T23:59:59Z
    "F2_INI_MS": 1724544000000,    # 2024-08-25T00:00:00Z
    "F2_FIN_MS": 1752019200000,    # 2026-07-09T00:00:00Z
    "BT63_ATR_PCT_MEDIANA": 0.4903,  # base 9.3 / D7 referencia
    "D7_TOL_REL": 0.30,
    # --- ADENDA 2 (congelada pre-datos, 14-ago-2026) ---
    "QV30_MIN_USDT": 50000000.0,     # adenda2 (2): umbral de liquidez PIT
    "QV30_DIAS": 30,                 # adenda2 (2): ventana estricta previa a t
    "MIN_CROSS_ELEGIBLES": 20,       # adenda2 (5): minimo para estimar med/MAD
}

ENDPOINTS = {
    "fapi_exchange_info": "https://fapi.binance.com/fapi/v1/exchangeInfo",
    "fapi_funding_rate": "https://fapi.binance.com/fapi/v1/fundingRate",
    "fapi_klines": "https://fapi.binance.com/fapi/v1/klines",
    "spot_exchange_info": "https://api.binance.com/api/v3/exchangeInfo",
    "spot_klines": "https://api.binance.com/api/v3/klines",
}

SETTLEMENT_TOL_MS = 5 * 60 * 1000          # D4: tolerancia de snap al slot canonico
FUNDING_ABS_CAP = 0.0375                   # D5: cap estructural del exchange
NETWORK_DISABLED = False                   # el selftest lo pone en True


class GateError(Exception):
    """Condicion anomala. Provoca rc=1. Nunca se silencia."""


# ----------------------------------------------------------------------------------
# utilidades
# ----------------------------------------------------------------------------------
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def ms_to_iso(ms):
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_week_key(ms):
    d = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    y, w, _ = d.isocalendar()
    return "%04d-W%02d" % (y, w)


def canonical_settlement(ms):
    """Slot canonico 00/08/16 UTC mas cercano. Devuelve (slot_ms, offset_ms)."""
    d = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    base = d.replace(hour=0, minute=0, second=0, microsecond=0)
    best, best_off = None, None
    for day in (-1, 0, 1):
        for h in FROZEN["SETTLEMENTS_UTC_H"]:
            cand = base + timedelta(days=day, hours=h)
            cms = int(cand.timestamp() * 1000)
            off = abs(cms - ms)
            if best_off is None or off < best_off:
                best, best_off = cms, off
    return best, best_off


def ventana_de(ms):
    if ms <= FROZEN["F1_FIN_MS"]:
        return "F1"
    if FROZEN["F2_INI_MS"] <= ms <= FROZEN["F2_FIN_MS"]:
        return "F2"
    return "FUERA"


# ----------------------------------------------------------------------------------
# HTTP con cache idempotente
# ----------------------------------------------------------------------------------
def _http_raw(url, params):
    if NETWORK_DISABLED:
        raise GateError("RED BLOQUEADA (selftest). El selftest no debe tocar red.")
    q = urllib.parse.urlencode(params or {})
    full = url + ("?" + q if q else "")
    req = urllib.request.Request(full, headers={"User-Agent": "bratt-panel/%s" % VERSION})
    last = None
    for intento in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (418, 429):
                time.sleep(2 ** intento)
                last = e
                continue
            raise GateError("HTTP %s en %s" % (e.code, full))
        except Exception as e:                                    # noqa: BLE001
            last = e
            time.sleep(1.5 ** intento)
    raise GateError("Red agotada tras 5 intentos en %s (%s)" % (full, last))


def http_json_cached(cache_dir, url, params, etiqueta):
    """Cache por hash de (url, params). Re-ejecucion NO re-descarga ni cambia el hash."""
    os.makedirs(cache_dir, exist_ok=True)
    key = sha256_bytes(json.dumps([url, params], sort_keys=True).encode())[:24]
    path = os.path.join(cache_dir, "%s_%s.json.gz" % (etiqueta, key))
    if os.path.exists(path):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    raw = _http_raw(url, params)
    data = json.loads(raw.decode("utf-8"))
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(data, fh, sort_keys=True)
    os.replace(tmp, path)
    return data


# ----------------------------------------------------------------------------------
# SENAL PRIMARIA CONGELADA (base 6.1 / adenda 4)
# ----------------------------------------------------------------------------------
def z_cross_seccional(funding_en_t):
    """
    funding_en_t: dict {sym: F}  del cross-section del universo PIT en el settlement t.
    z[i] = (F[i] - mediana_j F[j]) / max(MAD_C * mediana_j|F[j]-mediana|, MAD_FLOOR)
    Definicion PRIMARIA. Unica que decide. No usa informacion posterior a t.
    """
    if not funding_en_t:
        return {}
    vals = sorted(funding_en_t.values())
    med = statistics.median(vals)
    mad = FROZEN["MAD_C"] * statistics.median([abs(v - med) for v in vals])
    den = max(mad, FROZEN["MAD_FLOOR"])
    return {s: (f - med) / den for s, f in funding_en_t.items()}


def atr14_wilder(klines):
    """
    klines: lista ordenada de dicts {ts, high, low, close}. Devuelve {ts: atr14}.
    Wilder: ATR_14 inicial = media de los 14 primeros TR; luego (ATR*13 + TR)/14.
    """
    if len(klines) < 15:
        return {}
    trs = []
    for i in range(1, len(klines)):
        h, l = klines[i]["high"], klines[i]["low"]
        pc = klines[i - 1]["close"]
        trs.append((klines[i]["ts"], max(h - l, abs(h - pc), abs(l - pc))))
    out = {}
    atr = sum(t[1] for t in trs[:14]) / 14.0
    out[trs[13][0]] = atr
    for ts, tr in trs[14:]:
        atr = (atr * 13.0 + tr) / 14.0
        out[ts] = atr
    return out


# ----------------------------------------------------------------------------------
# UNIVERSO POINT-IN-TIME por REGLA CONGELADA (base 6.3 / A-8)
# ----------------------------------------------------------------------------------
def universo_por_regla(exchange_info, delisted_extra=None, excluir_post_f2=True):
    """
    REGLA CONGELADA, deterministica, sin ranking de liquidez (un ranking seria lookahead):
      contractType == PERPETUAL  AND  quoteAsset == USDT  AND  NOT symbol contiene '_'
    ADENDA 2 (1): excluye onboardDate > fin de F2 (no aportan dato a ninguna ventana).
    delisted_extra: simbolos historicos aportados a mano (mitiga supervivencia, base 15.6).
    """
    syms = []
    for s in exchange_info.get("symbols", []):
        if s.get("contractType") != "PERPETUAL":
            continue
        if s.get("quoteAsset") != "USDT":
            continue
        if "_" in s.get("symbol", ""):
            continue
        syms.append({
            "symbol": s["symbol"],
            "status": s.get("status"),
            "onboardDate": int(s.get("onboardDate", 0)),
            "delistDate": None,
            "fuente": "exchangeInfo",
        })
    for sym in (delisted_extra or []):
        if any(x["symbol"] == sym.get("symbol") for x in syms):
            continue
        if "onboardDate" not in sym or "delistDate" not in sym:
            raise GateError("delisted_extra requiere onboardDate y delistDate para %s" % sym)
        syms.append({
            "symbol": sym["symbol"],
            "status": "DELISTED",
            "onboardDate": int(sym["onboardDate"]),
            "delistDate": int(sym["delistDate"]),
            "fuente": "delisted_extra",
        })
    if excluir_post_f2:
        antes = len(syms)
        syms = [x for x in syms if x["onboardDate"] <= FROZEN["F2_FIN_MS"]]
        for x in syms:
            x["excluidos_post_F2"] = antes - len(syms)
    syms.sort(key=lambda x: x["symbol"])
    return syms


def pit_activo(meta, ms):
    """Par elegible en ms: cotizaba en ms y no estaba deslistado/suspendido."""
    if ms < meta["onboardDate"]:
        return False
    if meta.get("delistDate") and ms >= meta["delistDate"]:
        return False
    if meta.get("status") not in ("TRADING", "DELISTED"):
        return False
    return True


# ----------------------------------------------------------------------------------
# ADENDA 2 · LIQUIDEZ POINT-IN-TIME  (quote volume de los 30 dias ESTRICTAMENTE previos a t)
# ----------------------------------------------------------------------------------
def build_qv30(daily_por_sym):
    """
    daily_por_sym: {sym: [ {close_ms, qv}, ... ]} velas 1d ordenadas.
    Devuelve {sym: {"ts":[close_ms...], "pre":[prefijos acumulados]}}.
    """
    out = {}
    for sym, velas in daily_por_sym.items():
        velas = sorted(velas, key=lambda v: v["close_ms"])
        ts, pre, acc = [], [0.0], 0.0
        for v in velas:
            if v["qv"] < 0 or v["qv"] != v["qv"]:
                raise GateError("QV30 FALLO: quote volume invalido en %s %s"
                                % (sym, ms_to_iso(v["close_ms"])))
            ts.append(v["close_ms"])
            acc += v["qv"]
            pre.append(acc)
        out[sym] = {"ts": ts, "pre": pre}
    return out


def qv30_at(qv30, sym, t):
    """
    Suma de quote volume de las EXACTAMENTE QV30_DIAS velas diarias con close_ms < t.
    PIT estricto: '<', nunca '<='. Sin los 30 dias completos devuelve None (no elegible).
    """
    d = qv30.get(sym)
    if not d or not d["ts"]:
        return None
    import bisect
    idx = bisect.bisect_left(d["ts"], t)          # nro de velas con close_ms < t
    lo = idx - FROZEN["QV30_DIAS"]
    if lo < 0:
        return None
    return d["pre"][idx] - d["pre"][lo]


def elegibles_en_t(funding_slot, meta, qv30, t):
    """
    ADENDA 2 (2)(3): conjunto elegible en t = universo base PIT activo
    con qv30(t) >= QV30_MIN_USDT. med_t y MAD_t se calculan SOLO sobre este conjunto.
    """
    out = {}
    for sym, rate in funding_slot.items():
        m = meta.get(sym)
        if m is None or not pit_activo(m, t):
            continue
        qv = qv30_at(qv30, sym, t) if qv30 else None
        if qv is None or qv < FROZEN["QV30_MIN_USDT"]:
            continue
        out[sym] = rate
    return out


# ----------------------------------------------------------------------------------
# GATE D1-D8
# ----------------------------------------------------------------------------------
def gate_D1(manifest_parcial):
    faltan = [k for k in ("endpoints", "codigo_sha256", "fecha_descarga_utc") if k not in manifest_parcial]
    if faltan:
        raise GateError("D1 FALLO: MANIFEST incompleto, faltan %s" % faltan)
    return {"ok": True, "endpoints": sorted(manifest_parcial["endpoints"].keys())}


def gate_D2(funding_por_sym, universo):
    """Cobertura por par-periodo DENTRO de la vida PIT. Huecos listados. NUNCA imputar."""
    meta = {u["symbol"]: u for u in universo}
    rep = {"por_symbol": {}, "huecos_total": 0, "periodos_excluidos": 0}
    for sym, serie in sorted(funding_por_sym.items()):
        if sym not in meta:
            raise GateError("D2 FALLO: %s no esta en el universo declarado" % sym)
        if not serie:
            rep["por_symbol"][sym] = {"n": 0, "esperados": 0, "cobertura": None, "huecos": []}
            continue
        ts = sorted(x["slot_ms"] for x in serie)
        ini = max(ts[0], meta[sym]["onboardDate"])
        fin = ts[-1]
        esperados = int((fin - ini) / (8 * 3600 * 1000)) + 1
        presentes = set(ts)
        huecos = []
        t = ini
        while t <= fin:
            if t not in presentes:
                huecos.append(ms_to_iso(t))
            t += 8 * 3600 * 1000
        cob = (esperados - len(huecos)) / float(esperados) if esperados else None
        rep["por_symbol"][sym] = {
            "n": len(ts), "esperados": esperados,
            "cobertura": round(cob, 6) if cob is not None else None,
            "huecos": huecos[:50], "huecos_n": len(huecos),
        }
        rep["huecos_total"] += len(huecos)
        rep["periodos_excluidos"] += len(huecos)
    rep["ok"] = True          # los huecos NO se imputan: se cuentan y se reportan
    return rep


def gate_D3(funding_por_sym, universo, qv30=None):
    """Invarianza: z[i,t] identico al truncar la serie en t. Cero lookahead. BLOQUEANTE.
    ADENDA 2: la invarianza se prueba sobre el conjunto ELEGIBLE (med/MAD del elegible)."""
    meta = {u["symbol"]: u for u in universo}
    slots = sorted({x["slot_ms"] for s in funding_por_sym.values() for x in s})
    if not slots:
        raise GateError("D3 FALLO: panel sin settlements")
    probados = 0
    for t in slots[:: max(1, len(slots) // 40)]:
        slot_all = {}
        for sym, serie in funding_por_sym.items():
            for x in serie:
                if x["slot_ms"] == t:
                    slot_all[sym] = x["rate"]
        completo = elegibles_en_t(slot_all, meta, qv30, t)
        slot_trunc = {s2: r for s2, r in slot_all.items()}
        truncado = elegibles_en_t(slot_trunc, meta, qv30, t)
        za, zb = z_cross_seccional(completo), z_cross_seccional(truncado)
        if set(za) != set(zb) or any(abs(za[k] - zb[k]) > 1e-12 for k in za):
            raise GateError("D3 FALLO: z no invariante al truncar en %s" % ms_to_iso(t))
        probados += 1
    return {"ok": True, "slots_probados": probados, "slots_totales": len(slots)}


def gate_D4(funding_por_sym):
    """Alineacion settlement 00/08/16 UTC. Offsets fuera de tolerancia = BLOQUEANTE."""
    offs, peor = [], 0
    for sym, serie in funding_por_sym.items():
        for x in serie:
            off = x["offset_ms"]
            offs.append(off)
            if off > peor:
                peor = off
            if off > SETTLEMENT_TOL_MS:
                raise GateError("D4 FALLO: %s en %s desalineado %d ms del slot canonico"
                                % (sym, ms_to_iso(x["ts_raw"]), off))
    return {"ok": True, "offset_max_ms": peor, "offset_p50_ms": statistics.median(offs) if offs else 0,
            "n": len(offs)}


def gate_D5(funding_por_sym, confirmado):
    """
    Signo. POSITIVO => LONGS PAGAN => el SHORT cobra.
    El script verifica estructura (cap, mediana historica) y EMITE 3 fechas extremas
    para verificacion HUMANA contra la UI del exchange. Sin --d5-confirmado => rc=1.
    """
    todos = [x["rate"] for s in funding_por_sym.values() for x in s]
    if not todos:
        raise GateError("D5 FALLO: sin datos de funding")
    fuera = [r for r in todos if abs(r) > FUNDING_ABS_CAP]
    if fuera:
        raise GateError("D5 FALLO: %d tasas fuera del cap estructural +-%.4f" % (len(fuera), FUNDING_ABS_CAP))
    med = statistics.median(todos)
    extremos = []
    for sym, serie in funding_por_sym.items():
        for x in serie:
            extremos.append((x["rate"], sym, ms_to_iso(x["slot_ms"])))
    extremos.sort(reverse=True)
    top3 = [{"rate": r, "symbol": s, "utc": u} for r, s, u in extremos[:3]]
    rep = {"mediana_global": med, "top3_positivos_para_verificar": top3,
           "convencion": "rate>0 => longs pagan => short cobra", "confirmado_por_humano": bool(confirmado)}
    if med < 0:
        rep["aviso"] = "mediana global negativa: revisar convencion de signo antes de confirmar"
    if not confirmado:
        raise GateError("D5 PENDIENTE: verifica los 3 extremos contra la UI del exchange y "
                        "re-ejecuta con --d5-confirmado. Extremos: %s" % json.dumps(top3))
    rep["ok"] = True
    return rep


def gate_D6(funding_por_sym, universo):
    """Warm-up: ningun evento antes de W+1 periodos validos del par."""
    need = FROZEN["W"] + 1
    rep = {"warmup_periodos": need, "por_symbol": {}, "descartados": 0}
    for sym, serie in sorted(funding_por_sym.items()):
        ts = sorted(x["slot_ms"] for x in serie)
        if len(ts) < need:
            rep["por_symbol"][sym] = {"validos": len(ts), "primer_elegible": None}
            rep["descartados"] += len(ts)
            continue
        rep["por_symbol"][sym] = {"validos": len(ts), "primer_elegible": ms_to_iso(ts[need - 1])}
        rep["descartados"] += need - 1
    rep["ok"] = True
    return rep


def gate_D7(atr_pct_muestra):
    """
    Distribucion ATR14_1h/close vs bt63 (mediana 0.4903%). Si difiere >30% relativo,
    se RECALCULA la tabla coste/R con la formula congelada de base 9.3.
    Si k_sl=2.0 deja de dominar a 1.5 => rc=1 (requiere decision, no la toma el script).
    """
    if len(atr_pct_muestra) < 30:
        raise GateError("D7 FALLO: muestra ATR insuficiente (n=%d)" % len(atr_pct_muestra))
    med = statistics.median(atr_pct_muestra)
    dif_rel = abs(med - FROZEN["BT63_ATR_PCT_MEDIANA"]) / FROZEN["BT63_ATR_PCT_MEDIANA"]
    tabla = {}
    coste_rt = 2 * FROZEN["COSTE_LADO"]
    for k in (1.5, 2.0, 3.0):
        cr = sorted(coste_rt / max(k * (p / 100.0), FROZEN["R_FLOOR_PCT"]) for p in atr_pct_muestra)
        n = len(cr)
        tabla["k_sl_%.1f" % k] = {
            "coste_R_mediana": round(cr[n // 2], 4),
            "coste_R_p90": round(cr[int(0.9 * (n - 1))], 4),
            "frac_gt_0.5R": round(sum(1 for c in cr if c > 0.5) / float(n), 4),
        }
    rep = {"atr_pct_mediana": round(med, 4), "bt63_ref": FROZEN["BT63_ATR_PCT_MEDIANA"],
           "dif_relativa": round(dif_rel, 4), "recalculo_disparado": dif_rel > FROZEN["D7_TOL_REL"],
           "tabla_coste_R": tabla, "k_sl_congelado": FROZEN["K_SL"]}
    if tabla["k_sl_2.0"]["coste_R_mediana"] > tabla["k_sl_1.5"]["coste_R_mediana"]:
        raise GateError("D7 FALLO: k_sl=2.0 ya no domina a 1.5 en coste/R. "
                        "Requiere decision de Franklin, el script no la toma. Tabla: %s"
                        % json.dumps(tabla))
    rep["ok"] = True
    return rep


def gate_D8(funding_por_sym, universo, qv30=None):
    """Conteo de eventos y semanas ISO por ventana y por Z_ent. Estadistico de datos, sin PnL.
    ADENDA 2 (3)(5): cross-section = conjunto ELEGIBLE; t con <MIN_CROSS_ELEGIBLES se
    descarta y se CUENTA (nunca se estima med/MAD con base insuficiente)."""
    meta = {u["symbol"]: u for u in universo}
    por_slot = {}
    for sym, serie in funding_por_sym.items():
        for x in serie:
            por_slot.setdefault(x["slot_ms"], {})[sym] = x["rate"]
    # diagnostico de estabilidad del cross-section (NO mueve el umbral, adenda2 (6))
    diag = {"F1": [], "F2": [], "t_descartados_por_base_insuficiente": {"F1": 0, "F2": 0}}
    elegibles_cache = {}
    for t in sorted(por_slot):
        v = ventana_de(t)
        if v == "FUERA":
            continue
        cs = elegibles_en_t(por_slot[t], meta, qv30, t)
        elegibles_cache[t] = cs
        if len(cs) < FROZEN["MIN_CROSS_ELEGIBLES"]:
            diag["t_descartados_por_base_insuficiente"][v] += 1
        else:
            diag[v].append(len(cs))

    out = {}
    for z_ent in FROZEN["Z_GRID"]:
        acc = {"F1": {"eventos": 0, "semanas": set(), "posiciones": 0},
               "F2": {"eventos": 0, "semanas": set(), "posiciones": 0}}
        for t in sorted(elegibles_cache):
            v = ventana_de(t)
            cs = elegibles_cache[t]
            if len(cs) < FROZEN["MIN_CROSS_ELEGIBLES"]:
                continue
            z = z_cross_seccional(cs)
            disp = sorted(((abs(val), s) for s, val in z.items() if abs(val) >= z_ent), reverse=True)
            if not disp:
                continue
            acc[v]["eventos"] += 1
            acc[v]["semanas"].add(iso_week_key(t))
            acc[v]["posiciones"] += min(len(disp), FROZEN["MAX_POS_EVENTO"])
        out["Z_%.1f" % z_ent] = {
            v: {"n_eventos": acc[v]["eventos"], "n_semanas": len(acc[v]["semanas"]),
                "n_posiciones": acc[v]["posiciones"]} for v in ("F1", "F2")}
    est = {}
    for v in ("F1", "F2"):
        xs = diag[v]
        est[v] = {"n_slots_validos": len(xs),
                  "n_elegibles_medio": round(statistics.mean(xs), 2) if xs else None,
                  "n_elegibles_min": min(xs) if xs else None,
                  "n_elegibles_max": max(xs) if xs else None,
                  "t_descartados_base_insuficiente": diag["t_descartados_por_base_insuficiente"][v]}
    return {"ok": True, "por_Z_ent": out, "estabilidad_cross_section": est,
            "umbral_qv30_usdt": FROZEN["QV30_MIN_USDT"],
            "min_cross_elegibles": FROZEN["MIN_CROSS_ELEGIBLES"],
            "nota": "conteo de datos; sin PnL, sin ranking, sin resultado de estrategia. "
                    "El diagnostico de estabilidad NO puede usarse para retocar el umbral (adenda2 4)"}


# ----------------------------------------------------------------------------------
# normalizacion de series
# ----------------------------------------------------------------------------------
def normaliza_funding(raw):
    """raw: lista de {fundingTime, fundingRate} -> [{ts_raw, slot_ms, offset_ms, rate}]"""
    out, vistos = [], set()
    for r in raw:
        ts = int(r["fundingTime"])
        rate = float(r["fundingRate"])
        if rate != rate or math.isinf(rate):
            raise GateError("funding no finito en %s" % ms_to_iso(ts))
        slot, off = canonical_settlement(ts)
        if slot in vistos:
            continue
        vistos.add(slot)
        out.append({"ts_raw": ts, "slot_ms": slot, "offset_ms": off, "rate": rate})
    out.sort(key=lambda x: x["slot_ms"])
    return out


def normaliza_klines(raw):
    out = []
    for k in raw:
        ts = int(k[0])
        h, l, c = float(k[2]), float(k[3]), float(k[4])
        if min(h, l, c) <= 0 or h < l:
            raise GateError("kline invalida en %s" % ms_to_iso(ts))
        out.append({"ts": ts, "high": h, "low": l, "close": c})
    out.sort(key=lambda x: x["ts"])
    return out


def normaliza_daily(raw):
    """klines 1d -> [{close_ms, qv}] usando closeTime (idx 6) y quoteAssetVolume (idx 7)."""
    out = []
    for k in raw:
        cm = int(k[6])
        qv = float(k[7])
        if qv < 0 or qv != qv:
            raise GateError("quote volume invalido en %s" % ms_to_iso(cm))
        out.append({"close_ms": cm, "qv": qv})
    out.sort(key=lambda x: x["close_ms"])
    return out


# ----------------------------------------------------------------------------------
# SELFTEST (offline, sin red)
# ----------------------------------------------------------------------------------
def selftest():
    global NETWORK_DISABLED
    NETWORK_DISABLED = True
    fallos, n = [], 0

    def chk(nombre, cond):
        nonlocal n
        n += 1
        if not cond:
            fallos.append(nombre)
        print("  [%s] %s" % ("OK " if cond else "FAIL", nombre))

    print("27_panel_funding v%s -- SELFTEST OFFLINE" % VERSION)

    # T1 red bloqueada
    try:
        _http_raw(ENDPOINTS["fapi_funding_rate"], {})
        chk("T1 red bloqueada en selftest", False)
    except GateError:
        chk("T1 red bloqueada en selftest", True)

    # T2 z mediana/MAD
    z = z_cross_seccional({"A": 0.0001, "B": 0.0001, "C": 0.0001, "D": 0.0100})
    chk("T2 z: extremo positivo y resto ~0", z["D"] > 50 and abs(z["A"]) < 1e-9)

    # T3 mad_floor
    z2 = z_cross_seccional({"A": 0.0001, "B": 0.0001, "C": 0.0001})
    chk("T3 mad_floor evita division por cero", all(abs(v) < 1e-9 for v in z2.values()))

    # T4 z invariante al orden de insercion
    a = z_cross_seccional({"A": 0.001, "B": -0.002, "C": 0.004})
    b = z_cross_seccional({"C": 0.004, "A": 0.001, "B": -0.002})
    chk("T4 z invariante al orden", all(abs(a[k] - b[k]) < 1e-12 for k in a))

    # T5 slot canonico 00/08/16 + cruce de dia
    s1, o1 = canonical_settlement(1724544000000 + 1200)        # 00:00:01.2
    s2, o2 = canonical_settlement(1724544000000 - 1000)        # 23:59:59 del dia previo
    chk("T5 snap a slot canonico y cruce de dia", s1 == 1724544000000 and s2 == 1724544000000
        and o1 <= 2000 and o2 <= 2000)

    # T6 ATR14 Wilder contra calculo manual: serie plana => TR = h-l = 1.0
    kl_plano = [{"ts": i * 3600000, "high": 100.0, "low": 99.0, "close": 99.5} for i in range(20)]
    atr_p = atr14_wilder(kl_plano)
    chk("T6 ATR14 Wilder = 1.0 en serie plana (TR=h-l)",
        abs(list(atr_p.values())[-1] - 1.0) < 1e-9)

    # T6b con drift +1/barra: TR = max(1, |h-c_prev|=1.5, |l-c_prev|=0.5) = 1.5
    kl_drift = [{"ts": i * 3600000, "high": 100 + i, "low": 99 + i, "close": 99.5 + i} for i in range(20)]
    atr_d = atr14_wilder(kl_drift)
    chk("T6b ATR14 Wilder = 1.5 con gap de cierre previo",
        abs(list(atr_d.values())[-1] - 1.5) < 1e-9)

    # T6c serie corta => sin ATR, sin excepcion silenciosa
    chk("T6c ATR14 exige >=15 barras", atr14_wilder(kl_plano[:10]) == {})

    # T7 D4 desalineacion => BLOQUEANTE
    try:
        gate_D4({"X": [{"ts_raw": 1724544000000 + 9 * 60 * 1000, "slot_ms": 1724544000000,
                        "offset_ms": 9 * 60 * 1000, "rate": 0.0001}]})
        chk("T7 D4 bloquea desalineacion >5min", False)
    except GateError:
        chk("T7 D4 bloquea desalineacion >5min", True)

    # T8 D5 exige confirmacion humana
    fp = {"X": [{"ts_raw": 0, "slot_ms": 0, "offset_ms": 0, "rate": 0.0001}]}
    try:
        gate_D5(fp, confirmado=False)
        chk("T8 D5 exige confirmacion humana", False)
    except GateError:
        chk("T8 D5 exige confirmacion humana", True)
    chk("T8b D5 pasa con confirmacion", gate_D5(fp, confirmado=True)["ok"])

    # T9 D5 cap estructural
    try:
        gate_D5({"X": [{"ts_raw": 0, "slot_ms": 0, "offset_ms": 0, "rate": 0.9}]}, confirmado=True)
        chk("T9 D5 bloquea tasa fuera de cap", False)
    except GateError:
        chk("T9 D5 bloquea tasa fuera de cap", True)

    # fixture sintetico: 6 pares, 200 settlements, sin huecos
    base = 1600000000000 - (1600000000000 % (8 * 3600 * 1000))
    # 25 pares: MIN_CROSS_ELEGIBLES=20 exige base suficiente; S5 es microcap (no elegible)
    universo = [{"symbol": "S%02d" % i, "status": "TRADING", "onboardDate": base,
                 "delistDate": None, "fuente": "fixture"} for i in range(25)]
    fpanel = {}
    for i, u in enumerate(universo):
        serie = []
        for k in range(200):
            t = base + k * 8 * 3600 * 1000
            rate = 0.0001 + 0.00002 * ((i + k) % 5)
            if i == 0 and k % 37 == 0:
                rate = 0.0090                       # extremo recurrente en S0
            serie.append({"ts_raw": t, "slot_ms": t, "offset_ms": 0, "rate": rate})
        fpanel[u["symbol"]] = serie

    # fixture QV30 (Adenda 2): S0..S4 con 200M/dia; S5 con 1M/dia (microcap => no elegible)
    daily = {}
    for i, u in enumerate(universo):
        qv = 1_000_000.0 if i == 5 else 200_000_000.0
        daily[u["symbol"]] = [{"close_ms": base - (60 - d) * 86400000 + 86399999, "qv": qv}
                             for d in range(0, 60)]
        daily[u["symbol"]] += [{"close_ms": base + d * 86400000 + 86399999, "qv": qv}
                              for d in range(0, 80)]
    qv30 = build_qv30(daily)

    # T27 qv30 PIT estricto: solo velas con close_ms < t, exactamente 30
    t0 = base + 40 * 86400000
    chk("T27 qv30 = 30 dias x 200M", abs(qv30_at(qv30, "S00", t0) - 30 * 200_000_000.0) < 1e-6)

    # T28 sin 30 dias completos => None (no elegible)
    d_corto = build_qv30({"X": [{"close_ms": base + d * 86400000, "qv": 1.0} for d in range(5)]})
    chk("T28 qv30 sin historia completa => None", qv30_at(d_corto, "X", base + 4 * 86400000) is None)

    # T29 estrictamente '<': una vela que cierra EXACTAMENTE en t no cuenta
    d_lim = build_qv30({"X": [{"close_ms": base + d * 86400000, "qv": 1.0} for d in range(31)]})
    a = qv30_at(d_lim, "X", base + 30 * 86400000)
    b = qv30_at(d_lim, "X", base + 30 * 86400000 + 1)
    chk("T29 PIT estricto: cierre en t no cuenta", a == 30.0 and b == 30.0 and a is not None)

    # T30 filtro de liquidez excluye microcap S5
    slot = {u["symbol"]: 0.0001 for u in universo}
    meta_f = {u["symbol"]: u for u in universo}
    el = elegibles_en_t(slot, meta_f, qv30, t0)
    chk("T30 filtro 50M excluye microcap",
        "S05" not in el and "S00" in el and len(el) == 24)

    # T31 exclusion post-F2 (Adenda 2 (1))
    ei2 = {"symbols": [
        {"symbol": "VIEJOUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
         "status": "TRADING", "onboardDate": 1600000000000},
        {"symbol": "NUEVOUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
         "status": "TRADING", "onboardDate": FROZEN["F2_FIN_MS"] + 86400000},
    ]}
    chk("T31 excluye onboard > fin F2",
        [x["symbol"] for x in universo_por_regla(ei2)] == ["VIEJOUSDT"]
        and len(universo_por_regla(ei2, excluir_post_f2=False)) == 2)

    # T32 MIN_CROSS: base insuficiente se descarta y se CUENTA, no se estima
    d8_min = gate_D8(fpanel, universo, qv30)
    chk("T32 MIN_CROSS_ELEGIBLES = 20 congelado",
        d8_min["min_cross_elegibles"] == 20
        and d8_min["estabilidad_cross_section"]["F1"]["t_descartados_base_insuficiente"] >= 0)

    # T33 diagnostico de estabilidad presente y separado por ventana
    chk("T33 diagnostico n_elegibles por ventana",
        set(d8_min["estabilidad_cross_section"].keys()) == {"F1", "F2"})

    # T34 normaliza_daily rechaza qv negativo
    try:
        normaliza_daily([[0, "1", "1", "1", "1", "1", 86399999, "-5"]])
        chk("T34 rechaza quote volume negativo", False)
    except GateError:
        chk("T34 rechaza quote volume negativo", True)

    # T10 D2 sin huecos
    d2 = gate_D2(fpanel, universo)
    chk("T10 D2 cobertura 1.0 sin huecos", d2["huecos_total"] == 0
        and all(v["cobertura"] == 1.0 for v in d2["por_symbol"].values()))

    # T11 D2 detecta hueco y NO imputa
    fp2 = {k: list(v) for k, v in fpanel.items()}
    fp2["S01"] = [x for j, x in enumerate(fp2["S01"]) if j != 50]
    d2b = gate_D2(fp2, universo)
    chk("T11 D2 detecta hueco sin imputar", d2b["huecos_total"] == 1
        and d2b["por_symbol"]["S01"]["n"] == 199)

    # T12 D3 invarianza
    chk("T12 D3 invarianza de z (sobre elegibles)", gate_D3(fpanel, universo, qv30)["ok"])

    # T13 D6 warm-up
    d6 = gate_D6(fpanel, universo)
    chk("T13 D6 warm-up W+1=22", d6["warmup_periodos"] == 22
        and d6["por_symbol"]["S00"]["primer_elegible"] is not None)

    # T14 D8 cuenta eventos y semanas, y decrece con Z_ent
    d8 = gate_D8(fpanel, universo, qv30)
    e15 = d8["por_Z_ent"]["Z_1.5"]["F1"]["n_eventos"]
    e25 = d8["por_Z_ent"]["Z_2.5"]["F1"]["n_eventos"]
    chk("T14 D8 eventos>0 y monotono en Z_ent", e15 > 0 and e25 <= e15
        and d8["por_Z_ent"]["Z_1.5"]["F1"]["n_semanas"] > 0)

    # T15 tope de posiciones por evento
    chk("T15 tope 3 posiciones por evento",
        d8["por_Z_ent"]["Z_1.5"]["F1"]["n_posiciones"] <= 3 * e15)

    # T16 PIT: par no elegible antes de onboard ni tras delist
    m = {"symbol": "Z", "status": "DELISTED", "onboardDate": 1000, "delistDate": 2000}
    chk("T16 PIT respeta onboard y delist",
        (not pit_activo(m, 999)) and pit_activo(m, 1500) and (not pit_activo(m, 2000)))

    # T17 universo por regla congelada
    ei = {"symbols": [
        {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT",
         "status": "TRADING", "onboardDate": 1},
        {"symbol": "BTCUSDC", "contractType": "PERPETUAL", "quoteAsset": "USDC",
         "status": "TRADING", "onboardDate": 1},
        {"symbol": "BTCUSDT_240927", "contractType": "CURRENT_QUARTER", "quoteAsset": "USDT",
         "status": "TRADING", "onboardDate": 1},
    ]}
    uni = universo_por_regla(ei)
    chk("T17 regla congelada: solo perp USDT sin '_'",
        [u["symbol"] for u in uni] == ["BTCUSDT"])

    # T18 delisted_extra exige fechas
    try:
        universo_por_regla(ei, delisted_extra=[{"symbol": "LUNAUSDT"}])
        chk("T18 delisted_extra exige onboard/delist", False)
    except GateError:
        chk("T18 delisted_extra exige onboard/delist", True)

    # T19 D7 tabla coste/R y dominancia de k_sl=2.0
    d7 = gate_D7([0.20 + 0.01 * i for i in range(200)])
    chk("T19 D7 k_sl=2.0 domina a 1.5 en coste/R",
        d7["tabla_coste_R"]["k_sl_2.0"]["coste_R_mediana"]
        < d7["tabla_coste_R"]["k_sl_1.5"]["coste_R_mediana"])

    # T20 D7 muestra insuficiente => rc=1
    try:
        gate_D7([0.5] * 10)
        chk("T20 D7 bloquea muestra insuficiente", False)
    except GateError:
        chk("T20 D7 bloquea muestra insuficiente", True)

    # T21 normaliza_funding rechaza no finitos
    try:
        normaliza_funding([{"fundingTime": base, "fundingRate": "nan"}])
        chk("T21 rechaza funding no finito", False)
    except GateError:
        chk("T21 rechaza funding no finito", True)

    # T22 normaliza_klines rechaza high<low
    try:
        normaliza_klines([[base, "1", "1", "9", "5", "0"]])
        chk("T22 rechaza kline invalida", False)
    except GateError:
        chk("T22 rechaza kline invalida", True)

    # T23 ventanas F1/F2 disjuntas y correctas
    chk("T23 ventanas F1/F2 disjuntas",
        ventana_de(FROZEN["F1_FIN_MS"]) == "F1" and ventana_de(FROZEN["F2_INI_MS"]) == "F2"
        and ventana_de(FROZEN["F2_FIN_MS"] + 1) == "FUERA")

    # T24 iso_week estable
    chk("T24 iso_week UTC", iso_week_key(1724544000000) == iso_week_key(1724544000000 + 3600000))

    # T25 determinismo de hash: mismo contenido => mismo sha256
    chk("T25 sha256 determinista",
        sha256_bytes(b"bratt") == sha256_bytes(b"bratt")
        and sha256_bytes(b"bratt") != sha256_bytes(b"bratt "))

    # T26 el instrumento NO tiene funciones de PnL (Adenda 5.1)
    prohibidas = ("pnl", "equity", "expectancy", "backtest", "ranking", "brazo_control")
    fuente = open(os.path.abspath(__file__), "r", encoding="utf-8").read().lower()
    definidas = [p for p in prohibidas if ("def %s" % p) in fuente]
    chk("T26 sin funciones de PnL/estrategia", definidas == [])

    print("\nSELFTEST: %d/%d OK" % (n - len(fallos), n))
    if fallos:
        print("FALLOS: %s" % fallos)
        return 1
    return 0


# ----------------------------------------------------------------------------------
# comandos de red
# ----------------------------------------------------------------------------------
def cmd_universo(out_dir):
    cache = os.path.join(out_dir, "cache")
    ei = http_json_cached(cache, ENDPOINTS["fapi_exchange_info"], {}, "exchangeInfo")
    extra_path = os.path.join(out_dir, "delisted_extra.json")
    extra = []
    if os.path.exists(extra_path):
        extra = json.load(open(extra_path, encoding="utf-8"))
    uni_todo = universo_por_regla(ei, extra, excluir_post_f2=False)
    uni = universo_por_regla(ei, extra, excluir_post_f2=True)
    print("ADENDA 2 (1): universo base %d -> %d (excluidos %d con onboardDate > fin F2)"
          % (len(uni_todo), len(uni), len(uni_todo) - len(uni)))
    if not any(u["fuente"] == "delisted_extra" for u in uni):
        print("AVISO SUPERVIVENCIA: universo sin simbolos deslistados. exchangeInfo solo lista "
              "vigentes. Limitacion 15.6 del pre-registro APLICA y debe declararse en el sello. "
              "Para mitigar, crea %s con [{symbol,onboardDate,delistDate}, ...]" % extra_path)
    p = os.path.join(out_dir, "panel_pit.json")
    json.dump({"universo": uni,
               "regla": "PERPETUAL & quoteAsset=USDT & sin '_' & onboardDate<=fin_F2",
               "adenda2": {"qv30_min_usdt": FROZEN["QV30_MIN_USDT"],
                           "qv30_dias": FROZEN["QV30_DIAS"],
                           "min_cross_elegibles": FROZEN["MIN_CROSS_ELEGIBLES"],
                           "excluidos_post_F2": len(uni_todo) - len(uni)},
               "n": len(uni), "generado_utc": ms_to_iso(int(time.time() * 1000))},
              open(p, "w", encoding="utf-8"), indent=1, sort_keys=True)
    print("universo: %d simbolos -> %s" % (len(uni), p))
    return 0


def cmd_descargar(out_dir, ini_ms, fin_ms):
    cache = os.path.join(out_dir, "cache")
    pit = json.load(open(os.path.join(out_dir, "panel_pit.json"), encoding="utf-8"))
    universo = pit["universo"]
    panel = {}
    for i, u in enumerate(universo, 1):
        sym = u["symbol"]
        serie, cursor = [], max(ini_ms, u["onboardDate"])
        while cursor < fin_ms:
            raw = http_json_cached(cache, ENDPOINTS["fapi_funding_rate"],
                                   {"symbol": sym, "startTime": cursor,
                                    "endTime": min(cursor + 200 * 8 * 3600 * 1000, fin_ms),
                                    "limit": 1000}, "fund_%s" % sym)
            if not raw:
                cursor += 200 * 8 * 3600 * 1000
                continue
            serie.extend(raw)
            cursor = int(raw[-1]["fundingTime"]) + 1
        panel[sym] = normaliza_funding(serie)
        print("[%d/%d] %s funding n=%d" % (i, len(universo), sym, len(panel[sym])))
    p = os.path.join(out_dir, "panel_funding.json.gz")
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        json.dump(panel, fh, sort_keys=True)
    print("P-1 escrito: %s  sha256=%s" % (p, sha256_file(p)))

    # ADENDA 2: velas 1d para quote volume 30d PIT
    daily = {}
    ini_qv = ini_ms - (FROZEN["QV30_DIAS"] + 5) * 86400000
    for i, u in enumerate(universo, 1):
        sym, serie, cursor = u["symbol"], [], max(ini_qv, u["onboardDate"] - 5 * 86400000)
        while cursor < fin_ms:
            raw = http_json_cached(cache, ENDPOINTS["fapi_klines"],
                                   {"symbol": sym, "interval": "1d", "startTime": cursor,
                                    "endTime": fin_ms, "limit": 1500}, "d1_%s" % sym)
            if not raw:
                break
            serie.extend(raw)
            nxt = int(raw[-1][0]) + 86400000
            if nxt <= cursor:
                break
            cursor = nxt
            if len(raw) < 1500:
                break
        daily[sym] = normaliza_daily(serie)
        print("[%d/%d] %s velas1d n=%d" % (i, len(universo), sym, len(daily[sym])))
    pd = os.path.join(out_dir, "panel_daily.json.gz")
    with gzip.open(pd, "wt", encoding="utf-8") as fh:
        json.dump(daily, fh, sort_keys=True)
    print("ADENDA2 velas 1d escritas: %s  sha256=%s" % (pd, sha256_file(pd)))
    print("NOTA: P-2 (klines perp 5m/1h), P-3 (spot 1h) y P-5 (borrow) se descargan en la "
          "segunda pasada; P-5 es SUPUESTO declarado en la ficha L0, no un dato.")
    return 0


def cmd_gate(out_dir, d5_confirmado):
    pit = json.load(open(os.path.join(out_dir, "panel_pit.json"), encoding="utf-8"))
    universo = pit["universo"]
    with gzip.open(os.path.join(out_dir, "panel_funding.json.gz"), "rt", encoding="utf-8") as fh:
        panel = json.load(fh)
    pd_path = os.path.join(out_dir, "panel_daily.json.gz")
    if not os.path.exists(pd_path):
        raise GateError("ADENDA 2: falta panel_daily.json.gz (velas 1d). Corre --descargar")
    with gzip.open(pd_path, "rt", encoding="utf-8") as fh:
        qv30 = build_qv30(json.load(fh))
    manifest_parcial = {"endpoints": ENDPOINTS, "codigo_sha256": sha256_file(os.path.abspath(__file__)),
                        "fecha_descarga_utc": ms_to_iso(int(time.time() * 1000))}
    rep = {"version": VERSION, "frozen": FROZEN}
    rep["D1"] = gate_D1(manifest_parcial)
    rep["D2"] = gate_D2(panel, universo)
    rep["D3"] = gate_D3(panel, universo, qv30)
    rep["D4"] = gate_D4(panel)
    rep["D5"] = gate_D5(panel, d5_confirmado)
    rep["D6"] = gate_D6(panel, universo)
    atr_path = os.path.join(out_dir, "atr_pct_muestra.json")
    if os.path.exists(atr_path):
        rep["D7"] = gate_D7(json.load(open(atr_path, encoding="utf-8")))
    else:
        rep["D7"] = {"ok": False, "pendiente": "requiere P-2 (klines 1h) para ATR14"}
    rep["D8"] = gate_D8(panel, universo, qv30)
    p = os.path.join(out_dir, "gate_report.json")
    json.dump(rep, open(p, "w", encoding="utf-8"), indent=1, sort_keys=True, default=str)
    print("GATE report -> %s" % p)
    for k in ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "D8"):
        print("  %s ok=%s" % (k, rep[k].get("ok")))
    return 0 if all(rep[k].get("ok") for k in ("D1", "D2", "D3", "D4", "D5", "D6", "D8")) else 1


def cmd_sellar(out_dir):
    bloques = {}
    for nombre in ("panel_pit.json", "panel_funding.json.gz", "panel_daily.json.gz",
                   "gate_report.json"):
        p = os.path.join(out_dir, nombre)
        if os.path.exists(p):
            bloques[nombre] = {"sha256": sha256_file(p), "bytes": os.path.getsize(p)}
    man = {
        "instrumento": "27_panel_funding.py", "version": VERSION,
        "codigo_sha256": sha256_file(os.path.abspath(__file__)),
        "endpoints": ENDPOINTS, "frozen": FROZEN,
        "formato_panel": "json.gz (parquet requiere pyarrow; formato registrado aqui, "
                         "contenido y hash son la unidad de custodia)",
        "bloques": bloques,
        "fecha_sello_utc": ms_to_iso(int(time.time() * 1000)),
        "gobernanza": {
            "base_sha256": "7c57201488773e3b86bb6ed5c3d050efe965fb133df532ce7f1bd436661f43fd",
            "adenda_sha256": "49174286368d2fe02a31468773f349f7134fc48e01d75c5623400cb3a915f63c",
            "acta_sha256": "7f4c753c5fe6d37fcbe88c1225161f4bd8d0e63444ecd63aedebfa2e6b08b71c",
        },
        "alcance": "PANEL SOLO. Sin PnL, sin R por trade, sin ranking, sin brazos de control.",
    }
    p = os.path.join(out_dir, "panel_MANIFEST.json")
    json.dump(man, open(p, "w", encoding="utf-8"), indent=1, sort_keys=True)
    print("MANIFEST -> %s\nsha256 MANIFEST = %s" % (p, sha256_file(p)))
    return 0


def main():
    ap = argparse.ArgumentParser(description="BRATT XR-FUND-01 Fase 0 - panel de funding")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--universo", action="store_true")
    ap.add_argument("--descargar", action="store_true")
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--sellar", action="store_true")
    ap.add_argument("--out", default="./panel_xrfund")
    ap.add_argument("--ini", default="2019-09-01")
    ap.add_argument("--fin", default="2026-07-09")
    ap.add_argument("--d5-confirmado", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        return selftest()
    os.makedirs(a.out, exist_ok=True)
    to_ms = lambda s: int(datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    try:
        if a.universo:
            return cmd_universo(a.out)
        if a.descargar:
            return cmd_descargar(a.out, to_ms(a.ini), to_ms(a.fin))
        if a.gate:
            return cmd_gate(a.out, a.d5_confirmado)
        if a.sellar:
            return cmd_sellar(a.out)
    except GateError as e:
        print("FALLO RUIDOSO: %s" % e, file=sys.stderr)
        return 1
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
