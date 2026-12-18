// Pure, bounded single-hand gesture rules. No camera, network, or storage here.
const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
const sub=(a,b)=>[a.x-b.x,a.y-b.y,(a.z??0)-(b.z??0)];
const length=a=>Math.hypot(...a);
const dot=(a,b)=>a.reduce((s,v,i)=>s+v*b[i],0);
const unit=a=>{const n=length(a)||1;return a.map(v=>v/n)};
const angle=(a,b,c)=>Math.acos(clamp(dot(unit(sub(a,b)),unit(sub(c,b))),-1,1))*180/Math.PI;
const wrap=a=>Math.atan2(Math.sin(a),Math.cos(a));
export function features(landmarks,world,handedness='Right',aspect=4/3){
 if(!landmarks||landmarks.length!==21||!world||world.length!==21)return null;
 if([...landmarks,...world].some(p=>!p||![p.x,p.y,p.z??0].every(Number.isFinite)))return null;
 const u=sub(world[5],world[0]),v=sub(world[17],world[0]);
 const normal=unit([u[1]*v[2]-u[2]*v[1],u[2]*v[0]-u[0]*v[2],u[0]*v[1]-u[1]*v[0]]);
 const curls=[5,9,13,17].map(i=>clamp((175-Math.min(angle(world[0],world[i],world[i+1]),angle(world[i],world[i+1],world[i+2])))/100,0,1));
 const pipAngles=[5,9,13,17].map(i=>angle(world[i],world[i+1],world[i+2]));
 const point=pipAngles[0]>150&&curls[0]<.34&&curls.slice(1).filter(c=>c>.36).length===3;
 const span=Math.hypot((landmarks[5].x-landmarks[17].x)*aspect,landmarks[5].y-landmarks[17].y);
 return {curls,normal,point,flat:pipAngles.every(a=>a>155)&&curls.every(c=>c<.48),handedness,span:Math.max(.025,span),
  tip:{x:(1-landmarks[8].x)*aspect,y:landmarks[8].y},wrist:{x:landmarks[0].x*aspect,y:landmarks[0].y}};
}
export function fitCircle(points){
 if(points.length<8)return null;
 const a=[[0,0,0,0],[0,0,0,0],[0,0,0,0]];
 for(const p of points){const v=[p.x,p.y,1],q=-(p.x*p.x+p.y*p.y);for(let i=0;i<3;i++){for(let j=0;j<3;j++)a[i][j]+=v[i]*v[j];a[i][3]+=v[i]*q}}
 for(let i=0;i<3;i++){let k=i;for(let j=i+1;j<3;j++)if(Math.abs(a[j][i])>Math.abs(a[k][i]))k=j;[a[k],a[i]]=[a[i],a[k]];const d=a[i][i];if(Math.abs(d)<1e-9)return null;for(let j=i;j<4;j++)a[i][j]/=d;for(let k=0;k<3;k++)if(k!==i){const m=a[k][i];for(let j=i;j<4;j++)a[k][j]-=m*a[i][j]}}
 const x=-a[0][3]/2,y=-a[1][3]/2,r=Math.sqrt(x*x+y*y-a[2][3]);if(!Number.isFinite(r)||r<=0)return null;
 const radial=points.map(p=>Math.hypot(p.x-x,p.y-y));const error=Math.sqrt(radial.reduce((s,n)=>s+(n-r)**2,0)/points.length)/r;
 let sweep=0,total=0;for(let i=1;i<points.length;i++){const d=wrap(Math.atan2(points[i].y-y,points[i].x-x)-Math.atan2(points[i-1].y-y,points[i-1].x-x));sweep+=d;total+=Math.abs(d)}
 return {x,y,r,error,sweep,consistency:Math.abs(sweep)/Math.max(.001,total)};
}
export class GestureEngine{
 constructor(){this.reference=null;this.calibrating=false;this.calibrateAfter=0;this.calibrateSince=null;this.flatSince=null;this.prepared=false;this.latched=true;this.points=[];this.circle=null;this.lastAngle=0;this.lastMovement=0;this.lastSeen=0;this.lastTime=0;this.curlSince=null;this.wristBase=null;this.selected=null}
 calibrate(now){this.reference=null;this.calibrating=true;this.calibrateAfter=now+2400;this.calibrateSince=null;this.flatSince=null;this.prepared=false;this.latched=true;this.points=[];this.circle=null}
 clearMotion(events){if(this.circle||this.prepared)events.push({event:'stop'});this.circle=null;this.points=[];this.prepared=false;this.flatSince=null;this.curlSince=null}
 update(f,now,blocked=false){
  const events=[];const dt=Math.max(16,Math.min(200,now-this.lastTime));this.lastTime=now;
  const result=(phase,detail)=>({events,phase,detail,calibrated:!!this.reference,calibrating:this.calibrating});
  if(!f){if(now-this.lastSeen>280)this.clearMotion(events);return result('waiting','把一只手放到画面中央')}
  this.lastSeen=now;
  if(blocked){this.clearMotion(events);return result('blocked','鼠标操作或当前动作优先；完成后重新摆手势')}
  if(this.calibrating){
   if(now<this.calibrateAfter)return result('calibrating','掌心朝上、四指伸直：'+Math.ceil((this.calibrateAfter-now)/1000));
   if(f.flat&&Math.abs(f.normal[1])>.25){if(this.calibrateSince===null)this.calibrateSince=now;
    if(now-this.calibrateSince>=280){this.reference={normal:[...f.normal],curls:[...f.curls],handedness:f.handedness};this.calibrating=false;this.latched=false;this.flatSince=now;this.wristBase=f.wrist}
   }else this.calibrateSince=null;
   if(this.calibrating&&!f.point)return result('calibrating','保持掌心朝上并略朝镜头倾斜，让四指伸直可见');
  }
  if(f.point){
   if(this.prepared){events.push({event:'stop'});this.prepared=false}this.flatSince=null;this.curlSince=null;
   const p={...f.tip,time:now};this.points=this.points.filter(p=>now-p.time<1600);this.points.push(p);if(this.points.length>48)this.points.shift();
   if(!this.circle){const circle=fitCircle(this.points);
    if(circle&&circle.r>f.span*.35&&circle.r<f.span*3&&circle.error<.20&&Math.abs(circle.sweep)>2.1&&circle.consistency>.82){this.circle=circle;this.lastAngle=Math.atan2(p.y-circle.y,p.x-circle.x);this.lastMovement=now;events.push({event:'spin',delta:Math.sign(circle.sweep)*.22});return result('spin','跟着你的画圈方向转动')}
    return result('point',this.reference?'食指画圈：先画出一段圆弧':'食指画圈可直接转；起跳请先校准')
   }
   const c=this.circle,a=Math.atan2(p.y-c.y,p.x-c.x),d=wrap(a-this.lastAngle);this.lastAngle=a;
   if(Math.abs(Math.hypot(p.x-c.x,p.y-c.y)-c.r)>c.r*.65){this.clearMotion(events);return result('point','圈偏离了，重新画一个小圆')}
   if(Math.abs(d)>.018){this.lastMovement=now;events.push({event:'spin',delta:clamp(d,-.65,.65)})}
   if(now-this.lastMovement>180){this.clearMotion(events);return result('point','停手：正在轻轻转回正面')}
   return result('spin','画快转快、画慢转慢；反向画圈即反转')
  }
  if(this.circle)this.clearMotion(events);else this.points=[];
  if(!this.reference)return result('waiting','起跳需要先校准：掌心朝上、四指伸直');
  if(this.reference.handedness!==f.handedness){this.clearMotion(events);return result('waiting','换手后请重新校准起跳')}
  const palm=dot(this.reference.normal,f.normal)>.68&&Math.abs(f.normal[1])>.22;
  if(!palm){this.clearMotion(events);return result('waiting','掌心朝上，不要翻转成手背朝上')}
  const deltas=f.curls.map((v,i)=>v-this.reference.curls[i]);const mean=deltas.reduce((a,b)=>a+b,0)/4;
  const straight=deltas.every(c=>c<.13);
  if(straight){
   this.curlSince=null;if(this.flatSince===null)this.flatSince=now;
   if(now-this.flatSince>200){this.latched=false;this.wristBase=f.wrist;if(!this.prepared){events.push({event:'prepare'});this.prepared=true}}
   return result('ready','四指一起向上勾起；手腕不必上移')
  }
  this.flatSince=null;
  if(this.curlSince===null)this.curlSince=now-dt;
  const elapsed=now-this.curlSince,moved=this.wristBase?Math.hypot(f.wrist.x-this.wristBase.x,f.wrist.y-this.wristBase.y):0;
  if(!this.latched&&mean>.26&&deltas.filter(c=>c>.20).length>=3&&elapsed<1000&&moved<f.span*.65){
   const rate=mean/Math.max(.08,elapsed/1000);events.push({event:'jump',power:clamp(.38+rate*.18,.45,1)});this.latched=true;this.prepared=false;return result('jump','跳起来！伸直四指复位后才能再次起跳')
  }
  return result(this.prepared?'ready':'waiting',this.latched?'伸直四指复位，落地后再跳':'四指一起上勾，不是整只手向上抬')
 }
}
