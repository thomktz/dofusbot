"""Build offline, cross-profession leveling checklists from the local game catalog."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict, deque
from functools import cache
from itertools import groupby
from math import ceil, floor
import re
from xml.etree import ElementTree
from zipfile import ZipFile

from ..textnorm import norm
from .craft_queue import recipe_ingredients

XP_THRESHOLDS = [10 * level * (level - 1) for level in range(1, 202)]
SPECIAL_JOBS = {1, 75, 78}  # Base and Temporis professions
MIN_FARM_RATE = 5
BREEDER_JOB = 79
INCARNAM_BROTH = 16670


def job_level(xp):
    return min(200, bisect_right(XP_THRESHOLDS, xp))


def craft_xp(recipe, level):
    gap = level - recipe["level"]
    if not 0 <= gap < 100:
        return 0
    return floor(20 * recipe["level"] * recipe["xp_ratio"] / 100 / (1 + gap**1.1 / 10))


def workbook_preferences(path, catalog):
    """Use Gardoth's named outputs as preferences and resolve them to current recipe IDs."""
    recipes = defaultdict(list)
    for recipe in catalog.recipes.values():
        if recipe["name"]:
            recipes[recipe["job_id"], norm(recipe["name"])].append(recipe["result_id"])
    jobs = {norm(name): job for job, name in catalog.jobs.items()}
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    preferences = defaultdict(set)
    unmatched = []
    with ZipFile(path) as book:
        def read_xml(name):
            return ElementTree.fromstring(book.read(f"xl/{name}.xml"))

        strings = ["".join(node.text or "" for node in entry.iter(namespace + "t"))
                   for entry in read_xml("sharedStrings")]
        for index, sheet in enumerate(read_xml("workbook").find(namespace + "sheets"), 1):
            job = jobs.get(norm(sheet.attrib["name"].split()[0]))
            if job is None:
                continue
            bounds = None
            for row in read_xml(f"worksheets/sheet{index}").iter(namespace + "row"):
                cells = {cell.attrib["r"].rstrip("0123456789"): strings[int(cell.findtext(namespace + "v"))]
                         for cell in row if cell.get("t") == "s" and cell.findtext(namespace + "v") is not None}
                if match := re.fullmatch(r"\s*(\d+)\s*(?:-|à)\s*(\d+)\s*", cells.get("A", "")):
                    bounds = tuple(map(int, match.groups()))
                output = re.match(r"\s*\d+\s*x\s*([^\n]+)", cells.get("B", ""), re.I)
                if not bounds or not output:
                    continue
                name = output[1].strip()
                matches = recipes.get((job, norm(name)), ())
                if len(matches) == 1:
                    for level in range(max(1, bounds[0]), min(200, bounds[1])):
                        preferences[job, level].add(matches[0])
                else:
                    unmatched.append(f"{catalog.jobs[job]} / {name}")
    return preferences, sorted(set(unmatched))


def lot_estimate(quantity, quote):
    """Estimate the cheapest covering basket using observed minimum whole-lot prices."""
    lots = sorted((size, price) for size, price in zip(quote.get("lot_sizes", ()), quote.get("minimum_prices", ()))
                  if type(size) is int and size in (1, 10, 100, 1000) and type(price) is int and price > 0)
    if not lots:
        return None
    limit = quantity + lots[-1][0]
    costs = [float("inf")] * limit
    choice = [0] * limit
    costs[0] = 0
    for count in range(1, limit):
        for size, price in lots:
            if size <= count and costs[count - size] + price < costs[count]:
                costs[count] = costs[count - size] + price
                choice[count] = size
    count = min(range(quantity, limit), key=lambda amount: (costs[amount], amount))
    cost, basket = costs[count], Counter()
    while count:
        size = choice[count]
        basket[size] += 1
        count -= size
    return int(cost), basket


def workshop_steps(steps, acquisition_steps, starting_xp, *, job_priority=None):
    """Arrange independent crafts into workshop visits within each resource checkpoint."""
    boundaries = {0, len(steps), *acquisition_steps}
    for index, (recipe, *_) in enumerate(steps):
        if recipe.get("gather_training"):
            boundaries.update((index, index + 1))
    boundaries = sorted(boundaries)
    xp = starting_xp.copy()
    result = []
    for start, end in zip(boundaries, boundaries[1:]):
        section = steps[start:end]
        if len(section) == 1 and section[0][0].get("gather_training"):
            recipe, _, _, after, _ = section[0]
            xp[recipe["job_id"]] = XP_THRESHOLDS[after - 1]
            result.extend(section)
            continue
        for job, visit in groupby(batch_workshops(section, job_priority), key=lambda step: step[0]["job_id"]):
            ordered, xp[job] = batch_recipe_visit(list(visit), xp[job])
            result.extend(ordered)
    return result


