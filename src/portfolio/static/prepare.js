const $ = id => document.getElementById(id);
const titles = {applications:'Заявки и выдачи',loans:'Кредитные факты',monthly:'Срезы портфеля',overdue:'Просрочки',features:'Признаки',bki:'Признаки БКИ'};
const hints = {applications:'Одна строка на заявку. При decision=2 заполнены кредитные поля; иначе они пустые',loans:'Ключ loan_id; связь application_id',monthly:'Ключ loan_id + snapshot_date; DPD необязателен, итог — максимум двух источников',overdue:'Клиент, кредит, начало, окончание; пустое окончание — продолжается',features:'Ключ application_id; необязательно',bki:'Ключ application_id; необязательно'};
let selected = null;
let busy = false;
let columnDraft = [];
let columnInitial = new Map();
function el(tag, text) {const n=document.createElement(tag); if(text!==undefined)n.textContent=text;return n;}
async function api(url, options={}) {const r=await fetch(url,options);const data=await r.json();if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:'Проверьте параметры запроса');return data;}
async function createBatch(name = '') {
 const batch = await api('/api/preparation/batches', {
  method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name:name.trim()}),
 });
 selected = batch.id;
 return batch;
}
async function run(fn) {
 if(busy)return;
 const previous=[...document.querySelectorAll('button,input,select')].map(n=>[n,n.disabled]);
 busy=true;document.querySelector('.prep-main').setAttribute('aria-busy','true');
 $('status').textContent='Выполняется…';previous.forEach(([n])=>n.disabled=true);
 try{await fn();}catch(e){$('status').textContent=e.message;}
 finally{
  busy=false;document.querySelector('.prep-main').setAttribute('aria-busy','false');
  previous.forEach(([n,disabled])=>{if(n.isConnected)n.disabled=disabled;});
  await refresh().catch(e=>$('status').textContent='Не удалось обновить страницу: '+e.message+'. Обновите страницу, чтобы проверить результат операции.');
 }
}
async function refresh() {
 const data=await api('/api/preparation');
 const demoDates=data.demo_dates||[];
 const demoChoice=$('demoDate');
 const previousDate=demoChoice.value;
 demoChoice.replaceChildren(...demoDates.map(date=>{
  const option=el('option',date.split('-').reverse().join('.'));
  option.value=date;
  return option;
 }));
 if(demoDates.includes(previousDate))demoChoice.value=previousDate;
 $('serverDemo').hidden=!demoDates.length;
 demoChoice.disabled=busy;
 $('loadDemo').disabled=busy||!demoDates.length;
 if(!data.batches.some(b=>b.id===selected))selected=data.batches[0]?.id||null;
 $('batches').replaceChildren(...data.batches.map(b=>{const o=el('option',b.name);o.value=b.id;return o;}));
 if(!selected)$('batches').append(el('option','Нет наборов'));
 if(selected)$('batches').value=selected;
 $('batches').disabled=busy||!selected;
 $('batchName').disabled=busy;
 document.querySelector('#newBatch button').disabled=busy;
 const batch=data.batches.find(b=>b.id===selected);
 $('deleteBatch').disabled=busy||!batch;
 $('deleteBatch').onclick=()=>{if(!batch||!confirm('Удалить набор «'+batch.name+'» из загрузки? Опубликованные снимки, результаты и мониторинги сохранятся.'))return;run(async()=>{await api('/api/preparation/batches/'+batch.id,{method:'DELETE'});$('status').textContent='Набор удалён.';});};
 $('publishBuild').disabled=true;
 $('publishBuild').onclick=null;
 $('publishHint').textContent='Сначала соберите витрину из текущих файлов и настроек.';
 if(!batch && !$('status').textContent)$('status').textContent='Выберите первый файл. Набор создастся автоматически.';
 $('sources').replaceChildren();
 const optional=el('details');optional.style.gridColumn='1 / -1';optional.append(el('summary','Признаки отдельными файлами — необязательно'));optional.open=Boolean(batch?.sources.features||batch?.sources.bki);
 const optionalCards=el('div');optionalCards.className='prep-sources';optionalCards.style.marginTop='14px';optional.append(optionalCards);
 for(const [kind,title] of Object.entries(data.sources)){
  const card=el('div');card.className='prep-source';card.append(el('h3',title),el('p',hints[kind]));
  const current=batch?.sources[kind];card.append(el('small',current?'Загружено: '+current.rows+' строк · '+current.columns.length+' полей':'Не загружен'));
  const input=el('input');input.type='file';input.accept='.csv,.xlsx,.parquet';input.setAttribute('aria-label','Загрузить '+title);input.disabled=busy;
  const sheetChoice=el('select');sheetChoice.hidden=true;sheetChoice.setAttribute('aria-label','Лист Excel: '+title);
  const stageFile=(file,format,sheet)=>run(async()=>{
   let bid = selected;
   if (!bid) {
    bid = (await createBatch($('batchName').value)).id;
    $('batchName').value='';
   }
   await api('/api/preparation/batches/'+bid+'/sources/'+kind+'?'+new URLSearchParams({format,...(sheet?{sheet}:{})}),{method:'PUT',body:file});
   $('status').textContent=title+': файл сохранён. Соберите витрину.';
  });
  input.onchange=async()=>{const file=input.files[0];if(!file)return;const format=file.name.split('.').pop().toLowerCase();
   sheetChoice.hidden=true;
   try{if(format==='xlsx'){const data=await api('/api/preparation/workbook-sheets',{method:'POST',body:file});if(!input.isConnected)return;if(data.sheets.length>1){sheetChoice.replaceChildren(el('option','Выберите лист'),...data.sheets.map(name=>{const option=el('option',name);option.value=name;return option;}));sheetChoice.firstChild.value='';sheetChoice.hidden=false;sheetChoice.onchange=()=>{if(sheetChoice.value)stageFile(file,format,sheetChoice.value);};$('status').textContent='Выберите лист Excel для «'+title+'».';return;}}await stageFile(file,format);}catch(e){$('status').textContent=e.message;}
  };
  const remove=el('button','Убрать из набора');remove.disabled=busy||!current;remove.onclick=()=>run(async()=>{await api('/api/preparation/batches/'+selected+'/sources/'+kind,{method:'DELETE'});$('status').textContent='Источник убран. Прежние сборки сохранены.';});
  card.append(input,sheetChoice,remove);(kind==='features'||kind==='bki'?optionalCards:$('sources')).append(card);
 }
 $('sources').append(optional);
 $('build').disabled=busy||!['applications','monthly','overdue'].every(k=>batch?.sources[k]);
 $('builds').replaceChildren();
 for(const build of batch?.builds||[]){
  const n=el('div');n.className='prep-result';const report=build.report;
  const sameSources=Object.keys(batch.sources).length===Object.keys(build.sources).length&&Object.entries(build.sources).every(([k,v])=>batch.sources[k]?.id===v);
  const sameColumns=(report.column_config_version??null)===(batch.column_version??null);
  const current=sameSources&&sameColumns;
  const blockedReason=!sameSources?'Исходники изменены. Соберите витрину заново.':!sameColumns?'Настройки колонок изменены. Соберите витрину заново.':'';
  n.append(el('h3',(current?'Текущая сборка на ':'Предыдущая сборка на ')+report.coverage),el('p',report.counts.loans+' кредитов · '+report.counts.applications+' анкет · '+report.counts.monthly+' наблюдений'));
  if(report.quality?.status==='PARTIAL')n.append(el('p','Часть основных данных исключена или неизвестна. Расчёт относится к очищенной базе; снижение показателя не считается восстановлением риска.'));
  if(!current)n.append(el('p',blockedReason));
  const info=el('ul');for(const [k,v] of Object.entries(report.duplicates))if(v)info.append(el('li',titles[k]+': повторов обработано '+v));
  for(const [k,v] of Object.entries(report.joins))if(report.sources[k])info.append(el('li',titles[k]+': без признаков '+v.unmatched_applications+' анкет'));
  if(report.overdue)info.append(el('li','Просрочки: '+report.overdue.episode_count+' периодов, '+report.overdue.open_episodes+' открытых. Начало и окончание включаются в расчёт.'));
  if(report.unregistered_features.length)info.append(el('li','Дополнительные колонки в витрине (пока не зарегистрированы для фильтров приложения): '+report.unregistered_features.join(', ')));
  for(const warning of report.warnings)info.append(el('li',warning.replace(/^(features|bki):/,(_,k)=>titles[k]+':')));n.append(info);
  const sourceTable=el('table');
  const head=el('tr');for(const text of ['Источник','Входных строк','В сборке'])head.append(el('th',text));sourceTable.append(head);
  for(const [kind,source] of Object.entries(report.sources)){const row=el('tr');for(const text of [titles[kind],source.input_rows??source.rows,source.retained_rows??source.rows])row.append(el('td',text));sourceTable.append(row);}n.append(sourceTable);
  if(report.issue_count){const details=el('details');details.append(el('summary','Проблемы в данных: '+report.issue_count));
   const labels={DUPLICATE_CONFLICT:'Конфликтующие дубли',DUPLICATE_IDENTICAL:'Одинаковые повторы',DUPLICATE_MAX_DPD:'Выбрана строка с максимальным DPD',TARGET_INVALID:'Некорректный таргет',TYPE_CONFLICT:'Некорректный тип',VALUE_INVALID:'Некорректное значение',JOIN_MISSING:'Нет связанного объекта',FUTURE_FEATURE:'Признак получен после заявки',UNKNOWN_OVERDUE:'Неизвестен таргет из журнала',OVERLAPPING_INTERVALS:'Пересекающиеся периоды',MISSING_OBSERVATION:'Отсутствует ожидаемый срез'};
   for(const item of report.issues||[]){const action={NULL:'заменено пропуском',EXCLUDE:'исключено',COLLAPSE:'повтор обработан',UNKNOWN:'таргет неизвестен'}[item.action]||item.action;details.append(el('p',(titles[item.source]||item.source)+' · строка '+(item.row??'не передана')+' · '+(item.field||'ключ')+': '+(labels[item.reason]||item.reason)+' — '+action));}if(report.issue_count>(report.issues||[]).length)details.append(el('p','Показаны первые '+report.issues.length+' записей. Уточните настройки колонок и пересоберите данные при необходимости.'));n.append(details);
  }
  if(current && !$('publishBuild').onclick){
   $('publishBuild').disabled=busy;
   $('publishHint').textContent='';
   $('publishBuild').onclick=()=>run(async()=>{
    const endpoint='/api/preparation/builds/'+build.id;
    $('status').textContent='Публикуем снимок данных…';
    let publishing=true;
    const timer=setInterval(async()=>{
      try {
        const progress=await api(endpoint+'/progress');
        if(publishing && progress.stage==='monitoring') $('status').textContent='Снимок опубликован. Обновляем мониторинги…';
      } catch { /* The publication request reports failures. */ }
    },750);
    try {
      const result=await api(endpoint+'/publish',{method:'POST'});
      $('status').textContent=(result.already_published?'Эта сборка уже в анализе.':'Данные переданы в анализ. Мониторинги обновлены.')+' Покрытие: '+result.coverage+'.';
    } finally { publishing=false;clearInterval(timer); }
   });
  }
  $('builds').append(n);
 }
 await renderColumns(batch);
}
$('loadDemo').onclick=()=>run(async()=>{
 const date=$('demoDate').value;
 const batch=await api('/api/preparation/demo/'+encodeURIComponent(date),{method:'POST'});
 selected=batch.id;
 $('status').textContent='Набор «'+batch.name+'» загружен с сервера. Соберите витрину.';
});
$('newBatch').onsubmit=e=>{
 e.preventDefault();
 run(async()=>{
  const batch=await createBatch($('batchName').value);
  $('batchName').value='';
  $('status').textContent='Набор «'+batch.name+'» создан. Загрузите файлы.';
 });
};
$('batches').onchange=e=>{selected=e.target.value;refresh().catch(e=>$('status').textContent=e.message);};
$('build').onclick=()=>run(async()=>{$('status').textContent='Собираем витрину и проверяем данные…';await api('/api/preparation/batches/'+selected+'/build',{method:'POST'});$('status').textContent='Витрина собрана. Проверьте результат перед передачей в анализ.';});
refresh().catch(e=>$('status').textContent=e.message);

