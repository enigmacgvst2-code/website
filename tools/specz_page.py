#!/usr/bin/env python3
"""Interactive spectroscopic-redshift page of a target field (INTERNAL site only): <target>_specz.html.

A zoomable VST u g r i z color image (OpenSeadragon, DZI tiles) with every spectroscopic redshift of the field
as a marker coloured by its quality flag. Clicking a marker shows z, flag, source, r (2" aperture, VST) and
cluster membership; FORS2 objects also show their 2D and 1D spectra (Plotly) with the lines at that z.
A link card goes at the bottom of <target>_anc.html (between <!-- specz-link:start/end -->, after the last card,
outside the <section> cards, so tools/ancillary_extra.py, ancillary_color.py and ancillary_completeness.py keep it).

Usage (from ~/Sites/website):
  python3 tools/specz_page.py                    # every target in TARGETS: tiles (if missing), spectra, page, link
  python3 tools/specz_page.py J0335-1927 --redo-image
  options: --data (ANCILLARY_DATA, default ~/VST/ANCILLARY_DATA), --catalogs (default ~/CATALOGS), --site (default .)

Inputs (TARGETS):
  cube   make_color_images.py ugriz cube (banner look). The page image is a box of `size` arcsec cut from it and
         tone-mapped to the --look deep rendering: a per-channel lookup table measured where the cube overlaps
         the deep zoom preview `deep` (same pixels, so the look matches the Color Image card).
  fors2  FORS2 data products (E. Maraboli): catalogue (ID = file number + 1000), Reduced data/<pointing>/<n>_1dflux,
         _2d, _sky.fits (linear wavelength grid). The newest catalogue is used for all FORS2 redshifts.
  specz  merged spec-z table: its MUSE and literature rows (its FORS2 rows are replaced by the FORS2 catalogue).
  phot   multiband catalogue: r_VST_MAG_APER_2p0 of the nearest source within 1".
Measurements closer than 0.6" are one object (repeated FORS2 slits, FORS2 + MUSE). Members: |v| <= dv around zcl,
flag != 1.

Outputs: images/<t>_VST/specz/field_files/ (tiles), field.json (geometry), spectra/<ID>.js + <ID>_2d.jpg, and
<t>_specz.html (data inline). Idempotent.
"""
import os, sys, json, math, re, csv, html, argparse
sys.dont_write_bytecode = True
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ancillary_color import read_cube, wcs

Image.MAX_IMAGE_PIXELS = None
C_KMS = 299792.458

TARGETS = {
    'J0335-1927': dict(
        name='COOL J0335-1927',
        centre=(53.76672556, -19.46444938), size=840,       # image box (arcsec) covers all FORS2 + MUSE redshifts
        cube='COOL_J0335-1927/color/COOL_J0335-1927_ugriz_cube.fits',
        deep=('COOL_J0335-1927/color/COOL_J0335-1927_ugriz_zoom_53.7668_-19.4639.png', (53.7668333, -19.46390), 640),
        fors2='COOL_J0335-1927/FORS2_DATA', fors2_cat='Catalogues/COOL0335_FORS2zcat_fullcommented.dat',
        fors2_resp='spectrophotometric_calibration.fits',   # SPH2D = response curve on the spectra's grid (for the _sky files)
        specz='COOL_J0335-1927/specz/COOL_J0335-1927_specz.csv',
        phot='COOL_J0335-1927/COOL_J0335-1927_hotcold_multiband.fits',
        zcl=0.417, dv=3000.,
        fors2_note='VLT/FORS2 MXU, program 116.299H, PI Grillo; redshifts and reduced spectra by E. Maraboli',
    ),
}
FLAGS = {'3': 'Secure', '9': 'Single line (&gt;90%)', '2': 'Likely (~80%)', '1': 'Unknown', 'L': 'Literature'}
RANK = {'3': 0, '9': 1, 'L': 1.5, '2': 2, '1': 9}
SRC = {'this_work_MUSE': 'MUSE', 'NED_literature': 'Literature (NED)', '6dFGS_DR3': '6dFGS DR3'}


# ------------------------------------------------------------------ image
def deep_lut(cube, w2p, scale, deep_fn, deep_c, deep_size):
    """Per-channel 256-entry LUT: banner cube value -> deep-look value, from their overlap (same pixel grid)."""
    deep = np.asarray(Image.open(deep_fn))[..., :3]
    x, y = [int(v) for v in w2p(*deep_c)]; hs = int(deep_size/scale/2)
    c = np.stack([cube[k, y-hs:y+hs, x-hs:x+hs] for k in range(3)], -1)[::-1]
    if c.shape != deep.shape:
        raise SystemExit('deep preview %s does not match the cube box %s' % (deep.shape, c.shape))
    luts = []
    for k in range(3):
        ck, dk = c[..., k].ravel(), deep[..., k].ravel()
        cnt = np.bincount(ck, minlength=256); o = np.argsort(ck, kind='stable'); ds = dk[o]; e = np.r_[0, np.cumsum(cnt)]
        med = np.array([np.median(ds[e[v]:e[v+1]]) if cnt[v] > 30 else np.nan for v in range(256)])
        v = np.arange(256); ok = ~np.isnan(med); m = np.interp(v, v[ok], med[ok]); last = v[ok].max()
        if last < 255:
            sl = (m[last]-m[max(last-20, 0)])/max(min(20, last), 1); m[v > last] = m[last] + sl*(v[v > last]-last)
        m = np.maximum.accumulate(np.clip(m, 0, 255)); m[0] = 0
        luts.append(np.round(m).astype(np.uint8))
    return luts

def write_dzi(img, out, ts=510, ov=1, q=86):
    W, H = img.size; top = math.ceil(math.log2(max(W, H))); n = 0
    for L in range(top, -1, -1):
        sc = 2.0**(L-top); w, h = max(1, math.ceil(W*sc)), max(1, math.ceil(H*sc))
        im = img if L == top else img.resize((w, h), Image.LANCZOS)
        d = os.path.join(out, str(L)); os.makedirs(d, exist_ok=True)
        for cx in range(math.ceil(w/ts)):
            for cy in range(math.ceil(h/ts)):
                x0, y0 = cx*ts-(ov if cx else 0), cy*ts-(ov if cy else 0)
                im.crop((x0, y0, min(w, (cx+1)*ts+ov), min(h, (cy+1)*ts+ov))).save(
                    os.path.join(d, '%d_%d.jpg' % (cx, cy)), quality=q); n += 1
    return n

def make_image(t, T, data, outdir):
    hdr, cube = read_cube(os.path.join(data, T['cube']))
    w2p, scale, eleft, nup = wcs(hdr)
    if not (eleft and nup):
        raise SystemExit('cube is not north up / east left')
    luts = deep_lut(cube, w2p, scale, os.path.join(data, T['deep'][0]), T['deep'][1], T['deep'][2])
    x, y = [int(v) for v in w2p(*T['centre'])]; hs = int(T['size']/scale/2)
    rgb = np.stack([luts[k][cube[k, y-hs:y+hs, x-hs:x+hs]] for k in range(3)], -1)[::-1]
    img = Image.fromarray(np.ascontiguousarray(rgb))
    n = write_dzi(img, os.path.join(outdir, 'field_files'))
    img.resize((900, 900), Image.LANCZOS).save(os.path.join(outdir, 'field_preview.jpg'), quality=88)
    geo = dict(w=img.size[0], h=img.size[1], x0=x-hs, ytop=y+hs-1, scale=scale, tile=510, overlap=1,
               crpix1=hdr['CRPIX1'], crpix2=hdr['CRPIX2'], crval1=hdr['CRVAL1'], crval2=hdr['CRVAL2'],
               cd1=cd_diag(hdr)[0], cd2=cd_diag(hdr)[1])
    json.dump(geo, open(os.path.join(outdir, 'field.json'), 'w'), indent=1)
    print('%s: image %d x %d px (%.0f" box), %d tiles' % (t, img.size[0], img.size[1], T['size'], n))

def cd_diag(hdr):
    """Diagonal of the CD matrix (deg/px), as tools/ancillary_color.wcs reads it (CD, or PC x CDELT)."""
    if 'CD1_1' in hdr:
        return hdr['CD1_1'], hdr['CD2_2']
    return hdr.get('PC1_1', 1.0)*hdr.get('CDELT1', 1.0), hdr.get('PC2_2', 1.0)*hdr.get('CDELT2', 1.0)

