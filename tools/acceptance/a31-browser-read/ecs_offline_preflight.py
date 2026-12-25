#!/usr/bin/env python3
"""A3.1 real-browser supplement: bounded read-only ECS host/official-origin preflight.
Never starts services, pulls images, fetches Git objects, downloads wheel payloads,
changes permissions, installs packages, or writes anything except a new private
admission receipt in host-only mode. Only use in the
explicitly authorized exclusive window after independent review.
"""
import argparse
import errno
import grp
import hashlib
import ipaddress
import json
import os
import platform
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import ecs_offline_images as oi
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = '2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c'
TREE = 'be4a67804c30012baf2462c3efdeb7f232973cc1'
REPO = 'https://github.com/Yjjvae/pulsegate.git'
BROWSER_CONFIG = 'sha256:17c62ea0e231dc5999c470e5e0352549803953d2044b4b17c4cd2f56b4c1df88'
PINS = {
    'redmine': ('library/redmine', 'sha256:a5ba55df60dcc189e42bfc5ee47eaa03221c11d499cce4b8600c030dbb7cb8f1'),
    'postgres': ('library/postgres', 'sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328'),
    'python': ('library/python', 'sha256:2986c55feb36e6cae00fa1fefb454283e4b33f35e75ff8bdd123b134130be301'),
    'browser': ('playwright/python', 'sha256:51d31fdfacb0cff99a1a724152e34ae408d2bd4e7da310ff157450f49261cc59'),
}
WHEELS = {
    'playwright': ('1.62.0', 'playwright-1.62.0-py3-none-manylinux1_x86_64.whl', 47748926, 'ba33bae6a13b3d9d354c751cb618af357d20fe1d57767cbcce52079bbef17ad3'),
    'greenlet': ('3.5.5', 'greenlet-3.5.5-cp312-cp312-manylinux_2_24_x86_64.manylinux_2_28_x86_64.whl', 621439, '147b25a42e5ca5be3d42356e8f608b37af715a1c196e9bf9d1627f3341adfe1d'),
    'pyee': ('13.0.1', 'pyee-13.0.1-py3-none-any.whl', 15659, 'af2f8fede4171ef667dfded53f96e2ed0d6e6bd7ee3bb46437f77e3b57689228'),
    'typing-extensions': ('4.16.0', 'typing_extensions-4.16.0-py3-none-any.whl', 45571, '481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8'),
}
SECCOMP_URL = 'https://raw.githubusercontent.com/microsoft/playwright/v1.62.0/utils/docker/seccomp_profile.json'
SECCOMP_SIZE = 12997
SECCOMP_SHA = 'cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849'
BROWSER_COMPRESSED = 996036040
WHEEL_BYTES = 48431595
SOCKET = '/var/run/docker.sock'
SYSTEM_DOCKER = Path('/usr/bin/docker')
GROUPS = sorted((1000,121))
HUB = 'https://registry-1.docker.io/v2/'
MCR = 'https://mcr.microsoft.com/v2/'
ACCEPT = ', '.join(('application/vnd.oci.image.index.v1+json','application/vnd.docker.distribution.manifest.list.v2+json','application/vnd.oci.image.manifest.v1+json','application/vnd.docker.distribution.manifest.v2+json'))
SAFE_ENV = {'HOME':'/nonexistent','DOCKER_CONFIG':'/nonexistent','PATH':'/usr/bin:/bin:/usr/sbin:/sbin','LC_ALL':'C','GIT_TERMINAL_PROMPT':'0','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_ASKPASS':'/bin/false'}

class Gate(Exception):
    pass

def require(ok, code):
    if not ok:
        raise Gate(code)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None

def budget(start_ns, deadline_ns, now_ns):
    require(type(start_ns) is int and type(deadline_ns) is int and start_ns<=now_ns and start_ns<deadline_ns and deadline_ns-start_ns<=3600*10**9, 'WINDOW_BOUNDARY')
    available=(deadline_ns-now_ns-300*10**9)//10**9
    require(available>=2700, 'WINDOW_TOO_SHORT')
    return min(3300,available)

class NeverRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Gate('UNEXPECTED_REDIRECT')

