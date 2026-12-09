import numpy as np
import pytest

from dofus_brain.ocr import MockOCR, OcrLine, TemplateOCR, crop, make_ocr, upscale
from dofus_brain.perception import (DialogReader, FightReader, HudReader, Perceiver, Regions, ScreenClassifier,
                                    locate_reply_text, parse_coords, parse_fraction, parse_int, parse_options)
from dofus_brain.game.grid import Grid


def test_tesseract_tsv_literal_quote_does_not_consume_following_reply(monkeypatch):
    import shutil
    import subprocess
    from dofus_brain.ocr.backends import TesseractCliOCR

    raw = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
           '5\t1\t1\t1\t1\t1\t4\t8\t10\t15\t80\t"\n'
           "5\t1\t1\t1\t1\t2\t150\t8\t50\t15\t90\tEscorter\n"
           "5\t1\t1\t1\t2\t1\t150\t28\t90\t15\t90\tMaintenant\n")
    monkeypatch.setattr(shutil, "which", lambda _: "tesseract")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess("tesseract", 0, raw.encode()))
    lines = TesseractCliOCR().recognize(np.zeros((64, 256, 3), dtype=np.uint8))
    assert [(line.text, line.box) for line in lines] == [
        ('"', (4, 8, 14, 23)), ("Escorter", (150, 8, 200, 23)), ("Maintenant", (150, 28, 240, 43))]


@pytest.fixture(scope="module")
def tocr():
    return TemplateOCR.from_font()


@pytest.mark.parametrize("text,expected", [
    ("4,-18", (4, -18)), ("4, -18", (4, -18)), ("-12,34", (-12, 34)), ("Astrub (4,-18)", (4, -18)),
    ("Cité d'Astrub\n5,-17", (5, -17)), ("4.-18", (4, -18)), ("-1O,5", (-10, 5)), ("O,-l8", (0, -18)),
    ("niveau 200", None), ("", None),
])
def test_parse_coords(text, expected):
    assert parse_coords(text) == expected


def test_parse_numbers():
    assert parse_int("PA 6") == 6 and parse_int("") is None
    assert parse_fraction("1 250 / 2 000".replace(" ", "")) == (1250, 2000)
    assert parse_fraction("PV 120/250") == (120, 250)
    opts = parse_options(["1. Oui", "2) Non merci", "texte", "3 - Au revoir"])
    assert [(o.index, o.text) for o in opts] == [(1, "Oui"), (2, "Non merci"), (3, "Au revoir")]


def test_hud_reader_with_mocked_ocr(meta, load_fixture):
    """Coords come from OCR of the fixed map_coords crop + regex; OCR is mocked here."""
    regions = Regions(meta["regions"])
    seen = []

    def responder(img):
        seen.append(img.shape)
        return [OcrLine("Astrub", (0, 0, 10, 10)), OcrLine("-3 , 12", (0, 10, 10, 20))]

    hud = HudReader(MockOCR(responder), regions)
    img = load_fixture("world_4_-18.png")
    assert hud.coords(img) == (-3, 12)
    x0, y0, x1, y1 = regions["map_coords"].box(img.shape[1], img.shape[0])
    assert seen[0][:2] == (y1 - y0, x1 - x0)  # the OCR only saw the configured crop


def test_regions_survive_resize(meta, load_fixture):
    regions = Regions(meta["regions"])
    img = load_fixture("world_4_-18.png")
    big = upscale(img, 2.0)  # e.g. Retina capture of the same window
    a = regions.crop(img, "map_coords")
    b = regions.crop(big, "map_coords")
    assert abs(b.shape[0] - 2 * a.shape[0]) <= 2 and abs(b.shape[1] - 2 * a.shape[1]) <= 2


def test_template_ocr_reads_fixture_hud(meta, load_fixture, tocr):
    hud = HudReader(tocr, Regions(meta["regions"]))
    for name in ("world_4_-18.png", "world_5_-18.png"):
        img = load_fixture(name)
        assert hud.coords(img) == tuple(meta["world"][name])
        assert hud.pa(img) == 6 and hud.pm(img) == 3 and hud.hp(img) == (250, 250)
        assert hud.area(img) == "Astrub"


def test_make_ocr_fallback_on_linux():
    o = make_ocr({"backend": "auto"}, mock=True)
    assert o.name == "template"
    with pytest.raises(RuntimeError):
        import platform

        if platform.system() == "Darwin":
            pytest.skip("mac")
        make_ocr({"backend": "vision"})


