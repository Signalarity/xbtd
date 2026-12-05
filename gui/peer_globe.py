"""Character-art peer globe with offline GeoIP lookups."""
from collections import defaultdict
from functools import lru_cache
from html import escape
import ipaddress
import math
import sys
import time

from PyQt5.QtCore import QPointF, QRectF, QTimer, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QRadialGradient
from PyQt5.QtWidgets import QGraphicsEllipseItem, QGraphicsScene, QGraphicsView, QMenu

from core import DEFAULT_STATE, ROOT

GEOIP_DIR = DEFAULT_STATE / 'geoip'
RADIUS = 166
CENTERS = ((181, -95), (549, 85))
CENTER_Y = 181
OUTBOUND = QColor('#f6be66')
INBOUND = QColor('#65e0c3')
TX_RELAY = QColor('#dfb3ff')
MAX_RELAY_PULSES = 3
RELAY_PULSE_INTERVAL = 3
CANVAS = QRectF(0, 0, 730, 380)


class PeerLocations:
    def __init__(self):
        self.database = None
        self.error = ''
        path = GEOIP_DIR / 'dbip-city.mmdb'
        if not path.is_file():
            self.error = 'Local GeoIP database unavailable'
            return
        vendor = GEOIP_DIR / 'vendor'
        if vendor.is_dir() and str(vendor) not in sys.path:
            sys.path.append(str(vendor))
        try:
            import maxminddb
            self.database = maxminddb.open_database(str(path))
        except (ImportError, OSError, ValueError, RuntimeError):
            self.error = 'Local GeoIP database could not be opened'

    @lru_cache(maxsize=1024)
    def lookup(self, endpoint):
        if self.database is None:
            return None
        host = endpoint.rpartition(':')[0].strip('[]')
        try:
            address = ipaddress.ip_address(host)
            if not address.is_global or address.is_multicast:
                return None
            record = self.database.get(str(address)) or {}
            coordinates = record.get('location', {})
            lat, lon = coordinates.get('latitude'), coordinates.get('longitude')
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return None
            names = [record.get(field, {}).get('names', {}).get('en')
                     for field in ('city', 'country')]
            return lat, lon, ', '.join(filter(None, names)) or 'Approximate location'
        except (OSError, ValueError, RuntimeError):
            return None


def project(latitude, longitude):
    latitude = math.radians(latitude)
    for center_x, central_meridian in CENTERS:
        delta = math.radians((longitude - central_meridian + 180) % 360 - 180)
        if abs(delta) <= math.pi / 2:
            return (center_x + RADIUS * math.cos(latitude) * math.sin(delta),
                    CENTER_Y - RADIUS * math.sin(latitude))


def globe_art():
    pixmap = QPixmap(int(CANVAS.width()), int(CANVAS.height()))
    pixmap.fill(QColor('#10151b'))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setFont(QFont('DejaVu Sans Mono', 8))
    stencil = (ROOT / 'assets/peer-globe.txt').read_text().splitlines()[1:]
    for index, (center_x, meridian) in enumerate(CENTERS):
        center = QPointF(center_x, CENTER_Y)
        glow = QRadialGradient(center, RADIUS)
        glow.setColorAt(0, QColor('#192b36'))
        glow.setColorAt(1, QColor('#101d28'))
        painter.setBrush(glow)
        painter.setPen(QPen(QColor('#456474'), 1))
        painter.drawEllipse(center, RADIUS, RADIUS)
        for row_index, row in enumerate(stencil[index * 31:(index + 1) * 31]):
            y = CENTER_Y - 165 + row_index * 11
            for column, char in enumerate(row):
                if char == ' ':
                    continue
                painter.setPen(QColor('#53847e' if char.isascii() and char.isalnum() else '#375461'))
                painter.drawText(QPointF(center_x - 165 + column * 6, y + 3), char)
        painter.setPen(QColor('#9cb4c3'))
        label = f'{abs(meridian)}°{"W" if meridian < 0 else "E"}'
        painter.drawText(QRectF(center_x - RADIUS, 351, RADIUS * 2, 25), Qt.AlignCenter, label)
    painter.end()
    return pixmap


class PeerMarker(QGraphicsEllipseItem):
    def __init__(self, peers, location, x, y, callback, pulse=False, relay_pulse=False):
        size = 6 if len(peers) > 1 else 4
        super().__init__(-size, -size, size * 2, size * 2)
        self.peers, self.callback = peers, callback
        self.setPos(x, y)
        self.setCursor(Qt.PointingHandCursor)
        self.setZValue(1)
        color = INBOUND if all(peer.get('inbound') for peer in peers) else OUTBOUND
        self.setBrush(color)
        self.setPen(QPen(QColor('#172229'), 1.5))
        self.traffic_ring = None
        self.relay_pulse = relay_pulse
        if any(peer.get('syncnode') for peer in peers):
            ring = QGraphicsEllipseItem(-size-4, -size-4, size*2+8, size*2+8, self)
            ring.setPen(QPen(QColor('#84b6ff'), 2))
            ring.setAcceptedMouseButtons(Qt.NoButton)
        if pulse or relay_pulse:
            self.traffic_ring = QGraphicsEllipseItem(-size-7, -size-7, size*2+14, size*2+14, self)
            self.traffic_ring.setPen(QPen(TX_RELAY if relay_pulse else color, 1.5))
            self.traffic_ring.setAcceptedMouseButtons(Qt.NoButton)
        lines = [f'{peer.get("addr", "?")} · {"Inbound" if peer.get("inbound") else "Outbound"}'
                 for peer in peers[:6]]
        if len(peers) > 6:
            lines.append(f'+{len(peers) - 6} more')
        self.setToolTip('<br>'.join(escape(line) for line in [location, *lines]))

    def mousePressEvent(self, event):
        if len(self.peers) == 1:
            self.callback(self.peers[0])
        else:
            menu = QMenu()
            actions = {menu.addAction(f'Peer {peer.get("id", "?")} · {peer.get("addr", "?")}'): peer
                       for peer in self.peers}
            chosen = menu.exec_(event.screenPos())
            if chosen is not None:
                self.callback(actions[chosen])
        event.accept()


