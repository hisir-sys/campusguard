# Copyright (c) 2026 CampusGuard. All rights reserved. Proprietary and confidential; see LICENSE.
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import cv2
from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtGui import QImage

from campusguard.ai_pipeline import VisionPipeline
from campusguard.camera_notices import OPERATOR_STOP_MESSAGE
from campusguard.engine.gate import CameraScheduler
from campusguard.engine.hardware import (
    detect_hardware,
    preview_fps_for,
    read_engine_override,
    resolve_profile,
    smart_analysis_enabled,
)
from campusguard.engine.registry import ACTIVE_CAMERAS
from campusguard.evidence import EvidenceRecorder, EvidenceRing
from campusguard.footage import FightFootageRecorder
from campusguard.storage import application_data_dir
from campusguard.tuning import clamp_post_roll, clamp_pre_roll, in_quiet_hours
from campusguard.credentials import CredentialVault

from campusguard.settings import AppSettings, CameraConfig, CameraCredentials, effective_threshold

try:
    cv2.setLogLevel(cv2.LOG_LEVEL_ERROR)
except (AttributeError, cv2.error):
    pass


# build_capture_source lives in campusguard.sources (importable without OpenCV/torch);
# re-exported here for existing callers.
from campusguard.sources import build_capture_source  # noqa: E402,F401


def enumerate_local_cameras(max_devices: int = 80) -> list[dict[str, object]]:
    """Probe Windows camera device indexes that CampusGuard can actually open.

    OpenCV does not expose friendly Windows device names, so the UI uses the
    stable device index plus the capture backend that successfully opened it.
    This is useful for virtual cameras such as DroidCam, which may be exposed
    through DirectShow or Media Foundation.
    """
    if max_devices < 1:
        return []

    found: list[dict[str, object]] = []
    seen: set[int] = set()

    for index in range(max_devices):
        for backend_name, backend in (
            ("DirectShow", cv2.CAP_DSHOW),
            ("Media Foundation", cv2.CAP_MSMF),
        ):
            capture = None
            try:
                capture = cv2.VideoCapture(index, backend)
                if not capture.isOpened():
                    continue

                ok, frame = capture.read()
                if not ok or frame is None or frame.size == 0:
                    continue

                height, width = frame.shape[:2]
                found.append(
                    {
                        "index": index,
                        "label": f"Camera {index}  ·  {backend_name}",
                        "backend": backend_name,
                        "resolution": f"{width}x{height}",
                    }
                )
                seen.add(index)
                break
            except Exception:
                continue
            finally:
                if capture is not None:
                    capture.release()

    return found

_GPU_DECODE = False


def set_gpu_decode(enabled: bool) -> None:
    """Ask OpenCV/FFmpeg to decode network streams on the GPU (NVDEC) when it can."""
    global _GPU_DECODE
    _GPU_DECODE = bool(enabled)


def _open_capture(source: int | str) -> cv2.VideoCapture:
    """Open a camera and reject backends that open but cannot deliver a frame."""
    def _usable(capture: cv2.VideoCapture) -> bool:
        if capture is None or not capture.isOpened():
            return False
        try:
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except (AttributeError, cv2.error):
            pass

        # A backend can report isOpened()=True while its first read is not
        # actually producing frames (common with some Windows virtual-camera
        # backends). Warm it up before declaring the camera LIVE.
        for _ in range(3):
            ok, frame = capture.read()
            if ok and frame is not None and frame.size:
                return True
            time.sleep(0.08)
        return False

    if isinstance(source, int):
        # Try each Windows backend and keep only one that can really deliver
        # a frame. This prevents a false LIVE state with "Waiting for frames".
        for backend in (cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY):
            capture = None
            try:
                capture = cv2.VideoCapture(source, backend)
                if _usable(capture):
                    return capture
            except Exception:
                pass
            finally:
                if capture is not None and not capture.isOpened():
                    capture.release()
            if capture is not None and capture.isOpened():
                capture.release()
        return cv2.VideoCapture()

    capture = cv2.VideoCapture()
    timeout_parameters = [
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
        5000,
        cv2.CAP_PROP_READ_TIMEOUT_MSEC,
        3000,
    ]
    if _GPU_DECODE and hasattr(cv2, "CAP_PROP_HW_ACCELERATION"):
        # Unverified on real GPUs: fall back to software decoding on any failure.
        try:
            gpu = cv2.VideoCapture()
            gpu.open(source, cv2.CAP_FFMPEG, timeout_parameters + [
                cv2.CAP_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_ANY])
            if gpu.isOpened() and _usable(gpu):
                return gpu
            gpu.release()
        except Exception:
            pass
    try:
        capture.open(source, cv2.CAP_FFMPEG, timeout_parameters)
    except (TypeError, cv2.error):
        capture.release()
        capture = cv2.VideoCapture(source)

    if capture.isOpened():
        if not _usable(capture):
            capture.release()
            return cv2.VideoCapture()
    return capture


