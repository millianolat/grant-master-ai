"""Run locally, never paste tokens in chat. Register http://localhost:8765/callback with OAuth app."""
import argparse,base64,hashlib,secrets,urllib.parse,urllib.request,json,webbrowser,os,http.server,getpass
def main():
 p=argparse.ArgumentParser();p.add_argument('provider',choices=['gmail','outlook']);p.add_argument('--monitor',action='store_true');a=p.parse_args()
 cid=input('OAuth client ID: ').strip();secret=getpass.getpass('Client secret (blank for public client): ')
 state=secrets.token_urlsafe(24);verifier=secrets.token_urlsafe(48);challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
 redirect='http://localhost:8765/callback'
 if a.provider=='gmail':
  auth='https://accounts.google.com/o/oauth2/v2/auth';token='https://oauth2.googleapis.com/token'
  scope='https://www.googleapis.com/auth/gmail.send'+(' https://www.googleapis.com/auth/gmail.readonly' if a.monitor else '')
  extra={'access_type':'offline','prompt':'consent'}
 else:
  tenant=input('Microsoft tenant [common]: ').strip() or 'common'
  if not tenant.replace('-','').isalnum():raise ValueError('Invalid tenant')
  base='https://login.microsoftonline.com/'+tenant+'/oauth2/v2.0';auth=base+'/authorize';token=base+'/token'
  scope='offline_access https://graph.microsoft.com/Mail.Send'+(' https://graph.microsoft.com/Mail.Read' if a.monitor else '');extra={}
 params={'client_id':cid,'redirect_uri':redirect,'response_type':'code','scope':scope,'state':state,'code_challenge':challenge,'code_challenge_method':'S256',**extra}
 result={}
 class Handler(http.server.BaseHTTPRequestHandler):
  def log_message(self,*args):pass
  def do_GET(self):
   q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
   if urllib.parse.urlsplit(self.path).path!='/callback' or q.get('state',[''])[0]!=state:
    self.send_error(400);return
   result.update(q);self.send_response(200);self.end_headers();self.wfile.write(b'Authorization response received. Return to terminal.')
 server=http.server.HTTPServer(('127.0.0.1',8765),Handler);server.timeout=300
 url=auth+'?'+urllib.parse.urlencode(params);print('Open this URL in your own browser if it does not open automatically:\n'+url);webbrowser.open(url)
 while not result:
  server.handle_request()
  if not result:raise RuntimeError('No callback; try again')
 server.server_close()
 if 'code' not in result:raise RuntimeError('Authorization declined')
 fields={'client_id':cid,'grant_type':'authorization_code','code':result['code'][0],'redirect_uri':redirect,'code_verifier':verifier}
 if secret:fields['client_secret']=secret
 req=urllib.request.Request(token,data=urllib.parse.urlencode(fields).encode(),headers={'Content-Type':'application/x-www-form-urlencoded'})
 with urllib.request.urlopen(req,timeout=60) as r:res=json.load(r)
 if not res.get('refresh_token'):raise RuntimeError('No refresh token returned; check offline consent')
 out='.oauth-'+a.provider+'.json'
 with os.fdopen(os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as f:json.dump({'client_id':cid,'client_secret':secret,'refresh_token':res['refresh_token']},f,indent=2)
 print('Private credential file created:',out,'Copy fields into .env on your own machine, then securely remove the credential file. Never share it.')
if __name__=='__main__':main()