def project_recipe_visit(steps, xp):
    result = []
    for recipe, count, _, _, dependency in steps:
        before = job_level(xp)
        if before < recipe["level"]:
            return None
        for _ in range(count):
            xp += craft_xp(recipe, job_level(xp))
        result.append((recipe, count, before, job_level(xp), dependency))
    return result, xp


def plan_recipe_batches(steps, xp, final_xp):
    """Try one batch per output using the visit's existing ingredient requirement."""
    buckets = defaultdict(list)
    recipe_order = []
    for recipe, count, before, after, dependency in steps:
        gid = recipe["result_id"]
        buckets[gid].append((recipe, count, before, after, dependency))
        if not recipe_order or gid != recipe_order[-1]:
            recipe_order.append(gid)
    if len(recipe_order) == len(buckets):
        return None

    stock = Counter()
    balance = Counter()
    for recipe, count, *_ in steps:
        for gid, amount in recipe_ingredients(recipe).items():
            balance[gid] -= amount * count
            stock[gid] = max(stock[gid], -balance[gid])
        balance[recipe["result_id"]] += count

    ordered = []
    while buckets:
        for gid, batch in buckets.items():
            recipe = batch[0][0]
            total = sum(step[1] for step in batch)
            needed = Counter({item: amount * total for item, amount in recipe_ingredients(recipe).items()})
            if all(stock[item] >= amount for item, amount in needed.items()):
                stock.subtract(needed)
                stock[gid] += total
                ordered.extend(batch)
                break
        else:
            return None
        del buckets[gid]
    projected = project_recipe_visit(ordered, xp)
    return projected if projected is not None and projected[1] == final_xp else None


def batch_recipe_visit(steps, xp):
    original, final_xp = project_recipe_visit(steps, xp)
    if result := plan_recipe_batches(steps, xp, final_xp):
        return result
    # Equal-XP recipes can often be grouped locally even if regrouping the whole visit changes XP.
    result = []
    for _, section in groupby(original, key=lambda step: (step[0]["level"], step[0]["xp_ratio"])):
        block = list(section)
        _, end_xp = project_recipe_visit(block, xp)
        grouped = plan_recipe_batches(block, xp, end_xp)
        result.extend(grouped[0] if grouped else block)
        xp = end_xp
    return result, final_xp


def batch_workshops(steps, job_priority=None):
    dependencies = [set() for _ in steps]
    production = defaultdict(deque)
    last_job_step = {}
    for index, (recipe, count, *_) in enumerate(steps):
        job = recipe["job_id"]
        if job in last_job_step:
            # The original XP simulation applies these crafts in order within this job.
            dependencies[index].add(last_job_step[job])
        last_job_step[job] = index
        for gid, amount in recipe_ingredients(recipe).items():
            needed = amount * count
            stock = production[gid]
            while needed and stock:
                producer, available = stock[0]
                dependencies[index].add(producer)
                used = min(needed, available)
                needed -= used
                if used == available:
                    stock.popleft()
                else:
                    stock[0] = producer, available - used
        production[recipe["result_id"]].append((index, count))

    dependents = defaultdict(list)
    for index, required in enumerate(dependencies):
        for dependency in required:
            dependents[dependency].append(index)
    ready = {index for index, required in enumerate(dependencies) if not required}
    active_job = None
    job_priority = job_priority or {}
    while ready:
        index = min(ready, key=lambda i: (steps[i][0]["job_id"] != active_job,
                                          job_priority.get(steps[i][0]["job_id"], 0), i))
        ready.remove(index)
        active_job = steps[index][0]["job_id"]
        yield steps[index]
        for dependent in dependents[index]:
            dependencies[dependent].remove(index)
            if not dependencies[dependent]:
                ready.add(dependent)


