"""Source artwork. Optional rebuild with Pillow, CairoSVG and Poppins (OFL.txt).
Run python artwork.py <directory containing Poppins_700Bold.ttf etc.>.
The compiled atlas is checked in so Buildroot needs only standard Python.
"""
import gzip
import io
import random
import struct
import sys
from pathlib import Path

import cairosvg
from PIL import Image, ImageDraw, ImageFont

rng = random.Random(7039)
data = bytearray()


def gradient(name, a, b, x=0):
    return f'<linearGradient id="{name}" x2="{x}" y2="1"><stop stop-color="#{a}"/><stop offset="1" stop-color="#{b}"/></linearGradient>'


def svg(body, w=600, h=196):
    raw = f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">{body}</svg>'
    return Image.open(io.BytesIO(cairosvg.svg2png(bytestring=raw.encode(), scale=3))).resize((w,h),Image.Resampling.LANCZOS)


def path(d,c,extra=''):
    return f'<path d="{d}" fill="#{c}" {extra}/>'


def dot(x,y,r,c,extra=''):
    return f'<circle cx="{x}" cy="{y}" r="{r}" fill="#{c}" {extra}/>'


def sea():
    s = gradient('water','22cfdb','18347c',.28)+gradient('pearl','fffdf3','ff9dcb',.5)
    s += '<rect width="600" height="196" fill="url(#water)"/>'
    for x in (194,244,324,345,488,544):
        s += path(f'M{x} 0h{rng.randint(8,44)}l-130 196h-76Z','bdfff0','opacity=".16"')
    for y,c in [(90,'1177a0'),(140,'135080'),(168,'182e6c')]:
        s += path(f'M0 {y-35} Q180 {y-42} 318 {y+12} T600 {y-36}V196H0Z',c)
    for _ in range(47):
        x,y=rng.randrange(215,598),rng.randrange(6,187)
        s+=dot(x,y,rng.choice([1,1,1,2,3]),'dffff8','opacity=".5"')
    for x,y,m in [(274,80,1),(305,66,.8),(292,98,.6),(557,48,-1),(530,36,-.7),(564,25,-.6)]:
        s+=f'<g transform="translate({x} {y}) scale({m} {abs(m)})">'+path('M-12 0Q0 -12 14 0Q2 12 -12 0L-20 7V-7Z','ffb840')+dot(7,-1,1.5,'452c52')+'</g>'
    for x,y,m,c in [(350,185,.8,'f96b81'),(565,177,1,'ff725d'),(291,202,.55,'ffb870'),(87,206,1,'1291ad')]:
        s+=f'<path transform="translate({x} {y}) scale({m})" d="M0 0V-65M0 -14Q-25 -22 -22 -49M0 -33Q17 -34 17 -58M17 -45Q29 -46 30 -68M-20 -33Q-38 -37 -36 -56" fill="none" stroke="#{c}" stroke-width="8" stroke-linecap="round"/>'
    for x in (15,42,230,260,277,315,355,544,574,602):
        s+=path(f'M{x} 196q-41 -21 -25 -65q20 12 25 48q4 -61 32 -64q10 42 -32 81','10305a')
    s+='''<g transform="translate(450 110) rotate(-9)" stroke="#452b67" stroke-width="4" stroke-linejoin="round">
    <path d="M-55 16Q-106 -24 -67 -38Q-75 -61 -45 -61Q-36 -83 -13 -74Q7 -88 23 -70Q51 -72 55 -50Q82 -45 72 -24Q98 1 52 25Z" fill="#ff968c"/>
    <path d="M-52 17Q-111 -45 -41 -49Q0 -81 50 -34Q75 -43 64 9L21 41Z" fill="#d35384" stroke="none"/>
    <path d="M-71 -39L-36 -5M-46 -60L-20 -11M-15 -72L-7 -21M24 -68L12 -14M54 -50L31 -6M72 -23L41 8" stroke="#9c406d" fill="none"/>
    <ellipse cy="27" rx="88" ry="24" fill="#ffca99"/>
    <ellipse cy="25" rx="74" ry="16" fill="#a83263"/>
    <circle r="37" fill="url(#pearl)"/>
    <path d="M-88 26Q-58 50 0 40Q54 49 88 26L68 51Q40 78 -11 67Q-63 69 -88 26Z" fill="#f77f85"/>
    <path d="M-50 44l13 16m18 -17l6 22m27 -22l-4 21m35 -22l-13 18" stroke="#a83b68"/>
    <circle cx="-13" cy="-15" r="10" fill="white" stroke="none"/>
    <circle cx="-22" cy="-2" r="4" fill="white" stroke="none"/></g>'''
    for x,y,r in [(390,37,16),(502,70,11),(418,102,11),(363,83,7),(518,113,8),(317,31,6)]:
        s+=path(f'M{x} {y-r}q1 {r} {r} {r}q-{r} 2 -{r} {r}q-2 -{r} -{r} -{r}q{r} -1 {r} -{r}','fffde3')
    return s


