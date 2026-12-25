"""Synthetic specification only. No database, filesystem seed, HTTP or credentials."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Mapping
from types import MappingProxyType
from urllib.parse import urlencode

MAIN = "2c695443a9acc9a338aa02ebf42b1cd8b8c5b55c"
TREE = "be4a67804c30012baf2462c3efdeb7f232973cc1"
SOURCE_TAR_SHA256 = "f129de943e0d86314e248c77487ca17e2a80bf3ff1c825bde0a6f72b47fcaf13"
REDMINE = "redmine@sha256:a5ba55df60dcc189e42bfc5ee47eaa03221c11d499cce4b8600c030dbb7cb8f1"
POSTGRES = "postgres@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328"
REDMINE_FULL = "6.1.7.stable"
PG_NUMERIC = "18.7"
MARKER = re.compile(r"a32-[0-9a-f]{16}\Z")
MODES = ("direct", "proxy")
PROJECTS = tuple(f"{mode}-{visibility}" for mode in MODES for visibility in ("shared", "restricted"))
ISSUES = tuple(f"{mode}-{kind}" for mode in MODES for kind in ("open-a", "open-b", "closed", "hidden"))
ATTACHMENT_CASES = tuple(f"{mode}-{visibility}" for mode in MODES for visibility in ("shared", "restricted"))
MAX_BODY = 8 * 1024 * 1024
ATTACHMENT_SIZE = 32768

class ContractError(ValueError):
    """Fixed safe failure messages only; do not include raw response/data."""

def require(ok: bool, code: str) -> None:
    if not ok:
        raise ContractError(code)

def positive_id(x: object) -> bool:
    return type(x) is int and 0 < x < 2**31

def validate_marker(marker: str) -> str:
    require(isinstance(marker, str) and MARKER.fullmatch(marker) is not None, "invalid_marker")
    return marker

def fixture_spec(marker: str) -> dict:
    """Declarative seed input. Runtime generates fresh credentials solely in memory."""
    validate_marker(marker)
    issues = {}
    for mode in MODES:
        for suffix in ("open-a", "open-b", "closed", "hidden"):
            key = f"{mode}-{suffix}"
            visibility = "restricted" if suffix == "hidden" else "shared"
            issue_status = "closed" if suffix == "closed" else "open"
            phrase = {"open-a":"筛选甲", "open-b":"筛选乙", "closed":"完成项", "hidden":"受限项"}[suffix]
            issues[key] = {
                "project":f"{mode}-{visibility}", "author":"writer", "status":issue_status,
                "subject":f"{marker} {mode} {phrase}", "description":f"A3.2 合成工单 {key} 中文",
                "is_private":False,
            }
    return {
        "marker": marker,
        "roles": {
            "manager": {"name":"Manager", "required_permissions":["view_issues","add_issues","edit_issues"]},
            "viewer": {"name":f"A32 viewer {marker}", "exact_permissions":["view_issues"]},
        },
        "users": {actor:{"login":f"{marker}-{actor}","admin":False,"status":1,"language":"en"} for actor in ("writer","viewer")},
        "projects": {key:{"identifier":f"{marker}-{key}","is_public":False,"modules":["issue_tracking"]} for key in PROJECTS},
        "memberships":[{"project":key,"user":actor,"role":"manager" if actor=="writer" else "viewer"}
                       for key in PROJECTS for actor in (("writer","viewer") if key.endswith("-shared") else ("writer",))],
        "issues":issues,
        "settings":{"login_required":"1","rest_api_enabled":"1","protocol":"http","host_name":marker+".test:3000","minimum_attachment_kb":32},
        "attachments_initial_count":0,
    }

@dataclass(frozen=True)
class Bindings:
    """Only actual validated seed/database IDs in a future integration run.
    IDs in unit tests are intentionally synthetic.
    """
    marker: str
    writer_id: int
    viewer_id: int
    manager_role_id: int
    viewer_role_id: int
    tracker_id: int
    open_status_id: int
    closed_status_id: int
    projects: Mapping[str,int]
    issues: Mapping[str,int]
    missing_issue_id: int

    def __post_init__(self):
        # Frozen dataclass fields alone do not freeze caller-owned mappings.
        require(isinstance(self.projects, Mapping) and isinstance(self.issues, Mapping),"binding_mapping_type")
        object.__setattr__(self,"projects",MappingProxyType(dict(self.projects)))
        object.__setattr__(self,"issues",MappingProxyType(dict(self.issues)))

    def validate(self) -> None:
        validate_marker(self.marker)
        require(set(self.projects)==set(PROJECTS) and set(self.issues)==set(ISSUES),"binding_key_set")
        for values in (
            [self.writer_id,self.viewer_id], [self.manager_role_id,self.viewer_role_id],
            [self.open_status_id,self.closed_status_id], [self.tracker_id],
            list(self.projects.values()), list(self.issues.values())+[self.missing_issue_id],
        ):
            require(all(positive_id(x) for x in values) and len(values)==len(set(values)), "binding_id_set")

    def uid(self, actor: str) -> int:
        require(actor in ("writer","viewer"),"invalid_actor")
        return self.writer_id if actor=="writer" else self.viewer_id

    def role(self, actor: str) -> int:
        return self.manager_role_id if actor=="writer" else self.viewer_role_id

def expected_seed_state(b: Bindings) -> dict:
    """Static expectations. Manager's actual permission list is checked separately."""
    b.validate()
    s=fixture_spec(b.marker)
    projects=[{"id":b.projects[k],"identifier":v["identifier"],"is_public":False} for k,v in s["projects"].items()]
    users=[{"id":b.uid(k),"login":v["login"],"admin":False,"status":1,"language":"en"} for k,v in s["users"].items()]
    memberships=[{"project_id":b.projects[x["project"]],"user_id":b.uid(x["user"]),"role_id":b.role(x["user"])} for x in s["memberships"]]
    issues=[]
    for key,v in s["issues"].items():
        closed=v["status"]=="closed"
        issues.append({"id":b.issues[key],"project_id":b.projects[v["project"]],"author_id":b.writer_id,
                       "tracker_id":b.tracker_id,"status_id":b.closed_status_id if closed else b.open_status_id,
                       "is_closed":closed,"is_private":False,"subject":v["subject"],"description":v["description"]})
    return {"projects":projects,"users":users,"memberships":memberships,"issues":issues,"attachments":[],"journals":[],"journal_details":[]}

