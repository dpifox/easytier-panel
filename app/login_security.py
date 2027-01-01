"""Owner-configured access controls and a single-process, durable login throttle."""
import base64
import ipaddress
import hashlib
import http.client
import urllib.parse
import json
import math
import re
import secrets
import struct
import threading
import time
import zlib
from collections import OrderedDict

LIMITS = {  # default, minimum, maximum
    "captcha_after": (3, 1, 49),
    "ban_after": (8, 2, 50),
    "window_minutes": (15, 1, 1440),
    "ban_minutes": (15, 1, 10080),
}
LISTS = {"trusted_proxies": "127.0.0.1,::1", "allow_ips": ""}
OPTIONS = {"captcha_mode": "auto", "captcha_provider": "local",
           "turnstile_site_key": "", "turnstile_hostname": ""}
KEYS = {k: "LOGIN_" + k.upper() for k in (*LIMITS, *LISTS, *OPTIONS)}
SECRET = "LOGIN_TURNSTILE_SECRET"
ADMIN_FIELDS = {"captcha_mode", "captcha_provider", "captcha_after"}
ADMIN_READ_ONLY = {"turnstile_site_key", "turnstile_hostname", "ban_after"}


def networks(raw, proxies=False):
    if not isinstance(raw, str) or len(raw) > 4096 or "%" in raw:
        raise ValueError("请填写有效的 IP 或 CIDR 网段")
    parts = [p for p in re.split(r"[\s,，]+", raw) if p]
    if len(parts) > 64:
        raise ValueError("每项最多填写 64 个地址或网段")
    try:
        result = tuple(dict.fromkeys(ipaddress.ip_network(p) for p in parts))
    except ValueError:
        raise ValueError("IP 或网段格式错误，请使用网络地址和前缀长度") from None
    if proxies and any(n.prefixlen == 0 for n in result):
        raise ValueError("不可将所有来源设为可信代理")
    return result


def address(raw):
    if "%" in raw:
        raise ValueError("不支持带作用域的 IP")
    ip = ipaddress.ip_address(raw)
    return getattr(ip, "ipv4_mapped", None) or ip


