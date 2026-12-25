"""Optional: signals and answers read from Kafka, requests sent to it, and the topics read by the Kafka nodes. Only used when
KAFKA_BOOTSTRAP is set."""
import json
import logging
import threading
import time

from psycopg import DataError

from . import db
from .config import ACTIONS, AGENTS, ANSWERS, KAFKA, KAFKA_PREFIX, KAFKA_SIGNALS, SIGNALS
from .graph import fill, variables
from .i18n import t

log = logging.getLogger("tisserin.kafka")
SERVERS = {"bootstrap.servers": KAFKA}
FINISHED = f"{KAFKA_PREFIX}finished"
SIGNAL = KAFKA_SIGNALS


def create_topics(topics: list[str]) -> None:
    from confluent_kafka import KafkaError, KafkaException
    from confluent_kafka.admin import AdminClient, NewTopic
    admin = AdminClient(SERVERS)  # kept in a variable: once destroyed, it cancels the request
    for future in admin.create_topics([NewTopic(name, num_partitions=1) for name in topics], request_timeout=10).values():
        try:
            future.result()
        except KafkaException as error:
            if error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise
    # A topic just created may be missing from the metadata: subscribing too early would ignore it for a while.
    end = time.monotonic() + 15
    while set(topics) - set(admin.list_topics(timeout=10).topics) and time.monotonic() < end:
        time.sleep(0.2)


def send(topic: str, content: dict) -> None:
    from confluent_kafka import KafkaException, Producer
    errors = []
    producer = Producer({**SERVERS, "message.timeout.ms": 10_000})
    try:
        producer.produce(topic, json.dumps(content, ensure_ascii=False).encode(), on_delivery=lambda error, _: errors.append(error))
    except KafkaException as error:  # refused at once, too long for example: sending it again would change nothing
        raise ValueError(error.args[0].str()) from error
    producer.flush(12)
    if errors != [None]:
        raise RuntimeError(f"message not delivered to Kafka: {errors}")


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


def content_of(raw: bytes | None) -> object:
    """JSON, or else the text as it is."""
    try:
        return json.loads(raw or b"")
    except (ValueError, RecursionError):
        return (raw or b"").decode("utf-8", "replace")


def reader(group: str, **settings):
    from confluent_kafka import Consumer
    return Consumer({**SERVERS, "group.id": group, "auto.offset.reset": "earliest", "enable.auto.commit": False, **settings})


def topics() -> list[str]:
    """Those that exist, without Kafka's own."""
    from confluent_kafka import KafkaException
    from confluent_kafka.admin import AdminClient
    admin = AdminClient(SERVERS)
    try:
        return sorted(name for name in admin.list_topics(timeout=10).topics if not name.startswith("__"))
    except KafkaException as error:
        raise ValueError(error.args[0].str()) from error


def last_message(topic: str) -> dict | None:
    """{"message": the latest one}; None when the topic holds none. Nothing is marked as read."""
    from confluent_kafka import KafkaError, KafkaException, TopicPartition
    consumer = reader("tisserin-look", **{"enable.partition.eof": True})
    try:
        found = consumer.list_topics(timeout=10).topics.get(topic)
        if not found:
            raise ValueError(t("This topic no longer exists."))
        ends = {}
        for partition in found.partitions:
            low, high = consumer.get_watermark_offsets(TopicPartition(topic, partition), timeout=10)
            if high > low:
                ends[partition] = low, high
        # The last places may hold no message (transactions, compaction): a few are read.
        consumer.assign([TopicPartition(topic, partition, max(low, high - 10)) for partition, (low, high) in ends.items()])
        last, end = None, time.monotonic() + 10
        while ends and time.monotonic() < end:
            message = consumer.poll(1)
            if message is None:
                continue
            if message.error():
                if message.error().code() != KafkaError._PARTITION_EOF:
                    raise KafkaException(message.error())
                ends.pop(message.partition(), None)
            elif message.partition() in ends:
                if last is None or message.timestamp()[1] >= last.timestamp()[1]:
                    last = message
                if message.offset() >= ends[message.partition()][1] - 1:
                    del ends[message.partition()]
        if ends and last is None:
            raise ValueError("timed out")
        return last and {"message": content_of(last.value())}
    except KafkaException as error:
        raise ValueError(error.args[0].str()) from error
    finally:
        consumer.close()


class Loop(threading.Thread):
    """Listens until it is stopped, whatever happens to Kafka or to the database."""

    def __init__(self) -> None:
        super().__init__(name=type(self).__name__, daemon=True)
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                self.listen()
            except Exception:
                log.exception("%s interrupted, trying again in 5 s", self.name)
                self.stopping.wait(5)

    def listen(self) -> None:
        raise NotImplementedError


class Listener(Loop):
    """The topics of Tisserin and of the tools: signals and answers."""

    def __init__(self, on_signal, on_finished) -> None:
        super().__init__()
        self.on_signal, self.on_finished = on_signal, on_finished

    def listen(self) -> None:
        answers = {FINISHED: {}, **ANSWERS}
        topics = [*answers, *(SIGNAL + name for name in SIGNALS)]
        create_topics(sorted({*topics, *(target.topic for target in (*AGENTS.values(), *ACTIONS.values()) if target.topic)}))
        consumer = reader("tisserin")
        consumer.subscribe(topics)
        try:
            while not self.stopping.is_set():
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
                        self.on_finished(translate(content, answers[topic]))
                    else:  # the place of a message is its id, unless the application gives one
                        self.on_signal(topic.removeprefix(SIGNAL), content, f"{message.partition()}-{message.offset()}")
                except (ValueError, KeyError, TypeError, AttributeError) as error:
                    log.error("unreadable message skipped (%s, offset %s): %s", topic, message.offset(), error)
                consumer.commit(message, asynchronous=False)
        finally:
            consumer.close()


class Reader(Loop):
    """The topics chosen in the Kafka nodes of the enabled workflows. They belong to their applications: never created here."""

    def __init__(self, on_topic) -> None:
        super().__init__()
        self.on_topic = on_topic

    def listen(self) -> None:
        self.wanted, self.reading, self.look_at = set(), set(), 0.0
        consumer = reader("tisserin-nodes")
        try:
            follow_at = 0.0
            while not self.stopping.is_set():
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
                    self.on_topic(*place, content_of(message.value()))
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
