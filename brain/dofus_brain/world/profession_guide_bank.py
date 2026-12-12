"""Pack ordered guide crafts into bank withdrawals within a free-pods budget."""
from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise

from .craft_queue import recipe_ingredients
from .profession_guide import INCARNAM_BROTH, XP_THRESHOLDS, craft_xp, job_level, workshop_steps


def profession_pods(earned_levels):
    """The installed client's profession carry-weight formula, Lua formula 46."""
    full_tiers, remainder = divmod(earned_levels, 200)
    return 200 * sum(max(1, 12 - tier) for tier in range(full_tiers)) + remainder * max(1, 12 - full_tiers)


@dataclass
class WorkshopTrip:
    withdrawal: Counter = field(default_factory=Counter)
    bag: Counter = field(default_factory=Counter)
    actions: list = field(default_factory=list)
    load: int = 0
    peak: int = 0
    start_capacity: int = 0
    headroom: int = 0
    end_step: int = 0
    remaining_crafts: int = 0

    def add(self, recipe, ingredients, quantity, step, remaining, weight, capacity, levels, *, after_capacity=None):
        needed = Counter({gid: amount * quantity for gid, amount in ingredients.items()})
        extra = needed - self.bag
        added = sum(count * weight(gid) for gid, count in extra.items())
        spent = sum(count * weight(gid) for gid, count in needed.items())
        gid = recipe["result_id"]
        final = self.load + added - spent + quantity * weight(gid)
        if after_capacity is None:
            after_capacity = capacity
        # Any extra ingredient is withdrawn at departure, so it increases every earlier load.
        previous_headroom = self.headroom if self.actions else capacity
        headroom = min(previous_headroom - added, after_capacity - final)
        if headroom < 0:
            return False
        if not self.actions:
            self.start_capacity = capacity
        self.headroom = headroom
        self.withdrawal.update(extra)
        self.bag.update(extra)
        self.bag.subtract(needed)
        self.bag[gid] += quantity
        before, after = levels
        if self.actions and self.actions[-1][0] == recipe:
            self.actions[-1][1] += quantity
            self.actions[-1][3] = after
        else:
            self.actions.append([recipe, quantity, before, after])
        self.load, self.peak = final, max(self.peak + added, final)
        self.end_step, self.remaining_crafts = step, remaining
        return True


