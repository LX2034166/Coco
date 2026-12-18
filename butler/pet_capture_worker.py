"""Isolated native camera owner. JSON lines only on stdout; no disk recording."""
from pathlib import Path
import argparse,base64,json,sys,threading,time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pet/vendor/native'))


def emit(data):
    print(json.dumps(data,ensure_ascii=True),flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--image');args=parser.parse_args()
    import cv2,mediapipe as mp
    from .pet_native_gestures import NativeGestures,features
    options=mp.tasks.vision.HandLandmarkerOptions(base_options=mp.tasks.BaseOptions(model_asset_path=str(ROOT/'pet/vendor/mediapipe/hand_landmarker.task')),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,num_hands=2,min_hand_detection_confidence=.6,min_hand_presence_confidence=.6,min_tracking_confidence=.55)
    control=dict(stop=False,calibrate=False,blocked=False,fullscreen=False)
    def commands():
        try:
            for line in sys.stdin:
                if len(line)>512:continue
                item=json.loads(line)
                for k in control:
                    if k in item and type(item[k])is bool:control[k]=item[k]
                if control['stop']:return
        except (ValueError,OSError):pass
        control['stop']=True
    if not args.image:threading.Thread(target=commands,daemon=True).start()
    capture=None
    try:
        with mp.tasks.vision.HandLandmarker.create_from_options(options)as detector:
            if not args.image:
                capture=cv2.VideoCapture(0,cv2.CAP_DSHOW)
                capture.set(cv2.CAP_PROP_FRAME_WIDTH,640);capture.set(cv2.CAP_PROP_FRAME_HEIGHT,480)
                capture.set(cv2.CAP_PROP_BUFFERSIZE,1)
                if not capture.isOpened():raise RuntimeError('无法打开摄像头，请检查 Windows 摄像头权限或其他程序占用')
            engine=NativeGestures();last=None;last_hand=None;failures=0
            emit(dict(type='ready'))
            while not control['stop']:
                if args.image:
                    frame=cv2.imread(args.image)
                    if frame is None:raise RuntimeError('测试图片不可读')
                else:
                    ok,frame=capture.read()
                    if not ok:
                        failures+=1
                        if failures>=8:raise RuntimeError('摄像头连续丢帧，控制已停止')
                        time.sleep(.03);continue
                failures=0;now=time.monotonic();started=now
                if control['calibrate']:engine.calibrate(now);control['calibrate']=False
                rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
                result=detector.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB,data=rgb),int(now*1000))
                index=0
                if last is not None and len(result.hand_landmarks)>1:
                    index=min(range(len(result.hand_landmarks)),key=lambda i:(result.hand_landmarks[i][0].x-last.x)**2+(result.hand_landmarks[i][0].y-last.y)**2+(0 if result.handedness[i][0].category_name==last_hand else .1))
                lm=result.hand_landmarks[index]if result.hand_landmarks else None
                if lm:
                    last=lm[0];last_hand=result.handedness[index][0].category_name
                f=features(lm,result.hand_world_landmarks[index],last_hand,frame.shape[1]/frame.shape[0])if lm else None
                gesture=engine.update(f,now,control['blocked'],control['fullscreen'])
                preview=cv2.resize(frame,(320,240))
                if lm:
                    for p in lm:cv2.circle(preview,(int(p.x*320),int(p.y*240)),2,(225,180,140),-1)
                _,jpg=cv2.imencode('.jpg',cv2.flip(preview,1),[cv2.IMWRITE_JPEG_QUALITY,65])
                emit(dict(type='result',**gesture,preview=base64.b64encode(jpg).decode('ascii'),points=len(lm)if lm else 0,inferenceMs=round((time.monotonic()-started)*1000,1)))
                if args.image:break
                time.sleep(.012)
    finally:
        if capture is not None:capture.release()


if __name__=='__main__':
    try:main()
    except Exception as error:emit(dict(type='error',detail=str(error)));raise SystemExit(1)
