"""The documents in the Help window: the user guide and design.md, shown as GitHub shows them; and the documents
themselves: links that lead somewhere, and a guide that leaves out no part of the program."""
import os
import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDesktopServices, QTextDocument  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QAbstractButton, QApplication, QFormLayout  # noqa: E402

from planetary_imager.config import Settings  # noqa: E402
from planetary_imager.gui import doc_view  # noqa: E402
from planetary_imager.gui.about_dialog import KEYS, AboutDialog  # noqa: E402
from planetary_imager.gui.doc_view import DESIGN, DOCS_URL, GUIDE, PICTURE_W, DocView, slug  # noqa: E402
from planetary_imager.gui.main_window import MainWindow  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\]\(([^)\s]+)\)")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def headings(text: str) -> list[str]:
    """The names of a document's headings, as GitHub makes them."""
    names, seen = [], {}
    for h in re.findall(r"^#+ (.+)$", re.sub(r"^ *```.*?^ *```", "", text, flags=re.M | re.S), re.M):
        name = slug(re.sub(r"[`*]|\]\([^)]*\)|\[", "", h))
        n = seen[name] = seen.get(name, -1) + 1
        names.append(f"{name}-{n}" if n else name)
    return names


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def view(app):
    made = []

    def make(name):
        v = DocView(name)
        made.append(v)
        v.resize(570, 460)
        v.show()
        app.processEvents()
        return v

    yield make
    for v in made:
        v.close()


@pytest.fixture
def opened(monkeypatch):
    """What would have opened in the browser."""
    urls = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: urls.append(QUrl(u).toString()) or True)
    return urls


def test_every_link_between_the_documents_leads_somewhere():
    files = [ROOT / "README.md", ROOT / "CHANGELOG.md", *(ROOT / "docs" / n for n in (
        GUIDE, DESIGN, "development.md", "hardware-testing.md", "releasing.md", "roadmap.md"))]
    wrong, n = [], 0
    for f in files:
        for link in LINK.findall(read(f)):
            if re.match(r"\w+:", link):
                continue
            n += 1
            name, _, heading = link.partition("#")
            to = (f.parent / name).resolve() if name else f
            if not to.exists() or heading and heading not in headings(read(to)):
                wrong.append(f"{f.name}: {link}")
    assert n > 80 and not wrong


@pytest.mark.parametrize("name", [GUIDE, DESIGN])
def test_the_whole_document_is_there(view, name):
    v = view(name)
    doc, layout = v.view.document(), v.view.document().documentLayout()
    doc.size()  # (Qt lays out the rest)
    names, missing = set(), []
    block = doc.begin()
    while block.isValid():
        if block.text().strip() and layout.blockBoundingRect(block).height() <= 0:
            missing.append(block.text()[:60])
        if block.blockFormat().headingLevel():
            names.update(block.begin().fragment().charFormat().anchorNames())
        block = block.next()
    assert not missing
    assert names == set(headings(read(ROOT / "docs" / name)))  # every link to a heading works, as on GitHub
    text = v.view.toPlainText()
    assert text.count("Diagram: see it on GitHub") == read(ROOT / "docs" / name).count("```mermaid")
    assert "flowchart" not in text and "sequenceDiagram" not in text


def test_pictures_are_there_and_fit_the_window(view):
    v = view(GUIDE)
    names = re.findall(r"!\[[^]]*\]\(([^)]+)\)", read(ROOT / "docs" / GUIDE))
    assert len(names) >= 4
    for name in names:
        assert re.fullmatch(r"media/[A-Za-z0-9_-]+\.(png|webp)", name)  # (what make_executable.sh packs)
        img = v.view.loadResource(QTextDocument.ResourceType.ImageResource.value, QUrl(name))
        assert 200 < img.width() <= PICTURE_W * v.devicePixelRatioF(), name


