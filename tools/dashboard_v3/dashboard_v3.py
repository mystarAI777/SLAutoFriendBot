# -*- coding: utf-8 -*-
"""サーバー/ComfyUI 稼働監視ダッシュボード（127.0.0.1専用）
起動: start_dashboard.bat  / 画面: http://127.0.0.1:8099/
"""
import json, os, sys, time, subprocess, threading, shutil, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import psutil

BASE = os.path.dirname(os.path.abspath(__file__))
CONF = os.environ.get("DASH_CONFIG", os.path.join(BASE, "services.json"))
HOST = "127.0.0.1"
PORT = int(os.environ.get("DASH_PORT", "8099"))
LOGDIR = os.path.join(BASE, "logs")
IS_WIN = os.name == "nt"
NOWIN = 0x08000000 if IS_WIN else 0
LOCK = threading.Lock()

# 停止・登録の対象にしてはいけないプロセス（OS・Docker/WSL基盤など）
PROTECTED = {"system", "system idle process", "svchost.exe", "lsass.exe", "services.exe",
             "wininit.exe", "csrss.exe", "smss.exe", "winlogon.exe", "explorer.exe",
             "com.docker.backend.exe", "docker desktop.exe", "wslrelay.exe", "wslhost.exe",
             "wslservice.exe", "vmmem", "vmmemwsl", "init", "systemd"}
# 「登録外」一覧から隠すOS内部プロセス
HIDE = {"system", "system idle process", "svchost.exe", "lsass.exe", "services.exe",
        "wininit.exe", "csrss.exe", "spoolsv.exe", "smss.exe", "winlogon.exe"}
AI_KEYS = ("comfy", "llama-server", "ollama", "n8n", "hermes", "irodori", "uvicorn",
           "voicevox", "vtuber", "gunicorn")


def safe(f, default=None):
    try:
        return f()
    except Exception:
        return default


def load_conf():
    with open(CONF, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_conf(conf):
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONF)


def listeners():
    res = {}
    for c in safe(lambda: psutil.net_connections(kind="tcp"), []):
        if c.status == psutil.CONN_LISTEN and c.laddr:
            res.setdefault(c.laddr.port, []).append((c.pid, c.laddr.ip))
    return res


def pinfo(pid):
    try:
        p = psutil.Process(pid)
        with p.oneshot():
            return {"pid": pid, "name": p.name(), "cmd": safe(p.cmdline, []),
                    "cwd": safe(p.cwd, "") or "", "started": p.create_time(),
                    "mem_mb": round(p.memory_info().rss / 1048576)}
    except Exception:
        return None


def gpu():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        o = subprocess.run([exe, "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True,
                           timeout=4, creationflags=NOWIN).stdout.strip().splitlines()[0]
        name, used, total, util = [x.strip() for x in o.split(",")]
        g = {"name": name, "used": int(used), "total": int(total), "util": int(util), "apps": []}
        o2 = subprocess.run([exe, "--query-compute-apps=pid,process_name,used_memory",
                             "--format=csv,noheader,nounits"], capture_output=True, text=True,
                            timeout=4, creationflags=NOWIN).stdout.strip().splitlines()
        for line in o2:
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 3 and parts[0].isdigit():
                mem = int(parts[2]) if parts[2].isdigit() else None
                g["apps"].append({"pid": int(parts[0]), "name": os.path.basename(parts[1]), "mem": mem})
        return g
    except Exception:
        return None


# --- モデル取得（読み取り専用・追加機能）---
# --- v2: スリープ表示・FreeToken・停止時の注意 ---
import urllib.request
from concurrent.futures import ThreadPoolExecutor

N8N_KEY = os.environ.get("N8N_API_KEY", "")
KINDS = (("ollama", ("ollama",)), ("llama", ("llama-server", "llama_server", "llama-", "freetoken")),
         ("comfyui", ("comfy",)), ("n8n", ("n8n",)), ("tts", ("irodori", "voicevox")),
         ("hermes", ("hermes",)))
MODEL_KEYS = ("ckpt_name", "unet_name", "lora_name", "vae_name", "clip_name", "clip_name1",
              "clip_name2", "control_net_name", "model_name")
MODEL_EXT = (".gguf", ".safetensors", ".ckpt", ".pt", ".pth", ".bin")
_DK = {"t": 0, "v": None}


def http_json(port, path, headers=None, timeout=1.5):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(2000000).decode("utf-8", "replace"))


def kind_of(text):
    t = (text or "").lower()
    for k, keys in KINDS:
        if any(x in t for x in keys):
            return k
    return None


def base(p):
    return os.path.basename(str(p).replace("\\", "/"))


def cmd_models(cmd, flags):
    res, a = [], [str(x) for x in (cmd or [])]
    for i, x in enumerate(a):
        if flags and x in ("-m", "--model", "-hf", "--hf-repo") and i + 1 < len(a):
            res.append(a[i + 1])
        elif x.lower().endswith(MODEL_EXT):
            res.append(x)
    return [base(x) for x in dict.fromkeys(res)]


def mapped_models(pid):
    try:
        res = [base(m.path) for m in psutil.Process(pid).memory_maps() if m.path.lower().endswith(MODEL_EXT)]
        return list(dict.fromkeys(res))[:5]
    except Exception:
        return []


def probe_llama(port, proc):
    names = []
    sleeping = False
    try:
        p = http_json(port, "/props")
        sleeping = bool(p.get("is_sleeping"))
        n = base(p.get("model_path") or "")
        ctx = (p.get("default_generation_settings") or {}).get("n_ctx") or p.get("n_ctx")
        if n:
            names.append(("【スリープ中】" if sleeping else "") + n + ((" / ctx " + str(ctx)) if ctx else ""))
    except Exception:
        pass
    try:
        for m in (http_json(port, "/v1/models").get("data") or [])[:3]:
            mid = base(m.get("id") or "")
            if mid and not any(mid in x for x in names):
                names.append(mid)
    except Exception:
        pass
    pre = "モデル: "
    if not names:
        pre, names = "起動引数のモデル: ", cmd_models(proc.get("cmd"), True)
    if not names and proc.get("pid"):
        pre, names = "読込中のファイル: ", mapped_models(proc["pid"])
    if not names:
        return {"head": "モデル不明（ロード中の可能性）", "lines": [], "model": ""}
    task, busy = ("", False) if sleeping else slots_task(port)
    return {"head": names[0], "lines": [pre + x for x in names], "model": names[0].replace("【スリープ中】", ""),
            "task": task, "busy": busy}


def probe_ollama(port, proc):
    ms = http_json(port, "/api/ps").get("models") or []
    lines = ["ロード中: %s（VRAM %.1fGB）" % (m.get("name") or m.get("model"), (m.get("size_vram") or 0) / 1073741824)
             for m in ms]
    head = ", ".join(str(m.get("name") or m.get("model")) for m in ms) or "待機（モデル未ロード）"
    return {"head": head, "lines": lines or ["ロード中のモデルなし（待機）"]}


def comfy_models(graph):
    res = []
    for n in (graph or {}).values():
        if not isinstance(n, dict):
            continue
        for k in MODEL_KEYS:
            v = (n.get("inputs") or {}).get(k)
            if isinstance(v, str) and v:
                res.append("%s: %s" % (k.replace("_name", ""), base(v)))
    return list(dict.fromkeys(res))[:10]


def probe_comfy(port, proc):
    q = http_json(port, "/queue")
    run, pend = q.get("queue_running") or [], q.get("queue_pending") or []
    lines = ["実行中 %d / 待機 %d" % (len(run), len(pend))]
    ms, label = [], ""
    if run:
        ms, label = comfy_models(run[0][2]), "実行中ジョブのモデル"
    else:
        for v in (safe(lambda: http_json(port, "/history?max_items=1"), {}) or {}).values():
            ms, label = comfy_models((v.get("prompt") or [0, 0, {}])[2]), "直近ジョブのモデル"
    lines += ["%s  %s" % (label, x) for x in ms]
    st = safe(lambda: http_json(port, "/system_stats"), {}) or {}
    ver = (st.get("system") or {}).get("comfyui_version")
    dev = (st.get("devices") or [{}])[0]
    if ver:
        lines.append("ComfyUI v%s" % ver)
    if dev.get("vram_total"):
        lines.append("VRAM空き %.1f / %.1f GB" % (dev.get("vram_free", 0) / 1073741824, dev["vram_total"] / 1073741824))
    head = lines[0] + ((" ・" + ms[0]) if ms else "")
    task = ""
    if run:
        t0 = _CJ.setdefault((port, str(run[0][1])), time.time())
        g = run[0][2] if isinstance(run[0][2], dict) else {}
        task = "生成中 %d秒経過（ノード%d個）%s" % (time.time() - t0, len(g), ("・待機 %d件" % len(pend)) if pend else "")
    else:
        for k in [k for k in _CJ if k[0] == port]:
            del _CJ[k]
        if pend:
            task = "待機 %d件（開始待ち）" % len(pend)
    return {"head": head, "lines": lines, "model": " / ".join(x.split(": ", 1)[-1] for x in ms[:2]),
            "task": task, "busy": bool(run)}


