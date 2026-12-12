import pytest
from dofus_brain.ocr.backends import OcrLine
from dofus_brain.world.auction_runner import seller_grid, confirmed_listing, scan_path, sell_tab_center, reconcile_price_scan, sale_confirmation_button, occupied_grid_prefix
from dofus_brain.world.auction_runner import _grid_edge_consistency, _opposite_border_score


def auction_frame(rows=4, occupied=0):
    import numpy as np
    image = np.zeros((1918, 2306, 3), dtype=np.uint8)
    for row in range(rows):
        for col in range(5):
            x, y = 1732 + 82 * col, 676 + 82 * row
            image[y:y + 74, x:x + 74] = 120
            if row * 5 + col < occupied:
                image[y + 25:y + 49, x + 25:x + 49] = 240
    return image


def test_grid_uses_live_filter_and_inventory_labels():
    lines = [OcrLine("Inventaire", (1842, 496, 1981, 520)),
             OcrLine("Filtrer les ventes possibles", (1732, 632, 1994, 652)),
             OcrLine("Prix du lot", (697, 691, 794, 712))]
    grid = seller_grid(lines, 2306, 1918, auction_frame())
    assert len(grid) == 20
    assert abs(grid[0][0] - 1769) < 3 and abs(grid[0][1] - 713) < 3
    assert abs(grid[19][0] - 2097) < 3 and abs(grid[19][1] - 959) < 3
    with pytest.raises(ValueError):
        seller_grid(lines[1:], 2306, 1918, auction_frame())


def test_grid_handles_larger_font_and_filter_indented_from_slots():
    import numpy as np
    image = np.zeros((1918, 2306, 3), dtype=np.uint8)
    for row in range(4):
        for col in range(5):
            x, y = 1652 + 92 * col, 698 + 92 * row
            image[y:y + 82, x:x + 82] = 120
    lines = [OcrLine("Inventaire", (1759, 492, 1941, 520)),
             OcrLine("Filtrer les ventes possibles", (1689, 650, 1971, 674))]
    grid = seller_grid(lines, 2306, 1918, image)
    assert grid[0] == pytest.approx((1693, 739), abs=4)
    assert grid[19] == pytest.approx((2061, 1015), abs=4)


def test_grid_consistency_distinguishes_slots_from_competing_pitch():
    image = auction_frame(rows=5).astype("float32").mean(axis=2)
    assert _grid_edge_consistency(image, 1731, 675, 82)
    assert not _grid_edge_consistency(image, 1731, 675, 110)


def test_opposite_border_score_rejects_grid_with_wrong_pitch():
    image = auction_frame(rows=5).astype("float32").mean(axis=2)
    correct = _opposite_border_score(image, 1731, 675, 82)
    shifted = _opposite_border_score(image, 1735, 679, 78)
    assert correct > 10
    assert correct > shifted * 1.25


def test_ack_requires_new_matching_listing_not_just_a_count_change():
    before = {"listings": [{"uid": 1, "gid": 2, "quantity": 10, "price": 90}]}
    after = {"listings": before["listings"] + [{"uid": 3, "gid": 2, "quantity": 10, "price": 89}]}
    assert confirmed_listing(before, after, 2, 10, 89)
    assert not confirmed_listing(before, after, 2, 10, 90)
    assert not confirmed_listing(before, before, 2, 10, 90)


def test_sale_confirmation_requires_matching_item_lot_and_total():
    lines = [OcrLine("Confirmer la mise en vente", (960, 798, 1339, 820)),
             OcrLine("Plume de Piou Jaune", (960, 872, 1185, 896)),
             OcrLine("X 10", (1330, 872, 1380, 896)),
             OcrLine("Prix unitaire :", (896, 938, 1048, 958)),
             OcrLine("188", (1340, 938, 1400, 958)),
             OcrLine("Prix total :", (896, 978, 1020, 998)),
             OcrLine("1 888", (1320, 978, 1400, 998)),
             OcrLine("ANNULER", (980, 1140, 1060, 1155)),
             OcrLine("VALIDER", (1228, 1140, 1306, 1155))]
    assert sale_confirmation_button(lines, "Plume de Piou Jaune", 10, 1888) == (1267, 1147.5)
    assert sale_confirmation_button(lines, "Plume de Piou Rouge", 10, 1888) is None
    assert sale_confirmation_button(lines, "Plume de Piou Jaune", 1, 1888) is None
    assert sale_confirmation_button(lines, "Plume de Piou Jaune", 10, 188) is None


