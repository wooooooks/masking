# -*- coding: utf-8 -*-
"""HWPX 마스커 도구

HWPX 문서에 들어있는 이미지를 불러와 드래그로 영역을 지정해 모자이크/블러/박스 등으로
마스킹하고, '원본파일명_mask.hwpx' 로 저장한다.
"""
import io
import os
import re
import sys
import zipfile
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox, colorchooser

from PIL import Image, ImageTk, ImageFilter, ImageDraw

try:  # 파일 드래그&드롭 (선택)
    from tkinterdnd2 import TkinterDnD, DND_FILES
    HAS_DND = True
except Exception:  # pragma: no cover
    HAS_DND = False

APP_TITLE = "HWPX 마스커"

# 색상 팔레트
BG, CARD, BORDER = "#f3f5f9", "#ffffff", "#dde2ec"
TEXT, MUTED = "#1f2a3d", "#6b778c"
ACCENT, ACCENT_D = "#2f6bff", "#1f55d6"
NAVY, STATUS_BG = "#16203a", "#e8ecf4"
IMG_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
SAVABLE_FORMATS = {"PNG", "JPEG", "MPO", "BMP", "GIF", "TIFF", "WEBP"}
# 벡터(WMF/EMF): 고해상도 이미지로 변환해 마스킹하고, 수정한 것만 PNG 로 교체한다 (Windows 전용)
VECTOR_EXTS = {".wmf", ".emf"}
MEDIA_TYPE_RE = re.compile(r"""(media-type\s*=\s*)(["'])[^"']*\2""")
VECTOR_TARGET_PX = 1800  # 변환 시 긴 변의 목표 픽셀
UNDO_LIMIT = 40
# 편집할 수 없는(벡터/특수) 이미지 확장자 - 마스킹되지 않으므로 사용자에게 알린다
UNSUPPORTED_IMG_EXTS = {".svg", ".ico", ".jp2", ".jxr", ".wdp", ".pcx", ".tga", ".eps", ".pict"}

EFFECTS = [
    ("모자이크", "mosaic"),
    ("블러(흐림)", "blur"),
    ("검정 박스", "black"),
    ("흰색 박스", "white"),
    ("평균색 채우기", "avg"),
    ("사용자 색상", "color"),
]
EFFECT_BY_LABEL = dict(EFFECTS)

VIEW_MODES = [
    ("편집", "edit"),
    ("원본", "orig"),
    ("나란히 비교", "side"),
    ("슬라이드 비교", "slider"),
]


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


# --------------------------------------------------------------------------- #
# 이미지 처리
# --------------------------------------------------------------------------- #
def to_work(img):
    """편집용 모드(RGB / RGBA)로 변환."""
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        return img.convert("RGBA")
    return img.convert("RGB")


