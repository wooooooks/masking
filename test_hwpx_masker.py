# -*- coding: utf-8 -*-
"""GUI 없이 이미지 처리 / HWPX 저장·검증 로직을 테스트한다.  실행: python -m unittest test_hwpx_masker -v"""
import io, os, tempfile, unittest, zipfile
from PIL import Image
import hwpx_masker as m


def png(color=(200, 30, 30), size=(64, 48)):
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, "PNG"); return b.getvalue()


def make_emf(path):
    """Windows GDI 로 빨간 사각형이 있는 EMF 생성."""
    import ctypes
    from ctypes import wintypes
    gdi = ctypes.windll.gdi32
    H = ctypes.c_void_p  # 64비트 핸들이 int 범위를 넘을 수 있으므로 타입을 명시
    gdi.CreateEnhMetaFileW.restype = H
    gdi.CreateEnhMetaFileW.argtypes = [H, wintypes.LPCWSTR, H, H]
    gdi.CreateSolidBrush.restype = H
    gdi.CreateSolidBrush.argtypes = [wintypes.DWORD]
    gdi.SelectObject.argtypes = [H, H]
    gdi.Rectangle.argtypes = [H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi.CloseEnhMetaFile.restype = H
    gdi.CloseEnhMetaFile.argtypes = [H]
    gdi.DeleteEnhMetaFile.argtypes = [H]
    dc = gdi.CreateEnhMetaFileW(None, path, None, None)
    gdi.SelectObject(dc, gdi.CreateSolidBrush(0x0000FF))
    gdi.Rectangle(dc, 10, 10, 150, 100)
    gdi.DeleteEnhMetaFile(gdi.CloseEnhMetaFile(dc))
    with open(path, "rb") as f:
        return f.read()


HPF = ('<opf:package><opf:manifest>'
       '<opf:item id="image1" href="BinData/image1.png" media-type="image/png" isEmbeded="1"/>'
       '<opf:item id="vec" href="BinData/vec.emf" media-type="image/x-emf" isEmbeded="1"/>'
       '</opf:manifest></opf:package>')


def make_hwpx(path, extra=None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip")  # STORED
        z.writestr("Contents/section0.xml", "<x/>", zipfile.ZIP_DEFLATED)
        z.writestr("BinData/image1.png", png(), zipfile.ZIP_DEFLATED)
        z.writestr("BinData/image2.png", png((0, 0, 255)), zipfile.ZIP_DEFLATED)
        z.writestr("Preview/PrvImage.png", png((9, 9, 9)), zipfile.ZIP_DEFLATED)
        for n, d in (extra or {}).items():
            z.writestr(n, d, zipfile.ZIP_DEFLATED)


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = os.path.join(self.tmp.name, "doc.hwpx")

    def tearDown(self):
        self.tmp.cleanup()

    def test_effects_change_only_box(self):
        img = Image.new("RGB", (40, 40), (255, 255, 255))
        for eff in ("mosaic", "blur", "black", "white", "avg", "color"):
            out = m.apply_effect(img, (10, 10, 20, 20), eff, 5, "rect", (1, 2, 3))
            self.assertEqual(out.size, img.size)
            self.assertEqual(out.getpixel((0, 0)), (255, 255, 255))
        out = m.apply_effect(img, (10, 10, 20, 20), "black", 5, "rect", (0, 0, 0))
        self.assertEqual(out.getpixel((15, 15)), (0, 0, 0))

    def test_save_roundtrip_and_preview_blank(self):
        make_hwpx(self.path)
        doc = m.HwpxDoc(self.path)
        self.assertEqual(len(doc.images), 2)
        it = doc.images[0]
        it.push(m.apply_effect(it.current, (0, 0, 32, 24), "black", 5, "rect", (0, 0, 0)))
        out = doc.default_output()
        self.assertEqual(doc.save(out), 1)
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.namelist(), [i.filename for i in doc.infos])
            self.assertEqual(z.infolist()[0].compress_type, zipfile.ZIP_STORED)
            self.assertEqual(Image.open(io.BytesIO(z.read("BinData/image1.png"))).getpixel((5, 5)), (0, 0, 0))
            self.assertEqual(z.read("BinData/image2.png"), doc.data["BinData/image2.png"])
            self.assertEqual(Image.open(io.BytesIO(z.read("Preview/PrvImage.png"))).getpixel((1, 1)), (255, 255, 255))
        self.assertFalse(os.path.exists(out + ".tmp"))

    def test_unsupported_images_are_reported(self):
        make_hwpx(self.path, {"BinData/vec.wmf": b"x", "BinData/a.svg": b"y", "BinData/bad.png": b"notpng"})
        doc = m.HwpxDoc(self.path)
        self.assertEqual(sorted(os.path.basename(n) for n in doc.skipped), ["a.svg", "bad.png", "vec.wmf"])
        self.assertEqual(len(doc.images), 2)

    def test_verify_detects_corruption(self):
        make_hwpx(self.path)
        doc = m.HwpxDoc(self.path)
        bad = os.path.join(self.tmp.name, "bad.hwpx")
        with zipfile.ZipFile(bad, "w") as z:  # 항목이 빠진 파일
            z.writestr("mimetype", "x")
        with self.assertRaises(ValueError):
            doc.verify(bad)

    def test_failed_save_leaves_no_tmp_and_keeps_existing(self):
        make_hwpx(self.path)
        doc = m.HwpxDoc(self.path)
        out = os.path.join(self.tmp.name, "o.hwpx")
        open(out, "wb").write(b"old")
        doc.images[0].push(m.apply_effect(doc.images[0].current, (0, 0, 8, 8), "black", 5, "rect", (0, 0, 0)))
        orig = doc.verify
        doc.verify = lambda *a, **k: (_ for _ in ()).throw(ValueError("boom"))
        with self.assertRaises(ValueError):
            doc.save(out)
        self.assertEqual(open(out, "rb").read(), b"old")
        self.assertFalse(os.path.exists(out + ".tmp"))

    def test_webp_is_editable(self):
        b = io.BytesIO()
        Image.new("RGB", (32, 32), (10, 200, 10)).save(b, "WEBP")
        make_hwpx(self.path, {"BinData/w.webp": b.getvalue()})
        doc = m.HwpxDoc(self.path)
        w = [i for i in doc.images if i.name.endswith(".webp")][0]
        w.push(m.apply_effect(w.current, (0, 0, 16, 16), "black", 5, "rect", (0, 0, 0)))
        out = doc.default_output()
        doc.save(out)
        with zipfile.ZipFile(out) as z:
            im = Image.open(io.BytesIO(z.read("BinData/w.webp")))
            self.assertEqual(im.format, "WEBP")
            self.assertLess(sum(im.convert("RGB").getpixel((4, 4))), 40)

    def _emf_doc(self, with_hpf=True):
        emf = make_emf(os.path.join(self.tmp.name, "v.emf"))
        extra = {"BinData/vec.emf": emf}
        if with_hpf:
            extra["Contents/content.hpf"] = HPF
        make_hwpx(self.path, extra)
        return emf, m.HwpxDoc(self.path)

    @unittest.skipUnless(os.name == "nt", "WMF/EMF 변환은 Windows 전용")
    def test_emf_is_masked_and_converted_to_png(self):
        _, doc = self._emf_doc()
        self.assertEqual(doc.skipped, [])
        v = [i for i in doc.images if i.vector][0]
        self.assertGreaterEqual(max(v.size), 1000)  # 고해상도로 변환됨
        w, h = v.size
        v.push(m.apply_effect(v.current, (0, 0, w, h), "black", 5, "rect", (0, 0, 0)))
        out = doc.default_output()
        doc.save(out)
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            self.assertIn("BinData/vec.png", names)
            self.assertNotIn("BinData/vec.emf", names)  # 원본 벡터(개인정보)가 남지 않음
            hpf = z.read("Contents/content.hpf").decode()
            self.assertIn('href="BinData/vec.png"', hpf)
            self.assertNotIn("image/x-emf", hpf)
            self.assertEqual(Image.open(io.BytesIO(z.read("BinData/vec.png"))).getpixel((20, 20)), (0, 0, 0))

    @unittest.skipUnless(os.name == "nt", "WMF/EMF 변환은 Windows 전용")
    def test_unmodified_vector_is_kept(self):
        emf, doc = self._emf_doc()
        img = [i for i in doc.images if not i.vector][0]
        img.push(m.apply_effect(img.current, (0, 0, 8, 8), "black", 5, "rect", (0, 0, 0)))
        out = doc.default_output()
        doc.save(out)
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.read("BinData/vec.emf"), emf)

    @unittest.skipUnless(os.name == "nt", "WMF/EMF 변환은 Windows 전용")
    def test_vector_without_reference_aborts(self):
        _, doc = self._emf_doc(with_hpf=False)
        v = [i for i in doc.images if i.vector][0]
        v.push(m.apply_effect(v.current, (0, 0, 8, 8), "black", 5, "rect", (0, 0, 0)))
        with self.assertRaises(ValueError):
            doc.save(doc.default_output())
        self.assertFalse(os.path.exists(doc.default_output()))

    def test_undo_redo(self):
        make_hwpx(self.path)
        it = m.HwpxDoc(self.path).images[0]
        it.push(m.apply_effect(it.current, (0, 0, 8, 8), "black", 5, "rect", (0, 0, 0)))
        self.assertTrue(it.modified)
        self.assertTrue(it.undo()); self.assertFalse(it.modified)
        self.assertTrue(it.redo()); self.assertTrue(it.modified)


if __name__ == "__main__":
    unittest.main()
