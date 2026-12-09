import { normaliseTemplate, prepareBackgroundImage, renderTemplate } from './templates/engine.js';
import { getSampleData, getSampleSamples } from './templates/sample-data.js';
import { getSampleArt } from './templates/sample-art.js';
import { loadFonts, templateFontFamilies } from './fonts.js';

const $ = (id) => document.getElementById(id);
const loginForm = $('adm-login');
const keyInput = $('admin-key');
const shell = $('adm-shell');
const statusEl = $('admin-status');
const KEY_STORAGE = 'wrappedReviewKey';
const WINDOW_STORAGE = 'wrappedAdminWindow';
const REFRESH_MS = 30000;
const SVG = 'http://www.w3.org/2000/svg';
const NODE_COLORS = ['var(--accent)', '#7dd3fc', '#fda4af', '#bef264', '#fcd34d'];

let stats = null;
let loadedAt = 0;
let refreshTimer = null;
let usageWindow = '7d';

class UnauthorizedError extends Error {}

function storage(name, value) {
  try {
    if (value === undefined) return sessionStorage.getItem(name) || '';
    if (value) sessionStorage.setItem(name, value);
    else sessionStorage.removeItem(name);
  } catch (error) {}
  return '';
}

const getKey = () => storage(KEY_STORAGE);

async function parseError(response) {
  const fallback = `request failed (${response.status})`;
  try {
    if ((response.headers.get('content-type') || '').includes('application/json')) {
      const body = await response.json();
      return body.description || body.error || fallback;
    }
    return (await response.text()).replace(/<[^>]+>/g, '').trim() || fallback;
  } catch (error) {
    return fallback;
  }
}

async function call(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { ...(options.headers || {}), Authorization: `Bearer ${getKey()}` },
  });
  if (response.status === 401) throw new UnauthorizedError();
  if (!response.ok) throw new Error(await parseError(response));
  return response.json();
}

const post = (url, body) => call(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

function setStatus(message, tone = 'info') {
  statusEl.hidden = !message;
  statusEl.textContent = message || '';
  statusEl.dataset.tone = tone;
}

function handleError(error, what) {
  if (error instanceof UnauthorizedError) {
    logout('signed out, sign in again');
    return;
  }
  setStatus(`${what}: ${error.message}`, 'error');
}

function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  Object.entries(props).forEach(([name, value]) => {
    if (value === undefined || value === null || value === false) return;
    if (name === 'text') node.textContent = value;
    else if (name === 'className') node.className = value;
    else if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? '' : value);
  });
  [].concat(children).forEach((child) => {
    if (child === null || child === undefined || child === false) return;
    node.append(child instanceof Node ? child : String(child));
  });
  return node;
}

function svg(tag, attrs = {}, children = []) {
  const node = document.createElementNS(SVG, tag);
  Object.entries(attrs).forEach(([name, value]) => node.setAttribute(name, value));
  [].concat(children).forEach((child) => child && node.append(child));
  return node;
}

const num = (value) => (value === null || value === undefined ? '-' : Number(value).toLocaleString('en-US'));
const ms = (value) => (value === null || value === undefined ? '-' : `${Math.round(value)} ms`);
const sum = (values) => values.reduce((total, value) => total + (value || 0), 0);
const sumValues = (object) => sum(Object.values(object || {}));

function duration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '-';
  const s = Math.max(0, Math.round(seconds));
  if (s < 90) return `${s}s`;
  if (s < 5400) return `${Math.round(s / 60)}m`;
  if (s < 172800) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
}

function ago(iso) {
  const time = Date.parse(iso);
  return Number.isNaN(time) ? '' : `${duration((Date.now() - time) / 1000)} ago`;
}

function tone(value, warn, bad) {
  if (value === null || value === undefined || Number.isNaN(value)) return '';
  if (value >= bad) return 'bad';
  if (value >= warn) return 'warn';
  return 'ok';
}

const worst = (tones) => (tones.includes('bad') ? 'bad' : tones.includes('warn') ? 'warn' : 'ok');

function change(now, before) {
  if (!before) return null;
  const pct = ((now - before) / before) * 100;
  return el('span', { className: `adm-change ${pct >= 0 ? 'up' : 'down'}`, text: `${pct >= 0 ? '+' : ''}${pct.toFixed(0)}%` });
}

function table(head, rows) {
  return el('table', { className: 'adm-table' }, [
    el('thead', {}, el('tr', {}, head.map((cell) => el('th', { text: cell })))),
    el('tbody', {}, rows.map((cells) => el('tr', {}, cells.map((cell) => (
      cell instanceof Node ? el('td', {}, cell) : el('td', { text: cell })
    ))))),
  ]);
}

function kv(pairs) {
  return el('dl', { className: 'adm-kv' }, pairs.filter(Boolean).flatMap(([label, value, state]) => [
    el('dt', { text: label }),
    el('dd', { className: state && state !== 'ok' ? state : null }, value),
  ]));
}

/* usage */

function dailyTotals(wraps) {
  const nodes = Object.entries(wraps.nodes || {}).filter(([name]) => name !== 'legacy');
  return {
    nodes: nodes.map(([name]) => name),
    days: (wraps.days || []).map((day) => {
      const byNode = nodes.map(([, counts]) => counts[day] || 0);
      return { day, byNode, total: sum(byNode) };
    }),
  };
}

