#!/usr/bin/env python3
"""Render candidate Compose worker fragment, never calls Docker or a network."""
import argparse,json,re
from browser_contract import IMAGE,GateError,require
def render(mode,uid,gid,proof,budget,network_key):
    require(mode in ("direct","proxy"),"mode")
    require(type(uid) is int and 1000<=uid<=65535 and type(gid) is int and 1<=gid<=65535,"nonroot")
    require(re.fullmatch(r"[0-9a-f]{64}",proof) is not None,"proof")
    require(type(budget) is int and 30<=budget<=300,"budget")
    require(re.fullmatch(r"[a-z][a-z0-9_-]{0,31}",network_key) is not None,"project_network_key")
    def bind(source,target,readonly):
        return {"type":"bind","source":source,"target":target,"read_only":readonly,
                "bind":{"create_host_path":False}}
    # Component only. Parent must supply and independently inspect exact owned
    # internal/isolated network, no other network, directories and runtime proof.
    return {"services":{"browser": {
        "image":"mcr.microsoft.com/playwright/python@"+IMAGE,
        "platform":"linux/amd64","pull_policy":"never","user":f"{uid}:{gid}",
        "init":True,"read_only":True,"privileged":False,"cap_drop":["ALL"],
        "security_opt":["no-new-privileges:true","seccomp=./browser-seccomp-v1.62.0.json"],
        "ipc":"private","shm_size":"256m","tmpfs":["/tmp:rw,nosuid,nodev,size=768m,mode=1777"],
        "mem_limit":"2g","pids_limit":256,"cpus":2.0,"restart":"no",
        "networks":[network_key],"stdin_open":True,"tty":False,"working_dir":"/tmp",
        "volumes":[bind("./browser-inputs/"+mode,"/inputs",True),
                   bind("./browser-wheelhouse","/wheelhouse",True),
                   bind("./browser-results/"+mode,"/results",False)],
        "entrypoint":["/bin/sh","/inputs/worker-entry.sh"],
        "command":[mode,proof,str(budget)]
    }}}
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--render-only",required=True,action="store_true")
    p.add_argument("--mode",choices=["direct","proxy"],required=True)
    p.add_argument("--uid",type=int,required=True);p.add_argument("--gid",type=int,required=True)
    p.add_argument("--proof-sha",required=True);p.add_argument("--budget",type=int,required=True)
    p.add_argument("--network-key",required=True)
    a=p.parse_args()
    print(json.dumps(render(a.mode,a.uid,a.gid,a.proof_sha,a.budget,a.network_key),indent=2,sort_keys=True))
if __name__=="__main__":
    main()

