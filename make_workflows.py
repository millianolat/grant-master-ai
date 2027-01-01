import json,uuid
from pathlib import Path
for name,path,minutes in [('01 Grant research and 12-step pipeline','scan',360),('02 Approved distribution worker','dispatch',10),('03 Grant response monitoring','monitor',240)]:
 def node(n,t,v,p,pos):return {'id':str(uuid.uuid4()),'name':n,'type':'n8n-nodes-base.'+t,'typeVersion':v,'position':pos,'parameters':p}
 nodes=[node('Run now','manualTrigger',1,{},[0,-100]),node('Schedule','scheduleTrigger',1.2,{'rule':{'interval':[{'field':'minutes','minutesInterval':minutes}]}},[0,100]),node('Queue private worker','httpRequest',4.2,{'method':'POST','url':'http://grantmaster:8080/api/jobs/'+path,'sendHeaders':True,'headerParameters':{'parameters':[{'name':'Authorization','value':'={{ "Bearer " + $env.GM_TOKEN }}'}]},'options':{'timeout':30000}},[260,0])]
 wf={'name':'GM '+name,'nodes':nodes,'connections':{n:{'main':[[{'node':'Queue private worker','type':'main','index':0}]]} for n in ['Run now','Schedule']},'active':False,'settings':{'executionOrder':'v1','timezone':'Africa/Lagos'},'pinData':{}}
 Path('workflows',path+'.json').write_text(json.dumps(wf,indent=2))