function renderFigures(daily) {
  const totals = daily.days.map((day) => day.total);
  const last = (count, offset = 0) => sum(totals.slice(Math.max(0, totals.length - count - offset), totals.length - offset));
  const figures = [
    ['today', last(1), last(1, 1), 'vs yesterday'],
    ['yesterday', last(1, 1), last(1, 2), 'vs the day before'],
    ['last 7 days', last(7), last(7, 7), 'vs the week before'],
    ['last 30 days', last(30), last(30, 30), 'vs the 30 before'],
  ];
  $('adm-figures').replaceChildren(...figures.map(([label, value, before, hint]) => el('div', { className: 'adm-figure' }, [
    el('span', { className: 'adm-figure__label', text: label }),
    el('strong', { text: num(value) }),
    el('span', { className: 'adm-figure__hint' }, before ? [change(value, before), ` ${hint}`] : 'nothing to compare yet'),
  ])));
}

function renderChart(daily) {
  const days = daily.days.slice(-30);
  const max = Math.max(1, ...days.map((day) => day.total));
  const width = 600;
  const height = 120;
  const gap = 3;
  const barWidth = width / Math.max(days.length, 1) - gap;
  const chart = svg('svg', { viewBox: `0 0 ${width} ${height + 18}`, class: 'adm-chart__svg', role: 'img', 'aria-label': 'wraps per day, last 30 days' });
  [0.5, 1].forEach((share) => {
    chart.append(svg('line', { x1: 0, x2: width, y1: height - height * share, y2: height - height * share, class: 'adm-chart__grid' }));
  });
  days.forEach((day, index) => {
    const x = index * (barWidth + gap);
    let y = height;
    const split = daily.nodes.length > 1 ? ` (${daily.nodes.map((name, i) => `${name} ${num(day.byNode[i])}`).join(', ')})` : '';
    const group = svg('g', { class: 'adm-chart__day' }, svg('title', {}, document.createTextNode(`${day.day}: ${num(day.total)}${split}`)));
    group.append(svg('rect', { x, y: 0, width: barWidth, height, class: 'adm-chart__hit' }));
    day.byNode.forEach((count, nodeIndex) => {
      if (!count) return;
      const barHeight = Math.max(1.5, (count / max) * height);
      y -= barHeight;
      group.append(svg('rect', { x, y, width: barWidth, height: barHeight, rx: 1.5, fill: NODE_COLORS[nodeIndex % NODE_COLORS.length] }));
    });
    chart.append(group);
    if ((index % 7 === 0 && days.length - 1 - index >= 4) || index === days.length - 1) {
      chart.append(svg('text', { x: x + barWidth / 2, y: height + 14, 'text-anchor': 'middle', class: 'adm-chart__label' }, document.createTextNode(day.day.slice(5).replace('-', '/'))));
    }
  });
  const legend = daily.nodes.length > 1 ? el('div', { className: 'adm-legend' }, daily.nodes.map((name, index) => el('span', {}, [
    el('i', { style: `background:${NODE_COLORS[index % NODE_COLORS.length]}` }), name,
  ]))) : null;
  $('adm-chart').replaceChildren(
    el('div', { className: 'adm-chart__head' }, [el('h3', { text: 'wraps per day' }), el('span', { className: 'adm-muted', text: `best day ${num(max)}` }), legend]),
    chart,
  );
}

function barList(title, entries, windowKey) {
  const rows = Object.entries(entries || {})
    .map(([name, counts]) => [name, counts[windowKey] || 0])
    .filter(([, count]) => count > 0)
    .sort((a, b) => b[1] - a[1]);
  const total = sum(rows.map(([, count]) => count));
  const top = rows[0] ? rows[0][1] : 1;
  const label = (name) => (title === 'countries' && name.length === 2 ? name.toUpperCase() : name.replace(/-/g, ' '));
  return el('div', { className: 'adm-bars' }, [
    el('h3', {}, [title, el('span', { className: 'adm-muted', text: num(total) })]),
    rows.length ? el('ol', {}, rows.slice(0, 10).map(([name, count]) => el('li', {}, [
      el('span', { className: 'adm-bars__name', text: label(name), title: label(name) }),
      el('span', { className: 'adm-bars__track' }, el('span', { style: `width:${Math.max(2, (count / top) * 100)}%` })),
      el('span', { className: 'adm-bars__count', text: num(count) }),
      el('span', { className: 'adm-bars__share', text: `${Math.round((count / total) * 100)}%` }),
    ]))) : el('p', { className: 'adm-muted', text: 'nothing in this window' }),
  ]);
}

function renderUsage() {
  if (!stats) return;
  const daily = dailyTotals(stats.wraps || {});
  renderFigures(daily);
  renderChart(daily);
  const usage = stats.usage || {};
  const order = [['services', 'services'], ['templates', 'templates'], ['api clients', 'api clients'],
    ['countries', 'countries'], ['devices', 'devices'], ['sources', 'site or api']];
  $('adm-usage').replaceChildren(...order.map(([key, title]) => barList(title, usage[key], usageWindow)));
  document.querySelectorAll('#adm-window button').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.window === usageWindow));
  });
}

/* nodes */

