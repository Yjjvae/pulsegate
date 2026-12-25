#!/usr/bin/env python3
"""A3.1 browser dependency acquisition, only after approved host/public preflight.
Downloads only four exact public official wheels and one official seccomp file;
no package install, no Docker pull, no privilege/network/config change. Check-only
mode reads verified local files; a failed fetch is terminal, no retry/fallback.
"""
import argparse
import hashlib
import json
import os
import pwd
import re
import signal
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from helper_origin import preflight as q
import wsl_host as wh

SECNAME='browser-seccomp-v1.62.0.json'

def check_lock(path, expected):
    p=Path(path);q.require(p.is_absolute() and p.is_file() and not p.is_symlink() and q.valid_sha(expected),'DEP_LOCK_PATH')
    b=p.read_bytes();q.require(q.sha(b)==expected,'DEP_LOCK_HASH');x=q.json_unique(b)
    q.require(x['image']['manifest_sha256']==q.PINS['browser'][1].split(':')[1] and x['image']['config_sha256']==q.BROWSER_CONFIG.split(':')[1] and x['image']['platform']=='linux/amd64','DEP_IMAGE_LOCK')
    q.require(x['wheel_total_bytes']==q.WHEEL_BYTES and len(x['wheels'])==len(q.WHEELS),'DEP_WHEEL_COUNT')
    seen=set()
    for w in x['wheels']:
        project=w['project'];q.require(project not in seen and project in q.WHEELS,'DEP_WHEEL_PROJECT');seen.add(project)
        q.require((w['version'],w['filename'],w['bytes'],w['sha256'])==q.WHEELS[project],'DEP_WHEEL_LOCK')
    sec=x['seccomp'];q.require(sec['filename']==SECNAME and sec['bytes']==q.SECCOMP_SIZE and sec['sha256']==q.SECCOMP_SHA and sec['url']==q.SECCOMP_URL,'DEP_SECCOMP_LOCK')
    return x

