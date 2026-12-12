"""Generate local Markdown leveling checklists for standard Dofus professions."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from time import monotonic

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from dofus_brain.world.map_data import GameDataProvider
from dofus_brain.world.profession_guide import GuideCatalog, ProfessionGuide, workbook_preferences
from dofus_brain.world.profession_guide_bank import bank_guide, choose_workshop_order


def read_live_market():
    """Use the dashboard's initial observation without sending game commands."""
    with connect("ws://127.0.0.1:8765/ws", open_timeout=3, max_size=32 * 1024**2) as socket:
        deadline = monotonic() + 5
        while monotonic() < deadline:
            message = json.loads(socket.recv(timeout=max(0, deadline - monotonic())))
            if message.get("type") == "network.scan.status":
                result = message["payload"].get("result") or {}
                return result.get("market") or {}
    raise TimeoutError("No market observation from the local agent")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=int, default=200)
    parser.add_argument("--band", type=int, default=20)
    parser.add_argument("--include-eleveur", action="store_true", help="Include the Éleveur crafting path")
    parser.add_argument("--bank-pods", type=int, default=1000, help="Available pods at the start of the guide after clearing the bag")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workbook", type=Path, help="Gardoth's Métier de craft XLSX export")
    parser.add_argument("--levels", type=Path, help="JSON mapping job IDs to current levels")
    parser.add_argument("--stock", type=Path, help="JSON mapping item IDs to available quantities")
    market_options = parser.add_mutually_exclusive_group()
    market_options.add_argument("--market", type=Path, help="JSON HDV snapshot with arbitrage_quotes by item ID")
    market_options.add_argument("--live-market", action="store_true", help="Use quotes already observed by the running local agent")
    parser.add_argument("--data-dir", type=Path, help="Installed Dofus Content/Data directory")
    parser.add_argument("--i18n", type=Path, help="Installed Dofus Content/I18n/fr.bin")
    args = parser.parse_args()
    if not 1 <= args.target <= 200 or not 1 <= args.band <= 200:
        parser.error("--target and --band must be between 1 and 200")
    if args.bank_pods < 1:
        parser.error("--bank-pods must be positive")

    def counts(path, minimum, maximum):
        if path is None:
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or any(not gid.isdecimal() or int(gid) <= 0 or type(value) is not int
                                              or not minimum <= value <= maximum for gid, value in raw.items()):
            parser.error(f"Invalid item/job counts in {path}")
        return {int(gid): value for gid, value in raw.items()}

    data = GameDataProvider(args.data_dir, args.i18n)
    catalog = GuideCatalog(data)
    if not catalog.jobs or not catalog.recipes or not catalog.subareas or not data._texts():
        parser.error("Could not read the installed Dofus catalog and French localization. Set --data-dir and --i18n.")
    levels = counts(args.levels, 1, 200)
    if unknown := levels.keys() - catalog.jobs.keys():
        parser.error(f"Unknown standard profession IDs: {sorted(unknown)}")
    stock = counts(args.stock, 0, 2**31 - 1)
    market = json.loads(args.market.read_text(encoding="utf-8")) if args.market else {}
    if args.live_market:
        try:
            market = read_live_market()
        except (OSError, WebSocketException) as exc:
            parser.error(f"Could not read the local agent market: {exc}")
    quotes = market.get("market", market).get("arbitrage_quotes", {}) or {}
    preferences, unmatched = workbook_preferences(args.workbook, catalog) if args.workbook else ({}, [])
    plan = ProfessionGuide(catalog, preferences=preferences, levels=levels, inventory=stock, quotes=quotes,
                           include_breeder=args.include_eleveur)
    bands = plan.build(args.target, args.band)
    for band in bands:
        band["ordered_steps"] = choose_workshop_order(plan, band, args.bank_pods)
    args.output.mkdir(parents=True, exist_ok=True)
    summary = [f"# Métiers jusqu’au niveau {args.target}\n",
               f"{len(plan.xp)} métiers. " + ("Éleveur inclus.\n" if args.include_eleveur else "Éleveur se planifie à part.\n"),
               "Zones regroupées par disponibilité. Les crafts sont calculés sans bonus d’XP. "
               "Les étapes de récolte et de forgemagie se terminent au niveau observé en jeu. "
               "Les prix HDV utilisent les prix minimums relevés par lot, avec quantité disponible à vérifier.\n"]
    for index, band in enumerate(bands):
        stem = f"{band['start']:03d}-{band['end']:03d}"
        filename = f"{stem}.md"
        bank_filename = f"{stem}-banque.md"
        ordered_steps = band["ordered_steps"]
        lines = plan.render(band, bank_filename, ordered_steps=ordered_steps)
        (args.output / filename).write_text("\n".join(lines) + "\n", encoding="utf-8")
        bank_lines = [f"[Ressources et progression]({filename})\n",
                      *bank_guide(plan, band, bands[index + 1:], args.bank_pods, ordered_steps=ordered_steps)]
        (args.output / bank_filename).write_text("\n".join(bank_lines) + "\n", encoding="utf-8")
        summary.append(f"- [{band['start']} → {band['end']}]({filename}) · [banque et ateliers]({bank_filename})")
    if not bands:
        summary.append("Tous les objectifs sont déjà atteints.")
    summary.append("\n## Sources\n")
    summary.append("- Recettes, ratios d’XP, zones et butins du client Dofus installé.")
    summary.append("- [Calcul d’XP de fabrication et seuils cumulés](https://github.com/Qazare/dofus-craft).")
    if args.workbook:
        distinct = {gid for values in preferences.values() for gid in values}
        summary.append(f"- [Guide de Gardoth](https://ganymede-app.com/guides/187) · {len(distinct)} recettes "
                       f"rapprochées du catalogue actuel. Les quantités sont recalculées.")
        if unmatched:
            summary.append(f"- {len(unmatched)} noms historiques écartés car absents du catalogue ou ambigus.")
    if args.market:
        summary.append(f"- Prix importés depuis `{args.market.name}` · {len(quotes)} objets cotés dans l’instantané.")
    elif args.live_market:
        observed = datetime.now(timezone.utc).isoformat(timespec="minutes")
        summary.append(f"- Instantané HDV de l’agent lu à {observed} · {len(quotes)} objets cotés.")
    else:
        summary.append("- Aucun instantané HDV fourni. Les prix sont à relever en jeu.")
    (args.output / "README.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
    print(f"{len(bands)} paliers · {len(plan.xp)} métiers · {args.output / 'README.md'}")


if __name__ == "__main__":
    main()