class LatestFrameMailbox:
    """One-slot mailbox; new camera frames replace unprocessed old frames."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._sequence = 0
        self._frame = None
        self._closed = False
        # Optional callback that sees EVERY frame, in the capture thread, before the one-slot mailbox
        # can overwrite it. Used to keep the fight model's clip buffer complete while the analysis
        # thread is busy (a busy PC drops frames here, and SlowFast needs 4.3 s without a hole).
        self.tap = None

    def publish(self, frame) -> None:
        tap = self.tap
        if tap is not None:
            try:
                tap(frame)
            except Exception:
                pass
        with self._condition:
            if self._closed:
                return
            self._sequence += 1
            self._frame = frame
            self._condition.notify_all()

    def latest(self):
        """The newest frame without waiting: (sequence, frame), or (None, None) before the first one."""
        with self._condition:
            if self._closed or self._frame is None:
                return None, None
            return self._sequence, self._frame

    def wait_after(self, last_sequence: int, timeout: float = 0.5):
        with self._condition:
            self._condition.wait_for(
                lambda: self._closed or self._sequence > last_sequence,
                timeout=timeout,
            )
            if self._closed:
                return None, None
            if self._sequence <= last_sequence or self._frame is None:
                return None, None
            return self._sequence, self._frame

    @property
    def is_closed(self) -> bool:
        with self._condition:
            return self._closed

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()


def _replace_threshold(settings: AppSettings, threshold: float) -> AppSettings:
    from dataclasses import replace
    return replace(settings, confidence_threshold=threshold)


class RuntimeOptions:
    def __init__(
        self,
        settings: AppSettings,
        ai_enabled: bool,
        threshold_offset: float = 0.0,
        quiet_start: str = "",
        quiet_end: str = "",
        pre_roll_seconds: float = 0.0,
        post_roll_seconds: float = 0.0,
    ) -> None:
        self._lock = threading.RLock()
        self._settings = settings
        self._ai_enabled = ai_enabled
        self._threshold_offset = float(threshold_offset)
        self._quiet = (quiet_start, quiet_end)
        self._pre_roll = float(pre_roll_seconds)
        self._post_roll = float(post_roll_seconds)
        # Every frame the camera delivers goes here, so saved clips are smooth even when the AI
        # only looks at some of them.
        self.ring = EvidenceRing(fps=settings.clip_fps, width=settings.clip_width)
        self._adjusted: tuple[AppSettings, float, AppSettings] | None = None
        self._source_fps = 30.0
        self._preview_enabled = True
        self._snapshot_enabled = False
        self._snapshot_interval = 0.5

    def snapshot(self) -> tuple[AppSettings, bool]:
        with self._lock:
            ai = self._ai_enabled and not in_quiet_hours(*self._quiet)
            return self._effective_settings(), ai

    def update_tuning(self, quiet_start: str, quiet_end: str, pre_roll_seconds: float, post_roll_seconds: float) -> None:
        with self._lock:
            self._quiet = (quiet_start, quiet_end)
            self._pre_roll = float(pre_roll_seconds)
            self._post_roll = float(post_roll_seconds)

    def roll_seconds(self) -> tuple[float, float]:
        """(pre, post) for this camera: its own value, else the school-wide default."""
        with self._lock:
            return (
                clamp_pre_roll(self._pre_roll, self._settings.default_pre_roll_seconds),
                clamp_post_roll(self._post_roll, self._settings.default_post_roll_seconds),
            )

    def _effective_settings(self) -> AppSettings:
        """The global settings with this camera's sensitivity offset applied (cached)."""
        if not self._threshold_offset:
            return self._settings
        cached = self._adjusted
        if cached is not None and cached[0] is self._settings and cached[1] == self._threshold_offset:
            return cached[2]
        adjusted = _replace_threshold(
            self._settings, effective_threshold(self._settings.confidence_threshold, self._threshold_offset)
        )
        self._adjusted = (self._settings, self._threshold_offset, adjusted)
        return adjusted

    def update_threshold_offset(self, offset: float) -> None:
        with self._lock:
            self._threshold_offset = float(offset)
            self._adjusted = None

    def update_settings(self, settings: AppSettings) -> None:
        with self._lock:
            self._settings = settings
        self.ring.configure(fps=settings.clip_fps, width=settings.clip_width)

    def update_ai_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._ai_enabled = enabled

    def set_source_fps(self, fps: float) -> None:
        with self._lock:
            if fps > 0:
                self._source_fps = float(fps)

    def set_preview_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._preview_enabled = bool(enabled)

    @property
    def preview_enabled(self) -> bool:
        with self._lock:
            return self._preview_enabled

    def set_snapshot_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._snapshot_enabled = bool(enabled)

    @property
    def snapshot_enabled(self) -> bool:
        with self._lock:
            return self._snapshot_enabled

    def set_snapshot_fps(self, fps: float) -> None:
        with self._lock:
            self._snapshot_interval = 1.0 / max(1.0, min(float(fps), 12.0))

    @property
    def snapshot_interval(self) -> float:
        with self._lock:
            return self._snapshot_interval

    @property
    def source_fps(self) -> float:
        with self._lock:
            return self._source_fps


