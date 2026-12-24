#!/usr/bin/env python3
"""Local web control panel for setting up Xcode Cloud on this plugin repo.

Unlike the GitHub Actions helper (which safely pipes secret *values* to `gh`),
Xcode Cloud's one secret (MPLUG_CI_TOKEN) is set in Apple's web UI and the `asc`
API key already lives in your keychain — so there's nothing secret to handle
here. This panel instead gives you:

  * a preflight of prerequisites + repo scaffolding,
  * handoff links for the parts Apple only exposes in the UI
    (enable Xcode Cloud / create the product, connect the repo),
  * one-click generation of the local Xcode project to onboard the workflow from,
  * and `asc`-driven triggering / monitoring of build runs.

    python3 xcode-cloud-web.py [--repo-dir DIR] [--port N]

Requires: `asc` on PATH and authenticated (`asc auth login`). Stdlib only.
macOS-oriented (Xcode Cloud is Apple-only), but the server runs anywhere.

Safety: binds to loopback only, requires a random per-session token plus a JSON
content-type and a custom header on every request (so a web page can't drive it
cross-origin), and validates the Host header against DNS-rebinding. One shell job
runs at a time. Close the tab and click Quit (or Ctrl-C) when done.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IS_MAC = sys.platform == "darwin"
ASC_APPS_URL = "https://appstoreconnect.apple.com/apps"
XCODE_CLOUD_HELP_URL = "https://developer.apple.com/documentation/xcode/configuring-your-first-xcode-cloud-workflow"

TOKEN = secrets.token_urlsafe(24)
REPO_DIR = os.getcwd()

# Presets the template exposes for Apple platforms → the scheme Xcode Cloud archives.
PRESETS = [
    {"preset": "ios", "label": "iOS", "scheme": "TurnstoneAUv3App"},
    {"preset": "visionos", "label": "visionOS", "scheme": "TurnstoneAUv3App"},
    {"preset": "xcode", "label": "macOS (incl. AUv3)", "scheme": "TurnstoneAUv3App"},
]

# One background job at a time (project generation / build trigger / watch).
_JOB_LOCK = threading.Lock()
_JOB = {"running": False, "lines": [], "exit": None, "label": ""}


def run(cmd, timeout=60, cwd=None):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd)
        return p.returncode, p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace")
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not found"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def asc_installed():
    return run(["asc", "--version"], timeout=15)[0] != 127


def asc_authed():
    return run(["asc", "auth", "status"], timeout=20)[0] == 0


def _json_data(cmd, timeout=40):
    """Run an asc command with JSON output; return the parsed `data` list (or [])."""
    rc, out, _ = run(cmd, timeout=timeout)
    if rc != 0:
        return []
    try:
        obj = json.loads(out)
    except Exception:  # noqa: BLE001
        return []
    data = obj.get("data") if isinstance(obj, dict) else None
    return data if isinstance(data, list) else []


def list_products():
    out = []
    for d in _json_data(["asc", "xcode-cloud", "products", "list", "--output", "json"]):
        attrs = d.get("attributes") or {}
        out.append({"id": d.get("id", ""), "name": attrs.get("name", "") or d.get("id", "")})
    return out


def list_workflows(app):
    out = []
    if not app:
        return out
    for d in _json_data(["asc", "xcode-cloud", "workflows", "list", "--app", app, "--output", "json"]):
        attrs = d.get("attributes") or {}
        patterns = (((attrs.get("branchStartCondition") or {}).get("source") or {}).get("patterns")) or []
        branch = ", ".join(p.get("pattern", "") for p in patterns if isinstance(p, dict)) or "—"
        out.append({
            "id": d.get("id", ""),
            "name": attrs.get("name", "") or d.get("id", ""),
            "enabled": bool(attrs.get("isEnabled", True)),
            "container": attrs.get("containerFilePath", ""),
            "branch": branch,
        })
    return out


def list_build_runs(workflow_id, limit=5):
    out = []
    if not workflow_id:
        return out
    data = _json_data(["asc", "xcode-cloud", "build-runs", "list",
                       "--workflow-id", workflow_id, "--sort", "-number",
                       "--limit", str(limit), "--output", "json"])
    for d in data[:limit]:
        attrs = d.get("attributes") or {}
        out.append({
            "id": d.get("id", ""),
            "number": attrs.get("number", "?"),
            "progress": attrs.get("executionProgress", "") or "",
            "status": attrs.get("completionStatus", "") or "",
        })
    return out


def scaffolding(repo_dir):
    def path(*p):
        return os.path.join(repo_dir, *p)

    hook = path("ci_scripts", "ci_post_clone.sh")
    hook_present = os.path.isfile(hook)
    hook_exec = hook_present and os.access(hook, os.X_OK)

    scheme_flag = False
    try:
        with open(path("CMakePresets.json"), encoding="utf-8") as f:
            scheme_flag = "CMAKE_XCODE_GENERATE_SCHEME" in f.read()
    except OSError:
        pass

    bundle_ok = None
    try:
        with open(path("CMakeLists.txt"), encoding="utf-8") as f:
            bundle_ok = "com.olilarkin.turnstone" not in f.read()
    except OSError:
        bundle_ok = None  # unknown (not this repo)

    projects = [p["preset"] for p in PRESETS
                if os.path.isdir(path("build", p["preset"], "Turnstone.xcodeproj"))]

    return {
        "hook_present": hook_present, "hook_exec": hook_exec,
        "scheme_flag": scheme_flag, "bundle_ok": bundle_ok,
        "projects": projects,
    }


def _job_append(line):
    with _JOB_LOCK:
        _JOB["lines"].append(line)


def _run_job(label, cmd, cwd):
    """Stream a subprocess's output into the shared job buffer."""
    with _JOB_LOCK:
        _JOB.update(running=True, lines=[f"$ {' '.join(cmd)}"], exit=None, label=label)
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, bufsize=1, text=True)
        for line in proc.stdout:  # type: ignore[union-attr]
            _job_append(line.rstrip("\n"))
        proc.wait()
        code = proc.returncode
    except FileNotFoundError:
        _job_append(f"error: {cmd[0]} not found on PATH")
        code = 127
    except Exception as e:  # noqa: BLE001
        _job_append(f"error: {e}")
        code = 1
    _job_append(f"— {label} finished (exit {code}) —")
    with _JOB_LOCK:
        _JOB.update(running=False, exit=code)


