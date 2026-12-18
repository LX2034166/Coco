"""Offline rule and lifecycle regressions. Never opens a physical camera."""
import copy,math,sys,unittest
from pathlib import Path
from unittest.mock import patch,Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from butler.pet_native_gestures import NativeGestures,circle_fit
from butler.pet_native_camera import NativeCamera
from butler.pet_local_commands import parse
from butler.pet_service import PetService


def hand(curl=0,normal=None,point=False,side='Right'):
    normal=normal or(0,0,1 if side=='Left'else-1)
    return dict(curls=[curl]*4,normal=list(normal),flat=curl<.2,point=point,handedness=side,span=.15,thumb=1.5,tip=[.5,.5],wrist=[.5,.6])


def hold(engine,f,start,fullscreen=False):
    events=[]
    for i in range(7):events+=engine.update(f,start+i*.05,fullscreen=fullscreen)['events']
    return events


class NativeGestureTests(unittest.TestCase):
    def test_open_alone_does_not_enter(self):
        e=NativeGestures();self.assertEqual(hold(e,hand(),1),[])
    def test_close_open_enters_once(self):
        e=NativeGestures();hold(e,hand(1),1)
        events=hold(e,hand(),1.5);self.assertEqual(events,[dict(event='fullscreen',value=True)])
        self.assertEqual(hold(e,hand(),2,True),[])
    def test_open_close_exits(self):
        e=NativeGestures();hold(e,hand(),1,True)
        self.assertEqual(hold(e,hand(1),1.5,True),[dict(event='fullscreen',value=False)])
    def test_back_of_hand_never_switches(self):
        e=NativeGestures();hold(e,hand(1,(0,0,1)),1)
        self.assertEqual(hold(e,hand(0,(0,0,1)),1.5),[])
    def test_quick_flicker_not_switch(self):
        e=NativeGestures()
        for i in range(8):self.assertEqual(e.update(hand(i%2),1+i*.05)['events'],[])
    def test_palm_up_never_switches(self):
        e=NativeGestures();hold(e,hand(1,(0,1,0)),1)
        self.assertEqual(hold(e,hand(0,(0,1,0)),1.5),[])
    def test_tracking_loss_disarms(self):
        e=NativeGestures();hold(e,hand(1),1);e.update(None,2)
        self.assertEqual(hold(e,hand(),2.4),[])
    def test_switching_hand_disarms(self):
        e=NativeGestures();hold(e,hand(1),1)
        self.assertEqual(hold(e,hand(side='Left'),1.5),[])
    def test_mouse_blocks_switch(self):
        e=NativeGestures();hold(e,hand(1),1);e.update(hand(),1.5,True)
        self.assertEqual(hold(e,hand(),2),[])
    def test_cooldown(self):
        e=NativeGestures();hold(e,hand(1),1);hold(e,hand(),1.5)
        self.assertEqual(hold(e,hand(1),1.9,True),[])
    def test_jump_requires_calibration(self):
        e=NativeGestures();hold(e,hand(0,(0,1,0)),1)
        self.assertFalse(any(x['event']=='jump'for x in hold(e,hand(.6,(0,1,0)),1.5)))
    def test_calibrated_jump_and_rearm(self):
        e=NativeGestures();e.calibrate(0);hold(e,hand(0,(0,1,0)),2.5);hold(e,hand(0,(0,1,0)),2.9)
        events=hold(e,hand(.6,(0,1,0)),3.3);self.assertEqual(sum(x['event']=='jump'for x in events),1)
        self.assertEqual(hold(e,hand(.6,(0,1,0)),3.8),[])
        hold(e,hand(0,(0,1,0)),4.3)
        self.assertEqual(sum(x['event']=='jump'for x in hold(e,hand(.6,(0,1,0)),4.7)),1)
    def test_wrist_translation_does_not_jump(self):
        e=NativeGestures();e.calibrate(0);hold(e,hand(0,(0,1,0)),2.5);hold(e,hand(0,(0,1,0)),2.9)
        h=hand(.6,(0,1,0));h['wrist']=[.5,.1]
        self.assertFalse(any(x['event']=='jump'for x in hold(e,h,3.3)))
    def test_circle_both_directions(self):
        for direction in (1,-1):
            e=NativeGestures();events=[]
            for i in range(30):
                f=hand(.8,point=True);f['curls'][0]=0;f['flat']=False
                a=i*.15*direction;f['tip']=[.5+.15*math.cos(a),.5+.15*math.sin(a)]
                events+=e.update(f,1+i*.04)['events']
            spin=[x for x in events if x['event']=='spin'];self.assertTrue(spin);self.assertTrue(all(x['delta']*direction>0 for x in spin))
    def test_line_is_not_circle(self):
        self.assertIsNone(circle_fit([(i*.01,.5)for i in range(15)]))
    def test_voice_phrases_exact(self):
        self.assertEqual(parse('Coco，打开摄像头控制模式。'),'camera_start')
        self.assertEqual(parse('关闭摄像头控制'),'camera_stop')
        self.assertEqual(parse('请进入全屏'),'fullscreen')
        self.assertIsNone(parse('不要打开摄像头控制'))
        self.assertIsNone(parse('别人说打开摄像头控制是什么意思'))
    def test_service_queue_and_view(self):
        s=PetService();self.assertFalse(s.fullscreen);s.set_fullscreen(True)
        self.assertTrue(s.snapshot()['fullscreen']);self.assertFalse(s.model.camera.enabled)
        for i in range(16):self.assertTrue(s.request_native('fullscreen'))
        self.assertFalse(s.request_native('fullscreen'))
        with self.assertRaises(ValueError):s.set_fullscreen(1)
    def test_native_default_off(self):
        c=NativeCamera(PetService());self.assertIsNone(c.process);self.assertFalse(c.active)
        c.stop();self.assertIsNone(c.process)
    def test_native_events_and_shutdown(self):
        s=PetService();c=NativeCamera(s);p=Mock();p.poll.return_value=None;p.wait.return_value=0
        c.process=p;c.pending=[dict(type='ready')];c.received=1
        with patch('butler.pet_native_camera.time.monotonic',return_value=1):c.update()
        self.assertTrue(c.active);self.assertTrue(s.model.camera.enabled)
        c.pending=[dict(event='fullscreen',value=True)];c.update();self.assertTrue(s.fullscreen)
        c.stop();self.assertFalse(s.model.camera.enabled);self.assertIsNone(c.process);p.wait.assert_called()


