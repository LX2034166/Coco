"""Per-pixel Windows alpha for Tk: never blend soft pixels against a colour key."""
from __future__ import annotations
import ctypes
import sys
from ctypes import wintypes
from PIL import Image


def premultiplied_bgra(image):
    # UpdateLayeredWindow/AC_SRC_ALPHA requires premultiplied, not straight RGBA.
    return image.convert('RGBA').convert('RGBa').tobytes('raw','BGRa')


def opaque_cutout(image):
    # A colour-key fallback cannot represent partial alpha. Avoid black matte
    # fringes by making a binary cutout; the Windows path preserves soft alpha.
    cutout=image.convert('RGBA').copy()
    cutout.putalpha(cutout.getchannel('A').point(lambda a:255 if a>=128 else 0))
    return cutout


class POINT(ctypes.Structure):
    _fields_=[('x',wintypes.LONG),('y',wintypes.LONG)]


class SIZE(ctypes.Structure):
    _fields_=[('cx',wintypes.LONG),('cy',wintypes.LONG)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_=[('BlendOp',ctypes.c_ubyte),('BlendFlags',ctypes.c_ubyte),
              ('SourceConstantAlpha',ctypes.c_ubyte),('AlphaFormat',ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_=[('biSize',wintypes.DWORD),('biWidth',wintypes.LONG),
              ('biHeight',wintypes.LONG),('biPlanes',wintypes.WORD),
              ('biBitCount',wintypes.WORD),('biCompression',wintypes.DWORD),
              ('biSizeImage',wintypes.DWORD),('biXPelsPerMeter',wintypes.LONG),
              ('biYPelsPerMeter',wintypes.LONG),('biClrUsed',wintypes.DWORD),
              ('biClrImportant',wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_=[('bmiHeader',BITMAPINFOHEADER),('bmiColors',wintypes.DWORD*1)]


class WindowsAlphaSurface:
    """One persistent DIB/DC per window; released when the Tk window is destroyed."""
    def __init__(self,tk_window,size):
        if sys.platform!='win32':
            raise OSError('Per-pixel desktop alpha is available on Windows only')
        self.size=tuple(size)
        self.dc=self.bitmap=self.previous=None
        self.bits=ctypes.c_void_p()
        self.user32=ctypes.WinDLL('user32',use_last_error=True)
        self.gdi32=ctypes.WinDLL('gdi32',use_last_error=True)
        u,g=self.user32,self.gdi32
        u.GetAncestor.argtypes=[wintypes.HWND,wintypes.UINT];u.GetAncestor.restype=wintypes.HWND
        self.get_style=u.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p)==8 else u.GetWindowLongW
        self.set_style=u.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p)==8 else u.SetWindowLongW
        for fn in (self.get_style,self.set_style):fn.restype=ctypes.c_ssize_t
        self.get_style.argtypes=[wintypes.HWND,ctypes.c_int]
        self.set_style.argtypes=[wintypes.HWND,ctypes.c_int,ctypes.c_ssize_t]
        u.GetDC.argtypes=[wintypes.HWND];u.GetDC.restype=wintypes.HDC
        u.ReleaseDC.argtypes=[wintypes.HWND,wintypes.HDC];u.ReleaseDC.restype=ctypes.c_int
        u.UpdateLayeredWindow.argtypes=[wintypes.HWND,wintypes.HDC,ctypes.POINTER(POINT),
            ctypes.POINTER(SIZE),wintypes.HDC,ctypes.POINTER(POINT),wintypes.COLORREF,
            ctypes.POINTER(BLENDFUNCTION),wintypes.DWORD]
        u.UpdateLayeredWindow.restype=wintypes.BOOL
        g.CreateCompatibleDC.argtypes=[wintypes.HDC];g.CreateCompatibleDC.restype=wintypes.HDC
        g.CreateDIBSection.argtypes=[wintypes.HDC,ctypes.POINTER(BITMAPINFO),wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),wintypes.HANDLE,wintypes.DWORD]
        g.CreateDIBSection.restype=wintypes.HBITMAP
        g.SelectObject.argtypes=[wintypes.HDC,wintypes.HGDIOBJ];g.SelectObject.restype=wintypes.HGDIOBJ
        g.DeleteObject.argtypes=[wintypes.HGDIOBJ];g.DeleteObject.restype=wintypes.BOOL
        g.DeleteDC.argtypes=[wintypes.HDC];g.DeleteDC.restype=wintypes.BOOL
        tk_window.update_idletasks()
        # Tk's winfo_id is the inner window. Layering belongs on the wrapper HWND.
        self.hwnd=u.GetAncestor(tk_window.winfo_id(),2)
        if not self.hwnd:raise ctypes.WinError(ctypes.get_last_error())
        self.original_style=self.get_style(self.hwnd,-20)
        screen=u.GetDC(None)
        try:
            self.dc=g.CreateCompatibleDC(screen)
            if not self.dc:raise ctypes.WinError(ctypes.get_last_error())
            info=BITMAPINFO();h=info.bmiHeader
            h.biSize=ctypes.sizeof(BITMAPINFOHEADER);h.biWidth=self.size[0];h.biHeight=-self.size[1]
            h.biPlanes=1;h.biBitCount=32;h.biCompression=0
            self.bitmap=g.CreateDIBSection(screen,ctypes.byref(info),0,ctypes.byref(self.bits),None,0)
            if not self.bitmap:raise ctypes.WinError(ctypes.get_last_error())
            self.previous=g.SelectObject(self.dc,self.bitmap)
            if not self.previous:raise ctypes.WinError(ctypes.get_last_error())
            # Tk may already have called SetLayeredWindowAttributes. Reset the
            # layered flag before switching to UpdateLayeredWindow (MS contract).
            self.set_style(self.hwnd,-20,self.original_style&~0x80000)
            ctypes.set_last_error(0)
            result=self.set_style(self.hwnd,-20,self.original_style|0x80000)
            if not result and ctypes.get_last_error():raise ctypes.WinError(ctypes.get_last_error())
        except OSError:
            self.close();raise
        finally:
            if screen:u.ReleaseDC(None,screen)

    def present(self,image,left,top):
        if not self.dc:raise OSError('Alpha surface is closed')
        if image.size!=self.size:raise ValueError('Alpha surface size does not match frame')
        raw=premultiplied_bgra(image)
        ctypes.memmove(self.bits,raw,len(raw))
        position=POINT(left,top);size=SIZE(*self.size);origin=POINT(0,0)
        blend=BLENDFUNCTION(0,0,255,1)
        if not self.user32.UpdateLayeredWindow(self.hwnd,None,ctypes.byref(position),
                ctypes.byref(size),self.dc,ctypes.byref(origin),0,ctypes.byref(blend),2):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.dc and self.previous:
            self.gdi32.SelectObject(self.dc,self.previous);self.previous=None
        if self.bitmap:self.gdi32.DeleteObject(self.bitmap);self.bitmap=None
        if self.dc:self.gdi32.DeleteDC(self.dc);self.dc=None
