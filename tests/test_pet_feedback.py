"""Air-feedback regressions, all offline and with finite simulation limits."""
import unittest,math,time
from pathlib import Path
from types import SimpleNamespace
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from butler.pet_model import PetModel
from butler.pet_render import PetRenderer
from butler.pet_service import PetService
from butler.pet_window import PetWindow


def tick(m,seconds):
    for _ in range(math.ceil(seconds/.01)):m.tick(.01)


def release(m,y=.3,vx=0,vy=.65):
    m.command({'type':'pointer','event':'grab'})
    m.command({'type':'pointer','event':'drag','x':.5,'y':y})
    m.command({'type':'pointer','event':'drop','vx':vx,'vy':vy})


class FeedbackTests(unittest.TestCase):
    def setUp(self):self.m=PetModel();self.m.roam='off'
    def test_up_apex_down_follow_velocity_not_fixed_timeline(self):
        release(self.m);phases=[]
        for _ in range(150):
            self.m.tick(.01)
            if self.m.mode=='fall':phases.append(self.m.snapshot()['feedback']['phase'])
        self.assertIn('rise',phases);self.assertIn('apex',phases);self.assertIn('descend',phases)
        self.assertLess(phases.index('rise'),phases.index('apex'));self.assertLess(phases.index('apex'),phases.index('descend'))
    def test_drop_without_upward_speed_does_not_fake_ascent(self):
        release(self.m,vy=0);phases=[]
        for _ in range(100):
            self.m.tick(.01);phases.append(self.m.snapshot()['feedback']['phase'])
        self.assertNotIn('rise',phases)
    def test_air_frames_are_real_and_change_limb_pose(self):
        release(self.m,vy=.8);files=set()
        for _ in range(90):
            self.m.tick(.01)
            if self.m.mode=='fall':files.add(self.m.snapshot()['feedback']['asset'])
        self.assertGreaterEqual(len(files),5)
        self.assertTrue(all('air-'in f for f in files))
    def test_dangling_is_not_idle_and_settles_when_hand_stops(self):
        self.m.command({'type':'pointer','event':'grab'});start=self.m.snapshot()['feedback']['asset']
        tick(self.m,1);settle=self.m.snapshot()['feedback']['asset'];tick(self.m,.5)
        self.assertNotEqual(start,settle);self.assertEqual(settle,self.m.snapshot()['feedback']['asset'])
    def test_drag_direction_selects_opposite_balancing_poses(self):
        self.m.command({'type':'pointer','event':'grab'});tick(self.m,.05)
        for i in range(8):
            self.m.command({'type':'pointer','event':'drag','x':.3+i*.05,'y':.2});tick(self.m,.03)
        self.assertLess(self.m.lean,-1.1);self.assertIn(self.m.snapshot()['feedback']['asset'].split('-')[-1],['2.png','3.png'])
    def test_normal_drop_never_dizzy_even_from_height(self):
        release(self.m,y=.6,vy=0);kinds=[]
        for _ in range(250):self.m.tick(.01);kinds.append(self.m.mode)
        self.assertIn('landing',kinds);self.assertNotIn('dizzy',kinds);self.assertEqual(self.m.mode,'idle')
    def test_hard_throw_has_short_sit_and_gets_up(self):
        release(self.m,y=.4,vx=.3,vy=-1.2);assets=[];modes=[]
        for _ in range(250):
            self.m.tick(.01);s=self.m.snapshot();modes.append(s['state']);assets.append(s['feedback']['asset'])
        self.assertIn('dizzy',modes);self.assertIn('feedback-v3-landing-6.png',assets);self.assertEqual(self.m.mode,'idle')
    def test_low_drop_skips_deep_crouch(self):
        release(self.m,y=.008,vy=0);frames=[]
        for _ in range(80):
            self.m.tick(.01);frames.append(self.m.snapshot()['feedback']['asset'])
        self.assertNotIn('feedback-v3-landing-1.png',frames);self.assertEqual(self.m.mode,'idle')
    def test_landing_has_contact_crouch_rebound_before_idle(self):
        release(self.m,y=.2,vy=0);frames=[]
        for _ in range(180):self.m.tick(.01);frames.append(self.m.snapshot()['feedback']['asset'])
        for i in range(5):self.assertIn('feedback-v3-landing-%d.png'%i,frames)
    def test_regrab_during_any_air_phase_is_immediate(self):
        for delay in [0,.3,.6]:
            release(self.m);tick(self.m,delay);self.m.command({'type':'pointer','event':'grab'})
            s=self.m.snapshot();self.assertEqual(s['state'],'drag');self.assertEqual(s['feedback']['phase'],'held');self.assertEqual(self.m.vy,0)
    def test_regrab_during_landing_discards_old_recovery(self):
        release(self.m,y=.04,vy=0);tick(self.m,.22);self.m.command({'type':'pointer','event':'grab'});tick(self.m,1)
        self.assertEqual(self.m.mode,'drag')
    def test_ceiling_prevents_lost_pet_without_freezing_gravity(self):
        self.m.command({'type':'pointer','event':'grab','ceiling':.4});self.m.command({'type':'pointer','event':'drag','x':.5,'y':.4});self.m.command({'type':'pointer','event':'drop','vy':1.2});tick(self.m,.05)
        self.assertLessEqual(self.m.y,.4);tick(self.m,2);self.assertEqual(self.m.y,0)
    def test_queued_ai_cannot_interrupt_or_replay_after_drop(self):
        release(self.m);r=self.m.command({'type':'action','action':'wave'},source='ai');self.assertFalse(r['ok']);tick(self.m,2);self.assertEqual(len(self.m.queue),0)


