# make-a-wrapped

client for the [make a wrapped](https://wrapped.devmatei.com) api. turns a listenbrainz, last.fm, libre.fm or sonosphere username (or your own stats) into a wrapped style poster.

free, no api key, no dependencies. works in node 18+, deno, bun and browsers.

```bash
npm install make-a-wrapped
```

## quick start

```js
import { MakeAWrapped } from 'make-a-wrapped';

const wrapped = new MakeAWrapped({ client: 'my-app' });

const poster = await wrapped.wrapped({
  provider: 'lastfm',
  username: 'rj',
  range: 'this_year',
  template: 'black',
});

// node
import { writeFile } from 'node:fs/promises';
await writeFile('wrapped.png', poster.bytes);

// browser
img.src = URL.createObjectURL(poster.blob());
```

`client` is your app's id. it goes out as `X-Wrapped-Client` and shows up on the [stats page](https://wrapped.devmatei.com/stats).

## your own stats

```js
const poster = await wrapped.wrapped({
  data: {
    artists: ['Artist One', 'Artist Two'],
    tracks: ['Track One', 'Track Two'],
    minutes: 12345,
    genre: 'indie rock',
  },
  template: 'sweater-2026',
});
```

## ranges

`range` takes a preset name or a full range:

```js
range: 'last_12_months'
range: { preset: 'specific_month', month: 12, year: 2026 }
range: { preset: 'custom', start: '2026-06-01', end: '2026-08-31' }
```

presets: `this_year`, `last_year`, `last_12_months`, `last_6_months`, `this_month`, `last_month`, `specific_month`, `specific_year`, `custom`, `all_time`.

## your own cover image

```js
await wrapped.wrapped({ data: { artists: ['A'] }, artworkFile: fileInput.files[0] });
```

png, jpeg or webp, up to 10 MiB. it's sent as multipart and isn't kept after the render.

## templates

```js
const { templates, page } = await wrapped.templates({ sort: 'popular', limit: 20 });
const next = await wrapped.templates({ sort: 'popular', limit: 20, cursor: page.next_cursor });
const one = await wrapped.template('black');
const thumb = wrapped.previewUrl('black', 'sm');
```

the list is cached with `If-None-Match`, so calling it again is cheap.

## errors

everything that goes wrong throws a `WrappedError`:

```js
import { WrappedError } from 'make-a-wrapped';

try {
  await wrapped.wrapped({ provider: 'lastfm', username: 'nobody-here' });
} catch (error) {
  if (error instanceof WrappedError) {
    showToUser(error.message); // safe for users
    console.warn(error.code, error.hint); // how to fix the request
  }
}
```

| field | what |
| --- | --- |
| `status` | http status, `0` if the server couldn't be reached |
| `code` | `bad_request`, `not_found`, `too_many_requests`, `bad_gateway`, `service_unavailable`, `timeout`, `network_error`, ... |
| `message` | what went wrong, fine to show users |
| `hint` | how to fix it, for you |
| `retryAfter` | seconds the server asked to wait, or `null` |

429, 503 and network errors are retried for you (3 times by default), waiting for `Retry-After` with jitter. a `502` means the username doesn't exist, its listens are private, or the music service is down, so it isn't retried.

## options

```js
new MakeAWrapped({
  client: 'my-app',          // required
  baseUrl: 'https://...',    // your own server, default the public one
  retries: 3,
  timeout: 60_000,           // per attempt, ms
  fetch,                     // custom fetch
});
```

every method also takes `{ signal }` to cancel.

## be nice

one poster per user action. no prefetching, no bulk renders, no rotating ips around the limits (15 posters a minute per ip). need more? ask on [discord](https://discord.gg/ucFGpJdznF).

full docs: https://wrapped.devmatei.com/docs
