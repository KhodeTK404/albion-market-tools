#!/usr/bin/env python3
"""Extract a compact, browser-friendly item and recipe catalog from ao-bin-dumps."""

import json
import re
import sys
from pathlib import Path


ITEM_LINE = re.compile(r"^\s*(?:\d+\s*:\s*)?([^:]+?)\s*(?::\s*(.*))?$")


def as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def number(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def integer(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def read_market_items(path):
    items = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        match = ITEM_LINE.match(line)
        if not match:
            continue
        item_id = match.group(1).strip()
        name = (match.group(2) or "").strip().strip('"')
        tier_match = re.match(r"^T([1-8])_", item_id)
        if not tier_match or any(token in item_id.upper() for token in (
            "NONTRADABLE", "QUESTITEM", "_QUEST", "QUEST_"
        )):
            continue
        items[item_id] = {
            "id": item_id,
            "name": name or item_id,
            "tier": int(tier_match.group(1)),
        }
    if not items:
        raise ValueError("No tradable tiered item IDs found in formatted/items.txt")
    return items


def market_id(raw_id, enchantment, available_ids):
    raw_id = str(raw_id or "").strip()
    level = integer(enchantment)
    if not raw_id:
        return ""
    if "@" in raw_id:
        return raw_id
    level_match = re.search(r"_LEVEL([1-4])$", raw_id)
    if level_match and level == 0:
        level = int(level_match.group(1))
    if level == 0:
        return raw_id

    candidates = [f"{raw_id}@{level}"]
    if level_match:
        base_id = raw_id[:level_match.start()]
        candidates.extend([f"{base_id}@{level}", f"{base_id}_LEVEL{level}@{level}"])
    else:
        candidates.append(f"{raw_id}_LEVEL{level}@{level}")
    return next((candidate for candidate in candidates if candidate in available_ids), candidates[-1])


def is_rrr_excluded(item_id):
    item_id = item_id.upper()
    return any(token in item_id for token in ("ARTEFACT", "FACTION", "_RUNE", "_SOUL", "_RELIC"))


def parse_requirements(requirements, product_id, name, category, subcategories, tier,
                       enchantment, item_value, names, available_ids):
    recipes = []
    for variant, requirement in enumerate(as_list(requirements)):
        if not isinstance(requirement, dict):
            continue
        button = str(requirement.get("@craftbuttonlocaoverride", "")).upper()
        if "TRANSMUTE" in button:
            continue
        ingredients = []
        for resource in as_list(requirement.get("craftresource")):
            if not isinstance(resource, dict):
                continue
            raw_id = resource.get("@uniquename")
            count = number(resource.get("@count"))
            if not raw_id or count <= 0:
                continue
            ingredient_id = market_id(raw_id, resource.get("@enchantmentlevel"), available_ids)
            ingredients.append({
                "id": ingredient_id,
                "name": names.get(ingredient_id, names.get(str(raw_id), ingredient_id)),
                "count": count,
                "excluded": is_rrr_excluded(ingredient_id),
            })
        if not ingredients:
            continue
        refining = category == "crafting" and "refinedresources" in subcategories
        recipes.append({
            "id": product_id,
            "name": name,
            "category": category,
            "subcategories": subcategories,
            "group": subcategories[1] if refining and len(subcategories) > 1 else (
                subcategories[0] if subcategories else category
            ),
            "type": "refine" if refining else "craft",
            "tier": tier,
            "enchantment": enchantment,
            "variant": variant,
            "amount": max(1, number(requirement.get("@amountcrafted"), 1)),
            "silver": number(requirement.get("@silver")),
            "nutrition": number(requirement.get("@nutrition"), number(item_value) * 0.001125),
            "focus": integer(requirement.get("@craftingfocus", requirement.get("@focus"))),
            "ingredients": ingredients,
        })
    return recipes


def walk(value):
    if isinstance(value, dict):
        if "@uniquename" in value and ("craftingrequirements" in value or "enchantments" in value):
            yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def collect_recipes(items_root, item_catalog):
    available_ids = set(item_catalog)
    names = {item_id: item["name"] for item_id, item in item_catalog.items()}
    results = []
    seen = set()
    for item in walk(items_root):
        raw_id = item.get("@uniquename")
        if not raw_id:
            continue
        category = str(item.get("@shopcategory", "other"))
        subcategories = [str(item.get(key, "")) for key in (
            "@shopsubcategory1", "@shopsubcategory2", "@shopsubcategory3"
        ) if item.get(key)]
        tier = integer(item.get("@tier"), integer(raw_id[1:2], 0))
        base_enchantment = integer(item.get("@enchantmentlevel"))
        base_id = market_id(raw_id, base_enchantment, available_ids)
        blocks = [(base_id, base_enchantment, item.get("craftingrequirements"))]

        enchantments = item.get("enchantments")
        if isinstance(enchantments, dict):
            for enchanted in as_list(enchantments.get("enchantment")):
                if not isinstance(enchanted, dict):
                    continue
                level = integer(enchanted.get("@enchantmentlevel"))
                if level < 1 or level > 4:
                    continue
                blocks.append((market_id(raw_id, level, available_ids), level,
                               enchanted.get("craftingrequirements")))

        for product_id, level, requirements in blocks:
            if product_id not in available_ids:
                continue
            for recipe in parse_requirements(
                requirements, product_id, names.get(product_id, names.get(raw_id, raw_id)),
                category, subcategories, tier, level, item.get("@itemvalue", 0),
                names, available_ids
            ):
                if any(ingredient["id"] not in available_ids for ingredient in recipe["ingredients"]):
                    continue
                signature = (
                    recipe["type"], recipe["id"],
                    tuple((entry["id"], entry["count"]) for entry in recipe["ingredients"]),
                    recipe["amount"], recipe["silver"], recipe["variant"],
                )
                if signature not in seen:
                    seen.add(signature)
                    results.append(recipe)

    if not results:
        raise ValueError("No marketable crafting or refining recipes were extracted from the item dump")
    results.sort(key=lambda recipe: (
        recipe["type"], recipe["tier"], recipe["name"].casefold(),
        recipe["enchantment"], recipe["variant"],
    ))
    return results


def main():
    if len(sys.argv) != 4:
        raise SystemExit("Usage: build_recipe_catalog.py ITEMS_JSON FORMATTED_ITEMS_TXT OUTPUT_JSON")
    items_json, formatted_items, output_json = map(Path, sys.argv[1:])
    item_catalog = read_market_items(formatted_items)
    source = json.loads(items_json.read_text(encoding="utf-8"))
    items_root = source.get("items", source)
    recipes = collect_recipes(items_root, item_catalog)
    payload = {
        "source": "ao-data/ao-bin-dumps",
        "items": list(item_catalog.values()),
        "recipes": recipes,
    }
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    refining = sum(1 for recipe in recipes if recipe["type"] == "refine")
    print(f"Wrote {len(item_catalog)} items and {len(recipes)} recipes ({refining} refining) to {output_json}")


if __name__ == "__main__":
    main()
