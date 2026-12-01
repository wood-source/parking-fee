import concurrent.futures
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

spec = importlib.util.spec_from_file_location("parking_runtime", Path(__file__).with_name("runtime.py"))
r = importlib.util.module_from_spec(spec)
sys.modules["runtime"] = r
spec.loader.exec_module(r)


class ParkingJobsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_state = r.STATE
        r.STATE = Path(self.temp.name)
        self.now = datetime.fromisoformat("2026-12-01T09:00:00+08:00").timestamp()

    def tearDown(self):
        r.STATE = self.old_state
        self.temp.cleanup()

    def create(self, start=None, key="test-request-000001", now=None):
        return r.create_session(r.iso(self.now if start is None else start), key, self.now if now is None else now)

    def test_confirmed_sequence_and_cross_midnight(self):
        start = datetime.fromisoformat("2026-12-01T22:30:00+08:00").timestamp()
        trip = self.create(start=start, now=start)
        self.assertEqual([j["profile"] for j in trip["jobs"]], ["A", "B", "C"])
        self.assertEqual([j["dueAt"] for j in trip["jobs"]], [
            "2026-12-02T00:40:00+08:00", "2026-12-02T02:50:00+08:00", "2026-12-02T05:00:00+08:00"])

    def test_no_input_no_work(self):
        self.assertIsNone(r.claim_due(self.now))
        self.assertIsNone(r.latest_session())

    def test_duplicate_request_and_duplicate_start_are_idempotent(self):
        first = self.create()
        self.assertEqual(first, self.create())
        self.assertEqual(first, self.create(key="another-phone-0001"))
        with r.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 3)

    def test_conflicting_active_session_is_rejected(self):
        self.create()
        with self.assertRaises(ValueError):
            self.create(start=self.now - 60, key="different-trip-001")

    def test_past_slots_skipped_exact_boundary(self):
        trip = self.create(start=self.now - 130 * 60)
        self.assertEqual([j["status"] for j in trip["jobs"]], ["skipped", "pending", "pending"])

    def test_all_expired_and_invalid_times_create_nothing(self):
        for value in [r.iso(self.now - 391 * 60), r.iso(self.now + 301), "not-a-date", "2026-12-01T09:00:00"]:
            with self.assertRaises(ValueError):
                r.create_session(value, "invalid-start-001", self.now)
        self.assertIsNone(r.latest_session())

    def test_one_atomic_claim_even_across_workers(self):
        self.create()
        now = self.now + 130 * 60
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: r.claim_due(now), range(4)))
        self.assertEqual(sum(c is not None for c in claims), 1)
        self.assertEqual(next(c for c in claims if c)["profile"], "A")

    def test_interruption_does_not_resubmit(self):
        self.create()
        first = r.claim_due(self.now + 130 * 60)
        self.assertIsNone(r.claim_due(self.now + 151 * 60))
        with r.database() as db:
            self.assertEqual(db.execute("SELECT status FROM jobs WHERE id=?", (first["id"],)).fetchone()[0], "needs_attention")

    def test_late_wakeup_is_not_blindly_redeemed(self):
        self.create()
        self.assertIsNone(r.claim_due(self.now + 141 * 60))
        self.assertEqual(r.latest_session()["jobs"][0]["status"], "needs_attention")

    def test_submit_then_verify_and_prevent_replay(self):
        self.create()
        job = r.claim_due(self.now + 130 * 60)
        proof = r.STATE / "proof.json"
        proof.write_text(json.dumps({"hours": 2, "cash": 0, "verified": True}))
        with self.assertRaises(ValueError):
            r.transition(job["id"], job["claim_token"], "succeeded", "已验证", str(proof))
        r.transition(job["id"], job["claim_token"], "submitted", "已记录提交动作", now=self.now+131*60)
        r.transition(job["id"], job["claim_token"], "succeeded", "已核对2小时免费权益", str(proof), now=self.now+132*60)
        with self.assertRaises(ValueError):
            r.transition(job["id"], job["claim_token"], "submitted", "重试")

    def test_cancellation_stops_future_slots(self):
        trip = self.create()
        result = r.cancel_session(trip["id"])
        self.assertTrue(result["cancelled"])
        self.assertIsNone(r.claim_due(self.now + 130 * 60))
        self.assertTrue(all(j["status"] == "cancelled" for j in result["jobs"]))

    def test_cancel_during_submit_is_rejected(self):
        trip = self.create()
        r.claim_due(self.now + 130 * 60)
        with self.assertRaises(ValueError):
            r.cancel_session(trip["id"])

    def test_late_submission_and_double_submission_are_rejected(self):
        self.create()
        job = r.claim_due(self.now + 130 * 60)
        with self.assertRaises(ValueError):
            r.transition(job['id'],job['claim_token'],'submitted','准备提交',now=self.now+141*60)
        r.transition(job['id'],job['claim_token'],'submitted','准备提交',now=self.now+131*60)
        with self.assertRaises(ValueError):
            r.transition(job['id'],job['claim_token'],'submitted','重复提交',now=self.now+132*60)

    def test_stale_cloud_snapshot_cannot_overwrite_a_newer_lease(self):
        import cloud_client
        trip = self.create()
        sid = trip['id']
        trip['jobs'][0]['status'] = 'running'
        job = {'id':trip['jobs'][0]['id'],'claim_token':'test-lease','updated_at':self.now}
        cloud_client.mirror(trip, job, revision=12)
        stale = json.loads(json.dumps(trip)); stale['jobs'][0]['status'] = 'pending'
        cloud_client.mirror(stale, revision=11)
        with r.database() as db:
            row = db.execute('SELECT status,claim_token FROM jobs WHERE id=?',(job['id'],)).fetchone()
        self.assertEqual(tuple(row), ('running','test-lease'))
        # A newer sync may arrive before the claim response and initially lacks its private token.
        with r.database() as db:
            db.execute('UPDATE jobs SET claim_token=NULL WHERE id=?',(job['id'],))
        cloud_client.mirror(trip, job, revision=11)
        with r.database() as db:
            self.assertEqual(db.execute('SELECT claim_token FROM jobs WHERE id=?',(job['id'],)).fetchone()[0], 'test-lease')

    def test_http_authentication_and_unready_worker(self):
        (r.STATE / "config.json").write_text(json.dumps({"access_key": "only-a-test-secret"}))
        server = r.ThreadingHTTPServer(("127.0.0.1", 0), r.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:" + str(server.server_address[1])
        try:
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(base + "/api/status")
            self.assertEqual(caught.exception.code, 401)
            req = urllib.request.Request(base + "/api/status", headers={
                "Authorization": "Bearer only-a-test-secret", "Origin": "https://wood-source.github.io"})
            with urllib.request.urlopen(req) as response:
                data = json.load(response)
                self.assertFalse(data["workerReady"])
                self.assertIsNone(data["session"])
                self.assertEqual(response.headers["Access-Control-Allow-Origin"], "https://wood-source.github.io")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            req = urllib.request.Request(base + "/api/sessions", data=json.dumps({"startAt": r.iso(self.now)}).encode(),
                headers={"Authorization": "Bearer only-a-test-secret", "Idempotency-Key": "test-request-0001"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(req)
            self.assertEqual(caught.exception.code, 503)
            self.assertIsNone(r.latest_session())
        finally:
            server.shutdown(); server.server_close(); thread.join()


if __name__ == "__main__":
    unittest.main()
