from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication

language = "ru"
theme = "dark"

PALETTES = {
    "dark": dict(bg="#101218", panel="#161922", raised="#1d2130", line="#2a3040",
                 text="#eff0fa", muted="#a1a8bc", hover="#242a3b", select="#303254"),
    "light": dict(bg="#f2f3f8", panel="#ffffff", raised="#f5f5fc", line="#dce0eb",
                  text="#24283a", muted="#606981", hover="#ebedf8", select="#e8e4ff"),
}
palette = PALETTES["dark"]
accent = "#8d7aff"


def tr(en, ru):
    return ru if language == "ru" else en


def ink(color):
    c = QColor(color)
    return "#131321" if c.lightness() > 130 else "#ffffff"


def apply(app: QApplication, settings):
    global language, theme, palette, accent
    language, theme = settings["language"], settings["theme"]
    palette, accent = PALETTES.get(theme, PALETTES["dark"]), settings["accent"]
    p = palette
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    colors = QPalette()
    role = QPalette.ColorRole
    for key, value in {
        role.Window: p["bg"], role.WindowText: p["text"], role.Base: p["panel"],
        role.AlternateBase: p["raised"], role.Text: p["text"], role.Button: p["raised"],
        role.ButtonText: p["text"], role.Highlight: p["select"], role.HighlightedText: p["text"],
        role.PlaceholderText: p["muted"],
    }.items():
        colors.setColor(key, QColor(value))
    for key in (role.WindowText, role.Text, role.ButtonText):
        colors.setColor(QPalette.ColorGroup.Disabled, key, QColor(p["muted"]))
    app.setPalette(colors)
    app.setStyleSheet(f"""
        QWidget {{ color: {p['text']}; }}
        QMainWindow, QDialog, QWidget#surface {{ background: {p['bg']}; }}
        QWidget#panel, QFrame#panel {{ background: {p['panel']}; border: 1px solid {p['line']}; border-radius: 14px; }}
        QWidget#detailBody {{ background: {p['panel']}; }}
        QFrame#transport {{ background: {p['panel']}; border: 1px solid {p['line']}; border-radius: 14px; }}
        QLabel#brand {{ font-size: 15pt; font-weight: 700; }}
        QLabel#heading {{ font-size: 20pt; font-weight: 650; }}
        QLabel#subheading {{ font-size: 12pt; font-weight: 650; }}
        QLabel#muted {{ color: {p['muted']}; }}
        QLabel#status {{ color: {p['muted']}; font-family: 'Consolas'; font-size: 10pt; }}
        QPushButton, QToolButton {{ background: {p['raised']}; border: 1px solid {p['line']};
            border-radius: 8px; padding: 6px 11px; min-height: 19px; }}
        QPushButton:hover, QToolButton:hover {{ background: {p['hover']}; border-color: {p['muted']}; }}
        QPushButton:focus, QToolButton:focus {{ border-color: {accent}; }}
        QPushButton:disabled, QToolButton:disabled {{ color: {p['muted']}; background: transparent; }}
        QPushButton#primary {{ background: {accent}; color: {ink(accent)}; font-weight: 700; border-color: {accent}; }}
        QPushButton#primary:hover {{ background: {QColor(accent).lighter(112).name()}; }}
        QPushButton#primary:disabled {{ color: {p['muted']}; background: {p['raised']}; border-color: {p['line']}; }}
        QPushButton#record {{ background: {p['raised']}; color: {"#ff9da7" if theme == "dark" else "#a63748"}; }}
        QPushButton#record[active="true"] {{ color: #ffffff; background: #ad364b; border-color: #df6171; }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
            background: {p['raised']}; border: 1px solid {p['line']}; border-radius: 8px;
            padding: 5px 8px; min-height: 19px; selection-background-color: {p['select']}; }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{
            border-color: {accent}; }}
        QComboBox::drop-down {{ border: 0; width: 22px; }}
        QAbstractItemView {{ background: {p['panel']}; alternate-background-color: {p['raised']};
            selection-background-color: {p['select']}; selection-color: {p['text']};
            border: 0; outline: 0; }}
        QTreeView::item, QListView::item {{ min-height: 29px; padding-left: 4px; }}
        QTreeView::item:hover, QListView::item:hover {{ background: {p['hover']}; }}
        QHeaderView {{ background: {p['panel']}; }}
        QHeaderView::section {{ background: {p['panel']}; color: {p['muted']}; border: 0;
            border-bottom: 1px solid {p['line']}; padding: 6px; }}
        QScrollArea {{ background: transparent; border: 0; }}
        QScrollBar:vertical {{ width: 9px; background: transparent; margin: 0; }}
        QScrollBar:horizontal {{ height: 9px; background: transparent; margin: 0; }}
        QScrollBar::handle {{ background: {p['line']}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QSplitter::handle {{ background: transparent; }}
        QTabWidget::pane {{ border: 0; border-top: 1px solid {p['line']}; }}
        QTabBar::tab {{ background: transparent; color: {p['muted']}; padding: 9px 13px; }}
        QTabBar::tab:selected {{ border-bottom: 2px solid {accent}; color: {p['text']}; }}
        QMenu {{ border: 1px solid {p['line']}; border-radius: 8px; padding: 4px; background: {p['panel']}; }}
        QMenu::item {{ padding: 6px 22px; border-radius: 5px; }}
        QMenu::item:selected {{ background: {p['select']}; }}
        QMenu::item:disabled {{ color: {p['muted']}; }}
        QProgressBar {{ background: {p['raised']}; border: 0; border-radius: 3px; }}
        QProgressBar::chunk {{ background: {accent}; border-radius: 3px; }}
        QToolTip {{ background: {p['raised']}; border: 1px solid {p['line']}; color: {p['text']}; }}
        """)


