"""Resolution-independent, off-screen view of the desktop window."""
from dataclasses import dataclass
from functools import lru_cache
import io
from pathlib import Path
import math
from PIL import Image, ImageDraw, ImageFont, ImageOps

from engine import ROOT, FPS_LIMITS, LEVELS, plan

W, H = 900, 668
ASSETS = ROOT / "assets"
BG, PANEL, LINE = "#10111b", "#1a1c2b", "#303348"
TEXT, DIM, SOFT = "#f4f4ff", "#a9afc9", "#c5c9df"
VIOLET, MINT, ALERT = "#bba4ff", "#64e8bf", "#ffae91"

TEXTS = {
    "open": ("Выбрать видео", "Choose video"),
    "change": ("Заменить", "Replace"),
    "drop": ("Перетащите видео сюда", "Drop a video here"),
    "browse": ("Откройте видео", "Open a video"),
    "release": ("Отпустите файл", "Release to open"),
    "reading": ("Читаю видео…", "Reading video…"),
    "strength": ("Степень сжатия", "Compression level"),
    "min": ("Минимум", "Minimum"),
    "max": ("Максимум", "Maximum"),
    "quality": ("Качество", "Quality"),
    "balanced": ("Баланс", "Balanced"),
    "strong": ("Сильное", "Strong"),
    "speed": ("Скорость", "Encoding"),
    "slow": ("Медленно", "Slow"),
    "medium": ("Обычно", "Normal"),
    "fast": ("Быстро", "Fast"),
    "limit": ("Лимит FPS", "FPS limit"),
    "original": ("Исходная", "Original"),
    "no_cap": ("Нет", "Off"),
    "estimate": ("Ожидаемый размер", "Estimated size"),
    "result": ("Итоговый размер", "Output size"),
    "format": ("Формат", "Format"),
    "res": ("Разрешение", "Resolution"),
    "fps": ("Частота кадров", "Frame rate"),
    "source": ("Как в видео", "Original"),
    "folder": ("Рядом с исходным видео", "Same folder as the source"),
    "change_folder": ("Изменить", "Change"),
    "pick_folder": ("Выберите папку для сохранения", "Choose the output folder"),
    "compress": ("Сжать видео", "Compress video"),
    "repeat": ("Сжать ещё раз", "Compress again"),
    "working": ("Сжатие", "Compressing"),
    "cancel": ("Отменить", "Cancel"),
    "stopping": ("Отменяю…", "Cancelling…"),
    "cancelled": ("Сжатие отменено", "Compression cancelled"),
    "show": ("Открыть папку", "Open folder"),
    "files": ("Видеофайлы", "Videos"),
    "all": ("Все файлы", "All files"),
    "error": ("Ошибка", "Error"),
    "bad_file": ("Не удалось прочитать видео. Проверьте файл.", "Could not read the video. Check the file."),
    "timeout": ("Не удалось прочитать файл за 45 секунд.", "Reading the file timed out after 45 seconds."),
    "missing": ("Не найден FFmpeg или FFprobe.", "FFmpeg or FFprobe is missing."),
    "bad_dir": ("Папка недоступна. Выберите другую папку.", "Folder unavailable. Choose a different folder."),
    "no_video": ("В файле нет видеодорожки.", "The file has no video stream."),
    "encode_error": ("Не удалось сжать видео.", "Could not compress the video."),
    "audio_error": ("В результате нет звука. Файл не сохранён.", "Output audio is missing. File not saved."),
    "io_error": ("Проверьте доступ к файлу и свободное место.", "Check file permissions and available space."),
    "kbps": ("кбит/с", "kbps"),
    "close": ("Прервать сжатие и закрыть приложение?", "Cancel compression and close the app?"),
    "wait": ("Осталось", "Remaining"),
}


def tr(lang, key):
    return TEXTS[key][int(lang == "en")]


def human_size(size, lang):
    units = ("Б", "КБ", "МБ", "ГБ", "ТБ") if lang == "ru" else ("B", "KB", "MB", "GB", "TB")
    for idx, unit in enumerate(units):
        if size < 1024 or idx == len(units) - 1:
            val = f"{size:.1f}" if idx and size < 100 else f"{size:.0f}"
            return (val.replace(".", ",") if lang == "ru" else val) + " " + unit
        size /= 1024


