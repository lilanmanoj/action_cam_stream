#!/usr/bin/env python3
import socket, threading, time, os
CAM = "192.168.34.1"
h = bytes.fromhex
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
def send(port, x): udp.sendto(h(x), (CAM, port))
HB = "4644574e000001000000"

init = [(20001,"4644574e20002c0008000100000000000000"),(20001,HB),
        (20001,"4644574e01000100010000"),(20001,HB),
        (20001,"4644574e2000010010001a0c05101737050052911a0c05153537"),
        (20000,"4a48434d441000"),(20000,"4a48434d442000"),
        (20000,"4a48434d44d001"),(20000,"4a48434d44d001"),
        (20000,"4a48434d441000"),(20000,"4a48434d44200000000000")]
for p, x in init:
    send(p, x); time.sleep(0.02)

tcp = socket.create_connection((CAM, 8080), timeout=5)

after = [(20001,"4644574e01000100010000"),(20000,"4a48434d44d001"),
         (20001,"4644574e01000100010000"),(20000,"4a48434d44d001"),
         (20001,HB),
         (20001,"4644574e2000010010001a0c05101737050052911a0c05153537"),
         (20001,"4644574e200050000000"),(20001,"4644574e200050000000"),
         (20001,"4644574e200050000000")]
for p, x in after:
    send(p, x); time.sleep(0.02)

stop = False
def heartbeat():
    while not stop:
        send(20001, HB); time.sleep(0.25)
threading.Thread(target=heartbeat, daemon=True).start()

out = open("stream.bin", "wb")
total, t0, first = 0, time.time(), True
tcp.settimeout(5)
try:
    while time.time() - t0 < 20:
        d = tcp.recv(65536)
        if not d: break
        if first:
            print("first bytes:", d[:64].hex(" ")); first = False
        out.write(d); total += len(d)
except socket.timeout:
    print("timeout: no data")
except KeyboardInterrupt:
    pass
stop = True
print("received", total, "bytes -> ./stream.bin")