async function renderColumns(batch) {
 const table=$('columns');table.replaceChildren();columnDraft=[];columnInitial=new Map();
 $('saveColumns').disabled=busy||!batch||!Object.keys(batch.sources).length;
 if(!batch){$('columnStatus').textContent='Создайте набор и загрузите файлы.';return;}
 const profile=await api('/api/preparation/batches/'+batch.id+'/columns');
 $('columnStatus').textContent=profile.version?'Настройки закреплены версией. Изменения требуют новой сборки.':'Типы предложены по данным. Проверьте смысл и единицы перед сохранением.';
 const header=el('tr');for(const label of ['Источник / поле','Наличие','Роль','Тип','Название','Единицы','Использовать в анализе'])header.append(el('th',label));table.append(header);
 const unitTitles={'':'Авто',number:'Число',ratio:'Доля',RUB:'Рубли',date:'Дата',category:'Категория'};
 for(const item of profile.columns){
  const setting=Object.fromEntries(['source','field','dtype','role','analytical_enabled','discovery_enabled','title','unit'].map(k=>[k,item[k]??null]));columnDraft.push(setting);columnInitial.set(item.source+"/"+item.field,JSON.stringify(setting));
  const row=el('tr'),name=el('td');name.append(el('strong',titles[item.source]+' · '+item.field),el('small',item.role?'Роль: '+item.role:item.logical_name));if(Object.keys(item.value_labels||{}).length)name.append(el('small',Object.entries(item.value_labels).map(([code,title])=>code+' — '+title).join('; ')));row.append(name,el('td',item.present?'Пропуски: '+item.missing_count+' / '+item.row_count:'Нет в снимке'));
  const role=el('select');role.setAttribute('aria-label','Роль '+item.source+'.'+item.field);
  const automatic=el('option','По имени / признак');automatic.value='';role.append(automatic);
  for(const [key,spec] of Object.entries(profile.roles?.[item.source]||{})){const o=el('option',spec.title+' ('+key+')');o.value=key;role.append(o);}role.value=item.role||'';role.disabled=busy;
  const roleCell=el('td');roleCell.append(role);row.append(roleCell);
  const locked=busy||item.protected||item.role!==null;
  const type=el('select');type.setAttribute('aria-label','Тип '+item.source+'.'+item.field);for(const value of ['TEXT','INTEGER','REAL','MONEY','DATE']){const o=el('option',value);o.value=value;type.append(o);}type.value=item.dtype;type.disabled=locked;type.onchange=()=>setting.dtype=type.value;
  const title=el('input');title.value=item.title;title.maxLength=100;title.setAttribute('aria-label','Название '+item.source+'.'+item.field);title.disabled=locked;title.oninput=()=>setting.title=title.value;
  const unit=el('select');unit.setAttribute('aria-label','Единицы '+item.source+'.'+item.field);for(const [value,label] of Object.entries(unitTitles)){const o=el('option',label);o.value=value;unit.append(o);}unit.value=item.unit||'';unit.disabled=locked;unit.onchange=()=>setting.unit=unit.value||null;
  const enabled=el('input');enabled.type='checkbox';enabled.checked=item.analytical_enabled;enabled.disabled=locked;enabled.setAttribute('aria-label','Использовать в анализе '+item.source+'.'+item.field);
  enabled.onchange=()=>{setting.analytical_enabled=enabled.checked;setting.discovery_enabled=enabled.checked;};
  role.onchange=()=>{setting.role=role.value||null;const spec=profile.roles?.[item.source]?.[role.value];
   if(spec){setting.dtype=spec.dtype;type.value=spec.dtype;setting.unit=null;unit.value='';if(spec.protected){setting.analytical_enabled=false;enabled.checked=false;setting.discovery_enabled=false;}}
   const mapped=busy||item.protected||Boolean(spec);type.disabled=mapped;title.disabled=mapped;unit.disabled=mapped;enabled.disabled=mapped;
  };
  for(const control of [type,title,unit,enabled]){const cell=el('td');cell.append(control);row.append(cell);}table.append(row);
 }
}
$('saveColumns').onclick=()=>run(async()=>{await api('/api/preparation/batches/'+selected+'/columns',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({columns:columnDraft.filter(item=>JSON.stringify(item)!==columnInitial.get(item.source+"/"+item.field))})});$('status').textContent='Настройки сохранены новой версией. Соберите витрину, проверьте отчёт и передайте в анализ.';});
