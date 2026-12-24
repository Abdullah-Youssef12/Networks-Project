"""Exercise authenticated MQTT in the browser against an idle hardware gateway."""
import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def verify(host, folder):
    folder.mkdir(parents=True, exist_ok=False)
    password = json.loads(Path(".local/accounts.json").read_text())["operator"]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://{host}:8080/")
        expect(page.locator("#start")).to_be_enabled(timeout=15000)
        route = page.locator("[data-panel=route]")  # the twin keeps this in a side panel
        if route.count():
            route.click()
        page.select_option("#transport", "MQTT")
        page.fill("#credential", password)
        page.click("#login button")
        expect(page.locator("#broker-state")).to_have_text("MQTT connected", timeout=10000)
        page.evaluate("""() => {
          window.observed = [];
          const handle = mqttClient.onMessageArrived;
          mqttClient.onMessageArrived = message => {
            if (message.destinationName === "mct431/operator/ack") {
              observed.push(JSON.parse(message.payloadString));
            }
            handle(message);
          };
        }""")
        if route.count():
            route.click()
        for action, expected in (("start", "Running"), ("pause", "Paused"),
                                 ("resume", "Running"), ("stop", "Idle"), ("start", "Running")):
            page.click("#" + action)
            expect(page.locator("#state")).to_have_text(expected, timeout=15000)
            print(action, expected, flush=True)
        expect(page.locator("#outcome")).to_have_text("COMPLETED", timeout=25000)
        expect(page.locator("#accepted")).to_have_text("7")
        expect(page.locator("#rejected")).to_have_text("3")
        page.screenshot(path=folder/"mqtt-production.png", full_page=True)
        messages = page.evaluate("observed")
        (folder/"mqtt-acks.json").write_text(json.dumps(messages, indent=2))
        groups = {}
        for message in messages:
            if message.get("kind") == "operator_stage":
                groups.setdefault(message["cmd_id"], []).append(message["stage"])
        assert len(groups) == 5 and all(
            stages == ["delivered", "accepted", "completed"] for stages in groups.values()
        ), groups
        print("Five commands, three MQTT stages each, completed 7/3", flush=True)
        page.click("#benchmark")
        page.select_option("[name=protocol]", "mqtt0")
        page.select_option("[name=size]", "64")
        page.select_option("[name=rate]", "10")
        page.select_option("[name=kind]", "fault")
        page.click("[value=single]")
        expect(page.locator("#run-state")).to_have_text("Running")
        expect(page.locator("#production")).to_be_disabled()
        expect(page.locator("#run-state")).to_have_text("Completed", timeout=95000)
        page.screenshot(path=folder/"mqtt-recovery.png", full_page=True)
        result = page.evaluate("snapshot.benchmark")
        (folder/"recheck-170.json").write_text(json.dumps(result, indent=2))
        print(result["suite"], result["metrics"], flush=True)
        page.click("#production")
        expect(page.locator("#start")).to_be_enabled(timeout=12000)
        assert not errors, errors
        assert result["metrics"]["recovery_s"] is not None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    verify(args.host, args.run_dir)
