"""Optional: signals and answers read from Kafka, requests sent to it. Only used when KAFKA_BOOTSTRAP is set.
A signal may name a topic of its own: it belongs to its application, so it is neither created nor read from its beginning."""
import json
import logging
import threading
import time

from .config import ACTIONS, AGENTS, ANSWERS, KAFKA, KAFKA_PREFIX, KAFKA_SIGNALS, SIGNALS
from .graph import fill, variables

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
    except ValueError:
        return (raw or b"").decode("utf-8", "replace")


def start_at_the_end(topics: set[str]):
    """The first time a topic of an application is read, what it already holds starts nothing. Its place is saved at once: what
    comes while Tisserin is stopped is read afterwards."""
    def assigned(consumer, partitions) -> None:
        new = [p for p in consumer.committed([p for p in partitions if p.topic in topics], timeout=10) if p.offset < 0]
        for partition in new:
            partition.offset = consumer.get_watermark_offsets(partition, timeout=10)[1]
        if new:
            consumer.commit(offsets=new, asynchronous=False)
        ends = {(p.topic, p.partition): p.offset for p in new}
        for partition in partitions:
            partition.offset = ends.get((partition.topic, partition.partition), partition.offset)
        consumer.assign(partitions)
    return assigned


class Listener(threading.Thread):
    def __init__(self, on_signal, on_finished) -> None:
        super().__init__(name="kafka", daemon=True)
        self.on_signal, self.on_finished = on_signal, on_finished
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                self.listen()
            except Exception:
                log.exception("Kafka listener interrupted, trying again in 5 s")
                self.stopping.wait(5)

    def listen(self) -> None:
        from confluent_kafka import Consumer
        answers = {FINISHED: {}, **ANSWERS}
        signals: dict[str, list[str]] = {}
        for name, signal in SIGNALS.items():
            signals.setdefault(signal.topic or SIGNAL + name, []).append(name)
        theirs = {signal.topic for signal in SIGNALS.values() if signal.topic} - set(answers)
        topics = sorted({*answers, *signals})
        create_topics(sorted({*topics, *(target.topic for target in (*AGENTS.values(), *ACTIONS.values()) if target.topic)} - theirs))
        consumer = Consumer({**SERVERS, "group.id": "tisserin", "auto.offset.reset": "earliest", "enable.auto.commit": False,
                             "topic.metadata.refresh.interval.ms": 10_000})
        consumer.subscribe(topics, on_assign=start_at_the_end(theirs))
        try:
            while not self.stopping.is_set():
                message = consumer.poll(1)
                if message is None:
                    continue
                if message.error():
                    log.warning("Kafka: %s", message.error())
                    continue
                # Another error leaves listen() without committing: the message will be read again.
                topic, place = message.topic(), f"{message.partition()}-{message.offset()}"
                try:
                    if topic in answers:
                        self.on_finished(translate(json.loads(message.value()), answers[topic]))
                    for name in signals.get(topic, []):  # the place of a message is its id, unless the application gives one
                        if topic in theirs:
                            self.on_signal(name, content_of(message.value()), f"{topic}:{place}")
                        else:
                            self.on_signal(name, json.loads(message.value()), place)
                except (ValueError, KeyError, TypeError, AttributeError) as error:
                    log.error("unreadable message skipped (%s, offset %s): %s", topic, message.offset(), error)
                consumer.commit(message, asynchronous=False)
        finally:
            consumer.close()
