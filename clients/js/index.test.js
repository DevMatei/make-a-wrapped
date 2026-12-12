import { test } from 'node:test';
import assert from 'node:assert/strict';
import { MakeAWrapped, WrappedError, buildRequest } from './index.js';

function reply(status, body, headers = {}) {
  const isJson = typeof body === 'object' && !(body instanceof Uint8Array);
  return new Response(isJson ? JSON.stringify(body) : body, {
    status,
    headers: { 'Content-Type': isJson ? 'application/json' : 'image/png', ...headers },
  });
}

function fakeFetch(...responses) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    const next = responses.shift();
    if (next instanceof Error) throw next;
    return next;
  };
  fn.calls = calls;
  return fn;
}

const noWait = (client) => { client.backoff = () => 0; return client; };

test('builds a provider request with a preset shorthand', () => {
  assert.deepEqual(buildRequest({ provider: 'lastfm', username: 'rj', range: 'last_year', template: 'black' }), {
    source: { type: 'provider', provider: 'lastfm', username: 'rj', range: { preset: 'last_year' } },
    template: 'black',
  });
});

test('rejects unknown options and mixing provider with data', () => {
  assert.throws(() => buildRequest({ data: { artists: ['a'] }, colour: 'red' }), /colour/);
  assert.throws(() => buildRequest({ provider: 'lastfm', username: 'rj', data: { artists: ['a'] } }), /not both/);
  assert.throws(() => buildRequest({ data: { artists: ['a'] }, range: 'this_year' }), /provider/);
});

test('needs a client id', () => {
  assert.throws(() => new MakeAWrapped(), /client/);
});

test('renders a poster and sends the client header', async () => {
  const fetch = fakeFetch(reply(200, new Uint8Array([137, 80, 78, 71])));
  const client = new MakeAWrapped({ client: 'my-app', fetch });
  const poster = await client.wrapped({ data: { artists: ['A'] } });
  assert.equal(poster.format, 'png');
  assert.deepEqual([...poster.bytes], [137, 80, 78, 71]);
  assert.equal(poster.dataUrl(), 'data:image/png;base64,iVBORw==');
  const { url, init } = fetch.calls[0];
  assert.equal(url, 'https://wrapped.devmatei.com/api/v1/wrapped');
  assert.equal(init.headers['X-Wrapped-Client'], 'my-app');
  assert.deepEqual(JSON.parse(init.body), { data: { artists: ['A'] } });
});

test('uploads artwork as multipart', async () => {
  const fetch = fakeFetch(reply(200, new Uint8Array([1])));
  const client = new MakeAWrapped({ client: 'my-app', fetch });
  await client.wrapped({ data: { artists: ['A'] }, artworkFile: new Uint8Array([1, 2, 3]) });
  const form = fetch.calls[0].init.body;
  assert.ok(form instanceof FormData);
  assert.deepEqual(JSON.parse(form.get('payload')), { data: { artists: ['A'] } });
  assert.equal(form.get('artwork').size, 3);
});

test('retries 429 and 503, then gives up with the hint', async () => {
  const busy = () => reply(503, { error: { code: 'service_unavailable', message: 'busy', hint: 'wait' } }, { 'Retry-After': '2' });
  const fetch = fakeFetch(reply(429, { error: { code: 'too_many_requests', message: 'slow down' } }), busy(), busy(), busy());
  const client = noWait(new MakeAWrapped({ client: 'my-app', fetch }));
  await assert.rejects(client.wrapped({ data: { artists: ['A'] } }), (error) => {
    assert.ok(error instanceof WrappedError);
    assert.equal(error.status, 503);
    assert.equal(error.hint, 'wait');
    assert.equal(error.retryAfter, 2);
    return true;
  });
  assert.equal(fetch.calls.length, 4);
});

test('waits for Retry-After before retrying', () => {
  const client = new MakeAWrapped({ client: 'my-app' });
  const wait = client.backoff(0, 2000);
  assert.ok(wait >= 2000 && wait <= 2500);
  assert.ok(client.backoff(9, 999_999) <= 30_500);
});

test('does not retry a bad request', async () => {
  const fetch = fakeFetch(reply(400, { error: { code: 'bad_request', message: 'nope', hint: 'fix it', docs: 'https://x' } }));
  const client = noWait(new MakeAWrapped({ client: 'my-app', fetch }));
  await assert.rejects(client.wrapped({ provider: 'lastfm', username: 'rj' }), { code: 'bad_request', hint: 'fix it' });
  assert.equal(fetch.calls.length, 1);
});

test('retries network errors', async () => {
  const fetch = fakeFetch(new TypeError('fetch failed'), reply(200, new Uint8Array([1])));
  const client = noWait(new MakeAWrapped({ client: 'my-app', fetch }));
  await client.wrapped({ data: { artists: ['A'] } });
  assert.equal(fetch.calls.length, 2);
});

test('caches templates with If-None-Match', async () => {
  const list = { templates: [{ slug: 'black' }] };
  const fetch = fakeFetch(reply(200, list, { ETag: '"v1"' }), new Response(null, { status: 304 }));
  const client = new MakeAWrapped({ client: 'my-app', fetch, baseUrl: 'https://wrapped.example.org/api/v1/' });
  assert.deepEqual(await client.templates({ sort: 'newest', q: undefined }), list);
  assert.deepEqual(await client.templates({ sort: 'newest' }), list);
  assert.equal(fetch.calls[1].url, 'https://wrapped.example.org/api/v1/templates?sort=newest');
  assert.equal(fetch.calls[1].init.headers['If-None-Match'], '"v1"');
  assert.equal(client.previewUrl('black', 'sm'), 'https://wrapped.example.org/api/v1/templates/black/preview.png?size=sm');
});
