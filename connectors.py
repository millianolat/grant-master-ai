import os,json,urllib.request,urllib.parse,base64,email.message,uuid
def request(url,body=None,token=None,form=False):
 h={}
 if token:h['Authorization']='Bearer '+token
 if body is not None:
  h['Content-Type']='application/x-www-form-urlencoded' if form else 'application/json'
  body=(urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
 req=urllib.request.Request(url,data=body,headers=h)
 with urllib.request.urlopen(req,timeout=60) as r:
  b=r.read();return r.status,json.loads(b) if b else {}
def access(provider):
 if provider=='gmail':
  prefix='GM_GMAIL_';url='https://oauth2.googleapis.com/token'
 else:
  prefix='GM_MS_';tenant=os.getenv('GM_MS_TENANT','common')
  if not tenant.replace('-','').isalnum():raise ValueError('Invalid tenant')
  url=f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
 fields={x.lower():os.getenv(prefix+x,'') for x in ['CLIENT_ID','CLIENT_SECRET','REFRESH_TOKEN']}
 if not fields['client_id'] or not fields['refresh_token']:raise RuntimeError('Provider not connected')
 fields['grant_type']='refresh_token'
 return request(url,fields,form=True)[1]['access_token']
def sender(channel):
 return os.getenv('GM_GMAIL_FROM' if channel=='gmail' else 'GM_MS_FROM','')
def send(manifest,files):
 ch=manifest['channel']
 if os.getenv('GM_LIVE_SEND','false').lower()!='true':return {'status':'manual_required','reason':'Live sending disabled'}
 if ch not in ('gmail','outlook'):return {'status':'manual_required','reason':'Portal and LinkedIn are manual in this release'}
 if not sender(ch) or sender(ch)!=manifest['sender']:raise ValueError('Sender changed or missing')
 token=access(ch)
 if sum(len(b) for _,b in files)>2_500_000:raise ValueError('Manual handoff: attachment package exceeds 2.5 MB')
 if ch=='gmail':
  m=email.message.EmailMessage();m['To']=manifest['recipient'];m['From']=manifest['sender'];m['Subject']=manifest['subject'];m.set_content(manifest['body'])
  for name,b in files:m.add_attachment(b,maintype='application',subtype='octet-stream',filename=name)
  status,r=request('https://gmail.googleapis.com/gmail/v1/users/me/messages/send',{'raw':base64.urlsafe_b64encode(m.as_bytes()).decode()},token)
  return {'status':'accepted_by_provider','message_id':r.get('id'),'thread_id':r.get('threadId')}
 payload={'message':{'subject':manifest['subject'],'body':{'contentType':'Text','content':manifest['body']},'toRecipients':[{'emailAddress':{'address':manifest['recipient']}}],'attachments':[{'@odata.type':'#microsoft.graph.fileAttachment','name':n,'contentBytes':base64.b64encode(b).decode()} for n,b in files]},'saveToSentItems':True}
 status,r=request('https://graph.microsoft.com/v1.0/me/sendMail',payload,token)
 return {'status':'accepted_by_provider','http_status':status}
def monitor(manifest,receipt):
 ch=manifest['channel']
 if ch=='gmail' and os.getenv('GM_GMAIL_MONITOR')=='true' and receipt.get('thread_id'):
  t=access(ch);id=urllib.parse.quote(receipt['thread_id'],safe='')
  _,r=request('https://gmail.googleapis.com/gmail/v1/users/me/threads/'+id+'?format=full',token=t)
  return [{'id':m['id'],'snippet':m.get('snippet',''),'headers':{h['name'].lower():h['value'] for h in m.get('payload',{}).get('headers',[]) if h['name'].lower() in ('from','subject')}} for m in r.get('messages',[]) if m['id']!=receipt.get('message_id') and 'SENT' not in m.get('labelIds',[])]
 if ch=='outlook' and os.getenv('GM_OUTLOOK_MONITOR')=='true':
  t=access(ch);subject=manifest['subject'].replace("'","''")
  q=urllib.parse.urlencode({'$filter':f"subject eq '{subject}' or subject eq 'RE: {subject}'",'$select':'id,subject,from,bodyPreview,receivedDateTime','$top':25})
  _,r=request('https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages?'+q,token=t)
  return [{'id':m['id'],'snippet':m.get('bodyPreview',''),'headers':{'from':m.get('from',{}).get('emailAddress',{}).get('address',''),'subject':m.get('subject','')}} for m in r.get('value',[])]
 return []