class CameraCaptureThread(QThread):
    status_changed = Signal(str, str)
    stats_updated = Signal(float, str)

    def __init__(
        self,
        camera: CameraConfig,
        credentials: CameraCredentials,
        mailbox: LatestFrameMailbox,
        options: RuntimeOptions,
    ) -> None:
        super().__init__()
        self.camera = camera
        self.credentials = credentials
        self.mailbox = mailbox
        self.options = options

    def run(self) -> None:
        try:
            source = build_capture_source(
                self.camera.source_type,
                self.camera.source_address,
                self.credentials,
            )
        except ValueError as error:
            self.status_changed.emit("ERROR", str(error))
            self.mailbox.close()
            return

        backoff_seconds = 2
        previously_connected = False
        capture = None
        try:
            while not self.isInterruptionRequested():
                self.status_changed.emit("CONNECTING", "")
                try:
                    capture = _open_capture(source)
                except Exception:
                    capture = None

                if capture is None or not capture.isOpened():
                    if capture is not None:
                        capture.release()
                        capture = None
                    self.status_changed.emit(
                        "OFFLINE",
                        "Camera stream could not be opened. Check the address and credentials.",
                    )
                    settings, _ = self.options.snapshot()
                    if not settings.auto_reconnect:
                        break
                    self._interruptible_sleep(backoff_seconds)
                    backoff_seconds = min(backoff_seconds * 2, 30)
                    continue

                backoff_seconds = 2
                previously_connected = True

                # Use the camera's declared media rate for evidence recording.
                # Some capture backends can be read faster than real time, so
                # using the raw read-loop speed can make saved footage play too fast.
                declared_fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
                if 8.0 <= declared_fps <= 60.0:
                    self.options.set_source_fps(declared_fps)
                else:
                    self.options.set_source_fps(30.0)

                frame_count = 0
                stats_started = time.monotonic()
                self.status_changed.emit("LIVE", "")

                consecutive_read_failures = 0
                max_read_failures = 8

                while not self.isInterruptionRequested():
                    ok, frame = capture.read()
                    if not ok or frame is None or frame.size == 0:
                        consecutive_read_failures += 1
                        if consecutive_read_failures < max_read_failures:
                            # Virtual cameras can briefly return an empty frame
                            # while the driver renegotiates without actually
                            # losing the stream.
                            self.msleep(60)
                            continue
                        self.status_changed.emit(
                            "OFFLINE",
                            "Camera stopped returning frames.",
                        )
                        capture.release()
                        capture = None
                        break

                    consecutive_read_failures = 0
                    height, width = frame.shape[:2]
                    self.mailbox.publish(frame)
                    try:
                        self.options.ring.push(frame)
                    except Exception:
                        pass      # a clip problem must never take the live camera down
                    frame_count += 1
                    elapsed = time.monotonic() - stats_started
                    if elapsed >= 1.0:
                        measured_fps = frame_count / elapsed
                        # measured_fps is a diagnostics value only. It must not
                        # become the MP4 playback rate because OpenCV may drain
                        # buffered frames faster than the original camera clock.
                        self.stats_updated.emit(
                            measured_fps,
                            f"{width}x{height}",
                        )
                        frame_count = 0
                        stats_started = time.monotonic()

                if capture is not None:
                    capture.release()
                    capture = None

                if self.isInterruptionRequested():
                    break
                settings, _ = self.options.snapshot()
                if not settings.auto_reconnect:
                    break
                self._interruptible_sleep(backoff_seconds)
                backoff_seconds = min(backoff_seconds * 2, 30)
        except Exception:
            self.status_changed.emit(
                "ERROR",
                "Camera worker stopped after an unexpected capture error. Verify the source, "
                "credentials, and OpenCV video backend.",
            )
        finally:
            if capture is not None:
                capture.release()
            self.mailbox.close()
            if previously_connected and self.isInterruptionRequested():
                self.status_changed.emit("OFFLINE", OPERATOR_STOP_MESSAGE)

    def _interruptible_sleep(self, seconds: int) -> None:
        remaining_ms = seconds * 1000
        while remaining_ms > 0 and not self.isInterruptionRequested():
            interval = min(remaining_ms, 250)
            self.msleep(interval)
            remaining_ms -= interval


