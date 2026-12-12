# make-a-wrapped

client for the [make a wrapped](https://wrapped.devmatei.com) api. turns a listenbrainz, last.fm, libre.fm or sonosphere username (or your own stats) into a wrapped style poster.

free, no api key, no dependencies. python 3.9+.

```bash
pip install make-a-wrapped
```

## quick start

```python
from make_a_wrapped import MakeAWrapped

wrapped = MakeAWrapped("my-app")

poster = wrapped.wrapped(provider="lastfm", username="rj", range="this_year", template="black")
poster.save("wrapped.png")
```

`"my-app"` is your app's id. it goes out as `X-Wrapped-Client` and shows up on the [stats page](https://wrapped.devmatei.com/stats).

a `Poster` has `data` (bytes), `content_type`, `format`, `save(path)`, `base64()` and `data_url()`.

## your own stats

```python
poster = wrapped.wrapped(
    data={
        "artists": ["Artist One", "Artist Two"],
        "tracks": ["Track One", "Track Two"],
        "minutes": 12345,
        "genre": "indie rock",
    },
    template="sweater-2026",
)
```

## ranges

```python
range="last_12_months"
range={"preset": "specific_month", "month": 12, "year": 2026}
range={"preset": "custom", "start": "2026-06-01", "end": "2026-08-31"}
```

presets: `this_year`, `last_year`, `last_12_months`, `last_6_months`, `this_month`, `last_month`, `specific_month`, `specific_year`, `custom`, `all_time`.

## your own cover image

```python
with open("cover.jpg", "rb") as image:
    wrapped.wrapped(data={"artists": ["A"]}, artwork_file=image)
```

png, jpeg or webp, up to 10 MiB. it isn't kept after the render.

## templates

```python
page = wrapped.templates(sort="popular", limit=20)
more = wrapped.templates(sort="popular", limit=20, cursor=page["page"]["next_cursor"])
black = wrapped.template("black")
thumb = wrapped.preview_url("black", "sm")
```

the list is cached with `If-None-Match`, so calling it again is cheap.

## errors

everything that goes wrong raises `WrappedError`:

```python
from make_a_wrapped import WrappedError

try:
    wrapped.wrapped(provider="lastfm", username="nobody-here")
except WrappedError as error:
    print(error.message)   # safe to show users
    print(error.code, error.hint)  # how to fix the request
```

fields: `status` (0 if the server couldn't be reached), `code`, `message`, `hint`, `docs`, `retry_after`.

429, 503 and network errors are retried for you (3 times by default), waiting for `Retry-After` with jitter. a `502` means the username doesn't exist, its listens are private, or the music service is down, so it isn't retried.

## options

```python
MakeAWrapped(
    "my-app",
    base_url="https://...",  # your own server, default the public one
    retries=3,
    timeout=60,              # seconds per attempt
)
```

## be nice

one poster per user action. no prefetching, no bulk renders, no rotating ips around the limits (15 posters a minute per ip). need more? ask on [discord](https://discord.gg/ucFGpJdznF).

full docs: https://wrapped.devmatei.com/docs