class GuideCatalog:
    def __init__(self, data):
        self.data = data
        self.items = data._table("items")
        self.subareas = data._table("subareas")
        self.jobs = {job: data.job_name(job) or f"Métier {job}" for job in data._table("jobs") if job not in SPECIAL_JOBS}
        recipes, self.gathering = data.profession_catalog()
        types = data._table("itemtypes")
        self.recipes = {}
        self.by_job = defaultdict(list)
        for recipe in recipes:
            gid, job = recipe["result_id"], recipe["job_id"]
            item = self.items.get(gid, {})
            # Unconditional standard-server recipes only. SC!5|ST!5 excludes Temporis.
            if (job not in self.jobs or not 1 <= recipe["level"] <= 200
                    or item.get("craftConditionalCriterion")
                    or item.get("craftFeasibleCriterion") not in (None, "", "SC!5|ST!5")):
                continue
            ratio = item.get("craftXpRatio", -1)
            if ratio < 0:
                ratio = types.get(item.get("typeId"), {}).get("craftXpRatio", -1)
            recipe = {**recipe, "xp_ratio": 100 if ratio < 0 else ratio}
            self.recipes[gid] = recipe
            self.by_job[job].append(recipe)

        self.mage_types = defaultdict(set)
        for skill in data._table("skills").values():
            if skill.get("isForgemagus"):
                self.mage_types[skill["parentJobId"]].update(skill.get("modifiableItemTypeIds", ()))
        self.harvest_zones = defaultdict(dict)
        self.habitats = defaultdict(set)
        for zone, subarea in self.subareas.items():
            if not subarea.get("mapIds"):
                continue
            for gid in subarea.get("harvestables") or ():
                self.harvest_zones[gid][zone] = 1
            for monster in subarea.get("monsters") or ():
                self.habitats[monster].add(zone)
        for gid in self.gathering:
            for entry in self.items.get(gid, {}).get("resourcesBySubarea") or ():
                values = entry.get("values", [])
                if len(values) == 2 and values[0] in self.subareas and values[1] > 0:
                    self.harvest_zones[gid][values[0]] = values[1]
        self.drops = defaultdict(dict)
        monsters = data._table("monsters")
        self.monster_levels = {}
        for monster, row in monsters.items():
            levels = [grade["level"] for grade in row.get("grades") or () if type(grade.get("level")) is int]
            if levels:
                self.monster_levels[monster] = min(levels), max(levels)
        self.rare_monsters = {row["correspondingMiniBossId"] for row in monsters.values()
                              if row.get("correspondingMiniBossId")}
        self.rare_monsters.update(monster for monster, row in monsters.items() if row.get("isBounty"))
        self.rare_monsters.update(boss for dungeon in data._table("dungeons").values()
                                  for boss in dungeon.get("bosses") or () if type(boss) is int)
        for monster, record in monsters.items():
            for key in ("drops", "globalDrops"):
                for drop in record.get(key) or ():
                    gid = drop.get("objectId")
                    if type(gid) is not int or gid <= 0:
                        continue
                    rates = drop.get("percentDropsForGrades") or ()
                    rate = rates[0] if rates else drop.get("percentDropForGrade1") or 0
                    condition = drop.get("criterions") or drop.get("receiverCriterion") or ""
                    old = self.drops[gid].get(monster)
                    if old is None or (not condition, rate) > (not old[1], old[0]):
                        self.drops[gid][monster] = rate, condition

    @cache
    def name(self, gid):
        return self.data.item_info(gid)["name"] or f"Objet {gid}"

    @cache
    def zone_name(self, zone):
        labels = self.data.subarea_info(zone)
        return " / ".join(dict.fromkeys(n for n in (labels["area_name"], labels["subarea_name"]) if n)) or f"Zone {zone}"

    @cache
    def drop_zones(self, gid):
        zones = defaultdict(dict)
        for monster, (rate, condition) in self.drops.get(gid, {}).items():
            if monster in self.rare_monsters:
                continue
            for zone in self.habitats[monster]:
                if not self.zone_name(zone).startswith("Expéditions / "):
                    zones[zone][monster] = rate, condition
        return dict(zones)


