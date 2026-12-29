"""The participant window fits every screen size: nothing leaves the window, nothing overlaps."""
import pytest
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QAbstractButton, QLabel, QLineEdit

from gaze_app.memory.config_store import load_config
from gaze_app.memory.repository import ContentRepository
from gaze_app.ui.participant_window import ParticipantWindow

SIZES = [(1920, 1080), (1707, 960), (1280, 720), (1024, 768), (960, 540), (2560, 1440), (1920, 1200)]


@pytest.fixture
def win(qapp):
    cfg = load_config()
    repo = ContentRepository(cfg)
    entry = next(e for e in repo.list_sets() if e.iset)
    w = ParticipantWindow(cfg, (entry.path, entry.iset), lambda _p: False, repo.media_dir)
    w.change_notice.show_notice("Fewer, larger steps.", ["Pick and place are one step"], "Level 1")
    w.saved.show_saved(2, 24, 81.0, {"personal_best": True, "correct": 5, "points": 120})
    w.survey.start(repo.survey("nasa_tlx"))
    w.show()
    yield w
    w.close()


def resize(qapp, w, size) -> None:
    w.resize(*size)
    for _ in range(4):
        qapp.processEvents()


def boxes(w, page) -> dict:
    """Visible buttons, texts and fields -> rectangle in the window (scrolled content left out)."""
    out = {}
    for c in page.findChildren(QLabel) + page.findChildren(QAbstractButton) + page.findChildren(QLineEdit):
        if c.isVisible() and not (page is w.survey and w.survey.items_host.isAncestorOf(c)):
            out[c] = QRect(c.mapTo(w, c.rect().topLeft()), c.size())
    return out


@pytest.mark.parametrize("name", ["intake", "saved", "analysing", "change_notice", "survey", "complete"])
def test_pages_fit_and_keep_their_proportions(qapp, win, name):
    page = win.pages[name]
    win.show_page(page)
    assert not win.hasHeightForWidth()        # real Windows (not the test display) enlarges the window otherwise
    resize(qapp, win, SIZES[0])
    full = boxes(win, page)
    for size in [*SIZES[1:], SIZES[0]]:                       # smaller, larger and back again
        resize(qapp, win, size)
        assert (win.width(), win.height()) == size            # the page does not push the window out of the screen
        now = boxes(win, page)
        for c, r in now.items():
            assert win.rect().contains(r), (size, c.objectName(), r)
            if isinstance(c, QLabel) and c.text():
                assert r.height() >= c.fontMetrics().height() - 1, (size, c.text(), r)
    assert now == full                                        # no drift


def test_player_fills_the_window(qapp, win):
    win.show_page(win.player)
    win.player.load(win.intake.task[1], 1, "Repetition 1")
    for size in SIZES:
        resize(qapp, win, size)
        assert (win.width(), win.height()) == size
        for name, el in win.player.elements.items():
            assert el.geometry() == win.player.aoi_rects_px()[name]
    win.player.stop()
