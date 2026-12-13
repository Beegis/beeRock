# -*- coding: utf-8 -*-
import os
import shutil

import numpy as np

from qgis.PyQt.QtCore import Qt, QTimer, QDateTime, QSettings, QFileInfo, pyqtSignal, QRectF, QPointF, QSize
from qgis.PyQt.QtGui import QIcon, QImage, QPainter, QColor, QFont, QPen, QBrush, QCursor
from qgis.PyQt.QtWidgets import (QAction, QApplication, QInputDialog, QMessageBox,
                                 QFileDialog)
from qgis.core import (
    Qgis, QgsProject, QgsVectorLayer, QgsMapSettings, QgsMapRendererSequentialJob,
    QgsMapLayerType, QgsCoordinateTransform, QgsCoordinateReferenceSystem,
    QgsGeometry, QgsFeature, QgsFeatureRequest, QgsPointXY, QgsRectangle,
    QgsDistanceArea, QgsUnitTypes, QgsSpatialIndex, QgsVectorFileWriter, QgsWkbTypes, QgsFillSymbol,
    QgsSymbolLayer, QgsProperty, QgsCentroidFillSymbolLayer, QgsMarkerSymbol,
    QgsSimpleMarkerSymbolLayer, QgsSvgMarkerSymbolLayer, QgsSingleSymbolRenderer)
from qgis.gui import QgsMapTool, QgsRubberBand

from . import detector
from .common import (LAYER_PROP, PROP_SCALE, PROP_EXTENT, DIPS, DIP_ANGLE,
                     make_field_list, safe_name, project_dirs, next_number, nice_length,
                     fmt_length, fld)
from .dialogs import (ParamsDialog, FeatureDialog, TableDialog, update_attributes,
                      delete_features)

HERE = os.path.dirname(__file__)


def _prop(name):
    P = getattr(QgsSymbolLayer, 'Property', None)
    if P is not None and hasattr(P, name):
        return getattr(P, name)
    return getattr(QgsSymbolLayer, 'Property' + name)


def meters_per_pixel(extent, crs, width_px):
    da = QgsDistanceArea()
    da.setSourceCrs(crs, QgsProject.instance().transformContext())
    da.setEllipsoid('WGS84')
    ymid = (extent.yMinimum() + extent.yMaximum()) / 2.0
    d = da.measureLine(QgsPointXY(extent.xMinimum(), ymid), QgsPointXY(extent.xMaximum(), ymid))
    d = da.convertLengthMeasurement(d, QgsUnitTypes.DistanceMeters)
    return max(d / float(width_px), 1e-6)


def is_outcrop_layer(l):
    return isinstance(l, QgsVectorLayer) and l.customProperty(LAYER_PROP) == '1'


def arrow_svg_path():
    """Copy the arrow next to the project (outcrops folder) to keep it stable."""
    src = os.path.join(HERE, 'icons', 'arrow.svg')
    try:
        prj = QgsProject.instance().fileName()
        if prj:
            d = os.path.join(os.path.dirname(prj), 'outcrops')
            os.makedirs(d, exist_ok=True)
            dst = os.path.join(d, 'beeRock_arrow.svg')
            shutil.copyfile(src, dst)
            return dst
    except Exception:  # noqa
        pass
    return src