def bank_guide(guide, band, later_bands, capacity, *, ordered_steps=None):
    catalog = guide.catalog

    def weight(gid):
        return item_weight(catalog, gid)

    def list_items(counts, *, heavy_first=False):
        def order(gid):
            pods = counts[gid] * (weight(gid) or 0) if heavy_first else 0
            return -pods, catalog.name(gid).casefold()

        return ", ".join(f"{counts[gid]:,} × {catalog.name(gid)}" for gid in sorted(+counts, key=order))

    groups, _ = guide.acquisition_groups(band)
    steps = ordered_steps if ordered_steps is not None else workshop_steps(band["steps"], groups, band["starting_xp"])
    future = Counter()
    future_after = {}
    for upcoming in reversed([band, *later_bands]):
        if upcoming is band:
            ordered = steps
        else:
            ordered = upcoming.get("ordered_steps")
            if ordered is None:
                upcoming_groups, _ = guide.acquisition_groups(upcoming)
                ordered = workshop_steps(upcoming["steps"], upcoming_groups, upcoming["starting_xp"])
        for index in reversed(range(len(ordered))):
            recipe, count, *_ = ordered[index]
            if recipe.get("gather_training"):
                continue
            if upcoming is band:
                future_after[index] = future.copy()
            gid = recipe["result_id"]
            future[gid] = max(0, future[gid] - count)
            future.update({item: amount * count for item, amount in recipe_ingredients(recipe).items()})

    def trip_lines(trip, number, carried, keep, *, incarnam=False):
        needed = future_after[trip.end_step].copy()
        recipe = steps[trip.end_step][0]
        if trip.remaining_crafts:
            needed[recipe["result_id"]] = max(0, needed[recipe["result_id"]] - trip.remaining_crafts)
            needed.update({gid: qty * trip.remaining_crafts for gid, qty in recipe_ingredients(recipe).items()})
        unload = trip.bag - keep
        reserved = unload & needed
        surplus = unload - reserved
        if incarnam:
            yield "### Atelier des chasseurs d’Incarnam `[-1,-2]`\n"
            yield f"- [ ] Garder en sac {list_items(trip.withdrawal)} des combats d’Incarnam."
        else:
            yield (f"### Tournée {number} · {trip.peak:,} pods transportés au maximum "
                   f"· {trip.start_capacity:,} disponibles au départ\n")
        if carried:
            yield f"- [ ] **Déjà en sac** · {list_items(carried)}."
        if (withdrawal := trip.withdrawal - carried) and not incarnam:
            yield f"- [ ] **Banque** · retirer {list_items(withdrawal, heavy_first=True)}."
        for recipe, count, before, after in trip.actions:
            job = catalog.jobs[recipe["job_id"]]
            yield f"- [ ] **{job} {before} → {after}** · fabriquer {count:,} × {catalog.name(recipe['result_id'])}."
        if keep:
            yield f"- [ ] **Garder en sac pour la prochaine tournée** · {list_items(keep)}."
        if reserved:
            yield f"- [ ] **Réserver en banque pour les recettes suivantes** · {list_items(reserved)}."
        if surplus:
            location = " à l’arrivée à la banque d’Astrub" if incarnam else ""
            yield f"- [ ] **Déposer à part{location}** · {list_items(surplus, heavy_first=True)}."
        yield ""

    yield f"# Banque et ateliers · {band['start']} → {band['end']}\n"
    yield (f"Simulation avec **{capacity:,} pods disponibles après vidage au départ du guide**, "
           "arme de chasse et consommables utiles déjà comptés. Vider les objets bancables avant le premier retrait "
           "et déposer le butin et les récoltes au retour de chaque sortie. "
           "Les tournées suivantes profitent des pods gagnés en montant les métiers.\n")
    yield ("Une tournée emporte les ingrédients nets de ses recettes et réutilise sur place les pièces qu’elle vient de fabriquer. "
           "Suivre l’ordre des ateliers et vérifier chaque dépôt avant la tournée suivante. "
           "Mettre de côté une pièce par équipement choisi pour la forgemagie avant de vendre ou de briser le surplus.\n")
    events = pack_workshop_trips(guide, band, groups, steps, capacity)
    initial_incarnam = Counter()
    for zone, materials in groups.get(0, []):
        if catalog.zone_name(zone).startswith("Incarnam / "):
            for _, gid, amount in materials:
                initial_incarnam[gid] += amount
    carried = Counter()
    number = 0
    first_workshop = True
    for index, event in enumerate(events):
        if isinstance(event, str):
            yield event
            continue
        incarnam = (first_workshop and band["end"] <= 20 and event.withdrawal <= initial_incarnam
                    and all(recipe["result_id"] == INCARNAM_BROTH for recipe, *_ in event.actions))
        first_workshop = False
        if not incarnam:
            number += 1
        following = events[index + 1] if index + 1 < len(events) else None
        keep = event.bag & following.withdrawal if isinstance(following, WorkshopTrip) else Counter()
        yield from trip_lines(event, number, carried, keep, incarnam=incarnam)
        carried = keep


def item_weight(catalog, gid):
    value = catalog.items.get(gid, {}).get("realWeight")
    return value if type(value) is int and value >= 0 else None