function trafficChart(perMinute) {
  const max = Math.max(1, ...perMinute);
  const chart = svg('svg', { viewBox: `0 0 ${perMinute.length * 5} 48`, preserveAspectRatio: 'none', class: 'adm-traffic', 'aria-hidden': 'true' });
  perMinute.forEach((value, index) => {
    const height = value ? Math.max(1.5, (value / max) * 46) : 0;
    chart.append(svg('rect', { x: index * 5, y: 48 - height, width: 3.5, height, rx: 1 }));
  });
  return el('div', { className: 'adm-traffic-wrap' }, [
    chart,
    el('div', { className: 'adm-traffic__axis' }, [el('span', { text: '60 min ago' }), el('span', { text: `busiest minute ${num(max)}` }), el('span', { text: 'now' })]),
  ]);
}

function nodeHealth(node) {
  if (node.error) return 'down';
  if (node.outdated) return 'warn';
  const traffic = node.traffic || {};
  const host = node.host || {};
  const last5 = traffic.last_5_minutes || {};
  const errorShare = sumValues(last5) ? (last5['5xx'] || 0) / sumValues(last5) : 0;
  const memory = host.memory_mb || {};
  const results = ((node.cluster || {}).check || {}).results || [];
  return worst([
    tone(errorShare * 100, 2, 10),
    tone((host.pressure_60s || {}).io, 30, 60),
    memory.total ? tone(1 - memory.available / memory.total, 0.85, 0.95) : 'ok',
    results.some((result) => (result.problems || []).length) ? 'warn' : 'ok',
  ]);
}

function tile(label, value, state, hint) {
  return el('div', { className: `adm-tile ${state || ''}` }, [
    el('span', { className: 'adm-tile__label', text: label }),
    el('strong', { text: value }),
    hint ? el('span', { className: 'adm-tile__hint', text: hint }) : null,
  ]);
}

function section(title, body, open = true) {
  if (!body) return null;
  return el('details', { className: 'adm-section', open }, [el('summary', { text: title }), body]);
}