class Settings:
    @classmethod
    def load(cls, cfg):
        values = {k: int(cfg.get(KEYS[k], default)) for k, (default, _, _) in LIMITS.items()}
        values.update({k: cfg.get(KEYS[k], default) for k, default in {**LISTS, **OPTIONS}.items()})
        return cls(values, cfg.get(SECRET, ""))

    @classmethod
    def update(cls, current, body, owner):
        # Old clients send the original six fields. Omitted challenge settings must survive.
        data = dict(body)
        if not owner:
            for key in data.keys() - ADMIN_FIELDS:
                if key not in ADMIN_READ_ONLY or data.pop(key) != current.values[key]:
                    raise PermissionError("仅 Owner 可更改封禁、来源限制和验证密钥")
        secret = data.pop("turnstile_secret", "")
        clear = data.pop("clear_turnstile", False)
        if not isinstance(secret, str) or type(clear) is not bool:
            raise ValueError("验证密钥设置格式错误")
        if clear:
            if secret:
                raise ValueError("清除密钥时不能同时输入新密钥")
            data.update(turnstile_site_key="", turnstile_hostname="")
        return cls({**current.values, **data}, "" if clear else secret or current.secret)

    def __init__(self, data, secret=""):
        data = {**OPTIONS, **data}
        if data.keys() != KEYS.keys():
            raise ValueError("登录安全设置字段不完整或含有未知字段")
        self.values = dict(data)
        for key, (_, low, high) in LIMITS.items():
            if type(data[key]) is not int or not low <= data[key] <= high:
                raise ValueError(f"{key} 必须是 {low}–{high} 范围内的整数")
        if data["captcha_mode"] not in ("auto","always","off") or data["captcha_provider"] not in ("local","turnstile"):
            raise ValueError("请选择有效的验证策略与验证方式")
        if data["captcha_mode"]=="auto" and data["captcha_after"] >= data["ban_after"]:
            raise ValueError("封禁次数必须大于验证码触发次数")
        site = data["turnstile_site_key"]
        host = data["turnstile_hostname"]
        if not isinstance(site,str) or not isinstance(host,str) or not isinstance(secret,str):
            raise ValueError("Turnstile 配置格式错误")
        if site and site == secret:
            raise ValueError("Site Key 和 Secret Key 不能相同")
        for key in (site,secret):
            if key and (not re.fullmatch(r"[a-zA-Z0-9_-]{10,256}",key) or re.match(r"[123]x0{10}",key)):
                raise ValueError("请填写有效的 Turnstile 正式密钥，不接受测试密钥或空白字符")
        host = host.strip().lower().rstrip(".")
        if host and (len(host)>253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                                           for part in host.split("."))):
            raise ValueError("请填写登录域名，不含协议、路径、端口或通配符")
        self.values["turnstile_hostname"] = host
        self.secret = secret
        self.cloudflare = data["captcha_mode"]!="off" and data["captcha_provider"]=="turnstile"
        if self.cloudflare and not (site and secret and host):
            raise ValueError("启用 Cloudflare Turnstile 需要 Site Key、Secret Key 和登录域名，请由 Owner 配置")
        self.proxies = networks(data["trusted_proxies"], True)
        self.allowed = networks(data["allow_ips"])
        for key, nets in (("trusted_proxies", self.proxies), ("allow_ips", self.allowed)):
            self.values[key] = ",".join(str(n.network_address) if n.prefixlen == n.max_prefixlen
                                        else str(n) for n in nets)
        self.env = {KEYS[k]: str(v) for k, v in self.values.items()}

        self.env[SECRET] = self.secret

    def needs_test(self, old):
        return self.cloudflare and (not old.cloudflare or self.secret!=old.secret or
            any(self.values[k]!=old.values[k] for k in ("turnstile_site_key","turnstile_hostname","captcha_mode")))

    def identify(self, peer, headers):
        ip = address(peer)
        trusted = any(ip in n for n in self.proxies)
        fields = headers.get_all("X-Forwarded-For", [])
        hops = 0
        if trusted:
            # Multiple fields have the same order as a single comma-joined field.
            for field in reversed(fields):
                for part in reversed(field.split(",")):
                    if hops >= 32:
                        raise ValueError("代理链过长")
                    try:
                        ip = address(part.strip())
                    except ValueError:
                        raise ValueError("X-Forwarded-For 中的来源地址无效") from None
                    hops += 1
                    if not any(ip in n for n in self.proxies):
                        break
                else:
                    continue
                break
        return {"client_ip": str(ip), "peer_ip": str(address(peer)), "hops": hops,
                "trusted_peer": trusted, "has_forwarded": bool(fields)}

    def check(self, source):
        if not self.allowed:
            return
        if source["trusted_peer"] and not source["hops"]:
            raise ValueError("可信代理未发送 X-Forwarded-For，若为直连请清空可信代理")
        ip = address(source["client_ip"])
        if not any(ip in n for n in self.allowed):
            raise ValueError(f"当前来源 {ip} 不在管理 IP 白名单中")

    def client(self, peer, headers):
        source = self.identify(peer, headers)
        self.check(source)
        return source["client_ip"]


# Self-contained raster font. No external CAPTCHA service, fonts or runtime packages.
DIGITS = (
    "01110 10001 10001 10001 10001 10001 01110",
    "00100 01100 10100 00100 00100 00100 11111",
    "01110 10001 00001 00010 00100 01000 11111",
    "11110 00001 00001 01110 00001 00001 11110",
    "00010 00110 01010 10010 11111 00010 00010",
    "11111 10000 10000 11110 00001 00001 11110",
    "00110 01000 10000 11110 10001 10001 01110",
    "11111 00001 00010 00010 00100 01000 01000",
    "01110 10001 10001 01110 10001 10001 01110",
    "01110 10001 10001 01111 00001 00010 01100",
)


