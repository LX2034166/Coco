// Camera pixels stay in this browser/Worker. Only derived controls go to loopback.
const $=s=>document.querySelector(s),video=$('#hand-video'),overlay=$('#hand-overlay'),draw=overlay.getContext('2d');
const phases={off:'未开启',waiting:'等待手势',point:'画圈准备',calibrating:'起跳校准',ready:'起跳准备',spin:'转圈中',jump:'起跳',blocked:'鼠标 / 当前动作优先'};
const connections=[[0,1],[1,2],[2,3],[3,4],[0,5],[5,6],[6,7],[7,8],[5,9],[9,10],[10,11],[11,12],[9,13],[13,14],[14,15],[15,16],[13,17],[0,17],[17,18],[18,19],[19,20]];
class CameraClient{
 constructor(){this.active=false;this.starting=false;this.generation=0;this.stream=null;this.worker=null;this.pending=[];this.sending=false;this.seq=0;this.phase='off';this.lastResult=0;this.busy=false;this.lastVideo=-1;this.failures=0;this.lastSend=0;this.raf=null;this.timer=null;this.client='';this.abort=null;this.cancelStart=null}
 ui(detail='摄像头默认关闭，画面不上传、不录制'){
  $('#camera-toggle').disabled=this.active||this.starting;$('#camera-stop').disabled=!this.active&&!this.starting;$('#camera-calibrate').disabled=!this.active;
  $('#camera-toggle').textContent=this.starting?'正在准备…':'开启摄像头';$('#gesture-state').textContent=phases[this.phase]||this.phase;$('#camera-detail').textContent=detail;
  $('#camera').classList.toggle('camera-active',this.active);$('#camera-placeholder').hidden=!!this.stream;$('#camera-led').classList.toggle('on',this.active);
 }
 async post(data,signal){const response=await fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json','X-Coco-Pet':'1'},body:JSON.stringify(data),signal});const value=await response.json();if(!response.ok||!value.ok)throw Error(value.reason||'本地控制接口拒绝了请求');return value}
 async start(){
  if(this.active||this.starting)return;
  if(!window.cocoPet?.state){this.ui('桌宠连接尚未就绪，请稍后再试');return}
  const generation=++this.generation;this.starting=true;this.phase='waiting';this.client=crypto.randomUUID();this.seq=0;this.pending=[];const client=this.client;this.ui('请允许摄像头权限；不需要麦克风');
  try{
   const stream=await navigator.mediaDevices.getUserMedia({audio:false,video:{width:{ideal:640},height:{ideal:480},frameRate:{ideal:30,max:30},facingMode:'user'}});
   if(generation!==this.generation){stream.getTracks().forEach(t=>t.stop());return}
   this.stream=stream;video.srcObject=stream;await video.play();this.ui('摄像头已开启，正在加载本地手部识别器…');
   const worker=new Worker('/gesture-worker.js');this.worker=worker;
   await new Promise((resolve,reject)=>{const timeout=setTimeout(()=>reject(Error('识别器启动超时，请关闭后重试')),25000);this.cancelStart=()=>{clearTimeout(timeout);reject(Error('启动已取消'))};worker.onmessage=e=>{if(e.data.type==='ready'){clearTimeout(timeout);resolve()}else if(e.data.type==='error'){clearTimeout(timeout);reject(Error(e.data.message))}};worker.onerror=e=>{clearTimeout(timeout);reject(Error(e.message||'识别器无法运行'))};worker.postMessage({type:'init'})});
   if(generation!==this.generation)return;this.cancelStart=null;
   await this.post({type:'camera',event:'enable',client},AbortSignal.timeout(2500));if(generation!==this.generation){fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json','X-Coco-Pet':'1'},body:JSON.stringify({type:'camera',event:'disable',client}),keepalive:true}).catch(()=>{});return}
   this.starting=false;this.active=true;this.busy=false;this.lastVideo=-1;this.lastResult=performance.now();this.failures=0;
   worker.onmessage=e=>this.consume(e.data);worker.onerror=e=>this.stop('识别器异常：'+(e.message||'请重试'));
   this.calibrate();this.timer=setInterval(()=>{if(!this.active)return;if(performance.now()-this.lastResult>5000){this.stop('识别响应超时，已安全关闭摄像头');return}this.enqueue({event:'status',phase:this.phase})},300);
   this.ui('本地识别已就绪；请先校准掌心朝上的姿态');this.frame();
  }catch(error){if(generation!==this.generation)return;const message={NotAllowedError:'摄像头权限未允许，请在浏览器地址栏授权',NotFoundError:'没有找到可用摄像头',NotReadableError:'摄像头可能正被其他程序占用'}[error.name]||error.message;this.stop(message)}
 }
 calibrate(){if(!this.active)return;this.phase='calibrating';this.enqueue({event:'stop'});this.worker.postMessage({type:'calibrate',time:performance.now()});this.ui('3 秒后开始：掌心朝上、四指伸直，稍微朝镜头倾斜')}
 consume(result){
  if(!this.active)return;
  if(result.type==='error'){this.stop('识别失败：'+result.message);return}if(result.type!=='result')return;
  this.busy=false;const now=performance.now(),gap=now-this.lastResult;this.lastResult=now;this.phase=window.cocoPet?.state?.camera?.controlled==='jump'?'jump':result.phase;
  $('#camera-fps').textContent=gap>0?Math.min(60,Math.round(1000/gap))+' FPS':'—';$('#camera-latency').textContent=Math.round(result.inferenceMs)+' ms';
  $('#camera-hand').textContent=result.handedness==='Left'?'左手':result.handedness==='Right'?'右手':'未检测到手';
  $('#camera-calibration').textContent=result.calibrated?'起跳已校准':'起跳待校准';
  this.ui(this.phase==='jump'?'正在跳跃；伸直四指复位，落地后可再跳':result.detail);this.skeleton(result.landmarks);for(const event of result.events)this.enqueue({...event,phase:this.phase});
 }
 enqueue(event){
  if(!this.active)return;
  if(event.event==='spin'&&this.pending.at(-1)?.event==='spin')this.pending.at(-1).delta=Math.max(-.8,Math.min(.8,this.pending.at(-1).delta+event.delta));
  else if(event.event==='status'){if(!this.pending.some(e=>e.event==='status'))this.pending.push(event)}
  else{if(event.event==='stop')this.pending=this.pending.filter(e=>!['spin','prepare'].includes(e.event));this.pending.push(event)}
  if(this.pending.length>6){this.stop('控制连接过慢，已停止摄像头以避免动作积压');return}this.pump()
 }
 async pump(){
  if(this.sending||!this.active||!this.pending.length)return;this.sending=true;const generation=this.generation,event=this.pending.shift();const abort=new AbortController();this.abort=abort;const timeout=setTimeout(()=>abort.abort(),1200);
  try{await this.post({type:'gesture',client:this.client,seq:this.seq++,...event},abort.signal);this.failures=0}
  catch(error){if(generation===this.generation&&++this.failures>=3)this.stop('本地桌宠连接中断，摄像头已关闭')}
  finally{clearTimeout(timeout);if(generation===this.generation){this.sending=false;if(this.active)this.pump()}}
 }
 frame(){
  if(!this.active)return;this.raf=requestAnimationFrame(()=>this.frame());
  if(this.busy||video.readyState<2||video.currentTime===this.lastVideo)return;
  this.busy=true;this.lastVideo=video.currentTime;const generation=this.generation,time=performance.now();
  createImageBitmap(video).then(bitmap=>{if(!this.active||generation!==this.generation){bitmap.close();return}this.worker.postMessage({type:'frame',bitmap,time,blocked:!!window.cocoPet?.state?.camera?.blocked},[bitmap])}).catch(e=>this.stop('无法读取摄像头帧：'+e.message));
 }
 skeleton(points){
  const width=video.videoWidth||640,height=video.videoHeight||480;if(overlay.width!==width||overlay.height!==height){overlay.width=width;overlay.height=height}draw.clearRect(0,0,width,height);if(!points)return;
  draw.strokeStyle='rgba(221,204,155,.9)';draw.lineWidth=2;for(const [a,b]of connections){draw.beginPath();draw.moveTo(points[a].x*width,points[a].y*height);draw.lineTo(points[b].x*width,points[b].y*height);draw.stroke()}
  points.forEach((p,i)=>{draw.fillStyle=i===8?'#f7d99c':'#d6cff6';draw.beginPath();draw.arc(p.x*width,p.y*height,i===8?5:3,0,Math.PI*2);draw.fill()});
 }
 stop(detail='摄像头已关闭；未采集画面'){
  const client=this.client;const owned=this.active;this.generation++;this.cancelStart?.();this.cancelStart=null;this.active=false;this.starting=false;this.phase='off';this.pending=[];this.abort?.abort();this.sending=false;
  if(this.raf!==null)cancelAnimationFrame(this.raf);clearInterval(this.timer);this.timer=null;this.worker?.terminate();this.worker=null;
  this.stream?.getTracks().forEach(t=>t.stop());this.stream=null;video.srcObject=null;draw.clearRect(0,0,overlay.width,overlay.height);
  $('#camera-fps').textContent='—';$('#camera-latency').textContent='—';$('#camera-hand').textContent='未检测到手';this.ui(detail);
  if(owned)fetch('/api/command',{method:'POST',headers:{'Content-Type':'application/json','X-Coco-Pet':'1'},body:JSON.stringify({type:'camera',event:'disable',client}),keepalive:true}).catch(()=>{});
 }
}
const camera=new CameraClient();$('#camera-toggle').onclick=()=>camera.start();$('#camera-stop').onclick=()=>camera.stop();$('#camera-calibrate').onclick=()=>camera.calibrate();
window.addEventListener('pagehide',()=>camera.stop('页面关闭，摄像头已释放'),{once:true});document.addEventListener('visibilitychange',()=>{if(document.hidden&&(camera.active||camera.starting))camera.stop('页面已转到后台，摄像头已安全关闭')});
window.cocoCamera={start:()=>camera.start(),stop:()=>camera.stop(),get active(){return camera.active},get phase(){return camera.phase}};camera.ui();
