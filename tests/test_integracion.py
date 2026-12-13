"""Pruebas de integración (PI): API real + base de datos real (servidor levantado por tests/base.py)."""
import csv
import io
import re
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone

import jwt

from tests.base import ADMIN_EMAIL, ADMIN_PASS, ENC, JWT_SECRET, OFFLINE_S, Base, caso, consulta_bd, http


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ahora():
    return datetime.now(timezone.utc)


class Autenticacion(Base):
    def test_pi01_login_ok(self):
        st, js = self.login(*ENC)
        caso("PI-01", "CU01", "Login con credenciales válidas", "200, token JWT y rol Encargado",
             f"{st} rol={js.get('usuario', {}).get('rol')} token={'sí' if js.get('token') else 'no'}",
             st == 200 and js["usuario"]["rol"] == "Encargado" and js["token"])

    def test_pi02_login_invalido(self):
        st1, a = self.login(ENC[0], "ClaveIncorrecta1")
        st2, b = self.login("noexiste@aquaplants.cl", "ClaveIncorrecta1")
        caso("PI-02", "CU01", "Credenciales inválidas: mensaje genérico (no revela si el correo existe)",
             "401 en ambos casos con el mismo mensaje", f"{st1}/{st2} «{a.get('error')}» / «{b.get('error')}»",
             st1 == st2 == 401 and a["error"] == b["error"])

    def test_pi03_usuario_desactivado(self):
        t = self.token("admin"); email = f"baja{uuid.uuid4().hex[:6]}@aquaplants.cl"
        st, u = self.api("POST", "/usuarios", {"nombre": "Temporal", "email": email, "clave": "Temporal2026x", "rol": "Encargado"}, t)
        self.api("DELETE", f"/usuarios/{u['id']}", token=t)
        st, js = self.login(email, "Temporal2026x")
        caso("PI-03", "CU01", "Usuario desactivado no puede ingresar (FA2)", "403 con aviso de contactar al Administrador",
             f"{st} {js.get('error')}", st == 403)

    def test_pi04_token_expirado(self):
        exp = jwt.encode({"sub": "1", "rol": "Administrador", "iat": int(time.time()) - 7200, "exp": int(time.time()) - 3600}, JWT_SECRET, algorithm="HS256")
        st, js = self.api("GET", "/auth/me", token=exp)
        caso("PI-04", "CU01", "Token expirado es rechazado (FA3)", "401 indicando sesión expirada", f"{st} {js.get('error')}", st == 401 and "expir" in js["error"])


class Ingesta(Base):
    def test_pi05_medicion_persiste(self):
        e = self.entorno(); ts = iso(ahora() - timedelta(minutes=1))
        st, js = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.2, "marca_tiempo": ts}, key=e["key"])
        sid = self.sensor_id(e, "ph")
        st2, h = self.api("GET", f"/historico?id_sensor={sid}&desde={iso(ahora() - timedelta(hours=1))}", token=self.token("enc"))
        caso("PI-05", "CU09", "Medición válida se guarda con su marca de tiempo y aparece en el histórico",
             "201; el histórico trae 1 punto con ese valor y esa marca",
             f"{st}; total={h.get('total')} punto={h.get('puntos')}", st == 201 and h["total"] == 1 and h["puntos"][0] == {"t": ts, "v": 6.2})

    def test_pi06_sin_marca_usa_hora_servidor(self):
        e = self.entorno()
        st, js = self.api("POST", "/mediciones", {"variable": "caudal", "valor": 2.0}, key=e["key"])
        sid = self.sensor_id(e, "caudal")
        _, h = self.api("GET", f"/historico?id_sensor={sid}", token=self.token("enc"))
        t = datetime.strptime(h["puntos"][0]["t"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        caso("PI-06", "CU09", "Sin marca de tiempo, el servidor asigna la hora actual", "marca dentro de los últimos 30 s",
             h["puntos"][0]["t"], abs((ahora() - t).total_seconds()) < 30)

    def test_pi07_alerta_por_umbral(self):
        e = self.entorno()
        st, js = self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.9}, key=e["key"])
        al = self.alertas(e, "Pendiente")
        caso("PI-07", "CU09", "Medición fuera de umbral genera alerta Pendiente", "201 con id de alerta; alerta pH Pendiente Crítica",
             f"{st} alerta={js.get('alerta')} {[(a['variable'], a['estado'], a['severidad']) for a in al]}",
             st == 201 and js["alerta"] and len(al) == 1 and al[0]["severidad"] == "Crítica")

    def test_pi08_sin_alerta_duplicada(self):
        e = self.entorno(); t0 = ahora() - timedelta(minutes=5)
        for i in range(3):
            self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.5 + i * 0.1, "marca_tiempo": iso(t0 + timedelta(seconds=i * 30))}, key=e["key"])
        caso("PI-08", "CU09", "No se repiten alertas mientras la anterior sigue abierta", "1 sola alerta para 3 lecturas fuera de rango",
             f"{len(self.alertas(e))} alertas", len(self.alertas(e)) == 1)

    def test_pi09_valor_normal_sin_alerta(self):
        e = self.entorno()
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.1}, key=e["key"])
        caso("PI-09", "CU09", "Valor dentro del umbral no genera alerta (límite inclusivo 6.8)", "0 alertas",
             f"{len(self.alertas(e))}", not self.alertas(e) and self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.8, "marca_tiempo": iso(ahora() - timedelta(minutes=1))}, key=e["key"])[0] == 201 and not self.alertas(e))

    def test_pi10_valor_no_numerico(self):
        e = self.entorno()
        st, js = self.api("POST", "/mediciones", {"variable": "ph", "valor": "abc"}, key=e["key"])
        sid = self.sensor_id(e, "ph")
        _, h = self.api("GET", f"/historico?id_sensor={sid}", token=self.token("enc"))
        caso("PI-10", "CU09", "Valor no numérico se rechaza y no se guarda (FA1)", "422 con detalle del campo; 0 mediciones guardadas",
             f"{st} {js.get('detalles')} total={h['total']}", st == 422 and h["total"] == 0)

    def test_pi11_fuera_de_rango_fisico(self):
        e = self.entorno()
        st, js = self.api("POST", "/mediciones", {"variable": "ph", "valor": 99}, key=e["key"])
        caso("PI-11", "CU09", "Valor físicamente imposible (pH 99) es dato erróneo, no alerta", "422 y sin alertas",
             f"{st}, alertas={len(self.alertas(e))}", st == 422 and not self.alertas(e))

    def test_pi12_timestamp_futuro(self):
        e = self.entorno()
        st, js = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6, "marca_tiempo": iso(ahora() + timedelta(hours=3))}, key=e["key"])
        caso("PI-12", "CU09", "Marca de tiempo futura se rechaza", "422", f"{st} {js.get('detalles')}", st == 422)

    def test_pi13_duplicado(self):
        e = self.entorno(); ts = iso(ahora() - timedelta(minutes=2)); b = {"variable": "ph", "valor": 6, "marca_tiempo": ts}
        a, _ = self.api("POST", "/mediciones", b, key=e["key"])
        c, js = self.api("POST", "/mediciones", b, key=e["key"])
        caso("PI-13", "CU09", "Medición repetida (mismo sensor y marca) no se duplica", "1.ª 201; 2.ª 409", f"{a}, {c}", a == 201 and c == 409)

    def test_pi14_sensor_inexistente(self):
        e = self.entorno(variables=("ph",))
        st, js = self.api("POST", "/mediciones", {"variable": "caudal", "valor": 2}, key=e["key"])
        caso("PI-14", "CU09", "Variable sin sensor registrado en el dispositivo", "422 explicando que no hay sensor", f"{st} {js.get('error')}", st == 422)

    def test_pi15_api_key(self):
        e = self.entorno(); t = self.token("admin")
        sin = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6})[0]
        mala = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6}, key=e["key"][:-3] + "xxx")[0]
        formato = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6}, key="cualquier-cosa")[0]
        self.api("DELETE", f"/dispositivos/{e['disp']}", token=t)
        baja = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6}, key=e["key"])[0]
        caso("PI-15", "CU09", "API Key ausente, alterada, mal formada y de dispositivo desactivado", "401, 401, 401 y 403",
             f"{sin}, {mala}, {formato}, {baja}", (sin, mala, formato, baja) == (401, 401, 401, 403))

    def test_pi16_lote(self):
        e = self.entorno(); base = ahora() - timedelta(minutes=30)
        lote = {"mediciones": [{"variable": "ph", "valor": 6.0 + (i % 3) * 0.1, "marca_tiempo": iso(base + timedelta(seconds=30 * i))} for i in range(40)]}
        lote["mediciones"].append({"variable": "ph", "valor": 7.7, "marca_tiempo": iso(base + timedelta(seconds=30 * 41))})
        st, js = self.api("POST", "/mediciones/lote", lote, key=e["key"])
        caso("PI-16", "CU10", "Lote acumulado en desconexión: se incorpora y evalúa alertas", "201; 41 insertadas; 1 alerta",
             f"{st} {js}", st == 201 and js["insertadas"] == 41 and js["duplicadas"] == 0 and len(js["alertas"]) == 1)

    def test_pi17_lote_duplicados(self):
        e = self.entorno(); base = ahora() - timedelta(minutes=10)
        lote = {"mediciones": [{"variable": "ph", "valor": 6.0, "marca_tiempo": iso(base + timedelta(seconds=30 * i))} for i in range(5)]}
        self.api("POST", "/mediciones/lote", lote, key=e["key"])
        st, js = self.api("POST", "/mediciones/lote", lote, key=e["key"])
        caso("PI-17", "CU10", "Reenviar el mismo lote no duplica datos", "201; 0 insertadas; 5 duplicadas", f"{st} {js}",
             st == 201 and js["insertadas"] == 0 and js["duplicadas"] == 5)

    def test_pi18_lote_demasiado_grande(self):
        e = self.entorno()
        lote = {"mediciones": [{"variable": "ph", "valor": 6.0}] * 501}
        st, js = self.api("POST", "/mediciones/lote", lote, key=e["key"])
        caso("PI-18", "CU10", "Lote de 501 mediciones supera el máximo de 500", "422", f"{st}", st == 422)

    def test_pi19_lote_transaccional(self):
        e = self.entorno(variables=("ph",)); base = ahora() - timedelta(minutes=20)
        lote = {"mediciones": [{"variable": "ph", "valor": 6.0, "marca_tiempo": iso(base + timedelta(seconds=30 * i))} for i in range(5)]}
        lote["mediciones"].append({"variable": "caudal", "valor": 2.0, "marca_tiempo": iso(base)})
        st, js = self.api("POST", "/mediciones/lote", lote, key=e["key"])
        sid = self.sensor_id(e, "ph")
        _, h = self.api("GET", f"/historico?id_sensor={sid}", token=self.token("enc"))
        lote2 = {"mediciones": lote["mediciones"][:2] + [{"variable": "ph", "valor": "x"}]}
        st2, _ = self.api("POST", "/mediciones/lote", lote2, key=e["key"])
        caso("PI-19", "CU10", "Lote con un elemento inválido se rechaza completo (transaccional)", "422 en ambos; 0 mediciones guardadas",
             f"{st}/{st2} total={h['total']}", st == 422 and st2 == 422 and h["total"] == 0)

    def test_pi20_lote_orden_cronologico(self):
        e = self.entorno(); base = ahora() - timedelta(minutes=10)
        ms = [{"variable": "ph", "valor": 6.0 + i * 0.01, "marca_tiempo": iso(base + timedelta(seconds=30 * i))} for i in range(6)]
        self.api("POST", "/mediciones/lote", {"mediciones": list(reversed(ms))}, key=e["key"])
        _, h = self.api("GET", f"/historico?id_sensor={self.sensor_id(e, 'ph')}", token=self.token("enc"))
        ts = [p["t"] for p in h["puntos"]]
        caso("PI-20", "CU10", "Lote desordenado: el histórico igual queda ordenado por marca de tiempo", "6 puntos en orden ascendente",
             f"{len(ts)} ordenado={ts == sorted(ts)}", len(ts) == 6 and ts == sorted(ts))


