"""Bounded public URL fetcher; no credentials, proxies or JS execution."""
import ssl,socket,http.client,ipaddress,re,hashlib,datetime,io
from urllib.parse import urlsplit,urlunsplit,urljoin
from html.parser import HTMLParser
def canon(url):
 p=urlsplit(url.strip())
 if p.scheme not in ('http','https') or not p.hostname or p.username or p.password or p.port not in (None,80,443) or '\\' in url or any(ord(c)<33 for c in url.strip()): raise ValueError('Invalid public HTTP(S) URL')
 host=p.hostname.encode('idna').decode().lower()
 if ':' in host: host='['+host+']'
 return urlunsplit((p.scheme,host+(':'+str(p.port) if p.port and p.port!=(443 if p.scheme=='https' else 80) else ''),p.path or '/',p.query,''))
def parse_batch(urls):
 if not isinstance(urls,list) or not 2<=len(urls)<=30: raise ValueError('Provide 2–30 URLs')
 vals=list(dict.fromkeys(canon(x) for x in urls))
 if not 2<=len(vals)<=30 or len(vals)!=len(urls): raise ValueError('URLs must be distinct')
 return vals
def public_ips(host,port):
 ips={x[4][0] for x in socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)}
 if not ips or any(not ipaddress.ip_address(i).is_global for i in ips): raise ValueError('Blocked private/nonpublic address')
 return sorted(ips)
class Extract(HTMLParser):
 def __init__(self):super().__init__();self.parts=[];self.skip=0;self.links=[]
 def handle_starttag(self,t,attrs):
  if t in ('script','style','noscript'):self.skip+=1
  if t=='a':
   a=dict(attrs).get('href')
   if a:self.links.append(a)
 def handle_endtag(self,t):
  if t in ('script','style','noscript') and self.skip:self.skip-=1
 def handle_data(self,x):
  if not self.skip:self.parts.append(x)
def fetch(url):
 original=canon(url); u=original; visited=set()
 for i in range(8):
  if u in visited:raise ValueError("Redirect loop at "+urlsplit(u).hostname)
  visited.add(u)
  p=urlsplit(u); port=p.port or (443 if p.scheme=='https' else 80); ip=public_ips(p.hostname,port)[0]
  c=http.client.HTTPConnection(p.hostname,port,timeout=18)
  raw=socket.create_connection((ip,port),timeout=18)
  try:
   if p.scheme=='https':raw=ssl.create_default_context().wrap_socket(raw,server_hostname=p.hostname)
   c.sock=raw
   # Explicit authority prevents HTTPConnection from adding :443 to HTTPS Host.
   authority=('['+p.hostname+']') if ':' in p.hostname else p.hostname
   if p.port and p.port!=(443 if p.scheme=='https' else 80):authority+=':'+str(p.port)
   c.request('GET',p.path+('?' +p.query if p.query else ''),headers={'Host':authority,'User-Agent':'GrantMasterPrivate/2.0','Accept':'text/html,application/pdf,text/plain','Accept-Encoding':'identity','Connection':'close'})
   r=c.getresponse()
   if r.status in (301,302,303,307,308):
    dest=r.getheader('Location')
    if not dest:raise ValueError('Redirect missing Location')
    u=canon(urljoin(u,dest));continue
   if r.status!=200:raise ValueError('HTTP '+str(r.status))
   content=r.read(5_000_001);typ=r.getheader('Content-Type','')
   if len(content)>5_000_000:raise ValueError('Source too large')
   if 'pdf' in typ or content[:4]==b'%PDF':
    from pypdf import PdfReader
    pdf=PdfReader(io.BytesIO(content));txt=' '.join((p.extract_text() or '') for p in pdf.pages[:50]);links=[]
   elif 'html' in typ:
    h=Extract();h.feed(content.decode('utf-8','replace'));txt=' '.join(h.parts);links=[]
    for x in h.links:
     try:links.append(canon(urljoin(u,x)))
     except Exception:pass
   elif 'text/plain' in typ:txt=content.decode('utf-8','replace');links=[]
   else:raise ValueError('Unsupported source type')
   txt=re.sub(r'\s+',' ',txt).strip()[:60000]
   if not txt:raise ValueError('No readable text')
   return {'url':u,'original_url':original,'text':txt,'hash':hashlib.sha256(content).hexdigest(),'accessed':datetime.datetime.now(datetime.timezone.utc).isoformat(),'links':list(dict.fromkeys(links))[:150]}
  finally:c.close()
 raise ValueError('Too many redirects')
