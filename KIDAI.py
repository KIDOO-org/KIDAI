#!/usr/bin/env python3
# ذكاء مستقل من الصفر — بلا أي API وبلا أي نموذج جاهز:
#  1) نموذج لغوي (Transformer) مكتوب بيدي بـ NumPy مع الانتشار العكسي، يتدرّب على نصوصك.
#  2) بحث على الويب ثم استخراج أفضل الجمل (BM25) مع المصادر.
#  3) يتعلّم منك: /teach سؤال => جواب
#  4) أدوات: حاسبة، تشغيل كود في صندوق معزول (من agent.py).
# المتطلبات: pip install numpy   +   ملف agent.py في نفس المجلد (للأدوات فقط).
#   python3 solo_ai.py              محادثة
#   python3 solo_ai.py --selfcheck  يتحقق من صحة الانتشار العكسي رياضياً
import ast, hashlib, hmac, http.server, json, math, operator, os, re, secrets, sqlite3, sys, textwrap, threading, \
    time, unicodedata, urllib.error, urllib.parse, urllib.robotparser, webbrowser
from contextlib import contextmanager
import bz2
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
try:
    import numpy as np
except ImportError:
    raise SystemExit("هذا الملف يحتاج numpy: نفّذ pip install numpy")

_SELF = globals().get("__file__") or ""  # بعض البيئات (تطبيقات/متصفح) لا تعرّف __file__
BASE = os.path.dirname(os.path.abspath(_SELF)) if _SELF else os.getcwd()
DATA = os.environ.get("SOLO_DATA") or os.path.join(BASE, "data")  # مسار البيانات (يمكن تغييره للخادم عبر SOLO_DATA)
os.makedirs(DATA, exist_ok=True)

# ---- أدوات الويب والصندوق (بلا أي API): مدمجة هنا، فلا حاجة لملف agent.py ----
import ast, html, ipaddress, json, operator, os, re, shutil, socket, subprocess, sys, time, uuid

import urllib.error, urllib.parse, urllib.request

from concurrent.futures import ThreadPoolExecutor

from datetime import datetime

from html.parser import HTMLParser

_SELF = globals().get("__file__") or ""

BASE = os.path.dirname(os.path.abspath(_SELF)) if _SELF else os.getcwd()

WORK = os.path.realpath(os.path.join(BASE, "workspace"))

MEM = os.path.join(BASE, "memory.json")

os.makedirs(WORK, exist_ok=True)

def check_url(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("invalid url")
    for info in socket.getaddrinfo(p.hostname, p.port or 443):
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError("blocked: private/local address")

class Guard(urllib.request.HTTPRedirectHandler):  # يفحص كل إعادة توجيه أيضاً
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

OPENER = urllib.request.build_opener(Guard)

UA = {"User-Agent": "Mozilla/5.0 (compatible; MyAgent/2.0)"}

def http_get(url, headers=None, limit=2_000_000):
    check_url(url)
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with OPENER.open(req, timeout=30) as r:
        raw = r.read(limit)
        try:
            text = raw.decode(r.headers.get_content_charset() or "utf-8", "ignore")
        except LookupError:
            text = raw.decode("utf-8", "ignore")
        return text, r.headers.get_content_type()

class Text(HTMLParser):  # يستخرج النص المقروء من HTML
    SKIP = {"script", "style", "nav", "footer", "aside", "noscript", "svg"}
    BREAK = {"p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"}

    def __init__(self):
        super().__init__()
        self.out, self.skip, self.title, self._t = [], 0, "", False
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links += [v for k, v in attrs if k == "href" and v]
        if tag in self.SKIP:
            self.skip += 1
        if tag == "title":
            self._t = True
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._t = False

    def handle_data(self, d):
        if self._t:
            self.title += d
        elif not self.skip:
            self.out.append(d)

SEEN = set()

def norm_url(u):
    return u.strip().split("#")[0].rstrip("/")

def note_urls(text):
    for u in re.findall(r"https?://[^\s<>\"')\]]+", text):
        if len(SEEN) < 5000:
            SEEN.add(norm_url(u))

def fetch_url(url, max_chars=6000):
    if norm_url(url) not in SEEN:
        raise ValueError("URL not seen yet: use a URL from the user, from web_search results, "
                         "or a link found on a page you fetched")
    body, ctype = http_get(url)
    title = ""
    if "html" in ctype:
        p = Text()
        p.feed(body)
        text, title = "".join(p.out), p.title.strip()
        note_urls(" ".join(urllib.parse.urljoin(url, h) for h in p.links))
    else:
        text = body
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    note_urls(text)
    return f"TITLE: {title}\nURL: {url}\n{text[:min(int(max_chars), 20000)]}"

def safe(path):
    p = os.path.realpath(os.path.join(WORK, path))
    if os.path.commonpath([p, WORK]) != WORK:
        raise ValueError("path outside workspace")
    return p

def list_dir(path="."):
    return "\n".join(sorted(os.listdir(safe(path)))) or "(empty)"

def read_file(path, max_chars=8000):
    with open(safe(path), encoding="utf-8") as f:
        return f.read()[:int(max_chars)]

def write_file(path, content):
    p = safe(path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)
    return f"saved {path}"

SANDBOX_IMAGE = os.environ.get("SANDBOX_IMAGE", "python:3.12-slim")
SANDBOX_TIMEOUT, MAX_WORK_MB = 30, 200

_READY = set()

def runtime():
    forced = os.environ.get("SANDBOX", "").lower()  # docker | podman | none
    if forced == "none":
        return "none"
    for rt in ([forced] if forced else ["docker", "podman"]):
        if shutil.which(rt):
            return rt
    return None

def ready(rt):
    if rt in _READY:
        return
    r = subprocess.run([rt, "image", "inspect", SANDBOX_IMAGE], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        err = r.stderr.strip()[:200]
        if any(x in err.lower() for x in ("no such image", "not known", "not found")):
            raise RuntimeError(f"sandbox image missing. Run once: {rt} pull {SANDBOX_IMAGE}")
        raise RuntimeError(f"{rt} is not usable: {err}")
    _READY.add(rt)

def work_size_mb():
    total = 0
    for d, _, fs in os.walk(WORK):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(d, f))
            except OSError:
                pass
    return total / 1e6

def _run_local(code):  # غير معزول: فقط عند SANDBOX=none وبموافقتك. نخفي المفاتيح عن الكود.
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       timeout=SANDBOX_TIMEOUT, cwd=WORK, env=env)
    return (r.stdout + r.stderr)[:4000] or "(no output)"

def run_python(code):
    rt = runtime()
    if rt is None:
        raise RuntimeError("no sandbox available: install Docker or Podman "
                           "(or set SANDBOX=none to run unisolated, not recommended)")
    if rt == "none":
        return _run_local(code)
    ready(rt)
    if work_size_mb() > MAX_WORK_MB:
        raise RuntimeError(f"workspace is over {MAX_WORK_MB} MB; delete files first")
    name = f"agent-{uuid.uuid4().hex[:12]}"
    cmd = [rt, "run", "--rm", "-i", "--name", name,
           "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
           "--memory", "256m", "--memory-swap", "256m", "--cpus", "1", "--pids-limit", "64",
           "--ulimit", "nofile=256", "--ulimit", "fsize=50000000",
           "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
           "-v", f"{WORK}:/work", "-w", "/work"]
    if hasattr(os, "getuid"):
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
        if rt == "podman":
            cmd += ["--userns=keep-id"]
    cmd += [SANDBOX_IMAGE, "sh", "-c", "python - 2>&1 | head -c 20000"]  # الكود عبر stdin، والمخرجات محدودة
    try:
        r = subprocess.run(cmd, input=code, capture_output=True, text=True, timeout=SANDBOX_TIMEOUT)
    except subprocess.TimeoutExpired:
        subprocess.run([rt, "kill", name], capture_output=True)
        return f"timeout after {SANDBOX_TIMEOUT}s (container killed)"
    return (r.stdout + r.stderr)[:4000] or "(no output)"

def sandbox_status():
    rt = runtime()
    if rt is None:
        return "❌ غير متوفر (ثبّت Docker أو Podman). تشغيل الكود معطّل."
    if rt == "none":
        return "⚠️ معطّل (SANDBOX=none): الكود يعمل على جهازك مباشرة وبموافقتك."
    try:
        ready(rt)
        return f"✅ {rt} ({SANDBOX_IMAGE}) بدون شبكة"
    except Exception as e:
        return f"❌ {e}"

SELFTEST = """
import socket, os
def t(k, v): print(f"{k}:{v}")
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3)
    t("network", "OPEN")
except Exception:
    t("network", "blocked")
try:
    open("/etc/selftest", "w").write("x")
    t("rootfs", "OPEN")
except Exception:
    t("rootfs", "blocked")
t("secrets", "LEAK" if any(("KEY" in k or "TOKEN" in k) for k in os.environ) else "none")
open("/work/.selftest", "w").write("ok")
t("workspace", "ok")
"""

def selftest():  # يتأكد أن الصندوق يمنع الشبكة والكتابة خارج workspace وتسريب المفاتيح
    if runtime() in (None, "none"):
        return "لا يوجد Docker/Podman للاختبار."
    out = run_python(SELFTEST)
    got = dict(l.split(":", 1) for l in out.splitlines() if re.match(r"^\w+:\w+$", l))
    want = {"network": "blocked", "rootfs": "blocked", "secrets": "none", "workspace": "ok"}
    try:
        os.remove(os.path.join(WORK, ".selftest"))
    except OSError:
        pass
    rows = [f"{'✅' if got.get(k) == v else '❌'} {k}: {got.get(k, 'no result')}" for k, v in want.items()]
    good = all(got.get(k) == v for k, v in want.items())
    return "\n".join(rows) + ("" if good else "\n\n" + out[:500])

