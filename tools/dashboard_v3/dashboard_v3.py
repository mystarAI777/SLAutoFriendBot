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
            "$a=($_.Actions|ForEach-Object{'{0} {1}' -f $_.Execute,$_.Arguments}) -join ' ';"
            "[pscustomobject]@{n=$_.TaskName;s=[string]$_.State;a=$a;"
            "l=$(if($i.LastRunTime){$i.LastRunTime.ToString('s')});"
            "x=$(if($i.NextRunTime){$i.NextRunTime.ToString('s')});r=[int64]$i.LastTaskResult}}|"
            "ConvertTo-Json -Compress")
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
        res.append({"name": nm, "state": str(x.get("s") or ""), "last": last,
                    "next": str(x.get("x") or "").replace("T", " ")[:16],
                    "result": RES_LABEL.get(r, "失敗（コード %s）" % r),
                    "bad": r not in RES_LABEL, "action": str(x.get("a") or "")[:120]})
    return sorted(res, key=lambda t: (t["state"] != "Running", t["next"] or "~"))


def sched_loop():
    while True:
        r = None
        if IS_WIN:
            try:
                o = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", SCHED_PS],
                                   capture_output=True, encoding="utf-8", errors="replace",
                                   timeout=60, creationflags=NOWIN).stdout
                r = parse_sched(o)
            except Exception:
                r = None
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


