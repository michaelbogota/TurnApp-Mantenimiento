'use strict';
/* TurnApp MVP — frontend sin dependencias. Todo el contenido dinámico se inserta con
   textContent / createTextNode (nunca innerHTML) para evitar XSS. */

const app = document.getElementById('app');
const nav = document.getElementById('nav');
const toastEl = document.getElementById('toast');
let token = localStorage.getItem('turnapp_token');
let me = null;
let view = 'home';
let shopsCache = [];
let book = freshBooking();
let barberDate = isoDate(0);
let refreshTimer = null;

function freshBooking() { return { shop: null, barber: null, service: null, date: '', time: '', slots: [] }; }

function isoDate(offsetDays) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
const money = (n) => '$' + n.toLocaleString('es-CO');
const niceDate = (iso) => new Date(iso + 'T00:00:00').toLocaleDateString('es-CO', { weekday: 'short', day: 'numeric', month: 'short' });

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'class') n.className = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) n.append(kid instanceof Node ? kid : document.createTextNode(kid));
  return n;
}

let toastTimer;
function toast(msg, isError = false) {
  toastEl.textContent = msg;
  toastEl.className = 'show' + (isError ? ' error' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (toastEl.className = ''), 3500);
}

async function api(path, { method = 'GET', body, noRedirect = false } = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = 'Bearer ' + token;
  let res;
  try {
    res = await fetch('/api' + path, { method, headers, body: body ? JSON.stringify(body) : undefined });
  } catch {
    throw new Error('No hay conexión con el servidor. Revise su red e intente de nuevo');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && token && !noRedirect) { clearSession(); go('auth'); }
    throw new Error(data.error || 'Ocurrió un error inesperado');
  }
  return data;
}

function clearSession() {
  token = null; me = null;
  localStorage.removeItem('turnapp_token');
  book = freshBooking();
}

/* ---------- navegación ---------- */
function renderNav() {
  const items = !me ? [] : me.role === 'barbero'
    ? [['barber', 'Agenda'], ['logout', 'Salir']]
    : [['home', 'Inicio'], ['book', 'Reservar'], ['turns', 'Mis turnos'], ['logout', 'Salir']];
  nav.replaceChildren(...items.map(([id, label]) =>
    el('button', { type: 'button', 'aria-current': id === view ? 'page' : false, onclick: () => (id === 'logout' ? logout() : go(id)) }, label)));
}

async function logout() {
  try { await api('/logout', { method: 'POST', noRedirect: true }); } catch { /* sesión ya inválida */ }
  clearSession();
  go('auth');
}

async function go(v) {
  view = v;
  clearInterval(refreshTimer);
  renderNav();
  try {
    if (v === 'auth') renderAuth('login');
    else if (v === 'home') { await renderHome(); refreshTimer = setInterval(renderHome, 20000); }
    else if (v === 'book') await renderBook();
    else if (v === 'turns') await renderTurns();
    else if (v === 'barber') { await renderBarber(); refreshTimer = setInterval(renderBarber, 20000); }
  } catch (e) { toast(e.message, true); }
  app.focus({ preventScroll: true });
}

/* ---------- autenticación ---------- */
function field(id, label, type, extra = {}) {
  return el('div', { class: 'field' }, el('label', { for: id }, label), el('input', { id, name: id, type, required: true, ...extra }));
}

function renderAuth(mode) {
  const isLogin = mode === 'login';
  const form = el('form', { novalidate: true, onsubmit: (e) => submitAuth(e, isLogin) },
    isLogin ? [] : field('name', 'Nombre completo', 'text', { autocomplete: 'name', maxlength: 80 }),
    field('email', 'Correo electrónico', 'email', { autocomplete: 'email', placeholder: 'correo@email.com' }),
    field('password', 'Contraseña', 'password', { autocomplete: isLogin ? 'current-password' : 'new-password', maxlength: 128 }),
    isLogin ? [] : el('p', { class: 'hint' }, 'Mínimo 8 caracteres, con letras y números.'),
    el('button', { class: 'btn btn-primary btn-block', type: 'submit' }, isLogin ? 'Iniciar sesión' : 'Crear cuenta'));
  app.replaceChildren(el('section', { class: 'card auth' },
    el('h1', {}, 'Tu turno, sin filas'),
    el('p', { class: 'muted' }, 'Reserva en tu barbería y consulta cuánto falta para que te atiendan.'),
    el('div', { class: 'tabs', role: 'tablist' },
      el('button', { type: 'button', role: 'tab', 'aria-selected': String(isLogin), onclick: () => renderAuth('login') }, 'Ingresar'),
      el('button', { type: 'button', role: 'tab', 'aria-selected': String(!isLogin), onclick: () => renderAuth('register') }, 'Crear cuenta')),
    form));
}

