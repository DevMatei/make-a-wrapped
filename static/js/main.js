import {
  ALL_SECTIONS,
  ARTWORK_STORAGE_KEY,
  ARTWORK_TRANSFORM_KEY,
  ARTWORK_TOKEN_KEY,
  ARTWORK_TOKEN_EXPIRY_KEY,
  ARTWORK_SOURCE_KEY,
  ARTWORK_OVERRIDE_KEY,
  BACKGROUND_SOURCES,
  BADGE_SECRET_KEY,
  TURNSTILE_TOKEN_KEY,
  TURNSTILE_TOKEN_EXPIRY_KEY,
  TURNSTILE_TOKEN_TTL_MS,
  COUNTER_REFRESH_INTERVAL,
  MAX_ARTWORK_BYTES,
  SERVICE_LABELS,
} from './constants.js';
import { createCanvasRenderer } from './canvas-renderer.js';
import { LOCAL_TEMPLATE_SLUG, fetchTemplate, fetchTemplateList, loadSelectedTemplate, readLocalTemplate, setSelectedSlug } from './templates/store.js';
import { loadFonts, templateFontFamilies } from './fonts.js';
import { createServiceSelector } from './service-selector.js';
import { createPeriodSelector, loadPeriodDescriptor } from './period-selector.js';
import { NavidromeClient } from './navidrome-client.js';
import { JellyfinClient } from './jellyfin-client.js';
import {
  formatRankedList,
  sanitiseRankedArray,
  normaliseGenreLabel,
  ensureMinutesLabel,
  loadImage,
  readFileAsDataUrl,
} from './utils.js';
import {
  readLocal,
  writeLocal,
  removeLocal,
  readSession,
  writeSession,
  removeSession,
} from './storage.js';
import { getSampleArt } from './templates/sample-art.js';
import { getSampleData } from './templates/sample-data.js';

const canvas = document.getElementById('canvas');
const themeSelect = document.getElementById('color');
const form = document.getElementById('wrapped-form');
const usernameField = document.getElementById('username');
const navidromeUsernameInput = document.getElementById('navidrome-username');
const usernameLabel = document.getElementById('username-label');
const usernameWrap = document.getElementById('username-field');
const posterTag = document.getElementById('poster-tag');
const posterEl = document.getElementById('poster');
const downloadHint = document.getElementById('download-hint');
const supportNote = document.getElementById('support-note');
const counterLine = document.getElementById('counter-line');
const artworkSourceHint = document.getElementById('artwork-source-hint');
const serviceHiddenInput = document.getElementById('service');
const turnstileWrapper = document.getElementById('turnstile-wrapper');
const turnstileContainer = document.getElementById('turnstile-container');
const turnstileStatusEl = document.getElementById('turnstile-status');
const downloadBtn = document.getElementById('download');
const badgePanel = document.getElementById('badge-panel');
const badgePreviewImg = document.getElementById('badge-preview');
const badgePreviewStatus = document.getElementById('badge-preview-status');
const badgeCopyBtn = document.getElementById('badge-copy-btn');
const badgeTypeChips = Array.from(document.querySelectorAll('[data-badge-type]'));
const badgeSwatches = Array.from(document.querySelectorAll('[data-badge-color]'));
const loadingIndicator = document.getElementById('loading');
const statusMessage = document.getElementById('status-message');
const downloadError = document.getElementById('download-error');
const resultsCard = document.querySelector('.results') || null;
const topArtistsEl = document.getElementById('top-artists') || null;
const topTracksEl = document.getElementById('top-tracks') || null;
const listenTimeEl = document.getElementById('listen-time') || null;
const topGenreEl = document.getElementById('top-genre') || null;
const artistImg = document.getElementById('artist-img');
const artworkUploadInput = document.getElementById('artwork-upload');
const artworkUploadBtn = document.getElementById('artwork-upload-btn');
const artworkResetBtn = document.getElementById('artwork-reset-btn');
const artworkEditor = document.querySelector('.artwork-editor');
const artworkEditorControls = artworkEditor ? Array.from(artworkEditor.querySelectorAll('input[type="range"]')) : [];
const artworkScaleInput = document.getElementById('artwork-scale');
const artworkOffsetXInput = document.getElementById('artwork-offset-x');
const artworkOffsetYInput = document.getElementById('artwork-offset-y');
const artworkSourceInputs = document.querySelectorAll('input[name="artwork-source"]');
const artworkOverrideInput = document.getElementById('artwork-override');

const navidromeFields = document.getElementById('navidrome-fields');
const navidromeServerInput = document.getElementById('navidrome-server');
const navidromePasswordInput = document.getElementById('navidrome-password');
const navidromeLoginFields = Array.from(document.querySelectorAll('[data-navidrome-login]'));
const navidromeHeaderNote = document.getElementById('navidrome-header-note');
const navidromeHeaderUser = document.getElementById('navidrome-header-user');
const jellyfinFields = document.getElementById('jellyfin-fields');
const jellyfinServerInput = document.getElementById('jellyfin-server');
const jellyfinUsernameInput = document.getElementById('jellyfin-username');
const jellyfinPasswordInput = document.getElementById('jellyfin-password');
const malojaFields = document.getElementById('maloja-fields');
const malojaServerInput = document.getElementById('maloja-server');
const customFields = document.getElementById('custom-fields');
const customNameInput = document.getElementById('custom-name');
const customArtistsInput = document.getElementById('custom-artists');
const customTracksInput = document.getElementById('custom-tracks');
const customAlbumsInput = document.getElementById('custom-albums');
const customMinutesInput = document.getElementById('custom-minutes');
const customGenreInput = document.getElementById('custom-genre');
const wrappedCountEl = document.getElementById('wrapped-count');
const wrappedCountSinceEl = document.getElementById('wrapped-count-since');
let turnstileWidgetId = null;
const clientConfig = {
  turnstileEnabled: false,
  turnstileSiteKey: '',
  navidromeHeaderAuth: false,
  navidromeUser: '',
};
let clientConfigPromise = null;
let turnstileRefreshPromise = null;
let turnstileRefreshResolve = null;
let turnstileRefreshReject = null;
let turnstileRefreshTimeout = null;

const canvasRenderer = createCanvasRenderer({ canvas, themeSelect, artistImg });

const SERVICE_USERNAME_COPY = {
  listenbrainz: {
    label: 'listenbrainz username',
    placeholder: 'e.g. devmatei',
    emptyMessage: 'enter your listenbrainz username first.',
  },
  sonosphere: {
    label: 'sonosphere username',
    placeholder: 'e.g. devmatei',
    emptyMessage: 'enter your sonosphere username first.',
  },
  lastfm: {
    label: 'last.fm username',
    placeholder: 'e.g. rj',
    emptyMessage: 'enter your last.fm username first.',
  },
  librefm: {
    label: 'libre.fm username',
    placeholder: 'e.g. mattl',
    emptyMessage: 'enter your libre.fm username first.',
  },
  rocksky: {
    label: 'rocksky handle',
    placeholder: 'e.g. you.bsky.social',
    emptyMessage: 'enter your rocksky handle first.',
  },
  navidrome: {
    label: 'navidrome username',
    placeholder: 'e.g. alice',
    emptyMessage: 'enter your navidrome username first.',
  },
};

function getUsernameCopy(service) {
  return SERVICE_USERNAME_COPY[service] || {
    label: 'username',
    placeholder: 'e.g. devmatei',
    emptyMessage: 'enter a username first.',
  };
}

function getSelectedService() {
  return serviceSelector.getValue();
}

function buildRequestUrl(path) {
  let url = serviceSelector.withService(path);
  if (state.activeRange) {
    const params = new URLSearchParams();
    appendRangeParams(params, state.activeRange);
    const separator = url.includes('?') ? '&' : '?';
    url = `${url}${separator}${params.toString()}`;
  }
  return url;
}

function appendRangeParams(params, range) {
  params.set('range', range.preset);
  if (range.preset === 'specific_month' && range.month) {
    params.set('month', String(range.month));
  }
  if ((range.preset === 'specific_month' || range.preset === 'specific_year') && range.year) {
    params.set('year', String(range.year));
  }
  if (range.preset === 'custom' && range.start && range.end) {
    params.set('start', range.start);
    params.set('end', range.end);
  }
}

function buildFallbackRequestUrl(path) {
  let url = serviceSelector.withService(path);
  if (url.includes('range=')) {
    url = url.replace(/range=[^&]*/, 'range=all_time');
  } else {
    const separator = url.includes('?') ? '&' : '?';
    url = `${url}${separator}range=all_time`;
  }
  return url;
}

function buildRangeFromSelection(selection) {
  if (!selection || !selection.preset) {
    return { preset: 'this_year', startTs: null, endTs: null, label: 'this year', kind: 'year' };
  }
  const descriptor = state.periodDescriptor || {};
  const defaults = descriptor.defaults || {};
  let label = PRESET_LABELS[selection.preset] || selection.preset;
  if (selection.preset === 'specific_month' && selection.month && selection.year) {
    label = formatSpecificMonthLabel(selection.month, selection.year);
  } else if (selection.preset === 'specific_year' && selection.year) {
    label = String(selection.year);
  } else if (selection.preset === 'custom' && selection.start && selection.end) {
    label = `${formatDayLabel(selection.start)} to ${formatDayLabel(selection.end)}`;
  }
  let startTs = null;
  let endTs = null;
  if (selection.preset === 'this_year' || selection.preset === 'all_time') {
    const now = new Date();
    const year = now.getUTCFullYear();
    if (selection.preset === 'this_year') {
      startTs = Math.floor(Date.UTC(year, 0, 1) / 1000);
      endTs = Math.floor(Date.now() / 1000);
    } else {
      startTs = 0;
      endTs = Math.floor(Date.now() / 1000);
    }
  } else if (selection.preset === 'last_year') {
    const year = new Date().getUTCFullYear() - 1;
    startTs = Math.floor(Date.UTC(year, 0, 1) / 1000);
    endTs = Math.floor(Date.UTC(year + 1, 0, 1) / 1000);
  } else if (selection.preset === 'last_12_months' || selection.preset === 'last_6_months') {
    endTs = Math.floor(Date.now() / 1000);
    startTs = endTs - (selection.preset === 'last_6_months' ? 182 : 365) * 24 * 60 * 60;
  } else if (selection.preset === 'custom' && selection.start && selection.end) {
    startTs = Math.floor(Date.parse(`${selection.start}T00:00:00Z`) / 1000);
    // the end day counts too, so stop at the midnight after it
    endTs = Math.min(Math.floor(Date.parse(`${selection.end}T00:00:00Z`) / 1000) + 86400, Math.floor(Date.now() / 1000));
  } else if (selection.preset === 'this_month') {
    const now = new Date();
    const year = now.getUTCFullYear();
    const month = now.getUTCMonth();
    startTs = Math.floor(Date.UTC(year, month, 1) / 1000);
    endTs = Math.floor(Date.now() / 1000);
  } else if (selection.preset === 'last_month') {
    const now = new Date();
    const ref = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1) - 1);
    startTs = Math.floor(Date.UTC(ref.getUTCFullYear(), ref.getUTCMonth(), 1) / 1000);
    endTs = Math.floor(Date.UTC(ref.getUTCFullYear(), ref.getUTCMonth() + 1, 1) / 1000);
  } else if (selection.preset === 'specific_month') {
    const year = Number(selection.year || defaults.year || new Date().getUTCFullYear());
    const month = Number(selection.month || defaults.month || 1);
    startTs = Math.floor(Date.UTC(year, month - 1, 1) / 1000);
    endTs = Math.floor(Date.UTC(year, month, 1) / 1000);
  } else if (selection.preset === 'specific_year') {
    const year = Number(selection.year || new Date().getUTCFullYear() - 1);
    startTs = Math.floor(Date.UTC(year, 0, 1) / 1000);
    endTs = Math.floor(Date.UTC(year + 1, 0, 1) / 1000);
  }
  let kind = (descriptor.presets || []).find((p) => p.value === selection.preset)?.kind
    || (selection.preset === 'this_month' || selection.preset === 'last_month' || selection.preset === 'specific_month' ? 'month' : 'year');
  if (selection.preset === 'custom' && startTs !== null && endTs - startTs <= 31 * 86400) {
    kind = 'month';
  }
  return {
    preset: selection.preset,
    month: selection.month || null,
    year: selection.year || null,
    start: selection.start || null,
    end: selection.end || null,
    startTs,
    endTs,
    label,
    kind,
  };
}

