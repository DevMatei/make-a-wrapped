"""Tests for running several nodes: counters, artwork, badges and templates."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from wrapped_fm import admin_accounts, badge_store, cluster, cluster_check, discord, metrics, node_stats, routes, temp_artwork
from wrapped_fm import templates as store
from wrapped_fm.app import create_app
from wrapped_fm.tests.test_templates import _valid_template

AUTH = {"Authorization": "Bearer s3cret"}


def _response(status=200, body=None, content=b"", content_type="application/json"):
    response = mock.Mock(status_code=status, content=content, headers={"Content-Type": content_type})
    response.json.return_value = body if body is not None else {}
    response.raise_for_status.side_effect = None if status < 400 else requests.HTTPError(str(status))
    return response


class NodeTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "wrapped-count.txt").write_text("1200")
        (self.dir / "template-uses.json").write_text(json.dumps({"black": 40, "retro-wave": 3}))
        self.patch(metrics, "COUNTER_DB", self.dir / "counters.db")
        self.patch(metrics, "WRAPPED_COUNT_FILE", self.dir / "wrapped-count.txt")
        self.patch(metrics, "LEGACY_USES_FILE", self.dir / "template-uses.json")
        self.patch(metrics, "NODE_ID", "homelab")
        self.patch(cluster, "CLUSTER_STATE_DIR", self.dir / "cluster")
        self.patch(cluster, "CLUSTER_SECRET", "s3cret")
        self.patch(cluster, "CLUSTER_PEERS", [])
        self.patch(cluster, "CLUSTER_PRIMARY", "")
        self.patch(cluster, "_primary_down_until", 0.0)
        self.patch(cluster, "_peer_down_until", {})
        self.patch(cluster, "_pushes_waiting", None)
        self.patch(node_stats, "STATS_DIR", self.dir / "node-stats")
        self.patch(node_stats, "_minutes", {})
        self.patch(node_stats, "_latency", node_stats.defaultdict(list))
        self.patch(node_stats, "_last_flush", 0.0)
        self.patch(cluster_check, "maybe_check", lambda: None)
        self.patch(discord, "_cached", None)
        self.patch(node_stats, "_everything_cache", None)
        self.patch(temp_artwork, "TEMP_ARTWORK_DIR", self.dir / "artwork")
        self.patch(badge_store, "BADGE_SNAPSHOT_DIR", str(self.dir / "badges"))
        for attr in ("TEMPLATE_LIBRARY_DIR", "TEMPLATE_ASSET_DIR", "TEMPLATE_SUBMISSION_DIR", "TEMPLATE_CREATOR_DIR"):
            self.patch(store, attr, str(self.dir / attr.lower()))

    def patch(self, target, attribute, value):
        patcher = mock.patch.object(target, attribute, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def client(self):
        app = create_app()
        app.config.update(TESTING=True, RATELIMIT_ENABLED=False)
        return app.test_client()


class CounterTests(NodeTestCase):
    def test_legacy_import_keeps_old_totals_once(self):
        self.assertEqual(metrics.read_wrapped_count(), 1200)
        self.assertEqual(metrics.read_totals(metrics.TEMPLATE_PREFIX), {"black": 40, "retro-wave": 3})

        metrics._initialised.clear()
        self.assertEqual(metrics.read_wrapped_count(), 1200)

    def test_increment_counts_total_and_service(self):
        metrics.increment_wrapped_count(service="lastfm")
        total = metrics.increment_wrapped_count(service="not-a-service")

        self.assertEqual(total, 1202)
        stats = metrics.read_stats()
        self.assertEqual(stats["services"]["lastfm"], 1)
        self.assertEqual(stats["days"][-1]["count"], 2)

    def test_record_generation_tracks_aggregate_dimensions(self):
        metrics.record_generation("api", "black", service="lastfm", client="navidrome")

        stats = metrics.read_stats()
        self.assertEqual(stats["total"], 1201)
        self.assertEqual(stats["sources"], {"api": 1})
        self.assertEqual(stats["generation_services"]["lastfm"], 1)
        self.assertEqual(stats["templates"], {"black": 1})
        self.assertEqual(stats["api_clients"], {"navidrome": 1})
        self.assertEqual(stats["daily_sources"][-1]["source"], "api")

    def test_merge_takes_max_per_row_without_double_counting(self):
        metrics.increment_wrapped_count()
        peer_rows = [["hetzner", "wrapped", "2026-10-25", 5], ["legacy", "wrapped", "", 1200]]

        metrics.merge_rows(peer_rows)
        metrics.merge_rows(peer_rows)
        metrics.merge_rows([["hetzner", "wrapped", "2026-10-25", 7]])

        self.assertEqual(metrics.read_wrapped_count(), 1200 + 1 + 7)

    def test_merge_drops_bad_rows(self):
        merged = metrics.merge_rows([
            ["x", "Bad Metric", "", 1],
            ["x", "wrapped", "yesterday", 1],
            ["x", "wrapped", "", -4],
            ["x", "wrapped", "", True],
            "nope",
            ["x", "wrapped", "", 2],
        ])

        self.assertEqual(merged, 1)

    def test_sync_survives_a_dead_peer(self):
        self.patch(cluster, "CLUSTER_PEERS", ["http://down", "http://up"])

        def fake_get(base, path, **kwargs):
            if base == "http://down":
                raise requests.ConnectionError("down")
            return _response(body={"rows": [["hetzner", "wrapped", "", 10]]})

        with mock.patch.object(cluster, "peer_get", side_effect=fake_get):
            results = metrics.sync_peers()

        self.assertEqual(results, {"http://down": False, "http://up": True})
        self.assertEqual(metrics.read_wrapped_count(), 1210)

    def test_background_jobs_run_once_per_interval(self):
        with mock.patch.object(cluster.time, "time", return_value=1000.0):
            self.assertTrue(cluster._claim("job", 60))
            self.assertFalse(cluster._claim("job", 60))
        with mock.patch.object(cluster.time, "time", return_value=1061.0):
            self.assertTrue(cluster._claim("job", 60))


class ArtworkAndBadgeTests(NodeTestCase):
    def test_artwork_is_shared_between_workers_via_disk(self):
        token = temp_artwork.store_artwork(b"png-bytes", "image/png")

        self.assertEqual(temp_artwork.fetch_artwork(token), (b"png-bytes", "image/png"))
        with self.assertRaises(temp_artwork.ArtworkMissingError):
            temp_artwork.fetch_artwork("../../etc/passwd")

    def test_missing_artwork_is_pulled_from_a_peer_and_kept(self):
        self.patch(cluster, "CLUSTER_PEERS", ["http://hetzner"])
        peer = _response(content=b"jpeg-bytes", content_type="image/jpeg")

        with mock.patch.object(cluster, "peer_get", return_value=peer) as peer_get:
            first = temp_artwork.fetch_artwork("tokenfromhetzner")
            second = temp_artwork.fetch_artwork("tokenfromhetzner")

        self.assertEqual(first, (b"jpeg-bytes", "image/jpeg"))
        self.assertEqual(second, first)
        peer_get.assert_called_once_with("http://hetzner", "/internal/artwork/tokenfromhetzner")

    def test_badges_push_on_publish_and_pull_on_miss(self):
        self.patch(cluster, "CLUSTER_PEERS", ["http://hetzner"])
        secret = "a" * 24
        with mock.patch.object(cluster, "push_to_peers") as push:
            badge_id = badge_store.store_snapshot(secret, {"artist": "Phoebe Bridgers"})
        push.assert_called_once_with(f"/internal/badges/{badge_id}", {"values": mock.ANY})

        other_id = "b" * 24
        peer = _response(body={"values": {"genre": "indie"}})
        with mock.patch.object(cluster, "peer_get", return_value=peer):
            snapshot = badge_store.fetch_snapshot(other_id)

        self.assertEqual(snapshot["genre"], "indie")
        self.assertEqual(badge_store.fetch_local_snapshot(other_id)["genre"], "indie")


class TemplateReplicationTests(NodeTestCase):
    def test_replica_mirrors_library_and_assets(self):
        primary = {
            "library": {"retro-wave.json": b'{"template": {}}'},
            "assets": {"retro-wave/background.png": b"png"},
        }
        manifest = {
            kind: {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
            for kind, files in primary.items()
        }
        manifest["library"]["../../escape.json"] = "x"
        os.makedirs(store.TEMPLATE_LIBRARY_DIR)
        Path(store.TEMPLATE_LIBRARY_DIR, "removed.json").write_text("{}")

        stats = store.apply_replication(manifest, lambda kind, name: primary[kind][name])

        self.assertEqual(stats, {"written": 2, "removed": 1})
        self.assertEqual(sorted(os.listdir(store.TEMPLATE_LIBRARY_DIR)), ["retro-wave.json"])
        local = store.replication_manifest()
        self.assertEqual(list(local["library"]), ["retro-wave.json"])
        self.assertEqual(local["assets"], manifest["assets"])

    def test_asset_paths_cannot_escape(self):
        self.assertIsNone(store.resolve_template_asset_path("/template-assets/x/../../../.env"))
        self.assertIsNone(store.replicated_path("assets", "x/../../.env"))
        self.assertIsNotNone(store.resolve_template_asset_path("/template-assets/x/background.png"))


class RouteTests(NodeTestCase):
    def test_internal_routes_need_the_secret(self):
        client = self.client()
        for path in ("/internal/counters", "/internal/templates/manifest", "/internal/badges/" + "c" * 24):
            with self.subTest(path=path):
                self.assertEqual(client.get(path).status_code, 404)
                self.assertEqual(client.get(path, headers={"Authorization": "Bearer nope"}).status_code, 404)

        response = client.get("/internal/counters", headers=AUTH)
        self.assertIn(["legacy", "wrapped", "", 1200], response.get_json()["rows"])

    def test_public_count_keeps_its_shape(self):
        client = self.client()
        client.post("/metrics/wrapped", json={"service": "navidrome"})

        body = client.get("/metrics/wrapped").get_json()

        self.assertEqual(set(body), {"count", "since"})
        self.assertEqual(body["count"], 1201)
        self.assertEqual(client.get("/metrics/stats").get_json()["services"]["navidrome"], 1)

    def test_replica_forwards_submissions_and_queues_them_while_primary_is_down(self):
        self.patch(cluster, "CLUSTER_PRIMARY", "http://homelab")
        client = self.client()
        submission = {"creator": {"secret": "a" * 24, "name": "Matei"}, "template": _valid_template()}

        with mock.patch.object(cluster, "peer_post", return_value=_response(body={"ok": True, "submission_id": "abc"})) as post:
            ok = client.post("/api/templates/submit", json={"template": {}})
        with mock.patch.object(cluster, "peer_post", return_value=_response(400, {"description": "Bad template."})):
            bad = client.post("/api/templates/submit", json={"template": {}})
        with mock.patch.object(cluster, "peer_post", side_effect=requests.ConnectionError("down")):
            invalid = client.post("/api/templates/submit", json={"template": {}})
            queued = client.post("/api/templates/submit", json=submission)

        self.assertEqual(ok.get_json()["submission_id"], "abc")
        post.assert_called_once_with("http://homelab", "/internal/templates/submit", json={"template": {}})
        self.assertEqual(bad.status_code, 400)
        self.assertIn(b"Bad template.", bad.data)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(queued.status_code, 200)
        submission_id = queued.get_json()["submission_id"]
        self.assertEqual(cluster.outbox_size(), 1)

        primary = self.client()
        with mock.patch.object(cluster, "peer_post", side_effect=lambda base, path, **kw: primary.post(path, headers={**kw["headers"], **AUTH}, json=kw["json"])):
            self.assertEqual(cluster.flush_outbox(), 0)
            self.assertEqual(cluster.flush_outbox(), 0)

        self.assertEqual(cluster.outbox_size(), 0)
        self.assertEqual([s["submission_id"] for s in store.get_pending_submissions()], [submission_id])

    def test_primary_handles_forwarded_submissions(self):
        response = self.client().post("/internal/templates/submit", json={"template": {}}, headers=AUTH)

        self.assertEqual(response.status_code, 400)
        self.assertIn("description", response.get_json())

class SeamlessPeerTests(NodeTestCase):
    def test_a_slow_or_failing_primary_is_not_marked_down(self):
        self.patch(cluster, "CLUSTER_PRIMARY", "http://home")
        with mock.patch.object(cluster.requests, "post", side_effect=requests.ReadTimeout("slow")):
            with self.assertRaises(cluster.PrimaryUnavailableError):
                cluster.call_primary("admin-stats")
        with mock.patch.object(cluster.requests, "post", return_value=_response(500, {"description": "boom"})):
            with self.assertRaises(cluster.ForwardedError):
                cluster.call_primary("admin-stats")
        self.assertEqual(cluster._primary_down_until, 0.0)
        self.assertFalse(cluster.peer_is_down("http://home"))

    def test_a_down_peer_is_skipped_until_the_retry_window_passes(self):
        self.patch(cluster, "CLUSTER_PEERS", ["http://ro"])
        with mock.patch.object(cluster.requests, "get", side_effect=requests.ConnectTimeout("slow")) as get:
            self.assertIsNone(cluster.fetch_from_peers("/internal/artwork/x"))
            self.assertIsNone(cluster.fetch_from_peers("/internal/artwork/x"))
        self.assertEqual(get.call_count, 1)

        with mock.patch.object(cluster.time, "time", return_value=cluster.time.time() + 31), \
                mock.patch.object(cluster.requests, "get", return_value=_response()) as get:
            self.assertIsNotNone(cluster.fetch_from_peers("/internal/artwork/x"))
        get.assert_called_once()

    def test_a_tunnel_error_page_marks_the_peer_down(self):
        with mock.patch.object(cluster.requests, "get", return_value=_response(530)):
            cluster.peer_get("http://ro", "/internal/counters")
        self.assertTrue(cluster.peer_is_down("http://ro"))
        with mock.patch.object(cluster.requests, "get", return_value=_response()):
            cluster.peer_get("http://ro", "/internal/counters", allow_down=True)
        self.assertFalse(cluster.peer_is_down("http://ro"))

    def test_failed_pushes_wait_on_disk_and_go_out_later(self):
        self.patch(cluster, "CLUSTER_PEERS", ["http://ro"])
        with mock.patch.object(cluster, "peer_post", side_effect=requests.ConnectionError("down")):
            self.assertFalse(cluster._push("http://ro", "/internal/badges/a", {"v": 1}))
            cluster._queue_push("http://ro", "/internal/badges/a", {"v": 1})
            cluster._queue_push("http://ro", "/internal/badges/a", {"v": 2})
            cluster._queue_push("http://ro", "/internal/badges/b", {"v": 1})
            self.assertEqual(cluster.flush_pushes(), 2)
        self.assertTrue(cluster.pending_pushes())

        with mock.patch.object(cluster, "peer_post", return_value=_response()) as post:
            self.assertEqual(cluster.flush_pushes(), 0)
        self.assertFalse(cluster.pending_pushes())
        sent = sorted((call.args[1], call.kwargs["json"]["v"]) for call in post.call_args_list)
        self.assertEqual(sent, [("/internal/badges/a", 2), ("/internal/badges/b", 1)])

    def test_a_rejected_push_is_not_retried(self):
        self.patch(cluster, "CLUSTER_PEERS", ["http://ro"])
        cluster._queue_push("http://ro", "/internal/badges/a", {"v": 1})
        with mock.patch.object(cluster, "peer_post", return_value=_response(400)):
            self.assertEqual(cluster.flush_pushes(), 0)


class ClusterCheckTests(NodeTestCase):
    def profile(self, **changes):
        base = cluster_check.profile()
        settings = {**base["settings"], **changes.pop("settings", {})}
        return {**base, **changes, "settings": settings}

    def test_matching_nodes_have_nothing_to_report(self):
        self.assertEqual(cluster_check.compare(self.profile(), self.profile(node="ro", role="replica", primary="http://homelab")), [])

    def test_stats_client_labels_that_differ_are_named(self):
        here = self.profile(node="homelab", settings={"APP_STATS_API_CLIENTS": ["navalyze", "resonus", "sonosphere"]})
        there = self.profile(node="ro", role="replica", primary="http://homelab", settings={"APP_STATS_API_CLIENTS": ["navalyze", "sonosphere"]})
        problems = cluster_check.compare(here, there)
        self.assertEqual(problems, ["APP_STATS_API_CLIENTS: homelab=navalyze,resonus,sonosphere, ro=navalyze,sonosphere"])

    def test_version_role_and_secret_problems(self):
        here = self.profile(node="homelab", version="v1.6.0", role="primary")
        there = self.profile(node="ro", version="v1.5.2", role="primary", settings={"TURNSTILE_SECRET_KEY": "abc", "LASTFM_API_KEY": False})
        here["settings"]["LASTFM_API_KEY"] = True
        problems = "\n".join(cluster_check.compare(here, there))
        self.assertIn("version: homelab runs v1.6.0, ro runs v1.5.2", problems)
        self.assertIn("both homelab and ro act as primary", problems)
        self.assertIn("TURNSTILE_SECRET_KEY: differs", problems)
        self.assertIn("LASTFM_API_KEY: set on homelab, missing on ro", problems)

    def test_secrets_never_leave_the_node_in_plain_text(self):
        with mock.patch.object(cluster_check.config, "TURNSTILE_SECRET_KEY", "very-secret"):
            body = json.dumps(cluster_check.profile())
        self.assertNotIn("very-secret", body)

    def test_profile_route_needs_the_cluster_secret(self):
        client = self.client()
        self.assertEqual(client.get("/internal/cluster/profile").status_code, 404)
        response = client.get("/internal/cluster/profile", headers=AUTH)
        self.assertEqual(response.status_code, 200)
        self.assertIn("settings", response.get_json())

    def test_check_tells_an_old_peer_from_a_wrong_secret(self):
        def fake_get(base, path, **kwargs):
            return _response(404 if path == "/internal/cluster/profile" else 200)

        with mock.patch.object(cluster, "peer_get", side_effect=fake_get):
            old = cluster_check.check_peer("http://ro")
        with mock.patch.object(cluster, "peer_get", return_value=_response(404)):
            wrong = cluster_check.check_peer("http://ro")
        self.assertIn("older version", old["problems"][0])
        self.assertIn("CLUSTER_SECRET", wrong["problems"][0])


class NodeStatsTests(NodeTestCase):
    def test_slow_requests_keep_their_steps(self):
        self.patch(node_stats, "_slow", node_stats.deque(maxlen=30))
        app = create_app()
        with app.test_request_context("/api/v1/wrapped", method="POST", headers={"X-Wrapped-Client": "resonus"}):
            with node_stats.phase("read body"):
                pass
            node_stats.g.phases["read body"] = 4.2
            node_stats.record_upstream("https://ws.audioscrobbler.com/2.0/", 200, 0.5)
            with self.assertLogs("wrapped_fm", "WARNING") as logs:
                node_stats.record_request("/api/v1/wrapped", 200, 5.0, "wrapped_api_v1.generate_wrapped_api")
            node_stats.record_request("/api/v1/wrapped", 200, 0.2, "wrapped_api_v1.generate_wrapped_api")

        slow = node_stats.snapshot()["slow"]
        self.assertEqual(len(slow), 1)
        self.assertEqual(slow[0]["endpoint"], "generate_wrapped_api")
        self.assertEqual(slow[0]["phases"], {"read body": 4200})
        self.assertEqual(slow[0]["upstream"]["ws.audioscrobbler.com"]["calls"], 1)
        self.assertEqual(slow[0]["client"], "resonus")
        self.assertIn("read body 4.2s", logs.output[0])

    def test_requests_upstream_and_renders_are_counted(self):
        node_stats.record_request("/api/v1/wrapped", 200, 0.2)
        node_stats.record_request("/api/v1/wrapped", 502, 0.1)
        node_stats.record_request("/js/main.js", 200, 0.01)
        node_stats.record_upstream("https://api.listenbrainz.org/1/x", 429, 0.3)
        node_stats.record_upstream("https://api.listenbrainz.org/1/x", 200, 0.1)
        node_stats.record_render(0.05, True)

        traffic = node_stats.snapshot()["traffic"]

        self.assertEqual(traffic["requests"]["api"], {"2xx": 1, "5xx": 1})
        self.assertEqual(traffic["requests"]["static"], {"2xx": 1})
        self.assertEqual(sum(traffic["per_minute"]), 2)
        self.assertEqual(traffic["upstream"]["api.listenbrainz.org"]["calls"], 2)
        self.assertEqual(traffic["upstream"]["api.listenbrainz.org"]["limited"], 1)
        self.assertEqual(traffic["renders"], {"ok": 1})

    def test_other_workers_are_added_up_from_disk(self):
        node_stats.STATS_DIR.mkdir(parents=True)
        minute = str(int(node_stats.time.time() // 60))
        other = {"pid": 1, "started": 10, "written": node_stats.time.time(), "rss_mb": 50,
                 "minutes": {minute: {"requests": {"pages|2xx": 3}, "upstream": {}, "renders": {}}}, "latency": {}}
        (node_stats.STATS_DIR / "worker-1.json").write_text(json.dumps(other))
        (node_stats.STATS_DIR / "worker-2.json").write_text(json.dumps({**other, "written": 0}))
        node_stats.record_request("/", 200, 0.01)

        stats = node_stats.snapshot()

        self.assertEqual(stats["app"]["workers"], 2)
        self.assertEqual(stats["traffic"]["requests"]["pages"], {"2xx": 4})
        self.assertFalse((node_stats.STATS_DIR / "worker-2.json").exists())

    def test_admin_stats_need_the_review_key_and_include_peers(self):
        self.patch(routes, "TEMPLATE_REVIEW_KEY", "review")
        self.patch(cluster, "CLUSTER_PEERS", ["http://ro"])
        metrics.record_generation("site", "black", service="lastfm")
        client = self.client()
        self.assertEqual(client.get("/api/admin/stats").status_code, 401)
        self.assertEqual(client.get("/internal/node/stats").status_code, 404)
        with mock.patch.object(cluster, "peer_get", side_effect=requests.ConnectTimeout("down")):
            body = client.get("/api/admin/stats", headers={"Authorization": "Bearer review"}).get_json()
        self.assertEqual(len(body["nodes"]), 2)
        self.assertEqual(body["nodes"][1]["error"], "ConnectTimeout")
        self.assertIn("homelab", body["wraps"]["nodes"])
        self.assertEqual(len(body["wraps"]["days"]), 60)

    def test_audience_is_only_country_and_device_kind(self):
        self.assertEqual(metrics.audience({"CF-IPCountry": "RO", "User-Agent": "okhttp/4.12.0"}), ("ro", "android-app"))
        self.assertEqual(metrics.audience({"CF-IPCountry": "XX", "User-Agent": "Resonus/1 CFNetwork/1490 Darwin/23"}), ("unknown", "ios-app"))
        self.assertEqual(metrics.audience({"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0)"}), ("unknown", "phone"))
        self.assertEqual(metrics.audience({"User-Agent": "curl/8.0"}), ("unknown", "script"))

    def test_usage_groups_wraps_by_window(self):
        client = self.client()
        client.post("/metrics/wrapped", json={"service": "lastfm", "template": "black"},
                    headers={"CF-IPCountry": "DE", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
        usage = node_stats.usage()
        self.assertEqual(usage["countries"]["de"], {"today": 1, "7d": 1, "30d": 1})
        self.assertEqual(usage["devices"]["desktop"]["30d"], 1)
        self.assertEqual(usage["services"]["lastfm"]["today"], 1)
        self.assertEqual(usage["templates"]["black"]["7d"], 1)


class DiscordTests(NodeTestCase):
    def setUp(self):
        super().setUp()
        self.patch(routes, "TEMPLATE_REVIEW_KEY", "review")
        self.notify = mock.Mock()
        self.patch(discord, "notify", self.notify)

    def submit(self, slug="test-slug", submission_id=None):
        payload = {"creator": {"secret": "a" * 24, "name": "Matei"}, "template": _valid_template(slug), "reason": "my first one"}
        return routes._submit_template(payload, submission_id)

    def test_new_submissions_ping_once_even_when_replayed(self):
        with self.client().application.app_context():
            first = self.submit(submission_id="0123456789abcdef")
            self.submit(submission_id="0123456789abcdef")
        self.notify.assert_called_once()
        self.assertIn("Test Template", self.notify.call_args.args[0])
        self.assertEqual(first["status"], "pending_review")

    def test_reviews_are_logged_and_posted(self):
        with self.client().application.app_context():
            submission_id = self.submit()["submission_id"]
            other_id = self.submit("other-slug")["submission_id"]
        client = self.client()
        headers = {"Authorization": "Bearer review"}
        listing = client.post("/api/templates/review", json={"action": "list"}, headers=headers).get_json()
        self.assertEqual(len(listing["pending"]), 2)
        self.assertFalse(listing["pending"][0]["slug_taken"])

        client.post("/api/templates/review", json={"action": "approve", "submission_id": submission_id}, headers=headers)
        client.post("/api/templates/review", json={"action": "reject", "submission_id": other_id, "note": "too empty"}, headers=headers)

        recent = client.post("/api/templates/review", json={"action": "list"}, headers=headers).get_json()["recent"]
        self.assertEqual([(r["action"], r["slug"]) for r in recent], [("reject", "other-slug"), ("approve", "test-slug")])
        self.assertEqual(recent[0]["note"], "too empty")
        titles = [call.args[0] for call in self.notify.call_args_list]
        self.assertIn("approved: Test Template", titles)
        self.assertIn("rejected: Test Template", titles)

    def test_cluster_problems_post_on_change_only(self):
        self.patch(cluster, "CLUSTER_PEERS", ["http://ro"])
        results = [{"peer": "http://ro", "node": "ro", "ok": False, "problems": ["version: a vs b"]}]
        with mock.patch.object(cluster_check, "check_all", return_value=results):
            cluster_check._background_check()
            cluster_check._background_check()
        with mock.patch.object(cluster_check, "check_all", return_value=[{**results[0], "ok": True, "problems": []}]):
            cluster_check._background_check()
        titles = [call.args[0] for call in self.notify.call_args_list]
        self.assertEqual(titles, ["cluster: ro needs a look", "cluster: ro is fine again"])

    def test_health_alerts_fire_and_clear(self):
        busy = {"node": "homelab", "traffic": {"last_5_minutes": {"2xx": 50, "5xx": 30},
                                              "upstream_5_minutes": {"api.listenbrainz.org": {"limited": 25}}},
                "host": {"pressure_60s": {"io": 75.0}}}
        self.assertEqual(sorted(node_stats.health_problems(busy)),
                         ["5xx errors", "api.listenbrainz.org rate limit", "io pressure"])
        with mock.patch.object(node_stats, "snapshot", return_value=busy):
            node_stats.check_health()
            node_stats.check_health()
        self.assertEqual(self.notify.call_count, 3)
        with mock.patch.object(node_stats, "snapshot", return_value={"node": "homelab"}):
            node_stats.check_health()
        self.assertEqual(self.notify.call_count, 6)
        self.assertTrue(all("ok again" in call.args[0] for call in self.notify.call_args_list[3:]))

    def test_webhook_payload_never_pings_anyone(self):
        payload = discord.build("new template: @everyone", "x" * 5000, fields=[("by", "", True)])
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertLessEqual(len(payload["embeds"][0]["description"]), 3500)
        self.assertEqual(payload["embeds"][0]["fields"][0]["value"], "-")

    def test_warnings_ping_here_and_user_text_cannot_ping(self):
        payload = discord.build("heads up: @everyone", ping=True)
        self.assertEqual(payload["content"], "@here")
        self.assertEqual(payload["allowed_mentions"], {"parse": ["everyone"], "roles": []})
        self.assertNotIn("content", discord.build("approved: x"))

    def test_one_node_shares_the_webhook_and_pings_with_the_others(self):
        url = "https://discord.com/api/webhooks/123456789/" + "a" * 60
        self.assertFalse(discord.save("https://example.com/hook"))
        self.assertEqual(discord.parse_mention("123456789012 <@&223456789012>, @here"), "<@&123456789012> <@&223456789012> @here")
        self.assertIsNone(discord.parse_mention("@maintainer"))
        with mock.patch.object(cluster, "push_to_peers") as push:
            self.assertTrue(discord.set_from_admin(url, "<@&123456789012>"))
        shared = push.call_args.args[1]
        payload = discord.build("x", ping=True)
        self.assertEqual(payload["content"], "<@&123456789012>")
        self.assertEqual(payload["allowed_mentions"], {"parse": [], "roles": ["123456789012"]})

        (self.dir / "discord.json").unlink()
        self.patch(discord, "_cached", None)
        discord.accept_from_peer(shared)
        self.assertEqual((discord.webhook_url(), discord.mention()), (url, "<@&123456789012>"))
        discord.accept_from_peer({**shared, "updated_at": shared["updated_at"] - 10, "url": ""})
        self.assertEqual(discord.webhook_url(), url)
        discord.accept_from_peer({**shared, "updated_at": shared["updated_at"] + 10, "url": ""})
        self.assertEqual(discord.webhook_url(), "")

    def test_a_webhook_in_one_nodes_env_reaches_the_others(self):
        url = "https://discord.com/api/webhooks/123456789/" + "b" * 60
        discord.accept_from_peer({"url": "", "mention": None, "updated_at": 0, "env_url": url})
        self.assertEqual(discord.webhook_url(), url)
        self.assertEqual(discord.where_from(), "another node's env")

    def test_logged_errors_go_out_once_per_half_hour(self):
        self.patch(discord, "enabled", lambda: True)
        handler = discord.ErrorHandler()
        record = logging.LogRecord("wrapped_fm.api", 40, __file__, 1, "Unhandled API error", (), None)
        handler.emit(record)
        handler.emit(record)
        self.assertEqual(self.notify.call_count, 1)
        self.assertTrue(self.notify.call_args.kwargs["ping"])


class AdminAccountTests(NodeTestCase):
    def setUp(self):
        super().setUp()
        self.patch(routes, "TEMPLATE_REVIEW_KEY", "master")
        self.patch(admin_accounts, "_SCRYPT", {"n": 2 ** 4, "r": 8, "p": 1, "dklen": 32})
        self.patch(discord, "notify", mock.Mock())
        self.app = self.client()

    def admin(self, endpoint, auth="master", **body):
        return self.app.post(f"/api/admin/{endpoint}", json=body, headers={"Authorization": f"Bearer {auth}"})

    def invite(self, name, role="admin"):
        return self.admin("accounts", action="invite", name=name, role=role).get_json()["token"]

    def test_invite_lets_someone_pick_their_own_password(self):
        token = self.invite("ethan")
        self.assertEqual(self.admin("invite-info", auth="", **{"token": token}).get_json()["name"], "ethan")
        self.assertEqual(self.admin("accept-invite", auth="", **{"token": token, "password": "short"}).status_code, 400)
        joined = self.admin("accept-invite", auth="", **{"token": token, "password": "a long password"}).get_json()
        self.assertEqual((joined["name"], joined["role"]), ("ethan", "admin"))
        self.assertEqual(self.admin("accept-invite", auth="", **{"token": token, "password": "a long password"}).status_code, 400)

        session = self.admin("login", auth="", name="Ethan", password="a long password").get_json()["token"]
        self.assertEqual(self.admin("me", auth=session).get_json()["role"], "admin")
        self.assertEqual(self.app.get("/api/admin/stats", headers={"Authorization": f"Bearer {session}"}).status_code, 200)
        self.assertEqual(self.admin("accounts", auth=session).status_code, 403)
        self.assertEqual(self.admin("discord", auth=session, action="save", mention="@here").status_code, 403)
        self.assertEqual(self.admin("login", auth="", name="ethan", password="wrong password").status_code, 400)

    def test_password_change_and_removal_log_people_out(self):
        token = self.invite("ethan", "reviewer")
        session = self.admin("accept-invite", auth="", **{"token": token, "password": "first password"}).get_json()["token"]
        self.assertEqual(self.admin("stats", auth=session).status_code, 403)
        review = self.app.post("/api/templates/review", json={"action": "list"}, headers={"Authorization": f"Bearer {session}"})
        self.assertEqual(review.status_code, 200)

        fresh = self.admin("password", auth=session, current="first password", password="second password").get_json()["token"]
        self.assertEqual(self.admin("me", auth=session).status_code, 401)
        self.assertEqual(self.admin("me", auth=fresh).status_code, 200)
        self.admin("accounts", action="remove", name="ethan")
        self.assertEqual(self.admin("me", auth=fresh).status_code, 401)

    def test_last_owner_stays_and_tokens_cannot_be_forged(self):
        token = self.invite("matei", "owner")
        session = self.admin("accept-invite", auth="", **{"token": token, "password": "owner password"}).get_json()["token"]
        self.assertEqual(self.admin("accounts", auth=session, action="remove", name="matei").status_code, 400)
        self.assertEqual(self.admin("accounts", auth=session, action="role", name="matei", role="admin").status_code, 400)
        forged = session.rsplit(".", 1)[0] + ".0000"
        self.assertEqual(self.admin("me", auth=forged).status_code, 401)
        self.assertNotIn("owner password", (self.dir / "admin-accounts.json").read_text())

    def test_reviews_record_who_did_them(self):
        token = self.invite("ethan")
        session = self.admin("accept-invite", auth="", **{"token": token, "password": "a long password"}).get_json()["token"]
        with self.app.application.app_context():
            submission_id = routes._submit_template({"creator": {"secret": "a" * 24, "name": "Matei"}, "template": _valid_template()})["submission_id"]
        self.app.post("/api/templates/review", json={"action": "reject", "submission_id": submission_id},
                      headers={"Authorization": f"Bearer {session}"})
        recent = self.app.post("/api/templates/review", json={"action": "list"}, headers={"Authorization": "Bearer master"}).get_json()["recent"]
        self.assertEqual(recent[0]["by"], "ethan")