def write_diagnostics(camera_tag: int, window: float, received: int, analysed: int, info: dict) -> None:
    """One line every 15 s per camera in <app data>/detection_diagnostics.csv, so a silent camera can be
    explained: frames arriving, frames analysed, checks done, highest fight probability seen."""
    try:
        import csv
        path = application_data_dir() / "detection_diagnostics.csv"
        new = not path.exists()
        if not new and path.stat().st_size > 5_000_000:      # keep it small
            path.write_text("", encoding="utf-8")
            new = True
        row = {
            "time": time.strftime("%H:%M:%S"),
            "camera_thread": camera_tag,
            "seconds": round(window, 1),
            "frames_in": received,
            "frames_analysed": analysed,
            **info,
        }
        with path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(row))
            if new:
                writer.writeheader()
            writer.writerow(row)
    except Exception:
        pass


class FrameAnalysisThread(QThread):
    frame_ready = Signal(QImage, str, object)
    snapshot_ready = Signal(bytes)
    model_status = Signal(str, str)
    event_detected = Signal(str, float, str)
    footage_saved = Signal(str)

    PROFILE_REFRESH_SECONDS = 5.0
    BUSY_STATES = frozenset({"FIGHT DETECTED", "POSSIBLE ALTERCATION"})

    def __init__(
        self,
        mailbox: LatestFrameMailbox,
        options: RuntimeOptions,
        footage_dir=None,
        external_preview: bool = False,
    ) -> None:
        super().__init__()
        self.mailbox = mailbox
        self.options = options
        # When True a separate PreviewThread draws the live picture at a steady rate, so the video never
        # stalls while this thread is busy with the detector. Values below are read by that thread.
        self.external_preview = external_preview
        self.pipeline_ref = None
        self.overlay: tuple[str, object] = ("MODEL NOT LOADED", None)
        self.analysis_max_width: int | None = None
        self.preview_fps: float = 15.0
        self.preview_max_width: int = 960
        self.footage_recorder = EvidenceRecorder(
            footage_dir or (application_data_dir() / "footage"), options.ring
        )

    def run(self) -> None:
        ACTIVE_CAMERAS.enter()
        try:
            self._run_analysis()
        finally:
            ACTIVE_CAMERAS.leave()

    def _run_analysis(self) -> None:
        latest_sequence = 0
        last_state = "MODEL NOT LOADED"
        last_confidence = None
        last_preview = 0.0
        last_snapshot = 0.0
        next_profile_check = 0.0
        preview_interval = 0.0
        max_width: int | None = None
        engine_dir = application_data_dir()
        scheduler = CameraScheduler()
        next_diagnostics = time.monotonic() + 15.0
        analysed_frames = 0
        received_frames = 0

        def report_model_status(component: str, message: str) -> None:
            self.model_status.emit(component, message)

        settings, _ = self.options.snapshot()
        try:
            pipeline = VisionPipeline(settings, report_model_status)
        except Exception as error:
            self.model_status.emit("engine", f"AI engine unavailable — {error}")
            pipeline = None
        self.pipeline_ref = pipeline
        if pipeline is not None and hasattr(pipeline, "attach_clip_feed"):
            pipeline.attach_clip_feed(self.mailbox)

        while not self.isInterruptionRequested():
            sequence, frame = self.mailbox.wait_after(latest_sequence)
            if sequence is None or frame is None:
                if self.mailbox.is_closed:
                    break
                continue
            latest_sequence = sequence
            received_frames += 1
            settings, camera_ai_enabled = self.options.snapshot()
            if pipeline is not None:
                pipeline.feed_enabled = bool(camera_ai_enabled)
            now = time.monotonic()
            if now >= next_diagnostics and pipeline is not None:
                window = now - (next_diagnostics - 15.0)
                next_diagnostics = now + 15.0
                write_diagnostics(
                    id(self) % 100000, window, received_frames, analysed_frames, pipeline.diagnostics()
                )
                received_frames = analysed_frames = 0

            try:
                if now >= next_profile_check:
                    # Re-evaluated regularly: the camera count (and so the
                    # automatic profile) changes as cameras are added.
                    next_profile_check = now + self.PROFILE_REFRESH_SECONDS
                    profile = resolve_profile(
                        read_engine_override(engine_dir),
                        detect_hardware(),
                        ACTIVE_CAMERAS.count,
                    )
                    scheduler.configure(
                        smart_analysis_enabled(engine_dir) and profile.smart_analysis,
                        profile.motion_hangover_s,
                        profile.gate_hz,
                    )
                    max_width = profile.max_analysis_width
                    self.analysis_max_width = max_width
                    self.preview_fps = preview_fps_for(profile.preview_max_fps, ACTIVE_CAMERAS.count)
                    self.preview_max_width = 640 if ACTIVE_CAMERAS.count > 9 else 960
                    preview_interval = (
                        1.0 / profile.preview_max_fps if profile.preview_max_fps > 0 else 0.0
                    )
                    # The evidence buffer holds compressed frames, so it needs far less than raw frames.
                    self.options.ring.set_max_bytes(
                        min(40 * 1024 * 1024, profile.prebuffer_bytes) if profile.prebuffer_bytes else None
                    )
                    if pipeline is not None:
                        pipeline.batch_detector = profile.batch_detector

                # Analysis may run on a smaller copy (server profile); evidence
                # footage below always uses the original full-resolution frame.
                # The copy is made lazily: most frames of a quiet camera need none.
                analysis_cache: list = []

                def analysis_frame_for():
                    if not analysis_cache:
                        if max_width and frame.shape[1] > max_width:
                            scale = max_width / float(frame.shape[1])
                            analysis_cache.append(
                                cv2.resize(
                                    frame,
                                    (max_width, max(1, int(round(frame.shape[0] * scale)))),
                                    interpolation=cv2.INTER_AREA,
                                )
                            )
                        else:
                            analysis_cache.append(frame)
                    return analysis_cache[0]

                gate_allowed = (
                    pipeline is not None
                    and camera_ai_enabled
                    and last_state != "MODEL ERROR"
                    and pipeline.fight_model_ready
                )
                busy = last_state in self.BUSY_STATES or self.footage_recorder.active
                plan = scheduler.plan(frame, gate_allowed, busy)
                want_preview = (not self.external_preview) and self.options.preview_enabled and (
                    preview_interval <= 0.0 or now - last_preview >= preview_interval
                )
                want_snapshot = (
                    self.options.snapshot_enabled
                    and now - last_snapshot >= self.options.snapshot_interval
                )
                processed = None

                if pipeline is None:
                    processed = frame.copy()
                    state = "MODEL NOT LOADED"
                    confidence = None
                    event = None
                elif not plan.active:
                    # Quiet scene: no detector / pose / fight model work at all.
                    if plan.entered_idle:
                        pipeline.enter_idle()
                    last_state, last_confidence = "NORMAL", None
                    state, confidence, event = "NORMAL", None, None
                    if want_preview:
                        processed = pipeline.render_cached(analysis_frame_for(), state, confidence)
                elif plan.analyze:
                    started = time.monotonic()
                    processed, state, confidence, event = pipeline.process(
                        analysis_frame_for(),
                        settings,
                        camera_ai_enabled,
                        settings.tracking_enabled,
                        settings.pose_enabled,
                    )
                    scheduler.record(time.monotonic() - started)
                    analysed_frames += 1
                    last_state = state
                    last_confidence = confidence
                else:
                    state = last_state
                    confidence = last_confidence
                    event = None
                    if camera_ai_enabled and hasattr(pipeline, "observe_frame") and not getattr(pipeline, "clip_fed_by_capture", False):
                        pipeline.observe_frame(analysis_frame_for())
                    if want_preview:
                        processed = pipeline.render_cached(
                            analysis_frame_for(),
                            state,
                            confidence,
                        )

                self.overlay = (state, confidence)
                if processed is not None and want_preview:
                    last_preview = now
                    rgb = cv2.cvtColor(processed, cv2.COLOR_BGR2RGB)
                    height, width = rgb.shape[:2]
                    image = QImage(
                        rgb.data,
                        width,
                        height,
                        int(rgb.strides[0]),
                        QImage.Format.Format_RGB888,
                    ).copy()
                    self.frame_ready.emit(image, state, confidence)

                if want_snapshot:
                    # Encode a small raw-frame preview only while a remote viewer watches.
                    last_snapshot = now
                    height, width = frame.shape[:2]
                    scale = min(1.0, 640.0 / max(1, width))
                    snapshot_frame = (
                        cv2.resize(
                            frame,
                            (max(1, int(width * scale)), max(1, int(height * scale))),
                            interpolation=cv2.INTER_AREA,
                        )
                        if scale < 1.0
                        else frame
                    )
                    encoded_ok, encoded = cv2.imencode(
                        ".jpg", snapshot_frame, [cv2.IMWRITE_JPEG_QUALITY, 65]
                    )
                    if encoded_ok and encoded.nbytes <= 512 * 1024:
                        self.snapshot_ready.emit(encoded.tobytes())

                self.footage_recorder.set_roll(*self.options.roll_seconds())
                finished_footage = self.footage_recorder.update(
                    state,
                    event_started=event is not None,
                )
                if finished_footage is not None:
                    self.footage_saved.emit(str(finished_footage))

                if event is not None:
                    event_name, event_confidence, severity = event
                    self.event_detected.emit(event_name, event_confidence, severity)
            except Exception as error:
                # Never let an AI/model failure hide a healthy live camera.
                # Show the latest raw frame and surface the AI error separately.
                self.model_status.emit("engine", f"Frame analysis error — {error}")
                try:
                    fallback = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    height, width = fallback.shape[:2]
                    image = QImage(
                        fallback.data,
                        width,
                        height,
                        int(fallback.strides[0]),
                        QImage.Format.Format_RGB888,
                    ).copy()
                    self.frame_ready.emit(
                        image,
                        "AI ERROR",
                        None,
                    )
                except Exception:
                    pass

        finished_footage = self.footage_recorder.stop()
        if finished_footage is not None:
            self.footage_saved.emit(str(finished_footage))