def tan_w2p(geo, ra, de):
    ra0, de0, ra, de = map(math.radians, (geo['crval1'], geo['crval2'], ra, de))
    cc = math.sin(de0)*math.sin(de) + math.cos(de0)*math.cos(de)*math.cos(ra-ra0)
    xi = math.degrees(math.cos(de)*math.sin(ra-ra0)/cc)
    eta = math.degrees((math.cos(de0)*math.sin(de) - math.sin(de0)*math.cos(de)*math.cos(ra-ra0))/cc)
    X, Y = geo['crpix1']-1 + xi/geo['cd1'], geo['crpix2']-1 + eta/geo['cd2']
    return X - geo['x0'] + 0.5, geo['ytop'] - Y + 0.5          # OpenSeadragon image coordinates (px)


# ------------------------------------------------------------------ spectra
def fits_1(fn):
    from astropy.io import fits
    with fits.open(fn) as h:
        return h[0].header, np.asarray(h[0].data, dtype=float)

def read_response(fn):
    """FORS2 spectrophotometric response (SPH2D extension): the _sky.fits files are in counts, flux = counts / response
    (up to a constant). Returned normalised to its maximum, as ints (x 1e5), with its linear wavelength grid."""
    from astropy.io import fits
    with fits.open(fn) as h:
        x = h['SPH2D']; r = np.asarray(x.data, float).ravel()
        w0 = float(x.header['CRVAL1']) + (1-float(x.header.get('CRPIX1', 1)))*float(x.header['CDELT1'])
        dw = float(x.header['CDELT1'])
    r = np.where(np.isfinite(r) & (r > 0), r, 0)/np.nanmax(r)
    return dict(w0=round(w0, 3), dw=round(dw, 6), r=[int(round(v*1e5)) for v in r])

def write_spectrum(base, folder, num, ident, outdir):
    """<ID>.js (1D flux + sky, ints) and <ID>_2d.jpg. Returns the spectrum record or None."""
    f1 = os.path.join(base, 'Reduced data', folder, '%d_1dflux.fits' % num)
    if not os.path.exists(f1):
        return None
    h, f = fits_1(f1); f = f.ravel()
    try:
        _, sky = fits_1(os.path.join(base, 'Reduced data', folder, '%d_sky.fits' % num)); sky = sky.ravel()
        if sky.size != f.size:
            raise ValueError('size')
    except Exception as e:
        print('  %s: no usable sky spectrum (%s) - smoothing unweighted' % (ident, e)); sky = np.zeros(f.size)
    try:
        _, d2 = fits_1(os.path.join(base, 'Reduced data', folder, '%d_2d.fits' % num))
    except Exception as e:
        print('  %s: no usable 2D spectrum (%s)' % (ident, e)); d2 = np.full((31, f.size), np.nan)
    w0, dw = float(h['CRVAL1']) + (1-float(h['CRPIX1']))*float(h['CDELT1']), float(h['CDELT1'])
    fin = np.isfinite(f); amp = np.nanpercentile(np.abs(f[fin]), 99.9) if fin.any() else 1.0
    fs = (amp/20000.0) or 1e-30
    fi = [int(round(v/fs)) if np.isfinite(v) else None for v in f]
    sk = np.nan_to_num(sky, nan=0.0); top = np.percentile(sk, 99.5); sk = np.clip(sk/top, 0, 2) if top > 0 else sk*0
    si = [int(round(v*1000)) for v in sk]
    rec = dict(id=ident, w0=round(w0, 3), dw=round(dw, 6), fs=float('%.6g' % (fs*1e17)), f=fi, s=si)
    with open(os.path.join(outdir, '%s.js' % ident), 'w') as o:
        o.write('SZ_SPEC(%s);\n' % json.dumps(rec, separators=(',', ':')))
    good = d2[np.isfinite(d2).any(1)]
    fill = np.nanmedian(good) if good.size else 0.0
    g = np.where(np.isfinite(d2), d2, fill)
    lo, hi = np.percentile(g[np.isfinite(d2)], [2, 99]) if np.isfinite(d2).any() else (0, 1)
    has2d = bool(np.isfinite(d2).any())
    im = np.clip((g-lo)/max(hi-lo, 1e-30), 0, 1)[::-1]
    Image.fromarray((im*255+0.5).astype(np.uint8)).save(os.path.join(outdir, '%s_2d.jpg' % ident), quality=90)
    exp = h.get('HIERARCH PND EXPTIME') or h.get('PND EXPTIME')
    return dict(id=ident, rows=int(d2.shape[0]) if has2d else 0, w0=round(w0, 3), dw=round(dw, 6), n=int(f.size),
                grism=str(h.get('HIERARCH PND GRISM', h.get('PND GRISM', ''))).strip(),
                exp=round(float(exp)/3600, 2) if exp else None)


# ------------------------------------------------------------------ catalogues
def read_fors2_cat(fn):
    rows = []
    for line in open(fn, encoding='utf-8', errors='replace'):
        if line.startswith('#') or not line.strip():
            continue
        p = line.rstrip('\n').split('\t')
        if len(p) < 7:
            p = p + [''] * (7-len(p))
        rows.append(dict(id=p[0].strip(), ra=float(p[1]), dec=float(p[2]), z=float(p[3]), q=p[4].strip(),
                         comment=p[5].strip(), instr=p[6].strip()))
    return rows

class Phot:
    """VST multiband catalogue: positions and r (2" aperture) for nearest-source matching."""
    def __init__(self, fn):
        from astropy.io import fits
        with fits.open(fn, memmap=True) as h:
            t = h[1].data
            self.ra, self.de = np.asarray(t['ALPHA_J2000'], float), np.asarray(t['DELTA_J2000'], float)
            self.m = np.asarray(t['r_VST_MAG_APER_2p0'], float)
        self.order = np.argsort(self.de); self.des = self.de[self.order]
    def nearest(self, ra, dec, rad=1.0):
        """(index, separation ", dRA*cos ", dDec ") of the nearest source within rad (catalogue - input), or None."""
        a, b = np.searchsorted(self.des, dec-rad/3600), np.searchsorted(self.des, dec+rad/3600); idx = self.order[a:b]
        if not len(idx):
            return None
        dx = (self.ra[idx]-ra)*math.cos(math.radians(dec))*3600; dy = (self.de[idx]-dec)*3600; d = np.hypot(dx, dy); k = d.argmin()
        return (idx[k], d[k], dx[k], dy[k]) if d[k] <= rad else None

def register(meas, P, nmin=8, mlim=24.0):
    """Median offset (VST catalogue - spectroscopic coordinates) per FORS2 mask/chip and for MUSE; applied to the
    plotted positions (px, py). Groups with < nmin matches take the median of their whole source."""
    def grp(m):
        return ('FORS2', m.get('instr', '')) if m['src'] == 'FORS2' else (m['src'], '')
    offs = {}
    for m in meas:
        n = P.nearest(m['ra'], m['dec'], 1.0)
        if n and np.isfinite(P.m[n[0]]) and P.m[n[0]] < mlim:
            offs.setdefault(grp(m), []).append(n[2:])
            offs.setdefault((m['src'], '*'), []).append(n[2:])
    med = {g: np.median(np.array(v), 0) for g, v in offs.items() if len(v) >= nmin}
    used = {}
    for m in meas:
        g = grp(m); o = med.get(g, med.get((m['src'], '*'), np.zeros(2)))
        m['px'] = m['ra'] + o[0]/3600/math.cos(math.radians(m['dec'])); m['py'] = m['dec'] + o[1]/3600
        used[g] = (float(o[0]), float(o[1]), len(offs.get(g, [])))
    return used

def r_mags(P, objs):
    for o in objs:
        n = P.nearest(o['px'], o['py'], 1.0)
        if n and np.isfinite(P.m[n[0]]) and 0 < P.m[n[0]] < 40:
            o['r'] = round(float(P.m[n[0]]), 2); o['rsep'] = round(float(n[1]), 2); o['_off'] = (n[2], n[3])