class ProfessionGuide:
    def __init__(self, catalog, *, preferences=None, levels=None, observed_xp=None, inventory=None, quotes=None,
                 include_breeder=False):
        self.catalog = catalog
        self.preferences = preferences or {}
        self.quotes = quotes or {}
        self.stock = Counter(inventory or {})
        self.bag_stock = self.stock.copy()
        self.bag_used = Counter()
        self.astrub_city = {zone for zone in catalog.subareas if catalog.zone_name(zone) == "Astrub / Cité d'Astrub"}
        levels = levels or {}
        self.xp = {job: XP_THRESHOLDS[levels.get(job, 1) - 1] for job in catalog.jobs
                   if include_breeder or job != BREEDER_JOB}
        for job, xp in (observed_xp or {}).items():
            if job in self.xp and type(xp) is int and xp >= 0 and job_level(xp) == levels.get(job, 1):
                self.xp[job] = xp
        self.initial_job_levels = sum(levels.get(job, 1) - 1 for job in self.xp)
        self.other_job_levels = sum(level - 1 for job, level in levels.items() if job not in self.xp)
        self.training_resources = defaultdict(list)
        for gid, requirements in catalog.gathering.items():
            if catalog.harvest_zones.get(gid):
                for job, level in requirements:
                    self.training_resources[job].append((level, gid))

    def build(self, target, width):
        self.individual_targets = isinstance(target, dict)
        targets = target if self.individual_targets else dict.fromkeys(self.xp, target)
        pending = {job: goal for job, goal in targets.items() if job_level(self.xp[job]) < goal}
        if not pending:
            return []
        first = min(job_level(self.xp[job]) for job in pending)
        highest = max(pending.values())
        checkpoints = sorted({*range((first // width + 1) * width, highest, width), *pending.values()})
        bands = []
        for end in checkpoints:
            ordered_jobs = sorted(pending, key=lambda job: (job not in self.training_resources, job != 41, job))
            job_targets = [(job, min(end, targets[job])) for job in ordered_jobs]
            if end <= 20:
                # Finish Incarnam training before leaving. Hunter 10 unlocks the Astrub drops;
                # the rest of the Hunter crafts can share the post-harvest workshop trip.
                incarnam_targets = [(24, end), (28, end), (36, min(10, end)), (41, min(10, end))]
                job_targets = [(job, min(level, targets[job])) for job, level in incarnam_targets if job in pending]
                job_targets.extend((job, min(end, targets[job])) for job in ordered_jobs if job not in (24, 28))
            self.steps = []
            self.levels = [self.level_snapshot()]
            starting_xp = self.xp.copy()
            self.needs = defaultdict(Counter)
            self.checkpoints = []
            for job, goal in job_targets:
                while (level := job_level(self.xp[job])) < goal:
                    if self.train_by_gathering(job, level, goal):
                        continue
                    recipe = self.choose_recipe(job, level)
                    if recipe is None:
                        self.checkpoints.append((job, level, goal))
                        break
                    xp = craft_xp(recipe, level)
                    quantity = ceil((XP_THRESHOLDS[level] - self.xp[job]) / xp)
                    self.make(recipe, quantity)
            if self.steps or self.checkpoints:
                bands.append({"start": first, "end": end, "steps": self.steps, "needs": self.needs,
                              "levels": self.levels, "starting_xp": starting_xp, "manual": self.checkpoints})
            first = end
        return bands

    def train_by_gathering(self, job, level, target):
        resources = self.training_resources[job]
        eligible = [(unlock, gid) for unlock, gid in resources if unlock <= level]
        if not eligible:
            return False
        next_level = min((unlock for unlock, _ in resources if level < unlock < target), default=target)
        _, gid = max(eligible, key=lambda row: (row[0], max(self.catalog.harvest_zones[row[1]].values()), -row[1]))
        self.xp[job] = XP_THRESHOLDS[next_level - 1]
        action = {"job_id": job, "result_id": gid, "gather_training": True}
        self.steps.append((action, 0, level, next_level, False))
        self.levels.append(self.level_snapshot())
        return True

    def level_snapshot(self):
        return {job: job_level(xp) for job, xp in self.xp.items()}

    def gather_unlocked(self, gid, levels):
        return any(levels.get(job, 0) >= level for job, level in self.catalog.gathering.get(gid, ()))

    def recipe_unlocked(self, recipe):
        return recipe is not None and self.levels[-1].get(recipe["job_id"], 0) >= recipe["level"]

    def choose_recipe(self, job, level):
        preferred = self.preferences.get((job, level), ())
        levels = self.levels[-1]

        def material_effort(gid):
            if self.gather_unlocked(gid, levels) and self.catalog.harvest_zones.get(gid):
                return 1
            zones = self.catalog.drop_zones(gid)
            chance = max((rate for drops in zones.values() for rate, condition in drops.values() if not condition), default=0)
            ingredient_recipe = self.catalog.recipes.get(gid)
            if self.recipe_unlocked(ingredient_recipe):
                return max(3, sum(row["quantity"] for row in ingredient_recipe["ingredients"]))
            return 3 if chance >= 25 else 7 if chance >= MIN_FARM_RATE else 18

        candidates = []
        for recipe in self.catalog.by_job.get(job, ()):
            xp = craft_xp(recipe, level)
            if xp <= 0:
                continue
            gid = recipe["result_id"]
            quantity = ceil((XP_THRESHOLDS[level] - self.xp[job]) / xp)
            effort = sum(max(0, quantity * row["quantity"] - self.stock[row["gid"]]) * material_effort(row["gid"])
                         for row in recipe["ingredients"])
            score = quantity + effort
            if gid in preferred:
                score *= 0.7
            candidates.append((score, -recipe["level"], gid, recipe))
        return min(candidates)[-1] if candidates else None

    def make(self, recipe, quantity, stack=frozenset()):
        gid, job = recipe["result_id"], recipe["job_id"]
        for ingredient in recipe["ingredients"]:
            self.obtain(ingredient["gid"], ingredient["quantity"] * quantity, stack | {gid})
        start = job_level(self.xp[job])
        for _ in range(quantity):
            self.xp[job] += craft_xp(recipe, job_level(self.xp[job]))
        end = job_level(self.xp[job])
        self.stock[gid] += quantity
        self.steps.append((recipe, quantity, start, end, bool(stack)))
        self.levels.append(self.level_snapshot())

    def obtain(self, gid, quantity, stack):
        used = min(quantity, self.stock[gid])
        credited = min(used, self.bag_stock[gid])
        self.bag_stock[gid] -= credited
        if credited:
            self.bag_used[gid] += credited
        self.stock[gid] -= used
        quantity -= used
        if not quantity:
            return
        recipe = self.catalog.recipes.get(gid)
        if gid not in stack and self.recipe_unlocked(recipe):
            self.make(recipe, quantity, stack)
            self.stock[gid] -= quantity
            return
        self.needs[len(self.steps)][gid] += quantity

    @staticmethod
    def drop_unlock(condition):
        if not condition:
            return 0
        hunter = re.fullmatch(r"Pj>41,(\d+)&CU>0", condition)
        return int(hunter[1]) + 1 if hunter else None

    def acquisition_groups(self, band):
        """Group sources by availability, using the starter areas where practical."""
        acquisitions = defaultdict(Counter)
        market = defaultdict(Counter)
        starter = band["end"] <= 20
        hunter_checkpoint = next((i for i, levels in enumerate(band["levels"]) if levels.get(41, 0) >= 10), None)
        for deadline, needs in band["needs"].items():
            for gid, quantity in needs.items():
                zones = self.catalog.harvest_zones.get(gid, {})
                if zones and self.gather_unlocked(gid, band["levels"][deadline]):
                    earliest = next(i for i, levels in enumerate(band["levels"][:deadline + 1])
                                    if self.gather_unlocked(gid, levels))
                    if starter and hunter_checkpoint is not None and earliest <= hunter_checkpoint <= deadline:
                        best_astrub = max((count for zone, count in zones.items() if self.is_outdoor(zone)
                                          and self.catalog.zone_name(zone).startswith("Astrub / ")), default=0)
                        best_incarnam = max((count for zone, count in zones.items() if self.is_outdoor(zone)
                                            and self.catalog.zone_name(zone).startswith("Incarnam / ")), default=0)
                        if best_astrub and best_incarnam < .8 * best_astrub:
                            earliest = hunter_checkpoint
                    acquisitions[earliest]["gather", gid] += quantity
                    continue
                options = self.drop_options(gid, band["levels"][deadline].get(41, 0), starter)
                if not options:
                    market[0][gid] += quantity
                    continue
                earliest = next(i for i, levels in enumerate(band["levels"][:deadline + 1])
                                if self.drop_options(gid, levels.get(41, 0), starter))
                if starter and hunter_checkpoint is not None and earliest <= hunter_checkpoint <= deadline:
                    first_level = min(self.source_levels(z, gid, band["levels"][deadline].get(41, 0))[0] for z in options)
                    if first_level >= 10 or options.keys() & self.astrub_city:
                        # Finish starter fights before the Astrub circuit and share Piou drops.
                        earliest = hunter_checkpoint
                acquisitions[earliest]["drop", gid] += quantity
        if starter:
            # Compare HDV prices before committing to a large low-rate or out-of-area grind.
            totals = Counter()
            for needs in acquisitions.values():
                totals.update({gid: qty for (kind, gid), qty in needs.items() if kind == "drop"})
            for gid, quantity in totals.items():
                options = self.drop_options(gid, band["levels"][-1].get(41, 0), starter)
                if quantity >= 100 and (max(options.values(), default=0) < .15
                                        or not any(self.is_starter_zone(zone) for zone in options)):
                    for needs in acquisitions.values():
                        market[0][gid] += needs.pop(("drop", gid), 0)
        grouped = {step: self.group_zones(remaining, band["levels"][step].get(41, 0), starter)
                   for step, remaining in acquisitions.items() if remaining}
        return grouped, market

    @cache
    def drop_options(self, gid, hunter_level, starter):
        options = {}
        for zone, monsters in self.catalog.drop_zones(gid).items():
            chance = max((rate for rate, condition in monsters.values()
                          if (unlock := self.drop_unlock(condition)) is not None and unlock <= hunter_level), default=0)
            if chance >= MIN_FARM_RATE:
                options[zone] = chance / 100
        if not starter:
            return options
        outdoor = {zone: rate for zone, rate in options.items() if self.is_outdoor(zone)}
        local = {zone: rate for zone, rate in outdoor.items() if self.is_starter_zone(zone)}
        return local or {zone: rate for zone, rate in outdoor.items()
                         if self.catalog.zone_name(zone).startswith("Amakna / ")}

    def is_outdoor(self, zone):
        return (self.catalog.subareas[zone].get("dungeonId", -1) <= 0
                and self.catalog.zone_name(zone) != "Incarnam / Tutoriel guidé")

    def is_starter_zone(self, zone):
        return self.catalog.zone_name(zone).startswith(("Astrub / ", "Incarnam / "))

    @cache
    def farming_monsters(self, zone, gid, hunter_level):
        drops = self.catalog.drop_zones(gid)[zone]
        eligible = {monster: rate for monster, (rate, condition) in drops.items()
                    if rate >= MIN_FARM_RATE and (unlock := self.drop_unlock(condition)) is not None
                    and unlock <= hunter_level}
        return sorted(eligible, key=lambda monster: (self.catalog.monster_levels.get(monster, (999, 999))[0],
                                                     -eligible[monster], monster))

    def source_levels(self, zone, gid, hunter_level):
        monsters = self.farming_monsters(zone, gid, hunter_level)
        return self.catalog.monster_levels.get(monsters[0], (999, 999)) if monsters else (999, 999)

    def zone_levels(self, zone, materials, hunter_level):
        levels = [self.source_levels(zone, gid, hunter_level) for kind, gid, _ in materials if kind == "drop"]
        return (min(low for low, _ in levels), max(high for _, high in levels)) if levels else (0, 0)

    def group_zones(self, remaining, hunter_level, starter=False):
        options = defaultdict(dict)
        for kind, gid in remaining:
            if kind == "gather":
                zones = self.catalog.harvest_zones[gid]
                if starter:
                    zones = {z: n for z, n in zones.items() if self.is_starter_zone(z) and self.is_outdoor(z)} or zones
                    density = max(zones.values())
                    zones = {z: n for z, n in zones.items() if n >= density / 2}
                    for zone, count in zones.items():
                        options[zone][kind, gid] = count / density
                else:
                    for zone, count in zones.items():
                        options[zone][kind, gid] = min(1.0, count / 12)
                continue
            for zone, rate in self.drop_options(gid, hunter_level, starter).items():
                options[zone][kind, gid] = rate
        result = []
        if starter:
            for zone in sorted(options.keys() & self.astrub_city):
                local = []
                for key, weight in sorted(options[zone].items()):
                    kind, gid = key
                    if kind == "drop" and weight >= max(row.get(key, 0) for row in options.values()):
                        local.append((kind, gid, remaining.pop(key)))
                if local:
                    result.append((zone, local))
        while remaining:
            zone = max(options, key=lambda zid: (sum((1 + min(100, remaining[key]) / 100) * weight
                                                     for key, weight in options[zid].items() if key in remaining), -zid))
            selected = [(kind, gid, remaining.pop((kind, gid))) for kind, gid in sorted(options.pop(zone))
                        if (kind, gid) in remaining]
            result.append((zone, selected))
        result.sort(key=lambda entry: (not any(kind == "drop" for kind, _, _ in entry[1]),
                                       self.zone_levels(*entry, hunter_level), entry[0]))
        return result

    def market_lines(self, needs):
        yield "### HDV et sources à vérifier"
        known = unpriced = 0
        for gid, quantity in sorted(needs.items(), key=lambda row: self.catalog.name(row[0])):
            label = f"- [ ] {quantity} × {self.catalog.name(gid)} (`{gid}`)"
            estimate = lot_estimate(quantity, self.quotes.get(str(gid), {}))
            if estimate is None:
                unpriced += 1
                label += " · prix à relever"
            else:
                cost, basket = estimate
                known += cost
                lots = ", ".join(f"{count} lot(s) de {lot}" for lot, count in sorted(basket.items()))
                label += f" · ≈ {cost:,} kamas ({lots})"
            drops = self.catalog.drops.get(gid, {})
            if drops:
                monster = max(drops, key=lambda mid: (mid not in self.catalog.rare_monsters,
                                                      bool(self.catalog.habitats[mid]), drops[mid][0], -mid))
                zones = self.catalog.drop_zones(gid)
                outdoor = [zone for zone, rows in zones.items() if self.is_outdoor(zone)
                           and any(not condition for _, condition in rows.values())]
                if outdoor:
                    zone = max(outdoor, key=lambda zid: (self.is_starter_zone(zid),
                               max(rate for rate, condition in zones[zid].values() if not condition), -zid))
                    monster = max((mid for mid, (_, condition) in zones[zone].items() if not condition),
                                  key=lambda mid: (zones[zone][mid][0], -mid))
                    label += f" · {self.catalog.zone_name(zone)}"
                else:
                    # Prefer the normal dungeon area to expedition or event copies.
                    habitats = zones.keys() or self.catalog.habitats[monster]
                    if habitats:
                        zone = min(habitats, key=lambda zid: (not self.is_starter_zone(zid), zid))
                        if zone in zones:
                            monster = max(zones[zone], key=lambda mid: (not zones[zone][mid][1], zones[zone][mid][0], -mid))
                        label += f" · {self.catalog.zone_name(zone)}"
                label += f" · butin possible sur {self.catalog.data.monster_name(monster) or monster}"
                if drops[monster][1]:
                    label += " (condition de butin)"
            if gid in self.catalog.gathering:
                jobs = ", ".join(f"{self.catalog.jobs.get(job, job)} {level}"
                                 for job, level in sorted(self.catalog.gathering[gid]))
                label += f" · récolte selon disponibilité et prérequis ({jobs})"
            yield label
        yield f"\nSous-total des prix relevés : {known:,} kamas · {unpriced} prix manquants."

    def zone_lines(self, groups, hunter_level):
        for zone, materials in groups:
            low, high = self.zone_levels(zone, materials, hunter_level)
            difficulty = f" · monstres niv. {low}–{high}" if 0 < low <= high < 999 else ""
            yield f"### {self.catalog.zone_name(zone)}{difficulty}"
            ordered = sorted(materials, key=lambda row: (self.source_levels(zone, row[1], hunter_level)[0]
                                                        if row[0] == "drop" else 0, row[1]))
            for kind, gid, quantity in ordered:
                line = f"- [ ] {quantity} × {self.catalog.name(gid)} (`{gid}`)"
                if kind == "gather":
                    line += " · récolter"
                else:
                    drops = self.catalog.drop_zones(gid)[zone]
                    monsters = self.farming_monsters(zone, gid, hunter_level)
                    described = []
                    for monster in monsters[:3]:
                        name = self.catalog.data.monster_name(monster) or str(monster)
                        if levels := self.catalog.monster_levels.get(monster):
                            name += f" (niv. {levels[0]}–{levels[1]})"
                        described.append(name)
                    primary = ", ".join(dict.fromkeys(described))
                    if len(monsters) > 3:
                        primary += f" et {len(monsters) - 3} autres"
                    line += f" · combattre {primary}"
                    if unlock := self.drop_unlock(drops[monsters[0]][1]):
                        line += f" avec une arme de chasse (Chasseur {unlock}+)"
                if gid == 311:
                    line += " · compléter aux [puits](https://dofus-maps.com/ressources/eau-potable/) ou comparer le prix HDV"
                estimate = lot_estimate(quantity, self.quotes.get(str(gid), {}))
                if estimate:
                    line += f" · alternative HDV ≈ {estimate[0]:,} kamas"
                yield line

    def manual_lines(self, band):
        for job, level, target in band["manual"]:
            name = self.catalog.jobs[job]
            if job not in self.catalog.mage_types:
                yield f"- [ ] **{name} → {target}** · recette d’XP manquante au niveau {level}."
                continue
            # Previous manual checkpoints must be completed before using higher-level gear.
            start = max(level, band["start"])
            types = self.catalog.mage_types[job]
            for threshold in range(start, target, 10):
                candidates = [gid for gid, item in self.catalog.items.items()
                              if item.get("typeId") in types and 0 < item.get("level", 0) <= threshold
                              and item.get("possibleEffects") and item.get("craftFeasibleCriterion") in (None, "", "SC!5|ST!5")]
                craft_outputs = {recipe["result_id"] for recipe, *_ in band["steps"] if not recipe.get("gather_training")}
                candidates.sort(key=lambda gid: (-self.catalog.items[gid]["level"], gid not in craft_outputs, gid))
                examples = ", ".join(f"{self.catalog.name(gid)} (niv. {self.catalog.items[gid]['level']})"
                                     for gid in candidates[:2])
                destination = min(threshold + 10, target)
                gear = f" Équipement à essayer : {examples}." if examples else " Chercher un équipement compatible au HDV."
                yield (f"- [ ] **{name} {threshold} → {destination}** · relever le prix de l’équipement et des runes, "
                       f"puis modifier une caractéristique présente sur l’objet jusqu’au niveau visé.{gear}")

    def render(self, band, bank_link=None, *, ordered_steps=None):
        groups, market = self.acquisition_groups(band)
        start, end = band["start"], band["end"]
        yield f"# Métiers {start} → {end}\n"
        if end <= 20 and not getattr(self, "individual_targets", False):
            yield ("Au niveau 1 de personnage, commencer par les petits groupes de la Route des âmes. "
                   "Les niveaux indiqués sont ceux des monstres, avec plusieurs grades possibles. "
                   "Faire les sorties d’Incarnam avec une arme de chasse et garder la Viande Intangible de tous les groupes. "
                   f"Valider Mineur et Paysan {end}, puis Pêcheur {min(10, end)}, pendant le circuit d’Incarnam. "
                   "Profiter des sorties de récolte pour les paliers d’XP indiqués plus bas. "
                   "En forêt d’Astrub, prendre le châtaignier dès que le palier Bûcheron indiqué est atteint.\n")
            if end >= 10:
                yield ("Dès que la viande est réunie, fabriquer le Bouillon de Chair à l’atelier des chasseurs "
                       "d’Incarnam en `[-1,-2]`. À Astrub, réunir ensuite viande, graines et plumes de Piou "
                       "pendant la même sortie avec Chasseur 10.\n")
        yield ("Suivre les sections dans l’ordre. Garder les objets fabriqués pour les recettes et paliers suivants. "
               "Les récoltes faites pour l’XP comptent aussi dans les quantités à réunir. "
               "Les fabrications compatibles sont regroupées par atelier.\n")
        if bank_link:
            yield f"[Retraits, tournées d’ateliers et dépôts]({bank_link})\n"
        if market.get(0):
            yield from self.market_lines(market[0])
            if end <= 20:
                breeder = Counter()
                for recipe, count, *_ in band["steps"]:
                    if recipe["job_id"] == BREEDER_JOB:
                        for ingredient in recipe.get("ingredients", ()):
                            gid = ingredient["gid"]
                            if market[0][gid] >= 100:
                                breeder[gid] += count * ingredient["quantity"]
                if breeder:
                    amounts = ", ".join(f"{count} × {self.catalog.name(gid)}" for gid, count in sorted(breeder.items()))
                    yield f"\nLa voie artisanale d’Éleveur consomme à elle seule {amounts}. Déduire d’abord les butins obtenus pendant les autres sorties."
            yield ""
        if groups.get(0):
            yield "## Récoltes et combats disponibles au départ\n"
            yield from self.zone_lines(groups[0], band["levels"][0].get(41, 0))
            yield ""
        yield "## Progression dans les métiers\n"
        steps = ordered_steps if ordered_steps is not None else workshop_steps(band["steps"], groups, band["starting_xp"])
        index = 0
        while index < len(steps):
            if index and groups.get(index):
                yield "\n## Ressources pour la suite\n"
                yield from self.zone_lines(groups[index], band["levels"][index].get(41, 0))
                yield "\n## Reprendre la progression\n"
            recipe, quantity, before, after, dependency = steps[index]
            index += 1
            if recipe.get("gather_training"):
                gid = recipe["result_id"]
                visited = [zone for prior, routes in groups.items() if prior < index
                           for zone, materials in routes if any((kind, item) == ("gather", gid)
                                                                for kind, item, _ in materials)]
                zones = self.catalog.harvest_zones[gid]
                zone = max(visited or zones, key=lambda zid: (zones[zid], -zid))
                yield (f"- [ ] **{self.catalog.jobs[recipe['job_id']]} {before} → {after}** · "
                       f"récolter {self.catalog.name(gid)} à {self.catalog.zone_name(zone)} jusqu’au niveau {after}.")
                continue
            intermediate_count = quantity if dependency else 0
            while index < len(steps) and index not in groups:
                following, amount, _, next_level, intermediate = steps[index]
                if following.get("gather_training") or following["result_id"] != recipe["result_id"]:
                    break
                quantity += amount
                if intermediate:
                    intermediate_count += amount
                after = next_level
                index += 1
            job = self.catalog.jobs[recipe["job_id"]]
            suffix = " · ingrédient intermédiaire" if intermediate_count == quantity else ""
            if 0 < intermediate_count < quantity:
                suffix = f" · dont {intermediate_count} pour les recettes suivantes"
            yield (f"- [ ] **{job} {before} → {after}** · fabriquer "
                   f"{quantity} × {recipe['name'] or recipe['result_id']}{suffix}")
        if band["manual"]:
            yield "\n## Étapes à vérifier en jeu\n"
            yield from self.manual_lines(band)
