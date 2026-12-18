'use strict';
const $ = id => document.getElementById(id);
const nativeAndroid = /\bCocoAndroid\/[0-9]/.test(navigator.userAgent);
let authenticated = false, connected = false, sending = false, installPrompt = null, currentPage = 'chat';
let lastMessages = '', lastState = null, pollTimer = null, polling = false, toastTimer = null;
let installBusy = false, installedThisVisit = false;
let historyView = null, sessionLoadSeq = 0, historyNext = null, historyRows = [];
let voiceMode = false, voiceGesture = null, voiceUploading = null;
let readingSeq = 0, readingAbort = null, readingURL = null, playbackDone = null;
let initialHeight = window.innerHeight;

function toast(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4500);
}
async function api(path, data, options = {}) {
  const controller = new AbortController();
  const externalAbort = () => controller.abort();
  if (options.signal?.aborted) controller.abort();
  options.signal?.addEventListener('abort', externalAbort, {once:true});
  const timeout = setTimeout(() => controller.abort(), options.timeout || 12000);
  try {
    const response = await fetch('/api/' + path, {method:data === undefined ? 'GET' : 'POST', credentials:'same-origin', cache:'no-store', signal:controller.signal,
      headers:data === undefined ? {} : {'Content-Type':options.raw ? options.contentType || 'application/octet-stream' : 'application/json'}, body:data === undefined ? undefined : options.raw ? data : JSON.stringify(data)});
    if (response.ok && options.binary) return await response.blob();
    const type = response.headers.get('content-type') || '';
    const result = type.includes('application/json') ? await response.json() : {error:await response.text()};
    if (!response.ok || result.ok === false) {
      if (response.status === 401 && path !== 'pair') showPair();
      const error = new Error(result.error || '电脑没有接受这次操作'); error.status = response.status; throw error;
    }
    return result;
  } catch (error) {
    if (error.name === 'AbortError' || error instanceof TypeError) throw new Error('连接中断，请检查手机 Tailscale 与电脑状态；本次指令不会自动重发。');
    throw error;
  } finally { clearTimeout(timeout); options.signal?.removeEventListener('abort', externalAbort); }
}
function showPair() {
  cancelVoice(); stopReading(); historyView = null; sessionLoadSeq++;
  authenticated = false; connected = false;
  $('pair-view').hidden = false; $('connected-view').hidden = true; $('navigation').hidden = true;
  $('messages').replaceChildren(); lastMessages = ''; lastState = null;
  historyRows = []; $('history-list').replaceChildren(); $('learning-list').replaceChildren(); $('memory-list').replaceChildren();
}
function showConnected() {
  authenticated = true; $('pair-view').hidden = true; $('connected-view').hidden = false; $('navigation').hidden = false;
  $('display-mode').textContent = nativeAndroid ? '独立安卓应用' : matchMedia('(display-mode: standalone)').matches ? '已安装到桌面' : '浏览器中运行';
}
function setOnline(value) {
  connected = value;
  $('status-dot').classList.toggle('online', value);
  $('connection-text').textContent = value ? '已连接 · 电脑上的 Coco' : '电脑暂时离线 · 正在重连';
  $('detail-state').textContent = value ? '已连接' : '暂时离线';
  $('send').disabled = !value || sending;
  $('hold-to-talk').disabled = !value || sending || !!voiceUploading;
  document.querySelectorAll('[data-action]').forEach(button => { button.disabled = !value; });
  if (value && lastState) {
    $('start-recording').disabled = !lastState.recording.enabled || lastState.recording.active;
    $('stop-recording').disabled = !lastState.recording.active || lastState.recording.state === 'stopping';
  }
}
function renderMessages(messages) {
  const signature = JSON.stringify(messages);
  if (signature === lastMessages) return;
  const scroller = $('chat-scroll');
  const nearBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 100;
  const previouslyEmpty = !lastMessages || lastMessages === '[]';
  lastMessages = signature;
  $('welcome').hidden = messages.length > 0;
  const nodes = messages.map(message => {
    const item = document.createElement('article'); item.className = 'message ' + (['user','assistant','system'].includes(message.role) ? message.role : 'system');
    const label = document.createElement('span'); label.className = 'message-role'; label.textContent = message.role === 'assistant' ? 'COCO' : message.role === 'user' ? 'YOU' : 'DESKTOP';
    const text = document.createElement('span'); text.textContent = message.text;
    item.append(label, text);
    if (message.role === 'assistant' && message.text) {
      const actions = document.createElement('div'); actions.className = 'message-actions';
      const read = document.createElement('button'); read.type = 'button'; read.textContent = '朗读';
      read.setAttribute('aria-label', '朗读这条 Coco 回复'); read.addEventListener('click', () => readText(message.text));
      const feedback = document.createElement('button'); feedback.type = 'button'; feedback.textContent = '反馈'; feedback.addEventListener('click', () => { page('connect'); $('interaction-panel').open = true; });
      actions.append(read,feedback); item.append(actions);
    }
    return item;
  });
  $('messages').replaceChildren(...nodes);
  if (currentPage === 'chat' && (nearBottom || previouslyEmpty)) scrollChatBottom();
}
function applyState(state) {
  lastState = state;
  const held = state.held || {enabled:false,count:0,items:[]};
  $('hold-enabled').checked = held.enabled;
  $('hold-finish').hidden = !held.enabled && !held.count;
  $('hold-finish').disabled = !held.count || !!held.handed || !!state.busy || !!state.question || !!historyView;
  $('held-panel').hidden = !held.count;
  $('held-count').textContent = '已暂存' + held.count + '条 · ' + (held.handed ? '上次已移交，请在电脑核对结果' : '等你点击后统一回复');
  const heldNodes = (held.items || []).map((item,index) => { const line = document.createElement('p'); line.textContent = (index+1) + '. ' + item.text; return line; });
  $('held-items').replaceChildren(...heldNodes);
  if (!historyView) renderMessages(state.messages || []);
  $('chat-title').textContent = historyView?.title || state.session_title || '和 Coco 对话';
  $('return-current').hidden = !historyView;
  $('chat-abort').hidden = !state.busy && !state.question;
  $('chat-abort').textContent = '中断任务';
  $('task-state').textContent = state.question ? '等你回答' : state.busy ? (state.status || '正在回应') : (state.status || '待命');
  if (state.queue_count) $('task-state').textContent += ' · 排队' + state.queue_count;
  const record = state.recording;
  const labels = {idle:'未在录制', starting:'正在准备', recording:'录制中', stopping:'正在保存'};
  $('record-state').textContent = record.enabled ? labels[record.state] || record.state : '插件已关闭';
  $('record-description').textContent = record.active ? '录制进行中 · ' + Math.floor(record.seconds / 60) + ' 分 ' + Math.floor(record.seconds % 60) + ' 秒\n结束后会自动保存视频。' : '录制电脑的全部显示器\n画面保存到电脑，可在这里下载。';
  $('question-box').hidden = !state.question;
  $('question-box').textContent = state.question || '';
  $('answer-form').hidden = !state.question;
  setOnline(true);
}
async function poll() {
  if (polling || document.hidden) return;
  polling = true;
  let retry = false;
  try { const state = await api('state'); showConnected(); applyState(state); }
  catch (error) { if (authenticated) setOnline(false); else if (error.status !== 401) { $('pair-error').textContent = error.message; retry = true; } }
  finally {
    polling = false; clearTimeout(pollTimer);
    if (authenticated || retry) pollTimer = setTimeout(poll, connected ? 1000 : 5000);
  }
}
async function sendMessage(text, fromVoice = false) {
  if (!text.trim() || sending || !connected) return false;
  if (lastState?.question) { toast('请使用上方的问题回答框；当前草稿会保留。'); return false; }
  sending = true; $('send').disabled = true;
  const target = historyView?.id || lastState?.session_id;
  try {
    const accepted = await api('message', {text, ...(target ? {session_id:target} : {}), request_id:crypto.randomUUID?.() || 'message-' + Date.now() + '-' + Math.random().toString(36).slice(2)});
    if (!fromVoice && $('message').value === text) { $('message').value = ''; $('message').style.height = ''; }
    if (accepted.queued) toast(accepted.message || '已排队，当前任务结束后处理');
    if (accepted.held) toast(accepted.message || '已暂存，等你说完');
    historyView = null; lastMessages = ''; $('older-messages').hidden = true;
    await poll(); scrollChatBottom(); return true;
  }
  catch (error) { toast(error.message); return false; }
  finally { sending = false; $('send').disabled = !connected; }
}
async function action(name) {
  if (!connected) { toast('请先连接电脑。'); return; }
  if (name === 'new_session' && !confirm('开始新的对话？当前任务需要先结束。')) return;
  if (name === 'abort') { cancelVoice(); stopReading(); $('chat-abort').textContent = '正在中断…'; }
  const expected = name === 'abort' ? {session_id:lastState?.session_id, task_id:lastState?.task_id} : {};
  try { const result = await api('action', {action:name, ...expected}); if (name === 'new_session') { historyView = null; lastMessages = ''; page('chat'); } toast(result.message || '已发送到电脑'); await poll(); if (currentPage === 'control') await loadFiles(); }
  catch (error) { toast(error.message); }
}
async function loadFiles() {
  try {
    const {files} = await api('recordings');
    $('files').replaceChildren();
    if (!files.length) { const note = document.createElement('p'); note.className = 'empty-note'; note.textContent = '还没有录屏文件。录制结束后，在这里下载。'; $('files').append(note); }
    for (const file of files) {
      const link = document.createElement('a'); link.className = 'file-item'; link.href = '/api/recordings/' + encodeURIComponent(file.name); link.download = file.name;
      const icon = document.createElement('span'); icon.className = 'file-icon'; icon.textContent = '▤';
      const info = document.createElement('span'), title = document.createElement('strong'), detail = document.createElement('small');
      title.textContent = new Date(file.modified * 1000).toLocaleString('zh-CN', {month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}) + ' 的录屏';
      detail.textContent = (file.bytes / 1048576).toFixed(1) + ' MB · MP4'; info.append(title, detail);
      const download = document.createElement('span'); download.className = 'download'; download.textContent = '↓'; link.append(icon, info, download); $('files').append(link);
    }
  } catch (error) { toast(error.message); }
}
function page(name) {
  if (name !== 'chat') cancelVoice();
  currentPage = name;
  ['chat','history','learning','inner','control','connect'].forEach(key => { $('page-' + key).hidden = key !== name; });
  document.querySelectorAll('[data-page]').forEach(button => button.classList.toggle('selected', button.dataset.page === (['learning','inner'].includes(name) ? 'connect' : name)));
  if (name === 'control') loadFiles();
  if (name === 'history') loadHistory();
  if (name === 'learning') loadLearning();
  if (name === 'inner') window.loadInner();
  if (name === 'connect') loadInteraction();
  if (name === 'chat') updateViewport();
}