class PreviewThread(QThread):
    """Draws one camera's live picture at a steady rate, independent of the AI.

    Analysis can take hundreds of milliseconds on a busy PC; when the picture was drawn by the same
    thread the video froze for that long. This thread takes the newest camera frame on a fixed clock,
    draws the latest boxes and status on it and sends it to the window.
    """

    frame_ready = Signal(QImage, str, object)

    def __init__(self, mailbox: LatestFrameMailbox, options: RuntimeOptions, analysis: "FrameAnalysisThread") -> None:
        super().__init__()
        self.mailbox = mailbox
        self.options = options
        self.analysis = analysis

    def run(self) -> None:
        last_sequence = 0
        next_tick = time.monotonic()
        while not self.isInterruptionRequested() and not self.mailbox.is_closed:
            interval = 1.0 / max(1.0, self.analysis.preview_fps)
            next_tick += interval
            delay = next_tick - time.monotonic()
            if delay > 0:
                self.msleep(int(delay * 1000))
            else:
                next_tick = time.monotonic()      # fell behind: do not try to catch up with a burst
            if not self.options.preview_enabled:
                continue
            sequence, frame = self.mailbox.latest()
            if sequence is None or sequence == last_sequence:
                continue
            last_sequence = sequence
            state, confidence = self.analysis.overlay
            try:
                image = self.render(frame, state, confidence)
            except Exception:
                continue
            self.frame_ready.emit(image, state, confidence)

    def render(self, frame, state, confidence) -> QImage:
        width_limit = self.analysis.analysis_max_width
        picture = frame
        if width_limit and picture.shape[1] > width_limit:
            scale = width_limit / float(picture.shape[1])
            picture = cv2.resize(
                picture, (width_limit, max(1, int(round(picture.shape[0] * scale)))), interpolation=cv2.INTER_AREA
            )
        pipeline = self.analysis.pipeline_ref
        if pipeline is not None:
            try:
                picture = pipeline.render_cached(picture, state, confidence)
            except Exception:
                pass              # boxes are being rebuilt this instant: show the clean frame
        out_width = self.analysis.preview_max_width
        if picture.shape[1] > out_width:
            scale = out_width / float(picture.shape[1])
            picture = cv2.resize(
                picture, (out_width, max(1, int(round(picture.shape[0] * scale)))), interpolation=cv2.INTER_AREA
            )
        rgb = cv2.cvtColor(picture, cv2.COLOR_BGR2RGB)
        height, width = rgb.shape[:2]
        return QImage(rgb.data, width, height, int(rgb.strides[0]), QImage.Format.Format_RGB888).copy()