const PRESET_LABELS = {
  this_year: 'this year',
  last_year: 'last year',
  last_12_months: 'the last 12 months',
  last_6_months: 'the last 6 months',
  this_month: 'this month',
  last_month: 'last month',
  all_time: 'all time',
};

function formatDayLabel(iso) {
  const date = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }).toLowerCase();
}

function formatSpecificMonthLabel(month, year) {
  try {
    const date = new Date(Date.UTC(Number(year), Number(month) - 1, 1));
    const monthName = date.toLocaleString(undefined, { month: 'long', timeZone: 'UTC' }).toLowerCase();
    return `${monthName} ${year}`;
  } catch (error) {
    return `${month}/${year}`;
  }
}

function isNavidromeSelected() {
  return getSelectedService() === 'navidrome';
}

// services the browser talks to directly, so credentials never reach this server
const BROWSER_CLIENT_SERVICES = new Set(['navidrome', 'jellyfin']);

function isBrowserClientSelected() {
  return BROWSER_CLIENT_SERVICES.has(getSelectedService());
}

const SNAPSHOT_BADGE_SERVICES = new Set(['navidrome', 'jellyfin', 'maloja', 'koito', 'rocksky', 'custom']);
const SERVER_URL_SERVICES = {
  maloja: { label: 'maloja url', placeholder: 'https://maloja.example.com' },
  koito: { label: 'koito url', placeholder: 'https://koito.example.com' },
};

function isNavidromeHeaderMode() {
  return Boolean(clientConfig.navidromeHeaderAuth);
}

function applyNavidromeHeaderMode() {
  const headerMode = isNavidromeHeaderMode();
  navidromeLoginFields.forEach((field) => {
    field.hidden = headerMode;
  });
  if (navidromeHeaderNote) {
    navidromeHeaderNote.hidden = !headerMode;
  }
  if (navidromeHeaderUser) {
    navidromeHeaderUser.textContent = clientConfig.navidromeUser || 'nobody (check your proxy)';
  }
  if (navidromeUsernameInput) {
    navidromeUsernameInput.required = !headerMode && isNavidromeSelected();
  }
}

function clearBrowserClientState() {
  if (state.coverObjectUrl && !state.customArtworkActive) {
    URL.revokeObjectURL(state.coverObjectUrl);
    state.coverObjectUrl = null;
  }
  state.browserClient = null;
  state.browserStats = null;
  hideBadgePanel();
}

const BADGE_TYPE_LABELS = {
  artist: 'top artist',
  track: 'top track',
  genre: 'top genre',
  minutes: 'minutes listened',
};

function getBadgeSecret() {
  let secret = readLocal(BADGE_SECRET_KEY);
  if (!secret || !/^[A-Za-z0-9_-]{16,64}$/.test(secret)) {
    const bytes = new Uint8Array(24);
    crypto.getRandomValues(bytes);
    secret = btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    writeLocal(BADGE_SECRET_KEY, secret);
  }
  return secret;
}

function hideBadgePanel() {
  if (badgePanel) {
    badgePanel.hidden = true;
  }
  state.badgeId = null;
}

function setBadgePreviewMessage(message, isError = false) {
  if (!badgePreviewStatus) {
    return;
  }
  badgePreviewStatus.hidden = !message;
  badgePreviewStatus.textContent = message || '';
  badgePreviewStatus.style.color = isError ? 'var(--error)' : '';
}

async function ensureNavidromeBadgePublished() {
  if (state.badgeId) {
    return state.badgeId;
  }
  const data = state.generatedData || {};
  const values = {
    artist: Array.isArray(data.artists) ? data.artists[0] || '' : '',
    track: Array.isArray(data.tracks) ? data.tracks[0] || '' : '',
    genre: typeof data.genre === 'string' ? data.genre : '',
    minutes: typeof data.minutes === 'string' ? data.minutes : '',
  };
  const response = await fetch('/api/badge/publish', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ secret: getBadgeSecret(), values }),
  });
  if (!response.ok) {
    throw new Error(await parseError(response));
  }
  const payload = await response.json();
  state.badgeId = payload.badge_id;
  return state.badgeId;
}

async function buildBadgeUrl({ preview = false } = {}) {
  const params = new URLSearchParams();
  params.set('type', state.badgeType);
  params.set('color', state.badgeColor);
  let path;
  if (SNAPSHOT_BADGE_SERVICES.has(getSelectedService())) {
    const badgeId = await ensureNavidromeBadgePublished();
    path = `/badge/nv/${badgeId}`;
    if (preview) {
      params.set('_', String(Date.now()));
    }
  } else {
    const username = state.generatedData && state.generatedData.username;
    if (!username) {
      throw new Error('make your wrapped first.');
    }
    path = `/badge/${encodeURIComponent(username)}`;
    params.set('service', getSelectedService());
    if (state.activeRange && state.activeRange.preset) {
      appendRangeParams(params, state.activeRange);
    }
  }
  return `${path}?${params.toString()}`;
}

async function refreshBadgePreview() {
  if (!badgePanel || !badgePreviewImg) {
    return;
  }
  badgePreviewImg.hidden = true;
  setBadgePreviewMessage('loading preview...');
  try {
    const url = await buildBadgeUrl({ preview: true });
    await new Promise((resolve, reject) => {
      badgePreviewImg.onload = resolve;
      badgePreviewImg.onerror = () => reject(new Error("couldn't load the badge preview."));
      badgePreviewImg.src = url;
    });
    badgePreviewImg.hidden = false;
    setBadgePreviewMessage('');
  } catch (error) {
    console.error(error);
    setBadgePreviewMessage(error.message || "couldn't load the badge preview.", true);
  }
}

async function copyBadgeMarkdown() {
  try {
    const url = await buildBadgeUrl();
    const label = BADGE_TYPE_LABELS[state.badgeType] || 'wrapped badge';
    const markdown = `![${label}](${window.location.origin}${url})`;
    await navigator.clipboard.writeText(markdown);
    if (badgeCopyBtn) {
      const original = badgeCopyBtn.textContent;
      badgeCopyBtn.textContent = 'copied!';
      window.setTimeout(() => {
        badgeCopyBtn.textContent = original;
      }, 1600);
    }
  } catch (error) {
    console.error(error);
    setBadgePreviewMessage(error.message || "couldn't copy the badge markdown.", true);
  }
}

function showBadgePanel() {
  if (!badgePanel) {
    return;
  }
  state.badgeId = null;
  badgePanel.hidden = false;
  refreshBadgePreview();
}

function setActiveBadgeChip(list, attr, value) {
  list.forEach((el) => {
    const active = el.dataset[attr] === value;
    el.classList.toggle('is-active', active);
    el.setAttribute('aria-pressed', String(active));
  });
}

function handleServiceChange(nextValue) {
  const selectedService = nextValue || getSelectedService();
  const isNavidrome = selectedService === 'navidrome';
  const isBrowserClient = BROWSER_CLIENT_SERVICES.has(selectedService);
  const serverCopy = SERVER_URL_SERVICES[selectedService];
  const needsUsername = !serverCopy && !isBrowserClient && selectedService !== 'custom';
  const copy = getUsernameCopy(selectedService);
  if (usernameLabel) {
    usernameLabel.textContent = copy.label;
  }
  if (usernameWrap) {
    usernameWrap.hidden = !needsUsername;
  }
  if (usernameField) {
    usernameField.required = needsUsername;
    usernameField.placeholder = copy.placeholder;
    clearInvalid(usernameField);
  }
  if (navidromeUsernameInput) {
    navidromeUsernameInput.required = isNavidrome && !isNavidromeHeaderMode();
  }
  if (navidromeFields) {
    navidromeFields.hidden = !isNavidrome;
  }
  if (jellyfinUsernameInput) {
    jellyfinUsernameInput.required = selectedService === 'jellyfin';
  }
  if (jellyfinFields) {
    jellyfinFields.hidden = selectedService !== 'jellyfin';
  }
  if (malojaFields) {
    malojaFields.hidden = !serverCopy;
  }
  if (serverCopy && malojaServerInput) {
    malojaServerInput.placeholder = serverCopy.placeholder;
    const serverLabel = document.getElementById('maloja-server-label');
    if (serverLabel) serverLabel.textContent = serverCopy.label;
  }
  if (customFields) {
    customFields.hidden = selectedService !== 'custom';
  }
  if (turnstileWrapper) {
    turnstileWrapper.hidden = Boolean(isBrowserClient || !isTurnstileEnabled());
  }
  clearBrowserClientState();
  hideBadgePanel();
}

class FieldError extends Error {
  constructor(message, field) {
    super(message);
    this.field = field;
  }
}

function markInvalid(field) {
  if (!field) return;
  field.setAttribute('aria-invalid', 'true');
  field.focus();
}

function clearInvalid(field) {
  if (field) field.removeAttribute('aria-invalid');
}

function readNavidromeCredentials(username) {
  if (isNavidromeHeaderMode()) {
    if (!clientConfig.navidromeUser) {
      throw new Error("your proxy didn't pass a signed in navidrome user. sign in through it and reload.");
    }
    return { serverUrl: `${window.location.origin}/navidrome-proxy`, password: '', headerAuth: true };
  }
  if (!navidromeServerInput || !navidromePasswordInput) {
    throw new Error('navidrome inputs are missing.');
  }
  const serverUrlRaw = navidromeServerInput.value.trim();
  const password = navidromePasswordInput.value;
  if (!serverUrlRaw) {
    throw new FieldError('enter your navidrome server url.', navidromeServerInput);
  }
  if (!/^https?:\/\//i.test(serverUrlRaw)) {
    throw new FieldError('the server url needs http:// or https:// in front.', navidromeServerInput);
  }
  if (!username) {
    throw new FieldError('enter your navidrome username.', navidromeUsernameInput);
  }
  if (!password) {
    throw new FieldError('enter your navidrome password or app token.', navidromePasswordInput);
  }
  return {
    serverUrl: serverUrlRaw.replace(/\/+$/, ''),
    password,
  };
}

function readJellyfinCredentials() {
  if (!jellyfinServerInput || !jellyfinUsernameInput || !jellyfinPasswordInput) {
    throw new Error('jellyfin inputs are missing.');
  }
  const serverUrlRaw = jellyfinServerInput.value.trim();
  const username = jellyfinUsernameInput.value.trim();
  if (!serverUrlRaw) {
    throw new FieldError('enter your jellyfin server url.', jellyfinServerInput);
  }
  if (!/^https?:\/\//i.test(serverUrlRaw)) {
    throw new FieldError('the server url needs http:// or https:// in front.', jellyfinServerInput);
  }
  if (!username) {
    throw new FieldError('enter your jellyfin username.', jellyfinUsernameInput);
  }
  // jellyfin allows accounts without a password, so an empty one is fine
  return {
    serverUrl: serverUrlRaw.replace(/\/+$/, ''),
    username,
    password: jellyfinPasswordInput.value,
  };
}

const NAVIDROME_METHOD_HINTS = {
  legacy: 'legacy scans your whole library through the subsonic api and uses play counts. slower, works on older servers.',
  experimental: 'experimental pulls real per-play history through the native api (navidrome 0.64.0+). if it fails, try legacy.',
};