def test_scan_path_visits_grid_in_adjacent_serpentine_order():
    points = [(x, y) for y in range(4) for x in range(5)]
    path = scan_path(points)
    assert len(path) == len(set(path)) == 20
    assert all(abs(x1 - x2) + abs(y1 - y2) == 1 for (x1, y1), (x2, y2) in zip(path, path[1:]))
    assert scan_path(points[:7]) == points[:5] + list(reversed(points[5:7]))


def test_auction_scan_matches_the_visible_prefix_when_inventory_contains_hidden_items():
    import numpy as np
    image = np.zeros((100, 300, 3), dtype=np.uint8)
    points = [(30 + 60 * i, 50) for i in range(4)]
    for x, y in points[:3]:
        image[y-10:y+10, x-10:x+10] = 220
    assert occupied_grid_prefix(points, image) == 3
    requests = [{"offset": i + 10, "gid": gid} for i, gid in enumerate((1, 2, 3))]
    assert reconcile_price_scan(points[:3], requests, 0, {1, 2, 3, 4}, allow_subset=True) == dict(zip((1, 2, 3), points[:3]))
    with pytest.raises(ValueError):
        reconcile_price_scan(points[:3], requests, 0, {1, 2, 4, 5}, allow_subset=True)
    image[40:60, 210:230] = 220
    image[40:60, 80:100] = 0
    with pytest.raises(ValueError, match="gaps"):
        occupied_grid_prefix(points, image)


def test_auction_scan_uses_complete_rows_when_last_row_is_ambiguous():
    import numpy as np
    image = np.zeros((180, 300, 3), dtype=np.uint8)
    points = [(30 + 50 * col, 30 + 50 * row) for row in range(3) for col in range(5)]
    for x, y in points[:10]:
        image[y-8:y+8, x-8:x+8] = 220
    # A partially visible final row produces ambiguous variation.
    x, y = points[11]
    image[y-8:y+8, x-8:x+8] = 50
    assert occupied_grid_prefix(points, image) == 10
    # A low-contrast icon inside a fully visible row must still be scanned.
    x, y = points[6]
    image[y-8:y+8, x-8:x+8] = 50
    assert occupied_grid_prefix(points, image) == 10


def test_batch_clicks_reconcile_ordered_requests_only_after_the_burst():
    points = [(1., 2.), (3., 4.), (5., 6.)]
    rows = [{"offset": 5, "gid": 99}, {"offset": 11, "gid": 7}, {"offset": 12, "gid": 8}]
    assert reconcile_price_scan(points, rows, 10, {7, 8, 9}) is None
    rows.append({"offset": 13, "gid": 9})
    assert reconcile_price_scan(points, rows, 10, {7, 8, 9}) == {7: points[0], 8: points[1], 9: points[2]}
    rows.append({"offset": 14, "gid": 7})
    with pytest.raises(ValueError, match="uniquely"):
        reconcile_price_scan(points, rows, 10, {7, 8, 9})


def test_go_to_open_auction_reports_arrived_without_input():
    from dofus_brain.server import Hub
    hub = object.__new__(Hub)
    hub._selected_result = lambda: {"map_id": 191104004, "market": {"house_open": True, "open": True}}
    outcome = hub.start_auction_navigation()
    assert outcome["state"] == "arrived"
    assert outcome["sent"] is False
    assert hub._auction_navigation_status["state"] == "arrived"


def test_vente_tab_requires_unique_adjacent_auction_tabs():
    lines = [OcrLine("ACHAT", (1065, 549, 1135, 569)), OcrLine("VENTE", (1172, 552, 1242, 570))]
    assert sell_tab_center(lines) == (1207, 561)
    with pytest.raises(ValueError):
        sell_tab_center(lines[1:])
    with pytest.raises(ValueError):
        sell_tab_center(lines + [lines[1]])


