"""Exercise the local portal with an ephemeral CI account. Never log response bodies."""
import http.client
import json
import os
import sys

addr = sys.argv[1]
headers = {"Host": "panel.example.test", "Content-Type": "application/json"}
identity = {"username": os.environ["AUTHP_ADMIN_USER"], "realm": "local"}


def request(path, data=None, extra=None):
    client = http.client.HTTPConnection(addr, timeout=5)
    body = json.dumps(data) if data else None
    client.request("POST" if data else "GET", path, body, headers | (extra or {}))
    response = client.getresponse()
    content = response.read()
    client.close()
    if response.status != 200:
        raise SystemExit(f"{path} returned {response.status}, expected 200")
    return content


def login(**kwargs):
    response = json.loads(request("/entry/login", identity | kwargs))
    if not isinstance(response, dict):
        raise SystemExit("Unexpected login response")
    return response


start = login()
result = login(sandbox_id=start["sandbox_id"], sandbox_secret=start["sandbox_secret"],
               challenge_kind=start["next_challenge"], challenge_response=os.environ["AUTHP_ADMIN_SECRET"])
if result.get("authenticated") is not True:
    raise SystemExit("Login failed")
print("Local authentication passed")
cookie = result.get("access_token_name", "AUTHP_ACCESS_TOKEN") + "=" + result["access_token"]
for route, marker in [("/", b"protected-ui"), ("/api/users", b"protected-api")]:
    if request(route, extra={"Cookie": cookie}) != marker:
        raise SystemExit(f"Authenticated route {route} failed")
print("Authenticated UI and API access passed")
