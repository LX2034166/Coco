/* 与电脑端共用状态；只展示已保存资料，不在页面触发额外的模型推理。 */
'use strict';
(() => {
  let data = null, dirty = false, loading = false;
  const drafts = new Map();
  const labels = {active:'已生效',pending:'待确认',review:'待复核',archived:'已停用',rejected:'已拒绝'};
  const taskLabels = {running:'进行中',completed:'已完成',partial:'部分完成',failed:'未完成',cancelled:'已中断',interrupted:'意外中断'};
  const form = $('growth-options');
  const node = (tag, text, cls) => { const el = document.createElement(tag); if (text != null) el.textContent = text; if (cls) el.className = cls; return el; };
  const when = value => value ? new Date(typeof value === 'number' ? value * 1000 : value).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}) : '—';

  function records() {
    const box = $('inner-records'); box.replaceChildren();
    const group = (title, lines) => {
      box.append(node('h3', title));
      if (!lines.length) box.append(node('p','暂时没有记录。','footnote'));
      for (const text of lines) box.append(node('p',text));
    };
    group('真实任务', (data.tasks || []).map(r => (taskLabels[r.state] || '待核对') + ' · ' + r.title));
    group('仍在延续的待办', (data.reminders || []).map(r => r.title + (r.due_at ? ' · ' + when(r.due_at) : '')));
    group('相处记忆', [data.shared_memory || '尚无可展示的每日相处记忆。']);
    group('主动联系记录', (data.proactive || []).map(r => when(r.at) + ' · ' + r.text));
    group('今天真实说过的话 · 当前会话节选', (data.said_today || []).map(r => r.text));
    group('数据来源', data.sources || []);
    group('尚未接入', data.missing || []);
  }

  async function action(name, payload) {
    await api('action', {action:name,...payload});
    if (payload?.id) drafts.delete(payload.id);
    await window.loadInner();
  }

  function traits() {
    const box = $('growth-list'); box.replaceChildren();
    const filter = $('growth-filter').value;
    const all = data.growth?.items || [], items = all.filter(r => !filter || r.effective_status === filter);
    $('growth-count').textContent = all.filter(r => r.effective_status === 'active').length + ' 条已生效';
    for (const item of items) {
      const card = node('article',null,'learning-card growth-card');
      const title = node('h3', data.growth.kinds?.[item.kind] || '成长特点');
      title.append(node('small',labels[item.effective_status] || '待核对'));
      card.append(title,node('p',item.body,'growth-body'));
      const source = node('details'), summary = node('summary','查看相处依据与复核时间'); source.append(summary);
      source.append(node('p','来自至少 ' + item.maturity + ' 个不同日期的交流 · 复核时间 ' + when(item.review_at)));
      for (const ref of item.evidence || []) source.append(node('blockquote',ref.quote + '\n' + ref.day + ' · 会话 ' + ref.session_id));
      card.append(source);
      const editor = node('details'), editSummary = node('summary','修改这条特点');
      const label = node('label','特点正文（最多32字）'), text = node('textarea');
      text.value = drafts.get(item.id) ?? item.body; text.maxLength = 32; text.rows = 2;
      editor.open = drafts.has(item.id);
      text.addEventListener('input', () => { if (text.value === item.body) drafts.delete(item.id); else drafts.set(item.id,text.value); });
      label.append(text); editor.append(editSummary,label); card.append(editor);
      const buttons = node('div',null,'learning-actions');
      const add = (title, fn) => { const button = node('button',title); button.type = 'button'; button.addEventListener('click',async () => {
        button.disabled = true;
        try { await fn(); } catch(error) { toast(error.message); button.disabled = false; }
      }); buttons.append(button); };
      add(item.effective_status === 'review' ? '复核 / 保存并生效' : '确认 / 保存', () => text.value === item.body
        ? action('growth_decide',{id:item.id,operation:'approve'}) : action('growth_edit',{id:item.id,body:text.value}));
      if (['active','review'].includes(item.effective_status)) add('停用', () => action('growth_decide',{id:item.id,operation:'archive'}));
      if (item.effective_status === 'pending') add('拒绝', () => action('growth_decide',{id:item.id,operation:'reject'}));
      if (item.source === 'manual') add('撤回人工变更', () => action('growth_undo',{id:item.id}));
      card.append(buttons); box.append(card);
    }
    if (!items.length) box.append(node('p', all.length ? '这个筛选下还没有记录。' : '还没有成长记录。先一起聊一阵，有依据的变化会出现在这里。','empty-note'));
  }

  window.loadInner = async () => {
    if (loading) return;
    loading = true; $('refresh-inner').disabled = true;
    try {
      data = await api('inner');
      $('inner-focus').textContent = data.focus;
      const emotion = $('inner-emotion'); emotion.replaceChildren();
      if (data.emotion?.enabled) {
        const values = Object.entries(data.emotion.values || {}).filter(([,v]) => Math.abs(v) >= 3).sort((a,b) => Math.abs(b[1]) - Math.abs(a[1])).slice(0,3);
        emotion.append(node('span',values.length ? values.map(([key,value]) => key + (value > 0 ? ' ↑' : ' ↓')).join(' · ') : '平静，随相处自然变化','inner-mood'));
        emotion.append(node('small','模拟心情，只影响表达。'));
      } else emotion.append(node('small','持续情绪当前已关闭。'));
      const growth = data.growth, config = growth.options;
      $('growth-request').disabled = growth.running || !config.enabled || !config.automatic;
      $('inner-status').textContent = (!config.enabled ? '成长已关闭' : !config.automatic ? '自动整理已暂停' : growth.running ? '正在空闲整理' : growth.requested ? '已安排空闲整理' : '慢慢积累中')
        + ' · 待整理 ' + growth.pending_rounds + '/' + config.interval + ' 轮 · 今日 ' + growth.today_calls + '/' + config.daily_limit + ' 次调用'
        + (growth.last_run?.note ? '\n' + growth.last_run.note : '') + (growth.collection_full ? '\n观察材料已达上限，停止新增，原话保留。' : '');
      if (!dirty) {
        form.elements.enabled.checked = config.enabled;
        form.elements.automatic.checked = config.automatic;
        form.elements.interval.value = config.interval;
        form.elements.daily_limit.value = config.daily_limit;
      }
      $('growth-help').textContent = data.help;
      records(); traits();
    } catch(error) { $('inner-status').textContent = '近况未能更新：' + error.message; }
    finally { loading = false; $('refresh-inner').disabled = false; }
  };
  form.addEventListener('input', () => { dirty = true; $('growth-draft').hidden = false; });
  form.addEventListener('submit', async event => {
    event.preventDefault(); const button = form.querySelector('[type=submit]'); button.disabled = true;
    try {
      await api('action',{action:'growth_options',options:{enabled:form.elements.enabled.checked,automatic:form.elements.automatic.checked,
        interval:Number(form.elements.interval.value),daily_limit:Number(form.elements.daily_limit.value)}});
      dirty = false; $('growth-draft').hidden = true; await window.loadInner(); toast('成长设置已保存，两端共用。');
    } catch(error) { toast(error.message); } finally { button.disabled = false; }
  });
  $('growth-filter').addEventListener('change', () => { if (data) traits(); });
  $('refresh-inner').addEventListener('click', () => window.loadInner());
  $('growth-request').addEventListener('click',async event => {
    const button = event.currentTarget; button.disabled = true;
    try { const result = await api('action',{action:'growth_request'}); toast(result.message); await window.loadInner(); }
    catch(error) { toast(error.message); } finally { button.disabled = false; }
  });
})();