def pack_workshop_trips(guide, band, groups, steps, capacity):
    catalog = guide.catalog

    def weight(gid):
        return item_weight(catalog, gid)

    events = []
    trip = WorkshopTrip()
    xp = band["starting_xp"].copy()
    earned = sum(job_level(value) - 1 for value in xp.values())
    existing_bonus = profession_pods(guide.initial_job_levels + guide.other_job_levels)

    def available():
        return capacity + profession_pods(earned + guide.other_job_levels) - existing_bonus

    def advance(recipe):
        nonlocal earned
        job = recipe["job_id"]
        before = job_level(xp[job])
        xp[job] += craft_xp(recipe, before)
        after = job_level(xp[job])
        earned += after - before
        return before, after

    def finish_trip():
        nonlocal trip
        if trip.actions:
            events.append(trip)
            trip = WorkshopTrip()

    for index, (recipe, count, before, after, _) in enumerate(steps):
        if index in groups and index:
            finish_trip()
            zones = ", ".join(catalog.zone_name(zone) for zone, _ in groups[index])
            events.append(f"**Avant de repartir** · compléter les ressources débloquées à {zones}.\n")
        if recipe.get("gather_training"):
            finish_trip()
            xp[recipe["job_id"]] = XP_THRESHOLDS[after - 1]
            earned += after - before
            events.append(f"**Récolte** · {catalog.jobs[recipe['job_id']]} {before} → {after} "
                          f"· {available():,} pods disponibles après vidage.\n")
            continue
        ingredients = recipe_ingredients(recipe)
        gid = recipe["result_id"]
        weights = [weight(item) for item in {*ingredients, gid}]
        if any(value is None for value in weights) or sum(qty * (weight(item) or 0) for item, qty in ingredients.items()) > available():
            finish_trip()
            for _ in range(count):
                advance(recipe)
            job = catalog.jobs[recipe["job_id"]]
            events.append(f"**{job} {before} → {after}** · {count:,} × {catalog.name(gid)} à traiter avant la tournée suivante. "
                          "Vérifier le poids des ingrédients et libérer assez de pods pour un craft.\n")
            continue
        for remaining in reversed(range(count)):
            before_capacity = available()
            levels = advance(recipe)
            after_capacity = available()
            if trip.add(recipe, ingredients, 1, index, remaining, weight, before_capacity, levels,
                        after_capacity=after_capacity):
                continue
            finish_trip()
            if not trip.add(recipe, ingredients, 1, index, remaining, weight, before_capacity, levels,
                            after_capacity=after_capacity):
                for _ in range(remaining):
                    advance(recipe)
                job = catalog.jobs[recipe["job_id"]]
                events.append(f"**{job} {levels[0]} → {after}** · libérer assez de pods pour les {remaining + 1:,} "
                              f"× {catalog.name(gid)} avant de reprendre.\n")
                break
    finish_trip()
    return events


def choose_workshop_order(guide, band, capacity):
    """Compare valid workshop orders, favoring fewer packable bank trips."""
    groups, _ = guide.acquisition_groups(band)
    starting_xp = band["starting_xp"]
    weights, levels = Counter(), Counter()
    for recipe, count, before, after, _ in band["steps"]:
        if recipe.get("gather_training"):
            continue
        job = recipe["job_id"]
        weights[job] += sum(amount * count * (item_weight(guide.catalog, gid) or 0)
                            for gid, amount in recipe_ingredients(recipe).items())
        levels[job] += after - before

    def score(steps):
        events = pack_workshop_trips(guide, band, groups, steps, capacity)
        trips = [event for event in events if isinstance(event, WorkshopTrip)]
        jobs = [recipe["job_id"] for trip in trips for recipe, *_ in trip.actions]
        return (sum(isinstance(event, str) and "libérer assez de pods" in event for event in events),
                len(trips), sum(left != right for left, right in pairwise(jobs)))

    light_first = sorted(weights, key=lambda job: (weights[job], job))
    fast_levels = sorted(weights, key=lambda job: (weights[job] / max(1, levels[job]), job))
    candidates = [workshop_steps(band["steps"], groups, starting_xp)]
    for order in (light_first, fast_levels):
        priority = {job: index for index, job in enumerate(order)}
        candidates.append(workshop_steps(band["steps"], groups, starting_xp, job_priority=priority))
    return min(candidates, key=score)
