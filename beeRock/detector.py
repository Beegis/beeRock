# -*- coding: utf-8 -*-
"""Rock outcrop detection from RGB images (numpy + GDAL only).

Classical approach (not a neural network): colour indices to exclude
vegetation, water/shadows and man-made cover, then a local texture
criterion to keep rocky surfaces.
"""
import numpy as np
from qgis.core import QgsGeometry


def _box_mean(a, k):
    r = k // 2
    p = np.pad(a.astype(np.float64), r, mode='edge')
    c = np.cumsum(np.cumsum(p, axis=0), axis=1)
    c = np.pad(c, ((1, 0), (1, 0)))
    h, w = a.shape
    s = c[k:k + h, k:k + w] - c[0:h, k:k + w] - c[k:k + h, 0:w] + c[0:h, 0:w]
    return (s / float(k * k)).astype(np.float32)


def _local_std(gray, k):
    m = _box_mean(gray, k)
    m2 = _box_mean(gray * gray, k)
    return np.sqrt(np.maximum(m2 - m * m, 0.0))


def _grow(mask, k, frac):
    return _box_mean(mask.astype(np.float32), k) > frac


def _dil(mask, k=5):
    return _box_mean(mask.astype(np.float32), k) > 0.01


def _ero(mask, k=5):
    return _box_mean(mask.astype(np.float32), k) > 0.99


def classify(rgba, sensitivity=0.5, return_core=False):
    """rgba: uint8 HxWx4. Returns a boolean 'rock' mask.

    1) strict core: neutral / weakly saturated colour + medium-scale structure
       (excludes meadows and fields, which only have uniform micro-texture);
    2) extension: the core grows inside a more permissive mask (shadows,
       smooth or bright parts of the outcrop), always without vegetation,
       water or man-made cover;
    3) hole filling and a light majority filter.
    """
    sens = float(min(max(sensitivity, 0.0), 1.0))
    f = rgba[..., :3].astype(np.float32)
    alpha_ok = rgba[..., 3] > 250
    R, G, B = f[..., 0], f[..., 1], f[..., 2]
    S = R + G + B + 1e-3
    mx = f.max(axis=2)
    mn = f.min(axis=2)
    sat = (mx - mn) / (mx + 1e-3)
    bright = S / 3.0
    gray = 0.299 * R + 0.587 * G + 0.114 * B
    s5 = _local_std(gray, 5)
    s9 = _local_std(gray, 9)
    # medium-scale structure: contrast of the already smoothed (3x3) image
    g3 = _box_mean(gray, 3)
    s_c = _local_std(g3, 11)

    # --- thresholds (higher sensitivity = more rock) ---
    tex_t = 5.0 - 3.0 * sens            # micro-texture
    coarse_t = 4.6 - 2.4 * sens         # medium-scale structure
    sat_core = 0.22 + 0.20 * sens       # colour: weakly saturated rock
    sat_relax = sat_core + 0.08

    # --- vegetation, meadows (also dry) and fields ---
    exg = (2 * G - R - B) / S
    green = (exg > 0.03) | ((G >= R * 0.97) & (G >= B * 0.97) & (sat > 0.10))
    # uniform yellow-brown (dry grass, stubble, ploughed soil)
    yellow = ((R + G - 2 * B) / S > 0.22) & (sat > 0.28) & (s_c < coarse_t * 1.6)
    veg = green | yellow
    veg_d = _grow(veg, 5, 0.25)

    # --- water / deep smooth shadows ---
    blue = (B - R) / S
    water = ((blue > 0.03) & (s9 < 7) & (bright < 170)) | \
            ((bright < 45) & (s5 < 2.2))
    water_d = _grow(water, 5, 0.2)

    # --- man-made cover ---
    roof = (sat > 0.50) & (R > G * 1.15) & (R > B * 1.4) & (bright > 70)
    vivid = (sat > 0.55) & ~veg
    asphalt = (sat < 0.12) & (bright > 35) & (bright < 125) & (s5 < 3.0) & (s_c < 3.0)
    white_flat = (bright > 205) & (s5 < 3.2) & (sat < 0.12) & (s_c < 3.0)
    anth = roof | vivid | asphalt | white_flat
    anth_d = _grow(anth, 5, 0.1)

    excl_strict = veg_d | water_d | anth_d
    excl_soft = veg | water | anth

    core = ((bright >= 50) & (bright <= 240) & (sat <= sat_core)
            & (R >= B * 0.90) & (s9 >= tex_t) & (s_c >= coarse_t)
            & ~excl_strict & alpha_ok)
    core = _grow(core, 5, 0.4)          # remove isolated pixels

    relaxed = ((bright >= 30) & (bright <= 252) & (sat <= sat_relax)
               & (R >= B * 0.85) & (s9 >= tex_t * 0.35)
               & ~excl_soft & alpha_ok)

    # grow the core inside the permissive mask (reconstruction)
    m = core.copy()
    for _ in range(8):
        grown = _dil(m, 5) & relaxed
        if not (grown & ~m).any():
            break
        m = m | grown

    # chiusura buchi e maggioranza leggera
    m = _ero(_dil(m, 7), 7) | m
    m = _grow(m, 5, 0.5)
    if return_core:
        return m & alpha_ok, core
    return m & alpha_ok