def test_scan_only_clicks_icons_and_never_types_or_submits(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace
    import numpy as np
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        hub._network_status = {"state": "listening"}
        hub._debug_dump_dir = tmp_path
        hub._agent_goals = {}
        hub._require_live_native_ui = lambda: None
        hub._allowed_ocr_image = lambda frame: frame.image
        frame = SimpleNamespace(image=auction_frame(occupied=1), scale=2)
        lines = [OcrLine("Inventaire", (1842, 496, 1981, 520)), OcrLine("Filtrer les ventes possibles", (1732, 632, 1994, 652))]
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame), perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: lines)))
        state = {"map_id": 10, "character": {"entity_id": 1}, "fight": {"active": False},
                 "inventory": {"observed": True, "objects": [{"uid": 9, "gid": 42, "quantity": 10, "position": 63, "category_id": 2, "type_id": 10}]},
                 "market": {"open": True, "session_offset": 2, "allowed_types": [10], "price_requests": [], "prices": {}}}
        hub._selected_result = lambda: state
        actions = []
        async def execute(action):
            actions.append(action)
            state["market"]["price_requests"].append({"offset": 100, "gid": 42})
            state["market"]["prices"]["42"] = {"offset": 200, "minimum_prices": [1, 10, 100]}
            return True
        hub._execute_profile_action = execute
        await hub.run_auction_sales(scan_only=True)
        assert [action["kind"] for action in actions] == ["click"]
        assert hub._auction_status["state"] == "complete"
        assert abs(hub._auction_scan["positions"][42][0] - 884.5) < 2
        assert len(list(tmp_path.glob("auction-grid-*.png"))) == 1
        assert len(list(tmp_path.glob("auction-grid-*.json"))) == 1
    asyncio.run(exercise())


def test_scan_prices_handles_21_visible_resources(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        hub._network_status = {"state": "listening"}
        hub._debug_dump_dir = tmp_path
        hub._agent_goals = {}
        hub._require_live_native_ui = lambda: None
        hub._allowed_ocr_image = lambda frame: frame.image
        frame = SimpleNamespace(image=auction_frame(rows=5, occupied=21), scale=2)
        lines = [OcrLine("Inventaire", (1842, 496, 1981, 520)), OcrLine("Filtrer les ventes possibles", (1732, 632, 1994, 652))]
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame), perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: lines)))
        objects = [{"uid": n, "gid": n, "quantity": 10, "position": 63, "category_id": 2, "type_id": 10} for n in range(1, 22)]
        state = {"map_id": 10, "character": {"entity_id": 1}, "fight": {"active": False},
                 "inventory": {"observed": True, "objects": objects},
                 "market": {"open": True, "session_offset": 2, "allowed_types": [10], "price_requests": [], "prices": {}}}
        hub._selected_result = lambda: state
        actions = []
        async def execute(action):
            actions.append(action)
            gid = len(actions)
            state["market"]["price_requests"].append({"offset": 100 + gid, "gid": gid})
            state["market"]["prices"][str(gid)] = {"offset": 200 + gid, "minimum_prices": [1, 10, 100]}
            return True
        hub._execute_profile_action = execute
        monkeypatch.setattr("dofus_brain.server.random.uniform", lambda *_: 0)
        await hub.run_auction_sales(scan_only=True)
        assert len(actions) == 21 and all(a["kind"] == "click" for a in actions)
        assert len(hub._auction_scan["positions"]) == 21
        assert hub._auction_status["state"] == "complete"
    asyncio.run(exercise())


def test_grid_rejects_rows_not_visible_in_image():
    lines = [OcrLine("Inventaire", (1842, 496, 1981, 520)), OcrLine("Filtrer les ventes possibles", (1732, 632, 1994, 652))]
    with pytest.raises(ValueError, match="not visibly bounded"):
        seller_grid(lines, 2306, 1918, auction_frame(), rows=5)


