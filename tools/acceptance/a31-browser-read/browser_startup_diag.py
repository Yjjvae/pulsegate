"""Fixed safe startup diagnostics for the pinned, isolated A3.1 browser worker."""
import importlib, importlib.metadata, json, os, re, stat, struct, subprocess, sys, sysconfig
from pathlib import Path

UID=GID=1001
DEPS=Path('/a31-pydeps')
TMP=Path('/tmp')
DEPS_BYTES=384*1024**2
TMP_BYTES=768*1024**2
MIN_FREE_BYTES=180*1024**2
MIN_FREE_INODES=3000
VERSIONS={'typing_extensions':'4.16.0','pyee':'13.0.1','greenlet':'3.5.5','playwright':'1.62.0'}
SHELL_PHASES=frozenset(('shell_arguments','shell_identity','shell_home','shell_mount_probe','shell_dependency_directory','wheel_sha','offline_dependency_install','python_entry','result_write'))
PHASES=('mount_preflight','worker_admission','runtime_isolation','python_abi','dependency_metadata','typing_extensions_import','pyee_import','greenlet_native','greenlet_import','playwright_import','playwright_sync_api_import','node_driver','bundle_manifest','driver_sync_context','chromium_launch','chromium_version','context_setup','cdp_setup','login','account_and_seed','css','browser_api_basic_auth','network_audit','closing_browser','complete')
CHECKS=frozenset(('tmp_noexec','tmp_nosuid','tmp_nodev','tmp_size_exact','deps_exec','deps_nosuid','deps_nodev','deps_writable','deps_size_exact','deps_owner_mode','distinct_mount_devices','deps_free_bytes','deps_free_inodes','python_312_amd64','packages_exact_target','typing_extensions_target','pyee_target','greenlet_native_elf','greenlet_native_mapping','greenlet_target','playwright_target','playwright_sync_api_target','node_driver_exact','node_elf','node_executable','node_version_ok','bundle_manifest_ok','chromium_sandbox_requested','browser_version_exact'))
EXCEPTIONS=frozenset(('GateError','StartupGate','ImportError','ModuleNotFoundError','OSError','PermissionError','FileNotFoundError','TimeoutError','Error','ValueError','TypeError','RuntimeError','CalledProcessError','TimeoutExpired','OtherError'))
CATEGORIES=frozenset(('gate_rejected','native_map_denied','missing_module','native_abi_mismatch','native_undefined_symbol','other_import_error','permission_denied','chromium_no_usable_sandbox','chromium_namespace_denied','chromium_missing_binary','timeout','other_error'))
class StartupGate(Exception): pass
def need(ok):
    if not ok: raise StartupGate('startup_gate')
def classify(exc):
    name=type(exc).__name__; cls=name if name in EXCEPTIONS else 'OtherError'
    # Never retain arbitrary strings, paths, URLs, credentials or command text.
    t=str(exc).lower()
    if isinstance(exc,ImportError):
        if 'failed to map segment' in t or 'cannot map segment' in t: cat='native_map_denied'
        elif 'no module named' in t or isinstance(exc,ModuleNotFoundError): cat='missing_module'
        elif 'undefined symbol' in t: cat='native_undefined_symbol'
        elif 'wrong elf class' in t or 'glibc_' in t or 'wrong architecture' in t or 'invalid elf' in t: cat='native_abi_mismatch'
        else: cat='other_import_error'
    elif cls in ('GateError','StartupGate'): cat='gate_rejected'
    elif 'no usable sandbox' in t: cat='chromium_no_usable_sandbox'
    elif 'failed to move to new namespace' in t or ('namespace' in t and 'operation not permitted' in t): cat='chromium_namespace_denied'
    elif 'executable doesn' in t and 'exist' in t: cat='chromium_missing_binary'
    elif isinstance(exc,PermissionError) or 'permission denied' in t: cat='permission_denied'
    elif isinstance(exc,(TimeoutError,subprocess.TimeoutExpired)) or cls=='TimeoutError': cat='timeout'
    else: cat='other_error'
    return cls,cat

def private_result_dir(mode):
    need(mode in ('direct','proxy'));p=Path('/tmp/a31-results-'+mode);s=p.lstat()
    need(p.resolve()==p and stat.S_ISDIR(s.st_mode) and not p.is_symlink() and s.st_uid==UID and s.st_gid==GID and stat.S_IMODE(s.st_mode)==0o700 and os.getuid()==os.geteuid()==UID and os.getgid()==os.getegid()==GID)
    return p

