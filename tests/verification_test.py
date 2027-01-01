"""Loopback API tests with local accounts. Cloudflare responses are fixtures."""
import http.server
import json
import os
import secrets
import sys
import tempfile
import threading
import urllib.parse
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from smoke_test import ROOT, call

sys.path.insert(0, str(ROOT / "app"))
import login_security as sec

# Exercise the real request formatting and error handling without sending anything.
with patch.object(sec.http.client, "HTTPSConnection") as connect:
    client = connect.return_value
    response = client.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"success":true}'
    assert sec.siteverify("example", "example+a/b", "::1") == {"success": True}
    connect.assert_called_once_with("challenges.cloudflare.com", timeout=5)
    method, url, data, headers = client.request.call_args.args
    assert (method, url) == ("POST", "/turnstile/v0/siteverify")
    assert urllib.parse.parse_qs(data) == dict(secret=["example"],response=["example+a/b"],remoteip=["::1"])
    for status, bad in [(500, b""), (200, b'{"success":"true"}'), (200, b'{}'), (200,b'bad')]:
        response.status, response.read.return_value = status, bad
        try:
            sec.siteverify("example", "sample", "::1")
        except sec.VerificationUnavailable:
            continue
        raise AssertionError("Invalid response accepted")

def check(base, s):
    ip = "192.0.2.42"
    route = "/api/system/security"
    login = "/api/auth/login"
    challenge = "/api/auth/challenge"
    password = secrets.token_hex(18)
    owner_info = dict(username="owner", password=password)
    site = "publicSiteExample"
    secret = secrets.token_hex(24)
    host = "panel.example.test"
    def req(path, payload=None, auth=None, status=200, method=None):
        code, hdr, data = call(base,path,method or ("GET" if payload is None else "POST"),
                               payload,auth,{"X-Forwarded-For":ip})
        assert code == status, (path,code,data)
        assert secret not in json.dumps(data)
        return data
    owner = req("/api/bootstrap",owner_info,status=201)["token"]
    admin_info = dict(email="admin@example.test",password=secrets.token_hex(18),role="admin")
    req("/api/users",admin_info,owner,201)
    admin = req(login,admin_info)["token"]
    def change(data, auth=owner, status=200):
        return req(route,data,auth,status,"PUT")
    def mode():
        return req(route,auth=owner)["settings"]["captcha_mode"]
    def failures():
        with closing(s.db_connect()) as con:
            row=con.execute("SELECT failures FROM login_guard WHERE ip=?",(ip,)).fetchone()
            return len(json.loads(row[0])) if row else 0
    default = req(route,auth=owner)["settings"]
    assert (default["captcha_mode"],default["captcha_provider"],default["captcha_after"])==("auto","local",3)
    assert req(challenge)["captcha"] is None
    view = req(route,auth=admin)["settings"]
    assert "allow_ips" not in view
    for key, val in dict(ban_after=9,turnstile_secret=secret,turnstile_site_key=site,allow_ips=ip,clear_turnstile=True).items():
        change({key:val},admin,403)
    change(dict(view,captcha_mode="always"),admin)
    image = req(challenge)["captcha"]
    assert image["image"].startswith("data:image/png;base64,")
    req(login,owner_info,status=401)
    image = req(challenge)["captcha"]
    answer = s.LOGIN_GUARD.images[ip][1]
    assert req(login,dict(owner_info,captcha_id=image["id"],captcha=answer))["token"]
    assert req(challenge)["captcha"] and not failures()
    change(dict(captcha_mode="off",ban_after=2))
    assert req(challenge)["captcha"] is None
    bad = dict(owner_info,password="wrong")
    assert "captcha" not in req(login,bad,status=401)
    assert req(login,bad,status=429)["retry_after"]>0
    req(login,owner_info,status=429)
    req(route+"/unblock",dict(ip=ip),owner)
    assert req(login,owner_info)["token"]
    change(dict(ban_after=12))
    cfg = dict(captcha_provider="turnstile",captcha_mode="always",turnstile_site_key=site,
               turnstile_secret=secret,turnstile_hostname=host)
    change(cfg,status=400)
    change(dict(cfg,turnstile_hostname="https://"+host),status=400)
    change(dict(cfg,turnstile_secret=site),status=400)
    assert mode()=="off"
    def verify(key, token, source):
        assert key==secret and source==ip
        if token=="unavailable":
            raise sec.VerificationUnavailable
        if token=="rejected":
            return {"success":False,"error-codes":["invalid-input-response"]}
        if token=="misconfigured":
            return {"success":False,"error-codes":["invalid-input-secret"]}
        return dict(success=True,action="panel_setup" if token.startswith("setup") else "panel_login",
                    hostname="other.example.test" if token.endswith("wrong") else host)
    with patch.object(sec,"siteverify",side_effect=verify) as external:
        for token,status in [("unavailable",503),("setup-wrong",400),("misconfigured",503),("login",400)]:
            change(dict(cfg,turnstile_token=token),status=status)
            assert mode()=="off"
        assert change(dict(cfg,turnstile_token="setup-ok"))["turnstile_configured"]
        assert sec.Settings.load(s.access.read(s.access.path)).secret==secret
        assert s.access.path.stat().st_mode & 0o077 == 0
        legacy = {k:default[k] for k in (*sec.LIMITS,*sec.LISTS)}
        assert change(legacy)["settings"]["captcha_provider"]=="turnstile"
        assert req(challenge)["captcha"]==dict(site_key=site,provider="turnstile",action="panel_login")
        for attempt in ("unavailable","misconfigured"):
            req(login,dict(owner_info,turnstile_token=attempt),status=503)
        assert not failures()
        for attempt in ("","x"*2049,"login-wrong","setup-other","rejected"):
            req(login,dict(owner_info,turnstile_token=attempt),status=401)
        assert failures()==5
        valid = dict(owner_info,turnstile_token="login-valid")
        assert req(login,valid)["token"] and not failures()
        n = external.call_count
        req(login,valid,status=401)
        assert external.call_count==n
        change(dict(captcha_mode="auto",turnstile_token="setup-auto",captcha_after=2),admin)
        assert not req(challenge)["captcha"]
        assert req(login,bad,status=401)["captcha"]["provider"]=="turnstile"
        assert req(login,dict(owner_info,turnstile_token="another"))["token"]
        assert not req(challenge)["captcha"]
        change(dict(captcha_mode="off"),admin)
        change(dict(captcha_provider="local",captcha_mode="auto",clear_turnstile=True))
        assert secret not in s.access.path.read_text()
        with closing(s.db_connect()) as con:
            assert all(secret not in row[0] for row in con.execute("SELECT detail_json FROM audit_events"))
    print("LOGIN MODES, ROLES, LOCAL CAPTCHA, BAN, TURNSTILE SITEVERIFY FIXTURES, REPLAY, SETTINGS AND REDACTION PASSED")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(DATABASE_PATH=tmp+"/db", BACKUP_DIR=tmp+"/backup",AGENT_PACKAGES_DIR=tmp+"/pkg",
                          ET_CONFIG=tmp+"/config.env",JWT_SECRET=secrets.token_hex(40),ET_NATIVE="0")
        import server as s
        s.init_db()
        with http.server.ThreadingHTTPServer(("127.0.0.1",0),s.Handler) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                check("http://127.0.0.1:"+str(server.server_port),s)
            finally:
                server.shutdown()
