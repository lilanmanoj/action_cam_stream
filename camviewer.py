#!/usr/bin/env python3
"""CamViewer - live view, recording and snapshots for the Wi-Fi sport camera.

Uses the same handshake as camlive.py (UDP control on ports 20000/20001,
raw H.264 video on TCP 8080). Video is decoded with ffmpeg for display; the
raw H.264 is written to disk while recording and remuxed to MP4 when the
recording stops.
"""

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QFileSystemWatcher, QObject, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QImage, QPainter, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMessageBox,
    QPushButton, QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

try:  # OpenCV is optional: only motion detection recording needs it.
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None

APP_NAME = "CamViewer"

# ---------------------------------------------------------------- config ---

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "camviewer"
PROFILES_PATH = Path(os.environ.get("CAMVIEWER_PROFILES") or CONFIG_DIR / "profiles.json")
# Single-camera settings file used before camera profiles existed; read once
# to create the first profile.
LEGACY_CONFIG_PATH = Path(os.environ.get("CAMVIEWER_CONFIG") or CONFIG_DIR / "config.json")
PROFILES_FILE_VERSION = 1

# The built-in profile. It always uses DEFAULT_CONFIG and cannot be changed.
DEFAULT_PROFILE_NAME = "Default"

DEFAULT_CONFIG = {
    "camera_ip": "192.168.34.1",
    "recordings_dir": str(Path.home() / "Videos" / APP_NAME),
    "snapshots_dir": str(Path.home() / "Pictures" / APP_NAME),
    "framerate": 30,
    # Motion detection recording: keep recording this long after the last motion.
    "motion_hold_minutes": 1.0,
    # Percentage of the picture that must change to count as motion.
    "motion_area_percent": 0.5,
}


def clean_settings(data):
    """Full settings dict: valid known values from `data`, defaults for the rest."""
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(data, dict):
        for key, default in DEFAULT_CONFIG.items():
            value = data.get(key)
            if value is None or isinstance(value, (dict, list)):
                continue
            try:
                cfg[key] = type(default)(value)
            except (TypeError, ValueError):
                pass
    return cfg


def is_reserved_profile_name(name):
    return name.strip().casefold() == DEFAULT_PROFILE_NAME.casefold()


def save_profiles(profiles):
    """Write the profiles ([{"name": str, "settings": dict}, ...]) atomically."""
    PROFILES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROFILES_PATH.with_name(PROFILES_PATH.name + ".tmp")
    with open(tmp, "w") as f:
        json.dump({"version": PROFILES_FILE_VERSION, "profiles": profiles}, f, indent=2)
    tmp.replace(PROFILES_PATH)


def migrate_legacy_config():
    """Turn changed settings from the old config.json into a first profile."""
    try:
        with open(LEGACY_CONFIG_PATH) as f:
            settings = clean_settings(json.load(f))
    except (OSError, ValueError):
        return []
    if settings == DEFAULT_CONFIG:
        return []
    profiles = [{"name": "My Camera", "settings": settings}]
    try:
        save_profiles(profiles)
    except OSError:
        pass
    return profiles


def load_profiles():
    """Return (profiles in saved order, error message or "")."""
    try:
        with open(PROFILES_PATH) as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("profiles", []), list):
            raise ValueError("unexpected file layout")
    except FileNotFoundError:
        return migrate_legacy_config(), ""
    except ValueError as e:
        # Move the unreadable file aside so the next save does not destroy it.
        bad = PROFILES_PATH.with_name(PROFILES_PATH.name + ".bad")
        try:
            PROFILES_PATH.replace(bad)
            where = f"It was renamed to {bad}."
        except OSError:
            where = ""
        return [], f"The camera profiles file {PROFILES_PATH} could not be read ({e}). {where}"
    except OSError as e:
        return [], f"Could not read the camera profiles file {PROFILES_PATH}: {e}"

    profiles, seen = [], set()
    for entry in data.get("profiles", []):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name or is_reserved_profile_name(name) or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        profiles.append({"name": name, "settings": clean_settings(entry.get("settings"))})
    return profiles, ""


# ------------------------------------------------------------ subprocess ---

def subprocess_env():
    """Environment for child processes.

    A PyInstaller build points LD_LIBRARY_PATH (and possibly other vars) at
    its bundled libraries; system ffmpeg or the system video player must not
    inherit that, so restore the original values.
    """
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", "")
        for key in list(env):
            if key.endswith("_ORIG"):
                continue
            if key == "LD_LIBRARY_PATH" or (bundle and bundle in env[key]):
                orig = env.get(key + "_ORIG")
                if orig:
                    env[key] = orig
                else:
                    env.pop(key, None)
    return env


def find_ffmpeg():
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.access(candidate, os.X_OK):
            return candidate
    return None