def duration(seconds):
    m, s = divmod(max(0, round(seconds)), 60)
    h, m = divmod(m, 60)
    return (f"{h}:" if h else "") + f"{m:02}:{s:02}"


def fps_text(fps):
    return f"{fps:.2f}".rstrip("0").rstrip(".") + " FPS" if fps else "—"


@dataclass
class State:
    lang: str = "ru"
    dnd: bool = False
    dropping: bool = False
    info: object = None
    preview: object = None
    strength: int = 50
    speed: int = 1
    fps_limit: int = 0
    directory: Path | None = None
    phase: str = "idle"
    elapsed: float = 0.0
    multiplier: float = 0.0
    result: Path | None = None
    actual_size: int = 0
    hover: str = ""
    focus: str = ""
    notice: str = ""

    @property
    def busy(self):
        return self.phase in ("reading", "working", "stopping")

    @property
    def folder(self):
        return self.directory or (self.info.path.parent if self.info else None)

    def settings(self):
        return plan(self.info, self.strength, self.speed, self.fps_limit)


@lru_cache(maxsize=2)
def font_bytes(bold):
    return (ASSETS / ("Inter_700Bold.ttf" if bold else "Inter_400Regular.ttf")).read_bytes()


@lru_cache(maxsize=72)
def font(size, bold):
    return ImageFont.truetype(io.BytesIO(font_bytes(bold)), size, layout_engine=ImageFont.Layout.BASIC)


def mix(a, b, t):
    return tuple(round(int(a[i:i+2],16) * (1-t) + int(b[i:i+2],16) * t) for i in (1, 3, 5))


@lru_cache(maxsize=48)
def tile(w, h, r, color, edge, bottom):
    # Pre-rendered antialiased panel corners avoid black rectangles on Tk.
    n = 2 if w*h > 220000 else 3
    sw, sh, sr = w*n, h*n, r*n
    image = Image.new("RGBA", (sw, sh))
    draw = ImageDraw.Draw(image)
    box = (0, 0, sw-1, sh-1)
    if bottom:
        mask = Image.new("L", (sw,sh))
        ImageDraw.Draw(mask).rounded_rectangle(box, radius=sr, fill=255)
        gradient = Image.new("RGB", (sw, 1))
        gradient.putdata([mix(color, bottom, i/max(1, sw-1)) for i in range(sw)])
        image.paste(gradient.resize((sw, sh)), mask=mask)
    else:
        draw.rounded_rectangle(box, radius=sr, fill=color)
    if edge:
        draw.rounded_rectangle(box, radius=sr, outline=edge, width=n)
    return image.resize((w,h), Image.Resampling.LANCZOS)


@lru_cache(maxsize=16)
def glyph(name, size, color):
    n = 4
    image = Image.new("RGBA", (size*n, size*n))
    d = ImageDraw.Draw(image)
    def p(value):
        return round(value*size*n/24)
    def line(*points, width=1.8):
        pts = [(p(x),p(y)) for x,y in points]
        d.line(pts, fill=color, width=p(width), joint="curve")
        rad = p(width)//2
        for x,y in (pts[0],pts[-1]):
            d.ellipse((x-rad,y-rad,x+rad,y+rad), fill=color)
    if name == "globe":
        for box in ((2,2,22,22),(8,2,16,22)):
            d.ellipse(tuple(map(p,box)),outline=color,width=p(1.6))
        line((2,12),(22,12),width=1.5)
    elif name == "folder":
        line((2,18),(2,6),(3.5,4.5),(9,4.5),(11.5,7),(20,7),(22,9),(22,18),(20,20),(4,20),(2,18))
        line((2,10.5),(22,10.5),width=1.45)
    elif name == "plus":
        line((5,12),(19,12))
        line((12,5),(12,19))
    elif name == "check":
        line((4,12),(9.5,17.5),(20,6.5),width=2.3)
    elif name == "compress":
        line((3,3),(10,10)); line((4,10),(10,10),(10,4))
        line((21,21),(14,14)); line((20,14),(14,14),(14,20))
    elif name == "upload":
        line((12,16),(12,4),width=2.2); line((6.8,9.2),(12,4),(17.2,9.2),width=2.2)
        line((4,15),(4,18),(6,20),(18,20),(20,18),(20,15),width=2)
    return image.resize((size,size),Image.Resampling.LANCZOS)


