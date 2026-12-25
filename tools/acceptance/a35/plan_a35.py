#!/usr/bin/env python3
"""Pure pre-registration and config renderer; never starts a process or opens a socket."""
import argparse
import collections
import json
from pathlib import Path
GROUPS=((4096,1,'reuse'),(4096,100,'reuse'),(65536,100,'reuse'),(262144,100,'reuse'),(1048576,100,'reuse'),(1048576,100,'slow-reader'))
D,PG,NS,NB='direct','pg','nginx-streaming','nginx-buffered'
WARMUP=5
MEASUREMENT=15
WORKERS=4

def require(ok,message):
    if not ok: raise ValueError(message)

def make_plan():
    trials=[]
    for group,(size,clients,behavior) in enumerate(GROUPS,1):
        orders=((PG,NS),(NS,PG),(PG,NS)) if group<=4 else ((PG,NS,NB),(NB,PG,NS),(NS,NB,PG))
        stages=[('direct-before',D)]*3+[('compare',arm) for order in orders for arm in order]+[('direct-after',D)]*3
        repeats=collections.Counter()
        for phase,server in stages:
            repeats[(phase,server)]+=1
            trials.append({'sequence':len(trials)+1,'group':group,'phase':phase,'server':server,'repeat':repeats[(phase,server)],'bytes':size,'clients':clients,'behavior':behavior,'warmup_seconds':WARMUP,'measure_seconds':MEASUREMENT,'workers':WORKERS,'slow_reader_bytes_per_second':524288 if behavior=='slow-reader' else None})
    require(len(trials)==78,'matrix changed')
    return trials

def render(template,group,server,listen,upstream):
    require(type(group) is int and 1<=group<=6 and server in (NS,NB),'unknown group or Nginx arm')
    require(server!=NB or group in (5,6),'buffered arm not scheduled for group')
    require(all(type(x) is int and 1024<=x<=65535 for x in (listen,upstream)) and listen!=upstream,'ports must be distinct unprivileged loopback ports')
    clients=GROUPS[group-1][1]
    fields={'LISTEN':str(listen),'UPSTREAM':str(upstream),'CLIENTS':str(clients),'IDLE':str(1 if clients==1 else 2),'BUFFERING':'on' if server==NB else 'off'}
    for k,v in fields.items():
        token='{{'+k+'}}'
        require(token in template,'missing template field '+k)
        template=template.replace(token,v)
    require('{{' not in template and '}}' not in template,'unresolved template field')
    return template

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('plan')
    c=sub.add_parser('render-nginx'); c.add_argument('--group',type=int,required=True);c.add_argument('--server',choices=(NS,NB),required=True);c.add_argument('--listen',type=int,required=True);c.add_argument('--upstream',type=int,required=True)
    a=p.parse_args()
    if a.command=='plan': print(json.dumps(make_plan(),indent=2,sort_keys=True));return
    print(render(Path(__file__).with_name('nginx.conf.in').read_text(),a.group,a.server,a.listen,a.upstream),end='')
if __name__=='__main__': main()
