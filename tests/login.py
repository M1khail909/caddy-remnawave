"""Exercise the local portal with an ephemeral CI account. Never log response bodies."""
import http.client
from http.cookies import SimpleCookie
import json
import os
import sys

client = http.client.HTTPConnection(sys.argv[1], timeout=5)
headers = {"Host": "panel.example.test", "User-Agent": "Caddy-CI/1.0"}
cookies = SimpleCookie()
identity = {"username": os.environ["AUTHP_ADMIN_USER"], "realm": "local"}


def request(path, data=None):
    fields = headers.copy()
    if data:
        fields.update({"Content-Type": "application/json", "Accept": "application/json"})
    if cookies:
        fields["Cookie"] = "; ".join(m.OutputString(attrs=[]) for m in cookies.values())
    client.request("POST" if data else "GET", path, json.dumps(data) if data else None, fields)
    response = client.getresponse()
    content = response.read()
    for name, value in response.getheaders():
        if name.lower() == "set-cookie":
            cookies.load(value)
    if response.status != 200:
        for msg in ("Invalid authentication context", "Reauthentication required", "Unauthorized",
                    "Authentication Required", "Invalid completed authentication", "no token found"):
            if msg.encode() in content:
                print(msg)
        raise SystemExit(f"{path} returned {response.status}, expected 200")
    return content


start = json.loads(request("/entry/login", identity))
if start.get("next_challenge") != "password":
    raise SystemExit("Expected password challenge")
print("Local password challenge received")
result = json.loads(request("/entry/login", identity | {
    "sandbox_id": start["sandbox_id"], "sandbox_secret": start["sandbox_secret"],
    "challenge_kind": start["next_challenge"], "challenge_response": os.environ["AUTHP_ADMIN_SECRET"],
}))
if result.get("authenticated") is not True:
    raise SystemExit("Login failed")
print("Local authentication passed")
cookies[result["access_token_name"]] = result["access_token"]
for route, marker in [("/", b"protected-ui"), ("/api/users", b"protected-api")]:
    if request(route) != marker:
        raise SystemExit(f"Authenticated route {route} failed")
client.close()
print("Authenticated UI and API access passed")
