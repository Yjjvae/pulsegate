"""Pure safe event contract for a future *real browser* session adapter.
Not a browser, no HTTP, no session secret storage, no simulated PASS claim.
"""
from a32_fixture import Bindings, MODES, require
from urllib.parse import urlsplit, parse_qsl
import re
from a32_oracle import RID_RE, normalize_snapshot, seed_state_oracle

# The exact known auth flow uses the default /login form with no back_url,
# the actual logout confirmation form, then a fresh protected page request.
SEQUENCE=(
 ("protected-before","GET","/my/account",302,"/login",False,False),
 ("login-form","GET","/login",200,None,False,True),
 ("login-submit","POST","/login",302,"/my/page",False,True),
 ("account","GET","/my/account",200,None,True,False),
 ("refresh","GET","/my/account",200,None,True,False),
 ("logout-form","GET","/logout",200,None,True,True),
 ("logout-submit","POST","/logout",302,"/",False,True),
 ("protected-after-logout","GET","/my/account",302,"/login",False,False),
)

def project_location(b:Bindings,raw_location,expected_path,query_contract):
    """Future real browser adapter validates the actual exact Location in
    transient memory; returns only its expected path and a fixed query enum.
    No raw redirect or query persisted.
    """
    b.validate()
    if query_contract=="absent":
        require(raw_location is None and expected_path is None,"browser_unexpected_location")
        return {"location_path":None,"location_query_contract":"absent"}
    require(query_contract in ("exact_back_url","empty") and expected_path in ("/login","/my/page","/"),"browser_location_policy")
    require(isinstance(raw_location,str) and 0<len(raw_location)<4096 and all(ord(c)>32 and ord(c)!=127 for c in raw_location) and not re.search(r"%(?![0-9a-fA-F]{2})",raw_location),"browser_location_format")
    require("\\" not in raw_location,"browser_location_format")
    origin="http://"+b.marker+".test:3000"
    try:parsed=urlsplit(raw_location)
    except ValueError:require(False,"browser_location_format")
    if parsed.scheme or parsed.netloc:
        require(parsed.scheme=="http" and parsed.netloc==b.marker+".test:3000","browser_location_authority")
    else:require(raw_location.startswith("/") and not raw_location.startswith("//"),"browser_location_authority")
    require(parsed.path==expected_path and not parsed.fragment and "#" not in raw_location,"browser_location_path")
    if query_contract=="empty":
        require(not parsed.query and "?" not in raw_location,"browser_location_query")
    else:
        try:query=parse_qsl(parsed.query,strict_parsing=True,keep_blank_values=True,encoding="utf-8",errors="strict",max_num_fields=2)
        except (UnicodeError,ValueError):require(False,"browser_location_query")
        require(query==[("back_url",origin+"/my/account")],"browser_location_back_url")
    return {"location_path":expected_path,"location_query_contract":query_contract}


def verify_browser_session(b:Bindings,mode,actor,events,before,after):
    """The live browser adapter must prove DOM/session behavior, actual peers,
    all request IDs and independent SQL before calling this pure checker.
    HTTP auth and browser cookies must never be mixed (Rails API null session).
    Cookie/header values or full HTML are never inputs to this projection.
    """
    b.validate()
    require(mode in MODES and actor in ("writer","viewer"),"browser_identity_scope")
    require(isinstance(events,list) and len(events)==len(SEQUENCE),"browser_trace_coverage")
    require(seed_state_oracle(b,before)==normalize_snapshot(after),"browser_session_business_sql_changed")
    keys={"mode","actor","step","method","path","status","location_path","location_query_contract","request_query_absent","identity_verified","csrf_form_or_submission_verified","same_origin","actual_browser_network_verified","no_basic_or_api_key","rid"}
    rids=set();safe=[]
    for event,(step,method,path,status,location,identity,csrf) in zip(events,SEQUENCE):
        require(isinstance(event,dict) and set(event)==keys,"browser_trace_schema")
        require(event["mode"]==mode and event["actor"]==actor and event["step"]==step and event["method"]==method and event["path"]==path and type(event["status"]) is int and event["status"]==status and event["location_path"]==location,"browser_trace_route_status")
        query_contract="exact_back_url" if step in ("protected-before","protected-after-logout") else "absent" if location is None else "empty"
        require(event["location_query_contract"]==query_contract and event["request_query_absent"] is True,"browser_trace_query_contract")
        require(event["identity_verified"] is identity and event["csrf_form_or_submission_verified"] is csrf and all(event[k] is True for k in ("same_origin","actual_browser_network_verified","no_basic_or_api_key")),"browser_trace_session_gate")
        rid=event["rid"];require(isinstance(rid,str) and RID_RE.fullmatch(rid) is not None and rid not in rids,"browser_trace_rid")
        rids.add(rid)
        safe.append({k:event[k] for k in sorted(keys)})
    return {"mode":mode,"actor":actor,"session_trace_contract_match":True,"actual_browser_A3_2_pass":False,
            "expected_post_logout_denial":True,"sql_business_state_unchanged":True,
            "trace":safe,"requires_real_browser_and_log_correlation":True}

def verify_viewer_browser_visibility(b:Bindings,mode,events,before,after):
    """Separate actual-browser cookie-authenticated viewer session segment.
    The future adapter checks protected DOM content in memory, logs only exact
    booleans/IDs. Must be collected after real viewer login and before logout.
    """
    b.validate();require(mode in MODES,"browser_mode")
    require(seed_state_oracle(b,before)==normalize_snapshot(after),"browser_visibility_business_sql_changed")
    require(isinstance(events,list) and len(events)==2,"browser_visibility_trace")
    keys={"mode","actor","method","path","status","request_query_absent","same_origin","actual_browser_network_verified","authenticated_viewer_session_verified","no_basic_or_api_key","expected_visible_fields_match","protected_content_absent","rid"}
    expected=[(f"/issues/{b.issues[mode+'-open-a']}",200,True,True),(f"/issues/{b.issues[mode+'-hidden']}",403,False,True)]
    ids=set();receipts=[]
    for event,(path,status,visible,absent) in zip(events,expected):
        require(isinstance(event,dict) and set(event)==keys,"browser_visibility_schema")
        require(event["mode"]==mode and event["actor"]=="viewer" and event["method"]=="GET" and event["path"]==path and type(event["status"]) is int and event["status"]==status,"browser_visibility_route_status")
        require(event["expected_visible_fields_match"] is visible and event["protected_content_absent"] is absent and all(event[k] is True for k in ("request_query_absent","same_origin","actual_browser_network_verified","authenticated_viewer_session_verified","no_basic_or_api_key")),"browser_visibility_gate")
        rid=event["rid"];require(isinstance(rid,str) and RID_RE.fullmatch(rid) is not None and rid not in ids,"browser_visibility_rid")
        ids.add(rid);receipts.append({k:event[k] for k in sorted(keys)})
    return {"mode":mode,"actor":"viewer","visibility_contract_match":True,"actual_browser_A3_2_pass":False,"requires_real_browser_and_log_correlation":True,"trace":receipts}
