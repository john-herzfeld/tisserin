"""Optional: signals and answers read from Kafka, requests sent to it. Only used when KAFKA_BOOTSTRAP is set."""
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
    from confluent_kafka import Producer
    errors = []
    producer = Producer({**SERVERS, "message.timeout.ms": 10_000})
    producer.produce(topic, json.dumps(content, ensure_ascii=False).encode(), on_delivery=lambda error, _: errors.append(error))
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
        topics = [*answers, *(SIGNAL + name for name in SIGNALS)]
        create_topics(sorted({*topics, *(target.topic for target in (*AGENTS.values(), *ACTIONS.values()) if target.topic)}))
        consumer = Consumer({**SERVERS, "group.id": "tisserin", "auto.offset.reset": "earliest", "enable.auto.commit": False,
                             "topic.metadata.refresh.interval.ms": 10_000})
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
                try:
                    content = json.loads(message.value())
                    if message.topic() in answers:
                        self.on_finished(translate(content, answers[message.topic()]))
                    else:  # the place of a message is its id, unless the application gives one
                        self.on_signal(message.topic().removeprefix(SIGNAL), content, f"{message.partition()}-{message.offset()}")
                except (ValueError, KeyError, TypeError, AttributeError) as error:
                    log.error("unreadable message skipped (%s, offset %s): %s", message.topic(), message.offset(), error)
                consumer.commit(message, asynchronous=False)
        finally:
            consumer.close()
