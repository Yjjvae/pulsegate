#!/usr/bin/env python3
"""Read-only verified imported official OCI identity gates for ECS A3.1.
No transfer, image load, tag, pull, daemon or service operation is implemented here.
"""
import hashlib,json,os,re,stat
from pathlib import Path

HERE=Path(__file__).resolve().parent
SOURCE_LOCK_SHA='a4095949d587d665128c03801aabfd4d2420e7ec9d827fb22c507bb2e2898055'
PROOF_SHA={'redmine':'513b76ca84ee9341b105dfe8e275ebac0819e8b5f5dc6b5131532d5871f59a4d','postgres':'bb663bd359d2861ad2c00a198657ceafa20a077708739f5e164f0b9424f634b5','python':'768a21f714c9ad7edea179ea0127f2dd112296556ad213a77371aeab95e5cd15','ubuntu':'aed189e646cab2153ec5d1da78815ec45bc638443b63bccdb008c7b1701a9dd3'}
MANIFEST='sha256:51d31fdfacb0cff99a1a724152e34ae408d2bd4e7da310ff157450f49261cc59'
BROWSER_CONFIG='sha256:17c62ea0e231dc5999c470e5e0352549803953d2044b4b17c4cd2f56b4c1df88'
BROWSER='mcr.microsoft.com/playwright/python@'+MANIFEST
# Actual official digest-addressed cache root + amd64 inspect on the approved target;
# these config-derived DiffIDs were observed, not a second raw config blob read.
BROWSER_DIFF_IDS=['sha256:f103cd120fdd6cbc7f3d0e1d5bfb3e16290c32ead7b822d15c34460ecdf64b29','sha256:821cb4100c29ec3925855756e79c506607c5b1787d02fc1b63f7fd0ad029848a','sha256:bdd1b8bff587c84d9d6c46299ce6a08a6a0976f1c7f440227189c032cf36e5ad','sha256:c67d813839f1343e47b4e4a8aafbe71251c8179422d04977abf8f42634a10aab']
MANIFEST_MEDIA={'application/vnd.oci.image.manifest.v1+json','application/vnd.docker.distribution.manifest.v2+json'}
CONFIG_MEDIA={'application/vnd.oci.image.config.v1+json','application/vnd.docker.container.image.v1+json'}
INDEX_MEDIA={'application/vnd.oci.image.index.v1+json','application/vnd.docker.distribution.manifest.list.v2+json'}
HUB_PREFLIGHT_SHA='3186c7c4388c57b1ff40188f3924ed716b5161ca4861d948ff7663f698fd61a6'
# Original actual target diagnostic stdout bytes (one JSON line + LF), not a newly fabricated probe.
HUB_DIAGNOSIS_SHA='5b6d311b400799c1c743fb78198d6e9e1afb3b117884a61371053f520b89b249'
KEYS={'redmine','postgres','python','ubuntu'}
SOURCE_KEYS={'source','root_digest','root_size','manifest_digest','manifest_size','diff_ids'}
PROOF_KEYS={'verified','source','archive_sha256','archive_bytes','members','root_digest','root_size','manifest_digest','manifest_size','config_digest','config_size','platform','layers','unpacked_bytes','untagged'}
IMPORT_SCHEMA='a31-ecs-offline-import-v1'
# Actual remote preparation tool will emit this exact safe projection (never handwritten).
# It must be independently reviewed against the actual transfer/load/alias receipts.
IMPORT_KEYS={'schema','machine_sha256','boot_id_sha256','daemon_id','source_lock_sha256','hub_direct_preflight_sha256','hub_diagnosis_sha256','hub_direct_status','images'}
IMPORT_IMAGE_KEYS={'source_proof_sha256','target_proof_sha256','archive_sha256','archive_bytes','archive_digest_checked_before_load','load_rc','load_stream_no_unpack_error','ref','alias_created','alias_absence_verified','alias_verified_after','actual_root','actual_selected'}
FORMAT='{{json .Id}}|{{json .Descriptor}}|{{json .RepoTags}}|{{json .RepoDigests}}|{{json .Os}}|{{json .Architecture}}|{{json .RootFS}}'
DOCKERFILE_SHA='91f94880f2daf2d14dd0bd15e251bb84cdda009b3dbb42d197f70f010ee8ecf8'