def open_with_default_app(path):
    path = str(path)
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: pylint
        return
    cmd = ["open", path] if sys.platform == "darwin" else ["xdg-open", path]
    subprocess.Popen(cmd, env=subprocess_env(), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def timestamp():
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def fmt_duration(secs):
    secs = max(0, int(secs))
    return f"{secs // 3600:02d}:{secs // 60 % 60:02d}:{secs % 60:02d}"


# -------------------------------------------------------- camera protocol ---

VIDEO_PORT = 8080
HEARTBEAT = "4644574e000001000000"
TIME_SYNC = "4644574e2000010010001a0c05101737050052911a0c05153537"

# Sent before connecting to the video port (see README "What the capture showed").
INIT_SEQUENCE = [
    (20001, "4644574e20002c0008000100000000000000"), (20001, HEARTBEAT),
    (20001, "4644574e01000100010000"), (20001, HEARTBEAT), (20001, TIME_SYNC),
    (20000, "4a48434d441000"), (20000, "4a48434d442000"),
    (20000, "4a48434d44d001"), (20000, "4a48434d44d001"),
    (20000, "4a48434d441000"), (20000, "4a48434d44200000000000"),
]
# Sent after the TCP video connection is open.
POST_CONNECT_SEQUENCE = [
    (20001, "4644574e01000100010000"), (20000, "4a48434d44d001"),
    (20001, "4644574e01000100010000"), (20000, "4a48434d44d001"),
    (20001, HEARTBEAT), (20001, TIME_SYNC),
    (20001, "4644574e200050000000"), (20001, "4644574e200050000000"),
    (20001, "4644574e200050000000"),
]

# Start of an H.264 SPS NAL unit (a keyframe group starts with SPS, PPS, IDR).
SPS_RE = re.compile(rb"\x00?\x00\x00\x01[\x07\x27\x47\x67]")
GOP_LIMIT = 16 * 1024 * 1024
RECV_TIMEOUT = 5


class StreamSignals(QObject):
    connected = pyqtSignal()
    disconnected = pyqtSignal(str)  # empty string = stopped by the user


class CameraStream:
    """Talks to the camera, feeds ffmpeg for display, writes raw H.264 when recording."""

    def __init__(self, ip, framerate, ffmpeg):
        self.ip = ip
        self.framerate = framerate
        self.ffmpeg = ffmpeg
        self.signals = StreamSignals()

        self._stop = threading.Event()
        self._udp = None
        self._tcp = None
        self._decoder = None
        self._thread = None

        self._frame_lock = threading.Lock()
        self._latest_frame = None
        self.frame_count = 0

        self._rec_lock = threading.Lock()
        self._rec_file = None
        self._rec_path = None
        self.rec_bytes = 0
        self._gop = bytearray()  # stream data since the most recent SPS

    # -- public API (GUI thread) --

    def start(self):
        self._thread = threading.Thread(target=self._run, name="camera", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        tcp = self._tcp
        if tcp is not None:
            try:
                tcp.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def join(self, timeout=None):
        if self._thread:
            self._thread.join(timeout)

    def latest_frame(self):
        with self._frame_lock:
            return self._latest_frame

    def start_recording(self, path):
        f = open(path, "wb")
        with self._rec_lock:
            # Begin with the current keyframe group so the file is decodable
            # from its first byte.
            f.write(self._gop)
            self.rec_bytes = len(self._gop)
            self._rec_file = f
            self._rec_path = Path(path)

    def stop_recording(self):
        """Close the raw file and return its path (or None if not recording)."""
        with self._rec_lock:
            f, path = self._rec_file, self._rec_path
            self._rec_file = self._rec_path = None
        if f is not None:
            f.close()
        return path

    @property
    def recording(self):
        return self._rec_file is not None

    # -- worker threads --

    def _send(self, port, hex_payload):
        self._udp.sendto(bytes.fromhex(hex_payload), (self.ip, port))

    def _send_sequence(self, seq):
        for port, payload in seq:
            self._send(port, payload)
            time.sleep(0.02)

    def _heartbeat(self):
        while not self._stop.wait(0.25):
            try:
                self._send(20001, HEARTBEAT)
            except OSError:
                pass

    def _start_decoder(self):
        cmd = [
            self.ffmpeg, "-hide_banner", "-loglevel", "quiet", "-nostdin",
            "-fflags", "nobuffer", "-flags", "low_delay",
            "-probesize", "32", "-analyzeduration", "0", "-threads", "1",
            "-f", "h264", "-framerate", str(self.framerate), "-i", "pipe:0",
            "-fps_mode", "passthrough", "-flush_packets", "1",
            "-f", "image2pipe", "-c:v", "ppm", "pipe:1",
        ]
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=subprocess_env())

    def _read_frames(self, out):
        # Runs until ffmpeg exits (EOF); stopping early could block ffmpeg.
        while True:
            magic = out.readline()
            if magic.strip() != b"P6":
                break
            try:
                w, h = (int(v) for v in out.readline().split())
            except ValueError:
                break
            out.readline()  # max value (255)
            size = w * h * 3
            data = out.read(size)
            if len(data) < size:
                break
            img = QImage(data, w, h, 3 * w, QImage.Format_RGB888).copy()
            with self._frame_lock:
                self._latest_frame = img
                self.frame_count += 1

    def _handle_chunk(self, data):
        with self._rec_lock:
            gop = self._gop
            search_from = max(0, len(gop) - 4)
            gop += data
            last = None
            for m in SPS_RE.finditer(gop, search_from):
                last = m.start()
            if last:
                del gop[:last]
            elif len(gop) > GOP_LIMIT:
                gop.clear()
            if self._rec_file is not None:
                self._rec_file.write(data)
                self.rec_bytes += len(data)

    def _run(self):
        reason = ""
        try:
            self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._send_sequence(INIT_SEQUENCE)
            self._tcp = socket.create_connection((self.ip, VIDEO_PORT), timeout=RECV_TIMEOUT)
            self._send_sequence(POST_CONNECT_SEQUENCE)
        except OSError as e:
            if not self._stop.is_set():
                reason = f"Could not connect to the camera at {self.ip}: {e}"
            self._cleanup()
            self.signals.disconnected.emit(reason)
            return

        if self._stop.is_set():
            self._cleanup()
            self.signals.disconnected.emit("")
            return

        try:
            self._decoder = self._start_decoder()
        except OSError as e:
            self._cleanup()
            self.signals.disconnected.emit(f"Could not start ffmpeg: {e}")
            return

        threading.Thread(target=self._heartbeat, name="heartbeat", daemon=True).start()
        threading.Thread(target=self._read_frames, args=(self._decoder.stdout,),
                         name="decoder", daemon=True).start()
        self.signals.connected.emit()

        decoder_ok = True
        try:
            while not self._stop.is_set():
                data = self._tcp.recv(65536)
                if not data:
                    reason = "The camera closed the connection."
                    break
                self._handle_chunk(data)
                if decoder_ok:
                    try:
                        self._decoder.stdin.write(data)
                        self._decoder.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        # Keep the connection (and any recording) alive even
                        # if the display decoder dies.
                        decoder_ok = False
        except socket.timeout:
            reason = f"No video from the camera for {RECV_TIMEOUT} s."
        except OSError as e:
            if not self._stop.is_set():
                reason = f"Connection lost: {e}"
        finally:
            user_stopped = self._stop.is_set()
            self._cleanup()
        self.signals.disconnected.emit("" if user_stopped else reason)

    def _cleanup(self):
        self._stop.set()
        for sock in (self._tcp, self._udp):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        dec = self._decoder
        if dec is not None:
            # Terminate first: closing stdin flushes and could block on a full pipe.
            dec.terminate()
            try:
                dec.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                dec.wait(timeout=2)
            except subprocess.TimeoutExpired:
                dec.kill()


# ------------------------------------------------------------- conversion ---

class ConversionSignals(QObject):
    finished = pyqtSignal(str, str, str)  # raw path, mp4 path, error ("" = ok)


def convert_to_mp4(ffmpeg, raw_path, mp4_path, framerate):
    """Remux raw H.264 to MP4 (no re-encode). Returns an error string or ''."""
    raw_path, mp4_path = Path(raw_path), Path(mp4_path)
    if not raw_path.exists() or raw_path.stat().st_size == 0:
        raw_path.unlink(missing_ok=True)
        return "Nothing was recorded."
    part = mp4_path.with_name("." + mp4_path.name + ".part")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
           # +genpts/-r: the camera's SPS timing info gives wrong timestamps,
           # so generate them from the configured frame rate instead.
           "-fflags", "+genpts", "-r", str(framerate), "-f", "h264", "-i", str(raw_path),
           "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(part)]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, env=subprocess_env())
    except OSError as e:
        return str(e)
    if res.returncode != 0 or not part.exists() or part.stat().st_size == 0:
        part.unlink(missing_ok=True)
        return res.stderr.strip() or f"ffmpeg exited with code {res.returncode}"
    part.replace(mp4_path)
    raw_path.unlink(missing_ok=True)
    return ""


# -------------------------------------------------------- motion detection ---

class MotionDetector:
    """Watches the stream's decoded frames in a background thread.

    Each check compares a small, blurred greyscale copy of the newest frame
    with a slowly updated background picture. If at least `area_percent` of
    the picture changed in two checks in a row, it counts as motion and
    `last_motion` is set to the current time.monotonic().
    """

    WIDTH = 320          # frames are shrunk to this width before comparing
    INTERVAL = 0.2       # seconds between checks
    PIXEL_DELTA = 25     # brightness change (0-255) for a pixel to count as changed
    BG_RATE = 0.1        # how fast the background picture follows the scene
    WARMUP = 2.0         # seconds to learn the background before reporting motion
    HITS_NEEDED = 2      # consecutive checks over the threshold (filters noise)

    def __init__(self, stream, area_percent):
        self.stream = stream
        self.area_percent = area_percent
        self.level = 0.0         # % of the picture that changed in the last check
        self.last_motion = None  # time.monotonic() of the last detected motion
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="motion", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    @classmethod
    def _prepare(cls, img):
        w, h, bpl = img.width(), img.height(), img.bytesPerLine()
        ptr = img.constBits()
        ptr.setsize(h * bpl)
        rgb = np.frombuffer(ptr, np.uint8).reshape(h, bpl)[:, :w * 3]
        rgb = np.ascontiguousarray(rgb).reshape(h, w, 3)
        size = (cls.WIDTH, max(1, round(h * cls.WIDTH / w)))
        small = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        return cv2.GaussianBlur(gray, (7, 7), 0)

    def _run(self):
        background = None
        hits = 0
        last_count = -1
        started = time.monotonic()
        while not self._stop.wait(self.INTERVAL):
            count = self.stream.frame_count
            if count == last_count:
                continue
            last_count = count
            img = self.stream.latest_frame()
            if img is None or img.isNull():
                continue
            try:
                gray = self._prepare(img)
            except (ValueError, cv2.error):
                continue
            if background is None or background.shape != gray.shape:
                background = gray.astype(np.float32)
                continue
            diff = cv2.absdiff(gray, cv2.convertScaleAbs(background))
            cv2.accumulateWeighted(gray, background, self.BG_RATE)
            _, mask = cv2.threshold(diff, self.PIXEL_DELTA, 255, cv2.THRESH_BINARY)
            self.level = 100.0 * cv2.countNonZero(mask) / mask.size
            if time.monotonic() - started < self.WARMUP:
                continue
            hits = hits + 1 if self.level >= self.area_percent else 0
            if hits >= self.HITS_NEEDED:
                self.last_motion = time.monotonic()


# -------------------------------------------------------------------- GUI ---

class VideoLabel(QLabel):
    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setStyleSheet("background:#111; color:#aaa; font-size:16px;")
        self._overlay = ((), "")
        self.show_message("Not connected.\nJoin the camera's Wi-Fi, close the phone app, then press Connect.")

    def set_overlay(self, lines=(), color="#e74c3c"):
        """Show status lines (e.g. REC and elapsed time) over the top-left of the picture."""
        overlay = (tuple(lines), color)
        if overlay != self._overlay:
            self._overlay = overlay
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        lines, color = self._overlay
        pix = self.pixmap()
        if not lines or pix is None or pix.isNull():
            return
        # The pixmap is centred, so place the badge on the picture, not the bars.
        x = (self.width() - pix.width()) // 2 + 12
        y = (self.height() - pix.height()) // 2 + 12
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font = p.font()
        font.setPixelSize(18)
        font.setBold(True)
        p.setFont(font)
        fm = p.fontMetrics()
        pad = 8
        box = QRect(x, y, max(fm.horizontalAdvance(t) for t in lines) + 2 * pad,
                    fm.height() * len(lines) + 2 * pad)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 160))
        p.drawRoundedRect(box, 6, 6)
        p.setPen(QColor(color))
        for i, text in enumerate(lines):
            p.drawText(x + pad, y + pad + fm.ascent() + i * fm.height(), text)
        p.end()

    def show_message(self, text):
        self.clear()
        self.setText(text)

    def show_image(self, img):
        pix = QPixmap.fromImage(img).scaled(self.size(), Qt.KeepAspectRatio,
                                            Qt.SmoothTransformation)
        self.setPixmap(pix)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1150, 780)

        self.profiles, profiles_error = load_profiles()
        # Index into self.profiles of the selected profile; None = Default.
        # The first saved profile is selected at startup.
        self.profile_index = 0 if self.profiles else None
        self.cfg = self._profile_settings(self.profile_index)
        self.ffmpeg = find_ffmpeg()
        self.stream = None
        self.stream_profile_name = ""
        self.connected = False
        self.rec_started = None
        self.rec_raw_path = None
        self.motion_mode = False  # motion detection recording is armed
        self.detector = None      # MotionDetector while motion_mode is on
        self.conversions = []  # running conversion threads
        self._last_frame_count = 0
        self._fps_count = 0
        self._fps_time = time.monotonic()
        self.conv_signals = ConversionSignals()
        self.conv_signals.finished.connect(self.on_conversion_finished)

        tabs = QTabWidget()
        tabs.addTab(self._build_live_tab(), "Live View")
        tabs.addTab(self._build_recordings_tab(), "Recordings")
        tabs.addTab(self._build_settings_tab(), "Settings")
        tabs.currentChanged.connect(lambda i: i == 1 and self.refresh_recordings())
        self.tabs = tabs
        self.setCentralWidget(tabs)

        self.watcher = QFileSystemWatcher()
        self.watcher.directoryChanged.connect(lambda _: self.refresh_recordings())
        self._watch_recordings_dir()
        self.refresh_recordings()

        self.frame_timer = QTimer(self, interval=30, timeout=self.update_frame)
        self.frame_timer.start()
        self.status_timer = QTimer(self, interval=500, timeout=self.update_status)
        self.status_timer.start()
        self.motion_timer = QTimer(self, interval=250, timeout=self.update_motion)

        self.update_buttons()
        if profiles_error:
            QTimer.singleShot(0, lambda: QMessageBox.warning(self, APP_NAME, profiles_error))
        if not self.ffmpeg:
            QTimer.singleShot(0, lambda: QMessageBox.critical(
                self, APP_NAME,
                "ffmpeg was not found.\n\nInstall it with:\n  sudo apt install ffmpeg"))

    # ---- live tab ----

    def _build_live_tab(self):
        self.video = VideoLabel()

        self.btn_connect = QPushButton("Connect")
        self.btn_connect.clicked.connect(self.toggle_connection)
        # Same list as the Settings tab's; both always show the selected profile.
        self.cb_live_profile = QComboBox()
        self.cb_live_profile.setMinimumWidth(180)
        self.cb_live_profile.setMinimumHeight(36)
        self.cb_live_profile.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cb_live_profile.currentIndexChanged.connect(self.on_profile_selected)
        self.btn_rec_start = QPushButton("● Start Recording")
        self.btn_rec_start.setStyleSheet("QPushButton:enabled{color:#c0392b; font-weight:bold;}")
        self.btn_rec_start.clicked.connect(lambda: self.start_recording())
        self.btn_motion = QPushButton("◉ Motion Detection Record")
        self.btn_motion.setCheckable(True)
        self.btn_motion.setStyleSheet("QPushButton:enabled{color:#d35400; font-weight:bold;}")
        self.btn_motion.clicked.connect(self.toggle_motion_mode)
        if cv2 is None:
            self.btn_motion.setToolTip(
                "Needs OpenCV. Install it with:\n  sudo apt install python3-opencv")
        else:
            self.btn_motion.setToolTip(
                "Record automatically while there is motion in the picture.\n"
                "Recording stops after no motion for the time set in Settings.")
        self.btn_rec_stop = QPushButton("■ Stop Recording")
        self.btn_rec_stop.clicked.connect(self.stop_clicked)
        self.btn_snapshot = QPushButton("📷 Take Picture")
        self.btn_snapshot.clicked.connect(self.take_snapshot)
        btn_pics = QPushButton("Open Pictures Folder")
        btn_pics.clicked.connect(lambda: self._open_dir(self.cfg["snapshots_dir"]))

        for b in (self.btn_connect, self.btn_rec_start, self.btn_motion, self.btn_rec_stop,
                  self.btn_snapshot, btn_pics):
            b.setMinimumHeight(36)

        self.lbl_conn = QLabel()
        self.lbl_rec = QLabel()
        self.lbl_rec.setStyleSheet("color:#c0392b; font-weight:bold;")
        self.lbl_fps = QLabel()

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Camera:"))
        controls.addWidget(self.cb_live_profile)
        controls.addWidget(self.btn_connect)
        controls.addSpacing(16)
        controls.addWidget(self.btn_rec_start)
        controls.addWidget(self.btn_motion)
        controls.addWidget(self.btn_rec_stop)
        controls.addSpacing(16)
        controls.addWidget(self.btn_snapshot)
        controls.addWidget(btn_pics)
        controls.addStretch()

        info = QHBoxLayout()
        info.addWidget(self.lbl_conn)
        info.addStretch()
        info.addWidget(self.lbl_rec)
        info.addSpacing(16)
        info.addWidget(self.lbl_fps)

        lay = QVBoxLayout()
        lay.addWidget(self.video, 1)
        lay.addLayout(controls)
        lay.addLayout(info)
        w = QWidget()
        w.setLayout(lay)
        return w

    def toggle_connection(self):
        if self.stream is not None:
            self.disconnect_camera()
        else:
            self.connect_camera()

    def connect_camera(self):
        if not self.ffmpeg:
            QMessageBox.critical(self, APP_NAME, "ffmpeg is required. Install it with:\n  sudo apt install ffmpeg")
            return
        self.stream = CameraStream(self.cfg["camera_ip"], self.cfg["framerate"], self.ffmpeg)
        self.stream.signals.connected.connect(self.on_connected)
        self.stream.signals.disconnected.connect(self.on_disconnected)
        self._last_frame_count = 0
        self.stream_profile_name = self.profile_name()
        self.video.show_message(
            f"Connecting to {self.cfg['camera_ip']} (profile {self.stream_profile_name}) …")
        self.stream.start()
        self.update_buttons()

    def disconnect_camera(self):
        if self.stream is not None:
            self.stream.stop()

    def on_connected(self):
        self.connected = True
        self.video.show_message("Connected. Waiting for the first keyframe …")
        self.statusBar().showMessage("Connected to the camera.", 4000)
        self.update_buttons()

    def on_disconnected(self, reason):
        self.stop_motion_mode()
        if self.stream is not None and self.stream.recording:
            self.stop_recording()
        if self.stream is not None:
            self.stream.join(1)
        self.stream = None
        self.connected = False
        self.video.show_message(("Disconnected.\n" + reason) if reason else "Disconnected.")
        if reason:
            self.statusBar().showMessage(reason, 10000)
        self.update_buttons()

    def update_frame(self):
        if not self.stream or not self.connected:
            return
        count = self.stream.frame_count
        if count == self._last_frame_count:
            return
        self._fps_count += count - self._last_frame_count
        self._last_frame_count = count
        img = self.stream.latest_frame()
        if img is not None:
            self.video.show_image(img)

    def update_status(self):
        now = time.monotonic()
        if self.connected:
            self.lbl_conn.setText(
                f"● Connected to {self.stream.ip} (profile {self.stream_profile_name})"
                if self.stream else "")
            self.lbl_conn.setStyleSheet("color:#27ae60;")
            fps = self._fps_count / max(now - self._fps_time, 1e-6)
            self.lbl_fps.setText(f"{fps:.0f} fps")
        elif self.stream is not None:
            self.lbl_conn.setText(f"Connecting (profile {self.stream_profile_name}) …")
            self.lbl_conn.setStyleSheet("color:#e67e22;")
            self.lbl_fps.setText("")
        else:
            self.lbl_conn.setText(f"○ Not connected · profile {self.profile_name()}"
                                  f" (camera {self.cfg['camera_ip']})")
            self.lbl_conn.setStyleSheet("color:#888;")
            self.lbl_fps.setText("")
        self._fps_count, self._fps_time = 0, now

        converting = any(t.is_alive() for t in self.conversions)
        rec_color, idle_color = "#c0392b", "#d35400"
        if self.rec_started is not None and self.stream is not None:
            secs = int(now - self.rec_started)
            dot = "●" if secs % 2 == 0 else "○"
            rec = f"{dot} REC {fmt_duration(secs)}"
            parts = [rec, human_size(self.stream.rec_bytes)]
            overlay = [rec]
            if self.motion_mode and self.detector is not None:
                parts[0] += " (motion)"
                quiet = self.motion_quiet_seconds(now)
                if quiet >= 1.5:
                    left = fmt_duration(self.motion_hold_seconds() - quiet)
                    parts.append(f"no motion, stops in {left}")
                    overlay.append(f"No motion · stops in {left}")
                else:
                    parts.append("motion")
                    overlay.append("Motion")
            self.lbl_rec.setStyleSheet(f"color:{rec_color}; font-weight:bold;")
            self.lbl_rec.setText("  ·  ".join(parts))
            self.video.set_overlay(overlay, rec_color)
        elif self.motion_mode and self.detector is not None:
            text = (f"◉ MOTION DETECTION · waiting for motion"
                    f"  ·  activity {self.detector.level:.1f}%")
            if converting:
                text += "  ·  converting to MP4 …"
            self.lbl_rec.setStyleSheet(f"color:{idle_color}; font-weight:bold;")
            self.lbl_rec.setText(text)
            self.video.set_overlay(["◉ MOTION DETECTION", "Waiting for motion"], idle_color)
        else:
            self.lbl_rec.setStyleSheet(f"color:{rec_color}; font-weight:bold;")
            self.lbl_rec.setText("Converting to MP4 …" if converting else "")
            self.video.set_overlay()

    def update_buttons(self):
        recording = self.rec_started is not None
        self.btn_connect.setText("Disconnect" if self.stream is not None else "Connect")
        self.btn_rec_start.setEnabled(self.connected and not recording and not self.motion_mode)
        self.btn_motion.setEnabled(cv2 is not None and (
            self.motion_mode or (self.connected and not recording)))
        self.btn_motion.setChecked(self.motion_mode)
        self.btn_rec_stop.setEnabled(recording or self.motion_mode)
        self.btn_snapshot.setEnabled(self.connected)
        # Switching camera while connected would mix two cameras' settings.
        idle = self.stream is None
        for combo in self._profile_combos():
            combo.setEnabled(idle)
            combo.setToolTip("Camera profile to connect with" if idle
                             else "Disconnect from the camera to switch profiles.")
        self.btn_delete_profile.setEnabled(idle and self.profile_index is not None)

    def stop_clicked(self):
        """Stop button: ends the current recording and leaves motion detection mode."""
        self.stop_motion_mode()
        if self.rec_started is not None:
            self.stop_recording()

    # -- motion detection recording --

    def toggle_motion_mode(self):
        if self.motion_mode:
            self.stop_clicked()
        else:
            self.start_motion_mode()

    def start_motion_mode(self):
        if cv2 is None or not self.stream or not self.connected or self.rec_started is not None:
            self.update_buttons()
            return
        self.detector = MotionDetector(self.stream, float(self.cfg["motion_area_percent"]))
        self.detector.start()
        self.motion_mode = True
        self.motion_timer.start()
        self.statusBar().showMessage(
            "Motion detection on: recording starts when motion is detected.", 8000)
        self.update_buttons()
        self.update_status()

    def stop_motion_mode(self):
        if not self.motion_mode:
            return
        self.motion_mode = False
        self.motion_timer.stop()
        if self.detector is not None:
            self.detector.stop()
            self.detector = None
        self.statusBar().showMessage("Motion detection off.", 5000)
        self.update_buttons()
        self.update_status()

    def motion_hold_seconds(self):
        return float(self.cfg["motion_hold_minutes"]) * 60

    def motion_quiet_seconds(self, now=None):
        """Seconds since the detector last saw motion (infinite if never)."""
        last = self.detector.last_motion if self.detector else None
        if last is None:
            return float("inf")
        return (now or time.monotonic()) - last

    def update_motion(self):
        """Starts a recording on motion and stops it after the hold time without motion."""
        if not self.motion_mode or self.detector is None:
            return
        quiet = self.motion_quiet_seconds()
        if self.rec_started is None:
            if quiet < 1.0:
                self.start_recording(prefix="motion")
        elif quiet >= self.motion_hold_seconds():
            self.stop_recording()

    # -- recording --

    def start_recording(self, prefix="recording"):
        if not self.stream or not self.connected:
            return
        rec_dir = Path(self.cfg["recordings_dir"])
        try:
            rec_dir.mkdir(parents=True, exist_ok=True)
            raw = rec_dir / f"{prefix}_{timestamp()}.h264"
            self.stream.start_recording(raw)
        except OSError as e:
            # Leave motion mode first so its timer does not retry (and stack
            # message boxes) while this one is open.
            self.stop_motion_mode()
            QMessageBox.warning(self, APP_NAME, f"Cannot start recording:\n{e}")
            return
        self.rec_raw_path = raw
        self.rec_started = time.monotonic()
        self.statusBar().showMessage(f"Recording to {raw.with_suffix('.mp4').name}")
        self.update_buttons()
        self.update_status()

    def stop_recording(self, wait=False):
        raw = self.stream.stop_recording() if self.stream else None
        raw = raw or self.rec_raw_path
        self.rec_started = None
        self.rec_raw_path = None
        self.update_buttons()
        if raw is None:
            return
        mp4 = raw.with_suffix(".mp4")
        self.statusBar().showMessage(f"Converting {raw.name} to MP4 …")
        t = threading.Thread(target=self._convert_worker,
                             args=(raw, mp4, self.cfg["framerate"]), daemon=False)
        self.conversions.append(t)
        t.start()
        if wait:
            t.join()
        self.update_status()

    def _convert_worker(self, raw, mp4, fps):
        err = convert_to_mp4(self.ffmpeg, raw, mp4, fps)
        try:
            self.conv_signals.finished.emit(str(raw), str(mp4), err)
        except RuntimeError:
            pass  # window already closed

    def on_conversion_finished(self, raw, mp4, err):
        self.conversions = [t for t in self.conversions if t.is_alive()]
        if err:
            msg = f"Could not convert {Path(raw).name} to MP4:\n{err}"
            if Path(raw).exists():
                msg += f"\n\nThe raw recording was kept at:\n{raw}"
            QMessageBox.warning(self, APP_NAME, msg)
        else:
            self.statusBar().showMessage(f"Saved recording {Path(mp4).name}", 8000)
        self.refresh_recordings()

    def take_snapshot(self):
        img = self.stream.latest_frame() if self.stream else None
        if img is None:
            self.statusBar().showMessage("No picture yet - wait for the video to appear.", 4000)
            return
        snap_dir = Path(self.cfg["snapshots_dir"])
        try:
            snap_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Cannot create {snap_dir}:\n{e}")
            return
        ms = datetime.now().strftime("%f")[:3]
        path = snap_dir / f"image_{timestamp()}-{ms}.jpg"
        if img.save(str(path), "JPG", 95):
            self.statusBar().showMessage(f"Picture saved: {path}", 6000)
            self._flash()
        else:
            QMessageBox.warning(self, APP_NAME, f"Could not save the picture to:\n{path}")

    def _flash(self):
        self.video.setStyleSheet("background:#111; border:4px solid white;")
        QTimer.singleShot(150, lambda: self.video.setStyleSheet(
            "background:#111; color:#aaa; font-size:16px;"))

    # ---- recordings tab ----

    def _build_recordings_tab(self):
        self.lbl_rec_dir = QLabel()
        self.lbl_rec_dir.setTextInteractionFlags(Qt.TextSelectableByMouse)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self.refresh_recordings)
        btn_open = QPushButton("Open Folder")
        btn_open.clicked.connect(lambda: self._open_dir(self.cfg["recordings_dir"]))

        top = QHBoxLayout()
        top.addWidget(self.lbl_rec_dir, 1)
        top.addWidget(btn_refresh)
        top.addWidget(btn_open)

        t = QTableWidget(0, 5)
        t.setHorizontalHeaderLabels(["Recording", "Date", "Size", "", ""])
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        hdr = t.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2, 3, 4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        t.cellDoubleClicked.connect(lambda row, _: self._play(t.item(row, 0).data(Qt.UserRole)))
        self.rec_table = t

        self.lbl_empty = QLabel("No recordings yet.")
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        self.lbl_empty.setStyleSheet("color:#888;")

        lay = QVBoxLayout()
        lay.addLayout(top)
        lay.addWidget(t, 1)
        lay.addWidget(self.lbl_empty)
        w = QWidget()
        w.setLayout(lay)
        return w

    def refresh_recordings(self):
        rec_dir = Path(self.cfg["recordings_dir"])
        self.lbl_rec_dir.setText(f"Folder: {rec_dir}")
        files = []
        if rec_dir.is_dir():
            for p in rec_dir.glob("*.mp4"):
                try:
                    files.append((p, p.stat()))
                except OSError:
                    pass
        files.sort(key=lambda x: x[1].st_mtime, reverse=True)

        t = self.rec_table
        t.setRowCount(0)
        t.setRowCount(len(files))
        for row, (p, st) in enumerate(files):
            name = QTableWidgetItem(p.name)
            name.setData(Qt.UserRole, str(p))
            name.setToolTip(str(p))
            date = QTableWidgetItem(datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"))
            size = QTableWidgetItem(human_size(st.st_size))
            size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            t.setItem(row, 0, name)
            t.setItem(row, 1, date)
            t.setItem(row, 2, size)

            play = QPushButton("▶ Play")
            play.clicked.connect(lambda _, path=str(p): self._play(path))
            delete = QPushButton("🗑 Delete")
            delete.setStyleSheet("color:#c0392b;")
            delete.clicked.connect(lambda _, path=str(p): self._delete(path))
            t.setCellWidget(row, 3, play)
            t.setCellWidget(row, 4, delete)
        t.resizeRowsToContents()
        self.lbl_empty.setVisible(not files)

    def _play(self, path):
        if not Path(path).exists():
            self.refresh_recordings()
            return
        try:
            open_with_default_app(path)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Could not open the video player:\n{e}")

    def _delete(self, path):
        name = Path(path).name
        answer = QMessageBox.question(self, APP_NAME, f"Delete {name}?\n\nThis cannot be undone.",
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            Path(path).unlink(missing_ok=True)
            self.statusBar().showMessage(f"Deleted {name}", 5000)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Could not delete {name}:\n{e}")
        self.refresh_recordings()

    def _watch_recordings_dir(self):
        if self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())
        rec_dir = Path(self.cfg["recordings_dir"])
        if rec_dir.is_dir():
            self.watcher.addPath(str(rec_dir))

    def _open_dir(self, path):
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
            open_with_default_app(path)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Could not open {path}:\n{e}")

    # ---- settings tab ----

    def _build_settings_tab(self):
        # Profile selector, outside the group: index 0 is the built-in Default
        # profile, index i + 1 is self.profiles[i].
        self.cb_profile = QComboBox()
        self.cb_profile.setMinimumWidth(280)
        self.cb_profile.currentIndexChanged.connect(self.on_profile_selected)
        self.btn_delete_profile = QPushButton("Delete Profile")
        self.btn_delete_profile.clicked.connect(self.delete_profile)
        selector = QHBoxLayout()
        selector.addWidget(QLabel("Camera profile:"))
        selector.addWidget(self.cb_profile)
        selector.addWidget(self.btn_delete_profile)
        selector.addStretch()

        self.ed_name = QLineEdit()
        self.ed_name.setMaxLength(60)
        self.ed_ip = QLineEdit()
        self.ed_ip.setPlaceholderText("e.g. 192.168.34.1")
        self.ed_rec_dir = QLineEdit()
        self.ed_snap_dir = QLineEdit()
        self.sp_fps = QSpinBox()
        self.sp_fps.setRange(1, 120)
        self.sp_fps.setSuffix(" fps")
        self.sp_fps.setToolTip("Raw H.264 has no timestamps; set the camera's real frame rate (usually 25 or 30).")
        self.sp_hold = QDoubleSpinBox()
        self.sp_hold.setRange(0.1, 600)
        self.sp_hold.setDecimals(1)
        self.sp_hold.setSingleStep(0.5)
        self.sp_hold.setSuffix(" min")
        self.sp_hold.setToolTip(
            "Motion detection recording keeps recording this long after the last motion.\n"
            "New motion within this time restarts the countdown.")
        self.sp_area = QDoubleSpinBox()
        self.sp_area.setRange(0.01, 50)
        self.sp_area.setDecimals(2)
        self.sp_area.setSingleStep(0.1)
        self.sp_area.setSuffix(" %")
        self.sp_area.setToolTip(
            "How much of the picture must change to count as motion.\n"
            "Lower is more sensitive. While motion detection is on, the live view\n"
            "shows the current activity level to help you choose a value.")
        self.lbl_profile_hint = QLabel()
        self.lbl_profile_hint.setWordWrap(True)
        self.lbl_profile_hint.setStyleSheet("color:#888;")

        def dir_row(edit):
            btn = QPushButton("Browse …")
            btn.clicked.connect(lambda: self._browse(edit))
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(btn)
            return row

        group = QGroupBox("Profile settings")
        form = QFormLayout(group)
        form.setContentsMargins(12, 16, 12, 12)
        form.setVerticalSpacing(10)
        form.addRow(self.lbl_profile_hint)
        form.addRow("Camera profile name:", self.ed_name)
        form.addRow("Camera IP address:", self.ed_ip)
        form.addRow("Recordings folder:", dir_row(self.ed_rec_dir))
        form.addRow("Pictures folder:", dir_row(self.ed_snap_dir))
        form.addRow("Video frame rate:", self.sp_fps)
        form.addRow("Motion recording stop delay:", self.sp_hold)
        form.addRow("Motion sensitivity (changed area):", self.sp_area)

        btn_save = QPushButton("Save Settings")
        btn_save.setMinimumHeight(34)
        btn_save.clicked.connect(self.save_settings)
        btn_defaults = QPushButton("Restore Defaults")
        btn_defaults.clicked.connect(self.restore_defaults)
        buttons = QHBoxLayout()
        buttons.addWidget(btn_save)
        buttons.addWidget(btn_defaults)
        buttons.addStretch()

        note = QLabel(f"Camera profiles are stored in {PROFILES_PATH}")
        note.setStyleSheet("color:#888;")
        note.setTextInteractionFlags(Qt.TextSelectableByMouse)

        lay = QVBoxLayout()
        lay.addLayout(selector)
        lay.addSpacing(8)
        lay.addWidget(group)
        lay.addSpacing(4)
        lay.addLayout(buttons)
        lay.addStretch()
        lay.addWidget(note)
        w = QWidget()
        w.setLayout(lay)

        self._fill_profile_combo()
        self._load_form()
        return w

    # -- camera profiles --

    def _profile_settings(self, index):
        """Saved settings of a profile (index None = Default), as a new dict."""
        return dict(DEFAULT_CONFIG if index is None else self.profiles[index]["settings"])

    def profile_name(self, index=...):
        index = self.profile_index if index is ... else index
        return DEFAULT_PROFILE_NAME if index is None else self.profiles[index]["name"]

    def _profile_combos(self):
        """The profile lists: Live View (next to Connect) and Settings."""
        return (self.cb_live_profile, self.cb_profile)

    def _fill_profile_combo(self):
        names = [DEFAULT_PROFILE_NAME] + [p["name"] for p in self.profiles]
        for combo in self._profile_combos():
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(names)
            combo.blockSignals(False)
        self._show_selected_profile()

    def _show_selected_profile(self):
        index = 0 if self.profile_index is None else self.profile_index + 1
        for combo in self._profile_combos():
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

    def _load_form(self):
        """Show the selected profile's saved settings in the form."""
        cfg = self._profile_settings(self.profile_index)
        is_default = self.profile_index is None
        self.ed_name.setText("" if is_default else self.profile_name())
        self.ed_name.setPlaceholderText("Name for a new profile, e.g. Garage cam" if is_default else "")
        self.ed_ip.setText(cfg["camera_ip"])
        self.ed_rec_dir.setText(cfg["recordings_dir"])
        self.ed_snap_dir.setText(cfg["snapshots_dir"])
        self.sp_fps.setValue(int(cfg["framerate"]))
        self.sp_hold.setValue(float(cfg["motion_hold_minutes"]))
        self.sp_area.setValue(float(cfg["motion_area_percent"]))
        if is_default:
            self.lbl_profile_hint.setText(
                "The Default profile cannot be changed. To save a camera, enter a "
                "profile name, change the settings and press Save Settings: they "
                "are saved as a new profile.")
        else:
            self.lbl_profile_hint.setText(
                f"Save Settings updates the profile “{self.profile_name()}”.")
        self._form_snapshot = self._form_state()

    def _form_state(self):
        return (self.ed_name.text().strip(), self.ed_ip.text().strip(),
                self.ed_rec_dir.text().strip(), self.ed_snap_dir.text().strip(),
                self.sp_fps.value(), self.sp_hold.value(), self.sp_area.value())

    def _apply_settings(self, cfg):
        """Make `cfg` the settings the app uses (connect, recording, pictures)."""
        self.cfg = cfg
        if self.detector is not None:
            self.detector.area_percent = cfg["motion_area_percent"]
        self._watch_recordings_dir()
        self.refresh_recordings()
        self.update_buttons()
        self.update_status()

    def _select_profile(self, index):
        self.profile_index = index
        self._show_selected_profile()
        self._apply_settings(self._profile_settings(index))
        self._load_form()

    def on_profile_selected(self, combo_index):
        index = None if combo_index <= 0 else combo_index - 1
        if index == self.profile_index:
            return
        if self._form_state() != self._form_snapshot:
            answer = QMessageBox.question(
                self, APP_NAME,
                f"The changes to profile “{self.profile_name()}” in the Settings tab "
                "are not saved.\n\n"
                "Discard them and switch profile?",
                QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer != QMessageBox.Discard:
                self._show_selected_profile()
                return
        self._select_profile(index)
        self.statusBar().showMessage(f"Camera profile “{self.profile_name()}” selected.", 5000)

    def _store_profiles(self, profiles):
        """Save the profile list to disk; on success make it current. Returns success."""
        try:
            save_profiles(profiles)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Could not save the camera profiles:\n{e}")
            return False
        self.profiles = profiles
        return True

    def _read_form_settings(self):
        """Validated settings from the form, or None (after telling the user why)."""
        ip = self.ed_ip.text().strip()
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            if not re.fullmatch(r"[A-Za-z0-9.-]+", ip):
                QMessageBox.warning(self, APP_NAME, f"'{ip}' is not a valid IP address or host name.")
                return None
        if not self.ed_rec_dir.text().strip() or not self.ed_snap_dir.text().strip():
            QMessageBox.warning(self, APP_NAME, "Please choose both folders.")
            return None
        cfg = {
            "camera_ip": ip,
            "recordings_dir": str(Path(self.ed_rec_dir.text().strip()).expanduser()),
            "snapshots_dir": str(Path(self.ed_snap_dir.text().strip()).expanduser()),
            "framerate": self.sp_fps.value(),
            "motion_hold_minutes": self.sp_hold.value(),
            "motion_area_percent": self.sp_area.value(),
        }
        for key in ("recordings_dir", "snapshots_dir"):
            try:
                Path(cfg[key]).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, f"Cannot use folder {cfg[key]}:\n{e}")
                return None
        return cfg

    def _read_form_name(self):
        """Validated profile name from the form, or None (after telling the user why)."""
        name = " ".join(self.ed_name.text().split())
        problem = None
        if not name:
            problem = ("Enter a camera profile name to save these settings as a new profile."
                       if self.profile_index is None else "Enter a camera profile name.")
        elif is_reserved_profile_name(name):
            problem = f"“{DEFAULT_PROFILE_NAME}” is the built-in profile. Choose another name."
        elif any(i != self.profile_index and p["name"].casefold() == name.casefold()
                 for i, p in enumerate(self.profiles)):
            problem = f"A profile named “{name}” already exists. Choose another name."
        if problem:
            QMessageBox.warning(self, APP_NAME, problem)
            self.ed_name.setFocus()
            return None
        return name

    def save_settings(self):
        """Save the form as a new profile (Default selected) or update the selected one."""
        name = self._read_form_name()
        if name is None:
            return
        cfg = self._read_form_settings()
        if cfg is None:
            return
        profiles = list(self.profiles)
        entry = {"name": name, "settings": cfg}
        created = self.profile_index is None
        if created:
            profiles.append(entry)
            index = len(profiles) - 1
        else:
            profiles[self.profile_index] = entry
            index = self.profile_index
        if not self._store_profiles(profiles):
            return
        self.profile_index = index
        self._fill_profile_combo()
        self._apply_settings(dict(cfg))
        self._load_form()
        msg = (f"New camera profile “{name}” saved." if created
               else f"Camera profile “{name}” saved.")
        stream = self.stream
        if stream is not None and (stream.ip != cfg["camera_ip"] or stream.framerate != cfg["framerate"]):
            msg += " Reconnect to the camera for the new IP / frame rate to take effect."
        self.statusBar().showMessage(msg, 8000)

    def restore_defaults(self):
        """Reset the selected profile to the Default profile's settings."""
        if self.profile_index is None:
            self._load_form()  # Default itself never changes: just drop the edits.
            return
        name = self.profile_name()
        answer = QMessageBox.question(
            self, APP_NAME,
            f"Replace the settings of profile “{name}” with the default settings?\n\n"
            "The profile keeps its name. This is saved immediately.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        profiles = list(self.profiles)
        profiles[self.profile_index] = {"name": name, "settings": dict(DEFAULT_CONFIG)}
        if not self._store_profiles(profiles):
            return
        self._select_profile(self.profile_index)
        self.statusBar().showMessage(f"Default settings restored for profile “{name}”.", 8000)

    def delete_profile(self):
        if self.profile_index is None:
            return
        name = self.profile_name()
        answer = QMessageBox.question(
            self, APP_NAME, f"Delete the camera profile “{name}”?\n\n"
            "Its recordings and pictures are not deleted.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        profiles = [p for i, p in enumerate(self.profiles) if i != self.profile_index]
        if not self._store_profiles(profiles):
            return
        self.profile_index = 0 if profiles else None
        self._fill_profile_combo()
        self._select_profile(self.profile_index)
        self.statusBar().showMessage(f"Camera profile “{name}” deleted.", 5000)

    def _browse(self, edit):
        d = QFileDialog.getExistingDirectory(self, "Choose folder", edit.text() or str(Path.home()))
        if d:
            edit.setText(d)

    # ---- shutdown ----

    def closeEvent(self, event):
        self.stop_motion_mode()
        if self.rec_started is not None:
            self.statusBar().showMessage("Finishing recording …")
            QApplication.setOverrideCursor(Qt.WaitCursor)
            self.stop_recording(wait=True)
            QApplication.restoreOverrideCursor()
        if self.stream is not None:
            self.stream.signals.disconnected.disconnect()
            self.stream.stop()
            self.stream.join(3)
        for t in self.conversions:
            t.join()
        super().closeEvent(event)


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("camviewer")
    win = MainWindow()
    win.show()
    if "--connect" in sys.argv[1:]:
        QTimer.singleShot(0, win.connect_camera)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
