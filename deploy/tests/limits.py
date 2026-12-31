"""Use only the ephemeral local CI container and synthetic requests."""
import http.client
import sys
import time

host, port = sys.argv[1].split(":")
if host != "127.0.0.1":
    raise SystemExit("Expected loopback")
client = http.client.HTTPConnection(host, int(port), timeout=3)


def check(site, path, expected, method="GET", index=0):
    headers = {"Host": site + ".example.test", "X-Forwarded-For": f"192.0.2.{1 + index % 253}"}
    client.request(method, path, headers=headers)
    response = client.getresponse()
    content = response.read()
    if response.status != expected:
        raise SystemExit(f"{site}{path} #{index}: got {response.status}, expected {expected}")
    if expected == 429 and not response.getheader("Retry-After"):
        raise SystemExit("No Retry-After header")
    if site == "sub" and expected == 200 and content != b"subscription":
        raise SystemExit("Unexpected subscription response")


for i in range(10):
    check("panel", "/api/auth/login", 302, "POST", i)
check("panel", "/entry/login", 429, "POST")
check("panel", "/entry/sandbox/test", 429, "POST")
print("Login limit shared between portal, MFA and API login")
for i in range(60):
    check("sub", "/sample", 200, index=i)
check("sub", "/sample", 429)
print("Subscription limit 60/10s")

# Each matching zone may count a rejected request. Test the UI separately
# after the short window resets while the one-minute login limit remains.
time.sleep(11)
for i in range(150):
    check("panel", "/", 302, index=i)
check("panel", "/entry", 429)
print("Panel UI limit 150/10s")
for i in range(300):
    check("panel", "/api/users", 302, index=i)
check("panel", "/api/users", 429)
print("API limit 300/10s independent of UI")
check("sub", "/sample", 200)
print("Subscription access recovered independently")
client.close()
