"""Pure A3.2 evidence oracle. No HTTP/SQL/containers or credential persistence.
A future reviewed live adapter supplies actual response bytes and independent SQL snapshots.
Unit tests are synthetic, not actual acceptance evidence.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from email.message import Message
from html import unescape
import hashlib
import json
import re
from urllib.parse import quote, unquote, urlsplit, urlencode
from datetime import datetime
from copy import deepcopy
from a32_fixture import (Bindings, ContractError, require, positive_id, fixture_spec, expected_seed_state,
    attachment_bytes, attachment_row, attachment_spec, issue_list_target, MODES, ATTACHMENT_CASES, MAX_BODY)

RID_RE=re.compile(r"[A-Za-z0-9._-]{1,128}\Z")

@dataclass(frozen=True)
class Response:
    # These fields must come from the actual reviewed fixed-peer HTTP transport.
    mode: str
    method: str
    target: str
    actor: str
    status: int
    headers: tuple[tuple[str,str],...] = field(repr=False)
    body: bytes = field(repr=False)
    version: int = 11
    peer_verified: bool = False
    route_verified: bool = False
    framing_complete: bool = False
    request_body_sha256: str|None = field(default=None,repr=False)
    request_content_type: str|None = None

@dataclass(frozen=True)
class Case:
    key: str
    mode: str
    actor: str
    method: str
    target: str
    status: int
    kind: str
    issue: str|None = None
    offset: int|None = None
    limit: int|None = None
    open_only: bool = False
    subject_contains: str|None = None
    request_json: dict|None = field(default=None,repr=False)
    request_body: bytes|None = field(default=None,repr=False)
    content_type: str|None = None

@dataclass(frozen=True)
class UploadHandle:
    case: str
    attachment_id: int
    token: str = field(repr=False, compare=False)

def _json(body):
    require(isinstance(body,bytes) and 0<len(body)<=MAX_BODY,"json_body_size")
    def pairs(items):
        d={}
        for k,v in items:
            require(k not in d,"duplicate_json_key")
            d[k]=v
        return d
    def reject_constant(_):raise ContractError("invalid_json_constant")
    try:return json.loads(body.decode("utf-8"),object_pairs_hook=pairs,parse_constant=reject_constant)
    except (UnicodeError,ValueError,TypeError) as exc:
        if isinstance(exc,ContractError):raise
        raise ContractError("invalid_json") from None

def canonical(value):
    return json.dumps(value,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False).encode()

def _strict_row_list(rows, keys, order, id_fields=()):
    require(isinstance(rows,list),"snapshot_not_list")
    for row in rows:
        require(isinstance(row,dict) and set(row)==set(keys),"snapshot_unexpected_fields")
        require(all(positive_id(row[k]) for k in id_fields),"snapshot_invalid_id")
    ordered=sorted((deepcopy(row) for row in rows),key=order)
    require(len({order(row) for row in ordered})==len(ordered),"snapshot_duplicate_row")
    return ordered


# PostgreSQL JSON serializes the Redmine native timestamp-without-time-zone in
# XSD date/time form; significant fractional digits are 1..6, or none. Python
# 3.10 fromisoformat accepts only 3 or 6 fractional digits. Preserve source
# text for exact SQL projection/hash; pad only the temporary parsed value.
_NATIVE_TIMESTAMP=re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,6}))?\Z")
_OBSERVED_TIMESTAMP=re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}([T ])[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.([0-9]+))?([+-][0-9]{2}:[0-9]{2}|Z)?\Z")

def parse_issue_updated_on(value):
    require(type(value) is str and len(value)<=26,"issue_updated_on_format")
    match=_NATIVE_TIMESTAMP.fullmatch(value)
    require(match is not None,"issue_updated_on_format")
    fraction=match.group(2)
    canonical_for_parse=match.group(1)+(('.'+fraction.ljust(6,'0')) if fraction is not None else '')
    try:out=datetime.fromisoformat(canonical_for_parse)
    except (ValueError,TypeError,OverflowError):raise ContractError("issue_updated_on_format") from None
    require(out.tzinfo is None,"issue_updated_on_format")
    return out

def issue_timestamp_shape_summary(raw):
    # Only bounded shape/category counters, never timestamps, issue IDs,
    # rendered content, raw rows or exceptions. Diagnostic does not validate
    # or replace any of the original SQL/business comparison gates.
    fields={"json_type_counts":{},"shape_counts":{},"fraction_width_counts":{},"suffix_counts":{},"controller_original_parser_counts":{},"compat_parser_counts":{}}
    def bump(k,v):fields[k][v]=fields[k].get(v,0)+1
    rows=raw.get('issues') if type(raw) is dict else None
    if type(rows) is not list:return {**fields,"issue_rows":None,"rows_examined":0,"rows_truncated":False,"raw_values_retained":False}
    for row in rows[:64]:
        exists=type(row) is dict and 'updated_on' in row
        value=row['updated_on'] if exists else None
        kind={str:'string',type(None):'null',int:'int',float:'float',bool:'bool',list:'array',dict:'object'}.get(type(value),'other') if exists else 'missing'
        bump('json_type_counts',kind)
        observed=_OBSERVED_TIMESTAMP.fullmatch(value) if type(value) is str and len(value)<=64 else None
        if observed is not None:
            sep,frac,suffix=observed.groups();width=0 if frac is None else len(frac)
            bump('shape_counts','T_full_seconds' if sep=='T' else 'space_full_seconds')
            bump('fraction_width_counts',str(width) if width<=6 else 'over6')
            bump('suffix_counts','none' if suffix is None else 'Z' if suffix=='Z' else 'numeric_offset')
        else:
            bump('shape_counts','unrecognized_string' if kind=='string' else 'not_string')
            bump('fraction_width_counts','unclassified');bump('suffix_counts','unclassified')
        if exists and (type(value) is not str or len(value)<=64):
            try:datetime.fromisoformat(value);bump('controller_original_parser_counts','pass')
            except (TypeError,ValueError,OverflowError):bump('controller_original_parser_counts','reject')
        else:bump('controller_original_parser_counts','not_evaluated')
        try:parse_issue_updated_on(value);bump('compat_parser_counts','pass')
        except ContractError:bump('compat_parser_counts','reject')
    return {**fields,"issue_rows":len(rows),"rows_examined":min(64,len(rows)),"rows_truncated":len(rows)>64,"raw_values_retained":False}

def timestamp_storage_projection(meta):
    # Confirm actual fresh owned DB native storage type independently of the
    # JSON shape. The ordinary SQL parser continues to enforce all row fields.
    keys={'declared_type','runtime_type','datetime_precision','row_count','null_count','session_timezone'}
    d=meta if type(meta) is dict else {}
    def typ(x):return 'timestamp_without_timezone' if x=='timestamp without time zone' else 'timestamp_with_timezone' if x=='timestamp with time zone' else 'other_or_missing'
    def bounded(x,limit):return x if type(x) is int and 0<=x<=limit else None
    declared=typ(d.get('declared_type'));runtime=typ(d.get('runtime_type'));precision=bounded(d.get('datetime_precision'),6)
    rows=bounded(d.get('row_count'),2**31-1);nulls=bounded(d.get('null_count'),2**31-1);tz=d.get('session_timezone')
    zone='utc' if type(tz) is str and tz in ('UTC','Etc/UTC','GMT','Etc/GMT') else 'other_named_or_offset' if type(tz) is str and re.fullmatch(r'[A-Za-z0-9_+:/\-]{1,64}',tz) else 'unknown'
    return {'declared_type_category':declared,'runtime_type_category':runtime,'datetime_precision':precision,'row_count':rows,'null_count':nulls,'session_timezone_category':zone,'schema_native_without_timezone_verified':set(d)==keys and declared==runtime=='timestamp_without_timezone' and precision is not None,'seed_rows_nonnull_verified':rows==8 and nulls==0}

def normalize_snapshot(raw):
    """Strict schema, lists sorted and roles YAML symbols decoded using exact 6.1.7 shape.
    No unsafe YAML loader, arbitrary columns, real data or secret fields.
    """
    require(isinstance(raw,dict) and set(raw)=={"projects","users","roles","memberships","issues","attachments","journals","journal_details"},"snapshot_schema")
    rows={}
    rows["projects"]=_strict_row_list(raw["projects"],("id","identifier","is_public"),lambda r:r["id"],("id",))
    rows["users"]=_strict_row_list(raw["users"],("id","login","admin","status","language"),lambda r:r["id"],("id",))
    rows["memberships"]=_strict_row_list(raw["memberships"],("project_id","user_id","role_id"),lambda r:(r["project_id"],r["user_id"],r["role_id"]),("project_id","user_id","role_id"))
    rows["issues"]=_strict_row_list(raw["issues"],("id","project_id","author_id","tracker_id","status_id","is_closed","is_private","subject","description","lock_version","updated_on"),lambda r:r["id"],("id","project_id","author_id","tracker_id","status_id"))
    rows["attachments"]=_strict_row_list(raw["attachments"],("id","container_type","container_id","author_id","filename","filesize","content_type","digest","description"),lambda r:r["id"],("id","author_id"))
    rows["journals"]=_strict_row_list(raw["journals"],("id","journalized_type","journalized_id","user_id","notes","private_notes"),lambda r:r["id"],("id","journalized_id","user_id"))
    rows["journal_details"]=_strict_row_list(raw["journal_details"],("id","journal_id","property","prop_key","old_value","value"),lambda r:r["id"],("id","journal_id"))
    for j in rows["journals"]:require(j["journalized_type"]=="Issue" and type(j["private_notes"]) is bool and (j["notes"] is None or isinstance(j["notes"],str)),"journal_schema")
    for d in rows["journal_details"]:require(all(isinstance(d[k],str) for k in ("property","prop_key")) and (d["old_value"] is None or isinstance(d["old_value"],str)) and (d["value"] is None or isinstance(d["value"],str)),"journal_detail_schema")
    roles=_strict_row_list(raw["roles"],("id","name","builtin","permissions_yaml"),lambda r:r["id"],("id",))
    rows["roles"]=[]
    for role in roles:
        require(type(role["builtin"]) is int and role["builtin"]==0 and isinstance(role["name"],str),"unexpected_builtin_role")
        yaml=role["permissions_yaml"]
        require(isinstance(yaml,str) and len(yaml)<=10000,"role_permission_format")
        lines=yaml.splitlines()
        require(lines and lines[0]=="---" and all(re.fullmatch(r"- :[a-z0-9_]+",ln) is not None for ln in lines[1:]),"role_permission_format")
        perms=[ln[3:] for ln in lines[1:]]
        require(len(perms)==len(set(perms)),"role_permission_duplicate")
        rows["roles"].append({"id":role["id"],"name":role["name"],"builtin":0,"permissions":sorted(perms)})
    for r in rows["projects"]:require(type(r["is_public"]) is bool and isinstance(r["identifier"],str),"project_types")
    for r in rows["users"]:require(type(r["admin"]) is bool and type(r["status"]) is int and all(isinstance(r[k],str) for k in ("language","login")),"user_types")
    for r in rows["issues"]:
        require(type(r["is_closed"]) is bool and type(r["is_private"]) is bool and all(isinstance(r[k],str) for k in ("subject","description")) and type(r["lock_version"]) is int and r["lock_version"]>=0,"issue_types")
        parse_issue_updated_on(r["updated_on"])
    for r in rows["attachments"]:
        require(type(r["filesize"]) is int and r["filesize"]>0 and re.fullmatch(r"[0-9a-f]{64}",r["digest"] or "") is not None,"attachment_sql_types")
        require((r["container_type"] is None and r["container_id"] is None) or (r["container_type"]=="Issue" and positive_id(r["container_id"])),"attachment_sql_owner_type")
        require(all(isinstance(r[k],str) for k in ("filename","content_type")) and (r["description"] is None or isinstance(r["description"],str)),"attachment_sql_types")
    return rows

def seed_state_oracle(b:Bindings, sql_raw):
    b.validate();norm=normalize_snapshot(sql_raw);expected=expected_seed_state(b)
    for k in expected:
        if k=="memberships":value=sorted(expected[k],key=lambda x:(x["project_id"],x["user_id"],x["role_id"]))
        else:value=sorted(expected[k],key=lambda x:x["id"])
        observed=norm[k]
        if k=="issues":observed=[{q:v for q,v in x.items() if q not in ("lock_version","updated_on")} for x in observed]
        require(observed==value,"seed_snapshot_mismatch_"+k)
    roles={v["id"]:v for v in norm["roles"]}
    require(set(roles)=={b.manager_role_id,b.viewer_role_id},"seed_role_ids")
    require(roles[b.manager_role_id]["name"]=="Manager" and {"view_issues","add_issues","edit_issues"}<=set(roles[b.manager_role_id]["permissions"]),"writer_role_missing_permission")
    require(roles[b.viewer_role_id]["name"]==f"A32 viewer {b.marker}" and roles[b.viewer_role_id]["permissions"]==["view_issues"],"viewer_role_not_read_only")
    return norm

def build_cases(b:Bindings,mode:str):
    b.validate();require(mode in MODES,"bad_mode")
    shared=b.issues[mode+"-open-a"];hidden=b.issues[mode+"-hidden"];project=b.projects[mode+"-shared"]
    base=f"/issues/{shared}.json"
    create={"issue":{"project_id":project,"tracker_id":b.tracker_id,"status_id":b.open_status_id,"subject":b.marker+" denied synthetic create"}}
    invalid={"issue":{"project_id":project,"tracker_id":b.tracker_id,"status_id":b.open_status_id,"description":"A3.2 invalid synthetic"}}
    cases=[
        Case("writer-identity",mode,"writer","GET","/users/current.json",200,"identity"),
        Case("viewer-identity",mode,"viewer","GET","/users/current.json",200,"identity"),
        Case("anonymous-denied",mode,"anonymous","GET",base,401,"unauthorized"),
        Case("bad-credentials-denied",mode,"invalid-synthetic","GET",base,401,"unauthorized"),
        Case("writer-read-shared",mode,"writer","GET",base,200,"issue",issue=mode+"-open-a"),
        Case("writer-read-restricted",mode,"writer","GET",f"/issues/{hidden}.json",200,"issue",issue=mode+"-hidden"),
        Case("viewer-read-shared",mode,"viewer","GET",base,200,"issue",issue=mode+"-open-a"),
        Case("viewer-read-restricted-denied",mode,"viewer","GET",f"/issues/{hidden}.json",403,"empty_denial"),
        Case("viewer-edit-denied",mode,"viewer","PUT",base,403,"empty_denial",request_json={"issue":{"subject":b.marker+" denied synthetic edit"}},content_type="application/json"),
        Case("viewer-create-denied",mode,"viewer","POST","/issues.json",403,"empty_denial",request_json=create,content_type="application/json"),
        Case("nonexistent-denied",mode,"writer","GET",f"/issues/{b.missing_issue_id}.json",404,"empty_denial"),
        Case("invalid-create-denied",mode,"writer","POST","/issues.json",422,"validation",request_json=invalid,content_type="application/json"),
        Case("invalid-update-denied",mode,"writer","PUT",base,422,"validation",request_json={"issue":{"subject":""}},content_type="application/json"),
    ]
    for offset in (0,1,2,3):
        cases.append(Case(f"viewer-page-{offset}",mode,"viewer","GET",issue_list_target(b,mode,offset=offset,limit=1),200,"issue_list",offset=offset,limit=1))
    cases.append(Case("filter-open",mode,"viewer","GET",issue_list_target(b,mode,offset=0,limit=10,open_only=True),200,"issue_list",offset=0,limit=10,open_only=True))
    cases.append(Case("filter-utf8",mode,"viewer","GET",issue_list_target(b,mode,offset=0,limit=10,subject_contains="筛选甲"),200,"issue_list",offset=0,limit=10,subject_contains="筛选甲"))
    data=attachment_bytes(b.marker,mode+"-shared");filename=attachment_spec(b,mode+"-shared")["filename"]
    cases.append(Case("wrong-upload-media-denied",mode,"writer","POST","/uploads.json?"+urlencode({"filename":filename,"content_type":"application/octet-stream"}),406,"empty_denial",request_body=data,content_type="text/plain"))
    cases.append(Case("viewer-upload-denied",mode,"viewer","POST","/uploads.json?"+urlencode({"filename":filename,"content_type":"application/octet-stream"}),403,"empty_denial",request_body=data,content_type="application/octet-stream"))
    return cases

def _headers(response:Response):
    require(isinstance(response.headers,tuple),"headers_schema")
    out=Message()
    for p in response.headers:
        require(isinstance(p,tuple) and len(p)==2 and all(isinstance(x,str) for x in p) and re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+",p[0]) is not None and not any(c in p[1] for c in "\r\n\0"),"invalid_header")
        out.add_header(p[0],p[1])
    return out

def _frame(response,headers,expected,method):
    require(type(response.status) is int and response.status==expected and response.version==11,"http_status_or_version")
    require(response.peer_verified is True and response.route_verified is True and response.framing_complete is True,"transport_not_verified")
    require(isinstance(response.body,bytes) and len(response.body)<=MAX_BODY,"body_size")
    cl=headers.get_all("Content-Length",[]);te=headers.get_all("Transfer-Encoding",[])
    require(not (cl and te) and (not te or (len(te)==1 and te[0].lower().strip()=="chunked")),"ambiguous_framing")
    require(not cl or len(cl)==1 and cl[0].isdigit() and int(cl[0])==len(response.body),"body_length")
    require(not headers.get_all("Location",[]),"unexpected_redirect")
    if expected==204:require(not response.body,"204_not_empty")

def _content_type(headers,expected):
    values=headers.get_all("Content-Type",[])
    require(len(values)==1 and headers.get_content_type()==expected,"content_type")

def _issue(obj,row):
    require(isinstance(obj,dict),"api_issue_schema")
    try:fields={k:obj[k] for k in ("id","subject","description","is_private")};fields.update({k+"_id":obj[k]["id"] for k in ("project","author","tracker","status")})
    except (TypeError,KeyError):raise ContractError("api_issue_fields") from None
    for k,v in fields.items():require(type(v) is type(row[k]) and v==row[k],"api_issue_semantic_mismatch")

def _attachment_meta(obj,spec,aid,authority):
    require(isinstance(obj,dict),"attachment_metadata_schema")
    for field,value in (("id",aid),("filename",spec["filename"]),("filesize",spec["filesize"]),("content_type",spec["content_type"]),("description",spec["description"])):
        require(type(obj.get(field)) is type(value) and obj[field]==value,"attachment_metadata_mismatch")
    require(isinstance(obj.get("author"),dict) and positive_id(obj["author"].get("id")) and obj["author"]["id"]==spec["author_id"],"attachment_author")
    url=obj.get("content_url")
    require(isinstance(url,str) and len(url)<1024 and not any(ord(c)<32 for c in url),"attachment_content_url")
    p=urlsplit(url)
    expected=f"/attachments/download/{aid}/{spec['filename']}"
    require(p.scheme=="http" and p.netloc==authority and not p.query and not p.fragment and unquote(p.path)==expected and p.path==expected,"attachment_content_url")
    return expected

def assert_viewer_protected_content_absent(b:Bindings,body:bytes,content_type:str|None):
    """Check finite protected synthetic markers in all viewer results, including
    decoded JSON strings and HTML entity syntax. Not a general privacy proof.
    No response content in exception or output. Positive byte downloads still
    require separate complete exact comparison with the allowed fixture.
    """
    require(isinstance(body,bytes) and len(body)<=MAX_BODY,"viewer_body_size")
    s=fixture_spec(b.marker)
    forbidden=[]
    for mode in MODES:
        h=s["issues"][mode+"-hidden"]
        forbidden.extend([h["subject"],h["description"],
             f"PulseGate A3.2 {b.marker} {mode}-restricted "])
    require(all(x.encode() not in body for x in forbidden),"viewer_protected_content_leak")
    if body and (content_type=="application/json" or (content_type and content_type.startswith("text/"))):
        def check_text(value):
            # First decode real JSON separately; HTML entity syntax may appear
            # in strings or text. Only scan these specific protected markers.
            decoded=unescape(value)
            require(all(x not in value and x not in decoded for x in forbidden),"viewer_protected_content_leak")
        if content_type=="application/json":
            stack=[_json(body)]
            while stack:
                item=stack.pop()
                if isinstance(item,str):check_text(item)
                elif isinstance(item,list):stack.extend(item)
                elif isinstance(item,dict):stack.extend(item.keys());stack.extend(item.values())
        else:
            try:check_text(body.decode("utf-8"))
            except UnicodeError:raise ContractError("viewer_text_encoding") from None


class Oracle:
    """Sequential pure oracle. Every method must receive a fresh before/after SQL
    projection from an independent, exact disposable DB. No successful receipts
    if the HTTP or persistence gate fails; no retry or transport provided.
    """
    def __init__(self,b:Bindings,initial_sql):
        b.validate();self.b=b;self.expected=seed_state_oracle(b,initial_sql)
        self.receipts=[];self.ids=set();self.keys=set();self.handles={}
        self.order=self.case_order();self.position=0

    def case_order(self):
        rows=[]
        for mode in MODES:
            rows.extend(f"{mode}:{c.key}" for c in build_cases(self.b,mode))
            for visibility in ("shared","restricted"):
                base=f"{mode}:{visibility}"
                rows.extend(base+":"+k for k in ("upload","attach","writer-metadata","writer-download","viewer-metadata","viewer-download","wrong-filename-denied"))
        return rows

    def _begin(self,key,response,mode,actor,method,target,status,before,request_bytes=None,request_content_type=None):
        require(self.position<len(self.order) and self.order[self.position]==key and key not in self.keys,"case_order_or_duplicate")
        require(normalize_snapshot(before)==self.expected,"before_sql_mismatch")
        require(response.mode==mode and response.actor==actor and response.method==method and response.target==target,"request_identity")
        expected_request_sha=None if request_bytes is None else hashlib.sha256(request_bytes).hexdigest()
        require(response.request_body_sha256==expected_request_sha and response.request_content_type==request_content_type,"request_body_or_type_mismatch")
        headers=_headers(response);_frame(response,headers,status,method)
        if actor=="viewer":assert_viewer_protected_content_absent(self.b,response.body,headers.get_content_type())
        rid=headers.get_all("X-Request-Id",[])
        require(len(rid)==1 and RID_RE.fullmatch(rid[0]) is not None and rid[0] not in self.ids,"request_id_missing_or_duplicate")
        return headers,rid[0]

    def _after(self,key,response,rid,after,expected,outcome,body_digest=None):
        actual=normalize_snapshot(after);require(actual==expected,"after_sql_mismatch")
        # Safe fixed keys only. No bodies, tokens, raw headers, credentials, raw
        # URLs/queries, error text or keys even if present in returned API data.
        row={"case":key,"mode":response.mode,"actor":response.actor,"method":response.method,"status":response.status,
             "rid":rid,"outcome":outcome,"semantic_match":True,"sql_match":True,
             "issue_count":len(actual["issues"]),"attachment_count":len(actual["attachments"]),
             "snapshot_sha256":hashlib.sha256(canonical(actual)).hexdigest()}
        if body_digest is not None:row.update({"attachment_bytes":len(response.body),"attachment_sha256":body_digest})
        self.expected=actual;self.ids.add(rid);self.keys.add(key);self.position+=1;self.receipts.append(row)
        return deepcopy(row)

    def verify_case(self,case:Case,response:Response,before,after):
        # Refuse a caller inventing a new status/body contract instead of the planned one.
        matches=[c for c in build_cases(self.b,case.mode) if c.key==case.key]
        require(len(matches)==1 and matches[0]==case,"case_not_prelocked")
        key=f"{case.mode}:{case.key}"
        payload=canonical(case.request_json) if case.request_json is not None else case.request_body
        headers,rid=self._begin(key,response,case.mode,case.actor,case.method,case.target,case.status,before,payload,case.content_type)
        if case.kind=="identity":
            _content_type(headers,"application/json");obj=_json(response.body)
            require(isinstance(obj,dict) and isinstance(obj.get("user"),dict),"identity_schema")
            u=obj["user"];require(positive_id(u.get("id")) and u["id"]==self.b.uid(case.actor) and u.get("login")==f"{self.b.marker}-{case.actor}","identity_mismatch")
            # /users/current may include API key. It is deliberately never retained.
        elif case.kind=="issue":
            _content_type(headers,"application/json");obj=_json(response.body)
            require(isinstance(obj,dict) and "issue" in obj,"api_issue_missing")
            row=next(x for x in self.expected["issues"] if x["id"]==self.b.issues[case.issue]);_issue(obj["issue"],row)
        elif case.kind=="unauthorized":
            require(not response.body and headers.get_all("WWW-Authenticate",[])==['Basic realm="Redmine API"'],"unauthorized_semantic")
        elif case.kind=="empty_denial":require(response.body==b"" and not headers.get_all("Content-Disposition",[]),"denial_body_not_empty")
        elif case.kind=="validation":
            _content_type(headers,"application/json");obj=_json(response.body)
            require(obj=={"errors":["Subject cannot be blank"]},"validation_semantic")
        elif case.kind=="issue_list":
            _content_type(headers,"application/json");obj=_json(response.body)
            require(isinstance(obj,dict) and {"issues","total_count","limit","offset"}<=set(obj),"list_schema")
            rows=[x for x in self.expected["issues"] if x["project_id"]==self.b.projects[case.mode+"-shared"]]
            if case.open_only:rows=[x for x in rows if not x["is_closed"]]
            if case.subject_contains:rows=[x for x in rows if case.subject_contains in x["subject"]]
            require(type(obj["total_count"]) is int and obj["total_count"]==len(rows) and type(obj["limit"]) is int and obj["limit"]==case.limit and type(obj["offset"]) is int and obj["offset"]==case.offset,"list_pagination")
            expected=sorted(rows,key=lambda r:r["id"])[case.offset:case.offset+case.limit]
            require(isinstance(obj["issues"],list) and len(obj["issues"])==len(expected),"list_row_count")
            # Version-pinned 6.1.7 index.api.rsb includes full checked issue fields.
            for got,row in zip(obj["issues"],expected):_issue(got,row)
        else:raise ContractError("unexpected_case_kind")
        outcome="expected_denial" if case.status>=400 else "success"
        return self._after(key,response,rid,after,self.expected,outcome)

    def upload_request(self,case):
        spec=attachment_spec(self.b,case)
        return {"method":"POST","target":"/uploads.json?"+urlencode({"filename":spec["filename"],"content_type":"application/octet-stream"}),
                "body":attachment_bytes(self.b.marker,case),"content_type":"application/octet-stream"}

    def verify_upload(self,case,response,before,after):
        require(case in ATTACHMENT_CASES and case not in self.handles,"attachment_case_reused")
        mode,vis=case.split("-");req=self.upload_request(case);key=f"{mode}:{vis}:upload"
        headers,rid=self._begin(key,response,mode,"writer",req["method"],req["target"],201,before,req["body"],req["content_type"]);_content_type(headers,"application/json")
        obj=_json(response.body);require(isinstance(obj,dict) and isinstance(obj.get("upload"),dict),"upload_json_schema")
        token=obj["upload"].get("token");require(isinstance(token,str) and len(token)<=100,"upload_token_schema")
        m=re.fullmatch(r"([1-9][0-9]*)\.([0-9a-f]{64})",token);spec=attachment_spec(self.b,case)
        require(m is not None and m[2]==spec["digest"],"upload_token_semantic")
        aid=int(m[1]);require(positive_id(aid) and aid not in {a["id"] for a in self.expected["attachments"]},"upload_attachment_id")
        # Optional returned id, if present, must agree. Never persist token itself.
        if "id" in obj["upload"]:require(type(obj["upload"]["id"]) is int and obj["upload"]["id"]==aid,"upload_id_mismatch")
        expected=deepcopy(self.expected);expected["attachments"].append(attachment_row(self.b,case,aid,False));expected["attachments"].sort(key=lambda r:r["id"])
        receipt=self._after(key,response,rid,after,expected,"success")
        handle=UploadHandle(case,aid,token);self.handles[case]=handle
        return handle,receipt

    def attach_request(self,handle):
        require(self.handles.get(handle.case) is handle,"invalid_ephemeral_upload_handle")
        spec=attachment_spec(self.b,handle.case)
        return {"method":"PUT","target":f"/issues/{spec['target_id']}.json","content_type":"application/json",
                "json":{"issue":{"uploads":[{"token":handle.token,"filename":spec["filename"],"content_type":spec["content_type"],"description":spec["description"]}]}}}

    def verify_attach(self,handle,response,before,after):
        req=self.attach_request(handle);case=handle.case;mode,vis=case.split("-");key=f"{mode}:{vis}:attach"
        headers,rid=self._begin(key,response,mode,"writer",req["method"],req["target"],204,before,canonical(req["json"]),req["content_type"])
        old=attachment_row(self.b,case,handle.attachment_id,False);require(old in self.expected["attachments"],"unbound_upload_missing")
        spec=attachment_row(self.b,case,handle.attachment_id,True)
        expected=deepcopy(self.expected);expected["attachments"]=[spec if x["id"]==handle.attachment_id else x for x in expected["attachments"]]
        # Exact one attachment-only journal/detail, no subject/status edit or other rows.
        actual=normalize_snapshot(after)
        new_j=[x for x in actual["journals"] if x["id"] not in {y["id"] for y in expected["journals"]}]
        new_d=[x for x in actual["journal_details"] if x["id"] not in {y["id"] for y in expected["journal_details"]}]
        require(len(new_j)==len(new_d)==1,"attachment_journal_count")
        j=new_j[0];d=new_d[0]
        require(j=={"id":j["id"],"journalized_type":"Issue","journalized_id":spec["container_id"],"user_id":self.b.writer_id,"notes":"","private_notes":False},"attachment_journal_identity")
        require(d=={"id":d["id"],"journal_id":j["id"],"property":"attachment","prop_key":str(handle.attachment_id),"old_value":None,"value":spec["filename"]},"attachment_journal_detail")
        expected["journals"]=sorted(expected["journals"]+new_j,key=lambda x:x["id"])
        expected["journal_details"]=sorted(expected["journal_details"]+new_d,key=lambda x:x["id"])
        # An accepted attach may touch only the target issue's update time and
        # lock_version. No issue business field or unrelated row may change.
        target=next(x for x in expected["issues"] if x["id"]==spec["container_id"])
        observed=next((x for x in actual["issues"] if x["id"]==spec["container_id"]),None)
        require(observed is not None,"attach_target_missing")
        require(observed["lock_version"]>=target["lock_version"] and parse_issue_updated_on(observed["updated_on"])>=parse_issue_updated_on(target["updated_on"]),"attach_target_clock_or_version_regressed")
        target.update({k:observed[k] for k in ("lock_version","updated_on")})
        receipt=self._after(key,response,rid,after,expected,"success")
        # Erase live handle from oracle; never emit token in any result.
        del self.handles[case]
        return receipt

    def verify_attachment_read(self,case,action,aid,response,before,after,authority):
        require(case in ATTACHMENT_CASES and action in ("writer-metadata","writer-download","viewer-metadata","viewer-download","wrong-filename-denied"),"attachment_read_case")
        require(authority==self.b.marker+".test:3000","attachment_authority")
        mode,vis=case.split("-");spec=attachment_spec(self.b,case)
        require(attachment_row(self.b,case,aid,True) in self.expected["attachments"],"attached_row_missing")
        key=f"{mode}:{vis}:{action}"
        metadata=action.endswith("-metadata")
        denied=(vis=="restricted" and action.startswith("viewer-")) or action=="wrong-filename-denied"
        status=404 if action=="wrong-filename-denied" else (403 if denied else 200)
        target=f"/attachments/{aid}.json" if metadata else f"/attachments/download/{aid}/{spec['filename']}"
        if action=="wrong-filename-denied":target=f"/attachments/download/{aid}/wrong-{spec['filename']}"
        headers,rid=self._begin(key,response,mode,"viewer" if action.startswith("viewer-") else "writer","GET",target,status,before)
        data=attachment_bytes(self.b.marker,case)
        body_digest=None
        if denied:
            require(not headers.get_all("Content-Disposition",[]) and response.body!=data,"denial_exposed_attachment")
            if metadata:require(not response.body,"metadata_denial_body")
            else:
                _content_type(headers,"text/html")
                # A known path/filename may appear in a generic error page. It
                # must never contain actual protected issue fields or payload.
                hidden=next(x for x in self.expected["issues"] if x["id"]==spec["target_id"])
                require(hidden["subject"].encode() not in response.body and hidden["description"].encode() not in response.body and data.split(b"\r\n",1)[0] not in response.body,"denial_leaked_protected_content")
        elif metadata:
            _content_type(headers,"application/json");obj=_json(response.body)
            require(isinstance(obj,dict) and isinstance(obj.get("attachment"),dict),"attachment_json_schema")
            _attachment_meta(obj["attachment"],spec,aid,authority)
        else:
            _content_type(headers,spec["content_type"])
            require(headers.get_content_disposition()=="attachment" and len(headers.get_all("Content-Disposition",[]))==1 and headers.get_filename()==spec["filename"],"download_filename_or_disposition")
            require(len(response.body)==spec["filesize"] and hashlib.sha256(response.body).hexdigest()==spec["digest"] and response.body==data,"download_bytes_mismatch")
            require(bool(headers.get_all("Content-Length",[]) or headers.get_all("Transfer-Encoding",[])),"download_framing_unverified")
            body_digest=spec["digest"]
        return self._after(key,response,rid,after,self.expected,"expected_denial" if denied else "success",body_digest)

    def finalize(self,final_sql):
        require(self.position==len(self.order) and self.keys==set(self.order) and not self.handles,"incomplete_or_pending_cases")
        actual=normalize_snapshot(final_sql);require(actual==self.expected,"final_sql_mismatch")
        require(len(actual["issues"])==len(self.b.issues) and len(actual["attachments"])==len(ATTACHMENT_CASES) and len(actual["journals"])==len(actual["journal_details"])==len(ATTACHMENT_CASES) and all(x["container_type"]=="Issue" for x in actual["attachments"]),"final_business_counts")
        counts={mode:{"attempts":sum(x["mode"]==mode for x in self.receipts),"success":sum(x["mode"]==mode and x["outcome"]=="success" for x in self.receipts),"expected_denial":sum(x["mode"]==mode and x["outcome"]=="expected_denial" for x in self.receipts)} for mode in MODES}
        require(counts["direct"]==counts["proxy"],"direct_proxy_count_mismatch")
        return {"contract_match":True,"synthetic_oracle_only":True,"actual_A3_2_pass":False,
                "api_case_counts":counts,"issue_count":len(actual["issues"]),"attachment_count":len(actual["attachments"]),
                "all_requested_api_denials_sql_unchanged":True,"issue_create_delete_subject_status_mutations":0,"attachment_link_mutations":len(ATTACHMENT_CASES),
                "browser_session_logout_required_separate_actual_gate":True,"receipts":deepcopy(self.receipts)}