def digest_file(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()

def exact_file(path,size,digest):
    p=Path(path);return p.is_file() and not p.is_symlink() and p.stat().st_size==size and digest_file(p)==digest

def private_mode(path,mode):
    st=Path(path).lstat()
    return not stat.S_ISLNK(st.st_mode) and st.st_uid==os.geteuid() and st.st_gid==os.getegid() and stat.S_IMODE(st.st_mode)==mode

def verify(root):
    q.require(root.is_absolute() and root.is_dir() and not root.is_symlink() and private_mode(root,0o700),'DEPS_DIRECTORY_OWNER_MODE')
    q.require({x.name for x in root.iterdir()}=={'wheelhouse',SECNAME,wh.MANIFEST_FILE},'DEPS_ROOT_ALLOWLIST')
    wheels=root/'wheelhouse';q.require(wheels.is_dir() and not wheels.is_symlink() and private_mode(wheels,0o700),'DEPS_WHEEL_DIRECTORY_OWNER_MODE')
    q.require({x.name for x in wheels.iterdir()}=={v[1] for v in q.WHEELS.values()},'DEPS_WHEEL_ALLOWLIST')
    for _,name,size,sha in q.WHEELS.values():q.require(exact_file(wheels/name,size,sha) and private_mode(wheels/name,0o600),'DEPS_WHEEL_BYTES_OWNER_MODE')
    sec=root/SECNAME;q.require(exact_file(sec,q.SECCOMP_SIZE,q.SECCOMP_SHA) and private_mode(sec,0o600),'DEPS_SECCOMP_BYTES_OWNER_MODE');q.require(q.json_unique(sec.read_bytes())['defaultAction']=='SCMP_ACT_ERRNO','DEPS_SECCOMP_POLICY')
    wh.manifest_file(root/wh.MANIFEST_FILE)
    return True

def write_stream(stream, final, size, digest):
    q.require(not final.exists() and not final.is_symlink(),'DEP_DEST_EXISTS')
    part=final.with_name(final.name+'.partial'); h=hashlib.sha256();n=0
    fd=os.open(part,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f:
        while True:
            data=stream.read(min(1024*1024,size-n+1))
            if not data:break
            n+=len(data);q.require(n<=size,'DEP_SIZE_OVERFLOW');h.update(data);f.write(data)
        q.require(n==size and h.hexdigest()==digest,'DEP_SIZE_OR_HASH');f.flush();os.fsync(f.fileno())
    os.link(part,final,follow_symlinks=False);part.unlink()
    q.require(exact_file(final,size,digest) and stat.S_IMODE(final.stat().st_mode)==0o600,'DEP_POSTWRITE_VERIFY')

def fetch(url,final,size,digest):
    # URL is either exact fixed official seccomp or previously matched PyPI URL.
    parsed=urllib.parse.urlsplit(url)
    q.require(parsed.scheme=='https' and (url==q.SECCOMP_URL or parsed.netloc=='files.pythonhosted.org'),'OFFICIAL_DEP_URL')
    try:
        with q.OPENER.open(urllib.request.Request(url),timeout=10) as r:
            q.require(r.status==200,'DEP_HTTP_STATUS')
            declared=r.headers.get('Content-Length')
            q.require(declared is None or (declared.isdecimal() and int(declared)==size),'DEP_CONTENT_LENGTH')
            write_stream(r,final,size,digest)
    except urllib.error.HTTPError as e:raise q.Gate('DEP_HTTP_'+str(e.code)) from None
    except (urllib.error.URLError,OSError,TimeoutError) as e:raise q.Gate('DEP_IO_OR_NETWORK_'+type(e).__name__) from None

def main():
    ap=argparse.ArgumentParser(description=__doc__);mode=ap.add_mutually_exclusive_group(required=True);mode.add_argument('--execute',action='store_true');mode.add_argument('--check-only',action='store_true')
    ap.add_argument('--authorized-window',action='store_true');ap.add_argument('--workspace',required=True);ap.add_argument('--destination',required=True);ap.add_argument('--browser-lock',required=True);ap.add_argument('--expected-lock-sha',required=True)
    ap.add_argument('--window-start-unix-ns',type=int);ap.add_argument('--outer-deadline-unix-ns',type=int);ap.add_argument('--expected-host-sha');ap.add_argument('--timeout-seconds',type=int,default=180)
    a=ap.parse_args();out={'deps_verified':False,'actual_browser_pass':False,'current_gate':'lock'}
    try:
        check_lock(a.browser_lock,a.expected_lock_sha)
        w=Path(a.workspace);root=Path(a.destination);q.require(w.is_absolute() and w.resolve(strict=True)==w and w.is_dir() and root.is_absolute() and root.parent==w and not root.is_symlink(),'DEP_PRIVATE_PATH')
        home=Path(pwd.getpwuid(os.geteuid()).pw_dir);q.private_workspace(home,w,os.geteuid(),os.getegid())
        if a.check_only:
            verify(root);out.update(deps_verified=True,current_gate='complete',network_downloaded=False);print(json.dumps(out,sort_keys=True));return 0
        q.require(a.authorized_window and q.valid_sha(a.expected_host_sha),'WSL_DEP_WINDOW_IDENTITY')
        observed,_,_,_,_=wh.observe(w);wh.require_host(observed,a.expected_host_sha)
        start=time.time_ns();q.budget(a.window_start_unix_ns,a.outer_deadline_unix_ns,start)
        remaining_for_fetch=(a.outer_deadline_unix_ns-start-(2700+300+10)*10**9)//10**9
        q.require(1<=a.timeout_seconds<=180 and remaining_for_fetch>=1,'DEP_WINDOW_NO_MARGIN')
        signal.signal(signal.SIGALRM,lambda *_: (_ for _ in ()).throw(q.Gate('DEP_TOTAL_TIMEOUT')));signal.alarm(min(a.timeout_seconds,remaining_for_fetch))
        os.umask(0o077);q.require(not root.exists(),'DEPS_DIR_EXISTS');root.mkdir(mode=0o700);(root/'wheelhouse').mkdir(mode=0o700)
        for project,entry in q.WHEELS.items():
            out['current_gate']='wheel_'+project
            version,name,size,digest=entry
            b,_=q.request('https://pypi.org/pypi/'+project+'/'+version+'/json',limit=2_000_000)
            url=q.wheel_meta(project,entry,q.json_unique(b))
            fetch(url,root/'wheelhouse'/name,size,digest)
            out.setdefault('verified_wheels',[]).append(project)
        out['current_gate']='seccomp';fetch(q.SECCOMP_URL,root/SECNAME,q.SECCOMP_SIZE,q.SECCOMP_SHA)
        out['current_gate']='official_browser_manifest'
        # One exact digest-addressed official metadata response. No layer or config blob download.
        raw,headers=q.request(wh.MANIFEST_URL,headers={'Accept':q.ACCEPT},limit=65536)
        q.require(headers.get('docker-content-digest')==wh.MANIFEST,'BROWSER_MANIFEST_RESPONSE_DIGEST');chain=wh.validate_manifest(raw)
        import io
        write_stream(io.BytesIO(raw),root/wh.MANIFEST_FILE,len(raw),wh.MANIFEST.split(':')[1])
        verify(root);signal.alarm(0);out.update(deps_verified=True,current_gate='complete',network_downloaded=True,browser_manifest_config_chain=chain,runner_budget_ceiling_now=q.budget(a.window_start_unix_ns,a.outer_deadline_unix_ns,time.time_ns()+10*10**9));print(json.dumps(out,sort_keys=True));return 0
    except BaseException as e:
        signal.alarm(0);out['error_code']=str(e) if isinstance(e,q.Gate) and re.fullmatch(r'[A-Za-z0-9_]+',str(e)) else type(e).__name__;print(json.dumps(out,sort_keys=True));return 1

if __name__=='__main__':sys.exit(main())
