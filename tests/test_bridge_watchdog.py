import asyncio
import time

import pytest

from cradlewise_local.__main__ import (
    main,
    supervise_local_bridge,
)
from cradlewise_local.config import BridgeConfig
from cradlewise_local.status import BridgeStatusStore
from cradlewise_local.streamer import monitor_media_freshness


def test_media_watchdog_raises_when_video_frames_go_stale(monkeypatch):
    store = BridgeStatusStore(cradle_id="cradle-1", crib_ip="192.0.2.10")
    store.increment_video_frames()

    now = time.time()
    monkeypatch.setattr("cradlewise_local.streamer.time.time", lambda: now + 5)

    async def run_watchdog():
        with pytest.raises(RuntimeError, match="video stream stale"):
            await monitor_media_freshness(store, stale_timeout=1)

    asyncio.run(run_watchdog())


def test_media_watchdog_raises_when_first_frame_never_arrives(monkeypatch):
    store = BridgeStatusStore(cradle_id="cradle-1", crib_ip="192.0.2.10")
    store.mark_stream_started()
    now = time.time()
    monkeypatch.setattr("cradlewise_local.streamer.time.time", lambda: now + 5)

    async def no_wait(_delay):
        return None

    monkeypatch.setattr("cradlewise_local.__main__.asyncio.sleep", no_wait)

    async def run_watchdog():
        with pytest.raises(RuntimeError, match="first video frame"):
            await monitor_media_freshness(
                store, stale_timeout=90, initial_frame_timeout=1
            )

    asyncio.run(run_watchdog())


def test_media_watchdog_raises_on_failed_peer_connection(monkeypatch):
    store = BridgeStatusStore(cradle_id="cradle-1", crib_ip="192.0.2.10")
    store.set_webrtc_state("failed")

    async def no_wait(_delay):
        return None

    monkeypatch.setattr("cradlewise_local.__main__.asyncio.sleep", no_wait)

    async def run_watchdog():
        with pytest.raises(RuntimeError, match="WebRTC failed"):
            await monitor_media_freshness(store, stale_timeout=90)

    asyncio.run(run_watchdog())


def test_main_exits_process_on_fatal_bridge_error(monkeypatch):
    captured = []
    flushes = []

    async def fail_bridge(args):
        raise RuntimeError("bridge failed")

    def fake_exit(code):
        raise SystemExit(code)

    monkeypatch.setattr(
        "sys.argv",
        [
            "cradlewise-local",
            "--cradle-id",
            "cradle-1",
            "--output-url",
            "rtsp://127.0.0.1:8554/cradlewise",
        ],
    )
    monkeypatch.setattr("cradlewise_local.__main__.async_main", fail_bridge)
    monkeypatch.setattr(
        "cradlewise_local.__main__.initialize_error_reporting",
        lambda dsn, environment: type(
            "Reporter",
            (),
            {
                "enabled": True,
                "capture_exception": lambda self, exc: captured.append(str(exc)),
                "flush": lambda self: flushes.append(True),
            },
        )(),
    )
    monkeypatch.setattr("cradlewise_local.__main__.os._exit", fake_exit)

    with pytest.raises(SystemExit) as exc:
        main()

    assert exc.value.code == 1
    assert (captured, bool(flushes)) == (["bridge failed"], True)


def test_local_bridge_supervisor_retries_without_exiting(monkeypatch, tmp_path):
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    for name in ("ca.pem", "client_cert.pem", "client_key.pem", "device_id"):
        (certs_dir / name).write_text("test")
    config = BridgeConfig.from_values(
        cradle_id="cradle-1",
        crib_ip="192.0.2.10",
        certs_dir=certs_dir,
        output_url="rtsp://127.0.0.1:8554/cradlewise",
    )
    store = BridgeStatusStore(cradle_id="cradle-1", crib_ip="192.0.2.10")
    attempts = 0

    async def fail_bridge(_config, _sink, _store, _command_handler):
        nonlocal attempts
        attempts += 1
        raise RuntimeError("crib unavailable")

    async def stop_after_second_retry(_delay):
        if attempts >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr("cradlewise_local.__main__.run_bridge", fail_bridge)
    monkeypatch.setattr(
        "cradlewise_local.__main__.asyncio.sleep", stop_after_second_retry
    )

    async def run_supervisor():
        with pytest.raises(asyncio.CancelledError):
            await supervise_local_bridge(config, store, command_handler=None)

    asyncio.run(run_supervisor())

    assert attempts == 2


