import json,os,urllib.request
from pathlib import Path
PROMPTS=json.loads(Path(__file__).with_name('prompts.json').read_text())
def call(agent,data,contract):
 key=os.getenv('OPENAI_API_KEY')
 if not key:raise RuntimeError('Configure OPENAI_API_KEY before research')
 prompt=PROMPTS['common']+'\n'+PROMPTS['agents'][agent]['prompt']+'\nReturn ONE JSON object matching this contract: '+contract+'\nNo markdown fences.'
 body={'model':os.getenv('OPENAI_MODEL','gpt-4.1-mini'),'input':[{'role':'developer','content':prompt},{'role':'user','content':json.dumps(data,ensure_ascii=False)}],'text':{'format':{'type':'json_object'}},'max_output_tokens':6500,'store':False}
 req=urllib.request.Request('https://api.openai.com/v1/responses',data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
 with urllib.request.urlopen(req,timeout=180) as r: out=json.load(r)
 if out.get('status')!='completed':raise RuntimeError('AI output incomplete')
 s=''.join(c.get('text','') for x in out.get('output',[]) for c in x.get('content',[]) if c.get('type')=='output_text')
 v=json.loads(s)
 if not isinstance(v,dict):raise ValueError('Expected JSON object')
 return v
def discover_public(country,industry):
 """Optional search: only public country/sector terms, no client evidence."""
 if os.getenv('GM_WEB_DISCOVERY','false').lower()!='true':return []
 key=os.getenv('OPENAI_API_KEY')
 if not key:return []
 body={'model':os.getenv('OPENAI_SEARCH_MODEL','gpt-6.2-sol'),'tools':[{'type':'web_search'}],'input':'Find current official grant calls and relevant primary research for for-profit startups in country '+str(country)[:80]+' in industry '+str(industry)[:100]+'. Cite official sources; return a concise list. Do not assume any applicant is eligible.','store':False,'max_output_tokens':1800}
 req=urllib.request.Request('https://api.openai.com/v1/responses',data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
 with urllib.request.urlopen(req,timeout=180) as r:out=json.load(r)
 return list(dict.fromkeys(a['url'] for x in out.get('output',[]) for c in x.get('content',[]) for a in c.get('annotations',[]) if a.get('type')=='url_citation' and a.get('url')))[:8]
