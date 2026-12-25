"""Boundary-only guest telemetry for existing O trials. No service actions.
Never read/store cmdline, environ, process names, users or cgroup path names.
"""
from pathlib import Path, PurePosixPath
import collections, datetime, hashlib, json, math, os, re, signal, time

MAX_SNAPSHOT_NS=2_000_000_000
MAX_PROCESSES=768
OPTIONAL_SCAN_NS=1_500_000_000
MAX_SNAPSHOT_BYTES=512*1024
CPU_KEYS=("cpu", "cpu0", "cpu1", "cpu2", "cpu3")
COUNTERS=("user","nice","system","idle","iowait","irq","softirq","steal")

def need(ok,msg):
    if not ok: raise ValueError(msg)
def digest(data):return hashlib.sha256(data).hexdigest()
def utc():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def stamp(x):
    t=datetime.datetime.fromisoformat(x)
    need(t.tzinfo==datetime.timezone.utc and t.isoformat()==x,"invalid host snapshot UTC")
    return t
def integer(x):return type(x) is int and x>=0
def hexhash(x):return type(x) is str and re.fullmatch(r"[0-9a-f]{64}",x) is not None

def cpu_stat(text):
    out={}
    for line in text.splitlines():
        parts=line.split()
        if parts and parts[0] in CPU_KEYS:
            need(parts[0] not in out and len(parts)>=9,"incomplete/duplicate CPU stat")
            out[parts[0]]=[int(v) for v in parts[1:9]]
    need(set(out)==set(CPU_KEYS) and all(len(v)==8 and all(integer(i) for i in v) for v in out.values()),"missing 4-CPU stat")
    return out

def psi_stat(text):
    out={}
    for line in text.splitlines():
        p=line.split();need(len(p)==5 and p[0] in ("some","full") and p[0] not in out,"PSI shape")
        raw=dict(v.split("=",1) for v in p[1:]);need(set(raw)=={"avg10","avg60","avg300","total"},"PSI fields")
        vals={k:float(raw[k]) for k in ("avg10","avg60","avg300")};vals["total"]=int(raw["total"])
        need(all(math.isfinite(vals[k]) and 0<=vals[k]<=100 for k in ("avg10","avg60","avg300")) and integer(vals["total"]),"PSI values")
        out[p[0]]=vals
    need("some" in out,"PSI some missing")
    return out

def process_stat(raw):
    # Linux stat's comm may contain spaces or ')'. Never retain that field.
    close=raw.rfind(b")");need(close>0,"process stat comm boundary")
    prefix=raw[:raw.find(b" (")];parts=raw[close+1:].split()
    need(len(parts)>=20,"process stat truncated")
    out=dict(pid=int(prefix),state=parts[0].decode("ascii"),session=int(parts[3]),user_ticks=int(parts[11]),system_ticks=int(parts[12]),nice=int(parts[16]),start_ticks=int(parts[19]))
    need(out["pid"]>0 and len(out["state"])==1 and -20<=out["nice"]<=19 and all(integer(out[k]) for k in ("session","user_ticks","system_ticks","start_ticks")),"process stat values")
    return out

def process_schedstat(raw):
    vals=[int(v) for v in raw.split()]
    need(len(vals)==3 and all(integer(v) for v in vals),"schedstat fields")
    return vals