def load_mem():
    try:
        with open(MEM, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_mem(m):
    with open(MEM, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)

def _val(v):
    return v["value"] if isinstance(v, dict) else v

def remember(key, value):
    m = load_mem()
    m[key] = {"value": value, "ts": datetime.now().strftime("%Y-%m-%d")}
    save_mem(m)
    return "saved"

def recall(query=""):
    q = str(query).lower()
    hits = [f"{k}: {_val(v)}" for k, v in load_mem().items()
            if q in k.lower() or q in str(_val(v)).lower()]
    return "\n".join(hits[:20]) or "nothing found"

def forget(key):
    m = load_mem()
    if m.pop(key, None) is None:
        return "not found"
    save_mem(m)
    return "forgotten"

def web_search(query, n=6):
    n = min(int(n), 10)
    body, _ = http_get("https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query}))
    clean = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
    pat = r'class="result__a"[^>]*?href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>'
    rows = []
    for href, title, snip in re.findall(pat, body, re.S):
        if "/y.js" in href:  # إعلانات
            continue
        if "uddg=" in href:
            href = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("uddg", [href])[0]
        rows.append((clean(title), href, clean(snip)))
    if not rows:
        return "no results (the search engine may have blocked the request; try another query)"
    note_urls(" ".join(u for _, u, _ in rows[:n]))
    return "\n".join(f"{i + 1}. {t}\n   {u}\n   {s}" for i, (t, u, s) in enumerate(rows[:n]))
TOOLS_ERR = None

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Mod: operator.mod, ast.Pow: operator.pow, ast.USub: operator.neg}


def calc(expr):  # حاسبة آمنة (لا تنفّذ أي كود)
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 100:
                raise ValueError("أُس كبير")
            return _OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError("تعبير غير مسموح")
    return str(ev(ast.parse(expr, mode="eval").body))


# ======================= 1) النموذج: GPT صغير بانتشار عكسي يدوي =======================
def softmax(x):
    x = x - x.max(-1, keepdims=True)
    e = np.exp(x)
    return e / e.sum(-1, keepdims=True)


# ---- المعمارية الحديثة (منقولة من كود DeepSeek-V3 inference/model.py و Mistral model/transformer.py) ----
# RMSNorm            <- DeepSeek-V3 model.py: RMSNorm (y = x * rsqrt(mean(x^2)+eps) * w)
# RoPE بالأزواج المتجاورة <- DeepSeek-V3 model.py: apply_rotary_emb (view_as_complex على الأزواج المتجاورة)
# SwiGLU: silu(x W1) * (x W3) W2 <- DeepSeek-V3 MLP و Mistral FeedForward
ARCH = "rope-rms-swiglu-v2"


def rms_fwd(x, g, eps=1e-6):
    r = 1.0 / np.sqrt((x * x).mean(-1, keepdims=True) + eps)
    return x * r * g, (x, r, g)


def rms_bwd(dy, c):
    x, r, g = c
    dg = (dy * x * r).sum((0, 1))
    dxh = dy * g
    dx = r * dxh - x * (r ** 3) * (dxh * x).mean(-1, keepdims=True)
    return dx, dg


def rope_tables(T, hd, base=10000.0):
    inv = 1.0 / (base ** (np.arange(0, hd, 2) / hd))
    ang = np.outer(np.arange(T), inv)
    return np.cos(ang), np.sin(ang)


def rope_fwd(x, cos, sin):
    y = np.empty_like(x)
    x0, x1 = x[..., 0::2], x[..., 1::2]
    y[..., 0::2] = x0 * cos - x1 * sin
    y[..., 1::2] = x0 * sin + x1 * cos
    return y


def rope_bwd(dy, cos, sin):  # الدوران العكسي: مصفوفة الدوران المنقولة
    dx = np.empty_like(dy)
    d0, d1 = dy[..., 0::2], dy[..., 1::2]
    dx[..., 0::2] = d0 * cos + d1 * sin
    dx[..., 1::2] = -d0 * sin + d1 * cos
    return dx


def sigmoid(z):
    z = np.clip(z, -60, 60)
    return 1.0 / (1.0 + np.exp(-z))


def ffn_fwd(h, W1, W3, W2):
    a = h @ W1
    b = h @ W3
    sg = sigmoid(a)
    si = a * sg
    u = si * b
    return u @ W2, (h, a, b, sg, si, u)


def ffn_bwd(dout, c, W1, W3, W2):
    h, a, b, sg, si, u = c
    d = h.shape[-1]
    hid = W1.shape[1]
    dout2, h2, u2 = dout.reshape(-1, d), h.reshape(-1, d), u.reshape(-1, hid)
    dW2 = u2.T @ dout2
    du = (dout2 @ W2.T).reshape(a.shape)
    db = du * si
    da = du * b * (sg + a * sg * (1 - sg))
    dW3 = h2.T @ db.reshape(-1, hid)
    dW1 = h2.T @ da.reshape(-1, hid)
    dh = da @ W1.T + db @ W3.T
    return dh, dW1, dW3, dW2


class GPT:
    def __init__(self, V, ctx=96, d=64, heads=4, layers=3, seed=0, dtype=np.float32, std=0.02):
        assert d % heads == 0 and (d // heads) % 2 == 0
        self.cfg = dict(V=V, ctx=ctx, d=d, heads=heads, layers=layers, arch=ARCH)
        self.V, self.T, self.d, self.H, self.L = V, ctx, d, heads, layers
        self.hid = max(8, (8 * d) // 3)
        self.chars = None
        rng = np.random.default_rng(seed)
        n = lambda *s, sc=std: rng.normal(0, sc, s)
        r = std / np.sqrt(2 * layers)
        P = {"tok": n(V, d), "nf": np.ones(d)}
        for i in range(layers):
            P.update({f"{i}.n1": np.ones(d), f"{i}.Wqkv": n(d, 3 * d), f"{i}.Wo": n(d, d, sc=r),
                      f"{i}.n2": np.ones(d), f"{i}.W1": n(d, self.hid), f"{i}.W3": n(d, self.hid),
                      f"{i}.W2": n(self.hid, d, sc=r)})
        self.P = {k: v.astype(dtype) for k, v in P.items()}
        self.mask = np.tril(np.ones((ctx, ctx), bool))

    def forward(self, idx, targets=None):
        P, H, d = self.P, self.H, self.d
        B, T = idx.shape
        hs = d // H
        cos, sin = rope_tables(T, hs)
        cos, sin = cos.astype(P["tok"].dtype), sin.astype(P["tok"].dtype)
        x = P["tok"][idx]
        C = {"idx": idx, "blocks": [], "cos": cos, "sin": sin}
        for i in range(self.L):
            p = lambda nm: P[f"{i}.{nm}"]
            c = {}
            h, c["n1"] = rms_fwd(x, p("n1"))
            q, k, v = np.split(h @ p("Wqkv"), 3, axis=-1)
            sp = lambda t: t.reshape(B, T, H, hs).transpose(0, 2, 1, 3)
            q, k, v = rope_fwd(sp(q), cos, sin), rope_fwd(sp(k), cos, sin), sp(v)
            s = q @ k.transpose(0, 1, 3, 2) / math.sqrt(hs)
            att = softmax(np.where(self.mask[:T, :T], s, -1e9))
            om = (att @ v).transpose(0, 2, 1, 3).reshape(B, T, d)
            x1 = x + om @ p("Wo")
            h2, c["n2"] = rms_fwd(x1, p("n2"))
            out, c["ffn"] = ffn_fwd(h2, p("W1"), p("W3"), p("W2"))
            x = x1 + out
            c.update(h=h, q=q, k=k, v=v, att=att, om=om, h2=h2)
            C["blocks"].append(c)
        xf, C["nf"] = rms_fwd(x, P["nf"])
        logits = xf @ P["tok"].T
        self.cache = C
        if targets is None:
            return logits, None
        probs = softmax(logits)
        C.update(xf=xf, probs=probs, targets=targets)
        return logits, float(-np.log(probs[np.arange(B)[:, None], np.arange(T)[None, :], targets] + 1e-12).mean())

    def backward(self):
        P, C, H, d = self.P, self.cache, self.H, self.d
        G = {k: np.zeros_like(v) for k, v in P.items()}
        B, T = C["idx"].shape
        hs = d // H
        dl = C["probs"].copy()
        dl[np.arange(B)[:, None], np.arange(T)[None, :], C["targets"]] -= 1
        dl = (dl / (B * T)).reshape(-1, self.V)
        G["tok"] += dl.T @ C["xf"].reshape(-1, d)
        dx, G["nf"] = rms_bwd((dl @ P["tok"]).reshape(B, T, d), C["nf"])
        for i in reversed(range(self.L)):
            p = lambda nm: P[f"{i}.{nm}"]
            c = C["blocks"][i]
            dh2, G[f"{i}.W1"], G[f"{i}.W3"], G[f"{i}.W2"] = ffn_bwd(dx, c["ffn"], p("W1"), p("W3"), p("W2"))
            dn2, G[f"{i}.n2"] = rms_bwd(dh2, c["n2"])
            dx1 = dx + dn2
            dom = dx1 @ p("Wo").T
            G[f"{i}.Wo"] = c["om"].reshape(-1, d).T @ dx1.reshape(-1, d)
            do = dom.reshape(B, T, H, hs).transpose(0, 2, 1, 3)
            datt = do @ c["v"].transpose(0, 1, 3, 2)
            dv = c["att"].transpose(0, 1, 3, 2) @ do
            ds = c["att"] * (datt - (datt * c["att"]).sum(-1, keepdims=True)) / math.sqrt(hs)
            dq = rope_bwd(ds @ c["k"], C["cos"], C["sin"])
            dk = rope_bwd(ds.transpose(0, 1, 3, 2) @ c["q"], C["cos"], C["sin"])
            mg = lambda t: t.transpose(0, 2, 1, 3).reshape(B, T, d)
            dqkv = np.concatenate([mg(dq), mg(dk), mg(dv)], -1)
            dh = dqkv @ p("Wqkv").T
            G[f"{i}.Wqkv"] = c["h"].reshape(-1, d).T @ dqkv.reshape(-1, 3 * d)
            dn1, G[f"{i}.n1"] = rms_bwd(dh, c["n1"])
            dx = dx1 + dn1
        np.add.at(G["tok"], C["idx"], dx)
        return G

    def sample(self, prompt, n=200, temp=0.8, top_k=20, seed=None):
        stoi = {c: i for i, c in enumerate(self.chars)}
        ids = [stoi.get(c, 0) for c in prompt] or [0]
        rng = np.random.default_rng(seed)
        out = []
        for _ in range(n):
            logits = self.forward(np.array([ids[-self.T:]]))[0][0, -1].astype(np.float64) / max(temp, 1e-3)
            if top_k and top_k < len(logits):
                logits = np.where(logits < np.sort(logits)[-top_k], -1e9, logits)
            nxt = int(rng.choice(len(logits), p=softmax(logits)))
            ids.append(nxt)
            out.append(nxt)
        return "".join(self.chars[i] for i in out).replace("\x00", "")


class Adam:
    def __init__(self, P, b1=0.9, b2=0.99, eps=1e-8):
        self.m = {k: np.zeros_like(v) for k, v in P.items()}
        self.v = {k: np.zeros_like(v) for k, v in P.items()}
        self.t, self.b1, self.b2, self.eps = 0, b1, b2, eps

    def step(self, P, G, lr):
        self.t += 1
        for k in P:
            self.m[k] = self.b1 * self.m[k] + (1 - self.b1) * G[k]
            self.v[k] = self.b2 * self.v[k] + (1 - self.b2) * G[k] ** 2
            mh = self.m[k] / (1 - self.b1 ** self.t)
            vh = self.v[k] / (1 - self.b2 ** self.t)
            P[k] -= (lr * mh / (np.sqrt(vh) + self.eps)).astype(P[k].dtype)


def gradcheck():  # يقارن الانتشار العكسي بالمشتقات العددية: الخطأ يجب أن يكون ~1e-6
    m = GPT(11, ctx=8, d=16, heads=2, layers=2, seed=1, dtype=np.float64, std=0.3)
    rng = np.random.default_rng(2)
    x, y = rng.integers(0, 11, (3, 8)), rng.integers(0, 11, (3, 8))
    m.forward(x, y)
    G = m.backward()
    worst = 0.0
    for k, p in m.P.items():
        for _ in range(4):
            ix = tuple(int(rng.integers(0, s)) for s in p.shape)
            old = p[ix]
            p[ix] = old + 1e-5
            lp = m.forward(x, y)[1]
            p[ix] = old - 1e-5
            lm = m.forward(x, y)[1]
            p[ix] = old
            num = (lp - lm) / 2e-5
            worst = max(worst, abs(num - G[k][ix]) / max(1e-4, abs(num) + abs(G[k][ix])))
    return worst


# ======================= 2) البيانات والتدريب والحفظ =======================
def load_corpus(limit=2_000_000):
    parts = []
    for f in sorted(os.listdir(DATA)):
        if f.endswith(".txt"):
            with open(os.path.join(DATA, f), encoding="utf-8", errors="ignore") as h:
                parts.append(h.read())
    return "\n\n".join(parts)[-limit:]


_MODEL = {"m": None, "loaded": False}


def save_model(m):
    np.savez(os.path.join(DATA, "model.npz"), **m.P)
    with open(os.path.join(DATA, "model.json"), "w", encoding="utf-8") as f:
        json.dump({"cfg": m.cfg, "chars": m.chars}, f, ensure_ascii=False)
    _MODEL["loaded"] = False


def load_model():
    if _MODEL["loaded"]:
        return _MODEL["m"]
    _MODEL["loaded"], _MODEL["m"] = True, None
    try:
        with open(os.path.join(DATA, "model.json"), encoding="utf-8") as f:
            meta = json.load(f)
        z = np.load(os.path.join(DATA, "model.npz"))
        cfg = dict(meta["cfg"])
        if cfg.pop("arch", None) != ARCH:
            return None  # نموذج بمعمارية قديمة: يُعاد تدريبه
        m = GPT(**cfg)
        m.P = {k: z[k] for k in z.files}
        m.chars = meta["chars"]
        _MODEL["m"] = m
    except Exception:
        pass
    return _MODEL["m"]


def train(steps=1500, B=16, lr=3e-3, d=64, heads=4, layers=3, progress=None):
    text = load_corpus()
    if len(text) < 500:
        return "البيانات قليلة جداً (أقل من 500 حرف). ضع ملفات .txt في مجلد data أو استعمل /learn و /teach."
    chars = ["\x00"] + sorted(set(text))
    stoi = {c: i for i, c in enumerate(chars)}
    ids = np.array([stoi[c] for c in text], dtype=np.int64)
    ctx = int(min(96, max(16, len(ids) // 8)))
    old = load_model()
    if old and old.chars == chars and old.T == ctx:
        m = old  # نكمل التدريب من حيث توقف
    else:
        m = GPT(len(chars), ctx, d, heads, layers)
        m.chars = chars
    cut = len(ids) - len(ids) // 20 if len(ids) > 5000 else len(ids)
    tr, va = ids[:cut], ids[cut:]
    rng = np.random.default_rng(int(time.time()))
    T = m.T

    def batch(src):
        ix = rng.integers(0, len(src) - T - 1, B)
        return np.stack([src[i:i + T] for i in ix]), np.stack([src[i + 1:i + T + 1] for i in ix])

    opt, t0, loss = Adam(m.P), time.time(), 0.0
    try:
        for s in range(1, steps + 1):
            x, y = batch(tr)
            loss = m.forward(x, y)[1]
            G = m.backward()
            gn = math.sqrt(sum(float((g.astype(np.float64) ** 2).sum()) for g in G.values()))
            if gn > 1.0:
                G = {k: g / gn for k, g in G.items()}
            warm = min(1.0, s / 50)
            opt.step(m.P, G, lr * warm * (0.1 + 0.45 * (1 + math.cos(math.pi * s / steps))))
            if s % 100 == 0 or s == steps:
                v = f" | تحقق {np.mean([m.forward(*batch(va))[1] for _ in range(3)]):.3f}" if len(va) > T + 2 else ""
                say(f"  خطوة {s}/{steps} | خسارة {loss:.3f}{v} | {time.time() - t0:.0f}ث", flush=True)
                if progress:
                    progress(s, steps, loss)
    except KeyboardInterrupt:
        say("  (تم الإيقاف، سأحفظ ما تعلّمه)")
    save_model(m)
    return f"تم التدريب والحفظ. الخسارة الأخيرة {loss:.3f} (كلما نقصت كان أفضل). جرّب /gen"


# ======================= 3) استرجاع المعرفة: BM25 على جمل من الويب =======================
AR = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def norm(t):
    return re.sub(r"[\u064B-\u0652\u0640]", "", t).translate(AR).lower()


STOP = {norm(w) for w in ("في من على إلى عن ما ماذا هو هي هذا هذه ذلك كان كيف لماذا متى أين اين هل مع أو ثم قد كم "
                          "the a an of is are was to in on for and or what how why when who where").split()}


def toks(t):
    ws = re.findall(r"\w+", norm(t))
    return [w[2:] if w.startswith("ال") and len(w) > 4 else w for w in ws if w not in STOP]


def sentences(text):
    text = re.sub(r"^TITLE:.*\nURL:.*\n", "", text)
    out = []
    for s in re.split(r"(?<=[.!?؟])\s+|\n+", text):
        s = re.sub(r"\s+", " ", s).strip()
        if 30 <= len(s) <= 400 and len(toks(s)) >= 4:
            out.append(s)
    return out


def bm25(q, docs, k1=1.5, b=0.75):
    N = len(docs)
    avg = sum(map(len, docs)) / max(N, 1) or 1
    df = Counter()
    for d in docs:
        df.update(set(d))
    res = []
    for d in docs:
        tf, s = Counter(d), 0.0
        for t in set(q):
            if t in tf:
                idf = math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5))
                s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / avg))
        res.append(s)
    return res


def jload(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def jsave(name, obj):
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def learn_text(url, text):  # كل صفحة يقرؤها تصبح مادة تدريب لنموذجه
    seen = jload("learned.json", [])
    p = os.path.join(DATA, "web.txt")
    if url in seen or (os.path.exists(p) and os.path.getsize(p) > 5_000_000):
        return
    with open(p, "a", encoding="utf-8") as f:
        f.write(text + "\n\n")
    jsave("learned.json", seen + [url])


def search_results(q, n=8):  # محرك بحث بلا مفتاح (DuckDuckGo). لا يُستعمل Google: يتطلب API أو يحجب الزحف
    rows = re.findall(r"^\d+\. (.*)\n   (\S+)\n   (.*)$", web_search(q, n), re.M)
    return [(t, u, sn) for t, u, sn in rows][:n]


def visit_all(rows, max_pages=6, delay=1.0):  # يزور كل نتيجة (حتى الحد) ويحفظها، باحترام robots.txt وبتأخير بين الطلبات
    robots, texts = {}, []
    for title, url, _ in rows[:max_pages]:
        if not allowed(url, robots):
            note("tool/result", name="visit", url=url[:200], ok=False, error="robots.txt")
            continue
        note("tool/call", name="visit", url=url[:200])
        try:
            text = fetch_url(url, 20000)
        except Exception as e:
            note("tool/result", name="visit", url=url[:200], ok=False, error=str(e)[:150])
            continue
        n = store_page(url, text)
        note("tool/result", name="visit", url=url[:200], ok=True, sentences=n)
        texts.append((url, text, n))
        time.sleep(delay)
    return texts


def research(q, k=5):  # بحث، ثم زيارة كل نتيجة، ثم اختيار أنسب الجمل من كل ما قُرئ
    rows = search_results(q, 8)
    if not rows:
        return [], "لم أجد نتائج الآن (قد يكون البحث محجوباً مؤقتاً)."
    visited = visit_all(rows)
    if not visited:
        return [], "تعذّر الوصول إلى الصفحات الموجودة في نتائج البحث."
    docs = [(s_, url) for url, text, _ in visited for s_ in sentences(text)]
    if not docs:
        return [], "وجدت صفحات لكن لا جملة فيها واضحة."
    sc = bm25(toks(q), [toks(s_) for s_, _ in docs])
    picked, per, seen = [], Counter(), set()
    for i in sorted(range(len(docs)), key=lambda i: -sc[i]):
        s_, u = docs[i]
        if sc[i] <= 0 or per[u] >= 2 or s_ in seen:
            continue
        picked.append((s_, u))
        per[u] += 1
        seen.add(s_)
        if len(picked) == k:
            break
    return picked, f"web:{len(visited)}"


LAST_SOURCES = []
OPEN_AR = ["حسب ما وجدت، ", "من اللي قرأته، ", "باختصار، ", "يعني باختصار، "]
OPEN_EN = ["From what I found, ", "In short, ", "Here's what I found: "]
CONN_AR = ["وأيضاً، ", "ومن جهة ثانية، ", "وكذلك، "]


def _host(u):
    if u.startswith("http"):
        h = urllib.parse.urlparse(u).netloc.lower()
        return h[4:] if h.startswith("www.") else h
    return "ملفاتك"


def _tidy(t):  # تنظيف جملة قبل الصياغة
    t = re.sub(r"\[\d+\]|\[[^\]]{0,20}\]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t if re.search(r"[.!?؟]$", t) else t + "."


def compose_answer(picked, how="", q=""):
    """يصيغ الجواب كأنك تحكي مع إنسان: افتتاحية، جمل مترابطة، ثم سطر واحد عن المصدر. لا قوائم ولا عناوين."""
    global LAST_SOURCES
    sents = [_tidy(s_) for s_, _ in picked]
    urls = list(dict.fromkeys(u for _, u in picked))
    LAST_SOURCES = urls
    seed = int(hashlib.md5((q or sents[0]).encode()).hexdigest(), 16)
    ar_q = bool(re.search(r"[\u0600-\u06FF]", q or ""))
    qt = set(toks(q)) if q else set()
    have = {t for x in sents for t in toks(x)}
    direct = not qt or len(qt & have) / len(qt) >= 0.5
    if direct:
        lead = (OPEN_AR if ar_q else OPEN_EN)[seed % (len(OPEN_AR) if ar_q else len(OPEN_EN))]
    else:
        lead = "لم أجد جواباً مباشراً، لكن أقرب ما وجدته: " if ar_q else "I couldn't find a direct answer, but the closest I found is: "
    body = lead + sents[0]
    for i, x in enumerate(sents[1:]):
        body += " " + (CONN_AR[(seed + i) % len(CONN_AR)] if ar_q and re.search(r"[\u0600-\u06FF]", x) else "") + x
    hosts = list(dict.fromkeys(_host(u) for u in urls))
    htxt = " و".join(hosts[:2]) + (" وغيرهما" if len(hosts) > 2 else "")
    if how == "kb":
        tail = "وهذا من معرفتي المحفوظة عندي، دون ما أحتاج أبحث"
    elif how == "partial":
        tail = "وهذا أفضل ما عندي حالياً، ولم أجد ما هو أحدث منه"
    elif how.startswith("web:"):
        tail = f"وقرأت {how[4:]} صفحات للتأكد وحفظتها عندي"
    else:
        tail = "وهذا ما توصلت إليه"
    return f"{body}\n\n{tail}، وأهم ما اعتمدت عليه: {htxt}. وإن أردت الروابط كاملة اكتب /sources."


def ask_web(q):  # الإجابة من البحث والزيارة، مصاغة كفقرة
    picked, info = research(q)
    return compose_answer(picked, info, q) if picked else info


def teach(q, a):
    items = jload("taught.json", [])
    jsave("taught.json", items + [{"q": q, "a": a}])
    with open(os.path.join(DATA, "dialog.txt"), "a", encoding="utf-8") as f:
        f.write(f"س: {q}\nج: {a}\n\n")


def taught(m):
    qt, best, bs = set(toks(m)), None, 0.0
    for it in jload("taught.json", []):
        it_t = set(toks(it["q"]))
        if qt and it_t:
            j = len(qt & it_t) / len(qt | it_t)
            if j > bs:
                best, bs = it, j
    return best["a"] if best and bs >= 0.6 else None


# ======================= 4) الموجّه والأوامر =======================
MATH = str.maketrans({**{c: str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")}, "×": "*", "÷": "/", "^": "**"})
QUESTION = re.compile(r"[؟?]\s*$|^(ما|ماذا|من|متى|اين|أين|كيف|لماذا|هل|كم|اشرح|عرف|عرّف|اخبرني|أخبرني|ابحث|"
                      r"what|who|when|where|how|why|explain|define|tell me|search)(\s|$)", re.I)
HELP = """أستطيع:
• الإجابة عن الأسئلة من الويب (جمل مستخرجة + مصادر): اسأل مباشرة
• الحساب: 12*(3+4)
• /teach سؤال => جواب   أعلّمك فتتذكره فوراً
• /learn رابط   أقرأ الصفحة وأضيفها لبيانات التدريب
• /train 1500   أدرّب نموذجي اللغوي على كل ما تعلّمته (ملفات data/*.txt)
• /gen نص   أكمل النص بنموذجي
• /py كود   أشغّله في الصندوق المعزول
• /remember مفتاح=قيمة ، /recall كلمة ، /forget مفتاح ، /stats
• /display   إصلاح ظهور العربية إن كانت مشوّهة في شاشتك
• /session [اسم]   الجلسة الحالية أو تغييرها (كل جلسة سجل منفصل)
• /sessions   كل الجلسات المحفوظة
• /tools   الأدوات المسجّلة
• /offline [on|off]   وضع بلا إنترنت (الافتراضي مفعّل): الجواب من فهرسي المحلي فقط
• /import_wiki ملف.xml.bz2 [عدد]   أبني الفهرس من نسخة ويكيبيديا الرسمية على قرصك
• /sim   المحاكيات الفيزيائية والكيميائية (مثل: /sim projectile v=20 angle=45 drag=0.1)
• /history [عدد]   آخر الرسائل من سجل الجلسة
• /crawl موضوع_أو_رابط 30   أزحف بأدب على الموضوع، وأحفظ ما أقرأ على القرص
• /resume موضوع 50   أستأنف الزحف من حيث توقّف (يبقى الطابور بعد الإغلاق)
• /import   أستورد نصوصك من data/import ، /kb   حالة المعرفة
• الواجهة: python3 solo_ai.py --ui"""


def math_expr(m):
    t = m.translate(MATH).strip().rstrip("=؟?")
    t = re.sub(r"^(احسب|كم يساوي|كم ناتج|calc|calculate)\s*", "", t, flags=re.I)
    ok = re.fullmatch(r"[\d\s+\-*/().%]+", t) and re.search(r"\d", t) and re.search(r"[+\-*/%]", t)
    return t if ok else None


def learn(url):
    note("tool/call", name="fetch_url", url=url[:300])
    try:
        text = fetch_url(url, 20000)
    except Exception as e:
        note("tool/result", name="fetch_url", ok=False)
        return f"تعذّر فتح الرابط: {e}"
    ss = sentences(text)
    if not ss:
        return "لم أجد نصاً صالحاً في الصفحة."
    store_page(url, text)
    return f"قرأت الصفحة وحفظت {len(ss)} جملة. من أولها:\n• " + "\n• ".join(ss[:2]) + "\nاكتب /train ليتعلّم نموذجي منها."


def chat(m):
    mdl = load_model()
    if mdl is None:
        return ("لا أعرف كيف أرد على هذا بعد. علّمني بـ /teach سؤال => جواب، أو اسألني سؤالاً لأبحث عنه، "
                "أو درّب نموذجي: /learn رابط ثم /train.")
    gen = re.split(r"\n\s*\n|\nس:", mdl.sample(f"س: {m}\nج:", 160))[0].strip()
    return f"{gen or '...'}\n(رد من نموذجي الصغير، قد يكون غير دقيق)"


# ---- سجل الأدوات: كل أداة مُسمّاة ووصفها واضح، وكل استدعاء يُسجَّل داخل الدورة ----
TOOL_REG = {}


def register_tool(name, fn, desc, risky=False):
    TOOL_REG[name] = {"fn": fn, "desc": desc, "risky": risky}


def call_tool(name, *a, **kw):
    if name not in TOOL_REG:
        raise KeyError(f"أداة غير مسجّلة: {name}")
    note("tool/call", name=name, args=json.dumps({"a": [str(x)[:120] for x in a],
                                                  "kw": {k: str(v)[:120] for k, v in kw.items()}}, ensure_ascii=False))
    try:
        out = TOOL_REG[name]["fn"](*a, **kw)
    except Exception as e:
        note("tool/result", name=name, ok=False, error=str(e)[:200])
        raise
    note("tool/result", name=name, ok=True, out=str(out)[:200])
    return out


register_tool("calc", calc, "حساب تعبير رياضي")
register_tool("run_python", run_python, "تشغيل كود Python في صندوق معزول بلا شبكة", risky=True)
register_tool("remember", remember, "حفظ معلومة دائمة عنك")
register_tool("recall", recall, "استرجاع معلومات محفوظة")
register_tool("forget", forget, "حذف معلومة محفوظة")
register_tool("web_search", web_search, "بحث في الويب (DuckDuckGo بلا مفتاح)")
register_tool("fetch_url", fetch_url, "قراءة نص صفحة ويب")


def memory_hits(m, k=3):  # معلومات من الذاكرة تشترك في كلمات مع السؤال
    qt = set(toks(m))
    out = []
    for key, v in load_mem().items():
        kt = set(toks(key))
        if kt and kt & qt:
            out.append(f"{key}: {_val(v)}")
    return out[:k]


def list_sessions():
    d = os.path.join(DATA, "sessions")
    if not os.path.isdir(d):
        return "لا توجد جلسات بعد."
    rows = []
    for f in sorted(os.listdir(d)):
        if not f.endswith(".jsonl"):
            continue
        with open(os.path.join(d, f), encoding="utf-8") as h:
            lines = h.read().splitlines()
        turns = sum(1 for l in lines if '"type": "turn/start"' in l)
        rows.append(f"{f[:-6]}: {turns} دورة")
    return "\n".join(rows) or "لا توجد جلسات بعد."


# ======================= 4f) محاكاة فيزيائية وكيميائية محلية + صياغة الإجابة =======================
# كل نموذج يحسب بعددياً (RK4) ويقارن بالصيغة التحليلية عند وجودها. الإجابة جملة عربية تشرح، لا أرقام مجرّدة.
G_EARTH = 9.81
R_GAS = 0.082057  # لتر·atm/(مول·كلفن)
ATOMIC = {"H": 1.008, "He": 4.0026, "Li": 6.94, "B": 10.81, "C": 12.011, "N": 14.007, "O": 15.999, "F": 18.998,
          "Na": 22.990, "Mg": 24.305, "Al": 26.982, "Si": 28.086, "P": 30.974, "S": 32.06, "Cl": 35.45,
          "K": 39.098, "Ca": 40.078, "Fe": 55.845, "Cu": 63.546, "Zn": 65.38, "Br": 79.904, "Ag": 107.87,
          "I": 126.90, "Ba": 137.33, "Pb": 207.2}


def rk4_step(f, t, y, dt):
    k1 = f(t, y)
    k2 = f(t + dt / 2, [a + dt / 2 * b for a, b in zip(y, k1)])
    k3 = f(t + dt / 2, [a + dt / 2 * b for a, b in zip(y, k2)])
    k4 = f(t + dt, [a + dt * b for a, b in zip(y, k3)])
    return [a + dt / 6 * (b + 2 * c + 2 * d + e) for a, b, c, d, e in zip(y, k1, k2, k3, k4)]


def sim_projectile(v=20.0, angle=45.0, drag=0.0):
    th, g = math.radians(angle), G_EARTH
    vx0, vy0 = v * math.cos(th), v * math.sin(th)
    T_id, R_id, H_id = 2 * vy0 / g, vx0 * 2 * vy0 / g, vy0 ** 2 / (2 * g)
    if drag <= 0:
        return {"range": R_id, "height": H_id, "time": T_id, "ideal_range": R_id, "drag": 0.0}
    f = lambda t, y: [y[2], y[3], -drag * math.hypot(y[2], y[3]) * y[2], -g - drag * math.hypot(y[2], y[3]) * y[3]]
    y, t, dt, Hmax = [0.0, 0.0, vx0, vy0], 0.0, 0.0005, 0.0
    while t < 600:
        y_new = rk4_step(f, t, y, dt)
        t += dt
        if y_new[1] <= 0:  # لحظة الهبوط بالاستيفاء الخطي
            frac = y[1] / (y[1] - y_new[1]) if y[1] != y_new[1] else 0
            return {"range": y[0] + frac * (y_new[0] - y[0]), "height": Hmax, "time": t - dt + frac * dt,
                    "ideal_range": R_id, "drag": drag}
        y = y_new
        Hmax = max(Hmax, y[1])
    return {"range": y[0], "height": Hmax, "time": t, "ideal_range": R_id, "drag": drag}


def sim_pendulum(L=1.0, angle=20.0):
    th0, g = math.radians(angle), G_EARTH
    f = lambda t, y: [y[1], -(g / L) * math.sin(y[0])]
    T_small = 2 * math.pi * math.sqrt(L / g)
    y, t, dt, ups = [th0, 0.0], 0.0, 0.0005, []
    while t < 4 * T_small and len(ups) < 3:
        y_new = rk4_step(f, t, y, dt)
        if y[0] < 0 <= y_new[0] and y[1] > 0:  # عبور صاعد للصفر
            ups.append(t)
        y, t = y_new, t + dt
    period = ups[1] - ups[0] if len(ups) >= 2 else T_small
    return {"period": period, "small_angle_period": T_small, "angle": angle, "L": L}


def sim_free_fall(h=100.0, drag=0.0):
    g = G_EARTH
    t_id = math.sqrt(2 * h / g)
    if drag <= 0:
        return {"time": t_id, "impact_speed": g * t_id, "ideal_time": t_id, "drag": 0.0, "v_terminal": None}
    f = lambda t, y: [-y[1], g - drag * abs(y[1]) * y[1]]
    y, t, dt = [h, 0.0], 0.0, 0.0005
    while y[0] > 0 and t < 600:
        y_new = rk4_step(f, t, y, dt)
        if y_new[0] <= 0:
            break
        y, t = y_new, t + dt
    return {"time": t, "impact_speed": abs(y[1]), "ideal_time": t_id, "drag": drag, "v_terminal": math.sqrt(g / drag)}


def sim_spring(m=1.0, k=4.0, x0=0.1, c=0.0):
    w0 = math.sqrt(k / m)
    wd2 = w0 ** 2 - (c / (2 * m)) ** 2
    period = 2 * math.pi / math.sqrt(wd2) if wd2 > 0 else None
    half = (2 * m * math.log(2) / c) if c > 0 else None
    return {"period": period, "half_life": half, "m": m, "k": k, "c": c, "x0": x0}


def sim_rc(R=1000.0, C=0.001, V=5.0):
    tau = R * C
    f = lambda t, y: [(V - y[0]) / tau]
    y, t, dt = [0.0], 0.0, tau / 2000
    t63 = None
    while t < 6 * tau:
        y = rk4_step(f, t, y, dt)
        t += dt
        if t63 is None and y[0] >= 0.632 * V:
            t63 = t
    return {"tau": tau, "t63": t63, "t99": 4.605 * tau, "R": R, "C": C, "V": V}


def parse_formula(f):
    tokens = re.findall(r"[A-Z][a-z]?|\d+|[()]", f)
    if "".join(tokens) != f:
        raise ValueError("صيغة كيميائية غير مفهومة")
    stack = [{}]
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t == "(":
            stack.append({})
        elif t == ")":
            grp = stack.pop()
            mult = 1
            if i + 1 < len(tokens) and tokens[i + 1].isdigit():
                mult = int(tokens[i + 1])
                i += 1
            if not stack:
                raise ValueError("أقواس غير متوازنة")
            for el, n in grp.items():
                stack[-1][el] = stack[-1].get(el, 0) + n * mult
        elif re.fullmatch(r"[A-Z][a-z]?", t):
            if t not in ATOMIC:
                raise ValueError(f"عنصر غير معروف: {t}")
            n = 1
            if i + 1 < len(tokens) and tokens[i + 1].isdigit():
                n = int(tokens[i + 1])
                i += 1
            stack[-1][t] = stack[-1].get(t, 0) + n
        i += 1
    if len(stack) != 1:
        raise ValueError("أقواس غير متوازنة")
    return stack[0]


def sim_molar(formula="H2O"):
    comp = parse_formula(str(formula))
    return {"formula": formula, "mass": sum(ATOMIC[e] * n for e, n in comp.items()), "comp": comp}


def sim_ph(conc=0.01, kind="acid"):
    if kind == "base":
        poh = -math.log10(conc)
        return {"pH": 14 - poh, "kind": kind, "conc": conc, "pOH": poh}
    return {"pH": -math.log10(conc), "kind": kind, "conc": conc}


def sim_gas(n=1.0, T=273.15, V=22.4):
    return {"P": n * R_GAS * T / V, "n": n, "T": T, "V": V}


def _c_projectile(p, r):
    txt = (f"إذا قُذف جسم بسرعة {p['v']:g} م/ث بزاوية {p['angle']:g}°، فسيبلغ أقصى ارتفاع نحو {r['height']:.1f} م، "
           f"ويعود إلى مستوى الانطلاق بعد نحو {r['time']:.1f} ث بعد مسافة أفقية قدرها {r['range']:.1f} م.")
    if r["drag"] > 0:
        txt += (f" هذه النتيجة تأخذ مقاومة الهواء بالاعتبار (معامل {r['drag']:g})، وبدونها كانت المسافة "
                f"{r['ideal_range']:.1f} م، أي أن المقاومة قلّصتها بنحو {100 * (1 - r['range'] / r['ideal_range']):.0f}%.")
    else:
        txt += " النتيجة مثالية، بلا مقاومة هواء، ومطابقة للمعادلات التحليلية المعروفة."
    return txt


def _c_pendulum(p, r):
    return (f"البندول طوله {r['L']:g} م وزاوية انطلاقه {r['angle']:g}°. زمن ذبذبته الكامل نحو {r['period']:.2f} ث. "
            f"التقريب الكلاسيكي للزوايا الصغيرة يعطي {r['small_angle_period']:.2f} ث، والفرق بينهما يتسع كلما كبرت الزاوية.")


def _c_fall(p, r):
    txt = (f"يسقط الجسم من ارتفاع {p['h']:g} م ويصل إلى الأرض بعد نحو {r['time']:.2f} ث"
           f"، بسرعة قرب {r['impact_speed']:.1f} م/ث.")
    if r["drag"] > 0:
        txt += (f" مع مقاومة الهواء (معامل {r['drag']:g}) يستغرق {r['time']:.2f} ث بدلاً من {r['ideal_time']:.2f} ث، "
                f"ويقترب تسارعه من الصفر عند سرعة حدّية نحو {r['v_terminal']:.1f} م/ث.")
    return txt


def _c_spring(p, r):
    txt = f"نابض بكتلة {r['m']:g} كغ وثابت {r['k']:g} نيوتن/م "
    if r["period"] is None:
        return txt + "مع تخامد كبير لا يهتز، بل يعود إلى التوازن دون ذبذبة."
    txt += f"زمن ذبذبته الكامل نحو {r['period']:.2f} ث."
    txt += (f" مع تخامد {r['c']:g} تنخفض سعة الاهتزاز إلى نصفها خلال نحو {r['half_life']:.2f} ث."
            if r["c"] > 0 else " لا يوجد تخامد، فتستمر الذبذبة بالسعة نفسها.")
    return txt


def _c_rc(p, r):
    return (f"عند شحن مكثف سعته {r['C']:g} فاراد عبر مقاومة {r['R']:g} أوم من مصدر {r['V']:g} فولت، "
            f"يبلغ الجهد نحو 63% من قيمته النهائية بعد ثابت الزمن τ = RC = {r['tau']:.4g} ث، "
            f"ويقارب 99% بعد نحو {r['t99']:.4g} ث.")


def _c_molar(p, r):
    parts = ", ".join(f"{n} ذرة {e}" for e, n in r["comp"].items())
    return f"الكتلة المولية لـ {r['formula']} تساوي تقريباً {r['mass']:.2f} غ/مول، وتتكون جزيئته من {parts}."


def _c_ph(p, r):
    if r["kind"] == "base":
        return (f"محلول قاعدة قوية بتركيز {r['conc']:g} مول/لتر له pOH ≈ {r['pOH']:.2f}، فيكون pH ≈ {r['pH']:.2f}. "
                "(افتراض: القاعدة أحادية الهيدروكسيد وتتفكك كلياً.)")
    return (f"محلول حمض قوي بتركيز {r['conc']:g} مول/لتر له pH ≈ {r['pH']:.2f}، لأن الحمض القوي يتفكك كلياً. "
            "(افتراض: الحمض أحادي البروتون.)")


def _c_gas(p, r):
    return (f"لغاز مثالي عدد مولاته {r['n']:g} عند {r['T']:g} كلفن في حجم {r['V']:g} لتر، يكون الضغط نحو {r['P']:.3f} atm، "
            "وذلك من قانون الغاز المثالي PV = nRT.")


SIMS = {
    "projectile": (sim_projectile, _c_projectile, "قذف جسم في الهواء أو بلا هواء"),
    "pendulum": (sim_pendulum, _c_pendulum, "بندول بسيط بالزاوية الكبيرة"),
    "fall": (sim_free_fall, _c_fall, "سقوط حر مع أو بدون مقاومة الهواء"),
    "spring": (sim_spring, _c_spring, "نابض يهتز مع تخامد"),
    "rc": (sim_rc, _c_rc, "شحن مكثف عبر مقاومة"),
    "molar": (sim_molar, _c_molar, "الكتلة المولية لصيغة كيميائية"),
    "ph": (sim_ph, _c_ph, "pH لحمض أو قاعدة قوية"),
    "gas": (sim_gas, _c_gas, "قانون الغاز المثالي"),
}
for _n, (_fn, _c, _d) in SIMS.items():
    register_tool("sim:" + _n, _fn, "محاكاة: " + _d)


def sim_answer(name, params):
    import inspect
    fn, compose, _ = SIMS[name]
    sig = inspect.signature(fn).parameters
    clean = {k: v for k, v in params.items() if v is not None}
    res = call_tool("sim:" + name, **clean)
    full = {k: sig[k].default for k in sig if sig[k].default is not inspect._empty}
    full.update(clean)
    txt = compose(full, res)
    assumed = [f"{k}={sig[k].default:g}" if isinstance(sig[k].default, (int, float)) else f"{k}={sig[k].default}"
               for k in sig if k not in clean and sig[k].default is not inspect._empty]
    if assumed:  # لا يُخفى أي افتراض
        txt += " (القيم غير المذكورة افترضتها: " + "، ".join(assumed) + ")"
    return txt


def _num(m, pats, default=None):
    for pat in pats:
        mm = re.search(pat + r"\D{0,12}?(\d+(?:\.\d+)?)", m)
        if mm:
            return float(mm.group(1))
    return default


def _drag(m):  # "مع مقاومة الهواء" بلا قيمة: معامل معقول افتراضياً
    v = _num(m, [r"مقاومة", r"drag"])
    if v is None and re.search(r"مقاومة|هواء|drag", m, re.I):
        return 0.05
    return v


def sim_intent(m):  # يفهم الطلب بالعربية أو الإنجليزية، ويعيد اسم المحاكاة ومعاملها
    if re.search(r"بندول|pendulum", m, re.I):
        return "pendulum", {"L": _num(m, [r"طول", r"L\s*="]), "angle": _num(m, [r"زاوية", r"angle"])}
    if re.search(r"نابض|زنبرك|spring", m, re.I):
        return "spring", {"m": _num(m, [r"كتلة", r"m\s*="]), "k": _num(m, [r"ثابت", r"k\s*="]),
                          "c": _num(m, [r"تخامد", r"c\s*="])}
    if re.search(r"مكثف|\bRC\b", m):
        return "rc", {"R": _num(m, [r"مقاومة", r"R\s*="]), "C": _num(m, [r"سعة", r"C\s*="]),
                      "V": _num(m, [r"فولت", r"V\s*="])}
    if re.search(r"سقوط|أسقط|سقط|يسقط|free fall", m, re.I):
        return "fall", {"h": _num(m, [r"ارتفاع", r"من", r"h\s*="]),
                        "drag": _drag(m)}
    if re.search(r"قذف|أرمي|ارمي|مقذوف|projectile|إطلاق", m, re.I):
        return "projectile", {"v": _num(m, [r"سرعة", r"v\s*="]), "angle": _num(m, [r"زاوية", r"angle"]),
                              "drag": _drag(m)}
    if re.search(r"كتلة مولية|molar mass|الكتلة المولية", m, re.I):
        f = re.search(r"\b((?:[A-Z][a-z]?\d*|\([A-Za-z0-9]+\)\d*)+)\b", m)
        return ("molar", {"formula": f.group(1)}) if f else None
    if re.search(r"\bpH\b|حموضة|قاعدة قوية", m, re.I):
        return "ph", {"conc": _num(m, [r"تركيز", r"conc"], 0.01), "kind": "base" if re.search(r"قاعدة", m) else "acid"}
    if re.search(r"قانون الغاز|غاز مثالي|ideal gas", m, re.I):
        return "gas", {"n": _num(m, [r"مول", r"n\s*="]), "T": _num(m, [r"كلفن", r"T\s*="]), "V": _num(m, [r"لتر", r"V\s*="])}
    if re.search(r"قذف|أرمي|ارمي|مقذوف", m):
        return None
    return None


def sim_command(arg):  # /sim اسم مفتاح=قيمة ...
    parts = arg.split()
    if not parts:
        return "المحاكيات: " + "، ".join(f"{n} ({d[2]})" for n, d in SIMS.items())
    name, params = parts[0], {}
    for kv in parts[1:]:
        if "=" in kv:
            k, v = kv.split("=", 1)
            try:
                params[k] = float(v)
            except ValueError:
                params[k] = v
    if name not in SIMS:
        return "محاكٍ غير معروف. اكتب /sim لعرض القائمة."
    return sim_answer(name, params)


def command(m):
    cmd, _, arg = m.partition(" ")
    arg = arg.strip()
    if cmd == "/help":
        return HELP
    if cmd == "/train":
        return train(int(arg) if arg.isdigit() else 1500)
    if cmd == "/gen":
        mdl = load_model()
        return mdl.sample(arg or "\n", 200) if mdl else "لا يوجد نموذج مدرَّب بعد. استعمل /train."
    if cmd == "/learn":
        note_urls(arg)
        return learn(arg)
    if cmd == "/teach":
        q, sep, a = arg.partition("=>")
        if not sep or not q.strip() or not a.strip():
            return "الصيغة: /teach سؤال => جواب"
        teach(q.strip(), a.strip())
        return "تعلّمت. (وأضفته لبيانات التدريب)"
    if cmd == "/py":
        try:
            return call_tool("run_python", arg)
        except Exception as e:
            return f"تعذّر التشغيل: {e}"
    if cmd == "/remember":
        k, _, v = arg.partition("=")
        return (call_tool("remember", k.strip(), v.strip()), "حفظت.")[1] if v else "الصيغة: /remember مفتاح=قيمة"
    if cmd == "/recall":
        return call_tool("recall", arg)
    if cmd == "/forget":
        return call_tool("forget", arg)
    if cmd == "/sources":
        return "\n".join(LAST_SOURCES) or "لا توجد مصادر لآخر إجابة."
    if cmd == "/offline":
        if arg in ("on", "off"):
            set_offline(arg == "on")
        return "وضع بلا إنترنت: " + ("مفعّل (أجيب من فهرسي المحلي فقط)" if is_offline() else "متوقف (يُسمح بالبحث الحي)")
    if cmd == "/import_wiki":
        path, _, n = arg.rpartition(" ")
        path, mx = (path, int(n)) if n.isdigit() and path else (arg, None)
        try:
            pages, added = import_wiki(path, mx, progress=lambda a, b: say(f"  {a:,} مقالة، {b:,} جملة جديدة"))
        except Exception as e:
            return f"تعذّر الاستيراد: {e}"
        return f"فهرست {pages:,} مقالة وأضفت {added:,} جملة.\n" + kb_line()
    if cmd == "/sim":
        return sim_command(arg)
    if cmd == "/tools":
        return "\n".join(f"{n}: {t['desc']}" + (" (حساس)" if t["risky"] else "") for n, t in TOOL_REG.items())
    if cmd == "/sessions":
        return list_sessions()
    if cmd == "/stats":
        mdl = load_model()
        return (f"بيانات التدريب: {len(load_corpus()):,} حرف | معلومات علّمتها: {len(jload('taught.json', []))} | "
                f"صفحات تعلّمتها: {len(jload('learned.json', []))}\n"
                f"النموذج: {'مدرَّب (%d معامل)' % sum(p.size for p in mdl.P.values()) if mdl else 'غير مدرَّب'}\n"
                f"{kb_line()}\nالصندوق المعزول: {sandbox_status()}")
    if cmd == "/display":
        return display_cmd(arg)
    if cmd == "/session":
        if arg:
            _CUR["sid"] = arg
        s = cur_session()
        return f"الجلسة: {s.sid} | دورات: {s.n} | السجل: {s.path}"
    if cmd == "/history":
        ms = cur_session().messages(int(arg) if arg.isdigit() else 10)
        return "\n".join(f"[{m['turn']}] {'أنت' if m['role'] == 'user' else 'أنا'}: {m['content'][:200]}" for m in ms) or "لا توجد رسائل بعد."
    if cmd == "/kb":
        sub, _, val = arg.partition(" ")
        if sub == "limit" and val.strip().isdigit():
            jsave("kb.json", {"limit_mb": int(val)})
            return f"سقف المعرفة صار {int(val)} م.ب"
        return kb_line()
    if cmd == "/import":
        try:
            return f"أضفت {kb_import(arg or os.path.join(DATA, 'import'))} جملة جديدة.\n" + kb_line()
        except Exception as e:
            return f"تعذّر الاستيراد: {e}"
    if cmd == "/resume":
        topic, _, n = arg.rpartition(" ")
        topic, pages = (topic, int(n)) if n.isdigit() and topic else (arg, 50)
        for msg in crawl_durable(topic, [], max_pages=pages):
            say(msg)
        return kb_line() + "\n" + str(frontier_status(topic))
    if cmd == "/crawl":
        seed, _, n = arg.rpartition(" ")
        seed, pages = (seed, int(n)) if n.isdigit() and seed else (arg, 30)
        try:
            url = re.match(r"https?://", seed)
            topic = urllib.parse.urlparse(seed).netloc if url else seed
            seeds = [seed] if url else crawl_seeds(seed)
            for msg in crawl_durable(topic, seeds, max_pages=pages):
                say(msg)
        except KeyboardInterrupt:
            return "أُوقف الزحف."
        except Exception as e:
            return f"تعذّر الزحف: {e}"
        return kb_line()
    return "أمر غير معروف. اكتب /help"


def respond(msg):
    m = msg.strip()
    if not m:
        return ""
    with cur_session().turn("command" if m.startswith("/") else "user") as t:
        t.event("user/message", text=m)
        reply = _respond_inner(m)
        t.event("assistant/message", text=str(reply))
        return reply


def _respond_inner(m):
    note_urls(m)
    if m.startswith("/"):
        return command(m)
    e = math_expr(m)
    if e:
        try:
            return f"{e} = {call_tool('calc', e)}"
        except Exception as ex:
            return f"تعذّر الحساب: {ex}"
    f = re.search(r"```(?:python)?\s*(.*?)```", m, re.S)
    if f:
        return command("/py " + f.group(1))
    a = taught(m)
    if a:
        return a
    u = re.search(r"https?://\S+", m)
    if u and len(m) < len(u.group(0)) + 4:
        return learn(u.group(0))
    si = sim_intent(m)
    if si:
        return sim_answer(*si)
    hits = memory_hits(m)
    reply = ask(m) if QUESTION.search(m) else chat(m)
    if hits:  # الذاكرة تدخل الإجابة حين تتصل بالسؤال، وتُذكر صراحة
        reply = "من ذاكرتي: " + " | ".join(hits) + "\n\n" + str(reply)
    return reply


# ======================= 4b) المعرفة المخزّنة (SQLite FTS5) + الزحف + الاستيراد =======================
KB_LOCK = threading.RLock()
_KB = {"conn": None, "path": None}


def kb():
    p = os.path.join(DATA, "kb.db")
    if _KB["path"] != p:
        if _KB["conn"]:
            _KB["conn"].close()
        c = sqlite3.connect(p, check_same_thread=False)
        c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(norm, text UNINDEXED, url UNINDEXED)")
        c.execute("CREATE TABLE IF NOT EXISTS seen(h INTEGER PRIMARY KEY)")
        c.execute("CREATE TABLE IF NOT EXISTS pages(url TEXT PRIMARY KEY, title TEXT, ts INTEGER, n INTEGER)")
        c.commit()
        _KB["conn"], _KB["path"] = c, p
    return _KB["conn"]


def kb_ok():
    try:
        kb()
        return True
    except Exception:
        return False


def kb_limit():
    return int(jload("kb.json", {}).get("limit_mb", 1500))


def kb_size_mb():
    p = os.path.join(DATA, "kb.db")
    return sum(os.path.getsize(p + x) for x in ("", "-wal", "-journal") if os.path.exists(p + x)) / 1e6


def kb_stats():
    st = {"sentences": 0, "pages": 0, "mb": 0.0, "limit_mb": kb_limit()}
    try:
        with KB_LOCK:
            c = kb()
            st["sentences"] = c.execute("SELECT count(*) FROM seen").fetchone()[0]
            st["pages"] = c.execute("SELECT count(*) FROM pages").fetchone()[0]
        st["mb"] = round(kb_size_mb(), 1)
    except Exception as e:
        st["error"] = f"SQLite بلا FTS5 ({e})"
    return st


def kb_line():
    k = kb_stats()
    if k.get("error"):
        return "المعرفة المخزّنة: غير متاحة " + k["error"]
    return f"المعرفة المخزّنة: {k['sentences']:,} جملة من {k['pages']:,} صفحة ({k['mb']} م.ب من {k['limit_mb']})"


def _h(sent):
    return int.from_bytes(hashlib.blake2b(norm(sent).encode(), digest_size=7).digest(), "big")


def kb_add(url, title, text):  # يخزّن جمل النص (بلا تكرار) ويفهرسها للبحث الفوري
    with KB_LOCK:
        c = kb()
        if kb_size_mb() >= kb_limit():
            return 0
        n = 0
        for sent in sentences(text):
            h = _h(sent)
            if c.execute("SELECT 1 FROM seen WHERE h=?", (h,)).fetchone():
                continue
            c.execute("INSERT INTO seen VALUES (?)", (h,))
            c.execute("INSERT INTO fts(norm, text, url) VALUES (?,?,?)", (" ".join(toks(sent)), sent, url))
            n += 1
        c.execute("INSERT OR REPLACE INTO pages VALUES (?,?,?,?)", (url, (title or "")[:200], int(time.time()), n))
        c.commit()
        return n


def store_page(url, text):  # كل صفحة تُقرأ: تُخزَّن في المعرفة وتصبح مادة تدريب
    ss = sentences(text)
    if ss:
        learn_text(url, " ".join(ss))
    if kb_ok():
        t = re.match(r"TITLE: (.*)", text)
        kb_add(url, t.group(1) if t else "", text)
    return len(ss)


def kb_answer(q, k=4):
    qt = list(dict.fromkeys(toks(q)))
    if not qt or not kb_ok():
        return [], 0.0
    match = " OR ".join('"' + t.replace('"', "") + '"' for t in qt[:12])
    try:
        with KB_LOCK:
            rows = kb().execute("SELECT text, url FROM fts WHERE fts MATCH ? ORDER BY bm25(fts) LIMIT 60", (match,)).fetchall()
    except Exception:
        return [], 0.0
    picked, per, got = [], Counter(), set()
    for text, url in rows:
        if per[url] >= 2 or text in got:
            continue
        picked.append((text, url))
        per[url] += 1
        got.add(text)
        if len(picked) == k:
            break
    have = {t for text, _ in picked for t in toks(text)}
    return picked, len(set(qt) & have) / len(qt)


def fmt_picked(picked):
    return "\n".join(f"• {t}" for t, _ in picked) + "\n\nالمصادر:\n" + "\n".join(dict.fromkeys(u for _, u in picked))


def ask(q):  # أولاً من معرفتي المخزّنة (فوري وبلا إنترنت)، ثم بحث وزيارة وحفظ، ثم أفضل ما في المعرفة
    picked, cov = kb_answer(q)
    note("tool/result", name="kb_search", hits=len(picked), coverage=round(cov, 2))
    if len(picked) >= 2 and cov >= 0.75:
        return compose_answer(picked, "kb", q)
    if is_offline():  # لا اتصال بأي شيء: الجواب من الفهرس المحلي فقط
        if picked:
            return compose_answer(picked, "kb", q)
        return ("لا أجد هذا في فهرسي المحلي. غذّه بـ /import_wiki أو /import، "
                "أو اسمح بالبحث الحي بـ /offline off.")
    web_picked, info = research(q)
    if web_picked:
        return compose_answer(web_picked, info, q)
    if picked:
        return compose_answer(picked, "partial", q)
    return info


def kb_import(path):  # يستورد ملفات .txt/.md (مثل نصوص ويكيبيديا المستخرجة) إلى المعرفة
    files = [os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs] if os.path.isdir(path) else [path]
    total = 0
    for f in files:
        if not f.lower().endswith((".txt", ".md")):
            continue
        name, buf = "file:" + os.path.basename(f), []
        with open(f, encoding="utf-8", errors="ignore") as h:
            for line in h:
                buf.append(line)
                if len(buf) >= 2000:
                    total += kb_add(name, "", "".join(buf))
                    buf = []
        if buf:
            total += kb_add(name, "", "".join(buf))
    return total


def allowed(url, cache):  # احترام robots.txt
    u = urllib.parse.urlparse(url)
    base = f"{u.scheme}://{u.netloc}"
    rp = cache.get(base)
    if rp is None:
        rp = urllib.robotparser.RobotFileParser()
        try:
            rp.parse(http_get(base + "/robots.txt")[0].splitlines())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                rp.disallow_all = True
            else:
                rp.allow_all = True
        except Exception:
            rp.allow_all = True
        cache[base] = rp
    return rp.can_fetch("MyAgent", url)


def crawl_seeds(seed):
    if re.match(r"https?://", seed):
        return [seed]
    rows = re.findall(r"^\d+\. (.*)\n   (\S+)\n   (.*)$", web_search(seed, 8), re.M)
    if not rows:
        raise RuntimeError("لم أجد نتائج بحث لهذا الموضوع")
    return [r[1] for r in rows][:6]


def crawl(seeds, max_pages=30, depth=2, per_domain=15, delay=1.5, stop=None):
    """زاحف مهذّب: robots.txt + تأخير بين الطلبات + حد لكل موقع + يبقى داخل موقع كل صفحة."""
    if http_get is None:
        raise RuntimeError("الزحف يحتاج agent.py الأحدث بجانب هذا الملف")
    queue, seen, per, last, robots, pages = [(u, 0) for u in seeds], set(seeds), Counter(), {}, {}, 0
    while queue and pages < max_pages and not (stop and stop.is_set()):
        url, d = queue.pop(0)
        host = urllib.parse.urlparse(url).netloc
        if per[host] >= per_domain or not allowed(url, robots):
            continue
        time.sleep(max(0.0, delay - (time.time() - last.get(host, 0))))
        last[host] = time.time()
        try:
            body, ctype = http_get(url)
            if "html" not in ctype:
                continue
            p = Text()
            p.feed(body)
        except Exception as e:
            yield f"✗ {url}: {e}"
            continue
        n = kb_add(url, p.title.strip(), "".join(p.out))
        per[host] += 1
        pages += 1
        yield f"✓ {n} جملة جديدة ← {url}"
        if d < depth:
            for hr in p.links:
                l = urllib.parse.urljoin(url, hr).split("#")[0]
                if (l.startswith(("http://", "https://")) and urllib.parse.urlparse(l).netloc == host and l not in seen
                        and not re.search(r"\.(jpe?g|png|gif|svg|webp|pdf|zip|mp[34]|css|js|ico)(\?|$)", l, re.I)):
                    seen.add(l)
                    queue.append((l, d + 1))
    yield f"انتهى الزحف: {pages} صفحة."


# ======================= 4e) زاحف دائم: الطابور محفوظ على القرص ويستأنف بعد أي إغلاق =======================
# الطابور جدول داخل قاعدة المعرفة نفسها (kb.db). لا يُحذف عند إغلاق البرنامج، وكل صفحة تُحفظ فور قراءتها.
# الحدود التي لا تُكسر: robots.txt، تأخير بين الطلبات، سقف لكل موقع، وسقف لحجم المعرفة، ومعيار ملاءمة للموضوع.
def frontier_db():
    c = kb()
    c.execute("CREATE TABLE IF NOT EXISTS frontier(url TEXT PRIMARY KEY, depth INT, host TEXT, topic TEXT, "
              "status TEXT DEFAULT 'queued', added INTEGER)")
    c.commit()
    return c


def crawl_durable(topic, seeds, max_pages=50, depth=2, per_domain=20, delay=2.0, min_relevance=0.5, stop=None):
    tt = list(dict.fromkeys(toks(topic)))
    with KB_LOCK:
        c = frontier_db()
        for u in seeds:
            c.execute("INSERT OR IGNORE INTO frontier VALUES(?,?,?,?,?,?)",
                      (u, 0, urllib.parse.urlparse(u).netloc, topic, "queued", int(time.time())))
        c.commit()
    robots, last, per, pages = {}, {}, Counter(), 0

    def mark(url, status):
        with KB_LOCK:
            c.execute("UPDATE frontier SET status=? WHERE url=?", (status, url))
            c.commit()

    while pages < max_pages and not (stop and stop.is_set()):
        with KB_LOCK:
            row = c.execute("SELECT url, depth, host FROM frontier WHERE status='queued' AND topic=? "
                            "ORDER BY depth, added LIMIT 1", (topic,)).fetchone()
        if not row:
            yield "انتهى الطابور: لا روابط بانتظار الزيارة."
            return
        url, d, host = row
        if per[host] >= per_domain or not allowed(url, robots):
            mark(url, "skipped")
            continue
        time.sleep(max(0.0, delay - (time.time() - last.get(host, 0))))
        last[host] = time.time()
        try:
            body, ctype = http_get(url)
            if "html" not in ctype:
                mark(url, "skipped")
                continue
            pg = Text()
            pg.feed(body)
        except Exception as e:
            mark(url, "failed")
            yield f"✗ {url}: {e}"
            continue
        text = "".join(pg.out)
        ts = set(toks(text))
        score = (sum(1 for t in tt if t in ts) / len(tt)) if tt else 1.0
        if score >= min_relevance:
            n = kb_add(url, pg.title.strip(), text)
            pages += 1
            per[host] += 1
            yield f"✓ ({score:.0%}) {n} جملة جديدة ← {url}"
        else:
            yield f"· تجاوزت (غير ذي صلة {score:.0%}) {url}"
        mark(url, "done")
        if d < depth:
            with KB_LOCK:
                for hr in pg.links:
                    l = urllib.parse.urljoin(url, hr).split("#")[0]
                    if not l.startswith(("http://", "https://")) or re.search(
                            r"\.(jpe?g|png|gif|svg|webp|pdf|zip|mp[34]|css|js|ico)(\?|$)", l, re.I):
                        continue
                    same = urllib.parse.urlparse(l).netloc == host
                    relevant = not tt or any(t in norm(l) for t in tt)
                    if same or relevant:
                        c.execute("INSERT OR IGNORE INTO frontier VALUES(?,?,?,?,?,?)",
                                  (l, d + 1, urllib.parse.urlparse(l).netloc, topic, "queued", int(time.time())))
                c.commit()
    yield f"توقّف الزحف عند {pages} صفحة. يُستأنف لاحقاً بـ /resume {topic}"


def frontier_status(topic=None):
    with KB_LOCK:
        c = frontier_db()
        q = "SELECT status, count(*) FROM frontier" + (" WHERE topic=?" if topic else "") + " GROUP BY status"
        return dict(c.execute(q, ((topic,) if topic else ())).fetchall())


# ======================= 4g) فهرس محلي من نسخ ويكيبيديا (dumps) + وضع بلا إنترنت =======================
# لا أملك نسخة من الإنترنت أسلّمها لك. هذا يبني فهرساً على قرصك من نسخة ويكيبيديا الرسمية التي تحمّلها أنت،
# ثم يجيب منها فقط، بلا أي اتصال ولا API.
def is_offline():
    return bool(jload("settings.json", {}).get("offline", True))


def set_offline(v):
    cfg = jload("settings.json", {})
    cfg["offline"] = bool(v)
    jsave("settings.json", cfg)


def wikitext_to_text(t):  # تنظيف نص ويكي: قوالب ومراجع وجداول وروابط
    t = re.sub(r"<!--.*?-->", " ", t, flags=re.S)
    t = re.sub(r"<ref[^>]*/>", " ", t)
    t = re.sub(r"<ref[^>]*>.*?</ref>", " ", t, flags=re.S)
    t = re.sub(r"\{\|.*?\|\}", " ", t, flags=re.S)
    prev = None
    while prev != t:  # القوالب المتداخلة من الداخل للخارج
        prev = t
        t = re.sub(r"\{\{[^{}]*\}\}", " ", t)
    t = re.sub(r"\[\[(?:File|Image|Category|Media|ملف|صورة|تصنيف|وسائط):[^\]]*\]\]", " ", t, flags=re.I)
    t = re.sub(r"\[\[[^\]|]*\|([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"\[\[([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"\[https?://[^\s\]]+\s*([^\]]*)\]", r"\1", t)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"'{2,}", "", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"^=+.*?=+\s*$", "", t, flags=re.M)
    t = re.sub(r"^[*#:;]+\s*", "", t, flags=re.M)
    return re.sub(r"[ \t]+", " ", t)


def import_wiki(path, max_articles=None, progress=None):
    """يقرأ ملف dump (xml أو xml.bz2) بالتدفق، ويفهرس المقالات الحقيقية فقط (لا تحويلات ولا صفحات نقاش)."""
    opener = bz2.open if path.endswith(".bz2") else open
    m = re.match(r"([a-z]+)wiki", os.path.basename(path))
    lang = m.group(1) if m else "wikipedia"
    pages = sentences_added = 0
    with KB_LOCK:
        kb().execute("PRAGMA synchronous=OFF")
    title = ns = text = None
    redirect = False
    root = None
    with opener(path, "rb") as f:
        for ev, el in ET.iterparse(f, events=("start", "end")):
            if ev == "start":
                root = root if root is not None else el
                continue
            tag = el.tag.rsplit("}", 1)[-1]
            if tag == "title":
                title = el.text
            elif tag == "ns":
                ns = el.text
            elif tag == "redirect":
                redirect = True
            elif tag == "text":
                text = el.text or ""
            elif tag == "page":
                if ns == "0" and not redirect and title and text:
                    url = f"https://{lang}.wikipedia.org/wiki/{title.replace(' ', '_')}"
                    sentences_added += kb_add(url, title, wikitext_to_text(text))
                    pages += 1
                    if progress and pages % 500 == 0:
                        progress(pages, sentences_added)
                title = ns = text = None
                redirect = False
                el.clear()
                if root is not None:
                    root.clear()
                if max_articles and pages >= max_articles:
                    break
    return pages, sentences_added


# ======================= 4c) الواجهة: خادم محلي + صفحة ويب =======================
JOBS = {"crawl": {"run": False, "log": [], "stop": threading.Event()},
        "train": {"run": False, "step": 0, "steps": 0, "loss": 0.0, "msg": ""}}


def job_crawl(seed, pages, resume=False):
    J = JOBS["crawl"]
    if J["run"]:
        return "الزحف يعمل بالفعل"
    J.update(run=True, log=[])
    J["stop"].clear()

    def work():
        try:
            url = re.match(r"https?://", seed)
            topic = urllib.parse.urlparse(seed).netloc if url else seed
            seeds = [] if resume else ([seed] if url else crawl_seeds(seed))
            for msg in crawl_durable(topic, seeds, max_pages=pages, stop=J["stop"]):
                J["log"] = (J["log"] + [msg])[-30:]
        except Exception as e:
            J["log"] = (J["log"] + [f"خطأ: {e}"])[-30:]
        J["run"] = False

    threading.Thread(target=work, daemon=True).start()
    return "بدأ الزحف"


def job_train(steps):
    J = JOBS["train"]
    if J["run"]:
        return "التدريب يعمل بالفعل"
    J.update(run=True, step=0, steps=steps, loss=0.0, msg="")

    def work():
        try:
            J["msg"] = train(steps, progress=lambda st, n, l: J.update(step=st, loss=l))
        except Exception as e:
            J["msg"] = f"خطأ: {e}"
        J["run"] = False

    threading.Thread(target=work, daemon=True).start()
    return "بدأ التدريب"


def api_status():
    m = load_model()
    return {"kb": kb_stats(), "tools": TOOLS_ERR, "frontier": frontier_status(),
            "model": {"trained": bool(m), "params": sum(v.size for v in m.P.values()) if m else 0},
            "jobs": {"crawl": {"run": JOBS["crawl"]["run"], "log": JOBS["crawl"]["log"]},
                     "train": {k: v for k, v in JOBS["train"].items()}}}


def api_post(path, b):
    if path == "/api/chat":
        m = str(b.get("message", "")).strip()
        if not m:
            return {"reply": ""}
        if m.split(" ")[0] in ("/train", "/crawl", "/import", "/display"):
            return {"reply": "استعمل تبويبي المعرفة والتدريب في الواجهة لهذا الأمر."}
        return {"reply": respond(m)}
    if path == "/api/teach":
        q, a = str(b.get("q", "")).strip(), str(b.get("a", "")).strip()
        if not q or not a:
            return {"error": "السؤال والجواب مطلوبان"}
        teach(q, a)
        return {"ok": True}
    if path == "/api/crawl":
        return {"msg": job_crawl(str(b.get("seed", "")).strip(), max(1, min(int(b.get("pages") or 30), 500)))}
    if path == "/api/resume":
        return {"msg": job_crawl(str(b.get("topic", "")).strip(), max(1, min(int(b.get("pages") or 50), 500)), resume=True)}
    if path == "/api/crawl_stop":
        JOBS["crawl"]["stop"].set()
        return {"ok": True}
    if path == "/api/train":
        return {"msg": job_train(max(10, min(int(b.get("steps") or 1500), 50000)))}
    if path == "/api/addtext":
        title = str(b.get("title", "")).strip()
        return {"added": kb_add("manual:" + (title or "text"), title, str(b.get("text", "")))}
    if path == "/api/import":
        return {"added": kb_import(os.path.join(DATA, "import"))}
    return {"error": "not found"}


PAGE = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>الذكاء المستقل</title>
<style>
:root{--bg:#fff;--fg:#1b1d22;--mut:#6b7280;--card:#f1f3f6;--acc:#2563eb;--me:#dbeafe;--bd:#d9dde3}
@media(prefers-color-scheme:dark){:root{--bg:#12141a;--fg:#e8eaee;--mut:#9aa3b2;--card:#1c202a;--acc:#7aa7ff;--me:#1f3a63;--bd:#2c3240}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.6 system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif;display:flex;flex-direction:column;height:100dvh}
header{padding:10px 14px;border-bottom:1px solid var(--bd);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
header b{flex:1}
nav{display:flex;gap:6px}
button{background:var(--card);color:var(--fg);border:1px solid var(--bd);border-radius:8px;padding:7px 13px;font:inherit;cursor:pointer}
button.on{background:var(--acc);color:#fff;border-color:var(--acc)}
button:disabled{opacity:.5}
input,textarea{background:var(--bg);color:var(--fg);border:1px solid var(--bd);border-radius:8px;padding:8px 10px;font:inherit;width:100%;margin:4px 0}
input[type=number]{width:110px}
main{flex:1;overflow:auto;padding:12px 14px}
section{display:none}section.on{display:block}
#chat.on{display:flex;flex-direction:column;height:100%}
#log{flex:1;overflow:auto;display:flex;flex-direction:column;gap:8px;padding-bottom:8px}
.m{max-width:90%;padding:8px 12px;border-radius:14px;white-space:pre-wrap;word-break:break-word;background:var(--card)}
.m.me{align-self:flex-start;background:var(--me)}
.m a{color:var(--acc)}
#f{display:flex;gap:6px}#f input{margin:0}
.card{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:12px;margin-bottom:12px}
.card h3{margin:0 0 6px}.mut{color:var(--mut);font-size:14px}
pre{white-space:pre-wrap;direction:ltr;text-align:left;font-size:13px;max-height:200px;overflow:auto;margin:6px 0 0}
progress{width:100%}
</style></head><body>
<header><b>🧠 الذكاء المستقل</b>
<nav><button class="on" data-t="chat">محادثة</button><button data-t="kn">المعرفة</button><button data-t="tr">التدريب</button></nav></header>
<main>
<section id="chat" class="on"><div id="log"></div>
<form id="f"><input id="q" dir="auto" placeholder="اكتب سؤالك أو /help" autocomplete="off"><button>إرسال</button></form></section>
<section id="kn">
<div class="card"><h3>المعرفة المخزّنة</h3><p id="kbs">…</p><p class="mut" id="tools"></p></div>
<div class="card"><h3>زحف وتعلّم</h3><input id="seed" dir="auto" placeholder="موضوع أو رابط">
<input id="pg" type="number" value="30" min="1" max="500"> <button id="cgo">ابدأ</button> <button id="cst">أوقف</button> <button id="cres">استأنف الطابور</button><p class="mut" id="cfr"></p><pre id="clog"></pre></div>
<div class="card"><h3>أضف نصاً أو ملفات</h3><input id="ttl" dir="auto" placeholder="العنوان"><textarea id="txt" dir="auto" rows="4" placeholder="الصق نصاً…"></textarea>
<button id="tgo">أضف النص</button> <button id="imp">استورد مجلد data/import</button><p id="amsg" class="mut"></p></div>
<div class="card"><h3>علّمه</h3><input id="tq" dir="auto" placeholder="سؤال"><input id="ta" dir="auto" placeholder="جواب"><button id="tth">علّمه</button> <span id="tmm" class="mut"></span></div>
</section>
<section id="tr"><div class="card"><h3>نموذجه اللغوي</h3><p id="ms">…</p>
<input id="stp" type="number" value="1500" min="10"> <button id="trgo">درّب</button><progress id="tp" max="100" value="0"></progress><p id="tmsg" class="mut"></p></div></section>
</main>
<script>
const T="__TOKEN__",$=s=>document.querySelector(s);
const api=async(p,b)=>{try{const r=await fetch(p,{method:b?"POST":"GET",headers:{"X-Token":T,"Content-Type":"application/json"},body:b?JSON.stringify(b):undefined});return await r.json()}catch(e){return{error:String(e)}}};
function lk(el,t){t.split(/(https?:\/\/[^\s<>"')\]]+)/).forEach((p,i)=>{if(i%2){const a=document.createElement("a");a.href=p;a.textContent=p;a.target="_blank";a.rel="noopener noreferrer";el.append(a)}else el.append(p)})}
function add(t,me){const d=document.createElement("div");d.className="m"+(me?" me":"");d.dir="auto";lk(d,t);$("#log").append(d);d.scrollIntoView({block:"end"});return d}
async function send(){const i=$("#q"),t=i.value.trim();if(!t)return;i.value="";add(t,1);const w=add("…");const r=await api("/api/chat",{message:t});w.remove();add(r.reply||r.error||"(لا رد)")}
$("#f").onsubmit=e=>{e.preventDefault();send()};
document.querySelectorAll("nav button").forEach(b=>b.onclick=()=>{document.querySelectorAll("nav button,section").forEach(e=>e.classList.remove("on"));b.classList.add("on");$("#"+b.dataset.t).classList.add("on")});
$("#cgo").onclick=async()=>{const r=await api("/api/crawl",{seed:$("#seed").value,pages:+$("#pg").value});$("#clog").textContent=r.msg||r.error;st()};
$("#cst").onclick=async()=>{await api("/api/crawl_stop",{});st()};
$("#cres").onclick=async()=>{const r=await api("/api/resume",{topic:$("#seed").value,pages:+$("#pg").value});$("#clog").textContent=r.msg||r.error;st()};
$("#tgo").onclick=async()=>{const r=await api("/api/addtext",{title:$("#ttl").value,text:$("#txt").value});$("#amsg").textContent=r.error||("أُضيفت "+r.added+" جملة جديدة");st()};
$("#imp").onclick=async()=>{const r=await api("/api/import",{});$("#amsg").textContent=r.error||("أُضيفت "+r.added+" جملة جديدة");st()};
$("#tth").onclick=async()=>{const r=await api("/api/teach",{q:$("#tq").value,a:$("#ta").value});$("#tmm").textContent=r.error||"تعلّمت";if(r.ok){$("#tq").value="";$("#ta").value=""}};
$("#trgo").onclick=async()=>{const r=await api("/api/train",{steps:+$("#stp").value});$("#tmsg").textContent=r.msg||r.error;st()};
async function st(){const s=await api("/api/status");if(!s.kb)return;const k=s.kb;
$("#kbs").textContent=k.error?("غير متاحة: "+k.error):k.sentences.toLocaleString()+" جملة من "+k.pages.toLocaleString()+" صفحة ("+k.mb+" م.ب من "+k.limit_mb+")";
$("#tools").textContent=s.tools?("⚠️ الزحف والبحث معطّلان: "+s.tools):"";
const c=s.jobs.crawl;$("#cfr").textContent="الطابور: "+JSON.stringify(s.frontier||{});$("#clog").textContent=c.log.join("\n");$("#cgo").disabled=c.run;$("#cst").disabled=!c.run;
const t=s.jobs.train;$("#ms").textContent=s.model.trained?("مدرَّب ("+s.model.params.toLocaleString()+" معامل)"):"غير مدرَّب بعد";
$("#tp").value=t.steps?100*t.step/t.steps:0;$("#trgo").disabled=t.run;$("#tmsg").textContent=t.run?("خطوة "+t.step+"/"+t.steps+" — الخسارة "+t.loss.toFixed(3)):t.msg}
setInterval(st,2000);st();add("أهلاً! اسألني، أو علّمني، أو أضف معرفة من تبويب المعرفة.");
</script></body></html>"""


def make_server(port=8765, host="127.0.0.1", token=None, allowed_hosts=()):
    token = token or secrets.token_urlsafe(16)
    extra = [h.strip().lower() for h in allowed_hosts if h.strip()]
    hits = {}  # عنوان العميل -> أوقات آخر الطلبات (حد معدل بسيط)

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _guard(self):  # يمنع المواقع الأخرى من مخاطبة الخادم (CSRF / DNS rebinding)
            hosts = [f"127.0.0.1:{port}", f"localhost:{port}"]
            for h in extra:
                hosts += [h, f"{h}:{port}"]
            o = self.headers.get("Origin")
            origins = tuple(sch + h for h in hosts for sch in ("http://", "https://"))
            return self.headers.get("Host", "").lower() in hosts and (not o or o.lower() in origins)

        def _tok(self, t):
            return hmac.compare_digest(str(t).encode(), token.encode())

        def _cookie(self, name):
            for part in self.headers.get("Cookie", "").split(";"):
                if "=" in part and part.split("=", 1)[0].strip() == name:
                    return part.split("=", 1)[1].strip()
            return ""

        def _limited(self):  # 240 طلباً في الدقيقة لكل عنوان
            now, ip = time.time(), self.client_address[0]
            q = [t for t in hits.get(ip, []) if now - t < 60]
            q.append(now)
            hits[ip] = q
            return len(q) > 240

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if not self._guard():
                return self._send(403, {"error": "forbidden"})
            if u.path == "/":
                qt = urllib.parse.parse_qs(u.query).get("t", [""])[0]
                if not (self._tok(qt) or self._tok(self._cookie("solo_t"))):
                    return self._send(403, {"error": "forbidden"})
                hdr = {}
                if self._tok(qt):  # بعد أول دخول بالرمز، يُحفظ في كوكي محمي فلا يبقى الرمز في الرابط
                    secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
                    hdr["Set-Cookie"] = f"solo_t={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000{secure}"
                return self._send(200, PAGE.replace("__TOKEN__", token).encode(), "text/html; charset=utf-8", hdr)
            if not self._tok(self.headers.get("X-Token", "")):
                return self._send(403, {"error": "forbidden"})
            if self._limited():
                return self._send(429, {"error": "too many requests"})
            if u.path == "/api/status":
                return self._send(200, api_status())
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._guard() or not self._tok(self.headers.get("X-Token", "")):
                return self._send(403, {"error": "forbidden"})
            if self._limited():
                return self._send(429, {"error": "too many requests"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self._send(413, {"error": "too large"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                body = {}
            try:
                out = api_post(self.path, body if isinstance(body, dict) else {})
            except Exception as e:
                out = {"error": str(e)}
            self._send(200, out)

    httpd = http.server.ThreadingHTTPServer((host, port), H)
    httpd.daemon_threads = True
    return httpd, token


def serve(port=8765, host="127.0.0.1", allowed_hosts=()):
    token = os.environ.get("SOLO_TOKEN") or None
    local = host in ("127.0.0.1", "localhost")
    if not local and (not token or len(token) < 24):
        print("للتشغيل خارج الجهاز المحلي اضبط SOLO_TOKEN بقيمة عشوائية طويلة (24 حرفاً على الأقل). مثال:\n"
              "  export SOLO_TOKEN=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')")
        return
    httpd, p = None, port
    try:
        for p in range(port, port + (10 if (local and not token and not allowed_hosts) else 1)):  # في وضع الخادم المنفذ ثابت
            try:
                httpd, tok = make_server(p, host, token, allowed_hosts)
                break
            except OSError:
                continue
    except Exception as e:
        print(f"هذه البيئة لا تدعم تشغيل خادم: {e}")
        return
    if httpd is None:
        print("لا يوجد منفذ متاح.")
        return
    shown = allowed_hosts[0] if allowed_hosts else ("127.0.0.1" if host in ("0.0.0.0", "127.0.0.1", "localhost") else host)
    print(f"الواجهة تعمل على {host}:{p}. الدخول لأول مرة:\n  {'https' if allowed_hosts else 'http'}://{shown}"
          f"{'' if allowed_hosts else ':' + str(p)}/?t={tok}\n(Ctrl+C للإيقاف)")
    if local:
        try:
            webbrowser.open(f"http://127.0.0.1:{p}/?t={tok}")
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


# ======================= 4d) الجلسات: سجل أحداث لا يُعدَّل (على طريقة DeepSeek Harness) =======================
# كل حدث يقع داخل «دورة» (turn): turn/start ... turn/end. الدورة المفتوحة عند انقطاع الكهرباء تُغلق
# عند الاستئناف بحالة interrupted، فلا يُفقد شيء ولا يبقى سجل مكسور. التاريخ يُشتق من السجل نفسه.
class Session:
    def __init__(self, sid="default"):
        safe = re.sub(r"[^\w-]", "_", sid)[:60] or "default"
        self.sid, self.open_turn, self.n = safe, None, 0
        self.dir = os.path.join(DATA, "sessions")
        os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, safe + ".jsonl")
        self._recover()

    def _write(self, ev):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    def _events(self):
        if not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass  # سطر مكسور من انقطاع سابق: يُتجاهل ولا يوقف التشغيل
        return out

    def _recover(self):
        evs = self._events()
        if not evs:
            self._write({"type": "session/header", "version": 1, "id": self.sid, "ts": int(time.time())})
            return
        open_t = None
        for e in evs:
            if e.get("type") == "turn/start":
                open_t = e.get("turn")
                self.n = max(self.n, e.get("turn", 0))
            elif e.get("type") == "turn/end" and e.get("turn") == open_t:
                open_t = None
        if open_t is not None:  # دورة لم تُغلق: نغلقها كمقاطعة
            self._write({"type": "turn/end", "turn": open_t, "kind": "interrupted", "ts": int(time.time())})

    def event(self, type_, **kw):
        if self.open_turn is None:
            raise RuntimeError(f"invariant: event {type_} outside a turn")
        self._write({"type": type_, "turn": self.open_turn, "ts": int(time.time()), **kw})

    @contextmanager
    def turn(self, kind="user"):
        if self.open_turn is not None:
            raise RuntimeError("invariant: nested turn")
        self.n += 1
        self.open_turn = self.n
        self._write({"type": "turn/start", "turn": self.n, "kind": kind, "ts": int(time.time())})
        status = "completed"
        try:
            yield self
        except KeyboardInterrupt:
            status = "interrupted"
            raise
        except Exception:
            status = "failed"
            raise
        finally:
            self._write({"type": "turn/end", "turn": self.n, "kind": status, "ts": int(time.time())})
            self.open_turn = None

    def messages(self, limit=20):  # التاريخ مشتق من السجل: رسائل الدورات المكتملة فقط
        evs = self._events()
        ended = {e["turn"] for e in evs if e.get("type") == "turn/end" and e.get("kind") == "completed"}
        msgs = [{"role": "user" if e["type"] == "user/message" else "assistant", "content": e.get("text", ""),
                 "turn": e["turn"]} for e in evs
                if e.get("type") in ("user/message", "assistant/message") and e.get("turn") in ended]
        return msgs[-limit:]


_SESSIONS = {}
_CUR = {"sid": "default"}


def cur_session():
    sid = _CUR["sid"]
    if sid not in _SESSIONS:
        _SESSIONS[sid] = Session(sid)
    return _SESSIONS[sid]


def note(type_, **kw):  # أدوات الوكيل تسجّل ما تفعله داخل الدورة الحالية فقط
    s = cur_session()
    if s.open_turn is not None:
        s.event(type_, **kw)


# ======================= 5) عرض العربية في الشاشات التي لا تدعم الكتابة من اليمين لليسار =======================
# الأوضاع: 0 عادي | 1 عكس حروف كل كلمة | 2 ترتيب بصري | 3 ترتيب بصري + وصل الحروف
_AR = "\u0621-\u063A\u0641-\u064A\u064B-\u0652\u066E-\u06D3\uFB50-\uFDFF\uFE70-\uFEFF\u060C\u061B\u061F"
_ARW = re.compile(f"[{_AR}]+")
_MIR = str.maketrans("()[]{}<>«»", ")(][}{><»«")
_FORMS, _LIG = {}, {}
for _cp in range(0xFE70, 0xFEFD):  # جدول أشكال الحروف مبني من قاعدة بيانات Unicode نفسها
    _m = re.match(r"<(isolated|final|initial|medial)> ([0-9A-F]{4})(?: ([0-9A-F]{4}))?$",
                  unicodedata.decomposition(chr(_cp)))
    if _m and _m.group(2) != "0020":
        _f, _a, _b = _m.groups()
        if _b:
            _LIG.setdefault((chr(int(_a, 16)), chr(int(_b, 16))), {})[_f] = chr(_cp)
        else:
            _FORMS.setdefault(chr(int(_a, 16)), {})[_f] = chr(_cp)


def reshape(t):  # وصل الحروف: أول/وسط/آخر الكلمة + لام ألف
    t = re.sub("[\u064B-\u0652\u0640]", "", t)
    out, i, pc = [], 0, False
    while i < len(t):
        c = t[i]
        if c not in _FORMS:
            out.append(c)
            pc, i = False, i + 1
            continue
        lig = _LIG.get((c, t[i + 1] if i + 1 < len(t) else ""))
        if lig:
            out.append(lig.get("final" if pc else "isolated") or lig["isolated"])
            pc, i = False, i + 2
            continue
        dual = "initial" in _FORMS[c]
        nl = i + 1 < len(t) and t[i + 1] in _FORMS
        f = "medial" if pc and dual and nl else "final" if pc else "initial" if dual and nl else "isolated"
        out.append(_FORMS[c].get(f) or _FORMS[c]["isolated"])
        pc, i = dual, i + 1
    return "".join(out)


def visual(line, shape):  # يحوّل سطراً منطقياً إلى ترتيب العرض من اليسار لليمين
    if not re.search(f"[{_AR}]", line):
        return line, False
    first = re.search(f"[A-Za-z{_AR}]", line)
    rtl = bool(first and re.match(f"[{_AR}]", first.group()))  # اتجاه السطر = أول حرف قوي
    segs, pos = [], 0
    for m in _ARW.finditer(line):
        if m.start() > pos:
            segs.append([False, line[pos:m.start()]])
        segs.append([True, m.group()])
        pos = m.end()
    if pos < len(line):
        segs.append([False, line[pos:]])
    if rtl:  # في سطر عربي: الفواصل على طرفي الإنجليزي/الأرقام تتبع العربي، واللب يبقى من اليسار لليمين
        out, ALN = [], "A-Za-z0-9\u0660-\u0669"
        for r, t in segs:
            m = None if r else re.match(f"^([^{ALN}]*)(.*[{ALN}])([^{ALN}]*)$", t, re.S)
            if not m:
                out.append([r, t])
                continue
            lead, core, trail = m.groups()
            while trail and trail[0] in ")]}" and core.count({")": "(", "]": "[", "}": "{"}[trail[0]]) > core.count(trail[0]):
                core, trail = core + trail[0], trail[1:]
            out += [[True, lead]] * bool(lead) + [[False, core]] + [[True, trail]] * bool(trail)
        segs = out
    for i, sg in enumerate(segs):  # الفواصل والأقواس تتبع اتجاه السطر، أو تنضم لكلمتين عربيتين حولها
        if not sg[0] and not re.search("[A-Za-z0-9\u0660-\u0669]", sg[1]) and \
                (rtl or (0 < i < len(segs) - 1 and segs[i - 1][0] and segs[i + 1][0])):
            sg[0] = True
    runs = []
    for r, t in segs:
        if runs and runs[-1][0] and r:
            runs[-1][1] += t
        else:
            runs.append([r, t])
    for r in runs:
        if r[0]:
            r[1] = (reshape(r[1]) if shape else r[1])[::-1].translate(_MIR)
    if rtl:
        runs.reverse()
    return "".join(t for _, t in runs), rtl


def _fmt(line, mode, width):
    if mode == 1:
        return _ARW.sub(lambda m: m.group()[::-1], line)
    out = []
    for piece in (textwrap.wrap(line, width) or [""]):
        v, rtl = visual(piece, mode == 3)
        out.append(v.rjust(width) if rtl else v)
    return "\n".join(out)


def show(text):
    cfg = jload("display.json", {})
    mode, width = int(cfg.get("mode", 0)), int(cfg.get("width", 30))
    if mode == 0:
        return text
    return "\n".join(_fmt(l, mode, width) for l in str(text).split("\n"))


def say(*a, **k):
    print(show(" ".join(str(x) for x in a)), flush=True)


def display_cmd(arg):
    sample, parts = "السلام عليكم ورحمة الله", arg.split()
    cfg = jload("display.json", {})
    if parts and parts[0] in ("0", "1", "2", "3"):
        cfg = {"mode": int(parts[0]), "width": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else cfg.get("width", 30)}
        jsave("display.json", cfg)
        print(f"display mode = {cfg['mode']} (width {cfg['width']}). Sample:")
        print(show(sample))
        return ""
    print("Which numbered line below reads correctly in Arabic?")
    print("Then type:  /display N   (N = 0, 1, 2 or 3; optional width: /display 2 28)")
    for m in range(4):
        lines = (_fmt(sample, m, cfg.get("width", 30)) if m else sample).split("\n")
        print(f"{m}: " + lines[0])
        for extra in lines[1:]:
            print("   " + extra)
    return ""


def main():
    if sys.argv[1:] == ["--selfcheck"]:
        w = gradcheck()
        say(f"أكبر خطأ نسبي بين الانتشار العكسي والمشتقات العددية: {w:.2e}", "✅" if w < 1e-4 else "❌")
        return
    if sys.argv[1:2] == ["--ui"]:
        args, port, host, allowed = sys.argv[2:], 8765, os.environ.get("SOLO_HOST", "127.0.0.1"), \
            [h for h in os.environ.get("SOLO_ALLOWED_HOSTS", "").split(",") if h.strip()]
        i = 0
        while i < len(args):
            if args[i].isdigit():
                port = int(args[i])
            elif args[i] == "--host" and i + 1 < len(args):
                host, i = args[i + 1], i + 1
            elif args[i] == "--allowed-host" and i + 1 < len(args):
                allowed.append(args[i + 1])
                i += 1
            i += 1
        serve(port, host, tuple(allowed))
        return
    say("ذكاء مستقل (بلا API). اكتب /help للتعليمات، /display لإصلاح ظهور العربية، exit للخروج.")
    if TOOLS_ERR:
        say(f"⚠️ الويب والصندوق معطّلان ({TOOLS_ERR}). التدريب والتعلّم والحساب تعمل.")
    while True:
        try:
            m = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if m in ("exit", "خروج"):
            break
        if m:
            try:
                say("\n" + respond(m))
            except Exception as e:
                say(f"\nخطأ: {e}")


if __name__ == "__main__":
    main()
