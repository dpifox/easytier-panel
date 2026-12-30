"""Exercise the panel through loopback using a private SQLite database and test users."""
import concurrent.futures
import base64
import zlib
import hashlib
import os
import secrets
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from smoke_test import ROOT, SERVER, call, free_port

sys.path.insert(0, str(ROOT/"app"))
import login_security as security
import policy


def unit_tests():
    settings = security.Settings.load({})
    headers = Message()
    headers["X-Forwarded-For"] = "192.0.2.5"
    headers["X-Forwarded-For"] = "2001:db8::2, ::ffff:192.0.2.6"
    assert settings.client("127.0.0.1", headers) == "192.0.2.6"
    assert settings.client("192.0.2.30", headers) == "192.0.2.30"
    guard = security.Guard()
    ip = "192.0.2.6"
    with patch.object(security.time, "monotonic", return_value=10) as clock:
        entry = guard.challenge(ip)
        assert set(entry) == {"id","image"} and entry["image"].startswith("data:image/png;base64,iVBOR")
        body = dict(captcha_id=entry["id"], captcha=guard.images[ip][1])
        assert not guard.consume("192.0.2.7", body)
        assert guard.consume(ip, body) and not guard.consume(ip, body)
        entry = guard.challenge(ip)
        body = dict(captcha_id=entry["id"], captcha=guard.images[ip][1])
        clock.return_value = 130
        assert not guard.consume(ip, body)
    with sqlite3.connect(":memory:") as db, patch.object(security.time, "time", return_value=200) as clock:
        db.execute("CREATE TABLE login_guard(ip TEXT PRIMARY KEY, failures TEXT, blocked_until REAL, expires REAL)")
        cfg = dict(settings.values, captcha_after=1, ban_after=3, window_minutes=1, ban_minutes=2)
        def attempt(body, token=None):
            return guard.attempt(db, ip, cfg, body, lambda:token)
        c = attempt({})[1]["captcha"]
        assert attempt(dict(captcha_id=c["id"], captcha=guard.images[ip][1]), "ok") == (200, {"token":"ok"})
        assert not attempt(None)[1]["captcha"]
        assert attempt({})[1]["captcha"]
        clock.return_value += 61
        assert not attempt(None)[1]["captcha"]
        assert attempt({})[1]["captcha"]
        assert attempt({}, "ok")[0] == 401
        assert attempt({}, "ok")[1]["retry_after"] == 120
        clock.return_value += 119
        assert attempt({}, "ok")[1]["retry_after"] == 1
        clock.return_value += 1
        assert attempt({}, "ok")[0] == 200