def test_consecutive_same_item_lots_type_price_once_then_enter_twice():
    import asyncio
    import copy
    from types import SimpleNamespace
    import numpy as np
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        hub._network_status = {"state": "listening"}
        hub._agent_goals = {}
        hub._require_live_native_ui = lambda: None
        hub._allowed_ocr_image = lambda frame: frame.image
        frame = SimpleNamespace(image=auction_frame(), scale=2)
        lines = [OcrLine("Inventaire", (1842, 496, 1981, 520)), OcrLine("Filtrer les ventes possibles", (1732, 632, 1994, 652))]
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame), perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: lines)))
        item = {"uid": 9, "gid": 42, "name": "Test", "quantity": 20, "weight": 1, "position": 63, "category_id": 2, "type_id": 10}
        state = {"map_id": 10, "character": {"entity_id": 1}, "fight": {"active": False},
                 "inventory": {"observed": True, "objects": [item]},
                 "market": {"open": True, "session_offset": 2, "selected_gid": 42, "slots_max": 2,
                            "allowed_types": [10], "listings": [], "prices": {"42": {"offset": 200, "minimum_prices": [0, 100, 0]}}}}
        hub._selected_result = lambda: copy.deepcopy(state)
        x, y = seller_grid(lines, 2306, 1918, frame.image)[0]
        hub._auction_scan = {"fingerprint": ("cra", 0, 1, 10, 2, ((9, 42, 20),)), "positions": {42: (x / 2, y / 2)}}
        actions = []
        async def execute(action):
            actions.append(action)
            if action["kind"] == "key" and action["key"] == "enter":
                state["market"]["listings"].append({"uid": len(state["market"]["listings"]) + 100, "gid": 42, "quantity": 10, "price": 99})
                item["quantity"] -= 10
            return True
        hub._execute_profile_action = execute
        await hub.run_auction_sales()
        assert [action["kind"] for action in actions] == ["type", "key", "key"]
        assert [action.get("text") for action in actions if action["kind"] == "type"] == ["99"]
        assert len(hub._auction_status["sold"]) == 2
    asyncio.run(exercise())


def test_sale_handles_verified_price_confirmation(tmp_path):
    import asyncio
    import copy
    from types import SimpleNamespace
    from dofus_brain.server import Hub

    async def exercise():
        hub = object.__new__(Hub)
        hub._active_profile_id = "cra"
        hub.account_manager = SimpleNamespace(active_account_id=0)
        hub._profile_processes = {"cra": SimpleNamespace(pid=1)}
        hub._network_status = {"state": "listening"}
        hub._agent_goals = {}
        hub._require_live_native_ui = lambda: None
        hub._allowed_ocr_image = lambda frame: frame.image
        frame = SimpleNamespace(image=auction_frame(), scale=2)
        base_lines = [OcrLine("Inventaire", (1842, 496, 1981, 520)), OcrLine("Filtrer les ventes possibles", (1732, 632, 1994, 652))]
        modal_lines = [OcrLine("Confirmer la mise en vente", (960, 798, 1339, 820)),
                       OcrLine("Wheat", (960, 872, 1050, 896)), OcrLine("X 10", (1330, 872, 1380, 896)),
                       OcrLine("Prix total", (896, 978, 1020, 998)), OcrLine("99", (1320, 978, 1400, 998)),
                       OcrLine("VALIDER", (1228, 1140, 1306, 1155))]
        actions = []
        hub.agent = SimpleNamespace(ctl=SimpleNamespace(capture_for_pid=lambda pid: frame),
            perceiver=SimpleNamespace(ocr=SimpleNamespace(recognize=lambda image: modal_lines if actions else base_lines)))
        item = {"uid": 9, "gid": 42, "name": "Wheat", "quantity": 10, "weight": 1, "position": 63, "category_id": 2, "type_id": 10}
        state = {"map_id": 10, "character": {"entity_id": 1}, "fight": {"active": False},
                 "inventory": {"observed": True, "objects": [item]},
                 "market": {"open": True, "session_offset": 2, "selected_gid": 42, "slots_max": 1,
                            "allowed_types": [10], "listings": [], "prices": {"42": {"offset": 200, "minimum_prices": [0, 100, 0]}}}}
        hub._selected_result = lambda: copy.deepcopy(state)
        x, y = seller_grid(base_lines, 2306, 1918, frame.image)[0]
        hub._auction_scan = {"fingerprint": ("cra", 0, 1, 10, 2, ((9, 42, 10),)), "positions": {42: (x / 2, y / 2)}}
        async def execute(action):
            actions.append(action)
            if action.get("reason") == "confirm verified auction listing":
                state["market"]["listings"].append({"uid": 100, "gid": 42, "quantity": 10, "price": 99})
                item["quantity"] = 0
            return True
        hub._execute_profile_action = execute
        await hub.run_auction_sales()
        assert [a["kind"] for a in actions] == ["type", "key", "click"]
        assert len(hub._auction_status["sold"]) == 1
    asyncio.run(exercise())