class OfflineGate(Exception):pass

def need(ok,code):
    if not ok:raise OfflineGate(code)

def sha(raw):return hashlib.sha256(raw).hexdigest()
def hexsha(s):return isinstance(s,str) and re.fullmatch(r'[a-f0-9]{64}',s) is not None
def digest(s):return isinstance(s,str) and re.fullmatch(r'sha256:[a-f0-9]{64}',s) is not None
def positive(x):return type(x) is int and x>0

def unique_json(raw):
    def pairs(xs):
        d={}
        for k,v in xs:need(k not in d,'DUPLICATE_JSON_FIELD');d[k]=v
        return d
    return json.loads(raw,object_pairs_hook=pairs)

def read_private(path,maxsize=65536):
    p=Path(path);s=p.lstat()
    need(p.is_absolute() and p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid() and s.st_gid==os.getegid() and stat.S_IMODE(s.st_mode)==0o600 and 0<s.st_size<=maxsize,'PRIVATE_PROOF_FILE')
    parent=p.parent.lstat();need(stat.S_ISDIR(parent.st_mode) and parent.st_uid==os.geteuid() and parent.st_gid==os.getegid() and stat.S_IMODE(parent.st_mode)==0o700,'PRIVATE_PROOF_DIRECTORY')
    return p.read_bytes()

def source_locks(raw,expected=SOURCE_LOCK_SHA):
    need(sha(raw)==expected,'SOURCE_LOCK_HASH');x=unique_json(raw)
    need(type(x) is dict and set(x)==KEYS,'SOURCE_LOCK_SET')
    for key,v in x.items():
        need(type(v) is dict and set(v)==SOURCE_KEYS,'SOURCE_LOCK_FIELDS')
        need(v['source']==key+'@'+v['root_digest'] and digest(v['root_digest']) and digest(v['manifest_digest']) and positive(v['root_size']) and positive(v['manifest_size']),'SOURCE_LOCK_DIGEST')
        d=v['diff_ids'];need(type(d) is list and d and all(digest(a) for a in d),'SOURCE_LOCK_DIFFIDS')
        if v['root_digest']==v['manifest_digest']:need(v['root_size']==v['manifest_size'],'SOURCE_MANIFEST_ROOT_SIZE')
    return x

def validate_proof(raw,lock,expected_hash):
    need(sha(raw)==expected_hash,'SOURCE_PROOF_HASH');p=unique_json(raw)
    need(type(p) is dict and set(p)==PROOF_KEYS and p['verified'] is True and p['untagged'] is True and p['platform']=='linux/amd64','SOURCE_PROOF_SCHEMA')
    need(all(p[k]==lock[k] for k in ('source','root_digest','root_size','manifest_digest','manifest_size')),'SOURCE_PROOF_DESCRIPTOR')
    need(digest(p['archive_sha256']) and positive(p['archive_bytes']) and positive(p['members']) and digest(p['config_digest']) and positive(p['config_size']) and positive(p['unpacked_bytes']),'SOURCE_PROOF_ARCHIVE_CONFIG')
    ls=p['layers'];need(type(ls) is list and len(ls)==len(lock['diff_ids']) and all(type(a) is dict and set(a)=={'digest','bytes','diff_id','unpacked_bytes'} and digest(a['digest']) and digest(a['diff_id']) and positive(a['bytes']) and positive(a['unpacked_bytes']) for a in ls),'SOURCE_PROOF_LAYERS')
    need([a['diff_id'] for a in ls]==lock['diff_ids'] and sum(a['unpacked_bytes'] for a in ls)==p['unpacked_bytes'],'SOURCE_PROOF_DIFFIDS')
    return p

