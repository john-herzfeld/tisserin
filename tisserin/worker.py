"""Takes tasks, does them, gives their answers. Any number can work together, here or on other machines."""
import logging
import time

from . import config, queues
from .queues import Task
from .service import Service
from .tools import VAULT, Tools

log = logging.getLogger("tisserin")
LIGHT = 4  # places kept for short tasks: agents at work do not make a metric wait


class Worker(Service):
    role = "worker"

    def __init__(self) -> None:
        super().__init__(queues.TASKS)
        self.tools = Tools()
        for place in range(config.WORKERS):
            self.add_place(place)
        self.repeat(self.grow)
        for _ in range(LIGHT):
            self.repeat(self.light_work, rings=True)
        self.repeat(self.stop_cancelled, rings=True)

    def start(self) -> None:
        VAULT.begin()
        super().start()

    def add_place(self, place: int) -> None:
        """One thing at a time; at rest when the settings ask for fewer places."""
        def work() -> bool:
            return place < config.WORKERS and self.work()
        self.places = place + 1
        self.repeat(work, rings=True)

    def grow(self) -> None:
        """More places, when the settings ask for them."""
        while self.places < config.WORKERS:
            self.add_place(self.places)
            self.threads[-1].start()

    def work(self, light: bool = False) -> bool:
        task = queues.take(self.id, light)
        if task:
            self.do(task)
        return bool(task)

    def light_work(self) -> bool:
        return self.work(True)

    def do(self, task: Task) -> None:
        answer, wait = self.tools.do(task), 1
        while not self.tools.closed:
            try:
                return queues.give(self.id, task, answer)
            except Exception:  # an answer must not be lost because the database is away
                log.exception("answer of %s not saved, trying again", task.name)
                time.sleep(wait)
                wait = min(2 * wait, 30)

    def stop_cancelled(self) -> None:
        for task_id in queues.cancelled(self.id):
            self.tools.stop(task_id)

    def leave(self) -> None:
        self.tools.close()
        super().leave()