def probe_source(
    source_type: str,
    source_address: str,
    credentials: CameraCredentials,
) -> tuple[bool, str]:
    """Open a camera once and report whether it really delivers a frame.

    Used by "Test Connection" and by the network scan. Opening is bounded by the short
    open/read timeouts in ``_open_capture``, so an address that goes nowhere fails in seconds.
    An address that is not valid is reported with the reason instead of a generic error.
    """
    try:
        source = build_capture_source(source_type, source_address, credentials)
    except ValueError as error:
        return False, str(error)
    capture = None
    try:
        capture = _open_capture(source)
        if capture is None or not capture.isOpened():
            return False, "Connection failed. Check the source address and camera credentials."
        ok, frame = capture.read()
        if not ok or frame is None or frame.size == 0:
            return False, "Connected, but the source returned no frame."
        height, width = frame.shape[:2]
        return True, f"Connection successful — {width}x{height}"
    except Exception:
        return (
            False,
            "Connection test encountered an error. Check the source, credentials, and video backend.",
        )
    finally:
        if capture is not None:
            capture.release()


class CameraTestThread(QThread):
    result_ready = Signal(bool, str)

    def __init__(
        self,
        source_type: str,
        source_address: str,
        credentials: CameraCredentials,
    ) -> None:
        super().__init__()
        self.source_type = source_type
        self.source_address = source_address
        self.credentials = credentials

    def run(self) -> None:
        success, message = probe_source(
            self.source_type, self.source_address, self.credentials
        )
        self.result_ready.emit(success, message)