class Alertas(Base):
    def _alerta(self):
        e = self.entorno(); self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.9}, key=e["key"])
        return e, self.alertas(e)[0]["id"]

    def test_pi21_ciclo_de_vida(self):
        e, aid = self._alerta(); t = self.token("enc")
        a, _ = self.api("PATCH", f"/alertas/{aid}", {"estado": "En proceso"}, t)
        b, _ = self.api("PATCH", f"/alertas/{aid}", {"estado": "Resuelta", "causa": "Se ajustó dosificación de ácido"}, t)
        fin = self.alertas(e)[0]
        caso("PI-21", "CU04", "Alerta: Pendiente → En proceso → Resuelta con causa", "200, 200; queda Resuelta con la causa y el usuario",
             f"{a},{b} {fin['estado']} «{fin['causa']}»", a == b == 200 and fin["estado"] == "Resuelta" and fin["causa"])

    def test_pi22_resolver_sin_causa(self):
        e, aid = self._alerta()
        st, js = self.api("PATCH", f"/alertas/{aid}", {"estado": "Resuelta"}, self.token("enc"))
        caso("PI-22", "CU04", "Resolver sin causa no está permitido", "422 pidiendo la causa; sigue Pendiente",
             f"{st} {self.alertas(e)[0]['estado']}", st == 422 and self.alertas(e)[0]["estado"] == "Pendiente")

    def test_pi23_cierre_directo(self):
        e, aid = self._alerta()
        st, _ = self.api("PATCH", f"/alertas/{aid}", {"estado": "Resuelta", "causa": "Falso positivo: sensor recién calibrado"}, self.token("sup"))
        caso("PI-23", "CU04", "Cierre directo de un falso positivo (con causa) desde Pendiente", "200 y queda Resuelta", f"{st} {self.alertas(e)[0]['estado']}",
             st == 200 and self.alertas(e)[0]["estado"] == "Resuelta")

    def test_pi24_resuelta_inmutable(self):
        e, aid = self._alerta(); t = self.token("enc")
        self.api("PATCH", f"/alertas/{aid}", {"estado": "Resuelta", "causa": "ok"}, t)
        st, _ = self.api("PATCH", f"/alertas/{aid}", {"estado": "En proceso"}, t)
        st2, _ = self.api("PATCH", f"/alertas/{aid}", {"estado": "Pendiente"}, t)
        caso("PI-24", "CU04", "Una alerta resuelta no admite cambios; estado destino inválido", "409 y 422", f"{st}, {st2}", st == 409 and st2 == 422)

    def test_pi25_alerta_inexistente(self):
        st, _ = self.api("PATCH", "/alertas/99999999", {"estado": "En proceso"}, self.token("enc"))
        caso("PI-25", "CU04", "Gestionar una alerta que no existe", "404", f"{st}", st == 404)

    def test_pi26_filtro_alertas(self):
        e, aid = self._alerta(); t = self.token("enc")
        self.api("PATCH", f"/alertas/{aid}", {"estado": "En proceso"}, t)
        pend = [a for a in self.alertas(e, "Pendiente")]; proc = self.alertas(e, "En proceso")
        malo = self.api("GET", "/alertas?estado=Inventado", token=t)[0]
        caso("PI-26", "CU03", "Listado de alertas filtrado por estado", "0 pendientes, 1 en proceso; filtro inválido → 422",
             f"{len(pend)}, {len(proc)}, {malo}", not pend and len(proc) == 1 and malo == 422)

    def test_pi27_desconexion_y_reconexion(self):
        e = self.entorno()
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.1}, key=e["key"])
        _, d1 = self.api("GET", "/dashboard/estado", token=self.token("enc"))
        en1 = next(d for d in d1["dispositivos"] if d["codigo"] == e["codigo"])["conexion"]
        time.sleep(OFFLINE_S + 1.5)
        _, d2 = self.api("GET", "/dashboard/estado", token=self.token("enc"))
        en2 = next(d for d in d2["dispositivos"] if d["codigo"] == e["codigo"])["conexion"]
        desc = [a for a in self.alertas(e) if a["tipo"] == "desconexion"]
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.2}, key=e["key"])
        _, d3 = self.api("GET", "/dashboard/estado", token=self.token("enc"))
        en3 = next(d for d in d3["dispositivos"] if d["codigo"] == e["codigo"])["conexion"]
        desc3 = [a for a in self.alertas(e) if a["tipo"] == "desconexion"]
        caso("PI-27", "CU02", f"Pérdida de comunicación (> {OFFLINE_S} s en pruebas; 90 s en producción) y reconexión",
             "en línea → sin conexión con alerta de desconexión Pendiente → al volver: en línea y alerta Resuelta automáticamente",
             f"{en1} → {en2} ({len(desc)} alerta {desc[0]['estado'] if desc else '-'}) → {en3} (alerta {desc3[0]['estado'] if desc3 else '-'})",
             (en1, en2, en3) == ("en línea", "sin conexión", "en línea") and len(desc) == 1 and desc[0]["estado"] == "Pendiente" and desc3[0]["estado"] == "Resuelta")


