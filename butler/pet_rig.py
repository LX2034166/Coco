"""Anatomical foreground layers and foot/hip anchored motion for the stage."""
import math
from PIL import Image, ImageDraw
from .pet_model import STAGE_TIMES


def smooth(t):
    t=max(0.,min(1.,t));return t*t*(3-2*t)


class WaveRig:
    """Registration and timing of the five drawn arm poses and their in-betweens."""
    region = (54, 144, 312, 496)

    def __init__(self, source, sheet):
        self.source = source
        width, height = 258, 352
        if sheet.size != (5 * width, 5 * height):
            raise ValueError('挥手图集尺寸无效')
        self.frames = []
        for index in range(25):
            x, y = index % 5 * width, index // 5 * height
            self.frames.append(sheet.crop((x, y, x + width, y + height)))

    def render(self, age, duration=None, reduced=False):
        duration = STAGE_TIMES['wave'] if duration is None else duration
        t = max(0., min(1., age / duration))
        if t < .30:
            index = round(16 * smooth(t / .30))
        elif t > .70:
            index = round(16 * smooth((1 - t) / .30))
        else:
            swing = math.sin(math.pi * 2 * (t - .30) / .40) ** 2
            index = 16 + round((3 if reduced else 8) * swing)
        frame = self.source.copy()
        if index:
            frame.paste(self.frames[index], self.region)
        return frame


def jump_motion(age,power=1.,duration=STAGE_TIMES['jump']):
    """Grounded anticipation, ballistic flight, grounded landing; no pose switches."""
    power=max(.45,min(1.,power));t=max(0.,min(1.,age/duration))
    if t<.18:
        return dict(phase='anticipation',height=0.,bend=64*smooth(t/.18),footLift=0.)
    if t<.26:
        return dict(phase='takeoff',height=0.,bend=64*(1-smooth((t-.18)/.08)),footLift=0.)
    if t<.76:
        f=(t-.26)/.50
        return dict(phase='rise'if f<.5 else'fall',height=(115+65*power)*4*f*(1-f),bend=0.,footLift=72*math.sin(math.pi*f)**2)
    landing=(t-.76)/.24
    bend=55*smooth(landing/.22)if landing<.22 else 55*(1-smooth((landing-.22)/.78))
    return dict(phase='landing'if landing<.4 else'settle',height=0.,bend=bend,footLift=0.)


def jump_character(image, motion):
    """Bend each leg separately about hip, knee and ankle in frontal projection."""
    bend, lift = motion['bend'], motion['footLift']
    if max(bend, lift) < .01:
        return image.copy()
    # At this cut both thighs are clear of the skirt. Side ornaments stay with
    # the torso. The two inside outlines touch, so never warp them as one layer.
    hip, knee, ankle = 530, 615, 865
    box = (252, hip, 402, 960)
    legs = image.crop(box)
    width, height = legs.size
    inside = [(78, 0), (77, 65), (74, 120), (73, 185), (74, 320), (73, height)]
    left_mask = Image.new('L', legs.size)
    ImageDraw.Draw(left_mask).polygon([(0, 0), *inside, (0, height)], fill=255)
    blank = Image.new('RGBA', legs.size)
    result = Image.new('RGBA', image.size)
    for side in (-1, 1):
        layer = Image.composite(legs, blank, left_mask) if side < 0 else Image.composite(blank, legs, left_mask)
        # Outward knee arc, feet planted during anticipation and impact.
        # Move the far foot slightly later during flight.
        tuck = lift * (1. if side < 0 else .78)
        spread = side * (.53 * bend + .42 * tuck)
        shift = side * .14 * tuck
        anchors = [(hip, hip + bend, 0.), (knee, knee + .47 * bend - .48 * tuck, spread),
                   (ankle, ankle - tuck, shift), (960, 960 - tuck, shift)]
        # Constant width across each scan line preserves the boot embroidery.
        mesh = []
        margin = 55
        for (y0, dest0, dx0), (y1, dest1, dx1) in zip(anchors, anchors[1:]):
            quad = (-margin-dx0, y0-hip, -margin-dx1, y1-hip,
                    width+margin-dx1, y1-hip, width+margin-dx0, y0-hip)
            mesh.append(((0, round(dest0), width+2*margin, round(dest1)), quad))
        moved = layer.transform((width+2*margin,960), Image.Transform.MESH, mesh, Image.Resampling.BILINEAR)
        result.alpha_composite(moved, (box[0]-margin, 0))
    upper = image.copy()
    upper.paste((0,0,0,0), box)
    result.alpha_composite(upper, (0, round(bend)))
    return result