def probe_n8n(port, proc):
    lines = []
    http_json(port, "/healthz")
    lines.append("n8n 稼働確認OK")
    head = "稼働中"
    if not N8N_KEY:
        lines.append("ワークフロー一覧は非表示（環境変数 N8N_API_KEY 未設定）")
        return {"head": head, "lines": lines, "model": ""}
    hd = {"X-N8N-API-KEY": N8N_KEY}
    wfs = http_json(port, "/api/v1/workflows?active=true&limit=100", hd).get("data") or []
    head = "有効WF %d件" % len(wfs)
    lines.append("有効ワークフロー %d 件" % len(wfs))
    allm, scheds = [], []
    for w in wfs[:20]:
        sched, models = False, []
        for n in (w.get("nodes") or []):
            t = str(n.get("type") or "")
            sched = sched or "scheduleTrigger" in t or t.endswith(".cron")
            m = (n.get("parameters") or {}).get("model")
            if isinstance(m, dict):
                m = m.get("value") or m.get("cachedResultName")
            if isinstance(m, str) and m and ("langchain" in t or "openai" in t.lower() or "ollama" in t.lower()):
                models.append(m)
        allm += models
        if sched:
            le = safe(lambda: (http_json(port, "/api/v1/executions?workflowId=%s&limit=1" % w.get("id"), hd).get("data") or [{}])[0], {}) or {}
            scheds.append({"name": w.get("name"), "status": le.get("status") or "実行履歴なし",
                           "last": str(le.get("startedAt") or "").replace("T", " ")[:16]})
        lines.append("・%s%s%s" % (w.get("name"), "［定期実行］" if sched else "",
                                   ("　モデル: " + ", ".join(dict.fromkeys(models))) if models else ""))
    ex = safe(lambda: http_json(port, "/api/v1/executions?status=running&limit=20", hd).get("data") or [], [])
    nm = {str(w.get("id")): w.get("name") for w in wfs}
    run = list(dict.fromkeys(nm.get(str(e.get("workflowId")), str(e.get("workflowId"))) for e in ex))
    task = ("実行中 %d件: %s" % (len(ex), ", ".join(run))) if ex else ""
    return {"head": head, "lines": lines, "model": ", ".join(dict.fromkeys(allm)), "task": task, "busy": bool(ex),
            "schedules": scheds}


def probe_tts(port, proc):
    for path, fmt in (("/version", "VOICEVOX %s"), ("/v1/models", None)):
        try:
            d = http_json(port, path)
            if fmt:
                return {"head": fmt % d, "lines": [fmt % d]}
            ids = [str(m.get("id")) for m in (d.get("data") or [])[:3]]
            if ids:
                return {"head": ids[0], "lines": ["モデル: " + x for x in ids]}
        except Exception:
            pass
    return None


PROBES = {"llama": probe_llama, "ollama": probe_ollama, "comfyui": probe_comfy,
          "n8n": probe_n8n, "tts": probe_tts}


def model_info(kind, port, proc):
    proc = proc or {}
    fn = PROBES.get(kind)
    r = safe(lambda: fn(port, proc), None) if fn and port else None
    if not r or not (r.get("head") or r.get("lines")):
        ms = []
        if kind in ("hermes", "tts") and (proc.get("name") or "").lower() not in PROTECTED:
            ms = cmd_models(proc.get("cmd"), False)
        r = {"head": ms[0] if ms else "", "lines": ["モデルファイル: " + x for x in ms]}
    return r


def docker_list():
    if time.time() - _DK["t"] < 10:
        return _DK["v"]
    exe = shutil.which("docker")
    res = None
    if exe:
        try:
            o = subprocess.run([exe, "ps", "--format", "{{json .}}"], capture_output=True, text=True,
                               timeout=4, creationflags=NOWIN).stdout.strip().splitlines()
            res = [{k: j.get(k) for k in ("Names", "Image", "Ports", "Status")}
                   for j in (json.loads(x) for x in o if x.strip())]
        except Exception:
            res = None
    _DK["t"], _DK["v"] = time.time(), res
    return res


def attach_info(items, out):
    ex = ThreadPoolExecutor(max_workers=8)
    jobs = []
    for d in items:
        d["kind"], d["info"], d["info_head"], d["model"], d["task"], d["busy"] = None, [], "", "", "", False
        d["schedules"] = []
        if not d["running"] or d.get("monitor_only"):
            continue
        pr = d.get("proc") or {}
        kind = kind_of(d["id"]) or kind_of(" ".join([pr.get("name", "")] + list(pr.get("cmd") or []) + [pr.get("cwd", "")]))
        jobs.append((d, kind, ex.submit(model_info, kind, d["port"], pr)))
    for o in out:
        o["kind"], o["info"], o["info_head"], o["model"], o["task"], o["busy"] = None, [], "", "", "", False
        kind = kind_of(" ".join([o["name"]] + list(o["cmd"] or []) + [o["cwd"]]))
        if kind:
            jobs.append((o, kind, ex.submit(model_info, kind, (o["ports"] or [None])[0], o)))
    dkf = ex.submit(docker_list)
    for d, kind, f in jobs:
        r = safe(lambda: f.result(timeout=8), None) or {}
        d["kind"], d["info"], d["info_head"] = kind, r.get("lines", []), r.get("head", "")
        d["model"], d["task"], d["busy"] = r.get("model", ""), r.get("task", ""), bool(r.get("busy"))
        d["schedules"] = r.get("schedules", [])
    dk = safe(lambda: dkf.result(timeout=8), None)
    ex.shutdown(wait=False)
    return dk


# --- v3: GPUプロセス別VRAM・処理中タスク・VRAM履歴 ---
import collections
import datetime

_GP = {"t": 0, "v": None}
_CJ = {}
_HIST = collections.deque(maxlen=120)
# Windows: 英語名のWMIクラスで取得（日本語版Windowsでもカウンタ名の翻訳に左右されない）
GP_PS = ("$m=@(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUProcessMemory|"
         "?{$_.DedicatedUsage -gt 0}|%{@{k='m';n=$_.Name;v=[double]$_.DedicatedUsage}});"
         "$e=@(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine|"
         "?{$_.UtilizationPercentage -gt 0}|%{@{k='e';n=$_.Name;v=[double]$_.UtilizationPercentage}});"
         "ConvertTo-Json -InputObject ($m+$e) -Compress")


def parse_gpu_proc(txt):
    mem, util = {}, {}
    d = json.loads(txt or "[]")
    if isinstance(d, dict):
        d = [d]
    for x in d:
        n = str(x.get("n", ""))
        if not n.startswith("pid_"):
            continue
        try:
            pid = int(n.split("_")[1])
        except Exception:
            continue
        if x.get("k") == "m":
            mem[pid] = mem.get(pid, 0) + float(x["v"])
        elif x.get("k") == "e":
            util[pid] = util.get(pid, 0) + float(x["v"])
    return {"mem_mb": {p: round(v / 1048576) for p, v in mem.items()},
            "util": {p: min(100, round(v)) for p, v in util.items()}}


def gpu_proc_loop():
    while True:
        r = None
        if IS_WIN:
            try:
                o = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", GP_PS],
                                   capture_output=True, text=True, timeout=20, creationflags=NOWIN).stdout
                r = parse_gpu_proc(o)
            except Exception:
                r = None
        _GP["v"], _GP["t"] = r, time.time()
        time.sleep(3)


# --- v3: スケジュールタスク（Windowsタスクスケジューラ）---
_ST = {"t": 0, "v": None}
SCHED_KEYS = ("hermes", "llama", "comfy", "n8n", "ideas", "installed", "mode", "python", "uv.exe", "claude", ".bat", ".py")
SCHED_PS = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ErrorActionPreference='SilentlyContinue';"
            "Get-ScheduledTask|Where-Object{$_.TaskPath -notlike '\\Microsoft*'}|ForEach-Object{"
            "$i=$_|Get-ScheduledTaskInfo;"
            "$a=($_.Actions|ForEach-Object{'{0} {1}' -f $_.Execute,$_.Arguments}) -join ' ';$d=[string]$_.Description;"
            "[pscustomobject]@{n=$_.TaskName;s=[string]$_.State;a=$a;d=$d;"
            "l=$(if($i.LastRunTime){$i.LastRunTime.ToString('s')});"
            "x=$(if($i.NextRunTime){$i.NextRunTime.ToString('s')});r=[int64]$i.LastTaskResult}}|"
            "ConvertTo-Json -Compress")
# 何をするタスクか（Obsidianノートの内容に基づく。名前の一部が一致したら採用）
KNOWN_DESC = (
    ("installedversions", "毎朝6:30に、インストール済みソフトのバージョンを記録"),
    ("restorehermesllama", "毎晩23:00に、Hermes用llamaを元の状態に戻す"),
    ("llama-qwythos-ensure", "llama(8094)が止まっていたら自動で再起動（10分毎）"),
    ("pcmode", "PCモード（ゲーム/AI）の状態を定期更新"),
)


def task_desc(name, desc, action):
    n = (name or "").lower()
    for k, v in KNOWN_DESC:
        if k in n:
            return v
    d = " ".join(str(desc or "").split())
    if d:
        return d[:80]
    for tok in str(action or "").replace('"', " ").split():
        if tok.lower().endswith((".py", ".bat", ".cmd", ".ps1")):
            return "実行: " + os.path.basename(tok.replace("\\", "/"))
    return ""


RES_LABEL = {0: "成功", 267009: "実行中", 267011: "未実行", 267014: "停止された"}


