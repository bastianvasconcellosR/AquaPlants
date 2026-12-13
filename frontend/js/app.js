/* AquaPlants | AquaBrain – interfaz web. JavaScript puro, sin dependencias.
   Toda cadena que viene del servidor se escapa con esc() antes de insertarse en el HTML (anti-XSS). */
'use strict';

const $ = (s, r = document) => r.querySelector(s);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const VARIABLES = { ph: 'pH', temperatura_agua: 'Temperatura del agua', caudal: 'Caudal', conductividad_ec: 'Conductividad (EC)', humedad_ambiente: 'Humedad ambiente', nivel_liquido: 'Nivel de líquido (ultrasonido)', temperatura_ambiente: 'Temperatura ambiente', nitrogeno_agua: 'Nitrógeno en agua', oxigeno_disuelto: 'Oxígeno disuelto' };
const VARIABLES_BASE = ['nivel_liquido', 'temperatura_ambiente', 'humedad_ambiente'];
const MAX_EXTERNOS = 6;
const nombreVar = (v) => VARIABLES[v] || v;

let usuario = null, vista = null, timerEstado = null, ultimoEstado = null;
const POLL_MS = 10000;

/* ---------- utilidades de interfaz ---------- */
function toast(msg, error = false) {
  const t = $('#toast'); t.textContent = msg; t.className = error ? 'error' : ''; t.hidden = false;
  clearTimeout(toast.h); toast.h = setTimeout(() => { t.hidden = true; }, 4500);
}
const fmtFecha = (iso) => iso ? new Date(iso).toLocaleString('es-CL', { dateStyle: 'short', timeStyle: 'medium' }) : '—';
function hace(iso) {
  if (!iso) return 'nunca';
  const s = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  if (s < 60) return `hace ${s} s`;
  if (s < 3600) return `hace ${Math.round(s / 60)} min`;
  if (s < 86400) return `hace ${Math.round(s / 3600)} h`;
  return `hace ${Math.round(s / 86400)} d`;
}
const cargando = () => '<div class="estado">Cargando…</div>';
const vacio = (t) => `<div class="estado">${esc(t)}</div>`;
const errorBox = (m) => `<div class="msg error" role="alert">${esc(m)}</div>`;
const badge = (txt, clase) => `<span class="badge ${clase}">${esc(txt)}</span>`;

/* Diálogo de formulario genérico → Promise<objeto|null> */
function formulario(titulo, campos, valores = {}, textoOk = 'Guardar') {
  const dlg = $('#dlg'), cont = $('#dlg-campos'), err = $('#dlg-error');
  $('#dlg-titulo').textContent = titulo; $('#dlg-ok').textContent = textoOk; err.hidden = true;
  cont.innerHTML = campos.map(c => {
    const v = valores[c.n] ?? c.def ?? '';
    const id = 'f-' + c.n, req = c.req ? ' required' : '';
    let ctl;
    if (c.tipo === 'select') ctl = `<select id="${id}"${req}>${c.opciones.map(o => `<option value="${esc(o.v)}"${String(o.v) === String(v) ? ' selected' : ''}>${esc(o.t)}</option>`).join('')}</select>`;
    else if (c.tipo === 'checkbox') return `<label style="flex-direction:row;align-items:center;gap:8px"><input id="${id}" type="checkbox"${(v === '' ? true : v) ? ' checked' : ''}>${esc(c.etq)}</label>`;
    else if (c.tipo === 'multi') return `<fieldset><legend class="hint">${esc(c.etq)}</legend>${c.opciones.map(o => `<label style="flex-direction:row;align-items:center;gap:8px"><input type="checkbox" name="${id}" value="${esc(o.v)}" checked>${esc(o.t)}</label>`).join('')}</fieldset>`;
    else if (c.tipo === 'textarea') ctl = `<textarea id="${id}" rows="3" maxlength="${c.max || 500}"${req}>${esc(v)}</textarea>`;
    else ctl = `<input id="${id}" type="${c.tipo || 'text'}" value="${esc(v)}"${req}${c.step ? ` step="${c.step}"` : ''}${c.ph ? ` placeholder="${esc(c.ph)}"` : ''}>`;
    return `<label>${esc(c.etq)}${c.req ? ' *' : ''}${ctl}${c.ayuda ? `<span class="hint">${esc(c.ayuda)}</span>` : ''}</label>`;
  }).join('');
  return new Promise(resolve => {
    const form = $('#dlg-form');
    const cerrar = (r) => { form.onsubmit = null; $('#dlg-cancel').onclick = null; dlg.close(); resolve(r); };
    $('#dlg-cancel').onclick = () => cerrar(null);
    dlg.oncancel = () => cerrar(null);
    form.onsubmit = (ev) => {
      ev.preventDefault();
      const out = {};
      for (const c of campos) {
        const id = 'f-' + c.n;
        if (c.tipo === 'checkbox') out[c.n] = $('#' + id).checked;
        else if (c.tipo === 'multi') out[c.n] = [...document.getElementsByName(id)].filter(i => i.checked).map(i => i.value);
        else {
          let x = $('#' + id).value.trim();
          if (c.req && x === '') { err.textContent = `El campo «${c.etq}» es obligatorio.`; err.hidden = false; return; }
          if (['number'].includes(c.tipo) || c.num) x = x === '' ? null : Number(x);
          if (x === '' && !c.req) x = null;
          out[c.n] = x;
        }
      }
      cerrar(out);
    };
    if (!dlg.open) dlg.showModal();
  });
}

function dialogoClave(key, aviso) {
  const dlg = $('#dlg'); $('#dlg-titulo').textContent = 'API Key del dispositivo'; $('#dlg-ok').textContent = 'La guardé';
  $('#dlg-campos').innerHTML = `<div class="msg info">${esc(aviso)}</div><code class="key">${esc(key)}</code>`;
  $('#dlg-error').hidden = true;
  return new Promise(res => {
    $('#dlg-cancel').onclick = () => { dlg.close(); res(); };
    $('#dlg-form').onsubmit = (e) => { e.preventDefault(); dlg.close(); res(); };
    dlg.showModal();
  });
}

/* ---------- sesión ---------- */
async function iniciar() {
  cargarInfo();
  API.alExpirar(() => { cerrarSesion('Su sesión expiró. Inicie sesión nuevamente.'); });
  if (API.hayToken()) {
    try { usuario = await API.get('/auth/me'); entrar(); return; } catch (e) { API.setToken(null); }
  }
  $('#vista-login').hidden = false;
}

let captcha = null;
$('#form-login').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const err = $('#l-error'); err.hidden = true;
  const email = $('#l-email').value.trim(), clave = $('#l-clave').value;
  if (!email || !clave) { err.textContent = 'Ingrese correo y contraseña.'; err.hidden = false; return; }
  const btn = ev.submitter; btn.disabled = true;
  try {
    const cuerpo = { email, clave };
    if (!$('#l-captcha').hidden && captcha) { cuerpo.captcha_token = captcha; cuerpo.captcha_respuesta = $('#l-cap').value.trim(); }
    const r = await API.post('/auth/login', cuerpo);
    API.setToken(r.token); usuario = r.usuario; $('#l-clave').value = ''; $('#l-cap').value = ''; $('#l-captcha').hidden = true; captcha = null; entrar();
  } catch (e) {
    const d = e.datos || {};
    if (d.captcha_requerido) { captcha = d.captcha_token; $('#l-pregunta').firstChild.textContent = d.pregunta; $('#l-captcha').hidden = false; $('#l-cap').value = ''; }
    err.textContent = e.message; err.hidden = false;
  }
  finally { btn.disabled = false; }
});

