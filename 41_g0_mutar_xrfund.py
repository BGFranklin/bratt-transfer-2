#!/usr/bin/env python3
# ==============================================================================
# BRATT · 41_g0_mutar_xrfund.py — driver de mutación de G0 (XR-FUND-01)
# ------------------------------------------------------------------------------
# 26-ago-2026 · shadow · $0 · sin red · sin DB · NO SELLA (R-8)
#
# QUE HACE
#   Aplica UNA sola mutación derivada del acta corta de custodia XR-FUND-01
#   (sha256 5a847006…80a0d, CONGELADA 26-ago, pendiente de sello):
#       nodes["XR-FUND-01"].status : ACTIVA -> BLOQUEADA
#       indexes.activa            : ["XR-FUND-01"] -> []   (derivado)
#
# POR QUE BLOQUEADA Y NO DETENIDA
#   LIFECYCLES["hipotesis"] admite solo ACTIVA|STANDBY|CEMENTERIO|BLOQUEADA.
#   Un upsert con "DETENIDA" dispara ValueError en G0Node.__post_init__ (D-4,
#   falla RUIDOSO). DETENIDA es el estado DOCTRINAL (frase de sello y título del
#   acta); BLOQUEADA es el campo ejecutable. BLOQUEADA no implica refutación:
#   el brazo de señal nunca se evaluó (memo doble-rotura §6.1).
#
# DISCIPLINA (idéntica a 39_g0_mutar_20260826.py)
#   - 38_g0_memory_graph_f0_v0_3.py queda BYTE-IDENTICO. Solo API pública.
#   - SRC = g0_20260826.json. NO el 22b. NO re-correr 39 (39 no es idempotente:
#     add_edge siempre appendea, re-correrlo duplicaría aristas).
#   - CERO add_edge. Este driver solo hace upsert. Por eso SI es idempotente.
#   - Preserva power/metrics/tags del nodo existente: reconstruirlo desde cero
#     perdería el bloque de detectabilidad (deff/icc/sd/edge_plausible).
#   - Precondiciones verificadas CONTRA EL DESTINO antes de mutar. Fail-closed.
#
# NO SE EJECUTA HASTA LA FRASE DE SELLO DE FRANKLIN.
#   Sin flags: no hace nada y explica. `--selftest`: pruebas sobre fixture.
#   `--run --date YYYY-MM-DD`: mutación real (solo post-sello).
# ==============================================================================

import json
import os
import sys
from importlib import import_module

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ".")

g0 = import_module("38_g0_memory_graph_f0_v0_3")
ResearchMemoryGraph = g0.ResearchMemoryGraph
G0Node = g0.G0Node

# --- Constantes de custodia (64 hex completos, D-3) ---------------------------
SRC_ESPERADO = "g0_20260826.json"

ACTA_XRFUND_G0 = "5a84700666c6f40c566e233a2ae0f6e09b0d25365a5b0f44d09de4efe0e80a0d"
MEMO_DOBLEROTURA = "118253014576d8f193c59ed86437c4237fdee84a90add81f9916760e4b622e67"
PROBE_INSTRUMENTO = "da9b3e4aff41aa0e88beee1bceef898e859f5444b7a44a4d5771a1127c284b8c"

NODO = "XR-FUND-01"
STATUS_ANTES = "ACTIVA"
STATUS_DESPUES = "BLOQUEADA"          # NUNCA "DETENIDA" (D-4)

SUMMARY_NUEVO = (
    "DETENIDA por diseno de senal, conforme memo doble-rotura 23-ago §6.1 "
    "(acta SELLADA 2026-08-23T05:02:07Z). Campo G0 = BLOQUEADA por mapeo de "
    "ciclo de vida: el instrumento no admite 'DETENIDA'. NO es refutacion de "
    "edge: el brazo de senal nunca se evaluo y la separacion quedo integra. "
    "Objeto z cross-seccional refutado como MEDIBLE en el universo de 480 "
    "(masa modal MAD==0 en 17,5%; saturacion del tope anula el grid, k efectivo=1). "
    "Via A (floor por tick) RETRACTADA por evidencia. Via D necesaria pero "
    "insuficiente. Via C (rate absoluto vs cap) NOMBRADA y DIFERIDA, NO sellada. "
    "Ficha C limpia solo con universo + colector + Filtro 0; no para llenar "
    "vacancia de linea primaria. Harvesting NO se reanuda. Panel de 480 simbolos "
    "Fase 0 permanece en custodia, integro."
)

