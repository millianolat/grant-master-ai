import os,json,sqlite3,datetime,uuid,hashlib,re,concurrent.futures,io,zipfile
from pathlib import Path
from decimal import Decimal,InvalidOperation
from urllib.parse import urlsplit
from research import fetch,parse_batch
from model import call,discover_public
import connectors
ROOT=Path(os.getenv('GM_DATA','./data'));ROOT.mkdir(parents=True,exist_ok=True)
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def j(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def sha(x):return hashlib.sha256(x if isinstance(x,bytes) else j(x).encode()).hexdigest()
def db():
 c=sqlite3.connect(ROOT/'gm.sqlite',timeout=30);c.row_factory=sqlite3.Row;return c
def init():
 with db() as c:c.executescript('''
 PRAGMA journal_mode=WAL;
 CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY, data TEXT NOT NULL, active INTEGER DEFAULT 1, version INTEGER DEFAULT 1);
 CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT, state TEXT, detail TEXT, created TEXT);
 CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, profile TEXT, data TEXT, created TEXT);
 CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, profile TEXT, candidate TEXT, agent TEXT, input_hash TEXT, output TEXT, created TEXT);
 CREATE TABLE IF NOT EXISTS applications(id TEXT PRIMARY KEY, profile TEXT, candidate TEXT, state TEXT, data TEXT, created TEXT, UNIQUE(profile,candidate));
 CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, application TEXT, manifest_hash TEXT, created TEXT, expires TEXT, revoked INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS dispatch(application TEXT PRIMARY KEY, status TEXT, receipt TEXT, created TEXT);
 CREATE TABLE IF NOT EXISTS correspondence(id TEXT PRIMARY KEY, application TEXT, data TEXT, created TEXT);
 ''')
 # A crashed process may have sent; never replay an uncertain request.
 with db() as c:
  c.execute("UPDATE jobs SET state='interrupted' WHERE state='running'")
  c.execute("UPDATE dispatch SET status='delivery_unknown' WHERE status='dispatching'")
  c.execute("UPDATE applications SET state='delivery_unknown' WHERE state='dispatching'")
init()
def rows(sql,params=()):
 with db() as c:return [dict(r) for r in c.execute(sql,params)]
def one(sql,params=()):
 r=rows(sql,params);return r[0] if r else None
def write(sql,params=()):
 with db() as c:c.execute(sql,params)
def put_profile(p):
 required=['name','country','entity_type','industry','stage','problem','solution','funding_need','urls','official_domains','consent']
 if not all(k in p for k in required) or p['consent'] is not True or not all(isinstance(p[k],str) and p[k].strip() for k in required[:8]):raise ValueError('Complete all profile fields and consent')
 p=dict(p);p['urls']=parse_batch(p['urls'])
 if not isinstance(p['official_domains'],list) or not p['official_domains'] or any(not re.fullmatch(r'[a-zA-Z0-9.-]+',x) for x in p['official_domains']):raise ValueError('Enter trusted official funder domains')
 p['official_domains']=[x.lower() for x in p['official_domains']];id=str(uuid.uuid4())
 write('INSERT INTO profiles(id,data) VALUES (?,?)',(id,j(p)));return id
def domain_ok(url,p):
 h=urlsplit(url).hostname or ''
 return any(h==x or h.endswith('.'+x) for x in p['official_domains'])
def exact(source,quote):
 return isinstance(quote,str) and len(quote.strip())>=12 and re.sub(r'\s+',' ',quote).strip() in re.sub(r'\s+',' ',source.get('text',''))
def deadline_ok(value):
 try:
  d=datetime.datetime.fromisoformat(value.replace('Z','+00:00'));return d.tzinfo is not None and d>datetime.datetime.now(datetime.timezone.utc)
 except Exception:return False
def evidence_index(sources):
 # Stable, overlapping, source-native passages; never ask a model to reconstruct a quote.
 index={}
 for source in sources:
  text=source.get('text','');start=0;part=0
  while start<len(text):
   end=min(start+680,len(text))
   if end<len(text):
    boundary=text.rfind(' ',start+380,end)
    if boundary>start:end=boundary
   quote=text[start:end].strip()
   if len(quote)>=12:
    key=source['id'][:12]+':'+str(part)
    index[key]={'source_id':source['id'],'quote':quote,'url':source.get('url'),'start':start}
   if end>=len(text):break
   start=max(start+1,end-180)
   while start<end and start>0 and text[start-1]!=' ':start+=1
   part+=1
 return index
def evidence_catalog(index):
 return [{'evidence_id':k,'source_id':v['source_id'],'text':v['quote']} for k,v in index.items()]
def resolve_evidence(item,index,field='quote',ref='evidence_id',source_id=None):
 # A supplied ID must be genuine; invalid IDs cannot fall back to invented text.
 if ref not in item:return item
 ev=index.get(item.get(ref)) if isinstance(item.get(ref),str) else None
 if ev and (source_id is None or ev['source_id']==source_id):
  item[field]=ev['quote']
  if field=='quote':item['source_id']=ev['source_id']
 else:item[field]=''
 return item
def deadline_evidence_matches(value,quote,cycle_quote=''):
 # A date should be explicit. A separately evidenced current-cycle heading may
 # anchor a genuinely recurring annual date, but must never override an older explicit year.
 try:d=datetime.datetime.fromisoformat(value.replace('Z','+00:00'))
 except (AttributeError,ValueError):return False
 if not isinstance(quote,str):return False
 month=d.strftime('%B');short=d.strftime('%b');day=str(d.day)
 numeric=[d.strftime('%Y-%m-%d'),d.strftime('%d/%m/%Y'),d.strftime('%d-%m-%Y')]
 if any(x in quote for x in numeric):return True
 datepat=rf'(?:\b0?{day}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{month}|{short})\.?|\b(?:{month}|{short})\.?\s+0?{day}(?:st|nd|rd|th)?)'
 if re.search(datepat+rf'\s*,?\s*{d.year}\b',quote,re.I):return True
 # Annual dates are allowed only with matching explicit cycle evidence from the same source.
 if not isinstance(cycle_quote,str) or not re.search(rf'(?i)(?:20{d.year%100:02d}\s*[-–]?\s*(?:entrepreneurship|programme|program|application|competition)|(?:programme|program|competition|apply|application|TEF)\s*(?:in\s*)?{d.year}\b)',cycle_quote):return False
 if d.year!=datetime.datetime.now(datetime.timezone.utc).year:return False
 if not re.search(r'(?i)\b(?:every year|annual(?:ly)?|each year)\b',quote):return False
 if re.search(datepat+r'\s*,?\s*20\d{2}\b',quote,re.I):return False
 return bool(re.search(datepat,quote,re.I))
def repair_candidate_deadline(cand,source,index):
 # Recover only from the candidate's own captured official page. Do not use
 # another opportunity's deadline, invent quotes, or change the model's date.
 if not source or not source.get('official_candidate') or not deadline_ok(cand.get('deadline_iso','')):return
 entries=[(k,v['quote']) for k,v in index.items() if v['source_id']==source['id']]
 date=cand['deadline_iso']
 def valid(q,c=''):
  return exact(source,q) and deadline_evidence_matches(date,q,c)
 if valid(cand.get('deadline_quote'),cand.get('cycle_quote','') if exact(source,cand.get('cycle_quote')) else ''):return
 # Prefer the explicitly dated passage. Recurring dates must contain a
 # deadline cue and be anchored by a separate current-cycle passage.
 for key,q in entries:
  if re.search(r'(?i)\b(?:deadline|closes?|closure|until|till|ends?)\b',q) and valid(q):
   cand.update(deadline_evidence_id=key,deadline_quote=q,deadline_evidence_recovered=True);return
 for key,q in entries:
  if not re.search(r'(?i)\b(?:deadline|closes?|closure|until|till|ends?)\b',q):continue
  for cycle_id,cycle in entries:
   if valid(q,cycle):
    cand.update(deadline_evidence_id=key,deadline_quote=q,cycle_evidence_id=cycle_id,cycle_quote=cycle,deadline_evidence_recovered=True);return
def validated_foundations(result,sources,index=None):
 verified=[];discarded=0
 for f in result.get('findings',[]) if isinstance(result.get('findings'),list) else []:
  if isinstance(f,dict):
   f=resolve_evidence(dict(f),index or {})
   if isinstance(f.get('source_id'),str) and f['source_id'] in sources and exact(sources[f['source_id']],f.get('quote')):
    verified.append({'source_id':f['source_id'],'quote':f['quote'],'evidence_id':f.get('evidence_id')});continue
  discarded+=1
 return {'verified_quotes':verified,'invalid_citations_removed':discarded,'missing_information':result.get('missing_information',[])}
def applicant_evidence_ok(rule,check,profile):
 evidence=check.get('applicant_evidence')
 if not isinstance(evidence,str) or not evidence.strip() or check.get('result')!='PASS':return False
 if not any(evidence in str(v) for v in profile.values() if isinstance(v,str)):return False
 # An explicitly missing/unknown fact must not be used as positive proof.
 if re.search(r'(?i)\b(?:unknown|unverified|not provided|not confirmed|not yet confirmed|no confirmed|no evidence|not available)\b',evidence):return False
 rule_text=str(rule.get('rule',''))+' '+str(rule.get('quote',''))
 if re.search(r'(?i)\b(?:age|aged|years old|adult|18 or older|18 years)\b',rule_text):
  if not re.search(r'(?i)\b(?:age(?:d)?\s*(?:is|:)?\s*\d{2}|\d{2}\s+years old|at least 18|18 or older|adult)\b',evidence):return False
 if re.search(r'(?i)\b(?:citizenship|citizen|nationality)\b',rule_text):
  if not re.search(r'(?i)\b(?:citizenship|citizen|nationality)\b',evidence):return False
 return True
def run_agent(pid,candidate,agent,data,contract):
 out=call(agent,data,contract)
 write('INSERT INTO runs VALUES (?,?,?,?,?,?,?)',(str(uuid.uuid4()),pid,candidate,agent,sha(data),j(out),now()));return out
def collect(pid,p):
 ss=[]
 for url in p['urls']:
  try:
   s=fetch(url);s['id']=sha([pid,s['url'],s['hash']]);s['official_candidate']=domain_ok(s['url'],p);s['text']=s['text'][:18000]
   write('INSERT OR IGNORE INTO sources VALUES (?,?,?,?)',(s['id'],pid,j(s),now()));ss.append(s)
  except Exception as e:ss.append({'url':url,'error':type(e).__name__+': '+str(e)[:120]})
 # Follow up to 8 specifically relevant public internal links from trusted funder domains.
 seen={s.get('url') for s in ss};extra=[]
 for s in ss:
  if s.get('official_candidate'):
   for u in s.get('links',[]):
    if u not in seen and domain_ok(u,p) and re.search(r'grant|funding|apply|call-for|application|opportunit',urlsplit(u).path,re.I) and not re.search(r'procurement|vacanc|career|tender|/jobs',urlsplit(u).path,re.I):
     seen.add(u);extra.append(u)
 try:
  discovered=discover_public(p["country"],p["industry"])
  extra.extend(u for u in discovered if u not in seen)
 except Exception as exc:ss.append({"error":"Public web discovery unavailable: "+type(exc).__name__})
 for u in list(dict.fromkeys(extra))[:8]:
  try:
   s=fetch(u);s['id']=sha([pid,s['url'],s['hash']]);s['official_candidate']=domain_ok(s['url'],p);s['text']=s['text'][:18000]
   write('INSERT OR IGNORE INTO sources VALUES (?,?,?,?)',(s['id'],pid,j(s),now()));ss.append(s)
  except Exception as exc:ss.append({'url':u,'error':type(exc).__name__+': '+str(exc)[:120]})
 return ss
def public_view(ss):return [{k:s[k] for k in ('id','url','text','official_candidate','accessed','hash') if k in s} for s in ss if 'id'in s]
def budget_check(b):
 lines=b.get('lines',[])
 if not isinstance(lines,list) or not lines:raise ValueError('No budget lines')
 total=Decimal(0);curr=b.get('currency')
 if not isinstance(curr,str) or not re.fullmatch('[A-Z]{3}',curr):raise ValueError('Invalid currency')
 for l in lines:
  q=Decimal(str(l['quantity']));u=Decimal(str(l['unit_cost']))
  if not q.is_finite() or not u.is_finite() or q<=0 or u<0:raise ValueError('Invalid cost')
  if not l.get('basis') or not l.get('activity'):raise ValueError('Missing cost basis or activity')
  l['total']=str((q*u).quantize(Decimal('.01')));total+=Decimal(l['total'])
 return {'currency':curr,'lines':lines,'total':str(total),'note':'Estimates require owner confirmation; arithmetic independently recalculated.'}
DOCS=dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ',['Application forms','Business plan','Concept note','Grant proposal','Executive summary','Financial projections','Budget','Human resources','Impact assessment','Job creation','KPI framework','Letters','Market research','Needs assessment','Capacity statement','Pitch deck','QA report','Research review','Sustainability','Technical proposal','Use of funds','Value proposition','Work plan','Annexure index','Yearly plan','Submission package']))
def save_app(pid,key,state,data):
 old=one('SELECT id FROM applications WHERE profile=? AND candidate=?',(pid,key))
 if old:
  # No overwrites of previously approved, dispatched or existing awaiting approval records.
  if one('SELECT state FROM applications WHERE id=?',(old['id'],))['state'] not in ('blocked','needs_review','low_priority','audit_failed'):return old['id']
  write('UPDATE applications SET state=?,data=? WHERE id=?',(state,j(data),old['id']));return old['id']
 aid=str(uuid.uuid4());write('INSERT INTO applications VALUES (?,?,?,?,?,?)',(aid,pid,key,state,j(data),now()));return aid
def scan_profile(pid,p):
 ss=collect(pid,p);sources=public_view(ss);index=evidence_index(sources);catalog=evidence_catalog(index);context={'profile':{k:v for k,v in p.items() if k not in ('urls','official_domains','consent')},'sources':[{'id':x['id'],'url':x['url'],'official_candidate':x['official_candidate']} for x in sources],'evidence_passages':catalog,'today_utc':now()}
 classify=run_agent(pid,'foundation','URL',{'urls':p['urls'],'sources':[{k:v for k,v in s.items() if k!='text'} for s in ss]},'{"classifications":[{"url":"","category":"","notes":""}]}')
 if not sources:return {'sources':ss,'applications':0}
 base={}; src={s['id']:s for s in sources}
 for agent in ['01','02','03','04']:
  raw=run_agent(pid,'foundation',agent,dict(context,previous=base),'{"findings":[{"evidence_id":""}],"analysis":"","missing_information":[],"proposed_targets":[]}')
  base[agent]=validated_foundations(raw,src,index)
 candidates=run_agent(pid,'foundation','05B',dict(context,concept=base['04']),'{"opportunities":[{"title":"","source_id":"","opportunity_evidence_id":"","deadline_iso":"","deadline_evidence_id":"","cycle_evidence_id":"","channel":"gmail|outlook|portal|linkedin|manual","recipient":"","route_evidence_id":""}]}').get('opportunities',[])
 src={s['id']:s for s in sources}; count=0
 for cand in candidates[:5]:
  if not isinstance(cand,dict):continue
  s=src.get(cand.get('source_id'));key=sha([cand.get('title','').strip().lower(),(urlsplit(s['url']).hostname or '') if s else cand.get('source_id')])
  existing=one('SELECT state FROM applications WHERE profile=? AND candidate=?',(pid,key))
  if existing and existing['state'] not in ('blocked','needs_review','low_priority','audit_failed'):continue
  cand=dict(cand)
  for fld,ref in [('official_excerpt','opportunity_evidence_id'),('deadline_quote','deadline_evidence_id'),('cycle_quote','cycle_evidence_id'),('route_quote','route_evidence_id')]:resolve_evidence(cand,index,fld,ref,cand.get('source_id'))
  repair_candidate_deadline(cand,s,index)
  # A portal/manual route must point to the source or an explicitly supported URL, not an applicant name.
  if s and cand.get('channel') in ('portal','manual','linkedin'):
   recipient=cand.get('recipient','')
   if not isinstance(recipient,str) or not recipient.startswith('https://') or recipient not in cand.get('route_quote',''):
    cand['recipient']=s['url'];cand['channel']='manual'
  cand['fit_reason']='Official-source candidate only; applicant eligibility remains unverified.'
  item={'candidate':cand,'source':s,'base':base,'classification':classify}
  issues=[]
  if not s or not s['official_candidate']:issues.append('Official source unverified')
  if not s or not exact(s,cand.get('official_excerpt')):issues.append('Opportunity quote is not verbatim')
  if not s or not exact(s,cand.get('deadline_quote')):issues.append('Deadline quote is not verbatim')
  if not deadline_ok(cand.get('deadline_iso','')):issues.append('Deadline expired, unknown or invalid')
  if not deadline_evidence_matches(cand.get('deadline_iso',''),cand.get('deadline_quote'),cand.get('cycle_quote','') if s and exact(s,cand.get('cycle_quote')) else ''):issues.append('Deadline date not explicitly supported by quote')
  if issues:
   save_app(pid,key,'blocked',dict(item,reason='; '.join(issues)));continue
  # Explicitly label source as candidate-official: founder must verify organisation identity and rules.
  related_ids={x['id'] for x in sources if x['official_candidate'] and urlsplit(x['url']).hostname==urlsplit(s['url']).hostname}
  related={k:v for k,v in index.items() if v['source_id'] in related_ids}
  data={'profile':context['profile'],'source':s,'candidate':cand,'base':base,'evidence_passages':evidence_catalog(related),'today_utc':now()}
  def rule_quote_ok(r):
   source=src.get(r.get('source_id',s['id']))
   return source is not None and source['id'] in related_ids and exact(source,r.get('quote'))
  def project():
   a={}
   for role in ['05A','06A','07A']:
    a[role]=run_agent(pid,key,role,dict(data,project=a),'{"analysis":"","activities":[],"targets":[],"missing_information":[]}')
   a['08A']=run_agent(pid,key,'08A',dict(data,project=a),'{"currency":"USD","lines":[{"activity":"","quantity":1,"unit_cost":0,"basis":"","category":""}]}')
   return a
  def funding():
   b={}
   b['06B']=run_agent(pid,key,'06B',data,'{"rules":[{"id":"","rule":"","evidence_id":"","mandatory":true}],"required_documents":[{"code":"A","requirement":"","evidence_id":""}],"limits":"","missing_information":[]}')
   for r in b['06B'].get('rules',[])+b['06B'].get('required_documents',[]):
    if isinstance(r,dict):resolve_evidence(r,related)
   b['07B']=run_agent(pid,key,'07B',dict(data,guidelines=b['06B']),'{"checks":[{"id":"","result":"PASS|FAIL|UNKNOWN","applicant_evidence":"","rationale":""}],"alignment_points":0,"sector_points":0,"amount_points":0,"project_points":0,"document_points":0,"timing_points":0,"evidence_points":0}')
   b['08B']=run_agent(pid,key,'08B',dict(data,guidelines=b['06B']),'{"deadline_iso":"","evidence_id":"","status":"open|closed|unknown","notes":""}')
   resolve_evidence(b['08B'],related,source_id=s['id'])
   return b
  with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
   fa=ex.submit(project);fb=ex.submit(funding);a=fa.result();b=fb.result()
  item.update(project=a,funding=b)
  checks=b['07B'].get('checks',[]); rules=b['06B'].get('rules',[]); mandatory=[x for x in rules if x.get('mandatory') is not False]
  cm={x.get('id'):x for x in checks};profile_text=j(context['profile'])
  missing=[r for r in mandatory if not rule_quote_ok(r) or not applicant_evidence_ok(r,cm.get(r.get('id'),{}),context['profile'])]
  dates=b['08B']
  if not mandatory or len({r.get('id') for r in mandatory})!=len(mandatory) or any(not r.get('id') for r in mandatory) or missing or b['06B'].get('missing_information') or dates.get('status')!='open' or dates.get('deadline_iso')!=cand.get('deadline_iso') or not exact(s,dates.get('quote')) or not deadline_evidence_matches(dates.get('deadline_iso',''),dates.get('quote'),cand.get('cycle_quote','')):
   save_app(pid,key,'blocked',dict(item,reason='Mandatory rules or deadline unresolved',unresolved_rules=missing));continue
  points=[('alignment_points',20),('sector_points',15),('amount_points',10),('project_points',10),('document_points',10),('timing_points',5),('evidence_points',5)]
  score=25+sum(max(0,min(m,int(b['07B'].get(k,0)))) for k,m in points);item['score']=score
  if score<85:save_app(pid,key,'low_priority',item);continue
  try:budget=budget_check(a['08A'])
  except (KeyError,ValueError,InvalidOperation,TypeError) as e:save_app(pid,key,'needs_review',dict(item,reason='Invalid budget'));continue
  item['budget']=budget
  required=b['06B'].get('required_documents',[])
  if not required or any(x.get('code') not in DOCS or not rule_quote_ok(x) for x in required):save_app(pid,key,'needs_review',dict(item,reason='Document requirements unresolved'));continue
  if any(x.get('code') in ('X',) for x in required):save_app(pid,key,'needs_review',dict(item,reason='Authentic annexes required; manual completion'));continue
  codes=sorted(set(x['code'] for x in required)|{'D','G','Q','Z'})
  nd=dict(data,project=a,funding=b,budget=budget,document_codes=codes)
  req=run_agent(pid,key,'09A',nd,'{"requirements":[{"code":"A","instruction":"","format":"","limit":"","authentic_record_required":false}],"missing_information":[]}')
  item['requirements']=req
  if req.get('missing_information') or any(x.get('authentic_record_required') for x in req.get('requirements',[])):
   save_app(pid,key,'needs_review',dict(item,reason='Missing authentic documents or information'));continue
  sections={}
  for role,rolecodes in [('09B','ADEIKTUV'),('09C','BCHJMNOPRSWY'),('09D','FG'),('09E','L')]:
   sections[role]=run_agent(pid,key,role,dict(nd,requirements=req,assigned_codes=[c for c in codes if c in rolecodes]),'{"documents":[{"code":"D","title":"","sections":[{"heading":"","text":"","claims":[{"evidence_id":""}]}]}],"missing_information":[],"subject":"","body":""}')
  for v in sections.values():
   for doc in v.get('documents',[]):
    for sec in doc.get('sections',[]):
     for cl in sec.get('claims',[]):resolve_evidence(cl,related)
  item['drafts']=sections
  assembled=run_agent(pid,key,'09F',dict(nd,drafts=sections),'{"checks":[],"missing_information":[],"notes":""}')
  item['assembly']=assembled
  all_docs={x.get('code'):x for v in sections.values() for x in v.get('documents',[]) if x.get('code') in codes}
  audit={}
  for n in range(3):
   audit=run_agent(pid,key,'10',dict(nd,requirements=req,documents=all_docs,assembly=assembled),'{"score":0,"critical_errors":[],"corrections":[],"passed":false}')
   absent=[c for c in codes if c not in ('Q','Z') and c not in all_docs]
   badclaims=[cl for doc in all_docs.values() for sec in doc.get('sections',[]) for cl in sec.get('claims',[]) if cl.get('source_id') not in src or not exact(src[cl['source_id']],cl.get('quote'))]
   invalid=absent or badclaims or any(v.get('missing_information') for v in sections.values()) or assembled.get('missing_information')
   if not invalid and audit.get('passed') is True and int(audit.get('score',0))>=90 and not audit.get('critical_errors'):break
   if n<2:
    fix=run_agent(pid,key,'09B',dict(nd,documents=all_docs,audit=audit,missing_codes=absent),'{"documents":[{"code":"","title":"","sections":[{"heading":"","text":"","claims":[{"evidence_id":""}]}]}]}')
    for doc in fix.get('documents',[]):
     for sec in doc.get('sections',[]):
      for cl in sec.get('claims',[]):resolve_evidence(cl,related)
    all_docs.update({x['code']:x for x in fix.get('documents',[]) if x.get('code') in codes})
  item.update(audit=audit,documents=all_docs)
  if invalid or audit.get('passed') is not True or int(audit.get('score',0))<90 or audit.get('critical_errors'):
   save_app(pid,key,'audit_failed',item);continue
  item['proposal_status']='AI audit passed; owner must verify completeness and source accuracy'
  item['email_draft']=sections['09E']; aid=save_app(pid,key,'rendering',item)
  try:
   render(aid,item)
   item['rendered_files']={n:sha((ROOT/'artifacts'/aid/n).read_bytes()) for n in files_for(aid)}
   write("UPDATE applications SET state='awaiting_approval',data=? WHERE id=?",(j(item),aid));count+=1
  except Exception:
   write("UPDATE applications SET state='needs_review' WHERE id=?",(aid,));raise
 return {'sources':len(ss),'sources_retrieved':len(sources),'source_errors':[{'url':x.get('url'),'error':x['error']} for x in ss if 'error' in x],'invalid_foundation_citations_removed':sum(x['invalid_citations_removed'] for x in base.values()),'applications':count}
def render(aid,item):
 from docx import Document
 from openpyxl import Workbook
 from pptx import Presentation
 from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
 from reportlab.lib.styles import getSampleStyleSheet
 from xml.sax.saxutils import escape
 folder=ROOT/'artifacts'/aid;folder.mkdir(parents=True,exist_ok=True)
 for code,doc in item['documents'].items():
  d=Document();d.add_heading(doc.get('title') or DOCS[code],0);d.add_paragraph('DRAFT — applicant review required')
  for sec in doc.get('sections',[]):
   d.add_heading(str(sec.get('heading','Section')),1);d.add_paragraph(str(sec.get('text','')))
   for cl in sec.get('claims',[]):d.add_paragraph('Evidence: '+str(cl.get('source_id'))+' | '+str(cl.get('quote')),'Caption')
  d.save(folder/(code+'.docx'))
  if code=='P':
   prs=Presentation()
   for sec in doc.get('sections',[]):
    slide=prs.slides.add_slide(prs.slide_layouts[1]);slide.shapes.title.text=str(sec.get('heading','Section'));slide.placeholders[1].text=str(sec.get('text',''))[:1200]
   prs.save(folder/'P.pptx')
  if code=='D':
   styles=getSampleStyleSheet();story=[Paragraph(escape(str(doc.get('title','Grant proposal'))),styles['Title'])]
   for sec in doc.get('sections',[]):story.extend([Paragraph(escape(str(sec.get('heading',''))),styles['Heading2']),Paragraph(escape(str(sec.get('text',''))).replace('\n','<br/>'),styles['BodyText']),Spacer(1,8)])
   SimpleDocTemplate(str(folder/'D.pdf')).build(story)
 wb=Workbook();ws=wb.active;ws.title='Budget';ws.append(['Activity','Category','Quantity','Unit cost','Total','Basis','Currency'])
 for i,l in enumerate(item['budget']['lines'],2):
  # Prevent formula injection from free-text fields.
  ws.append([safe_cell(l['activity']),safe_cell(l.get('category','')),float(l['quantity']),float(l['unit_cost']),f'=C{i}*D{i}',safe_cell(l['basis']),item['budget']['currency']])
 ws.append(['Total',None,None,None,f'=SUM(E2:E{ws.max_row})']);ws.column_dimensions['A'].width=35;ws.column_dimensions['F'].width=50;wb.save(folder/'G.xlsx')
 (folder/'Q_audit.json').write_text(j(item['audit']));(folder/'Z_manifest.json').write_text(j({'status':'draft','opportunity':item['candidate'],'documents':sorted(x.name for x in folder.iterdir())}));return folder
def safe_cell(x):
 x=str(x);return "'"+x if x.startswith(('=','+','-','@','\t','\r')) else x
def load_app(aid):
 row=one('SELECT * FROM applications WHERE id=?',(aid,))
 if not row:raise ValueError('Application not found')
 row['data']=json.loads(row['data']);return row
def files_for(aid):
 folder=ROOT/'artifacts'/aid
 return sorted(x.name for x in folder.iterdir() if x.is_file()) if folder.exists() else []
def approve(aid,review):
 row=load_app(aid);item=row['data']
 if row['state']!='awaiting_approval' or not item.get('rendered_files'):raise ValueError('Not awaiting approval or package not rendered')
 if any(not (ROOT/'artifacts'/aid/n).is_file() or sha((ROOT/'artifacts'/aid/n).read_bytes())!=digest for n,digest in item['rendered_files'].items()):raise ValueError('Rendered package changed; audit again')
 if review.get('confirm') is not True:raise ValueError('Explicit review required')
 channel=review.get('channel');recipient=str(review.get('recipient','')).strip()
 if channel not in ('gmail','outlook','portal','linkedin','manual'):raise ValueError('Invalid channel')
 cand=item['candidate'];s=item['source']
 if not deadline_ok(cand.get('deadline_iso','')):raise ValueError('Expired or unverified deadline')
 if channel in ('gmail','outlook'):
  if not re.fullmatch(r'[^\s@<>;,]+@[^\s@<>;,]+\.[^\s@<>;,]+',recipient) or recipient!=cand.get('recipient') or cand.get('channel') not in ('gmail','outlook') or not exact(s,cand.get('route_quote')) or recipient.lower() not in cand['route_quote'].lower():
   raise ValueError('Recipient must be exact verified official email route')
  if not connectors.sender(channel):raise ValueError('Configure provider sender')
 else:
  if recipient!=cand.get('recipient') and recipient!=s.get('url'):raise ValueError('Use verified candidate route or source URL')
 selected=review.get('files')
 if not isinstance(selected,list) or not selected or len(set(selected))!=len(selected) or any(n not in files_for(aid) for n in selected):raise ValueError('Select exact application files')
 if channel in ('gmail','outlook') and any(n.startswith(('Q_','Z_')) for n in selected):raise ValueError('Do not send internal audit or manifest')
 subject=str(review.get('subject','')).strip();body=str(review.get('body','')).strip()
 if not subject or not body or '\n' in subject or '\r' in subject:raise ValueError('Subject and exact message required')
 # Approval attestation also covers official funder identity, open call, required fields/files and declarations.
 manifest={'application':aid,'channel':channel,'recipient':recipient,'sender':connectors.sender(channel) if channel in ('gmail','outlook') else 'manual','subject':subject,'body':body,'files':[{'name':n,'sha256':sha((ROOT/'artifacts'/aid/n).read_bytes())} for n in selected],'source_hash':s.get('hash'),'deadline':cand['deadline_iso'],'source_url':s['url']}
 digest=sha(manifest);expiry=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(hours=24)).isoformat()
 item['manifest']=manifest;item['manifest_hash']=digest
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  if c.execute('SELECT state FROM applications WHERE id=?',(aid,)).fetchone()[0]!='awaiting_approval':raise ValueError('Concurrent state change')
  c.execute('INSERT INTO approvals VALUES (?,?,?,?,?,0)',(str(uuid.uuid4()),aid,digest,now(),expiry))
  c.execute("UPDATE applications SET state='approved',data=? WHERE id=?",(j(item),aid))
 return digest
