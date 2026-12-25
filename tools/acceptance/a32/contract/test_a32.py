"""Only in-memory synthetic fixtures and pure negative checks. No I/O to a service."""
import copy
import hashlib
import json
import unittest
from urllib.parse import parse_qs, urlsplit, urlencode
from dataclasses import replace

from a32_fixture import *
from a32_oracle import Oracle, Response, canonical, build_cases, seed_state_oracle
from a32_browser_contract import SEQUENCE,verify_browser_session,verify_viewer_browser_visibility,project_location

MARKER="a32-0123456789abcdef"
B=Bindings(MARKER,10,11,1,5,2,1,5,{k:i for i,k in enumerate(PROJECTS,101)},
           {k:i for i,k in enumerate(ISSUES,201)},999001)
SECRET="SYNTHETIC-NOT-A-CREDENTIAL-DO-NOT-PERSIST"

def initial():
    v=expected_seed_state(B)
    for x in v["issues"]:x.update(lock_version=0,updated_on="2026-01-01T00:00:00")
    v["roles"]=[{"id":1,"name":"Manager","builtin":0,"permissions_yaml":"---\n- :view_issues\n- :add_issues\n- :edit_issues\n"},
                {"id":5,"name":"A32 viewer "+MARKER,"builtin":0,"permissions_yaml":"---\n- :view_issues\n"}]
    return v

def raw_state(norm):
    v=copy.deepcopy(norm)
    v["roles"]=[{"id":r["id"],"name":r["name"],"builtin":r["builtin"],"permissions_yaml":"---\n"+"".join("- :"+x+"\n" for x in r["permissions"])} for r in v["roles"]]
    return v

def response(mode,actor,method,target,status,rid,body=b"",ct=None,payload=None,request_ct=None,extra_headers=()):
    headers=[("X-Request-Id",rid),("Content-Length",str(len(body)))]
    if ct:headers.append(("Content-Type",ct))
    headers.extend(extra_headers)
    return Response(mode=mode,actor=actor,method=method,target=target,status=status,headers=tuple(headers),body=body,
                    peer_verified=True,route_verified=True,framing_complete=True,
                    request_body_sha256=None if payload is None else hashlib.sha256(payload).hexdigest(),request_content_type=request_ct)

def issue_json(row):
    return {"id":row["id"],"subject":row["subject"],"description":row["description"],"is_private":row["is_private"],
            **{k:{"id":row[k+"_id"],"name":"SYNTH"} for k in ("project","author","tracker","status")}}

def fixture_case_response(oracle,case,rid):
    body=b"";ct=None;extra=[]
    if case.kind=="identity":
        body=canonical({"user":{"id":B.uid(case.actor),"login":MARKER+"-"+case.actor,"api_key":SECRET}});ct="application/json"
    elif case.kind=="issue":
        body=canonical({"issue":issue_json(next(x for x in oracle.expected["issues"] if x["id"]==B.issues[case.issue]))});ct="application/json"
    elif case.kind=="unauthorized":extra.append(("WWW-Authenticate",'Basic realm="Redmine API"'))
    elif case.kind=="validation":
        body=canonical({"errors":["Subject cannot be blank"]});ct="application/json"
    elif case.kind=="issue_list":
        rows=[x for x in oracle.expected["issues"] if x["project_id"]==B.projects[case.mode+"-shared"]]
        if case.open_only:rows=[x for x in rows if not x["is_closed"]]
        if case.subject_contains:rows=[x for x in rows if case.subject_contains in x["subject"]]
        items=sorted(rows,key=lambda x:x["id"])[case.offset:case.offset+case.limit]
        body=canonical({"issues":[issue_json(x) for x in items],"total_count":len(rows),"limit":case.limit,"offset":case.offset});ct="application/json"
    payload=canonical(case.request_json) if case.request_json is not None else case.request_body
    return response(case.mode,case.actor,case.method,case.target,case.status,rid,body,ct,payload,case.content_type,extra)

def advance_static(o,mode,rids):
    for case in build_cases(B,mode):
        before=raw_state(o.expected)
        o.verify_case(case,fixture_case_response(o,case,next(rids)),before,copy.deepcopy(before))

