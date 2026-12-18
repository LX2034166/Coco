"""Offline alpha format and safe fallback tests; no source-art changes."""
import sys,unittest
from pathlib import Path
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from butler.pet_alpha import premultiplied_bgra,opaque_cutout,WindowsAlphaSurface


class AlphaTests(unittest.TestCase):
    def test_fully_transparent_rgb_is_zero_not_black_matte(self):
        self.assertEqual(premultiplied_bgra(Image.new('RGBA',(1,1),(230,170,100,0))),bytes(4))
    def test_fractional_alpha_is_premultiplied_in_bgra_order(self):
        self.assertEqual(premultiplied_bgra(Image.new('RGBA',(1,1),(100,80,60,128))),bytes([30,40,50,128]))
    def test_opaque_pixels_keep_exact_color(self):
        self.assertEqual(premultiplied_bgra(Image.new('RGBA',(1,1),(10,20,30,255))),bytes([30,20,10,255]))
    def test_conversion_does_not_modify_source(self):
        im=Image.new('RGBA',(2,2),(100,80,60,123));before=im.tobytes()
        premultiplied_bgra(im);opaque_cutout(im);self.assertEqual(im.tobytes(),before)
    def test_fallback_has_no_partial_alpha_to_blend_against_key(self):
        im=Image.new('RGBA',(4,1));im.putdata([(100,80,60,a)for a in [0,127,128,255]])
        out=opaque_cutout(im);self.assertEqual(list(out.getchannel('A').tobytes()),[0,0,255,255])
        self.assertEqual(out.getpixel((2,0))[:3],(100,80,60))
    def test_closed_surface_does_not_present(self):
        surface=object.__new__(WindowsAlphaSurface);surface.dc=None
        with self.assertRaises(OSError):surface.present(Image.new('RGBA',(1,1)),0,0)


if __name__=='__main__':unittest.main()
