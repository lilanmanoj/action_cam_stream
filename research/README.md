# Researching cheap action camera live stream and recording

View, record and convert the live video from a Wi-Fi sport camera on a Linux
laptop, without the Android app.

- Camera Wi-Fi gateway/IP: `192.168.34.1` (change `CAM` in `camlive.py` if yours differs)
- Video: raw H.264 (Annex B) over TCP port 8080
- Control: UDP ports 20000 and 20001 (proprietary commands)

## Requirements

```bash
sudo apt install ffmpeg nmap tshark wireshark
```

(`ffmpeg` gives `ffplay`/`ffprobe`/`ffmpeg`; `nmap`, `tshark` and `wireshark`
are only needed for the discovery steps.)

## Quick start

1. Connect the laptop to the camera's Wi-Fi:
   ```bash
   nmcli device wifi connect "CAMERA_SSID" password "PASSWORD"
   ```
2. **Close the camera app on the phone** (the camera accepts one client at a time).
3. Run:
   ```bash
   cd research
   python3 camlive.py | ffplay -f h264 -framerate 30 -fflags nobuffer -flags low_delay -probesize 32 -analyzeduration 0 -framedrop -i -
   ```

While connected to the camera's Wi-Fi the laptop has no internet unless it has
a second adapter or Ethernet.

## Record while watching

```bash
python3 camlive.py | tee ~/cam.h264 | ffplay -f h264 -framerate 30 -fflags nobuffer -probesize 32 -i -
```

A little extra lag while recording was observed, but it works.

## Convert the recording to MP4

```bash
ffmpeg -fflags +genpts -r 30 -f h264 -i ~/cam.h264 -c copy ~/cam.mp4
```

`-c copy` does not re-encode, so it is fast and lossless. `-fflags +genpts
-r 30` is needed: with only `-framerate 30` the camera's own timing info gives
broken timestamps (a 27 s clip came out as 1.7 s). The `-framerate`
value should match the camera's real frame rate (25 or 30).

## Record only (no window)

```bash
python3 camlive.py > ~/cam.h264
```

Stop with Ctrl-C, then convert as above.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| Nothing appears, or timeout | The camera did not start streaming. Make sure the phone app is closed, you are on the camera's Wi-Fi, and try power-cycling the camera's Wi-Fi mode. |
| Picture appears then freezes | The keepalive is not reaching the camera. Check the Wi-Fi signal and that nothing else is connected. |
| Video plays too fast or slow | Raw H.264 has no timestamps. Change `-framerate` (25 or 30). |
| Green or smeared picture at the start | Normal until the first keyframe arrives (about a second). |
| Extra lag while recording | Untested ideas: add `-sync ext` to `ffplay`, record with `python3 camlive.py > file` and watch from a second terminal instead, or lower `-framerate` mismatch by setting the camera's real fps. |

## How this was figured out

The app does not use a standard protocol (no RTSP, and plain HTTP gets no
reply), so the steps below were used to learn how it works.

### 1. Find the camera and its open ports

```bash
ip route | grep default          # the gateway is the camera
nmap -p- -T4 192.168.34.1
```

Result: TCP 8080, 8081 and 30000 were open. A plain `curl`, `ffplay` or
RTSP probe to them got no answer, so the camera waits for a command before it
sends video.

### 2. Capture what the phone app does

1. Install **PCAPdroid** on the phone (no root needed).
2. Choose the camera app as the target, enable "PCAP dump", start capture.
3. Connect the phone to the camera's Wi-Fi, open the app, watch the live view
   for about 20 seconds, stop the capture.
4. Copy the `.pcap` file to the laptop.

### 3. Analyse the pcap with tshark

Which conversations carry the data:

```bash
tshark -r PCAPdroid_XXXX.pcap -q -z conv,tcp -z conv,udp
```

First packets between phone and camera (the handshake):

```bash
tshark -r PCAPdroid_XXXX.pcap -Y "ip.addr==192.168.34.1" -c 40 \
  -T fields -e frame.number -e ip.src -e ip.dst -e _ws.col.Protocol \
  -e tcp.dstport -e udp.dstport -e frame.len -e data.data
```

Only the commands the phone sends to the camera:

```bash
tshark -r PCAPdroid_XXXX.pcap -Y "ip.dst==192.168.34.1 && (tcp.len>0 || udp)" \
  -T fields -e frame.number -e tcp.dstport -e udp.dstport -e frame.len -e data.data | head -50
```

### 4. Identify the video format

Dump the TCP stream and look at its first bytes:

```bash
tshark -r PCAPdroid_XXXX.pcap -q -z follow,tcp,raw,0 | python3 -c "
import sys,re
d=bytes.fromhex(''.join(l.strip() for l in sys.stdin if re.fullmatch(r'\s*[0-9a-f]+\s*',l)))
open('/tmp/stream.bin','wb').write(d)
print('bytes:',len(d))
print('first 96:',d[:96].hex(' '))
print('JPEG SOI ffd8:',d.count(b'\xff\xd8'),' H264 00000001:',d.count(b'\x00\x00\x00\x01'))
"
ffplay -f h264 /tmp/stream.bin
```

The stream starts with `00 00 00 01 67` (SPS), `68` (PPS) and `65` (IDR
keyframe), so it is raw H.264 and plays directly in ffplay.

### 5. What the capture showed

| Channel | Port | Content |
|---|---|---|
| UDP | 20001 | Packets starting with ASCII `FDWN` (4644574e): session and time sync. `FDWN 00 00 01 00 00 00` repeats every ~250 ms and is the **keepalive**. |
| UDP | 20000 | Packets starting with ASCII `JHCMD` (4a48434d44): short command packets (`10 00`, `20 00`, `d0 01`), including the "start preview". |
| TCP | 8080 | **Video.** The phone connects after the UDP commands and sends nothing; the camera pushes raw H.264 (about 300 KB/s). |

So the sequence is: send the UDP commands, connect to TCP 8080, keep sending the
heartbeat, read the stream. `camlive.py` does exactly this and writes the video
to stdout.

## Files

- `camlive.py` - starts the stream and writes raw H.264 to stdout
- `camtest.py` - starts the stream for 20 s, prints the first bytes and saves the raw data to `stream.bin`
- `README.md` - this file
