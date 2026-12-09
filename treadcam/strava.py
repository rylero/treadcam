"""Minimal Strava API client: OAuth, find activity, upload FIT."""
from __future__ import annotations

import datetime as dt
import http.server
import json
import pathlib
import time
import urllib.parse
import webbrowser

import requests

CFG = pathlib.Path.home() / ".treadcam" / "strava.json"
API = "https://www.strava.com/api/v3"
PORT = 8723


def _load() -> dict:
    if not CFG.exists():
        raise SystemExit("not authorized yet: run `treadcam strava-auth --client-id ... --client-secret ...`")
    return json.loads(CFG.read_text())


def _save(cfg: dict):
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(cfg, indent=2))


def auth(client_id: str, client_secret: str):
    url = "https://www.strava.com/oauth/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "response_type": "code", "approval_prompt": "force",
        "redirect_uri": f"http://localhost:{PORT}/", "scope": "activity:read_all,activity:write"})
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.update(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"treadcam authorized - you can close this tab.")

        def log_message(self, *a):
            pass

    print("opening browser for Strava login...\n", url)
    webbrowser.open(url)
    srv = http.server.HTTPServer(("localhost", PORT), H)
    while "code" not in got and "error" not in got:
        srv.handle_request()
    if "error" in got:
        raise SystemExit(f"Strava auth refused: {got['error']}")
    r = requests.post("https://www.strava.com/oauth/token", data={
        "client_id": client_id, "client_secret": client_secret,
        "code": got["code"][0], "grant_type": "authorization_code"}, timeout=30)
    r.raise_for_status()
    tok = r.json()
    _save({"client_id": client_id, "client_secret": client_secret,
           "access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
           "expires_at": tok["expires_at"]})
    print("saved token to", CFG)


def _token() -> str:
    cfg = _load()
    if cfg["expires_at"] < time.time() + 60:
        r = requests.post("https://www.strava.com/oauth/token", data={
            "client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
            "grant_type": "refresh_token", "refresh_token": cfg["refresh_token"]}, timeout=30)
        r.raise_for_status()
        tok = r.json()
        cfg.update(access_token=tok["access_token"], refresh_token=tok["refresh_token"],
                   expires_at=tok["expires_at"])
        _save(cfg)
    return cfg["access_token"]


def _h():
    return {"Authorization": f"Bearer {_token()}"}


def find_activity(start_utc: dt.datetime) -> dict | None:
    ts = int(start_utc.timestamp())
    r = requests.get(f"{API}/athlete/activities", headers=_h(),
                     params={"after": ts - 3600, "before": ts + 3600, "per_page": 30}, timeout=30)
    r.raise_for_status()
    acts = r.json()
    if not acts:
        return None

    def off(a):
        return abs(dt.datetime.fromisoformat(a["start_date"].replace("Z", "+00:00")).timestamp() - ts)

    best = min(acts, key=off)
    return best if off(best) < 300 else None


def upload(fit_path: str, name: str | None = None, description: str | None = None) -> int:
    data = {"data_type": "fit", "trainer": "1"}  # trainer = indoor, keeps it off GPS segments
    if name:
        data["name"] = name
    if description:
        data["description"] = description
    with open(fit_path, "rb") as f:
        r = requests.post(f"{API}/uploads", headers=_h(), data=data,
                          files={"file": (pathlib.Path(fit_path).name, f)}, timeout=120)
    r.raise_for_status()
    up = r.json()
    for _ in range(60):
        if up.get("error"):
            raise SystemExit(f"Strava upload error: {up['error']}")
        if up.get("activity_id"):
            return up["activity_id"]
        time.sleep(2)
        up = requests.get(f"{API}/uploads/{up['id']}", headers=_h(), timeout=30).json()
    raise SystemExit("Strava still processing; check your feed in a minute")
