#!/usr/bin/env python3
"""Dark mode for both sites: follows the visitor's system setting (Safari, iPhone, Chrome, ...).

  python3 tools/dark_mode.py                          # this site (the folder containing tools/)
  python3 tools/dark_mode.py ../vst-squared.github.io # another site folder

Re-run after any generator (both publish scripts do it before each publish).
- assets/css/main.css: the MAIN block below goes at the end, between /* dark-mode:start/end */.
- every *.html: each <style> gets, at its end, the same rules with dark colours, worked out from
  the light ones (light surface -> dark surface, dark text -> light text, coloured buttons kept).
  EXTRA (below) holds what cannot be derived: Plotly plots, script-made colours, white plot images.
Light mode is untouched: everything sits in @media screen and (prefers-color-scheme: dark).
Safe to re-run: blocks are replaced, not duplicated. Line endings of each file are kept.
"""
import re, sys, glob, os, colorsys

START, END = '/* dark-mode:start (tools/dark_mode.py) */', '/* dark-mode:end */'
MEDIA = '@media screen and (prefers-color-scheme: dark)'
PAGE, CARD, LINE = '#0e1520', '#172131', '#2f3e54'

MAIN = '''
	:root { color-scheme: dark; }
	#main-wrapper, .wrapper.style1, .wrapper.style3 { background: #0e1520; text-shadow: none; }
	body, input, select, textarea { color: #aebccd; }
	h1, h2, h3, h4, h5, h6, b, strong, form label, header p strong { color: #e6ecf4; }
	.date, header p, dl.contact dt { color: #9fb0c5; }
	hr, header.major, header.major:after, table.default tr, ul.menu li, ul.divided li, .venue { border-color: #2f3e54; }
	blockquote { border-left-color: #2f3e54; }
	form input[type="text"], form input[type="email"], form input[type="password"], form select, form textarea {
		border-color: #2f3e54; background-color: #1d293b;
	}
	.hero-title { color: #e6ecf4; }
	.hero-title .accent-text { color: #5cc0f5; }
'''

# only added to pages whose own HTML contains the first string
EXTRA = [
    ('--primary-navy', '''
.status-msg, .tab-bar .tab:hover { color: #e6ecf4 !important; }
'''),
    ('--band:', '''
.band-chip, .cmp-chip { border-color: color-mix(in srgb, var(--band) 55%, #cbd5e1); }
'''),
    ('--tcd:', '''
html .dm-head .target-badge, html .stk-tile .v { color: var(--tc) !important; }
html .stk-tile .v.pend { color: #8b9cb3 !important; }
'''),
    ('ptl-bar', '''
.ptl-inkind { --rgb: 139, 92, 246; }
'''),
    # plots drawn by Plotly on a light background (not the Home timeline, which is black already)
    ('class="agn-', 'PLOTLY'), ('id="sz-map"', 'PLOTLY'), ('id="plot"', 'PLOTLY'),
    ('id="sz-map"', '''
.js-line[style*="rgb(30, 41, 59)"] { stroke: #dbe4ef !important; }
.js-line[style*="rgb(203, 213, 225)"] { stroke: #52647c !important; }
.sz-info [style*="background"], .sz-meas [style*="background"] { background: #1d293b !important; }
[style*="color:#475569"], [style*="color:#64748b"] { color: #9fb0c5 !important; }
'''),
    ('tdg-svg', '''
.tdg-svg [stroke="#334155"], .tdg-svg [stroke="#0f172a"] { stroke: #8b9cb3; }
svg [stroke="#000"] { stroke: #f1f5f9; }
.tdg-svg [stroke="#1e3a8a"] { stroke: #7c93f5; }
.tdg-svg [fill="#1e3a8a"] { fill: #7c93f5; }
[style*="background:#1e3a8a"], [style*="background: rgb(30, 58, 138)"] { background: #7c93f5 !important; }
'''),
    # matplotlib plots are white PNGs: keep their colours, soften the white a little
    ('class="td-', '''
.tab-panel img { background: #fff; border-radius: 8px; filter: brightness(0.9); }
'''),
    # light-curve pages shown inside the _page / _lc frames
    ('id="plot"', '''
:root { color-scheme: dark; }
body { background: #0e1520; color: #cbd5e1; }
h1, h2, h3 { color: #e6ecf4; }
.pill, .gate button { color: #dbe4ef; }
.pill.active { color: #fff; }
input[type="number"], input[type="password"] { background: #1d293b; color: #e6ecf4; border: 1px solid #2f3e54; }
img { border-color: #2f3e54 !important; }
'''),
]
PLOTLY = '''
.js-plotly-plot .main-svg { background: transparent !important; }
.js-plotly-plot .cartesianlayer .bg, .js-plotly-plot .bglayer .bg { fill: #131c2a !important; }
.js-plotly-plot .legend .bg { fill: #172131 !important; fill-opacity: 0.8 !important; }
.js-plotly-plot .xgrid, .js-plotly-plot .ygrid { stroke: #26344a !important; }
.js-plotly-plot .zl { stroke: #3a4b64 !important; }
.js-plotly-plot .xlines-above, .js-plotly-plot .ylines-above, .js-plotly-plot .xtick path, .js-plotly-plot .ytick path,
.js-plotly-plot path.xtick, .js-plotly-plot path.ytick { stroke: #5b6d86 !important; }
.js-plotly-plot .xtick text, .js-plotly-plot .ytick text, .js-plotly-plot .g-xtitle text, .js-plotly-plot .g-ytitle text,
.js-plotly-plot .legendtext, .js-plotly-plot .annotation-text { fill: #aebccd !important; }
.js-plotly-plot .modebar { background: transparent !important; }
.js-plotly-plot .modebar-group { background: transparent !important; }
.js-plotly-plot .modebar-btn .icon path { fill: #8b9cb3 !important; }
'''

