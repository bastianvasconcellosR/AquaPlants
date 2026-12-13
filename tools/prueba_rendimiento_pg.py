#!/usr/bin/env python3
"""Pruebas de rendimiento sobre PostgreSQL (Render / Google Cloud SQL) para el Proyecto Integrado.

Qué mide (sin modificar datos):
  1. Latencia de red a la base: tiempo de ida y vuelta de `SELECT 1` (sirve para justificar la región elegida).
  2. Plan y tiempo de las consultas críticas con EXPLAIN ANALYZE, con los índices y SIN ellos (los índices
     se eliminan dentro de una transacción que siempre termina en ROLLBACK, por lo que no se pierde nada).
  3. Carga sostenida contra la API (lecturas concurrentes del estado, alertas e histórico): promedio, p95, p99,
     solicitudes por segundo y errores.

Uso (la URL de la base se entrega por variable de entorno; no se imprime):
  export DATABASE_URL='postgresql://usuario:clave@host:5432/base'
  export API_URL='https://aquaplants-nrx4.onrender.com'    # para la carga sostenida
  export API_EMAIL='admin@aquaplants.cl'; export API_CLAVE='...'
  python3 tools/prueba_rendimiento_pg.py --duracion 120 --hilos 8 --salida resultados_pg.md

Requiere psycopg2-binary (solo para las partes 1 y 2). Si falta DATABASE_URL se omiten; si falta API_URL se omite la 3.
"""
import argparse
import json
import os
import statistics
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

CONSULTAS = {
    "Histórico de un sensor (24 h)": ("SELECT marca_tiempo, valor FROM medicion WHERE id_sensor = (SELECT id FROM sensor ORDER BY id LIMIT 1) "
                                      "AND marca_tiempo >= now() - interval '24 hours' ORDER BY marca_tiempo", ["ix_medicion_marca_tiempo"]),
    "Mediciones por rango de fechas": ("SELECT COUNT(*), AVG(valor) FROM medicion WHERE marca_tiempo >= now() - interval '7 days'", ["ix_medicion_marca_tiempo"]),
    "Alertas pendientes recientes": ("SELECT id, severidad, mensaje FROM alerta WHERE estado = 'Pendiente' ORDER BY creada_en DESC LIMIT 100", ["ix_alerta_estado_creada"]),
    "Sensores de un dispositivo": ("SELECT id, variable FROM sensor WHERE id_dispositivo = (SELECT id FROM dispositivo ORDER BY id LIMIT 1)", ["ix_sensor_dispositivo"]),
    "Última medición por sensor (estado)": ("SELECT se.id, (SELECT m.valor FROM medicion m WHERE m.id_sensor = se.id ORDER BY m.marca_tiempo DESC LIMIT 1) "
                                            "FROM sensor se WHERE se.activo = TRUE", []),
}


def pct(valores, p):
    if not valores:
        return 0.0
    v = sorted(valores)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def latencia_red(cur, n=30):
    t = []
    for _ in range(n):
        a = time.perf_counter(); cur.execute("SELECT 1"); cur.fetchone(); t.append((time.perf_counter() - a) * 1000)
    return t


def tiempo_ejecucion(cur, sql):
    cur.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)
    plan = cur.fetchone()[0]
    plan = plan if isinstance(plan, list) else json.loads(plan)
    raiz = plan[0]["Plan"]
    nodos = []
    def rec(p):
        nodos.append(p["Node Type"] + (f" ({p['Index Name']})" if p.get("Index Name") else ""))
        for h in p.get("Plans", []):
            rec(h)
    rec(raiz)
    return plan[0]["Execution Time"], plan[0]["Planning Time"], nodos


def parte_bd(url, salida):
    import psycopg2
    con = psycopg2.connect(url, connect_timeout=15)
    con.autocommit = False
    cur = con.cursor()
    cur.execute("SHOW server_version"); version = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM medicion"); filas = cur.fetchone()[0]
    lat = latencia_red(cur)
    salida.append(f"## 1. Base de datos\n\nPostgreSQL {version}; filas en `medicion`: {filas:,}.\n")
    salida.append("**Tabla 1.** Latencia de ida y vuelta a la base (`SELECT 1`, 30 repeticiones)\n")
    salida.append("| Mínimo (ms) | Promedio (ms) | p95 (ms) | Máximo (ms) |\n|---|---|---|---|")
    salida.append(f"| {min(lat):.1f} | {statistics.mean(lat):.1f} | {pct(lat, 95):.1f} | {max(lat):.1f} |\n")
    salida.append("*Nota.* Elaboración propia. Mide la distancia entre el equipo que ejecuta el script y la base; si el promedio supera ~100 ms, conviene "
                  "crear la base en una región cercana a la de la aplicación (Render Oregón/Ohio → `us-west1`/`us-east4` en Google Cloud).\n")
    salida.append("**Tabla 2.** Tiempo de ejecución de las consultas críticas con y sin índices (EXPLAIN ANALYZE)\n")
    salida.append("| Consulta | Con índices (ms) | Sin índices (ms) | Plan con índices | Plan sin índices |\n|---|---|---|---|---|")
    for nombre, (sql, indices) in CONSULTAS.items():
        con.rollback()
        t_con, _, plan_con = tiempo_ejecucion(cur, sql)
        t_sin, plan_sin = t_con, plan_con
        if indices:
            for ix in indices:
                cur.execute(f"DROP INDEX IF EXISTS {ix}")
            t_sin, _, plan_sin = tiempo_ejecucion(cur, sql)
            con.rollback()   # los índices se restauran: nada se modifica
        salida.append(f"| {nombre} | {t_con:.2f} | {t_sin:.2f} | {' → '.join(plan_con[:3])} | {' → '.join(plan_sin[:3])} |")
    salida.append("\n*Nota.* Elaboración propia. «Sin índices» se obtiene eliminando los índices dentro de una transacción que se revierte; con pocas filas la diferencia "
                  "es pequeña y crece con el volumen de mediciones.\n")
    con.rollback(); con.close()