def parse_sched(txt):
    d = json.loads(txt or "[]")
    if isinstance(d, dict):
        d = [d]
    extra = [x.strip().lower() for x in os.environ.get("DASH_TASKS", "").split(",") if x.strip()]
    res = []
    for x in d:
        nm = str(x.get("n") or "")
        text = (nm + " " + str(x.get("a") or "")).lower()
        if not (any(k in text for k in SCHED_KEYS) or any(k in nm.lower() for k in extra)):
            continue
        last = str(x.get("l") or "")
        last = "" if last[:4] in ("1999", "1601", "0001") else last.replace("T", " ")[:16]
        r = x.get("r")
        if nm.lower() in [h.strip().lower() for h in os.environ.get("DASH_HIDE", "").split(",") if h.strip()]:
            continue
        res.append({"name": nm, "desc": task_desc(nm, x.get("d"), x.get("a")), "state": str(x.get("s") or ""), "last": last,
                    "next": str(x.get("x") or "").replace("T", " ")[:16],
                    "result": RES_LABEL.get(r, "失敗（コード %s）" % r),
                    "bad": r not in RES_LABEL, "action": str(x.get("a") or "")[:120]})
    return sorted(res, key=lambda t: (t["state"] != "Running", t["next"] or "~"))


def hermes_homes():
    c = [os.environ.get("HERMES_HOME"),
         os.path.join(os.environ["LOCALAPPDATA"], "hermes") if os.environ.get("LOCALAPPDATA") else None,
         os.path.join(os.path.expanduser("~"), ".hermes")]
    return list(dict.fromkeys(x for x in c if x and os.path.isdir(x)))


def hermes_files():
    res = []
    for h in hermes_homes():
        res.append(os.path.join(h, "cron", "jobs.json"))
        pd = os.path.join(h, "profiles")
        if os.path.isdir(pd):
            res += [os.path.join(pd, n, "cron", "jobs.json") for n in sorted(os.listdir(pd))]
    return [p for p in res if os.path.isfile(p)]


def _lt(s):
    # ISO8601 -> ローカル時刻 "YYYY-MM-DD HH:MM"、(文字列, epoch秒) を返す
    if not s:
        return "", None
    try:
        t = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if t.tzinfo:
            t = t.astimezone()
        return t.strftime("%Y-%m-%d %H:%M"), (t.timestamp() if t.tzinfo else t.timestamp())
    except Exception:
        return str(s)[:16].replace("T", " "), None


def parse_hermes(txt, now=None):
    # プロンプト本文(prompt)は読まない。名前・スケジュール・時刻・状態だけを使う
    now = now or time.time()
    d = json.loads(txt or "{}")
    jobs = d.get("jobs") if isinstance(d, dict) else d
    res = []
    for j in jobs or []:
        if not isinstance(j, dict):
            continue
        sch = j.get("schedule")
        disp = (sch.get("display") or sch.get("expr") or sch.get("kind") or "") if isinstance(sch, dict) else str(sch or "")
        paused = (j.get("enabled") is False) or str(j.get("state") or "").lower() in ("paused", "completed")
        last, _ = _lt(j.get("last_run_at"))
        nxt, nts = _lt(j.get("next_run_at"))
        ls = str(j.get("last_status") or "").lower()
        err = str(j.get("last_error") or j.get("last_fire_error") or "")[:100]
        running = ls in ("running", "in_progress", "started")
        overdue = (not paused) and nts is not None and nts < now - 900
        if running:
            result, bad = "実行中", False
        elif ls in ("", "ok", "success", "succeeded", "completed", "none"):
            result, bad = ("成功" if ls else "未実行"), False
        else:
            result, bad = "失敗（%s）%s" % (ls, (" " + err) if err else ""), True
        if overdue:
            result, bad = "遅延（予定時刻を過ぎても未実行。ゲートウェイ停止の可能性）", True
        res.append({"name": "Hermes: " + str(j.get("name") or j.get("id") or "?"),
                    "desc": ("Hermesの定期ジョブ（%s）" % disp) if disp else "Hermesの定期ジョブ",
                    "state": "Disabled" if paused else ("Running" if running else "Ready"),
                    "last": last, "next": "" if paused else nxt, "result": result, "bad": bad,
                    "action": "Hermes cron " + disp})
    return res


def hermes_jobs():
    res = []
    for p in hermes_files():
        try:
            with open(p, "r", encoding="utf-8-sig") as f:
                res += parse_hermes(f.read())
        except Exception:
            pass
    return res


def sched_loop():
    while True:
        win = None
        if IS_WIN:
            try:
                o = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", SCHED_PS],
                                   capture_output=True, encoding="utf-8", errors="replace",
                                   timeout=60, creationflags=NOWIN).stdout
                win = parse_sched(o)
            except Exception:
                win = None
        her = safe(hermes_jobs, [])
        r = None if (win is None and not her and not IS_WIN) else sorted((win or []) + her, key=lambda t: (t["state"] != "Running", t["next"] or "~"))
        _ST["v"], _ST["t"] = r, time.time()
        time.sleep(15)


def tree_pids(pid):
    res = [pid]
    try:
        res += [c.pid for c in psutil.Process(pid).children(recursive=True)]
    except Exception:
        pass
    return res


def slots_task(port):
    try:
        sl = http_json(port, "/slots", timeout=1.0)
    except Exception:
        return "", False
    if isinstance(sl, dict):
        sl = sl.get("slots") or [sl]
    act = [x for x in sl if isinstance(x, dict) and x.get("is_processing")]
    if not act:
        return "", False
    nt = act[0].get("next_token")
    if isinstance(nt, list):
        nt = nt[0] if nt else {}
    n = (nt or {}).get("n_decoded")
    return "処理中 %d/%d スロット%s" % (len(act), len(sl), ("（%s トークン出力済）" % n) if n else ""), True


def attach_gpu(items, out, gp):
    g = _GP["v"] or {}
    mem, util = dict(g.get("mem_mb") or {}), dict(g.get("util") or {})
    if not mem and gp:
        mem = {a["pid"]: a["mem"] for a in gp["apps"] if a.get("mem") is not None}
    for d in list(items) + list(out):
        ps = tree_pids(d["pid"]) if d.get("pid") else []
        d["vram_mb"] = sum(mem.get(p, 0) for p in ps)
        d["gpu_util"] = max([util.get(p, 0) for p in ps] or [0])
        if d.get("kind") and not d.get("busy") and d["gpu_util"] >= 15:
            d["busy"] = True
            d["task"] = d.get("task") or "GPU稼働中 %d%%（処理内容は取得不可）" % d["gpu_util"]
    claimed = set()
    for d in list(items) + list(out):
        if d.get("pid"):
            claimed.update(tree_pids(d["pid"]))
    oth = []
    for pid, mb in mem.items():
        if pid not in claimed and mb >= 50:
            oth.append({"pid": pid, "name": safe(lambda: psutil.Process(pid).name(), "?"),
                        "mem_mb": mb, "util": util.get(pid, 0)})
    return sorted(oth, key=lambda x: -x["mem_mb"])[:8]


def vram_hist(gp):
    if gp and (not _HIST or time.time() - _HIST[-1][0] >= 4.5):
        _HIST.append((time.time(), gp["used"]))
    return [u for _, u in _HIST]


def status():
    conf = load_conf()
    lis = listeners()
    gp = gpu()
    items, reg_pids = [], set()
    for s in conf:
        ent = lis.get(s["port"]) if s.get("port") else None
        pid = next((p for p, _ in (ent or []) if p), None)
        ip = ent[0][1] if ent else None
        d = {k: s.get(k) for k in ("id", "name", "group", "port", "heavy", "note", "verified", "monitor_only")}
        d.update(running=ent is not None, pid=pid, bind=ip, exposed=ip in ("0.0.0.0", "::"),
                 can_start=bool(s.get("cmd")) and not s.get("monitor_only"), proc=None)
        if pid:
            reg_pids.add(pid)
            d["proc"] = pinfo(pid)
        items.append(d)

    # 登録外：待受ポートを持つプロセス
    others, seen = {}, set(reg_pids)
    for port, lst in sorted(lis.items()):
        for pid, ip in lst:
            if pid is None or pid in reg_pids or pid == os.getpid():
                continue
            o = others.setdefault(pid, {"ports": [], "exposed": False})
            o["ports"].append(port)
            o["exposed"] = o["exposed"] or ip in ("0.0.0.0", "::")
    out = []
    for pid, o in others.items():
        i = pinfo(pid)
        if not i or i["name"].lower() in HIDE:
            continue
        seen.add(pid)
        out.append({**i, **o, "kind": "port"})
    # 登録外：ポートなしのAI関連プロセス
    for p in psutil.process_iter():
        if p.pid in seen or p.pid == os.getpid():
            continue
        text = ((safe(p.name, "") or "") + " " + " ".join(safe(p.cmdline, []) or [])).lower()
        if any(k in text for k in AI_KEYS):
            i = pinfo(p.pid)
            if i:
                out.append({**i, "ports": [], "exposed": False, "kind": "noport"})
    gmem = {a["pid"]: a["mem"] for a in (gp["apps"] if gp else [])}
    for o in out:
        o["gpu_mem"] = gmem.get(o["pid"])
    for d in items:
        d["gpu_mem"] = gmem.get(d["pid"])

    dk = attach_info(items, out)
    gother = attach_gpu(items, out, gp)
    hist = vram_hist(gp)

    # 警告（止めはしない）
    warn = []
    run = [d for d in items if d["running"]]
    comfy = [d["name"] for d in run if d.get("group") == "comfyui"]
    if len(comfy) > 1:
        warn.append("ComfyUIが複数同時に動いています: " + " / ".join(comfy))
    heavy = [d["name"] for d in run if d.get("heavy")]
    if comfy and heavy:
        warn.append("ComfyUIと大型モデルが同時に動いています（VRAM不足の恐れ）: " + " / ".join(comfy + heavy))
    if gp and gp["total"] and gp["used"] / gp["total"] > 0.9:
        warn.append("VRAM使用率が90%を超えています")
    ex = [d["name"] for d in run if d["exposed"]]
    if ex:
        warn.append("外部公開(0.0.0.0)で待受中: " + " / ".join(ex))
    return {"now": time.time(), "services": items, "others": out, "gpu": gp, "warnings": warn, "docker": dk,
            "gpu_other": gother, "vram_hist": hist,
            "sched": _ST["v"], "sched_ready": _ST["t"] > 0}