def test_local_bridge_supervisor_waits_for_attempt_cleanup(monkeypatch, tmp_path):
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    for name in ("ca.pem", "client_cert.pem", "client_key.pem", "device_id"):
        (certs_dir / name).write_text("test")
    config = BridgeConfig.from_values(
        cradle_id="cradle-1",
        crib_ip="192.0.2.10",
        certs_dir=certs_dir,
        output_url="rtsp://127.0.0.1:8554/cradlewise",
    )
    store = BridgeStatusStore(cradle_id="cradle-1", crib_ip="192.0.2.10")
    attempts = 0
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    second_attempt_started = asyncio.Event()

    async def fail_after_cleanup(_config, _sink, _store, _command_handler):
        nonlocal attempts
        attempts += 1
        try:
            raise RuntimeError("crib unavailable")
        finally:
            if attempts == 1:
                cleanup_started.set()
                await release_cleanup.wait()
            else:
                second_attempt_started.set()

    monkeypatch.setattr("cradlewise_local.__main__.run_bridge", fail_after_cleanup)
    monkeypatch.setattr("cradlewise_local.__main__.RECONNECT_INITIAL_DELAY_SECONDS", 0)

    async def run_supervisor():
        supervisor = asyncio.create_task(
            supervise_local_bridge(config, store, command_handler=None)
        )
        await cleanup_started.wait()
        await asyncio.sleep(0)
        attempts_before_cleanup_finished = attempts
        release_cleanup.set()
        await second_attempt_started.wait()
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        return attempts_before_cleanup_finished

    assert asyncio.run(run_supervisor()) == 1


def test_local_bridge_supervisor_resets_delay_before_retrying_recovered_stream(
    monkeypatch, tmp_path
):
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    for name in ("ca.pem", "client_cert.pem", "client_key.pem", "device_id"):
        (certs_dir / name).write_text("test")
    config = BridgeConfig.from_values(
        cradle_id="cradle-1",
        crib_ip="192.0.2.10",
        certs_dir=certs_dir,
        output_url="rtsp://127.0.0.1:8554/cradlewise",
    )
    store = BridgeStatusStore(cradle_id="cradle-1", crib_ip="192.0.2.10")
    attempts = 0
    delays = []

    async def fail_bridge(_config, _sink, attempt_store, _command_handler):
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            attempt_store.increment_video_frames()
        raise RuntimeError("crib unavailable")

    async def record_retry_delay(delay):
        delays.append(delay)
        if attempts >= 3:
            raise asyncio.CancelledError

    monkeypatch.setattr("cradlewise_local.__main__.run_bridge", fail_bridge)
    monkeypatch.setattr("cradlewise_local.__main__.asyncio.sleep", record_retry_delay)

    async def run_supervisor():
        with pytest.raises(asyncio.CancelledError):
            await supervise_local_bridge(config, store, command_handler=None)

    asyncio.run(run_supervisor())

    assert delays == [5, 10, 5]


@pytest.fixture
def media_config(tmp_path):
    for name in ("ca.pem", "client_cert.pem", "client_key.pem", "device_id"):
        (tmp_path / name).write_text("test")
    return BridgeConfig.from_values(
        cradle_id="crib",
        crib_ip="192.0.2.10",
        certs_dir=tmp_path,
        output_url="rtsp://localhost/stream",
    )


