"""Black theme. Change colours here and nowhere else."""
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

BG = "#000000"          # window background
SURFACE = "#0e0e0e"     # inputs, tables, lists
SURFACE_ALT = "#161616" # alternating table rows, buttons
BORDER = "#333333"
TEXT = "#eaeaea"
MUTED = "#8a8a8a"
ACCENT = "#1f9d5c"      # buttons, selection
ACCENT_TEXT = "#ffffff"
ERROR = "#ff6b81"       # readable on black (the old dark red was not)
WARN = "#ffb454"

STYLE = f"""
QWidget {{ font-size: 13px; color: {TEXT}; }}
QMainWindow, QDialog, QWidget#centralwidget {{ background-color: {BG}; }}
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QListWidget {{
    background-color: {SURFACE}; border: 1px solid {BORDER}; border-radius: 4px; padding: 3px 6px;
    selection-background-color: {ACCENT}; selection-color: {ACCENT_TEXT}; }}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border: 1px solid {ACCENT}; }}
QComboBox QAbstractItemView, QCalendarWidget QAbstractItemView {{
    background-color: {SURFACE}; color: {TEXT}; selection-background-color: {ACCENT}; selection-color: {ACCENT_TEXT}; }}
QCalendarWidget QWidget {{ background-color: {SURFACE}; color: {TEXT}; }}
QCalendarWidget QToolButton {{ background-color: {SURFACE_ALT}; color: {TEXT}; border: none; padding: 4px; }}
QPushButton {{ background-color: {ACCENT}; color: {ACCENT_TEXT}; border: none; border-radius: 4px; padding: 6px 12px; }}
QPushButton:hover {{ background-color: #27b56c; }}
QPushButton:pressed {{ background-color: #178048; }}
QPushButton:disabled {{ background-color: {SURFACE_ALT}; color: {MUTED}; }}
QTableWidget {{ background-color: {SURFACE}; alternate-background-color: {SURFACE_ALT}; gridline-color: {BORDER};
    border: 1px solid {BORDER}; selection-background-color: {ACCENT}; selection-color: {ACCENT_TEXT}; }}
QHeaderView::section {{ background-color: {SURFACE_ALT}; color: {TEXT}; border: none; border-right: 1px solid {BORDER};
    border-bottom: 1px solid {BORDER}; padding: 5px; font-weight: bold; }}
QTableCornerButton::section {{ background-color: {SURFACE_ALT}; border: none; }}
QTabWidget::pane {{ border: 1px solid {BORDER}; top: -1px; }}
QTabBar::tab {{ background-color: {SURFACE_ALT}; color: {MUTED}; padding: 8px 14px; border: 1px solid {BORDER}; border-bottom: none; }}
QTabBar::tab:selected {{ background-color: {BG}; color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 6px; margin-top: 10px; padding-top: 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
QScrollBar:vertical {{ background: {BG}; width: 12px; }} QScrollBar:horizontal {{ background: {BG}; height: 12px; }}
QScrollBar::handle {{ background: #3a3a3a; border-radius: 5px; min-height: 24px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QStatusBar {{ background-color: {SURFACE_ALT}; }}
QToolTip {{ background-color: {SURFACE_ALT}; color: {TEXT}; border: 1px solid {BORDER}; }}
QMessageBox {{ background-color: {BG}; }}
"""


def apply_dark_theme(app: QApplication) -> None:
    """Fusion style + a black palette, so dialogs, pop-ups and native widgets follow the theme too."""
    app.setStyle("Fusion")
    p = QPalette()
    for role, colour in ((QPalette.ColorRole.Window, BG), (QPalette.ColorRole.Base, SURFACE),
                         (QPalette.ColorRole.AlternateBase, SURFACE_ALT), (QPalette.ColorRole.Button, SURFACE_ALT),
                         (QPalette.ColorRole.ToolTipBase, SURFACE_ALT), (QPalette.ColorRole.Highlight, ACCENT),
                         (QPalette.ColorRole.WindowText, TEXT), (QPalette.ColorRole.Text, TEXT),
                         (QPalette.ColorRole.ButtonText, TEXT), (QPalette.ColorRole.ToolTipText, TEXT),
                         (QPalette.ColorRole.HighlightedText, ACCENT_TEXT), (QPalette.ColorRole.PlaceholderText, MUTED)):
        p.setColor(role, QColor(colour))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(MUTED))
    app.setPalette(p)
    app.setStyleSheet(STYLE)