class Dashboard(Base):
    def test_pi28_estado_actual(self):
        e = self.entorno(); t0 = ahora() - timedelta(minutes=3)
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.0, "marca_tiempo": iso(t0)}, key=e["key"])
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.7, "marca_tiempo": iso(t0 + timedelta(minutes=1))}, key=e["key"])
        _, est = self.api("GET", "/dashboard/estado", token=self.token("enc"))
        d = next(x for x in est["dispositivos"] if x["codigo"] == e["codigo"])
        ph = next(s for s in d["sensores"] if s["variable"] == "ph"); caudal = next(s for s in d["sensores"] if s["variable"] == "caudal")
        caso("PI-28", "CU02", "Dashboard muestra la última lectura, su condición y 'sin datos' si no hay lecturas",
             "pH = 7.7 'fuera de rango'; caudal sin datos; rangos informados",
             f"pH {ph['valor']} {ph['condicion']} ({ph['minimo']}–{ph['maximo']}); caudal {caudal['condicion']}",
             ph["valor"] == 7.7 and ph["condicion"] == "fuera de rango" and caudal["condicion"] == "sin datos" and ph["maximo"] == 6.8)

    def test_pi29_historico_filtros(self):
        e = self.entorno(); base = ahora() - timedelta(days=2); sid = self.sensor_id(e, "ph")
        lote = {"mediciones": [{"variable": "ph", "valor": 6.0 + i * 0.01, "marca_tiempo": iso(base + timedelta(hours=i))} for i in range(30)]}
        self.api("POST", "/mediciones/lote", lote, key=e["key"]); t = self.token("sup")
        _, todo = self.api("GET", f"/historico?id_sensor={sid}&desde={iso(base - timedelta(hours=1))}", token=t)
        _, parte = self.api("GET", f"/historico?id_sensor={sid}&desde={iso(base + timedelta(hours=10))}&hasta={iso(base + timedelta(hours=19))}", token=t)
        _, dec = self.api("GET", f"/historico?id_sensor={sid}&desde={iso(base - timedelta(hours=1))}&max_puntos=10", token=t)
        caso("PI-29", "CU05", "Histórico por rango con estadísticas y reducción de puntos",
             "30 en total; 10 en el sub-rango; con max_puntos=10 devuelve ≤10 puntos pero total sigue 30; mín/máx/promedio correctos",
             f"{todo['total']}, {parte['total']}, {len(dec['puntos'])} (total {dec['total']}); mín {todo['minimo']} máx {todo['maximo']} prom {todo['promedio']}",
             todo["total"] == 30 and parte["total"] == 10 and len(dec["puntos"]) <= 10 and dec["total"] == 30 and todo["minimo"] == 6.0 and abs(todo["maximo"] - 6.29) < 1e-9 and abs(todo["promedio"] - 6.145) < 1e-6)

    def test_pi30_historico_errores(self):
        t = self.token("enc"); e = self.entorno(); sid = self.sensor_id(e, "ph")
        a = self.api("GET", f"/historico?id_sensor={sid}&desde=2026-10-10&hasta=2026-10-01", token=t)[0]
        b = self.api("GET", "/historico?id_sensor=99999999", token=t)[0]
        c = self.api("GET", "/historico", token=t)[0]
        d = self.api("GET", f"/historico?id_sensor={sid}&desde=basura", token=t)[0]
        f = self.api("GET", f"/historico?id_sensor={sid}&desde=2020-01-01&hasta=2026-10-01", token=t)[0]
        g = self.api("GET", f"/historico?id_sensor={sid}&desde=2026-10-05&hasta=2026-10-06", token=t)
        caso("PI-30", "CU05", "Histórico: rango invertido, sensor inexistente, sin sensor, fecha inválida, rango > 1 año y período sin datos",
             "422, 404, 422, 422, 422 y 200 con total 0", f"{a}, {b}, {c}, {d}, {f}, {g[0]} total={g[1]['total']}",
             (a, b, c, d, f) == (422, 404, 422, 422, 422) and g[0] == 200 and g[1]["total"] == 0)

    def test_pi31_exportar_csv(self):
        e = self.entorno(); base = ahora() - timedelta(hours=3); sid = self.sensor_id(e, "ph")
        self.api("POST", "/mediciones/lote", {"mediciones": [{"variable": "ph", "valor": 6.0 + i / 100, "marca_tiempo": iso(base + timedelta(minutes=i))} for i in range(12)]}, key=e["key"])
        q = f"/historico/export.csv?id_sensor={sid}&desde={iso(base - timedelta(minutes=1))}"
        st, _, body, cab = http(self.url + q, token=self.token("sup"))
        filas = list(csv.reader(io.StringIO(body.decode())))
        deny = self.api("GET", q, token=self.token("enc"))[0]
        caso("PI-31", "CU12", "Exportar CSV (Supervisor) con encabezado y filas; Encargado no puede",
             "200 text/csv; encabezado + 12 filas; Encargado 403", f"{st} {cab.get('content-type')} filas={len(filas)} cabecera={filas[0]} enc={deny}",
             st == 200 and "text/csv" in cab["content-type"] and len(filas) == 13 and filas[0][0] == "marca_tiempo" and deny == 403)

    def test_pi32_exportar_limite(self):
        e = self.entorno(variables=("ph",)); base = ahora() - timedelta(days=30)
        for k in range(21):  # 21 × 500 = 10.500 mediciones > 10.000
            lote = {"mediciones": [{"variable": "ph", "valor": 6.0, "marca_tiempo": iso(base + timedelta(seconds=30 * (k * 500 + i)))} for i in range(500)]}
            self.api("POST", "/mediciones/lote", lote, key=e["key"])
        sid = self.sensor_id(e, "ph")
        st, js = self.api("GET", f"/historico/export.csv?id_sensor={sid}&desde={iso(base - timedelta(days=1))}", token=self.token("sup"))
        acot = self.api("GET", f"/historico/export.csv?id_sensor={sid}&desde={iso(base)}&hasta={iso(base + timedelta(hours=10))}", token=self.token("sup"))[0]
        caso("PI-32", "CU12", "Exportación con más de 10.000 filas se rechaza y pide acotar", "422; acotando el rango responde 200",
             f"{st} «{(js or {}).get('error')}»; acotado {acot}", st == 422 and acot == 200)