def apply_style(layer):
    sym = QgsFillSymbol.createSimple({
        'color': '255,0,0,102', 'outline_color': '0,0,0,255',
        'outline_width': '0.3', 'outline_width_unit': 'MM', 'outline_style': 'solid'})
    sl = sym.symbolLayer(0)
    f_color = fld(layer, 'color')
    f_dip = fld(layer, 'dip_direction')
    sl.setDataDefinedProperty(
        _prop('FillColor'),
        QgsProperty.fromExpression(
            "CASE WHEN coalesce(\"%s\",'')='' THEN '255,0,0,102' "
            "ELSE set_color_part(\"%s\",'alpha',102) END" % (f_color, f_color)))
    mk = QgsSvgMarkerSymbolLayer(arrow_svg_path(), 6.0)
    ang = "CASE " + ' '.join(
        "WHEN \"%s\" = '%s' THEN %d" % (f_dip, d, a) for d, a in DIP_ANGLE.items()) + " ELSE 0 END"
    mk.setDataDefinedProperty(_prop('Angle'), QgsProperty.fromExpression(ang))
    mk.setDataDefinedProperty(
        _prop('Size'),
        QgsProperty.fromExpression(
            'max(4, min(14, 0.5*sqrt("area_m2")/@map_scale*1000))'))
    msym = QgsMarkerSymbol([mk])
    cen = QgsCentroidFillSymbolLayer()
    cen.setSubSymbol(msym)
    cen.setDataDefinedProperty(
        _prop('LayerEnabled'),
        QgsProperty.fromExpression("coalesce(\"%s\",'') <> ''" % f_dip))
    sym.appendSymbolLayer(cen)
    layer.setRenderer(QgsSingleSymbolRenderer(sym))
    layer.setCustomProperty('beerock/style', '3')


class LassoTool(QgsMapTool):
    finished = pyqtSignal(object)

    def __init__(self, canvas, color=None):
        super().__init__(canvas)
        self.canvas = canvas
        self.color = QColor(color) if color is not None else QColor(0, 120, 255)
        self.rb = None
        self.pts = []
        self.drawing = False

    def _new_rb(self):
        self._drop_rb()
        self.rb = QgsRubberBand(self.canvas, QgsWkbTypes.PolygonGeometry)
        c = QColor(self.color)
        c.setAlpha(210)
        fc = QColor(self.color)
        fc.setAlpha(60)
        self.rb.setColor(c)
        self.rb.setFillColor(fc)
        self.rb.setWidth(2)

    def _drop_rb(self):
        if self.rb is not None:
            try:
                self.rb.reset(QgsWkbTypes.PolygonGeometry)
                sc = self.canvas.scene()
                if sc is not None:
                    sc.removeItem(self.rb)
            except Exception:  # noqa
                pass
            self.rb = None

    def canvasPressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drawing = True
            self.pts = [QgsPointXY(e.mapPoint())]
            self._new_rb()
            self.rb.addPoint(QgsPointXY(e.mapPoint()), True)

    def canvasMoveEvent(self, e):
        if self.drawing and self.rb is not None:
            pt = QgsPointXY(e.mapPoint())
            self.pts.append(pt)
            self.rb.addPoint(pt, True)

    def canvasReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or not self.drawing:
            return
        self.drawing = False
        pts = list(self.pts)
        self._drop_rb()
        if len(pts) >= 3:
            self.finished.emit(QgsGeometry.fromPolygonXY([pts]))

    def deactivate(self):
        self.drawing = False
        self._drop_rb()
        super().deactivate()


class PickTool(QgsMapTool):
    picked = pyqtSignal(object)

    def __init__(self, canvas):
        super().__init__(canvas)

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.picked.emit(e.mapPoint())


class EraserTool(QgsMapTool):
    hit = pyqtSignal(object)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.down = False

    def canvasPressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.down = True
            self.hit.emit(QgsPointXY(e.mapPoint()))

    def canvasMoveEvent(self, e):
        if self.down:
            self.hit.emit(QgsPointXY(e.mapPoint()))

    def canvasReleaseEvent(self, e):
        self.down = False


class BeeRockPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self._busy = False
        self._hooked = {}
        self._undo = []

    # ------------------------------------------------------------------ GUI
    def initGui(self):
        mw = self.iface.mainWindow()
        self.toolbar = self.iface.addToolBar('beeRock')
        self.toolbar.setObjectName('beeRockToolbar')
        ic = lambda n: QIcon(os.path.join(HERE, 'icons', n))  # noqa
        self.act_find = QAction(ic('find.svg'), 'Find outcrops', mw)
        self.act_undo = QAction(ic('undo.svg'), 'Undo analysis (deletes the last analysis)', mw)
        self.act_pencil = QAction(ic('pencil.svg'), 'Pencil: draw an outcrop freehand', mw)
        self.act_erase = QAction(ic('eraser.svg'), 'Eraser: delete single polygons', mw)
        self.act_pick = QAction(ic('pick.svg'), 'Select outcrop (opens the form)', mw)
        self.act_table = QAction(ic('table.svg'), 'Create tables (lasso)', mw)
        for a_ in (self.act_pencil, self.act_erase, self.act_pick, self.act_table):
            a_.setCheckable(True)
        self.actions = [self.act_find, self.act_undo, self.act_pencil, self.act_erase,
                        self.act_pick, self.act_table]
        for a_ in self.actions:
            self.toolbar.addAction(a_)
            self.iface.addPluginToMenu('&beeRock', a_)
        self.act_find.triggered.connect(self.run_find)
        self.act_undo.triggered.connect(self.on_undo)

        self.lasso = LassoTool(self.canvas)
        self.lasso.setAction(self.act_table)
        self.lasso.finished.connect(self.on_lasso)
        self.pencil = LassoTool(self.canvas, QColor(0, 170, 0))
        self.pencil.setAction(self.act_pencil)
        self.pencil.finished.connect(self.on_pencil)
        self.pencil.setCursor(QCursor(ic('pencil.svg').pixmap(28, 28), 3, 25))
        self.eraser = EraserTool(self.canvas)
        self.eraser.setAction(self.act_erase)
        self.eraser.hit.connect(self.on_erase)
        self.eraser.setCursor(QCursor(ic('eraser.svg').pixmap(28, 28), 4, 24))
        self.picker = PickTool(self.canvas)
        self.picker.setAction(self.act_pick)
        self.picker.picked.connect(self.on_pick)
        self.act_table.triggered.connect(lambda: self.canvas.setMapTool(self.lasso))
        self.act_pencil.triggered.connect(lambda: self.canvas.setMapTool(self.pencil))
        self.act_erase.triggered.connect(lambda: self.canvas.setMapTool(self.eraser))
        self.act_pick.triggered.connect(lambda: self.canvas.setMapTool(self.picker))
        prj = QgsProject.instance()
        prj.layersAdded.connect(self.hook_layers)
        prj.layerWillBeRemoved.connect(self.unhook_layer)
        self.hook_layers(list(prj.mapLayers().values()))

    def unload(self):
        for lid in list(self._hooked.keys()):
            self.unhook_layer(lid)
        prj = QgsProject.instance()
        for sig, slot in ((prj.layersAdded, self.hook_layers),
                          (prj.layerWillBeRemoved, self.unhook_layer)):
            try:
                sig.disconnect(slot)
            except Exception:  # noqa
                pass
        try:
            if self.canvas.mapTool() in (self.lasso, self.picker, self.pencil, self.eraser):
                self.canvas.unsetMapTool(self.canvas.mapTool())
        except Exception:  # noqa
            pass
        for a in self.actions:
            self.iface.removePluginMenu('&beeRock', a)
        self.iface.mainWindow().removeToolBar(self.toolbar)
        self.toolbar.deleteLater()

    # ----------------------------------------------------------- helpers
    def msg(self, text, level=Qgis.Info, dur=6):
        self.iface.messageBar().pushMessage('beeRock', text, level, dur)

    def ensure_project(self):
        prj = QgsProject.instance()
        if prj.fileName():
            return True
        r = QMessageBox.question(
            self.iface.mainWindow(), 'beeRock',
            'The project has not been saved yet: the "outcrops" folder must be created next to '
            'the .qgz file.\nSave it now?')
        if r != QMessageBox.Yes:
            return False
        path, _ = QFileDialog.getSaveFileName(self.iface.mainWindow(), 'Save project', '',
                                              'QGIS projects (*.qgz)')
        if not path:
            return False
        if not path.lower().endswith(('.qgz', '.qgs')):
            path += '.qgz'
        return prj.write(path)

    def outcrop_layers(self):
        return [l for l in QgsProject.instance().mapLayers().values() if is_outcrop_layer(l)]

    def active_outcrop_layer(self):
        l = self.iface.activeLayer()
        if is_outcrop_layer(l):
            return l
        ls = self.outcrop_layers()
        return ls[0] if ls else None

    # ----------------------------------------------- selection -> form
    def hook_layers(self, layers):
        for l in layers:
            if is_outcrop_layer(l) and l.id() not in self._hooked:
                lid = l.id()
                slot = (lambda sel, des, clr, _lid=lid: self.on_selection(_lid))
                l.selectionChanged.connect(slot)
                self._hooked[lid] = slot
                if l.customProperty('beerock/style') != '3':
                    QTimer.singleShot(0, lambda _lid=lid: self.restyle(_lid))

    def restyle(self, lid):
        l = QgsProject.instance().mapLayer(lid)
        if l is None:
            return
        apply_style(l)
        l.triggerRepaint()
        QgsProject.instance().setDirty(True)

    def unhook_layer(self, lid):
        slot = self._hooked.pop(lid, None)
        if slot is None:
            return
        layer = QgsProject.instance().mapLayer(lid)
        if layer is not None:
            try:
                layer.selectionChanged.disconnect(slot)
            except Exception:  # noqa
                pass

    def on_selection(self, lid):
        if self._busy:
            return
        layer = QgsProject.instance().mapLayer(lid)
        if layer is None:
            return
        ids = layer.selectedFeatureIds()
        if len(ids) == 1:
            fid = ids[0]
            QTimer.singleShot(50, lambda: self.edit_feature(lid, fid))

    def edit_feature(self, lid, fid):
        layer = QgsProject.instance().mapLayer(lid)
        if layer is None:
            return
        try:
            feat = layer.getFeature(fid)
            if not feat.isValid():
                return
            dlg = FeatureDialog(layer, feat, self.iface.mainWindow())
            if dlg.exec_():
                update_attributes(layer, {fid: dlg.values()})
        except RuntimeError:
            pass

    def feature_at(self, layer, pt):
        ct = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), layer.crs(),
                                    QgsProject.instance())
        p = ct.transform(QgsPointXY(pt))
        tol = self.canvas.mapUnitsPerPixel() * 3
        rect = QgsRectangle(p.x() - tol, p.y() - tol, p.x() + tol, p.y() + tol)
        pg = QgsGeometry.fromPointXY(p)
        best = None
        for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
            if f.geometry().intersects(pg) or f.geometry().distance(pg) <= tol:
                if best is None or f.geometry().area() < best.geometry().area():
                    best = f
        return best

    def on_erase(self, pt):
        layer = self.active_outcrop_layer()
        if layer is None:
            return
        f = self.feature_at(layer, pt)
        if f is not None:
            self._busy = True
            layer.removeSelection()
            self._busy = False
            delete_features(layer, [f.id()])

    def drawing_layer(self):
        """Active layer; if there is none, create it (asking for a title)."""
        layer = self.active_outcrop_layer()
        if layer is not None:
            return layer
        if not self.ensure_project():
            return None
        title, ok = QInputDialog.getText(self.iface.mainWindow(), 'New layer',
                                         'Layer title:', text='outcrops')
        if not ok or not title.strip():
            return None
        _, stuff = project_dirs(QgsProject.instance().fileName())
        return self.create_layer(title.strip(), self.canvas.mapSettings().destinationCrs(),
                                 os.path.dirname(stuff))

    def build_features(self, layer, geoms, min_area=0.0, min_width_m=0.0):
        """geoms in the layer CRS -> list of QgsFeature with automatic attributes."""
        ctx = QgsProject.instance().transformContext()
        da = QgsDistanceArea()
        da.setSourceCrs(layer.crs(), ctx)
        da.setEllipsoid('WGS84')
        to_wgs = QgsCoordinateTransform(layer.crs(), QgsCoordinateReferenceSystem('EPSG:4326'), ctx)
        now = QDateTime.currentDateTime().toString('yyyy-MM-dd HH:mm:ss')
        out = []
        for gg in geoms:
            if gg is None or gg.isNull() or gg.isEmpty():
                continue
            for part in gg.asGeometryCollection():
                if part.type() != QgsWkbTypes.PolygonGeometry:
                    continue
                area = da.convertAreaMeasurement(da.measureArea(part),
                                                 QgsUnitTypes.AreaSquareMeters)
                if area < min_area:
                    continue
                if min_width_m > 0:
                    perim = da.convertLengthMeasurement(da.measurePerimeter(part),
                                                        QgsUnitTypes.DistanceMeters)
                    if perim > 0 and 2.0 * area / perim < min_width_m:
                        continue            # thin sliver left by the subtraction
                ll = to_wgs.transform(part.centroid().asPoint())
                part.convertToMultiType()
                f = QgsFeature(layer.fields())
                f.setGeometry(part)
                f.setAttribute(fld(layer, 'created'), now)
                f.setAttribute('lon', round(ll.x(), 7))
                f.setAttribute('lat', round(ll.y(), 7))
                f.setAttribute('area_m2', round(area, 2))
                out.append(f)
        return out

    def add_features(self, layer, feats):
        """Add the features and return the assigned ids."""
        if not feats:
            return []
        if layer.isEditable():
            ok, added = layer.addFeatures(feats)
        else:
            ok, added = layer.dataProvider().addFeatures(feats)
            layer.updateExtents()
            layer.reload()
        layer.triggerRepaint()
        return [f.id() for f in (added or [])]

    def subtract_existing(self, layer, geoms, rect):
        """Remove from new geometries the parts already covered by existing outcrops."""
        idx = QgsSpatialIndex()
        geo = {}
        for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
            g = f.geometry()
            if g is None or g.isNull() or g.isEmpty():
                continue
            idx.addFeature(f)
            geo[f.id()] = QgsGeometry(g)
        if not geo:
            return geoms
        out = []
        for g in geoms:
            ids = idx.intersects(g.boundingBox())
            others = [geo[i] for i in ids if i in geo and geo[i].intersects(g)]
            if others:
                g = g.difference(QgsGeometry.unaryUnion(others))
            out.append(g)
        return out

    def on_pencil(self, geom):
        layer = self.drawing_layer()
        if layer is None:
            return
        ct = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), layer.crs(),
                                    QgsProject.instance())
        g = geom.simplify(self.canvas.mapUnitsPerPixel() * 0.8)
        if g.isNull() or g.isEmpty():
            g = geom
        if not g.isGeosValid():
            g = g.makeValid()
        g.transform(ct)
        feats = self.build_features(layer, [g])
        if not feats:
            self.msg('Drawing too small or not valid.', Qgis.Warning, 4)
            return
        self.add_features(layer, feats)
        QgsProject.instance().setDirty(True)

    def on_undo(self):
        prj = QgsProject.instance()
        while self._undo:
            e = self._undo.pop()
            layer = prj.mapLayer(e['layer'])
            if layer is None:
                continue
            self._busy = True
            layer.removeSelection()
            self._busy = False
            delete_features(layer, e['fids'])
            if e.get('image') and os.path.exists(e['image']):
                try:
                    os.remove(e['image'])
                except OSError:
                    pass
            prj.setDirty(True)
            self.msg('Analysis undone: %d polygons removed.'
                     % len(e['fids']), Qgis.Success, 6)
            return
        self.msg('No analysis to undo.', Qgis.Info, 4)

    def on_pick(self, pt):
        layer = self.active_outcrop_layer()
        if layer is None:
            self.msg('No outcrop layer in the project.', Qgis.Warning)
            return
        ct = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), layer.crs(),
                                    QgsProject.instance())
        p = ct.transform(pt)
        tol = self.canvas.mapUnitsPerPixel() * 3
        rect = QgsRectangle(p.x() - tol, p.y() - tol, p.x() + tol, p.y() + tol)
        pg = QgsGeometry.fromPointXY(p)
        best = None
        for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
            if f.geometry().intersects(pg) or f.geometry().distance(pg) <= tol:
                if best is None or f.geometry().area() < best.geometry().area():
                    best = f
        self._busy = True
        layer.removeSelection()
        self._busy = False
        if best is not None:
            layer.selectByIds([best.id()])

    # ------------------------------------------------------------ lasso
    def on_lasso(self, geom):
        layer = self.active_outcrop_layer()
        if layer is None:
            self.msg('No outcrop layer in the project.', Qgis.Warning)
            return
        if not self.ensure_project():
            return
        ct = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), layer.crs(),
                                    QgsProject.instance())
        geom = geom.simplify(self.canvas.mapUnitsPerPixel() * 1.5)
        if not geom.isGeosValid():
            geom = geom.makeValid()
        geom.transform(ct)
        feats = [f for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(geom.boundingBox()))
                 if f.geometry().intersects(geom)]
        if not feats:
            self.msg('No outcrops in the drawn area.', Qgis.Info, 4)
            return
        _, stuff = project_dirs(QgsProject.instance().fileName())
        n = next_number(stuff, r'^(\d+)_list\.csv$')
        n = max(n, next_number(stuff, r'^(\d+)_outcrops\.svg$'))
        self._busy = True
        layer.selectByIds([f.id() for f in feats])
        self._busy = False
        dlg = TableDialog(layer, feats, n, stuff, self.canvas.scale(), self.iface.mainWindow())
        if dlg.exec_():
            self.msg('Table %d_list saved in %s' % (n, stuff), Qgis.Success)
        self._busy = True
        layer.removeSelection()
        self._busy = False

    # ------------------------------------------------- find outcrops
    def render_canvas(self):
        ms = QgsMapSettings(self.canvas.mapSettings())
        rasters = [l for l in self.canvas.layers() if l.type() == QgsMapLayerType.RasterLayer]
        if not rasters:
            return None, None
        ms.setLayers(rasters)
        ms.setBackgroundColor(QColor(0, 0, 0, 0))
        size = self.canvas.size()
        w, h = size.width(), size.height()
        if max(w, h) > 2400:
            f = 2400.0 / max(w, h)
            w, h = int(w * f), int(h * f)
        ms.setOutputSize(QSize(w, h))
        job = QgsMapRendererSequentialJob(ms)
        job.start()
        job.waitForFinished()
        return job.renderedImage(), ms

    @staticmethod
    def qimage_to_array(img):
        img = img.convertToFormat(QImage.Format_RGBA8888)
        w, h = img.width(), img.height()
        ptr = img.constBits()
        try:
            ptr.setsize(img.sizeInBytes())
        except AttributeError:
            ptr.setsize(img.byteCount())
        arr = np.frombuffer(ptr, np.uint8).reshape(h, img.bytesPerLine())[:, :w * 4]
        return arr.reshape(h, w, 4).copy()

    def save_geotiff(self, img, ms, path, scale_denom):
        from osgeo import gdal
        w, h = img.width(), img.height()
        flat = QImage(w, h, QImage.Format_RGB32)
        flat.fill(QColor(255, 255, 255))
        p = QPainter(flat)
        p.drawImage(0, 0, img)
        ext = ms.visibleExtent()
        mpp = meters_per_pixel(ext, ms.destinationCrs(), w)
        # graphic and numeric scale in the bottom-right corner
        fs = max(11, w // 90)
        font = QFont('Arial')
        font.setPixelSize(fs)
        p.setFont(font)
        L = nice_length(mpp * w * 0.18)
        bar = L / mpp
        pad = fs
        box_w = bar + 2 * pad + fs * 2
        box_h = fs * 4.6
        bx = w - box_w - pad
        by = h - box_h - pad
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(255, 255, 255, 215)))
        p.drawRect(QRectF(bx, by, box_w, box_h))
        x0 = bx + pad
        y0 = by + fs * 1.7
        p.setPen(QPen(QColor(0, 0, 0), 1))
        for i in range(2):
            p.setBrush(QBrush(QColor(0, 0, 0) if i == 0 else QColor(255, 255, 255)))
            p.drawRect(QRectF(x0 + i * bar / 2.0, y0, bar / 2.0, fs * 0.6))
        p.drawText(QPointF(x0 - fs * 0.3, y0 + fs * 1.8), '0')
        p.drawText(QPointF(x0 + bar - fs * 0.5, y0 + fs * 1.8), fmt_length(L))
        p.drawText(QPointF(x0, by + fs * 1.2), 'Scale 1:%d' % int(round(scale_denom)))
        p.end()
        arr = self.qimage_to_array(flat)
        ds = gdal.GetDriverByName('GTiff').Create(path, w, h, 3, gdal.GDT_Byte,
                                                  ['COMPRESS=LZW'])
        ds.SetGeoTransform((ext.xMinimum(), ext.width() / w, 0, ext.yMaximum(), 0,
                            -ext.height() / h))
        ds.SetProjection(ms.destinationCrs().toWkt())
        for b in range(3):
            ds.GetRasterBand(b + 1).WriteArray(np.ascontiguousarray(arr[..., b]))
        ds.FlushCache()
        ds = None
        del arr

    def create_layer(self, title, crs, out_dir):
        fname = safe_name(title)
        path = os.path.join(out_dir, fname + '.gpkg')
        i = 2
        while os.path.exists(path):
            path = os.path.join(out_dir, '%s_%d.gpkg' % (fname, i))
            i += 1
        mem = QgsVectorLayer('MultiPolygon', title, 'memory')
        mem.setCrs(crs)
        mem.dataProvider().addAttributes(make_field_list())
        mem.updateFields()
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = 'GPKG'
        opts.layerName = safe_name(title)
        res = QgsVectorFileWriter.writeAsVectorFormatV3(
            mem, path, QgsProject.instance().transformContext(), opts)
        if res[0] != 0:
            raise RuntimeError('Cannot create the GeoPackage: %s' % res[1])
        lyr = QgsVectorLayer('%s|layername=%s' % (path, safe_name(title)), title, 'ogr')
        if not lyr.isValid():
            raise RuntimeError('Invalid layer: %s' % path)
        lyr.setCustomProperty(LAYER_PROP, '1')
        lyr.setCustomProperty(PROP_SCALE, str(self.canvas.scale()))
        lyr.setCustomProperty(PROP_EXTENT, self.canvas.extent().asWktPolygon())
        QgsProject.instance().addMapLayer(lyr)
        apply_style(lyr)
        self.hook_layers([lyr])
        return lyr

    def run_find(self):
        if not self.ensure_project():
            return
        canvas = self.canvas
        if abs(canvas.rotation()) > 0.01:
            self.msg('Map is rotated: reset the rotation before analyzing.', Qgis.Warning)
            return
        ms0 = canvas.mapSettings()
        mpp0 = meters_per_pixel(canvas.extent(), ms0.destinationCrs(), canvas.width())
        dlg = ParamsDialog(max(1.0, round(60 * mpp0 * mpp0)), self.iface.mainWindow())
        if not dlg.exec_():
            return
        opts = dlg.values()
        sens, min_area = opts['sens'], opts['min_area']
        prj = QgsProject.instance()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            img, ms = self.render_canvas()
            if img is None:
                QApplication.restoreOverrideCursor()
                self.msg('No visible raster layer (aerial/satellite/web imagery).', Qgis.Warning)
                return
            rgba = self.qimage_to_array(img)
            if (rgba[..., 3] > 250).mean() < 0.05:
                QApplication.restoreOverrideCursor()
                self.msg('The displayed image is empty.', Qgis.Warning)
                return
            mask, core = detector.classify(rgba, sens, return_core=True)
            ext = ms.visibleExtent()
            h, w = mask.shape
            xres, yres = ext.width() / w, ext.height() / h
            mpp = meters_per_pixel(ext, ms.destinationCrs(), w)
            rinfo = {'roads': 0, 'cuts': 0}
            n_build = 0
            if opts['roads']:
                mask, rinfo = detector.remove_roads(rgba, mask, opts['road_w'] / mpp,
                                                    min_cut_px=max(10, int(min_area / (mpp * mpp))))
            if opts['buildings']:
                mask, n_build = detector.remove_buildings(rgba, mask)
            n_small = 0
            if opts['small']:
                mask, n_small = detector.add_small_outcrops(rgba, mask, min_px=max(12, int(9.0 / (mpp * mpp))))
                mask, n_meadow = detector.remove_meadow_patches(rgba, mask)
            polys = detector.mask_to_polygons(mask, ext.xMinimum(), ext.yMaximum(), xres, yres,
                                              min_px=max(10, int(min_area / (mpp * mpp) * 0.5)))
        except Exception as e:  # noqa
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self.iface.mainWindow(), 'beeRock', 'Analysis error:\n%s' % e)
            return
        QApplication.restoreOverrideCursor()

        layer = self.active_outcrop_layer()
        first = layer is None
        try:
            _, stuff = project_dirs(prj.fileName())
            out_dir = os.path.dirname(stuff)
            if first:
                title, ok = QInputDialog.getText(
                    self.iface.mainWindow(), 'New layer',
                    'Layer title (%d candidate areas):' % len(polys), text='outcrops')
                if not ok or not title.strip():
                    return
                layer = self.create_layer(title.strip(), ms.destinationCrs(), out_dir)

            ctx = prj.transformContext()
            ct = QgsCoordinateTransform(ms.destinationCrs(), layer.crs(), ctx)
            view = QgsGeometry.fromRect(ext).densifyByCount(20)
            view.transform(ct)
            new_geoms = []
            for g in polys:
                g.transform(ct)
                new_geoms.append(g)
            if opts['avoid_overlap']:
                new_geoms = self.subtract_existing(layer, new_geoms, view.boundingBox())
            new_feats = self.build_features(layer, new_geoms, min_area,
                                            1.5 * mpp if opts['avoid_overlap'] else 0.0)
            fids = self.add_features(layer, new_feats)
            prj.setDirty(True)
            layer.triggerRepaint()

            n = next_number(stuff, r'^(\d+)_image\.tif$')
            tif = os.path.join(stuff, '%d_image.tif' % n)
            self.save_geotiff(img, ms, tif, canvas.scale())
            self._undo.append({'layer': layer.id(), 'fids': fids, 'image': tif})
        except Exception as e:  # noqa
            QMessageBox.critical(self.iface.mainWindow(), 'beeRock', 'Error:\n%s' % e)
            return
        parts = []
        if opts['roads']:
            parts.append('%d road pieces excluded' % rinfo['roads'])
            if rinfo['cuts']:
                parts.append('%d outcrops along roads kept' % rinfo['cuts'])
        if opts['buildings']:
            parts.append('%d buildings excluded' % n_build)
        if opts['small']:
            parts.append('%d small outcrops added' % n_small)
        extra = (' ' + ', '.join(parts) + '.') if parts else ''
        self.msg('%d outcrops added to "%s".%s Image: stuff/%d_image.tif. '
                 'Remember to save the project.' % (len(new_feats), layer.name(), extra, n),
                 Qgis.Success, 12)