def descriptor_ok(desc,want,size,media,*,platform_required=False):
    need(type(desc) is dict and desc.get('digest')==want and type(desc.get('size')) is int and desc['size']==size and desc.get('mediaType') in media,'ACTUAL_OCI_DESCRIPTOR')
    p=desc.get('platform')
    if platform_required or p is not None:need(type(p) is dict and p.get('os')=='linux' and p.get('architecture')=='amd64' and p.get('variant','') in ('','v1'),'ACTUAL_OCI_PLATFORM')
    return True

def image_observation(raw):
    f=raw.strip().split('|');need(len(f)==7,'IMAGE_INSPECT_FIELDS')
    iid,desc,tags,rd,system,arch,root=map(unique_json,f)
    need(digest(iid) and type(desc) is dict and (tags is None or type(tags) is list) and (rd is None or type(rd) is list) and system=='linux' and arch=='amd64' and type(root) is dict and root.get('Type')=='layers' and type(root.get('Layers')) is list and all(digest(x) for x in root['Layers']),'IMAGE_INSPECT_SCHEMA')
    return {'Id':iid,'Descriptor':desc,'RepoTags':tags or [],'RepoDigests':rd or [],'Os':system,'Architecture':arch,'RootFS':root}

def direct_ref(key,ref,lock):
    return key!='ubuntu' and ref==lock['source']

def private_alias(key,ref):
    return isinstance(ref,str) and re.fullmatch(r'a31-offline\.invalid/pulsegate:[a-f0-9]{16}-'+re.escape(key),ref) is not None

def imported_image(key,item,lock,proof,ref,*,selected):
    need(type(item) is dict and set(item)=={'Id','Descriptor','RepoTags','RepoDigests','Os','Architecture','RootFS'},'IMPORTED_INSPECT_SCHEMA')
    need(all(type(item[k]) is list and all(isinstance(z,str) for z in item[k]) for k in ('RepoTags','RepoDigests')),'IMPORTED_INSPECT_REF_LIST')
    root=lock['root_digest'];child=lock['manifest_digest'];want=child if selected else root;size=lock['manifest_size'] if selected else lock['root_size'];media=MANIFEST_MEDIA if selected or root==child else INDEX_MEDIA
    need(item['Id']==want and item['Os']=='linux' and item['Architecture']=='amd64' and type(item['RootFS']) is dict and item['RootFS'].get('Type')=='layers' and item['RootFS'].get('Layers')==lock['diff_ids'],'IMPORTED_ACTUAL_ID_DIFFIDS')
    descriptor_ok(item['Descriptor'],want,size,media)
    if not selected:
        if direct_ref(key,ref,lock):need(ref in item['RepoDigests'],'IMPORTED_OFFICIAL_REF')
        else:need(private_alias(key,ref) and ref in item['RepoTags'],'IMPORTED_PRIVATE_ALIAS')
    return {'id':want,'descriptor_digest':item['Descriptor']['digest'],'descriptor_size':size,'descriptor_media_type':item['Descriptor']['mediaType'],'rootfs_diff_ids':item['RootFS']['Layers'],'platform':'linux/amd64','manifest_digest':child,'config_digest_from_verified_archive':proof['config_digest']}