function scrollChatBottom() {
  requestAnimationFrame(() => { const node = $('chat-scroll'); node.scrollTop = node.scrollHeight; });
}
function updateViewport() {
  const viewport = window.visualViewport;
  const height = Math.round(Math.min(window.innerHeight, viewport?.height || window.innerHeight));
  if (document.activeElement !== $('message')) initialHeight = Math.max(initialHeight, height);
  document.documentElement.style.setProperty('--app-height', height + 'px');
  document.body.classList.toggle('keyboard-open', document.activeElement === $('message') && initialHeight - height > 110);
  if (currentPage === 'chat' && document.activeElement === $('message')) scrollChatBottom();
}
async function loadHistory(more = false) {
  try {
    const data = await api('sessions' + (more && historyNext !== null ? '?offset=' + historyNext : ''));
    historyRows = more ? historyRows.concat(data.sessions || []) : data.sessions || [];
    historyRows = [...new Map(historyRows.map(item => [item.id,item])).values()];
    historyNext = data.next ?? null;
    $('history-list').replaceChildren();
    for (const item of historyRows) {
      const button = document.createElement('button'); button.className = 'history-item';
      const title = document.createElement('strong'), time = document.createElement('small');
      title.textContent = item.title; time.textContent = (item.id === data.current_session_id ? '当前对话 · ' : '') + (item.updated_at || '已保存');
      button.append(title,time); button.addEventListener('click', () => openSession(item.id)); $('history-list').append(button);
    }
    if (!historyRows.length) $('history-list').textContent = '还没有保存的对话，先和 Coco 聊两句吧。';
    $('more-history').hidden = historyNext === null;
  } catch (error) { toast(error.message); }
}
async function openSession(id) {
  const seq = ++sessionLoadSeq;
  try {
    const data = await api('session?id=' + encodeURIComponent(id));
    if (seq !== sessionLoadSeq) return;
    historyView = data; lastMessages = ''; page('chat'); renderMessages(data.messages || []);
    $('chat-title').textContent = data.title; $('return-current').hidden = false;
    $('older-messages').hidden = data.before === null || data.before === undefined;
    scrollChatBottom();
  } catch (error) { toast(error.message); }
}
async function loadOlder() {
  if (!historyView || historyView.before === null) return;
  const id = historyView.id, before = historyView.before, scroller = $('chat-scroll');
  const oldHeight = scroller.scrollHeight, top = scroller.scrollTop;
  try {
    const data = await api('session?id=' + encodeURIComponent(id) + '&before=' + before);
    if (historyView?.id !== id || historyView.before !== before) return;
    historyView.messages = (data.messages || []).concat(historyView.messages); historyView.before = data.before;
    renderMessages(historyView.messages); $('older-messages').hidden = data.before === null;
    requestAnimationFrame(() => { scroller.scrollTop = top + scroller.scrollHeight - oldHeight; });
  } catch (error) { toast(error.message); }
}
async function loadLearning() {
  loadPersonalMemory();
  try {
    const data = await api('learning'); $('learning-enabled').checked = data.enabled !== false;
    $('learning-list').replaceChildren(); $('memory-list').replaceChildren();
    const labels = {active:'已生效',pending:'待确认',review:'待复核',archived:'已停用',rejected:'已拒绝'};
    const scopes = {long_term:'长期',phase:'阶段'}, conditions = {global:'一般交流',work:'工作办事',chat:'相处闲聊',story:'故事创作'};
    for (const item of data.items || []) {
      const card = document.createElement('article'); card.className = 'learning-card';
      const heading = document.createElement('h3'), status = document.createElement('small'), text = document.createElement('p');
      heading.textContent = item.title; status.textContent = labels[item.effective_status || item.status] || item.status; heading.append(status); text.textContent = item.body;
      const source = document.createElement('details'), summary = document.createElement('summary'), quote = document.createElement('p');
      summary.textContent = '查看原话、范围和来源'; quote.textContent = (item.quote || '') + '\n会话：' + (item.session_id || '原人设或手动确认') + '\n范围：' + (scopes[item.scope] || '待复核') + ' · ' + (conditions[item.condition] || '一般交流') + (item.valid_until ? '\n截止：' + item.valid_until : '') + (item.review_at ? '\n复核：' + item.review_at : '') + (item.review_reason ? '\n待复核原因：' + item.review_reason : ''); source.append(summary, quote);
      const actions = document.createElement('div'); actions.className = 'learning-actions';
      const add = (label, name, extra = {}) => { const button = document.createElement('button'); button.textContent = label; if (extra.approve) button.className = 'approve'; button.addEventListener('click', async () => {
        if (item.kind === '核心设定' && extra.approve && !confirm('将这条内容用于以后的身份、关系或称呼？\n' + item.body)) return;
        button.disabled = true;
        try { await api('action', {action:name,id:item.id,...extra,confirmed_core:item.kind === '核心设定' && !!extra.approve}); await loadLearning(); }
        catch (error) { toast(error.message); button.disabled = false; }
      }); actions.append(button); };
      if (item.status === 'pending') { add('确认生效','learning_decide',{approve:true}); add('拒绝','learning_decide',{approve:false}); }
      if (item.status === 'active') { add('停用','learning_archive'); if (item.supersedes) add('恢复上一版','learning_undo'); }
      if (['active','pending'].includes(item.status)) {
        const edit = document.createElement('button'); edit.textContent = '修改 / 复核';
        edit.addEventListener('click', async () => {
          const body = prompt('确认以后使用的内容（临时要求请直接停用）：', item.body); if (body === null) return;
          const scopeLabel = prompt('适用范围：长期 / 阶段', scopes[item.scope] || '长期'); if (scopeLabel === null) return;
          const scope = Object.keys(scopes).find(key => scopes[key] === scopeLabel.trim());
          if (!scope) { toast('请填写“长期”或“阶段”'); return; }
          const conditionLabel = prompt('适用场景：一般交流 / 工作办事 / 相处闲聊 / 故事创作', conditions[item.condition] || '一般交流'); if (conditionLabel === null) return;
          const condition = Object.keys(conditions).find(key => conditions[key] === conditionLabel.trim());
          if (!condition) { toast('请填写列出的适用场景'); return; }
          let review_at = '';
          if (scope === 'phase') { review_at = prompt('复核时间（YYYY-MM-DD，当天 00:00 起暂停使用）：', item.review_at || item.valid_until || ''); if (review_at === null) return; }
          if (!confirm('保存并生效？\n' + scopes[scope] + ' · ' + conditions[condition] + '\n' + body)) return;
          edit.disabled = true;
          try { await api('action',{action:'learning_revise',id:item.id,body,scope,condition,review_at,confirmed_core:item.kind === '核心设定'}); await loadLearning(); }
          catch (error) { toast(error.message); edit.disabled = false; }
        }); actions.append(edit);
      }
      card.append(heading,text,source,actions); $('learning-list').append(card);
    }
    if (!(data.items || []).length) $('learning-list').textContent = '还没有学习记录；你明确表达的偏好会出现在这里。';
    for (const item of data.memory || []) {
      const card = document.createElement('article'); card.className = 'learning-card';
      const title = document.createElement('h3'), text = document.createElement('p'); title.textContent = item.title; text.textContent = item.body; card.append(title,text); $('memory-list').append(card);
    }
  } catch (error) { toast(error.message); }
}