async function submitAuth(e, isLogin) {
  e.preventDefault();
  const f = e.target;
  const email = f.email.value.trim(), password = f.password.value;
  if (!email || !password || (!isLogin && !f.name.value.trim())) return toast('Complete todos los campos', true);
  const btn = f.querySelector('button[type=submit]');
  btn.disabled = true;
  try {
    if (!isLogin) await api('/register', { method: 'POST', body: { name: f.name.value.trim(), email, password }, noRedirect: true });
    const r = await api('/login', { method: 'POST', body: { email, password }, noRedirect: true });
    token = r.token; me = r.user;
    localStorage.setItem('turnapp_token', token);
    toast(`Bienvenido, ${me.name}`);
    go(me.role === 'barbero' ? 'barber' : 'home');
  } catch (err) { toast(err.message, true); btn.disabled = false; }
}

/* ---------- inicio (cliente) ---------- */
function turnCard(t, { withCancel = false } = {}) {
  const info = [el('strong', {}, `${t.service} · ${money(t.price)}`),
    el('div', { class: 'muted' }, `${t.shop} — ${t.barber} · ${niceDate(t.date)} ${t.time}`)];
  if (t.position) info.push(el('div', { class: 'wait' }, t.wait_minutes ? `Hay ${t.position - 1} antes que usted · espera aprox. ${t.wait_minutes} min` : 'Es el siguiente en ser atendido'));
  const right = [el('span', { class: `badge b-${t.status}` }, t.status)];
  if (withCancel && t.status === 'pendiente') right.push(el('button', { class: 'btn btn-outline btn-sm', type: 'button', onclick: () => cancelTurn(t) }, 'Cancelar'));
  return el('article', { class: 'card row' }, el('div', { class: 'row' }, t.position ? el('span', { class: 'num', 'aria-label': `Turno ${t.position}` }, '#' + t.position) : [], el('div', {}, info)), el('div', { class: 'row' }, right));
}

async function renderHome() {
  if (view !== 'home') return;
  const [turns, shops] = await Promise.all([api('/turns/mine'), api('/shops')]);
  if (view !== 'home') return;
  shopsCache = shops;
  const upcoming = turns.filter((t) => t.status === 'pendiente' && t.date >= isoDate(0)).sort((a, b) => (a.date + a.time).localeCompare(b.date + b.time));
  app.replaceChildren(el('div', {},
    el('h1', {}, `Hola, ${me.name}`),
    el('h2', {}, 'Tu próximo turno'),
    upcoming.length ? turnCard(upcoming[0]) : el('div', { class: 'card muted' }, 'No tienes turnos pendientes. ¡Reserva el primero!'),
    el('h2', {}, 'Barberías disponibles'),
    el('div', { class: 'grid' }, shops.map((s) => el('article', { class: 'card' },
      el('strong', {}, s.name), el('div', { class: 'muted' }, `Zona ${s.zone}`),
      el('ul', { class: 'muted', style: 'margin:10px 0 12px 18px' }, s.barbers.map((b) => el('li', {}, `${b.name}: ${b.waiting === 0 ? 'sin cola hoy' : b.waiting + ' en cola hoy'}`))),
      el('button', { class: 'btn btn-primary btn-block', type: 'button', onclick: () => { book = { ...freshBooking(), shop: s }; go('book'); } }, 'Reservar aquí'))))));
}

/* ---------- reservar ---------- */
function choice(items) {
  return el('div', { class: 'choice' }, items.map((i) => el('button', { type: 'button', 'aria-pressed': String(i.on), onclick: i.click }, i.label)));
}

async function renderBook() {
  if (!shopsCache.length) shopsCache = await api('/shops');
  if (book.shop) book.shop = shopsCache.find((s) => s.id === book.shop.id) || null;
  draw();
}

async function loadSlots() {
  book.time = '';
  if (book.barber && book.date) {
    try { book.slots = await api(`/slots?barber_id=${book.barber.id}&date=${book.date}`); }
    catch (e) { toast(e.message, true); book.slots = []; }
  } else book.slots = [];
  draw();
}