def proc_scan(proc,own_session,own_uid,own_pid,optional_deadline_ns):
    # Read the mandatory collector itself first. Remaining background census
    # is diagnostic-only and may be truncated by time/size with explicit gaps.
    dirs=sorted((p for p in proc.iterdir() if p.name.isdigit()),key=lambda p:(p.name!=str(own_pid),p.name))
    need(bool(dirs) and dirs[0].name==str(own_pid),"own collector not present in proc census")
    capped=max(0,len(dirs)-MAX_PROCESSES);selected=dirs[:MAX_PROCESSES]
    records={};gone=denied=unreadable_id=missing_sched=missing_cgroup=skipped_budget=0
    for p in selected:
        if p.name!=str(own_pid) and time.monotonic_ns()>=optional_deadline_ns:
            skipped_budget+=1;continue
        try:info=process_stat((p/"stat").read_bytes());uid=p.stat().st_uid
        except (FileNotFoundError,ProcessLookupError):gone+=1;continue
        except PermissionError:denied+=1;continue
        except ValueError:unreadable_id+=1;continue
        # UID classification only, never record exact non-owner UID.
        if info["pid"]!=int(p.name):unreadable_id+=1;continue
        kind="own_session" if info["session"]==own_session and uid==own_uid else ("ambient_same_uid" if uid==own_uid else "ambient_uid10001" if uid==10001 else "ambient_other_uid")
        ident=digest((str(info["pid"])+":"+str(info["start_ticks"])+":"+str(uid)).encode("ascii"))
        item={k:info[k] for k in ("state","user_ticks","system_ticks","nice","start_ticks")};item["class"]=kind
        try:item["schedstat"]=process_schedstat((p/"schedstat").read_bytes())
        except (OSError,ValueError):item["schedstat"]=None;missing_sched+=1
        try:item["cgroup_sha256"]=digest((p/"cgroup").read_bytes())
        except OSError:item["cgroup_sha256"]=None;missing_cgroup+=1
        # Recheck PID start time after optional reads; discard raced/reused identity.
        try:
            if process_stat((p/"stat").read_bytes())["start_ticks"]!=info["start_ticks"] or p.stat().st_uid!=uid:unreadable_id+=1;continue
        except (FileNotFoundError,ProcessLookupError):gone+=1;continue
        except PermissionError:denied+=1;continue
        except ValueError:unreadable_id+=1;continue
        need(ident not in records,"duplicate process identity");records[ident]=item
    return dict(visible=len(dirs),readable=len(records),gone=gone,denied=denied,raced=unreadable_id,
                missing_schedstat=missing_sched,missing_cgroup=missing_cgroup,skipped_cap=capped,skipped_budget=skipped_budget,records=records)

def optional_text(p):
    try:return p.read_text().strip()
    except (FileNotFoundError,PermissionError,NotADirectoryError):return None

def cpus_exact(raw):
    need(type(raw) is str and raw,"missing cpuset")
    cpus=set()
    for part in raw.split(","):
        bounds=part.split("-")
        need(len(bounds) in (1,2) and all(v.isdigit() for v in bounds),"malformed cpuset")
        lo,hi=int(bounds[0]),int(bounds[-1]);need(0<=lo<=hi<=3,"cpuset not locked four CPUs")
        cpus.update(range(lo,hi+1))
    need(cpus=={0,1,2,3},"cpuset not locked four CPUs")

def cgroup_policy(cg):
    """Leaf→root policy only, permits a different SSH session path per phase."""
    return [{k:level[k] for k in ("controllers","subtree_control","cpu_max","cpuset","memory_max","memory_high")} for level in cg["levels"]]

def cgroup_identity(cg):
    return dict(identity_sha256=cg["identity_sha256"],paths=[v["path_sha256"] for v in cg["levels"]],policy=cgroup_policy(cg))

def validate_cgroup(cg):
    need(set(cg)=={"identity_sha256","levels"} and hexhash(cg["identity_sha256"]) and bool(cg["levels"]),"owner cgroup missing")
    root_to_leaf=list(reversed(cg["levels"]));paths=set()
    for i,k in enumerate(root_to_leaf):
        need(set(k)=={"path_sha256","cpu_stat","cpu_max","cpuset","memory_max","memory_high","controllers","subtree_control"} and hexhash(k["path_sha256"]) and k["path_sha256"] not in paths,"cgroup ancestor shape")
        paths.add(k["path_sha256"]);need(type(k["controllers"]) is str and type(k["subtree_control"]) is str and set(k["subtree_control"].split())<=set(k["controllers"].split()),"cgroup controller metadata")
        enabled=set(root_to_leaf[i-1]["subtree_control"].split()) if i else set()
        for field,controller in (("cpu_max","cpu"),("memory_max","memory"),("memory_high","memory"),("cpuset","cpuset")):
            if k[field] is None:
                need(controller not in enabled and (i!=0 or field!="cpuset"),"enabled controller field missing: "+field)
            elif field=="cpu_max":
                m=re.fullmatch(r"max ([1-9][0-9]*)",k[field]);need(m is not None,"finite/malformed CPU quota")
            elif field=="cpuset":cpus_exact(k[field])
            else:need(k[field]=="max","finite memory limit: "+field)
        need({"usage_usec","user_usec","system_usec"}<=set(k["cpu_stat"]) and all(integer(v) for v in k["cpu_stat"].values()),"cgroup CPU accounting missing")
        if k["cpu_max"] is not None:need({"nr_throttled","throttled_usec"}<=set(k["cpu_stat"]),"active CPU throttle accounting missing")

