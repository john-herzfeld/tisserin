"""Optional: writing to Kafka, and looking at its topics. Only used when KAFKA_BOOTSTRAP is set. What arrives: see listeners.py."""
import json
import logging
import time

from . import config
from .i18n import t

log = logging.getLogger("tisserin.kafka")


def servers() -> dict[str, str]:
    return {"bootstrap.servers": config.KAFKA}


def finished() -> str:
    return f"{config.KAFKA_PREFIX}finished"


def create_topics(topics: list[str]) -> None:
    from confluent_kafka import KafkaError, KafkaException
    from confluent_kafka.admin import AdminClient, NewTopic
    admin = AdminClient(servers())  # kept in a variable: once destroyed, it cancels the request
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
    producer = Producer({**servers(), "message.timeout.ms": 10_000})
    try:
        producer.produce(topic, json.dumps(content, ensure_ascii=False).encode(), on_delivery=lambda error, _: errors.append(error))
    except KafkaException as error:  # refused at once, too long for example: sending it again would change nothing
        raise ValueError(error.args[0].str()) from error
    producer.flush(12)
    if errors != [None]:
        raise RuntimeError(f"message not delivered to Kafka: {errors}")


def content_of(raw: bytes | None) -> object:
    """JSON, or else the text as it is."""
    try:
        return json.loads(raw or b"")
    except (ValueError, RecursionError):
        return (raw or b"").decode("utf-8", "replace")


def reader(group: str, **settings):
    from confluent_kafka import Consumer
    return Consumer({**servers(), "group.id": group, "auto.offset.reset": "earliest", "enable.auto.commit": False, **settings})


def topics() -> list[str]:
    """Those that exist, without Kafka's own."""
    from confluent_kafka import KafkaException
    from confluent_kafka.admin import AdminClient
    admin = AdminClient(servers())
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