def alpine():
    s=gradient('sky','ff7543','ffde8a')+'<rect width="600" height="196" fill="url(#sky)"/>'
    s+=dot(472,82,67,'fff5b9')
    for x,y in [(300,55),(483,95),(543,29),(216,79)]:
        s+=path(f'M{x} {y}q5 -10 20 -8q15 -26 33 0q21 -8 26 8Z','fff4d5')
    s+=path('M0 46L214 110L292 69L334 99L418 24L513 110L584 53L600 61V196H0','8c5189')
    s+=path('M309 145L418 24L476 81L438 63L425 78L408 64L396 83L380 76Z','fff4de')
    s+=path('M0 96L186 80L342 165L385 98L460 160L600 66V196H0','493769')
    for x in range(210,620,11):
        y=rng.randint(100,153)+int(38*(1-abs(x-417)/207))
        s+=path(f'M{x} {y}l-12 30h5l-11 24h36l-12 -24h5Z','25234e')
    s+='''<path d="M220 0L600 85" stroke="#341b49" stroke-width="4"/>
    <g transform="translate(483 58)"><path d="M-8 -3l19 5l-10 24" stroke="#321f4e" fill="none" stroke-width="7"/>
    <rect x="-53" y="22" width="106" height="81" rx="22" fill="#ff5440" stroke="#341b49" stroke-width="5"/>
    <rect x="-47" y="33" width="94" height="40" rx="10" fill="#302759"/>
    <path d="M-41 40H6L-26 67H-41ZM15 40h16L0 66h-16Z" fill="#7061a6"/>
    <path d="M0 32V74" stroke="#ff8359" stroke-width="5"/><path d="M-48 80h96" stroke="#ffcb5b" stroke-width="6"/></g>'''
    return s


