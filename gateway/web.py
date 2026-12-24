"""Offline operator UI and same-origin HTTP/WebSocket interface."""

import asyncio
import hmac
import json
from pathlib import Path

from aiohttp import web

from .controller import CommandRejected
from .protocol import ProtocolError, decode, exact_fields, is_id, validate_settings
from .station import FIRMWARE_LIMIT, StationBusy


DASHBOARD = Path(__file__).resolve().parent.parent / "operator"


def submit_command(controller, body):
    action = body.get("action")
    if action not in ("start", "pause", "resume", "stop"):
        raise ProtocolError("unknown action")
    fields = {"gateway_id", "cmd_id", "action"}
    exact_fields(body, fields | ({"settings"} if action == "start" else set()))
    if not is_id(body["gateway_id"]) or not is_id(body["cmd_id"]):
        raise ProtocolError("invalid operator ID")
    if action == "start":
        validate_settings(body["settings"])
    return controller.submit(body)


def create_app(controller):
    app = web.Application(client_max_size=2048)

    async def index(request):
        return web.FileResponse(DASHBOARD / "index.html")

    async def asset(request):
        return web.FileResponse(DASHBOARD / request.match_info["name"])

    async def mqtt_js(request):
        path = DASHBOARD.parent / ".local/node_modules/paho-mqtt/paho-mqtt-min.js"
        if not path.exists():
            return web.Response(text="", content_type="application/javascript")
        return web.FileResponse(path)

    async def benchmark(request):
        if not same_origin(request) or request.content_type != "application/json":
            return failure("FORBIDDEN", 403)
        try:
            body = decode(await request.read())
            return web.json_response(controller.benchmark.handle(body))
        except (ProtocolError, ValueError, KeyError, TypeError, AttributeError) as error:
            return failure("INVALID_BENCHMARK", 400, str(error))

    async def csv_results(request):
        path = controller.benchmark.summary
        if not path or not path.exists():
            return failure("NO_RESULTS", 404)
        return web.FileResponse(path)

    async def station(request):
        if not same_origin(request) or request.content_type != "application/json":
            return failure("FORBIDDEN", 403)
        try:
            body = decode(await request.read())
            if body.get("gateway_id") != controller.gateway_id:
                return failure("STALE_GATEWAY", 409)
            controller.inspector.request(body.get("action"), body.get("value"))
        except StationBusy as error:
            return failure("BUSY", 409, str(error))
        except (ProtocolError, ValueError) as error:
            return failure("BAD_REQUEST", 400, str(error))
        return web.json_response({"ok": True})

    async def firmware(request):
        if not same_origin(request) or request.content_type != "application/octet-stream":
            return failure("FORBIDDEN", 403)
        accounts = Path(".local/accounts.json")
        expected = json.loads(accounts.read_text())["operator"] if accounts.exists() else None
        given = request.headers.get("X-Operator-Password", "")
        if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
            return failure("BAD_PASSWORD", 401, "The operator password is wrong")
        image = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            image.extend(chunk)
            if len(image) > FIRMWARE_LIMIT:
                return failure("TOO_LARGE", 413, "The image does not fit the update slot")
        try:
            controller.inspector.start_update(bytes(image))
        except StationBusy as error:
            return failure("BUSY", 409, str(error))
        except ValueError as error:
            return failure("BAD_IMAGE", 400, str(error))
        return web.json_response(controller.inspector.ota, status=202)

    async def twin(request):
        page = DASHBOARD / "twin" / "index.html"
        return web.FileResponse(page if page.exists() else DASHBOARD / "index.html")

    async def batches(request):
        return web.json_response(controller.evidence.batches())

    async def batch_events(request):
        events = controller.evidence.batch(request.match_info["batch_id"])
        if events is None:
            return failure("UNKNOWN_BATCH", 404)
        return web.json_response(events)

    async def state(request):
        return web.json_response(controller.snapshot())

    async def command_status(request):
        entry = controller.status(request.match_info["cmd_id"])
        if not entry:
            return failure("UNKNOWN_COMMAND", 404)
        return web.json_response(entry)

    async def command(request):
        if not same_origin(request):
            return failure("FORBIDDEN_ORIGIN", 403)
        if request.content_type != "application/json":
            return failure("UNSUPPORTED_MEDIA_TYPE", 415)
        try:
            async with asyncio.timeout(3):
                body = decode(await request.read())
            status = submit_command(controller, body)
        except ProtocolError as error:
            return failure("BAD_REQUEST", 400, str(error))
        except CommandRejected as error:
            return failure(error.code, 409)
        except TimeoutError:
            return failure("REQUEST_TIMEOUT", 408)
        except web.HTTPRequestEntityTooLarge:
            return failure("TOO_LARGE", 413)
        code = 409 if status["stage"] == "rejected" else 202 if status["stage"] == "accepted" else 200
        return web.json_response(status, status=code)

    async def websocket(request):
        if not same_origin(request):
            return failure("FORBIDDEN_ORIGIN", 403)
        socket = web.WebSocketResponse(heartbeat=10, max_msg_size=2048)
        await socket.prepare(request)
        queue = asyncio.Queue(maxsize=128)
        queue.put_nowait(controller.snapshot())
        controller.subscribers.add(queue)

        async def publish():
            while (message := await queue.get()) is not None:
                async with asyncio.timeout(3):
                    await socket.send_json(message)
            await socket.close(code=1013, message=b"Reconnect for a fresh snapshot")

        async def receive():
            async for message in socket:
                if message.type in {web.WSMsgType.TEXT, web.WSMsgType.BINARY}:
                    await socket.close(code=1008, message=b"Status channel is read-only")
                    break

        tasks = [asyncio.create_task(publish()), asyncio.create_task(receive())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            controller.subscribers.discard(queue)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await socket.close()
        return socket

    app.add_routes([
        web.get("/", twin),
        web.get("/classic", index),
        web.get("/twin", twin),
        web.get("/twin/", twin),
        web.get("/api/batches", batches),
        web.get("/api/batches/{batch_id}", batch_events),
        web.get("/paho.js", mqtt_js),
        web.post("/api/benchmark", benchmark),
        web.post("/api/station", station),
        web.post("/api/firmware", firmware),
        web.get("/benchmark.csv", csv_results),
        web.get(r"/{name:console\.css|console\.js}", asset),
        web.get("/api/state", state),
        web.get("/api/commands/{cmd_id}", command_status),
        web.post("/api/commands", command),
        web.get("/ws", websocket),
    ])
    if (DASHBOARD / "twin" / "assets").is_dir():
        app.router.add_static("/twin/assets", DASHBOARD / "twin" / "assets")
    return app


def same_origin(request):
    origin = request.headers.get("Origin")
    return origin is None or origin == f"{request.scheme}://{request.host}"


def failure(code, status, detail=None):
    return web.json_response({"error": {"code": code, "detail": detail}}, status=status)
