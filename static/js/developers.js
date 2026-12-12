const API = `${window.location.origin}/api/v1`;
const PUBLIC_API = 'https://wrapped.devmatei.com/api/v1';
const HIDDEN_CLIENTS = new Set(['unidentified', 'playground', 'resonus', 'sonosphere']);

const $ = (id) => document.getElementById(id);
const form = $('dev-form');
const provider = $('dev-provider');
const username = $('dev-username');
const range = $('dev-range');
const template = $('dev-template');
const format = $('dev-format');
const code = $('dev-code');
const status = $('dev-status');
const runButton = $('dev-run');
let lang = 'curl';
let lastUrl = null;

const lines = (id) => $(id).value.split('\n').map((line) => line.trim()).filter(Boolean).slice(0, 10);

function body() {
  const request = { template: template.value || 'black' };
  if (provider.value === 'custom') {
    const minutes = Number.parseInt($('dev-minutes').value, 10);
    request.data = {
      artists: lines('dev-artists'),
      tracks: lines('dev-tracks'),
      ...(Number.isFinite(minutes) && minutes >= 0 ? { minutes } : {}),
      ...($('dev-genre').value.trim() ? { genre: $('dev-genre').value.trim() } : {}),
    };
  } else {
    request.source = {
      type: 'provider',
      provider: provider.value,
      username: username.value.trim() || 'YOUR_USERNAME',
      range: { preset: range.value },
    };
  }
  request.format = format.value;
  return request;
}

function snippet(request) {
  const json = JSON.stringify(request, null, 2);
  const file = `wrapped.${request.format}`;
  if (lang === 'js') {
    return `const response = await fetch("${PUBLIC_API}/wrapped", {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "X-Wrapped-Client": "your-app",
  },
  body: JSON.stringify(${json.replace(/\n/g, '\n  ')}),
});
if (!response.ok) {
  const { error } = await response.json();
  throw new Error(error.message);
}
const poster = await response.blob();`;
  }
  if (lang === 'python') {
    const py = json.replace(/\btrue\b/g, 'True').replace(/\bfalse\b/g, 'False').replace(/\bnull\b/g, 'None');
    return `import requests

response = requests.post(
    "${PUBLIC_API}/wrapped",
    headers={"X-Wrapped-Client": "your-app"},
    json=${py.replace(/\n/g, '\n    ')},
    timeout=60,
)
response.raise_for_status()
with open("${file}", "wb") as poster:
    poster.write(response.content)`;
  }
  return `curl --fail-with-body ${PUBLIC_API}/wrapped \\
  -H 'Content-Type: application/json' \\
  -H 'X-Wrapped-Client: your-app' \\
  -d '${json.replace(/'/g, "'\\''")}' \\
  --output ${file}`;
}

function refresh() {
  const custom = provider.value === 'custom';
  $('dev-custom').hidden = !custom;
  $('dev-username-field').hidden = custom;
  $('dev-range-field').hidden = custom;
  code.textContent = snippet(body());
}

async function loadTemplates() {
  try {
    const response = await fetch(`${API}/templates?limit=50&sort=popular`);
    if (!response.ok) return;
    const { templates } = await response.json();
    const current = template.value;
    template.replaceChildren(...templates.map((entry) => {
      const option = document.createElement('option');
      option.value = entry.slug;
      option.textContent = entry.origin === 'community' ? `${entry.name} (community)` : entry.name;
      return option;
    }));
    template.value = templates.some((entry) => entry.slug === current) ? current : templates[0]?.slug || 'black';
    refresh();
  } catch {
    // keep the default option
  }
}

function showError(message) {
  status.textContent = message;
  status.classList.add('is-error');
}

async function run(event) {
  event.preventDefault();
  const request = body();
  if (request.source && request.source.username === 'YOUR_USERNAME') {
    showError('type a username first');
    username.focus();
    return;
  }
  if (request.data && !request.data.artists.length && !request.data.tracks.length) {
    showError('add at least one artist or track');
    return;
  }
  status.classList.remove('is-error');
  status.textContent = 'waiting on the server…';
  runButton.disabled = true;
  const started = performance.now();
  try {
    const response = await fetch(`${API}/wrapped`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Wrapped-Client': 'playground' },
      body: JSON.stringify(request),
    });
    if (!response.ok) {
      const { error } = await response.json().catch(() => ({}));
      const wait = [429, 503].includes(response.status) ? response.headers.get('Retry-After') : null;
      $('dev-meta').textContent = `HTTP ${response.status}${error ? ` · ${error.code}` : ''}`;
      showError(`${error ? error.message : 'something went wrong'}${wait ? ` retry after ${wait}s.` : ''}`);
      return;
    }
    const blob = await response.blob();
    if (lastUrl) URL.revokeObjectURL(lastUrl);
    lastUrl = URL.createObjectURL(blob);
    const image = $('dev-image');
    image.src = lastUrl;
    image.alt = `wrapped poster made with the ${request.template} template`;
    image.hidden = false;
    $('dev-empty').hidden = true;
    $('dev-download').href = lastUrl;
    $('dev-download').download = `wrapped-${request.template}.${request.format}`;
    $('dev-meta').textContent = `HTTP ${response.status} · ${blob.type} · ${Math.round(blob.size / 1024)} KB · ${((performance.now() - started) / 1000).toFixed(1)}s`;
    $('dev-download').hidden = false;
    status.textContent = '';
  } catch {
    showError("couldn't reach the api, check your connection");
  } finally {
    runButton.disabled = false;
  }
}

document.querySelectorAll('.dev-code__tabs [role="tab"]').forEach((tab) => {
  tab.addEventListener('click', () => {
    lang = tab.dataset.lang;
    document.querySelectorAll('.dev-code__tabs [role="tab"]').forEach((other) => {
      other.setAttribute('aria-selected', String(other === tab));
    });
    refresh();
  });
});

function copyButton(buttonId, sourceId) {
  const button = $(buttonId);
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText($(sourceId).textContent);
      button.textContent = 'copied';
    } catch {
      button.textContent = 'select it by hand';
    }
    setTimeout(() => { button.textContent = 'copy'; }, 1500);
  });
}

copyButton('dev-copy', 'dev-code');
copyButton('dev-prompt-copy', 'dev-prompt');

form.addEventListener('input', refresh);
form.addEventListener('change', refresh);
form.addEventListener('submit', run);
async function loadCount() {
  try {
    const response = await fetch('/metrics/stats');
    if (!response.ok) return;
    const stats = await response.json();
    const total = (stats.sources || {}).api;
    if (!total) return;
    const apps = Object.entries(stats.api_clients || {})
      .filter(([name]) => !HIDDEN_CLIENTS.has(name))
      .sort((a, b) => b[1] - a[1])
      .map(([name]) => name);
    const count = $('dev-count');
    const strong = document.createElement('strong');
    strong.textContent = total.toLocaleString('en');
    const names = apps.length > 1 ? `${apps.slice(0, -1).join(', ')} and ${apps.at(-1)}` : apps[0];
    count.replaceChildren(strong, ` posters made through the api so far${names ? `, by ${names} and a bunch of scripts` : ''}`);
    count.hidden = false;
  } catch {
    // the page works without it
  }
}

refresh();
loadTemplates();
loadCount();
