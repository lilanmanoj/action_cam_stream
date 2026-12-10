# CamViewer

CamViewer is a desktop app for Linux that shows the live video from a cheap
Wi-Fi action (sport) camera and records it, without the phone app. It
connects to the camera over its own Wi-Fi network.

## Features

- **Live view** of the camera's video.
- **Recording while you watch.** Recording does not slow down the live view.
  When you stop, the recording is converted to MP4 automatically (no
  re-encoding, so there is no quality loss) and saved as
  `recording_YYYY-MM-DD_HH-MM-SS.mp4`. While recording, a blinking red
  `REC` badge with the elapsed time is shown on the picture.
- **Motion detection recording.** Records automatically while something
  moves in the picture. After the motion stops it keeps recording for a stop
  delay you choose (in minutes); new motion during that time restarts the
  countdown. Each clip is converted to MP4 like a normal recording and saved
  as `motion_YYYY-MM-DD_HH-MM-SS.mp4`.
- **Pictures while you watch** at full resolution, saved as
  `image_YYYY-MM-DD_HH-MM-SS-mmm.jpg`.
- **Recordings tab** that lists the saved MP4s, newest first, each with a
  **Play** button (opens your default video player) and a **Delete** button.
- **Camera profiles.** Save the settings of each camera (IP address, folders,
  frame rate, motion detection options) as a named profile and pick the
  camera from the **Camera** list next to **Connect** before you connect.

## Requirements

- Linux on x86-64 with a desktop (X11 or Wayland)
- `ffmpeg`, which CamViewer uses to decode and convert the video
- A video player for the **Play** button (for example VLC, mpv, Celluloid or
  Dragon Player)
- Wi-Fi to connect to the camera

The ready-made `CamViewer` file includes Python and Qt. You need these only to
run CamViewer from source or to rebuild it:

- Python 3.9 or newer
- PyQt5 (`python3-pyqt5`)
- OpenCV and NumPy (`python3-opencv`), needed only for motion detection
  recording. Without them the rest of the app works and the **Motion
  Detection Record** button is greyed out.
- `python3-venv`, needed only by `build.sh`

## Installation

### 1. Install ffmpeg

```bash
sudo apt install ffmpeg            # Debian / Ubuntu / Mint
sudo dnf install ffmpeg            # Fedora (with RPM Fusion enabled)
sudo pacman -S ffmpeg              # Arch / Manjaro
```

### 2. Get CamViewer

**Option A: use the ready-made executable.** Copy `CamViewer` to any folder
and make sure it can run:

```bash
chmod +x CamViewer
```

**Option B: run from source.**

```bash
sudo apt install python3-pyqt5 python3-opencv
python3 camviewer.py
```

**Option C: build the executable yourself.** Use this if the ready-made one
does not run on your system (see Troubleshooting).

```bash
sudo apt install python3-venv
./build.sh                         # writes ./CamViewer
```

### 3. Optional: add CamViewer to the application menu

```bash
mkdir -p ~/.local/bin ~/.local/share/applications
cp CamViewer ~/.local/bin/
cat > ~/.local/share/applications/camviewer.desktop <<EOF
[Desktop Entry]
Type=Application
Name=CamViewer
Comment=Live view and recording for the Wi-Fi action camera
Exec=$HOME/.local/bin/CamViewer
Icon=camera-video
Terminal=false
Categories=AudioVideo;Video;
EOF
```

CamViewer then appears in the application launcher. You can pin it to the
taskbar or copy the `.desktop` file to the desktop.

## Usage

1. Turn on the camera's Wi-Fi mode and connect the laptop to the camera's
   Wi-Fi network:
   ```bash
   nmcli device wifi connect "CAMERA_SSID" password "PASSWORD"
   ```
2. **Close the camera app on your phone.** The camera accepts only one client
   at a time.
3. Start CamViewer: double-click `CamViewer`, or run it from a terminal:
   ```bash
   ./CamViewer              # open the app
   ./CamViewer --connect    # open the app and connect straight away
   ```