def collect(t, T, data, catalogs, site, geo, specdir):
    base = os.path.join(data, T['fors2'])
    meas = []
    for r in read_fors2_cat(os.path.join(base, T['fors2_cat'])):
        folder = r['instr'].replace('FORS2-', '')
        sp = write_spectrum(base, folder, int(r['id'])-1000, r['id'], specdir)
        meas.append(dict(key='f'+r['id'], src='FORS2', id=r['id'], ra=r['ra'], dec=r['dec'],
                         z=r['z'] if r['z'] > 0 else None, q=r['q'], comment=r['comment'], instr=folder, spec=sp))
    nf = len(meas); nspec = sum(1 for m in meas if m['spec'])
    T['_resp'] = read_response(os.path.join(base, T['fors2_resp'])) if T.get('fors2_resp') else None
    old_fors2 = 0
    for r in csv.DictReader(open(os.path.join(data, T['specz']))):
        if r['survey'] == 'this_work_FORS2':
            old_fors2 += 1; continue
        src = SRC.get(r['survey'], r['survey'])
        mid = r['orig_id'] if r['survey'] == 'this_work_MUSE' and r['orig_id'] else r['id'].split('_')[-1]
        q = r['qflag'] if r['survey'] == 'this_work_MUSE' and r['qflag'] else 'L'
        ref = r['ref'] if r['survey'] != 'this_work_MUSE' else ''
        lit = ''
        if r.get('lit_z'):
            lit = 'Literature z = %s (%s)' % (r['lit_z'], r.get('lit_ref', ''))
        elif r.get('other_surveys'):
            lit = 'Also in ' + r['other_surveys'].replace(';', ', ').replace('_', ' ')
        meas.append(dict(key=('m' if src == 'MUSE' else 'l')+mid, src=src, id=mid, ra=float(r['ra']), dec=float(r['dec']),
                         z=float(r['z']), q=q, comment=r.get('cls', '') if r.get('cls') not in ('', 'unknown') else '',
                         ref=ref, note=lit, spec=None))
    P = Phot(os.path.join(catalogs, T['phot']))
    reg = register(meas, P)
    # group measurements of the same object (< 0.6", registered positions)
    objs = []
    for m in sorted(meas, key=lambda m: (RANK.get(m['q'], 5), m['src'] != 'FORS2')):
        for o in objs:
            if math.hypot((m['px']-o['px'])*math.cos(math.radians(o['py'])), m['py']-o['py'])*3600 < 0.6:
                o['meas'].append(m); break
        else:
            objs.append(dict(ra=m['ra'], dec=m['dec'], px=m['px'], py=m['py'], meas=[m]))
    out, outside = [], 0
    for o in objs:
        x, y = tan_w2p(geo, o['px'], o['py'])
        if not (0 <= x <= geo['w'] and 0 <= y <= geo['h']):
            outside += 1; continue
        best = o['meas'][0]
        o.update(key=best['key'], x=round(x, 1), y=round(y, 1), z=best['z'], q=best['q'], src=best['src'])
        z = best['z']
        o['mem'] = bool(z and best['q'] != '1' and abs(C_KMS*(z-T['zcl'])/(1+T['zcl'])) <= T['dv'])
        o['v'] = round(C_KMS*(z-T['zcl'])/(1+T['zcl'])) if o['mem'] else None
        out.append(o)
    r_mags(P, out)
    T['_reg'] = reg
    out.sort(key=lambda o: (o['src'] != 'FORS2', int(re.sub(r'\D', '', o['meas'][0]['id']) or 0)))
    print('%s: %d FORS2 entries (%d with spectra), %d other measurements, %d objects on the image, %d outside;'
          ' %d old FORS2 rows of the merged table replaced; r(2") for %d objects'
          % (t, nf, nspec, len(meas)-nf, len(out), outside, old_fors2, sum('r' in o for o in out)))
    return out


# ------------------------------------------------------------------ page
def page_html(t, T, geo, objs, anc_page):
    s = anc_page.replace('\r\n', '\n')
    body_top = s[s.index('    <body'):s.index('            <!-- Main Content Area -->')]
    foot = s[s.index('            <!-- Footer -->'):s.index('    </body>')]
    foot = re.sub(r'<!-- ([\w-]+):start -->.*?<!-- \1:end -->\n?', '', foot, flags=re.S)
    rel = 'images/%s_VST/specz' % t
    off = np.array([o['_off'] for o in objs if '_off' in o])
    med = float(np.hypot(*np.median(off, 0))) if len(off) else float('nan')
    rms = float(np.sqrt(np.mean(np.sum((off-np.median(off, 0))**2, 1)))) if len(off) else float('nan')
    nodet = [o for o in objs if 'r' not in o]
    n_nodet_muse = sum(1 for o in nodet if o['src'] == 'MUSE')
    reg = T.get('_reg', {})
    f2 = [math.hypot(v[0], v[1]) for g, v in reg.items() if g[0] == 'FORS2']
    mu = [math.hypot(v[0], v[1]) for g, v in reg.items() if g[0] == 'MUSE']
    parts = []
    if f2:
        parts.append('%.2f&ndash;%.2f&Prime; for the %d FORS2 mask/chip sets' % (min(f2), max(f2), len(f2)))
    if mu:
        parts.append('%.2f&Prime; for MUSE' % mu[0])
    astro = ('Positions: the spectroscopic coordinates are registered to the VST image before plotting, by removing their'
             ' median offset from the VST catalogue (%s); the coordinates listed are the catalogue ones. Registered, they'
             ' agree with the VST sources to %.2f&Prime; (median of the %d objects with a VST source within 1&Prime;;'
             ' scatter %.1f&Prime;, VST pixel 0.21&Prime;). The %d objects without a VST source within 1&Prime; (%d of them'
             ' from MUSE) are too faint for the VST image or blended with a brighter neighbour, so their markers can fall'
             ' on apparently empty sky or next to another galaxy.'
             % ('; '.join(parts), med, len(off), rms, len(nodet), n_nodet_muse))
    data = dict(target=t, rel=rel, zcl=T['zcl'], dv=T['dv'], flags=FLAGS, geo=geo, resp=T.get('_resp'),
                objs=[{k: o[k] for k in ('key', 'ra', 'dec', 'x', 'y', 'z', 'q', 'src', 'mem', 'v', 'r', 're', 'meas')
                       if k in o} for o in objs])
    for o in data['objs']:
        o['ra'], o['dec'] = round(o['ra'], 6), round(o['dec'], 6)
        for m in o['meas']:
            for k in ('ra', 'dec', 'key', 'px', 'py'):
                m.pop(k, None)
            for k in [k for k, v in m.items() if v in ('', None)]:
                m.pop(k)
    js = json.dumps(data, separators=(',', ':'), ensure_ascii=False).replace('</', '<\\/')
    n_f = sum(1 for o in objs for m in o['meas'] if m['src'] == 'FORS2')
    n_m = sum(1 for o in objs for m in o['meas'] if m['src'] == 'MUSE')
    n_l = sum(1 for o in objs for m in o['meas'] if m['src'] not in ('FORS2', 'MUSE'))
    desc = ('Spectroscopic redshifts in the field of the lensed quasar %s: FORS2 spectra and MUSE redshifts on the '
            'VST color image.' % t)
    head = HEAD.replace('%%TITLE%%', '(VST)² - Spectroscopic Redshifts (%s)' % t).replace(
        '%%DESC%%', html.escape(desc + ' (VST)²: Variable Source Time delays with the VST', quote=True))
    main = (MAIN.replace('%%T%%', t).replace('%%SIZE%%', '%d&prime; &times; %d&prime;' % (T['size']/60, T['size']/60))
            .replace('%%NOBJ%%', str(len(objs))).replace('%%NF%%', str(n_f)).replace('%%NM%%', str(n_m))
            .replace('%%OTHERS%%', (', %d MUSE redshifts and %d from the literature' % (n_m, n_l)) if n_l else (' and %d MUSE redshifts' % n_m))
            .replace('%%NL%%', str(n_l)).replace('%%F2NOTE%%', T['fors2_note'])
            .replace('%%ZCL%%', '%.3f' % T['zcl']).replace('%%DV%%', '%d' % T['dv']).replace('%%ASTRO%%', astro))
    if not n_l:   # no literature redshift inside the image: drop its filter and legend entries
        main = re.sub(r'\s*<label><input type="checkbox" data-q="L".*?</label>', '', main)
        main = re.sub(r'\s*<label><input type="checkbox" data-s="lit".*?</label>', '', main)
        main = re.sub(r'\s*<span><span class="sz-shape" style="transform:rotate.*?Literature</span>', '', main)
    return head + body_top + main + foot + SCRIPT.replace('%%DATA%%', js) + '    </body>\n</html>\n'

