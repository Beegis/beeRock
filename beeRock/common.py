# -*- coding: utf-8 -*-
import os
import re
import math
import json

from qgis.PyQt.QtCore import QVariant, QSettings
from qgis.core import QgsFields, QgsField

LAYER_PROP = 'beerock/layer'
PROP_SCALE = 'beerock/scale'
PROP_EXTENT = 'beerock/extent'
PROP_ANALYZED = 'beerock/analyzed'

# Palette: 12 cells, all empty (white) at first. Colour and geological unit name
# are chosen by the user and stored in the QGIS settings.
PALETTE_SIZE = 12


def load_palette():
    try:
        data = json.loads(QSettings().value('beerock/palette', '') or '[]')
    except (ValueError, TypeError):
        data = []
    out = []
    for i in range(PALETTE_SIZE):
        d = data[i] if i < len(data) and isinstance(data[i], dict) else {}
        out.append({'name': str(d.get('name', '')), 'color': str(d.get('color', '')).upper()})
    return out


def save_palette(pal):
    QSettings().setValue('beerock/palette', json.dumps(pal))


def color_name(hexc, pal=None):
    """Unit name associated with a colour (or the hex code if it has no name)."""
    hexc = (hexc or '').upper()
    if not hexc:
        return ''
    for cell in (pal if pal is not None else load_palette()):
        if cell['color'] == hexc and cell['name']:
            return cell['name']
    return hexc


DIPS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']
DIP_ANGLE = {d: i * 45 for i, d in enumerate(DIPS)}

FIELD_DEFS = [
    ('created', QVariant.String),
    ('lon', QVariant.Double),
    ('lat', QVariant.Double),
    ('area_m2', QVariant.Double),
    ('operator', QVariant.String),
    ('locality', QVariant.String),
    ('lith_unit', QVariant.String),
    ('dip_direction', QVariant.String),
    ('notes', QVariant.String),
    ('color', QVariant.String),
]

# Field names used by layers created with earlier (Italian) versions of the plugin.
LEGACY_FIELDS = {
    'created': 'data_creaz', 'operator': 'operatore', 'locality': 'localita',
    'lith_unit': 'unita_lito', 'dip_direction': 'immersione', 'notes': 'note',
    'color': 'colore',
}


def fld(layer_or_fields, key):
    """Actual name of a field in a layer, also for layers made by older versions."""
    fields = layer_or_fields.fields() if hasattr(layer_or_fields, 'fields') else layer_or_fields
    names = fields.names()
    if key in names:
        return key
    old = LEGACY_FIELDS.get(key)
    return old if old in names else key


def fval(feat, key):
    """Attribute value of a feature by canonical (English) key."""
    return feat[fld(feat.fields(), key)]


def make_field_list():
    return [QgsField(n, t) for n, t in FIELD_DEFS]


def safe_name(s):
    s = re.sub(r'[^\w\-]+', '_', s.strip(), flags=re.UNICODE).strip('_')
    return s or 'outcrops'


def project_dirs(project_file, create=True):
    base = os.path.dirname(project_file)
    out = os.path.join(base, 'outcrops')
    stuff = os.path.join(out, 'stuff')
    if create:
        os.makedirs(stuff, exist_ok=True)
    return out, stuff


def next_number(folder, regex):
    best = 0
    if os.path.isdir(folder):
        for fn in os.listdir(folder):
            m = re.match(regex, fn)
            if m:
                best = max(best, int(m.group(1)))
    return best + 1


def nice_length(x):
    """Round length (1, 2, 5 x 10^k) not greater than x."""
    if x <= 0:
        return 1.0
    p = 10 ** math.floor(math.log10(x))
    for m in (5, 2, 1):
        if m * p <= x:
            return m * p
    return p


def fmt_length(L):
    if L >= 1000:
        return '%g km' % (L / 1000.0)
    return '%g m' % L