function readNavidromeMethod() {
  const select = document.getElementById('navidrome-method');
  return select && select.value === 'legacy' ? 'legacy' : 'experimental';
}

function updateNavidromeMethodHint() {
  const hint = document.getElementById('navidrome-method-hint');
  if (hint) {
    hint.textContent = NAVIDROME_METHOD_HINTS[readNavidromeMethod()] || NAVIDROME_METHOD_HINTS.experimental;
  }
}

function readMalojaServer(service = 'maloja') {
  const raw = malojaServerInput ? malojaServerInput.value.trim() : '';
  if (!raw) {
    throw new FieldError(`enter your ${service} url.`, malojaServerInput);
  }
  return raw.replace(/\/+$/, '');
}

function readLines(input, limit = 5) {
  if (!input) {
    return [];
  }
  return input.value
    .split('\n')
    .map((line) => line.replace(/^\s*\d+[.)]\s*/, '').replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .slice(0, limit)
    .map((line) => line.slice(0, 80));
}

function readCustomData() {
  const artists = readLines(customArtistsInput);
  const tracks = readLines(customTracksInput);
  if (!artists.length && !tracks.length) {
    throw new FieldError('add at least one artist or track.', customArtistsInput);
  }
  const minutesRaw = customMinutesInput ? customMinutesInput.value.replace(/[\s,._]/g, '') : '';
  if (minutesRaw && !/^\d{1,9}$/.test(minutesRaw)) {
    throw new FieldError('minutes should be a plain number.', customMinutesInput);
  }
  const name = (customNameInput && customNameInput.value.trim().slice(0, 40)) || 'you';
  return {
    name,
    artists,
    tracks,
    albums: readLines(customAlbumsInput),
    minutes: minutesRaw ? Number(minutesRaw).toLocaleString() : '0',
    genre: (customGenreInput && customGenreInput.value.trim().slice(0, 40)) || 'No genre',
  };
}

function getServiceLabel(key) {
  if (SERVICE_LABELS[key]) {
    return SERVICE_LABELS[key];
  }
  return key ? `${key.charAt(0).toUpperCase()}${key.slice(1)}` : 'Make a Wrapped';
}

function isLikelyNetworkError(error) {
  if (!error) {
    return false;
  }
  if (error.__networkError) {
    return true;
  }
  const message = (error.message || '').toLowerCase();
  if (!message) {
    return false;
  }
  return message.includes('networkerror') || message.includes('network error') || message.includes('failed to fetch');
}

function recordSectionWarning(section, details) {
  state.sectionWarnings.push({ section, details });
}

function handleSectionNetworkFailure(section, fallbackMessage) {
  recordSectionWarning(section, fallbackMessage || 'Network error');
  const helpText = 'check your connection and try again';
  switch (section) {
    case 'Top artists':
      if (topArtistsEl) topArtistsEl.textContent = `couldn't load artists, ${helpText}`;
      break;
    case 'Top tracks':
      if (topTracksEl) topTracksEl.textContent = `couldn't load tracks, ${helpText}`;
      break;
    case 'Minutes listened':
      if (listenTimeEl) listenTimeEl.textContent = '0';
      break;
    case 'Top genre':
      if (topGenreEl) topGenreEl.textContent = `couldn't load genre, ${helpText}`;
      break;
    default:
      break;
  }
}
const state = {
  coverObjectUrl: null,
  generatedData: null,
  hasResult: false,
  isCoverReady: false,
  customArtworkUrl: null,
  customArtworkActive: false,
  customArtworkPersistence: null,
  customArtworkServerToken: null,
  customArtworkServerExpiry: null,
  imageTransform: { scale: 1, offsetX: 0, offsetY: 0 },
  artworkOverrideActive: false,
  queueMessageVisible: false,
  artworkSource: 'artist',
  turnstileToken: null,
  turnstileTokenExpiry: null,
  browserClient: null,
  browserStats: null,
  malojaServer: null,
  customData: null,
  sectionWarnings: [],
  imageWarningMessage: '',
  periodDescriptor: null,
  activePeriod: null,
  activeRange: null,
  lowDataFallback: false,
  badgeType: 'artist',
  badgeColor: 'c084fc',
  badgeId: null,
};

const serviceSelector = createServiceSelector();
serviceSelector.init();
if (serviceHiddenInput) {
  serviceHiddenInput.addEventListener('servicechange', (event) => {
    const value = event && event.detail ? event.detail.value : null;
    handleServiceChange(value);
  });
}
handleServiceChange(serviceSelector.getValue());

[
  usernameField,
  navidromeServerInput,
  navidromeUsernameInput,
  navidromePasswordInput,
  jellyfinServerInput,
  jellyfinUsernameInput,
  malojaServerInput,
  customArtistsInput,
  customMinutesInput,
].forEach((input) => {
  if (input) {
    input.addEventListener('input', () => clearInvalid(input));
  }
});

const periodSelector = createPeriodSelector({
  descriptor: state.periodDescriptor || null,
  onChange: (selection) => {
    state.activePeriod = selection;
    state.activeRange = buildRangeFromSelection(selection);
    if (state.generatedData && state.generatedData.username) {
      const label = state.activeRange?.label || 'new period';
      setStatus(`time frame set to ${label}. hit make my wrapped to update the poster.`);
    } else {
      drawCanvas();
    }
  },
});

function isLoading() {
  return loadingIndicator && !loadingIndicator.hidden;
}

function invalidateTurnstileToken() {
  if (!isTurnstileEnabled()) {
    return;
  }
  state.turnstileTokenExpiry = 0;
  writeSession(TURNSTILE_TOKEN_EXPIRY_KEY, '0');
}

function clearStoredTurnstileToken() {
  state.turnstileToken = null;
  state.turnstileTokenExpiry = null;
  removeSession(TURNSTILE_TOKEN_KEY);
  removeSession(TURNSTILE_TOKEN_EXPIRY_KEY);
  if (turnstileRefreshReject) {
    turnstileRefreshReject(new Error('Verification expired.'));
  }
  if (turnstileRefreshTimeout) {
    window.clearTimeout(turnstileRefreshTimeout);
    turnstileRefreshTimeout = null;
  }
  turnstileRefreshPromise = null;
  turnstileRefreshResolve = null;
  turnstileRefreshReject = null;
}

function persistTurnstileToken(token, ttlMs = TURNSTILE_TOKEN_TTL_MS) {
  if (!token) {
    clearStoredTurnstileToken();
    return;
  }
  const expiresAt = Date.now() + (Number(ttlMs) || TURNSTILE_TOKEN_TTL_MS);
  state.turnstileToken = token;
  state.turnstileTokenExpiry = expiresAt;
  writeSession(TURNSTILE_TOKEN_KEY, token);
  writeSession(TURNSTILE_TOKEN_EXPIRY_KEY, String(expiresAt));
  if (turnstileRefreshResolve) {
    turnstileRefreshResolve(token);
  }
  if (turnstileRefreshTimeout) {
    window.clearTimeout(turnstileRefreshTimeout);
    turnstileRefreshTimeout = null;
  }
  turnstileRefreshPromise = null;
  turnstileRefreshResolve = null;
  turnstileRefreshReject = null;
}

function restoreTurnstileTokenFromSession() {
  try {
    const storedToken = readSession(TURNSTILE_TOKEN_KEY);
    const storedExpiry = Number(readSession(TURNSTILE_TOKEN_EXPIRY_KEY));
    if (storedToken && Number.isFinite(storedExpiry) && Date.now() < storedExpiry) {
      state.turnstileToken = storedToken;
      state.turnstileTokenExpiry = storedExpiry;
      return true;
    }
    clearStoredTurnstileToken();
  } catch (error) {
    console.warn('Session storage unavailable; cannot restore Turnstile token.', error);
    state.turnstileToken = null;
    state.turnstileTokenExpiry = null;
  }
  return false;
}

function hasFreshTurnstileToken() {
  if (state.turnstileToken && (!state.turnstileTokenExpiry || Date.now() < state.turnstileTokenExpiry)) {
    return true;
  }
  return restoreTurnstileTokenFromSession();
}

async function refreshTurnstileToken() {
  if (!isTurnstileEnabled()) {
    return null;
  }
  if (turnstileRefreshPromise) {
    return turnstileRefreshPromise;
  }
  resetTurnstileToken();
  turnstileRefreshPromise = new Promise((resolve, reject) => {
    turnstileRefreshResolve = resolve;
    turnstileRefreshReject = reject;
    turnstileRefreshTimeout = window.setTimeout(() => {
      turnstileRefreshTimeout = null;
      turnstileRefreshPromise = null;
      turnstileRefreshResolve = null;
      turnstileRefreshReject = null;
      reject(new Error('the verification check timed out. try it again.'));
    }, 15000);
  });

  if (window.turnstile && typeof window.turnstile.execute === 'function' && turnstileWidgetId !== null) {
    try {
      window.turnstile.execute(turnstileWidgetId);
    } catch (error) {
      console.warn('Automatic Turnstile execution failed; waiting for user interaction.', error);
    }
  }

  return turnstileRefreshPromise;
}

function isTurnstileEnabled() {
  return Boolean(clientConfig.turnstileEnabled && clientConfig.turnstileSiteKey);
}

const storedArtworkSource = readLocal(ARTWORK_SOURCE_KEY);
if (storedArtworkSource === 'artist' || storedArtworkSource === 'release') {
  state.artworkSource = storedArtworkSource;
}
updateArtworkSourceControls(state.artworkSource);

artistImg.crossOrigin = 'anonymous';

form.addEventListener('submit', generateWrapped);
themeSelect.addEventListener('change', handleTemplateChange);

const POSTER_FILENAME = 'make-a-wrapped.png';
let posterDownloadUrl = null;

// ipads pretend to be macs, but macs don't have touchscreens
function isIOS() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

function getPosterBlob() {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) {
        resolve(blob);
      } else {
        reject(new Error('The poster could not be turned into a PNG.'));
      }
    }, 'image/png');
  });
}

function downloadPosterFile(blob) {
  // ios asks before downloading, so the url has to outlive the click. free it on the next download
  if (posterDownloadUrl) {
    URL.revokeObjectURL(posterDownloadUrl);
  }
  posterDownloadUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.download = POSTER_FILENAME;
  link.href = posterDownloadUrl;
  document.body.append(link);
  link.click();
  link.remove();
}

// returns false if the share sheet was closed without saving
async function savePoster() {
  const blob = await getPosterBlob();
  if (isIOS() && navigator.canShare) {
    const files = [new File([blob], POSTER_FILENAME, { type: 'image/png' })];
    if (navigator.canShare({ files })) {
      try {
        await navigator.share({ files });
        return true;
      } catch (error) {
        if (error.name === 'AbortError') {
          return false;
        }
        console.warn('Share sheet failed, falling back to a download', error);
      }
    }
  }
  downloadPosterFile(blob);
  return true;
}

let isSavingPoster = false;

downloadBtn.addEventListener('click', async () => {
  if (isSavingPoster) {
    return;
  }
  isSavingPoster = true;
  try {
    if (await savePoster()) {
      trackEvent('poster-downloaded', { service: getSelectedService(), template: themeSelect.value });
    }
  } catch (error) {
    console.error('Poster download failed', error);
    setStatus("couldn't save the png. try again, or use another browser.", 'error');
  } finally {
    isSavingPoster = false;
  }
});

badgeTypeChips.forEach((chip) => {
  chip.addEventListener('click', () => {
    state.badgeType = chip.dataset.badgeType;
    setActiveBadgeChip(badgeTypeChips, 'badgeType', state.badgeType);
    refreshBadgePreview();
  });
});

badgeSwatches.forEach((swatch) => {
  swatch.addEventListener('click', () => {
    state.badgeColor = swatch.dataset.badgeColor;
    setActiveBadgeChip(badgeSwatches, 'badgeColor', state.badgeColor);
    refreshBadgePreview();
  });
});

