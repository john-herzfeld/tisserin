"""What the engines and the workers have in common: threads that work when the bell rings, and saying they are alive."""
import logging
import socket
import threading
import time
import uuid
from typing import Callable

from . import db, queues

log = logging.getLogger("tisserin")
BEAT = 10  # seconds


class Service:
    role = ""

    def __init__(self, channel: str) -> None:
        self.id, self.host = str(uuid.uuid4()), socket.gethostname()
        self.bell, self.stopping = db.Bell(channel), threading.Event()
        self.since: float | None = None  # when it could first say it is alive, without a failure since
        self.threads: list[threading.Thread] = []
        self.repeat(self.beat, BEAT)

    def repeat(self, work: Callable[[], object], seconds: float = 5, rings: bool = False) -> None:
        """Does it again at once while it gives True, then after some time, or when the bell rings."""
        def loop() -> None:
            while not self.stopping.is_set():
                heard = self.bell.count
                try:
                    if work() is True:
                        continue
                except Exception:
                    log.exception("%s: %s", self.role, work.__name__)
                    self.stopping.wait(1)
                if rings:
                    self.bell.wait(heard, seconds)
                else:
                    self.stopping.wait(seconds)
        self.threads.append(threading.Thread(target=loop, name=work.__name__, daemon=True))

    def beat(self) -> None:
        try:
            queues.beat(self.id, self.role, self.host)
        except Exception:
            self.since = None
            raise
        self.since = self.since or time.monotonic()

    def steady(self) -> bool:
        return self.since is not None and time.monotonic() - self.since > 45

    def start(self) -> None:
        self.bell.start()
        for thread in self.threads:
            thread.start()
        log.info("%s started", self.role)

    def stop(self, seconds: float = 20) -> None:
        """Ends what it began, for a while."""
        self.stopping.set()
        self.bell.stop()
        end = time.monotonic() + seconds
        for thread in self.threads:
            thread.join(max(0, end - time.monotonic()))
        self.leave()

    def leave(self) -> None:
        queues.leave(self.id)