HEAD = r'''<!DOCTYPE HTML>
<html>
    <head>
        <title>%%TITLE%%</title>
    <!-- head-meta:start -->
    <meta name="description" content="%%DESC%%" />
    <link rel="icon" type="image/png" sizes="32x32" href="images/favicon-32.png" />
    <link rel="apple-touch-icon" href="images/apple-touch-icon.png" />
    <!-- head-meta:end -->
        <meta charset="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no" />
        <link rel="stylesheet" href="assets/css/main.css" />
        <style>
            .sz-intro { max-width: 60em; margin: 0 auto 1.6em auto; text-align: center; color: #475569; line-height: 1.6; }
            .sz-back { display: inline-block; margin-bottom: 1em; font-size: 0.9em; }
            .sz-card { border-radius: 8px; padding: 22px; margin-bottom: 26px; background: #fff;
                box-shadow: 0 4px 12px rgba(0,0,0,0.04); border: 1px solid #e2e8f0; border-left: 6px solid transparent;
                border-image: none; position: relative; }
            .sz-card::before { content: ''; position: absolute; left: -6px; top: -1px; bottom: -1px; width: 6px;
                border-radius: 8px 0 0 8px; background: linear-gradient(180deg, #7c3aed, #2563eb, #0891b2, #16a34a, #eab308, #ea580c, #dc2626); }
            .sz-card h3 { margin: 0 0 0.6em 0; font-size: 1.15em; color: #334155; }
            .sz-card h3 .sz-spec-title { text-transform: none; letter-spacing: 0; }
            .sz-controls { display: flex; flex-wrap: wrap; gap: 8px 18px; align-items: center; margin-bottom: 12px; font-size: 0.9em; color: #334155; }
            .sz-controls fieldset { border: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: center; }
            .sz-controls legend { float: left; font-weight: 600; margin-right: 6px; padding: 0; color: #64748b; font-size: 0.92em; }
            .sz-controls label { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; white-space: nowrap; margin: 0; font-weight: 400; color: #334155; }
            .sz-controls input[type=checkbox] { display: inline-block; appearance: auto; -webkit-appearance: checkbox; opacity: 1;
                position: static; width: 14px; height: 14px; margin: 0; z-index: auto; }
            .sz-controls input[type=checkbox] + label::before { display: none; }
            .sz-controls input[type=number], .sz-controls input[type=search], .sz-spec-ctl select {
                width: 5.5em; padding: 2px 6px; height: 1.9em; font-size: 0.95em; border: 1px solid #cbd5e1; border-radius: 4px;
                display: inline-block; line-height: 1.2; background: #fff; color: #1e293b; }
            .sz-controls input[type=search] { width: 9em; }
            .sz-count { margin-left: auto; color: #64748b; font-size: 0.92em; }
            .sz-swatch { display: inline-block; width: 11px; height: 11px; border-radius: 50%; border: 2.5px solid; box-sizing: border-box; }
            .sz-grid { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 18px; align-items: start; }
            #sz-map { width: 100%; height: 640px; background: #000; border-radius: 6px; position: relative; overflow: hidden; }
            .sz-mk { width: 13px; height: 13px; border: none; border-radius: 50%; box-sizing: border-box; cursor: pointer; --c: #fff;
                box-shadow: inset 0 0 0 2px var(--c), inset 0 0 0 3px rgba(0,0,0,0.45), 0 0 0 1px rgba(0,0,0,0.65); transition: transform 0.12s; }
            .sz-mk.muse { border-radius: 2px; }
            .sz-mk.lit { border-radius: 2px; transform: rotate(45deg) scale(0.9); }
            .sz-mk:hover { transform: scale(1.5); }
            .sz-mk.lit:hover { transform: rotate(45deg) scale(1.35); }
            .sz-mk.sel, .sz-mk.sel:hover { transform: scale(1.7); box-shadow: inset 0 0 0 2px var(--c), 0 0 0 1.5px #fff, 0 0 8px 2px rgba(255,255,255,0.7); z-index: 5; }
            .sz-mk.lit.sel, .sz-mk.lit.sel:hover { transform: rotate(45deg) scale(1.55); }
            .sz-mk.hide { display: none !important; }   /* OpenSeadragon sets an inline display:block on overlays */
            .sz-coord { position: absolute; right: 56px; top: 8px; z-index: 3; color: #e2e8f0; font: 12px/1.3 ui-monospace, Menlo, monospace;
                background: rgba(15,23,42,0.6); padding: 3px 7px; border-radius: 4px; pointer-events: none; }
            .sz-scale { position: absolute; left: 10px; bottom: 10px; z-index: 3; color: #f8fafc; font: 12px/1 system-ui, sans-serif; pointer-events: none; text-shadow: 0 0 3px #000; }
            .sz-scale div { height: 4px; border: 2px solid #f8fafc; border-top: none; margin-top: 3px; }
            .sz-compass { position: absolute; right: 12px; top: 10px; z-index: 3; color: #f8fafc; font: 12px system-ui, sans-serif; pointer-events: none; text-shadow: 0 0 3px #000; text-align: right; }
            .sz-info { font-size: 0.92em; color: #1e293b; min-height: 200px; }
            .sz-info .sz-empty { color: #64748b; }
            .sz-info h4 { margin: 0 0 6px 0; font-size: 1.2em; color: #0f172a; }
            .sz-info table { width: 100%; border-collapse: collapse; margin: 0 0 10px 0; }
            .sz-info td { padding: 3px 4px; border-bottom: 1px solid #f1f5f9; vertical-align: top; }
            .sz-info td:first-child { color: #64748b; white-space: nowrap; width: 38%; }
            .sz-chip { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 0.85em; font-weight: 600; border: 1px solid; }
            .sz-meas { margin-top: 8px; }
            .sz-meas h5 { margin: 6px 0 4px 0; font-size: 0.95em; color: #475569; }
            .sz-meas .sz-m { padding: 6px 8px; border: 1px solid #e2e8f0; border-radius: 6px; margin-bottom: 6px; background: #f8fafc; }
            .sz-meas .sz-m.on { border-color: #7c3aed; background: #f5f3ff; }
            .sz-meas button { font-size: 0.82em !important; padding: 2px 10px !important; border-radius: 4px; border: 1px solid #7c3aed !important;
                background: #fff !important; color: #6d28d9 !important; cursor: pointer; line-height: 1.6 !important; height: auto !important;
                letter-spacing: 0 !important; text-transform: none !important; font-weight: 600; box-shadow: none !important; margin-top: 4px; }
            .sz-meas button:hover { background: #7c3aed !important; color: #fff !important; }
            .sz-spec-ctl { display: flex; flex-wrap: wrap; gap: 6px 16px; align-items: center; font-size: 0.88em; color: #334155; margin-bottom: 6px; }
            .sz-spec-ctl label { display: inline-flex; gap: 4px; align-items: center; margin: 0; font-weight: 400; color: #334155; }
            .sz-spec-ctl input[type=checkbox] { display: inline-block; appearance: auto; -webkit-appearance: checkbox; opacity: 1; position: static; width: 14px; height: 14px; margin: 0; }
            #sz-plot { width: 100%; height: 440px; }
            .sz-spec-title { font-weight: 600; color: #0f172a; }
            .sz-table-wrap { max-height: 460px; overflow: auto; border: 1px solid #e2e8f0; border-radius: 6px; }
            .sz-table { width: 100%; border-collapse: collapse; font-size: 0.86em; margin: 0; }
            .sz-table th { position: sticky; top: 0; background: #f1f5f9; color: #334155; text-align: left; padding: 6px 8px; cursor: pointer; white-space: nowrap; user-select: none; z-index: 1; }
            .sz-table td { padding: 4px 8px; border-top: 1px solid #f1f5f9; white-space: nowrap; }
            .sz-table tr:hover td { background: #f8fafc; cursor: pointer; }
            .sz-table tr.sel td { background: #ede9fe; }
            .sz-legend { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 0.85em; color: #475569; margin-top: 8px; }
            .sz-legend > span:not(.sz-note) { display: inline-flex; align-items: center; gap: 5px; }
            .sz-astro { font-size: 0.85em; color: #475569; margin: 6px 0 0 0; line-height: 1.5; }
            .sz-shape { display: inline-block; width: 11px; height: 11px; border: 2px solid #475569; box-sizing: border-box; }
            @media (max-width: 980px) { .sz-grid { grid-template-columns: 1fr; } .sz-count { margin-left: 0; } }
            @media (max-width: 600px) { .sz-card { padding: 14px; } #sz-plot { height: 380px; } }
        </style>
    </head>
'''

