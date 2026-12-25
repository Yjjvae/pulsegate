"""Deterministic extension of frozen V10 isolated transport. No invocation here."""
from pathlib import Path
import hashlib
REFERENCE='4960f255c956b179bbe6be1d896e8d2b28a5f0752552894122e8fe2937ae28af'

CONNECTIONS=r'''def connections(request):
    require(isinstance(request,dict) and set(request)=={'mode','authority','endpoints','subnet','method','target','headers','body_b64','timeout_s','not_after_unix_ns'})
    authority=request['authority']; require(isinstance(authority,str) and AUTHORITY.fullmatch(authority) is not None)
    marker=authority.split('.')[0]
    endpoints=request['endpoints']; require(type(endpoints) is dict and set(endpoints)=={'direct','proxy'})
    net=ipaddress.IPv4Network(request['subnet'],strict=True);require(net.prefixlen>=16)
    seen=set()
    for mode,port in [('direct',3000),('proxy',8080)]:
        ep=endpoints[mode];require(type(ep) is dict and set(ep)=={'ip','port'})
        ip=ipaddress.IPv4Address(ep['ip']);require(ip in net and ip not in seen and ip not in (net.network_address,net.broadcast_address) and type(ep['port']) is int and ep['port']==port)
        seen.add(ip)
    mode=request['mode'];require(mode in endpoints)
    method=request['method'];target=request['target'];headers=request['headers']
    require(method in ('GET','POST','PUT') and isinstance(target,str) and 0<len(target)<=8192 and target.startswith('/') and not target.startswith('//') and not any(ord(c)<32 for c in target))
    u=urllib.parse.urlsplit(target); require(not u.scheme and not u.netloc and not u.fragment)
    path=u.path; ident=r'[1-9][0-9]{0,9}'
    filename=r'(?:wrong-)?'+re.escape(marker)+r'-(?:direct|proxy)-(?:shared|restricted)\.bin'
    read=path in ('/users/current.json','/issues.json') or re.fullmatch(r'/issues/'+ident+r'\.json',path) or re.fullmatch(r'/attachments/'+ident+r'\.json',path) or re.fullmatch(r'/attachments/download/'+ident+r'/'+filename,path)
    readiness=method=='GET' and path in ('/healthz','/up','/login') and not u.query
    require(readiness or (method=='GET' and read) or (method=='PUT' and re.fullmatch(r'/issues/'+ident+r'\.json',path)) or (method=='POST' and path in ('/issues.json','/uploads.json')))
    if path=='/uploads.json':
        pairs=urllib.parse.parse_qsl(u.query,strict_parsing=True,keep_blank_values=True,max_num_fields=2)
        require(len(pairs)==2 and pairs[0][0]=='filename' and re.fullmatch(re.escape(marker)+r'-'+mode+r'-(?:shared|restricted)\.bin',pairs[0][1]) is not None and pairs[1]==('content_type','application/octet-stream'))
    elif path=='/issues.json' and method=='GET':
        pairs=urllib.parse.parse_qsl(u.query,strict_parsing=True,keep_blank_values=True,max_num_fields=6)
        require([k for k,_ in pairs] in (['project_id','status_id','sort','offset','limit'],['project_id','status_id','sort','offset','limit','subject']))
        q=dict(pairs)
        require(re.fullmatch(ident,q['project_id']) and (q['status_id']=='*' or re.fullmatch(ident,q['status_id'])) and q['sort']=='id:asc' and q['offset'] in ('0','1','2','3') and q['limit'] in ('1','10') and q.get('subject') in (None,'~筛选甲'))
    else:require(not u.query)
    require(isinstance(headers,dict) and set(headers)<=ALLOWED_HEADERS and all(isinstance(v,str) and not any(c in v for c in '\r\n\0') for v in headers.values()))
    if readiness and mode=='direct' and target=='/healthz':require(headers.get('Host') in (authority,authority.split(':')[0]))
    else:require(headers.get('Host')==authority)
    require(headers.get('Connection')=='close' and headers.get('Accept-Encoding')=='identity')
    if not readiness:
        require('Cookie' not in headers and 'Origin' not in headers and 'Referer' not in headers and headers.get('Accept')=='application/json')
        if 'Authorization' in headers:
            h=headers['Authorization'];require(h.startswith('Basic '))
            auth=base64.b64decode(h[6:],validate=True).decode('ascii');user,sep,pw=auth.partition(':')
            require(sep==':' and user in [marker+'-writer',marker+'-viewer',marker+'-absent'] and 0<len(pw)<=200)
        else:require(method=='GET' and re.fullmatch(r'/issues/'+ident+r'\.json',path) is not None)
    else:require('Authorization' not in headers)
    body64=request['body_b64'];body=None
    if method in ('POST','PUT'):
        require(isinstance(body64,str) and 'Authorization' in headers)
        body=base64.b64decode(body64,validate=True)
        require(0<len(body)<=1048576 and headers.get('Content-Length')==str(len(body)))
        if path=='/uploads.json':require(len(body)==32768 and headers.get('Content-Type') in ('application/octet-stream','text/plain'))
        else:
            require(headers.get('Content-Type')=='application/json')
            obj=json.loads(body);require(type(obj) is dict and set(obj)=={'issue'} and type(obj['issue']) is dict)
    else:require(body64 is None and 'Content-Length' not in headers and 'Content-Type' not in headers)
    timeout=request['timeout_s'];require(type(timeout) in (int,float) and 0<timeout<=15 and type(request['not_after_unix_ns']) is int and request['not_after_unix_ns']>0)
    return endpoints[mode],method,target,headers,body,timeout
'''
STRICT_RESPONSE=r'''class StrictResponse(http.client.HTTPResponse):
    # http.client tolerates EOF/LF in terminal trailers and does not check the
    # consumed inter-chunk CRLF bytes. The locked A32 path must not silently
    # accept truncated or malformed terminal framing.
    def _read_next_chunk_size(self):
        line=self.fp.readline(8193)
        if len(line)>8192 or not re.fullmatch(rb'[0-9A-Fa-f]+\r\n',line):
            raise http.client.IncompleteRead(b'')
        return int(line[:-2],16)

    def _read_and_discard_trailer(self):
        count=0
        while True:
            line=self.fp.readline(8193)
            if line==b'\r\n':return
            if len(line)>8192 or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+:[\x09\x20-\x7e\x80-\xff]*\r\n",line):
                raise http.client.IncompleteRead(b'')
            if line.split(b':',1)[0].lower() in (b'content-length',b'transfer-encoding',b'trailer'):
                raise http.client.IncompleteRead(b'')
            count+=1
            if count>64:raise http.client.HTTPException('trailer bound')

    def _get_chunk_left(self):
        left=self.chunk_left
        if not left:
            if left is not None and self._safe_read(2)!=b'\r\n':
                raise http.client.IncompleteRead(b'')
            left=self._read_next_chunk_size()
            if left==0:
                self._read_and_discard_trailer()
                self._close_conn()
                left=None
            self.chunk_left=left
        return left

'''