def attachment_bytes(marker: str, case: str) -> bytes:
    """Deterministic non-secret mixed binary/UTF-8 fixture; no executable content."""
    validate_marker(marker);require(case in ATTACHMENT_CASES,"invalid_attachment_case")
    prefix=(f"PulseGate A3.2 {marker} {case} 中文\r\n").encode("utf-8")
    pattern=bytes(range(256))
    return (prefix+pattern*((ATTACHMENT_SIZE//256)+1))[:ATTACHMENT_SIZE]

def attachment_spec(b: Bindings, case: str) -> dict:
    b.validate();require(case in ATTACHMENT_CASES,"invalid_attachment_case")
    mode,vis=case.split("-")
    data=attachment_bytes(b.marker,case)
    return {"filename":f"{b.marker}-{case}.bin","filesize":len(data),"digest":hashlib.sha256(data).hexdigest(),
            "content_type":"application/octet-stream","description":f"A3.2 附件 {case}",
            "author_id":b.writer_id,"target_id":b.issues[f"{mode}-{'open-a' if vis=='shared' else 'hidden'}"]}

def attachment_row(b: Bindings, case: str, attachment_id: int, attached: bool) -> dict:
    require(positive_id(attachment_id),"invalid_attachment_id")
    spec=attachment_spec(b,case)
    return {"id":attachment_id,"container_type":"Issue" if attached else None,
            "container_id":spec["target_id"] if attached else None,
            "author_id":spec["author_id"],"filename":spec["filename"],"filesize":spec["filesize"],
            "content_type":spec["content_type"],"digest":spec["digest"],
            "description":spec["description"] if attached else None}

def issue_list_target(b: Bindings, mode: str, *, offset: int, limit: int, open_only: bool=False, subject_contains: str|None=None) -> str:
    b.validate();require(mode in MODES and type(offset) is int and offset in (0,1,2,3) and type(limit) is int and limit in (1,10),"invalid_list_query")
    require(subject_contains in (None,"筛选甲"),"unexpected_subject_filter")
    pairs=[("project_id",str(b.projects[mode+"-shared"])),("status_id",str(b.open_status_id) if open_only else "*"),("sort","id:asc"),("offset",str(offset)),("limit",str(limit))]
    if subject_contains is not None:pairs.append(("subject","~"+subject_contains))
    return "/issues.json?"+urlencode(pairs)

def snapshot_sql(b: Bindings) -> str:
    """Exact static read-only SQL for a *verified disposable* fresh fixture DB.
    No credential/profile/token/session columns, no data mutation. Never run on another DB.
    The future runner must verify owned DB CID/image and server PostgreSQL 18.7 first.
    """
    b.validate();uids=f"{b.writer_id},{b.viewer_id}";rids=f"{b.manager_role_id},{b.viewer_role_id}"
    return f"""BEGIN TRANSACTION READ ONLY;
SELECT json_build_object(
 'projects', COALESCE((SELECT json_agg(q ORDER BY q.id) FROM (SELECT id,identifier,is_public FROM projects) q),'[]'::json),
 'users', COALESCE((SELECT json_agg(q ORDER BY q.id) FROM (SELECT id,login,admin,status,language FROM users WHERE id IN ({uids})) q),'[]'::json),
 'roles', COALESCE((SELECT json_agg(q ORDER BY q.id) FROM (SELECT id,name,builtin,permissions AS permissions_yaml FROM roles WHERE id IN ({rids})) q),'[]'::json),
 'memberships', COALESCE((SELECT json_agg(q ORDER BY q.project_id,q.user_id,q.role_id) FROM (SELECT m.project_id,m.user_id,mr.role_id FROM members m JOIN member_roles mr ON mr.member_id=m.id) q),'[]'::json),
 'issues', COALESCE((SELECT json_agg(q ORDER BY q.id) FROM (SELECT i.id,i.project_id,i.author_id,i.tracker_id,i.status_id,s.is_closed,i.is_private,i.subject,i.description,i.lock_version,i.updated_on FROM issues i JOIN issue_statuses s ON s.id=i.status_id) q),'[]'::json),
 'attachments', COALESCE((SELECT json_agg(q ORDER BY q.id) FROM (SELECT id,container_type,container_id,author_id,filename,filesize,content_type,digest,description FROM attachments) q),'[]'::json),
 'journals', COALESCE((SELECT json_agg(q ORDER BY q.id) FROM (SELECT id,journalized_type,journalized_id,user_id,notes,private_notes FROM journals) q),'[]'::json),
 'journal_details', COALESCE((SELECT json_agg(q ORDER BY q.id) FROM (SELECT id,journal_id,property,prop_key,old_value,value FROM journal_details) q),'[]'::json)
);
COMMIT;"""