function entrar() {
  $('#vista-login').hidden = true; $('#app').hidden = false;
  $('#usuario-info').textContent = `${usuario.nombre} · ${usuario.rol}`;
  const esTec = usuario.rol === 'Técnico';
  const items = esTec ? [['estado', 'Estado actual'], ['alertas', 'Alertas'], ['mapa', 'Mapa']]
    : [['estado', 'Estado actual'], ['alertas', 'Alertas'], ['historico', 'Históricos'], ['mapa', 'Mapa'], ['cultivos', 'Cultivos'], ['bitacora', 'Bitácora']];
  items.push(['incidencias', 'Incidencias'], ['avisos', 'Avisos']);
  if (['Administrador', 'Supervisor'].includes(usuario.rol)) items.push(['bloqueos', 'Bloqueos']);
  if (['Administrador', 'Supervisor'].includes(usuario.rol)) items.push(['dispositivos', 'Dispositivos']);
  if (['Administrador', 'Supervisor'].includes(usuario.rol)) items.push(['informe', 'Informe de gestión']);
  if (usuario.rol === 'Administrador') items.push(['admin', 'Administración']);
  items.push(['acerca', 'Acerca de']);
  $('#nav').innerHTML = items.map(([k, t]) => `<button data-v="${k}">${t}</button>`).join('');
  irA('estado'); contarAvisos(); clearInterval(timerAvisos); timerAvisos = setInterval(contarAvisos, 60000);
}
function cerrarSesion(msg) {
  clearInterval(timerEstado); clearInterval(timerAvisos); API.setToken(null); usuario = null;
  $('#app').hidden = true; $('#vista-login').hidden = false;
  const err = $('#l-error'); if (msg) { err.textContent = msg; err.hidden = false; } else err.hidden = true;
}
$('#btn-salir').addEventListener('click', async () => { try { await API.post('/auth/logout', {}); } catch (e) { /* la sesión local se cierra igual */ } cerrarSesion(); });
$('#nav').addEventListener('click', (e) => { const b = e.target.closest('button[data-v]'); if (b) irA(b.dataset.v); });