def label_components(mask):
    """8-connected component labelling in pure numpy (run-length + union-find).

    Returns (labels int32 HxW with 0 = background, number of components)."""
    h, w = mask.shape
    m = np.pad(mask.astype(np.int8), ((0, 0), (1, 1)))
    dm = np.diff(m, axis=1)
    rs, ss = np.nonzero(dm == 1)       # run starts (row, first column)
    re_, ee = np.nonzero(dm == -1)     # run ends   (row, column after the last one)
    n = len(rs)
    lab = np.zeros((h, w), np.int32)
    if n == 0:
        return lab, 0
    W2 = w + 3
    key_s = rs.astype(np.int64) * W2 + ss
    key_e = rs.astype(np.int64) * W2 + ee
    # for each run j (row r) find the runs i of row r-1 touching it (8-connectivity)
    prev_lo = (rs - 1).astype(np.int64) * W2
    lo = np.searchsorted(key_e, prev_lo + ss, side='left')          # e_i >= s_j
    hi = np.searchsorted(key_s, prev_lo + ee, side='right')         # s_i <= e_j
    ok = (rs > 0) & (hi > lo)
    j_idx = np.nonzero(ok)[0]
    cnt = (hi - lo)[j_idx]
    pj = np.repeat(j_idx, cnt)
    start = np.repeat(lo[j_idx], cnt)
    offs = np.arange(cnt.sum()) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    pi = start + offs

    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in zip(pi.tolist(), pj.tolist()):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    roots = np.fromiter((find(i) for i in range(n)), dtype=np.int64, count=n)
    _, comp = np.unique(roots, return_inverse=True)
    comp = comp.astype(np.int32) + 1
    lengths = (ee - ss).astype(np.int64)
    base = rs.astype(np.int64) * w + ss
    total = int(lengths.sum())
    pos = np.repeat(base - (np.cumsum(lengths) - lengths), lengths) + np.arange(total)
    lab.ravel()[pos] = np.repeat(comp, lengths)
    return lab, int(comp.max())