class Administracion(Base):
    def test_pi33_crud_sistema_cultivo(self):
        t = self.token("admin"); n = uuid.uuid4().hex[:6]
        st, s = self.api("POST", "/sistemas", {"nombre": f"Sistema {n}", "ubicacion": "Bodega"}, t)
        ed = self.api("PUT", f"/sistemas/{s['id']}", {"nombre": f"Sistema {n} editado", "ubicacion": "Invernadero 2"}, t)[0]
        _, uno = self.api("GET", f"/sistemas/{s['id']}", token=t)
        st2, c = self.api("POST", "/cultivos", {"id_sistema": s["id"], "nombre": "Tomates", "especie": "Solanum lycopersicum", "fecha_inicio": "2026-10-01"}, t)
        mala = self.api("POST", "/cultivos", {"id_sistema": 999999, "nombre": "X"}, t)[0]
        fecha = self.api("POST", "/cultivos", {"id_sistema": s["id"], "nombre": "X", "fecha_inicio": "01/10/2026"}, t)[0]
        baja = self.api("DELETE", f"/cultivos/{c['id']}", token=t)
        _, cu = self.api("GET", f"/cultivos/{c['id']}", token=t)
        caso("PI-33", "CU07", "CRUD de sistema y cultivo (crear, leer, editar, desactivar) con validaciones",
             "201, 200, nombre editado, 201; cultivo con sistema inexistente 422; fecha mal formada 422; baja lógica (el registro permanece con activo=false)",
             f"{st}, {ed}, «{uno['nombre']}», {st2}; {mala}; {fecha}; baja={baja[0]} activo={cu['activo']}",
             st == 201 and ed == 200 and uno["nombre"].endswith("editado") and st2 == 201 and mala == 422 and fecha == 422 and baja[0] == 200 and cu["activo"] is False)

    def test_pi34_dispositivo_api_key(self):
        e = self.entorno(); t = self.token("admin")
        _, lista = self.api("GET", "/dispositivos", token=t)
        mio = next(d for d in lista if d["id"] == e["disp"])
        t0 = ahora()
        ok_antes = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.1, "marca_tiempo": iso(t0 - timedelta(seconds=30))}, key=e["key"])[0]
        _, nueva = self.api("POST", f"/dispositivos/{e['disp']}/regenerar-clave", token=t)
        vieja = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.2, "marca_tiempo": iso(t0 - timedelta(seconds=20))}, key=e["key"])[0]
        nueva_ok = self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.3, "marca_tiempo": iso(t0 - timedelta(seconds=10))}, key=nueva["api_key"])[0]
        caso("PI-34", "CU07", "API Key: se muestra una sola vez, no aparece en listados y al regenerar la anterior queda revocada",
             "listado sin hash ni clave; clave vieja 401 tras regenerar; la nueva 201",
             f"claves en listado={[k for k in mio if 'key' in k]}; antes {ok_antes}; vieja {vieja}; nueva {nueva_ok}",
             not [k for k in mio if "key" in k] and ok_antes == 201 and vieja == 401 and nueva_ok == 201)

    def test_pi35_dispositivo_duplicado(self):
        e = self.entorno(); t = self.token("admin")
        st, js = self.api("POST", "/dispositivos", {"id_sistema": e["sistema"], "codigo": e["codigo"], "nombre": "Otro"}, t)
        sen = self.api("POST", "/sensores", {"id_dispositivo": e["disp"], "variable": "ph"}, t)[0]
        caso("PI-35", "CU07", "Código de dispositivo duplicado y sensor duplicado", "409 y 409", f"{st}, {sen}", st == 409 and sen == 409)

    def test_pi36_usuarios(self):
        t = self.token("admin"); n = uuid.uuid4().hex[:6]; mail = f"u{n}@aquaplants.cl"
        ok = self.api("POST", "/usuarios", {"nombre": "Nuevo", "email": mail, "clave": "ClaveNueva2026", "rol": "Supervisor"}, t)[0]
        dup = self.api("POST", "/usuarios", {"nombre": "Otro", "email": mail, "clave": "ClaveNueva2026", "rol": "Supervisor"}, t)[0]
        debil = self.api("POST", "/usuarios", {"nombre": "Otro", "email": f"x{n}@aquaplants.cl", "clave": "corta1", "rol": "Supervisor"}, t)
        rol = self.api("POST", "/usuarios", {"nombre": "Otro", "email": f"y{n}@aquaplants.cl", "clave": "ClaveNueva2026", "rol": "Dios"}, t)[0]
        mal_mail = self.api("POST", "/usuarios", {"nombre": "Otro", "email": "no-es-correo", "clave": "ClaveNueva2026", "rol": "Encargado"}, t)[0]
        caso("PI-36", "CU06", "Crear usuario: correo único, política de contraseña, rol y correo válidos", "201; 409; 422 (clave); 422 (rol); 422 (correo)",
             f"{ok}; {dup}; {debil[0]}; {rol}; {mal_mail}", (ok, dup, debil[0], rol, mal_mail) == (201, 409, 422, 422, 422))

    def test_pi37_ultimo_admin(self):
        t = self.token("admin"); _, us = self.api("GET", "/usuarios", token=t)
        admins = [u for u in us if u["rol"] == "Administrador" and u["activo"]]
        a = self.api("DELETE", f"/usuarios/{admins[0]['id']}", token=t)[0] if len(admins) == 1 else None
        b = self.api("PUT", f"/usuarios/{admins[0]['id']}", {"nombre": "Administrador", "email": ADMIN_EMAIL, "rol": "Supervisor", "activo": True}, t)[0] if len(admins) == 1 else None
        caso("PI-37", "CU06", "No se puede desactivar ni degradar al último Administrador activo (FA2)", "409 y 409", f"{a}, {b} (admins activos: {len(admins)})", len(admins) == 1 and a == 409 and b == 409)

    def test_pi38_umbral_efecto(self):
        e = self.entorno(variables=("ph",)); t = self.token("admin"); sid_umb = next(u for u in self.api("GET", "/umbrales", token=t)[1] if u["id_sistema"] == e["sistema"])["id"]
        mal = self.api("PUT", f"/umbrales/{sid_umb}", {"id_sistema": e["sistema"], "variable": "ph", "minimo": 7, "maximo": 6}, t)[0]
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.0, "marca_tiempo": iso(ahora() - timedelta(minutes=2))}, key=e["key"])
        antes = len(self.alertas(e))
        ed = self.api("PUT", f"/umbrales/{sid_umb}", {"id_sistema": e["sistema"], "variable": "ph", "minimo": 5.5, "maximo": 7.5}, t)[0]
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.1, "marca_tiempo": iso(ahora() - timedelta(minutes=1))}, key=e["key"])
        despues = len(self.alertas(e))
        caso("PI-38", "CU08", "Umbral: rango inválido se rechaza; el umbral editado se aplica a las nuevas mediciones",
             "mín>máx → 422; pH 7.0 con máx 6.8 alerta (1); tras ampliar a 7.5, pH 7.1 no agrega alerta (sigue 1)",
             f"{mal}; alertas antes={antes}; edición {ed}; después={despues}", mal == 422 and antes == 1 and ed == 200 and despues == 1)

    def test_pi39_bitacora(self):
        e = self.entorno(); enc, adm, sup = self.token("enc"), self.token("admin"), self.token("sup")
        _, cultivos = self.api("GET", "/cultivos", token=enc); cid = cultivos[0]["id"]
        ok = self.api("POST", "/bitacora", {"id_cultivo": cid, "accion": "Cosecha", "detalle": "Primera cosecha de lechuga"}, enc)[0]
        adm_crea = self.api("POST", "/bitacora", {"id_cultivo": cid, "accion": "X"}, adm)[0]
        sin_cultivo = self.api("POST", "/bitacora", {"id_cultivo": 999999, "accion": "X"}, enc)[0]
        vacio = self.api("POST", "/bitacora", {"id_cultivo": cid, "accion": ""}, enc)[0]
        lista = self.api("GET", "/bitacora", token=sup)[1]
        aud_sup = self.api("GET", "/bitacora?categoria=auditoria", token=sup)[0]
        aud_adm = self.api("GET", "/bitacora?categoria=auditoria", token=adm)
        caso("PI-39", "CU11", "Bitácora agrícola: solo el Encargado registra; Supervisor lee; auditoría solo Administrador",
             "201; Admin 403; cultivo inexistente 422; acción vacía 422; lista contiene la Cosecha; auditoría: Supervisor 403, Admin 200 con eventos",
             f"{ok}; {adm_crea}; {sin_cultivo}; {vacio}; {any(x['accion'] == 'Cosecha' for x in lista)}; {aud_sup}/{aud_adm[0]} ({len(aud_adm[1])} eventos)",
             ok == 201 and adm_crea == 403 and sin_cultivo == 422 and vacio == 422 and any(x["accion"] == "Cosecha" for x in lista) and aud_sup == 403 and aud_adm[0] == 200 and len(aud_adm[1]) > 0)

    def test_pi46_informe_gestion(self):
        e = self.entorno(); t0 = ahora() - timedelta(minutes=10)
        for i, v in enumerate([6.0, 6.2, 7.9]):
            self.api("POST", "/mediciones", {"variable": "ph", "valor": v, "marca_tiempo": iso(t0 + timedelta(seconds=i * 20))}, key=e["key"])
        desde, hasta = iso(ahora() - timedelta(hours=1)), iso(ahora() + timedelta(seconds=30))
        st, r = self.api("GET", f"/informes/gestion?desde={desde}&hasta={hasta}", token=self.token("sup"))
        st_enc = self.api("GET", "/informes/gestion", token=self.token("enc"))[0]
        st_sin = self.api("GET", "/informes/gestion")[0]
        st_mal = self.api("GET", f"/informes/gestion?desde={hasta}&hasta={desde}", token=self.token("sup"))[0]
        ph = next((v for v in r.get("por_variable", []) if v["variable"] == "ph"), {})
        x = r.get("resumen", {})
        caso("PI-46", "CU14", "Informe de gestión: resumen, variables y alertas del período; solo Admin/Supervisor",
             "Supervisor 200 con ≥3 mediciones de pH, ≥1 fuera de rango y ≥1 alerta; Encargado 403; sin token 401; rango invertido 422",
             f"{st} mediciones={x.get('mediciones')} pH n={ph.get('mediciones')} fuera={ph.get('fuera_de_rango')} alertas={x.get('alertas_periodo')}; enc={st_enc}; sin={st_sin}; mal={st_mal}",
             st == 200 and ph.get("mediciones", 0) >= 3 and ph.get("fuera_de_rango", 0) >= 1 and x.get("alertas_periodo", 0) >= 1
             and "alertas" in r and st_enc == 403 and st_sin == 401 and st_mal == 422)

    def test_pi40_respaldo(self):
        t = self.token("admin")
        st, r = self.api("POST", "/respaldos", token=t)
        _, lista = self.api("GET", "/respaldos", token=t)
        deny = self.api("POST", "/respaldos", token=self.token("sup"))[0]
        caso("PI-40", "CU13", "Respaldo manual: se genera, queda en el historial; solo Administrador",
             "201 estado Completo con tamaño > 0; aparece en el listado; Supervisor 403",
             f"{st} {r}; en listado={any(x['id'] == r.get('id') for x in lista)}; sup={deny}",
             st == 201 and r["estado"] == "Completo" and r["tamano"] > 0 and any(x["id"] == r["id"] for x in lista) and deny == 403)

    def test_pi41_salud(self):
        st, js = self.api("GET", "/health")
        caso("PI-41", "—", "Endpoint de salud (usado por el despliegue)", "200 con base de datos ok", f"{st} {js}", st == 200 and js["base_de_datos"] == "ok")


