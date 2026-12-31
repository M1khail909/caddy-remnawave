"""Exercise the actual shared quota with independent local socket addresses."""
import http.client
import time

clients = [http.client.HTTPConnection("127.0.0.1", 8080, timeout=2, source_address=(f"127.0.0.{i}", 0))
           for i in range(2, 7)]


def check(index, expected):
    conn = clients[index]
    conn.request("GET", "/sample", headers={"Host": "sub.example.test"})
    response = conn.getresponse()
    response.read()
    if response.status != expected:
        raise SystemExit(f"Client {index} got {response.status}, expected {expected}")


time.sleep(1.2)  # Let the previous suite's global counter expire.
start = time.monotonic()
for i in range(60):
    check(0, 200)
for i in range(15):
    check(0, 429)
for i in range(140):
    check(1 + i % 3, 200)
check(4, 429)
if time.monotonic() - start >= 1:
    raise SystemExit("Runner was too slow to verify the one-second window")
time.sleep(1.2)
check(4, 200)
check(0, 429)
print("200 accepted from four clients, fifth limited, only shared quota expired after one second")