class LocalVideoTestThread(QThread):
    """Play one local video through the production AI pipeline and expose events."""

    frame_ready = Signal(QImage, str, object)
    status_changed = Signal(str)
    model_status = Signal(str, str)
    event_detected = Signal(str, float, str)
    footage_saved = Signal(str)

    def __init__(self, video_path: str, settings: AppSettings) -> None:
        super().__init__()
        self.video_path = video_path
        self.settings = settings
        self.footage_recorder = FightFootageRecorder(
            application_data_dir() / "footage"
        )

    def run(self) -> None:
        capture = None
        try:
            capture = cv2.VideoCapture(self.video_path)
            if capture is None or not capture.isOpened():
                self.status_changed.emit("ERROR — Could not open the selected video.")
                return

            fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
            if fps <= 1.0 or fps > 240.0:
                fps = 30.0
            frame_interval = 1.0 / fps
            next_frame_time = time.monotonic()

            # A local test always exercises the AI pipeline, while keeping the
            # user's other production settings unchanged.
            test_settings = AppSettings.from_dict(
                {
                    **self.settings.to_dict(),
                    "detection_enabled": True,
                }
            )

            def report_model_status(component: str, message: str) -> None:
                self.model_status.emit(component, message)

            self.status_changed.emit("LOADING MODEL")
            pipeline = VisionPipeline(test_settings, report_model_status)

            self.status_changed.emit("PLAYING")
            while not self.isInterruptionRequested():
                ok, frame = capture.read()
                if not ok or frame is None or frame.size == 0:
                    break

                processed, state, confidence, event = pipeline.process(
                    frame,
                    test_settings,
                    True,
                    test_settings.tracking_enabled,
                    test_settings.pose_enabled,
                )

                rgb = cv2.cvtColor(processed, cv2.COLOR_BGR2RGB)
                height, width = rgb.shape[:2]
                image = QImage(
                    rgb.data,
                    width,
                    height,
                    int(rgb.strides[0]),
                    QImage.Format.Format_RGB888,
                ).copy()
                self.frame_ready.emit(image, state, confidence)

                finished_footage = self.footage_recorder.update(
                    frame,
                    state,
                    event_started=event is not None,
                    source_fps=fps,
                )
                if finished_footage is not None:
                    self.footage_saved.emit(str(finished_footage))

                if event is not None:
                    event_name, event_confidence, severity = event
                    self.event_detected.emit(event_name, event_confidence, severity)

                next_frame_time += frame_interval
                delay = next_frame_time - time.monotonic()
                if delay > 0:
                    self.msleep(max(1, int(delay * 1000)))
                elif delay < -frame_interval * 4:
                    next_frame_time = time.monotonic()

            if self.isInterruptionRequested():
                self.status_changed.emit("STOPPED")
            else:
                self.status_changed.emit("FINISHED")
        except Exception as error:
            self.status_changed.emit(f"ERROR — {error}")
        finally:
            finished_footage = self.footage_recorder.stop()
            if finished_footage is not None:
                self.footage_saved.emit(str(finished_footage))
            if capture is not None:
                capture.release()


@dataclass
class CameraSession:
    camera: CameraConfig
    mailbox: LatestFrameMailbox
    options: RuntimeOptions
    capture_thread: CameraCaptureThread
    analysis_thread: FrameAnalysisThread
    preview_thread: "PreviewThread | None" = None

    def threads(self):
        return tuple(t for t in (self.capture_thread, self.analysis_thread, self.preview_thread) if t is not None)

    def running(self) -> bool:
        return any(t.isRunning() for t in self.threads())

    def stop(self) -> None:
        self.mailbox.close()
        for thread in self.threads():
            thread.requestInterruption()