def png(answer):
    width, height = 168, 52
    pixels = [bytearray([240]) * width for _ in range(height)]
    rng = secrets.SystemRandom()
    for _ in range(5):
        offset, phase = rng.randrange(10, 42), rng.random()*6
        for x in range(width):
            pixels[offset + round(8*math.sin(x/23 + phase))][x] = 170
    for i, digit in enumerate(answer):
        x0, y0 = 10 + 31*i + rng.randint(-2, 2), rng.randint(7, 16)
        tilt, phase, ink = rng.uniform(-.18, .18), rng.random()*6, rng.randrange(25, 83)
        rows = DIGITS[int(digit)].split()
        for y in range(28):
            shift = round(tilt*(y-14) + 1.4*math.sin(y/7 + phase))
            for x in range(20):
                if rows[y//4][x//4] == "1":
                    pixels[y0+y+round(math.sin(x/5+phase))][x0+x+shift] = ink
    for _ in range(210):
        pixels[rng.randrange(height)][rng.randrange(width)] = rng.randrange(100, 215)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag+data))

    raw = b"".join(b"\0"+row for row in pixels)
    image = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width,height,8,0,0,0,0))
             + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(image).decode()


class VerificationUnavailable(Exception):
    """Infrastructure or key errors must not consume the user's failure budget."""


def siteverify(secret, token, ip):
    # Fixed HTTPS endpoint. Never follow redirects, accept custom URLs, or log the request.
    client = http.client.HTTPSConnection("challenges.cloudflare.com", timeout=5)
    try:
        params = urllib.parse.urlencode(dict(secret=secret, response=token, remoteip=ip))
        client.request("POST", "/turnstile/v0/siteverify", params,
                       {"Content-Type":"application/x-www-form-urlencoded"})
        response = client.getresponse()
        raw = response.read(16385)
        if response.status != 200 or len(raw)>16384:
            raise VerificationUnavailable
        result = json.loads(raw)
        if not isinstance(result,dict) or type(result.get("success")) is not bool:
            raise VerificationUnavailable
        return result
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        raise VerificationUnavailable from None
    finally:
        client.close()