MAIN = r'''            <!-- Main Content Area -->
            <div id="main-wrapper">
                <div class="wrapper style1">
                    <div class="container">
                        <header class="major" style="text-align: center; margin-bottom: 20px;">
                            <h2>%%T%% &mdash; Spectroscopic Redshifts</h2>
                        </header>
                        <p class="sz-intro"><a class="sz-back" href="%%T%%_anc.html">&larr; Ancillary data</a><br>
                            %%SIZE%% VST u g r i z color image with the %%NOBJ%% objects observed spectroscopically:
                            %%NF%% FORS2 spectra (%%F2NOTE%%)%%OTHERS%%.
                            Click a marker for its redshift, quality flag and r magnitude (2&Prime; aperture, VST);
                            FORS2 objects also show their 2D and 1D spectra.</p>

                        <section class="sz-card">
                            <div class="sz-controls" id="sz-controls">
                                <fieldset><legend>Flag</legend>
                                    <label><input type="checkbox" data-q="3" checked><span class="sz-swatch" style="border-color:#16a34a"></span>3 secure</label>
                                    <label><input type="checkbox" data-q="9" checked><span class="sz-swatch" style="border-color:#2563eb"></span>9 single line</label>
                                    <label><input type="checkbox" data-q="2" checked><span class="sz-swatch" style="border-color:#eab308"></span>2 likely</label>
                                    <label><input type="checkbox" data-q="1" checked><span class="sz-swatch" style="border-color:#dc2626"></span>1 unknown</label>
                                    <label><input type="checkbox" data-q="L" checked><span class="sz-swatch" style="border-color:#e2e8f0;background:#94a3b8"></span>literature</label>
                                </fieldset>
                                <fieldset><legend>Source</legend>
                                    <label><input type="checkbox" data-s="FORS2" checked>FORS2</label>
                                    <label><input type="checkbox" data-s="MUSE" checked>MUSE</label>
                                    <label><input type="checkbox" data-s="lit" checked>Literature</label>
                                </fieldset>
                                <fieldset><legend>z</legend>
                                    <input type="number" id="sz-zmin" step="0.01" min="0" placeholder="min" aria-label="minimum redshift">
                                    &ndash; <input type="number" id="sz-zmax" step="0.01" min="0" placeholder="max" aria-label="maximum redshift">
                                </fieldset>
                                <fieldset>
                                    <label><input type="checkbox" id="sz-mem">Cluster members only</label>
                                </fieldset>
                                <fieldset><input type="search" id="sz-find" placeholder="Find ID&hellip;" aria-label="find an object by ID"></fieldset>
                                <span class="sz-count" id="sz-count"></span>
                            </div>
                            <div class="sz-grid">
                                <div>
                                    <div id="sz-map">
                                        <div class="sz-coord" id="sz-coord">RA, Dec</div>
                                        <div class="sz-compass">N &uarr;<br>E &larr;</div>
                                        <div class="sz-scale" id="sz-scale"><span></span><div></div></div>
                                    </div>
                                    <div class="sz-legend">
                                        <span><span class="sz-shape" style="border-radius:50%"></span>FORS2</span>
                                        <span><span class="sz-shape" style="border-radius:2px"></span>MUSE</span>
                                        <span><span class="sz-shape" style="transform:rotate(45deg) scale(0.85)"></span>Literature</span>
                                        <span class="sz-note">Members: |v| &le; %%DV%% km/s around z<sub>cl</sub> = %%ZCL%% (flag &ne; 1). Scroll or pinch to zoom, drag to pan.</span>
                                    </div>
                                    <p class="sz-astro">%%ASTRO%%</p>
                                </div>
                                <div class="sz-info" id="sz-info"><p class="sz-empty">Click a marker on the image or a row in the table below.</p></div>
                            </div>
                        </section>

                        <section class="sz-card" id="sz-spec-card" style="display:none">
                            <h3>FORS2 spectrum <span class="sz-spec-title" id="sz-spec-title"></span></h3>
                            <div class="sz-spec-ctl">
                                <label>Smoothing <select id="sz-smooth"><option value="1">none</option><option value="3">3 px</option>
                                    <option value="5" selected>5 px</option><option value="9">9 px</option><option value="15">15 px</option></select></label>
                                <label><input type="checkbox" id="sz-lines" checked>Lines at z</label>
                                <label><input type="checkbox" id="sz-sky" checked>Sky spectrum</label>
                                <span style="color:#64748b">Top: 2D spectrum. Smoothing weights pixels by the inverse sky level (counts). Sky: telluric spectrum flux-calibrated with the FORS2 spectrophotometric response, arbitrary scale. Observed wavelength; hover for the rest frame.</span>
                            </div>
                            <div id="sz-plot"></div>
                        </section>

                        <section class="sz-card">
                            <h3>All objects</h3>
                            <div class="sz-table-wrap"><table class="sz-table" id="sz-table"><thead><tr>
                                <th data-k="id">ID</th><th data-k="src">Source</th><th data-k="z">z</th><th data-k="q">Flag</th>
                                <th data-k="r">r (2&Prime;)</th><th data-k="mem">Member</th><th data-k="ra">RA</th><th data-k="dec">Dec</th>
                            </tr></thead><tbody></tbody></table></div>
                        </section>
                    </div>
                </div>
            </div>

'''

