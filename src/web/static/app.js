'use strict';
const $ = id => document.getElementById(id);
const clone = value => structuredClone(value);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const titles = {rss:'RSS / RSSHub',github:'GitHub',reddit:'Reddit',telegram:'Telegram',twitter:'X / Twitter',hackernews:'Hacker News',bluesky:'Bluesky',openbb:'OpenBB',ossinsight:'OSS Insight（已退休）',gdelt:'GDELT',google_news:'Google News'};
const labels = {name:'名称',url:'RSS 地址（替换）',type:'GitHub 类型',username:'用户名',owner:'仓库所有者',repo:'仓库名',since:'趋势周期',language:'语言',spoken_language:'口语语言',category:'分类 category',profile:'处理 profile',content_extractor:'RSS 正文提取器',subreddit:'Subreddit',sort:'排序',time_filter:'时间范围',fetch_limit:'抓取数量',min_score:'平台最低分',channel:'频道',fetch_top_stories:'热门条数',users:'用户列表（每行一个）',keywords:'关键词列表（每行一个）'};
const numeric = new Set(['fetch_limit','min_score','fetch_top_stories']);
let base, draft, busy = false, serial = 0;
function el(tag, text, className) { const node = document.createElement(tag); if(text !== undefined) node.textContent = text; if(className) node.className = className; return node; }
function button(text, fn, cls) { const node = el('button', text, cls); node.type = 'button'; node.addEventListener('click', fn); return node; }
function status(text, kind='') { $('status').textContent = text; $('status').dataset.kind = kind; }
function changedFields(original, current) { const fields = {}; for (const [key, value] of Object.entries(current)) if(!same(value, original[key])) fields[key] = value; return fields; }
function operations() {
  if(!base) return [];
  const updates=[], deletes=[], adds=[];
  for(const [key, group] of Object.entries(draft.groups)) {
    const original = base.groups[key];
    const fields = changedFields(original.fields, group.fields);
    if(Object.keys(fields).length) updates.push({action:'update',target:key,fields});
    for(const row of group.rows) {
      if(row.id.startsWith('new:')) { if(!row.deleted) adds.push({action:'add',target:row.target,fields:row.fields}); continue; }
      const index = Number(row.id.slice(row.id.lastIndexOf(':')+1));
      if(row.deleted) deletes.push({action:'delete',target:row.target,index});
      else { const old = original.rows.find(item => item.id === row.id); const patch = changedFields(old.fields, row.fields); if(Object.keys(patch).length) updates.push({action:'update',target:row.target,index,fields:patch}); }
    }
  }
  deletes.sort((a,b) => a.target.localeCompare(b.target) || b.index-a.index);
  return [...updates,...deletes,...adds];
}
function updateStatus() { const count=operations().length; status(count ? `有未保存修改 · ${count} 项操作（不会自动保存）` : '没有未保存修改', count?'dirty':''); for(const id of ['save','undo','validate']) $(id).disabled = !count || busy; }
function mark(row) { if(row) {row.testMessage='草稿已改变，之前的测试结果已过期'; if(row.testNode) row.testNode.textContent=row.testMessage;} updateStatus(); applyFilter(); }
async function api(path, method='GET', data) {
  const options={method,headers:{}};
  if(data !== undefined) {options.headers={'Content-Type':'application/json','X-CSRF-Token':base.csrf_token};options.body=JSON.stringify(data);}
  const response=await fetch(path,options); const result=await response.json();
  if(!response.ok) throw new Error(result.error || `请求失败 (${response.status})`);
  return result;
}
function accept(view) { base=clone(view); draft=clone(view); render(); updateStatus(); }
async function load() {
  if(base && operations().length && !confirm('重新加载将丢弃当前草稿，继续吗？')) return;
  try { status('正在加载…'); accept(await api('/api/sources')); } catch(error) {status(`加载失败：${error.message}`,'error');}
}
function select(options, current, onChange) {
  const node=el('select'); for(const [value,text] of options) {const option=el('option',text);option.value=value;node.append(option);} node.value=current;node.addEventListener('change',()=>onChange(node.value));return node;
}
function field(key, obj, row) {
  const box=el('label',undefined,'field'); box.append(el('span',labels[key] || key));
  const value=obj[key]; const set=value=>{obj[key]=value;mark(row);};
  if(key==='profile') {
    const wrap=el('div');
    const mode=select([['default','默认 profile'],['auto','auto 自动分类'],['single','固定一个'],['candidates','候选列表（择一）']],Array.isArray(value)?'candidates':value==='auto'?'auto':value?'single':'default', val=>{if(val==='default') set(null);else if(val==='auto') set('auto');else if(val==='single') set(base.profiles[0].id);else set([base.profiles[0].id]); refresh();});
    const choices=el('div');
    function refresh() {choices.replaceChildren();const route=obj[key];if(mode.value==='single') choices.append(select(base.profiles.map(p=>[p.id,`${p.name} · ${p.id}`]),typeof route==='string'?route:base.profiles[0].id,set));if(mode.value==='candidates'){const list=el('select');list.multiple=true;for(const p of base.profiles){const option=el('option',`${p.name} · ${p.id}`);option.value=p.id;option.selected=Array.isArray(route)&&route.includes(p.id);list.append(option);}list.addEventListener('change',()=>set(Array.from(list.selectedOptions,p=>p.value)));choices.append(list,el('small','多选：桌面 Ctrl/⌘；候选是择一分类，不是重复分发'));}}
    refresh();wrap.append(mode,choices);box.append(wrap);return box;
  }
  let input;
  if(key==='content_extractor') input=select([['','不指定'],...base.extractors.map(name=>[name,name])],value||'',v=>set(v||null));
  else if(key==='type') input=select(['user_events','repo_releases','trending'].map(v=>[v,v]),value||'user_events',set);
  else if(key==='users'||key==='keywords') {input=el('textarea');input.rows=4;input.value=(value||[]).join('\n');input.addEventListener('input',()=>set(input.value.split('\n').map(v=>v.trim()).filter(Boolean)));}
  else {input=el('input');input.type=numeric.has(key)?'number':'text';input.value=value??'';if(key==='url'){input.autocomplete='off';input.placeholder=row?.url_note||'http://127.0.0.1:1200/…';}
    input.addEventListener('input',()=>{if(key==='url'&&!input.value&&row&&!row.id.startsWith('new:')){delete obj.url;mark(row);}else set(numeric.has(key)?(input.value===''?null:Number(input.value)):(input.value||(['name','url'].includes(key)?'':null)));});}
  input.setAttribute('aria-label',labels[key]||key);box.append(input);
  if(key==='url')box.append(el('small',row?.url_note||'不上传凭据；私有订阅请在服务端使用 ${ENV} 引用'));
  if(key==='category')box.append(el('small','分类独立于 profile，不修改摘要配额'));
  return box;
}
function toggle(obj, fallback, onChange) {const label=el('label',undefined,'enabled');const input=el('input');input.type='checkbox';input.checked=obj.enabled??fallback;label.append(input,el('span','启用'));input.addEventListener('change',()=>{obj.enabled=input.checked;onChange();});return label;}
function renderRow(row, group) {
  const card=el('article',undefined,'row');row.node=card;const header=el('div',undefined,'row-head');
  const title=row.fields.name||row.fields.subreddit||row.fields.username||row.fields.channel||row.fields.repo||row.fields.type||'新信源';
  header.append(el('strong',title));const controls=el('div',undefined,'actions');
  controls.append(toggle(row.fields,true,()=>{mark(row);render();}),el('span',row.fields.enabled===false?'已停用':group.fields.enabled===false?'随组停用':'已启用','badge'),button('删除',()=>{if(confirm(`从草稿删除「${title}」？保存后才生效。`)){row.deleted=true;mark(row);render();}},'danger'));header.append(controls);card.append(header);
  const details=el('details'); if(row.id.startsWith('new:')) details.open=true;details.append(el('summary',`编辑 · ${row.target}`));const fields=el('div',undefined,'fields');for(const key of row.editable)if(key!=='enabled')fields.append(field(key,row.fields,row));details.append(fields);card.append(details);
  if(row.target==='rss'){const test=el('div',row.testMessage||'未测试 · 仅允许本地 RSSHub 精确白名单','test-status');row.testNode=test;const testButton=button('测试这个草稿 feed',async()=>{testButton.disabled=true;test.textContent='测试中（不保存）…';try{const payload={base_revision:base.revision};if(row.fields.url)payload.url=row.fields.url;else if(!row.id.startsWith('new:'))payload.index=Number(row.id.split(':').pop());else throw new Error('请先填写草稿 RSS 地址');const result=await api('/api/sources/test','POST',payload);row.testMessage=`测试完成 · ${result.entries} 条 · ${result.elapsed_ms} ms。${result.message}`;test.textContent=row.testMessage;}catch(error){row.testMessage=`测试未通过：${error.message}`;test.textContent=row.testMessage;}finally{testButton.disabled=false;}});details.append(testButton,test);}
  return card;
}
function render() {
  const root=$('groups');root.replaceChildren();const filter=$('group-filter');const selected=filter.value;filter.replaceChildren(el('option','全部类型'));filter.firstChild.value='';
  for(const [key,group] of Object.entries(draft.groups)){
    const option=el('option',titles[key]||key);option.value=key;filter.append(option);
    const section=el('section',undefined,'group');group.node=section;const head=el('div',undefined,'group-head');head.append(el('h2',titles[key]||key));if(group.editable.includes('enabled'))head.append(toggle(group.fields, !['bluesky','ossinsight','openbb','gdelt','google_news','twitter'].includes(key),()=>{mark();render();}));section.append(head);
    if(group.readonly)section.append(el('p','能力：仅父开关；现有目标及未知字段只读保留。未提供网络测试。','empty'));
    else if(key==='twitter')section.append(el('p','X 用户和关键词是字符串列表，没有单项开关。关键词支持取决于运行模式；不会调用收费或 Cookie 后端。','empty'));
    else if(key==='telegram')section.append(el('p','Telegram 原开关保持不变，只有你显式切换才会修改。','empty'));
    const groupFields=el('div',undefined,'fields');for(const fieldName of group.editable)if(fieldName!=='enabled')groupFields.append(field(fieldName,group.fields));if(groupFields.childNodes.length)section.append(groupFields);
    for(const row of group.rows)if(!row.deleted)section.append(renderRow(row,group));
    const add=el('div',undefined,'add-row');for(const [target,fields]of Object.entries(base.schemas))if(target.split('.')[0]===key)add.append(button(`＋ 添加 ${target.split('.').pop()}`,()=>{const values={enabled:true};if(target==='github')values.type='user_events';group.rows.push({id:`new:${serial++}`,target,editable:fields,fields:values});mark();render();}));section.append(add);root.append(section);
  }
  filter.value=selected;$('capability').textContent=base.rss_test;applyFilter();
}
function applyFilter() {
  if(!draft)return;const query=$('search').value.trim().toLowerCase();const selected=$('group-filter').value;
  for(const [key,group]of Object.entries(draft.groups)){let matched=false;const groupMatch=(titles[key]||key).toLowerCase().includes(query)||key.includes(query);for(const row of group.rows){if(row.deleted||!row.node)continue;const show=groupMatch||JSON.stringify(row.fields).toLowerCase().includes(query);row.node.hidden=!show;matched ||= show;}group.node.hidden=Boolean(selected&&selected!==key)||(!groupMatch&&!matched&&!JSON.stringify(group.fields).toLowerCase().includes(query));}
}
async function submit(save) {
  const ops=operations();if(!ops.length||busy)return;busy=true;updateStatus();$('reload').disabled=true;$('groups').inert=true;status(save?'保存中… 请勿关闭页面':'正在校验草稿…');
  try{const result=await api(save?'/api/sources':'/api/sources/validate',save?'PUT':'POST',{base_revision:base.revision,operations:ops});if(save){accept(result);status('保存成功 · '+new Date(result.saved_at).toLocaleString()+'。仅影响后续启动或重新加载配置的任务。','success');}else status('草稿校验通过（未保存、未联网）','success');}catch(error){status(`${save?'保存':'校验'}失败：${error.message}。草稿仍保留。`,'error');}finally{busy=false;$('reload').disabled=false;$('groups').inert=false;for(const id of ['save','undo','validate'])$(id).disabled=!operations().length;}
}
$('search').addEventListener('input',applyFilter);$('group-filter').addEventListener('change',applyFilter);$('reload').addEventListener('click',load);$('save').addEventListener('click',()=>submit(true));$('validate').addEventListener('click',()=>submit(false));$('undo').addEventListener('click',()=>{if(confirm('撤销全部未保存修改？')){draft=clone(base);render();updateStatus();}});window.addEventListener('beforeunload',event=>{if(operations().length){event.preventDefault();event.returnValue='';}});load();
