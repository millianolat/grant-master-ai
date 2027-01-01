import unittest, tempfile,os,sys,json,datetime,uuid
from pathlib import Path
from unittest.mock import patch
temp=tempfile.TemporaryDirectory();os.environ['GM_DATA']=temp.name
os.environ['GM_TOKEN']='test-token-with-more-than-24-characters'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import engine as e, research, model, connectors
from fastapi.testclient import TestClient
import app
class Tests(unittest.TestCase):
 def setUp(self):
  with e.db() as c:
   for table in ['profiles','applications','approvals','dispatch','jobs','sources','runs','correspondence']:c.execute('DELETE FROM '+table)
 def profile(self):
  return {'name':'Synthetic company','country':'Nigeria','entity_type':'Company','industry':'Solar','stage':'Early','problem':'Power interruptions','solution':'Solar service','funding_need':'USD 100','facts':'Applicant registered in Nigeria','urls':['https://example.org/grants','https://example.org/call'],'official_domains':['example.org'],'consent':True}
 def fixture(self):
  date=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=30)).isoformat()
  quote='Registered companies in Nigeria are eligible.'
  route='Send applications to grants@example.org by email.'
  text=quote+' Apply for Solar Grant. Deadline '+date+'. '+route+' Required: grant proposal and budget.'
  s={'url':'https://example.org/grants','original_url':'https://example.org/grants','hash':'hash-1','text':text,'accessed':e.now(),'links':[]}
  def fake(agent,data,contract):
   if agent=='05B':
    source=data['sources'][0]
    return {'opportunities':[{'title':'Synthetic Solar Grant','source_id':source['id'],'official_excerpt':'Apply for Solar Grant.','deadline_iso':date,'deadline_quote':'Deadline '+date+'.','channel':'gmail','recipient':'grants@example.org','route_quote':route}]}
   if agent=='06B':return {'rules':[{'id':'R1','rule':quote,'quote':quote,'mandatory':True}],'required_documents':[{'code':'D','quote':'Required: grant proposal and budget.'},{'code':'G','quote':'Required: grant proposal and budget.'}],'missing_information':[]}
   if agent=='07B':return {'checks':[{'id':'R1','result':'PASS','applicant_evidence':'Applicant registered in Nigeria'}],'alignment_points':20,'sector_points':15,'amount_points':10,'project_points':10,'document_points':10,'timing_points':5,'evidence_points':5}
   if agent=='08B':return {'deadline_iso':date,'status':'open','quote':'Deadline '+date+'.'}
   if agent=='08A':return {'currency':'USD','lines':[{'activity':'Training','category':'Training','quantity':2,'unit_cost':50,'basis':'Synthetic estimate'}]}
   if agent=='09A':return {'requirements':[],'missing_information':[]}
   if agent in ['09B','09D']:return {'documents':[{'code':'D' if agent=='09B' else 'G','title':'Synthetic draft','sections':[{'heading':'Project','text':'Synthetic proposal for reviewer test.','claims':[]}]}],'missing_information':[]}
   if agent=='09E':return {'documents':[],'subject':'Solar Grant','body':'Synthetic test draft','missing_information':[]}
   if agent=='10':return {'passed':True,'score':95,'critical_errors':[]}
   return {'missing_information':[],'analysis':'Synthetic fixture'}
  return s,fake
 def test_urls(self):
  self.assertEqual(len(research.parse_batch(['https://example.org/a','https://example.org/b'])),2)
  for xs in [['https://example.org'],['https://example.org','https://example.org/'],['ftp://test.com','https://example.org'],['https://x.com/'+str(i) for i in range(31)]]:
   with self.assertRaises(ValueError):research.parse_batch(xs)
 def test_private_network(self):
  with self.assertRaises(ValueError):research.public_ips('127.0.0.1',80)
 def test_budget(self):
  b=e.budget_check({'currency':'USD','lines':[{'activity':'A','quantity':'2','unit_cost':'5.11','basis':'estimate'}]});self.assertEqual(b['total'],'10.22')
 def test_prompt_and_workflows(self):
  self.assertEqual(len(model.PROMPTS['agents']),26)
  for p in Path('workflows').glob('*.json'):
   wf=json.loads(p.read_text());self.assertFalse(wf['active']);self.assertEqual(len(wf['nodes']),3)
 def test_auth(self):
  c=TestClient(app.app);self.assertEqual(c.get('/api/status').status_code,401);self.assertEqual(c.get('/api/status',headers={'Authorization':'Bearer '+os.environ['GM_TOKEN']}).status_code,200)
 def test_pipeline_and_dispatch(self):
  s,fake=self.fixture();pid=e.put_profile(self.profile())
  with patch('engine.fetch',return_value=s),patch('engine.call',side_effect=fake):
   result=e.scan_profile(pid,self.profile());self.assertEqual(result['applications'],1)
   a=e.rows('SELECT * FROM applications')[0];aid=a['id'];self.assertEqual(a['state'],'awaiting_approval')
   self.assertIn('D.pdf',e.files_for(aid));self.assertIn('G.xlsx',e.files_for(aid))
   e.dispatch_one(aid);self.assertFalse(e.rows('SELECT * FROM dispatch'))
   review={'channel':'gmail','recipient':'grants@example.org','files':['D.pdf','G.xlsx'],'subject':'Synthetic','body':'Synthetic', 'confirm':False}
   with self.assertRaises(ValueError):e.approve(aid,review)
   review['confirm']=True
   with patch.dict(os.environ,{'GM_GMAIL_FROM':'tester@example.com','GM_LIVE_SEND':'false'}):
    e.approve(aid,review);e.dispatch_one(aid)
    self.assertEqual(e.load_app(aid)['state'],'manual_required')
    e.dispatch_one(aid);self.assertEqual(len(e.rows('SELECT * FROM dispatch')),1)
 def test_eligibility_blocks(self):
  s,fake=self.fixture();pid=e.put_profile(self.profile())
  def bad(agent,data,contract):
   r=fake(agent,data,contract)
   if agent=='07B':r['checks'][0]['result']='FAIL'
   return r
  with patch('engine.fetch',return_value=s),patch('engine.call',side_effect=bad):
   self.assertEqual(e.scan_profile(pid,self.profile())['applications'],0)
   self.assertEqual(e.rows('SELECT state FROM applications')[0]['state'],'blocked')
 def test_changed_artifact_blocks(self):
  s,fake=self.fixture();pid=e.put_profile(self.profile())
  with patch('engine.fetch',return_value=s),patch('engine.call',side_effect=fake),patch.dict(os.environ,{'GM_GMAIL_FROM':'tester@example.com'}):
   e.scan_profile(pid,self.profile());aid=e.rows('SELECT id FROM applications')[0]['id']
   e.approve(aid,{'channel':'gmail','recipient':'grants@example.org','files':['D.pdf'],'subject':'Synthetic','body':'Synthetic','confirm':True})
   (e.ROOT/'artifacts'/aid/'D.pdf').write_bytes(b'changed');e.dispatch_one(aid);self.assertEqual(e.load_app(aid)['state'],'stale')
 def test_https_host_and_redirect_loop(self):
  from unittest.mock import MagicMock
  raw=MagicMock();conn=MagicMock();response=MagicMock()
  response.status=200;response.getheader.return_value='text/plain';response.read.return_value=b'Public grant information.'
  conn.getresponse.return_value=response
  with patch('research.public_ips',return_value=['93.184.216.34']),patch('research.socket.create_connection',return_value=raw),patch('research.ssl.create_default_context') as tls,patch('research.http.client.HTTPConnection',return_value=conn):
   tls.return_value.wrap_socket.return_value=raw
   self.assertEqual(research.fetch('https://example.org/grants')['text'],'Public grant information.')
   self.assertEqual(conn.request.call_args.kwargs['headers']['Host'],'example.org')
   response.status=301;response.getheader.return_value='/grants'
   with self.assertRaisesRegex(ValueError,'Redirect loop'):research.fetch('https://example.org/grants')
 def test_evidence_foundation_and_expired_date(self):
  sources={'a':{'text':'Applications close 28 June 2026. Exact public grant information.'}}
  result=e.validated_foundations({'findings':[{'source_id':'a','quote':'Exact public grant information.'},{'source_id':'a','quote':'Invented claim about age'}]},sources)
  self.assertEqual(len(result['verified_quotes']),1);self.assertEqual(result['invalid_citations_removed'],1)
  self.assertFalse(e.deadline_evidence_matches('2027-06-28T23:59:00+00:00','Applications close 28 June 2026.'))
  self.assertTrue(e.deadline_evidence_matches('2026-06-28T23:59:00+00:00','Applications close 28 June 2026.'))
 def test_unknown_applicant_fact_blocks_pass(self):
  p={'facts':'Age not provided. Citizenship not confirmed.'}
  self.assertFalse(e.applicant_evidence_ok({'rule':'Applicant must be aged 18 or above'},{'result':'PASS','applicant_evidence':'Age not provided'},p))
  self.assertFalse(e.applicant_evidence_ok({'rule':'Applicant must be aged 18 or above'},{'result':'PASS','applicant_evidence':'Applicant is 25'},p))
 def test_expired_quote_cannot_relabel_year(self):
  s,fake=self.fixture();pid=e.put_profile(self.profile())
  def inconsistent(agent,data,contract):
   r=fake(agent,data,contract)
   if agent=='05B':
    r['opportunities'][0]['deadline_iso']='2099-06-28T00:00:00+00:00'
   return r
  with patch('engine.fetch',return_value=s),patch('engine.call',side_effect=inconsistent):
   self.assertEqual(e.scan_profile(pid,self.profile())['applications'],0)
   self.assertIn('Deadline date not explicitly supported',e.load_app(e.rows('SELECT id FROM applications')[0]['id'])['data']['reason'])
 def test_evidence_id_hydrates_literal_quote(self):
  src={'id':'source-a','url':'https://example.org','text':'Applications close on 28 June 2026. '+('Other words here. '*80)}
  ix=e.evidence_index([src]);eid=next(iter(ix))
  result=e.validated_foundations({'findings':[{'evidence_id':eid,'quote':'fake'},{'evidence_id':'fake-id','source_id':'source-a','quote':'Applications close on 28 June 2026.'}]},{'source-a':src},ix)
  self.assertEqual(result['invalid_citations_removed'],1);self.assertTrue(e.exact(src,result['verified_quotes'][0]['quote']))
  cross=e.resolve_evidence({'evidence_id':eid},ix,source_id='source-b');self.assertEqual(cross['quote'],'')
 def test_annual_date_with_current_cycle_evidence(self):
  year=datetime.datetime.now(datetime.timezone.utc).year
  deadline=f'{year}-03-01T00:00:00+00:00';annual='Every year applications close on the 1st of March.'
  self.assertTrue(e.deadline_evidence_matches(deadline,annual,f'TEF Entrepreneurship Programme {year}'))
  self.assertFalse(e.deadline_evidence_matches(deadline,annual,f'TEF Entrepreneurship Programme {year-1}'))
  self.assertFalse(e.deadline_evidence_matches(deadline,annual+' Previous cycle: 1 March '+str(year-1),f'TEF Entrepreneurship Programme {year}'))
 def test_pipeline_with_passage_ids(self):
  s,fake=self.fixture();pid=e.put_profile(self.profile())
  def choose(agent,data,contract):
   r=fake(agent,data,contract)
   if agent=='05B':
    ev=data['evidence_passages'][0];c=r['opportunities'][0]
    c.update(opportunity_evidence_id=ev['evidence_id'],deadline_evidence_id=ev['evidence_id'],route_evidence_id=ev['evidence_id'])
   if agent=='06B':
    ev=data['evidence_passages'][0]
    for r0 in r['rules']+r['required_documents']:r0['evidence_id']=ev['evidence_id']
   if agent=='08B':r['evidence_id']=data['evidence_passages'][0]['evidence_id']
   return r
  with patch('engine.fetch',return_value=s),patch('engine.call',side_effect=choose):
   self.assertEqual(e.scan_profile(pid,self.profile())['applications'],1)
 def test_deadline_recovery_source_bound(self):
  date=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=30)).date().isoformat()+'T00:00:00+00:00'
  source={'id':'target-page','url':'https://example.org/grant','official_candidate':True,'text':'Applications close on '+date[:10]+'.'}
  foreign={'id':'foreign-page','url':'https://other.org/grant','official_candidate':True,'text':'Applications close on '+date[:10]+'.'}
  ix=e.evidence_index([source,foreign]);candidate={'deadline_iso':date,'deadline_quote':'','deadline_evidence_id':'foreign-page:0'}
  e.repair_candidate_deadline(candidate,source,ix)
  self.assertEqual(candidate['deadline_evidence_id'],'target-page:0')
  self.assertTrue(e.exact(source,candidate['deadline_quote']))
  wrong=dict(candidate,deadline_iso='2099-02-01T00:00:00+00:00',deadline_quote='')
  e.repair_candidate_deadline(wrong,source,ix);self.assertEqual(wrong['deadline_quote'],'')
  empty=dict(source,text='No deadlines announced here.')
  wrong=dict(candidate,deadline_quote='')
  e.repair_candidate_deadline(wrong,empty,e.evidence_index([empty,foreign]));self.assertEqual(wrong['deadline_quote'],'')
 def test_country_is_not_citizenship_proof(self):
  self.assertFalse(e.applicant_evidence_ok({'rule':'Must be an African citizen'},{'result':'PASS','applicant_evidence':'Nigeria'},{'country':'Nigeria'}))
if __name__=='__main__':unittest.main()