if (badgeCopyBtn) {
  badgeCopyBtn.addEventListener('click', copyBadgeMarkdown);
}

const navidromeMethodSelect = document.getElementById('navidrome-method');
if (navidromeMethodSelect) {
  navidromeMethodSelect.addEventListener('change', updateNavidromeMethodHint);
  updateNavidromeMethodHint();
}

const legalDialog = document.getElementById('legal-modal');
const legalEmailTriggers = Array.from(document.querySelectorAll('[data-legal-email]'));
function openLegalDialog() {
  if (legalDialog && typeof legalDialog.showModal === 'function') {
    legalDialog.showModal();
  }
}
legalEmailTriggers.forEach((trigger) => {
  trigger.addEventListener('click', (event) => {
    event.preventDefault();
    openLegalDialog();
  });
});
if (legalDialog) {
  const legalCloseButtons = Array.from(legalDialog.querySelectorAll('[data-legal-close]'));
  legalCloseButtons.forEach((button) => {
    button.addEventListener('click', () => legalDialog.close());
  });
  legalDialog.addEventListener('click', (event) => {
    if (event.target === legalDialog) {
      legalDialog.close();
    }
  });
}

if (artworkUploadBtn && artworkUploadInput) {
  artworkUploadBtn.addEventListener('click', () => artworkUploadInput.click());
  artworkUploadInput.addEventListener('change', handleArtworkUpload);
}

if (artworkResetBtn) {
  artworkResetBtn.addEventListener('click', () => resetArtworkUpload());
}

if (artworkScaleInput) {
  artworkScaleInput.addEventListener('input', handleArtworkTransformChange);
}

if (artworkOffsetXInput) {
  artworkOffsetXInput.addEventListener('input', handleArtworkTransformChange);
}

if (artworkOffsetYInput) {
  artworkOffsetYInput.addEventListener('input', handleArtworkTransformChange);
}

artworkSourceInputs.forEach((input) => {
  input.addEventListener('change', () => {
    if (!input.checked) {
      return;
    }
    setArtworkSource(input.value);
  });
});

if (artworkOverrideInput) {
  artworkOverrideInput.addEventListener('change', () => {
    state.artworkOverrideActive = artworkOverrideInput.checked;
    writeLocal(ARTWORK_OVERRIDE_KEY, state.artworkOverrideActive ? '1' : '');
    if (!state.artworkOverrideActive && !state.customArtworkActive) {
      state.imageTransform = { scale: 1, offsetX: 0, offsetY: 0 };
      applyTransformToControls();
      saveImageTransform();
    }
    setArtworkEditorEnabled(state.customArtworkActive || state.artworkOverrideActive);
    drawCanvas();
  });
}

restoreImageTransform();
restoreStoredArtwork();
restoreArtworkOverride();
setArtworkEditorEnabled(state.customArtworkActive || state.artworkOverrideActive);
restoreTurnstileTokenFromSession();
initTemplateSystem();

window.addEventListener('load', () => {
  syncDownload();
  const paint = () => window.requestAnimationFrame(drawCanvas);
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(paint).catch(paint);
  } else {
    paint();
  }
  refreshWrappedCount();
  window.setInterval(() => {
    if (!document.hidden) {
      refreshWrappedCount();
    }
  }, COUNTER_REFRESH_INTERVAL);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && Date.now() - lastCounterRefresh >= COUNTER_REFRESH_INTERVAL) {
      refreshWrappedCount();
    }
  });
  if (state.customArtworkActive) {
    applyCustomArtwork();
  }
  loadPeriodDescriptor()
    .then((descriptor) => {
      state.periodDescriptor = descriptor;
      periodSelector.init(descriptor);
      const initial = periodSelector.getSelection();
      state.activePeriod = initial;
      state.activeRange = buildRangeFromSelection(initial);
    })
    .catch((error) => {
      console.warn('Period selector init failed', error);
      periodSelector.init();
      const initial = periodSelector.getSelection();
      state.activePeriod = initial;
      state.activeRange = buildRangeFromSelection(initial);
    });
  ensureClientConfigLoaded()
    .then(() => {
      if (isTurnstileEnabled()) {
        initialiseTurnstile();
      } else if (turnstileWrapper) {
        turnstileWrapper.remove();
      }
    })
    .catch(() => {
      if (turnstileWrapper) {
        turnstileWrapper.remove();
      }
    });
});

let sampleArt = null;
getSampleArt().then((image) => {
  sampleArt = image;
  if (!state.hasResult) {
    drawCanvas();
  }
});

function drawCanvas() {
  if (posterTag) {
    posterTag.hidden = state.hasResult;
  }
  if (!state.hasResult) {
    canvasRenderer.draw({
      data: { ...getSampleData('short-names').data, username: 'sample' },
      art: sampleArt,
      period: state.activeRange,
      artworkSource: state.artworkSource,
    });
    return;
  }
  canvasRenderer.draw({
    data: state.generatedData,
    isCoverReady: state.isCoverReady,
    allowTransform: state.customArtworkActive || state.artworkOverrideActive,
    imageTransform: state.imageTransform,
    period: state.activeRange,
    artworkSource: state.artworkSource,
  });
}

function redrawWithTemplate() {
  canvasRenderer.preloadBackgrounds(() => drawCanvas());
}

async function applyTemplate(template, { persist = true } = {}) {
  if (!template) {
    return;
  }
  canvasRenderer.setTemplate(template);
  if (persist) {
    setSelectedSlug(template.slug);
  }
  if (themeSelect) {
    themeSelect.value = template.slug;
  }
  drawCanvas();
  await loadFonts(templateFontFamilies(template));
  redrawWithTemplate();
}

async function handleTemplateChange() {
  if (!themeSelect) {
    return;
  }
  const slug = themeSelect.value;
  try {
    const template = await fetchTemplate(slug);
    await applyTemplate(template);
  } catch (error) {
    console.warn('Template unavailable', error);
    setStatus("that template isn't available right now.", 'error');
  }
}

async function populateTemplateSelect() {
  if (!themeSelect) {
    return;
  }
  let list;
  try {
    list = await fetchTemplateList();
  } catch (error) {
    console.warn('Template list unavailable', error);
    return;
  }
  const current = themeSelect.value;
  const local = readLocalTemplate();
  const groups = [
    { label: 'yours', items: local ? [{ slug: LOCAL_TEMPLATE_SLUG, name: `${local.name || 'my template'} (this device)` }] : [] },
    { label: 'built-in', items: list.filter((template) => template.origin !== 'community') },
    { label: 'community', items: list.filter((template) => template.origin === 'community') },
  ].filter((group) => group.items.length);
  themeSelect.replaceChildren(...groups.map((group) => {
    const optgroup = document.createElement('optgroup');
    optgroup.label = group.label;
    optgroup.append(...group.items.map((template) => {
      const option = document.createElement('option');
      option.value = template.slug;
      option.textContent = template.name;
      return option;
    }));
    return optgroup;
  }));
  if (list.some((template) => template.slug === current) || (local && current === LOCAL_TEMPLATE_SLUG)) {
    themeSelect.value = current;
  }
}

async function initTemplateSystem() {
  try {
    const selected = await loadSelectedTemplate();
    canvasRenderer.setTemplate(selected.template);
    if (themeSelect) {
      themeSelect.value = selected.slug;
    }
    drawCanvas();
    await loadFonts(templateFontFamilies(selected.template));
    redrawWithTemplate();
    populateTemplateSelect();
  } catch (error) {
    console.error('Template system initialisation failed', error);
  }
}

function syncDownload() {
  const ready = Boolean(state.hasResult) && !isLoading();
  downloadBtn.disabled = !ready;
  downloadBtn.setAttribute('aria-disabled', String(!ready));
  if (downloadHint) {
    downloadHint.hidden = Boolean(state.hasResult);
  }
  if (supportNote) {
    supportNote.hidden = !state.hasResult;
  }
  if (downloadError) {
    downloadError.hidden = !state.hasResult || state.isCoverReady;
  }
}

function setLoading(isLoading) {
  loadingIndicator.hidden = !isLoading;
  if (!isLoading) {
    loadingIndicator.textContent = '';
  }
  downloadBtn.setAttribute('aria-busy', String(isLoading));
  form.querySelectorAll('input, button, select').forEach((element) => {
    if (element !== themeSelect) {
      element.disabled = isLoading;
    }
  });
  if (artworkUploadBtn) {
    artworkUploadBtn.disabled = isLoading;
  }
  if (artworkResetBtn) {
    if (isLoading) {
      artworkResetBtn.disabled = true;
      artworkResetBtn.setAttribute('aria-disabled', 'true');
    } else if (state.customArtworkActive) {
      toggleArtworkReset(true);
    } else {
      toggleArtworkReset(false);
    }
  }
  syncDownload();
}

function isNarrowLayout() {
  return window.matchMedia('(max-width: 960px)').matches;
}

function scrollIntoViewIfNarrow(element) {
  if (element && isNarrowLayout()) {
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    element.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
  }
}

const GITHUB_ISSUES_URL = 'https://github.com/DevMatei/make-a-wrapped/issues/new';

function setStatus(message, type = 'info') {
  if (isLoading() && message && type !== 'error') {
    loadingIndicator.textContent = message;
  }
  if (!message) {
    statusMessage.hidden = true;
    statusMessage.innerHTML = '';
    return;
  }
  statusMessage.hidden = false;
  statusMessage.classList.toggle('error', type === 'error');

  if (type === 'error' && message.includes('<a href=')) {
    statusMessage.innerHTML = message;
  } else {
    statusMessage.textContent = message;
  }
}

function formatErrorWithGuidance(error, context = '') {
  const baseMessage = error.message || 'something went wrong.';
  const lowerMessage = baseMessage.toLowerCase();
  const issueLink = `<a href="${GITHUB_ISSUES_URL}" target="_blank" rel="noopener noreferrer">open an issue on github</a>`;

  if (error.__emptyResult || lowerMessage.includes('navidrome') || lowerMessage.includes('jellyfin') || lowerMessage.includes('maloja') || lowerMessage.includes('koito') || lowerMessage.includes('rocksky')) {
    return baseMessage;
  }

  if (lowerMessage.includes('network') || lowerMessage.includes('failed to fetch')) {
    return "couldn't reach the server. check your connection and try again.";
  }

  if (lowerMessage.includes('timeout') || lowerMessage.includes('timed out')) {
    return 'that took too long, the music service is probably slow right now. try again in a bit.';
  }

  if (lowerMessage.includes('404') || lowerMessage.includes('not found')) {
    return "couldn't find that username. check the spelling and that you picked the right service.";
  }

  if (lowerMessage.includes('429') || lowerMessage.includes('rate limit')) {
    return 'too many requests right now. wait a minute and try again.';
  }

  if (lowerMessage.includes('503') || lowerMessage.includes('not configured')) {
    return "this service isn't set up on the server right now. try another one or check back later.";
  }

  if (lowerMessage.includes('502') || lowerMessage.includes('bad gateway')) {
    return 'the music service sent back something broken. usually temporary, try again in a moment.';
  }

  const prefix = context ? `${context}: ` : '';
  return `${prefix}${baseMessage} if it keeps happening, ${issueLink}.`;
}

async function loadClientConfig() {
  try {
    const response = await fetch('/api/client-config', { cache: 'no-store' });
    if (!response.ok) {
      throw new Error(`Client config request failed (${response.status})`);
    }
    const payload = await response.json();
    clientConfig.turnstileEnabled = Boolean(payload.turnstileEnabled);
    clientConfig.turnstileSiteKey = payload.turnstileSiteKey || '';
    clientConfig.navidromeHeaderAuth = Boolean(payload.navidromeHeaderAuth);
    clientConfig.navidromeUser = typeof payload.navidromeUser === 'string' ? payload.navidromeUser : '';
    applyNavidromeHeaderMode();
    return true;
  } catch (error) {
    console.warn('Unable to load client config', error);
    clientConfig.turnstileEnabled = false;
    clientConfig.turnstileSiteKey = '';
    return false;
  }
}