def run(folder):
    base = "http://127.0.0.1:" + str(free_port())
    db = folder/"data.db"
    backups = folder/"backups"
    cfg = folder/"config.env"
    env = dict(os.environ, BIND_ADDR=base[7:], PUBLIC_BASE_URL=base, JWT_SECRET=secrets.token_hex(32),
               DATABASE_PATH=str(db), BACKUP_DIR=str(backups), AGENT_PACKAGES_DIR=str(folder/"packages"))
    def start():
        proc = subprocess.Popen([sys.executable, SERVER], env=env, stdout=subprocess.DEVNULL)
        for _ in range(80):
            try:
                if call(base,"/health")[0] == 200:
                    return proc
            except OSError:
                time.sleep(.05)
        proc.terminate()
        raise AssertionError("server startup")
    route = "/api/system/security"
    login = "/api/auth/login"
    challenge = "/api/auth/challenge"
    client = "192.0.2.44"
    def request(path, data=None, token=None, ip=client, method=None, status=200):
        headers = {"X-Forwarded-For":ip} if ip else {}
        code, h, result = call(base, path, method or ("GET" if data is None else "POST"), data, token, headers)
        assert code == status, (path,code,result)
        if code == 429:
            assert int(h["Retry-After"]) == result["retry_after"] > 0
        return result
    proc = start()
    try:
        good = dict(username="admin", password=secrets.token_hex(18))
        other = dict(email="other@example.test", password=secrets.token_hex(18), role="viewer")
        owner = request("/api/bootstrap", good, status=201)["token"]
        request("/api/users", other, owner, status=201)
        viewer = request(login, other)["token"]
        settings = request(route, token=owner)["settings"]
        request(route, token=viewer, status=403)
        request(route, settings, viewer, method="PUT", status=403)
        request(route+"/unblock", {"ip":client}, viewer, status=403)
        check = route + "/preview"
        request(check, settings, viewer, status=403)
        ip = "203.0.113.154"
        candidate = dict(settings, trusted_proxies="127.0.0.1,10.0.0.8", allow_ips=ip)
        single = request(check, candidate, owner, ip)
        assert single["client_ip"] == ip and single["peer_ip"] == "127.0.0.1"
        assert single["hops"] == 1 and single["allowed"]
        chain = "198.51.100.99, " + ip + ", 10.0.0.8"
        result = request(check, candidate, owner, chain)
        assert result["allowed"] and result["client_ip"] == ip and result["hops"] == 2
        assert not request(check, candidate, owner, ip + ", 198.51.100.1, 10.0.0.8")["allowed"]
        assert request(route, token=owner)["settings"] == settings
        request(route, candidate, owner, chain, "PUT")
        request("/", ip=chain)
        request("/", ip=ip + ", 198.51.100.1, 10.0.0.8", status=403)
        request(route, settings, owner, chain, "PUT")
        labels = "/api/system/labels"
        raw = bytes([45, 78, 123, 255]) * 256 * 256
        logo = dict(brand="Panel", _logo_rgba=base64.b64encode(raw).decode())
        request(labels, logo, viewer, method="PUT", status=403)
        request(labels, dict(_logo_rgba="<svg/>"), owner, method="PUT", status=400)
        assert request(labels, logo, owner, method="PUT") == {"brand":"Panel"}
        png = request("/logo.png")
        assert png.startswith(bytes.fromhex("89504e470d0a1a0a"))
        assert zlib.decompress(png[41:-16]) == (bytes(1)+raw[:1024])*256
        assert request("/api/setup-status")["logo_version"] == hashlib.sha256(png).hexdigest()
        request(labels, dict(brand="Updated"), owner, method="PUT")
        request(labels, dict(brand="x"*41, _logo_rgba=None), owner, method="PUT", status=400)
        assert request("/logo.png") == png
        for changes in [dict(captcha_after=True), dict(ban_after=3), dict(ban_minutes=0),
                        dict(window_minutes=1.1), dict(trusted_proxies="0.0.0.0/0"), dict(allow_ips="bad"),
                        dict(allow_ips="192.0.2.9"), dict(allow_ips="192.0.2.0/24", trusted_proxies="")]:
            request(route, dict(settings,**changes), owner, method="PUT", status=400)
        assert request(route, token=owner)["settings"] == settings
        updates = dict(settings,captcha_after=1,ban_after=4,ban_minutes=1,allow_ips="192.0.2.0/24,2001:db8::/48")
        assert request(route, updates, owner, method="PUT")["settings"] == updates
        for ip in (None,"not-an-ip","192.0.2.44, 198.51.100.1"):
            request("/api/me", token=owner, ip=ip, status=403)
            request("/", ip=ip, status=403)
            request(login, good, ip=ip, status=403)
        request("/api/me", token=owner, ip="2001:db8::3")
        request("/agent/v1/heartbeat", {}, ip="198.51.100.1", status=401)
        request("/health", ip=None)
        bad = dict(good, password="wrong")
        first = request(login, bad, status=401)["captcha"]
        assert request(challenge)["captcha"] == first
        assert request(login, good, status=401)["captcha"] != first
        proc.terminate()
        proc.wait(timeout=10)
        proc = start()
        assert request(route, token=owner)["settings"] == updates
        assert request("/logo.png") == png
        request("/logo.png", ip="198.51.100.4", status=403)
        request(labels, dict(brand="Updated", _logo_rgba=None), owner, method="PUT")
        assert not request("/api/setup-status")["logo_version"]
        request("/logo.png", status=404)
        assert b"<svg" in request("/static/logo.svg")
        assert request(login, good, status=401)["captcha"]
        assert request(login, bad, status=429)["retry_after"] == 60
        assert request(login, good, status=429)["retry_after"] <= 60
        assert request(login, good, ip="192.0.2.45")["token"]
        proc.terminate()
        proc.wait(timeout=10)
        proc = start()
        request(challenge, status=429)
        assert request(route, token=owner)["blocked"][0]["ip"] == client
        request(route+"/unblock", dict(ip=client), owner)
        assert request(login, good)["token"]
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            codes = list(pool.map(lambda _:call(base, login, "POST", bad, headers={"X-Forwarded-For":client})[0], range(5)))
        assert sorted(codes) == [401,401,401,429,429], codes
        assert stat.S_IMODE(cfg.stat().st_mode) == stat.S_IMODE(db.stat().st_mode) == 0o600
        backups.chmod(0o755)
        old = backups/"data-20260101-000000.db"
        old.touch()
        old.chmod(0o644)
        subprocess.run([sys.executable, ROOT/"scripts/backup-db.py"], env=env, check=True, umask=0)
        assert stat.S_IMODE(backups.stat().st_mode) == 0o700
        files = list(backups.glob("*.db"))
        assert len(files) == 2 and all(stat.S_IMODE(f.stat().st_mode)==0o600 for f in files)
        with sqlite3.connect(next(p for p in files if p!=old)) as copy:
            assert copy.execute("PRAGMA quick_check").fetchone()[0]=="ok"
            assert copy.execute("SELECT COUNT(*) FROM users").fetchone()[0]==2
        outside = folder/"untouched"
        outside.touch()
        outside.chmod(0o644)
        old.unlink()
        old.symlink_to(outside)
        try:
            policy.secure_backups(backups)
        except OSError:
            pass
        else:
            raise AssertionError("symbolic link accepted")
        assert stat.S_IMODE(outside.stat().st_mode)==0o644
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    unit_tests()
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
    print("LOGIN SECURITY PASSED: captcha, limits, concurrency, persistence, IP rules, RBAC, unblock, private backups")