def test_crop_helper():
    img = np.zeros((100, 200, 3), np.uint8)
    assert crop(img, (0.5, 0.5, 0.5, 0.5)).shape == (50, 100, 3)
    assert crop(img, (10, 10, 30, 20)).shape == (20, 30, 3)


@pytest.mark.parametrize("name", ["world_4_-18.png", "world_5_-18.png", "fight.png", "dialog.png", "loading.png", "popup.png"])
def test_classifier_picks_right_screen(meta, load_fixture, name):
    c = ScreenClassifier(Regions(meta["regions"])).classify(load_fixture(name))
    assert c.screen == meta["screens"][name], c.scores
    assert c.confidence >= 0.8


def test_classifier_unknown_on_noise(meta):
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (800, 1280, 3), dtype=np.uint8)
    c = ScreenClassifier(Regions(meta["regions"])).classify(img)
    assert c.screen == "unknown" or c.confidence < 0.55


def test_fight_reader_finds_fighters(meta, load_fixture):
    grid = Grid.from_config(meta["grid"])
    fs = FightReader(Regions(meta["regions"])).read(load_fixture("fight.png"), grid, scale=meta["scale"])
    truth = meta["fight"]
    me = fs.me()
    assert me is not None and me.cell == next(f["cell"] for f in truth["fighters"] if f["is_self"])
    enemies = sorted(f.cell for f in fs.enemies())
    assert enemies == sorted(f["cell"] for f in truth["fighters"] if f["team"] == "enemy")
    assert sorted(fs.blocked_cells) == sorted(truth["blocked"])
    assert sorted(fs.reachable_cells) == sorted(truth["highlight"])
    assert fs.phase == "my_turn"


def test_fight_reader_on_retina_capture(meta, load_fixture):
    grid = Grid.from_config(meta["grid"])
    img = upscale(load_fixture("fight.png"), 2.0)
    fs = FightReader(Regions(meta["regions"])).read(img, grid, scale=2.0)
    assert fs.me().cell == 241 and sorted(f.cell for f in fs.enemies()) == [245, 301]


def test_dialog_reader(meta, load_fixture, tocr):
    d = DialogReader(tocr, Regions(meta["regions"])).read(load_fixture("dialog.png"))
    truth = meta["dialog"]
    assert d.npc == truth["npc"]
    assert d.text == truth["text"]
    # Fixed dialogue-option crops are intentionally disabled. Native reply
    # localisation may only inspect the operator's saved two-click area.
    assert d.options == []
    assert d.option_points == {}


def test_reply_localiser_clicks_the_visible_matched_line(meta, load_fixture):
    regions = Regions(meta["regions"])
    img = load_fixture("dialog.png")
    # The recognition result is deliberately not numbered: packet reply IDs
    # and painted option text are separate things.
    hit = locate_reply_text(MockOCR([OcrLine("Je veux continuer", (24, 56, 380, 90), .93)]),
                            regions, img, 1.0, "Je veux continuer", reply_area=(0, 0, 1, 1))
    assert hit is not None
    x, y, text, score = hit
    assert text == "Je veux continuer" and score > .9
    assert x == pytest.approx((24 + 380) / 4)
    assert y == pytest.approx((56 + 90) / 4)


def test_reply_localiser_requires_a_configured_area(meta):
    """No legacy dialogue crop may be used without two-click calibration."""
    regions = Regions(meta["regions"])
    img = np.zeros((1_000, 1_500, 3), dtype=np.uint8)

    def responder(crop):
        # The dynamic search candidate is enlarged 2x; the legacy fixed
        # crops deliberately have no matching text.
        if crop.shape[0] > 500 and crop.shape[1] > 1_000:
            return [OcrLine("Se présenter.", (300, 240, 540, 280), .95)]
        return []

    assert locate_reply_text(MockOCR(responder), regions, img, 1.0, "Se présenter.") is None


def test_reply_localiser_rejects_another_option_even_when_requested_text_is_missing():
    img = np.zeros((500, 1000, 3), dtype=np.uint8)
    expected = "Partir massacrer des pichons allègrement."
    refusal = OcrLine("Refuser et s'en aller.", (100, 430, 250, 450), .95)
    prose = OcrLine("Charge-toi d'occire différents pichons et reviens me voir", (105, 320, 620, 340), 1)
    options = dict(reply_area=(0, 0, 1, 1), enlargement=1, competing=(refusal.text,))
    assert locate_reply_text(MockOCR([prose, refusal]), None, img, 1.0, expected, **options) is None
    accept = OcrLine("Partir massacrer des pichons alègrement.", (100, 390, 310, 410), .91)
    hit = locate_reply_text(MockOCR([accept, refusal]), None, img, 1.0, expected, **options)
    assert hit[:2] == (205, 400)