def match_ok(s, info):
    keys = [k.lower() for k in (s.get("match") or [])]
    if not keys:
        return True
    text = (info["name"] + " " + " ".join(info["cmd"]) + " " + info["cwd"]).lower()
    return any(k in text for k in keys)


def kill_tree(pid):
    p = psutil.Process(pid)
    procs = p.children(recursive=True) + [p]
    for x in procs:
        safe(x.terminate)
    _, alive = psutil.wait_procs(procs, timeout=6)
    for x in alive:
        safe(x.kill)


def find(conf, sid):
    return next((s for s in conf if s["id"] == sid), None)


def running_pid(s):
    ent = listeners().get(s.get("port"))
    if not ent:
        return None, False
    return next((p for p, _ in ent if p), None), True


def op_start(sid):
    conf = load_conf()
    s = find(conf, sid)
    if not s:
        return False, "未登録のサーバーです"
    if s.get("monitor_only"):
        return False, "このサーバーは監視のみです（起動操作なし）"
    if running_pid(s)[1]:
        return False, "すでにポート%sが使用中（稼働中）です" % s["port"]
    cmd = s.get("cmd")
    if not cmd:
        return False, "起動コマンド未設定です。いつもの方法で一度起動し、「登録」を押してください"
    cwd = s.get("cwd") or None
    if cwd and not os.path.isdir(cwd):
        return False, "作業フォルダが存在しません: %s" % cwd
    if not isinstance(cmd, str) and cwd and not os.path.isabs(cmd[0]):
        cand = os.path.join(cwd, cmd[0])
        if os.path.exists(cand):
            cmd = [cand] + list(cmd[1:])
    os.makedirs(LOGDIR, exist_ok=True)
    log = open(os.path.join(LOGDIR, sid + ".log"), "ab")
    kw = dict(cwd=cwd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, shell=isinstance(cmd, str))
    if IS_WIN:
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kw)
    except Exception as e:
        return False, "起動に失敗: %s" % e
    return True, "起動命令を出しました。待受開始まで数秒〜数分かかります（ログ: logs\\%s.log）" % sid


def op_stop(sid):
    conf = load_conf()
    s = find(conf, sid)
    if not s:
        return False, "未登録のサーバーです"
    if s.get("monitor_only"):
        return False, "このサーバーは監視のみです（停止操作なし）"
    pid, up = running_pid(s)
    if not up:
        return False, "停止中です"
    if not pid:
        return False, "プロセスを特定できません（権限不足の可能性）"
    info = pinfo(pid)
    if not info:
        return False, "プロセス情報を取得できません"
    if info["name"].lower() in PROTECTED or pid == os.getpid():
        return False, "保護対象プロセス(%s)のため停止しません。Docker経由等はそちらで止めてください" % info["name"]
    if not match_ok(s, info):
        return False, "ポート%sを使っているのは想定外のプロセス(%s)です。誤停止防止のため止めません" % (s["port"], info["name"])
    try:
        kill_tree(pid)
    except Exception as e:
        return False, "停止に失敗: %s" % e
    return True, "停止しました（PID %s と子プロセス）" % pid


def op_learn(sid):
    conf = load_conf()
    s = find(conf, sid)
    if not s:
        return False, "未登録のサーバーです"
    pid, up = running_pid(s)
    info = pinfo(pid) if pid else None
    if not up or not info:
        return False, "稼働中のサーバーからしか登録できません。いつもの方法で起動してから押してください"
    if info["name"].lower() in PROTECTED:
        return False, "保護対象プロセス(%s)は登録できません" % info["name"]
    s["cmd"], s["cwd"], s["verified"] = info["cmd"], info["cwd"], True
    save_conf(conf)
    return True, "現在の起動コマンドと作業フォルダを登録しました"


def op_add(pid, port, name):
    conf = load_conf()
    lis = listeners().get(port) or []
    if not any(p == pid for p, _ in lis):
        return False, "そのPIDはポート%sで待受していません" % port
    info = pinfo(pid)
    if not info or info["name"].lower() in PROTECTED:
        return False, "このプロセスは登録できません"
    sid = "custom-%s" % port
    if find(conf, sid):
        return False, "ポート%sはすでに登録済みです" % port
    conf.append({"id": sid, "name": (name or info["name"])[:40], "group": "custom", "port": port,
                 "cmd": info["cmd"], "cwd": info["cwd"], "match": [info["name"]], "heavy": False,
                 "verified": True, "note": "ダッシュボードから追加"})
    save_conf(conf)
    return True, "管理対象に追加しました"