class Resiliencia(Base):
    def test_pi42_monitor_sin_dashboard(self):
        e = self.entorno()
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 6.1}, key=e["key"])
        time.sleep(OFFLINE_S + 3)  # nadie consulta el dashboard: lo detecta el monitor en segundo plano
        desc = [a for a in self.alertas(e) if a["tipo"] == "desconexion"]
        caso("PI-42", "CU02", "La alerta de desconexión se genera sin que nadie abra el dashboard (monitor en segundo plano)",
             "1 alerta de desconexión Pendiente creada automáticamente", f"{[(a['tipo'], a['estado']) for a in desc]}",
             len(desc) == 1 and desc[0]["estado"] == "Pendiente")

    def test_pi43_concurrencia_una_sola_alerta(self):
        import threading
        e = self.entorno(); base = ahora() - timedelta(minutes=30); res = []
        def enviar(i):
            res.append(self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.5 + i / 100, "marca_tiempo": iso(base + timedelta(seconds=i))}, key=e["key"])[0])
        hilos = [threading.Thread(target=enviar, args=(i,)) for i in range(20)]
        [h.start() for h in hilos]; [h.join() for h in hilos]
        abiertas = [a for a in self.alertas(e) if a["tipo"] == "umbral" and a["estado"] != "Resuelta"]
        caso("PI-43", "CU09", "20 mediciones fuera de rango simultáneas del mismo sensor dejan una sola alerta abierta",
             "20 × 201 y exactamente 1 alerta abierta (índice único parcial)", f"{res.count(201)}×201; alertas abiertas={len(abiertas)}",
             res.count(201) == 20 and len(abiertas) == 1)