def test_auction_purchase_checks_exact_single_item_and_cumulative_budget():
    from types import SimpleNamespace
    from dofus_brain.world.auction_purchase import (purchase_confirmation, search_result_point, visible_wallet,
                                                     within_purchase_budget)

    def line(text, x, y, width=50):
        return SimpleNamespace(text=text, box=(x, y, x + width, y + 10))

    lines = [line("Annuler", 460, 490), line("Confirmer", 570, 490),
             line("Baguette Rikiki", 451, 430, 100), line("x1", 627, 430, 18),
             line("Prix unitaire", 425, 460, 74), line("2 272 K", 615, 460, 33)]
    assert purchase_confirmation(lines, "Baguette Rikiki") == (2272, (595, 495))
    assert search_result_point([line("Baguette Rikiki", 220, 190),
                                line("Nom", 430, 200),
                                line("Baguette Rikiki", 426, 225)], "Baguette Rikiki") == (451, 230)
    truncated = line("Planche Contrepl...", 426, 225)
    assert search_result_point([line("Nom", 430, 200), truncated], "Planche Contreplaquée") == (451, 230)
    with pytest.raises(ValueError, match="no unique auction search result"):
        search_result_point([line("Nom", 430, 200), truncated, line("Planche Contrep…", 426, 255)],
                            "Planche Contreplaquée")
    with pytest.raises(ValueError, match="exact item, quantity"):
        purchase_confirmation([*lines[:2], truncated, *lines[3:]], "Planche Contreplaquée")
    assert visible_wallet([line("Inventaire", 826, 231), line("197 992 K", 940, 704)], 1082, 900) == 197992
    assert within_purchase_budget(2272, 197992, 197992, 0)
    assert not within_purchase_budget(2000, 100000, 90000, 8000)
    assert not within_purchase_budget(9000, 100000, 90000, 0)
    lines[3] = line("x10", 627, 430, 18)
    with pytest.raises(ValueError, match="exact item, quantity"):
        purchase_confirmation(lines, "Baguette Rikiki")
    lines[4] = line("Prix total", 425, 460, 74)
    assert purchase_confirmation(lines, "Baguette Rikiki", 10) == (2272, (595, 495))


def test_quest_procurement_routes_each_item_category_to_its_matching_auction():
    import asyncio
    from types import SimpleNamespace
    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    hub = object.__new__(Hub)
    dispatched = []
    hub.execute_agent_intent = lambda action, args, reason: dispatched.append((action, args)) or {"sent": True}
    hub._remember_goal_route = lambda *_args: None
    catalog = {15: {"name": "Brew", "category_id": 1}, 18: {"name": "Ore", "category_id": 2}}
    hub._game_data = SimpleNamespace(item_info=catalog.__getitem__)
    snapshot = {"map_id": 42, "inventory": {"observed": True}}
    run = AgentGoalRun(0, "Deliver the materials", job_kind="questing")
    scope = {"quest_id": 90, "step_id": 91}
    assert asyncio.run(hub._advance_quest_resource_purchase(
        run, snapshot, [{"item_id": 15, "missing": 1}], scope))
    assert run.job_spec["quest_resource_purchase"]["map_id"] == 191102976
    assert asyncio.run(hub._advance_quest_resource_purchase(
        run, snapshot, [{"item_id": 18, "missing": 2}], scope))
    assert run.job_spec["quest_resource_purchase"]["map_id"] == 191104004
    assert dispatched == [("navigate_to_map", {"map_id": 191102976}), ("navigate_to_map", {"map_id": 191104004})]