def open_gadget(url, w=520, h=420):
    # 小窓(アプリ表示)を画面右端に開く。Edge/Chromeが無ければ通常のブラウザで開く
    try:
        if IS_WIN:
            cand = [os.path.join(os.environ.get(v, ""), r"Microsoft\Edge\Application\msedge.exe") for v in ("ProgramFiles(x86)", "ProgramFiles")]
            cand += [os.path.join(os.environ.get(v, ""), r"Google\Chrome\Application\chrome.exe") for v in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")]
            exe = next((c for c in cand if c and os.path.isfile(c)), None)
            if exe:
                try:
                    import ctypes
                    sh = ctypes.windll.user32.GetSystemMetrics(1)
                except Exception:
                    sh = 1080
                # 画面左下（タスクバー分を見込む）。開いた後はタイトルバーで自由に移動できる
                subprocess.Popen([exe, "--app=" + url, "--window-size=%d,%d" % (w, h),
                                  "--window-position=12,%d" % max(0, sh - h - 90)], creationflags=NOWIN)
                return
    except Exception:
        pass
    webbrowser.open(url)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _host_ok(self):
        return self.headers.get("Host", "") in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "host"})
        if self.path == "/":
            return self._send(200, GADGET.encode("utf-8"), "text/html; charset=utf-8")
        if self.path == "/full":
            return self._send(200, HTML.encode("utf-8"), "text/html; charset=utf-8")
        if self.path == "/api/status":
            try:
                return self._send(200, status())
            except Exception as e:
                return self._send(500, {"error": str(e)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        # 他サイトからの操作を防ぐ：Host検査＋独自ヘッダ必須（CORS事前確認に応答しない）
        if not self._host_ok() or self.headers.get("X-Dash") != "1":
            return self._send(403, {"ok": False, "msg": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            parts = self.path.strip("/").split("/")
            with LOCK:
                if len(parts) == 3 and parts[0] == "api" and parts[1] in ("start", "stop", "learn"):
                    ok, msg = {"start": op_start, "stop": op_stop, "learn": op_learn}[parts[1]](parts[2])
                elif self.path == "/api/add":
                    ok, msg = op_add(int(body["pid"]), int(body["port"]), str(body.get("name", "")))
                else:
                    return self._send(404, {"ok": False, "msg": "not found"})
            self._send(200, {"ok": ok, "msg": msg})
        except Exception as e:
            self._send(500, {"ok": False, "msg": "エラー: %s" % e})


GADGET = r"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AI監視</title>
<style>
:root{--bg:#14171c;--card:#1e232b;--fg:#e9ecf1;--mut:#8f9aa8;--bd:#2d343f;--b:#3b9bff;--y:#f5b301;--r:#ff4d4d;--g:#6b7280}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--fg);font:12px/1.3 "Yu Gothic UI",Meiryo,sans-serif;overflow-x:hidden}
body{padding:4px;scrollbar-width:thin}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:4px}
.row.open{grid-column:1/-1}
#hd{background:var(--card);border:1px solid var(--bd);border-radius:8px;padding:4px 8px;cursor:pointer;user-select:none;position:sticky;top:0;z-index:5}
.h1{display:flex;align-items:center;gap:8px}
.h1 b{font-size:14px;flex:1}
.cn{display:flex;align-items:center;gap:3px;font-weight:700;margin-left:4px}
.arrow{color:var(--mut);font-size:11px}
.full{color:var(--mut);text-decoration:none;font-size:14px;padding:0 2px}.full:hover{color:var(--fg)}
.vb{display:flex;align-items:center;gap:6px;margin-top:3px;font-size:11px;color:var(--mut)}
.bar{flex:1;height:6px;background:var(--bd);border-radius:3px;overflow:hidden}.bar>div{height:100%;background:var(--b);transition:width .6s}.bar.mid>div{background:var(--y)}.bar.hi>div{background:var(--r)}
#body{margin-top:3px}
.sec{font-size:11px;font-weight:700;color:var(--mut);margin:5px 2px 2px;letter-spacing:.06em}
.row{background:var(--card);border:1px solid var(--bd);border-radius:6px;padding:2px 7px;min-width:0;cursor:pointer}
.row:hover{border-color:var(--mut)}
.r1{display:flex;align-items:center;gap:7px}
.r1 .nm{flex:1;min-width:0;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.r1 .st{font-size:11px;color:var(--mut);white-space:nowrap}
.r2 b{color:var(--fg);font-weight:700}
.r2{margin:0 0 1px 17px;font-size:11px;color:var(--mut);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.r2.bad{color:var(--r);white-space:normal}
.row.off .nm{color:var(--mut)}
.lamp{width:10px;height:10px;border-radius:50%;flex:none;background:var(--g);box-shadow:inset 0 -2px 3px rgba(0,0,0,.35)}
.lamp.b{background:var(--b);box-shadow:0 0 6px 1px rgba(59,155,255,.6)}
.lamp.y{background:var(--y);box-shadow:0 0 6px 1px rgba(245,179,1,.55)}
.lamp.r{background:var(--r);box-shadow:0 0 6px 1px rgba(255,77,77,.6)}
.lamp.g{background:var(--g)}
.lamp.blink{animation:bl 1s ease-in-out infinite}
@keyframes bl{50%{opacity:.25}}
@media (prefers-reduced-motion:reduce){.lamp.blink{animation:none}}
.dt{margin:4px 0 2px 19px;font-size:11.5px;color:var(--fg);border-top:1px dashed var(--bd);padding-top:4px}
.dt div{padding:1px 0;overflow-wrap:anywhere}
.btns{display:flex;gap:5px;margin-top:4px;flex-wrap:wrap}
button{font:inherit;font-size:12px;border:1px solid var(--bd);background:var(--bg);color:var(--fg);border-radius:6px;padding:3px 10px;cursor:pointer}
button.go{border-color:var(--b);color:var(--b)}button.stop{border-color:var(--r);color:var(--r)}
button:disabled{opacity:.35;cursor:default}
.warn{background:#3a1d1d;border:1px solid var(--r);color:#ffb3b3;border-radius:8px;padding:3px 8px;margin-bottom:4px;font-size:11.5px}
.mut{color:var(--mut);font-size:12px;padding:2px 4px}
.lg{display:none;gap:8px;flex-wrap:wrap;font-size:10.5px;color:var(--mut);margin:8px 2px 2px}
.lg span{display:flex;align-items:center;gap:3px}.lg .lamp{width:8px;height:8px;box-shadow:none}
#toast{position:fixed;left:6px;right:6px;bottom:6px;background:var(--card);border:1px solid var(--bd);border-left:4px solid var(--b);border-radius:8px;padding:6px 9px;display:none;font-size:12px;z-index:9}
#toast.ng{border-left-color:var(--r)}
</style></head><body>
<div id="hd" title="クリックで表示／非表示"></div>
<div id="body"></div>
<div id="toast"></div>
<script>
const $=(t,a={},...c)=>{const e=document.createElement(t);for(const k in a){if(a[k]==null)continue;if(k==='class')e.className=a[k];else if(k.startsWith('on'))e[k]=a[k];else e.setAttribute(k,a[k])}for(const x of c)e.append(x);return e};
async function api(p,b){const r=await fetch(p,{method:b?'POST':'GET',headers:{'X-Dash':'1','Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});return r.json()}
function toast(m,ok){const t=document.getElementById('toast');t.textContent=m;t.className=ok?'':'ng';t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',6000)}
async function act(p,b,ask){if(ask&&!confirm(ask))return;try{const r=await api(p,b||{});toast(r.msg,r.ok)}catch(e){toast('通信失敗: '+e,false)}setTimeout(load,1200);setTimeout(load,4000)}
function up(now,s){if(!s)return'-';let d=Math.max(0,Math.floor(now-s));const h=Math.floor(d/3600),m=Math.floor(d%3600/60);return h?h+'時間'+m+'分':m?m+'分':d+'秒'}
const gb=mb=>(mb/1024).toFixed(1);
const slp=v=>(v.info_head||'').startsWith('【スリープ中】');
const stOf=v=>slp(v)?'sleep':v.busy?'busy':'idle';
function rel(s){if(!s)return'-';const m=Math.round((new Date(s.replace(' ','T')).getTime()-Date.now())/60000);if(isNaN(m))return s;
 return m<0?'まもなく':m<60?'あと'+m+'分':m<1440?'あと'+Math.floor(m/60)+'時間'+(m%60)+'分':s.slice(5)}
let LAST=null,OPEN=new Set(),COL=false;
try{COL=localStorage.getItem('gad_col')==='1'}catch(e){}
const lamp=(c,bl)=>$('span',{class:'lamp '+c+(bl?' blink':'')});
const LAMP={busy:['b',1,'処理中'],idle:['b',0,'待機'],sleep:['y',0,'スリープ'],off:['r',0,'停止']};
const ORD={busy:0,idle:1,sleep:2,off:3};
function srvList(d){
 const a=d.services.filter(v=>v.running||!v.monitor_only).map(v=>({v,s:v.running?stOf(v):'off',key:v.id}));
 d.others.filter(v=>v.kind).forEach(v=>a.push({v,s:stOf(v),key:'pid'+v.pid}));
 return a.sort((x,y)=>ORD[x.s]-ORD[y.s])}
function schedList(d){
 const a=[];
 (d.sched||[]).forEach(t=>{let c='b',bl=0,tx=rel(t.next),sh=t.next?'次回 '+t.next:'';
  if(t.state==='Running'){bl=1;tx='実行中'}
  else if(t.state==='Disabled'){c='g';tx='無効'}
  else if(t.bad){const od=(t.result||'').startsWith('遅延');c=od?'y':'r';tx=od?'遅延':'失敗'}
  a.push({key:'s:'+t.name,name:t.name,c,bl,tx,sub:(t.bad&&t.state!=='Disabled')?t.result:'',desc:t.desc||'',rank:t.state==='Running'?0:(t.bad&&t.state!=='Disabled')?1:t.state==='Disabled'?3:2,next:t.next||'~',
   det:[t.desc||'','前回: '+(t.last||'-')+'　次回: '+(t.next||'-'),'結果: '+t.result,t.action||'']})});
 d.services.concat(d.others).filter(v=>(v.schedules||[]).length).forEach(v=>v.schedules.forEach(w=>{
  const er=w.status==='error'||w.status==='crashed',rn=w.status==='running';
  a.push({key:'w:'+v.name+w.name,name:v.name+': '+w.name,c:er?'r':'b',bl:rn?1:0,tx:er?'失敗':rn?'実行中':'定期',desc:'n8nの定期実行ワークフロー',sub:er?'直近の実行が '+w.status:'',rank:rn?0:er?1:2,next:'~',det:['直近の実行: '+(w.last||'-'),'結果: '+w.status]})}));
 return a.sort((x,y)=>x.rank-y.rank||(x.next<y.next?-1:x.next>y.next?1:0))}
function btns(v){const run=v.running,b=$('div',{class:'btns'});
 if(v.monitor_only||v.id===undefined){b.append($('span',{class:'mut'},v.monitor_only?'監視のみ':'登録外'));return b}
 b.append($('button',{class:'go',disabled:(run||!v.can_start)?'':null,title:v.can_start?'':'起動コマンド未登録',onclick:e=>{e.stopPropagation();act('/api/start/'+v.id)}},'起動'));
 b.append($('button',{class:'stop',disabled:run?null:'',onclick:e=>{e.stopPropagation();act('/api/stop/'+v.id,{},v.name+' を停止します。よろしいですか？'+(v.kind==='llama'?'\n（自動復帰ジョブにより再起動される場合があります）':''))}},'停止'));
 if(run&&!v.verified)b.append($('button',{onclick:e=>{e.stopPropagation();act('/api/learn/'+v.id,{},'現在の起動コマンドを「起動」ボタン用に登録します。よろしいですか？')}},'コマンド登録'));
 if(!run&&!v.can_start)b.append($('span',{class:'mut'},'起動コマンド未登録'));return b}
function row(key,lm,name,st,sub,subBad,title,detail){
 const nm=name.replace('llama-server ','llama ').replace('ComfyUI ','Comfy ');
 const r=$('div',{class:'row'+(lm.className.indexOf(' r')>0&&!subBad?' off':'')+(OPEN.has(key)&&detail?' open':''),title:title||'クリックで詳細',onclick:()=>{OPEN.has(key)?OPEN.delete(key):OPEN.add(key);render(LAST)}},
  $('div',{class:'r1'},lm,$('span',{class:'nm'},nm)),
  $('div',{class:'r2'+(subBad?' bad':''),title:sub||''},$('b',{},st),sub?' '+sub:''));
 if(OPEN.has(key)&&detail)r.append(detail);return r}
function render(d){
 LAST=d;const S=srvList(d),Q=schedList(d),g=d.gpu;
 const n=s=>S.filter(x=>x.s===s).length,nb=S.filter(x=>x.s==='busy'||x.s==='idle').length;
 const qb=Q.filter(t=>t.c==='r').length,qy=Q.filter(t=>t.c==='y').length;
 const cn=$('div',{class:'cn',title:'サーバー  青:稼働 黄:スリープ 赤:停止'},lamp('b'),String(nb),lamp('y'),String(n('sleep')),lamp('r'),String(n('off')));
 const qc=$('div',{class:'cn',title:'スケジュール  青:正常 黄:遅延 赤:失敗'},'｜',lamp(qb?'r':qy?'y':'b'),qb?'失敗'+qb:qy?'遅延'+qy:'正常');
 const hd=document.getElementById('hd');
 const lk=$('a',{class:'full',href:'/full',target:'_blank',title:'詳細画面を開く',onclick:e=>e.stopPropagation()},'⤢');
 hd.replaceChildren($('div',{class:'h1'},$('b',{},'AI監視'),cn,qc,lk,$('span',{class:'arrow'},COL?'▼':'▲')));
 if(g){const p=g.used/g.total*100;hd.append($('div',{class:'vb'},$('span',{},'VRAM '+gb(g.used)+'/'+gb(g.total)+'G'),$('div',{class:'bar'+(p>90?' hi':p>75?' mid':'')},$('div',{style:'width:'+p+'%'})),$('span',{},p.toFixed(0)+'%')))}
 const bd=document.getElementById('body');bd.style.display=COL?'none':'block';
 if(!COL){
  const k=[];
  d.warnings.forEach(w=>k.push($('div',{class:'warn'},'⚠ '+w)));
  k.push($('div',{class:'sec'},'サーバー・モデル'));
  if(!S.length)k.push($('div',{class:'mut'},'登録サーバーなし'));
  const G1=$('div',{class:'grid'});k.push(G1);
  S.forEach(({v,s,key})=>{const L=LAMP[s],run=s!=='off';
   const m=run?(v.model||(v.info_head||'').replace('【スリープ中】','')||'モデル情報なし'):'';
   const det=$('div',{class:'dt'},$('div',{},'ポート :'+(v.port||(v.ports||[])[0]||'-')+(v.proc?'　稼働 '+up(d.now,v.proc.started):'')+(v.gpu_util?'　GPU '+v.gpu_util+'%':'')),
    ...(run?[$('div',{},'処理: '+(v.task||(s==='sleep'?'スリープ中（次のリクエストでロード）':'なし')))]:[]),btns(v));
   G1.append(row(key,lamp(L[0],L[1]),v.name,L[2],m,false,v.name+(m?'\n'+m:''),det))});
  k.push($('div',{class:'sec'},'スケジュール'+(d.sched_ready?'':'（取得中…）')));
  if(d.sched_ready&&!Q.length)k.push($('div',{class:'mut'},d.sched===null?'タスクスケジューラを取得できません':'登録なし'));
  const G2=$('div',{class:'grid'});k.push(G2);
  Q.forEach(t=>G2.append(row(t.key,lamp(t.c,t.bl),t.name,t.tx,t.sub||t.desc,!!t.sub,t.name+(t.desc?'\n'+t.desc:''),$('div',{class:'dt'},...t.det.filter(x=>x).map(x=>$('div',{},x))))));
  k.push($('div',{class:'lg'},$('span',{},lamp('b'),'稼働/正常'),$('span',{},lamp('b',1),'処理中/実行中'),$('span',{},lamp('y'),'スリープ/遅延'),$('span',{},lamp('r'),'停止/失敗'),$('span',{},lamp('g'),'無効')));
  bd.replaceChildren(...k)}
 fit()}
function fit(){try{const h=document.documentElement.scrollHeight+(outerHeight-innerHeight),mx=(screen.availHeight||900);
  const want=Math.min(h,mx);if(Math.abs(outerHeight-want)>6&&window.opener===null&&matchMedia('(display-mode:browser)').matches===false)resizeTo(outerWidth,want)}catch(e){}}
document.getElementById('hd').addEventListener('click',()=>{COL=!COL;try{localStorage.setItem('gad_col',COL?'1':'0')}catch(e){}render(LAST)});
async function load(){try{render(await api('/api/status'))}catch(e){document.getElementById('hd').textContent='取得失敗: '+e}}
load();setInterval(load,5000);
</script></body></html>
"""

HTML = r"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AIサーバー監視</title>
<style>
:root{--bg:#eef1f5;--card:#fff;--fg:#161a1f;--mut:#667085;--bd:#d6dce4;--ok:#14803f;--okbg:#dcf4e5;--wr:#c24e0a;--wrbg:#fdeee3;--off:#e9ecf1;--bt:#2f6fed;--idbg:#e3ecfd;--slbg:#fff3d1;--sl:#9a6700}
@media (prefers-color-scheme:dark){:root{--bg:#0f1114;--card:#1a1d22;--fg:#eceef1;--mut:#9aa3af;--bd:#323842;--ok:#46d67f;--okbg:#14301e;--wr:#ff9a4d;--wrbg:#3a2412;--off:#252930;--bt:#6c9bff;--idbg:#1c2640;--slbg:#3a3010;--sl:#f2c14e}}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 "Yu Gothic UI",Meiryo,sans-serif;overflow:hidden}
.app{height:100vh;display:grid;grid-template-rows:auto auto minmax(0,1fr);gap:10px;padding:10px 14px}
.top{display:flex;align-items:center;gap:10px 22px;flex-wrap:wrap}
h1{font-size:19px;margin:0;white-space:nowrap}
.cnt{display:flex;gap:6px}
.pill{font-size:13px;font-weight:700;border-radius:999px;padding:3px 12px;white-space:nowrap}
.pill.on{background:var(--okbg);color:var(--ok)}.pill.id{background:var(--idbg);color:var(--bt)}.pill.sl{background:var(--slbg);color:var(--sl)}
.pill.lo{background:var(--okbg);color:var(--ok)}.pill.mid{background:var(--idbg);color:var(--bt)}.pill.hi{background:var(--wrbg);color:var(--wr)}
.vr{flex:1 1 420px;min-width:0;overflow:hidden;white-space:nowrap;display:flex;align-items:center;gap:10px;background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:8px 14px}
.big{font-size:22px;font-weight:800;white-space:nowrap}
.vbar{flex:1;min-width:40px;height:16px;background:var(--off);border-radius:8px;overflow:hidden}.vbar>div{height:100%;background:var(--ok);transition:width .6s}.vbar.hi>div{background:var(--wr)}.vbar.mid>div{background:var(--bt)}
.spark{width:100px;height:34px;display:block;flex:none}
.sl{fill:none;stroke:var(--bt);stroke-width:2;vector-effect:non-scaling-stroke}
.sg{stroke:var(--wr);stroke-width:1;stroke-dasharray:4 4;vector-effect:non-scaling-stroke;opacity:.7}
.nav{display:flex;gap:8px;margin-left:auto}
button{font:inherit;font-size:14px;border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:10px;padding:6px 14px;cursor:pointer}
button:hover{border-color:var(--bt)}
button.go{border-color:var(--ok);color:var(--ok);font-weight:700}button.stop{border-color:var(--wr);color:var(--wr);font-weight:700}
button:disabled{opacity:.35;cursor:default}
.warn{background:var(--wrbg);border:1px solid var(--wr);color:var(--wr);border-radius:10px;padding:5px 12px;font-size:14px}
#warn:empty{display:none}
.main{display:grid;grid-template-columns:minmax(0,2fr) minmax(300px,1fr);gap:12px;min-height:0}
.pane{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:12px 14px;display:flex;flex-direction:column;min-height:0}
.ph{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:8px}
.ph b{font-size:16px}.mut{color:var(--mut);font-size:13px}
.tiles{flex:1;display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));grid-auto-rows:minmax(170px,360px);gap:12px;overflow:auto;min-height:0;padding:6px;align-content:start}
.tile{position:relative;overflow:hidden;border:2px solid var(--bd);border-radius:14px;padding:12px 14px;display:flex;flex-direction:column;gap:4px;cursor:pointer;background:var(--card)}
.tile.busy{border-color:var(--ok);background:var(--okbg);animation:glow 1.8s ease-in-out infinite}
.tile.idle{border-color:var(--bt);background:var(--idbg)}
.tile.sleep{border-color:var(--sl);background:var(--slbg)}
.th{display:flex;align-items:center;gap:8px}.th b{flex:1;font-size:clamp(15px,1.1vw,20px);line-height:1.25}
.ic{font-size:clamp(26px,2.2vw,40px);line-height:1}
.badge{font-size:12px;font-weight:700;border-radius:6px;padding:2px 10px;white-space:nowrap;background:var(--card)}
.badge.on{color:var(--ok)}.badge.id{color:var(--bt)}.badge.sl{color:var(--sl)}.badge.off{color:var(--mut)}
.tm{font-size:clamp(20px,1.6vw,28px);font-weight:800;line-height:1.25;word-break:break-all;margin-top:2px}
.tt{font-size:clamp(15px,1.2vw,21px);flex:1}
.tf{font-size:clamp(12px,.9vw,15px);color:var(--mut)}
.runbar{position:absolute;left:0;right:0;bottom:0;height:5px;background:repeating-linear-gradient(90deg,var(--ok) 0 22px,transparent 22px 44px);background-size:44px 5px;animation:slide .9s linear infinite}
@keyframes slide{to{background-position:44px 0}}
@keyframes glow{50%{box-shadow:0 0 0 4px var(--okbg),0 0 18px 2px var(--ok)}}
@media (prefers-reduced-motion:reduce){.tile.busy,.runbar,.srow.run{animation:none}}
.empty{display:flex;align-items:center;justify-content:center;text-align:center;color:var(--mut);grid-column:1/-1;font-size:16px;white-space:pre-line}
.srow{display:flex;flex-wrap:wrap;gap:2px 8px;align-items:center;padding:7px 8px;border-radius:10px;margin-bottom:6px;background:var(--off);font-size:14px}
.srow b{flex:1 1 150px;min-width:0;word-break:break-all}.srow>span:last-child{min-width:0;overflow-wrap:anywhere;max-width:100%}
.srow.run{background:var(--okbg);animation:glow 1.8s ease-in-out infinite}.srow.bad{background:var(--wrbg);color:var(--wr)}
.sh{font-size:12px;font-weight:700;color:var(--mut);margin:8px 0 5px;letter-spacing:.05em}
.sched{flex:1;overflow:auto;min-height:0}
.dot{width:10px;height:10px;border-radius:50%;background:var(--mut);flex:none}.dot.on{background:var(--ok)}.dot.id{background:var(--bt)}.dot.sl{background:var(--sl)}
dialog{width:min(940px,94vw);max-height:88vh;border:1px solid var(--bd);border-radius:14px;background:var(--card);color:var(--fg);padding:0}
dialog::backdrop{background:rgba(0,0,0,.5)}
.dh{display:flex;justify-content:space-between;align-items:center;padding:12px 16px;border-bottom:1px solid var(--bd);position:sticky;top:0;background:var(--card)}
.dh b{font-size:17px}.db{padding:12px 16px 18px;overflow:auto;max-height:calc(88vh - 56px)}
.tb{width:100%;border-collapse:collapse;font-size:14px}.tb th{text-align:left;font-size:12px;color:var(--mut);padding:4px 8px;white-space:nowrap}
.tb td{padding:8px;border-top:1px solid var(--bd);vertical-align:top}.bad{color:var(--wr);font-weight:700}.sub{font-size:12px;color:var(--mut)}
.btns{display:flex;gap:6px;flex-wrap:wrap}
code{font-size:12px;color:var(--mut);word-break:break-all}
.kv div{padding:2px 0}
#toast{position:fixed;right:14px;bottom:14px;max-width:440px;background:var(--card);border:1px solid var(--bd);border-left:4px solid var(--ok);border-radius:8px;padding:9px 13px;display:none;font-size:13px;box-shadow:0 2px 10px rgba(0,0,0,.3);z-index:9999}
#toast.ng{border-left-color:var(--wr)}
@media (max-width:900px){body{overflow:auto}.app{height:auto}.main{grid-template-columns:1fr}.tiles{overflow:visible}.nav{margin-left:0}}
</style></head><body><div class="app">
<div class="top"><h1>AIサーバー監視</h1><div class="cnt" id="cnt"></div>
<div class="vr" id="gpu"></div>
<div class="nav"><button onclick="openView('servers')">サーバー操作</button><button onclick="openView('sched')">スケジュール全件</button><button onclick="openView('misc')">詳細</button></div></div>
<div id="warn"></div>
<div class="main">
<div class="pane"><div class="ph"><b>動いているサーバー・モデル</b><span class="mut" id="upd"></span></div><div class="tiles" id="tiles"></div></div>
<div class="pane"><div class="ph"><b>スケジュール</b><span class="mut" id="schn"></span></div><div class="sched" id="sch"></div></div>
</div></div>
<dialog id="dlg"><div class="dh"><b id="dt"></b><button onclick="dlg.close()">閉じる</button></div><div class="db" id="dbody"></div></dialog>
<div id="toast"></div>
<script>
const $=(t,a={},...c)=>{const e=document.createElement(t);for(const k in a){if(a[k]==null)continue;if(k==='class')e.className=a[k];else if(k.startsWith('on'))e[k]=a[k];else e.setAttribute(k,a[k])}for(const x of c)e.append(x);return e};
async function api(p,b){const r=await fetch(p,{method:b?'POST':'GET',headers:{'X-Dash':'1','Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});return r.json()}
function toast(m,ok){const t=document.getElementById('toast');t.textContent=m;t.className=ok?'':'ng';t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',6000)}
async function act(p,b,ask){if(ask&&!confirm(ask))return;try{const r=await api(p,b||{});toast(r.msg,r.ok)}catch(e){toast('通信失敗: '+e,false)}setTimeout(load,1200);setTimeout(load,4000)}
function up(now,s){if(!s)return'-';let d=Math.max(0,Math.floor(now-s));const h=Math.floor(d/3600),m=Math.floor(d%3600/60);return h?h+'時間'+m+'分':m?m+'分':d+'秒'}
const gb=mb=>(mb/1024).toFixed(1);
const slp=v=>(v.info_head||'').startsWith('【スリープ中】');
const stOf=v=>slp(v)?'sleep':v.busy?'busy':'idle';
const ST={busy:['処理中','on'],idle:['待機中','id'],sleep:['スリープ中','sl'],off:['停止','off']};
const dlg=document.getElementById('dlg');let VIEW=null,LAST=null;
dlg.addEventListener('close',()=>{VIEW=null});
function icon(v){const k=v.kind||'',g=v.group||'';return k==='comfyui'||g==='comfyui'?'🎨':k==='n8n'?'⚙️':k==='tts'?'🔊':(k==='llama'||k==='ollama'||g==='llm')?'🧠':'🖥️'}
function rel(s){if(!s)return'-';const m=Math.round((new Date(s.replace(' ','T')).getTime()-Date.now())/60000);if(isNaN(m))return s;
 return m<0?'まもなく':m<60?'あと'+m+'分':m<1440?'あと'+Math.floor(m/60)+'時間'+(m%60)+'分':s}
function spark(h,total){const ns='http://www.w3.org/2000/svg',W=240,H=46,s=document.createElementNS(ns,'svg');
 s.setAttribute('viewBox','0 0 '+W+' '+H);s.setAttribute('preserveAspectRatio','none');s.setAttribute('class','spark');
 const g=document.createElementNS(ns,'line');g.setAttribute('x1',0);g.setAttribute('x2',W);g.setAttribute('y1',H*0.1);g.setAttribute('y2',H*0.1);g.setAttribute('class','sg');s.append(g);
 if(h.length>1){const l=document.createElementNS(ns,'polyline');l.setAttribute('points',h.map((u,i)=>(i*W/(h.length-1)).toFixed(1)+','+(H-2-Math.min(1,u/total)*(H-4)).toFixed(1)).join(' '));l.setAttribute('class','sl');s.append(l)}
 return s}
function shown(d){return d.services.filter(v=>v.running&&!v.monitor_only).concat(d.others.filter(v=>v.kind))}
function renderTop(d){
 const g=d.gpu,el=document.getElementById('gpu'),sh=shown(d);
 const n=k=>sh.filter(v=>stOf(v)===k).length;
 document.getElementById('cnt').replaceChildren($('span',{class:'pill on'},'処理中 '+n('busy')),$('span',{class:'pill id'},'待機 '+n('idle')),$('span',{class:'pill sl'},'スリープ '+n('sleep')));
 if(!g){el.replaceChildren($('span',{class:'mut'},'GPU情報なし（nvidia-smiが見つかりません）'));return}
 const p=g.used/g.total*100,lv=p>90?'hi':p>75?'mid':'lo',lab=p>90?'逼迫':p>75?'高め':'余裕あり';
 el.replaceChildren($('span',{class:'mut'},'VRAM'),$('span',{class:'big'},gb(g.used)+' / '+gb(g.total)+' GB'),$('span',{class:'pill '+lv},p.toFixed(0)+'% '+lab),
  $('div',{class:'vbar '+lv},$('div',{style:'width:'+p+'%'})),$('span',{class:'mut'},'GPU '+g.util+'%'),
  ...((d.vram_hist||[]).length>1?[spark(d.vram_hist,g.total)]:[]))}
function tile(v){
 const s=stOf(v),sl=s==='sleep',m=v.model||(v.info_head||'').replace('【スリープ中】','')||'モデル情報なし';
 const t=$('div',{class:'tile '+s,tabindex:'0',title:'クリックで詳細',onclick:()=>openView('one',v.id||('pid'+v.pid))},
  $('div',{class:'th'},$('span',{class:'ic'},icon(v)),$('b',{},v.name),$('span',{class:'badge '+ST[s][1]},ST[s][0])),
  $('div',{class:'tm'},m),
  $('div',{class:'tt'},v.task||(sl?'モデル未ロード（次のリクエストで自動ロード）':'処理なし')),
  $('div',{class:'tf'},':'+(v.port||(v.ports&&v.ports[0])||'-')+(v.gpu_util?'　GPU '+v.gpu_util+'%':'')+(v.proc?'　稼働 '+up(LAST.now,v.proc.started):'')));
 if(s==='busy')t.append($('div',{class:'runbar'}));return t}
function renderTiles(d){
 const o={busy:0,idle:1,sleep:2},sh=shown(d).sort((a,b)=>o[stOf(a)]-o[stOf(b)]);
 document.getElementById('upd').textContent='更新 '+new Date(d.now*1000).toLocaleTimeString();
 document.getElementById('tiles').replaceChildren(...(sh.length?sh.map(tile):[$('div',{class:'empty'},'動いているサーバーはありません\n「サーバー操作」から起動できます')]))}
function renderSched(d){
 const el=document.getElementById('sch'),k=[],S=d.sched||[];
 if(!d.sched_ready){el.replaceChildren($('div',{class:'mut'},'取得中…'));return}
 if(d.sched===null){el.replaceChildren($('div',{class:'mut'},'Windowsタスクスケジューラを取得できません（Windows以外、またはPowerShell失敗）'));return}
 const run=S.filter(t=>t.state==='Running'),bad=S.filter(t=>t.bad&&t.state!=='Disabled'&&t.state!=='Running');
 const nx=S.filter(t=>t.state!=='Running'&&t.state!=='Disabled'&&t.next).sort((a,b)=>a.next<b.next?-1:1).slice(0,5);
 document.getElementById('schn').textContent='実行中 '+run.length+' ／ 失敗 '+bad.length;
 if(run.length){k.push($('div',{class:'sh'},'実行中'));run.forEach(t=>k.push($('div',{class:'srow run'},$('span',{class:'dot on'}),$('b',{},t.name),$('span',{class:'mut'},t.last?'前回開始 '+t.last.slice(11):''))))}
 if(bad.length){k.push($('div',{class:'sh'},'前回失敗'));bad.forEach(t=>k.push($('div',{class:'srow bad'},$('b',{},t.name),$('span',{},t.result))))}
 k.push($('div',{class:'sh'},'次に動く'));
 if(nx.length)nx.forEach(t=>k.push($('div',{class:'srow'},$('span',{class:'dot id'}),$('b',{},t.name),$('span',{},rel(t.next)))));else k.push($('div',{class:'mut'},'予定なし'));
 d.services.concat(d.others).filter(v=>(v.schedules||[]).length).forEach(v=>{k.push($('div',{class:'sh'},v.name+' 定期実行'));
  v.schedules.forEach(w=>k.push($('div',{class:'srow'+(w.status==='error'||w.status==='crashed'?' bad':'')},$('b',{},w.name),$('span',{},w.status))))});
 el.replaceChildren(...k)}
function btns(v){const run=v.running,b=$('div',{class:'btns'});
 if(v.monitor_only){b.append($('span',{class:'mut'},'監視のみ'));return b}
 if(v.id===undefined){if(v.ports&&v.ports.length)b.append($('button',{onclick:()=>{const n=prompt('管理に追加します。表示名',v.name);if(n!==null)act('/api/add',{pid:v.pid,port:v.ports[0],name:n})}},'管理に追加'));return b}
 b.append($('button',{class:'go',disabled:(run||!v.can_start)?'':null,title:v.can_start?'':'起動コマンド未登録（一度起動して「起動コマンドを登録」）',onclick:()=>act('/api/start/'+v.id)},'起動'));
 b.append($('button',{class:'stop',disabled:run?null:'',onclick:()=>act('/api/stop/'+v.id,{},v.name+' を停止します。よろしいですか？'+(v.kind==='llama'?'\n（自動復帰ジョブにより、数分〜夜間に再起動される場合があります）':''))},'停止'));
 if(run&&!v.verified)b.append($('button',{onclick:()=>act('/api/learn/'+v.id,{},'現在の起動コマンドを「起動」ボタン用に登録します。よろしいですか？')},'起動コマンドを登録'));
 if(!run&&!v.can_start)b.append($('span',{class:'mut'},'起動コマンド未登録'));return b}
function viewServers(d){const tb=$('table',{class:'tb'},$('tr',{},...['状態','サーバー','モデル','操作'].map(x=>$('th',{},x))));
 d.services.forEach(v=>{const s=v.running?(v.monitor_only?['稼働','id']:ST[stOf(v)]):ST.off;
  tb.append($('tr',{},$('td',{},$('span',{class:'badge '+s[1],style:'border:1px solid var(--bd)'},s[0])),$('td',{},$('b',{},v.name),$('div',{class:'sub'},':'+(v.port||'-'))),$('td',{},v.running?(v.model||v.info_head||'-'):'-'),$('td',{},btns(v))))});
 return [tb]}
function viewSched(d){const S=d.sched||[],k=[];
 if(!d.sched_ready)return[$('div',{class:'mut'},'取得中…')];
 if(d.sched===null)return[$('div',{class:'mut'},'Windowsタスクスケジューラを取得できません')];
 const tb=$('table',{class:'tb'},$('tr',{},...['状態','タスク','次回','前回','前回の結果'].map(x=>$('th',{},x))));
 S.forEach(t=>{const st=t.state==='Running'?['実行中','on']:t.state==='Disabled'?['無効','off']:['待機','id'];
  tb.append($('tr',{},$('td',{},$('span',{class:'badge '+st[1],style:'border:1px solid var(--bd)'},st[0])),$('td',{},$('b',{},t.name),$('div',{class:'sub'},t.action)),$('td',{},t.next||'-'),$('td',{},t.last||'-'),$('td',{class:t.bad&&t.state!=='Disabled'?'bad':''},t.result)))});
 k.push(tb);
 d.services.concat(d.others).filter(v=>(v.schedules||[]).length).forEach(v=>{const t2=$('table',{class:'tb'},$('tr',{},...['ワークフロー','直近の実行','結果'].map(x=>$('th',{},x))));
  v.schedules.forEach(w=>t2.append($('tr',{},$('td',{},$('b',{},w.name)),$('td',{},w.last||'-'),$('td',{class:w.status==='error'||w.status==='crashed'?'bad':''},w.status))));
  k.push($('div',{class:'sh'},v.name+'：定期実行ワークフロー'),t2)});
 k.push($('div',{class:'mut',style:'margin-top:10px'},'Hermes のcronは <HERMES_HOME>/cron/jobs.json から読み取り専用で取得しています（config.yaml は読みません）。'));return k}
function viewMisc(d){const k=[];
 k.push($('div',{class:'sh'},'モデル・状態の詳細'));
 d.services.concat(d.others).filter(v=>v.info&&v.info.length).forEach(v=>k.push($('div',{class:'kv'},$('b',{},v.name),...v.info.map(x=>$('div',{},'　'+x)))));
 k.push($('div',{class:'sh'},'登録外で動いているもの（'+d.others.length+'件）'));
 d.others.forEach(v=>k.push($('div',{class:'srow'},$('b',{},v.name+(v.ports.length?'　:'+v.ports.join(','):'')+'　PID '+v.pid+(v.exposed?'　⚠外部公開':'')),btns(v))));
 k.push($('div',{class:'sh'},'Docker'));
 const dk=d.docker||[];if(!dk.length)k.push($('div',{class:'mut'},'コンテナなし（またはDocker未導入）'));
 dk.forEach(c=>k.push($('div',{},(c.Names||'')+'　'+(c.Image||'')+'　'+(c.Ports||'')+'　'+(c.Status||''))));return k}
function viewOne(d){const v=d.services.concat(d.others).find(x=>(x.id||('pid'+x.pid))===VIEW.id);
 if(!v)return[$('div',{class:'mut'},'見つかりません（停止した可能性があります）')];
 const k=[$('div',{class:'kv'},$('div',{},'ポート: '+(v.port||(v.ports||[]).join(',')||'-')+'　PID: '+(v.pid||'-')+(v.proc?'　稼働: '+up(d.now,v.proc.started)+'　メモリ: '+v.proc.mem_mb+'MB':'')),
  $('div',{},'モデル: '+(v.model||v.info_head||'-')),$('div',{},'処理: '+(v.task||'なし')),(v.note?$('div',{class:'mut'},v.note):''),
  (v.proc&&v.proc.cmd&&v.proc.cmd.length?$('div',{},$('code',{},v.proc.cmd.join(' ').slice(0,300))):''))];
 if(v.info&&v.info.length){k.push($('div',{class:'sh'},'詳細'));v.info.forEach(x=>k.push($('div',{},x)))}
 k.push($('div',{class:'sh'},'操作'),btns(v));return k}
const TITLES={servers:'サーバー操作（起動・停止）',sched:'スケジュールタスク 全件',misc:'詳細・登録外・Docker',one:'サーバー詳細'};
function paintDlg(d){if(!VIEW||!dlg.open)return;document.getElementById('dt').textContent=TITLES[VIEW.t];
 document.getElementById('dbody').replaceChildren(...({servers:viewServers,sched:viewSched,misc:viewMisc,one:viewOne})[VIEW.t](d))}
function openView(t,id){VIEW={t,id};if(!dlg.open)dlg.showModal();paintDlg(LAST)}
function render(d){LAST=d;
 const wr=d.warnings.slice(),bs=(d.sched||[]).filter(t=>t.bad&&t.state!=='Disabled'&&t.state!=='Running').map(t=>t.name);
 if(bs.length)wr.push('スケジュールタスクの前回結果が失敗: '+bs.join(' / '));
 document.getElementById('warn').replaceChildren(...wr.map(x=>$('div',{class:'warn'},'⚠ '+x)));
 renderTop(d);renderTiles(d);renderSched(d);paintDlg(d)}
async function load(){try{render(await api('/api/status'))}catch(e){document.getElementById('upd').textContent='取得失敗: '+e}}
load();setInterval(load,5000);
</script></body></html>"""

if __name__ == "__main__":
    threading.Thread(target=gpu_proc_loop, daemon=True).start()
    threading.Thread(target=sched_loop, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), H)
    print("監視ダッシュボード起動: http://%s:%d/  (終了: Ctrl+C)" % (HOST, PORT))
    if "--open" in sys.argv:
        threading.Timer(1.0, lambda: open_gadget("http://%s:%d/" % (HOST, PORT))).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