def attachment_metadata(case,aid):
    s=attachment_spec(B,case)
    return {"id":aid,"filename":s["filename"],"filesize":s["filesize"],"content_type":s["content_type"],"description":s["description"],
            "author":{"id":B.writer_id,"name":"Synthetic"},"content_url":f"http://{MARKER}.test:3000/attachments/download/{aid}/{s['filename']}"}

def uploaded(o,case,aid,rid):
    s=attachment_spec(B,case);req=o.upload_request(case);before=raw_state(o.expected);after=copy.deepcopy(before)
    after["attachments"].append(attachment_row(B,case,aid,False))
    resp=response(case.split("-")[0],"writer","POST",req["target"],201,rid,canonical({"upload":{"id":aid,"token":f"{aid}.{s['digest']}"}}),"application/json",req["body"],req["content_type"])
    return o.verify_upload(case,resp,before,after)[0]

def attach_values(o,handle,rid):
    s=attachment_spec(B,handle.case);req=o.attach_request(handle);before=raw_state(o.expected);after=copy.deepcopy(before)
    aid=handle.attachment_id;mode=handle.case.split("-")[0]
    after["attachments"]=[attachment_row(B,handle.case,aid,True) if x["id"]==aid else x for x in after["attachments"]]
    target=next(x for x in after["issues"] if x["id"]==s["target_id"]);target["lock_version"]+=1;target["updated_on"]="2026-01-01T00:00:01"
    j=900+aid;after["journals"].append({"id":j,"journalized_type":"Issue","journalized_id":s["target_id"],"user_id":B.writer_id,"notes":"","private_notes":False})
    after["journal_details"].append({"id":1300+aid,"journal_id":j,"property":"attachment","prop_key":str(aid),"old_value":None,"value":s["filename"]})
    resp=response(mode,"writer","PUT",req["target"],204,rid,payload=canonical(req["json"]),request_ct=req["content_type"])
    return resp,before,after

def attachment_read_response(case,action,aid,rid):
    mode,vis=case.split("-");s=attachment_spec(B,case);actor="viewer" if action.startswith("viewer-") else "writer"
    meta=action.endswith("-metadata")
    denied=(vis=="restricted" and actor=="viewer") or action=="wrong-filename-denied"
    status=404 if action=="wrong-filename-denied" else 403 if denied else 200
    target=f"/attachments/{aid}.json" if meta else f"/attachments/download/{aid}/{s['filename']}"
    if action=="wrong-filename-denied":target=f"/attachments/download/{aid}/wrong-{s['filename']}"
    if denied:body=b"" if meta else b"<!doctype html><p>Denied</p>";ct=None if meta else "text/html";extra=[]
    elif meta:body=canonical({"attachment":attachment_metadata(case,aid)});ct="application/json";extra=[]
    else:body=attachment_bytes(MARKER,case);ct=s["content_type"];extra=[("Content-Disposition",f"attachment; filename=\"{s['filename']}\"")]
    return response(mode,actor,"GET",target,status,rid,body,ct,extra_headers=extra)

def seeded_oracle():
    return Oracle(B,initial())