class PeerMap(QGraphicsView):
    peerSelected = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setSceneRect(CANVAS)
        self.setRenderHint(QPainter.Antialiasing)
        self.setBackgroundBrush(QColor('#10151b'))
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setMinimumHeight(340)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.art = globe_art()
        self.locations = PeerLocations()
        self.markers = []
        self.peers = []
        self.node_label = 'xbtd'
        self.located = 0
        self.pulse_mode = 'off'
        self.traffic = {}
        self.active_peers = set()
        self.relay_totals = {}
        self.last_relay_pulse = float('-inf')
        self.pulse_timer = QTimer(self)
        self.pulse_timer.setInterval(125)
        self.pulse_timer.timeout.connect(self.fade_pulses)
        self.pulse_step = 0

    def set_pulse_mode(self, mode):
        self.pulse_mode = mode
        self.render_markers()

    def fade_pulses(self):
        self.pulse_step += 1
        if self.pulse_step >= 6 or not self.isVisible():
            self.pulse_timer.stop()
            self.pulse_step = 6
        for marker in self.markers:
            if marker.traffic_ring is not None:
                marker.traffic_ring.setOpacity(1-self.pulse_step/6)
                if marker.relay_pulse:
                    marker.traffic_ring.setScale(1 + self.pulse_step/12)

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        painter.drawPixmap(0, 0, self.art)

    def update_peers(self, peers, network, live=True, node_label='xbtd'):
        self.peers, self.node_label = peers, node_label
        totals = {(p.get('id'), p.get('addr'), p.get('conntime')):
                  int(p.get('bytesrecv') or 0)+int(p.get('bytessent') or 0) for p in peers}
        changes = sorted(((total-self.traffic.get(key, total), key[0]) for key, total in totals.items()),
                         key=lambda entry: entry[0], reverse=True)
        self.active_peers = {peer for delta, peer in changes[:12] if delta > 0}
        self.traffic = totals
        relay_totals = {(p.get('id'), p.get('addr'), p.get('conntime')): p['txrelaycount']
                        for p in peers if type(p.get('txrelaycount')) is int}
        relayed = {key[0]: total - self.relay_totals.get(key, total)
                   for key, total in relay_totals.items() if total > self.relay_totals.get(key, total)}
        self.relay_totals = relay_totals
        self.render_markers(relayed=relayed)

    def highlight_relay(self, address):
        self.render_markers(address)
        for marker in self.markers:
            if any(peer.get('addr') == address for peer in marker.peers):
                self.centerOn(marker)
                return True
        return False

    def render_markers(self, relay_address=None, relayed=None):
        for marker in self.markers:
            self.scene().removeItem(marker)
        self.markers.clear()
        self.pulse_timer.stop()
        self.pulse_step = 0
        groups = defaultdict(list)
        for peer in self.peers:
            location = self.locations.lookup(peer.get('addr', ''))
            if location is not None:
                groups[location].append(peer)
        self.located = sum(map(len, groups.values()))
        relay_locations = set()
        now = time.monotonic()
        if relayed and self.pulse_mode == 'relay' and self.isVisible() and now - self.last_relay_pulse >= RELAY_PULSE_INTERVAL:
            ranked = [(sum(relayed.get(peer.get('id'), 0) for peer in group), location)
                      for location, group in groups.items()]
            ranked.sort(key=lambda entry: entry[0], reverse=True)
            relay_locations = {location for count, location in ranked[:MAX_RELAY_PULSES] if count}
            if relay_locations:
                self.last_relay_pulse = now
        for location, group in groups.items():
            latitude, longitude, label = location
            x, y = project(latitude, longitude)
            pulse = any(peer.get('addr') == relay_address for peer in group) if relay_address else (
                self.pulse_mode == 'traffic' and self.isVisible() and any(peer.get('id') in self.active_peers for peer in group))
            marker = PeerMarker(group, label, x, y, self.peerSelected.emit, pulse, location in relay_locations)
            self.scene().addItem(marker)
            self.markers.append(marker)
        if any(marker.traffic_ring is not None for marker in self.markers):
            self.pulse_timer.start()

    def summary(self):
        inbound = sum(bool(peer.get('inbound')) for peer in self.peers)
        return (f'{inbound} inbound · {len(self.peers)-inbound} outbound · '
                f'{self.located} mapped · {len(self.peers) - self.located} without a location'
                + (f' · {self.locations.error}' if self.locations.error else ''))

    def reset_view(self):
        self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reset_view()

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        fitted = min(self.viewport().width() / CANVAS.width(), self.viewport().height() / CANVAS.height())
        if fitted * .95 <= self.transform().m11() * factor <= fitted * 8:
            self.scale(factor, factor)
        event.accept()