SCRIPT = r'''<script src="https://cdn.jsdelivr.net/npm/openseadragon@4.1.1/build/openseadragon/openseadragon.min.js"></script>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<script type="application/json" id="sz-data">%%DATA%%</script>
<script>
(function () {
    var D = JSON.parse(document.getElementById('sz-data').textContent), G = D.geo;
    var QC = {'3': '#16a34a', '9': '#2563eb', '2': '#eab308', '1': '#dc2626', 'L': '#94a3b8'};
    var QBG = {'3': '#f0fdf4', '9': '#eff6ff', '2': '#fefce8', '1': '#fef2f2', 'L': '#f8fafc'};
    var QN = D.flags, objs = D.objs, byKey = {}, sel = null, specCache = {}, curSpec = null;
    objs.forEach(function (o) { byKey[o.key] = o; o.ids = o.meas.map(function (m) { return m.id; }); o.name = label(o); });
    function label(o) { var m = o.meas[0]; return (m.src === 'FORS2' ? '' : m.src === 'MUSE' ? 'MUSE ' : '') + m.id; }
    function srcKind(s) { return s === 'FORS2' ? 'FORS2' : s === 'MUSE' ? 'MUSE' : 'lit'; }
    function fz(z) { return z == null ? '&ndash;' : (+z).toFixed(5); }
    function chip(q) { return '<span class="sz-chip" style="color:' + QC[q] + ';border-color:' + QC[q] + ';background:' + QBG[q] + '">' +
        (q === 'L' ? '' : 'QF ' + q + ' &middot; ') + QN[q] + '</span>'; }
    function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
    function sexa(v, h) { var s = v < 0 ? '−' : (h ? '' : '+'); v = Math.abs(h ? v / 15 : v);
        var a = Math.floor(v), b = Math.floor((v - a) * 60), c = ((v - a) * 60 - b) * 60;
        return s + (a < 10 ? '0' : '') + a + ':' + (b < 10 ? '0' : '') + b + ':' + (c < 10 ? '0' : '') + c.toFixed(h ? 2 : 1); }

    // ---------------- map
    // explicit pixel height (square, at most 78% of the window): with a CSS aspect-ratio box Safari mis-sizes the viewer
    var mapBox = document.getElementById('sz-map');
    function sizeMap() { mapBox.style.height = Math.round(Math.max(320, Math.min(mapBox.clientWidth, window.innerHeight * 0.78))) + 'px'; }
    sizeMap(); window.addEventListener('resize', sizeMap);
    var viewer = OpenSeadragon({
        id: 'sz-map', prefixUrl: 'https://cdn.jsdelivr.net/npm/openseadragon@4.1.1/build/openseadragon/images/',
        tileSources: {Image: {xmlns: 'http://schemas.microsoft.com/deepzoom/2008', Url: D.rel + '/field_files/', Format: 'jpg',
            Overlap: String(G.overlap), TileSize: String(G.tile), Size: {Width: String(G.w), Height: String(G.h)}}},
        showNavigator: true, navigatorPosition: 'BOTTOM_RIGHT', navigatorSizeRatio: 0.16, showRotationControl: false,
        maxZoomPixelRatio: 5, visibilityRatio: 0.6, constrainDuringPan: true, animationTime: 0.6,
        gestureSettingsMouse: {clickToZoom: false, dblClickToZoom: true}, gestureSettingsTouch: {clickToZoom: false}
    });
    var mapEl = document.getElementById('sz-map');
    viewer.addHandler('open', function () {
        var item = viewer.world.getItemAt(0);
        objs.forEach(function (o) {
            var el = document.createElement('div');
            el.className = 'sz-mk ' + (o.src === 'FORS2' ? 'fors2' : o.src === 'MUSE' ? 'muse' : 'lit') + (o.mem ? ' mem' : '');
            el.style.setProperty('--c', QC[o.q]);
            el.title = o.name + '  z = ' + (o.z == null ? '-' : o.z) + (o.q === 'L' ? '  (literature)' : '  QF ' + o.q);
            o.el = el;
            viewer.addOverlay({element: el, location: item.imageToViewportCoordinates(o.x, o.y),
                placement: OpenSeadragon.Placement.CENTER, checkResize: false});
            new OpenSeadragon.MouseTracker({element: el, clickHandler: function (e) { e.preventDefaultAction = true; select(o, false); }});
        });
        applyFilters(); scaleBar();
        var h = decodeURIComponent(location.hash.slice(1)); if (h && byKey[h]) select(byKey[h], true);
    });
    viewer.addHandler('animation', scaleBar); viewer.addHandler('resize', scaleBar);
    function scaleBar() {
        var item = viewer.world.getItemAt(0); if (!item) return;
        var p0 = item.imageToViewerElementCoordinates(new OpenSeadragon.Point(0, 0)),
            p1 = item.imageToViewerElementCoordinates(new OpenSeadragon.Point(100, 0));
        var pxPerAs = (p1.x - p0.x) / 100 / G.scale, steps = [2, 5, 10, 20, 30, 60, 120, 180, 300], best = steps[0];
        steps.forEach(function (s) { if (s * pxPerAs <= 140) best = s; });
        var sb = document.getElementById('sz-scale');
        sb.querySelector('div').style.width = (best * pxPerAs).toFixed(0) + 'px';
        sb.querySelector('span').innerHTML = best >= 60 ? (best / 60) + '&prime;' : best + '&Prime;';
    }
    function pix2sky(x, y) {   // OpenSeadragon image px -> RA, Dec (deg), inverse TAN
        var X = x - 0.5 + G.x0, Y = G.ytop - (y - 0.5), r = Math.PI / 180;
        var xi = (X - (G.crpix1 - 1)) * G.cd1 * r, eta = (Y - (G.crpix2 - 1)) * G.cd2 * r, a0 = G.crval1 * r, d0 = G.crval2 * r;
        var den = Math.cos(d0) - eta * Math.sin(d0), ra = a0 + Math.atan2(xi, den);
        var de = Math.atan2(Math.sin(d0) + eta * Math.cos(d0), Math.sqrt(xi * xi + den * den));
        return [((ra / r) + 360) % 360, de / r];
    }
    new OpenSeadragon.MouseTracker({element: viewer.canvas, moveHandler: function (e) {
        var item = viewer.world.getItemAt(0); if (!item) return;
        var p = item.viewerElementToImageCoordinates(e.position), s = pix2sky(p.x, p.y);
        document.getElementById('sz-coord').textContent = 'RA ' + sexa(s[0], true) + '  Dec ' + sexa(s[1], false);
    }});

    // ---------------- filters
    var ctl = document.getElementById('sz-controls');
    function applyFilters() {
        var qs = {}, ss = {};
        ctl.querySelectorAll('input[data-q]').forEach(function (c) { qs[c.dataset.q] = c.checked; });
        ctl.querySelectorAll('input[data-s]').forEach(function (c) { ss[c.dataset.s] = c.checked; });
        var zmin = parseFloat(document.getElementById('sz-zmin').value), zmax = parseFloat(document.getElementById('sz-zmax').value);
        var mem = document.getElementById('sz-mem').checked, n = 0;
        objs.forEach(function (o) {
            var ok = qs[o.q] !== false && o.meas.some(function (m) { return ss[srcKind(m.src)] !== false; }) && (!mem || o.mem);
            if (!isNaN(zmin)) ok = ok && o.z != null && o.z >= zmin;
            if (!isNaN(zmax)) ok = ok && o.z != null && o.z <= zmax;
            o.shown = ok; if (ok) n++;
            if (o.el) o.el.classList.toggle('hide', !ok);
            if (o.row) o.row.style.display = ok ? '' : 'none';
        });
        document.getElementById('sz-count').textContent = n + ' of ' + objs.length + ' objects shown';
    }
    ctl.addEventListener('change', applyFilters);
    ctl.addEventListener('input', function (e) { if (e.target.type === 'number') applyFilters(); });
    document.getElementById('sz-find').addEventListener('keydown', function (e) {
        if (e.key !== 'Enter') return; e.preventDefault();
        var v = this.value.trim().toLowerCase().replace(/^muse\s*/, 'm'); if (!v) return;
        var o = objs.filter(function (o) { return o.meas.some(function (m) {
            return String(m.id).toLowerCase() === v || ((m.src === 'MUSE' ? 'm' : '') + m.id).toLowerCase() === v; }); })[0];
        if (o) select(o, true); else this.setCustomValidity('not found'), this.reportValidity(), this.setCustomValidity('');
    });

    // ---------------- selection + info
    function select(o, pan) {
        if (sel && sel.el) sel.el.classList.remove('sel');
        if (sel && sel.row) sel.row.classList.remove('sel');
        sel = o; if (o.el) o.el.classList.add('sel'); if (o.row) o.row.classList.add('sel');
        history.replaceState(null, '', '#' + o.key);
        if (pan) { var item = viewer.world.getItemAt(0);
            if (item) { var half = 40 / G.scale, b = viewer.viewport.getBounds(), r = item.imageToViewportRectangle(o.x - half, o.y - half, 2 * half, 2 * half);
                if (b.width > 2.5 * r.width) viewer.viewport.fitBounds(r);
                else viewer.viewport.panTo(item.imageToViewportCoordinates(o.x, o.y)); } }
        var rows = [['RA, Dec', sexa(o.ra, true) + ' ' + sexa(o.dec, false)],
            ['Redshift', '<b>' + fz(o.z) + '</b>'], ['Flag', chip(o.q)],
            ['r (2&Prime;)', o.r != null ? o.r.toFixed(2) : '<span style="color:#64748b">no separate VST source within 1&Prime; (too faint or blended)</span>'],
            ['Member', o.mem ? 'yes (v = ' + (o.v > 0 ? '+' : '') + o.v + ' km/s)' : 'no']];
        var h = '<h4>' + esc(o.name) + '</h4><table>' + rows.map(function (r) { return '<tr><td>' + r[0] + '</td><td>' + r[1] + '</td></tr>'; }).join('') + '</table>';
        h += '<div class="sz-meas"><h5>' + (o.meas.length > 1 ? o.meas.length + ' measurements' : 'Measurement') + '</h5>';
        var first = null;
        o.meas.forEach(function (m, i) {
            h += '<div class="sz-m" data-i="' + i + '"><b>' + esc(m.src) + (m.src === 'FORS2' || m.src === 'MUSE' ? ' ' + esc(m.id) : '') +
                '</b> &middot; z = ' + fz(m.z) + ' &middot; ' + (m.q === 'L' ? 'literature' : 'QF ' + m.q);
            if (m.comment) h += '<br><span style="color:#475569">' + esc(m.comment) + '</span>';
            if (m.instr) h += '<br><span style="color:#64748b">' + esc(m.instr) + (m.spec && m.spec.exp ? ' &middot; ' + esc(m.spec.grism) + ', ' + m.spec.exp + ' h' : '') + '</span>';
            if (m.ref) h += '<br><span style="color:#64748b">' + esc(m.ref) + '</span>';
            if (m.note) h += '<br><span style="color:#64748b">' + esc(m.note) + '</span>';
            if (m.spec) { h += '<br><button type="button" data-spec="' + i + '">Show spectrum</button>'; if (first === null) first = i; }
            h += '</div>';
        });
        h += '</div>';
        var info = document.getElementById('sz-info'); info.innerHTML = h;
        info.querySelectorAll('button[data-spec]').forEach(function (b) {
            b.addEventListener('click', function () { showSpec(o, +b.dataset.spec, true); }); });
        if (first !== null) showSpec(o, first, false); else document.getElementById('sz-spec-card').style.display = 'none';
    }

    // ---------------- spectra
    var EM = [['Ly\u03b1', 1215.67], ['C IV', 1549.06], ['C III]', 1908.73], ['Mg II', 2798.75], ['[O II]', 3727.4],
              ['H\u03b2', 4861.33], ['[O III]', 4958.91], ['[O III]', 5006.84], ['H\u03b1', 6562.8], ['[N II]', 6583.45], ['[S II]', 6724]];
    var AB = [['Ca K', 3933.66], ['Ca H', 3968.47], ['H\u03b4', 4101.7], ['G', 4304.4], ['H\u03b3', 4340.5], ['Mg b', 5175.3], ['Na D', 5892.5]];
    window.SZ_SPEC = function (rec) { specCache[rec.id] = rec; var cb = specCache['_cb_' + rec.id]; if (cb) cb(rec); };
    function loadSpec(id, cb) {
        if (specCache[id] && specCache[id].f) return cb(specCache[id]);
        specCache['_cb_' + id] = cb;
        var s = document.createElement('script'); s.src = D.rel + '/spectra/' + encodeURIComponent(id) + '.js'; document.head.appendChild(s);
    }
    function showSpec(o, i, scroll) {
        var m = o.meas[i]; curSpec = {o: o, m: m};
        document.querySelectorAll('#sz-info .sz-m').forEach(function (d) { d.classList.toggle('on', +d.dataset.i === i); });
        var card = document.getElementById('sz-spec-card'); card.style.display = '';
        document.getElementById('sz-spec-title').innerHTML = '&middot; ID ' + esc(m.id) + ' &middot; z = ' + fz(m.z) + ' &middot; QF ' + m.q +
            (m.comment ? ' &middot; <span style="font-weight:400;color:#475569">' + esc(m.comment) + '</span>' : '');
        loadSpec(m.id, function (rec) { if (curSpec && curSpec.m === m) draw(rec, m); });
        if (scroll) card.scrollIntoView({behavior: 'smooth', block: 'nearest'});
    }
    function smooth(f, s, k) {
        if (k <= 1) return f;
        var out = new Array(f.length), h = (k - 1) / 2;
        for (var i = 0; i < f.length; i++) {
            var sw = 0, sf = 0;
            for (var j = Math.max(0, i - h); j <= Math.min(f.length - 1, i + h); j++) {
                if (f[j] == null) continue; var w = 1 / (s[j] + 0.03); sw += w; sf += w * f[j]; }
            out[i] = sw > 0 ? sf / sw : null;
        }
        return out;
    }
    function skyFlux(w, s) {   // _sky.fits are counts: divide by the spectrophotometric response, normalise for display
        var R = D.resp, out = new Array(s.length);
        for (var i = 0; i < s.length; i++) {
            var r = 1;
            if (R) { var j = Math.round((w[i] - R.w0) / R.dw); r = (j >= 0 && j < R.r.length) ? R.r[j] / 1e5 : 0; }
            out[i] = r > 0.01 ? s[i] / r : null;
        }
        var top = pct(out.filter(function (v, i) { return w[i] > 6150 && w[i] < 9400; }), 99);
        return out.map(function (v) { return v == null || !(top > 0) ? null : Math.min(v / top, 2); });
    }
    function pct(a, p) { var b = a.filter(function (v) { return v != null && isFinite(v); }).sort(function (x, y) { return x - y; });
        return b.length ? b[Math.min(b.length - 1, Math.max(0, Math.round(p / 100 * (b.length - 1))))] : 0; }
    function draw(rec, m) {
        var n = rec.f.length, w = new Array(n), f = new Array(n), s = new Array(n), rest = new Array(n), z = m.z || 0;
        for (var i = 0; i < n; i++) { w[i] = rec.w0 + i * rec.dw; f[i] = rec.f[i] == null ? null : rec.f[i] * rec.fs; s[i] = rec.s[i] / 1000; rest[i] = w[i] / (1 + z); }
        var rows = (m.spec && m.spec.rows) || 31, has2d = !(m.spec && m.spec.rows === 0);
        var k = +document.getElementById('sz-smooth').value, fsm = smooth(f, s, k);   // weights: sky in counts (photon noise)
        var sky = skyFlux(w, s);
        var core = fsm.filter(function (v, i) { return w[i] > 6150 && w[i] < 9400; });
        var lo = pct(core, 1), hi = pct(core, 99.5), pad = (hi - lo) * 0.12 || 1;
        var yr = [lo - pad, hi + pad * 2.2];
        var tr = [];
        if (document.getElementById('sz-sky').checked)
            tr.push({x: w, y: sky, yaxis: 'y3', type: 'scatter', mode: 'lines', line: {width: 0}, fill: 'tozeroy', fillcolor: 'rgba(56,189,248,0.18)', hoverinfo: 'skip', name: 'sky'});
        if (k > 1) tr.push({x: w, y: f, type: 'scatter', mode: 'lines', line: {color: '#cbd5e1', width: 0.8}, hoverinfo: 'skip', name: 'raw'});
        tr.push({x: w, y: fsm, customdata: rest, type: 'scatter', mode: 'lines', line: {color: '#1e293b', width: 1.1}, name: 'flux',
            hovertemplate: '\u03bb<sub>obs</sub> %{x:.1f} \u00c5<br>\u03bb<sub>rest</sub> %{customdata:.1f} \u00c5<br>F %{y:.3g}<extra></extra>'});
        tr.push({x: [rec.w0], y: [0], yaxis: 'y2', type: 'scatter', mode: 'markers', marker: {opacity: 0}, hoverinfo: 'skip', showlegend: false});
        var shapes = [], ann = [], wmin = rec.w0, wmax = rec.w0 + (n - 1) * rec.dw;
        if (document.getElementById('sz-lines').checked && m.z != null && m.z > 0) {
            [[EM, '#7c3aed'], [AB, '#c2410c']].forEach(function (g) {
                var last = -1e9;
                g[0].forEach(function (L) {
                    var x = L[1] * (1 + z); if (x < wmin || x > wmax) return;
                    shapes.push({type: 'line', xref: 'x', yref: 'y domain', x0: x, x1: x, y0: 0, y1: 0.9, line: {color: g[1], width: 1, dash: 'dot'}});
                    var up = (x - last) < 70; last = x;
                    if (document.getElementById('sz-plot').clientWidth > 560) ann.push({x: x, xref: 'x', y: up ? 0.985 : 0.93, yref: 'y domain', text: L[0], showarrow: false, font: {size: 10, color: g[1]}, yanchor: 'bottom'});
                });
            });
        }
        var layout = {
            margin: {l: 60, r: 14, t: 8, b: 44}, showlegend: false, hovermode: 'x', dragmode: 'zoom',
            paper_bgcolor: '#fff', plot_bgcolor: '#fff', font: {family: 'system-ui, -apple-system, Segoe UI, sans-serif', size: 12, color: '#334155'},
            xaxis: {range: [wmin, wmax], title: {text: 'Observed wavelength (\u00c5)'}, anchor: 'y', showgrid: false, ticks: 'outside', mirror: true, linecolor: '#94a3b8'},
            yaxis: {domain: [0, 0.76], range: yr, title: {text: 'F<sub>\u03bb</sub> (10<sup>\u221217</sup>)'}, zeroline: true, zerolinecolor: '#e2e8f0', showgrid: false, ticks: 'outside', mirror: true, linecolor: '#94a3b8'},
            yaxis2: {domain: [0.8, 1], range: [0, rows], showticklabels: false, showgrid: false, zeroline: false, fixedrange: true, anchor: 'x', mirror: true, linecolor: '#94a3b8', showline: true},
            yaxis3: {overlaying: 'y', range: [0, 4.5], visible: false, fixedrange: true},
            images: has2d ? [{source: D.rel + '/spectra/' + encodeURIComponent(rec.id) + '_2d.jpg', xref: 'x', yref: 'y2', x: rec.w0 - rec.dw / 2, y: rows,
                sizex: n * rec.dw, sizey: rows, sizing: 'stretch', xanchor: 'left', yanchor: 'top', layer: 'below'}] : [],
            shapes: shapes, annotations: ann
        };
        Plotly.react('sz-plot', tr, layout, {responsive: true, displaylogo: false, modeBarButtonsToRemove: ['lasso2d', 'select2d', 'autoScale2d']});
    }
    ['sz-smooth', 'sz-lines', 'sz-sky'].forEach(function (id) {
        document.getElementById(id).addEventListener('change', function () {
            if (curSpec && specCache[curSpec.m.id] && specCache[curSpec.m.id].f) draw(specCache[curSpec.m.id], curSpec.m); });
    });

    // ---------------- table
    var tb = document.querySelector('#sz-table tbody'), sortK = null, sortD = 1;
    function buildTable() {
        tb.innerHTML = '';
        objs.forEach(function (o) {
            var tr = document.createElement('tr');
            tr.innerHTML = '<td>' + esc(o.name) + (o.meas.length > 1 ? ' <span style="color:#94a3b8">(+' + (o.meas.length - 1) + ')</span>' : '') + '</td><td>' +
                esc(o.meas.map(function (m) { return srcKind(m.src) === 'lit' ? m.src.replace(/ \(.*\)/, '') : m.src; }).filter(function (v, i, a) { return a.indexOf(v) === i; }).join(' + ')) +
                '</td><td>' + fz(o.z) + '</td><td><span class="sz-swatch" style="border-color:' + QC[o.q] + '"></span> ' + (o.q === 'L' ? 'lit.' : o.q) +
                '</td><td>' + (o.r != null ? o.r.toFixed(2) : '&ndash;') + '</td><td>' + (o.mem ? 'yes' : '') + '</td><td>' + o.ra.toFixed(5) + '</td><td>' + o.dec.toFixed(5) + '</td>';
            tr.addEventListener('click', function () { select(o, true); document.getElementById('sz-map').scrollIntoView({behavior: 'smooth', block: 'nearest'}); });
            o.row = tr; tb.appendChild(tr);
        });
    }
    function sortVal(o, k) { return k === 'id' ? (o.src === 'FORS2' ? 0 : o.src === 'MUSE' ? 1e5 : 2e5) + (parseInt(String(o.meas[0].id).replace(/\D/g, '')) || 0)
        : k === 'src' ? o.src : k === 'q' ? ({'3': 0, '9': 1, '2': 2, 'L': 3, '1': 4})[o.q] : k === 'mem' ? (o.mem ? 0 : 1) : (o[k] == null ? Infinity : o[k]); }
    document.querySelectorAll('#sz-table th').forEach(function (th) {
        th.addEventListener('click', function () {
            var k = th.dataset.k; sortD = sortK === k ? -sortD : 1; sortK = k;
            objs.sort(function (a, b) { var x = sortVal(a, k), y = sortVal(b, k);
                if (x === Infinity && y === Infinity) return 0; if (x === Infinity) return 1; if (y === Infinity) return -1;
                return (x < y ? -1 : x > y ? 1 : 0) * sortD; });
            objs.forEach(function (o) { tb.appendChild(o.row); });
        });
    });
    buildTable(); applyFilters();
})();
</script>
'''


