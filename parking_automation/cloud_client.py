"""Private durable queue client; service credentials stay on the Mac."""
import json
import logging
import time
import urllib.error
import urllib.request
import uuid

log = logging.getLogger(__name__)


def enabled():
    from runtime import STATE, config
    return (STATE / 'config.json').is_file() and bool(config().get('cloud_url'))


def request(action, data=None):
    from runtime import config
    cfg = config()
    req = urllib.request.Request(cfg['cloud_url'].rstrip('/') + '/worker/' + action,
        data=json.dumps(data or {}).encode(), headers={'Content-Type':'application/json',
            'OAI-Sites-Authorization':'Bearer '+cfg['cloud_service_token'],
            'Authorization':'Bearer '+cfg['worker_key']}, method='POST')
    for attempt in range(3):
        began = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=25) as response:
                result = json.load(response)
            log.info('[CLOUD] operation=%s code=200 duration_ms=%d', action, (time.monotonic()-began)*1000)
            return result
        except urllib.error.HTTPError as error:
            if error.code in {500,502,503,504} and attempt<2:
                log.warning('[CLOUD] operation=%s retry=%d code=%d',action,attempt+1,error.code,exc_info=True)
                continue
            log.exception('[CLOUD] operation=%s code=%d', action, error.code)
            raise RuntimeError('云端状态更新失败；请核对进度后再执行，禁止直接兑换') from None
        except (urllib.error.URLError,TimeoutError):
            if attempt<2:
                log.warning('[CLOUD] operation=%s retry=%d transport_failed=true',action,attempt+1,exc_info=True)
                continue
            log.exception('[CLOUD] operation=%s transport_failed=true', action)
            raise
        except Exception:
            log.exception('[CLOUD] operation=%s invalid_response=true', action)
            raise


def mirror(session, job=None, revision=0):
    from runtime import database
    from datetime import datetime
    if not session:
        return
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute("SELECT value FROM metadata WHERE key='cloud_revision'").fetchone()
        if old and int(old[0]) > revision:
            # A newer sync can beat the claim response. Keep its state, but retain
            # the valid lease if that job is still running in the newer snapshot.
            if job:
                db.execute("UPDATE jobs SET claim_token=? WHERE id=? AND status='running'", (job['claim_token'],job['id']))
            db.commit()
            log.info('[DB] operation=mirror stale_snapshot_ignored=true revision=%d',revision)
            return
        stamp = datetime.fromisoformat(session['startAt'].replace('Z', '+00:00')).timestamp()
        db.execute('INSERT OR IGNORE INTO sessions VALUES (?,?,?,?,?)',
            (session['id'], 'cloud-'+session['id'], stamp, time.time(), int(session['cancelled'])))
        db.execute('UPDATE sessions SET cancelled=? WHERE id=?', (int(session['cancelled']), session['id']))
        for j in session['jobs']:
            due = datetime.fromisoformat(j['dueAt'].replace('Z', '+00:00')).timestamp()
            serial = {'A':'emulator-5554','B':'emulator-5560','C':'emulator-5562'}[j.get('deviceProfile',j['profile'])]
            db.execute('INSERT INTO jobs(id,session_id,profile,serial,due_at,status,updated_at,note) VALUES (?,?,?,?,?,?,?,?) '
                'ON CONFLICT(id) DO UPDATE SET status=excluded.status,note=excluded.note,due_at=excluded.due_at',
                (j['id'],session['id'],j['profile'],serial,due,j['status'],time.time(),j['note']))
        if job:
            db.execute('UPDATE jobs SET claim_token=?,updated_at=? WHERE id=?', (job['claim_token'],job['updated_at'],job['id']))
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('cloud_revision',?)",(str(revision),))
        db.commit()
    log.info('[DB] operation=mirror session_id=%s jobs=%d',session['id'],len(session['jobs']))


def sync():
    result = request('sync')
    for session in result['sessions']:
        mirror(session, revision=result['revision'])
    return result


def claim():
    result = request('claim', {'requestId':str(uuid.uuid4())})
    job = result.get('job')
    if job:
        mirror(result['session'], job, result['revision'])
    else:
        sync()
    return job


def finish(jid, token, status, note, evidence, exit_check=None):
    return request('finish', {'id':jid,'token':token,'status':status,'note':note,'verified':bool(evidence),'exitCheck':exit_check})