function nodeCard(node) {
  const health = nodeHealth(node);
  if (node.error) {
    return el('article', { className: 'adm-node is-down' }, [
      el('header', { className: 'adm-node__head' }, [
        el('span', { className: 'adm-dot down' }),
        el('h3', { text: node.node }),
        el('span', { className: 'adm-muted adm-mono', text: node.url || '' }),
      ]),
      el('p', { className: 'adm-node__down', text: `can't reach it (${node.error}). the other nodes keep serving without it.` }),
    ]);
  }
  if (node.outdated) {
    return el('article', { className: 'adm-node' }, [
      el('header', { className: 'adm-node__head' }, [
        el('span', { className: 'adm-dot warn' }),
        el('h3', { text: node.node }),
        el('span', { className: 'adm-muted adm-mono', text: node.url || '' }),
      ]),
      el('p', { className: 'adm-node__down', text: "it answers, but not with stats. it's either on an older version or has a different CLUSTER_SECRET." }),
    ]);
  }
  const host = node.host || {};
  const app = node.app || {};
  const traffic = node.traffic || {};
  const pressure = host.pressure_60s || {};
  const memory = host.memory_mb || {};
  const disk = host.disk_gb || {};
  const requests = traffic.requests || {};
  const latency = traffic.latency_ms || {};
  const last5 = traffic.last_5_minutes || {};
  const last5Total = sumValues(last5);
  const errorShare = last5Total ? ((last5['5xx'] || 0) / last5Total) * 100 : 0;
  const p95 = Math.max(0, ...['api', 'site api', 'pages'].map((group) => (latency[group] || {}).p95 || 0));

  const statusCells = (statuses) => [
    num(statuses['2xx'] || 0), num(statuses['3xx'] || 0), num(statuses['4xx'] || 0),
    el('span', { className: statuses['429'] ? 'warn' : null, text: num(statuses['429'] || 0) }),
    el('span', { className: statuses['5xx'] ? 'bad' : null, text: num(statuses['5xx'] || 0) }),
  ];
  const groups = Object.keys(requests).sort((a, b) => sumValues(requests[b]) - sumValues(requests[a]));
  const requestTable = groups.length ? table(['', '2xx', '3xx', '4xx', '429', '5xx', 'p50', 'p95'], groups.map((group) => [
    group, ...statusCells(requests[group]), ms((latency[group] || {}).p50), ms((latency[group] || {}).p95),
  ])) : el('p', { className: 'adm-muted', text: 'no requests yet' });

  const endpoints = Object.entries(traffic.endpoints || {}).slice(0, 15);
  const endpointTable = endpoints.length ? table(['endpoint', '2xx', '3xx', '4xx', '429', '5xx'], endpoints.map(([name, statuses]) => [
    name.replace(/^[a-z0-9_]+\./, '').replace(/_/g, ' '), ...statusCells(statuses),
  ])) : null;

  const upstream = Object.entries(traffic.upstream || {});
  const upstreamTable = upstream.length ? table(['host', 'calls', '429', 'failed', 'avg'], upstream.map(([name, entry]) => [
    name.replace(/^(api|ws|www)\./, ''),
    num(entry.calls),
    el('span', { className: entry.limited ? 'warn' : null, text: num(entry.limited) }),
    el('span', { className: entry.errors ? 'bad' : null, text: num(entry.errors) }),
    ms(entry.avg_ms),
  ])) : el('p', { className: 'adm-muted', text: 'no upstream calls this hour' });

  const slow = node.slow || [];
  const slowTable = slow.length ? table(['when', 'what', 'status', 'took', 'where the time went'], slow.map((entry) => {
    const steps = Object.entries(entry.phases || {}).sort((a, b) => b[1] - a[1]).map(([name, value]) => `${name} ${ms(value)}`);
    const timed = sum(Object.values(entry.phases || {}));
    if (timed < entry.ms * 0.8) steps.push(`untimed ${ms(entry.ms - timed)}`);
    const hosts = Object.entries(entry.upstream || {}).map(([name, value]) => `${name.replace(/^(api|ws|www)\./, '')} ${value.calls}x ${ms(value.ms)}${value.failed ? `, ${value.failed} failed` : ''}`);
    const extra = [entry.client && `client ${entry.client}`, entry.bytes_in && `${entry.bytes_in < 10240 ? (entry.bytes_in / 1024).toFixed(1) : num(Math.round(entry.bytes_in / 1024))} KB in`].filter(Boolean);
    return [
      `${duration(node.at - entry.at)} ago`,
      `${entry.group} ${entry.endpoint.replace(/_/g, ' ')}`,
      el('span', { className: entry.status >= 500 ? 'bad' : entry.status >= 400 ? 'warn' : null, text: String(entry.status) }),
      el('span', { className: entry.ms >= 8000 ? 'bad' : 'warn', text: ms(entry.ms) }),
      [steps.join(', '), hosts.length ? `upstream: ${hosts.join(', ')}` : '', extra.join(', ')].filter(Boolean).join(' · '),
    ];
  })) : el('p', { className: 'adm-muted', text: 'nothing slow lately' });
  if (slow.length) slowTable.classList.add('adm-slow');

  const renders = traffic.renders || {};
  const events = Object.entries(traffic.events || {});
  const art = events.filter(([name]) => name.startsWith('art '));
  const artTotal = sum(art.map(([, count]) => count));
  const other = events.filter(([name]) => !name.startsWith('art '));
  const clusterInfo = node.cluster || {};
  const check = clusterInfo.check || {};
  const problems = (check.results || []).flatMap((result) => result.problems || []);

  const boxPairs = [
    ['app', `up ${duration(node.at - app.up_since)}, ${app.workers} worker${app.workers === 1 ? '' : 's'}, ${num(app.rss_mb)} MB`],
    host.load && ['load', `${host.load.join('  ')} on ${host.cpus} cpus`, tone(host.load[0] / (host.cpus || 1), 1, 2)],
    pressure.cpu !== undefined && ['cpu pressure', `${pressure.cpu}%`, tone(pressure.cpu, 30, 60)],
    pressure.memory !== undefined && ['mem pressure', `${pressure.memory}%`, tone(pressure.memory, 20, 50)],
    memory.total && ['memory', `${num(memory.available)} MB free of ${num(memory.total)}, ${num(memory.swap_used)} MB swap`, tone(1 - memory.available / memory.total, 0.85, 0.95)],
    disk.total && ['disk', `${disk.free} GB free of ${disk.total}`, tone(1 - disk.free / disk.total, 0.85, 0.95)],
    host.db_mb && ['databases', Object.entries(host.db_mb).map(([name, size]) => `${name} ${size} MB`).join(', ')],
    host.uptime_s && ['host up', duration(host.uptime_s)],
  ];
  const activityPairs = [
    ['renders', `${num(renders.ok || 0)} ok, ${num(renders.failed || 0)} failed, p50 ${ms((latency.render || {}).p50)}`, renders.failed ? 'warn' : ''],
    artTotal && ['album art', art.map(([name, count]) => `${name.slice(4)} ${Math.round((count / artTotal) * 100)}%`).join(', ')],
    ...other.map(([name, count]) => [name, num(count), name.endsWith('rejected') ? 'warn' : '']),
  ];
  const clusterPairs = clusterInfo.peers ? [
    ...clusterInfo.peers.map((peer) => [peer.url.replace(/^https?:\/\//, ''), peer.down ? 'down, skipping it' : 'reachable', peer.down ? 'bad' : '']),
    ['queued for primary', num(clusterInfo.outbox), clusterInfo.outbox ? 'warn' : ''],
    ['pushes waiting', clusterInfo.pushes_waiting ? 'yes' : 'no', clusterInfo.pushes_waiting ? 'warn' : ''],
    ['config check', check.checked_at ? (problems.length ? `${problems.length} difference${problems.length === 1 ? '' : 's'}` : `matches, checked ${duration(node.at - check.checked_at)} ago`) : 'not run yet', problems.length ? 'warn' : ''],
  ] : null;

  return el('article', { className: `adm-node is-${health}` }, [
    el('header', { className: 'adm-node__head' }, [
      el('span', { className: `adm-dot ${health}` }),
      el('h3', { text: node.node }),
      el('span', { className: 'adm-pill', text: node.role }),
      el('span', { className: 'adm-muted adm-mono', text: node.version }),
    ]),
    el('div', { className: 'adm-tiles' }, [
      tile('requests', `${num(Math.round(last5Total / 5))}/min`, '', 'last 5 min'),
      tile('5xx', `${errorShare.toFixed(errorShare && errorShare < 10 ? 1 : 0)}%`, tone(errorShare, 2, 10), 'last 5 min'),
      tile('slowest p95', p95 ? ms(p95) : '-', tone(p95, 3000, 8000), 'pages and apis'),
      tile('io pressure', pressure.io !== undefined ? `${pressure.io}%` : '-', tone(pressure.io, 30, 60), 'last minute'),
      tile('memory free', memory.total ? `${Math.round((memory.available / memory.total) * 100)}%` : '-', memory.total ? tone(1 - memory.available / memory.total, 0.85, 0.95) : '', memory.total ? `${num(memory.available)} MB` : ''),
    ]),
    trafficChart(traffic.per_minute || []),
    el('div', { className: 'adm-node__grid' }, [
      section('requests, last hour', requestTable),
      section('upstream apis, last hour', upstreamTable),
      section('box', kv(boxPairs)),
      section('activity, last hour', kv(activityPairs)),
      clusterPairs ? section('cluster', el('div', {}, [
        kv(clusterPairs),
        problems.length ? el('ul', { className: 'adm-problems' }, problems.map((problem) => el('li', { text: problem }))) : null,
      ])) : null,
      section('busiest endpoints', endpointTable, false),
    ]),
    section(`slow requests${slow.length ? ` (${slow.length})` : ''}`, slowTable, slow.length > 0),
  ]);
}

function renderNodes() {
  if (!stats) return;
  const nodes = stats.nodes || [];
  $('adm-nodes').replaceChildren(...nodes.map(nodeCard));
  $('adm-health').replaceChildren(...nodes.map((node) => {
    const health = nodeHealth(node);
    return el('a', { href: '#nodes', className: 'adm-health__item', title: node.error ? `can't reach ${node.node}` : node.outdated ? `${node.node} needs an update` : `${node.node}: ${health}` }, [
      el('span', { className: `adm-dot ${health}` }), node.node,
    ]);
  }));
}

async function loadStats() {
  try {
    stats = await call('/api/admin/stats');
    loadedAt = Date.now();
    renderUsage();
    renderNodes();
    tickUpdated();
    if (statusEl.dataset.tone === 'error') setStatus('');
  } catch (error) {
    handleError(error, 'stats');
  }
}

function tickUpdated() {
  $('adm-updated').textContent = loadedAt ? `updated ${duration((Date.now() - loadedAt) / 1000)} ago, every 30s` : '';
}

/* templates */

const SAMPLES = getSampleSamples();
const lightbox = $('adm-lightbox');

function drawTemplate(canvas, submission, sampleId) {
  const template = normaliseTemplate(submission.template);
  const sample = getSampleData(sampleId);
  canvas.width = template.canvas.width;
  canvas.height = template.canvas.height;
  const ctx = canvas.getContext('2d');
  prepareBackgroundImage(template, () => {
    loadFonts(templateFontFamilies(template)).then(() => getSampleArt()).then((art) => {
      renderTemplate(ctx, template, { data: sample.data, art, artTransform: {} });
    });
  }, () => {});
}

function templateFacts(template) {
  const elements = Array.isArray(template.elements) ? template.elements : [];
  const fonts = [...new Set(elements.map((item) => item.font && item.font.family).filter(Boolean))];
  const background = template.background || {};
  const backgroundText = background.type === 'image' ? 'uploaded image' : background.type === 'gradient'
    ? `gradient ${(background.colors || []).join(' to ')}` : `solid ${background.color || ''}`;
  const kinds = elements.reduce((counts, item) => ({ ...counts, [item.kind]: (counts[item.kind] || 0) + 1 }), {});
  const artwork = template.artwork || {};
  return [
    ['slug', template.slug || '-'],
    ['canvas', `${(template.canvas || {}).width} x ${(template.canvas || {}).height}`],
    ['background', backgroundText],
    ['artwork', artwork.enabled === false ? 'off' : `${artwork.size || '?'} px${artwork.frame ? ', framed' : ''}`],
    ['elements', Object.entries(kinds).map(([kind, count]) => `${count} ${kind}`).join(', ') || 'none'],
    ['fonts', fonts.join(', ') || 'default'],
    ['category', ((template.meta || {}).category) || '-'],
  ];
}

function downloadJson(submission) {
  const blob = new Blob([JSON.stringify(submission.template, null, 2)], { type: 'application/json' });
  const link = el('a', { href: URL.createObjectURL(blob), download: `${(submission.template || {}).slug || 'template'}.json` });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function makeCard(submission) {
  const template = submission.template || {};
  const creator = submission.creator || {};
  let sampleId = SAMPLES[0].id;
  const canvas = el('canvas', { role: 'img', 'aria-label': `${template.name || 'untitled'} preview` });
  const card = el('article', { className: 'adm-sub' });

  const samples = el('div', { className: 'adm-seg adm-seg--small', role: 'group', 'aria-label': 'sample data' }, SAMPLES.map((sample, index) => el('button', {
    type: 'button',
    title: sample.description,
    'aria-pressed': String(index === 0),
    text: sample.label.toLowerCase(),
    onclick: (event) => {
      sampleId = sample.id;
      samples.querySelectorAll('button').forEach((button) => button.setAttribute('aria-pressed', String(button === event.currentTarget)));
      drawTemplate(canvas, submission, sampleId);
    },
  })));

  const note = el('input', { type: 'text', className: 'adm-sub__note', placeholder: 'note for the log and discord (optional)', maxlength: '300' });
  const approve = el('button', { type: 'button', className: 'btn', text: 'approve', disabled: submission.slug_taken });
  const reject = el('button', { type: 'button', className: 'btn btn--ghost', text: 'reject' });

  const decide = async (action) => {
    approve.disabled = true;
    reject.disabled = true;
    try {
      await post('/api/templates/review', { action, submission_id: submission.submission_id, note: note.value.trim() });
      card.classList.add('is-gone');
      setTimeout(() => { card.remove(); updateQueueTitle(); }, 200);
      setStatus(`${action === 'approve' ? 'approved' : 'rejected'} ${template.name || template.slug}`, action === 'approve' ? 'success' : 'info');
      loadPending(false);
    } catch (error) {
      handleError(error, action);
      approve.disabled = Boolean(submission.slug_taken);
      reject.disabled = false;
    }
  };
  approve.addEventListener('click', () => decide('approve'));
  reject.addEventListener('click', () => {
    if (reject.dataset.armed) {
      decide('reject');
      return;
    }
    reject.dataset.armed = '1';
    reject.textContent = 'click again to reject';
    setTimeout(() => { delete reject.dataset.armed; reject.textContent = 'reject'; }, 4000);
  });

  const published = submission.creator_published || 0;
  card.append(
    el('div', { className: 'adm-sub__side' }, [
      el('button', { type: 'button', className: 'adm-sub__preview', title: 'open big', onclick: () => openLightbox(submission, sampleId) }, canvas),
      samples,
    ]),
    el('div', { className: 'adm-sub__body' }, [
      el('header', {}, [
        el('h3', { text: template.name || 'untitled' }),
        el('p', { className: 'adm-sub__by' }, [
          el('span', { text: creator.name || 'unknown' }),
          el('span', { className: 'adm-sub__badge', text: published ? `${published} in the library` : 'first template' }),
          el('span', { className: 'adm-muted', text: ago(submission.created_at) || submission.created_at || '' }),
        ]),
      ]),
      submission.slug_taken ? el('p', { className: 'adm-sub__warn', text: `"${template.slug}" is already taken, so approving would fail. reject it and ask them to rename it.` }) : null,
      submission.reason ? el('blockquote', { className: 'adm-sub__reason', text: submission.reason }) : null,
      kv(templateFacts(template)),
      el('div', { className: 'adm-sub__decide' }, [
        note,
        el('div', { className: 'adm-sub__actions' }, [
          approve, reject,
          el('button', { type: 'button', className: 'adm-link', text: 'download json', onclick: () => downloadJson(submission) }),
        ]),
      ]),
    ]),
  );
  drawTemplate(canvas, submission, sampleId);
  return card;
}

function openLightbox(submission, sampleId) {
  drawTemplate($('adm-lightbox-canvas'), submission, sampleId);
  lightbox.showModal();
}

$('adm-lightbox-close').addEventListener('click', () => lightbox.close());
lightbox.addEventListener('click', (event) => { if (event.target === lightbox) lightbox.close(); });

function updateQueueTitle() {
  const list = $('admin-list');
  const count = list.querySelectorAll('.adm-sub:not(.is-gone)').length;
  $('adm-queue-title').textContent = count ? `${count} waiting` : 'waiting';
  $('adm-pending-count').hidden = !count;
  $('adm-pending-count').textContent = count ? String(count) : '';
  if (!count && !list.querySelector('.adm-empty')) {
    list.replaceChildren(el('p', { className: 'adm-empty', text: 'queue is empty' }));
  }
}

function renderLog(entries) {
  $('adm-log').replaceChildren(...(entries.length ? entries.map((entry) => el('li', { className: `is-${entry.action}` }, [
    el('span', { className: 'adm-log__action', text: entry.action === 'approve' ? 'approved' : 'rejected' }),
    el('span', { className: 'adm-log__name', text: entry.name || entry.slug }),
    el('span', { className: 'adm-muted', text: `${entry.creator || 'unknown'}, ${ago(entry.at)}` }),
    entry.note ? el('span', { className: 'adm-log__note', text: entry.note }) : null,
  ])) : [el('li', { className: 'adm-muted', text: 'nothing reviewed yet' })]));
}

async function loadPending(redraw = true) {
  try {
    const payload = await post('/api/templates/review', { action: 'list' });
    renderLog(Array.isArray(payload.recent) ? payload.recent : []);
    if (redraw) {
      const pending = Array.isArray(payload.pending) ? payload.pending : [];
      $('admin-list').replaceChildren(...pending.map(makeCard));
    }
    updateQueueTitle();
  } catch (error) {
    handleError(error, 'submissions');
  }
}

/* settings */

function renderDiscord(state) {
  const where = { env: 'from this node\'s env', 'admin page': 'set on this page', 'another node\'s env': 'from another node\'s env' }[state.source] || state.source;
  $('adm-discord-state').replaceChildren(state.set
    ? el('span', { className: 'ok' }, [el('span', { className: 'adm-dot ok' }), `webhook set (${state.hint}), ${where}`])
    : el('span', { className: 'warn' }, [el('span', { className: 'adm-dot warn' }), 'no webhook yet']));
  $('adm-discord-ping').value = state.mention || '';
  $('adm-discord-url').disabled = state.source === 'env';
  $('adm-discord-clear').hidden = !state.set || state.source !== 'admin page';
}

async function discordAction(body, done) {
  try {
    const state = await post('/api/admin/discord', body);
    renderDiscord(state);
    if (done) setStatus(done, 'success');
  } catch (error) {
    handleError(error, 'discord');
  }
}

$('adm-discord').addEventListener('submit', (event) => {
  event.preventDefault();
  const url = $('adm-discord-url').value.trim();
  const body = { action: 'save', mention: $('adm-discord-ping').value.trim() };
  if (url) body.url = url;
  $('adm-discord-url').value = '';
  discordAction(body, 'saved, the other nodes pick it up in a few minutes');
});
$('adm-discord-test').addEventListener('click', () => discordAction({ action: 'test' }, 'test sent, check the channel'));
$('adm-discord-clear').addEventListener('click', () => discordAction({ action: 'save', url: '' }, 'webhook removed'));

/* accounts */

let me = null;
const allowed = (permission) => !permission || (me && me.can.includes(permission));

async function publicPost(url, body) {
  const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!response.ok) throw new Error(await parseError(response));
  return response.json();
}

function inviteLink(token) {
  return `${location.origin}/admin#invite=${encodeURIComponent(token)}`;
}

function showLink(result) {
  $('adm-link-out').hidden = false;
  $('adm-link-value').value = inviteLink(result.token);
  $('adm-link-value').select();
  setStatus(`${result.reset ? 'reset' : 'invite'} link for ${result.name} is ready, it works once for 48 hours`, 'success');
}

function renderAccounts(data) {
  const roles = ['owner', 'admin', 'reviewer'];
  const users = data.users || [];
  const rows = users.map((user) => {
    const select = el('select', { 'aria-label': `role for ${user.name}` }, roles.map((role) => el('option', { value: role, text: role, selected: role === user.role })));
    select.addEventListener('change', () => accountsAction({ action: 'role', name: user.name, role: select.value }, `${user.name} is ${select.value} now`));
    const remove = el('button', { type: 'button', className: 'adm-link adm-link--danger', text: 'remove' });
    remove.addEventListener('click', () => {
      if (!remove.dataset.armed) {
        remove.dataset.armed = '1';
        remove.textContent = 'sure?';
        setTimeout(() => { delete remove.dataset.armed; remove.textContent = 'remove'; }, 4000);
        return;
      }
      accountsAction({ action: 'remove', name: user.name }, `removed ${user.name}`);
    });
    const reset = el('button', { type: 'button', className: 'adm-link', text: 'reset link' });
    reset.addEventListener('click', async () => {
      try {
        showLink(await post('/api/admin/accounts', { action: 'invite', name: user.name }));
        loadAccounts();
      } catch (error) {
        handleError(error, 'reset');
      }
    });
    return [
      el('span', {}, [user.name, me && me.name === user.name ? el('span', { className: 'adm-muted', text: ' (you)' }) : null]),
      select,
      user.last_login ? `${duration(Date.now() / 1000 - user.last_login)} ago` : 'never',
      el('span', { className: 'adm-people__actions' }, [reset, remove]),
    ];
  });
  $('adm-people').replaceChildren(...(users.length ? [...table(['name', 'role', 'last seen', ''], rows).childNodes] : [
    el('caption', { className: 'adm-muted', text: 'no accounts yet, you\'re using the admin key. make yourself one first.' }),
  ]));
  $('adm-invites').replaceChildren(...(data.invites || []).map((invite) => el('li', {}, [
    el('span', { text: `${invite.name}: ${invite.reset ? 'reset' : 'invite'} link not used yet, ${duration(invite.expires - Date.now() / 1000)} left` }),
    invite.reset ? null : el('button', { type: 'button', className: 'adm-link', text: 'cancel', onclick: () => accountsAction({ action: 'remove', name: invite.name }, 'link cancelled') }),
  ])));
}

async function accountsAction(body, done) {
  try {
    renderAccounts(await post('/api/admin/accounts', body));
    if (done) setStatus(done, 'success');
  } catch (error) {
    handleError(error, 'accounts');
    loadAccounts();
  }
}

const loadAccounts = () => accountsAction({ action: 'list' });

$('adm-invite-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    showLink(await post('/api/admin/accounts', { action: 'invite', name: $('adm-new-name').value.trim(), role: $('adm-new-role').value }));
    $('adm-new-name').value = '';
    loadAccounts();
  } catch (error) {
    handleError(error, 'invite');
  }
});

$('adm-link-copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText($('adm-link-value').value);
    $('adm-link-copy').textContent = 'copied';
  } catch (error) {
    $('adm-link-value').select();
  }
  setTimeout(() => { $('adm-link-copy').textContent = 'copy'; }, 2000);
});