HTML = r"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AIサーバー監視</title>
<style>
:root{--bg:#f3f5f8;--card:#fff;--fg:#1a1d21;--mut:#667085;--bd:#d9dee5;--ok:#168a4a;--okbg:#e3f5ea;--wr:#c24e0a;--wrbg:#fdeee3;--off:#eceff3;--bt:#2f6fed;--idbg:#e8effd}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--card:#1b1e23;--fg:#e8eaed;--mut:#9aa3af;--bd:#333943;--ok:#3ecf7c;--okbg:#17321f;--wr:#ff9a4d;--wrbg:#3a2412;--off:#262a31;--bt:#6c9bff;--idbg:#1d2740}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 "Yu Gothic UI",Meiryo,sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:14px 16px 40px}
.hd{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:6px}
h1{font-size:20px;margin:0}h2{font-size:14px;margin:22px 0 8px;color:var(--mut);font-weight:600;letter-spacing:.04em}
.mut{color:var(--mut);font-size:13px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:14px 16px}
.warn{background:var(--wrbg);border:1px solid var(--wr);color:var(--wr);border-radius:10px;padding:8px 12px;margin:10px 0;font-size:14px}
.gh{display:flex;align-items:baseline;flex-wrap:wrap;gap:10px 16px}
.big{font-size:30px;font-weight:700;letter-spacing:-.01em}
.pill{font-size:13px;font-weight:600;border-radius:999px;padding:2px 12px}
.pill.lo{background:var(--okbg);color:var(--ok)}.pill.mid{background:var(--idbg);color:var(--bt)}.pill.hi{background:var(--wrbg);color:var(--wr)}
.bar{height:14px;background:var(--off);border-radius:7px;overflow:hidden;margin:10px 0 4px}.bar>div{height:100%;background:var(--ok)}.bar.hi>div{background:var(--wr)}
.spark{width:100%;height:46px;margin-top:10px;display:block}
.sl{fill:none;stroke:var(--bt);stroke-width:2;vector-effect:non-scaling-stroke}
.sg{stroke:var(--wr);stroke-width:1;stroke-dasharray:4 4;vector-effect:non-scaling-stroke;opacity:.7}
.arow{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline;padding:8px 0;border-bottom:1px solid var(--bd)}
.arow .mut{word-break:break-all}
.arow:last-of-type{border-bottom:0}
.atask{width:100%;font-size:14px;padding-left:2px}
.idle{margin-top:8px}
.badge{font-size:12px;font-weight:600;border-radius:6px;padding:1px 9px;white-space:nowrap}
.badge.on{background:var(--okbg);color:var(--ok)}.badge.id{background:var(--idbg);color:var(--bt)}
.badge.sl{background:var(--wrbg);color:var(--wr)}.badge.off{background:var(--off);color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:12px}
.sv{background:var(--card);border:1px solid var(--bd);border-left:6px solid var(--bt);border-radius:12px;padding:12px 14px;display:flex;flex-direction:column;gap:5px}
.sv.off{opacity:.62}
.svh{display:flex;justify-content:space-between;align-items:center;gap:8px}
.mdl{font-size:15px;font-weight:600;word-break:break-all}
.tsk{font-size:14px}
.st{display:flex;gap:16px;font-size:13px;color:var(--mut)}
.st b{color:var(--fg)}
.tag{font-size:11px;border:1px solid var(--wr);color:var(--wr);border-radius:4px;padding:0 5px;margin-left:6px}
.btns{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px}
button{font:inherit;font-size:13px;border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:8px;padding:4px 14px;cursor:pointer}
button.go{border-color:var(--ok);color:var(--ok);font-weight:600}button.stop{border-color:var(--wr);color:var(--wr);font-weight:600}
button:disabled{opacity:.35;cursor:default}
details{margin-top:18px;font-size:13px;color:var(--mut)}summary{cursor:pointer;font-size:14px}
#det div,#oth div{padding:2px 0}
#toast{position:fixed;right:14px;bottom:14px;max-width:440px;background:var(--card);border:1px solid var(--bd);border-left:4px solid var(--ok);border-radius:8px;padding:9px 13px;display:none;font-size:13px;box-shadow:0 2px 10px rgba(0,0,0,.25)}
#toast.ng{border-left-color:var(--wr)}
.tw{overflow-x:auto}.tb{width:100%;border-collapse:collapse;font-size:14px}.tb th{text-align:left;font-size:12px;color:var(--mut);font-weight:600;padding:4px 8px;white-space:nowrap}
.tb td{padding:7px 8px;border-top:1px solid var(--bd);vertical-align:top}.bad{color:var(--wr);font-weight:600}.sub{font-size:12px;color:var(--mut);font-weight:400}
.sh{font-size:13px;font-weight:600;color:var(--mut);margin:12px 0 2px}
code{font-size:11px;color:var(--mut);word-break:break-all}
</style></head><body><div class="wrap">
<div class="hd"><h1>AIサーバー監視</h1><span class="mut" id="upd">読み込み中…</span></div>
<div id="warn"></div>
<h2>GPU / VRAM</h2><div class="card" id="gpu"></div>
<h2>いま実行中</h2><div class="card" id="act"></div>
<h2>スケジュールタスク（自動実行）</h2><div class="card" id="sch"></div>
<div id="svc"></div>
<details><summary id="dsum">モデル・状態の詳細</summary><div id="det"></div></details>
<details><summary id="osum">登録外</summary><div id="oth"></div></details>
</div><div id="toast"></div>
<script>
const $=(t,a={},...c)=>{const e=document.createElement(t);for(const k in a){if(a[k]==null)continue;if(k==='class')e.className=a[k];else if(k.startsWith('on'))e[k]=a[k];else e.setAttribute(k,a[k])}for(const x of c)e.append(x);return e};
async function api(p,b){const r=await fetch(p,{method:b?'POST':'GET',headers:{'X-Dash':'1','Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});return r.json()}
function toast(m,ok){const t=document.getElementById('toast');t.textContent=m;t.className=ok?'':'ng';t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',6000)}
async function act(p,b,ask){if(ask&&!confirm(ask))return;try{const r=await api(p,b||{});toast(r.msg,r.ok)}catch(e){toast('通信失敗: '+e,false)}setTimeout(load,1200);setTimeout(load,4000)}
function up(now,s){if(!s)return'-';let d=Math.max(0,Math.floor(now-s));const h=Math.floor(d/3600),m=Math.floor(d%3600/60);return h?h+'時間'+m+'分':m?m+'分':d+'秒'}
const PAL=['#2f6fed','#1a9d55','#d9822b','#8e44ad','#16a2b8','#d6336c','#b8a000','#5c7080'];
const GROUPS=[['comfyui','画像生成（ComfyUI）'],['llm','ローカルAI（LLM）'],['tool','ツール・その他']];
const gb=mb=>(mb/1024).toFixed(1);
let COL={};
const slp=v=>(v.info_head||'').startsWith('【スリープ中】');
function spark(h,total){
 const ns='http://www.w3.org/2000/svg',W=240,H=46,s=document.createElementNS(ns,'svg');
 s.setAttribute('viewBox','0 0 '+W+' '+H);s.setAttribute('preserveAspectRatio','none');s.setAttribute('class','spark');
 const g=document.createElementNS(ns,'line');g.setAttribute('x1',0);g.setAttribute('x2',W);g.setAttribute('y1',H*0.1);g.setAttribute('y2',H*0.1);g.setAttribute('class','sg');s.append(g);
 if(h.length>1){const l=document.createElementNS(ns,'polyline');
  l.setAttribute('points',h.map((u,i)=>(i*W/(h.length-1)).toFixed(1)+','+(H-2-Math.min(1,u/total)*(H-4)).toFixed(1)).join(' '));
  l.setAttribute('class','sl');s.append(l)}
 return s}
function renderGpu(d){
 const el=document.getElementById('gpu'),g=d.gpu;
 if(!g){el.replaceChildren($('div',{class:'mut'},'GPU情報を取得できません（nvidia-smiが見つかりません）'));return}
 const p=g.used/g.total*100,lv=p>90?'hi':p>75?'mid':'lo',lab=p>90?'逼迫':p>75?'高め':'余裕あり';
 const kids=[
  $('div',{class:'gh'},$('span',{class:'big'},gb(g.used)+' / '+gb(g.total)+' GB'),$('span',{class:'pill '+lv},'VRAM '+p.toFixed(0)+'%　'+lab),$('span',{class:'mut'},g.name+'　GPU使用率 '+g.util+'%')),
  $('div',{class:'bar'+(p>90?' hi':'')},$('div',{style:'width:'+p+'%'}))];
 if((d.vram_hist||[]).length>1){kids.push(spark(d.vram_hist,g.total));kids.push($('div',{class:'mut'},'VRAM使用量の推移（直近約10分・点線=90%）'))}
 el.replaceChildren(...kids)}
function renderAct(d){
 const el=document.getElementById('act'),all=d.services.concat(d.others);
 const rows=all.filter(v=>v.busy).map(v=>$('div',{class:'arow'},$('span',{class:'badge on'},'実行中'),$('b',{},v.name),
  $('span',{class:'mut'},(v.model||'')?'モデル: '+v.model:''),$('div',{class:'atask'},v.task||'')));
 const sr=(d.sched||[]).filter(t=>t.state==='Running').map(t=>$('div',{class:'arow'},$('span',{class:'badge on'},'スケジュール実行中'),$('b',{},t.name),$('span',{class:'mut'},t.action),$('div',{class:'atask'},'前回開始 '+(t.last||'-'))));
 const idle=d.services.filter(v=>v.running&&!v.busy&&!v.monitor_only);
 const kids=rows.concat(sr);if(!kids.length)kids.push($('div',{},'いま処理中のサーバー・スケジュールタスクはありません'));
 if(idle.length)kids.push($('div',{class:'mut idle'},'待機中: '+idle.map(v=>v.name+(slp(v)?'（スリープ）':'')).join(' ／ ')));
 el.replaceChildren(...kids)}
function renderSch(d){
 const el=document.getElementById('sch'),kids=[];
 if(!d.sched_ready)kids.push($('div',{class:'mut'},'Windowsタスクスケジューラを取得中…'));
 else if(d.sched===null)kids.push($('div',{class:'mut'},'Windowsタスクスケジューラの情報を取得できません（Windows以外、またはPowerShellの実行に失敗）'));
 else if(!d.sched.length)kids.push($('div',{class:'mut'},'対象のタスクがありません（環境変数 DASH_TASKS=タスク名,… で追加できます）'));
 else{
  const tb=$('table',{class:'tb'},$('tr',{},...['状態','タスク','次回','前回','前回の結果'].map(x=>$('th',{},x))));
  d.sched.forEach(t=>{const st=t.state==='Running'?['実行中','on']:t.state==='Disabled'?['無効','off']:['待機','id'];
   tb.append($('tr',{},$('td',{},$('span',{class:'badge '+st[1]},st[0])),$('td',{},$('b',{},t.name),$('div',{class:'sub'},t.action)),$('td',{},t.next||'-'),$('td',{},t.last||'-'),$('td',{class:t.bad&&t.state!=='Disabled'?'bad':''},t.result)))});
  kids.push($('div',{class:'sh'},'Windows タスクスケジューラ'),$('div',{class:'tw'},tb))}
 d.services.concat(d.others).filter(v=>(v.schedules||[]).length).forEach(v=>{
  const tb=$('table',{class:'tb'},$('tr',{},...['ワークフロー','直近の実行','結果'].map(x=>$('th',{},x))));
  v.schedules.forEach(w=>tb.append($('tr',{},$('td',{},$('b',{},w.name)),$('td',{},w.last||'-'),$('td',{class:w.status==='error'||w.status==='crashed'?'bad':''},w.status))));
  kids.push($('div',{class:'sh'},v.name+'：定期実行ワークフロー'),$('div',{class:'tw'},tb))});
 kids.push($('div',{class:'mut',style:'margin-top:10px'},'Hermesのcron（llama-qwythos-ensure 等）は、一覧の取得方法が未確認のため未対応です。'));
 el.replaceChildren(...kids)}
function card(v,i,d){
 const run=v.running,sl=slp(v),pr=v.proc;
 const st=!run?['停止','off']:sl?['スリープ中','sl']:v.busy?['処理中','on']:['待機中','id'];
 const nm=$('b',{},v.name);if(v.exposed)nm.append($('span',{class:'tag'},'外部公開'));if(v.heavy)nm.append($('span',{class:'tag'},'大型'));
 const c=$('div',{class:'sv'+(run?'':' off'),style:'border-left-color:'+(COL[v.id]||'var(--bd)')});
 c.append($('div',{class:'svh'},nm,$('span',{class:'badge '+st[1]},st[0])));
 c.append($('div',{class:'mut'},':'+(v.port||'-')+(v.pid?'　PID '+v.pid:'')+(pr?'　稼働 '+up(d.now,pr.started):'')));
 if(run&&!v.monitor_only){
  const m=v.model||(sl?'':v.info_head)||'';
  c.append($('div',{class:'mdl'},m?'モデル: '+m:'モデル情報なし'));
  c.append($('div',{class:'tsk'},v.task||(sl?'モデル未ロード（次のリクエストで自動ロード）':'処理なし')));
  c.append($('div',{class:'st'},$('span',{},'GPU ',$('b',{},v.gpu_util?v.gpu_util+'%':'-')),$('span',{},'RAM ',$('b',{},pr?pr.mem_mb+' MB':'-'))))}
 const b=$('div',{class:'btns'});
 if(v.monitor_only){b.append($('span',{class:'mut'},'監視のみ'))}else{
  b.append($('button',{class:'go',disabled:(run||!v.can_start)?'':null,title:v.can_start?'':'起動コマンド未登録（一度起動して「起動コマンドを登録」）',onclick:()=>act('/api/start/'+v.id)},'起動'));
  b.append($('button',{class:'stop',disabled:run?null:'',onclick:()=>act('/api/stop/'+v.id,{},v.name+' を停止します。よろしいですか？'+(v.kind==='llama'?'\n（自動復帰ジョブにより、数分〜夜間に再起動される場合があります）':''))},'停止'));
  if(run&&!v.verified)b.append($('button',{onclick:()=>act('/api/learn/'+v.id,{},'現在の起動コマンドを「起動」ボタン用に登録します。よろしいですか？')},'起動コマンドを登録'));
  if(!run&&!v.can_start)b.append($('span',{class:'mut'},'起動コマンド未登録'))}
 c.append(b);return c}
function renderSvc(d){
 const el=document.getElementById('svc'),kids=[];
 GROUPS.forEach(([g,title])=>{
  const list=d.services.map((v,i)=>[v,i]).filter(([v])=>(GROUPS.some(x=>x[0]===v.group)?v.group:'tool')===g);
  if(!list.length)return;
  kids.push($('h2',{},title),$('div',{class:'grid'},...list.map(([v,i])=>card(v,i,d))))});
 el.replaceChildren(...kids)}
function renderDet(d){
 const dt=document.getElementById('det');dt.replaceChildren();
 d.services.concat(d.others).filter(v=>v.info&&v.info.length).forEach(v=>dt.append($('div',{},$('b',{style:'color:var(--fg)'},v.name),...v.info.map(x=>$('div',{},'　'+x)))));
 (d.docker||[]).forEach(c=>dt.append($('div',{},'Docker: '+(c.Names||'')+'　'+(c.Image||'')+'　'+(c.Ports||'')+'　'+(c.Status||''))));
 document.getElementById('osum').textContent='登録外 '+d.others.length+'件';
 document.getElementById('oth').replaceChildren(...d.others.map(v=>$('div',{},v.name+'　'+(v.ports.length?':'+v.ports.join(','):'')+'　PID '+v.pid+(v.exposed?'　⚠外部公開':'')+(v.info_head?'　'+v.info_head:'')+'　',v.ports.length?$('button',{onclick:()=>{const n=prompt('管理に追加します。表示名',v.name);if(n!==null)act('/api/add',{pid:v.pid,port:v.ports[0],name:n})}},'管理に追加'):'')))}
function render(d){
 document.getElementById('upd').textContent='更新 '+new Date(d.now*1000).toLocaleTimeString()+'（5秒ごとに自動更新）';
 const wr=d.warnings.slice(),bs=(d.sched||[]).filter(t=>t.bad&&t.state!=='Disabled').map(t=>t.name);
 if(bs.length)wr.push('スケジュールタスクの前回結果が失敗: '+bs.join(' / '));
 document.getElementById('warn').replaceChildren(...wr.map(x=>$('div',{class:'warn'},'⚠ '+x)));
 let k=0;COL={};d.services.forEach(v=>{if(v.running&&!v.monitor_only)COL[v.id]=PAL[k++%PAL.length]});
 renderGpu(d);renderAct(d);renderSch(d);renderSvc(d);renderDet(d)}
async function load(){try{render(await api('/api/status'))}catch(e){document.getElementById('upd').textContent='取得失敗: '+e}}
load();setInterval(load,5000);
</script></body></html>"""

if __name__ == "__main__":
    threading.Thread(target=gpu_proc_loop, daemon=True).start()
    threading.Thread(target=sched_loop, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), H)
    print("監視ダッシュボード起動: http://%s:%d/  (終了: Ctrl+C)" % (HOST, PORT))
    if "--open" in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open("http://%s:%d/" % (HOST, PORT))).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