def http(metodo, url, cuerpo=None, token=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    r = urllib.request.Request(url, data=json.dumps(cuerpo).encode() if cuerpo is not None else None, headers=h, method=metodo)
    with urllib.request.urlopen(r, timeout=60) as x:
        return x.status, json.loads(x.read() or b"null")


def parte_carga(api, email, clave, duracion, hilos, salida):
    base = api.rstrip("/") + "/api/v1"
    t0 = time.perf_counter()
    try:
        _, js = http("POST", base + "/auth/login", {"email": email, "clave": clave})
    except urllib.error.HTTPError as e:
        salida.append(f"## 2. Carga sostenida\n\nNo se pudo iniciar sesión ({e.code}).\n"); return
    tok = js["token"]
    _, est = http("GET", base + "/dashboard/estado", token=tok)
    sensores = [s["id"] for d in est["dispositivos"] for s in d["sensores"]]
    rutas = ["/dashboard/estado", "/alertas?limite=50", "/incidencias"]
    if sensores:
        rutas.append(f"/historico?id_sensor={sensores[0]}&max_puntos=300")
    datos = {r: [] for r in rutas}; errores = {r: 0 for r in rutas}; lock = threading.Lock(); fin = time.time() + duracion

    def trabajo(k):
        i = k
        while time.time() < fin:
            r = rutas[i % len(rutas)]; i += 1
            a = time.perf_counter()
            try:
                http("GET", base + r, token=tok); ok = True
            except Exception:
                ok = False
            ms = (time.perf_counter() - a) * 1000
            with lock:
                (datos[r].append(ms) if ok else errores.__setitem__(r, errores[r] + 1))

    hs = [threading.Thread(target=trabajo, args=(k,)) for k in range(hilos)]
    [h.start() for h in hs]; [h.join() for h in hs]
    total = sum(len(v) for v in datos.values()); err = sum(errores.values())
    salida.append(f"## 2. Carga sostenida contra la API\n\n{hilos} hilos durante {duracion} s sobre {api}. Total: {total} solicitudes correctas, {err} con error, "
                  f"{total / duracion:.1f} solicitudes/s.\n")
    salida.append("**Tabla 3.** Latencia por endpoint bajo carga sostenida\n")
    salida.append("| Endpoint | Solicitudes | Errores | Promedio (ms) | p95 (ms) | p99 (ms) | Máximo (ms) |\n|---|---|---|---|---|---|---|")
    for r in rutas:
        v = datos[r]
        if v:
            salida.append(f"| `{r.split('?')[0]}` | {len(v)} | {errores[r]} | {statistics.mean(v):.0f} | {pct(v, 95):.0f} | {pct(v, 99):.0f} | {max(v):.0f} |")
        else:
            salida.append(f"| `{r.split('?')[0]}` | 0 | {errores[r]} | — | — | — | — |")
    salida.append("\n*Nota.* Elaboración propia. En el plan gratuito de Render el servicio se duerme tras 15 min sin tráfico: la primera solicitud puede tardar "
                  "decenas de segundos y no representa el régimen estable.\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--duracion", type=int, default=60, help="segundos de carga sostenida")
    ap.add_argument("--hilos", type=int, default=8)
    ap.add_argument("--salida", default="resultados_rendimiento_pg.md")
    a = ap.parse_args()
    salida = [f"# Resultados de rendimiento en PostgreSQL\n\nEjecutado el {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}.\n"]
    url = os.getenv("DATABASE_URL", "")
    if url.startswith("postgres"):
        try:
            parte_bd(url, salida)
        except Exception as e:
            salida.append(f"## 1. Base de datos\n\nNo se pudo medir: {type(e).__name__}.\n")
    else:
        salida.append("## 1. Base de datos\n\nOmitida: DATABASE_URL no apunta a PostgreSQL.\n")
    if os.getenv("API_URL") and os.getenv("API_EMAIL") and os.getenv("API_CLAVE"):
        parte_carga(os.environ["API_URL"], os.environ["API_EMAIL"], os.environ["API_CLAVE"], a.duracion, a.hilos, salida)
    else:
        salida.append("## 2. Carga sostenida\n\nOmitida: faltan API_URL, API_EMAIL o API_CLAVE.\n")
    texto = "\n".join(salida)
    open(a.salida, "w", encoding="utf-8").write(texto)
    print(texto)


if __name__ == "__main__":
    main()