def component_shape(lab, n):
    """Per component: pixel count, length and width (px) from second moments."""
    flat = lab.ravel()
    sel = np.nonzero(flat)[0]
    lb = flat[sel]
    ys, xs = np.divmod(sel, lab.shape[1])
    cnt = np.bincount(lb, minlength=n + 1).astype(np.float64)
    c = np.maximum(cnt, 1.0)
    mx = np.bincount(lb, weights=xs, minlength=n + 1) / c
    my = np.bincount(lb, weights=ys, minlength=n + 1) / c
    vxx = np.bincount(lb, weights=xs.astype(np.float64) ** 2, minlength=n + 1) / c - mx ** 2 + 1 / 12.
    vyy = np.bincount(lb, weights=ys.astype(np.float64) ** 2, minlength=n + 1) / c - my ** 2 + 1 / 12.
    vxy = np.bincount(lb, weights=xs.astype(np.float64) * ys, minlength=n + 1) / c - mx * my
    tr = (vxx + vyy) / 2.0
    df = np.sqrt(np.maximum(((vxx - vyy) / 2.0) ** 2 + vxy ** 2, 0.0))
    l1 = np.maximum(tr + df, 1e-6)
    l2 = np.maximum(tr - df, 1e-6)
    return cnt, np.sqrt(12.0 * l1), np.sqrt(12.0 * l2)


def pale_mask(rgba):
    """Tight mask of bright, neutral, non-green pixels (road surfaces, bare rock,
    roofs). No texture windows are used, so thin features keep their real width."""
    f = rgba[..., :3].astype(np.float32)
    R, G, B = f[..., 0], f[..., 1], f[..., 2]
    S = R + G + B + 1e-3
    sat = (f.max(axis=2) - f.min(axis=2)) / (f.max(axis=2) + 1e-3)
    gray = 0.299 * R + 0.587 * G + 0.114 * B
    exg = (2 * G - R - B) / S
    return (gray >= 110) & (sat <= 0.30) & (exg < 0.015) & (rgba[..., 3] > 250)


