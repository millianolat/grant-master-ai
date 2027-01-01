import os,json,uuid,secrets,threading,concurrent.futures,traceback,zipfile,io
from pathlib import Path
from fastapi import FastAPI,Request,HTTPException,Depends
from fastapi.responses import HTMLResponse,StreamingResponse
import engine as e
app=FastAPI(title='Grant Master AI private MVP',docs_url=None,redoc_url=None,openapi_url=None)
pool=concurrent.futures.ThreadPoolExecutor(max_workers=1)
job_lock=threading.Lock()
def auth(r:Request):
 token=os.getenv('GM_TOKEN','')
 if len(token)<24 or token.startswith('CHANGE_ME'):raise HTTPException(503,'Set a strong GM_TOKEN first')
 if not secrets.compare_digest(r.headers.get('authorization',''),'Bearer '+token):raise HTTPException(401,'Authentication required')
@app.get('/',response_class=HTMLResponse)
def home():return HTMLResponse(Path(__file__).with_name('dashboard.html').read_text(),headers={'Cache-Control':'no-store','Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"})
@app.get('/api/status',dependencies=[Depends(auth)])
def status():
 return {'profiles':e.rows('SELECT * FROM profiles ORDER BY rowid DESC'),'applications':e.rows('SELECT id,profile,state,data,created FROM applications ORDER BY created DESC'),'jobs':e.rows('SELECT * FROM jobs ORDER BY created DESC LIMIT 25'),'correspondence':e.rows('SELECT * FROM correspondence ORDER BY created DESC LIMIT 50'),'live_send':os.getenv('GM_LIVE_SEND')=='true','model_configured':bool(os.getenv('OPENAI_API_KEY'))}
@app.post('/api/profiles',dependencies=[Depends(auth)])
def profile(p:dict):
 try:return {'id':e.put_profile(p)}
 except (ValueError,TypeError) as x:raise HTTPException(422,str(x))
def work(job,kind):
 out=[]
 try:
  if kind=='scan':
   for p in e.rows('SELECT * FROM profiles WHERE active=1'):
    try:out.append({'profile':p['id'],'result':e.scan_profile(p['id'],json.loads(p['data']))})
    except Exception as x:out.append({'profile':p['id'],'error':type(x).__name__+': '+str(x)[:120]})
  elif kind=='dispatch':
   for a in e.rows("SELECT id FROM applications WHERE state='approved'"):
    try:e.dispatch_one(a['id']);out.append({'application':a['id'],'state':e.load_app(a['id'])['state']})
    except Exception as x:out.append({'application':a['id'],'error':type(x).__name__})
  elif kind=='monitor':out=e.monitor_all()
  e.write('UPDATE jobs SET state=?,detail=? WHERE id=?',('completed_with_errors' if any(isinstance(x,dict) and 'error' in x for x in out) else 'completed',e.j(out),job))
 except Exception as x:e.write('UPDATE jobs SET state=?,detail=? WHERE id=?',('failed',e.j({'error':type(x).__name__}),job))
@app.post('/api/jobs/{kind}',dependencies=[Depends(auth)])
def queue(kind:str):
 if kind not in ('scan','dispatch','monitor'):raise HTTPException(404)
 with job_lock:
  if e.one("SELECT id FROM jobs WHERE kind=? AND state='running'",(kind,)):return {'status':'already_queued'}
  id=str(uuid.uuid4());e.write('INSERT INTO jobs VALUES (?,?,?,?,?)',(id,kind,'running','{}',e.now()));pool.submit(work,id,kind);return {'status':'queued','id':id}
@app.get('/api/applications/{aid}',dependencies=[Depends(auth)])
def get_app(aid:str):
 try:
  a=e.load_app(aid);a['files']=e.files_for(aid);return a
 except ValueError as x:raise HTTPException(404,str(x))
@app.get('/api/applications/{aid}/download',dependencies=[Depends(auth)])
def download(aid:str):
 try:a=e.load_app(aid)
 except ValueError:raise HTTPException(404)
 buf=io.BytesIO()
 with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
  for f in e.files_for(aid):z.write(e.ROOT/'artifacts'/aid/f,f)
  z.writestr('review.json',e.j(a['data']))
 buf.seek(0);return StreamingResponse(buf,media_type='application/zip',headers={'Content-Disposition':'attachment; filename=grant-package.zip','Cache-Control':'no-store'})
@app.post('/api/applications/{aid}/approve',dependencies=[Depends(auth)])
def approve(aid:str,review:dict):
 try:return {'manifest_hash':e.approve(aid,review)}
 except (ValueError,KeyError,TypeError) as x:raise HTTPException(422,str(x))
@app.post('/api/applications/{aid}/revoke',dependencies=[Depends(auth)])
def revoke(aid:str):
 try:e.revoke(aid);return {'status':'revoked'}
 except ValueError as x:raise HTTPException(409,str(x))