NAMED = {'white': (255, 255, 255), 'black': (0, 0, 0)}
TOKEN = re.compile(r'#[0-9a-fA-F]{3,8}\b|rgba?\([\d.,\s%]+\)|(?<![\w-])(?:white|black)(?![\w-])')

def parse(tok):
    if tok in NAMED: return NAMED[tok] + (1.0,)
    if tok[0] == '#':
        h = tok[1:]
        if len(h) in (3, 4): h = ''.join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + ((int(h[6:8], 16) / 255) if len(h) == 8 else 1.0,)
    v = [x.strip() for x in tok[tok.index('(') + 1:-1].split(',')]
    return tuple(int(float(x)) for x in v[:3]) + (float(v[3]) if len(v) > 3 else 1.0,)

def show(rgb, a):
    return '#%02x%02x%02x' % rgb if a >= 1 else 'rgba(%d, %d, %d, %g)' % (rgb + (a,))

def hexrgb(h): return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

def lum(rgb):
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return sum(w * f(c / 255) for w, c in zip((0.2126, 0.7152, 0.0722), rgb))

def dark(tok, role):
    """dark-mode counterpart of one colour used as 'bg', 'text' or 'line'"""
    r, g, b, a = parse(tok)
    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    chroma = (max(r, g, b) - min(r, g, b)) / 255
    if role == 'text':
        if a < 1 or lum((r, g, b)) > 0.45: return tok
        if chroma < 0.22 and s < 0.5:                       # greys and slates
            for lim, col in ((0.16, '#e6ecf4'), (0.30, '#cbd5e1'), (0.40, '#aebccd'), (0.56, '#9fb0c5')):
                if l < lim: return col
            return '#8b9cb3'
        if l < 0.13: return '#e6ecf4'
        while l < 0.95:                                     # coloured: same hue, readable on a card
            rgb = tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, l, min(s, 0.9)))
            if (lum(rgb) + 0.05) / (lum(hexrgb(CARD)) + 0.05) >= 6: return show(rgb, 1)
            l += 0.01
        return tok
    if l < 0.8 or (chroma > 0.3 and l < 0.86) or a < 0.6: return tok     # strong colours, veils
    if role == 'line':
        if chroma < 0.1: return LINE if l < 0.94 else '#253247'
        return show(tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, 0.33, 0.4)), a)
    if chroma < 0.06:                                       # white / grey surfaces
        for lim, col in ((0.9, '#2a384e'), (0.935, '#26344a'), (0.965, '#223045'), (0.995, '#1d293b')):
            if l < lim: return show(hexrgb(col), a)
        return show(hexrgb(CARD), a)
    return show(tuple(round(c * 255) for c in colorsys.hls_to_rgb(h, 0.17, 0.42)), a)   # pale tints