def test_reply_localiser_checks_saved_polygon(meta):
    regions = Regions(meta["regions"])
    img = np.zeros((1000, 1000, 3), dtype=np.uint8)
    ocr = MockOCR([OcrLine("Montrer les produits que vous avez confectionnés.", (200, 200, 600, 240), .95)])
    hit = locate_reply_text(ocr, regions, img, 1.0, "Montrer les produits que vous avez confectionnés.",
                            reply_area=[(.1, .1), (.9, .1), (.9, .9), (.1, .9)])
    assert hit is not None
    assert hit[:2] == pytest.approx((300, 210))


def test_reply_localiser_combines_wrapped_reply_and_ignores_short_fragment(meta):
    regions = Regions(meta["regions"])
    img = np.zeros((500, 1000, 3), dtype=np.uint8)
    expected = "Prendre le couteau de chasse et se mettre au travail."
    lines = [OcrLine("Prendre le coutequ de chasse et se mettre au", (100, 200, 500, 220), .8),
             OcrLine("travail,", (100, 225, 170, 245), .9)]
    hit = locate_reply_text(MockOCR(lines), regions, img, 1.0, expected,
                            reply_area=(0, 0, 1, 1), enlargement=1, high_contrast=True)
    assert hit is not None and "travail" in hit[2]
    assert hit[:2] == pytest.approx((300, 222.5))
    assert locate_reply_text(MockOCR(lines[1:]), regions, img, 1.0, expected,
                             reply_area=(0, 0, 1, 1), enlargement=1) is None


def test_reply_localiser_does_not_merge_a_reply_with_tall_background_noise(meta):
    regions = Regions(meta["regions"])
    img = np.zeros((900, 2000, 3), dtype=np.uint8)
    lines = [OcrLine("Bemander ee qu'il compte faire.", (1258, 538, 1596, 558), .6),
             OcrLine("ey", (1352, 616, 1382, 696), .8)]
    hit = locate_reply_text(MockOCR(lines), regions, img, 2, "Demander ce qu'il compte faire.",
                            reply_area=[[0, 0], [1, 0], [1, 1], [0, 1]], enlargement=1, high_contrast=True)
    assert hit is not None
    assert hit[:2] == pytest.approx((713.5, 274.0))


def test_reply_localiser_uses_whole_configured_area_but_prefers_reply_below_prose(meta):
    """A user-selected dialogue area can include prose and the reply tray.

    If the same text appears in both, the visible reply button is the lower
    line; no legacy fixed crop may override the configured area.
    """
    regions = Regions(meta["regions"])
    img = np.zeros((1_000, 1_500, 3), dtype=np.uint8)

    def responder(_crop):
        return [
            OcrLine("Se présenter.", (100, 120, 360, 160), .96),
            OcrLine("Se présenter.", (100, 760, 360, 800), .95),
        ]

    hit = locate_reply_text(MockOCR(responder), regions, img, 1.0, "Se présenter.",
                            reply_area=(.20, .20, .60, .60))
    assert hit is not None
    x, y, text, _score = hit
    assert text == "Se présenter."
    # The calibrated area starts at (300, 200); recognizer coordinates were
    # emitted from its 2x image, so the lower line is at y=200+390.
    assert x == pytest.approx(300 + 115)
    assert y == pytest.approx(200 + 390)


def test_perceiver_end_to_end(meta, load_fixture, tocr):
    p = Perceiver(meta["grid"], meta["regions"], tocr)
    w = p.perceive(load_fixture("world_4_-18.png")).state
    assert w.screen == "world" and w.map.coords == (4, -18) and w.character.pa == 6
    f = p.perceive(load_fixture("fight.png"), prev=w).state
    assert f.screen == "fight" and f.fight is not None and f.fight.me().cell == 241
    assert f.map.coords == (4, -18)  # carried over from the previous state
    d = p.perceive(load_fixture("dialog.png")).state
    assert d.dialog is not None and d.dialog.options == []
    ld = p.perceive(load_fixture("loading.png"))
    assert ld.state.screen == "loading" and not ld.needs_vlm