function irA(v) {
  vista = v; clearInterval(timerEstado);
  document.querySelectorAll('#nav button').forEach(b => { b.dataset.v === v ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current'); });
  ({ estado: vEstado, alertas: vAlertas, historico: vHistorico, bitacora: vBitacora, cultivos: vCultivos, mapa: vMapa, incidencias: vIncidencias, avisos: vAvisos, bloqueos: vBloqueos, dispositivos: vDispositivos, acerca: vAcerca, informe: vInforme, admin: vAdmin })[v]();
}

/* ================= Incidencias y avisos ================= */
let timerAvisos = null;
async function contarAvisos() {
  try {
    const r = await API.get('/notificaciones'); const b = document.querySelector('#nav button[data-v=avisos]');
    if (b) b.textContent = r.no_leidas ? `Avisos (${r.no_leidas})` : 'Avisos';
  } catch (e) { /* el contador es informativo */ }
}
async function vAvisos() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Avisos</h1><p class="sub">Notificaciones de incidencias que le corresponden.</p><div class="card" id="av">${cargando()}</div>`;
  try {
    const r = await API.get('/notificaciones');
    $('#av').innerHTML = r.items.length ? `<div class="table-wrap"><table><thead><tr><th>Fecha</th><th>Aviso</th><th>Estado</th></tr></thead><tbody>
      ${r.items.map(n => `<tr><td>${esc(fmtFecha(n.creada_en))}</td><td>${esc(n.mensaje)}</td><td>${badge(n.leida ? 'Leído' : 'Nuevo', n.leida ? 'b-ok' : 'b-warn')}</td></tr>`).join('')}</tbody></table></div>` : vacio('No tiene avisos.');
    if (r.no_leidas) { await API.post('/notificaciones/leer', {}); contarAvisos(); }
  } catch (e) { $('#av').innerHTML = errorBox(e.message); }
}
async function vIncidencias(filtro = '') {
  const m = $('#contenido'), rol = usuario.rol, esTec = rol === 'Técnico', puedeReportar = true;
  m.innerHTML = `<h1>Incidencias</h1><p class="sub">${esTec ? 'Fallas de sensores, bombas y otros equipos que debe visitar y cerrar con un informe.' : 'Fallas de equipos e incidencias de producción. El Técnico atiende las fallas; las de producción llegan al Supervisor y, si se escalan, al Administrador.'}</p>
    <div class="row"><label>Estado<select id="i-est"><option value="">Todas</option><option>Abierta</option><option>En visita</option><option>Cerrada</option></select></label>
    ${puedeReportar ? '<button class="btn" id="i-nueva">Reportar incidencia</button>' : ''}</div><div class="card" id="i-lista">${cargando()}</div>`;
  $('#i-est').value = filtro;
  $('#i-est').addEventListener('change', (e) => vIncidencias(e.target.value));
  $('#i-nueva')?.addEventListener('click', () => nuevaIncidencia());
  try {
    const is = await API.get('/incidencias' + (filtro ? '?estado=' + encodeURIComponent(filtro) : ''));
    const accion = (i) => {
      if (i.estado === 'Cerrada') return '';
      let h = '';
      if (i.tipo === 'falla_equipo' && esTec) { if (i.estado === 'Abierta') h += `<button class="btn sec sm" data-i="visita" data-id="${i.id}">Tomar</button> `; h += `<button class="btn sm" data-i="cerrar" data-id="${i.id}">Cerrar</button>`; }
      if (i.tipo === 'produccion' && ['Administrador', 'Supervisor'].includes(rol)) h += `<button class="btn sm" data-i="cerrar" data-id="${i.id}">Cerrar</button> `;
      if (i.tipo === 'produccion' && !i.escalada && rol !== 'Administrador') h += `<button class="btn sec sm" data-i="escalar" data-id="${i.id}">Escalar al Administrador</button>`;
      return h;
    };
    $('#i-lista').innerHTML = is.length ? `<div class="table-wrap"><table><thead><tr><th>Fecha</th><th>Tipo</th><th>Dónde</th><th>Descripción</th><th>Estado</th><th>Reportada por</th><th>Técnico</th><th>Informe de cierre</th><th></th></tr></thead><tbody>
      ${is.map(i => `<tr><td>${esc(fmtFecha(i.creada_en))}</td><td>${esc(i.tipo === 'falla_equipo' ? 'Falla de equipo' : 'Producción')}${i.escalada ? ' ' + badge('Escalada', 'b-bad') : ''}</td>
      <td>${esc(i.tipo === 'falla_equipo' ? `${i.dispositivo} · ${i.componente}${i.variable ? ' (' + nombreVar(i.variable) + ')' : ''}` : i.cultivo)}</td><td>${esc(i.descripcion)}</td>
      <td>${badge(i.estado, i.estado === 'Cerrada' ? 'b-ok' : i.estado === 'Abierta' ? 'b-bad' : 'b-warn')}</td><td>${esc(i.reportada_por)}</td><td>${esc(i.tecnico || '—')}</td><td>${esc(i.informe_visita || '—')}</td>
      <td style="white-space:nowrap">${accion(i)}</td></tr>`).join('')}</tbody></table></div>` : vacio('No hay incidencias para este filtro.');
  } catch (e) { $('#i-lista').innerHTML = errorBox(e.message); }
}
async function nuevaIncidencia() {
  const esTec = usuario.rol === 'Técnico';
  const opts = [{ v: 'sensor', t: 'Falla de un sensor' }, { v: 'bomba', t: 'Falla de una bomba' }, { v: 'dispositivo', t: 'Falla del dispositivo AquaBrain' }, { v: 'otro', t: 'Otro equipo' }];
  if (!esTec) opts.push({ v: 'cultivo', t: 'Incidencia de producción (cultivo)' });
  const a = await formulario('Reportar incidencia', [{ n: 'componente', etq: 'Qué ocurrió', tipo: 'select', opciones: opts }], {}, 'Continuar');
  if (!a) return;
  try {
    let body;
    if (a.componente === 'cultivo') {
      const cs = (await API.get('/cultivos')).filter(c => c.activo);
      if (!cs.length) { toast('No hay cultivos activos', true); return; }
      const d = await formulario('Incidencia de producción', [{ n: 'id_cultivo', etq: 'Cultivo', tipo: 'select', opciones: cs.map(c => ({ v: c.id, t: c.nombre })) },
        { n: 'descripcion', etq: 'Descripción', tipo: 'textarea', req: true, max: 500 }, ...(usuario.rol !== 'Administrador' ? [{ n: 'escalada', etq: 'Avisar también al Administrador', tipo: 'checkbox', def: false }] : [])], { escalada: false }, 'Reportar');
      if (!d) return;
      body = { tipo: 'produccion', componente: 'cultivo', id_cultivo: Number(d.id_cultivo), descripcion: d.descripcion, escalada: !!d.escalada };
    } else {
      const ds = (await API.get('/dashboard/estado')).dispositivos;
      if (!ds.length) { toast('No hay dispositivos', true); return; }
      const todos = ds.flatMap(d => d.sensores.map(s => ({ ...s, did: d.id, cod: d.codigo })));
      const campos = a.componente === 'sensor'
        ? [{ n: 'id_sensor', etq: 'Sensor con falla', tipo: 'select', opciones: todos.map(s => ({ v: s.id, t: `${s.cod} · ${nombreVar(s.variable)}` })) }]
        : [{ n: 'id_dispositivo', etq: 'Dispositivo', tipo: 'select', opciones: ds.map(d => ({ v: d.id, t: `${d.codigo} · ${d.nombre}` })) }];
      campos.push({ n: 'descripcion', etq: 'Descripción de la falla', tipo: 'textarea', req: true, max: 500 });
      const d = await formulario('Falla de equipo', campos, {}, 'Reportar');
      if (!d) return;
      body = { tipo: 'falla_equipo', componente: a.componente, descripcion: d.descripcion };
      if (a.componente === 'sensor') { body.id_sensor = Number(d.id_sensor); body.id_dispositivo = todos.find(s => s.id === body.id_sensor).did; }
      else body.id_dispositivo = Number(d.id_dispositivo);
    }
    await API.post('/incidencias', body); toast('Incidencia reportada'); vIncidencias();
  } catch (e) { toast(e.message, true); }
}
$('#contenido').addEventListener('click', async (ev) => {
  const b = ev.target.closest('button[data-i]'); if (!b || vista !== 'incidencias') return;
  const id = b.dataset.id;
  try {
    if (b.dataset.i === 'visita') await API.patch('/incidencias/' + id, { estado: 'En visita' });
    else if (b.dataset.i === 'escalar') await API.post(`/incidencias/${id}/escalar`, {});
    else {
      const d = await formulario('Cerrar incidencia', [{ n: 'informe_visita', etq: 'Informe de la visita o de la solución aplicada', tipo: 'textarea', req: true, max: 500 }], {}, 'Cerrar incidencia');
      if (!d) return;
      await API.patch('/incidencias/' + id, { estado: 'Cerrada', informe_visita: d.informe_visita });
    }
    toast('Incidencia actualizada'); vIncidencias($('#i-est').value);
  } catch (e) { toast(e.message, true); vIncidencias($('#i-est').value); }
});

/* ================= Bloqueos de usuarios ================= */
async function vBloqueos() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Bloqueos de cuentas</h1><p class="sub">Cuentas con intentos fallidos o bloqueadas temporalmente. ${usuario.rol === 'Supervisor' ? 'Puede desbloquear a Encargados y Técnicos.' : 'Puede desbloquear a cualquier usuario.'}</p><div class="card" id="b-lista">${cargando()}</div>`;
  try {
    const bs = await API.get('/usuarios/bloqueados');
    $('#b-lista').innerHTML = bs.length ? `<div class="table-wrap"><table><thead><tr><th>Usuario</th><th>Correo</th><th>Rol</th><th>Estado</th><th>Intentos fallidos</th><th>Bloqueada hasta</th><th></th></tr></thead><tbody>
      ${bs.map(b => `<tr><td>${esc(b.nombre)}</td><td>${esc(b.email)}</td><td>${esc(b.rol)}</td><td>${badge(b.bloqueada ? 'Bloqueada' : 'Con intentos fallidos', b.bloqueada ? 'b-bad' : 'b-warn')}</td><td>${esc(b.intentos_fallidos)}</td><td>${esc(b.bloqueada ? fmtFecha(b.bloqueado_hasta) : '—')}</td>
      <td>${usuario.rol === 'Supervisor' && !['Encargado', 'Técnico'].includes(b.rol) ? '' : `<button class="btn sm" data-b="${b.id}">Desbloquear</button>`}</td></tr>`).join('')}</tbody></table></div>` : vacio('No hay cuentas bloqueadas ni con intentos fallidos.');
  } catch (e) { $('#b-lista').innerHTML = errorBox(e.message); }
}
$('#contenido').addEventListener('click', async (ev) => {
  const b = ev.target.closest('button[data-b]'); if (!b || vista !== 'bloqueos') return;
  try { await API.post(`/usuarios/${b.dataset.b}/desbloquear`, {}); toast('Cuenta desbloqueada'); } catch (e) { toast(e.message, true); }
  vBloqueos();
});

/* ================= Mapa GPS ================= */
let mapa = null;
async function vMapa() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Mapa de los AquaBrain</h1><p class="sub">Ubicación GPS informada por cada dispositivo. Verde: en línea · rojo: sin conexión.</p><div class="card"><div id="mapa" role="img" aria-label="Mapa con la ubicación de cada AquaBrain" style="height:420px;border-radius:8px"></div></div><div id="m-lista" class="card">${cargando()}</div>`;
  try {
    const ds = (await API.get('/dashboard/estado')).dispositivos;
    const con = ds.filter(d => d.latitud !== null && d.latitud !== undefined && d.longitud !== null && d.longitud !== undefined);
    if (mapa) { mapa.remove(); mapa = null; }
    mapa = L.map('mapa', { scrollWheelZoom: false });
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 18, attribution: '&copy; colaboradores de OpenStreetMap' }).addTo(mapa);
    const pts = [];
    con.forEach(d => {
      const on = d.conexion === 'en línea', ll = [d.latitud, d.longitud]; pts.push(ll);
      L.circleMarker(ll, { radius: 10, color: on ? '#1E7B34' : '#B3261E', fillColor: on ? '#2E7D4F' : '#B3261E', fillOpacity: .8, weight: 2 })
        .bindPopup(`<strong>${esc(d.codigo)}</strong> · ${esc(d.nombre)}<br>${esc(d.sistema)}<br>${esc(d.conexion)}<br>${esc(d.latitud.toFixed(5))}, ${esc(d.longitud.toFixed(5))}`).addTo(mapa);
    });
    if (pts.length) mapa.fitBounds(pts, { padding: [40, 40], maxZoom: 15 }); else mapa.setView([-33.45, -70.66], 5);
    $('#m-lista').innerHTML = ds.length ? `<div class="table-wrap"><table><thead><tr><th>Dispositivo</th><th>Instalación</th><th>Conexión</th><th>Latitud</th><th>Longitud</th><th>Posición actualizada</th></tr></thead><tbody>
      ${ds.map(d => `<tr><td>${esc(d.codigo)} · ${esc(d.nombre)}</td><td>${esc(d.sistema)}</td><td>${badge(d.conexion, d.conexion === 'en línea' ? 'b-ok' : 'b-bad')}</td>
        <td>${d.latitud === null || d.latitud === undefined ? '—' : esc(d.latitud.toFixed(5))}</td><td>${d.longitud === null || d.longitud === undefined ? '—' : esc(d.longitud.toFixed(5))}</td><td>${esc(d.posicion_actualizada ? fmtFecha(d.posicion_actualizada) : 'sin posición')}</td></tr>`).join('')}</tbody></table></div>
      ${con.length ? '' : '<p class="hint">Ningún dispositivo ha informado su posición todavía.</p>'}` : vacio('Sin dispositivos.');
  } catch (e) { $('#m-lista').innerHTML = errorBox(e.message); }
}

/* ================= Dispositivos y sensores externos (Administrador y Supervisor) ================= */
async function vDispositivos() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Dispositivos AquaBrain</h1><p class="sub">Cada AquaBrain trae sensores de nivel, temperatura y humedad ambiente, además de GPS. Puede conectar hasta ${MAX_EXTERNOS} sensores externos por los puertos jack.</p><div id="d-body">${cargando()}</div>`;
  try {
    const ds = (await API.get('/dispositivos')).filter(d => d.activo);
    const sens = await Promise.all(ds.map(d => API.get(`/dispositivos/${d.id}/sensores`)));
    $('#d-body').innerHTML = ds.length ? ds.map((d, i) => {
      const base = sens[i].filter(s => s.origen === 'base' && s.activo), ext = sens[i].filter(s => s.origen === 'externo' && s.activo && s.puerto);
      const usados = new Set(ext.map(s => s.puerto)), libres = Array.from({ length: MAX_EXTERNOS }, (_, k) => k + 1).filter(p => !usados.has(p));
      const tomadas = new Set(sens[i].filter(s => s.activo).map(s => s.variable));
      const opciones = Object.entries(VARIABLES).filter(([v]) => !VARIABLES_BASE.includes(v) && !tomadas.has(v));
      return `<section class="card" data-did="${d.id}"><h2 style="margin-top:0">${esc(d.codigo)} · ${esc(d.nombre)}</h2>
        <p class="hint">Ubicación GPS: ${d.latitud === null || d.latitud === undefined ? 'sin posición' : esc(d.latitud.toFixed(5)) + ', ' + esc(d.longitud.toFixed(5))}</p>
        <p><strong>Sensores de la placa:</strong> ${base.length ? base.map(s => badge(VARIABLES[s.variable] || s.variable, 'b-ok')).join(' ') : '<span class="hint">ninguno registrado</span>'}</p>
        <p><strong>Sensores externos (${ext.length} de ${MAX_EXTERNOS}):</strong></p>
        ${ext.length ? `<div class="table-wrap"><table><thead><tr><th>Puerto jack</th><th>Variable</th><th>Unidad</th><th></th></tr></thead><tbody>${ext.sort((a, b) => a.puerto - b.puerto).map(s => `<tr><td>${esc(s.puerto)}</td><td>${esc(VARIABLES[s.variable] || s.variable)}</td><td>${esc(s.unidad)}</td><td><button class="btn sec sm" data-quitar="${s.id}">Quitar</button></td></tr>`).join('')}</tbody></table></div>` : '<p class="hint">Sin sensores externos conectados.</p>'}
        ${libres.length && opciones.length ? `<div class="row" style="gap:8px;align-items:end;flex-wrap:wrap;margin-top:8px"><label>Variable<select data-nv>${opciones.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join('')}</select></label>
          <label>Puerto<select data-np>${libres.map(p => `<option value="${p}">${p}</option>`).join('')}</select></label><button class="btn sm" data-agregar>Agregar sensor</button></div>` : `<p class="hint">${libres.length ? 'No quedan variables disponibles para este dispositivo.' : 'Los ' + MAX_EXTERNOS + ' puertos jack están ocupados: quite un sensor para conectar otro.'}</p>`}
      </section>`;
    }).join('') : vacio('Sin dispositivos activos.');
    document.querySelectorAll('#d-body [data-agregar]').forEach(b => b.addEventListener('click', async () => {
      const sec = b.closest('section'), id = sec.dataset.did;
      try { await API.post(`/dispositivos/${id}/sensores`, { variable: sec.querySelector('[data-nv]').value, puerto: Number(sec.querySelector('[data-np]').value) }); toast('Sensor agregado'); vDispositivos(); }
      catch (e) { toast(e.message, true); }
    }));
    document.querySelectorAll('#d-body [data-quitar]').forEach(b => b.addEventListener('click', async () => {
      const id = b.closest('section').dataset.did;
      if (!confirm('¿Quitar este sensor externo? Se conservan sus mediciones anteriores.')) return;
      try { await API.del(`/dispositivos/${id}/sensores/${b.dataset.quitar}`); toast('Sensor quitado'); vDispositivos(); } catch (e) { toast(e.message, true); }
    }));
  } catch (e) { $('#d-body').innerHTML = errorBox(e.message); }
}