def arcade(bricks):
    s=gradient('sky',*(['2562c7','17375c'] if bricks else ['a852dc','3b2785']))
    s+='<rect width="600" height="196" fill="url(#sky)"/>'
    for i in range(28):
        s+=path(f'M444 93l{rng.randrange(-500,501)} {rng.randrange(-270,251)}h40Z','ffeafa','opacity=".09"')
    s+='<g transform="rotate(-12 440 80)">'
    for i in range(3):
        for j in range(5):
            if i==2 and j in (2,3): continue
            x,y=302+j*61,15+i*30
            c=['ff6547','ffac26','ffee55'][i]
            if not bricks:
                x,y=382+j*34,44+i*34
                c=['58ffd1','ff5d92','ffc354','66beff','ffd948'][(i+j//2)%5]
            w=55 if bricks else 31
            s+=f'<rect x="{x}" y="{y+4}" width="{w}" height="28" rx="5" fill="#30184d"/><rect x="{x}" y="{y}" width="{w}" height="27" rx="5" fill="#{c}"/>'
            s+=path(f'M{x+4} {y+4}h{w-8}l-5 5h-{w-18}Z','ffffff','opacity=".67"')
    if bricks:
        s+=path('M318 28L421 161L508 71L422 138Z','ffd558')+dot(507,72,16,'fffde6')
        s+='<rect x="352" y="158" width="130" height="18" rx="9" fill="#ff725e" stroke="#30184d" stroke-width="4"/>'
    return s+'</g>'


def font(size,italic=False):
    return ImageFont.truetype(str(Path(sys.argv[1])/('Poppins_700Bold'+('_Italic' if italic else '')+'.ttf')),size)


def cover(i,scene,lines):
    im=svg(scene).convert('RGB')
    d=ImageDraw.Draw(im,'RGBA')
    for x in range(330):
        d.line((x,0,x,196),(20,13,68,int(145*min(1,(330-x)/150))))
    f=font([57,55,65,39][i],True)
    for j,word in enumerate(lines):
        x,y=28,85-(len(lines)-1)*24+49*j
        for off,col,border in [(5,'#2b1856',3),(2,'#2b1856',3),(0,'#ffffea' if j==0 else '#ffde54',0)]:
            d.text((x,y+off),word,font=f,anchor='lm',fill=col,stroke_width=border)
    pal=im.quantize(256,dither=Image.Dither.NONE)
    for c in range(256):
        r,g,b=pal.getpalette()[c*3:c*3+3]
        data.extend((b,g,r,255))
    data.extend(pal.tobytes())


for i,(scene,title) in enumerate([(sea(),['PEARL','DIVE']),(alpine(),['SUMMIT']),
                                   (arcade(False),['LTris']),(arcade(True),['LBreakout2'])]):
    cover(i,scene,title)
for size in [14,17,21,28]:
    f=font(size)
    for k in range(32,127):
        im=Image.new('L',(32,36))
        ImageDraw.Draw(im).text((1,23),chr(k),font=f,anchor='ls',fill=255)
        data.append(round(f.getlength(chr(k))))
        data+=im.tobytes()

icons=[
    'M4 15Q-1 8 6 7Q6 2 11 3Q16 -1 21 3Q26 2 26 7Q33 8 28 15L23 24Q16 30 9 24ZM10 19L6 7M13 16L11 3M19 16L21 3M22 19L26 7M11 23a5 5 0 1 1 10 0a5 5 0 1 1 -10 0',
    'M3 15L16 4L29 15M7 13V27H13V19H19V27H25V13',
    'M5 6H11V26H5ZM15 6V26M19 7L24 5L29 25L24 26Z',
    'M9 18L4 26L7 29L16 20A10 10 0 0 0 28 8L22 14L17 9L23 3A10 10 0 0 0 10 18Z',
    'M4 8H9M16 8H28M4 23H17M24 23H28M9 8a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0 -7 0M17 23a3.5 3.5 0 1 0 7 0a3.5 3.5 0 1 0 -7 0',
    'M16 28L5 17C-3 6 10 0 16 10C22 0 35 6 27 17Z',
    'M7 4H19L26 11V28H7ZM11 8V13M15 8V13M19 10V13',
    'M16 3a13 13 0 1 1 0 26a13 13 0 1 1 0 -26M16 15V23M16 9V10',
    'M16 10a6 6 0 1 1 0 12a6 6 0 1 1 0 -12M16 2V5M16 27V30M2 16H5M27 16H30M6 6L8 8M24 24L26 26M6 26L8 24M24 8L26 6',
    'M3 17H10L14 6L18 26L22 17H29',
    'M3 6H29V23H3ZM16 23V28M10 28H22',
    'M4 13H10L18 6V26L10 19H4ZM22 12Q26 16 22 20M26 8Q34 16 26 24',
    'M17 5H5V27H17M12 16H29M22 9L29 16L22 23',
    'M8 12V8A8 8 0 0 1 24 8V12M5 12H27V28H5ZM16 19V22',
    'M10 6L21 16L10 26',
    'M17 4H29V16H17ZM3 4H11V12H3ZM3 18H11V26H3ZM17 22H29',
]
for icon in icons:
    data+=svg(f'<path d="{icon}" fill="none" stroke="white" stroke-width="2.8" stroke-linejoin="round" stroke-linecap="round"/>',32,32).getchannel('A').tobytes()
Path('atlas.gz').write_bytes(gzip.compress(bytes(data),mtime=0))
print(len(data))