def test_auction_purchase_verifies_a_wrapped_name_beside_the_lot_count():
    from dofus_brain.world.auction_purchase import purchase_confirmation

    lines = [
        OcrLine("Acheter", (510, 386, 566, 397)),
        OcrLine("Minuscule Extrait de", (454, 412, 569, 422)),
        OcrLine("Maturité", (454, 425, 504, 435)),
        OcrLine("x10", (622, 418, 642, 428)),
        OcrLine("Prix unitaire", (424, 448, 490, 458)),
        OcrLine("1 880 K", (611, 448, 654, 458)),
        OcrLine("Prix total", (424, 465, 480, 475)),
        OcrLine("18 800 K", (606, 465, 654, 475)),
        OcrLine("Annuler", (465, 498, 507, 508)),
        OcrLine("Confirmer", (570, 498, 622, 508)),
    ]
    assert purchase_confirmation(lines, "Minuscule Extrait de Maturité", 10) == (18800, (596, 503))
    with pytest.raises(ValueError, match="exact item"):
        purchase_confirmation(lines, "Minuscule Extrait de perte de Sérénité", 10)


def test_quest_procurement_avoids_astrub_for_items_over_the_market_cap():
    from dofus_brain.world.auction_purchase import quest_auction_board

    item = {"category_id": 1, "level": 140}
    assert quest_auction_board(item, "Île d'Otomaï") == (154641, 515297, 315)
    assert quest_auction_board(item, "Astrub") == (212600839, None, 315)


def test_quest_procurement_reads_purchase_baseline_from_the_live_bag():
    import asyncio
    from types import SimpleNamespace

    from dofus_brain.server import Hub
    from dofus_brain.world.goal_runner import AgentGoalRun

    hub = object.__new__(Hub)
    hub._game_data = SimpleNamespace(item_info=lambda gid: {"name": "Key", "level": 1, "type_id": 84, "category_id": 2})
    result = {"map_id": 191104004, "inventory": {"observed": True, "objects": [{"gid": 17, "quantity": 3}]},
              "market": {"house_open": True, "mode": "buy", "allowed_types": [84]}}
    queued = []

    def queue(action, operation, reason, expected):
        queued.append((action, expected))
        operation.close()

    hub._queue_native_ui_action = queue
    run = AgentGoalRun(0, "Enter dungeon", job_kind="questing")
    assert asyncio.run(hub._advance_quest_resource_purchase(
        run, result, [{"item_id": 17, "missing": 1}], {"quest_id": 1, "step_id": 2}))
    assert run.job_spec["quest_resource_purchase"]["stock_before"] == 3
    assert queued == [("auction_buy_item", {"purchase_item_id": 17, "purchase_target_quantity": 4})]


def test_quest_procurement_prefers_a_specialty_market_to_an_item_category():
    from dofus_brain.world.auction_purchase import quest_auction_board

    assert quest_auction_board({"type_id": 326, "category_id": 2, "level": 5}, "Île d'Otomaï") == (73532928, None, 319)
    assert quest_auction_board({"type_id": 95, "category_id": 2, "level": 1}, "Île d'Otomaï") == (155155, 515298, 313)


def test_rune_procurement_uses_reachable_installed_specialty_market():
    from types import SimpleNamespace

    from dofus_brain.server import Hub

    hub = object.__new__(Hub)
    tables = {"interactives": {318: {"nameId": 11}},
              "hints": {1: {"nameId": 11, "realMapId": 0, "mapId": 101},
                        2: {"nameId": 11, "realMapId": 202, "mapId": 102},
                        3: {"nameId": 12, "realMapId": 0, "mapId": 103}}}
    hub._game_data = SimpleNamespace(_table=tables.__getitem__,
                                     _texts=lambda: {11: "Hôtel de vente des runes", 12: "Hôtel de vente des ressources"})
    hub.world_route_payload = lambda mid, result: {"found": True, "hops": mid,
                                                   "execution": {"ready": mid == 202}}
    assert hub._rune_auction_board({"map_id": 100}) == (202, None, 318)


