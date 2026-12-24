"""App theme: black and orange with white text (dark mode for use at the telescope).

Applied once at start-up by ``apply(app)``, before any window or plot is created.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QPalette

# colours ------------------------------------------------------------------------------------
BG = "#070707"  # window background, live view, log
PANEL = "#0f0f10"  # side tabs
CARD = "#131315"  # group boxes
FIELD = "#1a1a1d"  # inputs and buttons
BORDER = "#2b2118"  # warm dark-brown lines
TEXT = "#ffffff"
MUTED = "#a59a90"  # secondary text, inactive tabs, axes
ORANGE = "#ff8a00"  # the accent
ORANGE_HI = "#ffa333"  # accent, hover
ORANGE_DARK = "#3a2208"  # accent tint behind spin-box arrows on hover
ORANGE_TINT = "#24170a"  # background of active (checked) buttons: outlined, not filled
SELECTION = "#7a4510"  # selected text / list entries: white on deep orange (black on orange is hard to read)
RECORDING = "#c62828"  # Record button while recording
SAVED = "#2e7d32"  # a recording has been saved
BUFFER = "#2f7396"  # the look-back buffer: pictures from before Record

BG_QCOLOR = QColor(BG)

_ICONS = (Path(__file__).resolve().parent / "icons").as_posix()


def icon(name: str) -> str:
    """Path of one of the theme's SVG icons (gui/icons/<name>.svg)."""
    return f"{_ICONS}/{name}.svg"


def stylesheet() -> str:
    up, down = f"{_ICONS}/chevron_up.svg", f"{_ICONS}/chevron_down.svg"
    left, right = f"{_ICONS}/chevron_left.svg", f"{_ICONS}/chevron_right.svg"
    return f"""
QWidget {{ background: {BG}; color: {TEXT}; }}
QMainWindow, QDialog, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {PANEL}; }}
QToolBar {{ background: {BG}; border: none; border-bottom: 1px solid {BORDER}; padding: 4px; spacing: 6px; }}
QStatusBar {{ background: {BG}; color: {MUTED}; border-top: 1px solid {BORDER}; }}
QStatusBar QLabel {{ color: {MUTED}; }}
QLabel {{ background: transparent; }}

/* group = a borderless card with a small upper-case orange caption above it (see caps_group_titles) */
/* the caption font is the group box's own font (::title ignores font settings); style sheet fonts are
   not passed on to the widgets inside, so the labels and inputs keep the normal font */
QGroupBox {{ background: {CARD}; border: none; border-radius: 6px; font-size: 10pt; font-weight: bold;
            margin-top: 34px; padding: 12px 8px 8px 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 2px; top: 14px;
                   color: {ORANGE}; padding: 0; background: transparent; }}

QPushButton, QToolButton {{ background: {FIELD}; color: {TEXT}; border: 1px solid {BORDER};
                           border-radius: 4px; padding: 4px 12px; }}
QPushButton:hover, QToolButton:hover {{ border-color: {ORANGE}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {ORANGE_DARK}; }}
QPushButton:checked, QToolButton:checked {{ background: {ORANGE_TINT}; color: {ORANGE_HI};
                                           border: 1px solid {ORANGE}; }}
QPushButton:checked:hover, QToolButton:checked:hover {{ background: {ORANGE_DARK}; }}
QPushButton:disabled, QToolButton:disabled {{ color: #5c5650; border-color: #1f1a15; }}

QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QLineEdit {{ background: {FIELD}; color: {TEXT};
        border: 1px solid {BORDER}; border-radius: 4px; padding: 3px 6px;
        selection-background-color: {SELECTION}; selection-color: {TEXT}; }}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus, QLineEdit:focus {{ border-color: {ORANGE}; }}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QDateTimeEdit:hover, QLineEdit:hover {{ border-color: #4a3520; }}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QDateTimeEdit:disabled, QLineEdit:disabled {{ color: #5c5650; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: url("{down}"); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{ background: {FIELD}; border: 1px solid {BORDER};
                              selection-background-color: {SELECTION}; selection-color: {TEXT}; }}

QSpinBox, QDoubleSpinBox, QDateTimeEdit {{ padding-right: 22px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QDateTimeEdit::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button, QDateTimeEdit::down-button {{
    subcontrol-origin: border; width: 20px; background: transparent; border: none;
    border-left: 1px solid {BORDER}; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QDateTimeEdit::up-button {{ subcontrol-position: top right; border-top-right-radius: 4px; }}
QSpinBox::down-button, QDoubleSpinBox::down-button, QDateTimeEdit::down-button {{ subcontrol-position: bottom right;
    border-bottom-right-radius: 4px; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QDateTimeEdit::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover, QDateTimeEdit::down-button:hover {{ background: {ORANGE_DARK}; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QDateTimeEdit::up-arrow {{ image: url("{up}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QDateTimeEdit::down-arrow {{ image: url("{down}"); width: 10px; height: 10px; }}
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled, QDateTimeEdit::up-arrow:disabled,
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled, QDateTimeEdit::down-arrow:disabled {{ image: none; }}

QCheckBox {{ background: transparent; spacing: 6px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 3px; border: 1px solid {MUTED};
                       background: {FIELD}; }}
QCheckBox::indicator:hover {{ border-color: {ORANGE}; }}
QCheckBox::indicator:checked {{ background: {ORANGE}; border-color: {ORANGE}; }}
QCheckBox:disabled {{ color: #5c5650; }}

QSlider::groove:horizontal {{ height: 4px; background: {FIELD}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ORANGE}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {ORANGE}; width: 14px; margin: -6px 0; border-radius: 7px; }}

QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 4px; top: -1px; background: {PANEL}; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 6px 11px; margin: 2px; }}
QTabBar::tab:selected {{ color: {ORANGE}; border-bottom: 2px solid {ORANGE}; }}
QTabBar::tab:hover:!selected {{ color: {TEXT}; }}
/* the tabs beside the live view (tab_rows.TabRows) look like tabs, not like buttons */
QPushButton#tab {{ background: transparent; color: {MUTED}; border: none; border-bottom: 2px solid transparent;
                  border-radius: 0; padding: 5px 11px; margin: 1px 2px; font-weight: normal; }}
QPushButton#tab:hover:!checked {{ color: {TEXT}; }}
QPushButton#tab:checked, QPushButton#tab:checked:hover {{ background: transparent; color: {ORANGE};
                                                         border-bottom: 2px solid {ORANGE}; }}
QPushButton#tab:focus {{ border-bottom: 2px solid {ORANGE_HI}; }}
QStackedWidget#tabPages {{ border: 1px solid {BORDER}; border-radius: 4px; background: {PANEL}; }}
QTabBar QToolButton {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 4px; padding: 0; }}
QTabBar QToolButton::left-arrow {{ image: url("{left}"); width: 10px; height: 10px; }}
QTabBar QToolButton::right-arrow {{ image: url("{right}"); width: 10px; height: 10px; }}
QTabBar QToolButton:disabled {{ background: {PANEL}; }}

QPlainTextEdit {{ background: {BG}; color: {MUTED}; border: none; border-top: 1px solid {BORDER};
                 font-family: Consolas, monospace; }}
QSplitter::handle {{ background: {BORDER}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; }}
QScrollBar::handle {{ background: {BORDER}; border-radius: 4px; min-height: 30px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: #4a3520; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    width: 0; height: 0; background: none; }}
QMenu {{ background: {CARD}; border: 1px solid {BORDER}; }}
QMenu::item:selected {{ background: {SELECTION}; color: {TEXT}; }}
QToolTip {{ background: {CARD}; color: {TEXT}; border: 1px solid {ORANGE}; padding: 4px; }}
"""


