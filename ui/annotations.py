"""Skydive-style click-through screen annotation primitives and 60 FPS renderer."""
from dataclasses import dataclass
import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen

from ui import theme

ANNOTATION_COLORS: dict[str, str] = {
    "blue": theme.ACCENT_BLUE,
    "green": theme.ACCENT_GREEN,
    "amber": theme.ACCENT_AMBER,
    "red": theme.ACCENT_RED_TEXT,
    "white": theme.TEXT_PRIMARY,
}


def resolve_annotation_color(name: str | None) -> QColor:
    if not name:
        return QColor(theme.MONO_WHITE)
    key = str(name).strip().lower()
    if key in ANNOTATION_COLORS:
        return QColor(ANNOTATION_COLORS[key])
    if key.startswith("#") and QColor.isValidColorName(key):
        return QColor(key)
    return QColor(theme.MONO_WHITE)


def _clamp_norm(value: int | float) -> float:
    return max(0.0, min(1000.0, float(value)))


def _clamp_ttl(ttl_ms: int | float | None) -> float:
    if ttl_ms is None:
        return 10.0
    return max(0.5, min(60.0, float(ttl_ms) / 1000.0))


def _norm_pt(x: float, y: float, w: float, h: float) -> QPointF:
    return QPointF(x / 1000.0 * w, y / 1000.0 * h)


def _ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _draw_callout_pill(
    painter: QPainter,
    text: str,
    anchor: QPointF,
    accent: QColor,
    logical_w: float,
    logical_h: float,
    *,
    alpha: float = 1.0,
    step: int | None = None,
    prefer_below: bool = False,
):
    """Draw a crisp dark Geist callout pill clamped strictly inside the screen."""
    cleaned = (text or "").strip()
    if not cleaned and step is None:
        return
    font = theme.ui_font(12, QFont.Weight.Medium)
    painter.setFont(font)
    fm = painter.fontMetrics()
    text_w = fm.horizontalAdvance(cleaned) if cleaned else 0
    step_w = 22.0 if step is not None else 0.0
    pad_l = 9.0 if step is not None else 11.0
    pad_r = 11.0
    gap = 6.0 if (step is not None and cleaned) else 0.0
    pill_w = min(logical_w - 24.0, max(26.0, pad_l + step_w + gap + text_w + pad_r))
    pill_h = 26.0

    px = anchor.x() - pill_w / 2.0
    px = max(12.0, min(logical_w - pill_w - 12.0, px))
    if prefer_below:
        py = anchor.y() + 8.0
        if py + pill_h > logical_h - 12.0:
            py = anchor.y() - pill_h - 8.0
    else:
        py = anchor.y() - pill_h - 8.0
        if py < 62.0:
            py = anchor.y() + 8.0
    py = max(12.0, min(logical_h - pill_h - 12.0, py))
    rect = QRectF(px, py, pill_w, pill_h)

    painter.save()
    painter.setOpacity(max(0.0, min(1.0, alpha)))
    # Subtle drop halo for contrast over light apps
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(0, 0, 0, 120))
    painter.drawRoundedRect(rect.adjusted(-1.5, -1.0, 1.5, 2.5), pill_h / 2 + 1.5, pill_h / 2 + 1.5)

    # Pill surface & semantic border
    border = QColor(accent)
    border.setAlpha(200)
    painter.setPen(QPen(border, 1.1))
    painter.setBrush(theme.color(theme.BG_SURFACE, 242))
    painter.drawRoundedRect(rect, pill_h / 2, pill_h / 2)

    cur_x = rect.left() + pad_l
    if step is not None:
        badge_r = 9.0
        bc = QPointF(cur_x + badge_r, rect.center().y())
        painter.setPen(Qt.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(bc, badge_r, badge_r)
        painter.setPen(QColor("#ffffff" if accent.lightness() < 160 else "#000000"))
        painter.setFont(theme.mono_font(10, QFont.Weight.DemiBold))
        painter.drawText(
            QRectF(bc.x() - badge_r, bc.y() - badge_r, badge_r * 2, badge_r * 2),
            Qt.AlignCenter,
            str(step),
        )
        cur_x += step_w + gap

    if cleaned:
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_PRIMARY))
        painter.drawText(
            QRectF(cur_x, rect.top(), rect.right() - cur_x - pad_r + 2.0, pill_h),
            Qt.AlignVCenter | Qt.AlignLeft,
            cleaned,
        )
    painter.restore()