class Guard:
    def __init__(self):
        self.locks = [threading.Lock() for _ in range(128)]
        self.slots = threading.BoundedSemaphore(4)
        self.images = OrderedDict()
        self.image_lock = threading.Lock()
        self.cloud_slots = threading.BoundedSemaphore(8)
        self.spent = OrderedDict()
        self.cloud_lock = threading.Lock()

    def verify_cloud(self, cfg, secret, token, ip, action):
        if not isinstance(token,str) or not 0<len(token)<=2048 or not token.isascii() or not token.isprintable():
            return False
        digest = hashlib.sha256(token.encode()).digest()
        if not self.cloud_slots.acquire(blocking=False):
            raise VerificationUnavailable
        try:
            with self.cloud_lock:
                now = time.monotonic()
                while self.spent and next(iter(self.spent.values()))<=now-310:
                    self.spent.popitem(last=False)
                if digest in self.spent:
                    return False
                if len(self.spent)>=32768:
                    raise VerificationUnavailable
                self.spent[digest] = now
            result = {}
            try:
                result = siteverify(secret, token, ip)
                if not result["success"]:
                    errors = result.get("error-codes")
                    if isinstance(errors,list) and errors and all(code in ("invalid-input-response","timeout-or-duplicate","missing-input-response") for code in errors):
                        return False
                    raise VerificationUnavailable
                host = result.get("hostname")
                if not isinstance(host,str) or host.lower().rstrip(".")!=cfg["turnstile_hostname"] or result.get("action")!=action:
                    return False
                return True
            finally:
                if not result.get("success"):
                    with self.cloud_lock:
                        self.spent.pop(digest,None)
        finally:
            self.cloud_slots.release()

    def challenge(self, ip, refresh=False):
        now = time.monotonic()
        with self.image_lock:
            while self.images and next(iter(self.images.values()))[0] <= now - 120:
                self.images.popitem(last=False)
            current = self.images.get(ip)
            if current and (not refresh or now - current[0] < 0.25):
                return current[2]
            answer = "".join(secrets.choice("0123456789") for _ in range(5))
            result = {"id": secrets.token_urlsafe(24), "image": png(answer)}
            self.images[ip] = (now, answer, result)
            self.images.move_to_end(ip)
            if len(self.images) > 4096:
                self.images.popitem(last=False)
            return result

    def consume(self, ip, body):
        with self.image_lock:
            item = self.images.pop(ip, None)
        return bool(item and time.monotonic() < item[0]+120
                    and body.get("captcha_id") == item[2]["id"]
                    and body.get("captcha") == item[1])

    def lock_for(self, ip):
        return self.locks[hash(ip) % len(self.locks)]

    def attempt(self, con, ip, cfg, body, authenticate, refresh=False, *, secret=""):
        # Serialize only for a given source, without holding SQLite during scrypt.
        with self.lock_for(ip):
            now = time.time()
            row = con.execute("SELECT failures,blocked_until FROM login_guard WHERE ip=? AND expires>?", (ip,now)).fetchone()
            if row and row[1] > now:
                return self.blocked(math.ceil(row[1]-now))
            failures = [t for t in json.loads(row[0]) if t > now-60*cfg["window_minutes"]] if row else []
            def required():
                return cfg["captcha_mode"]=="always" or (cfg["captcha_mode"]=="auto" and len(failures)>=cfg["captcha_after"])
            cloud = cfg["captcha_provider"]=="turnstile"
            def challenge():
                if not required():
                    return None
                if cloud:
                    return {"provider":"turnstile","site_key":cfg["turnstile_site_key"],"action":"panel_login"}
                return self.challenge(ip,refresh)
            if body is None:
                return 200, {"captcha":challenge()}
            valid = True
            if required():
                if cloud:
                    try:
                        valid = self.verify_cloud(cfg, secret, body.get("turnstile_token"), ip, "panel_login")
                    except VerificationUnavailable:
                        return 503, {"error":"Cloudflare 验证服务暂不可用，请稍后重试或联系管理员。此次不计入登录失败。","captcha":challenge()}
                else:
                    valid = self.consume(ip,body)
            if valid:
                if not self.slots.acquire(blocking=False):
                    return 503, {"error": "登录繁忙，请稍后重试", "captcha":challenge()}
                try:
                    token = authenticate()
                finally:
                    self.slots.release()
                if token:
                    if row:
                        with con:
                            con.execute("DELETE FROM login_guard WHERE ip=?", (ip,))
                    with self.image_lock:
                        self.images.pop(ip, None)
                    return 200, {"token": token}
            now = time.time()
            failures.append(now)
            ban = 60*cfg["ban_minutes"] if len(failures) >= cfg["ban_after"] else 0
            with con:
                con.execute("INSERT OR REPLACE INTO login_guard(ip,failures,blocked_until,expires) VALUES(?,?,?,?)",
                            (ip, json.dumps([] if ban else failures), now+ban if ban else 0,
                             now+(ban or 60*cfg["window_minutes"])))
            if ban:
                with self.image_lock:
                    self.images.pop(ip, None)
                return self.blocked(ban)
            result = {"error": "用户名或密码错误" if valid else "验证码错误或已过期，请重新输入"}
            if len(failures) == cfg["ban_after"] - 1:
                result["error"] += "。再次失败将临时封禁此 IP"
            if required():
                result["captcha"] = challenge()
            return 401, result

    @staticmethod
    def blocked(seconds):
        return 429, {"error": "此 IP 登录失败次数过多，已临时封禁", "retry_after": seconds}