def test_contents_links_and_back(app, view, opened):
    v = view(GUIDE)
    bar = v.view.verticalScrollBar()

    def at_top():
        app.processEvents()
        return v.view.cursorForPosition(QPoint(12, 12)).block().text()

    assert not v.back_b.isEnabled()
    v._link(QUrl("#6-focus"))
    assert at_top() == "6. Focus"
    there = bar.value()
    v.top_b.click()
    assert at_top() == "Contents"
    v.back_b.click()
    assert bar.value() == there
    v.back_b.click()
    assert bar.value() == 0 and not v.back_b.isEnabled()
    v._link(QUrl("https://example.org/"))
    assert opened == ["https://example.org/"] and bar.value() == 0


def test_find(view):
    v = view(GUIDE)
    v.find.setText("sunspot groups")
    places = set()
    for _ in range(30):
        QTest.keyClick(v.find, Qt.Key.Key_Return)
        assert v.view.textCursor().selectedText().lower() == "sunspot groups"
        places.add(v.view.textCursor().position())
        if v.found.text():
            break
    assert v.found.text() == "from the top" and len(places) >= 2  # each one, then the first again
    v.find.setText("no such words here")
    was = v.view.textCursor().position()
    QTest.keyClick(v.find, Qt.Key.Key_Return)
    assert v.found.text() == "not found" and v.view.textCursor().position() == was


def test_from_one_document_to_the_other(app, opened):
    d = AboutDialog()
    try:
        d.show()
        assert d.shows(GUIDE) and not d.design._loaded  # (design.md only when somebody wants it)
        d.guide._link(QUrl("design.md#the-rotation-limit"))
        app.processEvents()
        assert d.shows(DESIGN) and d.design.view.verticalScrollBar().value() > 0
        d.design._link(QUrl("user-guide.md"))
        assert d.shows(GUIDE)
        d.open(KEYS)
        d.keys.anchorClicked.emit(QUrl("user-guide.md"))
        assert d.shows(GUIDE) and not opened
        d.guide._link(QUrl("../README.md#download"))
        d.guide._link(QUrl("hardware-testing.md"))
        base = DOCS_URL.removesuffix("docs/")
        assert opened == [f"{base}README.md#download", f"{base}docs/hardware-testing.md"] and d.shows(GUIDE)
    finally:
        d.close()


def test_a_document_that_is_not_there(view, tmp_path, monkeypatch, opened):
    monkeypatch.setattr(doc_view, "docs_folder", lambda: tmp_path)
    v = view(GUIDE)
    assert "not here" in v.view.toPlainText() and DOCS_URL + GUIDE in v.view.toHtml()


def test_the_window_opens_on_the_guide_and_stays_as_it_was_left(app, tmp_path):
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        w.show()
        w.start_view.guide_b.click()  # the start screen's button
        assert w._help.shows(GUIDE)
        w.help_btn.click()
        assert not w._help.isVisible()
        w.help_btn.click()
        w._help.open(f"{GUIDE}#7-adc")
        app.processEvents()
        there = w._help.guide.view.verticalScrollBar().value()
        w.help_btn.click()
        w.help_btn.click()
        app.processEvents()
        assert w._help.shows(GUIDE) and w._help.guide.view.verticalScrollBar().value() == there > 0
    finally:
        w.close()


def test_the_guide_names_every_tab_and_setting(app, tmp_path):
    """By the name it has on the screen, which is what somebody looks for."""
    text = read(ROOT / "docs" / GUIDE)
    chapters = " ".join(re.findall(r"^## (.+)$", text, re.M))
    guide = " ".join(text.lower().replace("*", "").split())
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        missing, n = [], 0
        for i in range(w.tabs.count()):
            if w.tabs.tabText(i) not in chapters:
                missing.append(w.tabs.tabText(i))
            page = w.tabs.widget(i)
            names = [b.text() for b in page.findChildren(QAbstractButton)]
            for form in page.findChildren(QFormLayout):
                for r in range(form.rowCount()):
                    item = form.itemAt(r, QFormLayout.ItemRole.LabelRole)
                    if item is not None and hasattr(item.widget(), "text"):
                        names.append(item.widget().text())
            for name in names:
                short = re.sub(r"\([^)]*\)|[…▶●■:]", "", name).strip().lower()  # (without the unit or an explanation)
                n += len(short) > 1
                if short not in guide and name.lower() not in guide:
                    missing.append(f"{w.tabs.tabText(i)}: {name}")
        assert n > 100 and not missing
    finally:
        w.close()