async function ensureClientConfigLoaded() {
  if (!clientConfigPromise) {
    clientConfigPromise = loadClientConfig();
  }
  try {
    await clientConfigPromise;
  } catch (error) {
    console.warn('Client config unavailable, continuing with defaults.', error);
  }
}

function updateTurnstileStatus(message, tone = 'info') {
  if (!turnstileStatusEl) {
    return;
  }
  if (!message) {
    turnstileStatusEl.hidden = true;
    turnstileStatusEl.textContent = '';
    turnstileStatusEl.removeAttribute('data-tone');
    return;
  }
  turnstileStatusEl.hidden = false;
  turnstileStatusEl.textContent = message;
  turnstileStatusEl.setAttribute('data-tone', tone);
}

function waitForTurnstileApi(maxWait = 10000) {
  if (window.turnstile && typeof window.turnstile.render === 'function') {
    return Promise.resolve(window.turnstile);
  }
  return new Promise((resolve, reject) => {
    const start = Date.now();
    const poll = window.setInterval(() => {
      if (window.turnstile && typeof window.turnstile.render === 'function') {
        window.clearInterval(poll);
        resolve(window.turnstile);
        return;
      }
      if (Date.now() - start >= maxWait) {
        window.clearInterval(poll);
        reject(new Error('Turnstile script timed out.'));
      }
    }, 150);
  });
}

async function initialiseTurnstile() {
  if (!isTurnstileEnabled() || !turnstileWrapper || !turnstileContainer) {
    if (turnstileWrapper) {
      turnstileWrapper.remove();
    }
    return;
  }
  try {
    await waitForTurnstileApi();
    const alreadyValidated = hasFreshTurnstileToken();
    turnstileWrapper.hidden = false;
    updateTurnstileStatus(
      alreadyValidated
        ? "verified, you're good to go."
        : 'quick check before we fetch your stats.',
      alreadyValidated ? 'success' : 'info',
    );
    turnstileWidgetId = window.turnstile.render(turnstileContainer, {
      sitekey: clientConfig.turnstileSiteKey,
      action: 'generate_wrapped',
      callback(token) {
        persistTurnstileToken(token);
        updateTurnstileStatus("verified, you're good to go.", 'success');
      },
      'expired-callback': () => {
        clearStoredTurnstileToken();
        updateTurnstileStatus('the check expired. do it once more.', 'warning');
        if (turnstileRefreshReject) {
          turnstileRefreshReject(new Error('Verification expired.'));
        }
      },
      'error-callback': () => {
        clearStoredTurnstileToken();
        updateTurnstileStatus("the check didn't load. refresh the page to retry.", 'error');
        if (turnstileRefreshReject) {
          turnstileRefreshReject(new Error('Verification failed to load.'));
        }
      },
    });
  } catch (error) {
    console.error('Unable to initialise Turnstile', error);
    turnstileWrapper.hidden = false;
    updateTurnstileStatus("the verification service isn't responding. refresh and try again.", 'error');
  }
}

function ensureTurnstileTokenAvailable() {
  if (!isTurnstileEnabled()) {
    return true;
  }
  if (hasFreshTurnstileToken()) {
    updateTurnstileStatus("verified, you're good to go.", 'success');
    return true;
  }
  resetTurnstileToken();
  return false;
}

function resetTurnstileToken() {
  if (!isTurnstileEnabled()) {
    return;
  }
  clearStoredTurnstileToken();
  if (window.turnstile && typeof window.turnstile.reset === 'function' && turnstileWidgetId !== null) {
    window.turnstile.reset(turnstileWidgetId);
  }
  updateTurnstileStatus('quick check before we fetch your stats.');
}

async function ensureTurnstileToken(forceRefresh = false) {
  if (!isTurnstileEnabled()) {
    return null;
  }
  if (!forceRefresh && hasFreshTurnstileToken()) {
    return state.turnstileToken;
  }
  return refreshTurnstileToken();
}

function applyTurnstileHeaders(options = {}) {
  if (!isTurnstileEnabled()) {
    return options;
  }
  if (!hasFreshTurnstileToken()) {
    throw new Error('finish the verification check first.');
  }
  const mergedOptions = { ...options };
  const headers = new Headers(options.headers || {});
  headers.set('X-Turnstile-Token', state.turnstileToken);
  mergedOptions.headers = headers;
  return mergedOptions;
}

async function applyTurnstileHeadersAsync(options = {}, { forceRefreshToken = false } = {}) {
  if (!isTurnstileEnabled()) {
    return options;
  }
  await ensureTurnstileToken(forceRefreshToken);
  return applyTurnstileHeaders(options);
}

async function turnstileFetch(path, options = {}, { forceRefreshToken = false } = {}) {
  await ensureClientConfigLoaded();
  const mergedOptions = await applyTurnstileHeadersAsync(options, { forceRefreshToken });
  try {
    let timeoutMs = 30000;
    if (path.includes('/top/img/') || path.startsWith('/img/artist')) {
      timeoutMs = 60000;
    }
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

    try {
  const response = await fetch(buildRequestUrl(path), {
    ...mergedOptions,
    signal: controller.signal,
  });
      clearTimeout(timeoutId);
      return response;
    } catch (error) {
      clearTimeout(timeoutId);
      if (error.name === 'AbortError') {
        const timeoutSeconds = Math.round(timeoutMs / 1000);
        throw new Error(`Request timeout (${timeoutSeconds}s)`);
      }
      throw error;
    }
  } finally {
    if (isTurnstileEnabled()) {
      invalidateTurnstileToken();
    }
  }
}

function handleTurnstileFailure(message, status) {
  if (!isTurnstileEnabled()) {
    return false;
  }
  const normalized = (message || '').toString().toLowerCase();
  const looksExpired = normalized.includes('verification expired') || normalized.includes('turnstile');
  if (status === 400 && looksExpired) {
    resetTurnstileToken();
    return true;
  }
  return false;
}

function isTransientStatus(status) {
  return status === 429 || status === 500 || status === 502 || status === 503 || status === 504;
}

async function fetchWithTurnstileRetry(fetcher) {
  let turnstileRetried = false;
  let statusRetries = 0;
  while (true) {
    try {
      return await fetcher();
    } catch (error) {
      const status = error && error.status;
      if (isTransientStatus(status) && statusRetries < 3) {
        statusRetries += 1;
        await new Promise((resolve) => window.setTimeout(resolve, 600 * statusRetries));
        continue;
      }
      const message = (error && error.message) || '';
      const expired = Boolean(error && (error.__turnstileExpired || message.toLowerCase().includes('verification')));
      if (!expired || turnstileRetried || !isTurnstileEnabled()) {
        if (isLikelyNetworkError(error) || (error && error.name === 'TypeError')) {
          const baseMessage = 'Network error while contacting the selected service. Check your connection and try again.';
          const extra = error && error.message ? ` (${error.message})` : '';
          const netErr = new Error(`${baseMessage}${extra}`);
          netErr.__networkError = true;
          netErr.__networkErrorOriginal = error;
          throw netErr;
        }
        throw error;
      }
      turnstileRetried = true;
      await refreshTurnstileToken();
    }
  }
}

function updateArtworkSourceControls(value) {
  artworkSourceInputs.forEach((input) => {
    input.checked = input.value === value;
  });
}

function setArtworkSource(value, { persist = true, refresh = true } = {}) {
  const next = value === 'release' ? 'release' : 'artist';
  const changed = state.artworkSource !== next;
  state.artworkSource = next;
  if (persist) {
    writeLocal(ARTWORK_SOURCE_KEY, next);
  }
  updateArtworkSourceControls(next);

  if (!refresh) {
    return;
  }
  if (state.customArtworkActive) {
    return;
  }
  if (!state.generatedData || !state.generatedData.username) {
    return;
  }
  if (!changed && state.isCoverReady) {
    return;
  }

  const username = state.generatedData.username;
  state.isCoverReady = false;
  syncDownload();
  loadCoverArt(username)
    .then((ready) => {
      state.isCoverReady = ready;
      drawCanvas();
      syncDownload();
    })
    .catch((error) => {
      console.error('Unable to refresh artwork source', error);
      setStatus("couldn't load art from that source.", 'error');
      state.isCoverReady = false;
      syncDownload();
    });
}

function handleArtworkTransformChange() {
  if (!state.customArtworkActive && !state.artworkOverrideActive) {
    applyTransformToControls();
    return;
  }
  const nextScale = artworkScaleInput ? Number(artworkScaleInput.value) : state.imageTransform.scale;
  const nextOffsetX = artworkOffsetXInput ? Number(artworkOffsetXInput.value) : state.imageTransform.offsetX;
  const nextOffsetY = artworkOffsetYInput ? Number(artworkOffsetYInput.value) : state.imageTransform.offsetY;
  state.imageTransform = {
    scale: Number.isFinite(nextScale) ? nextScale : 1,
    offsetX: Number.isFinite(nextOffsetX) ? nextOffsetX : 0,
    offsetY: Number.isFinite(nextOffsetY) ? nextOffsetY : 0,
  };
  saveImageTransform();
  drawCanvas();
}

function applyTransformToControls() {
  if (artworkScaleInput) {
    artworkScaleInput.value = String(state.imageTransform.scale);
  }
  if (artworkOffsetXInput) {
    artworkOffsetXInput.value = String(state.imageTransform.offsetX);
  }
  if (artworkOffsetYInput) {
    artworkOffsetYInput.value = String(state.imageTransform.offsetY);
  }
}

function saveImageTransform() {
  if (!state.customArtworkActive && !state.artworkOverrideActive) {
    return;
  }
  writeLocal(ARTWORK_TRANSFORM_KEY, JSON.stringify(state.imageTransform));
}

function toggleArtworkReset(enabled) {
  if (!artworkResetBtn) {
    return;
  }
  artworkResetBtn.disabled = !enabled;
  artworkResetBtn.setAttribute('aria-disabled', String(!enabled));
}

function setArtworkEditorEnabled(enabled) {
  if (artworkEditor) {
    artworkEditor.hidden = !enabled;
    artworkEditor.setAttribute('aria-disabled', String(!enabled));
  }
  artworkEditorControls.forEach((input) => {
    input.disabled = !enabled;
  });
  artworkSourceInputs.forEach((input) => {
    input.disabled = state.customArtworkActive;
  });
  if (artworkSourceHint) {
    artworkSourceHint.hidden = !state.customArtworkActive;
  }
}

async function applyCustomArtwork() {
  if (!state.customArtworkActive || !state.customArtworkUrl) {
    return false;
  }
  const loaded = await loadImage(artistImg, state.customArtworkUrl);
  if (loaded) {
    state.isCoverReady = true;
    syncDownload();
    setArtworkEditorEnabled(true);
    drawCanvas();
    return true;
  }
  setStatus(state.customArtworkPersistence === 'server'
    ? 'your uploaded image expired. upload it again.'
    : "couldn't read that image. try another file.", 'error');
  resetArtworkUpload({ silent: true });
  return false;
}

async function handleArtworkUpload(event) {
  const file = event.target.files && event.target.files[0];
  if (!file) {
    return;
  }
  if (!file.type.startsWith('image/')) {
    setStatus('that file isn\'t an image.', 'error');
    event.target.value = '';
    return;
  }
  if (file.size > MAX_ARTWORK_BYTES) {
    setStatus('images need to be under 6 mb.', 'error');
    event.target.value = '';
    return;
  }
  try {
    const dataUrl = await readFileAsDataUrl(file);
    const stored = writeLocal(ARTWORK_STORAGE_KEY, dataUrl);
    if (!stored) {
      removeLocal(ARTWORK_STORAGE_KEY);
      await uploadArtworkToServer(file);
      return;
    }
    clearServerToken();
    state.customArtworkUrl = dataUrl;
    state.customArtworkActive = true;
    state.customArtworkPersistence = 'local';
    toggleArtworkReset(true);
    setArtworkEditorEnabled(true);
    setStatus('image saved in your browser.');
    await applyCustomArtwork();
  } catch (error) {
    console.warn('Local artwork save failed, falling back to server.', error);
    try {
      await uploadArtworkToServer(file);
    } catch (uploadError) {
      console.error(uploadError);
      setStatus("couldn't load that image.", 'error');
      resetArtworkUpload({ silent: true });
    }
  }
}

