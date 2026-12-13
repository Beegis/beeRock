# -*- coding: utf-8 -*-
import math
from xml.sax.saxutils import escape

from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsProject, QgsGeometry, QgsRectangle)

from .common import DIP_ANGLE, nice_length, fmt_length


def _metric_crs(crs, rect):
    if not crs.isGeographic():
        return crs
    lon = (rect.xMinimum() + rect.xMaximum()) / 2.0
    lat = (rect.yMinimum() + rect.yMaximum()) / 2.0
    zone = int((lon + 180.0) / 6.0) % 60 + 1
    epsg = (32600 if lat >= 0 else 32700) + zone
    return QgsCoordinateReferenceSystem('EPSG:%d' % epsg)


def export_svg(path, title, rows, layer_crs, scale_denom):
    """rows: list of dicts {id, geom (QgsGeometry in the layer CRS), color, dip, area}.

    1 mm on the SVG sheet = scale_denom mm on the ground (map scale at the time
    the layer was created).
    """
    ctx = QgsProject.instance().transformContext()
    rect = QgsRectangle(rows[0]['geom'].boundingBox())
    for r in rows[1:]:
        rect.combineExtentWith(r['geom'].boundingBox())
    mcrs = _metric_crs(layer_crs, rect)
    ct = None
    if mcrs != layer_crs:
        ct = QgsCoordinateTransform(layer_crs, mcrs, ctx)

    geoms = []
    bb = None
    for r in rows:
        g = QgsGeometry(r['geom'])
        if ct is not None:
            g.transform(ct)
        geoms.append(g)
        if bb is None:
            bb = QgsRectangle(g.boundingBox())
        else:
            bb.combineExtentWith(g.boundingBox())

    k = 1000.0 / float(scale_denom)          # paper mm per ground metre
    margin = 12.0
    footer = 24.0
    w = max((bb.width()) * k + 2 * margin, 80.0)
    h = (bb.height()) * k + 2 * margin + footer

    def X(x):
        return (x - bb.xMinimum()) * k + margin

    def Y(y):
        return (bb.yMaximum() - y) * k + margin

    out = []
    out.append('<?xml version="1.0" encoding="UTF-8" standalone="no"?>')
    out.append('<svg xmlns="http://www.w3.org/2000/svg" width="%.3fmm" height="%.3fmm" '
               'viewBox="0 0 %.3f %.3f">' % (w, h, w, h))
    out.append('<title>%s</title>' % escape(title))
    out.append('<rect x="0" y="0" width="%.3f" height="%.3f" fill="#ffffff"/>' % (w, h))
    out.append('<text x="%.2f" y="7" font-family="Arial" font-size="4" fill="#000">%s</text>'
               % (margin, escape(title)))

    out.append('<g id="outcrops">')
    arrows = []
    for r, g in zip(rows, geoms):
        color = r.get('color') or '#FF0000'
        if g.isMultipart():
            polys = g.asMultiPolygon()
        else:
            polys = [g.asPolygon()]
        d = []
        for poly in polys:
            for ring in poly:
                if len(ring) < 3:
                    continue
                pts = ['%s%.3f,%.3f' % ('M' if i == 0 else 'L', X(p.x()), Y(p.y()))
                       for i, p in enumerate(ring)]
                d.append(' '.join(pts) + ' Z')
        out.append('<path id="outcrop_%s" d="%s" fill="%s" fill-opacity="0.4" fill-rule="evenodd" '
                   'stroke="#000000" stroke-opacity="1" stroke-width="0.3" stroke-linejoin="round"/>'
                   % (r['id'], ' '.join(d), color))
        c = g.centroid().asPoint()
        cx, cy = X(c.x()), Y(c.y())
        area = float(r.get('area') or g.area())
        size = max(4.0, min(14.0, 0.5 * math.sqrt(max(area, 0.0)) * k))
        dip = r.get('dip')
        if dip in DIP_ANGLE:
            pts = [(50, 2), (86, 42), (53, 32), (53, 98), (47, 98), (47, 32), (14, 42)]
            pts = [((x - 50) * size / 100.0, (y - 50) * size / 100.0) for x, y in pts]
            arrows.append('<polygon points="%s" fill="#000000" '
                          'transform="translate(%.3f %.3f) rotate(%d)"/>'
                          % (' '.join('%.3f,%.3f' % q for q in pts), cx, cy, DIP_ANGLE[dip]))
        arrows.append('<text x="%.3f" y="%.3f" font-family="Arial" font-size="2.5" text-anchor="middle" '
                      'fill="#000" stroke="#fff" stroke-width="0.5" paint-order="stroke">%s</text>'
                      % (cx, cy - size / 2.0 - 1.0, r['id']))
    out.append('</g>')
    out.append('<g id="symbols">')
    out.extend(arrows)
    out.append('</g>')

    # graphic + numeric scale
    target_m = 30.0 / k
    L = nice_length(target_m)
    bar = L * k
    if bar < 10:
        L = nice_length(L * 10)
        bar = L * k
    x0 = margin
    y0 = h - margin - 6.0
    out.append('<g id="scale" font-family="Arial" font-size="3" fill="#000">')
    for i in range(2):
        out.append('<rect x="%.3f" y="%.3f" width="%.3f" height="2" fill="%s" stroke="#000" '
                   'stroke-width="0.2"/>' % (x0 + i * bar / 2.0, y0, bar / 2.0,
                                             '#000' if i == 0 else '#fff'))
    out.append('<text x="%.3f" y="%.3f" text-anchor="middle">0</text>' % (x0, y0 + 6))
    out.append('<text x="%.3f" y="%.3f" text-anchor="middle">%s</text>'
               % (x0 + bar / 2.0, y0 + 6, escape(fmt_length(L / 2.0))))
    out.append('<text x="%.3f" y="%.3f" text-anchor="middle">%s</text>'
               % (x0 + bar, y0 + 6, escape(fmt_length(L))))
    out.append('<text x="%.3f" y="%.3f" font-size="3.5">Scale 1:%d</text>'
               % (x0 + bar + 8, y0 + 2.2, int(round(scale_denom))))
    out.append('</g>')
    out.append('</svg>')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(out))
