"""A document of the docs folder in the Help window: the user guide and design.md, nearly as GitHub shows them.

Qt draws the Markdown itself. What it lacks is added here: links to a heading, pictures that fit the window, and a line
with a link where GitHub draws a Mermaid diagram. The files come with the download, so they are there without internet."""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QImage, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextFormat,
    QTextTable,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from ..credits import HOMEPAGE
from . import theme
from .widgets import style, tip

GUIDE, DESIGN = "user-guide.md", "design.md"
DOCS_URL = f"{HOMEPAGE}/blob/main/docs/"  # the same files on the internet
PICTURE_W = 540  # px: the pictures fit the Help window as it opens


def docs_folder() -> Path:
    """The documents: with the program's own files in a download, the repository's docs folder from source."""
    package = Path(__file__).resolve().parents[1]
    packed = package / "docs"
    return packed if packed.is_dir() else package.parents[1] / "docs"


def slug(heading: str) -> str:
    """The name GitHub gives a heading, for links to it: "5. Sequence: recording" is #5-sequence-recording."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def without_diagrams(text: str, name: str) -> str:
    """A link to its section on GitHub in place of each Mermaid diagram."""
    def link(m: re.Match) -> str:
        above = re.findall(r"^##+ (.+)$", text[:m.start()], re.MULTILINE)
        return f"*[Diagram: see it on GitHub]({DOCS_URL}{name}#{slug(above[-1]) if above else ''})*\n"

    return re.sub(r"^```mermaid\n.*?^```\n", link, text, flags=re.MULTILINE | re.DOTALL)


class _Browser(QTextBrowser):
    def loadResource(self, kind: int, url: QUrl):  # noqa: N802
        """A picture, made small enough for the window (of an animation the first picture)."""
        if kind != QTextDocument.ResourceType.ImageResource.value:
            return None
        img, dpr = QImage(str(docs_folder() / url.path())), self.devicePixelRatioF()
        if img.width() > PICTURE_W * dpr:
            img = img.scaledToWidth(round(PICTURE_W * dpr), Qt.TransformationMode.SmoothTransformation)
        img.setDevicePixelRatio(dpr)
        return img


class DocView(QWidget):
    other = Signal(str)  # a link to another document was clicked: the link, as it is written

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self._loaded = False
        self._places: list[int] = []  # where the reader was before each jump
        self.back_b, self.top_b = QPushButton("◀ Back"), QPushButton("Contents")
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find … (Enter: the next one)")
        self.found = style(QLabel(""), "docFound", f"color: {theme.ORANGE_HI};")
        self.back_b.setEnabled(False)
        tip(self.back_b, "Back to where you were before you followed a link.")
        tip(self.top_b, "The list of the chapters.")
        tip(self.find, "Find a word in this document. Enter goes to the next one, and from the last to the first.")
        self.view = _Browser()
        self.view.setOpenLinks(False)
        bar = QHBoxLayout()
        for w in (self.back_b, self.top_b):
            w.setAutoDefault(False)  # (Enter belongs to the search)
            bar.addWidget(w)
        bar.addWidget(self.find, 1)
        bar.addWidget(self.found)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.view, 1)
        self.view.anchorClicked.connect(self._link)
        self.back_b.clicked.connect(self.back)
        self.top_b.clicked.connect(lambda: self.go("contents"))
        self.find.returnPressed.connect(self.find_next)
        self.find.textEdited.connect(lambda _: self.found.setText(""))

    def showEvent(self, e) -> None:  # noqa: N802
        self.load()  # (only when somebody wants to read it)
        super().showEvent(e)

    def load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            text = (docs_folder() / self.name).read_text(encoding="utf-8")
        except OSError as e:
            self.view.setMarkdown(f"This document is not here ({e.strerror}). "
                                  f"[Read it on GitHub]({DOCS_URL}{self.name})")
            return
        self.view.setMarkdown(without_diagrams(text, self.name))
        self._finish(self.view.document())

    @staticmethod
    def _finish(doc: QTextDocument) -> None:
        """What Qt's Markdown leaves out: the names of the headings, and a look for code and tables that suits the theme."""
        edit = QTextCursor(doc)
        edit.beginEditBlock()  # (one change: with many, Qt leaves paragraphs without a height until the next resize)
        seen: dict[str, int] = {}
        block = doc.begin()
        while block.isValid():
            fmt = block.blockFormat()
            if fmt.headingLevel():
                name = slug(block.text())
                n = seen[name] = seen.get(name, -1) + 1
                mark = QTextCharFormat()
                mark.setAnchor(True)
                mark.setAnchorNames([f"{name}-{n}" if n else name])
                c = QTextCursor(block)
                c.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor)
                c.mergeCharFormat(mark)
            elif fmt.hasProperty(QTextFormat.Property.BlockCodeFence) or fmt.nonBreakableLines():
                code = QTextBlockFormat()
                code.setBackground(QColor(theme.FIELD))
                QTextCursor(block).mergeBlockFormat(code)
            block = block.next()
        frames = list(doc.rootFrame().childFrames())
        for f in frames:
            frames += f.childFrames()
            if isinstance(f, QTextTable):
                look = f.format()
                look.setBorderBrush(QBrush(QColor("#4a3d30")))
                look.setCellPadding(5)
                f.setFormat(look)
        edit.endEditBlock()

    # -- moving about -----------------------------------------------------------------
    def go(self, heading: str) -> None:
        """To a heading, by the name GitHub gives it ("": stay)."""
        self.load()
        if heading:
            self._places.append(self.view.verticalScrollBar().value())
            self.back_b.setEnabled(True)
            self.view.scrollToAnchor(heading)

    def back(self) -> None:
        if self._places:
            self.view.verticalScrollBar().setValue(self._places.pop())
        self.back_b.setEnabled(bool(self._places))

    def _link(self, url: QUrl) -> None:
        if url.scheme():
            QDesktopServices.openUrl(url)
        elif url.path():
            self.other.emit(url.toString())
        else:
            self.go(url.fragment())

    def find_next(self) -> None:
        text, was = self.find.text(), self.view.textCursor()
        if not text or self.view.find(text):
            self.found.setText("")
            return
        self.view.moveCursor(QTextCursor.MoveOperation.Start)
        if self.view.find(text):
            self.found.setText("from the top")
        else:
            self.view.setTextCursor(was)
            self.found.setText("not found")