def cgroup_snapshot(proc,sys):
    raw=(proc/"self/cgroup").read_bytes();unified=[line.split(b":",2)[2].decode("utf-8") for line in raw.splitlines() if line.startswith(b"0::")]
    need(len(unified)==1 and len(raw.splitlines())==1,"single unified owner cgroup absent")
    mounts=[line for line in (proc/"self/mountinfo").read_text().splitlines() if " - cgroup2 " in line]
    need(any(line.split()[3:5]==["/","/sys/fs/cgroup"] for line in mounts),"cgroup2 root mount missing")
    path=PurePosixPath(unified[0]);need(path.is_absolute() and ".." not in path.parts,"unsafe owner cgroup")
    base=(sys/"fs/cgroup").resolve(strict=True);cur=base.joinpath(*path.parts[1:]);need(cur.resolve(strict=True)==cur and cur.is_relative_to(base),"owner cgroup escape")
    levels=[]
    while True:
        stat={}
        for line in (cur/"cpu.stat").read_text().splitlines():
            k,v=line.split();need(k not in stat,"duplicate cgroup CPU counter");stat[k]=int(v)
        need({"usage_usec","user_usec","system_usec"}<=set(stat) and all(integer(v) for v in stat.values()),"cgroup CPU accounting missing")
        levels.append(dict(path_sha256=digest(str(cur.relative_to(base)).encode()),cpu_stat=stat,
            controllers=(cur/"cgroup.controllers").read_text().strip(),subtree_control=(cur/"cgroup.subtree_control").read_text().strip(),
            cpu_max=optional_text(cur/"cpu.max"),cpuset=optional_text(cur/"cpuset.cpus.effective"),memory_max=optional_text(cur/"memory.max"),memory_high=optional_text(cur/"memory.high")))
        if cur==base:break
        cur=cur.parent
    out=dict(identity_sha256=digest(raw),levels=levels);validate_cgroup(out);return out

def sched_snapshot(proc):
    text=optional_text(proc/"schedstat")
    if text is None:return None
    out={}
    for line in text.splitlines():
        parts=line.split()
        if parts and parts[0] in CPU_KEYS[1:]:
            need(parts[0] not in out,"duplicate CPU schedstat")
            vals=[int(v) for v in parts[1:]];need(len(vals)>=3 and all(integer(v) for v in vals),"CPU schedstat shape");out[parts[0]]=vals
    need(set(out)==set(CPU_KEYS[1:]),"CPU schedstat incomplete")
    return out

