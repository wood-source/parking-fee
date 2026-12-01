'use strict';
const $ = id => document.getElementById(id);
const ui = { endpoint: '', accessKey: '', session: null, ready: false, busy: false, cloud: false };
const labels = {pending:'等待时间',running:'正在核对',submitted:'正在确认结果',succeeded:'已兑换',skipped:'已跳过',needs_attention:'需要处理',cancelled:'已取消'};
let requestKey = '';
const logger = {
  error(category, error) {
    const safeStack = String(error?.stack || error).replace(/(?:parking-key|Bearer)[=\s]+[^\s&#]+/gi, '[redacted]');
    console.error(new Date().toISOString(), '[ERROR] parking.js', '[' + category.toUpperCase() + ']', safeStack);
    if (ui.cloud) fetch(ui.endpoint + '/api/log', {
      method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer ' + ui.accessKey},
      body:JSON.stringify({category}),keepalive:true
    }).catch(error => console.error(new Date().toISOString(),'[ERROR] parking.js [LOG_REPORT]',error.name));
  }
};
function message(text, error=false) { $('message').textContent=text; $('message').className=error?'error':''; }
function shanghaiInput(now=new Date()) { return new Date(now.getTime()+8*3600000).toISOString().slice(0,16); }
function startValue(value) {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) throw new Error('请填写入场日期和时间');
  const dt = new Date(value + ':00+08:00');
  if (Number.isNaN(dt.getTime())) throw new Error('入场时间无效');
  return dt;
}
function dateLabel(value) {return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(value));}
function updateButton() { $('confirm').disabled=!ui.ready||ui.busy||!!(ui.session&&!ui.session.cancelled&&ui.session.jobs.some(j=>['pending','running','submitted'].includes(j.status))); }
function render(session) {
  ui.session=session; $('trip').hidden=!session;
  if(session) {
    $('trip-start').textContent='入场：'+dateLabel(session.startAt)+(session.cancelled?' · 已结束':session.receivedAt?' · Mac 已接收':' · 云端已保存');
    $('jobs').replaceChildren(...session.jobs.map(job=>{
      const li=document.createElement('li');
      const statusLabel=job.kind==='verify_exit'&&job.status==='succeeded'?'已核验':labels[job.status]||job.status;
      for(const [className,text] of [['badge',job.profile==='EXIT'?'验':job.profile],['job-time',dateLabel(job.dueAt)],['status-pill',statusLabel],['job-note',job.note]]) {
        const el=document.createElement('span');el.className=className;el.textContent=text;li.append(el);
      }
      return li;
    }));
    $('cancel').hidden=session.cancelled||session.exiting;
    let exitText='';
    if(session.exitCheck) {
      const check=session.exitCheck;
      exitText=check.state==='ready'&&new Date(check.validUntil).getTime()>Date.now()
        ?'已确认应付 0 元 · 请在 '+dateLabel(check.validUntil)+' 前出场'
        :check.state==='ready'||check.state==='expired'?'免费出场核验已过期，请重新核对停车订单':check.message;
    }
    $('exit-status').textContent=exitText;
    $('exit-status').className=session.exitCheck?.state==='ready'&&new Date(session.exitCheck.validUntil).getTime()>Date.now()?'done':'error';
  }
  updateButton();
}
function expireExitCheck() {
  if(ui.session?.exitCheck?.state==='ready'&&new Date(ui.session.exitCheck.validUntil).getTime()<=Date.now()) {
    ui.session.exitCheck={...ui.session.exitCheck,state:'expired'};
    render(ui.session);
  }
}
async function api(path, options={}) {
  const response=await fetch(ui.endpoint+path,{...options,cache:'no-store',signal:AbortSignal.timeout(15000),headers:{'Content-Type':'application/json','Authorization':'Bearer '+ui.accessKey,...options.headers}});
  const result=await response.json();
  if(!response.ok)throw new Error(result.error||'暂时无法连接，请稍后重试');
  return result;
}
async function refresh() {
  if(!ui.cloud)return;
  try {
    const result=await api('/api/status');ui.ready=result.cloudReady;
    $('connection').className='connection'+(result.workerReady?' online':'');
    $('connection-text').textContent=result.workerReady
      ?(result.agentReady?'云端与 Mac 已连接':'Mac 已连接，等待 Codex 执行器')
      :'云端可保存 · Mac 离线，上线后自动接收';
    render(result.session);
  } catch(error) {
    expireExitCheck();
    ui.ready=false;updateButton();$('connection').className='connection';
    $('connection-text').textContent='暂时无法连接云端，尚未确认保存';logger.error('status',error);
  }
}
async function connect() {
  try {
    if(location.hostname.endsWith('.chatgpt.site')||((location.hostname==='127.0.0.1'||location.hostname==='localhost')&&new URLSearchParams(location.search).get('preview')==='1')) {
      ui.cloud=true;await refresh();setInterval(refresh,20000);return;
    }
    const response=await fetch('automation-config.json?v='+Date.now(),{cache:'no-store',signal:AbortSignal.timeout(10000)});
    const cfg=await response.json();
    if(cfg.cloudPage!=='https://hopson-parking-queue-watson.suhuachun2012.chatgpt.site')throw new Error('云端停车页暂未发布');
    $('connection-text').textContent='正在打开专属云端停车页…';location.replace(cfg.cloudPage+'/');
  } catch(error){ui.ready=false;updateButton();$('connection-text').textContent='云端停车页暂未就绪，请稍后刷新';logger.error('connect',error);}
}
async function confirmEntry() {
  if(ui.busy||!ui.ready)return;
  if(!$('parking-start').reportValidity())return;
  ui.busy=true;updateButton();message('正在保存本次停车安排…');
  try {
    const startAt=startValue($('parking-start').value).toISOString();
    const previous=JSON.parse(sessionStorage.getItem('parking-request')||'null');
    if(previous?.startAt===startAt)requestKey=previous.key;
    if(!requestKey)requestKey=crypto.randomUUID();
    sessionStorage.setItem('parking-request',JSON.stringify({startAt,key:requestKey}));
    const result=await api('/api/sessions',{method:'POST',headers:{'Idempotency-Key':requestKey},body:JSON.stringify({startAt})});
    render(result.session);message('云端已保存。可以关闭网页；Mac 上线后会自动接收，兑换结果以进度为准。');
  }catch(error){message(error.message+'；可刷新查看是否已保存。',true);logger.error('submit',error);}
  finally{ui.busy=false;updateButton();}
}
async function cancelEntry() {
  if(!ui.session||ui.busy)return;
  if(!window.confirm('确认准备出场？将取消原定后续时段，使用下一项尚未使用的权益做最后兑换，并核对应付0元。请等待核验结果后出场。'))return;
  ui.busy=true;updateButton();
  try{const result=await api('/api/exit',{method:'POST',body:JSON.stringify({sessionId:ui.session.id})});render(result.session);message('离场请求已保存，原定后续时段已停止。尚未确认免费出场，请等待费用核验。');}
  catch(error){message(error.message,true);logger.error('cancel',error);}
  finally{ui.busy=false;updateButton();}
}
function downloadCalendar() {
  if(!$('parking-start').reportValidity())return;
  let start;
  try{start=startValue($('parking-start').value);}catch(error){message(error.message,true);return;}
  const upcoming=[130,260,390].map(m=>new Date(start.getTime()+m*60000)).filter(d=>d.getTime()>Date.now());
  if(!upcoming.length){message('三次提醒均已到期，无需添加。');return;}
  const fmt=d=>d.toISOString().replace(/[-:]/g,'').replace(/\.\d{3}Z$/,'Z');
  const events=upcoming.map(d=>['BEGIN:VEVENT','UID:'+crypto.randomUUID()+'@parking-fee','DTSTAMP:'+fmt(new Date()),'DTSTART:'+fmt(d),'DTEND:'+fmt(new Date(d.getTime()+900000)),'SUMMARY:合生汇停车兑换提醒','BEGIN:VALARM','TRIGGER:PT0M','ACTION:DISPLAY','DESCRIPTION:查看停车兑换进度','END:VALARM','END:VEVENT'].join('\r\n')).join('\r\n');
  const data=['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//ParkingAssistant//CN','CALSCALE:GREGORIAN',events,'END:VCALENDAR',''].join('\r\n');
  const url=URL.createObjectURL(new Blob([data],{type:'text/calendar;charset=utf-8'}));
  const a=document.createElement('a');a.href=url;a.download='parking-reminders.ics';a.click();setTimeout(()=>URL.revokeObjectURL(url),60000);
  message('已生成 '+upcoming.length+' 条提醒；仅添加日历不会启动自动兑换。');
}
$('parking-start').value=shanghaiInput();
$('parking-start').addEventListener('change',()=>{requestKey='';});
$('confirm').addEventListener('click',confirmEntry);
$('cancel').addEventListener('click',cancelEntry);
$('calendar').addEventListener('click',downloadCalendar);
window.addEventListener('error',e=>logger.error('browser_error',e.error||e.message));
// Fee confirmation expires even if the network is down or the page was backgrounded.
setInterval(expireExitCheck,1000);
document.addEventListener('visibilitychange',expireExitCheck);
connect();