class FixtureTests(unittest.TestCase):
    def test_spec_and_sql(self):
        s=fixture_spec(MARKER);self.assertEqual(len(s["projects"]),4);self.assertEqual(len(s["issues"]),8);self.assertEqual(len(s["memberships"]),6)
        query=snapshot_sql(B)
        self.assertTrue(query.startswith("BEGIN TRANSACTION READ ONLY;"))
        self.assertIn("journal_details",query);self.assertNotRegex(query,r"\b(INSERT|UPDATE|DELETE|ALTER|DROP)\b")
        self.assertNotIn("password",query);self.assertNotIn("token",query)
        query_values=parse_qs(urlsplit(issue_list_target(B,"direct",offset=0,limit=10,subject_contains="筛选甲")).query)
        self.assertEqual(query_values,{"project_id":[str(B.projects["direct-shared"])],"status_id":["*"],"sort":["id:asc"],"offset":["0"],"limit":["10"],"subject":["~筛选甲"]})
        self.assertEqual(len(attachment_bytes(MARKER,"direct-shared")),32768)
        self.assertNotEqual(attachment_bytes(MARKER,"direct-shared"),attachment_bytes(MARKER,"proxy-shared"))
    def test_bad_ids_and_role(self):
        with self.assertRaises(ContractError):seed_state_oracle(replace(B,viewer_id=10),initial())
        with self.assertRaises(ContractError):seed_state_oracle(replace(B,missing_issue_id=B.issues["direct-open-a"]),initial())
        bad=initial();bad["roles"][1]["permissions_yaml"]+=" - :edit_issues\n"
        with self.assertRaises(ContractError):seed_state_oracle(B,bad)
        bad=initial();bad["roles"][1]["permissions_yaml"]+="\n- :edit_issues\n"
        with self.assertRaises(ContractError):seed_state_oracle(B,bad)
        bad=initial();bad["roles"][1]["permissions_yaml"]="---\n- :view_issues\n- :edit_issues\n"
        with self.assertRaises(ContractError):seed_state_oracle(B,bad)
        bad=initial();bad["users"][1]["admin"]=True
        with self.assertRaises(ContractError):seed_state_oracle(B,bad)
        bad=initial();bad["users"][1]["password"]=SECRET
        with self.assertRaises(ContractError):seed_state_oracle(B,bad)