4. The first time, open the **Settings** tab and create a profile for your
   camera: with **Default** selected, enter a **Camera profile name**, check
   the camera IP and the folders, and press **Save Settings** (see
   [Camera profiles](#camera-profiles)).
5. In **Live View**, choose the camera in the **Camera** list next to
   **Connect**, then press **Connect**. The picture appears after about a
   second.
   - **● Start Recording** / **■ Stop Recording** record the stream. The red
     `REC` badge on the picture and the counter below it show the length and
     size. After you stop, wait a moment while the recording is converted to
     MP4.
   - **◉ Motion Detection Record** turns on motion detection mode. The
     picture shows `MOTION DETECTION · Waiting for motion` until something
     moves, then a recording starts and the `REC` badge shows its length.
     When the motion stops, the badge counts down the stop delay
     (`No motion · stops in …`). If something moves again before the
     countdown ends, the countdown restarts and the same recording continues.
     When it ends, the clip is converted to MP4 and the app waits for the
     next motion. Press **■ Stop Recording** (or **◉ Motion Detection
     Record** again) to end the current clip and leave motion detection
     mode.
   - **📷 Take Picture** saves the current frame.
   - **Open Pictures Folder** opens the pictures folder in your file manager.
6. Open the **Recordings** tab to play or delete recordings. Double-clicking a
   row also plays it.

If you close the app while recording, the recording is finished and converted
before the app exits.

### Camera profiles

Each camera's settings are saved as a named profile. The profile that
**Connect**, recording and pictures use is chosen in the **Camera** list next
to **Connect** in **Live View**, or in the **Camera profile** list at the top
of the **Settings** tab. Both lists always show the same profile. The
settings of the selected profile are shown in the **Profile settings** group
in the **Settings** tab.

- **Default** is a built-in profile with the default settings. It is always in
  the list and cannot be changed. When you have no profiles of your own,
  Default is used.
- **Create a profile:** select **Default**, enter a **Camera profile name**,
  change the settings and press **Save Settings**. The new profile is added to
  the list and selected.
- **Change a profile:** select it, change the settings (or its name) and press
  **Save Settings**. If you switch to another profile without saving, CamViewer
  asks whether to discard the changes.
- **Restore Defaults** copies the Default settings into the selected profile
  and saves it. The profile keeps its name, and other profiles do not change.
  With Default selected, it only undoes changes you have not saved.
- **Delete Profile** removes the selected profile. Its recordings and pictures
  are kept.
- When CamViewer starts, the first profile in the list is selected.
- You cannot switch or delete profiles while connected. Disconnect first.

### Settings

| Setting | Default | Notes |
|---|---|---|
| Camera profile name | | Must be unique. `Default` is reserved for the built-in profile. |
| Camera IP address | `192.168.34.1` | Usually the gateway of the camera's Wi-Fi network. |
| Recordings folder | `~/Videos/CamViewer` | Where MP4 recordings are saved. The Recordings tab lists this folder. |
| Pictures folder | `~/Pictures/CamViewer` | Where pictures are saved. |
| Video frame rate | `30 fps` | The camera's real frame rate, usually 25 or 30. It sets the playback speed of recordings. |
| Motion recording stop delay | `1.0 min` | How long motion detection recording keeps recording after the last motion. |
| Motion sensitivity (changed area) | `0.50 %` | How much of the picture must change to count as motion. Lower is more sensitive. |

Profiles are stored in `~/.config/camviewer/profiles.json`. Delete that file
to remove all profiles. If you used CamViewer before profiles were added, your
old settings (`~/.config/camviewer/config.json`) are copied into a profile
named **My Camera** the first time the new version starts. If
`profiles.json` cannot be read, it is renamed to `profiles.json.bad` and
CamViewer starts with only the Default profile.

## Troubleshooting

### Starting the app

| Problem | Fix |
|---|---|
| Double-clicking `CamViewer` does nothing, or opens it in a text editor or archive tool | Make it executable: `chmod +x CamViewer`. In Dolphin (KDE), if asked, choose **Execute**. GNOME Files (Nautilus) does not run programs on double-click, so use the menu entry from Installation step 3 or start it from a terminal. |
| `Permission denied` even after `chmod +x` | The drive is mounted with `noexec` (common for USB sticks and NTFS/exFAT partitions). Copy `CamViewer` to your home folder, e.g. `~/.local/bin/`. |
| `GLIBC_2.xx not found` or other library errors | The ready-made executable was built on a newer Linux than yours. Build your own with `./build.sh` (Installation option C), or run from source. |
| `qt.qpa.plugin: Could not load the Qt platform plugin "xcb"` | Install the X11 libraries: `sudo apt install libxcb-xinerama0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxkbcommon-x11-0`. On Wayland you can also try `QT_QPA_PLATFORM=wayland ./CamViewer`. |
| Window is tiny or blurry on a high-resolution screen | Start with `QT_SCALE_FACTOR=1.5 ./CamViewer` (adjust the number). |
| "ffmpeg was not found" message | Install ffmpeg (Installation step 1) and restart CamViewer. |
| `./build.sh` fails with `ensurepip is not available` | `sudo apt install python3-venv`, then delete the `.venv` folder and run `./build.sh` again. |

### Connecting to the camera

| Problem | Fix |
|---|---|
| `Could not connect to the camera …: Connection refused` or `timed out` | Check that the laptop is on the camera's Wi-Fi, the camera's Wi-Fi mode is on, and **the phone app is closed**. Turning the camera's Wi-Fi off and on again often helps. |
| `Network is unreachable` or `No route to host` | The laptop is not on the camera's network. Reconnect to the camera's Wi-Fi. A VPN can also take over the route, so turn it off while using the camera. |
| Not sure what the camera's IP is | While connected to the camera's Wi-Fi, run `ip route \| grep default`. The address after `via` is the camera. Enter it in your camera profile in **Settings**, save, then press **Connect**. |
| `No video from the camera for 5 s` | The camera stopped streaming, usually because of weak Wi-Fi, another device connecting, or the camera going to sleep. Move closer and press **Connect** again. |
| Stuck on "Waiting for the first keyframe" | Wait a few seconds. If nothing appears, press **Disconnect** then **Connect**, and power-cycle the camera's Wi-Fi if needed. |
| Green or smeared picture for the first second | Normal: the picture is fixed when the first full frame (keyframe) arrives. |
| Picture freezes or stutters | The Wi-Fi signal is weak or busy. Keep the laptop close to the camera and turn off other devices connected to it. |
| No internet while using the camera | Expected: the camera's Wi-Fi has no internet. Use Ethernet or a second Wi-Fi adapter if you need both. |

### Recordings and pictures

| Problem | Fix |
|---|---|
| Recordings play too fast or too slow | Set **Video frame rate** in Settings to the camera's real frame rate (try 25 and 30). It applies to recordings you stop after saving. |
| **Play** does nothing | No default video player is set for MP4. Install one (e.g. `sudo apt install vlc`) and set it as default: `xdg-mime default vlc.desktop video/mp4`. |
| "Could not convert … to MP4" | The raw recording is kept as a `.h264` file in the recordings folder. Convert it by hand: `ffmpeg -fflags +genpts -r 30 -f h264 -i FILE.h264 -c copy FILE.mp4` |
| A recording or picture fails to save | Check that the folder in Settings exists, is writable, and the disk is not full (`df -h`). |
| Motion detection records when nothing is moving (noise, flicker, leaves) | Raise **Motion sensitivity** in Settings. While motion detection is on, the line below the picture shows the current `activity` level; set the sensitivity above the level you see when nothing important is moving. |
| Motion detection misses small or distant movement | Lower **Motion sensitivity** in Settings. |
| **Motion Detection Record** is greyed out | OpenCV is missing when running from source: `sudo apt install python3-opencv`. |
| New recordings do not show in the list | Press **Refresh** in the Recordings tab, and check that the recordings folder in Settings is the one you expect. |

## Project files

| File | Purpose |
|---|---|
| `camviewer.py` | Application source code |
| `CamViewer` | Standalone executable, built by `build.sh` |
| `build.sh` | Builds `CamViewer` with PyInstaller in a local `.venv` |
