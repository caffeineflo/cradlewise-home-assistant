"""Encoded media helpers for the Cradlewise bridge."""

from __future__ import annotations

import asyncio
import queue
import threading
from dataclasses import dataclass

from aiortc import rtcrtpreceiver


@dataclass(frozen=True)
class EncodedVideoFrame:
    """A complete depacketized encoded video access unit."""

    data: bytes
    timestamp: int
    discontinuity: bool = False


def _offer_encoded_frame(
    encoded_queue: asyncio.Queue[EncodedVideoFrame | None],
    frame: EncodedVideoFrame | None,
) -> None:
    """Bound pending encoded media and mark recovery after dropped frames."""
    try:
        encoded_queue.put_nowait(frame)
        return
    except asyncio.QueueFull:
        pass

    while True:
        try:
            encoded_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
    if frame is not None:
        frame = EncodedVideoFrame(
            data=frame.data,
            timestamp=frame.timestamp,
            discontinuity=True,
        )
    encoded_queue.put_nowait(frame)


def install_encoded_frame_tap() -> None:
    """Route complete H.264 frames from aiortc to a track queue when requested."""
    if getattr(rtcrtpreceiver.decoder_worker, "_cradlewise_encoded_tap", False):
        return

    decoder_worker = rtcrtpreceiver.decoder_worker

    def decoder_worker_with_encoded_tap(
        loop: asyncio.AbstractEventLoop,
        input_q: queue.Queue,
        output_q: asyncio.Queue,
        decode_error: threading.Event,
    ) -> None:
        # Leave decoding, error recovery and track shutdown to aiortc.
        class PassthroughInput:
            def get(self):
                while True:
                    task = input_q.get()
                    encoded_queue = getattr(output_q, "encoded_passthrough_queue", None)
                    if encoded_queue is None:
                        return task
                    if task is None:
                        loop.call_soon_threadsafe(
                            _offer_encoded_frame, encoded_queue, None
                        )
                        return None
                    codec, encoded_frame = task
                    if codec.name.lower() != "h264":
                        return task
                    frame = EncodedVideoFrame(
                        data=bytes(encoded_frame.data),
                        timestamp=encoded_frame.timestamp,
                    )
                    loop.call_soon_threadsafe(
                        _offer_encoded_frame, encoded_queue, frame
                    )

        decoder_worker(loop, PassthroughInput(), output_q, decode_error)

    decoder_worker_with_encoded_tap._cradlewise_encoded_tap = True
    rtcrtpreceiver.decoder_worker = decoder_worker_with_encoded_tap


def h264_nal_types(data: bytes) -> list[int]:
    """Return Annex B NAL unit types in a depacketized H.264 access unit."""
    return [nal[0] & 0x1F for nal in iter_h264_nals(data) if nal]


def iter_h264_nals(data: bytes):
    """Yield Annex B NAL units without their start codes."""
    i = 0
    while True:
        start = data.find(b"\x00\x00\x01", i)
        if start == -1:
            return
        if start > 0 and data[start - 1] == 0:
            nal_start = start + 3
            start -= 1
        else:
            nal_start = start + 3

        next_start = data.find(b"\x00\x00\x01", nal_start)
        if next_start == -1:
            yield data[nal_start:]
            return
        if next_start > 0 and data[next_start - 1] == 0:
            nal_end = next_start - 1
        else:
            nal_end = next_start
        yield data[nal_start:nal_end]
        i = next_start