@unittest.skipUnless((Path(__file__).resolve().parents[1] / "pet/assets/manifest.json").is_file(),
                     "桌宠渲染测试需要本地素材")
class RenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.r=PetRenderer()
    def test_feedback_assets_are_loaded_and_not_idle(self):
        m=PetModel();idle=self.r.render(m.snapshot()).tobytes();m.command({'type':'pointer','event':'grab'})
        self.assertIn('held',self.r.asset(m.snapshot()));self.assertNotEqual(idle,self.r.render(m.snapshot()).tobytes())
    def test_all_feedback_frames_fit_have_alpha_and_are_distinct(self):
        import hashlib
        hashes=set()
        for group in self.r.manifest['feedback'].values():
            self.assertEqual(len(group['frames']),8)
            for name in group['frames']:
                im=self.r.images[name];bbox=im.getbbox();self.assertIsNotNone(bbox);self.assertEqual(im.getpixel((0,0))[3],0);self.assertGreater(bbox[0],0);self.assertLess(bbox[2],240);hashes.add(hashlib.sha256(im.tobytes()).hexdigest())
        self.assertEqual(len(hashes),24)
    def test_crouch_lowers_head_without_foot_sliding(self):
        images=self.r.images
        start=images['feedback-v3-landing-0.png'].getbbox();crouch=images['feedback-v3-landing-1.png'].getbbox()
        self.assertGreater(crouch[1],start[1]+10);self.assertAlmostEqual(crouch[3],start[3],delta=2)


class NativeInputTests(unittest.TestCase):
    def test_native_pointer_down_regrabs_air_without_waiting_for_move(self):
        service=PetService();release(service.model)
        window=object.__new__(PetWindow);window.service=service;window._hit=lambda _e:True
        window._down(SimpleNamespace(x_root=100,y_root=100))
        self.assertEqual(service.model.mode,'drag');self.assertTrue(window._dragging)
    def test_stale_release_samples_are_not_a_throw(self):
        service=PetService();service.model.command({'type':'pointer','event':'grab'});service.model.command({'type':'pointer','event':'drag','x':.5,'y':.3})
        window=object.__new__(PetWindow);window.service=service;window._press=(1,1,.5,.3,time.monotonic()-1);window._dragging=True
        window._samples=[(time.monotonic()-2,0,0),(time.monotonic()-1.8,100,100)];window._workarea=lambda:(0,0,1000,800)
        window._up(SimpleNamespace());self.assertEqual(service.model.release_speed,0)


if __name__=='__main__':unittest.main()
