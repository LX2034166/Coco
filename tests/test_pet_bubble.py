"""Bounded offline layout, palette and alpha checks for the selected B/A bubble."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from butler.pet_bubble import layout_text,render_bubble,place_bubble,font


class BubbleTests(unittest.TestCase):
    def test_short_message_has_compact_single_line(self):
        result=layout_text('哎呀，轻一点～');self.assertEqual(result.lines,('哎呀，轻一点～',));self.assertEqual(result.width,208);self.assertFalse(result.truncated)
    def test_chinese_wraps_without_losing_characters(self):
        text='我在这里陪着你。忙完了，也记得休息一下呀。';result=layout_text(text)
        self.assertEqual(''.join(result.lines),text);self.assertGreater(len(result.lines),1)
        self.assertTrue(all(font(result.font_size).getlength(line)<=result.width-64 for line in result.lines))
    def test_explicit_newlines_and_blank_line_survive(self):
        self.assertEqual(layout_text('你好\n\nCoco').lines,('你好','','Coco'))
    def test_maximum_model_message_fits_normal_workarea(self):
        result=layout_text('好'*240,300,700);self.assertEqual(''.join(result.lines),'好'*240);self.assertFalse(result.truncated);self.assertLessEqual(result.height,700)
    def test_very_long_ascii_token_wraps(self):
        text='W'*240;result=layout_text(text,300,700);self.assertEqual(''.join(result.lines),text);self.assertLessEqual(result.width,300)
    def test_small_height_uses_explicit_ellipsis(self):
        result=layout_text('好'*240,220,120);self.assertTrue(result.truncated);self.assertTrue(result.lines[-1].endswith('…'));self.assertLessEqual(result.height,120)
    def test_transparent_corners_and_alpha_are_real(self):
        result=layout_text('哎呀，轻一点～');im=render_bubble(result)
        self.assertEqual(im.mode,'RGBA');self.assertEqual(im.size,(result.width,result.height));self.assertEqual(im.getpixel((0,0))[3],0)
        self.assertTrue(any(0<a<255 for a in im.getchannel('A').tobytes()))
    def test_pearl_lilac_not_original_ice_cyan_palette(self):
        im=render_bubble(layout_text(''));r,g,b,a=im.getpixel((100,45))
        self.assertGreater(b,r);self.assertGreater(r,g);self.assertGreater(r,220);self.assertGreater(a,240)
    def test_all_six_tail_directions_render_and_differ(self):
        import hashlib
        hashes={hashlib.sha256(render_bubble(layout_text('你好'),side).tobytes()).hexdigest()for side in ['bottom-right','bottom-left','top-right','top-left','left','right']}
        self.assertEqual(len(hashes),6)
    def test_preferred_bubble_is_above_and_not_over_face(self):
        layout=layout_text('你好');x,y,tail=place_bubble(layout,(500,400,710,650),(0,0,1000,760))
        self.assertLessEqual(y+layout.height,392);self.assertEqual(tail,'bottom-right');self.assertGreaterEqual(x,0)
    def test_at_top_edge_bubble_moves_to_side(self):
        layout=layout_text('你好');x,y,tail=place_bubble(layout,(500,6,710,256),(0,0,1000,760))
        self.assertEqual(tail,'right');self.assertLessEqual(x+layout.width,490);self.assertGreaterEqual(y,0)
    def test_near_corners_stays_in_workarea(self):
        layout=layout_text('你好')
        for rect in [(5,5,210,255),(790,5,995,255),(5,495,210,745),(790,495,995,745)]:
            x,y,_=place_bubble(layout,rect,(0,0,1000,760));self.assertGreaterEqual(x,0);self.assertGreaterEqual(y,0);self.assertLessEqual(x+layout.width,1000);self.assertLessEqual(y+layout.height,760)


if __name__=='__main__':unittest.main()