function resetArtworkUpload(options = {}) {
  const { silent = false } = options;
  if (state.customArtworkUrl && state.customArtworkUrl.startsWith('blob:')) {
    URL.revokeObjectURL(state.customArtworkUrl);
  }
  state.customArtworkUrl = null;
  state.customArtworkActive = false;
  state.customArtworkPersistence = null;
  removeLocal(ARTWORK_STORAGE_KEY);
  clearServerToken();
  if (artworkUploadInput) {
    artworkUploadInput.value = '';
  }
  toggleArtworkReset(false);
  setArtworkEditorEnabled(state.artworkOverrideActive);
  if (!silent) {
    setStatus('back to automatic artwork.');
  }
  if (state.generatedData && state.generatedData.username) {
    loadCoverArt(state.generatedData.username).then((success) => {
      state.isCoverReady = success;
      syncDownload();
      drawCanvas();
    });
  } else {
    state.isCoverReady = false;
    syncDownload();
  }
}

function restoreImageTransform() {
  const raw = readLocal(ARTWORK_TRANSFORM_KEY);
  if (!raw) {
    applyTransformToControls();
    return;
  }
  try {
    const parsed = JSON.parse(raw);
    state.imageTransform = {
      scale: Number.isFinite(parsed.scale) ? parsed.scale : 1,
      offsetX: Number.isFinite(parsed.offsetX) ? parsed.offsetX : 0,
      offsetY: Number.isFinite(parsed.offsetY) ? parsed.offsetY : 0,
    };
  } catch (error) {
    console.warn('Failed to parse stored artwork transform.', error);
    state.imageTransform = { scale: 1, offsetX: 0, offsetY: 0 };
  }
  applyTransformToControls();
}

function restoreArtworkOverride() {
  const raw = readLocal(ARTWORK_OVERRIDE_KEY);
  state.artworkOverrideActive = raw === '1';
  if (artworkOverrideInput) {
    artworkOverrideInput.checked = state.artworkOverrideActive;
  }
}

function restoreStoredArtwork() {
  const storedData = readLocal(ARTWORK_STORAGE_KEY);
  if (storedData) {
    state.customArtworkUrl = storedData;
    state.customArtworkActive = true;
    state.customArtworkPersistence = 'local';
    toggleArtworkReset(true);
    setArtworkEditorEnabled(true);
    applyCustomArtwork();
    return;
  }
  try {
    const token = readSession(ARTWORK_TOKEN_KEY);
    const expiry = Number(readSession(ARTWORK_TOKEN_EXPIRY_KEY));
    if (token && Number.isFinite(expiry) && Date.now() < expiry) {
      state.customArtworkServerToken = token;
      state.customArtworkServerExpiry = expiry;
      state.customArtworkUrl = `/artwork/${token}`;
      state.customArtworkActive = true;
      state.customArtworkPersistence = 'server';
      toggleArtworkReset(true);
      setArtworkEditorEnabled(true);
      applyCustomArtwork();
    }
  } catch (error) {
    console.warn('Session storage unavailable; cannot restore server artwork token.', error);
  }
}

function persistServerToken(token, expiresInSeconds) {
  state.customArtworkServerToken = token;
  state.customArtworkServerExpiry = Date.now() + (Number(expiresInSeconds) || 0) * 1000;
  writeSession(ARTWORK_TOKEN_KEY, state.customArtworkServerToken);
  writeSession(ARTWORK_TOKEN_EXPIRY_KEY, String(state.customArtworkServerExpiry));
}

function clearServerToken() {
  state.customArtworkServerToken = null;
  state.customArtworkServerExpiry = null;
  removeSession(ARTWORK_TOKEN_KEY);
  removeSession(ARTWORK_TOKEN_EXPIRY_KEY);
}

function updateWrappedCounter(count, since) {
  if (!wrappedCountEl) {
    return;
  }
  const parsed = Number(count);
  if (!Number.isFinite(parsed)) {
    return;
  }
  wrappedCountEl.textContent = parsed.toLocaleString();
  if (counterLine) {
    counterLine.classList.add('is-ready');
  }
  if (wrappedCountSinceEl && since) {
    let formatted = since;
    const parsedDate = new Date(since);
    if (!Number.isNaN(parsedDate.getTime())) {
      formatted = parsedDate.toLocaleString(undefined, { month: 'short', year: 'numeric' }).toLowerCase();
    }
    wrappedCountSinceEl.textContent = formatted;
  }
}

let lastCounterRefresh = 0;

async function refreshWrappedCount() {
  if (!wrappedCountEl) {
    return;
  }
  lastCounterRefresh = Date.now();
  try {
    const response = await fetch('/metrics/wrapped', { cache: 'no-store' });
    if (!response.ok) {
      return;
    }
    const data = await response.json();
    updateWrappedCounter(data.count, data.since);
  } catch (error) {
    console.warn('Unable to refresh wrapped counter', error);
  }
}

function localTemplateActive() {
  return canvasRenderer.getTemplate()?.slug === LOCAL_TEMPLATE_SLUG;
}

async function recordWrappedGenerated() {
  try {
    const response = await fetch('/metrics/wrapped', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        service: getSelectedService(),
        template: localTemplateActive() ? null : canvasRenderer.getTemplate()?.slug || null,
      }),
    });
    if (!response.ok) {
      throw new Error(await parseError(response));
    }
    const data = await response.json();
    updateWrappedCounter(data.count, data.since);
  } catch (error) {
    console.error('Unable to record wrapped generation', error);
  }
}

function trackEvent(name, data) {
  try {
    window.umami?.track(name, data);
  } catch (error) {
    // analytics is optional, blockers make it throw
  }
}

