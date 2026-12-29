(()=>{const $=id=>document.getElementById(id);let selected=null,groups=[];
const featureDefaults = {image: true, gacha: true, voice: true, wallet: false, bond: false, judge: false};
const featureKeys = Object.keys(featureDefaults);
const featureEnabled = (config, key) => config.features?.[key] ?? featureDefaults[key];
async function api(path,method='GET',body,rev){const headers={'X-Admin-Write':'1'};if(body!==undefined)headers['Content-Type']='application/json';if(rev!==undefined)headers['If-Match']=String(rev);const r=await fetch('/api/groups'+path,{method,headers,body:body===undefined?undefined:JSON.stringify(body)});const data=await r.json();if(!r.ok)throw Error(r.status===409?'配置已被修改，请点击刷新，检查后重新提交。':typeof data.detail==='string'?data.detail:JSON.stringify(data.detail));return data;}
async function guard(fn){try{$('group-status').textContent='处理中…';await fn();$('group-status').textContent='已完成';}catch(e){$('group-status').textContent=e.message;}}
function list(){const q=$('group-search').value.toLowerCase();$('group-list').replaceChildren();for(const g of groups){if(!JSON.stringify([g.config.memo,g.group_id,g.platform,g.bot_id]).toLowerCase().includes(q))continue;const b=document.createElement('button');b.className='btn';b.style='display:block;width:100%;text-align:left;margin:8px 0';b.textContent=(g.config.memo||g.group_id)+' · '+g.platform+' · '+g.config.persona+' · '+g.config.status;b.onclick=()=>guard(()=>select(g.gid));$('group-list').append(b);}}
async function load(){groups=await api('');list();const legacy=await api('/legacy');$('legacy-groups').replaceChildren();for(const item of legacy){const box=document.createElement('p');box.textContent=item.source+' / '+item.entry.group+' / '+JSON.stringify(item.entry.value)+' / '+item.status;if(item.status==='pending'){for(const action of ['apply','ignore']){const b=document.createElement('button');b.className='btn';b.textContent=action==='apply'?'迁入当前选择群':'忽略';b.onclick=()=>guard(async()=>{if(action==='apply'&&!selected)throw Error('请先选择目标群');if(!confirm(action==='apply'?'确认旧记录属于当前机器人及群？已有配置不会覆盖。':'确认忽略此记录？'))return;await api('/legacy/'+item.id,'POST',{action,gid:selected?.gid,config_revision:selected?.config_revision});await load();if(selected)await select(selected.gid);});box.append(b);}}$('legacy-groups').append(box);}}
async function select(gid){$('growth-form').hidden=true;$('growth-status').textContent='';selected=await api('/'+gid);groupNotices.load(selected);$('judge-monitor-link').href='/judge-monitor?group='+encodeURIComponent(gid);$('image-log-link').href='/image-logs?group='+encodeURIComponent(gid);$('profile-review-link').href='/profile-reviews?group='+encodeURIComponent(gid);const c=selected.config;$('group-title').textContent=c.memo||selected.group_id;$('group-platform').textContent=selected.platform+' / bot '+selected.bot_id+' / '+selected.group_id+'；状态 '+c.status+'；平台全量事件 '+c.platform_full_events+'；最近全量观测 '+(c.last_full_event_at?new Date(c.last_full_event_at*1000).toLocaleString():'尚未观测')+'；配置版本 '+selected.config_revision+(selected.invalid_persona?'；人格无效，运行时回落assistant':'');$('group-form').hidden=$('group-detail').hidden=false;for(const k of ['memo','persona','mode','quiet','cooldown','auto_daily_cap','follow_seconds','follow_limit'])$(k).value=c[k];for(const k of ['receive_all','proactive_stickers'])$(k).checked=c[k];for(const k of featureKeys)$(k).checked=featureEnabled(c,k);$('history').value='';$('story_progress').value=JSON.stringify(c.story_progress||{},null,2);$('memory-list').replaceChildren();for(const text of selected.memory){const li=document.createElement('li');li.textContent=text;$('memory-list').append(li);}$('group-facts').replaceChildren();for(const f of selected.facts){const line=document.createElement('p');line.textContent=f.id+' / '+f.event+' / '+f.visibility;const b=document.createElement('button');b.className='btn';b.textContent='删除本群来源事实';b.onclick=()=>guard(async()=>{if(confirm('确认撤销这条本群来源事实？'))await write('/facts/'+f.id,{confirm:'删除'});});line.append(b);$('group-facts').append(line);}$('group-deliveries').textContent=JSON.stringify(await api('/'+gid+'/deliveries'),null,2);await loadGrowth(gid);}
async function write(suffix,body,method='POST'){if(!selected)throw Error('请先选择群');const id=selected.gid;await api('/'+id+suffix,method,body,selected.config_revision);await select(id);await load();}
$('group-form').onsubmit=e=>{e.preventDefault();guard(async()=>{const patch=groupNotices.changes(selected.config);for(const k of ["cooldown","auto_daily_cap","follow_seconds","follow_limit"])if(Number($(k).value)!==selected.config[k])patch[k]=Number($(k).value);for(const k of ['memo','persona','mode','quiet'])if($(k).value!==selected.config[k])patch[k]=$(k).value;for(const k of ['receive_all','proactive_stickers'])if($(k).checked!==selected.config[k])patch[k]=$(k).checked;const features={};for(const k of featureKeys)if($(k).checked!==featureEnabled(selected.config,k))features[k]=$(k).checked;if(Object.keys(features).length)patch.features=features;const progress=JSON.parse($('story_progress').value);if(JSON.stringify(progress)!==JSON.stringify(selected.config.story_progress||{}))patch.story_progress=progress;if(patch.persona){if(!$('history').value)throw Error('请选择切换人格时保留还是清空历史');patch.history=$('history').value;if(patch.history==='clear'&&!confirm('确认切换人格并清空群对话历史？'))return;}await write('/config',patch,'PUT');});};
$('reload-groups').onclick=()=>guard(async()=>{await load();if(selected)await select(selected.gid);});$('group-search').oninput=list;
$('add-memory').onclick=()=>guard(async()=>{await write('/memory',{text:$('new-memory').value});$('new-memory').value='';});$('clear-memory').onclick=()=>guard(async()=>{if(confirm('确认清空公共记忆？'))await write('/memory',{clear:true,confirm:'清空'});});
$('reset-group').onclick=()=>guard(async()=>{if(confirm('确认重置群历史、切换提示及待确认操作？'))await write('/reset',{confirm:'重置'});});$('clear-group').onclick=()=>guard(async()=>{if(confirm('确认清除群历史、公共记忆和本群来源事实？'))await write('/reset',{clear:true,confirm:'清除数据'});});
let growthSettings = null;
let growthGlobal = null;

function updateGrowthIncome() {
 const rows = Array.from($('growth-milestones').children);
 const total = Number($('growth-checkin').value) + Number($('growth-first').value)
      + rows.reduce((sum, row) => sum + Number(row.querySelector('[name="reward"]').value), 0);
 $('growth-income').textContent = '表单规则每日最多可获得 ' + total + ' 群币';
}

function appendMilestone(threshold = '', reward = '') {
 const rows = $('growth-milestones');
 if (rows.children.length >= 32) return;
 const row = document.createElement('div');
 row.className = 'row';
 for (const [name, title, value, min] of [
  ['threshold', '有效互动次数', threshold, 2],
  ['reward', '奖励群币', reward, 0],
 ]) {
  const label = document.createElement('label');
  label.textContent = title;
  const input = document.createElement('input');
  Object.assign(input, {name, type: 'number', min, max: 100000, required: true, value});
  label.append(input);
  row.append(label);
 }
 const remove = document.createElement('button');
 Object.assign(remove, {type: 'button', className: 'btn', textContent: '删除里程碑'});
 remove.onclick = () => {row.remove(); updateGrowthIncome();};
 row.append(remove);
 rows.append(row);
 updateGrowthIncome();
}

function fillGrowth(rewards, prices, limits) {
 $('growth-checkin').value = rewards.checkin;
 $('growth-first').value = rewards.first;
 $('growth-image-price').value = prices.image;
 $('growth-member-limit').value = limits.member_daily ?? '';
 $('growth-group-limit').value = limits.group_daily ?? '';
 $('growth-milestones').replaceChildren();
 for (const [threshold, reward] of rewards.milestones) appendMilestone(threshold, reward);
 const fields = $('growth-draw-prices');
 fields.replaceChildren();
 for (const [pool, price] of Object.entries(prices.draw)) {
  const label = document.createElement('label');
  label.textContent = pool + '单抽价格';
  const input = document.createElement('input');
  Object.assign(input, {name: pool, type: 'number', min: 1, max: 100000, required: true, value: price});
  label.append(input);
  fields.append(label);
 }
 updateGrowthIncome();
}

function describeGrowth(data) {
 const max = Math.min(data.global_limits.account_daily, data.limits.member_daily ?? Infinity, data.limits.group_daily ?? Infinity);
 const groupLimit = data.limits.group_daily === null ? '无额外上限' : data.limits.group_daily + ' 次';
 $('growth-effective').textContent = '当前规则每日最多可获得 ' + data.daily_reward_max + ' 群币。'
     + (data.scheduled ? ' 已安排于 ' + data.scheduled.day + ' 00:00 切换奖励。' : '');
 $('growth-usage').textContent = '当前每名成员本群有效上限 ' + max + ' 次，受该账号的跨群用量及全群限额约束。'
     + ' 本群今天已使用或预留 ' + data.used_today + ' 次，全群每日限额 ' + groupLimit + '。';
}

async function loadGrowth(gid) {
 const data = await api('/' + gid + '/growth');
 if (selected?.gid !== gid) return;
 growthSettings = {gid, data};
 fillGrowth(data.scheduled?.rewards ?? data.rewards, data.prices, data.limits);
 describeGrowth(data);
 $('growth-form').hidden = false;
}

$('growth-add-milestone').onclick = () => appendMilestone();
$('growth-form').addEventListener('input', updateGrowthIncome);
$('growth-defaults').onclick = () => {
 if (!growthSettings) return;
 const {rewards, prices, limits} = growthSettings.data.defaults;
 fillGrowth(rewards, prices, limits);
 $('growth-status').textContent = '已填入默认值，保存后生效。';
};
$('growth-form').onsubmit = async event => {
 event.preventDefault();
 if (!growthSettings || selected?.gid !== growthSettings.gid) return;
 const {gid, data} = growthSettings;
 const int = id => Number($(id).value);
 const optional = id => $(id).value === '' ? null : int(id);
 const milestones = Array.from($('growth-milestones').children, row => [
  Number(row.querySelector('[name="threshold"]').value),
  Number(row.querySelector('[name="reward"]').value),
 ]);
 const patch = {
  rewards: {checkin: int('growth-checkin'), first: int('growth-first'), milestones},
  prices: {image: int('growth-image-price'), draw: Object.fromEntries(
   Array.from($('growth-draw-prices').querySelectorAll('input'), input => [input.name, Number(input.value)])
  )},
  limits: {member_daily: optional('growth-member-limit'), group_daily: optional('growth-group-limit')},
 };
 $('growth-status').textContent = '正在保存…';
 try {
  const updated = await api('/' + gid + '/growth', 'PUT', patch, data.revision);
  if (selected?.gid !== gid) return;
  growthSettings = {gid, data: updated};
  selected.config_revision = updated.revision;
  $('group-platform').textContent = $('group-platform').textContent.replace(/配置版本 \d+/, '配置版本 ' + updated.revision);
  fillGrowth(updated.scheduled?.rewards ?? updated.rewards, updated.prices, updated.limits);
  describeGrowth(updated);
  $('growth-status').textContent = '已保存';
 } catch (error) {
  if (selected?.gid === gid) $('growth-status').textContent = error.message;
 }
};

async function loadGrowthGlobal() {
 growthGlobal = await api('/growth-limits');
 $('growth-account-limit').value = growthGlobal.values.account_daily;
 $('growth-concurrency').value = growthGlobal.values.concurrency;
}
$('growth-global-form').onsubmit = async event => {
 event.preventDefault();
 if (growthGlobal === null) return;
 try {
  const values = {account_daily: Number($('growth-account-limit').value),
                  concurrency: Number($('growth-concurrency').value)};
  growthGlobal = await api('/growth-limits', 'PUT', values, growthGlobal.revision);
  if (growthSettings) {
   growthSettings.data.global_limits = growthGlobal.values;
   describeGrowth(growthSettings.data);
  }
  $('growth-global-status').textContent = '已保存';
 } catch (error) {
  $('growth-global-status').textContent = error.message;
 }
};
$('growth-global-refresh').onclick = () => loadGrowthGlobal().catch(error => {
 $('growth-global-status').textContent = error.message;
});
loadGrowthGlobal().catch(error => {$('growth-global-status').textContent = error.message;});

let quotaRevision;
async function loadQuotas(){
 const d=await api('/quotas');quotaRevision=d.revision;const fields=$('quota-fields');fields.replaceChildren();
 for(const [key,[title,,min,max]] of Object.entries(d.fields)){
  const label=document.createElement('label'),input=document.createElement('input');
  label.textContent=title;Object.assign(input,{name:key,type:'number',min,max,required:true,value:d.values[key]});label.append(input);fields.append(label);
 }
}
$('quota-form').onsubmit=async e=>{e.preventDefault();try{
 const values=Object.fromEntries([...new FormData(e.target)].map(([k,v])=>[k,Number(v)]));
 await api('/quotas','PUT',values,quotaRevision);await loadQuotas();$('quota-status').textContent='已保存';
}catch(err){$('quota-status').textContent=err.message;}};
$('quota-refresh').onclick=()=>loadQuotas().catch(e=>$('quota-status').textContent=e.message);
loadQuotas().catch(e=>$('quota-status').textContent=e.message);
guard(async()=>{const c=await api('/catalog');for(const p of c.personas){const o=document.createElement('option');o.value=p.key;o.textContent=p.display_name||p.key;$('persona').append(o);}$('kb-list').textContent='可用知识库：'+c.knowledge_bases.join('、');$('command-help').textContent=c.commands.map(x=>x.name+' '+x.usage+' ['+x.who+']').join('\n');await load();});})();