def _capture(stage_sha,receipt,side):
    """Call only as host wrapper, immediately before or after isolated child."""
    need(os.getuid()>0 and side in ("before","after") and hexhash(stage_sha),"invalid host collection scope")
    proc=Path("/proc");sys=Path("/sys");beg=time.monotonic_ns();begin=utc()
    host_cpu=cpu_stat((proc/"stat").read_text());pressure={k:psi_stat((proc/"pressure"/k).read_text()) for k in ("cpu","io","memory")}
    mem={k:int(v.split()[0]) for k,v in (line.split(":",1) for line in (proc/"meminfo").read_text().splitlines()) if k in ("MemTotal","MemAvailable")}
    need(set(mem)=={"MemTotal","MemAvailable"} and all(integer(v) for v in mem.values()),"memory fields missing")
    freq={}
    for i in range(4):
        raw=optional_text(sys/"devices/system/cpu"/("cpu"+str(i))/"cpufreq/scaling_cur_freq")
        freq["cpu"+str(i)]=int(raw) if raw is not None and raw.isdigit() and int(raw)>0 else None
    # Guest-reported MHz can be nominal/static; no inference of physical
    # frequency when cpufreq is not exposed to the VM. Store only CPU numbers.
    mhz={k:None for k in CPU_KEYS[1:]};current=None
    text=optional_text(proc/"cpuinfo")
    if text is not None:
        for line in text.splitlines():
            if ":" not in line:continue
            k,v=(x.strip() for x in line.split(":",1))
            if k=="processor":current="cpu"+v
            elif k=="cpu MHz" and current in mhz:
                try:value=float(v)
                except ValueError:continue
                if math.isfinite(value) and value>0:mhz[current]=value
    own=process_stat((proc/"self/stat").read_bytes())
    result=dict(schema=1,stage_sha256=stage_sha,receipt=receipt,side=side,utc_start=begin,monotonic_start_ns=beg,
        boot_sha256=digest((proc/"sys/kernel/random/boot_id").read_bytes()),affinity=sorted(os.sched_getaffinity(0)),cpu=host_cpu,
        pressure=pressure,loadavg=(proc/"loadavg").read_text().split()[:4],mem_kib=mem,cgroup=cgroup_snapshot(proc,sys),
        schedstat=sched_snapshot(proc),schedstats_enabled=optional_text(proc/"sys/kernel/sched_schedstats"),freq_khz=freq,cpuinfo_mhz=mhz,
        processes=proc_scan(proc,own["session"],os.getuid(),own["pid"],beg+OPTIONAL_SCAN_NS))
    result.update(utc_end=utc(),monotonic_end_ns=time.monotonic_ns())
    return result

class SnapshotTimeout(RuntimeError):pass

def capture(stage_sha,receipt,side):
    # This is called serially by the outer main thread, never a sampling
    # daemon. A real signal deadline stops optional/process reads too.
    need(signal.getitimer(signal.ITIMER_REAL)==(0.0,0.0),"preexisting real-time timer")
    old=signal.getsignal(signal.SIGALRM)
    def expired(*_):raise SnapshotTimeout("host snapshot exceeded 2s")
    signal.signal(signal.SIGALRM,expired)
    try:
        signal.setitimer(signal.ITIMER_REAL,MAX_SNAPSHOT_NS/1e9)
        return _capture(stage_sha,receipt,side)
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,old)