# ------------------------------------------------------------------ Ancillary link
LINK_RE = re.compile(r'\n?[ \t]*<!-- specz-link:start -->.*?<!-- specz-link:end -->\n', re.S)
CARD_RE = re.compile(r'[ \t]*<section class="dataset-card[^"]*"[^>]*>.*?</section>\n', re.S)

def link_block(t, T, objs):
    nobj = len(objs)
    kinds = [k for k in ('FORS2', 'MUSE') if any(m['src'] == k for o in objs for m in o['meas'])]
    if any(m['src'] not in ('FORS2', 'MUSE') for o in objs for m in o['meas']):
        kinds.append('literature')
    srcs = ', '.join(kinds[:-1]) + (' and ' if len(kinds) > 1 else '') + kinds[-1]
    I = ' ' * 24
    return (f'{I}<!-- specz-link:start -->\n'
            f'{I}<style>\n'
            f'{I}    .specz-link {{ border-radius: 8px; padding: 30px; margin-bottom: 30px; box-shadow: 0 4px 12px rgba(0,0,0,0.04);\n'
            f'{I}        border: 1px solid #e2e8f0; border-left: 6px solid #7c3aed; background: linear-gradient(135deg, rgba(124,58,237,0.05) 0%, #ffffff 100%); }}\n'
            f'{I}    .specz-link .dataset-header h2 {{ color: #6d28d9; }}\n'
            f'{I}    .specz-link .dataset-header {{ border-bottom-color: rgba(124,58,237,0.2); }}\n'
            f'{I}    .specz-link .button {{ background-color: #7c3aed !important; color: #fff !important; border: none; }}\n'
            f'{I}    .specz-link .button:hover {{ background-color: #6d28d9 !important; }}\n'
            f'{I}    @media (max-width: 768px) {{ .specz-link {{ padding: 18px; }} .specz-link .button {{ white-space: normal; line-height: 1.35; padding: 0.85em 1em; }} }}\n'
            f'{I}</style>\n'
            f'{I}<div class="specz-link" data-anc-specz="1">\n'
            f'{I}    <div class="dataset-header">\n'
            f'{I}        <h2>Spectroscopic Redshifts</h2>\n'
            f'{I}    </div>\n'
            f'{I}    <p>Interactive map of the {nobj} objects observed spectroscopically in the field ({srcs}) on the VST color image,\n'
            f'{I}    with quality flags, r magnitudes (2&Prime; aperture) and the FORS2 2D and 1D spectra.</p>\n'
            f'{I}    <p><a href="{t}_specz.html" class="button icon solid fa-map-marked-alt">Open the redshift map</a></p>\n'
            f'{I}</div>\n'
            f'{I}<!-- specz-link:end -->\n')