def validate_import_receipt(raw,locks,proofs,expected,*,machine,boot,daemon,allow_persistent=False):
    need(hexsha(expected) and sha(raw)==expected,'IMPORT_RECEIPT_HASH');x=unique_json(raw)
    need(hexsha(machine) and hexsha(boot) and isinstance(daemon,str) and re.fullmatch(r'[A-Za-z0-9:-]{8,128}',daemon) is not None,'IMPORT_EXPECTED_HOST_SHAPE')
    need(type(x) is dict and set(x)==IMPORT_KEYS and x['schema']==IMPORT_SCHEMA and x['source_lock_sha256']==SOURCE_LOCK_SHA and x['machine_sha256']==machine and hexsha(x['boot_id_sha256']) and x['daemon_id']==daemon,'IMPORT_RECEIPT_HOST')
    need(type(allow_persistent) is bool and (x['boot_id_sha256']==boot or allow_persistent),'IMPORT_HISTORICAL_BOOT_REQUIRES_APPROVAL')
    need(x['hub_direct_preflight_sha256']==HUB_PREFLIGHT_SHA and x['hub_diagnosis_sha256']==HUB_DIAGNOSIS_SHA and x['hub_direct_status']=='TCP_443_TIMEOUT_BEFORE_TLS','IMPORT_HUB_DIRECT_STATUS')
    need(type(x['images']) is dict and set(x['images'])==KEYS,'IMPORT_IMAGE_SET')
    refs=set()
    for key,v in x['images'].items():
        lock=locks[key];proof=proofs[key];need(type(v) is dict and set(v)==IMPORT_IMAGE_KEYS,'IMPORT_IMAGE_FIELDS')
        need(v['source_proof_sha256']==PROOF_SHA[key] and v['target_proof_sha256']==PROOF_SHA[key] and v['archive_sha256']==proof['archive_sha256'] and v['archive_bytes']==proof['archive_bytes'] and v['archive_digest_checked_before_load'] is True and type(v['load_rc']) is int and v['load_rc']==0 and v['load_stream_no_unpack_error'] is True,'IMPORT_ARCHIVE_LOAD_EVIDENCE')
        ref=v['ref'];need(isinstance(ref,str) and ref not in refs,'IMPORT_REF_UNIQUE');refs.add(ref)
        if direct_ref(key,ref,lock):need(v['alias_created'] is False and v['alias_absence_verified'] is False and v['alias_verified_after'] is False,'IMPORT_OFFICIAL_REF_MODE')
        else:need(private_alias(key,ref) and ref=='a31-offline.invalid/pulsegate:'+proof['archive_sha256'].split(':')[1][:16]+'-'+key and v['alias_created'] is True and v['alias_absence_verified'] is True and v['alias_verified_after'] is True,'IMPORT_ALIAS_EVIDENCE')
        imported_image(key,v['actual_root'],lock,proof,ref,selected=False);imported_image(key,v['actual_selected'],lock,proof,ref,selected=True)
    return x

def browser_manifest(raw,expected_manifest=MANIFEST,expected_config=BROWSER_CONFIG,expected_bytes=996036040,expected_layers=4):
    # WSL adapter's independently reviewed immutable-manifest gate, copied without WSL host assumptions.
    need(isinstance(raw,bytes) and 0<len(raw)<=65536 and 'sha256:'+sha(raw)==expected_manifest,'BROWSER_RAW_MANIFEST_HASH');x=unique_json(raw)
    need(type(x) is dict and x.get('schemaVersion')==2 and x.get('mediaType') in MANIFEST_MEDIA,'BROWSER_RAW_MANIFEST_TYPE');cfg=x.get('config')
    need(type(cfg) is dict and cfg.get('mediaType') in CONFIG_MEDIA and cfg.get('digest')==expected_config and positive(cfg.get('size')),'BROWSER_CONFIG_DESCRIPTOR')
    ls=x.get('layers');need(type(ls) is list and len(ls)==expected_layers and all(type(z) is dict and digest(z.get('digest')) and positive(z.get('size')) for z in ls),'BROWSER_LAYER_DESCRIPTORS')
    need(len({z['digest'] for z in ls})==expected_layers and sum(z['size'] for z in ls)==expected_bytes,'BROWSER_LAYER_LOCK')
    return {'manifest_digest':expected_manifest,'manifest_bytes':len(raw),'media_type':x['mediaType'],'config_digest':expected_config,'config_bytes':cfg['size'],'layer_count':expected_layers,'compressed_layer_bytes':expected_bytes}

def browser_image(item,chain):
    need(item['Id']==chain['manifest_digest'] and item['Os']=='linux' and item['Architecture']=='amd64' and BROWSER in item['RepoDigests'] and item['RootFS'].get('Type')=='layers' and item['RootFS'].get('Layers')==BROWSER_DIFF_IDS,'BROWSER_PINNED_IMAGE_ID_DIFFIDS')
    descriptor_ok(item['Descriptor'],chain['manifest_digest'],chain['manifest_bytes'],{chain['media_type']})
    return {**chain,'daemon_image_id':item['Id'],'platform':'linux/amd64','manifest_to_config_link_verified':True,'raw_config_blob_independently_read':False,'rootfs_diff_ids':item['RootFS']['Layers']}