def check_snapshot(x,stage,receipt,side):
    need(set(x)=={"schema","stage_sha256","receipt","side","utc_start","utc_end","monotonic_start_ns","monotonic_end_ns","boot_sha256","affinity","cpu","pressure","loadavg","mem_kib","cgroup","schedstat","schedstats_enabled","freq_khz","cpuinfo_mhz","processes"},"host snapshot fields")
    need(len(json.dumps(x,indent=2,allow_nan=False).encode())+1<=MAX_SNAPSHOT_BYTES,"host snapshot evidence size cap")
    need(x["schema"]==1 and x["stage_sha256"]==stage and x["receipt"]==receipt and x["side"]==side and hexhash(x["boot_sha256"]) and x["affinity"]==[0,1,2,3] and all(integer(x[k]) for k in ("monotonic_start_ns","monotonic_end_ns")),"host snapshot identity/affinity")
    elapsed=x["monotonic_end_ns"]-x["monotonic_start_ns"];wall=(stamp(x["utc_end"])-stamp(x["utc_start"])).total_seconds()
    need(0<elapsed<=MAX_SNAPSHOT_NS and 0<=wall<=3 and abs(wall-elapsed/1e9)<=1,"host snapshot duration")
    need(set(x["cpu"])==set(CPU_KEYS) and all(len(v)==8 and all(integer(i) for i in v) for v in x["cpu"].values()),"snapshot CPU fields")
    need(set(x["pressure"])=={"cpu","io","memory"},"snapshot pressure fields")
    for p in x["pressure"].values():
        need("some" in p and set(p)<= {"some","full"},"snapshot PSI totals")
        for v in p.values():need(set(v)=={"avg10","avg60","avg300","total"} and integer(v["total"]) and all(type(v[k]) in (int,float) and math.isfinite(v[k]) and 0<=v[k]<=100 for k in ("avg10","avg60","avg300")),"PSI values")
    need(set(x["mem_kib"])=={"MemTotal","MemAvailable"} and all(integer(v) for v in x["mem_kib"].values()) and 0<x["mem_kib"]["MemAvailable"]<=x["mem_kib"]["MemTotal"],"snapshot memory fields")
    la=x["loadavg"];need(type(la) is list and len(la)==4 and all(math.isfinite(float(v)) and float(v)>=0 for v in la[:3]) and re.fullmatch(r"[0-9]+/[0-9]+",la[3]) is not None,"snapshot loadavg")
    need(set(x["freq_khz"])==set(CPU_KEYS[1:]) and all(v is None or (integer(v) and v>0) for v in x["freq_khz"].values()),"snapshot frequency fields")
    need(set(x["cpuinfo_mhz"])==set(CPU_KEYS[1:]) and all(v is None or type(v) in (int,float) and math.isfinite(v) and v>0 for v in x["cpuinfo_mhz"].values()),"guest-reported MHz fields")
    need(x["schedstats_enabled"] in (None,"0","1") and (x["schedstat"] is None or set(x["schedstat"])==set(CPU_KEYS[1:]) and all(len(v)>=3 and all(integer(n) for n in v) for v in x["schedstat"].values())),"snapshot scheduling fields")
    validate_cgroup(x["cgroup"])
    ps=x["processes"];need(set(ps)=={"visible","readable","gone","denied","raced","missing_schedstat","missing_cgroup","skipped_cap","skipped_budget","records"} and all(integer(ps[k]) for k in set(ps)-{"records"}) and ps["missing_schedstat"]<=ps["visible"] and ps["missing_cgroup"]<=ps["visible"] and ps["readable"]==len(ps["records"]) and ps["visible"]==sum(ps[k] for k in ("readable","gone","denied","raced","skipped_cap","skipped_budget")) and ps["visible"]-ps["skipped_cap"]<=MAX_PROCESSES,"process scan coverage")
    need(ps["readable"]>0 and any(v["class"]=="own_session" for v in ps["records"].values()),"own host collector process not visible")
    for k,v in ps["records"].items():
        need(set(v)=={"state","user_ticks","system_ticks","nice","start_ticks","class","schedstat","cgroup_sha256"} and type(v["state"]) is str and len(v["state"])==1 and hexhash(k) and v["class"] in ("own_session","ambient_same_uid","ambient_uid10001","ambient_other_uid") and all(integer(v[i]) for i in ("start_ticks","user_ticks","system_ticks")) and type(v["nice"]) is int and -20<=v["nice"]<=19 and (v["cgroup_sha256"] is None or hexhash(v["cgroup_sha256"])) and (v["schedstat"] is None or len(v["schedstat"])==3 and all(integer(i) for i in v["schedstat"])),"process numeric record")


def phase_context(snapshot):
    return dict(boot_sha256=snapshot["boot_sha256"],owner_cgroup=cgroup_identity(snapshot["cgroup"]))

def check_phase_context(first,current,same_phase):
    a,b=phase_context(first),phase_context(current)
    need(a["boot_sha256"]==b["boot_sha256"],"host boot changed across registered trials")
    need(a["owner_cgroup"]["policy"]==b["owner_cgroup"]["policy"],"cgroup ancestor policy changed across trials")
    if same_phase:need(a==b,"owner cgroup identity changed within trial phase")