class FlujoCompleto(Base):
    """Prueba de extremo a extremo con el simulador real como cliente."""

    def _simular(self, e, *args):
        import subprocess, sys, os
        raiz = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        r = subprocess.run([sys.executable, "simulator/simulador.py", "--url", Base.srv.url, "--clave", f"{e['codigo']}={e['key']}", *args],
                           cwd=raiz, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout

    def test_pi44_simulador_a_dashboard(self):
        e = self.entorno()
        rc, out = self._simular(e, "--escenario", "ph_alto", "--ciclos", "2", "--intervalo", "1.1")
        _, est = self.api("GET", "/dashboard/estado", token=self.token("enc"))
        d = next(x for x in est["dispositivos"] if x["codigo"] == e["codigo"])
        ph = next(s for s in d["sensores"] if s["variable"] == "ph")
        _, h = self.api("GET", f"/historico?id_sensor={self.sensor_id(e, 'ph')}", token=self.token("enc"))
        al = [a for a in self.alertas(e, "Pendiente") if a["variable"] == "ph"]
        caso("PI-44", "CU09/CU02", "Flujo completo: medición simulada → API → almacenamiento → dashboard y alerta",
             "el simulador termina bien; pH 7.9 'fuera de rango' en el dashboard; 2 puntos en el histórico; 1 alerta Pendiente",
             f"rc={rc}; pH {ph['valor']} {ph['condicion']}; {h['total']} puntos; {len(al)} alerta; conexión={d['conexion']}",
             rc == 0 and ph["valor"] == 7.9 and ph["condicion"] == "fuera de rango" and h["total"] == 2 and len(al) == 1 and d["conexion"] == "en línea")

    def test_pi45_corte_de_red_sin_perdida(self):
        e = self.entorno()
        rc, out = self._simular(e, "--escenario", "corte", "--ciclos", "6", "--ciclos-corte", "3", "--intervalo", "1.1")
        _, h = self.api("GET", f"/historico?id_sensor={self.sensor_id(e, 'caudal')}", token=self.token("enc"))
        caso("PI-45", "CU10", "Corte de red del simulador: acumula en búfer local y reenvía por lote al reconectar, sin perder datos",
             "6 ciclos → 6 mediciones por sensor en la BD; la salida muestra SIN RED y un envío de lote",
             f"rc={rc}; caudal={h['total']} puntos; 'SIN RED' en salida={'SIN RED' in out}; 'lote' en salida={'/mediciones/lote' in out or 'lote de' in out}",
             rc == 0 and h["total"] == 6 and "SIN RED" in out and "lote de" in out)

class Retroalimentacion(Base):
    """Observaciones del profesor tras la ES3: asignar encargado, intentos configurables, comparación, activo/inactivo."""

    def _usuario(self, rol, clave="ClaveBuena2026"):
        t = self.token("admin"); mail = f"u{uuid.uuid4().hex[:8]}@aquaplants.cl"
        st, u = self.api("POST", "/usuarios", {"nombre": f"Prueba {rol}", "email": mail, "clave": clave, "rol": rol}, t)
        assert st == 201, u
        return u["id"], mail, clave

    def test_pi46_asignar_encargado(self):
        t, sup, enc = self.token("admin"), self.token("sup"), self.token("enc")
        e = self.entorno(); _, c = self.api("POST", "/cultivos", {"id_sistema": e["sistema"], "nombre": "Cultivo asignable"}, t)
        uid, _, _ = self._usuario("Encargado"); aid, _, _ = self._usuario("Supervisor")
        ok = self.api("PUT", f"/cultivos/{c['id']}/encargado", {"id_encargado": uid}, sup)[0]
        _, uno = self.api("GET", f"/cultivos/{c['id']}", token=enc)
        prohibido = self.api("PUT", f"/cultivos/{c['id']}/encargado", {"id_encargado": uid}, enc)[0]
        no_enc = self.api("PUT", f"/cultivos/{c['id']}/encargado", {"id_encargado": aid}, sup)[0]
        quitar = self.api("PUT", f"/cultivos/{c['id']}/encargado", {"id_encargado": None}, sup)[0]
        _, uno2 = self.api("GET", f"/cultivos/{c['id']}", token=enc)
        caso("PI-46", "CU07", "El Supervisor asigna un encargado a un cultivo (y puede quitarlo); el Encargado no puede; solo usuarios con rol Encargado",
             "200; el cultivo muestra al encargado; Encargado 403; asignar a un Supervisor 422; quitar 200 y queda sin encargado",
             f"{ok}; encargado={uno.get('encargado')!r}; {prohibido}; {no_enc}; {quitar}; después={uno2.get('id_encargado')}",
             ok == 200 and uno["id_encargado"] == uid and prohibido == 403 and no_enc == 422 and quitar == 200 and uno2["id_encargado"] is None)

    def test_pi47_intentos_configurables(self):
        t, sup = self.token("admin"), self.token("sup")
        _, antes = self.api("GET", "/configuracion", token=t)
        fuera = self.api("PUT", "/configuracion", {"max_intentos": 2, "bloqueo_minutos": 15}, t)[0]
        no_admin = self.api("PUT", "/configuracion", {"max_intentos": 4, "bloqueo_minutos": 15}, sup)[0]
        try:
            ok = self.api("PUT", "/configuracion", {"max_intentos": 3, "bloqueo_minutos": 10, "captcha_desde": 0}, t)[0]
            _, _, mail, clave = (None,) + self._usuario("Encargado")
            codigos = [self.login(mail, "mala-clave-1")[0] for _ in range(3)]
            correcta = self.login(mail, clave)[0]
        finally:
            self.api("PUT", "/configuracion", antes, t)
        _, despues = self.api("GET", "/configuracion", token=t)
        caso("PI-47", "CU06", "El Administrador cambia los intentos de contraseña permitidos (3 a 10) y el bloqueo se aplica con el nuevo valor",
             "valor fuera de rango 422; Supervisor 403; con 3 intentos: 401 ×3 y luego 423; la configuración se restaura",
             f"{fuera}; {no_admin}; guardar {ok}; {codigos} → {correcta}; restaurada={despues == antes}",
             fuera == 422 and no_admin == 403 and ok == 200 and codigos == [401] * 3 and correcta == 423 and despues == antes)

    def test_pi48_activo_inactivo(self):
        t, enc = self.token("admin"), self.token("enc")
        uid, mail, clave = self._usuario("Encargado")
        self.api("DELETE", f"/usuarios/{uid}", token=t)
        inactivo = self.login(mail, clave)[0]
        prohibido = self.api("POST", f"/usuarios/{uid}/activar", token=enc)[0]
        self.api("POST", f"/usuarios/{uid}/activar", token=t)
        activo = self.login(mail, clave)[0]
        e = self.entorno(); _, c = self.api("POST", "/cultivos", {"id_sistema": e["sistema"], "nombre": "Se desactiva"}, t)
        self.api("DELETE", f"/cultivos/{c['id']}", token=t)
        off = self.api("GET", f"/cultivos/{c['id']}", token=t)[1]["activo"]
        self.api("POST", f"/cultivos/{c['id']}/activar", token=t)
        on = self.api("GET", f"/cultivos/{c['id']}", token=t)[1]["activo"]
        caso("PI-48", "CU07", "Eliminar desactiva (no borra) y se puede reactivar; solo el Administrador reactiva",
             "usuario desactivado no entra (403); Encargado no reactiva (403); reactivado entra (200); cultivo activo=false y luego true",
             f"{inactivo}; {prohibido}; {activo}; cultivo {off} → {on}",
             inactivo == 403 and prohibido == 403 and activo == 200 and off is False and on is True)

    def test_pi49_comparacion_encargados(self):
        t = self.token("admin"); e = self.entorno()
        uid, mail, clave = self._usuario("Encargado"); _, c = self.api("POST", "/cultivos", {"id_sistema": e["sistema"], "nombre": "Cultivo comparado", "id_encargado": uid}, t)
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.9}, key=e["key"])
        al = self.alertas(e, "Pendiente")[0]
        tk = self.login(mail, clave)[1]["token"]
        self.api("PATCH", f"/alertas/{al['id']}", {"estado": "Resuelta", "causa": "Se ajustó la dosificación"}, tk)
        self.api("POST", "/bitacora", {"id_cultivo": c["id"], "accion": "Riego", "detalle": "Revisión"}, tk)
        st, inf = self.api("GET", "/informes/gestion", token=t)
        fila = next((x for x in inf.get("por_encargado", []) if x["encargado"] == "Prueba Encargado" and x["cultivos_a_cargo"] == 1), None)
        caso("PI-49", "CU12", "El informe de gestión compara a los encargados: cultivos a cargo, alertas resueltas, tiempo de resolución y bitácora",
             "200; el encargado figura con 1 cultivo, 1 alerta resuelta (100 %), tiempo medio y 1 registro de bitácora",
             f"{st}; {fila}",
             st == 200 and fila is not None and fila["alertas_resueltas"] == 1 and fila["pct_resolucion"] == 100.0
             and fila["tiempo_medio_resolucion_min"] is not None and fila["registros_bitacora"] == 1)