$('adm-password').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    const result = await post('/api/admin/password', { current: $('adm-pw-current').value, password: $('adm-pw-new').value });
    storage(KEY_STORAGE, result.token);
    event.target.reset();
    setStatus('password changed', 'success');
  } catch (error) {
    handleError(error, 'password');
  }
});

/* wiring */

function firstAllowedTab() {
  const link = [...document.querySelectorAll('.adm-tab')].find((item) => !item.hidden);
  return link ? link.dataset.tab : 'settings';
}

function currentTab() {
  const tab = location.hash.slice(1);
  const link = document.querySelector(`.adm-tab[data-tab="${tab}"]`);
  return link && !link.hidden ? tab : firstAllowedTab();
}

function showTab() {
  if (location.hash.startsWith('#invite=')) return;
  const tab = currentTab();
  document.querySelectorAll('[data-panel]').forEach((panel) => { panel.hidden = panel.dataset.panel !== tab; });
  document.querySelectorAll('.adm-tab').forEach((link) => {
    if (link.dataset.tab === tab) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  if (tab === 'accounts') loadAccounts();
}

function setLoginMode(useKey) {
  $('adm-login-key').hidden = !useKey;
  $('adm-login-account').hidden = useKey;
  $('adm-login-switch').textContent = useKey ? 'sign in with a name instead' : 'use the admin key instead';
  (useKey ? keyInput : $('adm-login-name')).focus();
}

function logout(message = '') {
  storage(KEY_STORAGE, '');
  clearInterval(refreshTimer);
  stats = null;
  me = null;
  shell.hidden = true;
  $('adm-invite').hidden = true;
  loginForm.hidden = false;
  loginForm.reset();
  $('adm-login-status').textContent = message;
  $('adm-login-status').dataset.tone = message ? 'error' : 'info';
  setLoginMode(false);
}

async function start() {
  if (!getKey()) {
    logout();
    return;
  }
  try {
    me = await post('/api/admin/me', {});
  } catch (error) {
    if (error instanceof UnauthorizedError) logout('signed out, sign in again');
    else logout(error.message);
    return;
  }
  loginForm.hidden = true;
  $('adm-invite').hidden = true;
  shell.hidden = false;
  setStatus('');
  $('adm-whoami').textContent = me.key ? 'admin key' : `${me.name}, ${me.role}`;
  document.querySelectorAll('[data-needs]').forEach((node) => { node.hidden = !allowed(node.dataset.needs); });
  $('adm-password').hidden = Boolean(me.key);
  $('adm-health').hidden = !allowed('stats');
  document.querySelector('#adm-discord button[type="submit"]').disabled = !allowed('discord-edit');
  $('adm-discord-url').disabled = !allowed('discord-edit');
  $('adm-discord-ping').disabled = !allowed('discord-edit');
  showTab();
  if (allowed('stats')) loadStats();
  if (allowed('review')) loadPending();
  if (allowed('discord')) discordAction({ action: 'status' });
  clearInterval(refreshTimer);
  refreshTimer = setInterval(() => {
    if (!document.hidden && allowed('stats') && ['usage', 'nodes'].includes(currentTab())) loadStats();
  }, REFRESH_MS);
}

loginForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const status = $('adm-login-status');
  if (!$('adm-login-key').hidden) {
    const key = keyInput.value.trim();
    if (!key) return;
    storage(KEY_STORAGE, key);
    start();
    return;
  }
  try {
    const result = await publicPost('/api/admin/login', { name: $('adm-login-name').value.trim(), password: $('adm-login-password').value });
    storage(KEY_STORAGE, result.token);
    start();
  } catch (error) {
    status.textContent = error.message;
    status.dataset.tone = 'error';
  }
});