TAGS_NUEVOS = ["detenida_por_diseno_de_senal", "no_refutada",
               "objeto_no_medible", "archivo_vivo"]


def mutar(src_path: str, dst_path: str, snapshot_date: str,
          verificar_nombre_src: bool = True) -> dict:
    """Aplica la mutación y escribe dst. Devuelve el dict escrito.

    Fail-closed: si cualquier precondición no se cumple, levanta y NO escribe.
    """
    if verificar_nombre_src and os.path.basename(src_path) != SRC_ESPERADO:
        raise ValueError(
            f"SRC debe ser {SRC_ESPERADO!r} (salida de 39, ya corrido), "
            f"recibido {os.path.basename(src_path)!r}. El 22b es STALE y "
            f"39 no es idempotente: no se re-corre.")

    with open(src_path, encoding="utf-8") as f:
        data = json.load(f)

    # from_dict re-verifica content_sha256: si el SRC fue alterado, revienta.
    G = ResearchMemoryGraph.from_dict(data)
    sha_previo = data.get("content_sha256", "")

    # ---- PRECONDICIONES CONTRA EL DESTINO (no contra memoria) ---------------
    if NODO not in G.nodes:
        raise ValueError(f"precondicion: {NODO} no existe en {src_path}")
    prev = G.nodes[NODO]
    if prev.status != STATUS_ANTES:
        raise ValueError(
            f"precondicion: {NODO}.status == {prev.status!r}, "
            f"se esperaba {STATUS_ANTES!r}. Snapshot equivocado o ya mutado.")
    activa_antes = G.list_active()
    if activa_antes != [NODO]:
        raise ValueError(
            f"precondicion: indexes.activa == {activa_antes!r}, "
            f"se esperaba ['{NODO}']. No mutar a ciegas.")

    n_edges_antes = len(G.edges)

    # ---- MUTACION: upsert preservando power/metrics -------------------------
    G.upsert_node(G0Node(
        node_id=NODO,
        node_type=prev.node_type,
        status=STATUS_DESPUES,
        title=prev.title,
        summary=SUMMARY_NUEVO,
        metrics=dict(prev.metrics),
        hashes={**prev.hashes,
                "acta_custodia_g0": ACTA_XRFUND_G0,
                "memo_doble_rotura": MEMO_DOBLEROTURA,
                "probe_instrumento": PROBE_INSTRUMENTO},
        power=dict(prev.power),          # detectabilidad preservada
        tags=sorted(set(prev.tags) | set(TAGS_NUEVOS)),
    ))

    G.derived_from.update({"acta_xrfund_g0_detenida_20260826": ACTA_XRFUND_G0})
    G.snapshot_date = snapshot_date      # parte de canonical(): antes de hashear

    if len(G.edges) != n_edges_antes:
        raise AssertionError("este driver no agrega aristas")

    out = G.to_dict()
    with open(dst_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)

    # ---- ROUND-TRIP REAL A DISCO (D-5.2 / D-6) -----------------------------
    with open(dst_path, encoding="utf-8") as f:
        back = json.load(f)
    G2 = ResearchMemoryGraph.from_dict(back)
    if G2.content_sha256() != out["content_sha256"]:
        raise AssertionError("ROUND-TRIP FALLIDO")

    # ---- VERIFICACION CONTRA EL DESTINO, LEIDO DEL DISCO -------------------
    if back["nodes"][NODO]["status"] != STATUS_DESPUES:
        raise AssertionError(f"status en disco != {STATUS_DESPUES}")
    if back["indexes"]["activa"] != []:
        raise AssertionError(f"activa en disco != [] -> {back['indexes']['activa']}")
    if NODO not in back["indexes"]["bloqueada"]:
        raise AssertionError(f"{NODO} no aparece en indexes.bloqueada")
    if back["indexes"]["sin_clasificar"] != []:
        raise AssertionError("sin_clasificar no vacio: hay un bug")
    if back["nodes"][NODO]["power"] != prev.power:
        raise AssertionError("power del nodo se perdio en el upsert")

    print(f"SRC  : {src_path}  (content_sha256 {sha_previo[:16]}…)")
    print(f"DST  : {dst_path}")
    print(f"nodos: {len(G2.nodes)} · aristas: {len(G2.edges)} (sin cambios)")
    print(f"content_sha256: {G2.content_sha256()}")
    print("round-trip a disco: OK")
    print(f"{NODO}: {STATUS_ANTES} -> {back['nodes'][NODO]['status']}")
    print("activas   :", back["indexes"]["activa"] or "(NINGUNA)")
    print("bloqueadas:", ", ".join(back["indexes"]["bloqueada"]))
    return out