/* ================= Versión y «Acerca de» ================= */
let INFO = { version: '', elaborado_por: '', institucion: '' };
async function cargarInfo() {
  try {
    INFO = await API.get('/health');
    $('#pie-texto').textContent = `AquaPlants · AquaBrain · versión ${INFO.version} · Elaborado por ${INFO.elaborado_por} (${INFO.institucion})`;
  } catch (e) { /* el pie conserva el texto base */ }
}
$('#pie-acerca').addEventListener('click', () => { if (usuario) irA('acerca'); else toast('Inicie sesión para ver «Acerca de».'); });
function vAcerca() {
  $('#contenido').innerHTML = `<h1>Acerca de AquaPlants</h1><p class="sub">Plataforma web de monitoreo para los controladores AquaBrain.</p>
    <div class="card acerca"><dl>
      <dt>Aplicación</dt><dd>AquaPlants · panel de monitoreo AquaBrain</dd>
      <dt>Versión</dt><dd>${esc(INFO.version || '—')}</dd>
      <dt>Elaborado por</dt><dd>${esc(INFO.elaborado_por || '—')}</dd>
      <dt>Institución</dt><dd>${esc(INFO.institucion || '—')}</dd>
      <dt>Qué hace</dt><dd>Recibe las lecturas de los sensores de cada AquaBrain, las compara con los umbrales de su instalación, genera alertas y conserva el historial, la bitácora de cultivos y los informes de gestión.</dd>
      <dt>Tecnología</dt><dd>API REST en Python (Starlette), PostgreSQL en Google Cloud SQL, despliegue en Render con Docker.</dd>
    </dl></div>`;
}

/* ================= Seguridad (Administrador) ================= */
async function adminSeguridad(body) {
  try {
    const cfg = await API.get('/configuracion');
    body.innerHTML = `<h2 style="margin-top:0">Política de inicio de sesión</h2>
      <p class="sub">Parámetros de seguridad del acceso. Ningún valor está fijo en el código: se guardan en la base de datos y se aplican de inmediato.</p>
      <form id="f-seg" class="form-inline" style="display:grid;gap:12px;max-width:420px">
        <label>Intentos fallidos permitidos (3 a 10)<input id="s-int" type="number" min="3" max="10" step="1" value="${esc(cfg.max_intentos)}" required></label>
        <label>Minutos de bloqueo (1 a 1440)<input id="s-min" type="number" min="1" max="1440" step="1" value="${esc(cfg.bloqueo_minutos)}" required></label>
        <label>Exigir CAPTCHA tras N intentos fallidos (0 = desactivado, máx. 10)<input id="s-cap" type="number" min="0" max="10" step="1" value="${esc(cfg.captcha_desde)}" required></label>
        <label>Solicitudes de inicio de sesión por minuto y por IP (3 a 600)<input id="s-lim" type="number" min="3" max="600" step="1" value="${esc(cfg.limite_login_min)}" required></label>
        <div><button class="btn" type="submit">Guardar</button></div>
      </form>`;
    $('#f-seg').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      try {
        await API.put('/configuracion', { max_intentos: Number($('#s-int').value), bloqueo_minutos: Number($('#s-min').value), captcha_desde: Number($('#s-cap').value), limite_login_min: Number($('#s-lim').value) });
        toast('Configuración guardada');
      } catch (e) { toast(e.message, true); }
    });
  } catch (e) { body.innerHTML = errorBox(e.message); }
}

/* ================= Cultivos y encargados ================= */
let soloMios = false;
async function vCultivos() {
  const m = $('#contenido'), puede = ['Administrador', 'Supervisor'].includes(usuario.rol), esEnc = usuario.rol === 'Encargado';
  m.innerHTML = `<h1>Cultivos</h1><p class="sub">${puede ? 'Asigne a cada cultivo el encargado responsable.' : 'Cultivos activos y su encargado.'}</p><div id="c-body">${cargando()}</div>`;
  try {
    const [cul, enc] = await Promise.all([API.get('/cultivos'), puede ? API.get('/encargados') : Promise.resolve([])]);
    const sis = Object.fromEntries((await API.get('/sistemas')).map(s => [s.id, s.nombre]));
    const pintar = () => {
      const filas = cul.filter(c => c.activo && (!soloMios || c.id_encargado === usuario.id));
      $('#c-body').innerHTML = `<div class="card">${esEnc ? `<label class="inline"><input type="checkbox" id="c-mios" ${soloMios ? 'checked' : ''}> Solo mis cultivos</label>` : ''}
        ${filas.length ? `<div class="table-wrap"><table><thead><tr><th>Cultivo</th><th>Especie</th><th>Sistema</th><th>Encargado</th>${puede ? '<th></th>' : ''}</tr></thead><tbody>
        ${filas.map(c => `<tr><td>${esc(c.nombre)}</td><td class="hint">${esc(c.especie || '—')}</td><td>${esc(sis[c.id_sistema] ?? c.id_sistema)}</td>
          <td>${puede ? `<select data-cid="${c.id}" aria-label="Encargado de ${esc(c.nombre)}"><option value="">— Sin encargado —</option>${enc.map(u => `<option value="${u.id}"${u.id === c.id_encargado ? ' selected' : ''}>${esc(u.nombre)}</option>`).join('')}</select>` : esc(c.encargado || '—')}</td>
          ${puede ? `<td><button class="btn sec sm" data-asig="${c.id}">Guardar</button></td>` : ''}</tr>`).join('')}</tbody></table></div>` : vacio(soloMios ? 'No tiene cultivos asignados.' : 'Sin cultivos activos.')}</div>`;
      const ck = $('#c-mios'); if (ck) ck.addEventListener('change', () => { soloMios = ck.checked; pintar(); });
      document.querySelectorAll('[data-asig]').forEach(b => b.addEventListener('click', async () => {
        const id = b.dataset.asig, v = document.querySelector(`select[data-cid="${id}"]`).value;
        try {
          await API.put(`/cultivos/${id}/encargado`, { id_encargado: v === '' ? null : Number(v) });
          const c = cul.find(x => String(x.id) === id); c.id_encargado = v === '' ? null : Number(v);
          c.encargado = (enc.find(u => String(u.id) === v) || {}).nombre || null; toast('Encargado asignado');
        } catch (e) { toast(e.message, true); }
      }));
    };
    pintar();
  } catch (e) { $('#c-body').innerHTML = errorBox(e.message); }
}