# Public probes and IMDS do not inherit proxy credentials or access local CLI config.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}),NeverRedirect())

def request(url, *, method='GET', headers=None, limit=1_000_000, timeout=6):
    try:
        req=urllib.request.Request(url,method=method,headers=headers or {})
        with OPENER.open(req,timeout=timeout) as response:
            require(response.status==200,'HTTP_NON_200')
            hdr=dict(response.headers.items())
            data=response.read(limit+1)
            require(len(data)<=limit,'HTTP_RESPONSE_TOO_LARGE')
            return data,{k.lower():v for k,v in hdr.items()}
    except urllib.error.HTTPError as e:
        raise Gate('HTTP_'+str(e.code)) from None
    except (urllib.error.URLError,TimeoutError,OSError) as e:
        raise Gate('NETWORK_'+type(e).__name__) from None

def json_unique(data):
    def pairs(xs):
        out={}
        for k,v in xs:
            require(k not in out,'DUPLICATE_JSON_KEY')
            out[k]=v
        return out
    return json.loads(data,object_pairs_hook=pairs)

def run(cmd, timeout=5, absent_ok=False):
    try:
        p=subprocess.run(cmd,env=SAFE_ENV,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False,text=True)
    except subprocess.TimeoutExpired:
        raise Gate('READONLY_COMMAND_TIMEOUT') from None
    require(len(p.stdout)<256000 and len(p.stderr)<256000,'COMMAND_OUTPUT_BOUND')
    if absent_ok and p.returncode==1 and ('No such image' in p.stderr or 'No such object' in p.stderr):
        return None
    require(p.returncode==0,'READONLY_COMMAND_FAILED')
    return p.stdout.strip()

def root_secure_path(path, *, executable=False):
    p=Path(path)
    require(p.is_absolute() and p.resolve(strict=True)==p,'TRUSTED_PATH_CANONICAL')
    for x in (p,*p.parents):
        st=x.lstat()
        require(st.st_uid==0 and not stat.S_IMODE(st.st_mode)&0o022 and not stat.S_ISLNK(st.st_mode),'TRUSTED_PATH_OWNER_MODE')
        if x!=p or not executable:require(stat.S_ISDIR(st.st_mode),'TRUSTED_PATH_DIRECTORY')
        else:require(stat.S_ISREG(st.st_mode) and os.access(x,os.X_OK),'TRUSTED_PATH_EXECUTABLE')
    return p


def docker_path(value):
    p=Path(value)
    require(p==SYSTEM_DOCKER,'DOCKER_SYSTEM_PATH_ONLY')
    return root_secure_path(p,executable=True)


def private_workspace(home, workspace, uid, gid):
    home=Path(home);workspace=Path(workspace)
    require(home.is_absolute() and home.resolve(strict=True)==home and home.is_dir(),'HOME_CANONICAL')
    root_secure_path(home.parent)
    st=home.lstat();require(st.st_uid==uid and st.st_gid==gid and not stat.S_IMODE(st.st_mode)&0o022,'HOME_PRIVATE_PARENT')
    require(workspace.is_absolute() and workspace.parent==home and workspace.resolve(strict=True)==workspace and workspace.is_dir(),'WORKSPACE_DIRECT_HOME_CHILD')
    ws=workspace.lstat();require(ws.st_uid==uid and ws.st_gid==gid and stat.S_IMODE(ws.st_mode)==0o700,'PRIVATE_WORKSPACE_OWNER_MODE')
    return ws


def disk_free(path):
    s=os.statvfs(path)
    return {'free_bytes':s.f_bavail*s.f_frsize,'total_bytes':s.f_blocks*s.f_frsize}

def optional_int(path):
    p=Path(path)
    return int(p.read_text().strip()) if p.is_file() else None

def wheel_meta(project, entry, obj):
    version,name,size,digest=entry
    require(obj.get('info',{}).get('version')==version,'PYPI_VERSION')
    matches=[x for x in obj.get('urls',[]) if x.get('filename')==name]
    require(len(matches)==1,'PYPI_FILENAME')
    x=matches[0]; require(x.get('size')==size and x.get('digests',{}).get('sha256')==digest and x.get('packagetype')=='bdist_wheel' and x.get('yanked') is False,'PYPI_WHEEL_LOCK')
    url=urllib.parse.urlsplit(x.get('url',''))
    require(url.scheme=='https' and url.netloc=='files.pythonhosted.org' and url.path.startswith('/packages/') and url.path.endswith('/'+name) and not url.query and not url.fragment,'PYPI_OFFICIAL_URL')
    return url.geturl()