@dataclass(frozen=True)
class BoxAnnotation:
    x1: float
    y1: float
    x2: float
    y2: float
    label: str = ""
    color: str = "blue"
    created_at: float = 0.0
    ttl_s: float = 10.0

    def draw(self, painter: QPainter, w: float, h: float, now: float, alpha: float):
        age = max(0.0, now - self.created_at)
        enter = _ease_out(age / 0.22)
        pulse = 0.5 + 0.5 * math.sin(age * 4.2)
        accent = resolve_annotation_color(self.color)

        lx1, rx2 = sorted((self.x1, self.x2))
        ty1, by2 = sorted((self.y1, self.y2))
        p1 = _norm_pt(lx1, ty1, w, h)
        p2 = _norm_pt(rx2, by2, w, h)
        base_rect = QRectF(p1, p2)
        # Subtle outward settle animation
        pad = (1.0 - enter) * 10.0
        rect = base_rect.adjusted(-pad, -pad, pad, pad)
        radius = min(10.0, rect.width() / 4.0, rect.height() / 4.0)

        painter.save()
        painter.setOpacity(alpha * enter)
        # Translucent semantic wash
        fill = QColor(accent)
        fill.setAlpha(round(20 + pulse * 14))
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)

        # Outer soft glow border
        glow = QColor(accent)
        glow.setAlpha(round(60 + pulse * 55))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(glow, 5.0))
        painter.drawRoundedRect(rect, radius, radius)

        # Crisp core frame
        core = QColor(accent)
        core.setAlpha(240)
        painter.setPen(QPen(core, 2.0))
        painter.drawRoundedRect(rect, radius, radius)

        # Subtle bright corner brackets
        arm = max(8.0, min(18.0, min(rect.width(), rect.height()) * 0.28))
        bp = QPen(QColor(255, 255, 255, 220), 2.2, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(bp)
        x_l, x_r, y_t, y_b = rect.left(), rect.right(), rect.top(), rect.bottom()
        for cx, cy, dx, dy in (
            (x_l, y_t, 1, 1),
            (x_r, y_t, -1, 1),
            (x_l, y_b, 1, -1),
            (x_r, y_b, -1, -1),
        ):
            painter.drawLine(QPointF(cx, cy), QPointF(cx + dx * arm, cy))
            painter.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * arm))
        painter.restore()

        if self.label:
            _draw_callout_pill(
                painter, self.label, QPointF(rect.center().x(), rect.top()),
                accent, w, h, alpha=alpha * enter,
            )


@dataclass(frozen=True)
class CircleAnnotation:
    x: float
    y: float
    radius: float = 32.0
    label: str = ""
    color: str = "blue"
    created_at: float = 0.0
    ttl_s: float = 10.0

    def draw(self, painter: QPainter, w: float, h: float, now: float, alpha: float):
        age = max(0.0, now - self.created_at)
        enter = _ease_out(age / 0.24)
        pulse = (age * 0.85) % 1.0
        accent = resolve_annotation_color(self.color)
        center = _norm_pt(self.x, self.y, w, h)
        r = max(12.0, min(260.0, self.radius / 1000.0 * min(w, h)))
        cur_r = r * (0.75 + 0.25 * enter)

        painter.save()
        painter.setOpacity(alpha * enter)

        # Expanding ripple ring
        ripple = QColor(accent)
        ripple.setAlpha(round(145 * (1.0 - pulse)))
        painter.setPen(QPen(ripple, 1.8))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(center, cur_r + pulse * 18.0, cur_r + pulse * 18.0)

        # Soft fill + glow
        fill = QColor(accent)
        fill.setAlpha(24)
        painter.setBrush(fill)
        glow = QColor(accent)
        glow.setAlpha(75)
        painter.setPen(QPen(glow, 5.5))
        painter.drawEllipse(center, cur_r, cur_r)

        # Crisp core circle
        core = QColor(accent)
        core.setAlpha(245)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(core, 2.2))
        painter.drawEllipse(center, cur_r, cur_r)
        painter.restore()

        if self.label:
            _draw_callout_pill(
                painter, self.label, QPointF(center.x(), center.y() - cur_r),
                accent, w, h, alpha=alpha * enter,
            )