def start_job(label, cmd, cwd):
    with _JOB_LOCK:
        if _JOB["running"]:
            return {"ok": False, "error": "a job is already running"}
    threading.Thread(target=_run_job, args=(label, cmd, cwd), daemon=True).start()
    return {"ok": True}


PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Xcode Cloud setup</title>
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
 margin:0;background:var(--bg);color:var(--fg)}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.wrap{max-width:980px;margin:0 auto;padding:20px 18px 40px}
h1{font-size:18px;margin:0 0 4px}
h2{font-size:14px;margin:0 0 10px;font-weight:650}
.sub{color:var(--muted);margin:0 0 16px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:16px}
.bar input{min-width:340px}
input,select{padding:7px 9px;border:1px solid var(--field-border);border-radius:7px;
 background:var(--field-bg);color:var(--field-fg);font:inherit}
button{padding:7px 12px;border:1px solid var(--btn-border);border-radius:7px;
 background:var(--btn-bg);color:var(--btn-fg);cursor:pointer;font:inherit}
button:hover{border-color:var(--btn-hover)}
button:disabled{opacity:.5;cursor:default}
button.primary{background:var(--primary);border-color:var(--primary);color:var(--primary-fg)}
button.primary:hover{background:var(--primary-hover);border-color:var(--primary-hover)}
a.btn{text-decoration:none;display:inline-block}
.card{background:var(--card);border:1px solid var(--border);border-radius:11px;
 padding:14px 16px;margin-bottom:12px}