def mount_projection(tmp,dep,ts,ds):
    return {'tmp_noexec':bool(tmp.f_flag&os.ST_NOEXEC),'tmp_nosuid':bool(tmp.f_flag&os.ST_NOSUID),'tmp_nodev':bool(tmp.f_flag&os.ST_NODEV),'tmp_size_exact':tmp.f_frsize*tmp.f_blocks==TMP_BYTES,
      'deps_exec':not bool(dep.f_flag&os.ST_NOEXEC),'deps_nosuid':bool(dep.f_flag&os.ST_NOSUID),'deps_nodev':bool(dep.f_flag&os.ST_NODEV),'deps_writable':not bool(dep.f_flag&os.ST_RDONLY),
      'deps_size_exact':dep.f_frsize*dep.f_blocks==DEPS_BYTES,'deps_owner_mode':stat.S_ISDIR(ds.st_mode) and ds.st_uid==UID and ds.st_gid==GID and stat.S_IMODE(ds.st_mode)==0o700,
      'distinct_mount_devices':ts.st_dev!=ds.st_dev,'deps_free_bytes':dep.f_bavail*dep.f_frsize>=MIN_FREE_BYTES,'deps_free_inodes':dep.f_favail>=MIN_FREE_INODES}

MOUNT_CHECKS=frozenset(('tmp_noexec','tmp_nosuid','tmp_nodev','tmp_size_exact','deps_exec','deps_nosuid','deps_nodev','deps_writable','deps_size_exact','deps_owner_mode','distinct_mount_devices','deps_free_bytes','deps_free_inodes'))
def valid_doc(d,mode):
    need(type(d) is dict and set(d)=={'schema','mode','phase','stages','checks','passed','exception_class','category','result_write_ok'} and d['schema']=='a31-browser-startup-diag-v1' and d['mode']==mode)
    st=d['stages'];need(type(st) is list and st and st[0]=='mount_preflight' and all(x in PHASES for x in st) and len(st)==len(set(st)) and [PHASES.index(x) for x in st]==sorted(PHASES.index(x) for x in st) and d['phase']==st[-1])
    need(type(d['checks']) is dict and set(d['checks'])<=CHECKS and all(type(v) is bool for v in d['checks'].values()))
    need(type(d['passed']) is bool and (d['result_write_ok'] is None or type(d['result_write_ok']) is bool))
    need((d['exception_class'] is None and d['category'] is None) or (d['exception_class'] in EXCEPTIONS and d['category'] in CATEGORIES))
    if d['passed']:
        need(st==list(PHASES) and set(d['checks'])==CHECKS and all(d['checks'].values()) and d['exception_class'] is None and d['result_write_ok'] is True)
    return d