class CameraManager(QObject):
    camera_status_changed = Signal(str, str, str)
    camera_stats_changed = Signal(str, float, str)
    frame_ready = Signal(str, QImage, str, object)
    snapshot_ready = Signal(str, bytes)
    model_status_changed = Signal(str, str, str)
    event_detected = Signal(str, str, float, str)
    footage_saved = Signal(str, str)

    def __init__(
        self,
        vault: CredentialVault,
        footage_dir=None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.vault = vault
        self.footage_dir = footage_dir
        self._sessions: dict[str, CameraSession] = {}
        self._retiring: list[CameraSession] = []
        self._settings = AppSettings()
        self._shutting_down = False
        # Headless server: nobody watches live frames, so skip rendering them.
        self.default_preview = True
        self._purge_timer = QTimer(self)
        self._purge_timer.setInterval(1000)
        self._purge_timer.timeout.connect(self._purge_finished_sessions)
        self._purge_timer.start()

    def start_camera(self, camera: CameraConfig) -> None:
        if self._shutting_down:
            raise RuntimeError("camera manager is shutting down")
        self.stop_camera(camera.camera_id)
        try:
            credentials = self.vault.load(camera.camera_id)
        except Exception:
            self.camera_status_changed.emit(
                camera.camera_id,
                "ERROR",
                "Could not read this camera's credentials from the operating-system credential vault.",
            )
            return
        mailbox = LatestFrameMailbox()
        options = RuntimeOptions(
            self._settings, camera.ai_enabled, camera.threshold_offset,
            camera.quiet_start, camera.quiet_end, camera.pre_roll_seconds, camera.post_roll_seconds,
        )
        options.set_preview_enabled(self.default_preview)
        capture = CameraCaptureThread(camera, credentials, mailbox, options)
        analysis = FrameAnalysisThread(mailbox, options, self.footage_dir, external_preview=True)
        preview = PreviewThread(mailbox, options, analysis)

        capture.status_changed.connect(
            lambda status, message, camera_id=camera.camera_id:
            self.camera_status_changed.emit(camera_id, status, message)
        )
        capture.stats_updated.connect(
            lambda fps, resolution, camera_id=camera.camera_id:
            self.camera_stats_changed.emit(camera_id, fps, resolution)
        )
        for source in (analysis, preview):
            source.frame_ready.connect(
                lambda image, state, confidence, camera_id=camera.camera_id:
                self.frame_ready.emit(camera_id, image, state, confidence)
            )
        analysis.snapshot_ready.connect(
            lambda jpeg, camera_id=camera.camera_id:
            self.snapshot_ready.emit(camera_id, jpeg)
        )
        analysis.model_status.connect(
            lambda component, message, camera_id=camera.camera_id:
            self.model_status_changed.emit(camera_id, component, message)
        )
        analysis.event_detected.connect(
            lambda event, confidence, severity, camera_id=camera.camera_id:
            self.event_detected.emit(camera_id, event, confidence, severity)
        )
        analysis.footage_saved.connect(
            lambda path, camera_id=camera.camera_id:
            self.footage_saved.emit(camera_id, path)
        )

        session = CameraSession(camera, mailbox, options, capture, analysis, preview)
        self._sessions[camera.camera_id] = session
        analysis.start()
        preview.start()
        capture.start()

    def stop_camera(self, camera_id: str) -> None:
        session = self._sessions.pop(camera_id, None)
        if session is None:
            return
        session.stop()
        self._retiring.append(session)

    def set_settings(self, settings: AppSettings) -> None:
        self._settings = settings
        for session in self._sessions.values():
            session.options.update_settings(settings)


    def set_camera_snapshot(self, camera_id: str, enabled: bool) -> None:
        """Enable JPEG previews only while a remote viewer watches."""
        session = self._sessions.get(camera_id)
        if session is not None:
            session.options.set_snapshot_enabled(enabled)

    def set_camera_snapshot_rate(self, camera_id: str, fps: float) -> None:
        """Adjust JPEG preview rate for a selected full live view."""
        session = self._sessions.get(camera_id)
        if session is not None:
            session.options.set_snapshot_fps(fps)

    def set_camera_ai(self, camera_id: str, enabled: bool) -> None:
        session = self._sessions.get(camera_id)
        if session is not None:
            session.options.update_ai_enabled(enabled)

    def set_camera_threshold_offset(self, camera_id: str, offset: float) -> None:
        session = self._sessions.get(camera_id)
        if session is not None:
            session.options.update_threshold_offset(offset)

    def set_camera_tuning(
        self, camera_id: str, quiet_start: str, quiet_end: str, pre_roll_seconds: float, post_roll_seconds: float
    ) -> None:
        session = self._sessions.get(camera_id)
        if session is not None:
            session.options.update_tuning(quiet_start, quiet_end, pre_roll_seconds, post_roll_seconds)

    def reconnect(self, camera_id: str, camera: CameraConfig | None = None) -> None:
        if self._shutting_down:
            return
        session = self._sessions.get(camera_id)
        if session is None:
            if camera is not None:
                self.start_camera(camera)
            return
        session.stop()
        self._retiring.append(session)
        self._sessions.pop(camera_id, None)
        if camera is not None:
            QTimer.singleShot(
                100,
                lambda: self._start_after_stop(camera, session),
            )

    def stop_all(self, timeout_ms: int = 10000) -> None:
        """Stop camera threads and fail visibly if any thread misses its deadline.

        Unlike the previous unbounded second wait, shutdown now has a finite
        deadline. References to unfinished sessions are retained so a caller
        can retry cleanup instead of losing track of live QThreads.
        """
        self._shutting_down = True
        self._purge_timer.stop()
        sessions_by_id = {
            id(session): session
            for session in (*self._sessions.values(), *self._retiring)
        }
        sessions = list(sessions_by_id.values())
        self._sessions.clear()

        for session in sessions:
            session.stop()

        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        unfinished: list[str] = []
        for session in sessions:
            for thread in session.threads():
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                if thread.isRunning() and not thread.wait(remaining_ms):
                    unfinished.append(thread.objectName() or thread.metaObject().className())

        self._retiring = [
            session for session in sessions
            if session.running()
        ]
        if unfinished:
            raise TimeoutError(
                "Camera workers did not stop before shutdown deadline: "
                + ", ".join(unfinished)
            )

    def _purge_finished_sessions(self) -> None:
        self._retiring = [
            session
            for session in self._retiring
            if session.running()
        ]

    def _start_after_stop(
        self,
        camera: CameraConfig,
        previous_session: CameraSession,
    ) -> None:
        if self._shutting_down:
            return
        if previous_session.running():
            QTimer.singleShot(
                250,
                lambda: self._start_after_stop(camera, previous_session),
            )
            return
        self.start_camera(camera)