def record_button_stylesheet() -> str:
    """The Record button: orange outline and text; solid red with white text while recording."""
    return (f"QPushButton {{ background: {ORANGE_TINT}; color: {ORANGE_HI}; font-weight: 600;"
            f" border: 1px solid {ORANGE}; border-radius: 4px; padding: 4px 14px; }}"
            f"QPushButton:hover {{ background: {ORANGE_DARK}; }}"
            f"QPushButton:disabled {{ background: {FIELD}; color: #5c5650; border-color: {BORDER}; }}"
            f"QPushButton:checked {{ background: {RECORDING}; color: white; border-color: #e53935; }}")


def action_button_stylesheet() -> str:
    """A panel's main action (e.g. Lock): orange outline and bold text; filled orange while it is on."""
    return (f"QPushButton {{ background: {ORANGE_TINT}; color: {ORANGE_HI}; font-weight: 600;"
            f" border: 1px solid {ORANGE}; border-radius: 4px; padding: 4px 14px; }}"
            f"QPushButton:hover {{ background: {ORANGE_DARK}; }}"
            f"QPushButton:disabled {{ background: {FIELD}; color: #5c5650; border-color: {BORDER}; }}"
            f"QPushButton:checked {{ background: {ORANGE}; color: #140c02; border-color: {ORANGE_HI}; }}"
            f"QPushButton:checked:hover {{ background: {ORANGE_HI}; }}")


def caps_group_titles(root) -> None:
    """Group captions are shown in upper case (style sheets cannot change the case of text)."""
    from PySide6.QtWidgets import QGroupBox

    for g in root.findChildren(QGroupBox):
        g.setTitle(g.title().upper())


def apply(app) -> None:
    """Palette, style sheet and plot colours for the whole application."""
    import pyqtgraph as pg

    app.setStyle("Fusion")
    pal = QPalette()
    for role, col in ((QPalette.ColorRole.Window, PANEL), (QPalette.ColorRole.WindowText, TEXT),
                      (QPalette.ColorRole.Base, FIELD), (QPalette.ColorRole.AlternateBase, CARD),
                      (QPalette.ColorRole.Text, TEXT), (QPalette.ColorRole.Button, FIELD),
                      (QPalette.ColorRole.ButtonText, TEXT), (QPalette.ColorRole.Highlight, SELECTION),
                      (QPalette.ColorRole.HighlightedText, TEXT), (QPalette.ColorRole.ToolTipBase, CARD),
                      (QPalette.ColorRole.ToolTipText, TEXT), (QPalette.ColorRole.PlaceholderText, MUTED),
                      (QPalette.ColorRole.Link, ORANGE)):
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet())
    pg.setConfigOption("background", BG)
    pg.setConfigOption("foreground", MUTED)