class Diagnostic:
    def __init__(self,mode,initial=False):
        self.mode=mode;self.path=private_result_dir(mode)/'startup-diagnostic.json'
        if initial:
            need(not self.path.exists() and not self.path.is_symlink())
            self.data={'schema':'a31-browser-startup-diag-v1','mode':mode,'phase':'mount_preflight','stages':['mount_preflight'],'checks':{},'passed':False,'exception_class':None,'category':None,'result_write_ok':None}
            self.save()
        else:
            st=self.path.lstat();need(self.path.resolve()==self.path and stat.S_ISREG(st.st_mode) and st.st_uid==UID and st.st_gid==GID and stat.S_IMODE(st.st_mode)==0o600 and st.st_size<=8192)
            self.data=valid_doc(json.loads(self.path.read_bytes()),mode)
            need(self.data['phase']=='mount_preflight' and set(self.data['checks'])==MOUNT_CHECKS and all(self.data['checks'].values()) and self.data['exception_class'] is None)
    def save(self):
        valid_doc(self.data,self.mode)
        tmp=self.path.with_name('startup-diagnostic.new')
        fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as f:json.dump(self.data,f,sort_keys=True,separators=(',',':'));f.write('\n')
        os.replace(tmp,self.path)
    def advance(self,stage):
        need(stage in PHASES and stage not in self.data['stages'] and PHASES.index(stage)>PHASES.index(self.data['phase']))
        self.data['phase']=stage;self.data['stages'].append(stage);self.save()
    def flags(self,d):
        need(set(d)<=CHECKS and all(type(x) is bool for x in d.values()))
        self.data['checks'].update(d);self.save();need(all(d.values()))
    def fail(self,e):
        if self.data['exception_class'] is None:self.data['exception_class'],self.data['category']=classify(e)
        self.data['passed']=False;self.save()
    def result_written(self,ok):
        self.data['result_write_ok']=ok;self.save()
    def complete(self):
        self.advance('complete');self.data['passed']=True;self.save()
    def package_metadata(self):
        path=DEPS/self.mode
        ok=os.environ.get('PYTHONPATH')==str(path) and sys.version_info[:2]==(3,12) and os.uname().machine=='x86_64'
        self.flags({'python_312_amd64':bool(ok)})
        names={'typing_extensions':'typing-extensions','pyee':'pyee','greenlet':'greenlet','playwright':'playwright'}
        self.flags({'packages_exact_target':all(importlib.metadata.distribution(names[k]).version==v and Path(importlib.metadata.distribution(names[k]).locate_file('')).resolve()==path for k,v in VERSIONS.items())})
    def module(self,name,key):
        m=importlib.import_module(name);p=Path(m.__file__).resolve()
        self.flags({key:(DEPS/self.mode) in p.parents and p.is_file()})
        return m
    def greenlet_native(self):
        p=DEPS/self.mode/'greenlet'/('_greenlet'+sysconfig.get_config_var('EXT_SUFFIX'))
        self.flags({'greenlet_native_elf':elf_amd64(p),'greenlet_native_mapping':p.is_file() and not bool(os.statvfs(p).f_flag&os.ST_NOEXEC) and os.access(p,os.R_OK)})
    def node(self,playwright):
        root=Path(playwright.__file__).resolve().parent
        p=root/'driver/node';cli=root/'driver/package/cli.js'
        driver=importlib.import_module('playwright._impl._driver')
        self.flags({'node_driver_exact':driver_paths_exact(root,driver)})
        self.flags({'node_elf':elf_amd64(p),'node_executable':p.is_file() and os.access(p,os.R_OK|os.X_OK) and not bool(os.statvfs(p).f_flag&os.ST_NOEXEC)})
        q=subprocess.run([str(p),'--version'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5,check=False)
        self.flags({'node_version_ok':q.returncode==0 and re.fullmatch(rb'v[0-9]+\.[0-9]+\.[0-9]+',q.stdout.strip()) is not None})
def driver_paths_exact(root,driver):
    # Playwright v1.62.0 _driver.py:22-30 honors PLAYWRIGHT_NODEJS_PATH.
    # Reject any override even empty. Prove the actual driver API resolves the
    # native node and CLI precisely to the locked installed wheel bundle.
    try:
        if 'PLAYWRIGHT_NODEJS_PATH' in os.environ:return False
        root=Path(root);node=root/'driver/node';cli=root/'driver/package/cli.js'
        actual=driver.compute_driver_executable()
        return (type(actual) is tuple and len(actual)==2 and all(type(x) is str for x in actual)
                and Path(driver.__file__).resolve(strict=True)==root/'_impl/_driver.py'
                and all(x.is_file() and not x.is_symlink() and x.resolve(strict=True)==x for x in (node,cli))
                and Path(actual[0])==node and Path(actual[1])==cli and os.access(cli,os.R_OK))
    except (AttributeError,OSError,TypeError,ValueError):
        return False

def elf_amd64(p):
    try:
        if not p.is_file() or p.is_symlink():return False
        with p.open('rb') as f:b=f.read(20)
        return len(b)==20 and b[:6]==b'\x7fELF\x02\x01' and struct.unpack('<H',b[18:20])[0]==62
    except OSError:return False
def mount_check(mode):
    d=Diagnostic(mode,initial=True)
    try:
        need(TMP.resolve()==TMP and DEPS.resolve()==DEPS)
        d.flags(mount_projection(os.statvfs(TMP),os.statvfs(DEPS),TMP.stat(),DEPS.stat()))
        return 0
    except Exception as e:
        try:d.fail(e)
        except Exception:pass
        return 1
if __name__=='__main__':
    # Called by the fixed shell before wheel install, no secrets/arguments beyond mode.
    try:
        need(len(sys.argv)==3 and sys.argv[1]=='--mount-check')
        sys.exit(mount_check(sys.argv[2]))
    except Exception:sys.exit(1)
