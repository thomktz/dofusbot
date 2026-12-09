from dofus_brain.ocr.backends import OcrLine
from dofus_brain.perception.npc_shop import shop_item, verified_buy_button


def line(text, y):
    return OcrLine(text, (100, y, 250, y + 10))


def test_shop_selection_requires_visible_item_and_verified_checkout():
    assert shop_item([line("Boutique", 10), line("Lailait", 30)], "Lailait") == (175, 35)
    assert shop_item([line("Inventaire", 10), line("Lailait", 30)], "Lailait") is None

    panel = [line("Confirmer l'achat", 50), line("Lailait × 1", 65),
             line("Prix total : 4 kamas", 80), line("Acheter", 100)]
    assert verified_buy_button(panel, "Lailait", 1, 4) == ((175, 105), 4)
    assert verified_buy_button(panel, "Bière d'Astrub", 1, 4) is None
    assert verified_buy_button(panel, "Lailait", 2, 4) is None
    assert verified_buy_button(panel, "Lailait", 1, 3) is None