class RetroalimentacionEmpresa(Base):
    """Retroalimentación de la empresa (dic-2026): GPS, sensores externos por jack, versión y responsable en reportes."""

    def test_pi50_gps_del_dispositivo(self):
        t = self.token("admin"); e = self.entorno()
        sin_clave = self.api("PUT", "/posicion", {"latitud": -33.4, "longitud": -70.6})[0]
        fuera = self.api("PUT", "/posicion", {"latitud": 95, "longitud": -70.6}, key=e["key"])[0]
        ok = self.api("PUT", "/posicion", {"latitud": -33.45, "longitud": -70.66}, key=e["key"])[0]
        _, est = self.api("GET", "/dashboard/estado", token=t)
        d = next(x for x in est["dispositivos"] if x["codigo"] == e["codigo"])
        caso("PI-50", "CU02", "El GPS del AquaBrain informa su ubicación y el estado la entrega para el mapa",
             "sin API Key 401; latitud 95 → 422; posición válida 200 y /estado muestra latitud y longitud",
             f"{sin_clave}; {fuera}; {ok}; lat={d['latitud']} lon={d['longitud']}",
             sin_clave == 401 and fuera == 422 and ok == 200 and d["latitud"] == -33.45 and d["longitud"] == -70.66 and d["posicion_actualizada"])

    def test_pi51_sensores_externos(self):
        t, sup, enc = self.token("admin"), self.token("sup"), self.token("enc")
        e = self.entorno()
        st, d = self.api("POST", "/dispositivos", {"id_sistema": e["sistema"], "codigo": "JK-" + uuid.uuid4().hex[:6], "nombre": "AquaBrain II prueba",
                                                    "variables": ["nivel_liquido", "temperatura_ambiente", "humedad_ambiente"]}, t)
        did = d["id"]
        externas = ["ph", "nitrogeno_agua", "oxigeno_disuelto", "temperatura_agua", "caudal", "conductividad_ec"]
        creadas = [self.api("POST", f"/dispositivos/{did}/sensores", {"variable": v}, sup) for v in externas]
        puertos = [c[1].get("puerto") for c in creadas]
        septimo = self.api("POST", f"/dispositivos/{did}/sensores", {"variable": "ph"}, sup)[0]
        _, lista = self.api("GET", f"/dispositivos/{did}/sensores", token=sup)
        base = next(x for x in lista if x["variable"] == "nivel_liquido")
        quitar_base = self.api("DELETE", f"/dispositivos/{did}/sensores/{base['id']}", token=sup)[0]
        prohibido = self.api("POST", f"/dispositivos/{did}/sensores", {"variable": "ph"}, enc)[0]
        quitar = self.api("DELETE", f"/dispositivos/{did}/sensores/{creadas[0][1]['id']}", token=sup)[0]
        libre = self.api("POST", f"/dispositivos/{did}/sensores", {"variable": "ph", "puerto": 1}, sup)
        base_como_ext = self.api("POST", f"/dispositivos/{did}/sensores", {"variable": "humedad_ambiente"}, sup)[0]
        caso("PI-51", "CU06", "Administrador y Supervisor conectan o quitan sensores externos (jack) con tope de 6; los de la placa no se quitan",
             "6 altas con puertos 1 a 6; la 7.ª 409; quitar sensor de la placa 409; Encargado 403; quitar externo 200 y reconectarlo reutiliza el puerto; variable de placa como externa 422",
             f"{[c[0] for c in creadas]} puertos={puertos}; {septimo}; {quitar_base}; {prohibido}; {quitar}; reconexión={libre[0]} puerto={libre[1].get('puerto')}; {base_como_ext}",
             st == 201 and all(c[0] == 201 for c in creadas) and puertos == [1, 2, 3, 4, 5, 6] and septimo == 409 and quitar_base == 409
             and prohibido == 403 and quitar == 200 and libre[0] == 201 and libre[1]["puerto"] == 1 and base_como_ext == 422)

    def test_pi52_version_y_responsable(self):
        t = self.token("admin"); e = self.entorno()
        st, h = self.api("GET", "/health")
        self.api("POST", "/mediciones", {"variable": "ph", "valor": 7.9}, key=e["key"])
        al = self.alertas(e, "Pendiente")[0]
        self.api("PATCH", f"/alertas/{al['id']}", {"estado": "En proceso"}, t)
        _, lista = self.api("GET", "/alertas", token=t)
        fila = next(a for a in lista if a["id"] == al["id"])
        caso("PI-52", "CU03", "La aplicación informa su versión y autoría; las alertas identifican al responsable",
             "/health (público) con version y elaborado_por; la alerta gestionada muestra quién la tomó",
             f"{st} version={h.get('version')} autor={h.get('elaborado_por')}; gestionada_por={fila.get('gestionada_por')}",
             st == 200 and h.get("version") and h.get("elaborado_por") and fila.get("gestionada_por") == "Administrador")


    def test_pi53_incidencia_falla_de_equipo(self):
        adm, sup, enc, tec = self.token("admin"), self.token("sup"), self.token("enc"), self.token("tec")
        e = self.entorno()
        _, est = self.api("GET", "/dashboard/estado", token=tec)
        d = next(x for x in est["dispositivos"] if x["codigo"] == e["codigo"])
        sen = d["sensores"][0]["id"]
        _, antes = self.api("GET", "/notificaciones", token=tec)
        invalida = self.api("POST", "/incidencias", {"tipo": "falla_equipo", "componente": "sensor", "id_dispositivo": d["id"], "descripcion": "sensor sin lectura"}, enc)[0]
        st, inc = self.api("POST", "/incidencias", {"tipo": "falla_equipo", "componente": "sensor", "id_dispositivo": d["id"], "id_sensor": sen,
                                                    "descripcion": "El sensor no entrega lecturas desde ayer"}, enc)
        iid = inc["id"]
        _, noti = self.api("GET", "/notificaciones", token=tec)
        _, noti_sup = self.api("GET", "/notificaciones", token=sup)
        sup_gestiona = self.api("PATCH", f"/incidencias/{iid}", {"estado": "En visita"}, sup)[0]
        toma = self.api("PATCH", f"/incidencias/{iid}", {"estado": "En visita"}, tec)[0]
        sin_informe = self.api("PATCH", f"/incidencias/{iid}", {"estado": "Cerrada"}, tec)[0]
        cierra = self.api("PATCH", f"/incidencias/{iid}", {"estado": "Cerrada", "informe_visita": "Se reemplazó el cable del sensor en terreno"}, tec)[0]
        de_nuevo = self.api("PATCH", f"/incidencias/{iid}", {"estado": "En visita"}, tec)[0]
        _, lista = self.api("GET", "/incidencias?estado=Cerrada", token=sup)
        fila = next((x for x in lista if x["id"] == iid), None)
        _, noti_enc = self.api("GET", "/notificaciones", token=enc)
        caso("PI-53", "CU13", "Falla de un sensor o bomba: el Encargado la reporta, el Técnico la toma, visita el equipo y la cierra con informe",
             "falla de sensor sin id_sensor 422; alta 201; Técnico y Supervisor reciben aviso; Supervisor no puede gestionarla 403; Técnico toma 200, cerrar sin informe 422, cerrar con informe 200; reabrir 409; el Encargado recibe el cierre",
             f"{invalida}; {st}; técnico +{noti['no_leidas'] - antes['no_leidas']}; sup avisos={len(noti_sup['items'])}; {sup_gestiona}; {toma}; {sin_informe}; {cierra}; {de_nuevo}; técnico={fila and fila['tecnico']!r}",
             invalida == 422 and st == 201 and noti["no_leidas"] == antes["no_leidas"] + 1 and noti_sup["items"] and sup_gestiona == 403 and toma == 200
             and sin_informe == 422 and cierra == 200 and de_nuevo == 409 and fila and fila["tecnico"] == "Pablo Reyes"
             and any("cerrada" in n["mensaje"] for n in noti_enc["items"]))

    def test_pi54_incidencia_de_produccion(self):
        adm, sup, enc, tec = self.token("admin"), self.token("sup"), self.token("enc"), self.token("tec")
        e = self.entorno(); _, cu = self.api("POST", "/cultivos", {"id_sistema": e["sistema"], "nombre": "Cultivo con plaga"}, adm)
        tecnico_reporta = self.api("POST", "/incidencias", {"tipo": "produccion", "componente": "cultivo", "id_cultivo": cu["id"], "descripcion": "Plaga en las hojas"}, tec)[0]
        _, antes = self.api("GET", "/notificaciones", token=adm)
        st, inc = self.api("POST", "/incidencias", {"tipo": "produccion", "componente": "cultivo", "id_cultivo": cu["id"], "descripcion": "Plaga en las hojas inferiores"}, enc)
        _, despues = self.api("GET", "/notificaciones", token=adm)
        esc = self.api("POST", f"/incidencias/{inc['id']}/escalar", {}, enc)[0]
        _, tras = self.api("GET", "/notificaciones", token=adm)
        otra = self.api("POST", f"/incidencias/{inc['id']}/escalar", {}, enc)[0]
        tec_ve = [x for x in self.api("GET", "/incidencias", token=tec)[1] if x["id"] == inc["id"]]
        tec_cierra = self.api("PATCH", f"/incidencias/{inc['id']}", {"estado": "Cerrada", "informe_visita": "x" * 10}, tec)[0]
        cierra = self.api("PATCH", f"/incidencias/{inc['id']}", {"estado": "Cerrada", "informe_visita": "Se aplicó control biológico"}, sup)[0]
        caso("PI-54", "CU13", "Incidencia de producción: llega al Supervisor y, si se escala, también al Administrador; el Técnico no interviene",
             "el Técnico no puede reportarla 403; alta 201 sin aviso al Administrador; al escalar 200 el Administrador recibe aviso; escalar de nuevo 409; el Técnico no la ve ni la cierra; el Supervisor la cierra 200",
             f"{tecnico_reporta}; {st}; admin {antes['no_leidas']}→{despues['no_leidas']}→{tras['no_leidas']}; {esc}; {otra}; técnico la ve={bool(tec_ve)}; {tec_cierra}; {cierra}",
             tecnico_reporta == 403 and st == 201 and despues["no_leidas"] == antes["no_leidas"] and esc == 200 and tras["no_leidas"] == antes["no_leidas"] + 1
             and otra == 409 and not tec_ve and tec_cierra == 403 and cierra == 200)

    def test_pi55_permisos_del_tecnico(self):
        tec, adm = self.token("tec"), self.token("admin")
        lee = [self.api("GET", r, token=tec)[0] for r in ("/dashboard/estado", "/alertas", "/incidencias", "/notificaciones")]
        prohibido = [self.api("GET", r, token=tec)[0] for r in ("/cultivos", "/usuarios", "/bitacora", "/configuracion")]
        crea = self.api("POST", "/sistemas", {"nombre": "No debe crearse"}, tec)[0]
        mail = f"t{uuid.uuid4().hex[:8]}@aquaplants.cl"
        alta = self.api("POST", "/usuarios", {"nombre": "Técnico nuevo", "email": mail, "clave": "ClaveBuena2026", "rol": "Técnico"}, adm)[0]
        caso("PI-55", "CU06", "El rol Técnico solo consulta estado, mapa, alertas e incidencias; el Administrador puede crear usuarios Técnico",
             "lecturas permitidas 200; cultivos, usuarios, bitácora y configuración 403; crear sistema 403; alta de usuario Técnico 201",
             f"{lee}; {prohibido}; {crea}; {alta}",
             lee == [200] * 4 and prohibido == [403] * 4 and crea == 403 and alta == 201)