function draw() {
  const b = book;
  const root = el('div', {}, el('h1', {}, 'Reservar turno'), el('p', { class: 'muted' }, 'Elige barbería, barbero, servicio y hora.'));
  root.append(el('h2', {}, '1. Barbería'), choice(shopsCache.map((s) => ({ label: `${s.name} · ${s.zone}`, on: b.shop?.id === s.id, click: () => { book = { ...freshBooking(), shop: s }; draw(); } }))));
  if (b.shop) {
    root.append(el('h2', {}, '2. Barbero'), choice(b.shop.barbers.map((x) => ({ label: `${x.name} (${x.waiting} en cola hoy)`, on: b.barber?.id === x.id, click: () => { b.barber = x; loadSlots(); } }))));
    root.append(el('h2', {}, '3. Servicio'), choice(b.shop.services.map((s) => ({ label: `${s.name} — ${money(s.price)} · ${s.minutes} min`, on: b.service?.id === s.id, click: () => { b.service = s; draw(); } }))));
    root.append(el('h2', {}, '4. Fecha'), el('div', { class: 'field' }, el('label', { for: 'date' }, 'Día del turno (hasta 30 días)'),
      el('input', { id: 'date', type: 'date', min: isoDate(0), max: isoDate(30), value: b.date, onchange: (e) => { b.date = e.target.value; loadSlots(); } })));
    if (b.barber && b.date) {
      root.append(el('h2', {}, '5. Hora'));
      root.append(b.slots.some((s) => s.available)
        ? el('div', { class: 'slots', role: 'group', 'aria-label': 'Horas disponibles' }, b.slots.map((s) => el('button', { type: 'button', disabled: !s.available, 'aria-pressed': String(b.time === s.time), onclick: () => { b.time = s.time; draw(); } }, s.time)))
        : el('p', { class: 'muted' }, 'No hay horas disponibles ese día. Pruebe con otra fecha u otro barbero.'));
    }
  }
  const ready = b.shop && b.barber && b.service && b.date && b.time;
  if (ready) root.append(el('div', { class: 'summary' }, `Resumen: ${b.service.name} (${money(b.service.price)}) con ${b.barber.name} en ${b.shop.name}, ${niceDate(b.date)} a las ${b.time}.`));
  root.append(el('button', { class: 'btn btn-primary btn-block', type: 'button', disabled: !ready, onclick: confirmBooking }, 'Confirmar reserva'));
  app.replaceChildren(root);
}

async function confirmBooking() {
  const b = book;
  try {
    await api('/turns', { method: 'POST', body: { barber_id: b.barber.id, service_id: b.service.id, date: b.date, time: b.time } });
    toast('¡Turno reservado!');
    book = freshBooking();
    go('turns');
  } catch (e) { toast(e.message, true); loadSlots(); }
}

/* ---------- mis turnos ---------- */
async function renderTurns() {
  const turns = await api('/turns/mine');
  app.replaceChildren(el('div', {}, el('h1', {}, 'Mis turnos'),
    turns.length ? turns.map((t) => turnCard(t, { withCancel: true })) : el('div', { class: 'card muted' }, 'Aún no tienes turnos.')));
}

async function cancelTurn(t) {
  if (!confirm(`¿Cancelar el turno de ${t.service} el ${niceDate(t.date)} a las ${t.time}?`)) return;
  try { await api(`/turns/${t.id}/cancel`, { method: 'POST' }); toast('Turno cancelado'); } catch (e) { toast(e.message, true); }
  go(view);
}

/* ---------- panel barbero ---------- */
async function renderBarber() {
  if (view !== 'barber') return;
  const rows = await api(`/barber/agenda?date=${barberDate}`);
  const resumen = await api(`/barber/summary?date=${barberDate}`);
  if (view !== 'barber') return;
  const done = rows.filter((r) => r.status === 'atendido').length, pend = rows.filter((r) => r.status === 'pendiente').length;
  app.replaceChildren(el('div', {},
    el('h1', {}, 'Agenda del barbero'),
    el('div', { class: 'field' }, el('label', { for: 'bdate' }, 'Fecha'), el('input', { id: 'bdate', type: 'date', value: barberDate, onchange: (e) => { barberDate = e.target.value || isoDate(0); renderBarber(); } })),
    el('p', { class: 'muted' }, `${rows.length} turnos · ${done} atendidos · ${pend} pendientes`),
    el('p', { class: 'muted' }, `Ingresos del día: ${money(resumen.income)} · ${resumen.cancelado} cancelados`),
    rows.length ? rows.map((r) => el('article', { class: 'card row' },
      el('div', { class: 'row' }, el('span', { class: 'num' }, r.time), el('div', {}, el('strong', {}, r.client), el('div', { class: 'muted' }, `${r.service} · ${money(r.price)}`))),
      el('div', { class: 'row' }, el('span', { class: `badge b-${r.status}` }, r.status),
        r.status === 'pendiente' ? [el('button', { class: 'btn btn-secondary btn-sm', type: 'button', onclick: () => setStatus(r, 'atendido') }, 'Marcar atendido'),
          el('button', { class: 'btn btn-outline btn-sm', type: 'button', onclick: () => setStatus(r, 'cancelado') }, 'Cancelar')] : []))
    ) : el('div', { class: 'card muted' }, 'No hay turnos para esta fecha.')));
}

async function setStatus(r, status) {
  try { await api(`/turns/${r.id}/status`, { method: 'POST', body: { status } }); toast('Turno actualizado'); } catch (e) { toast(e.message, true); }
  renderBarber();
}

/* ---------- arranque ---------- */
(async function init() {
  if (token) {
    try { me = await api('/me', { noRedirect: true }); } catch { clearSession(); }
  }
  go(me ? (me.role === 'barbero' ? 'barber' : 'home') : 'auth');
})();