function stopReading() {
  readingSeq++; readingAbort?.abort(); readingAbort = null;
  const audio = $('phone-audio'); audio.pause(); audio.removeAttribute('src'); audio.load();
  if (readingURL) URL.revokeObjectURL(readingURL); readingURL = null;
  if (playbackDone) playbackDone(false); playbackDone = null; $('audio-panel').hidden = true;
}
async function readText(text) {
  stopReading(); if (!connected) { toast('请先连接电脑。'); return; }
  if (text.length > 24000) toast('内容较长，本次先朗读前24000字。');
  const seq = readingSeq, chunks = [];
  for (let at = 0; at < Math.min(text.length,24000); at += 1200) chunks.push(text.slice(at,at+1200));
  $('audio-panel').hidden = false;
  try {
    for (let index = 0; index < chunks.length; index++) {
      if (seq !== readingSeq || document.hidden) return;
      $('audio-status').textContent = '正在准备 Coco 的声音' + (chunks.length > 1 ? ` · ${index+1}/${chunks.length}` : '');
      readingAbort = new AbortController();
      const blob = await api('voice/speak',{text:chunks[index]},{binary:true,timeout:95000,signal:readingAbort.signal});
      if (seq !== readingSeq || document.hidden) return;
      if (readingURL) URL.revokeObjectURL(readingURL);
      readingURL = URL.createObjectURL(blob); const audio = $('phone-audio'); audio.src = readingURL;
      $('audio-status').textContent = 'Coco 正在手机上朗读';
      const done = new Promise(resolve => {
        const finish = value => { clearTimeout(timer); audio.removeEventListener('ended', ended); audio.removeEventListener('error', failed); if (playbackDone === finish) playbackDone = null; resolve(value); };
        const ended = () => finish(true), failed = () => finish(false), timer = setTimeout(() => finish(false),180000);
        audio.addEventListener('ended',ended,{once:true}); audio.addEventListener('error',failed,{once:true}); playbackDone = finish;
      });
      try { await audio.play(); } catch (_) { $('audio-status').textContent = '语音已准备，点播放器开始朗读'; }
      if (!await done) { if (seq === readingSeq) { stopReading(); toast('音频播放中断，请检查手机媒体音量后重试。'); } return; }
    }
    if (seq === readingSeq) stopReading();
  } catch (error) { if (seq === readingSeq) { stopReading(); toast(error.message); } }
}