async function generateWrapped(event) {
  event.preventDefault();
  if (isLoading()) {
    return;
  }
  await ensureClientConfigLoaded();
  const selectedService = getSelectedService();
  const usernameInput = selectedService === 'navidrome' ? navidromeUsernameInput : usernameField;
  let username = usernameInput ? usernameInput.value.trim() : '';

  let navidromeCredentials = null;
  let jellyfinCredentials = null;
  let malojaServer = null;
  let customData = null;
  if (selectedService === 'jellyfin') {
    try {
      jellyfinCredentials = readJellyfinCredentials();
      username = jellyfinCredentials.username;
    } catch (credentialError) {
      setStatus(credentialError.message, 'error');
      markInvalid(credentialError.field);
      return;
    }
  } else if (selectedService === 'navidrome') {
    try {
      if (isNavidromeHeaderMode()) {
        username = clientConfig.navidromeUser;
      }
      navidromeCredentials = readNavidromeCredentials(username);
    } catch (credentialError) {
      setStatus(credentialError.message, 'error');
      markInvalid(credentialError.field);
      return;
    }
  } else if (SERVER_URL_SERVICES[selectedService] || selectedService === 'custom') {
    try {
      if (SERVER_URL_SERVICES[selectedService]) {
        malojaServer = readMalojaServer(selectedService);
        username = malojaServer.replace(/^https?:\/\//i, '').split('/')[0];
      } else {
        customData = readCustomData();
        username = customData.name;
      }
    } catch (fieldError) {
      setStatus(fieldError.message, 'error');
      markInvalid(fieldError.field);
      return;
    }
  } else if (!username) {
    setStatus(getUsernameCopy(selectedService).emptyMessage, 'error');
    markInvalid(usernameInput);
    return;
  }

  if (!BROWSER_CLIENT_SERVICES.has(selectedService) && !ensureTurnstileTokenAvailable()) {
    setStatus('finish the verification check first.', 'error');
    return;
  }

  if (selectedService === 'navidrome') {
    state.browserClient = new NavidromeClient(
      navidromeCredentials.serverUrl,
      username,
      navidromeCredentials.password,
      readNavidromeMethod(),
      { headerAuth: Boolean(navidromeCredentials.headerAuth) },
    );
    state.browserStats = null;
  } else if (selectedService === 'jellyfin') {
    state.browserClient = new JellyfinClient(
      jellyfinCredentials.serverUrl,
      jellyfinCredentials.username,
      jellyfinCredentials.password,
    );
    state.browserStats = null;
  }

  const periodLabel = (state.activeRange && state.activeRange.label) || 'this year';
  state.hasResult = false;
  state.isCoverReady = Boolean(state.customArtworkActive && state.customArtworkUrl);
  state.generatedData = { username, service: selectedService };
  state.malojaServer = malojaServer;
  state.customData = customData;
  state.sectionWarnings = [];
  hideBadgePanel();

  setLoading(true);
  setStatus(BROWSER_CLIENT_SERVICES.has(selectedService)
    ? `talking to your ${selectedService} server...`
    : `pulling your stats for ${periodLabel}...`);
  scrollIntoViewIfNarrow(posterEl);

  try {
    await updateSections(username, [...ALL_SECTIONS]);
    const data = state.generatedData;
    const hasArtists = Array.isArray(data.artists) && data.artists.length > 0;
    const hasTracks = Array.isArray(data.tracks) && data.tracks.length > 0;
    if (!hasArtists && !hasTracks) {
      const failed = state.sectionWarnings.find((entry) => /artists|tracks/i.test(entry.section));
      if (failed) {
        throw new Error(String(failed.details || 'network error'));
      }
      const empty = new Error(`no listens found for ${username} in ${periodLabel}. try a longer time frame.`);
      empty.__emptyResult = true;
      throw empty;
    }

    setStatus('building your poster...');
    state.hasResult = true;
    drawCanvas();
    if (resultsCard) resultsCard.hidden = false;
    await recordWrappedGenerated();
    trackEvent('wrapped-made', { service: selectedService, template: themeSelect.value });

    const baseLabel = selectedService === 'custom'
      ? "done. here's your wrapped."
      : `done. here's ${username}'s wrapped for ${periodLabel}.`;
    if (state.sectionWarnings.length) {
      const affected = state.sectionWarnings.map((entry) => entry.section.toLowerCase()).join(', ');
      setStatus(`${baseLabel} some parts didn't load (${affected}), try again in a bit.`, 'error');
    } else if (state.lowDataFallback) {
      setStatus(`${baseLabel} not many listens in ${periodLabel}, so some of it uses all time.`);
    } else {
      setStatus(baseLabel);
    }
    showBadgePanel();
  } catch (error) {
    console.error(error);
    state.hasResult = false;
    state.generatedData = null;
    drawCanvas();
    setStatus(formatErrorWithGuidance(error), 'error');
    scrollIntoViewIfNarrow(statusMessage);
    trackEvent('wrapped-failed', { service: selectedService });
  } finally {
    setLoading(false);
  }
}

async function fetchJson(path) {
  const fetcher = async () => {
    const response = await turnstileFetch(path, { cache: 'no-store' });
    if (!response.ok) {
      const errorMessage = await parseError(response);
      if (handleTurnstileFailure(errorMessage, response.status)) {
        const err = new Error('verification expired. do the check again.');
        err.__turnstileExpired = true;
        throw err;
      }
      const err = new Error(errorMessage);
      err.status = response.status;
      throw err;
    }
    return response.json();
  };
  return fetchWithTurnstileRetry(fetcher);
}

async function fetchText(path) {
  const fetcher = async () => {
    const response = await turnstileFetch(path, { cache: 'no-store' });
    if (!response.ok) {
      const errorMessage = await parseError(response);
      if (handleTurnstileFailure(errorMessage, response.status)) {
        const err = new Error('verification expired. do the check again.');
        err.__turnstileExpired = true;
        throw err;
      }
      const err = new Error(errorMessage);
      err.status = response.status;
      throw err;
    }
    return response.text();
  };
  return fetchWithTurnstileRetry(fetcher);
}

const LOW_DATA_MIN_ARTISTS = 1;
const LOW_DATA_MIN_TRACKS = 1;
const LOW_DATA_MIN_MINUTES = 5;

function isCustomPreset(preset) {
  return ['specific_month', 'specific_year', 'last_12_months', 'last_6_months', 'last_year', 'custom'].includes(preset);
}

function readResponsePeriod(response) {
  try {
    const raw = response.headers.get('X-Period');
    if (!raw) return null;
    return JSON.parse(raw);
  } catch (error) {
    return null;
  }
}

async function parseError(response) {
  const fallback = `Request failed (${response.status})`;
  const contentType = response.headers.get('content-type') || '';
  try {
    if (contentType.includes('application/json')) {
      const body = await response.json();
      return body.description || body.error || fallback;
    }
    const text = await response.text();
    if (!text) {
      return fallback;
    }
    if (/<p>/i.test(text)) {
      const doc = new DOMParser().parseFromString(text, 'text/html');
      const description = doc.querySelector('p')?.textContent.trim();
      if (description) {
        return description;
      }
    }
    return text.replace(/<[^>]+>/g, '').trim() || fallback;
  } catch (error) {
    console.error(error);
    return fallback;
  }
}

async function uploadArtworkToServer(file) {
  await ensureClientConfigLoaded();
  removeLocal(ARTWORK_STORAGE_KEY);
  const formData = new FormData();
  formData.append('artwork', file, file.name || 'artwork.png');
  const response = await fetchWithTurnstileRetry(async () => {
    const res = await turnstileFetch('/artwork/upload', {
      method: 'POST',
      body: formData,
    });
    if (!res.ok) {
      const errorMessage = await parseError(res);
      if (handleTurnstileFailure(errorMessage, res.status)) {
        const err = new Error('verification expired. do the check again.');
        err.__turnstileExpired = true;
        throw err;
      }
      const err = new Error(errorMessage);
      err.__turnstileExpired = false;
      throw err;
    }
    return res;
  });
  const payload = await response.json();
  state.customArtworkUrl = `/artwork/${payload.token}`;
  state.customArtworkActive = true;
  state.customArtworkPersistence = 'server';
  persistServerToken(payload.token, payload.expires_in || 0);
  toggleArtworkReset(true);
  setArtworkEditorEnabled(true);
  setStatus('image uploaded. it gets deleted from the server after an hour.');
  await applyCustomArtwork();
}

async function loadCoverArt(username, { artistNames = null } = {}) {
  if (isBrowserClientSelected()) {
    if (state.customArtworkActive && state.customArtworkUrl) {
      return applyCustomArtwork();
    }
    return loadBrowserClientCoverArt();
  }
  await ensureClientConfigLoaded();
  if (state.customArtworkActive && state.customArtworkUrl) {
    if (state.coverObjectUrl) {
      URL.revokeObjectURL(state.coverObjectUrl);
      state.coverObjectUrl = null;
    }
    return applyCustomArtwork();
  }
  setArtworkEditorEnabled(state.artworkOverrideActive);
  if (state.coverObjectUrl) {
    URL.revokeObjectURL(state.coverObjectUrl);
    state.coverObjectUrl = null;
  }

  state.imageWarningMessage = '';
  const requestArtistImage = async (source) => {
    const imageParams = new URLSearchParams();
    if (source === 'release') {
      imageParams.set('source', 'release');
    }
    if (artistNames) {
      artistNames.slice(0, 3).forEach((name) => imageParams.append('name', name));
    }
    const imagePath = artistNames
      ? `/img/artist?${imageParams.toString()}`
      : `/top/img/${encodeURIComponent(username)}${imageParams.toString() ? `?${imageParams.toString()}` : ''}`;
    const { response, blob } = await fetchWithTurnstileRetry(async () => {
      const res = await turnstileFetch(imagePath, { cache: 'no-store' });
      if (res.status === 429) {
        const err429 = new Error(await parseError(res));
        err429.__turnstileExpired = false;
        throw err429;
      }
      if (!res.ok) {
        const errorMessage = await parseError(res);
        if (handleTurnstileFailure(errorMessage, res.status)) {
          const errTurn = new Error('verification expired. do the check again.');
          errTurn.__turnstileExpired = true;
          throw errTurn;
        }
        const unavailable = new Error(errorMessage || 'Artist image unavailable');
        unavailable.__turnstileExpired = false;
        unavailable.status = res.status;
        throw unavailable;
      }
      const blobResult = await res.blob();
      return { response: res, blob: blobResult };
    });
    return { response, blob, source };
  };

  let preferredSources = state.artworkSource === 'release' ? ['release', 'artist'] : ['artist', 'release'];
  if (artistNames) {
    if (!artistNames.length) {
      await loadImage(artistImg, BACKGROUND_SOURCES.black);
      return false;
    }
    preferredSources = ['artist'];
  }
  const triedSources = new Set();
  const failedSources = [];

  for (const sourceOption of preferredSources) {
    if (triedSources.has(sourceOption)) {
      continue;
    }
    triedSources.add(sourceOption);
    const maxAttempts = 2;
    for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
      try {
        const { response, blob } = await requestArtistImage(sourceOption);
        const queuePosition = Number(response.headers.get('X-Image-Queue-Position'));
        if (Number.isFinite(queuePosition) && queuePosition > 0) {
          setStatus(`art queue is busy, you're number ${queuePosition}. hang on.`);
          state.queueMessageVisible = true;
        } else if (state.queueMessageVisible) {
          setStatus('');
          state.queueMessageVisible = false;
        }
        state.coverObjectUrl = URL.createObjectURL(blob);
        const loaded = await loadImage(artistImg, state.coverObjectUrl);
        if (!loaded) {
          throw new Error('Artist image failed to load');
        }
        if (sourceOption !== state.artworkSource) {
          console.info(`Artist image loaded via ${sourceOption} fallback.`);
        }
        state.imageWarningMessage = '';
        return true;
      } catch (error) {
        const networkIssue = isLikelyNetworkError(error);
        const timeoutIssue = (error?.message || '').toLowerCase().includes('timeout');
        const shouldRetry = attempt < maxAttempts && (networkIssue || timeoutIssue);
        if (!shouldRetry) {
          failedSources.push(`${sourceOption}: ${error?.message || 'unavailable'}`);
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 700));
      }
    }
  }

  if (state.queueMessageVisible) {
    setStatus('');
    state.queueMessageVisible = false;
  }
  if (failedSources.length) {
    state.imageWarningMessage = failedSources.join(' | ');
  } else {
    state.imageWarningMessage = 'Artist image unavailable';
  }
  await loadImage(artistImg, BACKGROUND_SOURCES.black);
  return false;
}

async function loadBrowserClientCoverArt() {
  if (!state.browserClient || !state.browserStats) {
    await loadImage(artistImg, BACKGROUND_SOURCES.black);
    return false;
  }
  setArtworkEditorEnabled(state.artworkOverrideActive || state.customArtworkActive);
  if (state.coverObjectUrl) {
    URL.revokeObjectURL(state.coverObjectUrl);
    state.coverObjectUrl = null;
  }
  const topAlbums = Array.isArray(state.browserStats.topAlbumsByPlaycount)
    ? state.browserStats.topAlbumsByPlaycount
    : [];
  const topSongs = Array.isArray(state.browserStats.topSongsByPlaycount)
    ? state.browserStats.topSongsByPlaycount
    : [];
  const coverSource = topAlbums.find((entry) => entry.coverArtId)
    || topSongs.find((entry) => entry.coverArtId)
    || topAlbums[0] || topSongs[0] || {};
  const coverId = coverSource.coverArtId || coverSource.id || coverSource.albumId;
  if (!coverId) {
    await loadImage(artistImg, BACKGROUND_SOURCES.black);
    return false;
  }
  try {
    const blob = await state.browserClient.fetchCoverArt(coverId);
    if (!blob) {
      throw new Error('Empty cover art response');
    }
    state.coverObjectUrl = URL.createObjectURL(blob);
    const loaded = await loadImage(artistImg, state.coverObjectUrl);
    if (!loaded) {
      throw new Error('Cover art failed to load');
    }
    return true;
  } catch (error) {
    console.error(`Unable to load ${getSelectedService()} cover art`, error);
    await loadImage(artistImg, BACKGROUND_SOURCES.black);
    return false;
  }
}

async function updateSections(username, sections) {
  if (isBrowserClientSelected()) {
    await updateBrowserClientSections(sections);
    refreshSectionDisplays();
    return;
  }
  if (SERVER_URL_SERVICES[getSelectedService()]) {
    await updateMalojaSections(sections, getSelectedService());
    refreshSectionDisplays();
    return;
  }
  if (getSelectedService() === 'rocksky') {
    await updateRockskySections(username, sections);
    refreshSectionDisplays();
    return;
  }
  if (getSelectedService() === 'custom') {
    await updateCustomSections(sections);
    refreshSectionDisplays();
    return;
  }
  await updateListenBrainzSections(username, sections);
  refreshSectionDisplays();
}

