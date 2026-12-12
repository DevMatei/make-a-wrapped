export const DEFAULT_BASE_URL = 'https://wrapped.devmatei.com/api/v1';

const WRAPPED_KEYS = new Set([
  'provider', 'username', 'range', 'limit', 'data', 'template', 'format', 'artwork', 'artworkFile',
]);
const RETRY_STATUSES = new Set([429, 503]);
const MAX_WAIT_MS = 30_000;

export class WrappedError extends Error {
  constructor({ status = 0, code = 'network_error', message, hint = '', docs = '', retryAfter = null }) {
    super(message);
    this.name = 'WrappedError';
    this.status = status;
    this.code = code;
    this.hint = hint;
    this.docs = docs;
    this.retryAfter = retryAfter;
  }
}

export class Poster {
  constructor(bytes, contentType) {
    this.bytes = bytes;
    this.contentType = contentType;
    this.format = contentType.includes('svg') ? 'svg' : 'png';
  }

  blob() {
    return new Blob([this.bytes], { type: this.contentType });
  }

  text() {
    return new TextDecoder().decode(this.bytes);
  }

  base64() {
    if (typeof Buffer !== 'undefined') return Buffer.from(this.bytes).toString('base64');
    let binary = '';
    for (let i = 0; i < this.bytes.length; i += 0x8000) {
      binary += String.fromCharCode(...this.bytes.subarray(i, i + 0x8000));
    }
    return btoa(binary);
  }

  dataUrl() {
    return `data:${this.contentType};base64,${this.base64()}`;
  }
}

function normaliseRange(range) {
  if (range == null) return undefined;
  if (typeof range === 'string') return { preset: range };
  return range;
}

export function buildRequest(options) {
  const unknown = Object.keys(options).filter((key) => !WRAPPED_KEYS.has(key));
  if (unknown.length) throw new TypeError(`unknown option(s): ${unknown.join(', ')}`);
  const hasProvider = options.provider != null || options.username != null;
  if (hasProvider === (options.data != null)) {
    throw new TypeError('pass provider and username, or data, not both');
  }
  const body = {};
  if (hasProvider) {
    if (!options.provider || !options.username) throw new TypeError('provider and username go together');
    body.source = { type: 'provider', provider: options.provider, username: options.username };
    const range = normaliseRange(options.range);
    if (range) body.source.range = range;
    if (options.limit != null) body.source.limit = options.limit;
  } else {
    if (options.range != null || options.limit != null) throw new TypeError('range and limit only work with a provider');
    body.data = options.data;
  }
  if (options.template != null) body.template = options.template;
  if (options.format != null) body.format = options.format;
  if (options.artwork != null) body.artwork = options.artwork;
  return body;
}

function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener('abort', () => {
      clearTimeout(timer);
      reject(signal.reason);
    }, { once: true });
  });
}

function retryAfterMs(response) {
  const value = response.headers.get('Retry-After');
  if (!value) return null;
  const seconds = Number(value);
  if (Number.isFinite(seconds)) return seconds * 1000;
  const date = Date.parse(value);
  return Number.isFinite(date) ? Math.max(0, date - Date.now()) : null;
}

async function errorFrom(response) {
  let body = {};
  try {
    body = (await response.json())?.error ?? {};
  } catch {
    body = {};
  }
  const wait = retryAfterMs(response);
  return new WrappedError({
    status: response.status,
    code: body.code ?? `http_${response.status}`,
    message: body.message ?? `request failed with ${response.status}`,
    hint: body.hint ?? '',
    docs: body.docs ?? '',
    retryAfter: wait == null ? null : wait / 1000,
  });
}

export class MakeAWrapped {
  constructor({ client, baseUrl = DEFAULT_BASE_URL, retries = 3, timeout = 60_000, fetch: fetchImpl } = {}) {
    if (!client || typeof client !== 'string') {
      throw new TypeError('pass your app id as client, e.g. new MakeAWrapped({ client: "my-app" })');
    }
    this.client = client;
    this.baseUrl = baseUrl.replace(/\/+$/, '');
    this.retries = retries;
    this.timeout = timeout;
    this.fetch = fetchImpl ?? globalThis.fetch.bind(globalThis);
    this.etags = new Map();
  }

  async request(path, init = {}, { signal } = {}) {
    const url = `${this.baseUrl}${path}`;
    const headers = { 'X-Wrapped-Client': this.client, ...(init.headers ?? {}) };
    for (let attempt = 0; ; attempt += 1) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(new WrappedError({ code: 'timeout', message: 'the request timed out' })), this.timeout);
      const onAbort = () => controller.abort(signal.reason);
      signal?.addEventListener('abort', onAbort, { once: true });
      let response;
      try {
        response = await this.fetch(url, { ...init, headers, signal: controller.signal });
      } catch (error) {
        if (signal?.aborted) throw signal.reason;
        if (error instanceof WrappedError) throw error;
        if (attempt >= this.retries) {
          throw new WrappedError({ message: `couldn't reach ${this.baseUrl}: ${error?.message ?? error}`, hint: 'check the network and the baseUrl.' });
        }
        await sleep(this.backoff(attempt, null), signal);
        continue;
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener('abort', onAbort);
      }
      if (response.ok || response.status === 304) return response;
      if (!RETRY_STATUSES.has(response.status) || attempt >= this.retries) throw await errorFrom(response);
      await sleep(this.backoff(attempt, retryAfterMs(response)), signal);
    }
  }

  backoff(attempt, serverWait) {
    const base = serverWait ?? 1000 * 2 ** attempt;
    return Math.min(MAX_WAIT_MS, base) + Math.random() * 500;
  }

  async wrapped(options, { signal } = {}) {
    const { artworkFile, ...rest } = options ?? {};
    const body = buildRequest(rest);
    let init;
    if (artworkFile != null) {
      const form = new FormData();
      form.append('payload', JSON.stringify(body));
      form.append('artwork', artworkFile instanceof Blob ? artworkFile : new Blob([artworkFile]), 'artwork');
      init = { method: 'POST', body: form };
    } else {
      init = { method: 'POST', body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' } };
    }
    const response = await this.request('/wrapped', init, { signal });
    const bytes = new Uint8Array(await response.arrayBuffer());
    return new Poster(bytes, response.headers.get('Content-Type') ?? 'image/png');
  }

  async getJson(path, { signal } = {}) {
    const cached = this.etags.get(path);
    const headers = cached ? { 'If-None-Match': cached.etag } : {};
    const response = await this.request(path, { headers }, { signal });
    if (response.status === 304 && cached) return cached.body;
    const body = await response.json();
    const etag = response.headers.get('ETag');
    if (etag) this.etags.set(path, { etag, body });
    return body;
  }

  templates(query = {}, options) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value != null) params.set(key, String(value));
    }
    const qs = params.toString();
    return this.getJson(`/templates${qs ? `?${qs}` : ''}`, options);
  }

  template(slug, options) {
    return this.getJson(`/templates/${encodeURIComponent(slug)}`, options);
  }

  previewUrl(slug, size = 'md') {
    return `${this.baseUrl}/templates/${encodeURIComponent(slug)}/preview.png?size=${size}`;
  }
}

export default MakeAWrapped;