def runtime_binding(cid,image_id,desc,root,child,size,media):
    need(isinstance(cid,str) and re.fullmatch(r'[a-f0-9]{64}',cid) is not None and image_id==root,'RUNNING_OWNED_IMAGE_ID')
    descriptor_ok(desc,child,size,{media},platform_required=True)
    return {'cid':cid,'image_id':image_id,'manifest_digest':child,'descriptor_size':size,'descriptor_media_type':media,'platform':'linux/amd64','descriptor_verified':True}

def read_bundle(proof_dir,import_receipt,import_sha,browser_manifest_path,*,machine,boot,daemon,allow_persistent=False):
    locks=source_locks((HERE/'offline-source-locks.json').read_bytes())
    p=Path(proof_dir);need(p.is_absolute() and p.resolve()==p and p.is_dir() and {x.name for x in p.iterdir()}=={k+'.json' for k in KEYS},'SOURCE_PROOF_DIR_SET')
    proofs={k:validate_proof(read_private(p/(k+'.json')),locks[k],PROOF_SHA[k]) for k in sorted(KEYS)}
    receipt=validate_import_receipt(read_private(import_receipt),locks,proofs,import_sha,machine=machine,boot=boot,daemon=daemon,allow_persistent=allow_persistent)
    chain=browser_manifest(read_private(browser_manifest_path))
    return locks,proofs,receipt,chain

def observe_imports(inspect,locks,proofs,receipt,chain):
    # Inspect callable is explicitly read-only, narrow fields. Nothing is loaded or retagged.
    out={}
    for key in sorted(KEYS):
        v=receipt['images'][key];ref=v['ref'];lock=locks[key];proof=proofs[key]
        actual=inspect(ref,False);selected=inspect(ref,True)
        root=imported_image(key,actual,lock,proof,ref,selected=False);child=imported_image(key,selected,lock,proof,ref,selected=True)
        oldroot=imported_image(key,v['actual_root'],lock,proof,ref,selected=False);oldchild=imported_image(key,v['actual_selected'],lock,proof,ref,selected=True)
        need(root==oldroot and child==oldchild,'IMPORT_ACTUAL_CHANGED')
        out[key]={'ref':ref,'archive_sha256':proof['archive_sha256'],'source_proof_sha256':PROOF_SHA[key],'target_proof_sha256':v['target_proof_sha256'],'root':root,'selected':child}
    root=browser_image(inspect(BROWSER,False),chain);sel=browser_image(inspect(BROWSER,True),chain);need(root==sel,'BROWSER_SELECTED_MANIFEST_CHANGED');out['browser']=root
    return out

def derived_recipe(raw,ubuntu_ref):
    need(sha(raw)==DOCKERFILE_SHA,'EXACT_PRODUCT_DOCKERFILE_SHA')
    need(private_alias('ubuntu',ubuntu_ref),'PRIVATE_OFFLINE_BASE_ALIAS_REQUIRED')
    lines=raw.splitlines(keepends=True);from_lines=[x for x in lines if x.startswith(b'FROM ')]
    need(from_lines==[b'FROM ubuntu:24.04 AS build\n',b'FROM ubuntu:24.04 AS runtime\n',b'FROM ubuntu:24.04 AS mock-upstream\n'],'EXACT_THREE_PRODUCT_FROM_LINES')
    result=b''.join(x.replace(b'FROM ubuntu:24.04 AS ',b'FROM '+ubuntu_ref.encode()+b' AS ',1) if x in from_lines else x for x in lines)
    need(b'FROM ubuntu:24.04' not in result and result.count(b'FROM '+ubuntu_ref.encode()+b' AS ')==3,'DERIVED_BASE_RECIPE')
    return result
