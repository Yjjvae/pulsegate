#!/usr/bin/env python3
"""A3.1 WSL2-only host and OCI identity adapter. No Docker writes/network."""
import argparse, errno, grp, json, os, platform, pwd, re, signal, stat, sys, time
from pathlib import Path
from helper_origin import preflight as q

MANIFEST=q.PINS['browser'][1]
CONFIG=q.BROWSER_CONFIG
BROWSER='mcr.microsoft.com/playwright/python@'+MANIFEST
MANIFEST_FILE='browser-amd64-manifest.json'
MANIFEST_URL=q.MCR+'playwright/python/manifests/'+MANIFEST
MANIFEST_MEDIA={'application/vnd.oci.image.manifest.v1+json','application/vnd.docker.distribution.manifest.v2+json'}
CONFIG_MEDIA={'application/vnd.oci.image.config.v1+json','application/vnd.docker.container.image.v1+json'}
OCI_INDEX_MEDIA={'application/vnd.oci.image.index.v1+json','application/vnd.docker.distribution.manifest.list.v2+json'}
WSL_SCHEMA='a31-wsl-host-preflight-v1'
HOST_KEYS={'kernel_release','machine_sha256','boot_id_sha256','uid','gid','groups','docker_gid','socket','daemon_id','docker_server','compose_version','docker_binary','compose_binary','storage_driver','storage_driver_type'}
RECEIPT_KEYS={'schema','host_identity_sha256','host','window_start_unix_ns','recorded_unix_ns','outer_deadline_unix_ns','runner_budget_seconds','resource_projection'}

def digest(value):return isinstance(value,str) and re.fullmatch(r'sha256:[a-f0-9]{64}',value) is not None

