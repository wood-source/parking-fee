return (async()=>{
 const realFetch=window.fetch;let saves=0,exits=0;
 const start=new Date().toISOString();
 let trip=null;
 window.fetch=async(url,options={})=>{
  const path=String(url);
  if(path.endsWith('/api/status'))return new Response(JSON.stringify({cloudReady:true,workerReady:false,agentReady:false,session:trip}),{status:200});
  if(path.endsWith('/api/sessions')){saves++;trip={id:'ui-test',startAt:start,receivedAt:null,cancelled:false,exiting:false,jobs:[130,260,390].map((m,i)=>({id:String(i),profile:'ABC'[i],dueAt:new Date(Date.now()+m*60000).toISOString(),status:'pending',note:'云端已保存'}))};return new Response(JSON.stringify({session:trip}),{status:200});}
  if(path.endsWith('/api/exit')){exits++;trip={...trip,exiting:true,exitCheck:{state:'pending',message:'尚未确认免费出场'},jobs:trip.jobs.map((j,i)=>({...j,status:i?'cancelled':'pending',kind:i?undefined:'exit_redeem'}))};return new Response(JSON.stringify({session:trip}),{status:200});}
  throw new Error('Unexpected mocked request');
 };
 const assert=(v,msg)=>{if(!v)throw new Error(msg);};
 ui.cloud=true;await refresh();assert(!$('confirm').disabled,'Mac offline must allow durable cloud save');
 assert($('connection-text').textContent.includes('Mac 离线'),'offline status');
 await confirmEntry();assert(saves===1&&document.querySelectorAll('#jobs li').length===3,'single save three slots');
 assert(!$('cancel').hidden,'exit action visible');
 const oldConfirm=window.confirm;window.confirm=()=>true;await cancelEntry();window.confirm=oldConfirm;
 assert(exits===1&&$('cancel').hidden,'one departure request');
 assert($('exit-status').textContent.includes('尚未确认'),'request must not claim zero fee');
 const until=new Date(Date.now()+15*60000).toISOString();
 render({...trip,exitCheck:{state:'ready',validUntil:until},jobs:[{profile:'EXIT',dueAt:start,status:'succeeded',kind:'verify_exit',note:'只读核验'}]});
 assert($('exit-status').textContent.includes('应付 0 元'),'zero fee after verified result');
 assert(document.querySelector('.status-pill').textContent==='已核验','check is not an exchange');
 render({...trip,exitCheck:{state:'ready',validUntil:new Date(Date.now()-1000).toISOString()}});
 assert($('exit-status').textContent.includes('过期')&&!$('exit-status').classList.contains('done'),'expired result not green');
 ui.session={...trip,exitCheck:{state:'ready',validUntil:new Date(Date.now()-1).toISOString()}};
 $('exit-status').textContent='已确认应付 0 元';$('exit-status').className='done';
 window.fetch=async()=>{throw new Error('test-offline');};
 await refresh();
 assert($('exit-status').textContent.includes('过期')&&!$('exit-status').classList.contains('done'),'offline expired result must not stay green');
 window.fetch=async()=>new Response('{}',{status:200});
 render({...trip,jobs:trip.jobs.map(j=>({...j,note:'<img id="unsafe" src=x>'}))});assert(!document.querySelector('#unsafe'),'XSS-safe state');
 assert(document.documentElement.scrollWidth<=window.innerWidth,'mobile overflow');
 window.fetch=realFetch;
 return 'PASS: cloud save with Mac offline; three slots; departure stops schedule; no premature free-exit claim; zero fee plus deadline; expiry; read-only label; XSS and mobile layout. Mock records only.';
})()