def role_of(prop):
    if prop.startswith('--'):
        if re.search(r'bg|light', prop): return 'bg'
        if re.search(r'border|line', prop): return 'line'
        if re.search(r'text|accent|muted', prop): return 'text'
        return None
    if prop.startswith('background'): return 'bg'
    if prop in ('color', 'fill'): return 'text'
    if prop.startswith(('border', 'outline')) or prop == 'box-shadow': return 'line'
    return None

def split_decls(body):
    out, depth, cur = [], 0, ''
    for c in body:
        depth += (c == '(') - (c == ')')
        if c == ';' and depth == 0: out.append(cur); cur = ''
        else: cur += c
    return [d for d in out + [cur] if ':' in d]

def convert(css):
    """dark versions of all colour declarations of css, as a list of rule strings (order kept)"""
    out, i = [], 0
    while True:
        j = css.find('{', i)
        if j < 0: return out
        depth, k = 1, j + 1
        while k < len(css) and depth:
            depth += (css[k] == '{') - (css[k] == '}'); k += 1
        sel, body = ' '.join(css[i:j].split()), css[j + 1:k - 1]
        i = k
        if sel.startswith('@'):
            if sel.startswith(('@media', '@supports')) and 'print' not in sel:
                inner = convert(body)
                if inner: out.append(sel + ' { ' + ' '.join(inner) + ' }')
            continue
        decls = []
        for d in split_decls(body):
            prop, val = (x.strip() for x in d.split(':', 1))
            role = role_of(prop)
            if not role or 'url(' in val: continue
            if not (TOKEN.search(val) or 'var(' in val or role != 'line' and prop in ('color', 'background')): continue
            decls.append(prop + ': ' + ' '.join(TOKEN.sub(lambda m: dark(m.group(0), role), val).split()))
        if decls: out.append(sel + ' { ' + '; '.join(decls) + '; }')

def strip(s):
    return re.sub(r'\n?[ \t]*' + re.escape(START) + r'.*?' + re.escape(END), '', s, flags=re.S)

def write(path, new, raw):
    if b'\r\n' in raw: new = new.replace('\n', '\r\n')
    data = new.encode('utf-8')
    if data == raw: return False
    with open(path, 'wb') as fh: fh.write(data)
    return True

def read(path):
    raw = open(path, 'rb').read()
    return raw, raw.decode('utf-8').replace('\r\n', '\n')

def page(html):
    base = strip(html)
    extra, seen = '', set()
    for key, css in EXTRA:
        css = PLOTLY if css == 'PLOTLY' else css
        if key in base and css not in seen: seen.add(css); extra += css
    n = [0]
    def one(m):
        rules = convert(re.sub(r'/\*.*?\*/', '', m.group(2), flags=re.S))
        n[0] += 1
        if n[0] == 1: rules += extra.strip().split('\n') if extra else []
        if not rules: return m.group(0)
        body = m.group(2); tail = re.search(r'\n?[ \t]*$', body).group(0)
        block = '\n'.join([START, MEDIA + ' {'] + rules + ['}', END])
        return m.group(1) + body[:len(body) - len(tail)] + '\n' + block + tail + m.group(3)
    # <style> elements only, never look-alikes inside scripts
    parts = re.split(r'(<script\b.*?</script>)', base, flags=re.S)
    return ''.join(p if p.startswith('<script') else
                   re.sub(r'(<style[^>]*>)(.*?)(</style>)', one, p, flags=re.S) for p in parts)

def process(site):
    changed = 0
    css = os.path.join(site, 'assets', 'css', 'main.css')
    raw, s = read(css)
    changed += write(css, strip(s).rstrip('\n') + '\n' + START + '\n' + MEDIA + ' {' + MAIN + '}\n' + END + '\n', raw)
    for f in sorted(glob.glob(os.path.join(site, '*.html'))):
        raw, s = read(f)
        changed += write(f, page(s), raw)
    print('dark mode:', os.path.basename(site), '-', changed, 'files updated')

if __name__ == '__main__':
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for d in (sys.argv[1:] or [here]):
        process(os.path.abspath(d))