/* ================= CU02 Estado actual ================= */
async function vEstado() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Estado actual</h1><p class="sub">Última lectura de cada sensor. Se actualiza solo cada 10 segundos.</p><div id="aviso"></div><div id="kpis"></div><div id="gestion"></div><div id="devs">${cargando()}</div>`;
  const pintar = (est, fallo) => {
    ultimoEstado = est;
    $('#aviso').innerHTML = fallo ? `<div class="msg error" role="alert">Sin conexión con el servidor. Se muestran los últimos datos recibidos (${esc(fmtFecha(est.generado_en))}). Reintentando…</div>` : '';
    const enLinea = est.dispositivos.filter(d => d.conexion === 'en línea').length;
    $('#kpis').innerHTML = `<div class="grid g3" style="margin-bottom:14px">
      <div class="card kpi" style="margin:0"><span>Dispositivos en línea</span><b>${enLinea} / ${est.dispositivos.length}</b></div>
      <div class="card kpi" style="margin:0"><span>Alertas pendientes</span><b style="color:${est.alertas_pendientes ? 'var(--bad)' : 'inherit'}">${est.alertas_pendientes}</b></div>
      <div class="card kpi" style="margin:0"><span>Alertas en proceso</span><b>${est.alertas_en_proceso}</b></div></div>`;
    $('#devs').innerHTML = est.dispositivos.length ? est.dispositivos.map(d => `
      <div class="card"><div class="dev-head"><div><strong>${esc(d.nombre)}</strong> <span class="hint">${esc(d.codigo)} · ${esc(d.sistema)}</span><div class="hint">Cultivos: ${(d.cultivos || []).length ? esc(d.cultivos.join(', ')) : 'sin cultivos asociados'}</div></div>
        <div>${d.conexion === 'en línea' ? badge('En línea', 'b-ok') : badge('Sin conexión', 'b-bad')} <span class="hint">última comunicación ${esc(hace(d.ultima_comunicacion))}</span></div></div>
        <div class="table-wrap"><table><thead><tr><th>Variable</th><th>Valor</th><th>Rango permitido</th><th>Condición</th><th>Medido</th></tr></thead><tbody>
        ${d.sensores.map(s => `<tr><td>${esc(nombreVar(s.variable))}</td><td class="sensor-val">${s.valor ?? '—'} <span class="hint">${esc(s.unidad)}</span></td>
          <td>${s.minimo ?? '—'} a ${s.maximo ?? '—'}</td>
          <td>${s.condicion === 'normal' ? badge('Normal', 'b-ok') : s.condicion === 'fuera de rango' ? badge('Fuera de rango', 'b-bad') : badge('Sin datos', 'b-off')}</td>
          <td class="hint">${esc(hace(s.marca_tiempo))}</td></tr>`).join('') || '<tr><td colspan="5" class="hint">Sin sensores registrados</td></tr>'}
        </tbody></table></div></div>`).join('') : vacio('Aún no hay dispositivos registrados.');
  };
  const puedeGestion = ['Administrador', 'Supervisor'].includes(usuario.rol);
  const gestion = async () => {
    if (!puedeGestion) return;
    try {
      const ahora = new Date(), f = (d) => d.toISOString().slice(0, 19) + 'Z';
      const r = await API.get('/informes/gestion?' + new URLSearchParams({ desde: f(new Date(ahora - 864e5)), hasta: f(ahora) })), x = r.resumen;
      const it = (k, v, sub = '') => `<div><span class="hint">${esc(k)}</span><b>${esc(v)}</b>${sub ? `<small class="hint">${esc(sub)}</small>` : ''}</div>`;
      $('#gestion').innerHTML = `<div class="card resumen-gestion"><div class="dev-head"><strong>Resumen de gestión · últimas 24 horas</strong><button class="btn sec sm" id="ver-informe">Ver informe completo</button></div>
        <div class="rg-grid">${it('Mediciones recibidas', x.mediciones)}${it('Fuera de rango', x.pct_fuera_de_rango + ' %', x.mediciones_fuera_de_rango + ' mediciones')}
        ${it('Alertas del período', x.alertas_periodo, x.alertas_criticas + ' críticas')}${it('Alertas abiertas', x.alertas_abiertas_ahora)}
        ${it('Resolución media', x.tiempo_medio_resolucion_min === null ? '—' : x.tiempo_medio_resolucion_min + ' min', x.alertas_resueltas + ' resueltas')}</div></div>`;
      $('#ver-informe').addEventListener('click', () => irA('informe'));
    } catch (e) { /* el resumen es complementario: si falla, el estado se sigue mostrando */ }
  };
  const cargar = async () => {
    gestion();
    try { pintar(await API.get('/dashboard/estado'), false); }
    catch (e) {
      if (e.red && ultimoEstado) pintar(ultimoEstado, true);
      else if (vista === 'estado') $('#devs').innerHTML = errorBox(e.message);
    }
  };
  await cargar();
  timerEstado = setInterval(() => { if (vista === 'estado') cargar(); }, POLL_MS);
}

/* ================= CU03 / CU04 Alertas ================= */
async function vAlertas(filtro = '') {
  const m = $('#contenido');
  m.innerHTML = `<h1>Alertas</h1><p class="sub">Desviaciones de los parámetros del cultivo y caídas de conexión.</p>
    <div class="row"><label>Estado<select id="f-est"><option value="">Todas</option><option>Pendiente</option><option>En proceso</option><option>Resuelta</option></select></label></div>
    <div class="card" id="lista">${cargando()}</div>`;
  $('#f-est').value = filtro;
  $('#f-est').addEventListener('change', (e) => vAlertas(e.target.value));
  try {
    const as = await API.get('/alertas' + (filtro ? '?estado=' + encodeURIComponent(filtro) : ''));
    $('#lista').innerHTML = as.length ? `<div class="table-wrap"><table><thead><tr><th>Fecha</th><th>Severidad</th><th>Dispositivo</th><th>Cultivos afectados</th><th>Detalle</th><th>Estado</th><th>Responsable</th><th>Causa / solución</th><th></th></tr></thead><tbody>
      ${as.map(a => `<tr class="sev-${esc(a.severidad)}"><td>${esc(fmtFecha(a.creada_en))}</td><td>${badge(a.severidad, a.severidad === 'Crítica' ? 'b-bad' : 'b-warn')}</td>
      <td>${esc(a.dispositivo)}</td><td class="hint">${esc((a.cultivos || []).join(', ') || '—')}</td><td>${esc(a.mensaje)}</td>
      <td>${badge(a.estado, a.estado === 'Resuelta' ? 'b-ok' : a.estado === 'Pendiente' ? 'b-bad' : 'b-warn')}</td><td>${esc(a.gestionada_por || '—')}</td><td>${esc(a.causa || '—')}</td>
      <td style="white-space:nowrap">${a.estado === 'Pendiente' ? `<button class="btn sec sm" data-a="proc" data-id="${a.id}">Tomar</button> ` : ''}${a.estado !== 'Resuelta' ? `<button class="btn sm" data-a="res" data-id="${a.id}">Resolver</button>` : ''}</td></tr>`).join('')}
      </tbody></table></div>` : vacio('No hay alertas para este filtro.');
  } catch (e) { $('#lista').innerHTML = errorBox(e.message); }
}
$('#contenido').addEventListener('click', async (ev) => {
  const b = ev.target.closest('button[data-a]'); if (!b || vista !== 'alertas') return;
  const id = b.dataset.id;
  try {
    if (b.dataset.a === 'proc') await API.patch('/alertas/' + id, { estado: 'En proceso' });
    else {
      const d = await formulario('Resolver alerta', [{ n: 'causa', etq: 'Causa o solución aplicada', tipo: 'textarea', req: true, max: 255 }], {}, 'Resolver');
      if (!d) return;
      await API.patch('/alertas/' + id, { estado: 'Resuelta', causa: d.causa });
    }
    toast('Alerta actualizada'); vAlertas($('#f-est').value);
  } catch (e) { toast(e.message, true); vAlertas($('#f-est').value); }
});

/* ================= CU05 Histórico / CU12 CSV ================= */
async function vHistorico() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Histórico y tendencias</h1><p class="sub">Evolución de una variable en un período.</p><div id="h-body">${cargando()}</div>`;
  let est;
  try { est = await API.get('/dashboard/estado'); } catch (e) { $('#h-body').innerHTML = errorBox(e.message); return; }
  const sensores = est.dispositivos.flatMap(d => d.sensores.map(s => ({ ...s, disp: d.codigo })));
  if (!sensores.length) { $('#h-body').innerHTML = vacio('No hay sensores registrados.'); return; }
  const puedeExportar = ['Administrador', 'Supervisor'].includes(usuario.rol);
  $('#h-body').innerHTML = `<div class="card"><div class="row">
    <label>Sensor<select id="h-sen">${sensores.map(s => `<option value="${s.id}">${esc(s.disp)} · ${esc(nombreVar(s.variable))}</option>`).join('')}</select></label>
    <label>Período<select id="h-per"><option value="24h">Últimas 24 horas</option><option value="7d">Últimos 7 días</option><option value="30d">Últimos 30 días</option><option value="x">Personalizado</option></select></label>
    <label class="pers" hidden>Desde<input type="date" id="h-d"></label><label class="pers" hidden>Hasta<input type="date" id="h-h"></label>
    <button class="btn" id="h-go">Consultar</button>${puedeExportar ? '<button class="btn sec" id="h-csv">Exportar CSV</button>' : ''}</div>
    <div id="h-msg"></div><canvas class="chart" id="h-cv" aria-label="Gráfico de tendencia"></canvas><div id="h-stats" class="grid g3" style="margin-top:10px"></div></div>`;
  const rango = () => {
    const p = $('#h-per').value, ahora = new Date();
    if (p === 'x') return { desde: $('#h-d').value, hasta: $('#h-h').value };
    const ms = { '24h': 864e5, '7d': 7 * 864e5, '30d': 30 * 864e5 }[p];
    return { desde: new Date(ahora - ms).toISOString().slice(0, 19) + 'Z', hasta: ahora.toISOString().slice(0, 19) + 'Z' };
  };
  const qs = () => { const r = rango(); const q = new URLSearchParams({ id_sensor: $('#h-sen').value }); if (r.desde) q.set('desde', r.desde); if (r.hasta) q.set('hasta', r.hasta); return q; };
  $('#h-per').addEventListener('change', () => document.querySelectorAll('.pers').forEach(l => l.hidden = $('#h-per').value !== 'x'));
  const consultar = async () => {
    $('#h-msg').innerHTML = '';
    try {
      const r = await API.get('/historico?' + qs());
      const s = sensores.find(x => String(x.id) === $('#h-sen').value);
      dibujarLinea($('#h-cv'), r.puntos, { minimo: s.minimo, maximo: s.maximo });
      $('#h-stats').innerHTML = [['Mediciones', r.total], ['Mínimo', r.minimo ?? '—'], ['Máximo', r.maximo ?? '—'], ['Promedio', r.promedio ?? '—']]
        .map(([k, v]) => `<div class="card kpi" style="margin:0"><span>${k}</span><b>${esc(v)}</b></div>`).join('');
      if (!r.total) $('#h-msg').innerHTML = '<div class="msg info">No hay mediciones en este período.</div>';
    } catch (e) { $('#h-msg').innerHTML = errorBox(e.message); }
  };
  $('#h-go').addEventListener('click', consultar);
  if (puedeExportar) $('#h-csv').addEventListener('click', async () => {
    try {
      const blob = await API.blob('/historico/export.csv?' + qs());
      const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'historico_aquaplants.csv'; a.click(); URL.revokeObjectURL(a.href);
      toast('CSV descargado');
    } catch (e) { toast(e.message, true); }
  });
  window.onresize = () => { if (vista === 'historico') consultar(); };
  consultar();
}

