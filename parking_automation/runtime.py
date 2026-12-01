"""Durable, event-triggered parking jobs and a narrowly scoped phone bridge."""
import argparse
import contextlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("PARKING_STATE_DIR", ROOT / "hopson_lab/data/parking_automation"))
TZ = ZoneInfo("Asia/Shanghai")
SLOTS = (("A", 130, "emulator-5554"), ("B", 260, "emulator-5560"), ("C", 390, "emulator-5562"))
MALL = "北京超级合生汇"
TERMINAL = {"succeeded", "skipped", "needs_attention", "cancelled"}
log = logging.getLogger(__name__)


def configure_logging():
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE.chmod(0o700)
    logging.basicConfig(level=logging.INFO,
        format="%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s:%(filename)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(), logging.FileHandler(STATE / "runtime.log")])


def config():
    p = STATE / "config.json"
    if not p.exists():
        raise ValueError("停车接收服务尚未初始化")
    return json.loads(p.read_text())


@contextlib.contextmanager
def database():
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(STATE / "jobs.sqlite3", timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
      CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY, idempotency TEXT UNIQUE NOT NULL, start_at REAL UNIQUE NOT NULL,
        created_at REAL NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, profile TEXT NOT NULL,
        serial TEXT NOT NULL, due_at REAL NOT NULL, status TEXT NOT NULL,
        updated_at REAL NOT NULL, claim_token TEXT, note TEXT NOT NULL DEFAULT '',
        evidence TEXT NOT NULL DEFAULT '', UNIQUE(session_id, profile));
      CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    try:
        yield db
    finally:
        db.close()


def iso(value):
    return datetime.fromtimestamp(value, TZ).isoformat(timespec="seconds")


def public_session(db, sid):
    row = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if row is None:
        raise ValueError("未找到本次停车任务")
    jobs = [dict(r) for r in db.execute("SELECT * FROM jobs WHERE session_id=? ORDER BY due_at", (sid,))]
    return {"id": sid, "startAt": iso(row["start_at"]), "mall": MALL,
        "cancelled": bool(row["cancelled"]), "jobs": [{
            "id": r["id"], "profile": r["profile"], "dueAt": iso(r["due_at"]),
            "status": r["status"], "note": r["note"]} for r in jobs]}


def create_session(start_at, key, now=None):
    now = time.time() if now is None else now
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,100}", key):
        raise ValueError("请刷新页面后重新确认")
    try:
        dt = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("停车开始时间必须含时区")
        stamp = dt.timestamp()
    except (ValueError, AttributeError, TypeError) as e:
        raise ValueError("停车开始时间无效") from e
    if stamp > now + 300 or stamp < now - 24 * 3600:
        raise ValueError("请输入过去24小时内的实际入场时间")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT * FROM sessions WHERE idempotency=? OR start_at=?", (key, stamp)).fetchone()
        if old:
            if old["start_at"] != stamp:
                raise ValueError("这次确认已经提交，请勿用同一请求修改入场时间")
            return public_session(db, old["id"])
        active = db.execute("SELECT id FROM sessions WHERE cancelled=0 AND id IN "
            "(SELECT session_id FROM jobs WHERE status IN ('pending','running','submitted')) LIMIT 1").fetchone()
        if active:
            raise ValueError("已有本次停车任务，请先查看或取消，勿重复新建")
        if stamp + 390 * 60 <= now:
            raise ValueError("三次兑换时间均已过期，未创建任务")
        recent = db.execute("SELECT count(*) FROM sessions WHERE created_at>?", (now - 60,)).fetchone()[0]
        if recent >= 5:
            raise ValueError("确认过于频繁，请稍等一分钟再试")
        sid = secrets.token_hex(12)
        db.execute("INSERT INTO sessions VALUES (?,?,?,?,0)", (sid, key, stamp, now))
        for profile, minutes, serial in SLOTS:
            due = stamp + minutes * 60
            status = "skipped" if due <= now else "pending"
            note = "确认时已到期，已跳过" if status == "skipped" else "等待兑换时间"
            db.execute("INSERT INTO jobs(id,session_id,profile,serial,due_at,status,updated_at,note) VALUES (?,?,?,?,?,?,?,?)",
                (sid + "-" + profile, sid, profile, serial, due, status, now, note))
        result = public_session(db, sid)
        db.commit()
    log.info("[SESSION] created session_id=%s slots=3", sid)
    return result


