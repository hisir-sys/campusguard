# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from dataclasses import replace
from pathlib import Path
import threading

from PySide6.QtGui import QAction, QGuiApplication, QKeySequence, QPixmap
from PySide6.QtCore import QEvent, QEasingCurve, QPropertyAnimation, QRect, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsBlurEffect,
    QHBoxLayout,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from campusguard import system_health
from campusguard import model_auto
from campusguard.alert_policy import decide
from campusguard.camera_notices import OPERATOR_STOP_MESSAGE, describe_problems, is_problem

from campusguard.footage import clear_footage
from campusguard.credentials import CredentialVault
from campusguard.engine.hardware import detect_hardware, recommended_camera_limit
from campusguard.false_alarm_tuner import FALSE_STATUSES, AutoTuneCooldown, suggest_offset
from campusguard.health_watch import HealthWatch
from campusguard.notify import (
    AlertDispatcher,
    AlertInfo,
    AlertPlan,
    format_message,
    parse_building_numbers,
    parse_numbers,
    whatsapp_link,
)
from campusguard.settings import (
    AppSettings,
    CameraConfig,
    CameraCredentials,
    CameraStats,
)
from campusguard.storage import Repository
from campusguard.ui.local_test import LocalVideoTestDialog
from campusguard.ui.cameras_v3 import CamerasPage
from campusguard.ui.common import apply_theme, make_card
from campusguard.ui.dashboard_v3 import DashboardPage
from campusguard.ui.services_v3 import ServicesPage
from campusguard.ui.shell_v3 import CommandPalette, HeaderBar
from campusguard.ui.glass_nav import BackdropWidget
from campusguard.ui.command_search import Command
from campusguard.ui.sidebar import COMPACT_WIDTH, Sidebar
from campusguard.ui.title_bar import TitleBar
from campusguard.ui.alerts_v3 import AlertsPage
from campusguard.ui.footage_player import FootagePlayerDialog
from campusguard.ui.incidents_v3 import IncidentsPage
from campusguard.ui.icons import set_icon_theme
from campusguard.ui.screen_fit import compute_fit
from campusguard.ui.settings_page import SettingsPage
from campusguard.ui.server_viewer import ServerViewerPage
from campusguard.server.client import RemoteServerClient
from campusguard.ui.floor_map import FloorMapPage
from campusguard.ui.notify import ToastStack
from campusguard.ui.severity_alert import FightAlert
from campusguard.ui.theme import get_palette, rgba


class CredentialVaultUnavailable(Exception):
    """The operating-system credential vault could not store a camera's credentials."""