@dataclass(frozen=True)
class ArrowAnnotation:
    x1: float
    y1: float
    x2: float
    y2: float
    label: str = ""
    color: str = "blue"
    created_at: float = 0.0
    ttl_s: float = 10.0

    def draw(self, painter: QPainter, w: float, h: float, now: float, alpha: float):
        age = max(0.0, now - self.created_at)
        enter = _ease_out(age / 0.28)
        accent = resolve_annotation_color(self.color)
        start = _norm_pt(self.x1, self.y1, w, h)
        end = _norm_pt(self.x2, self.y2, w, h)

        dx, dy = end.x() - start.x(), end.y() - start.y()
        dist = math.hypot(dx, dy)
        if dist < 2.0:
            return
        # Gentle curve perpendicular to the chord for crisp Skydive look
        nx, ny = -dy / dist, dx / dist
        curve = min(46.0, dist * 0.16)
        ctrl = QPointF((start.x() + end.x()) / 2.0 + nx * curve,
                       (start.y() + end.y()) / 2.0 + ny * curve)

        # Evaluate tangent near destination for arrowhead orientation
        tip = QPointF(
            (1 - enter) ** 2 * start.x() + 2 * (1 - enter) * enter * ctrl.x() + enter ** 2 * end.x(),
            (1 - enter) ** 2 * start.y() + 2 * (1 - enter) * enter * ctrl.y() + enter ** 2 * end.y(),
        )
        t_prev = max(0.0, enter - 0.05)
        prev = QPointF(
            (1 - t_prev) ** 2 * start.x() + 2 * (1 - t_prev) * t_prev * ctrl.x() + t_prev ** 2 * end.x(),
            (1 - t_prev) ** 2 * start.y() + 2 * (1 - t_prev) * t_prev * ctrl.y() + t_prev ** 2 * end.y(),
        )
        angle = math.atan2(tip.y() - prev.y(), tip.x() - prev.x())

        path = QPainterPath(start)
        # De Casteljau subdivision to animate shaft draw-in smoothly
        c1 = QPointF(start.x() + (ctrl.x() - start.x()) * enter,
                     start.y() + (ctrl.y() - start.y()) * enter)
        path.quadTo(c1, tip)

        painter.save()
        painter.setOpacity(alpha)
        # Dark outline shadow for legibility on white webpages
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 140), 5.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(path)
        # Soft accent glow
        glow = QColor(accent)
        glow.setAlpha(95)
        painter.setPen(QPen(glow, 6.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(path)
        # Core shaft
        painter.setPen(QPen(accent, 2.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(path)

        # Start anchor dot
        painter.setPen(QPen(QColor(theme.BG_SURFACE), 1.5))
        painter.setBrush(accent)
        painter.drawEllipse(start, 4.5, 4.5)

        # Arrowhead
        head_len = 13.5
        head_angle = 0.48
        p_left = QPointF(tip.x() - head_len * math.cos(angle - head_angle),
                         tip.y() - head_len * math.sin(angle - head_angle))
        p_right = QPointF(tip.x() - head_len * math.cos(angle + head_angle),
                          tip.y() - head_len * math.sin(angle + head_angle))
        head = QPainterPath(tip)
        head.lineTo(p_left)
        head.lineTo(p_right)
        head.closeSubpath()
        painter.setPen(QPen(QColor(0, 0, 0, 130), 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(accent)
        painter.drawPath(head)
        painter.restore()

        if self.label:
            mid = QPointF(
                0.25 * start.x() + 0.5 * ctrl.x() + 0.25 * end.x(),
                0.25 * start.y() + 0.5 * ctrl.y() + 0.25 * end.y(),
            )
            _draw_callout_pill(painter, self.label, mid, accent, w, h, alpha=alpha * enter)


@dataclass(frozen=True)
class LabelAnnotation:
    x: float
    y: float
    text: str
    color: str = "blue"
    step: int | None = None
    created_at: float = 0.0
    ttl_s: float = 10.0

    def draw(self, painter: QPainter, w: float, h: float, now: float, alpha: float):
        age = max(0.0, now - self.created_at)
        enter = _ease_out(age / 0.20)
        accent = resolve_annotation_color(self.color)
        pt = _norm_pt(self.x, self.y, w, h)

        painter.save()
        painter.setOpacity(alpha * enter)
        painter.setPen(QPen(QColor(0, 0, 0, 150), 2.0))
        painter.setBrush(accent)
        painter.drawEllipse(pt, 4.5, 4.5)
        painter.restore()

        _draw_callout_pill(
            painter, self.text, pt, accent, w, h,
            alpha=alpha * enter, step=self.step,
        )


@dataclass(frozen=True)
class SpotlightAnnotation:
    x1: float
    y1: float
    x2: float
    y2: float
    label: str = ""
    color: str = "blue"
    created_at: float = 0.0
    ttl_s: float = 10.0

    def draw(self, painter: QPainter, w: float, h: float, now: float, alpha: float):
        age = max(0.0, now - self.created_at)
        enter = _ease_out(age / 0.26)
        accent = resolve_annotation_color(self.color)
        lx1, rx2 = sorted((self.x1, self.x2))
        ty1, by2 = sorted((self.y1, self.y2))
        hole = QRectF(_norm_pt(lx1, ty1, w, h), _norm_pt(rx2, by2, w, h)).adjusted(-6, -6, 6, 6)
        radius = min(14.0, hole.width() / 4.0, hole.height() / 4.0)

        mask = QPainterPath()
        mask.setFillRule(Qt.OddEvenFill)
        mask.addRect(QRectF(0, 0, w, h))
        mask.addRoundedRect(hole, radius, radius)

        painter.save()
        painter.setOpacity(alpha * enter)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 108))
        painter.drawPath(mask)

        # Glowing focus frame around the cutout
        glow = QColor(accent)
        glow.setAlpha(90)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(glow, 5.0))
        painter.drawRoundedRect(hole, radius, radius)
        painter.setPen(QPen(accent, 2.0))
        painter.drawRoundedRect(hole, radius, radius)
        painter.restore()

        if self.label:
            _draw_callout_pill(
                painter, self.label, QPointF(hole.center().x(), hole.bottom()),
                accent, w, h, alpha=alpha * enter, prefer_below=True,
            )


Annotation = (
    BoxAnnotation | CircleAnnotation | ArrowAnnotation | LabelAnnotation | SpotlightAnnotation
)


class AnnotationManager:
    """Manages active timed HUD annotations with smooth fade-out and 0-CPU idle pruning."""

    def __init__(self, max_items: int = 24):
        self._items: list[Annotation] = []
        self._max_items = max_items

    def add(self, item: Annotation) -> Annotation:
        now = time.monotonic()
        self.prune(now)
        if len(self._items) >= self._max_items:
            self._items.pop(0)
        self._items.append(item)
        return item

    def clear(self) -> int:
        count = len(self._items)
        self._items.clear()
        return count

    def prune(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        self._items = [it for it in self._items if (ts - it.created_at) < it.ttl_s]

    def has_active(self, now: float | None = None) -> bool:
        self.prune(now)
        return bool(self._items)

    def count(self) -> int:
        self.prune()
        return len(self._items)

    def add_box(self, x1, y1, x2, y2, *, label="", color="blue", ttl_ms=10000):
        return self.add(BoxAnnotation(
            _clamp_norm(x1), _clamp_norm(y1), _clamp_norm(x2), _clamp_norm(y2),
            label=str(label or "")[:80], color=str(color or "blue"),
            created_at=time.monotonic(), ttl_s=_clamp_ttl(ttl_ms),
        ))

    def add_circle(self, x, y, *, radius=32, label="", color="blue", ttl_ms=10000):
        return self.add(CircleAnnotation(
            _clamp_norm(x), _clamp_norm(y),
            radius=max(10.0, min(250.0, float(radius))),
            label=str(label or "")[:80], color=str(color or "blue"),
            created_at=time.monotonic(), ttl_s=_clamp_ttl(ttl_ms),
        ))

    def add_arrow(self, x1, y1, x2, y2, *, label="", color="blue", ttl_ms=10000):
        return self.add(ArrowAnnotation(
            _clamp_norm(x1), _clamp_norm(y1), _clamp_norm(x2), _clamp_norm(y2),
            label=str(label or "")[:80], color=str(color or "blue"),
            created_at=time.monotonic(), ttl_s=_clamp_ttl(ttl_ms),
        ))

    def add_label(self, x, y, text, *, color="blue", step=None, ttl_ms=10000):
        parsed_step = int(step) if isinstance(step, (int, float)) and not isinstance(step, bool) else None
        return self.add(LabelAnnotation(
            _clamp_norm(x), _clamp_norm(y),
            text=str(text or "")[:100], color=str(color or "blue"),
            step=parsed_step,
            created_at=time.monotonic(), ttl_s=_clamp_ttl(ttl_ms),
        ))

    def add_spotlight(self, x1, y1, x2, y2, *, label="", color="blue", ttl_ms=10000):
        return self.add(SpotlightAnnotation(
            _clamp_norm(x1), _clamp_norm(y1), _clamp_norm(x2), _clamp_norm(y2),
            label=str(label or "")[:80], color=str(color or "blue"),
            created_at=time.monotonic(), ttl_s=_clamp_ttl(ttl_ms),
        ))

    def paint(self, painter: QPainter, logical_w: float, logical_h: float, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        self.prune(ts)
        if not self._items:
            return False
        # Paint spotlights first so boxes/arrows/labels always sit cleanly on top.
        ordered = sorted(self._items, key=lambda it: 0 if isinstance(it, SpotlightAnnotation) else 1)
        for item in ordered:
            remaining = item.ttl_s - (ts - item.created_at)
            fade = min(1.0, remaining / 0.45) if remaining < 0.45 else 1.0
            item.draw(painter, logical_w, logical_h, ts, fade)
        return True