$('adm-login-switch').addEventListener('click', () => setLoginMode($('adm-login-key').hidden));

async function openInvite(token) {
  shell.hidden = true;
  loginForm.hidden = true;
  const form = $('adm-invite');
  form.hidden = false;
  const status = $('adm-invite-status');
  try {
    const info = await publicPost('/api/admin/invite-info', { token });
    $('adm-invite-title').textContent = info.reset ? 'pick a new password' : 'set your password';
    $('adm-invite-who').textContent = info.reset ? `for ${info.name}` : `you're joining as ${info.name} (${info.role})`;
    $('adm-invite-password').focus();
  } catch (error) {
    status.textContent = error.message;
    status.dataset.tone = 'error';
    form.querySelector('button').disabled = true;
    return;
  }
  form.onsubmit = async (event) => {
    event.preventDefault();
    if ($('adm-invite-password').value !== $('adm-invite-repeat').value) {
      status.textContent = 'the two passwords are different';
      status.dataset.tone = 'error';
      return;
    }
    try {
      const result = await publicPost('/api/admin/accept-invite', { token, password: $('adm-invite-password').value });
      storage(KEY_STORAGE, result.token);
      history.replaceState(null, '', '/admin');
      start();
    } catch (error) {
      status.textContent = error.message;
      status.dataset.tone = 'error';
    }
  };
}

$('adm-window').addEventListener('click', (event) => {
  const button = event.target.closest('button[data-window]');
  if (!button) return;
  usageWindow = button.dataset.window;
  storage(WINDOW_STORAGE, usageWindow);
  renderUsage();
});

$('adm-logout').addEventListener('click', () => logout());
$('adm-nodes-refresh').addEventListener('click', loadStats);
$('admin-refresh').addEventListener('click', () => loadPending());
window.addEventListener('hashchange', showTab);
setInterval(tickUpdated, 5000);

usageWindow = storage(WINDOW_STORAGE) || '7d';
if (location.hash.startsWith('#invite=')) openInvite(decodeURIComponent(location.hash.slice(8)));
else start();
