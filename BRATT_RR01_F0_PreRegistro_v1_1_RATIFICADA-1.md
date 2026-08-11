# BRATT · RR-01-F0 · Pre-Registro v1.1 — RATIFICADA
**Fecha:** 07-ago-2026 · **Autoridad:** este chat (único con autoridad de sello)
**Frase literal de ratificación (Franklin, verbatim):** "Se ratifica"
**Contexto:** ratificada tras dos contra-auditorías externas convergentes (rol auditor, sin autoridad de sello). El matiz del segundo auditor (pre-declarar distribuciones) se incorporó ANTES del primer dato.

---

## 1. Objeto

Fase 0 (feasibility) de la fuente externa de señales "RR" (Círculo privado de X), vía reenvío manual de Franklin a un bot Telegram dedicado. **Medición pura: $0, cero claves de trading, cero órdenes. M3 intacto por construcción.**

- **OBJ-A (primario):** ¿la fuente tiene cadencia y completitud suficientes para justificar una Fase 1 de medición de expectancy?
- **OBJ-B (secundario, descriptivo):** caracterizar la lógica intrínseca de RR (dónde entra, cómo coloca stops y targets, en qué régimen señala) con el **mismo vector de features** ya usado internamente (14b / v6 / H-HUMANO), para comparación manzanas-con-manzanas.

## 2. Gate F0 (pre-declarado)

| Parámetro | Valor |
|---|---|
| Ventana | **21 días desde la señal #1 registrada** |
| Umbral | **PASA si ≥9 señales COMPLETAS** |
| COMPLETA | sym + dirección (LONG/SHORT) + Entry + SL + ≥1 TP, **confirmadas por humano** (/set corrige, /ok confirma) |
| Racional | ≥3/sem sostenidas → n=30 alcanzable en ~10 semanas; menos = Fase 1 inviable en tiempo razonable (patrón PM-ARB) |

**Desenlaces:**
- **PASA →** se redacta ficha RR-01 Fase 1 (medición de E[R] neta con coste 0,1R, pre-registro propio, activable solo con slot post-lectura FUT). Además se emite el informe DOC (§4).
- **NO PASA →** RR-01 se archiva con memo. El informe DOC igual se emite con lo acumulado (aprendizaje residual).

## 3. Módulo DOC (OBJ-B) — instrumentación

**19b_rr_enrich.py** (batch, checklist de jueves o a demanda). Fuente: **klines públicas** de Binance vía ccxt sin claves (futuros con fallback spot).

**Vector por señal:** px_ref · dist_entry% · estilo de entrada · SL% · SL×ATR14 · TP1/2/3 en R · ADX14 · ATR% · RSI14 · dist EMA20/EMA50 % · vol_z20.

**Convenciones (fijas):** TF 4h, período 14 — idénticas a 14_enrich_manual. Indicadores en la **vela 4h que contiene** el ts de la señal (misma convención que manual_trades, comparable 1:1). px_ref = close de la **vela anterior** (última cerrada, cero lookahead). ts_señal = ts_fwd si existe, si no ts_rx. Estilo: |dist|<0,15% = MERCADO; LONG bajo px_ref / SHORT sobre px_ref = PULLBACK; inverso = BREAKOUT. **MAE/MFE post-señal = Fase 1** (fuera de F0).

## 4. Análisis pre-declarado al cierre de ventana (anti-HARKing)

Solo estas cuatro distribuciones, comparadas contra v6.2 / v6 control / H-HUMANO donde aplique:

| # | Distribución | Estadístico |
|---|---|---|
| D1 | SL en ×ATR14 | mediana + IQR |
| D2 | TP1 en R | mediana + IQR |
| D3 | Señales con ADX≥25 | proporción |
| D4 | Distancia a EMA50 (%) | mediana + IQR |

**Cualquier otro corte es post-hoc y se etiqueta como tal.** Con n<30 todo resultado es DESCRIPTIVO. Cualquier "indicador RR que parezca servir" nace como **hipótesis candidata** que requiere su propia ficha con gate y validación out-of-sample para tocar v6.x. Nada entra por parecido.

## 5. Lo que esta ficha NO autoriza

Ninguna conexión privada a exchange · ninguna orden · ningún capital · ningún cambio de slots ni prioridades (guardián v3.1 → P-14 → E_A siguen primero) · ninguna incorporación de indicadores a bots sin ficha propia.

## 6. Instrumentos y custodias (sha256)

| Artefacto | Hash |
|---|---|
| 19_rr_tracker.py v0.2 (registro, 454 líneas) | bc6a071facc22d2670d28954c0f51fbc0288e150c862120ca4beb530a7a73ce1 |
| 19b_rr_enrich.py v0.1 (DOC, 302 líneas) | d8cdeb2c401135a1664e18d3ce9089eeae8b5767d11ef83e7ec683312bc4d28f |
| v0.1 histórico del tracker | 6c9ffd676df588d03cf8c51d3611079b5e7c8e1b773ef57975b2df8406e60547 |

**Despliegue:** después del guardián v3.1 (una transferencia a la vez). La ventana F0 arranca con la señal #1 registrada, no con el despliegue.

---
*Shadow, $0 en bots. Este pre-registro queda declarado antes del primer dato. No es asesoría financiera.*
