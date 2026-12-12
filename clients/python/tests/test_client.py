import email.message
import io
import json
import unittest
import urllib.error

from make_a_wrapped import MakeAWrapped, WrappedError, build_request


def headers(**values):
    message = email.message.Message()
    for key, value in values.items():
        message[key.replace("_", "-")] = value
    return message


class Reply:
    def __init__(self, status, body=b"", **head):
        self.status, self.body, self.headers = status, body, headers(**head)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body


def error(status, body=None, **head):
    raw = json.dumps({"error": body}).encode() if body else b""
    return urllib.error.HTTPError("https://x", status, "err", headers(**head), io.BytesIO(raw))


class FakeOpener:
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, request, timeout):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def client(opener, **kwargs):
    return MakeAWrapped("my-app", opener=opener, sleep=lambda _: None, **kwargs)


class ClientTests(unittest.TestCase):
    def test_build_request(self):
        self.assertEqual(
            build_request(provider="lastfm", username="rj", range="last_year"),
            {"source": {"type": "provider", "provider": "lastfm", "username": "rj", "range": {"preset": "last_year"}}},
        )
        with self.assertRaises(ValueError):
            build_request(provider="lastfm", username="rj", data={"artists": ["a"]})
        with self.assertRaises(TypeError):
            build_request(data={"artists": ["a"]}, colour="red")

    def test_renders_and_sends_client_header(self):
        opener = FakeOpener(Reply(200, b"\x89PNG", Content_Type="image/png"))
        poster = client(opener).wrapped(data={"artists": ["A"]}, template="black")
        self.assertEqual((poster.data, poster.format), (b"\x89PNG", "png"))
        request = opener.requests[0]
        self.assertEqual(request.full_url, "https://wrapped.devmatei.com/api/v1/wrapped")
        self.assertEqual(request.get_header("X-wrapped-client"), "my-app")
        self.assertEqual(json.loads(request.data), {"data": {"artists": ["A"]}, "template": "black"})

    def test_artwork_goes_as_multipart(self):
        opener = FakeOpener(Reply(200, b"x", Content_Type="image/png"))
        client(opener).wrapped(data={"artists": ["A"]}, artwork_file=b"IMG")
        request = opener.requests[0]
        self.assertTrue(request.get_header("Content-type").startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="payload"', request.data)
        self.assertIn(b"IMG", request.data)

    def test_retries_busy_then_raises_with_hint(self):
        busy = lambda: error(503, {"code": "service_unavailable", "message": "busy", "hint": "wait"}, Retry_After="2")
        waits = []
        opener = FakeOpener(error(429, {"code": "too_many_requests", "message": "slow"}), busy(), busy(), busy())
        api = MakeAWrapped("my-app", opener=opener, sleep=waits.append)
        with self.assertRaises(WrappedError) as caught:
            api.wrapped(data={"artists": ["A"]})
        self.assertEqual((caught.exception.status, caught.exception.hint, caught.exception.retry_after), (503, "wait", 2.0))
        self.assertEqual(len(opener.requests), 4)
        self.assertTrue(all(2 <= wait <= 2.5 for wait in waits[1:]))

    def test_bad_request_is_not_retried(self):
        opener = FakeOpener(error(400, {"code": "bad_request", "message": "nope", "hint": "fix it"}))
        with self.assertRaises(WrappedError) as caught:
            client(opener).wrapped(provider="lastfm", username="rj")
        self.assertEqual(caught.exception.code, "bad_request")
        self.assertEqual(len(opener.requests), 1)

    def test_network_errors_are_retried(self):
        opener = FakeOpener(urllib.error.URLError("down"), Reply(200, b"x", Content_Type="image/png"))
        client(opener).wrapped(data={"artists": ["A"]})
        self.assertEqual(len(opener.requests), 2)

    def test_templates_use_etags(self):
        body = {"templates": [{"slug": "black"}]}
        opener = FakeOpener(Reply(200, json.dumps(body).encode(), ETag='"v1"'), error(304))
        api = client(opener, base_url="https://wrapped.example.org/api/v1/")
        self.assertEqual(api.templates(sort="newest", featured=True), body)
        self.assertEqual(api.templates(sort="newest", featured=True), body)
        self.assertEqual(opener.requests[1].full_url, "https://wrapped.example.org/api/v1/templates?sort=newest&featured=true")
        self.assertEqual(opener.requests[1].get_header("If-none-match"), '"v1"')
        self.assertEqual(api.preview_url("black", "sm"), "https://wrapped.example.org/api/v1/templates/black/preview.png?size=sm")


if __name__ == "__main__":
    unittest.main()