def generate(ref):
    raw=Path(ref).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=REFERENCE:raise ValueError('transport reference hash')
    s=raw.decode()
    old="AUTHORITY = re.compile(r'a31-[a-f0-9]{16}\\.test:3000\\Z')"
    assert s.count(old)==1
    s=s.replace(old,old.replace('a31-','a32-'),1)
    lo=s.index('def connections(request):');hi=s.index('def routes_ok(subnet):')
    s=s[:lo]+CONNECTIONS+'\n\n'+s[hi:]
    marker='def exchange(request, check_routes=routes_ok):'
    assert s.count(marker)==1
    s=s.replace(marker,STRICT_RESPONSE+marker,1)
    line="    conn=http.client.HTTPConnection(endpoint['ip'],endpoint['port'],timeout=timeout)\n"
    assert s.count(line)==1
    s=s.replace(line,line+'    conn.response_class=StrictResponse\n',1)
    s=s.replace('import base64\n','import base64\nimport hashlib\n',1)
    old="""            return {'kind':'ok','version':response.version,'status':response.status,'headers':ordered,'body_b64':base64.b64encode(raw).decode('ascii'),'peer':[peer[0],peer[1]],'no_default_routes':True,'isolated_routes_verified':True}"""
    assert s.count(old)==1
    new="""            reply={'kind':'ok','version':response.version,'status':response.status,'headers':ordered,'body_b64':base64.b64encode(raw).decode('ascii'),'peer':[peer[0],peer[1]],'no_default_routes':True,'isolated_routes_verified':True}
            if urllib.parse.urlsplit(target).path not in ('/healthz','/up','/login'):
                cl=response.headers.get_all('Content-Length',[]);te=response.headers.get_all('Transfer-Encoding',[])
                require(not(cl and te) and (not te or (len(te)==1 and te[0].lower().strip()=='chunked')))
                require(not cl or (len(cl)==1 and cl[0].isdigit() and int(cl[0])==len(raw)))
                if response.status==204:require(not raw)
                # Read completes CL/chunked framing or clean close-delimited EOF.
                reply.update(request_body_sha256=hashlib.sha256(body).hexdigest() if body is not None else None,request_content_type=headers.get('Content-Type'),framing_complete=True)
            return reply"""
    return s.replace(old,new,1).encode()
