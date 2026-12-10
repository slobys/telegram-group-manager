#!/usr/bin/env python3
"""Authenticated management client. No Telegram Token or AI inference here."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid


class Client:
    def __init__(self,path=None):
        path=Path(path or os.getenv('GROUPGUARD_MANAGER_CONFIG') or Path(__file__).resolve().parents[1]/'config.json')
        if os.name!='nt' and path.stat().st_mode & 0o077: raise ValueError('config_permissions_600_required')
        config=json.loads(path.read_text(encoding='utf-8'))
        self.url=config['api_url'].rstrip('/'); parsed=urlsplit(self.url)
        loopback=parsed.hostname=='localhost'
        try: loopback=loopback or ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError: pass
        if (parsed.scheme not in ('https','http') or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ('','/') or parsed.scheme=='http' and not loopback):
            raise ValueError('https_or_loopback_url_required')
        self.token=os.getenv(config.get('token_env','GROUPGUARD_AI_MANAGEMENT_TOKEN'),'')
        if config.get('token_file'):
            token_file=Path(config['token_file']).expanduser()
            if os.name!='nt' and token_file.stat().st_mode & 0o077: raise ValueError('token_permissions_600_required')
            self.token=token_file.read_text(encoding='utf-8').strip()
        if len(self.token)<32: raise ValueError('management_token_missing')
        self.timeout=int(config.get('timeout',10))
        if not 5<=self.timeout<=60: raise ValueError('invalid_timeout')

    def request(self,path,data=None):
        headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'}
        payload=None
        if data is not None:
            headers.update({'Content-Type':'application/json','Idempotency-Key':uuid.uuid4().hex})
            payload=json.dumps(data,ensure_ascii=False).encode()
        request=urllib.request.Request(self.url+path,data=payload,headers=headers,method='POST' if data is not None else 'GET')
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args): return None
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        for attempt in range(3):
            try:
                with opener.open(request,timeout=self.timeout) as response:
                    raw=response.read(1_048_577)
                    if len(raw)>1_048_576: raise ValueError('response_too_large')
                    return json.loads(raw)
            except urllib.error.HTTPError as exc:
                if exc.code in (429,503) and attempt<2:
                    time.sleep(attempt+1); continue
                try: error=json.loads(exc.read(8192)).get('error','api_error')
                except (ValueError,OSError): error='api_error'
                raise ValueError('api_'+str(exc.code)+': '+str(error)[:80]) from None
            except (urllib.error.URLError,TimeoutError,OSError):
                if attempt<2:
                    time.sleep(attempt+1); continue
                raise ValueError('management_connection_failed') from None

    def operation(self,args):
        if args.command=='groups': return self.request('/v1/groups')
        cid=args.chat_id
        if cid>=0: raise ValueError('negative_chat_id_required')
        root=f'/v1/groups/{cid}/'; command=args.command
        if command in ('status','usage','cases','lists','memory'):
            return self.request(root+command)
        if command in ('enable','disable','mode','policy','configure'):
            current=self.request(root+'status')
            if not current.get('ok'): return current
            revision=current['data']['config']['revision']
            if command=='enable': changes={'enabled':True,'observe_only':True}
            elif command=='disable': changes={'enabled':False}
            elif command=='mode': changes={'observe_only':args.mode=='observe'}
            elif command=='policy': changes={'mute_minutes':[int(v.strip()) for v in args.minutes.split(',')]}
            else: changes=json.loads(args.json)
            return self.request(root+'configure',{'changes':changes,'revision':revision})
        if command in ('list-add','list-remove'):
            return self.request(root+'list',{'kind':args.kind,'value':args.value,'remove':command=='list-remove'})
        if command=='unmute': return self.request(root+'unmute',{'user_id':args.user_id})
        if command=='feedback': return self.request(root+'feedback',{'case_id':args.case_id,'label':args.label})
        if command=='memory-remove': return self.request(root+'memory_remove',{'id':args.id})
        if command=='analyze': return self.request(root+'analyze',{'text':args.text})
        raise ValueError('unknown_command')


def parser():
    result=argparse.ArgumentParser(description='GroupGuard authenticated administration')
    result.add_argument('--config',help='Private config path; no token arguments')
    commands=result.add_subparsers(dest='command',required=True)
    for name in ('groups','status','usage','cases','lists','memory','enable','disable','mode','policy','configure','list-add','list-remove','unmute','feedback','memory-remove','analyze'):
        p=commands.add_parser(name)
        if name!='groups': p.add_argument('--chat-id',type=int,required=True)
        if name=='mode': p.add_argument('--mode',choices=['observe','enforce'],required=True)
        if name=='policy': p.add_argument('--minutes',required=True)
        if name=='configure': p.add_argument('--json',required=True)
        if name in ('list-add','list-remove'):
            p.add_argument('--kind',choices=['user_white','domain_white','domain_black'],required=True); p.add_argument('--value',required=True)
        if name=='unmute': p.add_argument('--user-id',type=int,required=True)
        if name=='feedback':
            p.add_argument('--case-id',type=int,required=True); p.add_argument('--label',choices=['ad','normal'],required=True)
        if name=='memory-remove': p.add_argument('--id',type=int,required=True)
        if name=='analyze': p.add_argument('--text',required=True)
    return result


def main():
    args=parser().parse_args()
    try:
        value=Client(args.config).operation(args)
        print(json.dumps(value,ensure_ascii=False,indent=2))
        return 0 if value.get('ok') else 1
    except (ValueError,OSError,KeyError,TypeError):
        # Do not echo exceptions that may contain private URLs or file paths.
        print(json.dumps({'ok':False,'error':'Check private config, authentication, permissions and API availability.'}))
        return 1


if __name__=='__main__': sys.exit(main())