/* ================= Informe de gestión ================= */
async function vInforme() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Informe de gestión</h1><p class="sub">Resumen del período: operación, calidad de los datos, alertas y desempeño por dispositivo.</p>
    <div class="card noimp"><div class="row"><label>Período<select id="i-per"><option value="24h">Últimas 24 horas</option><option value="7d">Últimos 7 días</option><option value="30d">Últimos 30 días</option></select></label>
    <button class="btn" id="i-go">Generar informe</button><button class="btn sec" id="i-imp">Imprimir / guardar PDF</button></div></div><div id="i-body">${cargando()}</div>`;
  const generar = async () => {
    const ms = { '24h': 864e5, '7d': 7 * 864e5, '30d': 30 * 864e5 }[$('#i-per').value], ahora = new Date();
    const q = new URLSearchParams({ desde: new Date(ahora - ms).toISOString().slice(0, 19) + 'Z', hasta: ahora.toISOString().slice(0, 19) + 'Z' });
    $('#i-body').innerHTML = cargando();
    try {
      const r = await API.get('/informes/gestion?' + q), x = r.resumen;
      const kpi = (k, v, sub = '') => `<div class="card kpi" style="margin:0"><span>${esc(k)}</span><b>${esc(v)}</b>${sub ? `<small>${esc(sub)}</small>` : ''}</div>`;
      $('#i-body').innerHTML = `<div class="card"><p class="sub" style="margin-top:0">Período: ${esc(fmtFecha(r.desde))} a ${esc(fmtFecha(r.hasta))} · Generado por ${esc(r.generado_por)} el ${esc(fmtFecha(r.generado_en))}</p>
        <h2>1. Resumen ejecutivo</h2><div class="grid g3">
        ${kpi('Dispositivos en línea', x.dispositivos_en_linea + ' / ' + x.dispositivos_activos, x.sensores_activos + ' sensores activos')}
        ${kpi('Mediciones recibidas', x.mediciones)}
        ${kpi('Fuera de rango', x.pct_fuera_de_rango + ' %', x.mediciones_fuera_de_rango + ' mediciones')}
        ${kpi('Alertas del período', x.alertas_periodo, x.alertas_criticas + ' críticas · ' + x.alertas_por_umbral + ' por umbral · ' + x.alertas_desconexion + ' por desconexión')}
        ${kpi('Alertas abiertas ahora', x.alertas_abiertas_ahora)}
        ${kpi('Tiempo medio de resolución', x.tiempo_medio_resolucion_min === null ? '—' : x.tiempo_medio_resolucion_min + ' min', x.alertas_resueltas + ' resueltas')}</div>
        <h2>2. Variables monitoreadas</h2>${r.por_variable.length ? `<div class="table-wrap"><table><thead><tr><th>Variable</th><th>Mediciones</th><th>Mínimo</th><th>Promedio</th><th>Máximo</th><th>Umbral</th><th>Fuera de rango</th></tr></thead><tbody>
        ${r.por_variable.map(v => `<tr><td>${esc(nombreVar(v.variable))}</td><td>${esc(v.mediciones)}</td><td>${esc(v.minimo)}</td><td>${esc(v.promedio)}</td><td>${esc(v.maximo)}</td><td>${v.umbral_min === null ? '—' : esc(v.umbral_min + ' – ' + v.umbral_max)}</td><td>${esc(v.fuera_de_rango + ' (' + v.pct_fuera + ' %)')}</td></tr>`).join('')}</tbody></table></div>` : vacio('Sin mediciones en el período.')}
        <h2>3. Desempeño por dispositivo</h2><div class="table-wrap"><table><thead><tr><th>Dispositivo</th><th>Instalación</th><th>Mediciones</th><th>Última comunicación</th></tr></thead><tbody>
        ${r.dispositivos.map(d => `<tr><td>${esc(d.codigo)} · ${esc(d.nombre)}</td><td>${esc(d.sistema)}</td><td>${esc((r.por_dispositivo.find(p => p.dispositivo === d.codigo) || {}).mediciones ?? 0)}</td><td>${esc(fmtFecha(d.ultima_comunicacion))}</td></tr>`).join('')}</tbody></table></div>
        <h2>4. Alertas del período</h2>${r.alertas.length ? `<div class="table-wrap"><table><thead><tr><th>Fecha</th><th>Dispositivo</th><th>Severidad</th><th>Detalle</th><th>Estado</th><th>Responsable</th><th>Causa</th></tr></thead><tbody>
        ${r.alertas.map(a => `<tr><td>${esc(fmtFecha(a.creada_en))}</td><td>${esc(a.dispositivo)}</td><td>${esc(a.severidad)}</td><td>${esc(a.mensaje)}</td><td>${esc(a.estado)}</td><td>${esc(a.gestionada_por || '—')}</td><td>${esc(a.causa ?? '—')}</td></tr>`).join('')}</tbody></table></div>` : vacio('Sin alertas en el período.')}
        <h2>5. Cultivos y su operación</h2><p class="sub" style="margin-top:0">Cada cultivo recibe las mediciones y alertas de los dispositivos de su sistema.</p>${(r.por_cultivo || []).length ? `<div class="table-wrap"><table><thead><tr><th>Cultivo</th><th>Especie</th><th>Sistema</th><th>Encargado</th><th>Dispositivos</th><th>Mediciones</th><th>Alertas</th><th>Abiertas</th><th>Bitácora</th></tr></thead><tbody>
        ${r.por_cultivo.map(c => `<tr><td>${esc(c.cultivo)}</td><td class="hint">${esc(c.especie || '—')}</td><td>${esc(c.sistema)}</td><td>${esc(c.encargado || '—')}</td><td>${esc(c.dispositivos)}</td><td>${esc(c.mediciones)}</td><td>${esc(c.alertas)}</td><td>${esc(c.alertas_abiertas)}</td><td>${esc(c.registros_bitacora)}</td></tr>`).join('')}</tbody></table></div>` : vacio('Sin cultivos activos.')}
        <h2>6. Comparación de encargados</h2><p class="sub" style="margin-top:0">Alertas atendidas son las que el encargado gestionó en el período; el tiempo de resolución va desde que se creó la alerta hasta que la resolvió.</p>${(r.por_encargado || []).length ? `<div class="table-wrap"><table><thead><tr><th>Encargado</th><th>Cultivos a cargo</th><th>Alertas atendidas</th><th>Resueltas</th><th>% resolución</th><th>Tiempo medio de resolución</th><th>Abiertas en sus cultivos</th><th>Registros de bitácora</th></tr></thead><tbody>
        ${r.por_encargado.map(e => `<tr><td>${esc(e.encargado)}</td><td>${esc(e.cultivos_a_cargo)}</td><td>${esc(e.alertas_atendidas)}</td><td>${esc(e.alertas_resueltas)}</td><td>${e.pct_resolucion === null ? '—' : esc(e.pct_resolucion) + ' %'}</td><td>${e.tiempo_medio_resolucion_min === null ? '—' : esc(e.tiempo_medio_resolucion_min) + ' min'}</td><td>${esc(e.alertas_abiertas_en_sus_cultivos)}</td><td>${esc(e.registros_bitacora)}</td></tr>`).join('')}</tbody></table></div>` : vacio('Sin encargados activos.')}
        <p class="sub">Registros de bitácora agrícola en el período: ${esc(x.registros_bitacora_agricola)}.</p></div>`;
    } catch (e) { $('#i-body').innerHTML = errorBox(e.message); }
  };
  $('#i-go').addEventListener('click', generar);
  $('#i-imp').addEventListener('click', () => window.print());
  generar();
}

/* ================= CU11 Bitácora ================= */
async function vBitacora(cat = 'agricola') {
  const m = $('#contenido'), esEnc = usuario.rol === 'Encargado', esAdm = usuario.rol === 'Administrador';
  m.innerHTML = `<h1>Bitácora</h1><p class="sub">${cat === 'agricola' ? 'Intervenciones realizadas sobre los cultivos.' : 'Registro de auditoría del sistema (solo Administrador).'}</p>
    ${esAdm ? `<div class="subtabs"><button data-c="agricola" aria-current="${cat === 'agricola'}">Agrícola</button><button data-c="auditoria" aria-current="${cat === 'auditoria'}">Auditoría</button></div>` : ''}
    ${esEnc && cat === 'agricola' ? '<div class="row"><button class="btn" id="b-nuevo">Registrar intervención</button></div>' : ''}
    <div class="card" id="b-lista">${cargando()}</div>`;
  m.querySelectorAll('.subtabs button').forEach(b => b.addEventListener('click', () => vBitacora(b.dataset.c)));
  if ($('#b-nuevo')) $('#b-nuevo').addEventListener('click', async () => {
    try {
      const cultivos = (await API.get('/cultivos')).filter(c => c.activo);
      const d = await formulario('Registrar intervención', [
        { n: 'id_cultivo', etq: 'Cultivo', tipo: 'select', opciones: cultivos.map(c => ({ v: c.id, t: c.nombre })), req: true },
        { n: 'accion', etq: 'Acción (siembra, cosecha, nutrientes, mantención…)', req: true },
        { n: 'detalle', etq: 'Detalle', tipo: 'textarea' }]);
      if (!d) return;
      d.id_cultivo = Number(d.id_cultivo);
      await API.post('/bitacora', d); toast('Registro guardado'); vBitacora('agricola');
    } catch (e) { toast(e.message, true); }
  });
  try {
    const f = await API.get('/bitacora?categoria=' + cat);
    $('#b-lista').innerHTML = f.length ? `<div class="table-wrap"><table><thead><tr><th>Fecha</th><th>Usuario</th>${cat === 'agricola' ? '<th>Cultivo</th>' : ''}<th>Acción</th><th>Detalle</th></tr></thead><tbody>
      ${f.map(x => `<tr><td>${esc(fmtFecha(x.creado_en))}</td><td>${esc(x.usuario || 'sistema')}</td>${cat === 'agricola' ? `<td>${esc(x.cultivo || '—')}</td>` : ''}<td>${esc(x.accion)}</td><td>${esc(x.detalle || '')}</td></tr>`).join('')}</tbody></table></div>` : vacio('Sin registros todavía.');
  } catch (e) { $('#b-lista').innerHTML = errorBox(e.message); }
}

/* ================= CU06 / CU07 / CU08 / CU13 Administración ================= */
const ENT = {
  usuarios: { titulo: 'Usuarios', ruta: '/usuarios', cols: [['nombre', 'Nombre'], ['email', 'Correo'], ['rol', 'Rol'], ['activo', 'Activo']] },
  sistemas: { titulo: 'Sistemas', ruta: '/sistemas', cols: [['nombre', 'Nombre'], ['ubicacion', 'Ubicación'], ['activo', 'Activo']] },
  cultivos: { titulo: 'Cultivos', ruta: '/cultivos', cols: [['nombre', 'Nombre'], ['especie', 'Especie'], ['fecha_inicio', 'Inicio'], ['encargado', 'Encargado'], ['activo', 'Activo']] },
  dispositivos: { titulo: 'Dispositivos', ruta: '/dispositivos', cols: [['codigo', 'Código'], ['nombre', 'Nombre'], ['latitud', 'Latitud'], ['longitud', 'Longitud'], ['ultima_comunicacion', 'Última comunicación'], ['activo', 'Activo']] },
  umbrales: { titulo: 'Umbrales', ruta: '/umbrales', cols: [['id_sistema', 'Sistema'], ['variable', 'Variable'], ['minimo', 'Mínimo'], ['maximo', 'Máximo']], sinBorrar: true },
  seguridad: { titulo: 'Seguridad', ruta: '/configuracion', especial: true },
  respaldos: { titulo: 'Respaldos', ruta: '/respaldos', cols: [['creado_en', 'Fecha'], ['tipo', 'Tipo'], ['archivo', 'Archivo'], ['tamano', 'Tamaño (B)'], ['estado', 'Estado']], solo: true },
};
let adminTab = 'usuarios', adminDatos = {}, adminVerElim = false;

async function vAdmin() {
  const m = $('#contenido');
  m.innerHTML = `<h1>Administración</h1><p class="sub">Gestión de usuarios, instalaciones, dispositivos, umbrales y respaldos.</p>
    <div class="subtabs" id="a-tabs">${Object.entries(ENT).map(([k, e]) => `<button data-t="${k}" aria-current="${k === adminTab}">${e.titulo}</button>`).join('')}</div>
    <div class="card" id="a-body">${cargando()}</div>`;
  $('#a-tabs').addEventListener('click', (e) => { const b = e.target.closest('button[data-t]'); if (b) { adminTab = b.dataset.t; vAdmin(); } });
  await adminTabla();
}

async function adminTabla() {
  const ent = ENT[adminTab], body = $('#a-body');
  if (ent.especial) return adminSeguridad(body);
  try {
    const [filas, sis, disp, enc] = await Promise.all([API.get(ent.ruta), API.get('/sistemas'), API.get('/dispositivos'), API.get('/encargados')]);
    adminDatos = { filas, sis, disp, enc };
    const mapa = { id_sistema: Object.fromEntries(sis.map(s => [s.id, s.nombre])), id_dispositivo: Object.fromEntries(disp.map(d => [d.id, d.codigo])) };
    const celda = (f, k) => {
      let v = f[k];
      if (k === 'activo') return v ? badge('Sí', 'b-ok') : badge('No', 'b-off');
      if (k === 'creado_en' || k === 'ultima_comunicacion') return esc(fmtFecha(v));
      if (k === 'estado') return badge(v, v === 'Completo' ? 'b-ok' : 'b-bad');
      if (mapa[k]) v = mapa[k][v] ?? v;
      return esc(v ?? '—');
    };
    const tieneActivo = ent.cols.some(c => c[0] === 'activo');
    const visibles = (tieneActivo && !adminVerElim) ? filas.filter(f => f.activo) : filas;
    body.innerHTML = `<div class="row">${ent.solo ? '<button class="btn" data-x="resp">Crear respaldo ahora</button>' : '<button class="btn" data-x="nuevo">Nuevo</button>'}
      ${tieneActivo ? `<label class="inline"><input type="checkbox" id="a-verelim" ${adminVerElim ? 'checked' : ''}> Mostrar inactivos</label>` : ''}</div>
      ${visibles.length ? `<div class="table-wrap"><table><thead><tr>${ent.cols.map(c => `<th>${c[1]}</th>`).join('')}${ent.solo ? '' : '<th></th>'}</tr></thead><tbody>
      ${visibles.map(f => `<tr>${ent.cols.map(c => `<td>${celda(f, c[0])}</td>`).join('')}${ent.solo ? '' : `<td style="white-space:nowrap"><button class="btn sec sm" data-x="edit" data-id="${f.id}">Editar</button>
        ${!ent.sinBorrar ? (f.activo ? ` <button class="btn sec sm" data-x="del" data-id="${f.id}">Desactivar</button>` : ` <button class="btn sec sm" data-x="act" data-id="${f.id}">Reactivar</button>`) : ''}${adminTab === 'dispositivos' ? ` <button class="btn sec sm" data-x="key" data-id="${f.id}">Regenerar clave</button>` : ''}</td>`}</tr>`).join('')}
      </tbody></table></div>` : vacio('Sin registros.')}`;
    const ck = $('#a-verelim');
    if (ck) ck.addEventListener('change', () => { adminVerElim = ck.checked; adminTabla(); });
  } catch (e) { body.innerHTML = errorBox(e.message); }
}

function camposDe(tab, edit) {
  const { sis, disp, enc } = adminDatos;
  const optEnc = [{ v: '', t: '— Sin encargado —' }, ...enc.map(u => ({ v: u.id, t: u.nombre }))];
  const optSis = sis.map(s => ({ v: s.id, t: s.nombre })), optDisp = disp.map(d => ({ v: d.id, t: d.codigo }));
  const optVar = Object.entries(VARIABLES).map(([v, t]) => ({ v, t }));
  return {
    usuarios: [{ n: 'nombre', etq: 'Nombre', req: true }, { n: 'email', etq: 'Correo', tipo: 'email', req: true },
      { n: 'clave', etq: 'Contraseña', tipo: 'password', req: !edit, ayuda: edit ? 'Déjela vacía para no cambiarla. ' : 'Mínimo 10 caracteres, con letras y números.' },
      { n: 'rol', etq: 'Rol', tipo: 'select', opciones: ['Administrador', 'Supervisor', 'Encargado', 'Técnico'].map(r => ({ v: r, t: r })) }, { n: 'activo', etq: 'Activo', tipo: 'checkbox' }],
    sistemas: [{ n: 'nombre', etq: 'Nombre', req: true }, { n: 'ubicacion', etq: 'Ubicación' }, { n: 'activo', etq: 'Activo', tipo: 'checkbox' }],
    cultivos: [{ n: 'id_sistema', etq: 'Sistema', tipo: 'select', opciones: optSis, req: true }, { n: 'nombre', etq: 'Nombre', req: true }, { n: 'especie', etq: 'Especie' },
      { n: 'fecha_inicio', etq: 'Fecha de inicio', tipo: 'date' }, { n: 'id_encargado', etq: 'Encargado', tipo: 'select', opciones: optEnc }, { n: 'activo', etq: 'Activo', tipo: 'checkbox' }],
    dispositivos: [{ n: 'id_sistema', etq: 'Sistema', tipo: 'select', opciones: optSis, req: true }, { n: 'codigo', etq: 'Código (único)', req: true, ph: 'AB-003' }, { n: 'nombre', etq: 'Nombre', req: true },
      { n: 'tipo', etq: 'Tipo', def: 'controlador' }, ...(edit ? [] : [{ n: 'variables', etq: 'Sensores a registrar', tipo: 'multi', opciones: optVar }]), { n: 'latitud', etq: 'Latitud (GPS)', tipo: 'number', step: 'any', ph: '-33.4489' }, { n: 'longitud', etq: 'Longitud (GPS)', tipo: 'number', step: 'any', ph: '-70.6693' }, { n: 'activo', etq: 'Activo', tipo: 'checkbox' }],
    umbrales: [{ n: 'id_sistema', etq: 'Sistema', tipo: 'select', opciones: optSis, req: true }, { n: 'variable', etq: 'Variable', tipo: 'select', opciones: optVar },
      { n: 'minimo', etq: 'Mínimo', tipo: 'number', step: 'any', req: true }, { n: 'maximo', etq: 'Máximo', tipo: 'number', step: 'any', req: true }],
  }[tab];
}

$('#contenido').addEventListener('click', async (ev) => {
  const b = ev.target.closest('button[data-x]'); if (!b || vista !== 'admin') return;
  const ent = ENT[adminTab], id = b.dataset.id, fila = adminDatos.filas.find(f => String(f.id) === id);
  try {
    if (b.dataset.x === 'resp') {
      b.disabled = true; const r = await API.post('/respaldos'); toast('Respaldo ' + r.estado.toLowerCase()); return adminTabla();
    }
    if (b.dataset.x === 'del') {
      if (!confirm('¿Desactivar este registro? Deja de usarse, pero se conserva su historial y podrá reactivarlo cuando quiera.')) return;
      await API.del(ent.ruta + '/' + id); toast('Registro desactivado'); return adminTabla();
    }
    if (b.dataset.x === 'act') {
      await API.post(ent.ruta + '/' + id + '/activar'); toast('Registro reactivado'); return adminTabla();
    }
    if (b.dataset.x === 'key') {
      if (!confirm('La clave actual dejará de funcionar. ¿Regenerar?')) return;
      const r = await API.post(`/dispositivos/${id}/regenerar-clave`); await dialogoClave(r.api_key, r.aviso); return adminTabla();
    }
    const edit = b.dataset.x === 'edit';
    const vals = edit ? { ...fila, clave: '' } : {};
    const d = await formulario((edit ? 'Editar ' : 'Nuevo ') + ({usuarios:'usuario',sistemas:'sistema',cultivos:'cultivo',dispositivos:'dispositivo',sensores:'sensor',umbrales:'umbral'})[adminTab], camposDe(adminTab, edit), vals);
    if (!d) return;
    ['id_sistema', 'id_dispositivo', 'id_encargado'].forEach(k => { if (k in d) d[k] = (d[k] === null || d[k] === '') ? null : Number(d[k]); });
    if (adminTab === 'usuarios' && !d.clave) delete d.clave;
    if (adminTab === 'sensores') d.unidad = null;
    if (adminTab === 'dispositivos' && edit) delete d.variables;
    const r = edit ? await API.put(ent.ruta + '/' + id, d) : await API.post(ent.ruta, d);
    toast('Guardado');
    if (r.api_key) await dialogoClave(r.api_key, r.aviso);
    adminTabla();
  } catch (e) { toast(e.message, true); if (b) b.disabled = false; }
});

iniciar();