@lru_cache(maxsize=6)
def mascot(width):
    with Image.open(ASSETS / "mascot.png") as original:
        return original.convert("RGBA").resize((width,width), Image.Resampling.LANCZOS)


class Renderer:
    """One layout for drawing and hit testing, scaled to the current client area."""
    def __init__(self):
        self.hot = {}
        self.scale = 1
        self.offset = (0,0)

    def point(self, x, y):
        return (x-self.offset[0])/self.scale, (y-self.offset[1])/self.scale

    def hit(self, x, y):
        x,y = self.point(x,y)
        for key,(a,b,c,d) in self.hot.items():
            if a <= x <= c and b <= y <= d:
                return key
        return ""

    def s(self, v):
        return round(self.scale*v)

    def xy(self, x, y):
        return self.offset[0]+self.s(x), self.offset[1]+self.s(y)

    def rect(self, x, y, w, h, radius, fill, border=None, end=None):
        art = tile(max(1,self.s(w)), max(1,self.s(h)), self.s(radius), fill, border, end)
        self.image.paste(art, self.xy(x,y), art)

    def icon(self, name, x, y, size, color):
        art = glyph(name, self.s(size), color)
        self.image.paste(art, self.xy(x-size/2,y-size/2), art)

    def label(self, x, y, msg, size=14, color=TEXT, bold=False, align="l", limit=None):
        f = font(max(9, self.s(size)), bold)
        if limit and f.getlength(msg) > self.s(limit):
            left, right = 0, len(msg)
            while left < right:
                k = (left+right+1)//2
                cut = msg[:(k+1)//2]+"…"+msg[len(msg)-k//2:]
                if f.getlength(cut) <= self.s(limit):
                    left = k
                else:
                    right = k-1
            msg = msg[:(left+1)//2]+"…"+msg[len(msg)-left//2:]
        self.draw.text(self.xy(x,y),msg,font=f,fill=color,anchor=align+"m")

    def add(self, key, x, y, w, h, enabled=True):
        if enabled:
            self.hot[key] = (x, y, x+w, y+h)
        return enabled and self.state.hover == key

    def segmented(self, x, y, w, h, labels, selected, group):
        self.rect(x,y,w,h,10,"#111320")
        step = (w-6)/len(labels)
        for i,msg in enumerate(labels):
            a = x+3+i*step
            key = group+str(i)
            hover = self.add(key,a,y,step,h,not self.state.busy)
            if i == selected:
                self.rect(a,y+3,step,h-6,8,"#45366f" if group=="level" else "#33374f",
                          "#8565d5" if group=="level" else "#464b69")
            elif hover:
                self.rect(a,y+3,step,h-6,8,"#26283d")
            self.label(a+step/2,y+h/2,msg,14 if group=="level" else 13,
                       TEXT if i==selected or hover else DIM, i==selected,"m")

    def header(self):
        art = mascot(self.s(56))
        self.image.paste(art,self.xy(27,13),art)
        self.label(96,42,"Nebula Compress",24,TEXT,True)
        hover = self.add("lang",788,24,84,36)
        self.rect(788,24,84,36,11,"#292c42" if hover else PANEL, LINE)
        self.icon("globe",811,42,18,SOFT)
        self.label(844,42,"EN" if self.state.lang=="ru" else "RU",14,TEXT,True,"m")

    def input_card(self):
        state, t = self.state, self.t
        info = state.info
        hover = self.add("browse",28,84,844,142,not state.busy)
        edge = "#af94ff" if state.dropping or hover else "#4b416e"
        self.rect(28,84,844,142,18,"#302755" if state.dropping else "#282343",edge,"#1b1e33")
        if state.preview and info:
            art = ImageOps.contain(state.preview,(self.s(152),self.s(98)),Image.Resampling.LANCZOS)
            x,y = self.xy(124,155)
            self.image.paste(art,(x-art.width//2,y-art.height//2))
        else:
            for r, edge_color in ((52,"#3d335f"),(42,"#51427c")):
                self.draw.ellipse((*self.xy(113-r,155-r),*self.xy(113+r,155+r)),
                                  outline=edge_color,width=max(1,self.s(1)))
            for x,y,r in ((67,130,2.4),(153,169,2.6),(130,106,1.8),(79,195,1.3)):
                self.draw.ellipse((*self.xy(x-r,y-r),*self.xy(x+r,y+r)),fill=VIOLET)
            self.rect(83,125,60,60,19,"#9569fc",None,"#7044da")
            self.icon("upload",113,155,32,"#ffffff")
        left = 220 if state.preview and info else 193
        if state.dropping or state.phase == "reading":
            self.label(left,155,t("release" if state.dropping else "reading"),19,TEXT,True)
        elif info:
            self.label(left,128,info.path.name,18,TEXT,True,limit=646-left)
            line = "   ·   ".join((human_size(info.size,state.lang),
                                    f"{info.width} × {info.height}",
                                    duration(info.duration) if info.duration else "—"))
            self.label(left,158,line,14,SOFT,limit=646-left)
            line = fps_text(info.fps)
            if info.bitrate:
                line += "   ·   " + f"{info.bitrate:.0f} " + t("kbps")
            self.label(left,181,line,13,DIM,limit=646-left)
        else:
            self.label(left,140,t("drop" if state.dnd else "browse"),21,TEXT,True)
            self.label(left,173,"MP4   ·   MOV   ·   MKV   ·   AVI   ·   WebM",14,"#b5b4d7")
        self.rect(663,133,181,44,12,"#514078" if hover else "#392f5b","#66518d")
        self.icon("plus",687,155,19,VIOLET)
        self.label(765,155,t("change" if info else "open"),14,SOFT if state.busy else TEXT,True,"m")

    def controls(self):
        state, t = self.state, self.t
        self.rect(28,244,514,290,18,PANEL,LINE)
        self.label(52,277,t("strength"),17,TEXT,True)
        self.label(518,277,f"{state.strength}%",20,VIOLET,True,"r")
        hover = self.add("slider",47,296,476,37,not state.busy)
        length = 448*state.strength/100
        self.rect(61,312,448,7,3.5,"#37394f")
        if length > 0:
            self.rect(61,312,length,7,3.5,"#8053fa",None,"#b38aff")
        knob = 61+length
        self.rect(knob-11,304.5,22,22,11,"#cbb7ff" if hover else "#b597ff")
        self.rect(knob-6,309.5,12,12,6,"#ffffff")
        self.label(52,343,t("min"),12,DIM)
        self.label(518,343,t("max"),12,DIM,align="r")
        self.segmented(52,365,466,42,[t(k) for k in ("quality","balanced","strong")],
                       LEVELS.index(state.strength) if state.strength in LEVELS else -1,"level")
        self.draw.line((*self.xy(52,425),*self.xy(518,425)),fill=LINE,width=max(1,self.s(1)))
        self.label(52,454,t("speed"),14,SOFT)
        self.segmented(174,436,344,36,[t(k) for k in ("slow","medium","fast")],state.speed,"speed")
        self.label(52,498,t("limit"),14,SOFT)
        self.segmented(174,480,344,36,[t("no_cap"),"60","30","24"],
                       FPS_LIMITS.index(state.fps_limit),"fps")

    def summary(self):
        state, t = self.state, self.t
        info = state.info
        done = state.phase == "done"
        self.rect(558,244,314,290,18,PANEL,LINE)
        self.label(582,277,t("result" if done else "estimate"),16,SOFT,True)
        amount, ratio, cap = 0, 0, 0
        if info:
            params = state.settings()
            amount = state.actual_size if done else params.estimate
            ratio = amount/info.size if info.size else 0
            cap = params.fps_cap
        ink = MINT if done else VIOLET
        if amount:
            msg = ("" if done else "≈ ")+human_size(amount,state.lang)
            self.label(582,325,msg,26 if len(msg)>10 else 30,ink,True,limit=192)
            diff = round((ratio-1)*100)
            self.label(848,325,f"{diff:+d}%" if diff else "0%",16,
                       MINT if diff < 0 else ALERT if diff > 0 else SOFT,True,"r",limit=69)
        else:
            self.label(582,325,"—",30,DIM,True)
        self.rect(582,362,266,7,3.5,"#383b50")
        if ratio > 0:
            self.rect(582,362,max(6,266*min(1,ratio)),7,3.5,ink)
        rows = [("format","MP4 · H.264"),
                ("res", f"{info.width+info.width%2} × {info.height+info.height%2}" if info else t("source")),
                ("fps",fps_text(cap or info.fps) if info else t("original"))]
        for i,(key,value) in enumerate(rows):
            y = 410+42*i
            self.label(582,y,t(key),14,DIM)
            self.label(848,y,value,14,TEXT,True,"r",limit=140)

    def footer(self):
        state,t = self.state,self.t
        done = state.phase == "done"
        hover = self.add("destination",28,543,844,48,not state.busy)
        self.icon("check" if done else "folder",42,567,21,MINT if done else DIM)
        folder = str(state.result) if done else (str(state.directory) if state.directory else t("folder"))
        self.label(64,567,folder,14,MINT if done else SOFT,limit=638)
        self.label(865,567,t("change_folder"),14,TEXT if hover else VIOLET,True,"r")
        if state.phase in ("working","stopping"):
            secs = state.info.duration
            fraction = min(.99,state.elapsed/secs) if secs else 0
            title = t("stopping") if state.phase=="stopping" else t("working")
            if secs:
                title += f"   {fraction:.0%}"
            else:
                title += "   "+duration(state.elapsed)
            self.label(30,613,title,15,TEXT,True)
            if state.multiplier:
                status = f"{state.multiplier:g}×"
                if secs and state.elapsed < secs:
                    status += "   ·   "+t("wait")+" "+duration((secs-state.elapsed)/state.multiplier)
                self.label(682,613,status,14,DIM,align="r")
            self.rect(29,636,654,8,4,"#37394f")
            if fraction:
                self.rect(29,636,max(6,654*fraction),8,4,"#9971ff")
            hover = self.add("cancel",708,598,164,50,state.phase=="working")
            self.rect(708,598,164,50,13,"#42314b" if hover else "#302738","#594055")
            self.label(790,623,t("cancel"),15,"#ffbbc6",True,"m")
            return
        if state.notice:
            self.label(30,624,t(state.notice),14,SOFT,limit=360)
        x = 420 if done or state.notice else 28
        if done:
            hover = self.add("show",28,598,376,50)
            self.rect(28,598,376,50,13,"#393453" if hover else "#292642","#514674")
            self.label(216,623,t("show"),16,TEXT,True,"m")
        enabled = bool(state.info and not state.busy)
        hover = self.add("start",x,598,872-x,50,enabled)
        a,b = ("#9661ff","#7156eb") if hover else ("#8551f1","#6448dc")
        if not enabled:
            a,b = "#383450","#302f49"
        self.rect(x,598,872-x,50,13,a,None,b)
        mid = (x+872)/2
        color = "#ffffff" if enabled else "#aaa7c7"
        msg = t("repeat" if done else "compress")
        width = font(self.s(16),True).getlength(msg)/self.scale
        self.icon("compress",mid-width/2-5,623,21,color)
        self.label(mid+15,623,msg,16,color,True,"m")

    def render(self, state, width=W, height=H):
        self.scale = min(width/W, height/H, 2.5)
        self.offset = ((width-self.s(W))//2,(height-self.s(H))//2)
        self.state, self.hot = state, {}
        self.t = lambda key: tr(state.lang,key)
        self.image = Image.new("RGB",(width,height),BG)
        self.draw = ImageDraw.Draw(self.image)
        self.header()
        self.input_card()
        self.controls()
        self.summary()
        self.footer()
        if state.focus in self.hot:
            a,b,c,d = self.hot[state.focus]
            self.draw.rounded_rectangle((*self.xy(a-2,b-2),*self.xy(c+2,d+2)),
                                        radius=self.s(10),outline=VIOLET,width=max(1,self.s(2)))
        return self.image