async def test_media_retries_keep_one_mqtt_session_and_live_controls(
    monkeypatch, media_config
):
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock

    from cradlewise_local.commands import BridgeCommandHandler
    from cradlewise_local.sinks import NullSink

    config = media_config
    store = BridgeStatusStore("crib", "192.0.2.10")
    handler = BridgeCommandHandler(store.snapshot)
    broker = Mock()
    broker.subscribe.return_value = (0, 1)
    broker.is_connected.return_value = True
    sessions = []
    commands = []
    recovered = asyncio.Event()

    def publish(topic, data, **kwargs):
        message = json.loads(data)
        if message.get("command") == "getOffer":
            sessions.append(message["streamInfo"]["sessionId"])
            if len(sessions) == 3:
                recovered.set()
        elif topic.endswith("/shadow/update"):
            commands.append(message)
        return SimpleNamespace(rc=0)

    broker.publish.side_effect = publish
    broker.loop_start.side_effect = lambda: broker.on_connect(broker, None, {}, 0, None)
    monkeypatch.setattr("stream_local.mqtt.Client", Mock(return_value=broker))
    monkeypatch.setattr(
        "cradlewise_local.__main__.build_rtsp_sink", lambda _: NullSink()
    )
    monkeypatch.setattr("cradlewise_local.streamer.RECONNECT_INITIAL_DELAY_SECONDS", 0)

    async def fail_twice(*args):
        if len(sessions) < 3:
            raise RuntimeError("RTSP sink unavailable")
        await asyncio.Future()

    monkeypatch.setattr("cradlewise_local.streamer.monitor_media_freshness", fail_twice)
    task = asyncio.create_task(supervise_local_bridge(config, store, handler))
    try:
        await asyncio.wait_for(recovered.wait(), timeout=2)
        assert store.command_available()
        handler.handle_request({"command": "actuator_on", "value": False})
        assert commands == [{"state": {"desired": {"actuator": {"on": False}}}}]
        broker.connect.assert_called_once()
        broker.disconnect.assert_not_called()
        assert len(set(sessions)) == 3
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    broker.disconnect.assert_called_once()


async def test_track_failure_retires_peer_before_retry_and_ignores_late_events(
    monkeypatch, media_config
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from aiortc.mediastreams import MediaStreamError

    from cradlewise_local.sinks import NullSink
    from cradlewise_local.streamer import BridgeStreamer

    config = media_config
    store = BridgeStatusStore("crib", "192.0.2.10")
    streamer = BridgeStreamer(config, NullSink(), store)
    streamer._mqtt = Mock()
    streamer._queue = asyncio.Queue()
    streamer._queue.put_nowait(
        b'{"direction":"publish","command":"sendOffer","streamInfo":{"sessionId":"[empty]"}}'
    )
    callbacks = {}
    peer = Mock(connectionState="closed", iceConnectionState="failed")
    peer.on.side_effect = lambda event: (
        lambda handler: callbacks.update({event: handler})
    )
    peer.close = AsyncMock()
    track = SimpleNamespace(kind="audio", recv=AsyncMock(side_effect=MediaStreamError))

    async def end_track(_description):
        await callbacks["track"](track)

    peer.setRemoteDescription = end_track
    peer.localDescription = SimpleNamespace(sdp="")
    peer.createAnswer = AsyncMock(return_value=peer.localDescription)
    peer.setLocalDescription = AsyncMock()
    monkeypatch.setattr("stream_local.RTCPeerConnection", Mock(return_value=peer))
    monkeypatch.setattr("cradlewise_local.streamer.RECONNECT_INITIAL_DELAY_SECONDS", 0)
    retry = asyncio.Event()

    def publish(message):
        if message.get("command") == "getOffer":
            retry.set()

    streamer._publish = publish
    task = asyncio.create_task(streamer._process_messages())
    try:
        await asyncio.wait_for(retry.wait(), 2)
        peer.close.assert_awaited_once()
        await callbacks["connectionstatechange"]()
        await callbacks["iceconnectionstatechange"]()
        await callbacks["track"](track)
        await asyncio.sleep(0)
        assert store.snapshot()["webrtc"]["connection_state"] == "new"
        assert store.snapshot()["webrtc"]["ice_connection_state"] == "new"
        track.recv.assert_awaited_once()
        assert not streamer._track_tasks
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
