# Pruebas de rendimiento en PostgreSQL

Responde la observación del profesor sobre pruebas de rendimiento y de carga prolongada en PostgreSQL y en la nube.

## Cómo ejecutarlas
Desde el notebook (Python 3.10+ y `pip install psycopg2-binary`). La URL de la base y la clave del administrador se entregan por variables de entorno para no dejarlas escritas en ningún archivo:

    export DATABASE_URL='postgresql://usuario:clave@IP_PUBLICA:5432/aquaplants?sslmode=require'
    export API_URL='https://aquaplants-nrx4.onrender.com'
    export API_EMAIL='admin@aquaplants.cl'
    export API_CLAVE='(clave del administrador)'
    python3 tools/prueba_rendimiento_pg.py --duracion 300 --hilos 8 --salida resultados_pg.md

Si la instancia de Cloud SQL está activa, la IP del notebook debe estar en *Redes autorizadas*; quitarla al terminar.

## Qué entrega
1. **Latencia de red a la base** (`SELECT 1`, mín/prom/p95/máx). Con un promedio superior a ~100 ms conviene crear la instancia en una región cercana a Render (Oregón u Ohio → `us-west1` o `us-east4`); la prueba deja evidencia para decidirlo.
2. **EXPLAIN ANALYZE** de las cinco consultas críticas con y sin índices. Los índices se eliminan dentro de una transacción que termina en `ROLLBACK`: no se modifica nada.
3. **Carga sostenida** (por defecto 60 s; para la defensa 300 s o más) contra estado, alertas, incidencias e histórico: solicitudes por segundo, errores, promedio, p95 y p99 por endpoint.

El resultado queda en un `.md` con tablas titulado y con nota (formato APA) listo para pegar en el informe.

## Limitaciones declaradas
- El plan gratuito de Render duerme el servicio tras 15 minutos sin tráfico; la primera solicitud tarda decenas de segundos. Conviene «despertarlo» antes de medir.
- La carga se lanza desde un solo equipo y su conexión doméstica: mide la experiencia real del usuario, no la capacidad máxima del servidor.
- Las pruebas de verificación de seguridad bajo carga prolongada (intentos masivos de login) quedan cubiertas por el límite de solicitudes por minuto (PI-57); no se ejecutan de forma automática contra producción.
