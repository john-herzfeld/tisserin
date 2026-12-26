"""What arrives by Kafka, put in the inbox of the engines. Several can listen: each message is dealt with once."""
import json
import logging
import threading
import time

from psycopg import DataError

from . import config, db, triggers
from .kafka import finished, content_of, create_topics, reader
from .texts import fill, variables

log = logging.getLogger("tisserin.kafka")


def translate(content: dict, fields: dict[str, str]) -> dict:
    """The answer of a tool that has its own words: {id: "{{origin}}"}. A field is empty when what it needs is."""
    known = {name: text for name, text in variables([{"id": "", **content}]).items() if text} | {
        name: str(content[name]) for name in ("id", "text") if content.get(name)}

    def value(template: str) -> str:
        try:
            return fill(template, known)
        except ValueError:
            return ""
    return {**content, **{name: value(template) for name, template in fields.items()}}


def followed_now() -> tuple:
    """What the listener depends on: when it changes, it starts again."""
    return config.KAFKA, finished(), config.KAFKA_SIGNALS, tuple(config.SIGNALS), str(config.ANSWERS), tuple(sorted(t.topic for t in (*config.AGENTS.values(), *config.ACTIONS.values()) if t.topic))


class Loop(threading.Thread):
    """Listens until it is stopped, whatever happens to Kafka or to the database."""

    def __init__(self) -> None:
        super().__init__(name=type(self).__name__, daemon=True)
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            if not config.KAFKA:  # it may be set later
                self.stopping.wait(2)
                continue
            try:
                self.listen()
            except Exception:
                log.exception("%s interrupted, trying again in 5 s", self.name)
                self.stopping.wait(5)

    def listen(self) -> None:
        raise NotImplementedError


class Listener(Loop):
    """The topics of Tisserin and of the tools: signals and answers."""

    def listen(self) -> None:
        followed = followed_now()
        answers = {finished(): {}, **config.ANSWERS}
        signals = config.KAFKA_SIGNALS
        topics = [*answers, *(config.KAFKA_SIGNALS + name for name in config.SIGNALS)]
        create_topics(sorted({*topics, *(target.topic for target in (*config.AGENTS.values(), *config.ACTIONS.values()) if target.topic)}))
        consumer = reader("tisserin")
        consumer.subscribe(topics)
        try:
            while not self.stopping.is_set() and followed == followed_now():
                message = consumer.poll(1)
                if message is None:
                    continue
                if message.error():
                    log.warning("Kafka: %s", message.error())
                    continue
                # Another error leaves listen() without committing: the message will be read again.
                topic = message.topic()
                try:
                    content = json.loads(message.value())
                    if topic in answers:
                        triggers.finished(translate(content, answers[topic]))
                    else:  # the place of a message is its id, unless the application gives one
                        triggers.message(topic.removeprefix(signals), content, f"{message.partition()}-{message.offset()}")
                except (ValueError, KeyError, TypeError, AttributeError) as error:
                    log.error("unreadable message skipped (%s, offset %s): %s", topic, message.offset(), error)
                consumer.commit(message, asynchronous=False)
        finally:
            consumer.close()


class Reader(Loop):
    """The topics chosen in the Kafka nodes of the enabled workflows. They belong to their applications: never created here."""

    def listen(self) -> None:
        self.wanted, self.reading, self.look_at = set(), set(), 0.0
        servers = config.KAFKA
        consumer = reader("tisserin-nodes")
        try:
            follow_at = 0.0
            while not self.stopping.is_set() and servers == config.KAFKA:
                if time.monotonic() >= follow_at:
                    self.follow(consumer)
                    follow_at = time.monotonic() + 1
                if not self.reading:
                    self.stopping.wait(1)
                    continue
                message = consumer.poll(1)
                if message is None:
                    continue
                if message.error():
                    log.warning("Kafka: %s", message.error())
                    continue
                place = message.topic(), message.partition(), message.offset()
                try:
                    triggers.topic(*place, content_of(message.value()))
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError, DataError) as error:
                    log.error("message skipped (%s, partition %s, offset %s): %s", *place, error)
                    db.query("UPDATE places SET next = %s WHERE topic = %s AND partition = %s", place[2] + 1, *place[:2])
        finally:
            consumer.close()

    def follow(self, consumer) -> None:
        """Reads what the enabled workflows want: a topic from its end, then from the place reached."""
        from confluent_kafka import TopicPartition
        wanted = {row["value"] for row in db.query("SELECT DISTINCT value FROM triggers WHERE type = 'kafka'")}
        if wanted == self.wanted and time.monotonic() < self.look_at:
            return
        db.query("DELETE FROM places WHERE topic <> ALL(%s)", list(wanted))
        places = {(row["topic"], row["partition"]): row["next"] for row in db.query("SELECT * FROM places")}
        followed, reading = {topic for topic, _ in places}, set()
        exist = consumer.list_topics(timeout=10).topics if wanted else {}
        for topic in sorted(wanted):
            if topic not in exist:
                log.warning("Kafka: no topic %s", topic)
                continue
            for partition in exist[topic].partitions:
                reading.add((topic, partition))
                if (topic, partition) not in places:  # a partition added later is read whole
                    places[topic, partition] = 0 if topic in followed else consumer.get_watermark_offsets(TopicPartition(topic, partition), timeout=10)[1]
        with db.pool.connection() as conn:
            for topic, partition in reading:
                conn.execute("INSERT INTO places (topic, partition, next) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (topic, partition, places[topic, partition]))
        if reading != self.reading:
            consumer.assign([TopicPartition(*place, places[place]) for place in sorted(reading)])
        self.wanted, self.reading, self.look_at = wanted, reading, time.monotonic() + 30