class InAppOverlay(QFrame):
    confirmed = Signal()
    closed = Signal()
    footage_requested = Signal(str)
    incidents_requested = Signal(str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("inAppOverlay")
        palette = get_palette()

        self.setStyleSheet(
            f"""
            QFrame#inAppOverlay {{
                background: {rgba("#000000" if palette.name == "dark" else "#667085", 88 if palette.name == "dark" else 34)};
                border: none;
            }}
            QFrame#inAppPanel {{
                background: {rgba(palette.glass, 250)};
                border: 1px solid {rgba(palette.line, min(110, int(palette.line_alpha * 3.2)))};
                border-radius: 30px;
            }}
            QLabel#overlayTitle {{
                font-size: 16pt;
                font-weight: 600;
                background: transparent;
            }}
            QLabel#overlayBody {{
                font-size: 10pt;
                line-height: 1.4;
                background: transparent;
            }}
            QLabel#overlayClose {{
                background: {rgba(palette.veil, min(255, palette.veil_alpha * 2))};
                border: 1px solid {rgba(palette.line, palette.line_alpha)};
                border-radius: 15px;
                font-size: 14pt;
            }}
            QLabel#overlayClose:hover {{
                background: {rgba(palette.veil, min(255, palette.veil_alpha * 3))};
            }}
            QLabel#cameraViewport {{
                background: {rgba(palette.bg0, 245)};
                border: 1px solid {rgba(palette.line, palette.line_alpha)};
                border-radius: 18px;
            }}
            """        )
        self._panel = QFrame(self)
        self._panel.setObjectName("inAppPanel")
        self._panel.setMinimumWidth(480)
        self._panel.setMaximumWidth(760)
        self._panel.setMinimumHeight(0)
        self._panel.setMaximumHeight(620)

        self._title = QLabel()
        self._title.setObjectName("overlayTitle")

        self._body = QLabel()
        self._body.setObjectName("overlayBody")
        self._body.setWordWrap(True)

        self._close = QPushButton("×")
        self._close.setObjectName("overlayClose")
        self._close.setFixedSize(32, 32)
        self._close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._close.clicked.connect(self._close_overlay)
        self._blur_effects = []
        self._panel_animation = QPropertyAnimation(self._panel, b"geometry", self)
        self._panel_animation.setDuration(210)
        self._panel_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, True)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            # An application-wide filter must not outlive this widget, or Qt keeps
            # delivering events to a deleted object while the interpreter shuts down.
            app.aboutToQuit.connect(self.release_event_filter)

        self._content = QVBoxLayout(self._panel)
        self._content.setContentsMargins(24, 20, 24, 22)
        self._content.setSpacing(12)

        header = QHBoxLayout()
        header.addWidget(self._title, 1)
        header.addWidget(self._close)
        self._content.addLayout(header)

        self._body_widget = QWidget()
        self._body_layout = QVBoxLayout(self._body_widget)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        self._body_layout.setSpacing(12)
        self._content.addWidget(self._body_widget, 1)

        self._confirm_callback = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()

    def _blur_background(self, enabled: bool) -> None:
        window = self.window()
        self._clear_blur()
        if not enabled:
            return
        for name in ("stack", "top_bar"):
            widget = getattr(window, name, None)
            if isinstance(widget, QWidget):
                effect = QGraphicsBlurEffect(widget)
                effect.setBlurRadius(18)
                widget.setGraphicsEffect(effect)
                self._blur_effects.append((widget, effect))

    def _clear_blur(self) -> None:
        for widget, effect in self._blur_effects:
            if widget.graphicsEffect() is effect:
                widget.setGraphicsEffect(None)
            # QGraphicsEffect ownership is transferred to the widget by
            # setGraphicsEffect(). Clearing it can destroy the effect immediately,
            # so never call deleteLater() on the old Python wrapper here.
        self._blur_effects.clear()

    def _close_overlay(self) -> None:
        # Centralize every dismissal path. A live camera popup must clear the
        # camera-view state at the same moment the glass layer disappears.
        self._confirm_callback = None
        self._panel_animation.stop()
        self._clear_blur()
        self.hide()
        self.clearFocus()
        self.closed.emit()
        self.update()

    def mousePressEvent(self, event) -> None:
        if not self._panel.geometry().contains(event.position().toPoint()):
            self._close_overlay()
            event.accept()
            return
        super().mousePressEvent(event)

    def retint(self) -> None:
        """Refresh overlay surfaces after a light/dark theme change."""
        palette = get_palette()
        self.setStyleSheet(
            f"""
            QFrame#inAppOverlay {{
                background: {rgba("#000000" if palette.name == "dark" else "#667085", 88 if palette.name == "dark" else 34)};
                border: none;
            }}
            QFrame#inAppPanel {{
                background: {rgba(palette.glass, 250)};
                border: 1px solid {rgba(palette.line, min(110, int(palette.line_alpha * 3.2)))};
                border-radius: 30px;
            }}
            QLabel#overlayTitle {{
                font-size: 16pt;
                font-weight: 600;
                background: transparent;
            }}
            QLabel#overlayBody {{
                font-size: 10pt;
                line-height: 1.4;
                background: transparent;
            }}
            QLabel#overlayClose {{
                background: {rgba(palette.veil, min(255, palette.veil_alpha * 2))};
                border: 1px solid {rgba(palette.line, palette.line_alpha)};
                border-radius: 15px;
                font-size: 14pt;
            }}
            QLabel#overlayClose:hover {{
                background: {rgba(palette.veil, min(255, palette.veil_alpha * 3))};
            }}
            QLabel#cameraViewport {{
                background: {rgba(palette.bg0, 245)};
                border: 1px solid {rgba(palette.line, palette.line_alpha)};
                border-radius: 18px;
            }}
            """
        )
        self.update()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._close_overlay()
            event.accept()
            return
        super().keyPressEvent(event)

    def release_event_filter(self) -> None:
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if self.isVisible():
                self._close_overlay()
                return True
        if event.type() == QEvent.Type.MouseButtonPress and self.isVisible():
            try:
                point = event.globalPosition().toPoint()
                local = self.mapFromGlobal(point)
                if not self._panel.geometry().contains(local):
                    self._close_overlay()
                    # The click that dismissed the glass layer must NOT be
                    # replayed into the dashboard underneath it. Otherwise a
                    # camera-card click can immediately reopen the camera.
                    return True
            except AttributeError:
                pass
        # QObject's default filter never consumes an event. Returning here directly
        # avoids PySide re-entering this override while the interpreter shuts down.
        return False

    def hideEvent(self, event) -> None:
        self._confirm_callback = None
        self._clear_blur()
        super().hideEvent(event)
    def _clear_body(self) -> None:
        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                if widget is self._body:
                    self._body.setVisible(False)
                else:
                    widget.deleteLater()

            child_layout = item.layout()
            if child_layout is not None:
                while child_layout.count():
                    child_item = child_layout.takeAt(0)
                    child_widget = child_item.widget()
                    if child_widget is not None:
                        child_widget.deleteLater()

    def _center(self) -> None:
        self._panel.adjustSize()
        width = min(760, max(480, self._panel.sizeHint().width()))
        height = min(620, max(0, self._panel.sizeHint().height()))
        self._panel.resize(width, height)
        self._panel.move(
            max(18, (self.width() - self._panel.width()) // 2),
            max(18, (self.height() - self._panel.height()) // 2),
        )

    def _present(self) -> None:
        self.show()
        self.raise_()
        self._center()
        target = QRect(self._panel.geometry())
        start = QRect(target)
        start.setWidth(max(240, int(target.width() * 0.965)))
        start.setHeight(max(220, int(target.height() * 0.965)))
        start.moveCenter(target.center())
        self._panel_animation.stop()
        self._panel.setGeometry(start)
        self._panel_animation.setStartValue(start)
        self._panel_animation.setEndValue(target)
        self._panel_animation.start()

    def show_confirmation(self, title: str, message: str, callback) -> None:
        self._confirm_callback = callback
        self._clear_body()
        self._title.setText(title)
        self._body.setText(message)
        self._body.setVisible(True)
        self._body_layout.addWidget(self._body)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setProperty("secondaryButton", True)
        cancel.clicked.connect(self._close_overlay)
        confirm = QPushButton("Confirm")
        confirm.setProperty("danger", True)
        confirm.clicked.connect(self._confirm)
        buttons.addWidget(cancel)
        buttons.addWidget(confirm)
        self._body_layout.addLayout(buttons)

        self._panel.setMinimumWidth(480)
        self._panel.setMaximumWidth(760)
        self._panel.setMinimumHeight(0)
        self._panel.setMaximumHeight(360)
        self._blur_background(True)
        self.show()
        self.raise_()
        self._center()

    def _confirm(self) -> None:
        callback = self._confirm_callback
        self._confirm_callback = None
        self._clear_blur()
        self.hide()
        if callback is not None:
            callback()
        self.confirmed.emit()


    def _submit_text(self, field: QLineEdit, callback) -> None:
        value = field.text().strip()
        if not value:
            return
        self._clear_blur()
        self.hide()
        callback(value)
    def show_notice(self, title: str, message: str) -> None:
        self._clear_body()
        self._title.setText(title)
        self._body.setText(message)
        self._body.setVisible(True)
        self._body_layout.addWidget(self._body)
        close = QPushButton("Close")
        close.setProperty("secondaryButton", True)
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.clicked.connect(self._close_overlay)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        self._body_layout.addLayout(row)
        self._panel.setMinimumWidth(480)
        self._panel.setMaximumWidth(760)
        self._panel.setMinimumHeight(0)
        self._panel.setMaximumHeight(390)
        self._blur_background(True)
        self.show()
        self.raise_()
        self._center()
    def show_camera(self, camera: CameraConfig, image=None, stats: CameraStats | None = None) -> None:
        self._clear_body()
        self._title.setText(camera.name)
        self._body.setVisible(False)

        viewport = QLabel("Waiting for camera frames")
        viewport.setObjectName("cameraViewport")
        viewport.setAlignment(Qt.AlignmentFlag.AlignCenter)
        viewport.setMinimumHeight(390)
        viewport.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._body_layout.addWidget(viewport, 1)

        info = QLabel()
        info.setProperty("muted", True)
        self._body_layout.addWidget(info)

        footage = QPushButton("Saved footage")
        footage.setProperty("secondaryButton", True)
        footage.setToolTip("Open the latest saved incident clip for this camera")
        footage.clicked.connect(lambda _checked=False, camera_id=camera.camera_id:
                                 self.footage_requested.emit(camera_id))
        incidents = QPushButton("Camera incidents")
        incidents.setProperty("secondaryButton", True)
        incidents.clicked.connect(lambda _checked=False, camera_id=camera.camera_id:
                                   self.incidents_requested.emit(camera_id))
        close = QPushButton("Close")
        close.setProperty("primary", True)
        close.clicked.connect(self._close_overlay)
        row = QHBoxLayout()
        row.addWidget(footage)
        row.addWidget(incidents)
        row.addStretch(1)
        row.addWidget(close)
        self._body_layout.addLayout(row)

        self._panel.setFixedSize(1000, 660)
        self._camera_viewport = viewport
        self._camera_info = info
        self._camera = camera
        self._camera_stats = stats or CameraStats()
        if image is not None:
            self.set_camera_frame(image, "LIVE", None)
        else:
            self._render_camera_info()
        self._blur_background(True)
        self.setGeometry(self.parentWidget().rect())
        self._present()
        self.activateWindow()

    def set_camera_frame(self, image, state: str, confidence: float | None) -> None:
        if not hasattr(self, "_camera_viewport") or not self.isVisible():
            return
        pixmap = QPixmap.fromImage(image)
        self._camera_viewport.setPixmap(
            pixmap.scaled(
                self._camera_viewport.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        suffix = f"   Confidence: {confidence:.0%}" if confidence is not None else ""
        fps = f"{self._camera_stats.fps:.1f}" if self._camera_stats.fps is not None else "N/A"
        resolution = self._camera_stats.resolution or "N/A"
        self._camera_info.setText(f"{state}   ·   FPS: {fps}   ·   Resolution: {resolution}{suffix}")

    def set_camera_stats(self, stats: CameraStats) -> None:
        if not hasattr(self, "_camera_info") or not self.isVisible():
            return
        self._camera_stats = stats
        self._render_camera_info()

    def _render_camera_info(self) -> None:
        status = self._camera_stats.status or "CONNECTING"
        if status != "LIVE":
            self._camera_viewport.clear()
            self._camera_viewport.setText(self._camera_stats.message or "Waiting for camera frames")
        fps = f"{self._camera_stats.fps:.1f}" if self._camera_stats.fps is not None else "N/A"
        resolution = self._camera_stats.resolution or "N/A"
        self._camera_info.setText(f"{status}   ·   FPS: {fps}   ·   Resolution: {resolution}")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.isVisible():
            self._center()

class MainWindow(QMainWindow):
    logout_requested = Signal()
    update_check_requested = Signal()
    rollback_requested = Signal()
    closed = Signal()
    _GUTTER = 5  # invisible resize border around the frameless window

    def __init__(self, account_email: str | None = None) -> None:
        super().__init__()
        self.setWindowTitle("Retra — Security Operations")
        self.setWindowIcon(QApplication.windowIcon())
        self._custom_frame = os.environ.get("CAMPUSGUARD_NATIVE_TITLEBAR", "") != "1"
        if self._custom_frame:
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
            self.setMouseTracking(True)
            self.setContentsMargins(self._GUTTER, self._GUTTER, self._GUTTER, self._GUTTER)
        self._fit_to_screen()

        self.repository = Repository()
        self.vault = CredentialVault()
        self.settings = self.repository.get_settings()
        self.cameras: dict[str, CameraConfig] = {
            camera.camera_id: camera for camera in self.repository.list_cameras()
        }
        self.camera_stats: dict[str, CameraStats] = {
            camera_id: CameraStats() for camera_id in self.cameras
        }
        self.model_statuses: dict[str, dict[str, str]] = {}
        self._previous_camera_status: dict[str, str] = {}
        # One combined notice for camera problems (see campusguard/camera_notices.py): cameras that
        # currently have a problem, and the ones not announced yet. Retries never re-announce.
        self._camera_problems: dict[str, str] = {}
        self._camera_unannounced: set[str] = set()
        self._camera_notice_timer = QTimer(self)
        self._camera_notice_timer.setSingleShot(True)
        self._camera_notice_timer.setInterval(900)
        self._camera_notice_timer.timeout.connect(self._announce_camera_problems)
        self._camera_view_camera_id: str | None = None
        self.operator_name: str | None = account_email or None
        self._pending_footage_incidents: dict[str, str] = {}
        self._alert_infos: dict[str, AlertInfo] = {}
        self._dispatcher = AlertDispatcher(
            log=lambda kind, msg: self.repository.add_notification(kind, msg)
        )
        self._camera_engine_thread: threading.Thread | None = None
        self._camera_footage_viewer: FootagePlayerDialog | None = None

        # Pick the icon/palette theme before any widget is built so nothing flashes.
        set_icon_theme(self.settings.theme)

        # CameraManager imports PyTorch/Ultralytics. Keep that heavy AI stack out
        # of initial window construction so the desktop UI appears immediately.
        self.camera_manager = None
        self._auto_tune = AutoTuneCooldown()
        self._camera_engine_module = None
        self._camera_engine_error = None
        self._camera_engine_importing = self.settings.connection_mode == "local"
        self._build_ui()
        apply_theme(self, self.settings.theme)
        self.top_bar.set_theme(self.settings.theme)

        try:
            self.settings_page.set_server_token(self.vault.load_server_token())
        except Exception:
            self.settings_page.set_connection_test_result(
                "Windows Credential Manager is unavailable; the server token could not be loaded.", False
            )
        self._sync_cameras()
        self.dashboard.update_model_configuration(self.settings)
        self._update_operator_button()
        self.navigate("server-viewer" if self.settings.connection_mode == "server" else "dashboard")
        self._update_alert_badge()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1500)
        self._refresh_timer.timeout.connect(self._refresh_pages)
        self._refresh_timer.start()

        # System health: disk space, GPU and camera problems, checked every minute.
        self._health_notified: dict[str, float] = {}
        self._health_watch = HealthWatch(
            offline_after_seconds=self.settings.health_offline_minutes * 60.0,
            min_free_gb=self.settings.health_min_disk_gb,
        )
        self._started_at = time.time()
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(60_000)
        self._health_timer.timeout.connect(self._check_system_health)
        self._health_timer.start()
        QTimer.singleShot(4000, self._check_system_health)
        self.settings_page.export_report_requested.connect(self._export_report)
        self.settings_page.trend_report_requested.connect(self._export_trend_report)
        self.settings_page.set_pin_requested.connect(self._set_evidence_pin)

        # Do not start camera/model workers inside the window constructor.
        # Starting them after the event loop begins guarantees the Dashboard
        # can render immediately, even when a camera or AI model takes time
        # to initialize.
        if self.settings.connection_mode == "local":
            self._begin_camera_engine_import()
            QTimer.singleShot(5000, self._start_cloud_sync)
            QTimer.singleShot(30000, self._run_retention)
            self._retention_timer = QTimer(self)
            self._retention_timer.setInterval(6 * 60 * 60 * 1000)
            self._retention_timer.timeout.connect(self._run_retention)
            self._retention_timer.start()

        self._add_shortcut("Ctrl+1", lambda: self.navigate("dashboard"))
        self._add_shortcut("Ctrl+2", lambda: self.navigate("cameras"))
        self._add_shortcut("Ctrl+3", lambda: self.navigate("incidents"))
        self._add_shortcut("Ctrl+4", lambda: self.navigate("alerts"))
        self._add_shortcut("Ctrl+5", lambda: self.navigate("settings"))
        self._add_shortcut("Ctrl+K", self.open_palette)
        self._apply_runtime_settings()
        self.navigate(self.settings.start_page)

    def _begin_camera_engine_import(self) -> None:
        """Import the heavy AI stack off the Qt UI thread."""
        def load_module() -> None:
            try:
                from campusguard import camera_runtime
                self._camera_engine_module = camera_runtime
            except Exception as error:
                self._camera_engine_error = error
            finally:
                self._camera_engine_importing = False

        self._camera_engine_thread = threading.Thread(
            target=load_module,
            name="Retra-AI-Import",
            daemon=True,
        )
        self._camera_engine_thread.start()
        self._camera_engine_poll = QTimer(self)
        self._camera_engine_poll.setInterval(50)
        self._camera_engine_poll.timeout.connect(self._finish_camera_engine_import)
        self._camera_engine_poll.start()

    def _finish_camera_engine_import(self) -> None:
        if self._camera_engine_importing or getattr(self, "_closing", False):
            return
        self._camera_engine_poll.stop()
        if self.settings.connection_mode == "server":
            return

        if self._camera_engine_error is not None:
            error = self._camera_engine_error
            self._toast(f"AI engine initialization failed: {error}", 12000)
            for camera in self.cameras.values():
                self._set_camera_status(
                    camera.camera_id,
                    "ERROR",
                    f"AI engine unavailable: {error}",
                )
            return

        try:
            CameraManager = self._camera_engine_module.CameraManager
            self.camera_manager = CameraManager(
                self.vault,
                self.repository.footage_dir,
                self,
            )
            self.camera_manager.set_settings(self.settings)
            self._connect_camera_manager()
            self._start_cameras()
        except Exception as error:
            self._toast(f"AI engine initialization failed: {error}", 12000)
            for camera in self.cameras.values():
                self._set_camera_status(
                    camera.camera_id,
                    "ERROR",
                    f"AI engine unavailable: {error}",
                )

    def _tell_auto_model_camera_count(self) -> None:
        """The "Auto" detection model sizes its choice to the number of cameras being analysed."""
        model_auto.set_camera_count(sum(1 for camera in self.cameras.values() if camera.ai_enabled))

    def _start_cameras(self) -> None:
        if self.camera_manager is None:
            return
        self._tell_auto_model_camera_count()
        for camera in self.cameras.values():
            try:
                self.camera_manager.start_camera(camera)
            except Exception as error:
                self._set_camera_status(
                    camera.camera_id,
                    "ERROR",
                    f"Camera could not start: {error}",
                )

    def _add_shortcut(self, sequence: str, callback) -> None:
        action = QAction(self)
        action.setShortcut(QKeySequence(sequence))
        action.triggered.connect(lambda _checked=False: callback())
        self.addAction(action)

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = BackdropWidget()
        central.setObjectName("centralContent")

        outer = QHBoxLayout(central)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(12)

        # Left operations rail. It stays visually quiet when collapsed and
        # expands on hover so the workspace remains the hero.
        # The sidebar floats above the workspace: a fixed placeholder keeps
        # the page layout still while the rail expands over it on hover.
        self.top_bar = Sidebar(central)
        self._nav_placeholder = QWidget()
        self._nav_placeholder.setFixedWidth(COMPACT_WIDTH)
        outer.addWidget(self._nav_placeholder, 0)

        workspace = QVBoxLayout()
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(10)

        self.header = HeaderBar()
        workspace.addWidget(self.header, 0)

        self.stack = QStackedWidget()
        self.stack.setObjectName("workspaceStack")

        self.dashboard = DashboardPage(self.repository)
        self.camera_page = CamerasPage()
        self.camera_page.credentials_provider = self._load_camera_credentials
        self.floor_map_page = FloorMapPage(self.repository)
        self.floor_map_page.camera_requested.connect(self.open_camera)
        self.incidents_page = IncidentsPage(self.repository)
        self.alerts_page = AlertsPage(self.repository)
        self.settings_page = SettingsPage(self.settings)
        self.server_viewer_page = ServerViewerPage(self._remote_client, peer_tokens=self.vault)
        self.info_pages = self._build_information_pages()

        self._pages = {
            "dashboard": self.dashboard,
            "cameras": self.camera_page,
            "floor-map": self.floor_map_page,
            "incidents": self.incidents_page,
            "alerts": self.alerts_page,
            "settings": self.settings_page,
            "server-viewer": self.server_viewer_page,
            **self.info_pages,
        }

        for page in self._pages.values():
            self.stack.addWidget(page)

        workspace.addWidget(self.stack, 1)

        outer.addLayout(workspace, 1)

        self.setCentralWidget(central)
        if self._custom_frame:
            self.title_bar = TitleBar(self)
            self.setMenuWidget(self.title_bar)
        self.palette_overlay = CommandPalette(central)
        self._in_app_overlay = InAppOverlay(central)
        self._in_app_overlay.closed.connect(self._on_overlay_closed)
        self._in_app_overlay.footage_requested.connect(self.open_camera_footage)
        self._in_app_overlay.incidents_requested.connect(self.open_camera_incidents)
        self._in_app_overlay.hide()
        self._severity_alert = FightAlert(central)
        self._severity_alert.view_requested.connect(self._view_alert_incident)
        self._toasts = ToastStack(central)
        # This app uses the floating navigation dock instead of a status bar.
        # Hiding the empty QMainWindow status bar removes the full-width gray
        # strip that could appear beneath/behind the dock.
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().hide()
        self._connect_pages()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_in_app_overlay"):
            self._in_app_overlay.setGeometry(self.centralWidget().rect())
        if hasattr(self, "palette_overlay"):
            self.palette_overlay.setGeometry(self.centralWidget().rect())
        if hasattr(self, "_severity_alert") and self._severity_alert.isVisible():
            self._severity_alert.setGeometry(self.centralWidget().rect())
        if hasattr(self, "_toasts"):
            self._toasts.reposition()
        self._position_bottom_bar()

    def _toast(self, message: str, ms: int = 4000, undo=None) -> None:
        """Show a v3 toast. (The window has no status bar, so every notice goes here.)"""
        lowered = message.lower()
        bad = any(word in lowered for word in ("could not", "failed", "not approved", "no longer", "unavailable"))
        self._toasts.show_toast(message, undo=undo, tone="bad" if bad else "", ms=max(3000, min(ms, 8000)))

    def _position_bottom_bar(self) -> None:
        """Keep the floating sidebar docked to the left edge, above the pages."""
        if hasattr(self, "top_bar"):
            central = self.centralWidget()
            if central is None:
                return
            self.top_bar.move(12, 12)
            self.top_bar.setFixedHeight(max(200, central.height() - 24))
            self.top_bar.raise_()

    # ------------------------------------------------------------------
    # Long-form technical information pages
    # ------------------------------------------------------------------
    def _build_information_pages(self) -> dict[str, QWidget]:
        return {
            "services": self._make_services_v3(),
            "about": self._make_about_page(),
            "tools": self._make_tools_page(),
            "how-it-works": self._make_how_it_works_page(),
        }

    @staticmethod
    def _info_scroll(content: QWidget) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        scroll.viewport().setAutoFillBackground(False)
        content.setMinimumWidth(0)
        content.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        scroll.setWidget(content)
        return scroll

    @staticmethod
    def _section_header(title: str, description: str) -> QWidget:
        box = QWidget()
        box.setVisible(False)  # the window header (HeaderBar) already shows this page's title
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_label.setStyleSheet("font-size: 21pt; font-weight: 600; letter-spacing: -0.15px;")
        description_label = QLabel(description)
        description_label.setWordWrap(True)
        description_label.setStyleSheet("font-size: 10pt; color: palette(mid);")
        layout.addWidget(title_label)
        layout.addWidget(description_label)
        return box

    @staticmethod
    def _tech_card(title: str, subtitle: str, body: str, icon: str | None = None) -> QWidget:
        card, body_layout = make_card(title, icon=icon)
        card.setMinimumHeight(136)
        card.setMinimumWidth(0)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        subtitle_label = QLabel(subtitle)
        subtitle_label.setStyleSheet(f"font-size: 9pt; color: {get_palette().muted}; font-weight: 600;")
        subtitle_label.setWordWrap(True)
        body_label = QLabel(body)
        body_label.setWordWrap(True)
        body_layout.addWidget(subtitle_label)
        body_layout.addWidget(body_label)
        return card

    @staticmethod
    def _flow_node(number: str, title: str, detail: str) -> QWidget:
        pal = get_palette()
        node = QFrame()
        node.setObjectName("technicalFlowNode")
        # Keep the flowchart integrated with the glass UI: no bright white
        # outlines and no hard panel edge that fights the surrounding theme.
        node.setStyleSheet(
            f"QFrame#technicalFlowNode {{ "
            f"background: {pal.glass}; "
            f"border: 1px solid {rgba(pal.text, 26)}; "
            f"border-radius: 16px; }}"
        )
        layout = QHBoxLayout(node)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(16)

        badge = QFrame()
        badge.setFixedSize(38, 38)
        badge.setObjectName("flowStepBadge")
        badge.setStyleSheet(
            f"QFrame#flowStepBadge {{ "
            f"background: {pal.accent}; "
            f"border: none; border-radius: 19px; }}"
        )
        badge_layout = QVBoxLayout(badge)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        badge_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        step = QLabel(number)
        step.setAlignment(Qt.AlignmentFlag.AlignCenter)
        step.setStyleSheet(
            f"font-size: 8pt; font-weight: 600; color: {'#0E0F11' if get_palette().name == 'dark' else '#F4F4F5'}; "
            "background: transparent; border: none;"
        )
        badge_layout.addWidget(step)

        text_column = QVBoxLayout()
        text_column.setContentsMargins(0, 0, 0, 0)
        text_column.setSpacing(4)

        heading = QLabel(title)
        heading.setStyleSheet("font-size: 11pt; font-weight: 600; border: none;")
        text = QLabel(detail)
        text.setWordWrap(True)
        text.setStyleSheet(
            f"font-size: 9pt; color: {pal.muted}; border: none;"
        )

        text_column.addWidget(heading)
        text_column.addWidget(text)

        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(text_column, 1)
        return node

    @staticmethod
    def _flow_arrow() -> QWidget:
        wrapper = QWidget()
        wrapper.setFixedHeight(14)
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(38, 0, 0, 0)  # centred under the 38px step badge
        layout.setSpacing(0)

        line = QFrame()
        line.setFixedSize(2, 14)
        line.setStyleSheet(
            "background: rgba(128,130,136,0.30); border: none;"
        )
        layout.addWidget(line)
        layout.addStretch(1)
        return wrapper

    def _make_about_page(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 4, 8, 24)
        layout.setSpacing(18)
        layout.addWidget(self._section_header(
            "About Retra",
            "A local-first campus security operations application built around configured camera sources, local processing, incident review, and operator alerts.",
        ))

        card, body = make_card("System purpose", icon="shield")
        points = (
            "Retra connects external USB, RTSP, HTTP/MJPEG, and IP camera sources to one desktop operations interface.",
            "Camera acquisition, AI processing, temporal event gating, evidence recording, incident persistence, alert review, and operator controls are separated into dedicated modules.",
            "It does not perform facial recognition or identify people. Detection results are represented as camera events and tracked objects.",
        )
        for text in points:
            label = QLabel("•  " + text)
            label.setWordWrap(True)
            label.setStyleSheet("padding: 4px 0;")
            body.addWidget(label)
        layout.addWidget(card)

        row = QHBoxLayout()
        row.setSpacing(14)
        row.addWidget(self._tech_card(
            "Desktop architecture", "PySide6 UI",
            "Navigation, camera monitoring, history, alerts, settings, notifications, and the live operations workspace.",
        ), 1)
        row.addWidget(self._tech_card(
            "Local persistence", "SQLite repository",
            "Camera configuration, settings, notifications, incidents, alerts, and saved detection footage are stored locally.",
        ), 1)
        row.addWidget(self._tech_card(
            "Camera security", "OS credential vault",
            "Configured camera credentials are handled through the operating-system credential vault.",
        ), 1)
        layout.addLayout(row)

        card, body = make_card("Technical boundaries", icon="activity")
        boundaries = (
            ("Camera layer", "Reads frames and reports connection state, FPS, resolution, and runtime errors."),
            ("AI layer", "Runs the configured Stella4 XS pipeline and reports runtime model status without exposing model-file administration to operators."),
            ("Event layer", "Converts stable temporal results into one continuous incident and alert, with linked MP4 evidence."),
            ("Operations layer", "Presents live cameras, incidents, alerts, AI status, system stats, settings, and in-app evidence viewing."),
        )
        for title, detail in boundaries:
            label = QLabel(f"<b>{title}</b><br>{detail}")
            label.setWordWrap(True)
            label.setStyleSheet("padding: 5px 0;")
            body.addWidget(label)
        layout.addWidget(card)
        layout.addStretch(1)
        return self._info_scroll(content)

    def _make_services_v3(self) -> QWidget:
        page = ServicesPage()
        self.services_page = page
        page.detection_toggled.connect(lambda on: self.settings_page.detection_toggle.setChecked(on))
        page.reconnect_all_requested.connect(self._reconnect_all_cameras)
        page.clear_footage_requested.connect(self._clear_footage_storage)
        page.connection_settings_requested.connect(self._open_connection_settings)
        return page

    def _reconnect_all_cameras(self) -> None:
        for camera_id in list(self.cameras):
            self._reconnect_camera(camera_id)
        self._toast("Reconnecting every camera", 3000)

    def _open_connection_settings(self) -> None:
        self.navigate("settings")
        self.settings_page.tabs.set_current("Connection", emit=True)

    def _refresh_services(self) -> None:
        footage_dir = self.repository.footage_dir
        clips = size = 0
        try:
            for path in footage_dir.glob("*.mp4"):
                clips += 1
                size += path.stat().st_size
        except OSError:
            pass
        live = sum(1 for st in self.camera_stats.values() if st.status == "LIVE")
        self.services_page.update_state(
            self.settings.detection_enabled, live, len(self.cameras), self.settings.connection_mode,
            getattr(self.settings, "server_address", "") or "school server", clips, size / 1_048_576,
        )


    def _make_tools_page(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 4, 8, 24)
        layout.setSpacing(18)
        layout.addWidget(self._section_header(
            "Tools",
            "Technical tools for camera operations, AI configuration, diagnostics, incident review, alerts, and administration.",
        ))

        tools = (
            ("Camera Manager", "Live operations",
             "Add, test, reconnect, remove, and monitor configured external camera sources."),
            ("Stella4 XS", "Temporal detection",
             "Runs the configured fight-classification pipeline on short frame sequences."),
            ("Tracking + Pose", "Context",
             "Combines person tracking and pose information to improve attribution and operator context."),
            ("Incident History", "Evidence index",
             "Review persistent incidents with camera, confidence, severity, status, and linked footage."),
            ("Alert Console", "Response",
             "Review active alerts and open the associated saved detection footage."),
            ("Footage Storage", "MP4 evidence",
             "Keep detection clips locally and clear stored footage without deleting incident history."),
            ("System Stats", "Runtime overview",
             "View camera health, incident totals, alert state, and monitoring status in the glass dashboard panel."),
            ("AI Engine", "Inference overview",
             "View active model, pipeline stages, runtime state, confidence threshold, and compute device."),
            ("Glass Operations UI", "In-app workflow",
             "Camera viewing and confirmation actions stay inside the Retra window."),
        )

        for i in range(0, len(tools), 3):
            row = QHBoxLayout()
            row.setSpacing(14)
            for title, subtitle, detail in tools[i:i + 3]:
                row.addWidget(self._tech_card(title, subtitle, detail), 1)
            while row.count() < 3:
                spacer = QWidget()
                spacer.setSizePolicy(
                    QSizePolicy.Policy.Expanding,
                    QSizePolicy.Policy.Preferred,
                )
                row.addWidget(spacer, 1)
            layout.addLayout(row)

        card, body = make_card("Operator workflow", icon="settings")
        body.addWidget(QLabel(
            "1. Configure an external camera → 2. Test the connection → "
            "3. Confirm model availability → 4. Enable AI → 5. Monitor live state → "
            "6. Review incidents and alerts."
        ))
        layout.addWidget(card)
        layout.addStretch(1)
        return self._info_scroll(content)

    def _make_how_it_works_page(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 4, 8, 24)
        layout.setSpacing(18)
        layout.addWidget(self._section_header(
            "How It Works",
            "A detailed view of the Retra frame and sequence processing pipeline.",
        ))

        pipeline = (
            ("01", "Camera Source", "USB / RTSP / HTTP / IP",
             "A configured external camera supplies the live frames used by Retra."),
            ("02", "Frame Runtime", "OpenCV + latest-frame mailbox",
             "The runtime keeps the newest frame available so stale frames do not build an unnecessary queue."),
            ("03", "Person Detection", "YOLO",
             "People are detected and passed into tracking and contextual analysis."),
            ("04", "Tracking", "ByteTrack + stable display IDs",
             "Cross-frame association keeps the operator view coherent even when internal tracker IDs change."),
            ("05", "Pose", "YOLO Pose",
             "Pose keypoints are matched to people and drawn only when their confidence is sufficient."),
            ("06", "Temporal Clip", "16-frame sequence",
             "Stella4 XS evaluates motion over a short sequence instead of treating every frame as a separate event."),
            ("07", "Fight Gate", "4 trigger / 6 release",
             "The temporal gate suppresses isolated predictions and latches one continuous detection."),
            ("08", "Incident", "SQLite",
             "One stable event becomes one incident and one alert rather than a frame-by-frame stream of records."),
            ("09", "Footage", "Single MP4 clip",
             "The detection is recorded as one continuous video clip and linked to the incident."),
            ("10", "Operator Review", "View inside Retra",
             "The incident or alert provides a View action that opens the saved footage inside the application."),
        )
        for i, (number, title, subtitle, detail) in enumerate(pipeline):
            layout.addWidget(self._flow_node(number, title, f"{subtitle} — {detail}"))
            if i != len(pipeline) - 1:
                layout.addWidget(self._flow_arrow())

        card, body = make_card("End-to-end data flow", icon="activity")
        flow = QLabel(
            "CAMERA SOURCE  →  FRAME  →  PERSON DETECTION  →  TRACKING  →  "
            "POSE  →  TEMPORAL CLIP  →  ACTION SCORE  →  STABLE EVENT  →  "
            "INCIDENT  →  ALERT  →  OPERATOR"
        )
        flow.setWordWrap(True)
        flow.setStyleSheet("font-size: 10pt; font-weight: 600; padding: 6px 0;")
        body.addWidget(flow)
        layout.addWidget(card)

        card, body = make_card("Model behavior", icon="cpu")
        note = QLabel(
            "Stella4 XS evaluates a short temporal sequence. Stable event gating prevents isolated "
            "predictions from becoming persistent incidents. Confirmed detections are recorded as one MP4 "
            "clip and linked to the incident for operator review."
        )
        note.setWordWrap(True)
        body.addWidget(note)
        layout.addWidget(card)
        layout.addStretch(1)
        return self._info_scroll(content)

    def _connect_pages(self) -> None:
        self.header.palette_requested.connect(self.open_palette)
        self.header.incidents_requested.connect(lambda: self.navigate("incidents"))
        self.header.theme_requested.connect(self._toggle_theme)
        self.header.simulate_requested.connect(self._simulate_alert)
        self.top_bar.page_requested.connect(self.navigate)
        self.top_bar.theme_toggle_requested.connect(self._toggle_theme)
        self.top_bar.login_requested.connect(self._toggle_operator)
        self.top_bar.search_submitted.connect(self._run_global_search)
        self.top_bar.camera_selected.connect(self.open_camera)

        self.dashboard.camera_selected.connect(self.open_camera)
        self.dashboard.view_alerts_requested.connect(lambda: self.navigate("incidents"))
        self.dashboard.report_requested.connect(self._export_trend_report)
        self.dashboard.status_change_requested.connect(self._set_incident_status)
        self.camera_page.open_requested.connect(self.open_camera)
        self.camera_page.add_requested.connect(self._add_camera)
        self.camera_page.import_requested.connect(self._import_cameras)
        self.camera_page.local_test_requested.connect(self._open_local_file_test)
        self.camera_page.remove_requested.connect(self._remove_camera)
        self.camera_page.reconnect_requested.connect(self._reconnect_camera)
        self.camera_page.ai_changed.connect(self._set_camera_ai)
        self.camera_page.edit_requested.connect(self._edit_camera)
        self.dashboard.clear_notifications_requested.connect(self._clear_dashboard_notifications)
        self.incidents_page.status_change_requested.connect(self._set_incident_status)
        self.incidents_page.clear_all_requested.connect(self._clear_all_history)
        self.incidents_page.whatsapp_requested.connect(self._open_whatsapp)
        self.incidents_page.clear_footage_requested.connect(self._clear_footage_storage)
        self.incidents_page.export_requested.connect(self._export_report)
        self.alerts_page.clear_all_requested.connect(self._clear_all_history)
        self.alerts_page.channel_toggled.connect(self._set_alert_channel)
        self.alerts_page.test_alert_requested.connect(self._send_test_alert)
        self.alerts_page.phone_settings_requested.connect(self._open_phone_settings)
        self.alerts_page.review_requested.connect(self._view_alert_incident)
        self._sync_alert_channels()
        self.settings_page.settings_changed.connect(self._save_settings)
        self.settings_page.whatsapp_token_changed.connect(self._on_whatsapp_token)
        self.settings_page.test_alert_requested.connect(self._send_test_alert)
        self.settings_page.silent_report_requested.connect(self._show_silent_report)
        self.settings_page.server_connection_test_requested.connect(self._test_server_connection)
        self.settings_page.server_token_changed.connect(self._save_server_token)
        self.settings_page.update_check_requested.connect(self.update_check_requested)

    def _remote_client(self) -> RemoteServerClient:
        return RemoteServerClient(self.settings.server_address, self.vault.load_server_token(), timeout=1.0, retries=0)

    def _save_server_token(self, token: str) -> None:
        try:
            self.vault.save_server_token(token)
            self.settings_page.set_connection_test_result("Server token saved in Windows Credential Manager.", True)
        except Exception:
            self.settings_page.set_connection_test_result(
                "Could not save the token to Windows Credential Manager. Check Windows credential storage.", False
            )

    def _test_server_connection(self, address: str, token: str) -> None:
        self.settings_page.set_connection_test_result("Testing the server connection…", False)
        def work():
            return RemoteServerClient(address, token, timeout=3.0, retries=1).test_connection()
        def success(status):
            cameras = status.get("cameras", {})
            self.settings_page.set_connection_test_result(
                f"Connected to Retra server {status.get('version', '')}. Camera count: {cameras.get('total', 'unknown')}.", True
            )
        self._run_background(work, success, lambda error: self.settings_page.set_connection_test_result(str(error), False))

    def _run_background(self, operation, on_success, on_failure) -> None:
        """Run a blocking call on a worker thread and deliver the result on the UI thread."""
        from campusguard.ui.server_viewer import _ServerTask

        busy = getattr(self, "_bg_task", None)
        if busy is not None and busy.isRunning():
            return
        task = _ServerTask(operation, self)
        task.succeeded.connect(on_success)
        task.failed.connect(on_failure)
        task.finished.connect(lambda: setattr(self, "_bg_task", None))
        task.finished.connect(task.deleteLater)
        self._bg_task = task
        task.start()

    def _connect_camera_manager(self) -> None:
        self.camera_manager.camera_status_changed.connect(self._on_camera_status)
        self.camera_manager.camera_stats_changed.connect(self._on_camera_stats)
        self.camera_manager.frame_ready.connect(self._on_frame)
        self.camera_manager.model_status_changed.connect(self._on_model_status)
        self.camera_manager.event_detected.connect(self._on_event)
        self.camera_manager.footage_saved.connect(self._on_footage_saved)

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def navigate(self, page: str) -> None:
        if page not in self._pages:
            return
        self.stack.setCurrentWidget(self._pages[page])
        self.top_bar.set_active(page)
        self.header.set_page(page)
        if page == "incidents":
            self.incidents_page.refresh()
        elif page == "alerts":
            self.alerts_page.refresh()
        elif page == "cameras":
            self._sync_cameras()
        elif page == "floor-map":
            self.floor_map_page.refresh()

    def _on_overlay_closed(self) -> None:
        # Keep MainWindow camera-view state synchronized with the overlay.
        self._camera_view_camera_id = None

    def open_camera(self, camera_id: str) -> None:
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        if self._in_app_overlay.isVisible():
            self._in_app_overlay._close_overlay()
        self._camera_view_camera_id = camera_id
        self._in_app_overlay.show_camera(
            camera,
            stats=self.camera_stats.get(camera_id, CameraStats()),
        )

    def open_camera_incidents(self, camera_id: str) -> None:
        """Open the incident history filtered to the selected camera."""
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        self._in_app_overlay._close_overlay()
        self.navigate("incidents")
        self.incidents_page.search_input.setText(camera.name)
        self.incidents_page.refresh()

    def open_camera_footage(self, camera_id: str) -> None:
        """Play the newest saved incident clip belonging to the selected camera."""
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        rows = self.repository.list_incidents(limit=1000)
        matches = [
            row for row in rows
            if row.get("camera_id") == camera_id and row.get("footage_path")
            and Path(str(row["footage_path"])).is_file()
        ]
        self._in_app_overlay._close_overlay()
        if not matches:
            self._in_app_overlay.show_notice(
                "No saved footage",
                f"No saved incident footage is available for {camera.name} yet. "
                "New clips will appear here after an incident recording is completed.",
            )
            return
        latest = max(matches, key=lambda row: str(row.get("happened_at", "")))
        viewer = FootagePlayerDialog(
            str(latest["footage_path"]),
            f"{camera.name} · {latest.get('public_id', 'Incident footage')}",
            self.centralWidget(),
        )
        viewer.setGeometry(self.centralWidget().rect())
        viewer.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._camera_footage_viewer = viewer
        viewer.destroyed.connect(lambda _obj=None: setattr(self, "_camera_footage_viewer", None))
        viewer.show()
        viewer.raise_()

    # ------------------------------------------------------------------
    # Cameras
    # ------------------------------------------------------------------
    def _open_local_file_test(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select local test video",
            "",
            "Video files (*.mp4 *.avi *.mov *.mkv *.wmv *.m4v);;All files (*.*)",
        )
        if not path:
            return
        local_camera = CameraConfig(
            camera_id="LOCAL-TEST",
            name=f"Local test · {Path(path).name}",
            source_type="LOCAL FILE",
            source_address=path,
            ai_enabled=True,
            created_at="",
        )
        host = self.centralWidget()
        dialog = LocalVideoTestDialog(path, self.settings, host)
        dialog.event_detected.connect(
            lambda event, confidence, severity, camera=local_camera:
            self._on_local_test_event(camera, event, confidence, severity)
        )
        dialog.footage_saved.connect(
            lambda footage_path:
            self._on_footage_saved("LOCAL-TEST", footage_path)
        )
        dialog.setGeometry(host.rect())
        dialog.show()
        dialog.raise_()

    def _store_camera(self, values: dict) -> CameraConfig:
        """Save a camera and its credentials and register it. It is not started here.

        Raises CredentialVaultUnavailable (and saves nothing) when the credentials cannot be stored."""
        camera = self.repository.add_camera(
            values["name"],
            values["source_type"],
            values["source_address"],
            bool(values.get("ai_enabled", True)),
        )
        credentials = CameraCredentials(values.get("username", ""), values.get("password", ""))
        try:
            self.vault.save(camera.camera_id, credentials)
        except Exception as error:
            self.repository.remove_camera(camera.camera_id)
            raise CredentialVaultUnavailable from error

        group = " ".join(str(values.get("group_name", "")).split())[:40]
        offset = float(values.get("threshold_offset", 0.0) or 0.0)
        if group:
            self.repository.set_camera_group(camera.camera_id, group)
        if offset:
            self.repository.set_camera_threshold_offset(camera.camera_id, offset)
        quiet_start, quiet_end, pre, post = self.repository.set_camera_tuning(
            camera.camera_id, str(values.get("quiet_start", "")), str(values.get("quiet_end", "")),
            float(values.get("pre_roll_seconds", 0.0) or 0.0), float(values.get("post_roll_seconds", 0.0) or 0.0),
        )
        relaxed_start, relaxed_end = self.repository.set_camera_relaxed(
            camera.camera_id, str(values.get("relaxed_start", "")), str(values.get("relaxed_end", "")))
        camera = replace(
            camera, group_name=group, threshold_offset=offset,
            quiet_start=quiet_start, quiet_end=quiet_end, pre_roll_seconds=pre, post_roll_seconds=post,
            relaxed_start=relaxed_start, relaxed_end=relaxed_end,
        )
        self.cameras[camera.camera_id] = camera
        self.camera_stats[camera.camera_id] = CameraStats()
        self._previous_camera_status[camera.camera_id] = "CONNECTING"
        return camera

    def _show_vault_unavailable(self, saved: int = 0, left: int = 0) -> None:
        if saved or left:
            body = (
                f"Retra could not store camera credentials securely. {saved} camera(s) were imported "
                f"before that; the other {left} were not.\n\n"
                "Check that the Windows credential service is available, then import the rest again."
            )
        else:
            body = (
                "Retra could not store the camera credentials securely, so the camera was not saved.\n\n"
                "Check that the Windows credential service is available and try again."
            )
        self._in_app_overlay.show_notice("Credential vault unavailable", body)

    def _add_camera(self, values: dict) -> None:
        try:
            camera = self._store_camera(values)
        except CredentialVaultUnavailable:
            self._show_vault_unavailable()
            return
        if self.camera_manager is None:
            self._toast("Camera engine is still initializing; please try again in a moment.", 3000)
            return
        try:
            self.camera_manager.start_camera(camera)
        except Exception as error:
            self._set_camera_status(camera.camera_id, "ERROR", str(error))
        self.repository.add_notification(
            "camera_added",
            f"{camera.name} ({camera.camera_id}) added; connecting to external source.",
        )
        self._sync_cameras()
        self._toast(f"Added {camera.name}; connecting to the configured source.", 6000)

    def _import_cameras(self, items: list) -> None:
        """Add many cameras at once (CSV import) and report with ONE notice, not one per camera."""
        added: list[CameraConfig] = []
        failed = 0
        vault_down = False
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for position, values in enumerate(items):
                try:
                    added.append(self._store_camera(values))
                except CredentialVaultUnavailable:
                    vault_down = True  # it will fail for every camera, so stop here
                    left = len(items) - position
                    break
                except Exception:
                    failed += 1
            if self.camera_manager is not None:
                for camera in added:
                    try:
                        self.camera_manager.start_camera(camera)
                    except Exception as error:
                        self._set_camera_status(camera.camera_id, "ERROR", str(error))
            if added:
                self.repository.add_notification(
                    "camera_added", f"{len(added)} camera(s) imported from a CSV file."
                )
            self._sync_cameras()
        finally:
            QApplication.restoreOverrideCursor()
        if vault_down:
            self._show_vault_unavailable(len(added), left)
            return
        count = f"{len(added)} camera{'s' if len(added) != 1 else ''}"
        message = f"Imported {count}."
        if failed:
            message = f"Imported {count}; {failed} could not be saved."
        elif self.camera_manager is None:
            message += " They will connect once the AI engine has started."
        else:
            message += " Connecting now."
        self._toast(message, 6000)

    def _load_camera_credentials(self, camera_id: str):
        try:
            return self.vault.load(camera_id)
        except Exception:
            return None

    def _edit_camera(self, camera_id: str, values: dict) -> None:
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        credentials = CameraCredentials(values["username"], values["password"])
        previous_credentials = self._load_camera_credentials(camera_id) or CameraCredentials()
        try:
            self.vault.save(camera_id, credentials)
        except Exception:
            self._in_app_overlay.show_notice(
                "Credential vault unavailable",
                "Retra could not store the camera credentials securely, so the changes were not saved.",
            )
            return
        group = " ".join(str(values.get("group_name", "")).split())[:40]
        offset = float(values.get("threshold_offset", 0.0) or 0.0)
        connection_changed = (
            values["source_type"] != camera.source_type or values["source_address"] != camera.source_address
        )
        self.repository.update_camera(camera_id, values["name"], values["source_type"], values["source_address"])
        self.repository.set_camera_group(camera_id, group)
        self.repository.set_camera_threshold_offset(camera_id, offset)
        quiet_start, quiet_end, pre, post = self.repository.set_camera_tuning(
            camera_id, str(values.get("quiet_start", "")), str(values.get("quiet_end", "")),
            float(values.get("pre_roll_seconds", 0.0) or 0.0), float(values.get("post_roll_seconds", 0.0) or 0.0),
        )
        relaxed_start, relaxed_end = self.repository.set_camera_relaxed(
            camera_id, str(values.get("relaxed_start", "")), str(values.get("relaxed_end", "")))
        updated = replace(
            camera,
            name=values["name"],
            source_type=values["source_type"],
            source_address=values["source_address"],
            group_name=group,
            threshold_offset=offset,
            quiet_start=quiet_start, quiet_end=quiet_end, pre_roll_seconds=pre, post_roll_seconds=post,
            relaxed_start=relaxed_start, relaxed_end=relaxed_end,
        )
        self.cameras[camera_id] = updated
        if self.camera_manager is not None:
            self.camera_manager.set_camera_threshold_offset(camera_id, offset)
            self.camera_manager.set_camera_tuning(camera_id, quiet_start, quiet_end, pre, post)
            # Credentials or address may have changed, so restart the stream on the new settings.
            if connection_changed or credentials != previous_credentials:
                self._forget_camera_problem(camera_id)
                self.camera_stats[camera_id] = CameraStats(status="CONNECTING")
                self.camera_manager.reconnect(camera_id, updated)
        self._sync_cameras()
        self._toast(f"{updated.name}: changes saved.", 4000)

    def _remove_camera(self, camera_id: str) -> None:
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        self._in_app_overlay.show_confirmation(
            "Remove camera?",
            f"Remove {camera.name} ({camera.camera_id}) and its saved connection credentials?",
            lambda identifier=camera_id: self._confirm_remove_camera(identifier),
        )

    def _confirm_remove_camera(self, camera_id: str) -> None:
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        if self.camera_manager is not None:
            self.camera_manager.stop_camera(camera_id)
        self.repository.remove_camera(camera_id)
        try:
            self.vault.delete(camera_id)
        except Exception:
            self._toast(
                "Camera removed, but its saved credentials could not be deleted from the OS vault.",
                10000,
            )
        self.cameras.pop(camera_id, None)
        self.camera_stats.pop(camera_id, None)
        self._previous_camera_status.pop(camera_id, None)
        self._forget_camera_problem(camera_id)
        self.model_statuses.pop(camera_id, None)
        if self._camera_view_camera_id == camera_id:
            self._camera_view_camera_id = None
            self._in_app_overlay.hide()
        self.repository.add_notification("camera_removed", f"{camera.name} ({camera_id}) removed.")
        self._sync_cameras()

    def _reconnect_camera(self, camera_id: str) -> None:
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        self.camera_stats[camera_id] = CameraStats(status="CONNECTING")
        self._forget_camera_problem(camera_id)  # the operator asked, so a repeat failure is worth one new notice
        if self.camera_manager is None:
            self._toast("Camera engine is still initializing; please try again in a moment.", 3000)
            return
        self.camera_manager.reconnect(camera_id, camera)
        self._sync_cameras()

    def _check_system_health(self) -> None:
        """Refresh the Settings health card and raise a notification for new problems."""
        try:
            report = system_health.collect(self.repository.footage_dir)
            camera_issues = system_health.camera_problems(
                {camera_id: stats.status for camera_id, stats in self.camera_stats.items()}
            ) if self.settings.connection_mode == "local" else []
        except Exception:
            return
        self.settings_page.set_health(report, camera_issues)
        now = time.monotonic()
        for level, message in list(report.problems) + camera_issues:
            last = self._health_notified.get(message)
            if last is not None and now - last < 6 * 3600:
                continue
            self._health_notified[message] = now
            self.repository.add_notification("system_health", message)
            self._toast(message, 10000)
            self.dashboard.refresh_summary()
        self._phone_health_notices(report)

    def _phone_health_notices(self, report) -> None:
        """Tell the IT contacts (phone / ntfy) when cameras stay offline or the disk runs low."""
        if self.settings.connection_mode != "local" or time.time() - self._started_at < 120:
            return
        self._health_watch.configure(self.settings.health_offline_minutes * 60.0, self.settings.health_min_disk_gb)
        snapshot: dict[str, dict] = {}
        stopped: set[str] = set()
        for camera_id, stats in self.camera_stats.items():
            if stats.message == OPERATOR_STOP_MESSAGE:
                stopped.add(camera_id)
            live = stats.status not in ("OFFLINE", "ERROR", "CONNECTING")
            snapshot[camera_id] = {"health": "ok" if live else "offline"}
        names = {camera_id: camera.name for camera_id, camera in self.cameras.items()}
        free_gb = report.disk_free / 1024 ** 3 if report.disk_total else None
        for notice in self._health_watch.evaluate(snapshot, names, free_gb, time.monotonic(), stopped):
            self.repository.add_notification(notice.kind, notice.text)
            if self._dispatcher.can_send_notices:
                self._dispatcher.send_notice(notice.title, notice.text)

    def _export_report(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        path, _ = QFileDialog.getSaveFileName(
            self, "Export incident report", f"campusguard-incidents-{stamp}.csv", "CSV files (*.csv)"
        )
        if not path:
            return
        audit_path = str(Path(path).with_name(Path(path).stem + "-audit.csv"))
        try:
            count = self.repository.export_incidents_csv(path, audit_path)
        except OSError as error:
            self._toast(f"Could not save the report: {error}", 8000)
            return
        self._toast(f"Exported {count} incidents and the audit log to {Path(path).parent}.", 8000)

    def _export_trend_report(self) -> None:
        from campusguard.reports import render_html

        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save trend report", f"campusguard-trends-{stamp}.html", "HTML files (*.html)"
        )
        if not path:
            return
        try:
            Path(path).write_text(render_html(self.repository.list_incidents(limit=100000)), encoding="utf-8")
        except OSError as error:
            self._toast(f"Could not save the report: {error}", 8000)
            return
        self.repository.log_audit("export_trend_report", Path(path).name, "")
        self._toast(f"Trend report saved to {path}.", 8000)


    def _set_camera_ai(self, camera_id: str, enabled: bool) -> None:
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        updated = replace(camera, ai_enabled=enabled)
        self.cameras[camera_id] = updated
        self.repository.set_camera_ai(camera_id, enabled)
        if self.camera_manager is not None:
            self.camera_manager.set_camera_ai(camera_id, enabled)
        self._sync_cameras()

    # ------------------------------------------------------------------
    # Settings, theme, operator, search
    # ------------------------------------------------------------------
    def _save_settings(self, settings: AppSettings) -> None:
        # Rebuild palette-captured information cards only when the theme changes;
        # ordinary settings edits remain in-place and responsive.
        previous_theme = self.settings.theme
        previous_mode = self.settings.connection_mode
        previous_sync = self.settings.cloud_sync
        self.settings = AppSettings.from_dict(settings.to_dict())
        self.repository.save_settings(self.settings)
        if self.camera_manager is not None:
            self.camera_manager.set_settings(self.settings)
        apply_theme(self, self.settings.theme)
        self.top_bar.set_theme(self.settings.theme)
        self.dashboard.update_model_configuration(self.settings)
        self.settings_page.set_theme(self.settings.theme)
        if previous_theme != self.settings.theme:
            self._rebuild_information_pages()
        self._apply_runtime_settings()
        self.settings_page.set_saved()
        self._sync_alert_channels()
        if previous_sync != self.settings.cloud_sync:
            self._stop_cloud_sync()  # turning it off takes effect immediately
            if self.settings.cloud_sync == "on":
                QTimer.singleShot(500, self._start_cloud_sync)
        if previous_mode != self.settings.connection_mode:
            self._stop_cloud_sync()
            if self.settings.connection_mode == "local":
                QTimer.singleShot(5000, self._start_cloud_sync)
            if self.settings.connection_mode == "server":
                timer = getattr(self, "_camera_engine_poll", None)
                if timer is not None:
                    timer.stop()
                if self.camera_manager is not None:
                    self.camera_manager.stop_all(timeout_ms=5000)
                    self.camera_manager = None
                self.navigate("server-viewer")
            else:
                self.navigate("dashboard")
                if self.camera_manager is None:
                    if self._camera_engine_importing:
                        timer = getattr(self, "_camera_engine_poll", None)
                        if timer is not None:
                            timer.start()
                    else:
                        self._camera_engine_importing = True
                        self._camera_engine_error = None
                        self._begin_camera_engine_import()
        self._toast("Settings saved and applied to the selected connection mode.", 1800)

    def _rebuild_information_pages(self) -> None:
        current_key = None
        for key, page in self.info_pages.items():
            if self.stack.currentWidget() is page:
                current_key = key
            self.stack.removeWidget(page)
            page.deleteLater()

        self.info_pages = self._build_information_pages()
        for key, page in self.info_pages.items():
            self.stack.addWidget(page)
            self._pages[key] = page

        if current_key:
            self.navigate(current_key)

    def _toggle_theme(self) -> None:
        theme = "light" if self.settings.theme == "dark" else "dark"
        values = self.settings.to_dict()
        values["theme"] = theme
        self._save_settings(AppSettings.from_dict(values))

    def _toggle_operator(self) -> None:
        """The account button logs out; the sign-in screen is handled by main.py."""
        answer = QMessageBox.question(
            self,
            "Log out of Retra?",
            "Camera monitoring stops until you sign in again. Log out now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.logout_requested.emit()

    # ----- frameless window: resize edges, border, rounded corners -------

    def _edges_at(self, pos) -> Qt.Edge:
        if not self._custom_frame or self.isMaximized() or self.isFullScreen():
            return Qt.Edge(0)
        g = self._GUTTER + 1
        edges = Qt.Edge(0)
        if pos.x() <= g:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - g:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= g:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - g:
            edges |= Qt.Edge.BottomEdge
        return edges

    def mouseMoveEvent(self, event) -> None:
        edges = self._edges_at(event.position().toPoint())
        left_right = bool(edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
        top_bottom = bool(edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
        if left_right and top_bottom:
            diagonal = (edges & Qt.Edge.LeftEdge and edges & Qt.Edge.TopEdge) or (
                edges & Qt.Edge.RightEdge and edges & Qt.Edge.BottomEdge
            )
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if diagonal else Qt.CursorShape.SizeBDiagCursor)
        elif left_right:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif top_bottom:
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            edges = self._edges_at(event.position().toPoint())
            handle = self.windowHandle()
            if edges and handle is not None and handle.startSystemResize(edges):
                event.accept()
                return
        super().mousePressEvent(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self._custom_frame:
            gutter = 0 if self.isMaximized() or self.isFullScreen() else self._GUTTER
            self.setContentsMargins(gutter, gutter, gutter, gutter)
            self.title_bar.sync_state()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._custom_frame and not self.isMaximized():
            from PySide6.QtGui import QPainter

            from campusguard.ui.theme import get_palette, qcolor

            pal = get_palette()
            painter = QPainter(self)
            painter.setPen(qcolor(pal.line, min(140, pal.line_alpha + 60)))
            painter.drawRect(0, 0, self.width() - 1, self.height() - 1)

    def _round_native_corners(self) -> None:
        """Windows 11: ask DWM for rounded corners on the frameless window."""
        if sys.platform != "win32" or not self._custom_frame:
            return
        try:
            import ctypes

            value = ctypes.c_int(2)  # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                int(self.winId()), 33, ctypes.byref(value), ctypes.sizeof(value)
            )
        except Exception:
            pass

    def _available_geometry(self) -> QRect:
        screen = self.screen() or QGuiApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else QRect(0, 0, 1500, 940)

    def _fit_to_screen(self) -> None:
        """Size the window from the screen's usable area (and keep it centred)."""
        avail = self._available_geometry()
        fit = compute_fit(avail.width(), avail.height())
        self._fit = fit
        self.setMinimumSize(fit.min_width, fit.min_height)
        self.resize(fit.width, fit.height)
        self.move(avail.x() + (avail.width() - fit.width) // 2, avail.y() + (avail.height() - fit.height) // 2)

    def show_fitted(self) -> None:
        """Show the window: maximised on small laptop screens, centred elsewhere."""
        if self._fit.maximize:
            self.showMaximized()
        else:
            self.show()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not getattr(self, "_corners_set", False):
            self._corners_set = True
            self._round_native_corners()
        handle = self.windowHandle()
        if handle is not None and not getattr(self, "_screen_hooked", False):
            self._screen_hooked = True
            handle.screenChanged.connect(self._on_screen_changed)

    def _on_screen_changed(self, _screen) -> None:
        """Moved to another monitor: refit if the window no longer fits there."""
        avail = self._available_geometry()
        fit = compute_fit(avail.width(), avail.height())
        self._fit = fit
        self.setMinimumSize(fit.min_width, fit.min_height)
        if self.isMaximized() or self.isFullScreen():
            return
        too_big = self.width() > avail.width() or self.height() > avail.height()
        if too_big or fit.maximize:
            if fit.maximize:
                self.showMaximized()
            else:
                self.resize(min(self.width(), fit.width), min(self.height(), fit.height))
                self.move(avail.x() + (avail.width() - self.width()) // 2, avail.y() + (avail.height() - self.height()) // 2)

    def _update_operator_button(self) -> None:
        self.top_bar.set_operator(self.operator_name)

    def _run_global_search(self, query: str) -> None:
        """Fallback when no camera or command matched: search incident history."""
        self.incidents_page.search_input.setText(query.strip())
        self.navigate("incidents")
        self._toast(f"No camera or command matched \"{query.strip()}\" - showing incident search.", 6000)

    def _apply_runtime_settings(self) -> None:
        from campusguard import alarm_sound
        alarm_sound.set_enabled(self.settings.alert_sound_enabled)
        try:
            from campusguard import keep_awake
            keep_awake.set_active(self.settings.keep_awake)
        except Exception:
            pass
        try:
            from campusguard import camera_runtime
            camera_runtime.set_gpu_decode(self.settings.gpu_video_decode)
        except Exception:
            pass
        self.top_bar.set_hover_open(self.settings.sidebar_hover_open)
        commands = self._build_commands()
        self.top_bar.set_commands(commands)
        self.palette_overlay.set_commands(commands)
        self._dispatcher.set_plan(self._build_alert_plan())

    def _build_alert_plan(self, token: str | None = None) -> AlertPlan:
        s = self.settings
        if token is None:
            try:
                token = self.vault.load_whatsapp_token()
            except Exception:
                token = ""
        return AlertPlan(
            numbers=tuple(parse_numbers(s.alert_numbers, s.country_code)),
            escalation_numbers=tuple(parse_numbers(s.escalation_numbers, s.country_code)),
            escalate_minutes=s.escalate_minutes,
            min_severity=s.alert_min_severity,
            whatsapp_mode=s.whatsapp_mode,
            phone_id=s.whatsapp_phone_id,
            template=s.whatsapp_template,
            token=token,
            ntfy_topic=s.ntfy_topic,
            ntfy_server=s.ntfy_server,
            ntfy_attach_clip=s.ntfy_attach_clip,
            building_numbers=parse_building_numbers(s.building_numbers, s.country_code),
            health_numbers=tuple(parse_numbers(s.health_numbers, s.country_code)),
        )

    def _send_phone_alert(self, camera, public_id: str, confidence: float, severity: str) -> None:
        info = AlertInfo(public_id, camera.name, camera.camera_id, confidence, severity, datetime.now(),
                         None, camera.group_name)
        self._alert_infos[public_id] = info

        def acknowledged() -> bool:
            row = self.repository.get_incident(public_id)
            return row is None or str(row.get("status", "NEW")) != "NEW"

        self._dispatcher.dispatch(info, acknowledged)
        s = self.settings
        if (s.whatsapp_mode == "link" and s.auto_open_whatsapp and severity in ("HIGH", "CRITICAL")
                and self._dispatcher.should_send(severity)):
            self._open_whatsapp(public_id)

    def _open_whatsapp(self, public_id: str) -> None:
        """Free mode: open WhatsApp with the message ready for each number."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        info = self._alert_infos.get(public_id)
        if info is None:
            row = self.repository.get_incident(public_id)
            if row is None:
                return
            camera = next((c for c in self.repository.list_cameras() if c.camera_id == row.get("camera_id")), None)
            info = AlertInfo(public_id, camera.name if camera else str(row.get("camera_id", "")),
                             str(row.get("camera_id", "")), float(row.get("confidence", 0.0)),
                             str(row.get("severity", "MEDIUM")), datetime.now(), row.get("footage_path"),
                             camera.group_name if camera else "")
        numbers = list(self._build_alert_plan().recipients(info))
        if not numbers:
            self._toast("Add a phone number in Settings, Phone alerts first.", 6000)
            return
        message = format_message(info)
        for number in numbers:
            QDesktopServices.openUrl(QUrl(whatsapp_link(number, message)))

    def _on_whatsapp_token(self, token: str) -> None:
        try:
            self.vault.save_whatsapp_token(token)
            self._dispatcher.set_plan(self._build_alert_plan(token))
            self._toast("WhatsApp token saved securely.", 5000)
        except Exception as error:
            self._toast(f"Could not save the token: {error}", 8000)

    def _show_silent_report(self) -> None:
        report = self.repository.silent_report(14)
        if not report["total"]:
            text = ("Nothing yet. In the last 14 days silent mode has not held back any alert."
                    if self.settings.silent_mode else
                    "Silent mode has not held back any alert in the last 14 days (it may be off).")
        else:
            cameras = sorted(report["by_camera"].items(), key=lambda item: -item[1])[:5]
            hours = sorted(report["by_hour"].items(), key=lambda item: -item[1])[:3]
            days = max(1.0, float(report["days"]))
            text = (
                f"In the last {int(days)} days, silent mode held back {report['total']} alert(s) "
                f"that would have been sent.\n\n"
                f"Busiest cameras: " + ", ".join(f"{name} ({count})" for name, count in cameras) + "\n"
                f"Busiest hours: " + ", ".join(f"{hour:02d}:00 ({count})" for hour, count in hours) + "\n\n"
                f"You marked {report['reviewed']} as reviewed, {report['false_alarms']} of them false alarms. "
                "Open each one in Incidents and mark it Confirmed or False alarm to measure how often the AI is wrong."
            )
        QMessageBox.information(self, "Silent mode report", text)

    def _send_test_alert(self) -> None:
        from campusguard.notify import AlertInfo as _Info

        plan = self._build_alert_plan()
        if not plan.active:
            self._toast("Add a number and choose a WhatsApp mode, or an ntfy topic, first.", 7000)
            return
        info = _Info("TEST-0001", "Test camera", "test", 0.91, "HIGH", datetime.now())
        self._dispatcher.set_plan(plan)
        self._dispatcher.dispatch(info)
        if plan.whatsapp_mode == "link":
            self._alert_infos["TEST-0001"] = info
            self._open_whatsapp("TEST-0001")
        self._toast("Test alert sent.", 5000)

    def _build_commands(self) -> list[Command]:
        def page(title: str, key: str, *words: str) -> Command:
            return Command(title, "Page", lambda: self.navigate(key), tuple(words))

        def setting(title: str, widget: str, *words: str) -> Command:
            def run() -> None:
                self.navigate("settings")
                self.settings_page.focus_setting(widget)
            return Command(title, "Setting", run, tuple(words))

        return [
            page("Dashboard", "dashboard", "home", "overview"),
            page("Cameras", "cameras", "video", "feed", "footage", "live"),
            page("Floor map", "floor-map", "map", "plan", "layout", "building", "pins"),
            page("Incidents", "incidents", "history", "fights", "events", "clips"),
            page("Alerts", "alerts", "notifications", "alarms"),
            page("Settings", "settings", "preferences", "options", "configure"),
            page("School server", "server-viewer", "server", "remote"),
            page("Services", "services"), page("About", "about"), page("Tools", "tools"),
            page("How it works", "how-it-works", "help", "guide"),
            setting("Minimum confidence", "threshold_input", "sensitivity", "threshold"),
            setting("Alert cooldown", "cooldown_input", "repeat", "interval"),
            setting("Alarm sound", "alert_sound_toggle", "volume", "mute", "audio"),
            setting("Compute device", "device_input", "gpu", "cuda", "cpu"),
            setting("Pose overlay", "pose_toggle", "skeleton"),
            setting("Tracking", "tracking_toggle", "bytetrack", "ids"),
            setting("Camera reconnect", "reconnect_toggle", "auto reconnect"),
            setting("Open on start", "start_page_input", "startup", "launch", "default page"),
            setting("Interface theme", "theme_input", "dark", "light", "appearance"),
            setting("Connection mode", "connection_mode_input", "local", "server"),
            Command("Toggle light / dark theme", "Action", self._toggle_theme, ("theme", "dark mode", "light mode")),
            Command("Export incident report", "Action", self._export_report, ("csv", "download", "evidence", "report")),
            Command("Export trend report", "Action", self._export_trend_report, ("trends", "chart", "html", "report", "hourly")),
            Command("Roll back to previous version", "Action", self.rollback_requested.emit, ("downgrade", "undo update", "previous")),
            Command("Check for updates", "Action", self.update_check_requested.emit, ("update", "version", "upgrade")),
            Command("Reset all settings", "Action", lambda: (self.navigate("settings"), self.settings_page.focus_setting("reset_button")), ("defaults", "restore")),
        ]

    # ------------------------------------------------------------------
    # Camera runtime callbacks
    # ------------------------------------------------------------------
    def _on_camera_status(self, camera_id: str, status: str, message: str) -> None:
        self._set_camera_status(camera_id, status, message)

    def _set_camera_status(self, camera_id: str, status: str, message: str) -> None:
        if camera_id not in self.cameras:
            return
        previous = self._previous_camera_status.get(camera_id)
        self.camera_stats[camera_id] = replace(
            self.camera_stats.get(camera_id, CameraStats()),
            status=status,
            message=message,
        )
        self._previous_camera_status[camera_id] = status

        camera = self.cameras.get(camera_id)
        if camera and status == "LIVE" and previous != "LIVE":
            self.repository.add_notification(
                "camera_connected",
                f"{camera.name} ({camera_id}) is live.",
            )
        elif camera and status in {"OFFLINE", "ERROR"} and previous == "LIVE":
            self.repository.add_notification(
                "camera_disconnected",
                f"{camera.name} ({camera_id}) disconnected.",
            )

        self.camera_page.update_camera_stats(
            camera_id,
            self.camera_stats[camera_id],
        )
        self.dashboard.update_camera_stats(
            camera_id,
            self.camera_stats[camera_id],
        )
        self.floor_map_page.update_camera_stats(camera_id, self.camera_stats[camera_id])
        if self._camera_view_camera_id == camera_id:
            self._in_app_overlay.set_camera_stats(self.camera_stats[camera_id])
        self._track_camera_problem(camera_id, status, message)

    def _track_camera_problem(self, camera_id: str, status: str, message: str) -> None:
        """A camera that keeps failing is announced once, together with any others that fail at the same time."""
        if is_problem(status, message):
            if camera_id not in self._camera_problems:
                self._camera_unannounced.add(camera_id)
                if not self._camera_notice_timer.isActive():
                    self._camera_notice_timer.start()
            self._camera_problems[camera_id] = message
        elif status == "LIVE":
            self._forget_camera_problem(camera_id)

    def _forget_camera_problem(self, camera_id: str) -> None:
        self._camera_problems.pop(camera_id, None)
        self._camera_unannounced.discard(camera_id)

    def _announce_camera_problems(self) -> None:
        fresh = [camera_id for camera_id in self._camera_unannounced if camera_id in self.cameras]
        self._camera_unannounced.clear()
        current = [
            (self.cameras[camera_id].name, message)
            for camera_id, message in self._camera_problems.items()
            if camera_id in self.cameras
        ]
        if not fresh or not current:
            return
        self._toasts.show_toast(describe_problems(current), tone="bad", ms=8000, key="camera-problems")

    def _on_camera_stats(self, camera_id: str, fps: float, resolution: str) -> None:
        if camera_id not in self.cameras:
            return
        stats = replace(
            self.camera_stats.get(camera_id, CameraStats()),
            fps=fps,
            resolution=resolution,
        )
        self.camera_stats[camera_id] = stats
        self.camera_page.update_camera_stats(camera_id, stats)
        self.dashboard.update_camera_stats(camera_id, stats)
        if self._camera_view_camera_id == camera_id:
            self._in_app_overlay.set_camera_stats(stats)

    def _on_frame(self, camera_id: str, image, state: str, confidence) -> None:
        self.dashboard.update_frame(camera_id, image, state, confidence)
        self.camera_page.update_frame(camera_id, image)
        if self._camera_view_camera_id == camera_id:
            self._in_app_overlay.set_camera_frame(image, state, confidence)

    def _on_model_status(self, camera_id: str, component: str, message: str) -> None:
        if camera_id not in self.cameras:
            return
        self.model_statuses.setdefault(camera_id, {})[component] = message
        self.dashboard.update_model_status(camera_id, component, message)
        if component == "device":
            self.settings_page.set_device_status(message)

    def _on_local_test_event(
        self,
        camera: CameraConfig,
        event: str,
        confidence: float,
        severity: str,
    ) -> None:
        score = confidence * 100.0 if confidence <= 1.0 else confidence
        # Silent mode and the camera's relaxed hours decide how loudly this is announced.
        decision = decide(
            confidence, silent_mode=self.settings.silent_mode,
            relaxed_start=camera.relaxed_start, relaxed_end=camera.relaxed_end,
        )
        severity = decision.severity
        incident = self.repository.create_incident(
            camera,
            event,
            confidence,
            severity,
            self.settings.alert_cooldown_seconds,
            decision.suppressed,
        )
        if incident is None:
            return
        self._pending_footage_incidents["LOCAL-TEST"] = str(
            incident["public_id"]
        )
        if decision.announce:
            self._send_phone_alert(camera, str(incident["public_id"]), confidence, severity)
            self._severity_alert.show_alert(
                str(incident["public_id"]), event, camera.name, confidence
            )
        self.incidents_page.refresh()
        self.alerts_page.refresh()
        self.dashboard.refresh_summary()
        self._update_alert_badge()

    def _on_event(
        self,
        camera_id: str,
        event: str,
        confidence: float,
        severity: str,
    ) -> None:
        camera = self.cameras.get(camera_id)
        if camera is None:
            return
        score = confidence * 100.0 if confidence <= 1.0 else confidence
        severity = (
            "LOW" if score < 70.0
            else "MEDIUM" if score < 85.0
            else "HIGH" if score < 95.0
            else "CRITICAL"
        )

        # UPDATE is a higher-confidence observation of the same latched fight,
        # not a new incident and not a new footage recording.
        if event == "UPDATE":
            public_id = self._pending_footage_incidents.get(camera_id)
            if public_id is None:
                return
            existing = self.repository.get_incident(public_id)
            existing_confidence = (
                float(existing.get("confidence", 0.0)) if existing else 0.0
            )
            existing_score = (
                existing_confidence * 100.0
                if existing_confidence <= 1.0 else existing_confidence
            )
            if score > existing_score:
                self.repository.update_incident_assessment(
                    public_id, confidence, severity
                )
                if decision.announce:
                    self._severity_alert.update_alert(
                        public_id, "FIGHT DETECTED", camera.name, confidence
                    )
                self.incidents_page.refresh()
                self.alerts_page.refresh()
                self.dashboard.refresh_summary()
                self._update_alert_badge()
            return

        incident = self.repository.create_incident(
            camera,
            event,
            confidence,
            severity,
            self.settings.alert_cooldown_seconds,
        )
        if incident is None:
            # Cooldown prevents duplicate rows, not operator awareness. Reuse
            # the existing incident ID and still show the new detection.
            latest = next(
                (
                    row for row in self.repository.list_incidents()
                    if row.get("camera_id") == camera_id
                ),
                None,
            )
            if latest is not None:
                public_id = str(latest["public_id"])
                previous = float(latest.get("confidence", 0.0))
                previous_score = previous * 100.0 if previous <= 1.0 else previous
                if score > previous_score:
                    self.repository.update_incident_assessment(
                        public_id, confidence, severity
                    )
                if decision.announce:
                    self._severity_alert.show_alert(
                        public_id, event, camera.name, confidence
                    )
            self.incidents_page.refresh()
            self.alerts_page.refresh()
            self.dashboard.refresh_summary()
            self._update_alert_badge()
            return

        self._pending_footage_incidents[camera_id] = str(
            incident["public_id"]
        )
        self._send_phone_alert(camera, str(incident["public_id"]), confidence, severity)
        self._severity_alert.show_alert(
            str(incident["public_id"]), event, camera.name, confidence
        )
        self.incidents_page.refresh()
        self.alerts_page.refresh()
        self.dashboard.refresh_summary()
        self._update_alert_badge()

    # ------------------------------------------------------------------
    # Incidents / alerts
    # ------------------------------------------------------------------
    def _view_alert_incident(self, public_id: str) -> None:
        incident = next(
            (row for row in self.repository.list_incidents() if row.get("public_id") == public_id),
            None,
        )
        self.navigate("incidents")
        if public_id.startswith("SIM-"):
            return
        if incident is None:
            self._toast(f"Incident {public_id} is no longer available.", 5000)
            return
        footage_path = str(incident.get("footage_path") or "")
        if footage_path and Path(footage_path).is_file():
            QTimer.singleShot(
                120,
                lambda path=footage_path, identifier=public_id:
                    self.incidents_page._open_footage(path, identifier),
            )
        else:
            self._toast(
                f"Incident {public_id} opened. Saved footage is still being finalized or is unavailable.",
                6500,
            )

    def _on_footage_saved(self, camera_id: str, footage_path: str) -> None:
        public_id = self._pending_footage_incidents.pop(camera_id, None)
        if public_id is None:
            return
        self.repository.attach_incident_footage(public_id, footage_path)
        info = self._alert_infos.get(public_id)
        if info is not None:
            from dataclasses import replace as _replace
            info = _replace(info, clip_path=footage_path)
            self._alert_infos[public_id] = info
            self._dispatcher.send_clip_later(info)
        self.incidents_page.refresh()
        self.alerts_page.refresh()
        self._toast(
            f"Fight footage saved for {public_id}.",
            6000,
        )

    def _set_incident_status(self, public_id: str, status: str) -> None:
        previous = next(
            (str(row.get("status", "")) for row in self.repository.list_incidents() if row.get("public_id") == public_id),
            "",
        )
        self.repository.update_incident_status(public_id, status)
        self.incidents_page.refresh()
        self.dashboard.refresh_summary()

        def undo() -> None:
            self.repository.update_incident_status(public_id, previous)
            self.incidents_page.refresh()
            self.dashboard.refresh_summary()

        self._toast(f"{public_id} marked {status.replace('_', ' ').lower()}", undo=undo if previous else None)
        if status in FALSE_STATUSES:
            self._learn_from_false_alarms(public_id)

    def _learn_from_false_alarms(self, public_id: str) -> None:
        """A camera that keeps raising false alarms gets a slightly higher threshold (with Undo)."""
        try:
            rows = self.repository.list_incidents()
            row = next((r for r in rows if r.get("public_id") == public_id), None)
            camera = self.cameras.get(str(row.get("camera_id"))) if row else None
            if camera is None or not self._auto_tune.ready(camera.camera_id):
                return
            suggestion = suggest_offset(rows, camera.camera_id, camera.threshold_offset)
            if suggestion is None:
                return
            new_offset, false_count, _ = suggestion
            old_offset = float(camera.threshold_offset)
            self._auto_tune.mark(camera.camera_id)

            def apply(offset: float) -> None:
                self.repository.set_camera_threshold_offset(camera.camera_id, offset)
                updated = replace(self.cameras[camera.camera_id], threshold_offset=offset)
                self.cameras[camera.camera_id] = updated
                self.camera_manager.set_camera_threshold_offset(camera.camera_id, offset)

            apply(new_offset)
            self._toast(
                f"{camera.name}: {false_count} false alarms in 3 days, so its fight threshold is now "
                f"{round(new_offset * 100):+d} points.",
                7000,
                undo=lambda: apply(old_offset),
            )
        except Exception:
            pass        # learning is a convenience: it must never get in the way of reviewing alerts

    def _clear_dashboard_notifications(self) -> None:
        self._in_app_overlay.show_confirmation(
            "Clear dashboard notifications?",
            "This will clear the notification list shown on the Dashboard. Incidents and alerts will not be removed.",
            self._confirm_clear_dashboard_notifications,
        )

    def _confirm_clear_dashboard_notifications(self) -> None:
        self.repository.clear_notifications()
        self.dashboard.refresh_summary()
        self._toast(
            "Dashboard notifications cleared.",
            4000,
        )

    def _clear_footage_storage(self) -> None:
        self._in_app_overlay.show_confirmation(
            "Clear saved footage?",
            "This permanently deletes saved fight MP4 footage. Incident and alert records will remain.",
            self._confirm_clear_footage,
        )

    def _supervisor_approved(self, what: str) -> bool:
        """Ask for the supervisor PIN when one is set. True means go ahead."""
        from PySide6.QtWidgets import QInputDialog, QLineEdit as _Edit
        from campusguard.evidence_pin import verify_pin

        try:
            stored = self.vault.load_evidence_pin_hash()
        except Exception:
            stored = ""
        if not stored:
            return True
        pin, ok = QInputDialog.getText(
            self, "Supervisor approval", f"A supervisor must approve: {what}\nEnter the supervisor PIN:",
            _Edit.EchoMode.Password,
        )
        if ok and verify_pin(pin, stored):
            self.repository.log_audit("evidence_approved", what, "supervisor PIN accepted")
            return True
        self.repository.log_audit("evidence_denied", what, "wrong PIN" if ok else "cancelled")
        self._toast("Not approved: nothing was deleted.", 6000)
        return False

    def _set_evidence_pin(self, current: str, new: str) -> None:
        from campusguard.evidence_pin import hash_pin, valid_new_pin, verify_pin

        try:
            stored = self.vault.load_evidence_pin_hash()
            if stored and not verify_pin(current, stored):
                self.settings_page.pin_status.setText("Current PIN is wrong.")
                return
            if new and not valid_new_pin(new):
                self.settings_page.pin_status.setText("Use at least 4 characters.")
                return
            self.vault.save_evidence_pin_hash(hash_pin(new) if new else "")
        except Exception as error:
            self.settings_page.pin_status.setText(f"Could not save: {error}")
            return
        self.repository.log_audit("evidence_pin", "supervisor", "set" if new else "removed")
        self.settings_page.pin_new_input.clear()
        self.settings_page.pin_current_input.clear()
        self.settings_page.pin_status.setText("Supervisor PIN saved." if new else "Supervisor PIN removed.")

    def _confirm_clear_footage(self) -> None:
        if not self._supervisor_approved("delete all saved footage"):
            return
        removed = clear_footage(self.repository.footage_dir)
        self.repository.clear_incident_footage_paths()
        self.incidents_page.refresh()
        self.alerts_page.refresh()
        self._toast(
            f"Saved footage cleared ({removed} video{'s' if removed != 1 else ''}).",
            5000,
        )

    def _clear_all_history(self) -> None:
        self._in_app_overlay.show_confirmation(
            "Clear all history and alerts?",
            "This permanently erases stored incidents, alerts, and notifications. Cameras and AI configuration will remain.",
            self._confirm_clear_all_history,
        )

    def _confirm_clear_all_history(self) -> None:
        if not self._supervisor_approved("erase all incidents and alerts"):
            return
        self.repository.clear_all_incidents_alerts_notifications()
        self._pending_footage_incidents.clear()
        self.incidents_page.refresh()
        self.alerts_page.refresh()
        self.dashboard.refresh_summary()
        self._update_alert_badge()
        self._toast(
            "All incidents, alerts, and notifications were cleared.",
            5000,
        )

    def _update_alert_badge(self) -> None:
        self.top_bar.set_badge("alerts", self.repository.active_alert_count())
        self.header.set_open_count(self.repository.open_incident_count())
        if hasattr(self, "services_page"):
            self._refresh_services()

    _CHANNEL_FIELDS = {
        "alert_sound_toggle": "alert_sound_enabled",
        "auto_open_whatsapp_toggle": "auto_open_whatsapp",
        "ntfy_attach_toggle": "ntfy_attach_clip",
    }

    def _sync_alert_channels(self) -> None:
        self.alerts_page.set_channel_states(
            {key: bool(getattr(self.settings, field)) for key, field in self._CHANNEL_FIELDS.items()}
        )

    def _set_alert_channel(self, key: str, value: bool) -> None:
        widget = getattr(self.settings_page, key, None)
        if widget is not None and widget.isChecked() != value:
            widget.setChecked(value)  # goes through the Settings page, so saving stays in one place

    def _open_phone_settings(self) -> None:
        self.navigate("settings")
        self.settings_page.tabs.set_current("Alerts", emit=True)

    def open_palette(self) -> None:
        self.palette_overlay.set_commands(self._build_commands())
        self.palette_overlay.open_palette()

    def _simulate_alert(self) -> None:
        """Show a sample alert so staff can see what one looks like. Nothing is saved or sent."""
        camera = next(iter(self.cameras.values()), None)
        name = camera.name if camera else "Sample camera"
        self._severity_alert.show_alert("SIM-0000", "FIGHT DETECTED", name, 0.91)
        self._toast("Sample alert only. Nothing was saved and nobody was notified.", 5000)

    def _sync_cameras(self) -> None:
        self._tell_auto_model_camera_count()
        cameras = list(self.cameras.values())
        self.dashboard.sync_cameras(cameras)
        self.camera_page.sync_cameras(cameras, self.camera_stats)
        self.floor_map_page.sync_cameras(cameras, self.camera_stats)
        self.top_bar.set_cameras(cameras)
        self.dashboard.refresh_summary()
        self._warn_if_over_capacity(len(cameras))

    def _warn_if_over_capacity(self, count: int) -> None:
        """One gentle heads-up when this PC has more cameras than it can safely watch (an estimate)."""
        if self.settings.connection_mode != "local":
            return
        limit = recommended_camera_limit(detect_hardware())
        if count <= limit or getattr(self, "_capacity_warned_at", 0) >= limit:
            return
        self._capacity_warned_at = limit
        self._toast(
            f"{count} cameras is more than this PC is likely to keep up with (about {limit}). "
            "Detection may lag or miss moments. Move some cameras to a stronger PC, or run the load test first.",
            12000,
        )

    def _refresh_pages(self) -> None:
        self.dashboard.refresh_summary()
        self._update_alert_badge()

    def _start_cloud_sync(self) -> None:
        """Send this PC's summary + incident metadata to the website account (local mode only)."""
        if getattr(self, "_cloud_sync", None) is not None or self.settings.connection_mode != "local":
            return
        from campusguard.cloud_sync import consent_action

        action = consent_action(self.settings.cloud_sync)
        if action == "ask":
            self._ask_cloud_sync_consent()  # nothing is sent until the user says yes
            return
        if action != "start":
            return
        try:
            import uuid

            from campusguard import auth as _auth
            from campusguard.build_info import BUILD_VERSION
            from campusguard.cloud_sync import CloudSync
            from campusguard.storage import application_data_dir

            folder = application_data_dir()
            folder.mkdir(parents=True, exist_ok=True)
            id_file = folder / "desktop_id.txt"
            try:
                desktop_id = id_file.read_text(encoding="utf-8").strip()
            except OSError:
                desktop_id = ""
            if len(desktop_id) < 16:
                desktop_id = "desktop-" + uuid.uuid4().hex
                id_file.write_text(desktop_id, encoding="utf-8")
            import socket

            self._cloud_sync = CloudSync(self.repository, desktop_id, (socket.gethostname() or "This PC")[:60],
                                         BUILD_VERSION, _auth.fresh_access_token, folder / "cloud_sync_desktop.json")
            self._cloud_sync.start()
        except Exception:
            self._cloud_sync = None

    def _ask_cloud_sync_consent(self) -> None:
        """Show the one-time notice. Non-blocking, so it can never stall start-up."""
        if getattr(self, "_sync_notice", None) is not None or getattr(self, "_closing", False):
            return
        from campusguard.ui.sync_consent import SyncConsentDialog

        dialog = SyncConsentDialog(self)
        self._sync_notice = dialog

        def answered(_result: int) -> None:
            self._sync_notice = None
            if not getattr(self, "_closing", False):
                self.settings_page.set_cloud_sync_choice(dialog.choice)  # saves + starts or stops sync
            dialog.deleteLater()

        dialog.finished.connect(answered)
        dialog.open()

    def _run_retention(self) -> None:
        """Remove incident clips and records older than the periods the school chose (0 = keep)."""
        if getattr(self, "_closing", False) or self.settings.connection_mode != "local":
            return
        footage_days = self.settings.footage_retention_days
        incident_days = self.settings.incident_retention_days
        if footage_days <= 0 and incident_days <= 0:
            return
        if getattr(self, "_retention_worker", None) is not None:
            return
        from campusguard.data_retention import apply_retention
        from campusguard.ui.workers import Worker

        worker = Worker(lambda: apply_retention(self.repository, footage_days, incident_days), self)
        self._retention_worker = worker

        def done(result: object) -> None:
            if isinstance(result, dict) and (result.get("clips_removed") or result.get("incidents_removed")):
                self._refresh_pages()

        worker.succeeded.connect(done)
        worker.failed.connect(lambda _error: None)  # retention is best-effort and retried every few hours
        worker.finished.connect(lambda: (setattr(self, "_retention_worker", None), worker.deleteLater()))
        worker.start()

    def _stop_cloud_sync(self) -> None:
        sync = getattr(self, "_cloud_sync", None)
        self._cloud_sync = None
        if sync is not None:
            sync.stop()

    def closeEvent(self, event) -> None:
        # Keep the window alive if any native worker cannot be joined. This
        # makes shutdown failure visible and gives the operator a safe retry.
        self._closing = True
        self._in_app_overlay.release_event_filter()
        self._dispatcher.cancel_all()
        self._stop_cloud_sync()
        for timer_name in ("_camera_engine_poll", "_refresh_timer", "_retention_timer"):
            timer = getattr(self, timer_name, None)
            if timer is not None:
                timer.stop()

        try:
            if hasattr(self, "server_viewer_page"):
                self.server_viewer_page.shutdown()

            import_thread = self._camera_engine_thread
            if import_thread is not None and import_thread.is_alive():
                import_thread.join(timeout=10.0)
                if import_thread.is_alive():
                    raise TimeoutError("AI runtime import thread did not stop within 10 seconds")

            if self.camera_manager is not None:
                self.camera_manager.stop_all(timeout_ms=10000)

            from campusguard.ai_pipeline import shutdown_detector_batchers
            shutdown_detector_batchers(timeout=10.0)

            if self._camera_footage_viewer is not None:
                self._camera_footage_viewer.close()
                self._camera_footage_viewer = None
        except Exception as error:
            self._closing = False
            QApplication.instance().installEventFilter(self._in_app_overlay)
            if getattr(self, "_refresh_timer", None) is not None:
                self._refresh_timer.start()
            QMessageBox.warning(
                self,
                "Retra is still stopping",
                "Retra could not safely stop every background worker. "
                "The application has stayed open so shutdown can be retried.\n\n"
                f"{type(error).__name__}: {error}",
            )
            event.ignore()
            return

        event.accept()
        self.closed.emit()
