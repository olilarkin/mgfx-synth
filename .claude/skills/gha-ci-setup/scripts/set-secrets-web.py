#!/usr/bin/env python3
"""Local web UI for setting this repo's GitHub Actions secrets safely.

Serves a single-page form on 127.0.0.1 and opens your browser. Secret values are
entered in the browser, sent to this local process, and piped to `gh secret set`
over **stdin** — they never appear in argv (so not in `ps`/shell history), never
touch the clipboard, and never pass through an assistant transcript. Files (the
.p12 / .p8) are base64-encoded here, in-process.

    python3 set-secrets-web.py [--repo OWNER/NAME] [--port N]

Requires: `gh` on PATH and authenticated (`gh auth login`). Stdlib only — no pip
installs. Cross-platform (macOS/Linux/Windows); the "Open Keychain" button is
macOS-only and hidden elsewhere.

Safety: the server binds to loopback only, requires a random per-session token
plus a JSON content-type and a custom header on every mutating request (so a
malicious web page can't drive it cross-origin), and validates the Host header
against DNS-rebinding. Close the tab and click Quit (or Ctrl-C) when done.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IS_MAC = sys.platform == "darwin"
GH_PAT_URL = "https://github.com/settings/personal-access-tokens/new"
ASC_KEYS_URL = "https://appstoreconnect.apple.com/access/integrations/api"
# The private dependency the MPLUG_CI_TOKEN must be able to read. The "Test
# access" button checks a typed token against this, exactly as CI does.
MPLUG_TEST_REMOTE = "https://github.com/olilarkin/mplug"

# name, kind (text|secret|file), default, help, link[label,url]|None, accept, asc,
# steps (how-to shown behind the "?" icon)
SECRETS = [
    {"name": "MPLUG_CI_TOKEN", "kind": "secret", "default": "",
     "help": "Fine-grained PAT (Contents: read) for cloning the private mplug repo",
     "link": ["New PAT ↗", GH_PAT_URL], "accept": "", "asc": False, "test": True,
     "steps": [
        "Click <b>New PAT ↗</b> to open GitHub's fine-grained token page.",
        "<b>Resource owner</b>: the account/org that owns the private <code>mplug</code> repo.",
        "<b>Repository access</b> → Only select repositories → <code>mplug</code>.",
        "<b>Permissions</b> → Repository permissions → <b>Contents</b> → <b>Read-only</b>.",
        "Click <b>Generate token</b>, copy it, paste it here, and click <b>Set</b>.",
        "If your <code>mplug</code> is public you don't need a real token, but the secret must still exist — set any placeholder value.",
     ]},
    {"name": "DEVELOPER_ID_APPLICATION", "kind": "text", "default": "",
     "help": "Certificate common name, e.g. 'Developer ID Application: NAME (TEAMID)'",
     "link": None, "accept": "", "asc": False, "keychain": True,
     "pattern": r"Developer ID Application: .+ \([A-Z0-9]{10}\)",
     "pattern_help": "must look exactly like Developer ID Application: NAME "
                     "(TEAMID) — copy the name only, without quotes",
     "steps": [
        "This is the <i>common name</i> of your Developer ID Application certificate (not a file).",
        "Click <b>Open Keychain</b> → login keychain → <b>My Certificates</b>.",
        "Find <code>Developer ID Application: NAME (TEAMID)</code> and copy that exact string.",
        "Or run <code>security find-identity -v -p codesigning</code> in a terminal to list it.",
        "Type/paste the full name here and click <b>Set</b>.",
     ]},
    {"name": "BUILD_CERTIFICATE_BASE64", "kind": "file", "default": "",
     "help": "Exported Developer ID cert (.p12) — base64-encoded for you",
     "link": None, "accept": ".p12", "asc": False, "keychain": True,
     "steps": [
        "Click <b>Open Keychain</b> → login → <b>My Certificates</b>.",
        "Expand the <b>Developer ID Application</b> cert's triangle to confirm it has a <b>private key</b> under it.",
        "Right-click it → <b>Export</b> → save as <code>cert.p12</code> (Personal Information Exchange).",
        "Set an <b>export password</b> when prompted — remember it, that's <code>P12_PASSWORD</code>.",
        "Here, click <b>Choose file</b>, pick that <code>.p12</code>, and click <b>Set</b> (it's base64-encoded locally for you).",
     ]},
    {"name": "P12_PASSWORD", "kind": "secret", "default": "",
     "help": "The export password you set when saving the .p12",
     "link": None, "accept": "", "asc": False,
     "steps": [
        "This is the export password you typed when saving <code>cert.p12</code> above.",
        "Type it here and click <b>Set</b>. CI uses it to import the cert.",
     ]},
    {"name": "KEYCHAIN_PASSWORD", "kind": "text", "default": "ci-temp-keychain-pw",
     "help": "Arbitrary — CI uses it for a throwaway keychain",
     "link": None, "accept": "", "asc": False,
     "steps": [
        "Any string — CI only uses it to unlock a temporary keychain it creates and throws away.",
        "Keep the pre-filled value (or type your own) and click <b>Set</b>.",
     ]},
    {"name": "NOTARY_KEY_BASE64", "kind": "file", "default": "",
     "help": "App Store Connect API key (.p8) — base64-encoded for you. Use a "
             "dedicated Developer-role key, not your admin key.",
     "link": ["ASC keys ↗", ASC_KEYS_URL], "accept": ".p8", "asc": False,
     "ntest": True,
     "steps": [
        "Click <b>ASC keys ↗</b> → App Store Connect → Users and Access → <b>Integrations</b> → App Store Connect API.",
        "Generate a <b>new</b> key with the <b>Developer</b> role — dedicated to CI, <i>not</i> your personal/admin key.",
        "<b>Download <code>AuthKey_XXXX.p8</code></b> — it's a one-time download, so save it before leaving the page.",
        "Here, click <b>Choose file</b>, pick the <code>.p8</code>, and click <b>Set</b>.",
        "Why a separate key: a leaked CI secret should only be able to notarize, not manage your whole account.",
     ]},
    {"name": "NOTARY_KEY_ID", "kind": "text", "default": "",
     "help": "App Store Connect API Key ID (from the new key)",
     "link": ["ASC keys ↗", ASC_KEYS_URL], "accept": "", "asc": False,
     "ntest": True,
     "pattern": r"[A-Z0-9]{10}",
     "pattern_help": "the Key ID is a 10-character code like AB12CD34EF",
     "steps": [
        "On the <b>ASC keys ↗</b> page, the <b>Key ID</b> is the ~10-character code shown next to your key.",
        "Copy it, paste it here, and click <b>Set</b>.",
     ]},
    {"name": "NOTARY_ISSUER_ID", "kind": "text", "default": "",
     "help": "App Store Connect Issuer ID (account-wide; asc can auto-fill)",
     "link": ["ASC keys ↗", ASC_KEYS_URL], "accept": "", "asc": True,
     "ntest": True,
     "pattern": r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
     "pattern_help": "the Issuer ID is a UUID like 57246542-96fe-1a63-e053-0824d011072a",
     "steps": [
        "The <b>Issuer ID</b> is the UUID at the top of the <b>ASC keys ↗</b> page — it's account-wide (same for every key).",
        "If you have the <code>asc</code> CLI, just click <b>Auto-fill from asc</b>.",
        "Otherwise copy the UUID from the page, paste it here, and click <b>Set</b>.",
     ]},
]

TOKEN = secrets.token_urlsafe(24)
REPO = ""
# Values successfully stored during THIS session (GitHub secrets are write-only,
# so this is the only way the notarization test can see them afterwards).
LAST = {}


def check_file_payload(name, b64):
    """Sanity-check an uploaded file before storing it. Returns error or None."""
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:  # noqa: BLE001
        return "file did not base64-encode cleanly — pick the file again"
    if not raw:
        return "file is empty"
    if name == "NOTARY_KEY_BASE64" and b"BEGIN PRIVATE KEY" not in raw:
        return ("that file doesn't look like an App Store Connect .p8 key "
                "(no PEM private key inside)")
    if name == "BUILD_CERTIFICATE_BASE64" and raw[0] != 0x30:
        return "that file doesn't look like a .p12 (PKCS#12) export"
    return None


def run(cmd, inp=None, timeout=60, env=None, cwd=None):
    try:
        p = subprocess.run(cmd, input=inp, capture_output=True, timeout=timeout, env=env, cwd=cwd)
        return p.returncode, p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace")
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not found"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def gh_available():
    return run(["gh", "auth", "status"], timeout=15)[0] != 127


def asc_available():
    return run(["asc", "--version"], timeout=15)[0] != 127


def detect_repo():
    rc, out, _ = run(["gh", "repo", "view", "--json", "nameWithOwner",
                      "-q", ".nameWithOwner"], timeout=15)
    return out.strip() if rc == 0 else ""


def list_secret_names(repo):
    args = ["gh", "secret", "list"]
    if repo:
        args += ["--repo", repo]
    rc, out, _ = run(args, timeout=20)
    if rc != 0:
        return []
    return [ln.split("\t")[0].strip() for ln in out.splitlines() if ln.strip()]


PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GitHub Actions secrets</title>
<style>
:root{
  color-scheme:light dark;
  --bg:#f6f7f9; --fg:#1c1e21; --muted:#6b7078;
  --card:#ffffff; --border:#dfe3e8;
  --field-bg:#ffffff; --field-fg:#1c1e21; --field-border:#c3c9d1;
  --btn-bg:#ffffff; --btn-fg:#1c1e21; --btn-border:#c3c9d1; --btn-hover:#8a929c;
  --primary:#2563eb; --primary-hover:#1d4fd7; --primary-fg:#ffffff;
  --log-bg:#0e1013; --log-fg:#c9d1d9;
  --set-bg:#e7f6ec; --set-fg:#137333; --set-border:#9fd3ac;
  --miss-bg:#fbf3d5; --miss-fg:#8a6d00; --miss-border:#e6d089;
}
@media (prefers-color-scheme:dark){:root{
  --bg:#16181c; --fg:#e7e9ea; --muted:#9aa0a6;
  --card:#22252a; --border:#33373d;
  --field-bg:#1a1d21; --field-fg:#e7e9ea; --field-border:#3a3f47;
  --btn-bg:#2a2e34; --btn-fg:#e7e9ea; --btn-border:#434954; --btn-hover:#6b727d;
  --primary:#3b82f6; --primary-hover:#2f74e6; --primary-fg:#ffffff;
  --log-bg:#0b0d10; --log-fg:#c9d1d9;
  --set-bg:#12271b; --set-fg:#5bd98a; --set-border:#245239;
  --miss-bg:#2a2408; --miss-fg:#e3c04a; --miss-border:#5a4b12;
}}
*{box-sizing:border-box}
body{font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
 margin:0;background:var(--bg);color:var(--fg);padding-bottom:172px}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.wrap{max-width:980px;margin:0 auto;padding:20px 18px 40px}
h1{font-size:18px;margin:0 0 4px}
.sub{color:var(--muted);margin:0 0 16px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:16px}
.bar input{min-width:280px}
input{padding:7px 9px;border:1px solid var(--field-border);border-radius:7px;
 background:var(--field-bg);color:var(--field-fg);font:inherit}
input[type=file]{padding:5px}
button{padding:7px 12px;border:1px solid var(--btn-border);border-radius:7px;
 background:var(--btn-bg);color:var(--btn-fg);cursor:pointer;font:inherit}
button:hover{border-color:var(--btn-hover)}
button.primary{background:var(--primary);border-color:var(--primary);color:var(--primary-fg)}
button.primary:hover{background:var(--primary-hover);border-color:var(--primary-hover)}
a.btn{text-decoration:none;display:inline-block}
.card{background:var(--card);border:1px solid var(--border);border-radius:11px;
 padding:13px 15px;margin-bottom:10px}
.row1{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.name{font-weight:650;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.badge{font-size:11px;padding:2px 8px;border-radius:999px;border:1px solid}
.set{color:var(--set-fg);border-color:var(--set-border);background:var(--set-bg)}
.miss{color:var(--miss-fg);border-color:var(--miss-border);background:var(--miss-bg)}
.help{color:var(--muted);margin:7px 0 9px}
.hint{color:var(--muted);font-size:12px;align-self:center}
.q{width:22px;height:22px;padding:0;border-radius:50%;font-weight:700;line-height:1;
 color:var(--muted);flex:0 0 auto}
.q:hover{border-color:var(--btn-hover)}
.details{display:none;margin-top:10px;padding:10px 12px 10px 14px;border:1px solid var(--border);
 border-radius:8px;background:var(--bg)}
.details ol{margin:0;padding-left:18px}
.details li{margin:4px 0}
.details code{background:var(--field-bg);padding:1px 5px;border-radius:4px;
 font-family:ui-monospace,Menlo,monospace}
.controls{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.controls input{flex:1;min-width:220px}
.layout{display:flex;gap:16px;align-items:flex-start}
.tabs{flex:0 0 250px;display:flex;flex-direction:column;gap:6px}
.tab{display:flex;justify-content:space-between;align-items:center;gap:8px;
 padding:9px 11px;border:1px solid var(--border);border-radius:9px;background:var(--card);
 color:var(--fg);cursor:pointer;text-align:left;font-family:ui-monospace,Menlo,monospace;
 font-size:11.5px;width:100%}
.tab:hover{border-color:var(--btn-hover)}
.tab.active{border-color:var(--primary);box-shadow:inset 3px 0 0 var(--primary)}
.tab .dot{flex:0 0 auto;font-size:12px}
.tab .dot.on{color:var(--set-fg)}
.tab .dot.off{color:var(--miss-fg)}
.panel{flex:1;min-width:0;background:var(--card);border:1px solid var(--border);
 border-radius:11px;padding:16px 18px}
.panel .name{font-size:15px}
.steps{margin:14px 0 0;padding:12px 14px;border:1px solid var(--border);border-radius:8px;
 background:var(--bg)}
.steps ol{margin:0;padding-left:18px}
.steps li{margin:5px 0}
.steps code{background:var(--field-bg);padding:1px 5px;border-radius:4px;
 font-family:ui-monospace,Menlo,monospace}
.log{position:fixed;left:0;right:0;bottom:0;height:150px;background:var(--log-bg);
 color:var(--log-fg);padding:10px 16px;font-family:ui-monospace,Menlo,monospace;
 font-size:12.5px;overflow:auto;white-space:pre-wrap;border-top:1px solid var(--border);
 box-shadow:0 -4px 16px rgba(0,0,0,.28);z-index:10}
.spacer{flex:1}
</style></head><body><div class="wrap">
<h1>GitHub Actions secrets</h1>
<p class="sub">Values are sent to a local process on your machine and piped to <code>gh</code>. Nothing leaves this computer.</p>
<div class="bar">
  <label>Repo:&nbsp;<input id="repo" value="__REPO__"></label>
  <button onclick="refresh()">Refresh status</button>
  <a class="btn" id="secpage" target="_blank" rel="noreferrer"><button>Secrets page ↗</button></a>
  <a class="btn" id="varpage" target="_blank" rel="noreferrer"><button>Variables page ↗</button></a>
  <span class="spacer"></span>
  <button onclick="quit()">Quit</button>
</div>
<div class="layout">
  <div class="tabs" id="tabs"></div>
  <div class="panel" id="panel"></div>
</div>
</div>
<div class="log" id="log"></div>
<script>
const TOKEN="__TOKEN__", SECRETS=__SECRETS__, ASC=__ASC__, ISMAC=__ISMAC__;
const $=s=>document.querySelector(s);
function log(m){const l=$("#log");l.textContent+=m+"\n";l.scrollTop=l.scrollHeight;}
function repo(){return $("#repo").value.trim();}
function updatePages(){const r=repo();
  $("#secpage").href=`https://github.com/${r}/settings/secrets/actions`;
  $("#varpage").href=`https://github.com/${r}/settings/variables/actions`;}
$("#repo").addEventListener("input",updatePages);

async function api(path,body){
  const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-CDP-Token":TOKEN},body:JSON.stringify(body||{})});
  return r.json();
}
function badge(present){return present?'<span class="badge set">✓ set</span>':'<span class="badge miss">— not set</span>';}
function toggleDetails(name){const d=document.getElementById("det-"+name);
  d.style.display=(d.style.display==="block")?"none":"block";}

let PRESENT=[], CURRENT=SECRETS[0].name;
const secByName=n=>SECRETS.find(s=>s.name===n);

function renderTabs(){
  const box=$("#tabs");box.innerHTML="";
  for(const s of SECRETS){
    const on=PRESENT.includes(s.name);
    const t=document.createElement("button");
    t.className="tab"+(s.name===CURRENT?" active":"");
    t.onclick=()=>selectSecret(s.name);
    t.innerHTML=`<span>${s.name}</span><span class="dot ${on?'on':'off'}">${on?'✓':'—'}</span>`;
    box.appendChild(t);
  }
}

function selectSecret(name){CURRENT=name;renderTabs();renderPanel();}

function renderPanel(){
  const s=secByName(CURRENT), isSet=PRESENT.includes(s.name);
  let input;
  if(s.kind==="file"){
    input=`<input type="file" id="in-${s.name}" accept="${s.accept}">`;
    if(isSet) input+=`<span class="hint">•••• stored — choose a file to replace</span>`;
  }else{
    // GitHub secrets are write-only, so a stored value can't be shown back;
    // display an obfuscated placeholder to signal "already set" instead.
    const ph=isSet?"•••••••••••• (stored — type to replace)":"value";
    const val=isSet?"":(s.default||"");
    input=`<input type="${s.kind==='secret'?'password':'text'}" id="in-${s.name}" value="${val}" placeholder="${ph}">`;
  }
  let links="";
  if(s.link) links+=`<a class="btn" href="${s.link[1]}" target="_blank" rel="noreferrer"><button>${s.link[0]}</button></a>`;
  if(s.keychain && ISMAC) links+=`<button onclick="openKeychain()">Open Keychain</button>`;
  if(s.asc && ASC) links+=`<button onclick="ascIssuer()">Auto-fill from asc</button>`;
  if(s.test) links+=`<button onclick="testMplug()">Test access</button>`;
  if(s.ntest && ISMAC) links+=`<button onclick="testNotary()">Test notarization creds</button>`;
  const steps=(s.steps&&s.steps.length)?`<div class="steps"><b>How to get this</b><ol>${s.steps.map(x=>"<li>"+x+"</li>").join("")}</ol></div>`:"";
  $("#panel").innerHTML=`<div class="row1"><span class="name">${s.name}</span>${badge(isSet)}</div>
    <div class="help">${s.help}</div>
    <div class="controls">${input}
      <button class="primary" onclick="setSecret('${s.name}','${s.kind}')">Set</button>
      ${links}</div>
    ${steps}`;
}

function fileToB64(file){return new Promise((res,rej)=>{
  const r=new FileReader();
  r.onload=()=>res(r.result.split(",")[1]||"");
  r.onerror=()=>rej(r.error);
  r.readAsDataURL(file);});}

async function setSecret(name,kind){
  if(!repo().includes("/")){log("✗ set a valid OWNER/NAME repo first");return;}
  let value;
  if(kind==="file"){
    const f=$("#in-"+name).files[0];
    if(!f){log("✗ "+name+": choose a file first");return;}
    value=await fileToB64(f);
  }else{
    value=$("#in-"+name).value;
    if(value===""){log("✗ "+name+": empty value");return;}
  }
  log("… setting "+name);
  const res=await api("/api/set",{name,kind,value,repo:repo()});
  if(res.ok){log("✓ "+name+": set ("+res.bytes+" bytes)");refresh();}
  else log("✗ "+name+": "+(res.error||"failed"));
}
async function testMplug(){
  const v=$("#in-MPLUG_CI_TOKEN").value;
  if(!v){log("✗ paste the token into the field first");return;}
  log("… testing token against olilarkin/mplug (local, not stored)");
  const res=await api("/api/test-mplug",{value:v});
  const fp=res.fp?(" [fingerprint "+res.fp+"]"):"";
  if(res.ok) log("✓ this token CAN read olilarkin/mplug — click Set to store it."+fp);
  else log("✗ this token CANNOT read mplug — "+(res.error||"failed")+fp);
}
async function testNotary(){
  log("… testing NOTARY_* against Apple's notary service (uses the values set this session)");
  const res=await api("/api/test-notary",{});
  if(res.ok) log("✓ notarization credentials authenticate — CI will be able to notarize.");
  else log("✗ notarization test: "+(res.error||"failed"));
}
async function ascIssuer(){
  const res=await api("/api/asc-issuer",{});
  if(res.ok){$("#in-NOTARY_ISSUER_ID").value=res.issuer;
    log("asc: filled Issuer ID ("+res.issuer+"). Now click Set. Use a dedicated .p8 + Key ID for CI.");}
  else log("✗ asc: "+(res.error||"unavailable"));
}
async function openKeychain(){await api("/api/open-keychain",{});log("Opened Keychain Access.");}
async function refresh(){
  const res=await api("/api/status",{repo:repo()});
  PRESENT=res.present||[];
  renderTabs();renderPanel();
  log("Status: "+PRESENT.length+" of "+SECRETS.length+" set.");
}
async function quit(){log("Shutting down…");try{await api("/api/quit",{});}catch(e){}
  document.body.innerHTML="<div class='wrap'><h1>Done</h1><p class='sub'>You can close this tab.</p></div>";}

updatePages();refresh();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            self._send(403, "forbidden", "text/plain"); return
        if self.path.split("?")[0] != "/":
            self._send(404, "not found", "text/plain"); return
        html = (PAGE.replace("__TOKEN__", TOKEN)
                    .replace("__REPO__", REPO)
                    .replace("__SECRETS__", json.dumps(SECRETS))
                    .replace("__ASC__", "true" if asc_available() else "false")
                    .replace("__ISMAC__", "true" if IS_MAC else "false"))
        self._send(200, html, "text/html; charset=utf-8")

    def do_POST(self):
        # CSRF/rebind defenses: loopback Host, JSON content-type, secret token.
        if not self._host_ok():
            self._send(403, json.dumps({"ok": False, "error": "bad host"})); return
        if self.headers.get("X-CDP-Token") != TOKEN:
            self._send(403, json.dumps({"ok": False, "error": "bad token"})); return
        if not (self.headers.get("Content-Type", "").startswith("application/json")):
            self._send(415, json.dumps({"ok": False, "error": "json only"})); return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:  # noqa: BLE001
            self._send(400, json.dumps({"ok": False, "error": "bad json"})); return
        path = self.path.split("?")[0]
        if path == "/api/status":
            self._send(200, json.dumps({"ok": True,
                       "present": list_secret_names((body.get("repo") or REPO).strip())}))
        elif path == "/api/set":
            self._send(200, json.dumps(self._set(body)))
        elif path == "/api/test-mplug":
            self._send(200, json.dumps(self._test_mplug(body)))
        elif path == "/api/test-notary":
            self._send(200, json.dumps(self._test_notary()))
        elif path == "/api/asc-issuer":
            rc, out, err = run(["asc", "auth", "issuer-id"], timeout=15)
            if rc == 0 and out.strip():
                self._send(200, json.dumps({"ok": True, "issuer": out.strip()}))
            else:
                self._send(200, json.dumps({"ok": False, "error": err.strip() or "no issuer"}))
        elif path == "/api/open-keychain":
            if IS_MAC:
                run(["open", "-a", "Keychain Access"], timeout=10)
            self._send(200, json.dumps({"ok": True}))
        elif path == "/api/quit":
            self._send(200, json.dumps({"ok": True}))
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._send(404, json.dumps({"ok": False, "error": "not found"}))

    def _test_mplug(self, body):
        # Check a typed token against the private MPlug repo exactly as CI does:
        # inject the same insteadOf rewrite via env (keeps the token out of argv)
        # and ls-remote. Distinguishes "no access" (repo not found) from a bad
        # token (auth failed). The token stays in this local process.
        val = body.get("value", "")
        if not val:
            return {"ok": False, "error": "paste the token into the field first"}
        # Faithful to CI: ignore the machine's global/system git config (so the
        # user's keychain credential helper / logged-in identity can NOT satisfy
        # the request), disable credential helpers, and run outside any repo so
        # only the injected token authenticates. Without this the test passes via
        # the user's ambient GitHub login even when the token itself has no access.
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_SYSTEM"] = os.devnull
        env["GIT_CONFIG_COUNT"] = "2"
        env["GIT_CONFIG_KEY_0"] = f"url.https://x-access-token:{val}@github.com/.insteadOf"
        env["GIT_CONFIG_VALUE_0"] = "https://github.com/"
        env["GIT_CONFIG_KEY_1"] = "credential.helper"
        env["GIT_CONFIG_VALUE_1"] = ""
        rc, out, err = run(["git", "ls-remote", MPLUG_TEST_REMOTE, "HEAD"],
                           timeout=25, env=env, cwd=tempfile.gettempdir())
        fp = hashlib.sha256(val.encode()).hexdigest()[:12]
        if rc == 0:
            return {"ok": True, "fp": fp}
        msg = (err or out).strip()
        # Don't echo the token back even if git includes the URL in its error.
        msg = msg.replace(val, "***")
        return {"ok": False, "error": msg[:400] or "git failed", "fp": fp}

    def _set(self, body):
        name = body.get("name", "")
        kind = body.get("kind", "")
        value = body.get("value", "")
        repo = (body.get("repo") or REPO).strip()
        spec = next((s for s in SECRETS if s["name"] == name), None)
        if spec is None:
            return {"ok": False, "error": "unknown secret"}
        # For file secrets the browser already sent base64 of the file bytes,
        # which is exactly the value we store (after a shape sanity-check).
        if kind == "file":
            err = check_file_payload(name, value)
            if err:
                return {"ok": False, "error": err + " — NOT stored"}
        else:
            # Pasted identifiers routinely arrive with a stray newline or with
            # the surrounding quotes copied from example docs ("Developer ID
            # Application: ..."). gh stores them verbatim and CI then fails
            # late and cryptically (codesign "no identity found" / notarytool
            # 401). Trim whitespace always; peel one pair of matching quotes
            # off non-password fields (passwords may legitimately contain them).
            value = value.strip()
            if (kind == "text" and len(value) >= 2
                    and value[0] == value[-1] and value[0] in "\"'"):
                value = value[1:-1].strip()
            pat = spec.get("pattern")
            if pat and not re.fullmatch(pat, value):
                return {"ok": False, "error":
                        spec.get("pattern_help", "unexpected format") + " — NOT stored"}
        payload = value.encode("utf-8")
        if not payload:
            return {"ok": False, "error": "empty value"}
        # Verify-before-store: for the MPlug token, faithfully check the exact
        # value can read the private repo before writing it, so a broken token
        # can never be stored (closes the gap between "tested" and "stored").
        if spec.get("test"):
            t = self._test_mplug({"value": value})
            if not t.get("ok"):
                return {"ok": False,
                        "error": "NOT stored — this token cannot read mplug: "
                                 + t.get("error", "")}
        args = ["gh", "secret", "set", name]
        if repo:
            args += ["--repo", repo]
        rc, _, err = run(args, inp=payload, timeout=60)
        if rc == 0:
            LAST[name] = value
            return {"ok": True, "bytes": len(payload)}
        return {"ok": False, "error": err.strip() or "gh failed"}

    def _test_notary(self):
        # Verify the three notarization secrets actually authenticate against
        # Apple's notary service — the exact call CI makes — so a bad Key ID /
        # Issuer ID / key file fails here, in seconds, instead of 15 minutes
        # into a release run. GitHub secrets are write-only, so this can only
        # test values stored during this session (see LAST).
        need = ("NOTARY_KEY_BASE64", "NOTARY_KEY_ID", "NOTARY_ISSUER_ID")
        missing = [n for n in need if not LAST.get(n)]
        if missing:
            return {"ok": False, "error":
                    "set these in this session first (stored values can't be "
                    "read back): " + ", ".join(missing)}
        if not IS_MAC:
            return {"ok": False, "error": "the notarytool test requires macOS (xcrun)"}
        f = tempfile.NamedTemporaryFile(suffix=".p8", delete=False)
        try:
            f.write(base64.b64decode(LAST["NOTARY_KEY_BASE64"]))
            f.close()
            rc, out, err = run(["xcrun", "notarytool", "history",
                                "--key", f.name,
                                "--key-id", LAST["NOTARY_KEY_ID"],
                                "--issuer", LAST["NOTARY_ISSUER_ID"]],
                               timeout=60)
        finally:
            os.unlink(f.name)
        if rc == 0:
            return {"ok": True}
        msg = (err or out).strip()
        if "401" in msg or "Unauthenticated" in msg:
            msg += (" — check Key ID and Issuer ID belong to this key, and that "
                    "it is a TEAM key (Users and Access → Integrations), not an "
                    "individual key; individual keys always get 401.")
        return {"ok": False, "error": msg[:500] or "notarytool failed"}


def main():
    global REPO
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="", help="OWNER/NAME (else auto-detected)")
    ap.add_argument("--port", type=int, default=0, help="localhost port (0 = auto)")
    args = ap.parse_args()

    if not gh_available():
        sys.exit("gh CLI not found on PATH. Install it and run `gh auth login`.")

    REPO = args.repo or detect_repo()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print(f"Serving secret UI at {url}")
    print(f"Repo: {REPO or '(set it in the page)'}")
    print("Leave this running; click Quit in the page (or Ctrl-C) when done.")
    threading.Thread(target=lambda: webbrowser.open(url), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print("Server stopped.")


if __name__ == "__main__":
    main()
