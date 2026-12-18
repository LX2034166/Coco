// Classic Worker lets the pinned MediaPipe WASM loader use importScripts safely.
var exports={};
importScripts('/vendor/mediapipe/vision_bundle.cjs');
let detector=null,engine=null,ready=false,lastWrist=null,lastHand=null,canvas=null;
self.onmessage=async e=>{
 const m=e.data;
 try{
  if(m.type==='init'){
   const {GestureEngine}=await import('/gesture-engine.mjs');engine=new GestureEngine();
   const vision=await exports.FilesetResolver.forVisionTasks('/vendor/mediapipe/wasm');
   detector=await exports.HandLandmarker.createFromOptions(vision,{baseOptions:{modelAssetPath:'/vendor/mediapipe/hand_landmarker.task',delegate:'CPU'},runningMode:'VIDEO',numHands:2,minHandDetectionConfidence:.6,minHandPresenceConfidence:.6,minTrackingConfidence:.55});
   ready=true;self.postMessage({type:'ready'});return
  }
  if(m.type==='calibrate'){engine?.calibrate(m.time);return}
  if(m.type!=='frame'||!ready){m.bitmap?.close();return}
  const start=performance.now();if(!canvas||canvas.width!==m.bitmap.width||canvas.height!==m.bitmap.height)canvas=new OffscreenCanvas(m.bitmap.width,m.bitmap.height);
  canvas.getContext('2d').drawImage(m.bitmap,0,0);m.bitmap.close();
  const result=detector.detectForVideo(canvas,m.time);
  let index=0;
  if(lastWrist&&result.landmarks.length>1){let best=Infinity;result.landmarks.forEach((lm,i)=>{const d=Math.hypot(lm[0].x-lastWrist.x,lm[0].y-lastWrist.y)+(result.handedness[i]?.[0]?.categoryName===lastHand?0:.15);if(d<best){best=d;index=i}})}
  const lm=result.landmarks[index]||null,world=result.worldLandmarks[index]||null,hand=result.handedness[index]?.[0];
  if(lm){lastWrist=lm[0];lastHand=hand?.categoryName||'Right'}
  const {features}=await import('/gesture-engine.mjs');const f=lm&&hand?.score>=.55?features(lm,world,lastHand,canvas.width/canvas.height):null;
  const gesture=engine.update(f,m.time,m.blocked);
  self.postMessage({type:'result',...gesture,landmarks:lm,handedness:lm?lastHand:null,inferenceMs:performance.now()-start,time:m.time})
 }catch(error){m.bitmap?.close();self.postMessage({type:'error',message:error?.message||String(error)})}
};