@unittest.skipUnless((Path(__file__).resolve().parents[1] / "pet/assets/manifest.json").is_file(),
                     "桌宠渲染测试需要本地素材")
class NativeStageRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from butler.pet_stage import StageRenderer
        cls.renderer=StageRenderer((960,540))
    def test_every_action_renders_visible_character(self):
        s=PetService()
        for action in ('idle','wave','heart','jump','spin','peace','walk','run','sleep','wake'):
            s.model._start(action);s.model.tick(.05)
            im,dy=self.renderer.character(s.snapshot())
            self.assertEqual(im.size,(640,960));self.assertIsNotNone(im.getbbox())
            self.assertEqual(self.renderer.render(s.snapshot()).size,(960,540))
    def test_old_camera_rotation_state_cannot_revive_withdrawn_stage_turns(self):
        s=PetService();s.command(dict(type='camera',event='enable',client='unit-stage'))
        s.command(dict(type='gesture',event='spin',delta=.8,client='unit-stage',seq=1))
        a,_=self.renderer.character(s.snapshot())
        b,_=self.renderer.character(dict(s.snapshot(),state='idle'))
        self.assertEqual(a.tobytes(),b.tobytes())
    def test_small_jump_smaller_vertical_displacement(self):
        offsets=[]
        for power in (1.,.45):
            s=PetService();s.command(dict(type='camera',event='enable',client='render-power'))
            s.command(dict(type='gesture',event='jump',client='render-power',seq=1,power=power));s.model.age=.5
            _,dy=self.renderer.character(s.snapshot());offsets.append(dy)
        a,b=offsets
        self.assertGreater(b,a)
    def test_transition_and_background(self):
        s=PetService();self.assertEqual(self.renderer.render(s.snapshot(),0).tobytes(),self.renderer.background.tobytes())
        self.assertNotEqual(self.renderer.render(s.snapshot(),1).tobytes(),self.renderer.background.tobytes())


if __name__=='__main__':unittest.main()
