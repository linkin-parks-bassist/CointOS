"""Short-lived local dashboard login without placing controller credentials in URLs."""
import argparse
from pathlib import Path
import secrets
import time
import webbrowser
from urllib.parse import urlsplit
from aiohttp import web
from agent_runtime.client import call

COOKIE='agent_dashboard'


def issue(service):
    tickets=service.setdefault('dashboard_tickets',{})
    now=time.time()
    for code,expiry in list(tickets.items()):
        if expiry<now:tickets.pop(code,None)
    code=secrets.token_urlsafe(32);tickets[code]=now+60
    return {'url':service['url']+'/dashboard/login?code='+code}


def login(service,request):
    expiry=service.setdefault('dashboard_tickets',{}).pop(request.query.get('code',''),0)
    if expiry<time.time():raise web.HTTPUnauthorized(text='Login expired; open the dashboard launcher again.')
    session=secrets.token_urlsafe(32)
    service.setdefault('dashboard_sessions',{})[session]=time.time()+3600
    response=web.HTTPSeeOther('/dashboard')
    response.set_cookie(COOKIE,session,httponly=True,samesite='Strict',path='/dashboard',max_age=3600)
    response.headers['Cache-Control']='no-store';response.headers['Referrer-Policy']='no-referrer'
    return response


def authorized(service,request):
    if service.get('config',{}).get('dashboard_local_controls') is True:
        if request.remote not in ('127.0.0.1','::1') or not request.path.startswith('/dashboard/'):
            return False
        try:
            url=urlsplit(service['url'])
            port=url.port or (443 if url.scheme=='https' else 80)
        except (KeyError,ValueError):
            return False
        hosts={host+':'+str(port) for host in ('127.0.0.1','localhost','[::1]')}
        if port==(443 if url.scheme=='https' else 80):hosts.update(('127.0.0.1','localhost','[::1]'))
        return request.scheme==url.scheme and request.host in hosts
    sessions=service.setdefault('dashboard_sessions',{});now=time.time()
    for session,expiry in list(sessions.items()):
        if expiry<now:sessions.pop(session,None)
    return sessions.get(request.cookies.get(COOKIE,''),0)>now


def main():
    parser=argparse.ArgumentParser(description='Open the local agent dashboard securely.')
    parser.add_argument('--profile',default='main');args=parser.parse_args();home=Path.home()
    env=home/'.config/agent-events'/(args.profile+'.env')
    values=dict(line.split('=',1) for line in env.read_text().splitlines() if '=' in line and not line.startswith('#'))
    url='http://127.0.0.1:'+values['AGENT_EVENTS_PORT'].strip()
    token=(home/'.local/state/agent-events'/args.profile/'token').read_text().strip()
    ticket=call(url,token,'dashboard/tickets',{})
    webbrowser.open(ticket['url']);print('Opened '+url+'/dashboard')


if __name__=='__main__':main()