class SeguridadReforzada(Base):
    """Retroalimentación de la empresa y del profesor: CAPTCHA, límite de tasa, desbloqueo, avisos, sesiones y bitácora inmutable."""

    def _usuario(self, rol="Encargado", clave="ClaveBuena2026"):
        t = self.token("admin"); mail = f"s{uuid.uuid4().hex[:8]}@aquaplants.cl"
        st, u = self.api("POST", "/usuarios", {"nombre": f"Prueba {rol}", "email": mail, "clave": clave, "rol": rol}, t)
        assert st == 201, u
        return u["id"], mail, clave

    def _con_config(self, **cambios):
        t = self.token("admin"); _, antes = self.api("GET", "/configuracion", token=t)
        assert self.api("PUT", "/configuracion", {**antes, **cambios}, t)[0] == 200
        return antes

    def test_pi56_captcha_tras_fallos(self):
        t = self.token("admin"); antes = self._con_config(max_intentos=10, captcha_desde=2)
        try:
            _, mail, clave = self._usuario()
            r1 = self.login(mail, "mala-clave-1"); r2 = self.login(mail, "mala-clave-2")
            sin = self.login(mail, clave)
            pregunta = sin[1].get("pregunta", ""); a, b = [int(x) for x in re.findall(r"\d+", pregunta)]
            mal = self.api("POST", "/auth/login", {"email": mail, "clave": clave, "captcha_token": sin[1]["captcha_token"], "captcha_respuesta": str(a + b + 1)})[0]
            falso = self.api("POST", "/auth/login", {"email": mail, "clave": clave, "captcha_token": "x.y", "captcha_respuesta": str(a + b)})[0]
            bien = self.api("POST", "/auth/login", {"email": mail, "clave": clave, "captcha_token": sin[1]["captcha_token"], "captcha_respuesta": str(a + b)})[0]
            despues = self.login(mail, clave)[0]
        finally:
            self.api("PUT", "/configuracion", antes, t)
        caso("PI-56", "CU01", "Tras 2 intentos fallidos el login exige resolver un CAPTCHA (anti-suplantación); el umbral lo define el Administrador",
             "401, 401 con captcha_requerido; clave correcta sin captcha 428; respuesta errónea 428; token falso 428; respuesta correcta 200; luego entra sin captcha",
             f"{r1[0]}, {r2[0]} captcha={r2[1].get('captcha_requerido')}; {sin[0]}; {mal}; {falso}; {bien}; {despues}",
             r1[0] == 401 and r2[0] == 401 and r2[1].get("captcha_requerido") and sin[0] == 428 and mal == 428 and falso == 428 and bien == 200 and despues == 200)

    def test_pi57_limite_de_tasa_en_login(self):
        t = self.token("admin"); antes = self._con_config(limite_login_min=3, captcha_desde=0)
        try:
            codigos = [self.login("nadie@aquaplants.cl", "ClaveMala2026")[0] for _ in range(5)]
        finally:
            self.api("PUT", "/configuracion", antes, t)
        caso("PI-57", "CU01", "El login limita las solicitudes por minuto y por IP (parámetro del Administrador)",
             "con límite 3 por minuto, al superarlo el login responde 429 aunque la clave sea errónea",
             str(codigos), codigos[-1] == 429 and set(codigos) <= {401, 429})

    def test_pi58_supervisor_desbloquea_y_recibe_avisos(self):
        t, sup, enc = self.token("admin"), self.token("sup"), self.token("enc")
        antes = self._con_config(max_intentos=3, captcha_desde=0, limite_login_min=300)
        try:
            uid, mail, clave = self._usuario("Encargado"); _, _, _ = self._usuario("Técnico")
            codigos = [self.login(mail, "mala-clave-1")[0] for _ in range(3)] + [self.login(mail, clave)[0]]
            _, avisos = self.api("GET", "/notificaciones", token=sup)
            hay_aviso = any(mail in n["mensaje"] and "bloqueada" in n["mensaje"] for n in avisos["items"]) and any(mail in n["mensaje"] and "repetidos" in n["mensaje"] for n in avisos["items"])
            _, lista = self.api("GET", "/usuarios/bloqueados", token=sup)
            figura = any(x["id"] == uid and x["bloqueada"] for x in lista)
            enc_no = self.api("POST", f"/usuarios/{uid}/desbloquear", {}, enc)[0]
            adm_id = self.api("GET", "/auth/me", token=t)[1]["id"]
            a_admin = self.api("POST", f"/usuarios/{adm_id}/desbloquear", {}, sup)[0]
            desb = self.api("POST", f"/usuarios/{uid}/desbloquear", {}, sup)[0]
            entra = self.login(mail, clave)[0]
        finally:
            self.api("PUT", "/configuracion", antes, t)
        caso("PI-58", "CU06", "El Supervisor recibe avisos de intentos fallidos y bloqueos y puede desbloquear rápidamente a Encargados y Técnicos",
             "tras 3 fallos: 401×3 y 423; avisos de «intentos repetidos» y «bloqueada» al Supervisor; figura en bloqueados; Encargado 403; desbloquear a un Administrador 403; Supervisor desbloquea 200 y el usuario entra",
             f"{codigos}; avisos={hay_aviso}; lista={figura}; {enc_no}; {a_admin}; {desb}; {entra}",
             codigos == [401, 401, 401, 423] and hay_aviso and figura and enc_no == 403 and a_admin == 403 and desb == 200 and entra == 200)

    def test_pi59_sesion_se_revoca(self):
        t = self.token("admin")
        uid, mail, clave = self._usuario("Encargado")
        tok = self.login(mail, clave)[1]["token"]
        antes = self.api("GET", "/auth/me", token=tok)[0]
        sal = self.api("POST", "/auth/logout", {}, tok)[0]
        tras = self.api("GET", "/auth/me", token=tok)[0]
        tok2 = self.login(mail, clave)[1]["token"]
        viva = self.api("GET", "/auth/me", token=tok2)[0]
        cambio = self.api("PUT", f"/usuarios/{uid}", {"nombre": "Prueba Encargado", "email": mail, "clave": "OtraClave2026x", "rol": "Encargado", "activo": True}, t)[0]
        tras_cambio = self.api("GET", "/auth/me", token=tok2)[0]
        tok3 = self.login(mail, "OtraClave2026x")[1]["token"]
        self.api("DELETE", f"/usuarios/{uid}", token=t)
        tras_baja = self.api("GET", "/auth/me", token=tok3)[0]
        caso("PI-59", "CU01", "Cerrar sesión, cambiar la contraseña o desactivar al usuario invalida el token ya emitido",
             "me 200; logout 200 y el token queda 401; nuevo login 200; cambio de clave 200 y el token anterior 401; desactivado 401",
             f"{antes}; {sal}; {tras}; {viva}; {cambio}; {tras_cambio}; {tras_baja}",
             antes == 200 and sal == 200 and tras == 401 and viva == 200 and cambio == 200 and tras_cambio == 401 and tras_baja == 401)

    def test_pi60_bitacora_inmutable(self):
        self.api("POST", "/auth/logout", {}, self.login(*self._usuario()[1:])[1]["token"])   # genera eventos de auditoría
        n0 = consulta_bd("SELECT COUNT(*) FROM evento_bitacora")[0][0]
        def intento(sql):
            try:
                consulta_bd(sql); return "permitido"
            except Exception as e:
                return "rechazado" if "inmutable" in str(e) else "error: " + str(e)[:80]
        upd = intento("UPDATE evento_bitacora SET detalle = 'alterado'")
        dele = intento("DELETE FROM evento_bitacora")
        n1 = consulta_bd("SELECT COUNT(*) FROM evento_bitacora")[0][0]
        caso("PI-60", "CU11", "La bitácora de auditoría es inmutable: la base de datos rechaza modificar o borrar sus eventos",
             "UPDATE y DELETE directos sobre evento_bitacora rechazados; la cantidad de eventos no cambia",
             f"update={upd}; delete={dele}; eventos {n0}→{n1}", upd == "rechazado" and dele == "rechazado" and n0 == n1 and n0 > 0)


if __name__ == "__main__":
    unittest.main()
