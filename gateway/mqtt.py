"""Authenticated operator and ATR topics on the local broker."""
import asyncio
import json
from pathlib import Path

import paho.mqtt.client as mqtt

from .controller import CommandRejected
from .protocol import ProtocolError, decode
from .web import submit_command

COMMAND = "mct431/operator/command"
STATUS = "mct431/operator/status"
ACK = "mct431/operator/ack"
REQUEST = "mct431/benchmark/request"
RESPONSE = "mct431/benchmark/response"
UPLINK = "mct431/relay/up"
DOWNLINK = "mct431/relay/down"


class Broker:
    def __init__(self, controller, host):
        self.controller = controller
        self.loop = asyncio.get_running_loop()
        self.receive_test = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mct431-gateway")
        password = json.loads(Path(".local/accounts.json").read_text())["gateway"]
        self.client.username_pw_set("gateway", password)
        controller.inspector.publish_relay = lambda data: self.client.publish(DOWNLINK, data, qos=0)
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        self.client.connect_async(host, 1883)
        self.client.loop_start()
        self.queue = asyncio.Queue(maxsize=128)
        controller.subscribers.add(self.queue)
        self.task = asyncio.create_task(self.publish())

    def on_connect(self, client, userdata, flags, reason, properties):
        if not reason.is_failure:
            client.subscribe([(COMMAND, 1), (RESPONSE, 1), (UPLINK, 0)])

    def on_message(self, client, userdata, message):
        if message.topic == UPLINK:
            if not message.retain and len(message.payload) <= 2048:
                self.loop.call_soon_threadsafe(self.controller.inspector.relay_frame, message.payload)
        elif message.topic == RESPONSE:
            if self.receive_test and not message.retain:
                self.loop.call_soon_threadsafe(self.receive_test, message.payload)
        elif message.topic == COMMAND:
            self.loop.call_soon_threadsafe(self.command, message.payload, message.retain)

    def command(self, payload, retained):
        try:
            if retained or len(payload) > 2048:
                raise ProtocolError("retained or oversized")
            body = decode(payload)
            if not isinstance(body, dict):
                raise ProtocolError("object required")
            status = submit_command(self.controller, body)
        except (ProtocolError, CommandRejected, RecursionError) as exc:
            code = getattr(exc, "code", "BAD_REQUEST")
            self.controller.event("mqtt_rejected", error=code)
            status = {"stage": "rejected", "error": code}
        self.client.publish(ACK, json.dumps(status), qos=1)

    async def publish(self):
        while (event := await self.queue.get()) is not None:
            if not self.client.is_connected():
                continue
            if event.get("kind") == "operator_stage":
                self.client.publish(ACK, json.dumps(event), qos=1)
            elif event.get("type") == "snapshot":
                self.client.publish(STATUS, json.dumps(event))

    def close(self):
        self.controller.subscribers.discard(self.queue)
        self.task.cancel()
        self.client.disconnect()
        self.client.loop_stop()
