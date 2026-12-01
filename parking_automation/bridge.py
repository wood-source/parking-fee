"""Login-started cloud queue sync; outbound HTTPS survives sleep and network changes."""
import logging
import signal
import subprocess
import threading
import time

import cloud_client
from runtime import config, configure_logging

log = logging.getLogger(__name__)
STOP = threading.Event()


def main():
    configure_logging()
    config()
    if not cloud_client.enabled():
        raise RuntimeError('Cloud receiver is not configured')
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    awake = None
    last_open = 0
    try:
        while not STOP.is_set():
            try:
                result = cloud_client.sync()
                active = result['active']
                if active and (awake is None or awake.poll() is not None):
                    awake = subprocess.Popen(['/usr/bin/caffeinate','-i'])
                    log.info('[POWER] active_parking=true idle_sleep_prevented=true')
                elif not active and awake is not None and awake.poll() is None:
                    awake.terminate()
                    log.info('[POWER] active_parking=false idle_sleep_prevention_released=true')
                if active and time.monotonic()-last_open>60:
                    running = subprocess.run(['/usr/bin/pgrep','-x','Codex'],capture_output=True,timeout=5)
                    if running.returncode == 1:
                        subprocess.run(['/usr/bin/open','-a','Codex'],check=True,timeout=20)
                        log.info('[RECOVER] active_parking=true codex_launch_requested=true')
                    elif running.returncode != 0:
                        raise RuntimeError('Unable to inspect Codex process')
                    last_open = time.monotonic()
            except Exception:
                log.exception('[SYNC] failed; preserving cloud task and retrying')
            STOP.wait(30)
    finally:
        if awake is not None and awake.poll() is None:
            awake.terminate()
            awake.wait(timeout=5)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        log.exception('[BRIDGE] stopped')
        raise
