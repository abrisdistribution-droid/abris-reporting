'use strict';

const byId = id => document.getElementById(id);
const dateTime = new Intl.DateTimeFormat('ru-RU', {
  dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Tashkent'
});
const formatted = value => value ? dateTime.format(new Date(value)) : '—';
const number = new Intl.NumberFormat('ru-RU');
let catalog = [];
let selectedEvent = '';

async function api(path, options) {
  const response = await fetch(path, options);
  if (response.status === 401) location.replace('/');
  if (!response.ok) throw new Error('Не удалось загрузить данные. Обновите страницу.');
  return response.json();
}

function row(values) {
  const element = document.createElement('tr');
  for (const value of values) {
    const cell = element.insertCell();
    if (value instanceof Node) cell.append(value);
    else cell.textContent = value ?? '—';
  }
  return element;
}

async function showEvent(eventId) {
  selectedEvent = eventId;
  const {events} = await api('/api/commercial?event=' + encodeURIComponent(eventId));
  if (selectedEvent !== eventId) return;
  const event = events.find(item => item.id === eventId);
  if (!event) return;
  byId('eventTitle').textContent = event.title;
  byId('registered').replaceChildren(...event.contacts.map(contact => row([
    contact.name, contact.email, contact.phone, contact.company, contact.job_title, formatted(contact.registered_at)
  ])));
  byId('unregisteredStatus').textContent = event.unregistered_emails === null
    ? 'Для сверки нужны актуальные списки приглашений и регистраций.'
    : event.unregistered_emails.length + ' email';
  byId('unregistered').replaceChildren(...(event.unregistered_emails ?? []).map(email => {
    const entry = document.createElement('li');
    entry.textContent = email;
    return entry;
  }));
  byId('catalog').hidden = true;
  byId('detail').hidden = false;
  byId('eventTitle').focus();
}

function reportError(error) {
  byId('status').textContent = error.message;
}

function element(tag, label, className) {
  const node = document.createElement(tag);
  node.textContent = label;
  if (className) node.className = className;
  return node;
}

function currentLanding(event) {
  return event.landing_page ? Boolean(event.landing_page.present) : Boolean(event.landing);
}

function card(event) {
  const article = element('article', '', 'panel landing-card');
  const page = event.landing_page;
  const removed = page && !page.present;
  let status = 'Статус не проверен';
  if (removed) {
    status = 'Лендинг удалён';
    article.classList.add('is-archived');
  }
  else if (!currentLanding(event)) status = 'История';
  else if (page?.state === 'active') status = 'Активен';
  else if (page?.state === 'disabled') status = 'Выключен';
  if (page?.stale && page.present) status += ' · устарело';
  article.append(element('span', event.vendor, 'badge'), ' ',
    element('span', status, removed ? 'badge stale' : page?.stale && page.present ? 'badge warn' : 'badge'),
    element('h2', event.title));

  if (event.schedule) { const s=event.schedule; article.append(element('p', [(s.dates||[]).map(d=>d.split('-').reverse().join('.')).join(' · ')||'Дата требует проверки',s.time,s.timezone,s.format==='online'?'Онлайн':s.format==='offline'?'Офлайн':'',s.city,s.venue,s.review].filter(Boolean).join(' · '),'schedule-info')); }
  const count = element('div', event.registrations === null ? '—' : number.format(event.registrations), 'registration-count');
  count.append(' ', element('small', 'регистраций'));
  article.append(count);
  if (event.unregistered !== null) {
    article.append(element('p', 'Из приглашённых без регистрации: ' + number.format(event.unregistered), 'note'));
  }
  const actions = element('div', '', 'actions');
  const button = element('button', 'Посмотреть участников');
  button.addEventListener('click', () => showEvent(event.id).catch(reportError));
  actions.append(button);
  if (currentLanding(event) && page?.state !== 'disabled' && event.landing && /^https?:\/\//i.test(event.landing)) {
    const link = element('a', 'Лендинг', 'button');
    link.href = event.landing;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    actions.append(link);
  }
  const suffix = event.archived ? ' · архив списка' : event.stale ? ' · данные с задержкой' : '';
  article.append(actions, element('small', event.updated_at
    ? 'Список обновлён: ' + formatted(event.updated_at) + suffix
    : 'Данные регистраций ещё не загружены'));
  return article;
}

function renderCatalog() {
  const scope = byId('scope').value;
  const events = catalog.filter(event => {
    if (scope === 'undated') return event.reporting_undated;
    return event.reporting_eligible && (scope === 'all' || event.event_phase === scope);
  });
  byId('events').replaceChildren(...events.map(card));
  byId('status').textContent = events.length ? `${events.length} лендингов · учёт с 01.10.2026, UTC+5. События без подтверждённой даты показаны отдельно и не входят в общий итог.` : 'В этом разделе пока нет мероприятий.';
}

function showCatalog() {
  selectedEvent = '';
  byId('catalog').hidden = false;
  byId('detail').hidden = true;
  renderCatalog();
}

async function refresh() {
  const {events} = await api('/api/commercial');
  catalog = events;
  if (selectedEvent) await showEvent(selectedEvent);
  else renderCatalog();
}

byId('scope').addEventListener('change', renderCatalog);
byId('navEvents').addEventListener('click', showCatalog);
byId('backEvents').addEventListener('click', showCatalog);
byId('refresh').addEventListener('click', () => refresh().catch(reportError));
refresh().catch(reportError);

byId('logout').addEventListener('click', async () => {
  try {
    const {csrf} = await api('/api/session');
    await api('/logout', {method: 'POST', headers: {'X-CSRF-Token': csrf}});
    location.replace('/');
  } catch (error) {
    reportError(error);
  }
});

for (const button of document.querySelectorAll('[data-landing-scope]')) {
    button.addEventListener('click', () => {
        const scope = byId('scope');
        if (scope.value === button.dataset.landingScope) return;
        scope.value = button.dataset.landingScope;
        for (const option of document.querySelectorAll('[data-landing-scope]')) {
            option.setAttribute('aria-pressed', String(option === button));
        }
        scope.dispatchEvent(new Event('change'));
    });
}