def add_link(page, block):
    page = LINK_RE.sub('', page)
    cards = list(CARD_RE.finditer(page))
    if not cards:
        raise SystemExit('no dataset cards on the Ancillary page')
    b = cards[-1].end()
    return page[:b] + '\n' + block + page[b:]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('targets', nargs='*')
    p.add_argument('--site', default='.')
    p.add_argument('--data', default=os.path.expanduser('~/VST/ANCILLARY_DATA'))
    p.add_argument('--catalogs', default=os.path.expanduser('~/CATALOGS'))
    p.add_argument('--redo-image', action='store_true')
    a = p.parse_args()
    for t in a.targets or list(TARGETS):
        T = TARGETS[t]
        outdir = os.path.join(a.site, 'images', '%s_VST' % t, 'specz'); specdir = os.path.join(outdir, 'spectra')
        os.makedirs(specdir, exist_ok=True)
        if a.redo_image or not os.path.exists(os.path.join(outdir, 'field.json')):
            make_image(t, T, a.data, outdir)
        geo = json.load(open(os.path.join(outdir, 'field.json')))
        objs = collect(t, T, a.data, a.catalogs, a.site, geo, specdir)
        anc_fn = os.path.join(a.site, '%s_anc.html' % t)
        raw = open(anc_fn, 'rb').read(); crlf = b'\r\n' in raw; anc = raw.decode('utf-8')
        out = page_html(t, T, geo, objs, anc)
        open(os.path.join(a.site, '%s_specz.html' % t), 'w', encoding='utf-8', newline='').write(out)
        new = add_link(anc.replace('\r\n', '\n'), link_block(t, T, objs))
        if crlf:
            new = new.replace('\n', '\r\n')
        if new.encode('utf-8') != raw:
            open(anc_fn, 'w', encoding='utf-8', newline='').write(new); print('updated', anc_fn)
        print('wrote', os.path.join(a.site, '%s_specz.html' % t))

if __name__ == '__main__':
    main()
