import base64
import json
from unittest.mock import MagicMock

import pytest

from contentfirewall import event_bus


def test_in_memory_event_bus_records_events():
    bus = event_bus.InMemoryEventBus()
    msg_id = bus.publish("topic-a", {"hello": "world"}, key="k1", attributes={"eventType": "Test"})
    assert msg_id == "mem-1"
    assert len(bus.events) == 1
    assert bus.events[0]["topic"] == "topic-a"
    assert bus.events[0]["key"] == "k1"
    assert bus.events[0]["payload"] == {"hello": "world"}


def test_pubsub_event_bus_publishes_utf8_json_with_attributes():
    fake_future = MagicMock()
    fake_future.result.return_value = "pubsub-msg-42"
    fake_publisher = MagicMock()
    fake_publisher.topic_path.return_value = "projects/demo-proj/topics/contentfirewall-articles"
    fake_publisher.publish.return_value = fake_future

    bus = event_bus.PubSubEventBus(project_id="demo-proj", publisher=fake_publisher)
    msg_id = bus.publish(
        "contentfirewall-articles",
        {"id": "art1", "title": "Headline"},
        key="art1",
        attributes={"eventType": "ArticleIngested"},
    )
    assert msg_id == "pubsub-msg-42"
    fake_publisher.topic_path.assert_called_once_with("demo-proj", "contentfirewall-articles")
    call_kwargs = fake_publisher.publish.call_args.kwargs
    assert json.loads(call_kwargs["data"].decode("utf-8")) == {"id": "art1", "title": "Headline"}
    assert call_kwargs["eventKey"] == "art1"
    assert call_kwargs["eventType"] == "ArticleIngested"


def test_kafka_event_bus_produces_keyed_json():
    fake_producer = MagicMock()
    bus = event_bus.KafkaEventBus(bootstrap_servers="localhost:9092", producer=fake_producer)
    msg_id = bus.publish("contentfirewall-articles", {"id": "a1"}, key="a1", attributes={"eventType": "Test"})
    assert msg_id == "kafka:contentfirewall-articles:a1"
    fake_producer.produce.assert_called_once()
    fake_producer.flush.assert_called_once()


def test_decode_pubsub_push_envelope_valid_and_invalid():
    raw = json.dumps({"userId": "u1", "alert": {"id": "a1"}}).encode("utf-8")
    envelope = {
        "message": {
            "data": base64.b64encode(raw).decode("ascii"),
            "attributes": {"eventType": "AlertMatched"},
            "messageId": "m-99",
        },
        "subscription": "projects/demo/subscriptions/sub1",
    }
    payload, attrs = event_bus.decode_pubsub_push_envelope(envelope)
    assert payload == {"userId": "u1", "alert": {"id": "a1"}}
    assert attrs["eventType"] == "AlertMatched"
    assert attrs["messageId"] == "m-99"

    for bad in ({}, {"message": {}}, {"message": {"data": "not-base64!!!"}}):
        with pytest.raises(ValueError):
            event_bus.decode_pubsub_push_envelope(bad)
