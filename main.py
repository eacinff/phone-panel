#!/usr/bin/env python3
"""
AuraLink Boot Panel (Render)
--------------------------------
One button that boots the cloud Android phone (GitHub Codespace) and
redirects to the live noVNC screen.

The phone itself lives in a GitHub Codespace (repo eacinff/win10-cloud,
codespace "literate-space-spork-r4xjj47px5gp2x5xj"). This panel:
  1. calls the GitHub API to start that codespace
  2. follows its state (Queued -> Provisioning -> Available)
  3. reads live boot steps published by the codespace (aura-phone/status.json)
  4. waits for the cloudflared tunnel link (aura-phone/link.json) to answer
  5. redirects the browser to .../vnc.html?autoconnect=true&password=...&...

Only the Python standard library is used.
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ----------------------------------------------------------------- config
GH_TOKEN = os.environ.get("GH_TOKEN", "")
GH_USER = os.environ.get("GH_USER", "eacinff")
CODESPACE = os.environ.get("GH_CODESPACE", "literate-space-spork-r4xjj47px5gp2x5xj")
CODESPACE_REPO = os.environ.get("GH_REPO", "win10-cloud")     # repo that owns the codespace
LINKS_REPO = os.environ.get("LINKS_REPO", "aura-phone")       # repo with link.json / status.json
VNC_PW = os.environ.get("VNC_PW", "H@")
PORT = int(os.environ.get("PORT", "10000"))

GH = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"

# ----------------------------------------------------------------- state
LOCK = threading.Lock()
STATE = {
    "phase": "idle",          # idle | starting | booting | waiting | ready | error | stopped
    "step": "Ready — tap CONNECT",
    "steps": [],              # log lines (newest last)
    "url": "",                # redirect url when ready
    "pct": 0,
    "codespace_state": "",
    "updated": time.time(),
    "error": "",
}
WORKER = {"alive": False}


def set_state(**kw):
    with LOCK:
        STATE.update(kw)
        STATE["updated"] = time.time()


def add_step(text, phase=None, pct=None):
    with LOCK:
        STATE["steps"].append({"t": time.strftime("%H:%M:%S"), "text": text})
        STATE["steps"] = STATE["steps"][-40:]
        STATE["step"] = text
        if phase:
            STATE["phase"] = phase
        if pct is not None:
            STATE["pct"] = pct
        STATE["updated"] = time.time()


def http_json(url, method="GET", token=None, body=None, timeout=25):
    req = urllib.request.Request(url, method=method)
    req.add_header("User-Agent", "aura-phone-panel")
    req.add_header("Accept", "application/vnd.github+json")
    if token:
        req.add_header("Authorization", "token " + token)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
        try:
            return r.status, json.loads(raw)
        except Exception:
            return r.status, raw


def get_text(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "aura-phone-panel"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)


def json_of_repo(repo, name, branch="main"):
    st, txt = get_text("%s/%s/%s/%s/%s?t=%d" % (RAW, GH_USER, repo, branch, name, int(time.time())))
    if st != 200:
        return None
    try:
        return json.loads(txt)
    except Exception:
        return None


def codespace_state():
    try:
        st, j = http_json("%s/user/codespaces/%s" % (GH, CODESPACE), token=GH_TOKEN)
        if st == 200 and isinstance(j, dict):
            return j.get("state", ""), j
    except Exception as e:
        return "error: %s" % e, {}
    return "", {}


def start_codespace():
    try:
        st, j = http_json("%s/user/codespaces/%s/start" % (GH, CODESPACE), method="POST", token=GH_TOKEN)
        return st in (200, 201, 202), st, j
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        return False, e.code, body
    except Exception as e:
        return False, 0, str(e)


def stop_codespace():
    try:
        st, j = http_json("%s/user/codespaces/%s/stop" % (GH, CODESPACE), method="POST", token=GH_TOKEN)
        return st in (200, 202, 204), st, j
    except Exception as e:
        return False, 0, str(e)


# ----------------------------------------------------------------- worker
def worker():
    try:
        add_step("GitHub Codespace-এর অবস্থা দেখা হচ্ছে…", phase="starting", pct=3)
        st_name, _ = codespace_state()
        with LOCK:
            STATE["codespace_state"] = st_name

        if st_name == "Available":
            add_step("Codespace আগেই চালু আছে — ফোনের জন্য অপেক্ষা করছি…", phase="waiting", pct=35)
        else:
            ok, code, res = start_codespace()
            if not ok:
                add_step("Codespace চালু করা যায়নি (HTTP %s): %s" % (code, str(res)[:160]), phase="error", pct=0)
                set_state(error="start failed: %s" % code)
                return
            add_step("Codespace চালু করার অনুরোধ গেছে ✔ (state: %s)" % st_name, phase="booting", pct=10)

            # follow state
            for i in range(90):
                time.sleep(4)
                st_name, _ = codespace_state()
                with LOCK:
                    STATE["codespace_state"] = st_name
                if st_name == "Available":
                    add_step("Codespace প্রস্তুত ✔ — Android ফোন বুট হচ্ছে…", phase="booting", pct=30)
                    break
                if st_name == "Queued" and i % 3 == 0:
                    add_step("GitHub queue-তে আছে, অপেক্ষা করছি… (%ds)" % (i * 4), phase="booting", pct=15)
                elif st_name in ("Provisioning", "ProvisioningMachine", "Created", "Restoring") and i % 3 == 0:
                    add_step("Codespace তৈরি হচ্ছে… (%ds) — ডিস্ক, KVM, docker" % (i * 4), phase="booting", pct=22)
                if i > 78:
                    add_step("Codespace চালু হতে দেরি হচ্ছে…", phase="booting", pct=28)

        # wait for the phone: read status.json (live steps) + link.json (tunnel)
        started = time.time()
        last_step = ""
        last_url = ""
        pct = 30
        for i in range(210):                       # up to ~14 min
            # ---- live step from the codespace ----
            stj = json_of_repo(LINKS_REPO, "status.json")
            if isinstance(stj, dict):
                sb = stj.get("step") or ""
                if sb and sb != last_step:
                    last_step = sb
                    pct = min(92, pct + 4)
                    add_step("ফোন: " + sb, phase="waiting", pct=pct)

            # ---- tunnel url ----
            lj = json_of_repo(LINKS_REPO, "link.json")
            if isinstance(lj, dict) and lj.get("url"):
                base = lj["url"].rstrip("/")
                if base != last_url:
                    last_url = base
                    add_step("টানেল লিংক পাওয়া গেছে — যাচাই করছি…", phase="waiting", pct=min(95, pct + 5))
                code, _ = get_text(base + "/vnc.html", timeout=15)
                if code == 200:
                    url = ("%s/vnc.html?autoconnect=true&password=%s&reconnect=true&resize=scale"
                           % (base, urllib.parse.quote(VNC_PW, safe="")))
                    add_step("ফোন প্রস্তুত ✔ লিংকে নিয়ে যাচ্ছি…", phase="ready", pct=100)
                    set_state(url=url, error="")
                    return

            if i % 6 == 0:
                add_step("ফোন বুট হচ্ছে… (%ds) Android VM + noVNC" % int(time.time() - started),
                         phase="waiting", pct=min(90, pct + 1))

            time.sleep(4)

        add_step("সময় শেষ — ফোন এখনো প্রস্তুত হয়নি। আবার CONNECT চাপুন।", phase="error", pct=0)
        set_state(error="timeout")
    except Exception as e:  # noqa
        add_step("ভুল হয়েছে: %s" % e, phase="error", pct=0)
        set_state(error=str(e))
    finally:
        WORKER["alive"] = False


def start_worker():
    with LOCK:
        if WORKER["alive"]:
            return False
        WORKER["alive"] = True
    set_state(phase="starting", steps=[], step="শুরু হচ্ছে…", url="", error="", pct=1)
    threading.Thread(target=worker, daemon=True).start()
    return True


# ----------------------------------------------------------------- page
PAGE = r"""<!doctype html>
<html lang="bn"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AuraLink — Cloud Phone Boot Panel</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px;
 background:radial-gradient(1100px 600px at 50% -10%,#1b2c5a 0%,#070b18 55%,#04060d 100%);
 font:15px/1.55 ui-sans-serif,system-ui,"Segoe UI",Roboto,Arial,sans-serif;color:#e6ecff}
.card{width:100%;max-width:600px;background:#0d1428;border:1px solid #22305c;border-radius:18px;
 padding:26px 24px;box-shadow:0 24px 60px rgba(0,0,0,.55)}
.logo{font-size:12px;letter-spacing:.22em;color:#6f8bd6;text-transform:uppercase}
h1{margin:6px 0 4px;font-size:25px;letter-spacing:-.4px}h1 span{color:#8ab4ff}
.sub{margin:0 0 18px;color:#9fb0d6;font-size:13.5px}
button{width:100%;padding:18px;border:0;border-radius:14px;font-size:19px;font-weight:800;cursor:pointer;
 background:linear-gradient(180deg,#ffd479,#f0a92b);color:#1a1200;letter-spacing:.2px;
 box-shadow:0 12px 26px rgba(240,169,43,.28)}
button:disabled{opacity:.55;cursor:default}
.bar{height:10px;border-radius:99px;background:#111a33;border:1px solid #26355f;margin:18px 0 10px;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,#57d98a,#8ab4ff);transition:width .5s}
.step{font-size:13.5px;color:#cfd9f5;min-height:22px}
pre{margin:12px 0 0;padding:12px;border-radius:12px;background:#0a1122;border:1px solid #1e2b52;
 font:12px/1.55 ui-monospace,Consolas,monospace;color:#9fb0d6;max-height:210px;overflow:auto;white-space:pre-wrap}
.row{display:flex;gap:10px;margin-top:14px}
.row a{flex:1;text-align:center;color:#8ab4ff;text-decoration:none;font-size:13px;border:1px solid #26355f;
 padding:11px 12px;border-radius:12px;background:#0f1730}
.badge{display:inline-block;font-size:11.5px;color:#8fa2c9;border:1px solid #26355f;border-radius:99px;
 padding:3px 10px;margin-left:8px;vertical-align:middle}
</style></head><body>
<div class="card">
  <div class="logo">AuraLink • Render Boot Panel</div>
  <h1>Cloud <span>Android</span> Phone</h1>
  <p class="sub">CONNECT চাপলেই GitHub Codespace চালু হবে → Android VM + Free Fire boot হবে → সরাসরি ফোনে নিয়ে যাবে। <span class="badge" id="cs">codespace: ?</span></p>

  <button id="btn">▶ CONNECT</button>

  <div class="bar"><i id="bar"></i></div>
  <div class="step" id="step">Ready — tap CONNECT</div>
  <pre id="log">waiting…</pre>

  <div class="row">
    <a id="go" href="#" style="display:none">ফোন খুলুন (direct)</a>
    <a id="stop" href="#">Stop (সেভ করুন)</a>
  </div>
</div>
<script>
const $=id=>document.getElementById(id);
let busy=false;
async function poll(){
  try{
    const r=await fetch('api/status?t='+Date.now());
    const j=await r.json();
    $('step').textContent=j.step||'';
    $('bar').style.width=(j.pct||0)+'%';
    $('cs').textContent='codespace: '+(j.codespace_state||'?');
    $('log').textContent=(j.steps||[]).map(s=>s.t+'  '+s.text).join('\n')||'waiting…';
    $('log').scrollTop=$('log').scrollHeight;
    if(j.phase==='ready'&&j.url){
      $('go').style.display='block'; $('go').href=j.url;
      $('btn').disabled=true; $('btn').textContent='✔ ফোন প্রস্তুত';
      if(!busy){ busy=true; setTimeout(()=>{ window.location.href=j.url; }, 900); }
    }else if(j.phase==='error'){
      $('btn').disabled=false; $('btn').textContent='↻ আবার চেষ্টা করুন';
    }else if(j.phase!=='idle'){
      $('btn').disabled=true; $('btn').textContent='চলছে… ('+(j.pct||0)+'%)';
    }
  }catch(e){}
}
$('btn').onclick=async()=>{
  busy=false;
  $('btn').disabled=true; $('btn').textContent='শুরু হচ্ছে…';
  await fetch('api/connect',{method:'POST'});
  poll();
};
$('stop').onclick=async(e)=>{
  e.preventDefault();
  await fetch('api/stop',{method:'POST'});
  alert('Codespace stop করা হয়েছে (ফ্রি ঘণ্টা সেভ হবে)।');
};
poll(); setInterval(poll,1500);
</script></body></html>
"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p in ("/", "/index.html"):
            return self._send(200, PAGE)
        if p == "/api/status":
            with LOCK:
                j = {
                    "phase": STATE["phase"], "step": STATE["step"], "pct": STATE["pct"],
                    "steps": STATE["steps"], "url": STATE["url"], "error": STATE["error"],
                    "codespace_state": STATE["codespace_state"],
                }
            return self._send(200, json.dumps(j), "application/json")
        if p == "/api/health":
            return self._send(200, json.dumps({"ok": True}), "application/json")
        if p == "/go":
            with LOCK:
                u = STATE["url"]
            if u:
                self.send_response(302)
                self.send_header("Location", u)
                self.end_headers()
                return
            return self._send(200, "<h3>not ready — press CONNECT</h3>")
        return self._send(404, "not found")

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        if p == "/api/connect":
            started = start_worker()
            return self._send(200, json.dumps({"started": started}), "application/json")
        if p == "/api/stop":
            ok, code, res = stop_codespace()
            if ok:
                set_state(phase="stopped", step="Codespace stop করা হয়েছে।", url="", pct=0)
            return self._send(200, json.dumps({"ok": ok, "code": code}), "application/json")
        return self._send(404, "not found")


if __name__ == "__main__":
    print("AuraLink boot panel on :%d  (codespace=%s)" % (PORT, CODESPACE), flush=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    srv.serve_forever()