# ==============================================================================
# SELFTEST — sobre fixture sintética. NO toca el SRC real.
# ==============================================================================
def _fixture(path: str) -> None:
    """Construye un G0 mínimo que reproduce la precondición del 26-ago:
    XR-FUND-01 ACTIVA y unico residente de indexes.activa."""
    G = ResearchMemoryGraph(name="fixture", snapshot_date="2026-08-26")
    G.upsert_node(G0Node("XR-FUND-01", "hipotesis", "ACTIVA", "XR-FUND-01 v2.0",
                         summary="Fase 0: panel de 480 simbolos en custodia.",
                         power={"cluster_unit": "semana ISO", "deff": 3.38,
                                "edge_plausible": 0.15, "icc": 0.2479,
                                "sd": 0.9715, "via": "retrospectiva"},
                         tags=["funding"]))
    G.upsert_node(G0Node("RR-01", "hipotesis", "BLOQUEADA", "RR-01 F0",
                         summary="Ventana F0 anulada 26-ago."))
    G.upsert_node(G0Node("LAG-01-RETRO", "hipotesis", "BLOQUEADA",
                         "LAG-01-RETRO F0 v0.2"))
    d = G.to_dict()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1, sort_keys=True)


def selftest() -> int:
    import shutil
    import tempfile
    ok = fail = 0

    def chk(label, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"  OK   {label}")
        else:
            fail += 1
            print(f"  FAIL {label}")

    tmp = tempfile.mkdtemp(prefix="g041_")
    try:
        src = os.path.join(tmp, SRC_ESPERADO)
        dst = os.path.join(tmp, "g0_TEST.json")
        _fixture(src)

        print("\n[1] instrumento 38 v0.3 intacto y estados admitidos")
        chk("LIFECYCLES['hipotesis'] == {ACTIVA,STANDBY,CEMENTERIO,BLOQUEADA}",
            g0.LIFECYCLES["hipotesis"] ==
            {"ACTIVA", "STANDBY", "CEMENTERIO", "BLOQUEADA"})
        try:
            G0Node("X", "hipotesis", "DETENIDA", "t")
            chk("status 'DETENIDA' debe reventar (D-4)", False)
        except ValueError:
            chk("status 'DETENIDA' revienta con ValueError (D-4)", True)
        chk("STATUS_DESPUES es BLOQUEADA, no DETENIDA",
            STATUS_DESPUES == "BLOQUEADA")

        print("\n[2] hashes 64 hex minusculas (D-3)")
        for nom, h in (("acta", ACTA_XRFUND_G0), ("memo", MEMO_DOBLEROTURA),
                       ("probe", PROBE_INSTRUMENTO)):
            chk(f"{nom} 64 hex", bool(g0.HEX64.match(h)))

        print("\n[3] fixture: precondicion reproducida")
        pre = json.load(open(src, encoding="utf-8"))
        chk("fixture activa == ['XR-FUND-01']",
            pre["indexes"]["activa"] == ["XR-FUND-01"])

        print("\n[4] mutacion + round-trip a disco")
        out = mutar(src, dst, "2026-08-28")
        back = json.load(open(dst, encoding="utf-8"))
        chk("status en disco == BLOQUEADA",
            back["nodes"][NODO]["status"] == "BLOQUEADA")
        chk("indexes.activa == []", back["indexes"]["activa"] == [])
        chk("XR-FUND-01 en indexes.bloqueada",
            NODO in back["indexes"]["bloqueada"])
        chk("sin_clasificar vacio", back["indexes"]["sin_clasificar"] == [])
        chk("content_sha256 verifica tras releer",
            ResearchMemoryGraph.from_dict(back).content_sha256()
            == back["content_sha256"])
        chk("power preservado (deff 3.38)",
            back["nodes"][NODO]["power"].get("deff") == 3.38)
        chk("acta en hashes del nodo",
            back["nodes"][NODO]["hashes"].get("acta_custodia_g0")
            == ACTA_XRFUND_G0)
        chk("acta en derived_from",
            back["derived_from"].get("acta_xrfund_g0_detenida_20260826")
            == ACTA_XRFUND_G0)
        chk("snapshot_date fijado, no now()",
            back["snapshot_date"] == "2026-08-28")
        chk("aristas sin cambios", len(back["edges"]) == len(pre["edges"]))
        chk("la palabra DETENIDA vive en el summary (doctrinal)",
            "DETENIDA" in back["nodes"][NODO]["summary"])

        print("\n[5] idempotencia (leccion de 39: add_edge appendea)")
        src2 = os.path.join(tmp, SRC_ESPERADO)
        dst2 = os.path.join(tmp, "g0_TEST2.json")
        shutil.copy(dst, src2)     # re-aplicar sobre el YA mutado
        try:
            mutar(src2, dst2, "2026-08-28")
            chk("re-aplicar sobre snapshot ya mutado debe fallar-closed", False)
        except ValueError as e:
            chk(f"fail-closed al re-aplicar ({str(e)[:38]}…)", True)

        print("\n[6] fail-closed de precondiciones")
        _fixture(src)
        bad = os.path.join(tmp, "g0_20260822b.json")
        shutil.copy(src, bad)
        try:
            mutar(bad, dst, "2026-08-28")
            chk("SRC con nombre 22b debe rechazarse", False)
        except ValueError:
            chk("SRC con nombre 22b rechazado", True)

        d = json.load(open(src, encoding="utf-8"))
        d["nodes"]["OTRA-01"] = {
            "node_id": "OTRA-01", "node_type": "hipotesis", "status": "ACTIVA",
            "title": "otra", "summary": "", "metrics": {}, "hashes": {},
            "power": {}, "tags": []}
        d.pop("content_sha256")
        src3 = os.path.join(tmp, SRC_ESPERADO)
        with open(src3, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        try:
            mutar(src3, dst, "2026-08-28")
            chk("activa con 2 residentes debe rechazarse", False)
        except ValueError:
            chk("activa != ['XR-FUND-01'] rechazado", True)

        _fixture(src)
        d = json.load(open(src, encoding="utf-8"))
        d["nodes"][NODO]["title"] = "alterado"
        with open(src, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        try:
            mutar(src, dst, "2026-08-28")
            chk("SRC alterado debe rechazarse por content_sha256", False)
        except ValueError:
            chk("SRC alterado rechazado por content_sha256", True)
    finally:
        import shutil as _sh
        _sh.rmtree(tmp, ignore_errors=True)

    total = ok + fail
    print(f"\n=== SELFTEST {ok}/{total} ===")
    if fail:
        print("HAY FALLOS: no usar.")
    else:
        print("Driver apto. NO EJECUTAR hasta la frase de sello de Franklin.")
    return 1 if fail else 0


# ==============================================================================
def main() -> int:
    a = sys.argv[1:]
    if "--selftest" in a:
        return selftest()
    if "--run" in a:
        if "--date" not in a:
            print("ERROR: --run exige --date YYYY-MM-DD (la fecha del sello "
                  "no se adivina: entra en canonical() antes del hash).")
            return 2
        fecha = a[a.index("--date") + 1]
        src = a[a.index("--src") + 1] if "--src" in a else SRC_ESPERADO
        dst = f"g0_{fecha.replace('-', '')}.json"
        print("ATENCION: modo --run. Solo legitimo DESPUES de la frase de "
              f"sello de Franklin sobre el acta {ACTA_XRFUND_G0[:16]}…\n")
        mutar(src, dst, fecha)
        return 0
    print(__doc__ or "")
    print("41_g0_mutar_xrfund.py — NO hace nada sin flag explicito "
          "(fail-closed).\n"
          "  --selftest                 pruebas sobre fixture, no toca el SRC\n"
          "  --run --date YYYY-MM-DD    mutacion real, SOLO post-sello\n"
          "  [--src ruta]               por defecto ./g0_20260826.json\n\n"
          "Estado: acta CONGELADA "
          f"{ACTA_XRFUND_G0[:16]}…, sello PENDIENTE. No ejecutar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