.checks{list-style:none;margin:0;padding:0}
.checks li{display:flex;align-items:baseline;gap:9px;margin:6px 0}
.badge{font-size:11px;padding:2px 8px;border-radius:999px;border:1px solid;flex:0 0 auto}
.set{color:var(--set-fg);border-color:var(--set-border);background:var(--set-bg)}
.miss{color:var(--miss-fg);border-color:var(--miss-border);background:var(--miss-bg)}
.hint{color:var(--muted);font-size:12.5px}
.controls{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:6px 0}
.controls label{color:var(--muted)}
ol.steps{margin:2px 0 8px;padding-left:20px}
ol.steps li{margin:4px 0}
table.env{border-collapse:collapse;width:100%;margin-top:6px;font-size:13px}
table.env th,table.env td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--border);vertical-align:top}
table.env code{background:var(--field-bg);padding:1px 5px;border-radius:4px}
.runs{font-size:13px;margin-top:8px}
.runs .r{display:flex;gap:10px;padding:3px 0;border-bottom:1px solid var(--border)}
.log{margin-top:16px;background:var(--log-bg);color:var(--log-fg);border-radius:9px;
 padding:11px 13px;font-family:ui-monospace,Menlo,monospace;font-size:12.5px;height:200px;
 overflow:auto;white-space:pre-wrap}
.spacer{flex:1}
.spin{display:inline-block;width:12px;height:12px;border:2px solid var(--muted);
 border-top-color:transparent;border-radius:50%;animation:spin .8s linear infinite;vertical-align:-1px}
@keyframes spin{to{transform:rotate(360deg)}}
</style></head><body><div class="wrap">
<h1>Xcode Cloud setup</h1>
<p class="sub">A local control panel on your machine. It reads status via <code>asc</code>, opens Apple's UI for the manual steps, generates the Xcode project, and triggers builds. Nothing leaves this computer except the <code>asc</code> API calls you invoke.</p>
<div class="bar">
  <label>Repo:&nbsp;<input id="repo" value="__REPO__"></label>
  <button onclick="refresh()">Refresh</button>
  <a class="btn" href="__ASC_APPS_URL__" target="_blank" rel="noreferrer"><button>App Store Connect ↗</button></a>
  <span class="spacer"></span>
  <button onclick="quit()">Quit</button>
</div>

<div class="card">
  <h2>1 · Prerequisites &amp; scaffolding</h2>
  <ul class="checks" id="checks"></ul>
</div>

