const results = document.querySelector('#results');
const details = document.querySelector('#details');
const status = document.querySelector('#status');
const search = document.querySelector('#search');
let view = 'profiles';
let requestVersion = 0;

async function api(path, body) {
  const username = document.querySelector('#username').value;
  const password = document.querySelector('#password').value;
  const credentials = btoa(String.fromCharCode(...new TextEncoder().encode(`${username}:${password}`)));
  const response = await fetch(`/cdp/cxs${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { Authorization: `Basic ${credentials}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
}

function collection(value, name) {
  if (!Array.isArray(value)) throw new Error(`Unexpected ${name} response from Unomi`);
  return value;
}

function table(headers, rows) {
  const wrapper = document.createElement('div');
  wrapper.className = 'table-wrap';
  const element = document.createElement('table');
  const head = element.createTHead().insertRow();
  headers.forEach(text => {
    const cell = document.createElement('th');
    cell.scope = 'col';
    cell.textContent = text;
    head.append(cell);
  });
  const body = element.createTBody();
  rows.forEach(row => {
    const tr = body.insertRow();
    row.forEach(value => {
      const cell = tr.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? '';
    });
  });
  wrapper.append(element);
  return wrapper;
}

function json(value) {
  const pre = document.createElement('pre');
  pre.textContent = JSON.stringify(value, null, 2);
  return pre;
}

async function load() {
  const version = ++requestVersion;
  const selectedView = view;
  results.replaceChildren();
  details.replaceChildren();
  status.textContent = 'Loading...';
  try {
    let rows;
    let headers;
    if (selectedView === 'profiles') {
      const query = document.querySelector('#query').value.trim();
      const response = await api('/profiles/search', { offset: 0, limit: 100, ...(query ? { text: query } : {}) });
      rows = collection(response.list, 'profiles').map(profile => {
        const button = document.createElement('button');
        button.textContent = profile.itemId;
        button.addEventListener('click', () => {
          details.replaceChildren(json(profile));
        });
        return [button, (profile.segments || []).join(', ')];
      });
      headers = ['Profile ID', 'Segments'];
    } else if (selectedView === 'segments') {
      const segments = collection(await api('/segments?size=-1'), 'segments');
      rows = await Promise.all(segments.map(async segment => {
        const id = encodeURIComponent(segment.id);
        const [definition, count] = await Promise.all([
          api(`/segments/${id}`), api(`/segments/${id}/count`),
        ]);
        return [segment.id, segment.name, count, json(definition.condition)];
      }));
      headers = ['Segment ID', 'Name', 'Members', 'Condition'];
    } else if (selectedView === 'events') {
      const response = await api('/events/search', { offset: 0, limit: 50, sortby: 'timeStamp:desc' });
      rows = collection(response.list, 'events').map(event => [
        event.timeStamp, event.eventType, event.profileId, json(event.properties || {}),
      ]);
      headers = ['Timestamp', 'Event type', 'Profile ID', 'Properties'];
    } else {
      const rules = collection(await api('/rules?size=-1'), 'rules');
      rows = rules.filter(rule => rule.enabled).map(rule => [rule.id, rule.name, rule.scope, rule.description]);
      headers = ['Rule ID', 'Name', 'Scope', 'Description'];
    }
    if (version !== requestVersion) return;
    status.textContent = rows.length ? `${rows.length} result(s)` : 'No results found.';
    if (rows.length) results.replaceChildren(table(headers, rows));
  } catch (error) {
    if (version === requestVersion) status.textContent = `Unable to load ${selectedView}: ${error.message}`;
    console.error(error);
  }
}

document.querySelectorAll('nav button').forEach(button => {
  button.addEventListener('click', () => {
    view = button.dataset.view;
    document.querySelectorAll('nav button').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    document.querySelector('#heading').textContent = button.textContent;
    search.hidden = view !== 'profiles';
    load();
  });
});
document.querySelector('#credentials').addEventListener('submit', event => { event.preventDefault(); load(); });
search.addEventListener('submit', event => { event.preventDefault(); load(); });
document.querySelector('#refresh').addEventListener('click', load);
load();