def manifest_head(registry, repo, ref, auth=None):
    headers={'Accept':ACCEPT}
    if auth is not None: headers['Authorization']='Bearer '+auth
    _,h=request(registry+repo+'/manifests/'+ref,method='HEAD',headers=headers,limit=0)
    digest=h.get('docker-content-digest','')
    require(re.fullmatch(r'sha256:[0-9a-f]{64}',digest) is not None,'REGISTRY_DIGEST_HEADER')
    if ref.startswith('sha256:'): require(digest==ref,'REGISTRY_PIN_MISMATCH')
    return digest

def docker_hub_token(repo):
    query=urllib.parse.urlencode({'service':'registry.docker.io','scope':'repository:'+repo+':pull'})
    body,_=request('https://auth.docker.io/token?'+query,limit=64000)
    token=json_unique(body).get('token')
    require(isinstance(token,str) and 1<=len(token)<=32000 and '\n' not in token and '\r' not in token,'REGISTRY_PUBLIC_TOKEN')
    return token

def public_probe(a,out):
    # Verify exact public commit/tree, not latest main. Actual git fetch is separate.
    for key,commit,tree in [('product',BASE,TREE)]+([('stage',a.stage_commit,a.stage_tree)] if a.stage_commit else []):
        body,_=request('https://api.github.com/repos/Yjjvae/pulsegate/git/commits/'+commit,headers={'Accept':'application/vnd.github+json','User-Agent':'PulseGate-A3-preflight'},limit=256000)
        x=json_unique(body)
        require(x.get('sha')==commit and x.get('tree',{}).get('sha')==tree,'PUBLIC_GIT_COMMIT_TREE')
        out['public_'+key+'_commit_tree_verified']=True
    result=run([shutil.which('git',path=SAFE_ENV['PATH']),'-C','/','-c','credential.helper=','-c','http.extraHeader=','-c','protocol.file.allow=never','ls-remote','--exit-code',REPO,'refs/heads/main'],timeout=8)
    require(re.fullmatch(r'[0-9a-f]{40}\s+refs/heads/main',result) is not None,'PUBLIC_GIT_TRANSPORT')
    out['public_git_transport_reachable']=True
    for key,(repo,ref) in PINS.items():
        out['current_gate']='registry_'+key
        if key=='browser': manifest_head(MCR,repo,ref)
        else: manifest_head(HUB,repo,ref,docker_hub_token(repo))
        out.setdefault('registry_pinned_metadata_ok',[]).append(key)
    out['current_gate']='registry_ubuntu_base_tag'
    out['ubuntu_tag_metadata_digest']=manifest_head(HUB,'library/ubuntu','24.04',docker_hub_token('library/ubuntu'))
    # Ubuntu tag is floating. This is only metadata, not the actual built digest.
    for project,entry in WHEELS.items():
        out['current_gate']='pypi_'+project
        body,_=request('https://pypi.org/pypi/'+project+'/'+entry[0]+'/json',limit=2_000_000)
        wheel_meta(project,entry,json_unique(body))
        out.setdefault('official_wheel_metadata_ok',[]).append(project)
    out['current_gate']='official_seccomp'
    data,_=request(SECCOMP_URL,limit=SECCOMP_SIZE)
    require(len(data)==SECCOMP_SIZE and sha(data)==SECCOMP_SHA,'OFFICIAL_SECCOMP_HASH')
    out['official_seccomp_bytes_hash_ok']=True

