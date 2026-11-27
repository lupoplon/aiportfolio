import {applyMetricPresentation, setMetricOptions} from "./metric-presentation.js?v=npl-groups";

const $ = id => document.getElementById(id);
let registry, catalog, selected, previewId;
const kinds = {metric:'Метрика',partition:'Разбиение',segment:'Сегмент',analytic:'Аналитика'};
async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const value = await r.json();
  if (!r.ok) throw new Error(typeof value.detail === 'string' ? value.detail : 'Проверьте поля определения и границы.');
  return applyMetricPresentation(value);
}
function message(text) { $('notice').textContent = text; }
function option(select, value, label) { const o = new Option(label,value); select.add(o); }
function fields(id) {
  const previous=$(id).value;
  $(id).replaceChildren();
  for (const name of catalog.dimensions) {
    const spec = Object.values(catalog.tables.loans.fields).find(s=>s.name===name);
    option($(id),name,spec?.title || name);
  }
  if ([...$(id).options].some(o=>o.value===previous)) $(id).value=previous;
}
function metricSelect(id, templatesOnly=false) {
  const previous=$(id).value;
  const metrics = Object.entries(registry.templates).filter(([, metric]) =>
    !templatesOnly || ['origination','stock','point','cumulative'].includes(metric.family));
  setMetricOptions($(id), metrics, metric =>
    metric.title + ' · ' + (metric.unit === 'ratio' ? 'доля' : metric.unit === 'RUB' ? 'руб.' : 'шт.'));
  if ([...$(id).options].some(o=>o.value===previous)) $(id).value=previous;
}
function editors() {
  for (const kind of Object.keys(kinds)) { const editor=$(kind+'Editor'); editor.hidden=$('kind').value!==kind; for(const input of editor.querySelectorAll('input,select')) input.disabled=editor.hidden; }
  $('formulaHint').hidden = $('kind').value!=='metric';
  templateHint();
}
function templateHint() {
  const spec = registry?.templates[$('template').value];
  if (!spec) return;
  $('threshold').disabled = $('kind').value!=='metric' || spec.threshold === undefined;
  $('horizon').disabled = $('kind').value!=='metric' || !['point','cumulative'].includes(spec.family);
  $('formulaHint').textContent = 'Шаблон: '+spec.title+'. Единицы: '+spec.unit+'. Порог: '+(spec.threshold??'не применяется')+'; MOB: '+(spec.horizon??'не применяется')+'. Формула и база доли сохраняются из шаблона.';
}
function addBand(b={label:'',lower:null,upper:null}) {
  const row=document.createElement('div'); row.className='band-row';
  for (const [key,label] of [['label','Название'],['lower','От, включительно'],['upper','До, не включая']]) {
    const input=document.createElement('input'); input.dataset.key=key; input.placeholder=key==='label'?'Название (необязательно)':label; input.setAttribute('aria-label',label); input.value=b[key]??''; row.append(input);
  }
  const remove=document.createElement('button'); remove.type='button'; remove.textContent='Убрать'; remove.onclick=()=>row.remove(); row.append(remove); $('bands').append(row);
}
function fieldValue(field,value) {
  if (value==='') return null;
  const spec=Object.values(catalog.tables.loans.fields).find(s=>s.name===field);
  if (['REAL','INTEGER','MONEY'].includes(spec?.type)) { const n=Number(value); if (!Number.isFinite(n)) throw new Error('Нужно числовое значение'); return n; }
  return value;
}
function formDraft() {
  const kind=$('kind').value, draft={kind,name:$('name').value,title:$('title').value};
  if (kind==='metric') Object.assign(draft,{template_id:$('template').value,threshold:$('threshold').disabled||!$('threshold').value?null:Number($('threshold').value),horizon:$('horizon').disabled||!$('horizon').value?null:Number($('horizon').value)});
  if (kind==='partition') {
    const field=$('groupField').value, type=$('groupKind').value;
    draft.group={field,kind:type};
    if (type==='bucket') draft.group.width=Number($('width').value);
    if (type==='bands') draft.group.bands=[...$('bands').children].filter(row=>[...row.querySelectorAll('input')].some(input=>input.value.trim())).map(row=>Object.fromEntries([...row.querySelectorAll('input')].map(input=>[input.dataset.key,input.dataset.key==='label'?input.value:fieldValue(field,input.value)])));
  }
  if (kind==='segment') draft.predicate=[{field:$('filterField').value,op:$('filterOp').value,value:['is_null','not_null'].includes($('filterOp').value)?null:fieldValue($('filterField').value,$('filterValue').value)}];
  if (kind==='analytic') {
    const metric=$('analyticMetric').value, op=$('ruleOp').value;
    draft.call={plan:defaultPlan(metric),operation:{kind:'anomaly',rule:{metric,op,threshold:op.startsWith('consecutive')?null:Number($('ruleThreshold').value),steps:op.includes('increase_gt')||op.includes('decrease_gt')?1:Number($('steps').value),min_sample:Number($('minSample').value)}}};
  }
  return draft;
}
function defaultPlan(metric) { return {view:registry.templates[metric]?.family==='stock'?'calendar':'vintage',metrics:[metric]}; }
function selectDraft(draft) { selected=draft; previewId=null; $('selection').textContent=kinds[draft.kind]+': '+draft.title+' · версия '+draft.version; $('preview').disabled=false; $('publish').disabled=true; $('previewResult').replaceChildren(); if(draft.kind==='metric') $('view').value=defaultPlan(draft.template_id).view; if(draft.kind==='analytic') $('view').value=draft.call.plan.view; if(['partition','segment'].includes(draft.kind)) $('view').value='segments'; }
function copyDraft(draft) {
  $('kind').value=draft.kind; $('name').value=draft.name; $('title').value=draft.title;
  if(draft.kind==='metric') { $('template').value=draft.template_id; $('threshold').value=draft.threshold??''; $('horizon').value=draft.horizon??''; }
  if(draft.kind==='partition') { $('groupField').value=draft.group.field; $('groupKind').value=draft.group.kind; $('width').value=draft.group.width??50; $('bands').replaceChildren(); for(const b of draft.group.bands??[]) addBand(b); }
  if(draft.kind==='segment') { const f=draft.predicate[0]; if(draft.predicate.length>1) throw new Error('Сегмент содержит несколько условий: для изменения используйте typed API; форма поддерживает одно условие.'); $('filterField').value=f.field; $('filterOp').value=f.op; $('filterValue').value=f.value??''; }
  if(draft.kind==='analytic') { const rule=draft.call.operation.rule; if(!rule) throw new Error('Этот оператор доступен через typed API. Форма создаёт проверки уровня и изменения.'); $('analyticMetric').value=rule.metric; $('ruleOp').value=rule.op; $('ruleThreshold').value=rule.threshold??''; $('steps').value=rule.steps; $('minSample').value=rule.min_sample; }
  editors(); groupMode(); window.scrollTo({top:0,behavior:'smooth'});
}
function showResult(data) {
  $('previewResult').replaceChildren();
  const statusNames={AVAILABLE:'Доступно',PRELIMINARY:'Предварительно: MOB ещё не достигнут',MISSING_OBSERVATION:'Нет наблюдения',NO_OBSERVATIONS:'Нет наблюдений',ZERO_DENOMINATOR:'Нулевая база',INSUFFICIENT_DATA:'Недостаточно данных',BREACHED:'Условие выполнено',OK:'Условие не выполнено'};
  const rows=(data.rows??[]).map(row=>({...row,...(row._evidence?{calculation_status:[...new Set(Object.values(row._evidence).map(e=>statusNames[e.status]||e.status))].join(' · '),sample_n:row._sample??row.sample_n}:{} )})), text=document.createElement('p'); text.textContent=rows.length?'Предварительный результат. Показаны первые '+Math.min(30,rows.length)+' строк.':'Нет пригодных наблюдений для выбранного контекста.'; $('previewResult').append(text);
  const keys=[...new Set(rows.flatMap(r=>Object.keys(r)))].filter(k=>!k.startsWith('_'));
  const table=document.createElement('table'), head=table.createTHead().insertRow();
  const labels={calculation_status:'Применимость',sample_n:'Количество',period:'Период',date:'Дата',status:'Применимость',flag:'Флаг',values:'Значения',samples:'Количество',groups:'Группа',window:'Периоды'};
  for(const key of keys){const th=document.createElement('th'); th.textContent=registry.templates[key]?.title||(selected?.metric_id===key?selected.title:null)||labels[key]||key; head.append(th);}
  const body=table.createTBody(); for(const row of rows.slice(0,30)){const tr=body.insertRow(); for(const key of keys){const v=row[key], spec=registry.templates[key]||(selected?.metric_id===key?selected.spec:null); tr.insertCell().textContent=v===null?'Недоступно':key==='status'?(statusNames[v]||v):typeof v==='object'?Object.values(v).join(' · '):typeof v==='number'?(spec?.unit==='ratio'?(v*100).toLocaleString('ru-RU',{maximumFractionDigits:2})+'%':v.toLocaleString('ru-RU',{maximumFractionDigits:2})):v===true?'Да':v===false?'Нет':v;}}
  $('previewResult').append(table);
}
async function applyVersion(version) {
  let sid=localStorage.getItem('portfolio_session'); let session;
  if(sid) { try { session=await api('/api/sessions/'+sid); } catch {sid=null;} }
  if(!sid){session=await api('/api/sessions',{});sid=session.id;localStorage.setItem('portfolio_session',sid);}
  const plan=structuredClone(session.plan);
  if(version.kind==='metric'){plan.view=defaultPlan(version.metric_id).view;plan.snapshot_id=version.snapshot_id;}
  const result=await api('/api/definitions/versions/'+version.id+'/apply',{session_id:sid,revision:session.revision,plan});
  if(version.kind==='analytic'){showResult(result.data);message('Аналитика выполнена. Мониторинг не активирован.');}
  else {window.location.href='/';}
}
function groupMode(){ $('widthLabel').hidden=$('groupKind').value!=='bucket';$('bandsEditor').hidden=$('groupKind').value!=='bands'; }
async function refresh() {
  [registry,catalog]=await Promise.all([api('/api/definitions'),api('/api/catalog')]);
  for(const id of ['template','analyticMetric','previewMetric']) metricSelect(id,id==='template');
  for(const id of ['groupField','filterField']) fields(id);
  $('definitions').replaceChildren();
  for(const [published,values] of [[true,registry.versions],[false,registry.drafts]]) for(const value of values){
    const row=document.createElement('div');row.className='definition-row';const title=document.createElement('strong');title.textContent=value.title;const sub=document.createElement('small');sub.textContent=kinds[value.kind]+' · '+value.name+' · v'+value.version+' · '+(published?'Опубликовано':'Черновик');title.append(sub);row.append(title);
    const button=(text,fn)=>{const b=document.createElement('button');b.textContent=text;b.onclick=()=>Promise.resolve().then(fn).catch(e=>message(e.message));row.append(b);};
    button('Копировать',()=>copyDraft(value));
    if(published)button(value.kind==='analytic'?'Выполнить':'Применить',()=>applyVersion(value));else button('Предпросмотр',()=>selectDraft(value));
    $('definitions').append(row);
  }
  editors();groupMode();
}
$('definitionForm').onsubmit=async e=>{e.preventDefault();try{const draft=await api('/api/definitions/drafts',formDraft());await refresh();selectDraft(draft);message('Черновик сохранён. Проверьте предварительный расчёт.');}catch(e){message(e.message);}};
$('preview').onclick=async()=>{try{let plan={view:$('view').value,metrics:[$('previewMetric').value]};if(selected.kind==='analytic')plan=selected.call.plan;const result=await api('/api/definitions/drafts/'+selected.id+'/preview',{plan});previewId=result.id;showResult(result.data);$('publish').disabled=false;message('Предпросмотр сохранён. Можно опубликовать версию.');}catch(e){previewId=null;$('publish').disabled=true;message(e.message);}};
$('publish').onclick=async()=>{try{const version=await api('/api/definitions/drafts/'+selected.id+'/publish',{preview_id:previewId});await refresh();$('publish').disabled=true;message('Опубликована версия '+version.version+'. Примените её в списке, когда будете готовы изменить анализ.');}catch(e){message(e.message);}};
for(const id of ['view','previewMetric']) $(id).onchange=()=>{previewId=null;$('publish').disabled=true;$('previewResult').replaceChildren();};
$('kind').onchange=editors;$('template').onchange=templateHint;$('groupKind').onchange=groupMode;$('addBand').onclick=()=>addBand();
addBand();refresh().catch(e=>message(e.message));