def revoke(aid):
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  state=c.execute('SELECT state FROM applications WHERE id=?',(aid,)).fetchone()
  if not state or state[0] not in ('approved','awaiting_approval'):raise ValueError('Cannot revoke an active or completed dispatch')
  c.execute('UPDATE approvals SET revoked=1 WHERE application=?',(aid,));c.execute("UPDATE applications SET state='awaiting_approval' WHERE id=?",(aid,))
def dispatch_one(aid):
 row=load_app(aid);item=row['data'];m=item.get('manifest',{})
 if row['state']!='approved':return
 approval=one('SELECT * FROM approvals WHERE application=? AND revoked=0 ORDER BY created DESC',(aid,))
 if not approval or approval['manifest_hash']!=sha(m) or not deadline_ok(approval['expires']) or not deadline_ok(m.get('deadline','')):
  write("UPDATE applications SET state='stale' WHERE id=?",(aid,));return
 p=json.loads(one('SELECT data FROM profiles WHERE id=? AND active=1',(row['profile'],))['data'])
 if not p.get('consent'):return
 files=[(f['name'],(ROOT/'artifacts'/aid/f['name']).read_bytes()) for f in m['files']]
 if not all(sha(b)==f['sha256'] for (_,b),f in zip(files,m['files'])):
  write("UPDATE applications SET state='stale' WHERE id=?",(aid,));return
 try:
  current=fetch(m['source_url'])
  # Byte hash changes can be caused by benign site changes; conservative stop.
  if current['hash']!=m['source_hash'] or not domain_ok(current['url'],p):raise ValueError('Source changed')
 except Exception:
  write("UPDATE applications SET state='stale' WHERE id=?",(aid,));return
 # Distribution roles provide advisory records only; the guarded adapter owns side effects.
 try:
  run_agent(row['profile'],row['candidate'],'11C',{'manifest':m},'{"route":"","warnings":[]}')
  role={'gmail':'11E','outlook':'11E','portal':'11W','linkedin':'11L','manual':'11W'}[m['channel']]
  run_agent(row['profile'],row['candidate'],role,{'manifest':m},'{"notes":"","manual_steps":[]}')
 except Exception:
  return
 with db() as c:
  c.execute('BEGIN IMMEDIATE')
  current=c.execute('SELECT state FROM applications WHERE id=?',(aid,)).fetchone()
  active=c.execute('SELECT * FROM approvals WHERE application=? AND revoked=0 AND manifest_hash=? ORDER BY created DESC',(aid,sha(m))).fetchone()
  if not current or current[0]!='approved' or not active or not deadline_ok(active['expires']) or not deadline_ok(m['deadline']) or c.execute('SELECT 1 FROM dispatch WHERE application=?',(aid,)).fetchone():return
  c.execute("INSERT INTO dispatch VALUES (?,'dispatching','{}',?)",(aid,now()));c.execute("UPDATE applications SET state='dispatching' WHERE id=?",(aid,))
 try:
  result=connectors.send(m,files)
 except Exception as e:
  result={'status':'delivery_unknown','reason':type(e).__name__+'; reconcile with provider before any retry'}
 with db() as c:
  c.execute('UPDATE dispatch SET status=?,receipt=? WHERE application=?',(result['status'],j(result),aid))
  c.execute('UPDATE applications SET state=? WHERE id=?',(result['status'],aid))
def monitor_all():
 out=[]
 for disp in rows("SELECT * FROM dispatch WHERE status='accepted_by_provider'"):
  app=load_app(disp['application']);m=app['data']['manifest'];receipt=json.loads(disp['receipt'])
  try:
   msgs=connectors.monitor(m,receipt)
   for msg in msgs:
    mid=sha([disp['application'],msg['id']])
    if one('SELECT id FROM correspondence WHERE id=?',(mid,)):continue
    result=run_agent(app['profile'],app['candidate'],'12',{'message':msg,'manifest':m},'{"reported_status":"","summary":"","needs_followup":false,"uncertainties":[]}')
    follow=run_agent(app['profile'],app['candidate'],'FUP',{'message':msg,'analysis':result,'manifest':m},'{"draft":"","missing_information":[],"requires_new_approval":true}') if result.get('needs_followup') else {}
    write('INSERT INTO correspondence VALUES (?,?,?,?)',(mid,app['id'],j({'message':msg,'analysis':result,'followup_draft':follow,'status':'owner_review_required'}),now()));out.append(mid)
  except Exception as e:out.append({'application':app['id'],'error':type(e).__name__})
 return out