async function updateListenBrainzSections(username, sections) {
  const queue = [];
  const activeRange = state.activeRange;
  const customRange = Boolean(activeRange && activeRange.preset && isCustomPreset(activeRange.preset));
  state.lowDataFallback = false;

  if (sections.includes('artists')) {
    queue.push({
      section: 'Top artists',
      run: async () => {
        const url = `/top/artists/${encodeURIComponent(username)}/5`;
        const payload = await fetchJson(url);
        const periodMeta = payload && payload.period;
        let artists = sanitiseRankedArray(payload && (payload.artists || payload)).slice(0, 5);
        let usedFallback = false;
        if (customRange && artists.length < LOW_DATA_MIN_ARTISTS) {
          const fallbackPayload = await fetchJson(buildFallbackRequestUrl(url));
          artists = sanitiseRankedArray(fallbackPayload && (fallbackPayload.artists || fallbackPayload)).slice(0, 5);
          usedFallback = Boolean(artists.length);
        }
        state.generatedData.artists = artists;
        if (usedFallback) state.lowDataFallback = true;
        if (periodMeta) state.generatedData.period = periodMeta;
        if (topArtistsEl) topArtistsEl.textContent = formatRankedList(artists);
      },
    });
  }

  if (sections.includes('tracks')) {
    queue.push({
      section: 'Top tracks',
      run: async () => {
        const url = `/top/tracks/${encodeURIComponent(username)}/5`;
        const payload = await fetchJson(url);
        const periodMeta = payload && payload.period;
        let tracks = sanitiseRankedArray(payload && (payload.tracks || payload)).slice(0, 5);
        let usedFallback = false;
        if (customRange && tracks.length < LOW_DATA_MIN_TRACKS) {
          const fallbackPayload = await fetchJson(buildFallbackRequestUrl(url));
          tracks = sanitiseRankedArray(fallbackPayload && (fallbackPayload.tracks || fallbackPayload)).slice(0, 5);
          usedFallback = Boolean(tracks.length);
        }
        state.generatedData.tracks = tracks;
        if (usedFallback) state.lowDataFallback = true;
        if (periodMeta) state.generatedData.period = periodMeta;
        if (topTracksEl) topTracksEl.textContent = formatRankedList(tracks);
      },
    });
    // albums only show up in templates that ask for them, so a failure here stays quiet
    queue.push({
      section: 'Top albums',
      run: async () => {
        try {
          const payload = await fetchJson(`/top/albums/${encodeURIComponent(username)}/5`);
          state.generatedData.albums = sanitiseRankedArray(payload && payload.albums).slice(0, 5);
        } catch (error) {
          state.generatedData.albums = [];
        }
      },
    });
  }

  if (sections.includes('time')) {
    queue.push({
      section: 'Minutes listened',
      run: async () => {
        const url = `/time/total/${encodeURIComponent(username)}`;
        const fetcher = async () => {
          const response = await turnstileFetch(url, { cache: 'no-store' });
          if (!response.ok) {
            const errorMessage = await parseError(response);
            const handled = handleTurnstileFailure(errorMessage, response.status);
            if (handled) {
              const err = new Error('verification expired. do the check again.');
              err.__turnstileExpired = true;
              throw err;
            }
            const err = new Error(errorMessage);
            err.status = response.status;
            throw err;
          }
          const text = await response.text();
          const periodMeta = readResponsePeriod(response);
          return { text, periodMeta };
        };
        let { text, periodMeta } = await fetchWithTurnstileRetry(fetcher);
        let usedFallback = false;
        if (customRange && Number(text.replace(/[^0-9]/g, '')) < LOW_DATA_MIN_MINUTES) {
          const fallbackFetcher = async () => {
            const response = await turnstileFetch(buildFallbackRequestUrl(url), { cache: 'no-store' });
            if (!response.ok) {
              throw new Error(await parseError(response));
            }
            return response.text();
          };
          text = await fetchWithTurnstileRetry(fallbackFetcher);
          usedFallback = true;
        }
        const minutes = ensureMinutesLabel(text);
        state.generatedData.minutes = minutes;
        if (usedFallback) state.lowDataFallback = true;
        if (periodMeta) state.generatedData.period = periodMeta;
        if (listenTimeEl) listenTimeEl.textContent = minutes;
      },
    });
  }

  if (sections.includes('genre')) {
    queue.push({
      section: 'Top genre',
      run: async () => {
        const url = `/top/genre/user/${encodeURIComponent(username)}`;
        const fetcher = async () => {
          const response = await turnstileFetch(url, { cache: 'no-store' });
          if (!response.ok) {
            const errorMessage = await parseError(response);
            const handled = handleTurnstileFailure(errorMessage, response.status);
            if (handled) {
              const err = new Error('verification expired. do the check again.');
              err.__turnstileExpired = true;
              throw err;
            }
            const err = new Error(errorMessage);
            err.status = response.status;
            throw err;
          }
          const text = await response.text();
          const periodMeta = readResponsePeriod(response);
          return { text, periodMeta };
        };
        let { text: genre, periodMeta } = await fetchWithTurnstileRetry(fetcher);
        if (customRange && (!genre || genre.trim() === '' || genre.toLowerCase() === 'no genre')) {
          const fallbackFetcher = async () => {
            const response = await turnstileFetch(buildFallbackRequestUrl(url), { cache: 'no-store' });
            if (!response.ok) {
              throw new Error(await parseError(response));
            }
            return response.text();
          };
          genre = await fetchWithTurnstileRetry(fallbackFetcher);
          state.lowDataFallback = true;
        }
        const normalised = normaliseGenreLabel(genre);
        state.generatedData.genre = normalised;
        if (periodMeta) state.generatedData.period = periodMeta;
        if (topGenreEl) topGenreEl.textContent = normalised;
      },
    });
  }

  if (sections.includes('image')) {
    queue.push({
      section: 'Artist image',
      run: async () => {
        if (state.customArtworkActive && state.customArtworkUrl) {
          state.isCoverReady = await applyCustomArtwork();
        } else {
          state.isCoverReady = await loadCoverArt(username);
        }
      },
    });
  }

  const periodLabel = (activeRange && activeRange.label) || 'this year';
  const stepLabels = {
    'Top artists': customRange ? `going through your listens for ${periodLabel}` : 'counting your top artists',
    'Top tracks': 'ranking your top tracks',
    'Minutes listened': 'adding up your minutes',
    'Top genre': 'figuring out your top genre',
    'Artist image': 'finding artist art',
  };
  const pending = new Set(queue.map((task) => task.section));
  const showProgress = () => {
    const current = queue.find((task) => pending.has(task.section));
    if (!current || state.queueMessageVisible) return;
    const done = queue.length - pending.size;
    const step = stepLabels[current.section] || `loading ${current.section.toLowerCase()}`;
    setStatus(queue.length > 1 ? `${step}... (${done}/${queue.length})` : `${step}...`);
  };
  showProgress();

  const runTask = async (task) => {
    try {
      await task.run();
      return null;
    } catch (error) {
      if (isLikelyNetworkError(error)) {
        console.warn(`Network error loading ${task.section}`, error);
        handleSectionNetworkFailure(task.section, error.message);
        return null;
      }
      return error;
    } finally {
      pending.delete(task.section);
      showProgress();
    }
  };

  if (isTurnstileEnabled()) {
    // turnstile tokens are single-use, so stay sequential when it is on
    for (const task of queue) {
      const error = await runTask(task);
      if (error) throw error;
    }
  } else {
    const errors = (await Promise.all(queue.map(runTask))).filter(Boolean);
    if (errors.length) throw errors[0];
  }

  if (!sections.includes('artists') && Array.isArray(state.generatedData.artists)) {
    if (topArtistsEl) topArtistsEl.textContent = formatRankedList(state.generatedData.artists);
  }
  if (!sections.includes('tracks') && Array.isArray(state.generatedData.tracks)) {
    if (topTracksEl) topTracksEl.textContent = formatRankedList(state.generatedData.tracks);
  }
  if (!sections.includes('time') && typeof state.generatedData.minutes === 'string') {
    if (listenTimeEl) listenTimeEl.textContent = ensureMinutesLabel(state.generatedData.minutes);
  }
  if (!sections.includes('genre') && typeof state.generatedData.genre === 'string') {
    if (topGenreEl) topGenreEl.textContent = normaliseGenreLabel(state.generatedData.genre);
  }
}

async function updateBrowserClientSections(sections) {
  if (!state.browserClient) {
    throw new Error(`lost the ${getSelectedService()} connection. enter your server details again.`);
  }
  const needsStats = !state.browserStats || sections.some((section) => section !== 'image');
  if (needsStats) {
    state.browserStats = await state.browserClient.stats((percent, message, step) => {
      const pct = Number.isFinite(percent) ? `${Math.round(percent)}%` : '';
      const prefix = step ? `${step}: ` : '';
      setStatus(`${prefix}${message} ${pct}`.trim().toLowerCase());
    }, state.activeRange);
  }
  const stats = state.browserStats;
  if (!stats) {
    throw new Error(`couldn't get stats from ${getSelectedService()}.`);
  }
  if (sections.includes('artists') || !Array.isArray(state.generatedData.artists)) {
    state.generatedData.artists = (stats.topArtistsByPlays || [])
      .slice(0, 5)
      .map((entry) => (Array.isArray(entry) ? entry[0] : entry) || 'Unknown artist');
  }
  if (sections.includes('tracks') || !Array.isArray(state.generatedData.tracks)) {
    state.generatedData.tracks = (stats.topSongsByPlaycount || [])
      .slice(0, 5)
      .map((song) => song.title || 'Unknown track');
    state.generatedData.albums = (stats.topAlbumsByPlaycount || [])
      .slice(0, 5)
      .map((album) => album.name || 'Unknown album');
  }
  if (sections.includes('time') || typeof state.generatedData.minutes !== 'string') {
    const totalMinutes = Math.max(0, Math.round((stats.listeningTime || 0) / 60));
    state.generatedData.minutes = totalMinutes.toLocaleString();
  }
  if (sections.includes('genre') || typeof state.generatedData.genre !== 'string') {
    const topGenreEntry = Array.isArray(stats.albumBasedStats?.topGenresByPlays)
      ? stats.albumBasedStats.topGenresByPlays[0]
      : null;
    state.generatedData.genre = (topGenreEntry && topGenreEntry[0]) || 'No genre';
  }
  if (sections.includes('image')) {
    if (state.customArtworkActive && state.customArtworkUrl) {
      state.isCoverReady = await applyCustomArtwork();
    } else {
      state.isCoverReady = await loadBrowserClientCoverArt();
    }
  }
}

async function loadNamedArtistArt(sections) {
  if (!sections.includes('image')) {
    return;
  }
  if (state.customArtworkActive && state.customArtworkUrl) {
    state.isCoverReady = await applyCustomArtwork();
    return;
  }
  setStatus('finding artist art...');
  try {
    state.isCoverReady = await loadCoverArt(state.generatedData.username, {
      artistNames: state.generatedData.artists || [],
    });
  } catch (error) {
    console.warn('artist art lookup failed', error);
    await loadImage(artistImg, BACKGROUND_SOURCES.black);
    state.isCoverReady = false;
  }
}

async function updateMalojaSections(sections, service = 'maloja') {
  if (!state.malojaServer) {
    throw new Error(`enter your ${service} url again.`);
  }
  if (sections.some((section) => section !== 'image') || !Array.isArray(state.generatedData.artists)) {
    setStatus(`asking your ${service} server for charts...`);
    const params = new URLSearchParams({ server: state.malojaServer });
    applySnapshotStats(await fetchJson(buildRequestUrl(`/api/${service}/stats?${params.toString()}`)));
  }
  await loadNamedArtistArt(sections);
}

function applySnapshotStats(stats, useName = true) {
  state.generatedData.artists = sanitiseRankedArray(stats.artists).slice(0, 5);
  state.generatedData.tracks = sanitiseRankedArray(stats.tracks).slice(0, 5);
  state.generatedData.albums = sanitiseRankedArray(stats.albums).slice(0, 5);
  state.generatedData.minutes = typeof stats.minutes === 'string' ? stats.minutes : '0';
  state.generatedData.genre = normaliseGenreLabel(stats.genre || 'No genre');
  if (useName && stats.name) {
    state.generatedData.username = String(stats.name);
  }
  if (stats.period) {
    state.generatedData.period = stats.period;
  }
}

async function updateRockskySections(username, sections) {
  if (sections.some((section) => section !== 'image') || !Array.isArray(state.generatedData.artists)) {
    setStatus('asking rocksky for your charts...');
    const params = new URLSearchParams({ username });
    applySnapshotStats(await fetchJson(buildRequestUrl(`/api/rocksky/stats?${params.toString()}`)), false);
  }
  await loadNamedArtistArt(sections);
}

async function updateCustomSections(sections) {
  const data = state.customData;
  if (!data) {
    throw new Error('fill in your stats first.');
  }
  state.generatedData.artists = data.artists;
  state.generatedData.tracks = data.tracks;
  state.generatedData.albums = data.albums || [];
  state.generatedData.minutes = data.minutes;
  state.generatedData.genre = data.genre;
  await loadNamedArtistArt(sections);
}

function refreshSectionDisplays() {
  if (Array.isArray(state.generatedData.artists)) {
    if (topArtistsEl) topArtistsEl.textContent = formatRankedList(state.generatedData.artists);
  }
  if (Array.isArray(state.generatedData.tracks)) {
    if (topTracksEl) topTracksEl.textContent = formatRankedList(state.generatedData.tracks);
  }
  if (typeof state.generatedData.minutes === 'string') {
    if (listenTimeEl) listenTimeEl.textContent = ensureMinutesLabel(state.generatedData.minutes);
  }
  if (typeof state.generatedData.genre === 'string') {
    if (topGenreEl) topGenreEl.textContent = normaliseGenreLabel(state.generatedData.genre);
  }
}

console.log('%c👋 Howdy developer! \n\n%cThis is an open-source project by DevMatei\n\n%cGitHub:%chttps://github.com/devmatei/make-a-wrapped',
  'font-size: 16px; font-weight: bold; color: #6366f1;',
  'font-size: 14px; color: #4b5563;',
  'font-size: 15px; color: #4b5563;',
  'font-size: 15px; color: #2563eb; text-decoration: underline;'
)
