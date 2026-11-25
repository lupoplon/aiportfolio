const $ = id => document.getElementById(id);
const titles = {applications:'Анкеты',loans:'Выдачи',monthly:'Срезы портфеля',overdue:'Просрочки',features:'Признаки',bki:'Признаки БКИ'};
const hints = {applications:'Ключ application_id',loans:'Ключ loan_id; связь application_id',monthly:'Ключ loan_id + snapshot_date; без DPD',overdue:'Клиент, кредит, начало, окончание; пустое окончание — продолжается',features:'Ключ application_id; необязательно',bki:'Ключ application_id; необязательно'};
let selected = null;
let busy = false;
function el(tag, text) {const n=document.createElement(tag); if(text!==undefined)n.textContent=text;return n;}
async function api(url, options={}) {const r=await fetch(url,options);const data=await r.json();if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:'Проверьте параметры запроса');return data;}
async function run(fn) {if(busy)return;busy=true;$('status').textContent='Выполняется…';document.querySelectorAll('button,input,select').forEach(n=>n.disabled=true);try{await fn();}catch(e){$('status').textContent=e.message;}finally{busy=false;await refresh().catch(e=>$('status').textContent=e.message);}}
async function refresh() {
 const data=await api('/api/preparation');
 if(!data.batches.some(b=>b.id===selected))selected=data.batches[0]?.id||null;
 $('batches').replaceChildren(...data.batches.map(b=>{const o=el('option',b.name);o.value=b.id;return o;}));
 $('batches').value=selected||'';
 $('batches').disabled=busy||!selected;
 $('batchName').disabled=busy;
 document.querySelector('#newBatch button').disabled=busy;
 const batch=data.batches.find(b=>b.id===selected);
 $('sources').replaceChildren();
 for(const [kind,title] of Object.entries(titles)){
  const card=el('div');card.className='prep-source';card.append(el('h3',title),el('p',hints[kind]));
  const current=batch?.sources[kind];card.append(el('small',current?'Загружено: '+current.rows+' строк · '+current.columns.length+' полей':'Не загружен'));
  const input=el('input');input.type='file';input.accept='.csv';input.setAttribute('aria-label','Загрузить '+title);input.disabled=busy||!selected;
  input.onchange=()=>{const file=input.files[0];if(file)run(async()=>{await api('/api/preparation/batches/'+selected+'/sources/'+kind,{method:'PUT',headers:{'Content-Type':'text/csv'},body:file});$('status').textContent=title+': файл сохранён. Соберите витрину.';});};
  const remove=el('button','Убрать из набора');remove.disabled=busy||!current;remove.onclick=()=>run(async()=>{await api('/api/preparation/batches/'+selected+'/sources/'+kind,{method:'DELETE'});$('status').textContent='Источник убран. Прежние сборки сохранены.';});
  card.append(input,remove);$('sources').append(card);
 }
 $('build').disabled=busy||!['applications','loans','monthly','overdue'].every(k=>batch?.sources[k]);
 $('builds').replaceChildren();
 for(const build of batch?.builds||[]){
  const n=el('div');n.className='prep-result';const report=build.report;
  const current=Object.keys(batch.sources).length===Object.keys(build.sources).length&&Object.entries(build.sources).every(([k,v])=>batch.sources[k]?.id===v);
  n.append(el('h3','Сборка на '+report.coverage),el('p',report.counts.loans+' кредитов · '+report.counts.applications+' анкет · '+report.counts.monthly+' наблюдений'));
  if(!current)n.append(el('p','Исходники изменены. Эта сборка сохранена; для новых данных соберите витрину заново.'));
  const info=el('ul');for(const [k,v] of Object.entries(report.duplicates))if(v)info.append(el('li',titles[k]+': одинаковых повторов убрано '+v));
  for(const [k,v] of Object.entries(report.joins))if(report.sources[k])info.append(el('li',titles[k]+': без признаков '+v.unmatched_applications+' анкет'));
  if(report.overdue)info.append(el('li','Просрочки: '+report.overdue.episode_count+' периодов, '+report.overdue.open_episodes+' открытых. Начало и окончание включаются в расчёт.'));
  if(report.unregistered_features.length)info.append(el('li','Дополнительные колонки в витрине (пока не зарегистрированы для фильтров приложения): '+report.unregistered_features.join(', ')));
  for(const warning of report.warnings)info.append(el('li',warning.replace(/^(features|bki):/,(_,k)=>titles[k]+':')));n.append(info);
  for(const [file,title] of [['mart.csv','Скачать витрину CSV']]){const a=el('a',title);a.href='/api/preparation/builds/'+build.id+'/'+file;n.append(a);}
  const publish=el('button','Передать в анализ и обновить мониторинги');publish.disabled=busy||!current;publish.onclick=()=>run(async()=>{const result=await api('/api/preparation/builds/'+build.id+'/publish',{method:'POST'});$('status').textContent='Данные переданы в анализ. Покрытие: '+result.coverage+'.';});n.append(publish);$('builds').append(n);
 }
}
$('newBatch').onsubmit=e=>{e.preventDefault();run(async()=>{const b=await api('/api/preparation/batches',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('batchName').value})});selected=b.id;$('status').textContent='Набор создан. Загрузите части.';});};
$('batches').onchange=e=>{selected=e.target.value;refresh().catch(e=>$('status').textContent=e.message);};
$('build').onclick=()=>run(async()=>{await api('/api/preparation/batches/'+selected+'/build',{method:'POST'});$('status').textContent='Витрина собрана. Проверьте результат перед передачей в анализ.';});
refresh().catch(e=>$('status').textContent=e.message);