def claim_due(now=None):
    import cloud_client
    if cloud_client.enabled():
        return cloud_client.claim()
    now = time.time() if now is None else now
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        # Never replay a worker whose last action may have reached the merchant.
        db.execute("UPDATE jobs SET status='needs_attention',note='执行中断，需核对兑换记录，未自动重试',updated_at=? "
            "WHERE status IN ('running','submitted') AND updated_at<?", (now, now - 20 * 60))
        if db.execute("SELECT id FROM jobs WHERE status IN ('running','submitted') LIMIT 1").fetchone():
            db.commit()
            return None
        overdue = db.execute("UPDATE jobs SET status='needs_attention',note='电脑未及时执行，已停止补兑，请检查',updated_at=? "
            "WHERE status='pending' AND due_at<?", (now, now - 10 * 60)).rowcount
        row = db.execute("SELECT j.* FROM jobs j JOIN sessions s ON s.id=j.session_id "
            "WHERE s.cancelled=0 AND j.status='pending' AND j.due_at<=? ORDER BY j.due_at LIMIT 1", (now,)).fetchone()
        if not row:
            db.commit()
            if overdue:
                log.warning("[DISPATCH] missed_deadlines=%d", overdue)
            return None
        claim = secrets.token_hex(16)
        db.execute("UPDATE jobs SET status='running',updated_at=?,claim_token=?,note='正在核对停车记录' WHERE id=?",
            (now, claim, row["id"]))
        trip = db.execute("SELECT start_at FROM sessions WHERE id=?", (row["session_id"],)).fetchone()
        db.commit()
        result = dict(row)
        result.update(status="running", claim_token=claim, start_at=iso(trip["start_at"]), mall=MALL)
        log.info("[DISPATCH] claimed job_id=%s profile=%s", row["id"], row["profile"])
        return result


def transition(jid, claim, status, note, evidence="", now=None, kind="scheduled_redeem", exit_check=None):
    if status not in {"submitted", "succeeded", "skipped", "needs_attention"}:
        raise ValueError("不支持的任务状态")
    # Notes are controlled summaries, never raw UI text containing identity/payment data.
    if len(note) > 240 or re.search(r"(?:\d[ -]?){10,}|(?:token|password|身份证)\s*[:=]", note, re.I):
        raise ValueError("状态说明含敏感数据或过长")
    if status == "succeeded" and not evidence:
        raise ValueError("成功结果必须附本地验证证据")
    if evidence and not Path(evidence).is_file():
        raise ValueError("证据文件不存在")
    now = time.time() if now is None else now
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if row is None or not hmac.compare_digest(row["claim_token"] or "", claim):
            raise ValueError("任务领取凭据不匹配")
        if row["status"] not in {"running", "submitted"}:
            raise ValueError("任务已结束，不可重复提交")
        if status == "submitted" and (row["status"] != "running" or now > row["due_at"] + 10 * 60):
            raise ValueError("该任务已经提交或已超过执行时间，不允许重复或延迟提交")
        if status == "succeeded" and row["status"] != "submitted" and kind != "verify_exit":
            raise ValueError("未登记提交动作，不能标记为兑换成功")
        import cloud_client
        if cloud_client.enabled():
            remote = cloud_client.finish(jid, claim, status, note, evidence, exit_check)
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('cloud_revision',?)", (str(remote['revision']),))
        db.execute("UPDATE jobs SET status=?,note=?,evidence=?,updated_at=? WHERE id=?", (status, note, evidence, now, jid))
        db.commit()
    log.info("[JOB] id=%s status=%s", jid, status)


def cancel_session(sid):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT id FROM jobs WHERE session_id=? AND status IN ('running','submitted')", (sid,)).fetchone():
            raise ValueError("当前一项已开始执行，请在聊天中联系我停止；不能撤销已提交的兑换")
        if db.execute("UPDATE sessions SET cancelled=1 WHERE id=?", (sid,)).rowcount != 1:
            raise ValueError("停车任务不存在")
        db.execute("UPDATE jobs SET status='cancelled',note='已离场或已取消',updated_at=? WHERE session_id=? AND status='pending'", (time.time(), sid))
        result = public_session(db, sid)
        db.commit()
        return result


def latest_session():
    with database() as db:
        row = db.execute("SELECT id FROM sessions ORDER BY created_at DESC LIMIT 1").fetchone()
        return public_session(db, row["id"]) if row else None