def host_probe(a,out):
    out['current_gate']='account_and_machine'
    p=pwd.getpwnam('pulsegate')
    require(os.getuid()==os.geteuid()==os.getgid()==os.getegid()==p.pw_uid==p.pw_gid==1000 and Path(p.pw_dir).is_absolute() and Path(p.pw_dir).resolve(strict=True)==Path(p.pw_dir) and Path('/home') in Path(p.pw_dir).parents,'ACCOUNT_UID_GID_HOME')
    g=grp.getgrnam('docker')
    require(g.gr_gid==121 and 'pulsegate' in g.gr_mem and set(os.getgroups())|{os.getgid()}=={1000,121},'DOCKER_GROUP')
    machine_sha=sha(Path('/etc/machine-id').read_bytes()); require(machine_sha==a.machine_sha,'MACHINE_HASH')
    boot_sha=sha(Path('/proc/sys/kernel/random/boot_id').read_bytes())
    token,_=request('http://100.100.100.200/latest/api/token',method='PUT',headers={'X-aliyun-ecs-metadata-token-ttl-seconds':'60'},limit=8192,timeout=3)
    require(token and b'\r' not in token and b'\n' not in token,'IMDS_TOKEN')
    instance,_=request('http://100.100.100.200/latest/meta-data/instance-id',headers={'X-aliyun-ecs-metadata-token':token.decode('ascii')},limit=256,timeout=3)
    require(instance.decode().strip()==a.instance,'IMDS_INSTANCE')
    del token,instance
    out['instance_account_machine_verified']=True
    out['current_gate']='platform_socket_daemon'
    require(platform.system()=='Linux' and platform.machine()=='x86_64' and sys.version_info>=(3,10),'HOST_PLATFORM')
    for tool in ('git','curl','timeout','tar','sha256sum','bash'):
        require(shutil.which(tool,path=SAFE_ENV['PATH']) is not None,'HOST_TOOL_'+tool)
    pth=Path(SOCKET); require(not pth.is_symlink() and pth.resolve(strict=True)==Path('/run/docker.sock'),'DOCKER_SOCKET_CANONICAL')
    s=pth.stat()
    require(stat.S_ISSOCK(s.st_mode) and stat.S_IMODE(s.st_mode)==0o660 and s.st_uid==0 and s.st_gid==121 and os.access(pth,os.R_OK|os.W_OK),'DOCKER_SOCKET_ACCESS')
    try:
        acl=os.getxattr(pth,'system.posix_acl_access')
    except OSError as e:
        require(e.errno in (errno.ENODATA,errno.EOPNOTSUPP,errno.ENOTSUP),'DOCKER_SOCKET_ACL_UNKNOWN')
    else:
        require(not acl,'DOCKER_SOCKET_EXTRA_ACL')
    d=docker_path(a.docker)
    cmd=[str(d),'--host','unix://'+SOCKET]
    cc=lambda *args:run(cmd+list(args))
    require(run([shutil.which('curl',path=SAFE_ENV['PATH']),'--noproxy','*','--unix-socket',SOCKET,'--max-time','4','-fsS','http://localhost/_ping'])=='OK','DOCKER_PING')
    did=cc('info','--format','{{.ID}}'); require(did==a.daemon,'DOCKER_DAEMON_ID')
    version=cc('version','--format','{{.Server.Version}}'); require(version=='29.1.3','DOCKER_SERVER_VERSION')
    compose=cc('compose','version'); require(compose.startswith('Docker Compose version 2.40.3'),'COMPOSE_VERSION')
    out.update(local_docker_daemon_verified=True,docker_server=version,compose_version=compose)
    out['current_gate']='resource_snapshot'
    root=Path(cc('info','--format','{{.DockerRootDir}}'))
    require(root.is_absolute() and root.is_dir(),'DOCKER_ROOTDIR')
    home=Path(p.pw_dir); workspace=Path(a.workspace)
    ws=private_workspace(home,workspace,1000,1000)
    meminfo=Path('/proc/meminfo').read_text(); mem=re.search(r'^MemAvailable:\s+(\d+) kB$',meminfo,re.M); require(mem is not None,'MEMAVAILABLE')
    cpus=len(os.sched_getaffinity(0)); require(cpus>=1,'CPU_AFFINITY')
    running=cc('ps','--filter','status=running','-q').splitlines()
    require(all(re.fullmatch(r'[0-9a-f]{12,64}',x) for x in running) and len(running)==len(set(running)),'CONTAINER_COUNT')
    out['resources']={'affinity_cpus':cpus,'logical_cpus':os.cpu_count(),'mem_available_bytes':int(mem.group(1))*1024,'load_1_5_15':list(os.getloadavg()),'home_filesystem':disk_free(home),'workspace_filesystem':disk_free(workspace),'docker_filesystem':disk_free(root),'same_filesystem':ws.st_dev==root.stat().st_dev,'running_container_count':len(running),'resource_review_required':True,'browser_known_compressed_bytes':BROWSER_COMPRESSED,'wheel_exact_total_bytes':WHEEL_BYTES,'browser_container_memory_cap_bytes':2*1024**3,'browser_shm_bytes':256*1024**2,'browser_tmpfs_bound_bytes':768*1024**2,'actual_build_extract_peak_unknown':True}
    out['current_gate']='host_userns_preliminary'
    u=optional_int('/proc/sys/kernel/unprivileged_userns_clone'); m=optional_int('/proc/sys/user/max_user_namespaces'); aap=optional_int('/proc/sys/kernel/apparmor_restrict_unprivileged_userns')
    require(u!=0 and (m is None or m>0),'HOST_USERNS_DISABLED')
    out['userns_preliminary']={'unprivileged_userns_clone':u,'max_user_namespaces':m,'apparmor_restrict_unprivileged_userns':aap,'actual_browser_sandbox_not_tested':True}
    # Offline preparation does not claim that direct Docker Hub access passed.
    out['current_gate']='offline_import_receipt_and_actual_images'
    store=cc('info','--format','{{.Driver}}|{{json .DriverStatus}}').split('|')
    require(len(store)==2 and store[0]=='overlayfs' and ['driver-type','io.containerd.snapshotter.v1'] in json_unique(store[1]),'ECS_CONTAINERD_STORE')
    locks,proofs,loaded,chain=oi.read_bundle(a.source_proof_dir,a.import_receipt,a.import_receipt_sha,a.browser_manifest,machine=machine_sha,boot=boot_sha,daemon=did,allow_persistent=a.allow_persistent_import)
    def inspect(ref,selected):
        argv=cmd+['image','inspect']+(['--platform','linux/amd64'] if selected else [])+['--format',oi.FORMAT,ref]
        return oi.image_observation(run(argv,timeout=10))
    out['actual_imported_images']=oi.observe_imports(inspect,locks,proofs,loaded,chain)
    out.update(offline_import_identity_pass=True,hub_direct_preflight_pass=False,hub_direct_status=loaded['hub_direct_status'],hub_direct_preflight_sha256=loaded['hub_direct_preflight_sha256'],hub_diagnosis_sha256=loaded['hub_diagnosis_sha256'],source_lock_sha256=oi.SOURCE_LOCK_SHA,persistent_import_reinspection=(loaded['boot_id_sha256']!=boot_sha),actual_browser_sandbox_not_tested=True)
    # Private admission receipt returned to caller; never printed or included in public artifacts.
    fresh=pth.stat();require((fresh.st_dev,fresh.st_ino,fresh.st_uid,fresh.st_gid,fresh.st_mode)==(s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode),'SOCKET_CHANGED_DURING_PREFLIGHT')
    require(cc('info','--format','{{.ID}}')==did,'DAEMON_CHANGED_DURING_PREFLIGHT')
    return {'schema':'a31-ecs-offline-host-preflight-v1','offline_import_receipt_sha256':a.import_receipt_sha,'offline_source_lock_sha256':oi.SOURCE_LOCK_SHA,'offline_persistent_import_authorized':a.allow_persistent_import,'offline_persistent_import_reinspect':loaded['boot_id_sha256']!=boot_sha,'hub_diagnosis_sha256':loaded['hub_diagnosis_sha256'],'machine_sha256':machine_sha,'boot_id_sha256':boot_sha,'uid':1000,'gid':1000,'groups':GROUPS.copy(),'socket':{'canonical':'/run/docker.sock','uid':0,'gid':121,'mode':0o660,'device':fresh.st_dev,'inode':fresh.st_ino},'daemon_id':did,'docker_server':version,'compose_version':compose,'outer_deadline_unix_ns':a.outer_deadline_unix_ns,'resource_projection':{'cpu_count':cpus,'available_memory_bytes':int(mem.group(1))*1024,'docker_free_bytes':out['resources']['docker_filesystem']['free_bytes'],'workspace_free_bytes':out['resources']['workspace_filesystem']['free_bytes']}}