class OracleTests(unittest.TestCase):
    def test_complete_synthetic_two_modes(self):
        o=seeded_oracle();rids=(f"id-{i}" for i in range(1,200));aid=1;tokens=[]
        for mode in MODES:
            advance_static(o,mode,rids)
            for vis in ("shared","restricted"):
                case=f"{mode}-{vis}";h=uploaded(o,case,aid,next(rids));tokens.append(h.token)
                resp,before,after=attach_values(o,h,next(rids));o.verify_attach(h,resp,before,after)
                for action in ("writer-metadata","writer-download","viewer-metadata","viewer-download","wrong-filename-denied"):
                    before=raw_state(o.expected)
                    o.verify_attachment_read(case,action,aid,attachment_read_response(case,action,aid,next(rids)),before,copy.deepcopy(before),MARKER+".test:3000")
                aid+=1
        summary=o.finalize(raw_state(o.expected));self.assertFalse(summary["actual_A3_2_pass"]);self.assertTrue(summary["contract_match"])
        self.assertEqual(summary["api_case_counts"]["direct"],summary["api_case_counts"]["proxy"]);self.assertEqual(len(summary["receipts"]),70)
        self.assertEqual(summary["issue_count"],8);self.assertEqual(summary["attachment_count"],4)
        encoded=json.dumps(summary)
        self.assertNotIn(SECRET,encoded)
        for token in tokens:self.assertNotIn(token,encoded)
        self.assertNotIn('"body"',encoded);self.assertNotIn("api_key",encoded)
    def test_actor_frame_rid_errors(self):
        o=seeded_oracle();c=build_cases(B,"direct")[0];before=raw_state(o.expected);r=fixture_case_response(o,c,"r1")
        for bad in (replace(r,actor="viewer"),replace(r,request_body_sha256="a"*64),replace(r,framing_complete=False),replace(r,status=403),replace(r,headers=r.headers+(("X-Request-Id","r2"),)),replace(r,headers=r.headers+(("Transfer-Encoding","chunked"),)),replace(r,body=r.body[:-1])):
            with self.assertRaises(ContractError):o.verify_case(c,bad,before,before)
        self.assertEqual(o.position,0);o.verify_case(c,r,before,before)
        c2=build_cases(B,"direct")[1];r2=fixture_case_response(o,c2,"r1")
        with self.assertRaises(ContractError):o.verify_case(c2,r2,before,before)
    def test_denial_mutation_and_hidden_data_rejected(self):
        o=seeded_oracle();cases=build_cases(B,"direct")
        for i,c in enumerate(cases[:8]):
            before=raw_state(o.expected);o.verify_case(c,fixture_case_response(o,c,f"id{i}"),before,before)
        c=cases[8];self.assertEqual(c.key,"viewer-edit-denied")
        before=raw_state(o.expected);r=fixture_case_response(o,c,"denied-next")
        for kind in ("subject","clock","journal","attachments"):
            after=copy.deepcopy(before)
            if kind=="subject":after["issues"][0]["subject"]="changed"
            elif kind=="clock":after["issues"][0]["lock_version"]+=1
            elif kind=="journal":after["journals"].append({"id":999,"journalized_type":"Issue","journalized_id":B.issues["direct-open-a"],"user_id":B.viewer_id,"notes":"bad","private_notes":False})
            else:after["attachments"].append(attachment_row(B,"direct-shared",999,False))
            with self.assertRaises(ContractError):o.verify_case(c,r,before,after)
        self.assertEqual(o.position,8)
    def test_snapshot_and_binding_detached_from_caller(self):
        projects=dict(B.projects);issues=dict(B.issues)
        detached=replace(B,projects=projects,issues=issues)
        projects["direct-shared"]=999;issues["direct-open-a"]=998
        self.assertEqual(detached.projects,B.projects);self.assertEqual(detached.issues,B.issues)
        with self.assertRaises(TypeError):detached.issues["direct-open-a"]=1
        seed=initial();o=Oracle(detached,seed)
        c=build_cases(B,"direct")[0];r=fixture_case_response(o,c,"one")
        seed["issues"][0]["description"]="external mutation"
        with self.assertRaises(ContractError):o.verify_case(c,r,seed,seed)
        clean=initial();receipt=o.verify_case(c,r,clean,clean)
        clean["issues"][0]["description"]="mutated after acceptance"
        receipt["sql_match"]=False
        c=build_cases(B,"direct")[1];r=fixture_case_response(o,c,"two")
        with self.assertRaises(ContractError):o.verify_case(c,r,clean,clean)
        self.assertTrue(o.receipts[0]["sql_match"])
        clean=initial();o.verify_case(c,r,clean,clean)
        self.assertEqual(o.position,2)

    def test_viewer_success_json_hidden_leak_rejected(self):
        o=seeded_oracle();cases=build_cases(B,"direct");state=raw_state(o.expected)
        o.verify_case(cases[0],fixture_case_response(o,cases[0],"writer"),state,state)
        c=cases[1];r=fixture_case_response(o,c,"viewer")
        h=fixture_spec(MARKER)["issues"]["proxy-hidden"]
        for hidden in (h["description"],"".join("&#x%x;"%ord(x) for x in h["subject"]),f"PulseGate A3.2 {MARKER} direct-restricted "):
            bad=json.loads(r.body);bad["user"]["extra"]={"nested":[hidden]}
            leaking=response(c.mode,c.actor,c.method,c.target,200,"viewer",canonical(bad),"application/json")
            with self.assertRaises(ContractError):o.verify_case(c,leaking,state,state)
        self.assertEqual(o.position,1)
        # Ordinary current-user API key remains memory-only; not rejected as a
        # hidden fixture field, not persisted by accepted semantic receipt.
        accepted=o.verify_case(c,r,state,state)
        self.assertNotIn(SECRET,json.dumps(accepted))
    def test_case_not_prelocked_and_json_duplicate(self):
        o=seeded_oracle();c=build_cases(B,"direct")[0];state=raw_state(o.expected);r=fixture_case_response(o,c,"r")
        with self.assertRaises(ContractError):o.verify_case(replace(c,status=400),r,state,state)
        payload=b'{"user":{"id":10,"id":10,"login":"x"}}'
        bad=response("direct","writer","GET",c.target,200,"r",payload,"application/json")
        with self.assertRaises(ContractError):o.verify_case(c,bad,state,state)
    def test_pagination_wrong_id_or_meta(self):
        o=seeded_oracle();cases=build_cases(B,"direct")
        for i,c in enumerate(cases[:13]):
            state=raw_state(o.expected);o.verify_case(c,fixture_case_response(o,c,f"r{i}"),state,state)
        c=cases[13];self.assertEqual(c.kind,"issue_list")
        r=fixture_case_response(o,c,"page");p=json.loads(r.body)
        for wrong in (dict(p,total_count=99),dict(p,offset=1),dict(p,issues=[])):
            bad=response(c.mode,c.actor,c.method,c.target,200,"page",canonical(wrong),"application/json")
            state=raw_state(o.expected)
            with self.assertRaises(ContractError):o.verify_case(c,bad,state,state)
    def test_upload_wrong_hash_or_extra_attachment_and_journal(self):
        o=seeded_oracle();advance_static(o,"direct",(f"r{i}" for i in range(30)));case="direct-shared";s=attachment_spec(B,case);req=o.upload_request(case);before=raw_state(o.expected);after=copy.deepcopy(before)
        after["attachments"]=[attachment_row(B,case,25,False)]
        bad=response("direct","writer","POST",req["target"],201,"up",canonical({"upload":{"id":25,"token":"25."+"0"*64}}),"application/json",req["body"],req["content_type"])
        with self.assertRaises(ContractError):o.verify_upload(case,bad,before,after)
        h=uploaded(o,case,25,"up")
        r,bef,aft=attach_values(o,h,"attach")
        bad_after=copy.deepcopy(aft);bad_after["journal_details"][0]["value"]="wrong.bin"
        with self.assertRaises(ContractError):o.verify_attach(h,r,bef,bad_after)
        o.verify_attach(h,r,bef,aft)
        with self.assertRaises(ContractError):o.attach_request(h)
    def test_metadata_cross_origin_and_attachment_truncate(self):
        o=seeded_oracle();advance_static(o,"direct",(f"r{i}" for i in range(30)));case="direct-shared";h=uploaded(o,case,25,"up")
        r,bef,aft=attach_values(o,h,"attach");o.verify_attach(h,r,bef,aft)
        state=raw_state(o.expected);r=attachment_read_response(case,"writer-metadata",25,"meta")
        obj=json.loads(r.body);obj["attachment"]["content_url"]="http://external.invalid/attachments/download/25/anything.bin"
        bad=response("direct","writer","GET",r.target,200,"meta",canonical(obj),"application/json")
        with self.assertRaises(ContractError):o.verify_attachment_read(case,"writer-metadata",25,bad,state,state,MARKER+".test:3000")
        o.verify_attachment_read(case,"writer-metadata",25,r,state,state,MARKER+".test:3000")
        r=attachment_read_response(case,"writer-download",25,"bytes")
        # Same length but different payload; exact digest/bytes fail.
        corrupt=replace(r,body=b"X"+r.body[1:])
        with self.assertRaises(ContractError):o.verify_attachment_read(case,"writer-download",25,corrupt,state,state,MARKER+".test:3000")
        with self.assertRaises(ContractError):o.verify_attachment_read(case,"writer-download",25,replace(r,body=r.body[:-1]),state,state,MARKER+".test:3000")
        with self.assertRaises(ContractError):o.finalize(state)

    def test_attachment_denial_leak_and_expected_disposition(self):
        o=seeded_oracle();rr=(f"r{i}" for i in range(100));advance_static(o,"direct",rr)
        authority=MARKER+".test:3000"
        for case,aid in (("direct-shared",25),("direct-restricted",26)):
            h=uploaded(o,case,aid,next(rr));r,bef,aft=attach_values(o,h,next(rr));o.verify_attach(h,r,bef,aft)
            for action in ("writer-metadata","writer-download","viewer-metadata","viewer-download","wrong-filename-denied"):
                state=raw_state(o.expected);r=attachment_read_response(case,action,aid,next(rr))
                if action=="writer-download":
                    malformed=replace(r,headers=tuple((k,v) if k!="Content-Disposition" else (k,'attachment; filename="wrong.bin"') for k,v in r.headers))
                    with self.assertRaises(ContractError):o.verify_attachment_read(case,action,aid,malformed,state,state,authority)
                if case.endswith("-restricted") and action=="viewer-download":
                    leaked=attachment_bytes(MARKER,case).split(b"\r\n",1)[0]
                    bad=response("direct","viewer","GET",r.target,403,"leaked",leaked,"text/html")
                    with self.assertRaises(ContractError):o.verify_attachment_read(case,action,aid,bad,state,state,authority)
                    bad=replace(r,headers=r.headers+(("Content-Disposition",'attachment; filename="protected.bin"'),))
                    with self.assertRaises(ContractError):o.verify_attachment_read(case,action,aid,bad,state,state,authority)
                o.verify_attachment_read(case,action,aid,r,state,state,authority)

