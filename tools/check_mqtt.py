"""Verify local accounts, ACL denial and command validation on an idle gateway."""
import argparse
import json
from pathlib import Path
import threading
import time
from urllib.request import urlopen

import paho.mqtt.client as mqtt


def state(host):
    with urlopen(f"http://{host}:8080/api/state", timeout=3) as response:
        return json.load(response)


def check(host):
    users = json.loads(Path(".local/accounts.json").read_text())
    baseline = state(host)
    results = {}
    for name in ("anonymous", "restricted", "operator"):
        connected, acknowledged = threading.Event(), threading.Event()
        codes = []
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        if name in users:
            client.username_pw_set(name, users[name])

        def on_connect(client, userdata, flags, reason, properties):
            codes.append(reason.value)
            connected.set()

        def on_publish(client, userdata, mid, reason, properties):
            codes.append(reason.value)
            acknowledged.set()

        client.on_connect = on_connect
        client.on_publish = on_publish
        client.connect(host)
        client.loop_start()
        try:
            if not connected.wait(5):
                raise RuntimeError("Broker timeout")
            if name != "anonymous":
                client.publish("mct431/operator/command", b'{"action":"invalid"}', qos=1)
                if not acknowledged.wait(5):
                    raise RuntimeError("Missing MQTT acknowledgement")
            results[name] = codes
        finally:
            client.disconnect()
            client.loop_stop()
    time.sleep(.4)
    after = state(host)
    results["gateway_rejections"] = [event for event in after["recent_events"]
                                    if event["event_seq"] > baseline["event_seq"]
                                    and event["kind"] == "mqtt_rejected"]
    results["commands_unchanged"] = after["commands"] == baseline["commands"]
    print(json.dumps(results, indent=2))
    if not (results["anonymous"][0] in (134, 135) and results["restricted"] == [0, 135]
            and results["operator"] == [0, 0] and len(results["gateway_rejections"]) == 1
            and results["commands_unchanged"]):
        raise RuntimeError("MQTT validation failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    check(parser.parse_args().host)