def test_missing_delivery_marker_uses_the_delivery_npc_area_even_after_leaving_it():
    from types import SimpleNamespace

    from dofus_brain.server import Hub
    from dofus_brain.world.auction_purchase import quest_auction_board

    hub = object.__new__(Hub)
    positions = {100: {"sub_area_id": 1}, 101: {"sub_area_id": 2}, 200: {"sub_area_id": 3}}
    areas = {1: "Île d'Otomaï", 2: "Île d'Otomaï", 3: "Astrub"}
    sightings = {60: [{"map_id": 100}, {"map_id": 101}], 61: [{"map_id": 200}]}
    hub._map_assets = SimpleNamespace(position=positions.get)
    hub._game_data = SimpleNamespace(subarea_info=lambda n: {"area_name": areas[n]})
    hub._map_observation_store = SimpleNamespace(npc_locations=lambda n: sightings.get(n, []))
    result = {"map_position": {"area_name": "Sufokia"}}
    item = {"category_id": 2, "level": 1}
    for npc_id, expected in ((60, 155155), (61, 191104004)):
        area = hub._quest_purchase_delivery_area({"map_id": 0, "npc_id": npc_id}, result)
        assert quest_auction_board(item, area)[0] == expected


def test_auction_search_uses_item_level_to_find_exact_row_beneath_duplicate_names():
    from dofus_brain.world.auction_purchase import search_result_point

    lines = [OcrLine("Nom", (351, 162, 376, 172)),
             OcrLine("Niveau", (460, 161, 496, 172)),
             OcrLine("Chanvre", (641, 179, 686, 192)),  # Hover tooltip outside the result columns.
             OcrLine("Chanvre", (353, 184, 392, 194)),
             OcrLine("140", (468, 189, 488, 200)),
             OcrLine("Chanvre", (354, 217, 392, 228)),  # First line of a different resource.
             OcrLine("70", (469, 227, 484, 238))]
    assert search_result_point(lines, "Chanvre", level=140) == (372.5, 189.0)
    with pytest.raises(ValueError, match="no unique auction search result"):
        search_result_point(lines, "Chanvre", level=100)


def test_auction_listing_title_recheck_keeps_exact_identity():
    from dofus_brain.world.auction_purchase import (
        UnverifiedListingTitle, cheapest_listing_quote, listing_title_bounds,
    )

    name = "Clef de l'Arche d'Otomaï"
    lines = [
        OcrLine(name, (901, 409, 1143, 433), 1.0),  # Search field, outside the listing.
        OcrLine(name + "l", (241, 935, 550, 962), 0.5),
        OcrLine("Niv. 70 • Clef", (241, 969, 396, 993), 1.0),
        OcrLine("Lot -", (204, 1106, 268, 1130), 1.0),
        OcrLine("Prix", (486, 1106, 533, 1130), 1.0),
        OcrLine("1", (231, 1154, 242, 1176), 1.0),
        OcrLine("1 341", (483, 1154, 535, 1176), 1.0),
        OcrLine("Acheter", (568, 1154, 635, 1176), 1.0),
    ]
    assert listing_title_bounds(lines, 2306, 1918) == (217, 897, 1056, 969)
    with pytest.raises(UnverifiedListingTitle):
        cheapest_listing_quote(lines, name, resource=True)
    title = [OcrLine(name, (23, 38, 332, 64), 1.0)]
    assert cheapest_listing_quote(lines, name, resource=True, title_lines=title) == (
        (601.5, 1165.0), 1, 1341,
    )
    clipped = [OcrLine("Clef de l'Arche d'...", (23, 38, 200, 64), 1.0)]
    with pytest.raises(UnverifiedListingTitle):
        cheapest_listing_quote(lines, name, resource=True, title_lines=clipped)
    assert cheapest_listing_quote(lines, name, resource=True, title_lines=clipped, confirmed_item=True) == (
        (601.5, 1165.0), 1, 1341,
    )
    with pytest.raises(UnverifiedListingTitle):
        cheapest_listing_quote(lines, "Clef du Donjon des Tofus", resource=True, title_lines=title)
