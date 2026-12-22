"use strict";
const $ = id => document.getElementById(id);
const state = {status:null, snapshot:null, sessions:[], device:"", session:""};
function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function notice(text, error=false) { $("notice").textContent=text; $("notice").className=error?"error":""; }
async function api(path, method="GET", body) {
  const options={method, headers:{"X-Washer-Action":"1"}, cache:"no-store"};
  if(body!==undefined){options.headers["Content-Type"]="application/json"; options.body=JSON.stringify(body);}
  const res=await fetch(path,options);
  const data=await res.json();
  if(!res.ok)throw new Error(data.error || (typeof data.detail==="string"?data.detail:"Request failed."));
  return data;
}
async function run(fn){try{await fn();}catch(e){notice(e.message,true);}}
const devicePath=()=>"/api/devices/"+encodeURIComponent(state.device);
const recordingPath=id=>"/api/recordings/"+encodeURIComponent(id);
function display(value){return typeof value==="string"?JSON.stringify(value):JSON.stringify(value);}
function flatten(value,path="",out=[]){
  if(value!==null && typeof value==="object" && Object.keys(value).length){
    for(const [key,child] of Object.entries(value)) flatten(child,path?(Array.isArray(value)?path+"["+key+"]":path+"."+key):key,out);
  }else out.push([path||"(root)",display(value)]);
  return out;
}
function group(title, obj, filter, parent){
  const all=flatten(obj), fields=all.filter(([k,v])=>(k+" "+v).toLowerCase().includes(filter));
  if(!fields.length)return;
  const d=node("details");d.open=true;d.append(node("summary",title+" · "+fields.length+" fields"));
  const table=node("table"), head=node("tr");head.append(node("th","Field"),node("th","Reported value"));table.append(head);
  for(const [key,val] of fields){const tr=node("tr");tr.append(node("td",key),node("td",val));table.append(tr);}
  d.append(table);parent.append(d);
}
function renderSnapshot(){
  const parent=$("fields");parent.replaceChildren();
  if(!state.snapshot)return;
  const snap=state.snapshot, raw=snap.raw, filter=$("filter").value.toLowerCase();
  $("freshness").textContent="Received "+new Date(snap.receivedAt).toLocaleString()+" · "+snap.source+" · Source timestamps shown below";
  $("service-count").textContent=snap.capabilities.serviceCount;
  $("field-count").textContent=flatten(raw).length;
  $("raw").textContent=JSON.stringify(raw,null,2);
  const {services,...metadata}=raw;
  group("Device metadata",metadata,filter,parent);
  if(Array.isArray(services)){
    for(const [i,svc] of services.entries()){
      const title=(svc?.serviceType||"Unknown service")+" · "+(svc?.serviceId||i);
      group(title,svc,filter,parent);
    }
  }else if(services!==undefined)group("Services (unrecognized shape)",services,filter,parent);
  if(snap.capabilities.commandAdvertisements.length){
    const p=node("p","Supported commands are API advertisements only. No command has been verified or enabled.");
    parent.prepend(p);
  }
  if(!parent.children.length)parent.append(node("p","No matching fields."));
  $("snapshot-export").disabled=false;
}
async function getStatus(){
  state.status=await api("/api/status");const s=state.status;
  $("source").textContent=s.source==="mock"?"MOCK · synthetic":"LIVE · SmartHQ";
  $("connection").textContent=s.connected.message;
  $("authorize").hidden=s.source==="mock"||!s.connected.configured;
  $("disconnect").hidden=s.source==="mock"||!s.connected.connected;
  $("poll-info").textContent="Snapshots every "+s.pollSeconds+" seconds while recording, plus initial and final reads. Event streaming not implemented.";
}
async function discover(){
  const data=await api("/api/devices"); const select=$("device"); select.replaceChildren(node("option","Select a device"));select.firstChild.value="";
  const entries=data.devices.filter(d=>typeof d.deviceId==="string");
  for(const d of entries){
    const option=node("option",[d.deviceName||d.nickname||d.deviceType||"Device",d.modelNumber||d.model].filter(Boolean).join(" · "));
    option.value=d.deviceId;select.append(option);
  }
  if(entries.some(d=>d.deviceId===state.device))select.value=state.device;
  else {state.device="";state.snapshot=null;clearSnapshot();}
  $("refresh").disabled=!state.device; $("start-record").disabled=!state.device||state.sessions.some(x=>x.status==="recording");
  notice(entries.length+" device(s) returned. Select your washer.");
}
function clearSnapshot(){ $("fields").replaceChildren(); $("raw").textContent="No snapshot loaded."; $("freshness").textContent="Select an appliance to see all available data."; $("field-count").textContent="—"; $("service-count").textContent="—"; $("snapshot-export").disabled=true; }
async function refresh(){
  const id=state.device;if(!id)return;const result=await api(devicePath());
  if(state.device!==id)return;state.snapshot=result;renderSnapshot();notice("Snapshot refreshed. No archive created.");
}
function tab(recordings){$("explorer").hidden=recordings;$("recordings").hidden=!recordings;$("explorer-tab").setAttribute("aria-pressed",String(!recordings));$("recordings-tab").setAttribute("aria-pressed",String(recordings));if(recordings)run(loadRecords);}
function action(label,fn){const b=node("button",label,"secondary");b.addEventListener("click",()=>run(fn));return b;}
async function loadRecords(){
  const result=await api("/api/recordings");state.sessions=result.recordings;const list=$("record-list");list.replaceChildren();
  $("start-record").disabled=!state.device||state.sessions.some(x=>x.status==="recording");
  if(!state.sessions.length)list.append(node("p","No recordings yet."));
  for(const s of state.sessions){
    const article=node("article");article.append(node("div",s.status.replaceAll("_"," ")+" · "+s.source,"record-title"),node("p",new Date(s.started_at).toLocaleString()+" · "+s.sample_count+" snapshots / "+s.error_count+" gaps"));
    const buttons=node("div",undefined,"record-actions");
    buttons.append(action("Inspect",async()=>{state.session=s.id;await loadDetails();}));
    if(s.status==="recording")buttons.append(action("Stop",async()=>{await api(recordingPath(s.id)+"/stop","POST");notice("Stopping; collecting final snapshot.");await loadRecords();}));
    else buttons.append(action("Delete",async()=>{if(!confirm("Delete this recording?"))return;await api(recordingPath(s.id),"DELETE");if(state.session===s.id){state.session="";$("detail-card").hidden=true;}await loadRecords();}));
    article.append(buttons);list.append(article);
  }
}
async function loadDetails(){
  if(!state.session)return;const id=state.session;const s=await api(recordingPath(id));if(state.session!==id)return;
  $("detail-card").hidden=false;$("record-meta").textContent=s.source+" · "+s.status+" · "+s.captureMethod;
  const parent=$("record-detail");parent.replaceChildren();
  let prev=null;
  for(const sample of s.samples){
    const d=node("details"),data=sample.payload;
    let label=sample.kind+" · "+new Date(sample.received_at).toLocaleString();
    if(data.raw){const flat=new Map(flatten(data.raw));if(prev){let changed=0;for(const [k,v] of flat)if(prev.get(k)!==v)changed++;for(const k of prev.keys())if(!flat.has(k))changed++;label+=" · "+changed+" field changes";}prev=flat;}
    d.append(node("summary",label),node("pre",JSON.stringify(data,null,2)));parent.append(d);
  }
}
$("devices").onclick=()=>run(discover);
$("device").onchange=()=>{state.device=$("device").value;state.snapshot=null;clearSnapshot();$("refresh").disabled=!state.device;$("start-record").disabled=!state.device||state.sessions.some(x=>x.status==="recording");if(state.device)run(refresh);};
$("refresh").onclick=()=>run(refresh);
$("authorize").onclick=()=>run(async()=>{const d=await api("/api/auth/begin","POST");location.assign(d.url);});
$("disconnect").onclick=()=>run(async()=>{await api("/api/auth/disconnect","POST");state.device="";state.snapshot=null;clearSnapshot();$("device").replaceChildren(node("option","Select a device"));$("refresh").disabled=true;$("start-record").disabled=true;await getStatus();notice("Disconnected locally.");});
$("snapshot-export").onclick=()=>location.assign(devicePath()+"/export");
$("filter").oninput=renderSnapshot;
$("explorer-tab").onclick=()=>tab(false);$("recordings-tab").onclick=()=>tab(true);
$("reload-records").onclick=()=>run(loadRecords);
$("start-record").onclick=()=>run(async()=>{if(!state.device)return;$("start-record").disabled=true;try{const d=await api("/api/recordings","POST",{device_id:state.device});state.session=d.id;await loadRecords();await loadDetails();notice("Discovery recording started.");}finally{await loadRecords();}});
$("record-export").onclick=()=>{if(state.session)location.assign(recordingPath(state.session)+"/export");};
document.addEventListener("DOMContentLoaded",()=>run(async()=>{await getStatus();await loadRecords();const auth=new URLSearchParams(location.search).get("auth");if(auth){history.replaceState(null,"","/");notice(auth==="success"?"Authorization stored.":"Authorization failed; check callback configuration and try again.",auth!=="success");}if(state.status.connected.connected)await discover();}));
setInterval(()=>{if(!$("recordings").hidden)run(async()=>{await loadRecords();if(state.session&&state.sessions.some(s=>s.id===state.session&&s.status==="recording"))await loadDetails();});},5000);
