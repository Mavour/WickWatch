"""Compact, local PNG cards for Telegram. A text view can be sent independently."""
from io import BytesIO

from settings_menu import View

BG, PANEL, FG, MUTED = "#14191e", "#202830", "#f2f6f7", "#a6b4be"
MINT, RED, AMBER = "#75f0c0", "#ff818a", "#ffc575"
WIDTH = 720


class Card(View):
    def __new__(cls, text, buttons, *, mode, title, subtitle="", rows=(), curve=(), month=()):
        view = super().__new__(cls,text,buttons)
        view.caption = f"{mode} · {title}"
        view.photo = render(mode,title,subtitle,rows,curve,month)
        return view


def render(mode,title,subtitle,rows,curve,month):
    from PIL import Image, ImageDraw, ImageFont
    height = 146+len(rows)*58+(210 if curve else 0)+(len(month)*62+38 if month else 0)+22
    image = Image.new("RGB",(WIDTH,height),BG)
    draw = ImageDraw.Draw(image)
    fonts = {}

    def label(x,y,value,size=26,color=FG,width=640,anchor="lt"):
        value = str(value)
        while size>=14:
            if size not in fonts:
                fonts[size] = ImageFont.load_default(size=size)
            if draw.textlength(value,font=fonts[size])<=width or size==14:
                break
            size -= 1
        draw.text((x,y),value,font=fonts[size],fill=color,anchor=anchor)

    label(30,22,f"WICKWATCH   /   {mode}",23,MINT)
    label(30,56,title,45)
    label(31,112,subtitle,22,MUTED)
    y = 146
    for title,value,tone in rows:
        draw.rounded_rectangle((24,y,696,y+50),radius=11,fill=PANEL)
        label(40,y+14,title,24,MUTED,width=268)
        label(677,y+10,value,32,tone or FG,width=360,anchor="rt")
        y += 58
    if curve:
        draw.rounded_rectangle((24,y,696,y+196),radius=11,fill=PANEL)
        label(43,y+13,"EKUITAS REALISASI RELATIF",21,MUTED)
        low,high = min(curve),max(curve)
        plot = [(50+i*620/max(1,len(curve)-1), y+170-float((v-low)/(high-low))*116 if high!=low else y+111)
                for i,v in enumerate(curve)]
        for offset in (60,114,170):
            draw.line((45,y+offset,674,y+offset),fill="#34424b",width=1)
        color = MINT if curve[-1]>=curve[0] else RED
        if len(plot)>1:
            draw.line(plot,fill=color,width=4,joint="curve")
        else:
            x,last = plot[0]
            draw.ellipse((x-4,last-4,x+4,last+4),fill=color)
        y += 210
    if month:
        for i,day in enumerate(("Sen","Sel","Rab","Kam","Jum","Sab","Min")):
            label(32+i*96,y,day,21,MUTED,width=90)
        y += 30
        for week in month:
            for i,(day,total) in enumerate(week):
                if not day:
                    continue
                x = 24+i*96
                draw.rounded_rectangle((x,y,x+90,y+55),radius=9,fill=PANEL)
                label(x+7,y+5,day,20)
                if total is not None:
                    label(x+7,y+29,total,20,RED if total.startswith("-") else MINT,width=76)
            y += 62
    out = BytesIO()
    image.save(out,format="PNG",compress_level=5)
    return out.getvalue()