function setVoiceMode(value) {
  cancelVoice(); voiceMode = value; $('message').hidden = value; $('send').hidden = value; $('hold-to-talk').hidden = !value;
  $('voice-toggle').textContent = value ? '⌨' : '◉'; $('voice-toggle').setAttribute('aria-label', value ? '切换文字输入' : '切换语音输入');
  $('composer-note').textContent = value ? '按住说话，松开发送 · 上滑取消 · 最长60秒' : '记忆与电脑共用 · 电脑需保持开机联网';
  if (!value) $('message').focus(); updateViewport();
}
function stopTracks(gesture) { gesture?.stream?.getTracks().forEach(track => track.stop()); }
function cancelVoice() {
  const gesture = voiceGesture; voiceGesture = null;
  if (gesture) { gesture.canceled = true; clearTimeout(gesture.capTimer); clearTimeout(gesture.expireTimer); if (gesture.recorder?.state === 'recording') gesture.recorder.stop(); stopTracks(gesture); }
  voiceUploading?.abort(); voiceUploading = null; $('voice-state').hidden = true;
  $('hold-to-talk').classList.remove('recording','canceling'); $('hold-to-talk').textContent = '按住说话 · 松开发送';
  $('hold-to-talk').disabled = !connected || sending;
}
async function submitVoice(gesture) {
  if (gesture.processing || !gesture.released || !gesture.blob || gesture.canceled || document.hidden) return;
  gesture.processing = true; clearTimeout(gesture.expireTimer);
  if (Date.now() - gesture.started < 350) { cancelVoice(); toast('按住说完后再松开。'); return; }
  $('voice-status').textContent = '正在识别，识别后直接发送…'; $('hold-to-talk').disabled = true;
  const controller = new AbortController(); voiceUploading = controller;
  try {
    const result = await api('voice/transcribe',gesture.blob,{raw:true,contentType:gesture.blob.type,timeout:95000,signal:controller.signal});
    if (voiceUploading !== controller || gesture.canceled || document.hidden) return;
    const original = $('message').value;
    if (original.trim() || lastState?.question || lastState?.interaction?.voice_review) {
      $('message').value = original + (original ? '\n' : '') + result.text;
      setVoiceMode(false); toast('识别文字已保留，请校对后发送。'); return;
    }
    const sent = await sendMessage(result.text,true);
    if (!sent) { const draft = $('message').value.trim(); $('message').value = draft ? draft + '\n' + result.text : result.text; setVoiceMode(false); toast('识别文字已保留在输入框，本次没有自动重发。'); }
  } catch (error) { if (voiceUploading === controller) toast(error.message); }
  finally { if (voiceUploading === controller) cancelVoice(); }
}
async function beginVoice(event) {
  event.preventDefault();
  if (!connected || sending || voiceUploading || voiceGesture) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) { toast('当前应用不支持录音，请使用支持录音的浏览器和安全连接。'); return; }
  const gesture = {pointer:event.pointerId,startY:event.clientY,released:false,canceled:false,chunks:[],bytes:0,started:0}; voiceGesture = gesture;
  try { $('hold-to-talk').setPointerCapture(event.pointerId); } catch (_) {}
  $('voice-state').hidden = false; $('voice-status').textContent = '正在准备麦克风…';
  try {
    gesture.stream = await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true},video:false});
    if (voiceGesture !== gesture || gesture.released || gesture.canceled || document.hidden) { stopTracks(gesture); if (voiceGesture === gesture) cancelVoice(); return; }
    const mime = ['audio/webm;codecs=opus','audio/webm','audio/mp4','audio/ogg;codecs=opus'].find(type => MediaRecorder.isTypeSupported(type));
    gesture.recorder = new MediaRecorder(gesture.stream, mime ? {mimeType:mime,audioBitsPerSecond:96000} : {});
    gesture.recorder.addEventListener('dataavailable', e => { if (e.data.size) { gesture.bytes += e.data.size; gesture.chunks.push(e.data); if (gesture.bytes > 6*1024*1024) { cancelVoice(); toast('录音太大，请缩短后重试。'); } } });
    gesture.recorder.addEventListener('stop', () => { stopTracks(gesture); if (gesture.canceled) return; gesture.blob = new Blob(gesture.chunks,{type:gesture.recorder.mimeType}); submitVoice(gesture); });
    gesture.recorder.addEventListener('error', () => { cancelVoice(); toast('录音中断，请重新按住说话。'); });
    gesture.started = Date.now(); gesture.recorder.start(500);
    $('hold-to-talk').classList.add('recording'); $('hold-to-talk').textContent = '松开发送 · 上滑取消'; $('voice-status').textContent = '正在听你说…';
    gesture.capTimer = setTimeout(() => { if (gesture.recorder.state === 'recording') gesture.recorder.stop(); $('voice-status').textContent = '已到60秒，松开发送'; },60000);
    gesture.expireTimer = setTimeout(() => { if (voiceGesture === gesture) { cancelVoice(); toast('录音等待过久，已取消。'); } },90000);
  } catch (_) { if (voiceGesture === gesture) { cancelVoice(); toast('未获得麦克风权限，请在系统和浏览器设置中允许录音后重试。'); } }
}
function endVoice(event, canceled = false) {
  const gesture = voiceGesture; if (!gesture || gesture.pointer !== event.pointerId) return;
  gesture.released = true; clearTimeout(gesture.capTimer);
  if (canceled || gesture.canceled) { cancelVoice(); return; }
  if (!gesture.recorder) { cancelVoice(); return; }
  if (gesture.recorder.state === 'recording') gesture.recorder.stop(); else submitVoice(gesture);
}
function refreshInstallUI() {
  const installed = nativeAndroid || installedThisVisit || matchMedia('(display-mode: standalone)').matches;
  $('install').hidden = installed;
  $('install').textContent = installPrompt ? '＋ 安装 Coco' : '＋ 桌面安装';
  $('install-secondary').textContent = installed ? '已安装到桌面' : '安装到手机桌面 ↗';
  $('install-secondary').disabled = installed || installBusy;
  $('install').disabled = installBusy;
  $('install-native').hidden = !installPrompt || installed;
  $('install-native').disabled = installBusy;
}
async function checkInstallStatus() {
  const button = $('check-install');
  if (button.disabled) return;
  button.disabled = true;
  $('install-status').textContent = '正在检查安装条件…';
  const checks = [isSecureContext ? '安全连接：正常' : '安全连接：请使用电脑生成的 HTTPS 地址'];
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch('/manifest.webmanifest', {cache:'no-store', signal:controller.signal});
    if (!response.ok) throw new Error('manifest');
    const manifest = await response.json();
    checks.push(manifest.name && manifest.start_url && manifest.icons?.length ? '应用配置：已就绪' : '应用配置：未完整加载，请刷新页面');
    if ('serviceWorker' in navigator) {
      const registration = await navigator.serviceWorker.getRegistration();
      checks.push(registration?.active ? '安装组件：已启动' : '安装组件：正在准备，可刷新后重试');
    } else checks.push('安装组件：此浏览器未提供支持');
  } catch (error) {
    checks.push('安装检查未完成：请保持 Tailscale 连接并刷新页面');
  } finally { clearTimeout(timeout); button.disabled = false; }
  checks.push(installPrompt ? 'Chrome 安装弹窗：已就绪，点击下方“安装 Coco”' : 'Chrome 安装弹窗：暂未提供，请先使用上方菜单方法');
  $('install-status').textContent = checks.join('\n');
  refreshInstallUI();
}
function showInstallGuide(message = '') {
  $('install-help').textContent = message || (!isSecureContext ? '当前不是安全连接，请用电脑设置中的 HTTPS 地址重新打开。' : 'Chrome 暂未提供网页内安装弹窗。可以直接用 Chrome 自己的菜单安装：');
  if (!$('install-dialog').open) $('install-dialog').showModal();
  refreshInstallUI();
  checkInstallStatus();
}
async function install() {
  if (nativeAndroid || installedThisVisit || matchMedia('(display-mode: standalone)').matches) { toast('Coco 已经在桌面应用中运行。'); return; }
  if (installBusy) return;
  if (!installPrompt) { showInstallGuide(); return; }
  // 每个浏览器安装事件只能使用一次；先取出，避免连点重复调用。
  const request = installPrompt;
  installPrompt = null;
  installBusy = true;
  refreshInstallUI();
  try {
    await request.prompt();
    const choice = await request.userChoice;
    if (choice.outcome === 'accepted') {
      $('install-dialog').close();
      toast('Chrome 已接受安装请求，请按浏览器提示完成并查看桌面图标。');
    } else showInstallGuide('本次安装已取消。你可以稍后重试，或使用 Chrome 菜单安装。');
  } catch (error) {
    showInstallGuide('Chrome 没能打开安装窗口，请使用下面的菜单方法，或点“重新检查”。');
  } finally { installBusy = false; refreshInstallUI(); }
}
async function loadInteraction() {
  try {
    const data = await api('interaction'), fields = $('interaction-fields');
    fields.replaceChildren();
    const choices = {length:['回复长度','随话题','简短','展开一些'],closeness:['亲切程度','随情境','平常一些','亲切一些'],humor:['玩笑程度','随情境','少开玩笑','轻松一些'],initiative:['主动程度','沿用主动设置','少一些']};
    for (const [key,[title,...values]] of Object.entries(choices)) {
      const label = document.createElement('label'); label.textContent = title;
      const select = document.createElement('select'); select.name = key;
      for (const value of values) { const option = document.createElement('option'); option.value = value; option.textContent = value; select.append(option); }
      select.value = data.options[key]; label.append(select); fields.append(label);
    }
    for (const [key,title] of [['voice_review','语音识别后先校对'],['continuity','参考最近两天的跨会话交流'],['daily_memory','空闲时整理记忆（产生模型费用）']]) {
      const label = document.createElement('label'), input = document.createElement('input');
      input.type = 'checkbox'; input.name = key; input.checked = data.options[key]; label.append(input,document.createTextNode(title)); fields.append(label);
    }
    const label = document.createElement('label'); label.textContent = '语速微调';
    const rate = document.createElement('input'); rate.type = 'number'; rate.min = '-3'; rate.max = '3'; rate.name = 'voice_rate'; rate.value = data.options.voice_rate; label.append(rate); fields.append(label);
    $('feedback-list').replaceChildren();
    for (const item of data.feedback || []) {
      const row = document.createElement('p'), undo = document.createElement('button'); row.textContent = item.category + (item.note ? ' · ' + item.note : ''); undo.textContent = '撤回';
      undo.addEventListener('click', async () => { try { await api('action',{action:'interaction_undo',id:item.id}); await loadInteraction(); } catch(error) { toast(error.message); } });
      row.append(undo); $('feedback-list').append(row);
    }
  } catch(error) { toast(error.message); }
}
$('interaction-form').addEventListener('submit', async event => {
  event.preventDefault(); const settings = {};
  for (const field of $('interaction-fields').querySelectorAll('[name]')) settings[field.name] = field.type === 'checkbox' ? field.checked : field.type === 'number' ? Number(field.value) : field.value;
  const button = event.target.querySelector('button'); button.disabled = true;
  try { await api('action',{action:'interaction_save',options:settings}); toast('偏好已保存，两端共用。'); await poll(); } catch(error) { toast(error.message); } finally { button.disabled = false; }
});
$('feedback-form').addEventListener('submit', async event => {
  event.preventDefault();
  try { await api('action',{action:'interaction_feedback',category:$('feedback-category').value,note:$('feedback-note').value}); $('feedback-note').value = ''; toast('反馈已记录，可撤回。'); await loadInteraction(); } catch(error) { toast(error.message); }
});
$('answer-form').addEventListener('submit', async event => {
  event.preventDefault(); const text = $('answer').value.trim(); if (!text || !connected || !lastState?.question) return;
  const button = event.target.querySelector('button'); button.disabled = true;
  try { await api('message',{text,session_id:lastState.session_id,question_id:lastState.question_id,request_id:crypto.randomUUID()}); $('answer').value = ''; await poll(); } catch(error) { toast(error.message); } finally { button.disabled = false; }
});
$('pair-form').addEventListener('submit', async event => {
  event.preventDefault(); $('pair-submit').disabled = true; $('pair-error').textContent = '';
  try { await api('pair', {code:$('pair-code').value}); $('pair-code').value = ''; showConnected(); await poll(); }
  catch (error) { $('pair-error').textContent = error.message; }
  finally { $('pair-submit').disabled = false; }
});
$('message-form').addEventListener('submit', event => { event.preventDefault(); sendMessage($('message').value); });
$('hold-enabled').addEventListener('change', async event => {
  if (!connected) { event.target.checked = !!lastState?.held?.enabled; toast('请先连接电脑'); return; }
  event.target.disabled = true;
  try { await api('action',{action:'hold_set',enabled:event.target.checked}); await poll(); }
  catch(error) { event.target.checked = !!lastState?.held?.enabled; toast(error.message); }
  finally { event.target.disabled = false; }
});
$('hold-finish').addEventListener('click', async event => {
  if (!connected || historyView) return;
  if ($('message').value.trim()) { toast('输入框还有文字，请先点击发送加入暂存，再点发完。'); return; }
  event.target.disabled = true;
  const held = lastState?.held;
  try { const result = await api('action',{action:'hold_finish',batch_id:held?.batch_id,session_id:held?.session_id}); toast(result.message || '已交给 Coco'); await poll(); }
  catch(error) { toast(error.message); }
  finally { event.target.disabled = !lastState?.held?.count || !!lastState?.busy || !!lastState?.held?.handed; }
});
$('message').addEventListener('input', event => { event.target.style.height = 'auto'; event.target.style.height = Math.min(event.target.scrollHeight, 140) + 'px'; scrollChatBottom(); });
$('message').addEventListener('focus', () => { updateViewport(); scrollChatBottom(); });
$('message').addEventListener('blur', () => setTimeout(updateViewport,100));
$('message').addEventListener('keydown', event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); sendMessage($('message').value); } });
$('voice-toggle').addEventListener('click', () => setVoiceMode(!voiceMode));
$('hold-to-talk').addEventListener('pointerdown',beginVoice);
$('hold-to-talk').addEventListener('pointermove', event => { if (!voiceGesture || voiceGesture.pointer !== event.pointerId || voiceGesture.processing) return; voiceGesture.canceling = voiceGesture.startY - event.clientY > 65; $('hold-to-talk').classList.toggle('canceling',voiceGesture.canceling); $('hold-to-talk').textContent = voiceGesture.canceling ? '松开取消' : '松开发送 · 上滑取消'; });
$('hold-to-talk').addEventListener('pointerup', event => endVoice(event, !!voiceGesture?.canceling));
$('hold-to-talk').addEventListener('pointercancel', event => endVoice(event,true));
$('hold-to-talk').addEventListener('contextmenu', event => event.preventDefault());
$('cancel-voice').addEventListener('click',cancelVoice);
$('stop-reading').addEventListener('click',stopReading);
$('return-current').addEventListener('click', () => { sessionLoadSeq++; historyView = null; lastMessages = ''; $('older-messages').hidden = true; if (lastState) applyState(lastState); scrollChatBottom(); });
$('older-messages').addEventListener('click',loadOlder);
$('refresh-history').addEventListener('click', () => loadHistory());
$('more-history').addEventListener('click', () => loadHistory(true));
$('refresh-learning').addEventListener('click',loadLearning);
let personalSelected = null, personalNext = null;
const personalLabels = {active:'已确认',pending:'待确认',episode:'历史原话',superseded:'旧版事实',archived:'已归档',rejected:'已拒绝'};
const personalSources = {manual:'手动填写',explicit:'用户明确表达',proposal:'Coco建议',conversation:'历史用户原话',legacy:'旧记忆'};
async function loadPersonalMemory(more = false) {
  try {
    const query = new URLSearchParams({query:$('personal-query').value,status:$('personal-filter').value,offset:String(more ? personalNext || 0 : 0)});
    const data = await api('personal-memory?' + query);
    if (!more) $('personal-memory-list').replaceChildren();
    renderPersonalRecords(data.items || []);
    personalNext = data.next; $('personal-more').hidden = personalNext == null;
    const stats = data.stats || {};
    $('personal-memory-status').textContent = (stats.status || '个人库未启用') + ' · 向量 ' + (stats.indexed || 0) + '/' + (stats.chunks || 0) + '段';
    const options = $('personal-memory-options'); options.replaceChildren();
    for (const [key,title] of [['enabled','启用个人记忆库'],['automatic','允许自主记忆'],['history','索引生活原话']]) {
      const label = document.createElement('label'), input = document.createElement('input');
      input.type = 'checkbox'; input.checked = data.options?.[key] !== false;
      input.addEventListener('change', async () => { input.disabled = true; try { await api('action',{action:'personal_memory_options',options:{[key]:input.checked}}); await loadPersonalMemory(); } catch(error) { toast(error.message); input.checked = !input.checked; } finally { input.disabled = false; } });
      label.append(input,document.createTextNode(title)); options.append(label);
    }
  } catch(error) { $('personal-memory-status').textContent = error.message; }
}
function renderPersonalRecords(items) {
  for (const item of items) {
    const card = document.createElement('article'); card.className = 'learning-card';
    const title = document.createElement('h3'), body = document.createElement('p'), source = document.createElement('small');
    title.textContent = '[' + (personalLabels[item.status] || item.status) + '] ' + item.title;
    body.textContent = item.excerpt || item.body?.slice(0,300) || '';
    source.textContent = [item.entity,item.event_at || item.updated_at?.slice(0,10),personalSources[item.source] || item.source].filter(Boolean).join(' · ');
    card.append(title,body,source);
    const actions = document.createElement('div'); actions.className = 'learning-actions';
    const button = (label,fn) => { const el = document.createElement('button'); el.type = 'button'; el.textContent = label; el.addEventListener('click',async () => { el.disabled = true; try { await fn(); } catch(error) { toast(error.message); } finally { el.disabled = false; } }); actions.append(el); };
    button('查看 / 编辑', async () => {
      const data = await api('personal-memory?id=' + encodeURIComponent(item.id)); personalSelected = data.item;
      const form = $('personal-memory-form');
      for (const key of ['category','kind','title','body','entity','tags','event_at','valid_from','valid_until']) form.elements[key].value = personalSelected[key] || '';
      const readOnly = personalSelected.source === 'conversation' || personalSelected.body?.length > 1000;
      form.elements.body.readOnly = readOnly; form.querySelector('[type=submit]').disabled = readOnly;
      form.elements.pinned.checked = !!personalSelected.pinned;
      $('personal-memory-source').textContent = '来源：' + (personalSources[personalSelected.source] || personalSelected.source) + '\n用户原话：' + (personalSelected.quote || '手动记录或旧笔记') + '\n会话：' + (personalSelected.session_id || '—');
      if (readOnly) $('personal-memory-source').textContent += '\n原话或长篇旧笔记在此只读；请新建简短事实，或在电脑原记忆页编辑旧笔记。';
      $('personal-memory-editor').open = true;
      $('personal-memory-versions').hidden = false;
      $('personal-memory-versions').textContent = (data.versions || []).map(v => v.at + '\n' + v.snapshot).join('\n\n');
      $('personal-memory-editor').scrollIntoView({block:'nearest'});
    });
    const decide = async operation => { await api('action',{action:'personal_memory_decide',id:item.id,operation,expected_digest:item.digest}); await loadPersonalMemory(); };
    if (item.status === 'pending') { button('确认',() => decide('approve')); button('拒绝',() => decide('reject')); }
    if (['active','episode','superseded'].includes(item.status)) button('归档',() => decide('archive'));
    if (['archived','rejected','superseded'].includes(item.status) && !['legacy','conversation'].includes(item.source)) button('恢复为待确认',() => decide('restore'));
    card.append(actions); $('personal-memory-list').append(card);
  }
}
$('personal-memory-search').addEventListener('submit',event => { event.preventDefault(); loadPersonalMemory(); });
$('personal-more').addEventListener('click',() => loadPersonalMemory(true));
$('personal-semantic').addEventListener('click',async event => {
  event.target.disabled = true;
  try { const data = await api('action',{action:'personal_memory_search',query:$('personal-query').value}); $('personal-memory-list').replaceChildren(); renderPersonalRecords(data.items || []); $('personal-more').hidden = true; }
  catch(error) { toast(error.message); } finally { event.target.disabled = false; }
});
$('personal-new').addEventListener('click',() => { personalSelected = null; $('personal-memory-form').reset(); $('personal-memory-form').elements.body.readOnly = false; $('personal-memory-form').querySelector('[type=submit]').disabled = false; $('personal-memory-source').textContent = ''; $('personal-memory-versions').hidden = true; });
$('personal-memory-form').addEventListener('submit', async event => {
  event.preventDefault(); const form = event.target, button = form.querySelector('[type=submit]'); button.disabled = true;
  const memory = {};
  for (const key of ['category','kind','title','body','entity','tags','event_at','valid_from','valid_until']) memory[key] = form.elements[key].value;
  memory.pinned = form.elements.pinned.checked;
  if (personalSelected) { memory.id = personalSelected.id; memory.expected_digest = personalSelected.digest; }
  try { await api('action',{action:'personal_memory_save',memory}); toast('个人记忆已保存'); personalSelected = null; form.reset(); $('personal-memory-source').textContent = ''; await loadPersonalMemory(); }
  catch(error) { toast(error.message); } finally { button.disabled = false; }
});
$('learning-enabled').addEventListener('change', async event => { const enabled = event.target.checked; event.target.disabled = true; try { await api('action',{action:'learning_enabled',enabled}); toast(enabled ? '已恢复两端反馈学习' : '已暂停新学习，原有偏好继续保留'); } catch (error) { event.target.checked = !enabled; toast(error.message); } finally { event.target.disabled = false; } });
window.addEventListener('resize',updateViewport);
window.visualViewport?.addEventListener('resize',updateViewport);
window.visualViewport?.addEventListener('scroll',updateViewport);
window.addEventListener('orientationchange', () => { initialHeight = window.innerHeight; setTimeout(updateViewport,150); });
document.querySelectorAll('[data-action]').forEach(button => button.addEventListener('click', () => action(button.dataset.action)));
document.querySelectorAll('[data-message]').forEach(button => button.addEventListener('click', () => sendMessage(button.dataset.message)));
document.querySelectorAll('[data-page]').forEach(button => button.addEventListener('click', () => page(button.dataset.page)));
$('refresh-files').addEventListener('click', loadFiles);
$('install').addEventListener('click', install); $('install-secondary').addEventListener('click', install);
$('install-native').addEventListener('click', install);
$('check-install').addEventListener('click', checkInstallStatus);
$('close-dialog').addEventListener('click', () => $('install-dialog').close());
$('logout').addEventListener('click', async () => { if (!confirm('解除这台手机的授权？下次需要重新输入配对码。')) return; try { await api('logout', {}); showPair(); } catch (error) { toast(error.message); } });
window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault(); installPrompt = event; refreshInstallUI();
  if ($('install-dialog').open) $('install-status').textContent = 'Chrome 已准备好安装，请点下方“安装 Coco”。';
});
window.addEventListener('appinstalled', () => {
  installedThisVisit = true; installPrompt = null; refreshInstallUI();
  $('display-mode').textContent = '已安装到桌面';
  $('install-dialog').close();
});
document.addEventListener('visibilitychange', () => { clearTimeout(pollTimer); if (document.hidden) { cancelVoice(); stopReading(); } else { updateViewport(); poll(); } });
window.addEventListener('online', poll);
if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('/sw.js').catch(() => {});
refreshInstallUI(); updateViewport();
window.cocoHandleBack = () => {
  if ($('install-dialog').open) { $('install-dialog').close(); return true; }
  if (voiceGesture || voiceUploading) { cancelVoice(); return true; }
  if (currentPage === 'chat' && historyView) { historyView = null; lastMessages = ''; page('history'); return true; }
  if (currentPage !== 'chat') { page('chat'); return true; }
  return false;
};
poll();