def private_receipt(path, workspace, obj):
    p=Path(path); w=Path(workspace)
    require(p.is_absolute() and p.parent==w and p.parent.resolve(strict=True)==p.parent,'PRIVATE_RECEIPT_PATH')
    st=p.parent.stat(); require(st.st_uid==st.st_gid==1000 and stat.S_IMODE(st.st_mode)==0o700,'PRIVATE_RECEIPT_PARENT')
    data=(json.dumps(obj,sort_keys=True,separators=(',',':'))+'\n').encode()
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f: f.write(data); f.flush(); os.fsync(f.fileno())
    require(stat.S_IMODE(p.stat().st_mode)==0o600 and p.stat().st_uid==p.stat().st_gid==1000 and sha(p.read_bytes())==sha(data),'PRIVATE_RECEIPT_VERIFY')
    return sha(data)

def main():
    ap=argparse.ArgumentParser(description='A3.1 ECS offline-image host-only admission; no direct registry probe, no Docker writes')
    ap.add_argument('--authorized-window',action='store_true');ap.add_argument('--instance',required=True);ap.add_argument('--machine-sha',required=True);ap.add_argument('--daemon',required=True);ap.add_argument('--docker',required=True);ap.add_argument('--window-start-unix-ns',required=True,type=int);ap.add_argument('--outer-deadline-unix-ns',required=True,type=int);ap.add_argument('--workspace',required=True)
    ap.add_argument('--host-only',action='store_true');ap.add_argument('--allow-persistent-import',action='store_true');ap.add_argument('--private-receipt',required=True);ap.add_argument('--source-proof-dir',required=True);ap.add_argument('--import-receipt',required=True);ap.add_argument('--import-receipt-sha',required=True);ap.add_argument('--browser-manifest',required=True)
    a=ap.parse_args();out={'preflight_pass':False,'offline_host_admission_pass':False,'actual_browser_pass':False,'resource_review_required':True,'current_gate':'admission','hub_direct_preflight_pass':False}
    try:
        require(a.authorized_window and a.host_only and re.fullmatch(r'i-[a-z0-9]{12,}',a.instance) and valid_sha(a.machine_sha) and re.fullmatch(r'[A-Za-z0-9:-]{8,128}',a.daemon) and valid_sha(a.import_receipt_sha),'EXPLICIT_WINDOW_IDENTITY')
        out['runner_budget_before_preflight']=budget(a.window_start_unix_ns,a.outer_deadline_unix_ns,time.time_ns())
        signal.signal(signal.SIGALRM,lambda *_: (_ for _ in ()).throw(Gate('PREFLIGHT_TOTAL_TIMEOUT')));signal.alarm(45)
        private=host_probe(a,out)
        out['current_gate']='private_admission_receipt';recorded=time.time_ns();private['window_start_unix_ns']=a.window_start_unix_ns;private['recorded_unix_ns']=recorded;private['runner_budget_seconds']=budget(a.window_start_unix_ns,a.outer_deadline_unix_ns,recorded+10*10**9)
        out['runner_budget_after_preflight']=private['runner_budget_seconds'];out['private_host_preflight_sha256']=private_receipt(a.private_receipt,a.workspace,private)
        signal.alarm(0);out.update(offline_host_admission_pass=True,current_gate='complete',actual_image_pull_not_tested=True,actual_apt_build_not_tested=True,actual_browser_sandbox_not_tested=True,resource_review_required=True,public_metadata_probe_executed=False)
        # Never set old direct-preflight pass true when registry access was blocked.
        print(json.dumps(out,sort_keys=True));return 0
    except BaseException as e:
        signal.alarm(0);out['error_code']=str(e) if isinstance(e,(Gate,oi.OfflineGate)) and re.fullmatch(r'[A-Za-z0-9_]+',str(e)) else type(e).__name__;print(json.dumps(out,sort_keys=True));return 1

if __name__=='__main__':sys.exit(main())