def canon(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

def identity(h):
    q.require(type(h) is dict and set(h)==HOST_KEYS,'WSL_HOST_SCHEMA')
    q.require(isinstance(h['kernel_release'],str) and h['kernel_release'].endswith('-microsoft-standard-WSL2'),'WSL_KERNEL')
    q.require(q.valid_sha(h['machine_sha256']) and q.valid_sha(h['boot_id_sha256']),'WSL_MACHINE_BOOT')
    q.require(type(h['uid']) is int and type(h['gid']) is int and h['uid']==h['gid']==1000,'WSL_ACCOUNT')
    g=h['groups'];dg=h['docker_gid']
    q.require(type(g) is list and all(type(x) is int and x>=0 for x in g) and g==sorted(set(g)) and type(dg) is int and dg>0 and dg!=1000 and dg in g and 1000 in g,'WSL_ACCOUNT_GROUPS')
    s=h['socket']
    q.require(type(s) is dict and set(s)=={'canonical','uid','gid','mode','device','inode'} and s['canonical']=='/run/docker.sock' and all(type(s[k]) is int for k in ('uid','gid','mode','device','inode')) and s['uid']==0 and s['gid']==dg and s['mode']==0o660 and s['device']>0 and s['inode']>0,'WSL_SOCKET_IDENTITY')
    q.require(isinstance(h['daemon_id'],str) and re.fullmatch(r'[A-Za-z0-9:-]{8,128}',h['daemon_id']) is not None,'WSL_DAEMON_ID')
    q.require(h['docker_server']=='29.1.3' and isinstance(h['compose_version'],str) and h['compose_version'].startswith('Docker Compose version 2.40.3') and h['docker_binary']=='/usr/bin/docker' and h['compose_binary']=='/usr/libexec/docker/cli-plugins/docker-compose' and h['storage_driver']=='overlayfs' and h['storage_driver_type']=='io.containerd.snapshotter.v1','WSL_DOCKER_VERSION_STORE')
    return q.sha(canon(h))

def require_host(h,expected):
    actual=identity(h)
    q.require(q.valid_sha(expected) and actual==expected,'APPROVED_WSL_IDENTITY_MISMATCH')
    return actual

def validate_manifest(raw,expected_manifest=MANIFEST,expected_config=CONFIG,expected_bytes=q.BROWSER_COMPRESSED,expected_layers=4):
    # The live caller always uses the fixed defaults. Parameters permit only pure synthetic tests.
    q.require(isinstance(raw,bytes) and 0<len(raw)<=65536 and 'sha256:'+q.sha(raw)==expected_manifest,'BROWSER_RAW_MANIFEST_HASH')
    x=q.json_unique(raw)
    q.require(type(x) is dict and x.get('schemaVersion')==2 and x.get('mediaType') in MANIFEST_MEDIA,'BROWSER_RAW_MANIFEST_TYPE')
    cfg=x.get('config')
    q.require(type(cfg) is dict and cfg.get('mediaType') in CONFIG_MEDIA and cfg.get('digest')==expected_config and type(cfg.get('size')) is int and cfg['size']>0,'BROWSER_CONFIG_DESCRIPTOR')
    ls=x.get('layers')
    q.require(type(ls) is list and len(ls)==expected_layers and all(type(z) is dict and digest(z.get('digest')) and type(z.get('size')) is int and z['size']>0 for z in ls),'BROWSER_LAYER_DESCRIPTORS')
    q.require(len({z['digest'] for z in ls})==expected_layers and sum(z['size'] for z in ls)==expected_bytes,'BROWSER_LAYER_LOCK')
    return {'manifest_digest':expected_manifest,'manifest_bytes':len(raw),'media_type':x['mediaType'],'config_digest':expected_config,'config_bytes':cfg['size'],'layer_count':expected_layers,'compressed_layer_bytes':expected_bytes}

def manifest_file(path):
    p=Path(path);s=p.lstat()
    q.require(p.is_absolute() and p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid() and s.st_gid==os.getegid() and stat.S_IMODE(s.st_mode)==0o600 and 0<s.st_size<=65536,'BROWSER_MANIFEST_FILE')
    return validate_manifest(p.read_bytes())

def check_descriptor(desc,chain,*,running=False):
    q.require(type(desc) is dict and desc.get('digest')==chain['manifest_digest'] and desc.get('mediaType')==chain['media_type'] and type(desc.get('size')) is int and desc['size']==chain['manifest_bytes'],'BROWSER_OCI_DESCRIPTOR')
    p=desc.get('platform')
    # Moby 29.1.3 supplies the actual container image platform if needed.
    if running or p is not None:
        q.require(type(p) is dict and p.get('os')=='linux' and p.get('architecture')=='amd64' and p.get('variant','') in ('','v1'),'BROWSER_OCI_PLATFORM')
    return True

def check_browser_image(item,chain):
    q.require(type(item) is dict and item.get('Id')==chain['manifest_digest'] and item.get('Os')=='linux' and item.get('Architecture')=='amd64','BROWSER_CONTAINERD_IMAGE_ID')
    q.require(type(item.get('RepoDigests')) is list and BROWSER in item['RepoDigests'],'BROWSER_REPO_DIGEST')
    check_descriptor(item.get('Descriptor'),chain)
    return {**chain,'daemon_image_id':item['Id'],'platform':'linux/amd64','manifest_to_config_link_verified':True,'raw_config_blob_independently_read':False}

def check_running_image(cid,image_id,descriptor,chain):
    q.require(isinstance(cid,str) and re.fullmatch(r'[a-f0-9]{64}',cid) is not None and image_id==chain['manifest_digest'],'BROWSER_RUNNING_IMAGE_ID')
    check_descriptor(descriptor,chain,running=True)
    return {'cid':cid,'image_id':image_id,'manifest_digest':descriptor['digest'],'config_digest_from_verified_manifest':chain['config_digest'],'platform':'linux/amd64','descriptor_verified':True}

def socket_observation():
    p=Path('/var/run/docker.sock');resolved=p.resolve(strict=True);s=p.stat()
    q.require(not p.is_symlink() and resolved==Path('/run/docker.sock') and stat.S_ISSOCK(s.st_mode) and os.access(resolved,os.R_OK|os.W_OK),'WSL_SOCKET_PATH')
    try:acl=os.getxattr(resolved,'system.posix_acl_access')
    except OSError as e:q.require(e.errno in (errno.ENODATA,errno.EOPNOTSUPP,errno.ENOTSUP),'WSL_SOCKET_ACL_UNKNOWN')
    else:q.require(not acl,'WSL_SOCKET_ACL_PRESENT')
    return {'canonical':str(resolved),'uid':s.st_uid,'gid':s.st_gid,'mode':stat.S_IMODE(s.st_mode),'device':s.st_dev,'inode':s.st_ino}

def observe(workspace=None):
    q.require(platform.system()=='Linux' and platform.machine()=='x86_64' and sys.version_info>=(3,10) and platform.release().endswith('-microsoft-standard-WSL2'),'WSL_ACTUAL_PLATFORM')
    q.require(os.getuid()==os.geteuid()==os.getgid()==os.getegid()==1000,'WSL_EFFECTIVE_ACCOUNT')
    p=pwd.getpwuid(1000);q.require(p.pw_uid==p.pw_gid==1000,'WSL_ACCOUNT_RECORD')
    home=Path(p.pw_dir);q.require(home.is_absolute() and home.resolve()==home and home.is_dir() and home.parent==Path('/home'),'WSL_HOME')
    q.root_secure_path(home.parent);st=home.stat();q.require(st.st_uid==st.st_gid==1000 and not stat.S_IMODE(st.st_mode)&0o022,'WSL_HOME_OWNER_MODE')
    if workspace is not None:q.private_workspace(home,Path(workspace),1000,1000)
    s=socket_observation();dg=grp.getgrnam('docker').gr_gid;groups=sorted(set(os.getgroups())|{os.getgid()})
    # Validate privileged socket ownership/membership before any daemon call.
    q.require(s['uid']==0 and s['gid']==dg and s['mode']==0o660 and dg in groups,'WSL_DOCKER_SOCKET_GROUP')
    d=q.docker_path('/usr/bin/docker');base=[str(d),'--host','unix:///var/run/docker.sock']
    cc=lambda *a:q.run(base+list(a))
    q.require(q.run(['/usr/bin/curl','--noproxy','*','--unix-socket','/var/run/docker.sock','--max-time','4','-fsS','http://localhost/_ping'])=='OK','WSL_DOCKER_PING')
    plugins=q.json_unique(cc('info','--format','{{json .ClientInfo.Plugins}}'))
    q.require(type(plugins) is list,'WSL_COMPOSE_PLUGIN_METADATA');compose_paths=[x.get('Path') for x in plugins if type(x) is dict and x.get('Name')=='compose']
    q.require(compose_paths==['/usr/libexec/docker/cli-plugins/docker-compose'],'WSL_SYSTEM_COMPOSE_PATH')
    plugin=q.root_secure_path(Path(compose_paths[0]),executable=True)
    fields=cc('info','--format','{{.ID}}|{{.Driver}}|{{json .DriverStatus}}|{{.DockerRootDir}}').split('|')
    q.require(len(fields)==4,'WSL_DOCKER_INFO_SCHEMA');did,driver,status,dataroot=fields;status=q.json_unique(status)
    q.require(type(status) is list and ['driver-type','io.containerd.snapshotter.v1'] in status and driver=='overlayfs','WSL_CONTAINERD_STORE')
    server=cc('version','--format','{{.Server.Version}}');compose=cc('compose','version')
    root=Path(dataroot);q.require(root.is_absolute() and root.is_dir(),'WSL_DOCKER_ROOTDIR')
    h={'kernel_release':platform.release(),'machine_sha256':q.sha(Path('/etc/machine-id').read_bytes()),'boot_id_sha256':q.sha(Path('/proc/sys/kernel/random/boot_id').read_bytes()),'uid':1000,'gid':1000,'groups':groups,'docker_gid':dg,'socket':s,'daemon_id':did,'docker_server':server,'compose_version':compose,'docker_binary':str(d),'compose_binary':str(plugin),'storage_driver':driver,'storage_driver_type':'io.containerd.snapshotter.v1'}
    lock=identity(h)
    q.require(socket_observation()==s and cc('info','--format','{{.ID}}')==did,'WSL_DAEMON_OR_SOCKET_CHANGED')
    mem=re.search(r'^MemAvailable:\s+(\d+) kB$',Path('/proc/meminfo').read_text(),re.M)
    q.require(mem is not None,'WSL_MEMAVAILABLE');cpus=len(os.sched_getaffinity(0));q.require(cpus>0,'WSL_CPU_AFFINITY')
    running=cc('info','--format','{{.ContainersRunning}}');q.require(running.isdecimal(),'WSL_RUNNING_COUNT')
    res={'cpu_count':cpus,'available_memory_bytes':int(mem.group(1))*1024,'docker_free_bytes':q.disk_free(root)['free_bytes'],'workspace_free_bytes':q.disk_free(Path(workspace) if workspace else home)['free_bytes']}
    q.require(all(type(v) is int and v>0 for v in res.values()),'WSL_RESOURCE_PROJECTION')
    userns=q.optional_int('/proc/sys/kernel/unprivileged_userns_clone');maxns=q.optional_int('/proc/sys/user/max_user_namespaces');q.require(userns!=0 and (maxns is None or maxns>0),'WSL_USERNS_DISABLED')
    return h,lock,res,int(running),{'unprivileged_userns_clone':userns,'max_user_namespaces':maxns,'actual_browser_sandbox_not_tested':True}

def cache_probe():
    base=['/usr/bin/docker','--host','unix:///var/run/docker.sock'];out={}
    for key,(repo,pin) in list(q.PINS.items())+[('ubuntu',('library/ubuntu','24.04'))]:
        image=BROWSER if key=='browser' else key+'@'+pin if key!='ubuntu' else 'ubuntu:24.04'
        raw=q.run(base+['image','inspect','--format','{{json .Id}}|{{json .RepoDigests}}|{{json .Os}}|{{json .Architecture}}|{{json .Size}}|{{json .Descriptor}}',image],absent_ok=True)
        if raw is None:out[key]={'present':False};continue
        fields=raw.split('|');q.require(len(fields)==6,'WSL_CACHE_SCHEMA');iid,rd,system,arch,size,desc=map(q.json_unique,fields)
        q.require(digest(iid) and system=='linux' and arch=='amd64' and type(size) is int and size>0 and type(desc) is dict and desc.get('digest')==iid and desc.get('mediaType') in (MANIFEST_MEDIA|OCI_INDEX_MEDIA) and type(desc.get('size')) is int and desc['size']>0,'WSL_CACHE_DESCRIPTOR')
        if key!='ubuntu':q.require(iid==pin and type(rd) is list and any(isinstance(d,str) and d.endswith('@'+pin) for d in rd),'WSL_CACHE_PIN')
        if key=='browser':q.require(BROWSER in rd and desc.get('mediaType') in MANIFEST_MEDIA,'WSL_BROWSER_CACHE_PIN')
        out[key]={'present':True,'size_bytes':size,'digest_verified':key!='ubuntu','descriptor_digest':iid,'descriptor_media_type':desc['mediaType']}
    return out

def make_receipt(host,expected,res,start,deadline,now):
    require_host(host,expected)
    return {'schema':WSL_SCHEMA,'host_identity_sha256':expected,'host':host,'window_start_unix_ns':start,'outer_deadline_unix_ns':deadline,'recorded_unix_ns':now,'runner_budget_seconds':q.budget(start,deadline,now+10*10**9),'resource_projection':res}

def verify_receipt(r,observed,expected,budget,now):
    q.require(type(r) is dict and set(r)==RECEIPT_KEYS and r['schema']==WSL_SCHEMA and r['host_identity_sha256']==expected,'WSL_RECEIPT_SCHEMA')
    require_host(r['host'],expected);require_host(observed,expected);q.require(r['host']==observed,'WSL_RECEIPT_HOST_CHANGED')
    keys=('window_start_unix_ns','recorded_unix_ns','outer_deadline_unix_ns','runner_budget_seconds')
    q.require(all(type(r[k]) is int for k in keys) and type(budget) is int and type(now) is int,'WSL_RECEIPT_BUDGET_TYPE')
    a,b,d=r['window_start_unix_ns'],r['recorded_unix_ns'],r['outer_deadline_unix_ns']
    q.require(0<d-a<=3600*10**9 and a<=b<=now and now-b<=60*10**9 and 2700<=budget<=r['runner_budget_seconds']<=3300 and now+(budget+300)*10**9<=d,'WSL_RECEIPT_BUDGET')
    z=r['resource_projection'];q.require(type(z) is dict and set(z)=={'cpu_count','available_memory_bytes','docker_free_bytes','workspace_free_bytes'} and all(type(v) is int and v>0 for v in z.values()),'WSL_RECEIPT_RESOURCES')
    return r

def main():
    ap=argparse.ArgumentParser(description=__doc__);mode=ap.add_mutually_exclusive_group(required=True);mode.add_argument('--inspect-only',action='store_true');mode.add_argument('--admit',action='store_true')
    ap.add_argument('--authorized-window',action='store_true');ap.add_argument('--workspace');ap.add_argument('--expected-host-sha');ap.add_argument('--window-start-unix-ns',type=int);ap.add_argument('--outer-deadline-unix-ns',type=int);ap.add_argument('--private-receipt')
    a=ap.parse_args();out={'actual_browser_read_pass':False,'A3_1_full_pass':False,'wsl_host_inspected':False}
    try:
        q.require(q.sha((Path(__file__).parent/'helper_origin/preflight.py').read_bytes())=='fee96be5a143104687ad5b5092a9cad1a9b33e9437c37e4f0582be87be604713','REVIEWED_HELPER_LOCK')
        signal.signal(signal.SIGALRM,lambda *_: (_ for _ in ()).throw(q.Gate('WSL_PREFLIGHT_TOTAL_TIMEOUT')));signal.alarm(45)
        if a.admit:q.require(a.authorized_window and a.workspace and a.private_receipt and q.valid_sha(a.expected_host_sha),'WSL_ADMISSION_ARGS');q.budget(a.window_start_unix_ns,a.outer_deadline_unix_ns,time.time_ns())
        h,hsha,res,running,userns=observe(a.workspace if a.admit else None);cache=cache_probe();out.update(wsl_host_inspected=True,observed_identity_sha256=hsha,resource_projection=res,running_container_count=running,userns_preliminary=userns,local_image_cache=cache,host_socket_acl_absent=True,actual_runtime_not_tested=True)
        if a.admit:
            require_host(h,a.expected_host_sha);q.require(all(cache[k]['present'] for k in q.PINS),'WSL_PINNED_CACHE_INCOMPLETE')
            h2,same,res2,running2,_=observe(a.workspace);q.require(h2==h and same==hsha,'WSL_HOST_CHANGED_BEFORE_RECEIPT')
            out.update(resource_projection=res2,running_container_count=running2)
            now=time.time_ns();receipt=make_receipt(h,a.expected_host_sha,res2,a.window_start_unix_ns,a.outer_deadline_unix_ns,now)
            out['private_host_preflight_sha256']=q.private_receipt(a.private_receipt,a.workspace,receipt);out['runner_budget_seconds']=receipt['runner_budget_seconds']
        signal.alarm(0);print(json.dumps(out,sort_keys=True));return 0
    except BaseException as e:
        signal.alarm(0);out['error_code']=str(e) if isinstance(e,q.Gate) and re.fullmatch(r'[A-Za-z0-9_]+',str(e)) else type(e).__name__;print(json.dumps(out,sort_keys=True));return 1

if __name__=='__main__':sys.exit(main())