def icon(name, color=None):
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor(color or palette["muted"])
    painter.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if name == "app":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(1, 1, 30, 30, 8, 8)
        painter.setPen(QPen(QColor(ink(color.name())), 2.2, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline([QPointF(8, 17), QPointF(12, 17), QPointF(15, 10),
                              QPointF(19, 23), QPointF(22, 16), QPointF(25, 16)])
    elif name == "record":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(8, 8, 16, 16)
    elif name == "play":
        painter.setBrush(color)
        painter.drawPolygon([QPointF(11, 6), QPointF(25, 16), QPointF(11, 26)])
    elif name == "pause":
        painter.drawLine(12, 7, 12, 25)
        painter.drawLine(20, 7, 20, 25)
    elif name == "stop":
        painter.drawRoundedRect(8, 8, 16, 16, 2, 2)
    elif name == "folder":
        path = QPainterPath(QPointF(5, 25))
        for x, y in ((5, 8), (13, 8), (17, 12), (27, 12), (27, 25), (5, 25)):
            path.lineTo(x, y)
        painter.drawPath(path)
    elif name == "star":
        painter.drawPolygon([QPointF(x, y) for x, y in (
            (16, 4), (20, 12), (28, 13), (22, 19), (23, 28), (16, 24),
            (9, 28), (10, 19), (4, 13), (12, 12))])
    elif name == "clock":
        painter.drawEllipse(5, 5, 22, 22)
        painter.drawLine(16, 10, 16, 16)
        painter.drawLine(16, 16, 21, 19)
    elif name == "trash":
        painter.drawLine(5, 9, 27, 9)
        painter.drawLine(12, 5, 20, 5)
        painter.drawRoundedRect(8, 9, 16, 18, 2, 2)
    elif name == "all":
        for y in (8, 16, 24):
            painter.drawPoint(6, y)
            painter.drawLine(12, y, 26, y)
    elif name == "settings":
        painter.drawEllipse(12, 12, 8, 8)
        painter.drawEllipse(6, 6, 20, 20)
        for x, y, a, b in ((16, 3, 16, 6), (16, 26, 16, 29), (3, 16, 6, 16), (26, 16, 29, 16)):
            painter.drawLine(x, y, a, b)
    painter.end()
    return QIcon(pix)
