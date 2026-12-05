#!/usr/bin/env python3
import socket, sys, threading, time
CAM = "192.168.34.1"
h = bytes.fromhex
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
def send(port, x): udp.sendto(h(x), (CAM, port))
HB = "4644574e000001000000"
TS = "4644574e2000010010001a0c05101737050052911a0c05153537"

for p, x in [(20001,"4644574e20002c0008000100000000000000"),(20001,HB),
             (20001,"4644574e01000100010000"),(20001,HB),(20001,TS),
             (20000,"4a48434d441000"),(20000,"4a48434d442000"),
             (20000,"4a48434d44d001"),(20000,"4a48434d44d001"),
             (20000,"4a48434d441000"),(20000,"4a48434d44200000000000")]:
    send(p, x); time.sleep(0.02)

tcp = socket.create_connection((CAM, 8080), timeout=5)

for p, x in [(20001,"4644574e01000100010000"),(20000,"4a48434d44d001"),
             (20001,"4644574e01000100010000"),(20000,"4a48434d44d001"),
             (20001,HB),(20001,TS),
             (20001,"4644574e200050000000"),(20001,"4644574e200050000000"),
             (20001,"4644574e200050000000")]:
    send(p, x); time.sleep(0.02)

stop = False
def heartbeat():
    while not stop:
        send(20001, HB); time.sleep(0.25)
threading.Thread(target=heartbeat, daemon=True).start()

tcp.settimeout(5)
out = sys.stdout.buffer
try:
    while True:
        d = tcp.recv(65536)
        if not d: break
        out.write(d); out.flush()
except (socket.timeout, BrokenPipeError, KeyboardInterrupt):
    pass
stop = True