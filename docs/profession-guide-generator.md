# Local profession guide generator

The generated level 1–200 guide contains one French checklist per 20-level band for 19 standard professions. Éleveur is opt-in via `--include-eleveur`. Run the generator from the repo root with the project's Python environment and installed Dofus data.

```sh
.venv/bin/python brain/scripts/profession_guide.py \
  --target 200 --band 20 --output docs/profession-guides
```

Pass `--workbook /path/to/metier-de-craft.xlsx` to reproduce the recipe preferences in the generated guide. Download the workbook linked in step 1 of [Gardoth’s Ganymède guide](https://ganymede-app.com/guides/187?page=1&stepsPerPage=1). The workbook’s older recipe names are matched to the installed catalog by profession. Quantities and ingredients come from the installed game data and XP model.

To resume from your character, pass `--levels` and `--stock` with JSON files keyed by job and item ID, respectively. For example, `{"28": 35}` starts Paysan at level 35 and `{"289": 120}` credits 120 units of Blé. Omitted jobs start at level 1. Input levels are treated as the beginning of that level. Use `--data-dir` and `--i18n` if Dofus is installed outside the default macOS path.

For auction-house estimates, pass `--live-market` to read quotes already observed by the running local agent, or pass `--market` with a saved snapshot from the same server. For example, `{"arbitrage_quotes":{"289":{"lot_sizes":[1,10,100],"minimum_prices":[20,150,1250]}}}` gives the whole-lot quotes for Blé. The guide leaves unobserved prices open and treats available lots as a separate in-game check. The command only reads the local observation.

Start with the HDV list and the zones available at the beginning of a band. Follow the workshop and level-unlock steps in order. Crafts share a workshop visit where their ingredients and profession levels permit it. Within a visit, repeated recipes become one batch when the ingredient order and ending XP are preserved. Each batch shows its estimated profession level before and after. Store the outputs for later recipes. Gathering and forgemagie use level checkpoints because the exact harvest yield and rune consumption vary. When enabled, Éleveur uses the catalog’s crafting path. Recipe choice is a heuristic based on material availability, shared stock and workbook suggestions. The zone order groups shared sources using catalog densities and drop rates. Within each unlock stage, farming stops run from the lowest available monster grades upward. The first band starts with the level-1 Incarnam fights, then schedules the Astrub Piou stop after Chasseur 10. Check live pack sizes and availability in game.

Each band links to a bank worksheet. Clear bankable items before the first withdrawal. `--bank-pods` is the available capacity after clearing the bag at the start of the guide, with any equipment, hunting weapon and consumables already accounted for. The sample starts at 1,000 available pods. The bank plan adds capacity as métier levels increase using the installed client’s carry-weight formula. The generator compares workshop orders at the selected capacity and favors fewer withdrawals. With the provided 1–20 recipes and 1,000 starting pods, finish the broth in Incarnam, then make three bank-funded crafting trips after harvesting. A workshop trip withdraws the net inputs for its ordered crafts, reuses intermediate outputs in the bag, and lists what to deposit for future recipes. Deposits marked surplus can include gear useful for the manual forgemagie checkpoint. Keep the chosen pieces before selling or breaking gear.