def apply_effect(img, box, effect, strength, shape, color):
    """img 의 box 영역에 효과를 적용한 새 이미지를 반환."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w < 1 or h < 1:
        return img
    out = img.copy()
    region = img.crop(box)

    if effect == "mosaic":
        b = max(2, int(strength))
        sw, sh = max(1, -(-w // b)), max(1, -(-h // b))
        small = region.resize((sw, sh), Image.BOX)
        eff = small.resize((sw * b, sh * b), Image.NEAREST).crop((0, 0, w, h))
    elif effect == "blur":
        r = max(1, int(strength))
        pad = r * 3
        px0, py0 = max(0, x0 - pad), max(0, y0 - pad)
        px1, py1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
        big = img.crop((px0, py0, px1, py1)).filter(ImageFilter.GaussianBlur(r))
        eff = big.crop((x0 - px0, y0 - py0, x0 - px0 + w, y0 - py0 + h))
    else:
        if effect == "black":
            c = (0, 0, 0)
        elif effect == "white":
            c = (255, 255, 255)
        elif effect == "avg":
            c = region.convert("RGB").resize((1, 1), Image.BOX).getpixel((0, 0))
        else:
            c = tuple(color)
        if img.mode == "RGBA":
            c = tuple(c[:3]) + (255,)
        eff = Image.new(img.mode, (w, h), c)

    if shape == "ellipse":
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, w - 1, h - 1), fill=255)
        out.paste(eff, (x0, y0), mask)
    else:
        out.paste(eff, (x0, y0))
    return out


class ImageItem:
    def __init__(self, name, raw):
        self.name = name
        im = Image.open(io.BytesIO(raw))
        self.vector = os.path.splitext(name)[1].lower() in VECTOR_EXTS
        if self.vector:
            im = rasterize_vector(im)
        else:
            im.load()
        self.format = im.format
        self.info = dict(im.info)
        self.orig_mode = im.mode
        self.orig = to_work(im)
        self.current = self.orig
        self.undo_stack = []
        self.redo_stack = []
        self.version = 0

    @property
    def size(self):
        return self.orig.size

    @property
    def out_ext_changed(self):
        """벡터 원본은 수정 시 PNG 로 저장된다."""
        return self.vector

    @property
    def modified(self):
        return self.current is not self.orig

    def push(self, new_img):
        self.undo_stack.append(self.current)
        del self.undo_stack[:-UNDO_LIMIT]
        self.redo_stack.clear()
        self.current = new_img
        self.version += 1

    def undo(self):
        if not self.undo_stack:
            return False
        self.redo_stack.append(self.current)
        self.current = self.undo_stack.pop()
        self.version += 1
        return True

    def redo(self):
        if not self.redo_stack:
            return False
        self.undo_stack.append(self.current)
        self.current = self.redo_stack.pop()
        self.version += 1
        return True

    def reset(self):
        if not self.modified:
            return False
        self.push(self.orig)
        return True

    def encode(self):
        return encode_image(self.current, self.format, self.info, self.orig_mode)


def rasterize_vector(im):
    """WMF/EMF 를 긴 변 VECTOR_TARGET_PX 정도의 RGB 이미지로 변환 (포맷은 PNG 로 표기)."""
    w, h = im.size
    base = float(im.info.get("dpi") if not isinstance(im.info.get("dpi"), tuple) else im.info["dpi"][0]) or 72.0
    dpi = max(base, base * VECTOR_TARGET_PX / max(1, max(w, h)))
    # 비정상적으로 큰 변환 방지
    dpi = min(dpi, base * 40)
    im.load(dpi=dpi)
    out = im.convert("RGB")
    out.format = "PNG"
    out.info = {}
    return out


def encode_image(img, fmt, info, orig_mode):
    fmt = "JPEG" if fmt == "MPO" else fmt
    kw = {}
    dpi = info.get("dpi")
    if dpi:
        try:
            kw["dpi"] = tuple(int(round(float(d))) for d in dpi)
        except Exception:
            pass
    icc = info.get("icc_profile")
    if icc and fmt in ("PNG", "JPEG", "TIFF"):
        kw["icc_profile"] = icc
    if fmt == "JPEG":
        img = img.convert("RGB")
        kw.update(quality=95, optimize=True)
    elif fmt == "BMP":
        if img.mode == "RGBA" and orig_mode != "RGBA":
            img = img.convert("RGB")
    elif fmt == "GIF":
        img = img.convert("RGB") if img.mode != "RGBA" else img
    elif fmt == "TIFF":
        kw["compression"] = "tiff_lzw"
    elif fmt == "WEBP":
        kw.update(quality=95, method=4)
    buf = io.BytesIO()
    img.save(buf, fmt, **kw)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# HWPX 문서
# --------------------------------------------------------------------------- #
class HwpxDoc:
    def __init__(self, path):
        self.path = path
        if not zipfile.is_zipfile(path):
            raise ValueError("HWPX(zip) 형식이 아닙니다.\n(.hwp 파일은 한글에서 .hwpx 로 다른 이름으로 저장 후 사용하세요)")
        with zipfile.ZipFile(path) as z:
            self.infos = z.infolist()
            self.data = {i.filename: z.read(i.filename) for i in self.infos}
        self.images = []
        self.skipped = []
        for info in self.infos:
            name = info.filename
            ext = os.path.splitext(name)[1].lower()
            if name.lower().startswith("preview/"):
                continue
            if ext in UNSUPPORTED_IMG_EXTS:
                self.skipped.append(name)
                continue
            if ext not in IMG_EXTS and ext not in VECTOR_EXTS:
                continue
            try:
                item = ImageItem(name, self.data[name])
            except Exception:
                self.skipped.append(name)
                continue
            if item.format not in SAVABLE_FORMATS:
                self.skipped.append(name)
                continue
            self.images.append(item)

    @property
    def modified_count(self):
        return sum(1 for i in self.images if i.modified)

    def default_output(self):
        base, _ = os.path.splitext(self.path)
        return base + "_mask.hwpx"

    def plan_renames(self):
        """수정된 벡터(WMF/EMF) 이미지는 PNG 로 저장되므로 새 파일명을 정한다. {원래 이름: 새 이름}"""
        renames, used = {}, set(self.data)
        for it in self.images:
            if it.modified and it.vector:
                base = os.path.splitext(it.name)[0]
                new, n = base + ".png", 1
                while new in used:
                    n += 1
                    new = "%s_%d.png" % (base, n)
                used.add(new)
                renames[it.name] = new
        return renames

    @staticmethod
    def patch_refs(data, renames):
        """문서 목록(content.hpf 등)의 이미지 경로/미디어 타입을 새 파일명으로 고친다.  반환: (새 data, 고친 이름 집합)"""
        out, patched = dict(data), set()
        for name, raw in data.items():
            if os.path.splitext(name)[1].lower() not in (".hpf", ".xml", ".opf", ".rdf"):
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            orig_text = text
            for old, new in renames.items():
                if old not in text:
                    continue
                text = text.replace(old, new)
                text = re.sub(r'<[^<>]*?%s[^<>]*>' % re.escape(new),
                              lambda m_: MEDIA_TYPE_RE.sub(r"\g<1>\g<2>image/png\g<2>", m_.group(0)),
                              text)
                patched.add(old)
            if text != orig_text:
                out[name] = text.encode("utf-8")
        return out, patched

    def save(self, out_path, blank_preview=True):
        mods = [i for i in self.images if i.modified]
        renames = self.plan_renames()
        data, patched = self.patch_refs(self.data, renames)
        missing = [n for n in renames if n not in patched]
        if missing:
            raise ValueError("문서에서 다음 이미지의 참조를 찾지 못해 PNG 로 교체할 수 없습니다.\n%s" % "\n".join(missing))

        final, sizes = {}, {}
        for info in self.infos:
            final[renames.get(info.filename, info.filename)] = data[info.filename]
        for it in mods:
            nm = renames.get(it.name, it.name)
            final[nm] = it.encode()
            sizes[nm] = it.size
        if blank_preview:
            for name, raw in self.data.items():
                ext = os.path.splitext(name)[1].lower()
                if name.lower().startswith("preview/") and ext in IMG_EXTS:
                    try:
                        im = Image.open(io.BytesIO(raw))
                        fmt, info, mode = im.format, dict(im.info), im.mode
                        blank = Image.new("RGB", im.size, (255, 255, 255))
                        final[name] = encode_image(blank, fmt, info, mode)
                        sizes[name] = im.size
                    except Exception:
                        pass
        tmp = out_path + ".tmp"
        try:
            with zipfile.ZipFile(tmp, "w") as z:
                for info in self.infos:
                    nm = renames.get(info.filename, info.filename)
                    zi = zipfile.ZipInfo(nm, date_time=info.date_time)
                    zi.compress_type = info.compress_type  # mimetype 은 STORED 유지
                    zi.external_attr = info.external_attr
                    zi.create_system = info.create_system
                    z.writestr(zi, final[nm])
            self.verify(tmp, final, sizes, renames)
            os.replace(tmp, out_path)
        except BaseException:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            raise
        return len(mods)

    def verify(self, path, final=None, sizes=None, renames=None):
        """저장된 파일을 다시 열어 zip 무결성, 항목 구성, 내용 일치, 교체된 이미지의 디코딩/크기를 검사한다."""
        renames = renames or {}
        if final is None:
            final = dict(self.data)
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            if bad:
                raise ValueError("저장 검증 실패: 손상된 항목 %s" % bad)
            names = [i.filename for i in z.infolist()]
            expect = [renames.get(i.filename, i.filename) for i in self.infos]
            if names != expect:
                raise ValueError("저장 검증 실패: 문서 구성 항목이 원본과 다릅니다.")
            for name in names:
                if z.read(name) != final[name]:
                    raise ValueError("저장 검증 실패: %s 내용 불일치" % name)
            for name, size in (sizes or {}).items():
                im = Image.open(io.BytesIO(z.read(name)))
                im.load()
                if im.size != size:
                    raise ValueError("저장 검증 실패: %s 크기가 달라졌습니다." % name)


# --------------------------------------------------------------------------- #
# GUI
# --------------------------------------------------------------------------- #
class App:
    def __init__(self, root):
        self.root = root
        self.doc = None
        self.cur = None
        self.dirty = False
        self.zoom = None  # None = 화면 맞춤
        self.geom = None  # (ox, oy, scale, dw, dh)
        self.split = 0.5
        self.space_held = False
        self.hold_orig = False
        self.drag_start = None
        self.rubber = None
        self.dragging_split = False
        self._dcache = {}
        self._photos = []
        self._thumbs = {}
        self._render_job = None
        self.color = (255, 0, 0)

        root.title(APP_TITLE)
        root.geometry("1360x860")
        root.minsize(1180, 600)
        try:
            root.iconbitmap(resource_path("icon.ico"))
        except Exception:
            pass

        self._setup_style()

        self._build_toolbar()
        self._build_body()
        self._build_statusbar()
        self._bind_keys()

        if HAS_DND:
            root.drop_target_register(DND_FILES)
            root.dnd_bind("<<Drop>>", self.on_drop)

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.render()

    # ---------------- 스타일 ----------------
    def _setup_style(self):
        root = self.root
        root.configure(bg=BG)
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except Exception:
            pass
        f, fb = ("맑은 고딕", 9), ("맑은 고딕", 9, "bold")
        # option_add("*Font") 는 ttk 라벨의 스타일 글꼴을 덮어쓰므로, 기본 글꼴 자체를 바꾼다
        for nm in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont", "TkTooltipFont"):
            try:
                tkfont.nametofont(nm).configure(family="맑은 고딕", size=9)
            except Exception:
                pass
        st.configure(".", font=f, background=BG, foreground=TEXT, bordercolor=BORDER,
                     lightcolor=BG, darkcolor=BG, focuscolor=BG, troughcolor="#e3e8f1")
        st.configure("TFrame", background=BG)
        st.configure("Card.TFrame", background=CARD)
        st.configure("Header.TFrame", background=NAVY)
        st.configure("TLabel", background=BG, foreground=TEXT)
        st.configure("Card.TLabel", background=CARD, foreground=TEXT)
        st.configure("Cap.TLabel", background=CARD, foreground=MUTED, font=("맑은 고딕", 8, "bold"))
        st.configure("Header.TLabel", background=NAVY, foreground="#ffffff")
        st.configure("Sub.TLabel", background=NAVY, foreground="#9db0d8", font=("맑은 고딕", 8))
        st.configure("Title.TLabel", background=NAVY, foreground="#ffffff", font=("맑은 고딕", 13, "bold"))
        st.configure("Status.TLabel", background=STATUS_BG, foreground=MUTED)

        # 버튼
        st.configure("TButton", padding=(11, 5), relief="flat", background="#e9edf5", foreground=TEXT,
                     borderwidth=0, focusthickness=0)
        st.map("TButton", background=[("pressed", "#cfd7e6"), ("active", "#dce3f0")])
        st.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", font=fb, padding=(14, 6))
        st.map("Accent.TButton", background=[("pressed", ACCENT_D), ("active", "#4a80ff")])
        st.configure("Ghost.TButton", background="#26345c", foreground="#ffffff", padding=(14, 6))
        st.map("Ghost.TButton", background=[("pressed", "#1b2747"), ("active", "#31426f")])
        # 세그먼트(선택형) 버튼
        st.configure("Seg.Toolbutton", padding=(11, 5), relief="flat", background="#e9edf5",
                     foreground=TEXT, borderwidth=0)
        st.map("Seg.Toolbutton", background=[("selected", ACCENT), ("pressed", "#cfd7e6"), ("active", "#dce3f0")],
               foreground=[("selected", "#ffffff")])

        st.configure("Card.TCheckbutton", background=CARD, foreground=TEXT)
        st.configure("Header.TCheckbutton", background=NAVY, foreground="#dbe4f7")
        st.map("Header.TCheckbutton", background=[("active", NAVY)], foreground=[("active", "#ffffff")])
        st.configure("Card.Horizontal.TScale", background=CARD, troughcolor="#dfe5f0")
        st.configure("TCombobox", padding=4, fieldbackground="#ffffff", background="#e9edf5")
        st.map("TCombobox", fieldbackground=[("readonly", "#ffffff")], foreground=[("readonly", TEXT)])
        st.configure("TScrollbar", background="#c8d0e0", troughcolor="#eef1f7", borderwidth=0, arrowsize=12)
        st.map("TScrollbar", background=[("active", "#aab5cc")])

        # 이미지 목록
        st.configure("Thumb.Treeview", rowheight=76, background="#ffffff", fieldbackground="#ffffff",
                     foreground=TEXT, borderwidth=0)
        st.map("Thumb.Treeview", background=[("selected", "#dfe9ff")], foreground=[("selected", TEXT)])
        st.configure("Thumb.Treeview.Heading", background="#eef1f7", foreground=MUTED, relief="flat",
                     font=fb, padding=(6, 5))
        st.map("Thumb.Treeview.Heading", background=[("active", "#e3e8f1")])
        st.configure("TPanedwindow", background=BG)

    def _logo_image(self, size=38):
        try:
            im = Image.open(resource_path("icon.ico"))
            try:
                im.size = max(im.ico.sizes(), key=lambda s: s[0])
            except Exception:
                pass
            im = im.convert("RGBA").resize((size, size), Image.LANCZOS)
            return ImageTk.PhotoImage(im)
        except Exception:
            return None

    # ---------------- UI 구성 ----------------
    def _btn(self, parent, text, cmd, **kw):
        b = ttk.Button(parent, text=text, command=cmd, takefocus=False, **kw)
        b.pack(side="left", padx=2)
        return b

    def _card(self, parent, title):
        """제목이 붙은 흰색 카드. 내용을 담을 프레임을 반환."""
        outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        outer.pack(side="left", padx=(0, 8), fill="y")
        ttk.Label(outer, text=title, style="Cap.TLabel").pack(side="top", anchor="w", padx=10, pady=(6, 0))
        body = ttk.Frame(outer, style="Card.TFrame", padding=(8, 2, 8, 8))
        body.pack(side="top", fill="both", expand=True)
        return body

    def _seg(self, parent, text, value, var, command=None):
        ttk.Radiobutton(parent, text=text, value=value, variable=var, command=command,
                        style="Seg.Toolbutton", takefocus=False).pack(side="left", padx=1)

    def _build_toolbar(self):
        # ── 헤더 ──
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(14, 10))
        header.pack(side="top", fill="x")
        self._logo = self._logo_image()
        if self._logo:
            ttk.Label(header, image=self._logo, style="Header.TLabel").pack(side="left", padx=(0, 10))
        tb = ttk.Frame(header, style="Header.TFrame")
        tb.pack(side="left")
        ttk.Label(tb, text="HWPX 마스커", style="Title.TLabel").pack(anchor="w")
        ttk.Label(tb, text="한글 문서 속 이미지를 드래그로 가려서 저장", style="Sub.TLabel").pack(anchor="w")

        right = ttk.Frame(header, style="Header.TFrame")
        right.pack(side="right")
        self.blank_preview_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(right, text="미리보기 썸네일 지우기", variable=self.blank_preview_var,
                        style="Header.TCheckbutton", takefocus=False).pack(side="left", padx=(0, 14))
        self._btn(right, "열기  Ctrl+O", self.open_dialog, style="Ghost.TButton")
        self._btn(right, "저장  Ctrl+S", self.save, style="Accent.TButton")

        # ── 도구 영역 ──
        area = ttk.Frame(self.root, padding=(12, 10, 12, 4))
        area.pack(side="top", fill="x")
        row1 = ttk.Frame(area)
        row1.pack(side="top", fill="x")
        row2 = ttk.Frame(area)
        row2.pack(side="top", fill="x", pady=(8, 0))

        g = self._card(row1, "마스킹 효과")
        self.effect_var = tk.StringVar(value=EFFECTS[0][0])
        cb = ttk.Combobox(g, textvariable=self.effect_var, values=[e[0] for e in EFFECTS],
                          state="readonly", width=12, takefocus=False)
        cb.pack(side="left", padx=(0, 12))
        cb.bind("<<ComboboxSelected>>", lambda e: (self._update_strength_state(), self.canvas.focus_set()))

        self.strength_lbl = ttk.Label(g, text="강도", style="Card.TLabel")
        self.strength_lbl.pack(side="left")
        self.strength_var = tk.IntVar(value=15)
        self.strength_scale = ttk.Scale(g, from_=2, to=100, orient="horizontal", length=130,
                                        style="Card.Horizontal.TScale",
                                        command=lambda v: self.strength_var.set(int(float(v))),
                                        takefocus=False)
        self.strength_scale.set(15)
        self.strength_scale.pack(side="left", padx=6)
        ttk.Label(g, textvariable=self.strength_var, width=3, style="Card.TLabel").pack(side="left", padx=(0, 12))

        self.shape_var = tk.StringVar(value="rect")
        self._seg(g, "사각형", "rect", self.shape_var)
        self._seg(g, "타원", "ellipse", self.shape_var)

        self.color_btn = tk.Button(g, text="색상", bg="#ff0000", fg="white", relief="flat", bd=0,
                                   padx=14, pady=4, font=("맑은 고딕", 9, "bold"), cursor="hand2",
                                   command=self.pick_color, takefocus=False)
        self.color_btn.pack(side="left", padx=(12, 0))

        # 블러 경고 (블러 선택 시에만 표시)
        self.warn_lbl = tk.Label(row1, text="⚠ 블러는 글자가 읽힐 수 있음 · 개인정보는 모자이크/박스 권장",
                                 fg="#b42318", bg="#fdeceb", padx=10, pady=6, font=("맑은 고딕", 9, "bold"))

        g = self._card(row2, "편집")
        self._btn(g, "되돌리기", self.undo)
        self._btn(g, "다시 실행", self.redo)
        self._btn(g, "전체 적용", self.apply_whole)
        self._btn(g, "초기화", self.reset_image)

        g = self._card(row2, "보기  (숫자키 1~4)")
        self.mode_var = tk.StringVar(value="edit")
        for label, val in VIEW_MODES:
            self._seg(g, label, val, self.mode_var, self.on_mode_change)
        hold = ttk.Button(g, text="누르는 동안 원본", takefocus=False)
        hold.pack(side="left", padx=(10, 0))
        hold.bind("<ButtonPress-1>", lambda e: self._set_hold(True))
        hold.bind("<ButtonRelease-1>", lambda e: self._set_hold(False))

        g = self._card(row2, "확대")
        self._btn(g, "−", lambda: self.zoom_step(1 / 1.25), width=3)
        self._btn(g, "+", lambda: self.zoom_step(1.25), width=3)
        self._btn(g, "맞춤", self.zoom_fit)
        self._btn(g, "100%", lambda: self.set_zoom(1.0))
        self.zoom_lbl = ttk.Label(g, text="", width=8, anchor="center", style="Card.TLabel")
        self.zoom_lbl.pack(side="left", padx=4)
        self._update_strength_state()

    def _build_body(self):
        pw = ttk.PanedWindow(self.root, orient="horizontal")
        pw.pack(side="top", fill="both", expand=True)

        left = ttk.Frame(pw, padding=(12, 6, 0, 10))
        ttk.Label(left, text="문서 내 이미지", font=("맑은 고딕", 10, "bold")).pack(side="top", anchor="w", pady=(0, 6))
        tv_frame = tk.Frame(left, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        tv_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tv_frame, style="Thumb.Treeview", columns=("size", "state"),
                                 selectmode="browse", show="tree headings")
        self.tree.heading("#0", text="이미지")
        self.tree.heading("size", text="크기")
        self.tree.heading("state", text="상태")
        self.tree.column("#0", width=190, stretch=True)
        self.tree.column("size", width=80, anchor="center", stretch=False)
        self.tree.column("state", width=56, anchor="center", stretch=False)
        self.tree.tag_configure("mod", foreground="#d92d20")
        sb = ttk.Scrollbar(tv_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        pw.add(left, weight=0)

        right = ttk.Frame(pw, padding=(10, 6, 12, 10))
        ttk.Label(right, text="작업 영역", font=("맑은 고딕", 10, "bold")).pack(side="top", anchor="w", pady=(0, 6))
        cf = tk.Frame(right, bg="#20242c", highlightbackground=BORDER, highlightthickness=1)
        cf.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(cf, bg="#20242c", highlightthickness=0, cursor="crosshair")
        hs = ttk.Scrollbar(cf, orient="horizontal", command=self.canvas.xview)
        vs = ttk.Scrollbar(cf, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=hs.set, yscrollcommand=vs.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        cf.rowconfigure(0, weight=1)
        cf.columnconfigure(0, weight=1)
        pw.add(right, weight=1)

        c = self.canvas
        c.bind("<Configure>", lambda e: self.schedule_render())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_motion)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Motion>", self.on_hover)
        c.bind("<MouseWheel>", self.on_wheel)
        c.bind("<ButtonPress-2>", lambda e: c.scan_mark(e.x, e.y))
        c.bind("<B2-Motion>", lambda e: c.scan_dragto(e.x, e.y, gain=1))
        c.bind("<ButtonPress-3>", lambda e: c.scan_mark(e.x, e.y))
        c.bind("<B3-Motion>", lambda e: c.scan_dragto(e.x, e.y, gain=1))

    def _build_statusbar(self):
        self.status_var = tk.StringVar()
        bar = tk.Frame(self.root, bg=STATUS_BG, padx=12, pady=5)
        bar.pack(side="bottom", fill="x", before=self.root.winfo_children()[0])
        ttk.Label(bar, textvariable=self.status_var, style="Status.TLabel").pack(side="left")
        self.pos_var = tk.StringVar()
        ttk.Label(bar, textvariable=self.pos_var, style="Status.TLabel").pack(side="right")
        self.set_status("HWPX 파일을 창에 끌어다 놓거나 [열기]를 누르세요." if HAS_DND
                        else "[열기]를 눌러 HWPX 파일을 선택하세요.")

    def _bind_keys(self):
        r = self.root
        r.bind("<Control-o>", lambda e: self.open_dialog())
        r.bind("<Control-s>", lambda e: self.save())
        r.bind("<Control-z>", lambda e: self.undo())
        r.bind("<Control-y>", lambda e: self.redo())
        r.bind("<Control-Shift-Z>", lambda e: self.redo())
        r.bind("<KeyPress-space>", lambda e: self._set_space(True))
        r.bind("<KeyRelease-space>", lambda e: self._set_space(False))
        r.bind("<Control-0>", lambda e: self.zoom_fit())
        r.bind("<Control-plus>", lambda e: self.zoom_step(1.25))
        r.bind("<Control-equal>", lambda e: self.zoom_step(1.25))
        r.bind("<Control-minus>", lambda e: self.zoom_step(1 / 1.25))
        r.bind("<Prior>", lambda e: self.select_offset(-1))
        r.bind("<Next>", lambda e: self.select_offset(1))
        for i, (_, val) in enumerate(VIEW_MODES, start=1):
            r.bind("<Key-%d>" % i, lambda e, v=val: (self.mode_var.set(v), self.on_mode_change()))

    # ---------------- 공통 ----------------
    def set_status(self, msg):
        self.status_var.set(msg)

    def _update_strength_state(self):
        eff = EFFECT_BY_LABEL.get(self.effect_var.get())
        st = "!disabled" if eff in ("mosaic", "blur") else "disabled"
        self.strength_scale.state([st])
        self.strength_lbl.configure(text="블록 크기" if eff == "mosaic" else "흐림 강도" if eff == "blur" else "강도")
        if eff == "blur":
            self.warn_lbl.pack(side="left", padx=8)
            if hasattr(self, "status_var"):
                self.set_status("⚠ 블러는 약하게 걸면 글자가 읽힐 수 있습니다. 개인정보는 모자이크(큰 블록)나 박스를 권장합니다.")
        else:
            self.warn_lbl.pack_forget()

    def pick_color(self):
        res = colorchooser.askcolor(color="#%02x%02x%02x" % self.color, title="채우기 색상")
        if res and res[0]:
            self.color = tuple(int(v) for v in res[0])
            hexc = res[1]
            lum = 0.299 * self.color[0] + 0.587 * self.color[1] + 0.114 * self.color[2]
            self.color_btn.configure(bg=hexc, fg="black" if lum > 150 else "white")
            self.effect_var.set("사용자 색상")
            self._update_strength_state()

    def _set_space(self, v):
        if self.space_held != v:
            self.space_held = v
            self.render()

    def _set_hold(self, v):
        self.hold_orig = v
        self.render()

    # ---------------- 파일 ----------------
    def confirm_discard(self):
        if not (self.doc and self.dirty and self.doc.modified_count):
            return True
        ans = messagebox.askyesnocancel(APP_TITLE, "저장하지 않은 마스킹 작업이 있습니다.\n저장하시겠습니까?")
        if ans is None:
            return False
        if ans:
            return self.save()
        return True

    def open_dialog(self):
        path = filedialog.askopenfilename(title="HWPX 파일 열기",
                                          filetypes=[("한글 HWPX 문서", "*.hwpx"), ("모든 파일", "*.*")])
        if path:
            self.open_file(path)

    def on_drop(self, event):
        files = self.root.tk.splitlist(event.data)
        hwpx = [f for f in files if f.lower().endswith(".hwpx")]
        if not hwpx:
            messagebox.showwarning(APP_TITLE, ".hwpx 파일만 열 수 있습니다.")
            return
        self.open_file(hwpx[0])

    def open_file(self, path):
        if not self.confirm_discard():
            return
        try:
            doc = HwpxDoc(path)
        except Exception as e:
            messagebox.showerror(APP_TITLE, "파일을 열 수 없습니다.\n\n%s" % e)
            return
        self.doc = doc
        self.cur = None
        self.dirty = False
        self._dcache.clear()
        self._thumbs.clear()
        self.tree.delete(*self.tree.get_children())
        for idx, item in enumerate(doc.images):
            self.tree.insert("", "end", iid=str(idx), text="  " + os.path.basename(item.name) + (" ▸PNG" if item.vector else ""),
                             image=self._thumb(item), values=("%d×%d" % item.size, ""))
        self.root.title("%s - %s" % (os.path.basename(path), APP_TITLE))
        msg = "%s : 이미지 %d개" % (os.path.basename(path), len(doc.images))
        if doc.skipped:
            msg += "  ⚠ 편집 불가 %d개 (마스킹 안 됨)" % len(doc.skipped)
        nvec = sum(1 for i in doc.images if i.vector)
        if nvec:
            msg += "  | 벡터(WMF/EMF) %d개: 마스킹하면 PNG 로 변환되어 저장" % nvec
        self.set_status(msg)
        if doc.skipped:
            messagebox.showwarning(APP_TITLE, "아래 이미지는 편집할 수 없어 마스킹되지 않습니다.\n"
                                   "개인정보가 들어 있다면 한글에서 직접 삭제/교체하세요.\n\n" + self.skipped_text(doc))
        if doc.images:
            self.tree.selection_set("0")
            self.tree.focus("0")
        else:
            messagebox.showinfo(APP_TITLE, "이 문서에서 편집 가능한 이미지를 찾지 못했습니다.")
            self.render()

    @staticmethod
    def skipped_text(doc, limit=12):
        names = [os.path.basename(n) for n in doc.skipped]
        txt = "\n".join("  • " + n for n in names[:limit])
        if len(names) > limit:
            txt += "\n  … 외 %d개" % (len(names) - limit)
        return txt

    def save(self):
        if not self.doc:
            return False
        if not self.doc.modified_count:
            if not messagebox.askyesno(APP_TITLE, "마스킹된 이미지가 없습니다.\n그래도 저장하시겠습니까?"):
                return False
        out = self.doc.default_output()
        if os.path.exists(out):
            if not messagebox.askyesno(APP_TITLE, "이미 파일이 있습니다. 덮어쓰시겠습니까?\n\n%s" % out):
                out = filedialog.asksaveasfilename(
                    title="다른 이름으로 저장", defaultextension=".hwpx",
                    initialdir=os.path.dirname(out), initialfile=os.path.basename(out),
                    filetypes=[("한글 HWPX 문서", "*.hwpx")])
                if not out:
                    return False
        try:
            self.root.config(cursor="watch")
            self.root.update_idletasks()
            n = self.doc.save(out, blank_preview=self.blank_preview_var.get())
        except PermissionError:
            messagebox.showerror(APP_TITLE, "저장할 수 없습니다. 파일이 한글 등에서 열려 있는지 확인하세요.\n\n%s" % out)
            return False
        except Exception as e:
            messagebox.showerror(APP_TITLE, "저장 중 오류가 발생했습니다.\n\n%s" % e)
            return False
        finally:
            self.root.config(cursor="")
        self.dirty = False
        self.set_status("저장 완료: %s (마스킹된 이미지 %d개)" % (out, n))
        msg = "저장했습니다. (저장 후 파일 검증 통과)\n\n%s\n\n마스킹된 이미지: %d개" % (out, n)
        nconv = sum(1 for i in self.doc.images if i.modified and i.vector)
        if nconv:
            msg += "\n(그중 WMF/EMF %d개는 PNG 로 변환됨)" % nconv
        if self.doc.skipped:
            messagebox.showwarning(APP_TITLE, msg +"\n\n⚠ 편집 불가로 마스킹되지 않은 이미지 %d개:\n%s"
                                   % (len(self.doc.skipped), self.skipped_text(self.doc)))
        else:
            messagebox.showinfo(APP_TITLE, msg)
        return True

    def on_close(self):
        if self.confirm_discard():
            self.root.destroy()

    # ---------------- 목록 ----------------
    def _thumb(self, item):
        im = item.current.copy()
        im.thumbnail((64, 64))
        bg = Image.new("RGB", (66, 66), (255, 255, 255))
        bg.paste(im, ((66 - im.width) // 2, (66 - im.height) // 2), im if im.mode == "RGBA" else None)
        ph = ImageTk.PhotoImage(bg)
        self._thumbs[item.name] = ph
        return ph

    def refresh_tree_item(self, item):
        idx = str(self.doc.images.index(item))
        self.tree.item(idx, image=self._thumb(item), values=("%d×%d" % item.size, "수정됨" if item.modified else ""),
                       tags=("mod",) if item.modified else ())

    def on_select(self, _e=None):
        sel = self.tree.selection()
        if not sel or not self.doc:
            return
        self.cur = self.doc.images[int(sel[0])]
        self.zoom = None
        self._dcache.clear()
        self.render()
        self.canvas.focus_set()

    def select_offset(self, d):
        if not self.doc or not self.doc.images:
            return
        idx = self.doc.images.index(self.cur) if self.cur else -1
        idx = max(0, min(len(self.doc.images) - 1, idx + d))
        self.tree.selection_set(str(idx))
        self.tree.see(str(idx))

    # ---------------- 편집 ----------------
    def current_effect(self):
        return EFFECT_BY_LABEL.get(self.effect_var.get(), "mosaic")

    def apply_box(self, box):
        item = self.cur
        new = apply_effect(item.current, box, self.current_effect(), self.strength_var.get(),
                           self.shape_var.get(), self.color)
        item.push(new)
        self.after_edit("%s 적용: (%d,%d)-(%d,%d)" % (self.effect_var.get(), *box))

    def apply_whole(self):
        if not self.cur:
            return
        w, h = self.cur.size
        self.apply_box((0, 0, w, h))

    def after_edit(self, msg):
        self.dirty = True
        self.refresh_tree_item(self.cur)
        self.render()
        self.set_status(msg)

    def undo(self):
        if self.cur and self.cur.undo():
            self.after_edit("실행취소")

    def redo(self):
        if self.cur and self.cur.redo():
            self.after_edit("다시실행")

    def reset_image(self):
        if self.cur and self.cur.reset():
            self.after_edit("이미지를 원본으로 되돌렸습니다 (실행취소 가능)")

    # ---------------- 확대 ----------------
    def fit_scale(self, w, h):
        cw = max(50, self.canvas.winfo_width() - 24)
        ch = max(50, self.canvas.winfo_height() - 24)
        return min(cw / w, ch / h, 8.0)

    def cur_scale(self):
        w, h = self.cur.size
        s = self.zoom if self.zoom else self.fit_scale(w, h)
        max_s = (40_000_000 / (w * h)) ** 0.5
        return max(0.02, min(s, max_s, 16.0))

    def zoom_step(self, f):
        if self.cur:
            self.set_zoom(self.cur_scale() * f)

    def set_zoom(self, s):
        if self.cur:
            self.zoom = s
            self.render()

    def zoom_fit(self):
        self.zoom = None
        self.render()

    def on_wheel(self, e):
        if e.state & 0x0004:  # Ctrl
            self.zoom_step(1.25 if e.delta > 0 else 1 / 1.25)
        elif e.state & 0x0001:  # Shift
            self.canvas.xview_scroll(-1 if e.delta > 0 else 1, "units")
        else:
            self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    # ---------------- 렌더링 ----------------
    def schedule_render(self):
        if self._render_job:
            self.root.after_cancel(self._render_job)
        self._render_job = self.root.after(30, self.render)

    def disp(self, which, scale):
        item = self.cur
        key = (which, item.version if which == "cur" else -1, round(scale, 6))
        if key in self._dcache:
            return self._dcache[key]
        src = item.current if which == "cur" else item.orig
        w, h = max(1, round(src.width * scale)), max(1, round(src.height * scale))
        d = src.resize((w, h), Image.LANCZOS if scale < 1 else Image.NEAREST)
        if len(self._dcache) > 6:
            self._dcache.clear()
        self._dcache[key] = d
        return d

    def view_mode(self):
        if self.space_held or self.hold_orig:
            return "orig"
        return self.mode_var.get()

    def on_mode_change(self):
        m = self.mode_var.get()
        self.canvas.configure(cursor="arrow" if m == "orig" else "crosshair")
        if m == "side":
            self.set_status("나란히 비교: 어느 쪽이든 드래그하면 마스킹되고, 반대쪽에 같은 영역이 점선으로 표시됩니다.")
        elif m == "slider":
            self.set_status("슬라이드 비교: 흰 경계선 손잡이를 끌면 비교선 이동, 그 밖의 곳을 드래그하면 마스킹됩니다.")
        self.render()

    def render(self):
        self._render_job = None
        c = self.canvas
        c.delete("all")
        self._photos = []
        self.geom = None
        cw, ch = max(1, c.winfo_width()), max(1, c.winfo_height())
        if not self.cur:
            m = 36
            c.create_rectangle(m, m, cw - m, ch - m, outline="#46506a", width=2, dash=(8, 6))
            c.create_text(cw // 2, ch // 2 - 22, text="HWPX 파일을 여기로 끌어다 놓으세요" if HAS_DND else "HWPX 파일을 열어 주세요",
                          fill="#e6ebf5", font=("맑은 고딕", 16, "bold"))
            c.create_text(cw // 2, ch // 2 + 18, text="또는 오른쪽 위 [열기] (Ctrl+O)", fill="#8d99b3",
                          font=("맑은 고딕", 11))
            c.configure(scrollregion=(0, 0, cw, ch))
            self.zoom_lbl.configure(text="")
            return

        mode = self.view_mode()
        w, h = self.cur.size
        if mode == "side":
            gap, top = 16, 26
            s = min((cw - 24 - gap) / (2 * w), (ch - 24 - top) / h, 8.0)
            a, b = self.disp("orig", s), self.disp("cur", s)
            total_w = a.width * 2 + gap
            ox = max(12, (cw - total_w) // 2)
            oy = max(12 + top, (ch - a.height + top) // 2)
            for i, (im, label) in enumerate(((a, "원본"), (b, "마스킹 후"))):
                ph = ImageTk.PhotoImage(im)
                self._photos.append(ph)
                x = ox + i * (a.width + gap)
                c.create_rectangle(x - 1, oy - 1, x + im.width, oy + im.height, outline="#888")
                c.create_image(x, oy, anchor="nw", image=ph)
                c.create_text(x + im.width // 2, oy - 14, text=label, fill="white", font=("맑은 고딕", 10, "bold"))
            c.configure(scrollregion=(0, 0, cw, ch))
            self.zoom_lbl.configure(text="%d%%" % round(s * 100))
            # 두 패널 모두에서 드래그 편집 가능: 패널별 좌표계 저장
            self.side_panels = [(ox + i * (a.width + gap), oy, s, a.width, a.height) for i in (0, 1)]
            self.side_dx = a.width + gap
            self.geom = self.side_panels[1]
            return

        s = self.cur_scale()
        if mode == "orig":
            img = self.disp("orig", s)
        elif mode == "slider":
            cur, org = self.disp("cur", s), self.disp("orig", s)
            sx = int(round(cur.width * self.split))
            img = cur.copy()
            if sx > 0:
                img.paste(org.crop((0, 0, sx, org.height)), (0, 0))
        else:
            img = self.disp("cur", s)
        dw, dh = img.size
        ox = max(0, (cw - dw) // 2)
        oy = max(0, (ch - dh) // 2)
        ph = ImageTk.PhotoImage(img)
        self._photos.append(ph)
        c.create_image(ox, oy, anchor="nw", image=ph)
        c.configure(scrollregion=(0, 0, max(cw, dw), max(ch, dh)))
        self.geom = (ox, oy, s, dw, dh)
        self.zoom_lbl.configure(text="%d%%" % round(s * 100))

        if mode == "orig":
            self._label(ox + 8, oy + 8, "nw", "원본", "#c0392b")
        elif mode == "slider":
            lx = ox + int(round(dw * self.split))
            c.create_line(lx, oy, lx, oy + dh, fill="white", width=3)
            cy = oy + dh // 2
            c.create_oval(lx - 13, cy - 13, lx + 13, cy + 13, fill="white", outline="#333")
            c.create_text(lx, cy, text="◀▶", fill="#333", font=("맑은 고딕", 8))
            self._label(ox + 8, oy + 8, "nw", "원본", "#c0392b")
            self._label(ox + dw - 8, oy + 8, "ne", "마스킹 후", "#2471a3")

    def _label(self, x, y, anchor, text, bg):
        c = self.canvas
        t = c.create_text(x, y, anchor=anchor, text=" %s " % text, fill="white", font=("맑은 고딕", 10, "bold"))
        r = c.create_rectangle(c.bbox(t), fill=bg, outline="")
        c.tag_raise(t, r)

    # ---------------- 마우스 ----------------
    def canvas_xy(self, e):
        return self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)

    def clamp_to_image(self, x, y):
        ox, oy, _, dw, dh = self.geom
        return min(max(x, ox), ox + dw), min(max(y, oy), oy + dh)

    def to_image_xy(self, x, y):
        ox, oy, s, _, _ = self.geom
        return (x - ox) / s, (y - oy) / s

    def on_press(self, e):
        self.canvas.focus_set()
        if not self.cur or not self.geom:
            return
        x, y = self.canvas_xy(e)
        mode = self.view_mode()
        if mode == "orig":
            self.set_status("원본 보기에서는 마스킹할 수 없습니다. 편집/비교 보기로 전환하세요.")
            return
        self.mirror_dx = 0
        if mode == "side":
            self._side_pick(x)
            # 반대쪽 패널에도 같은 영역을 점선으로 보여준다
            self.mirror_dx = -self.side_dx if self.geom is self.side_panels[1] else self.side_dx
        ox, oy, _, dw, dh = self.geom
        if mode == "slider":
            lx = ox + dw * self.split
            if abs(x - lx) <= 16:  # 경계선 손잡이를 잡으면 경계 이동, 그 외는 편집
                self.dragging_split = True
                self._move_split(x)
                return
        if not (ox <= x <= ox + dw and oy <= y <= oy + dh):
            return
        self.drag_start = (x, y)
        make = self.canvas.create_oval if self.shape_var.get() == "ellipse" else self.canvas.create_rectangle
        self.rubber = make(x, y, x, y, outline="#ff3b30", width=2, dash=(5, 3))
        self.rubber2 = None
        if self.mirror_dx:
            self.rubber2 = make(x + self.mirror_dx, y, x + self.mirror_dx, y, outline="#ffd60a", width=2, dash=(5, 3))

    def _side_pick(self, x):
        """나란히 보기에서 x 좌표가 속한 패널의 좌표계를 self.geom 으로 선택."""
        p = getattr(self, "side_panels", None)
        if not p:
            return
        self.geom = p[0] if x < p[1][0] - 8 else p[1]

    def _move_split(self, x):
        ox, _, _, dw, _ = self.geom
        self.split = min(1.0, max(0.0, (x - ox) / max(1, dw)))
        self.render()

    def on_motion(self, e):
        self.on_hover(e)
        if self.dragging_split and self.geom:
            self._move_split(self.canvas_xy(e)[0])
            return
        if not self.drag_start or not self.rubber:
            return
        x, y = self.clamp_to_image(*self.canvas_xy(e))
        x0, y0 = self.drag_start
        self.canvas.coords(self.rubber, x0, y0, x, y)
        if getattr(self, "rubber2", None):
            dx = self.mirror_dx
            self.canvas.coords(self.rubber2, x0 + dx, y0, x + dx, y)

    def on_release(self, e):
        if self.dragging_split:
            self.dragging_split = False
            return
        if not self.drag_start or not self.geom:
            return
        x1, y1 = self.clamp_to_image(*self.canvas_xy(e))
        x0, y0 = self.drag_start
        self.drag_start = None
        for attr in ("rubber", "rubber2"):
            r = getattr(self, attr, None)
            if r:
                self.canvas.delete(r)
                setattr(self, attr, None)
        ax, ay = self.to_image_xy(min(x0, x1), min(y0, y1))
        bx, by = self.to_image_xy(max(x0, x1), max(y0, y1))
        w, h = self.cur.size
        box = (max(0, int(ax)), max(0, int(ay)), min(w, int(round(bx + 0.4999))), min(h, int(round(by + 0.4999))))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return
        self.apply_box(box)

    def on_hover(self, e):
        if not self.cur or not self.geom:
            self.pos_var.set("")
            return
        if self.view_mode() == "side" and not self.drag_start:
            self._side_pick(self.canvas_xy(e)[0])
        ix, iy = self.to_image_xy(*self.canvas_xy(e))
        w, h = self.cur.size
        if 0 <= ix < w and 0 <= iy < h:
            self.pos_var.set("%s  |  %d×%d  |  x=%d, y=%d" % (os.path.basename(self.cur.name), w, h, ix, iy))
        else:
            self.pos_var.set("%s  |  %d×%d" % (os.path.basename(self.cur.name), w, h))


def main():
    try:  # 고해상도 모니터 선명하게
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
    app = App(root)
    args = [a for a in sys.argv[1:] if a.lower().endswith(".hwpx")]
    if args:
        root.after(100, lambda: app.open_file(args[0]))
    root.mainloop()


if __name__ == "__main__":
    main()