def pair_summary(before,after,outer,stage,receipt):
    """Pure replay; arguments are saved raw numeric evidence, no local reads."""
    check_snapshot(before,stage,receipt,"before");check_snapshot(after,stage,receipt,"after")
    need(before["boot_sha256"]==after["boot_sha256"] and before["affinity"]==after["affinity"],"host boot/affinity changed")
    need(before["monotonic_end_ns"]<=outer["monotonic_start_ns"]<outer["monotonic_end_ns"]<=after["monotonic_start_ns"] and stamp(before["utc_end"])<=stamp(outer["started"])<stamp(outer["finished"])<=stamp(after["utc_start"]),"host snapshots not outside trial")
    need(abs((outer["monotonic_end_ns"]-outer["monotonic_start_ns"])/1e9-outer["elapsed"])<=.01,"host/outer monotonic duration mismatch")
    gap=(outer["monotonic_start_ns"]-before["monotonic_end_ns"])+(after["monotonic_start_ns"]-outer["monotonic_end_ns"])
    need(0<=gap<=2_000_000_000,"host snapshot/outer receipt gap exceeds reserve")
    cpu_delta={};iowait_counter_decrease=[]
    for k in CPU_KEYS:
        values={n:y-x for n,x,y in zip(COUNTERS,before["cpu"][k],after["cpu"][k])}
        # Linux reports iowait as an estimate which can decrease; preserve raw
        # and mark that delta unavailable rather than invent an iowait value.
        if values["iowait"]<0:iowait_counter_decrease.append(k);values["iowait"]=None
        need(all(v is None or v>=0 for v in values.values()) and sum(v or 0 for v in values.values())>0,"CPU counter regressed/unchanged")
        cpu_delta[k]=values
    pd={}
    for k,b in before["pressure"].items():
        a=after["pressure"][k];need(set(b)==set(a),"PSI source changed")
        pd[k]={n:a[n]["total"]-b[n]["total"] for n in b};need(all(v>=0 for v in pd[k].values()),"PSI counter regressed")
    cb,ca=before["cgroup"],after["cgroup"]
    need(cgroup_identity(cb)==cgroup_identity(ca),"owner cgroup or limits changed")
    cg=[]
    for b,a in zip(cb["levels"],ca["levels"]):
        need(set(b["cpu_stat"])==set(a["cpu_stat"]),"owner cgroup accounting changed")
        delta={k:a["cpu_stat"][k]-b["cpu_stat"][k] for k in b["cpu_stat"]};need(all(v>=0 for v in delta.values()),"cgroup CPU counter regressed")
        need(all(delta.get(k,0)==0 for k in ("nr_throttled","throttled_usec")),"owner/ancestor CPU throttled during trial")
        cg.append(delta)
    sd=None
    if before["schedstat"] is not None and after["schedstat"] is not None and before["schedstats_enabled"]==after["schedstats_enabled"]=="1":
        if all(len(before["schedstat"][k])==len(after["schedstat"][k]) for k in CPU_KEYS[1:]):
            vals={k:[y-x for x,y in zip(before["schedstat"][k],after["schedstat"][k])] for k in CPU_KEYS[1:]}
            if all(v>=0 for row in vals.values() for v in row):sd=vals
    pb,pa=before["processes"]["records"],after["processes"]["records"];common=set(pb)&set(pa);classes=collections.Counter();top=[]
    for k in sorted(common):
        b,a=pb[k],pa[k];need(a["start_ticks"]==b["start_ticks"],"persistent PID identity mismatch")
        du=a["user_ticks"]-b["user_ticks"];ds=a["system_ticks"]-b["system_ticks"];need(du>=0 and ds>=0,"process CPU counter regressed")
        kind=("unknown_cgroup" if b["cgroup_sha256"] is None or a["cgroup_sha256"] is None else "moved_cgroup" if b["cgroup_sha256"]!=a["cgroup_sha256"] else b["class"] if a["class"]==b["class"] else "classification_changed");classes[kind]+=du+ds
        if du+ds:top.append(dict(identity=k,classification=kind,cpu_ticks=du+ds,nice_before=b["nice"],nice_after=a["nice"],cgroup_changed=b["cgroup_sha256"]!=a["cgroup_sha256"]))
    top.sort(key=lambda row:(-row["cpu_ticks"],row["identity"]))
    return dict(boundary_gap_ns=gap,cpu_delta_ticks=cpu_delta,iowait_counter_decrease=iowait_counter_decrease,psi_delta_usec=pd,owner_cgroup_delta=cg,schedstat_delta=sd,
                persistent_process_count=len(common),only_before=len(set(pb)-set(pa)),only_after=len(set(pa)-set(pb)),
                persistent_cpu_ticks=dict(sorted(classes.items())),persistent_top_cpu=top[:8],
                limitations="guest counters; own trial contributes to host and cgroup totals; endpoint snapshots miss short-lived processes; no process names, frequency N/A when absent")