def remove_roads(rgba, mask, max_road_px, min_cut_px=30, margin_px=7, f_bright=4.0, f_elong=2.0, f_dim=8.0, f_chain=2.0, bright_gray=195.0, protect_d=11):
    """Remove roads and tracks from the rock mask.

    Roads are found on the tight pale mask (see pale_mask), where they keep their
    real width, not on the rock mask, which is thickened by the texture windows:
    - an opening of (max_road_px) separates wide pale areas (outcrops, road-cut
      faces) from thin ones;
    - thin, long pieces are road surface; a band of margin_px around them is
      removed from the mask, except next to wide pale areas (real outcrops,
      including cuts along the road, which therefore stay).
    Returns (new mask, info dict)."""
    h, w = mask.shape
    k = int(round(max_road_px))
    k += 1 - (k % 2)
    k = min(k, 61, (min(h, w) // 5) | 1)
    info = {'roads': 0, 'cuts': 0}
    if k < 5 or not mask.any():
        return mask, info
    P = pale_mask(rgba)
    wide = _dil(_ero(P, k), k) & P
    thin = P & ~(_dil(wide, 5) | wide)
    lab, n = label_components(thin)
    if n == 0:
        return mask, info
    cnt, L, W = component_shape(lab, n)
    gray = (0.299 * rgba[..., 0] + 0.587 * rgba[..., 1] + 0.114 * rgba[..., 2]).astype(np.float64)
    mean_gray = np.bincount(lab.ravel(), weights=gray.ravel(), minlength=n + 1) / np.maximum(cnt, 1.0)
    # Very bright linear pieces are typical road surface (white gravel / asphalt
    # under sun): normal thresholds. Less bright ones are more often narrow rock
    # patches or trails: they must be much longer to count as a road.
    bright = mean_gray >= bright_gray
    road = (bright & ((cnt >= f_bright * k) | ((cnt >= f_elong * k) & (L >= 2.5 * W)))) | \
           (~bright & (cnt >= f_dim * k) & (L >= 3.0 * W))
    road[0] = False
    if not road.any():
        return mask, info
    # A linear piece that continues a recognised road (e.g. the same road in shade)
    # is a road too: propagate twice along the network.
    for _ in range(2):
        near = np.unique(lab[_dil(road[lab], 13) & thin])
        cand = np.zeros_like(road)
        cand[near[near > 0]] = True
        cand &= ~road & (cnt >= f_chain * k) & (L >= 2.5 * W)
        if not cand.any():
            break
        road |= cand
    road_px = road[lab]
    zone = _dil(road_px, 2 * int(margin_px) + 1)
    # Real outcrops are protected: a rock-mask structure wider than a road plus the
    # margin the detector adds on both sides cannot be a road.
    kb = min(k + 2 * int(margin_px), 121, (min(h, w) // 4) | 1)
    kb += 1 - (kb % 2)
    big = _dil(_ero(mask, kb), kb) & mask
    protect = _dil(big, protect_d) | _dil(wide, protect_d)
    out = mask & ~(zone & ~protect)
    out = _dil(_ero(out, 5), 5) & out          # drop slivers left by the removal
    out = out | (_ero(_dil(out, 9), 9) & mask & ~zone)   # close narrow notches
    info['roads'] = int(road.sum())
    lw, nw = label_components(wide)
    if nw:
        touch = np.unique(lw[_dil(road_px, 9) & wide])
        touch = touch[touch > 0]
        if len(touch):
            sizes = np.bincount(lw.ravel(), minlength=nw + 1)
            info['cuts'] = int((sizes[touch] >= min_cut_px).sum())
    return out, info


def _indices(rgba):
    f = rgba[..., :3].astype(np.float64)
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    gray = (r + g + b) / 3.0
    sat = (f.max(2) - f.min(2)) / np.maximum(f.max(2), 1.0)
    exg = (2 * g - r - b) / np.maximum(r + g + b, 1.0)
    return gray, sat, exg


def add_small_outcrops(rgba, mask, min_px=20, max_px=500):
    """Add small bright, unvegetated patches that stand out from their surroundings
    (small outcrops, scree, bare rock in the forest) missed by the main detection."""
    gray, sat, exg = _indices(rgba)
    loc = gray - _box_mean(gray, 41)
    c = (sat < 0.19) & (exg < 0.04) & (loc > 30) & (gray > 90) & ~mask
    c = _dil(_ero(c, 1), 1) & c
    lab, n = label_components(c)
    if n == 0:
        return mask, 0
    cnt = np.bincount(lab.ravel(), minlength=n + 1)
    mean_gray = np.bincount(lab.ravel(), weights=gray.ravel(), minlength=n + 1) / np.maximum(cnt, 1)
    # very bright pieces are road gravel / asphalt, not outcrops in the woods
    keep = (cnt >= min_px) & (cnt <= max_px) & (mean_gray < 172.0)
    keep[0] = False
    add = keep[lab]
    return mask | add, int(keep.sum())


def remove_meadow_patches(rgba, mask, max_px=1500):
    """Remove small components surrounded by bright open grass (meadows, fields,
    farm yards): real outcrops are normally surrounded by darker woodland or by
    other rock. Works on a small crop around each component (fast)."""
    gray, sat, exg = _indices(rgba)
    lab, n = label_components(mask)
    if n == 0:
        return mask, 0
    h, w = mask.shape
    flat = lab.ravel()
    order = np.argsort(flat, kind='stable')
    cnt = np.bincount(flat, minlength=n + 1)
    starts = np.concatenate([[0], np.cumsum(cnt)])
    out = mask.copy()
    removed = 0
    pad = 16
    for i in range(1, n + 1):
        if cnt[i] > max_px or cnt[i] == 0:
            continue
        idx = order[starts[i]:starts[i + 1]]
        ys, xs = idx // w, idx % w
        y0, y1 = max(0, ys.min() - pad), min(h, ys.max() + pad + 1)
        x0, x1 = max(0, xs.min() - pad), min(w, xs.max() + pad + 1)
        sub = lab[y0:y1, x0:x1] == i
        msub = mask[y0:y1, x0:x1]
        ring = _dil(sub, 13) & ~_dil(sub, 3) & ~msub
        if ring.sum() < 20:
            continue
        if gray[y0:y1, x0:x1][ring].mean() > 106.0:
            out[y0:y1, x0:x1][sub] = False
            removed += 1
    return out, removed


def remove_buildings(rgba, mask, min_px=30, max_px=3000):
    """Remove roofs (salmon / terracotta tiles) from the rock mask.

    Roof-coloured pixels are warmer than rock (red clearly above green, green
    above blue). Only compact, rectangle-like clusters of plausible size are
    treated as buildings, so scattered warm soil or large outcrops are not hit.
    Returns (new mask, number of buildings)."""
    f = rgba[..., :3].astype(np.float32)
    R, G, B = f[..., 0], f[..., 1], f[..., 2]
    S = R + G + B + 1e-3
    gray = 0.299 * R + 0.587 * G + 0.114 * B
    exg = (2 * G - R - B) / S
    roof = (((R - G) >= 14) & ((R - G) > 1.1 * (G - B)) & ((R - B) / S >= 0.05)
            & (gray >= 120) & (exg < 0.01) & (rgba[..., 3] > 250))
    roof = _grow(roof, 3, 0.5)
    roof = _ero(_dil(roof, 5), 5) | roof
    lab, n = label_components(roof)
    if n == 0:
        return mask, 0
    cnt = np.bincount(lab.ravel(), minlength=n + 1)
    houses = np.zeros_like(roof)
    found = 0
    for b in np.nonzero((cnt >= min_px) & (cnt <= max_px))[0]:
        if b == 0:
            continue
        ys, xs = np.nonzero(lab == b)
        box = (ys.max() - ys.min() + 1) * (xs.max() - xs.min() + 1)
        if cnt[b] / float(box) >= 0.45:        # rectangle-like
            houses |= lab == b
            found += 1
    if not found:
        return mask, 0
    return mask & ~_dil(houses, 15), found


def mask_to_polygons(mask, xmin, ymax, xres, yres, min_px=20, max_polys=4000):
    """Polygonize the mask. Returns QgsGeometry in the image CRS."""
    from osgeo import gdal, ogr
    h, w = mask.shape
    ds = gdal.GetDriverByName('MEM').Create('', w, h, 1, gdal.GDT_Byte)
    ds.SetGeoTransform((xmin, xres, 0.0, ymax, 0.0, -yres))
    band = ds.GetRasterBand(1)
    band.WriteArray(np.ascontiguousarray(mask.astype(np.uint8)))
    drv = ogr.GetDriverByName('Memory') or ogr.GetDriverByName('MEM')
    ods = drv.CreateDataSource('tmp')
    lyr = ods.CreateLayer('p', None, ogr.wkbPolygon)
    lyr.CreateField(ogr.FieldDefn('v', ogr.OFTInteger))
    gdal.Polygonize(band, band, lyr, 0, [])

    pix_area = xres * yres
    items = []
    for feat in lyr:
        geom = feat.GetGeometryRef()
        if geom is None:
            continue
        a = geom.GetArea() / pix_area
        if a < min_px:
            continue
        items.append((a, geom.ExportToWkt()))
    # explicit release of the GDAL/OGR objects, in the right order
    geom = None
    feat = None
    lyr = None
    ods = None
    band = None
    ds = None
    items.sort(key=lambda t: -t[0])
    out = []
    tol = min(xres, yres) * 0.7
    for a, wkt in items[:max_polys]:
        g = QgsGeometry.fromWkt(wkt)
        if g is None or g.isNull():
            continue
        g = g.simplify(tol)
        if g.isNull() or g.isEmpty():
            continue
        g = g.smooth(1, 0.25)
        if not g.isGeosValid():
            g = g.makeValid()
        if g is None or g.isNull() or g.isEmpty():
            continue
        out.append(g)
    return out