class BrowserContractTests(unittest.TestCase):
    def events(self):
        return [dict(mode="proxy",actor="viewer",step=step,method=method,path=path,status=status,location_path=location,location_query_contract="exact_back_url" if step in ("protected-before","protected-after-logout") else "absent" if location is None else "empty",request_query_absent=True,identity_verified=identity,csrf_form_or_submission_verified=csrf,same_origin=True,actual_browser_network_verified=True,no_basic_or_api_key=True,rid=f"browser-{i}")
                for i,(step,method,path,status,location,identity,csrf) in enumerate(SEQUENCE)]
    def test_logout_trace(self):
        before=initial();events=self.events();r=verify_browser_session(B,"proxy","viewer",events,before,copy.deepcopy(before))
        self.assertTrue(r["session_trace_contract_match"]);self.assertFalse(r["actual_browser_A3_2_pass"])
    def test_logout_401_vs_redirect_and_basic_confusion(self):
        before=initial()
        for patch in ({"status":200},{"location_query_contract":"empty"},{"request_query_absent":False},{"location_path":"/evil"},{"no_basic_or_api_key":False},{"identity_verified":True},{"actual_browser_network_verified":False},{"rid":"browser-0"},{"cookie":SECRET}):
            ev=self.events();ev[-1].update(patch)
            with self.assertRaises(ContractError):verify_browser_session(B,"proxy","viewer",ev,before,before)

    def test_location_exact_back_url_and_no_query(self):
        origin=f"http://{MARKER}.test:3000"
        suffix="/login?"+urlencode({"back_url":origin+"/my/account"})
        for raw in (suffix,origin+suffix):
            self.assertEqual(project_location(B,raw,"/login","exact_back_url"),{"location_path":"/login","location_query_contract":"exact_back_url"})
        self.assertEqual(project_location(B,origin+"/","/","empty"),{"location_path":"/","location_query_contract":"empty"})
        self.assertEqual(project_location(B,None,None,"absent"),{"location_path":None,"location_query_contract":"absent"})
        for bad in ("/login",suffix+"&extra=1",suffix+"&"+urlencode({"back_url":origin+"/foo"}),suffix+"#x","https://external.invalid"+suffix,"//"+MARKER+".test:3000"+suffix,"http://user@"+MARKER+".test:3000"+suffix,"/login?back_url=%X","/login?back_url="+urlencode({"x":"http://external.invalid"})):
            with self.assertRaises(ContractError):project_location(B,bad,"/login","exact_back_url")
        with self.assertRaises(ContractError):project_location(B,"/my/page?back_url=foo","/my/page","empty")
        with self.assertRaises(ContractError):project_location(B,"/",None,"absent")
    def test_browser_viewer_private_denial(self):
        before=initial()
        ev=[dict(mode="direct",actor="viewer",method="GET",path=f"/issues/{B.issues[k]}",status=status,request_query_absent=True,same_origin=True,actual_browser_network_verified=True,authenticated_viewer_session_verified=True,no_basic_or_api_key=True,expected_visible_fields_match=visible,protected_content_absent=True,rid=f"v{i}") for i,(k,status,visible) in enumerate([("direct-open-a",200,True),("direct-hidden",403,False)])]
        self.assertTrue(verify_viewer_browser_visibility(B,"direct",ev,before,before)["visibility_contract_match"])
        for patch in ({"status":200},{"protected_content_absent":False},{"authenticated_viewer_session_verified":False},{"rid":"v0"},{"actor":"writer"}):
            trial=copy.deepcopy(ev);trial[-1].update(patch)
            with self.assertRaises(ContractError):verify_viewer_browser_visibility(B,"direct",trial,before,before)
