# -*- coding: utf-8 -*-
import csv
import os

from qgis.PyQt.QtCore import Qt, QSettings, QSize
from qgis.PyQt.QtGui import QColor, QPixmap, QIcon, QKeySequence
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLineEdit, QPlainTextEdit,
    QPushButton, QGridLayout, QToolButton, QLabel, QSlider, QDoubleSpinBox,
    QTableWidget, QTableWidgetItem, QComboBox, QDialogButtonBox, QHeaderView,
    QMessageBox, QWidget, QAbstractItemView, QShortcut, QColorDialog, QMenu,
    QCheckBox)

from .common import (DIPS, PROP_SCALE, PALETTE_SIZE, load_palette, save_palette,
                     color_name, fld, fval)
from .svg_export import export_svg


def update_attributes(layer, changes):
    """changes: {fid: {field_key: value}}"""
    idx = layer.fields().indexOf
    ch = {fid: {idx(fld(layer, k)): v for k, v in d.items()} for fid, d in changes.items()}
    if layer.isEditable():
        for fid, d in ch.items():
            for i, v in d.items():
                layer.changeAttributeValue(fid, i, v)
    else:
        layer.dataProvider().changeAttributeValues(ch)
        layer.reload()
    layer.triggerRepaint()


def delete_features(layer, fids):
    fids = [int(f) for f in fids]
    if not fids:
        return
    if layer.isEditable():
        layer.deleteFeatures(fids)
    else:
        layer.dataProvider().deleteFeatures(fids)
        layer.updateExtents()
        layer.reload()
    layer.triggerRepaint()


def _val(v):
    if v is None:
        return ''
    try:
        if v.isNull():
            return ''
    except AttributeError:
        pass
    return str(v)


