"""Optional authenticated management HTTP, not a Telegram update listener."""
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
from concurrent.futures import TimeoutError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

READS={'status','usage','cases','lists','memory','analyze'}
WRITES={'configure','list','feedback','unmute','memory_remove'}


def safe_error(exc):
    value=str(exc)
    return value if isinstance(exc,ValueError) and re.fullmatch(r'[a-z_]{2,64}',value) else 'operation_failed'


class ManagementServer(ThreadingHTTPServer):
    daemon_threads=True
    block_on_close=False
    request_queue_size=16

    def __init__(self,controller,config):
        self.controller=controller; self.principals=[]
        self.slots=threading.BoundedSemaphore(16)
        bind=config.get('bind','127.0.0.1'); port=config.get('port',8766)
        if not ipaddress.ip_address(bind).is_loopback and config.get('allow_non_loopback') is not True:
            raise ValueError('management_bind_blocked')
        if type(port) is not int or not 0<=port<=65535: raise ValueError('invalid_management_port')
        self.allowed_hosts=set(config.get('allowed_hosts',[]))|{'127.0.0.1','localhost','::1',bind}
        for principal in config.get('principals',[])[:20]:
            env=principal.get('token_env','')
            if not re.fullmatch(r'GROUPGUARD_AI_MANAGEMENT_[A-Z0-9_]+',env): raise ValueError('invalid_token_environment')
            token=os.getenv(env,'')
            if len(token)<32: raise ValueError('management_token_unconfigured')
            actor=principal.get('actor_id'); chats=principal.get('chats'); scopes=principal.get('scopes',['read'])
            if (type(actor) is not int or actor<=0 or not isinstance(chats,list) or not 1<=len(chats)<=100
                    or any(type(c) is not int or c>=0 for c in chats) or not isinstance(scopes,list)
                    or set(scopes)-{'read','write'}): raise ValueError('invalid_principal')
            self.principals.append({'digest':hashlib.sha256(token.encode()).digest(),'actor':actor,'chats':frozenset(chats),'scopes':frozenset(scopes)})
        if not self.principals: raise ValueError('management_principals_missing')
        super().__init__((bind,port),Handler)

    def get_request(self):
        sock,address=super().get_request(); sock.settimeout(6); return sock,address

    def process_request(self,request,address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request); return
        try: super().process_request(request,address)
        except BaseException:
            self.slots.release(); raise

    def process_request_thread(self,request,address):
        try: super().process_request_thread(request,address)
        finally: self.slots.release()

    def handle_error(self,request,client_address):
        pass  # No tracebacks containing request payloads or headers.


class Handler(BaseHTTPRequestHandler):
    server_version='GroupGuard-AI/1'
    sys_version=''

    def log_message(self,*args): pass

    def respond(self,status,value):
        payload=json.dumps(value,ensure_ascii=False).encode()
        self.send_response(status)
        for name,val in (('Content-Type','application/json; charset=utf-8'),('Content-Length',str(len(payload))),
                         ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),('Connection','close')):
            self.send_header(name,val)
        self.end_headers()
        try: self.wfile.write(payload)
        except OSError: pass

    def authenticate(self):
        try: host=urlsplit('//'+self.headers.get('Host','')).hostname
        except ValueError: return None
        if host not in self.server.allowed_hosts or self.headers.get('Origin'):
            return None
        header=self.headers.get('Authorization','')
        if not header.startswith('Bearer ') or len(header)>1024: return None
        digest=hashlib.sha256(header[7:].encode()).digest()
        return next((p for p in self.server.principals if secrets.compare_digest(digest,p['digest'])),None)

    def route(self,write=False):
        principal=self.authenticate()
        if not principal: return self.respond(401,{'ok':False,'error':'unauthorized'})
        path=urlsplit(self.path)
        if path.query or path.fragment: return self.respond(400,{'ok':False,'error':'invalid_path'})
        if path.path=='/v1/groups' and not write:
            if 'read' not in principal['scopes']: return self.respond(403,{'ok':False,'error':'scope_denied'})
            return self.respond(200,{'ok':True,'data':{'chat_ids':sorted(principal['chats'])}})
        match=re.fullmatch(r'/v1/groups/(-\d{1,20})/([a-z_]{1,24})',path.path)
        if not match: return self.respond(404,{'ok':False,'error':'not_found'})
        cid,op=int(match[1]),match[2]
        if cid not in principal['chats']: return self.respond(403,{'ok':False,'error':'chat_scope_denied'})
        if op not in (READS|WRITES) or not write and op not in READS or write and op in READS-{'analyze'}:
            return self.respond(405,{'ok':False,'error':'method_not_allowed'})
        scope='write' if op in WRITES else 'read'
        if scope not in principal['scopes']: return self.respond(403,{'ok':False,'error':'scope_denied'})
        data={}; request_id=None
        if write:
            if self.headers.get('Content-Type','').split(';')[0]!='application/json':
                return self.respond(415,{'ok':False,'error':'json_required'})
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 2<=size<=8192: raise ValueError()
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict): raise ValueError()
            except (ValueError,OSError,RecursionError):
                return self.respond(400,{'ok':False,'error':'invalid_body'})
            request_id=self.headers.get('Idempotency-Key','')
            if op in WRITES and not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',request_id):
                return self.respond(400,{'ok':False,'error':'idempotency_key_required'})
        try:
            future=self.server.controller.submit_control(principal['actor'],cid,op,data,request_id or None)
            result=future.result(timeout=4)
            return self.respond(200 if result.get('ok') else 409,result)
        except TimeoutError:
            # Caller can retry the same write ID; main-thread ledger deduplicates.
            return self.respond(503,{'ok':False,'error':'main_loop_busy','retryable':True})
        except Exception as exc:
            return self.respond(400,{'ok':False,'error':safe_error(exc)})

    def do_GET(self): self.route()
    def do_POST(self): self.route(write=True)


def start(controller):
    config=controller.config.management
    if not isinstance(config,dict) or config.get('enabled') is not True: return None
    try:
        server=ManagementServer(controller,config)
    except (ValueError,OSError,TypeError,KeyError):
        logging.getLogger('groupguard.ai').warning('AI管理API未启动：请检查绑定地址、凭据和群范围配置')
        return None
    threading.Thread(target=server.serve_forever,daemon=True,name='groupguard-ai-management').start()
    return server