<div class="card">
  <h2>2 · Enable Xcode Cloud (manual, once)</h2>
  <ol class="steps">
    <li>Generate the project below, then <code>open</code> it in Xcode.</li>
    <li>In Xcode: <b>Product → Xcode Cloud → Create Workflow</b> (do one <b>Archive</b> first if it's greyed out).</li>
    <li>Enable Xcode Cloud for the app (creates the product) and grant access to your Git repo.</li>
    <li>Pick the <code>TurnstoneAUv3App</code> scheme; add an <b>Archive</b> action + a <b>TestFlight (Internal)</b> post-action.</li>
    <li>Under the workflow's <b>Environment</b>, add the variables below.</li>
  </ol>
  <table class="env">
    <tr><th>Variable</th><th>Secret?</th><th>Value</th></tr>
    <tr><td><code>MPLUG_CI_TOKEN</code></td><td>Yes</td><td>PAT with read access to the private <code>mplug</code> repo (same value as the GitHub Actions secret).</td></tr>
    <tr><td><code>MPLUG_CMAKE_PRESET</code></td><td>No</td><td><code id="envpreset">ios</code> — matches the platform you're shipping.</td></tr>
    <tr><td><code>DEVELOPMENT_TEAM</code></td><td>No</td><td>Your 10-char Apple Team ID (optional).</td></tr>
  </table>
  <div class="controls" style="margin-top:8px">
    <a class="btn" href="__XCC_HELP_URL__" target="_blank" rel="noreferrer"><button>Apple's workflow guide ↗</button></a>
  </div>
</div>

<div class="card">
  <h2>3 · Generate the local Xcode project</h2>
  <p class="hint">Runs <code>make &lt;preset&gt;</code> to produce <code>build/&lt;preset&gt;/Turnstone.xcodeproj</code> with the shared scheme, so you can onboard the workflow from it. The first run fetches mplug and can take a few minutes.</p>
  <div class="controls">
    <label>Platform:
      <select id="preset" onchange="syncPreset()">__PRESET_OPTIONS__</select>
    </label>
    <button class="primary" id="genbtn" onclick="genProject()">Generate project</button>
    <button id="openbtn" onclick="openProject()" disabled>Open in Xcode</button>
    <span class="hint" id="genhint"></span>
  </div>
</div>

<div class="card">
  <h2>4 · Trigger &amp; monitor a build</h2>
  <p class="hint">Available once the product + workflow exist. Triggering a build uses Xcode Cloud compute minutes.</p>
  <div class="controls">
    <label>App/product:
      <select id="product" onchange="loadWorkflows()"></select>
    </label>
    <label>Workflow:
      <select id="workflow" onchange="onWorkflow()"></select>
    </label>
    <label>Branch: <input id="branch" value="main" style="min-width:120px"></label>
    <button class="primary" id="runbtn" onclick="startBuild()">Start build</button>
    <button onclick="loadRuns()">Refresh runs</button>
  </div>
  <div class="runs" id="runs"></div>
</div>

<div class="log" id="log"></div>
</div>
<script>
const TOKEN="__TOKEN__", PRESETS=__PRESETS__;
const $=s=>document.querySelector(s);
let polling=null, PROJECTS=[], autoOpenPreset=null;
function log(m){const l=$("#log");l.textContent+=m+"\n";l.scrollTop=l.scrollHeight;}
function repo(){return $("#repo").value.trim();}
async function api(path,body){
  const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-CDP-Token":TOKEN},body:JSON.stringify(body||{})});
  return r.json();
}
function badge(ok){return ok?'<span class="badge set">✓</span>':'<span class="badge miss">—</span>';}
function syncPreset(){const p=$("#preset").value;$("#envpreset").textContent=p;updateOpenBtn();}
function updateOpenBtn(){$("#openbtn").disabled=!PROJECTS.includes($("#preset").value);}

function renderChecks(s){
  const c=s.scaffolding||{}, rows=[];
  rows.push([s.asc_installed, "<code>asc</code> installed"]);
  rows.push([s.asc_authed, "<code>asc</code> authenticated (App Manager role for Xcode Cloud)"]);
  rows.push([c.hook_present && c.hook_exec, "<code>ci_scripts/ci_post_clone.sh</code> present &amp; executable"]);
  rows.push([c.scheme_flag, "<code>CMAKE_XCODE_GENERATE_SCHEME</code> set in CMakePresets.json"]);
  if(c.bundle_ok===null) rows.push([false, "bundle id — <span class='hint'>can't read CMakeLists.txt (check the repo path)</span>"]);
  else rows.push([c.bundle_ok, c.bundle_ok?"bundle id changed from the template default":"bundle id still <code>com.olilarkin.turnstone</code> — change it in CMakeLists.txt"]);
  const nprod=(s.products||[]).length;
  rows.push([nprod>0, nprod>0?("Xcode Cloud product exists ("+nprod+")"):"Xcode Cloud product — enable it in Xcode first (step 2)"]);
  PROJECTS=(c.projects||[]);
  rows.push([PROJECTS.length>0, PROJECTS.length>0?("local project(s): "+PROJECTS.join(", ")):"no local project yet — generate one in step 3"]);
  $("#checks").innerHTML=rows.map(r=>`<li>${badge(r[0])}<span>${r[1]}</span></li>`).join("");
  updateOpenBtn();
}
function renderProducts(products){
  const sel=$("#product");sel.innerHTML="";
  if(!products.length){sel.innerHTML='<option value="">(none yet)</option>';$("#workflow").innerHTML='<option value="">—</option>';return;}
  for(const p of products){const o=document.createElement("option");o.value=p.name;o.textContent=p.name;sel.appendChild(o);}
  loadWorkflows();
}
async function refresh(){
  const s=await api("/api/status",{repo:repo()});
  renderChecks(s);renderProducts(s.products||[]);
  log("Status refreshed: "+((s.products||[]).length)+" product(s).");
}
async function loadWorkflows(){
  const app=$("#product").value;const sel=$("#workflow");
  if(!app){sel.innerHTML='<option value="">—</option>';return;}
  sel.innerHTML='<option value="">…</option>';
  const res=await api("/api/workflows",{app});
  sel.innerHTML="";
  const wfs=res.workflows||[];
  if(!wfs.length){sel.innerHTML='<option value="">(no workflows)</option>';return;}
  for(const w of wfs){const o=document.createElement("option");o.value=w.id;
    o.textContent=w.name+(w.enabled?"":" (disabled)")+"  ["+w.branch+"]";sel.appendChild(o);}
  onWorkflow();
}
function currentWorkflowName(){const o=$("#workflow").selectedOptions[0];return o?o.textContent:"";}
async function onWorkflow(){loadRuns();}
async function loadRuns(){
  const wid=$("#workflow").value;const box=$("#runs");
  if(!wid){box.innerHTML="";return;}
  box.innerHTML='<span class="hint">loading runs…</span>';
  const res=await api("/api/build-runs",{workflowId:wid});
  const runs=res.runs||[];
  if(!runs.length){box.innerHTML='<span class="hint">no build runs yet</span>';return;}
  box.innerHTML=runs.map(r=>`<div class="r"><b>#${r.number}</b><span>${r.progress||""}</span><span class="hint">${r.status||""}</span></div>`).join("");
}
function setBusy(b){$("#genbtn").disabled=b;$("#runbtn").disabled=b;
  $("#genhint").innerHTML=b?'<span class="spin"></span> running… (see log)':"";}
function pollJob(){
  if(polling) return;
  polling=setInterval(async()=>{
    const j=await api("/api/job-poll",{});
    const l=$("#log");l.textContent=(j.lines||[]).join("\n");l.scrollTop=l.scrollHeight;
    if(!j.running){clearInterval(polling);polling=null;setBusy(false);
      if(j.exit===0){await refresh();
        if(autoOpenPreset){const p=autoOpenPreset;autoOpenPreset=null;openProject(p);}}
      else{autoOpenPreset=null;}}
  },1000);
}
async function genProject(){
  const preset=$("#preset").value;
  autoOpenPreset=preset;   // open it in Xcode automatically once it's built
  setBusy(true);log("Generating "+preset+" project…");
  const res=await api("/api/job-start",{kind:"genproject",preset,repo:repo()});
  if(!res.ok){setBusy(false);autoOpenPreset=null;log("✗ "+(res.error||"failed"));return;}
  pollJob();
}
async function openProject(preset){
  preset=preset||$("#preset").value;
  const res=await api("/api/open-project",{preset,repo:repo()});
  if(res.ok) log("Opened "+res.path+" in Xcode.");
  else log("✗ open: "+(res.error||"failed"));
}
async function startBuild(){
  const app=$("#product").value, wid=$("#workflow").value, branch=$("#branch").value.trim();
  if(!app||!wid){log("✗ pick a product and workflow first");return;}
  if(!confirm("Trigger an Xcode Cloud build for "+app+" on '"+branch+"'?\nThis uses compute minutes."))return;
  setBusy(true);log("Triggering build…");
  const res=await api("/api/job-start",{kind:"trigger",app,workflowId:wid,branch});
  if(!res.ok){setBusy(false);log("✗ "+(res.error||"failed"));return;}
  pollJob();setTimeout(loadRuns,4000);
}
async function quit(){log("Shutting down…");try{await api("/api/quit",{});}catch(e){}
  document.body.innerHTML="<div class='wrap'><h1>Done</h1><p class='sub'>You can close this tab.</p></div>";}

syncPreset();refresh();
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
        opts = "".join(
            f'<option value="{p["preset"]}">{p["label"]}</option>' for p in PRESETS)
        html = (PAGE.replace("__TOKEN__", TOKEN)
                    .replace("__REPO__", REPO_DIR)
                    .replace("__ASC_APPS_URL__", ASC_APPS_URL)
                    .replace("__XCC_HELP_URL__", XCODE_CLOUD_HELP_URL)
                    .replace("__PRESET_OPTIONS__", opts)
                    .replace("__PRESETS__", json.dumps(PRESETS)))
        self._send(200, html, "text/html; charset=utf-8")

    def do_POST(self):
        # CSRF/rebind defenses: loopback Host, JSON content-type, secret token.
        if not self._host_ok():
            self._send(403, json.dumps({"ok": False, "error": "bad host"})); return
        if self.headers.get("X-CDP-Token") != TOKEN:
            self._send(403, json.dumps({"ok": False, "error": "bad token"})); return
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            self._send(415, json.dumps({"ok": False, "error": "json only"})); return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:  # noqa: BLE001
            self._send(400, json.dumps({"ok": False, "error": "bad json"})); return
        path = self.path.split("?")[0]
        try:
            self._route(path, body)
        except Exception as e:  # noqa: BLE001
            self._send(200, json.dumps({"ok": False, "error": str(e)}))

    def _route(self, path, body):
        if path == "/api/status":
            repo = (body.get("repo") or REPO_DIR).strip() or REPO_DIR
            self._send(200, json.dumps({
                "ok": True,
                "asc_installed": asc_installed(),
                "asc_authed": asc_authed(),
                "products": list_products(),
                "scaffolding": scaffolding(repo),
            }))
        elif path == "/api/workflows":
            self._send(200, json.dumps({"ok": True, "workflows": list_workflows((body.get("app") or "").strip())}))
        elif path == "/api/build-runs":
            self._send(200, json.dumps({"ok": True, "runs": list_build_runs((body.get("workflowId") or "").strip())}))
        elif path == "/api/open-project":
            self._send(200, json.dumps(self._open_project(body)))
        elif path == "/api/job-start":
            self._send(200, json.dumps(self._job_start(body)))
        elif path == "/api/job-poll":
            with _JOB_LOCK:
                self._send(200, json.dumps({"running": _JOB["running"],
                                            "lines": list(_JOB["lines"]), "exit": _JOB["exit"]}))
        elif path == "/api/quit":
            self._send(200, json.dumps({"ok": True}))
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._send(404, json.dumps({"ok": False, "error": "not found"}))

    def _open_project(self, body):
        preset = body.get("preset", "")
        if preset not in {p["preset"] for p in PRESETS}:
            return {"ok": False, "error": "unknown preset"}
        repo = (body.get("repo") or REPO_DIR).strip() or REPO_DIR
        proj = os.path.join(repo, "build", preset, "Turnstone.xcodeproj")
        if not os.path.isdir(proj):
            return {"ok": False, "error": f"no project at {proj} — generate it first"}
        if not IS_MAC:
            return {"ok": False, "error": "opening Xcode is macOS-only"}
        rc, _, err = run(["open", proj], timeout=15)
        if rc == 0:
            return {"ok": True, "path": proj}
        return {"ok": False, "error": err.strip() or "open failed"}

    def _job_start(self, body):
        kind = body.get("kind", "")
        if kind == "genproject":
            preset = body.get("preset", "")
            if preset not in {p["preset"] for p in PRESETS}:
                return {"ok": False, "error": "unknown preset"}
            repo = (body.get("repo") or REPO_DIR).strip() or REPO_DIR
            return start_job(f"generate {preset}", ["make", preset], cwd=repo)
        if kind == "trigger":
            app = (body.get("app") or "").strip()
            wid = (body.get("workflowId") or "").strip()
            branch = (body.get("branch") or "main").strip()
            if not app or not wid:
                return {"ok": False, "error": "app and workflow required"}
            return start_job("trigger build",
                             ["asc", "xcode-cloud", "run", "--app", app,
                              "--workflow-id", wid, "--branch", branch], cwd=REPO_DIR)
        return {"ok": False, "error": "unknown job"}


def main():
    global REPO_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-dir", default="", help="plugin repo directory (default: cwd)")
    ap.add_argument("--port", type=int, default=0, help="localhost port (0 = auto)")
    args = ap.parse_args()

    if not asc_installed():
        sys.exit("asc CLI not found on PATH. Install it (brew install asc) and run `asc auth login`.")

    REPO_DIR = os.path.abspath(args.repo_dir) if args.repo_dir else os.getcwd()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print(f"Serving Xcode Cloud panel at {url}")
    print(f"Repo: {REPO_DIR}")
    print("Leave this running; click Quit in the page (or Ctrl-C) when done.")
    threading.Thread(target=lambda: webbrowser.open(url), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print("Server stopped.")


if __name__ == "__main__":
    main()