class ParamsDialog(QDialog):
    def __init__(self, default_min_area, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Find outcrops')
        lay = QFormLayout(self)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        st = QSettings()
        try:
            v0 = int(st.value('beerock/sensitivity', 50))
        except (TypeError, ValueError):
            v0 = 50
        self.slider.setValue(min(max(v0, 0), 100))
        self.lbl = QLabel('%d %%' % self.slider.value())
        self.slider.valueChanged.connect(lambda v: self.lbl.setText('%d %%' % v))
        row = QHBoxLayout()
        row.addWidget(self.slider)
        row.addWidget(self.lbl)
        lay.addRow('Sensitivity (higher = more rock)', row)
        self.min_area = QDoubleSpinBox()
        self.min_area.setRange(0.1, 1e9)
        self.min_area.setDecimals(1)
        self.min_area.setValue(default_min_area)
        self.min_area.setSuffix(' m²')
        lay.addRow('Minimum area', self.min_area)

        def as_bool(key, default):
            v = st.value(key, default)
            return str(v).lower() in ('true', '1') if not isinstance(v, bool) else v

        self.roads = QCheckBox('Exclude roads and tracks (keep road-cut outcrops)')
        self.roads.setChecked(as_bool('beerock/roads', True))
        self.roads.setToolTip('Long, narrow structures are treated as roads and removed; rough '
                              'rock along the road edges (road cuts) is kept.')
        lay.addRow(self.roads)
        self.road_w = QDoubleSpinBox()
        self.road_w.setRange(1.0, 60.0)
        self.road_w.setDecimals(1)
        try:
            self.road_w.setValue(float(st.value('beerock/road_width', 8.0)))
        except (TypeError, ValueError):
            self.road_w.setValue(8.0)
        self.road_w.setSuffix(' m')
        self.road_w.setToolTip('Long pale strips narrower than this are treated as roads. Set it a '
                               'little above the real road width: a larger value also removes '
                               'narrow outcrops.')
        lay.addRow('Maximum road width', self.road_w)
        self.roads.toggled.connect(self.road_w.setEnabled)
        self.road_w.setEnabled(self.roads.isChecked())
        self.buildings = QCheckBox('Exclude buildings (roofs)')
        self.buildings.setChecked(as_bool('beerock/buildings', True))
        self.buildings.setToolTip('Compact, rectangular roof-coloured areas (tiles) are removed.')
        lay.addRow(self.buildings)
        self.small = QCheckBox('Detect small outcrops (and drop patches inside meadows)')
        self.small.setChecked(as_bool('beerock/small', True))
        self.small.setToolTip('Adds small bright bare-rock patches in the woods that the main detection misses, '
                              'and removes small spots surrounded by open grass.')
        lay.addRow(self.small)
        self.avoid = QCheckBox('Do not overlap outcrops already in the layer')
        self.avoid.setChecked(as_bool('beerock/avoid_overlap', True))
        self.avoid.setToolTip('The same area can be analyzed again (also at other scales). When '
                              'checked, only the parts not already covered are added.')
        lay.addRow(self.avoid)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText('Analyze')
        bb.button(QDialogButtonBox.Cancel).setText('Cancel')
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def values(self):
        st = QSettings()
        st.setValue('beerock/sensitivity', self.slider.value())
        st.setValue('beerock/roads', self.roads.isChecked())
        st.setValue('beerock/road_width', self.road_w.value())
        st.setValue('beerock/buildings', self.buildings.isChecked())
        st.setValue('beerock/small', self.small.isChecked())
        st.setValue('beerock/avoid_overlap', self.avoid.isChecked())
        return {'sens': self.slider.value() / 100.0, 'min_area': self.min_area.value(),
                'roads': self.roads.isChecked(), 'road_w': self.road_w.value(),
                'buildings': self.buildings.isChecked(), 'small': self.small.isChecked(),
                'avoid_overlap': self.avoid.isChecked()}


class _Choice(QWidget):
    """Group of checkable buttons with single (and deselectable) choice."""

    def __init__(self):
        super().__init__()
        self.buttons = {}
        self.value = ''

    def select(self, key):
        self.value = key or ''
        for k, b in self.buttons.items():
            b.setChecked(k == self.value)

    def _clicked(self, key):
        self.select('' if self.value == key else key)


class DipRose(_Choice):
    LAYOUT = {'NW': (0, 0), 'N': (0, 1), 'NE': (0, 2), 'W': (1, 0), 'E': (1, 2),
              'SW': (2, 0), 'S': (2, 1), 'SE': (2, 2)}

    def __init__(self, value=''):
        super().__init__()
        g = QGridLayout(self)
        g.setSpacing(2)
        for d, (r, c) in self.LAYOUT.items():
            b = QPushButton(d)
            b.setCheckable(True)
            b.setFixedSize(40, 30)
            b.clicked.connect(lambda _=False, k=d: self._clicked(k))
            g.addWidget(b, r, c)
            self.buttons[d] = b
        clr = QPushButton('✕')
        clr.setFixedSize(40, 30)
        clr.setToolTip('No dip direction')
        clr.clicked.connect(lambda: self.select(''))
        g.addWidget(clr, 1, 1)
        self.select(value if value in DIPS else '')


class PaletteCellDialog(QDialog):
    """Colour choice (with hex field) and geological unit name."""

    def __init__(self, color, name, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Colour and geological unit')
        lay = QVBoxLayout(self)
        self.cd = QColorDialog(QColor(color) if color else QColor(255, 255, 255), self)
        self.cd.setWindowFlags(Qt.Widget)
        self.cd.setOptions(QColorDialog.NoButtons | QColorDialog.DontUseNativeDialog)
        lay.addWidget(self.cd)
        form = QFormLayout()
        self.name = QLineEdit(name)
        self.name.setPlaceholderText('e.g. Flysch of ...')
        form.addRow('Geological unit name', self.name)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText('OK')
        bb.button(QDialogButtonBox.Cancel).setText('Cancel')
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self):
        return self.cd.currentColor().name().upper(), self.name.text().strip()


class ColorPalette(QWidget):
    """12 cells: empty -> click to assign colour and name; coloured -> click to
    apply it to the polygon (click again to remove it); right-click to edit it."""

    HINT = ('White cell: click to choose colour and name.\n'
            'Coloured cell: click to apply it; right-click to edit it.')

    def __init__(self, value='', unit_text=None, on_select=None):
        super().__init__()
        self.unit_text = unit_text
        self.on_select = on_select
        self.pal = load_palette()
        self._orig = (value or '').upper()
        self.touched = False
        self.sel = None
        for i, cell in enumerate(self.pal):
            if self._orig and cell['color'] == self._orig:
                self.sel = i
                break
        g = QGridLayout(self)
        g.setSpacing(3)
        self.cells = []
        for i in range(PALETTE_SIZE):
            b = QToolButton()
            b.setFixedSize(46, 28)
            b.clicked.connect(lambda _=False, k=i: self._clicked(k))
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda pos, k=i, bt=b: self._menu(k, bt.mapToGlobal(pos)))
            g.addWidget(b, i // 6, i % 6)
            self.cells.append(b)
        self.label = QLabel('')
        self.label.setWordWrap(True)
        g.addWidget(self.label, 2, 0, 1, 6)
        self.refresh()

    @property
    def value(self):
        if not self.touched:
            return self._orig
        if self.sel is None:
            return ''
        return self.pal[self.sel]['color']

    def refresh(self):
        for i, b in enumerate(self.cells):
            cell = self.pal[i]
            bg = cell['color'] or '#FFFFFF'
            border = '3px solid #000' if i == self.sel else '1px solid #666'
            b.setStyleSheet('QToolButton{background:%s;border:%s;}' % (bg, border))
            b.setToolTip((cell['name'] or '(no name)') if cell['color']
                         else 'Empty cell: click to choose colour and name')
        if self.sel is not None:
            self.label.setText(self.pal[self.sel]['name'] or '(no name)')
        elif self._orig and not self.touched:
            self.label.setText('Current colour: %s' % self._orig)
        else:
            self.label.setText(self.HINT)

    def _clicked(self, i):
        if not self.pal[i]['color']:
            self._edit(i)
            return
        self.touched = True
        self.sel = None if self.sel == i else i
        if self.sel is not None and self.on_select and self.pal[i]['name']:
            self.on_select(self.pal[i]['name'])      # unit name -> Lithological unit field
        self.refresh()

    def _edit(self, i):
        cell = self.pal[i]
        name = cell['name']
        if not name and self.unit_text:
            name = self.unit_text().strip()           # proposes the text of the Unit field
        dlg = PaletteCellDialog(cell['color'], name, self)
        if dlg.exec_():
            cell['color'], cell['name'] = dlg.values()
            save_palette(self.pal)
            if self.sel == i:
                self.touched = True
            self.refresh()

    def _clear(self, i):
        self.pal[i] = {'name': '', 'color': ''}
        save_palette(self.pal)
        if self.sel == i:
            self.sel = None
            self.touched = True
        self.refresh()

    def _menu(self, i, gpos):
        m = QMenu(self)
        a1 = m.addAction('Edit colour and name…')
        a2 = m.addAction('Clear cell')
        a2.setEnabled(bool(self.pal[i]['color']))
        act = m.exec_(gpos)
        if act is a1:
            self._edit(i)
        elif act is a2:
            self._clear(i)


class FeatureDialog(QDialog):
    def __init__(self, layer, feat, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Outcrop %s' % feat.id())
        self.setMinimumWidth(430)
        s = QSettings()
        form = QFormLayout(self)

        def field(n):
            return _val(fval(feat, n)) if fld(feat.fields(), n) in feat.fields().names() else ''

        ro = QLineEdit(field('created'))
        ro.setReadOnly(True)
        form.addRow('Creation date', ro)
        cen = QLineEdit('%s, %s' % (field('lat'), field('lon')))
        cen.setReadOnly(True)
        form.addRow('Centroid (lat, lon)', cen)

        self.operator = QLineEdit(field('operator') or s.value('beerock/operator', s.value('beerock/operatore', '')))
        form.addRow('Operator', self.operator)
        self.locality = QLineEdit(field('locality'))
        form.addRow('Locality', self.locality)
        self.unit = QLineEdit(field('lith_unit'))
        form.addRow('Presumed lithological/stratigraphic unit', self.unit)
        self.dip = DipRose(field('dip_direction'))
        form.addRow('Dip direction', self.dip)
        self.notes = QPlainTextEdit(field('notes'))
        self.notes.setMinimumHeight(110)
        form.addRow('Notes', self.notes)
        self.color_pick = ColorPalette(field('color'), self.unit.text, self.unit.setText)
        form.addRow('Colour', self.color_pick)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText('Save')
        bb.button(QDialogButtonBox.Cancel).setText('Cancel')
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def values(self):
        QSettings().setValue('beerock/operator', self.operator.text())
        return {
            'operator': self.operator.text().strip(),
            'locality': self.locality.text().strip(),
            'lith_unit': self.unit.text().strip(),
            'dip_direction': self.dip.value,
            'notes': self.notes.toPlainText(),
            'color': self.color_pick.value,
        }


COLS = ['ID', 'Created', 'Lon', 'Lat', 'Area (m²)', 'Operator', 'Locality',
        'Lithological unit', 'Dip direction', 'Colour', 'Notes']
CSV_COLS = ['id', 'created', 'lon', 'lat', 'area_m2', 'operator', 'locality',
            'lith_unit', 'dip_direction', 'color', 'notes']


class TableDialog(QDialog):
    def __init__(self, layer, feats, n, stuff_dir, fallback_scale, parent=None):
        super().__init__(parent)
        self.layer = layer
        self.feats = {f.id(): f for f in feats}
        self.n = n
        self.stuff = stuff_dir
        self.fallback_scale = fallback_scale
        self.setWindowTitle('%d_list' % n)
        self.resize(1100, 480)
        lay = QVBoxLayout(self)
        self.pal = load_palette()
        self.table = QTableWidget(len(feats), len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.deleted = set()
        lay.addWidget(self.table)
        ro = Qt.ItemIsSelectable | Qt.ItemIsEnabled
        for r, f in enumerate(feats):
            fid = f.id()
            vals = [fid, _val(fval(f, 'created')), _val(fval(f, 'lon')), _val(fval(f, 'lat')),
                    _val(fval(f, 'area_m2'))]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                it.setFlags(ro)
                self.table.setItem(r, c, it)
            for c, name in ((5, 'operator'), (6, 'locality'), (7, 'lith_unit')):
                self.table.setItem(r, c, QTableWidgetItem(_val(fval(f, name))))
            dip = QComboBox()
            dip.addItems([''] + DIPS)
            dip.setCurrentText(_val(fval(f, 'dip_direction')))
            self.table.setCellWidget(r, 8, dip)
            col = QComboBox()
            col.addItem('— none —', '')
            for cell in self.pal:
                if cell['color']:
                    pm = QPixmap(16, 16)
                    pm.fill(QColor(cell['color']))
                    col.addItem(QIcon(pm), cell['name'] or cell['color'], cell['color'])
            cur = _val(fval(f, 'color')).upper()
            i = col.findData(cur)
            if i < 0 and cur:
                pm = QPixmap(16, 16)
                pm.fill(QColor(cur))
                col.addItem(QIcon(pm), cur, cur)
                i = col.count() - 1
            col.setCurrentIndex(max(i, 0))
            col.currentIndexChanged.connect(lambda _i, cb=col: self._color_changed(cb))
            self.table.setCellWidget(r, 9, col)
            self.table.setItem(r, 10, QTableWidgetItem(_val(fval(f, 'notes'))))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setStretchLastSection(True)

        row = QHBoxLayout()
        b_del = QPushButton('Delete selected rows')
        b_del.setToolTip('Removes the selected rows from the table; the matching polygons '
                         'are deleted from the layer when you press "Save".')
        row.addWidget(b_del)
        b_del.clicked.connect(self._delete_rows)
        QShortcut(QKeySequence(Qt.Key_Delete), self.table, activated=self._delete_rows)
        row.addStretch(1)
        b_cancel = QPushButton('Cancel')
        b_save = QPushButton('Save')
        b_svg = QPushButton('Export SVG')
        for b in (b_cancel, b_save, b_svg):
            row.addWidget(b)
        lay.addLayout(row)
        b_cancel.clicked.connect(self.reject)
        b_save.clicked.connect(self._on_save)
        b_svg.clicked.connect(self._on_svg)

    def _color_changed(self, cb):
        """Picking a named colour copies the name into the Lithological unit column."""
        hexc = cb.currentData() or ''
        name = ''
        for cell in self.pal:
            if hexc and cell['color'] == hexc and cell['name']:
                name = cell['name']
                break
        if not name:
            return
        for r in range(self.table.rowCount()):
            if self.table.cellWidget(r, 9) is cb:
                self.table.item(r, 7).setText(name)
                break

    def _delete_rows(self):
        sel = sorted({i.row() for i in self.table.selectionModel().selectedRows()}, reverse=True)
        if not sel:
            QMessageBox.information(self, 'beeRock',
                                    'Select one or more rows (click the row number).')
            return
        for r in sel:
            self.deleted.add(int(self.table.item(r, 0).text()))
            self.table.removeRow(r)

    def rows(self):
        out = []
        for r in range(self.table.rowCount()):
            fid = int(self.table.item(r, 0).text())
            d = {
                'operator': self.table.item(r, 5).text().strip(),
                'locality': self.table.item(r, 6).text().strip(),
                'lith_unit': self.table.item(r, 7).text().strip(),
                'dip_direction': self.table.cellWidget(r, 8).currentText(),
                'color': self.table.cellWidget(r, 9).currentData() or '',
                'notes': self.table.item(r, 10).text(),
            }
            out.append((fid, d))
        return out

    def _save(self):
        rows = self.rows()
        if self.deleted:
            delete_features(self.layer, sorted(self.deleted))
            self.deleted = set()
        update_attributes(self.layer, {fid: d for fid, d in rows})
        os.makedirs(self.stuff, exist_ok=True)
        path = os.path.join(self.stuff, '%d_list.csv' % self.n)
        with open(path, 'w', newline='', encoding='utf-8-sig') as fh:
            w = csv.writer(fh, delimiter=';')
            w.writerow(CSV_COLS)
            for fid, d in rows:
                f = self.feats[fid]
                w.writerow([fid, _val(fval(f, 'created')), _val(fval(f, 'lon')), _val(fval(f, 'lat')),
                            _val(fval(f, 'area_m2')), d['operator'], d['locality'],
                            d['lith_unit'], d['dip_direction'],
                            color_name(d['color'], self.pal), d['notes']])
        return rows

    def _on_save(self):
        try:
            self._save()
        except Exception as e:  # noqa
            QMessageBox.critical(self, 'Error', str(e))
            return
        self.accept()

    def _on_svg(self):
        try:
            rows = self._save()
            if not rows:
                QMessageBox.information(self, 'Export SVG', 'The table is empty.')
                return
            data = []
            for fid, d in rows:
                f = self.feats[fid]
                data.append({'id': fid, 'geom': f.geometry(), 'color': d['color'] or None,
                             'dip': d['dip_direction'], 'area': fval(f, 'area_m2')})
            try:
                scale = float(self.layer.customProperty(PROP_SCALE))
            except (TypeError, ValueError):
                scale = float(self.fallback_scale)
            path = os.path.join(self.stuff, '%d_outcrops.svg' % self.n)
            export_svg(path, '%d_outcrops' % self.n, data, self.layer.crs(), scale)
        except Exception as e:  # noqa
            QMessageBox.critical(self, 'Error', str(e))
            return
        QMessageBox.information(self, 'Export SVG', 'Saved:\n%s' % path)