class Handler(BaseHTTPRequestHandler):
    server_version = "ParkingBridge/1"
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def handle_one_request(self):
        self.request_started = time.monotonic()
        super().handle_one_request()

    def log_message(self, fmt, *args):
        # Never log URL queries, Authorization headers or request bodies.
        pass

    def reply(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        origin = self.headers.get("Origin", "")
        if origin in {"https://wood-source.github.io", "http://127.0.0.1:18765", "http://localhost:18765", "http://127.0.0.1:18766"}:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Idempotency-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        path = self.path.split("?", 1)[0]
        route = path if path in {"/health", "/api/status", "/api/sessions", "/api/cancel", "/api/log"} else "/unknown"
        log.info("[API] method=%s path=%s code=%d duration_ms=%d", self.command, route, code,
            (time.monotonic() - getattr(self, "request_started", time.monotonic())) * 1000)

    def authorized(self):
        return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + config()["access_key"])

    def do_OPTIONS(self):
        self.reply(200, {})

    def do_GET(self):
        started = time.monotonic()
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self.reply(200, {"ok": True})
            return
        if not self.authorized():
            self.reply(401, {"error": "请使用你的专属停车页面连接自动兑换"})
            return
        if path == "/api/status":
            with database() as db:
                worker = db.execute("SELECT value FROM metadata WHERE key='heartbeat'").fetchone()
            last = float(worker[0]) if worker else 0
            self.reply(200, {"session": latest_session(), "workerReady": time.time() - last < 300, "mall": MALL})
            log.info("[API] method=GET path=/api/status code=200 duration_ms=%d", (time.monotonic()-started)*1000)
        else:
            self.reply(404, {"error": "页面不存在"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if not self.authorized():
            self.reply(401, {"error": "请使用你的专属停车页面连接自动兑换"})
            return
        import cloud_client
        if cloud_client.enabled():
            self.reply(410, {"error":"停车页已迁移到云端，请重新打开原停车网址；本机旧接口已停用"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2048:
                raise ValueError("请求内容无效")
            data = json.loads(self.rfile.read(size))
            if path == "/api/log":
                category = data.get("category", "browser_error")
                if category not in {"connect", "submit", "status", "cancel", "browser_error"}:
                    category = "browser_error"
                log.error("[CLIENT] category=%s error_reported=true", category)
                self.reply(200, {"ok": True})
                return
            if path == "/api/sessions":
                with database() as db:
                    worker = db.execute("SELECT value FROM metadata WHERE key='heartbeat'").fetchone()
                if not worker or time.time() - float(worker[0]) > 300:
                    self.reply(503, {"error": "自动兑换执行器暂未连接，未创建任务，请稍后再试"})
                    return
                result = create_session(data.get("startAt"), self.headers.get("Idempotency-Key", ""))
            elif path == "/api/cancel":
                result = cancel_session(data.get("sessionId"))
            else:
                self.reply(404, {"error": "操作不存在"})
                return
            self.reply(200, {"session": result})
            log.info("[API] method=POST path=%s code=200", path)
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            log.warning("[API] method=POST path=%s code=400 category=invalid_request", path)
            self.reply(400, {"error": str(e)})
        except Exception:
            log.exception("[API] method=POST path=%s code=500", path)
            self.reply(500, {"error": "任务保存失败，请稍后查看状态再重试"})


def heartbeat():
    with database() as db:
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('heartbeat',?)", (str(time.time()),))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init")
    sub.add_parser("serve").add_argument("--port", type=int, default=18765)
    sub.add_parser("status")
    sub.add_parser("claim")
    sub.add_parser("heartbeat")
    finish = sub.add_parser("finish")
    finish.add_argument("job_id")
    finish.add_argument("status", choices=["submitted", "succeeded", "skipped", "needs_attention"])
    finish.add_argument("--claim-file", type=Path, required=True)
    finish.add_argument("--note", required=True)
    finish.add_argument("--evidence", default="")
    finish.add_argument("--exit-check-file", type=Path)
    args = parser.parse_args()
    configure_logging()
    if args.action == "init":
        p = STATE / "config.json"
        if not p.exists():
            p.write_text(json.dumps({"access_key": secrets.token_urlsafe(32), "mall": MALL}, ensure_ascii=False, indent=2))
            p.chmod(0o600)
        with database():
            pass
        print("Initialized private parking state; no parking session created.")
    elif args.action == "serve":
        config()
        log.info("[SERVER] listening=127.0.0.1 port=%d", args.port)
        ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
    elif args.action == "status":
        print(json.dumps({"session": latest_session()}, ensure_ascii=False))
    elif args.action == "heartbeat":
        heartbeat()
        print(json.dumps({"ready": True}))
    elif args.action == "claim":
        heartbeat()
        job = claim_due()
        if job:
            p = STATE / "claims" / (job["id"] + ".json")
            p.parent.mkdir(exist_ok=True, mode=0o700)
            p.write_text(json.dumps(job, ensure_ascii=False, indent=2)); p.chmod(0o600)
            # A local file carries the lease; never put its token in logs or prompts.
            job.pop("claim_token")
            job["claim_file"] = str(p)
        print(json.dumps({"job": job}, ensure_ascii=False))
    elif args.action == "finish":
        data = json.loads(args.claim_file.read_text())
        if data["id"] != args.job_id:
            raise ValueError("领取文件不属于该任务")
        check = json.loads(args.exit_check_file.read_text()) if args.exit_check_file else None
        transition(args.job_id, data["claim_token"], args.status, args.note, args.evidence, kind=data.get('kind','scheduled_redeem'), exit_check=check)
        print(json.dumps({"ok": True, "status": args.status}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("[RUNTIME] operation failed")
        raise
