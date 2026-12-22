"""Worker process: `python -m app.jobs.worker`. Also embeddable as a thread for tests/dev."""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid

from app.core.config import get_settings
from app.db.base import init_db
from app.jobs.queue import get_queue
from app.pipeline import runner

log = logging.getLogger("worker")


class Worker:
    def __init__(self):
        self.id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:4]}"
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def run_once(self) -> bool:
        q = get_queue()
        jid = q.claim(self.id)
        if not jid:
            return False
        hb_stop = threading.Event()

        def hb():
            while not hb_stop.wait(get_settings().lease_s / 3):
                try:
                    q.heartbeat(jid, self.id)
                except Exception:  # noqa: BLE001  a busy database must not end the heartbeat for good: the lease would run out and the job could start twice
                    log.warning("heartbeat for job %s delayed", jid)

        t = threading.Thread(target=hb, daemon=True)
        t.start()
        try:
            status = runner.run_job(jid)
            q.finish(jid, status)
        except Exception as e:  # noqa: BLE001
            log.exception("job crashed")
            q.finish(jid, "retry", str(e)[:200])
        finally:
            hb_stop.set()
        return True

    def loop(self):
        while not self.stop.is_set():
            try:
                if not self.run_once():
                    self.stop.wait(get_settings().worker_poll_s)
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
                self.stop.wait(2)

    def start(self) -> "Worker":
        get_queue().recover_orphans()  # jobs a closed/restarted backend left "running" come back at once
        self.thread = threading.Thread(target=self.loop, daemon=True, name="worker")
        self.thread.start()
        return self

    def shutdown(self, wait: float = 30):
        self.stop.set()
        if self.thread:
            self.thread.join(wait)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='{"t":"%(asctime)s","lvl":"%(levelname)s","log":"%(name)s","msg":"%(message)s"}')
    init_db()
    w = Worker()
    signal.signal(signal.SIGINT, lambda *_: w.stop.set())
    try:
        signal.signal(signal.SIGTERM, lambda *_: w.stop.set())
    except Exception:  # noqa: BLE001
        pass
    get_queue().recover_orphans()
    log.info("worker %s started", w.id)
    w.loop()
    log.info("worker stopped")
    time.sleep(0.1)


if __name__ == "__main__":
    main()
