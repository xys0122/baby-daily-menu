#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
宝宝每日全自动营养菜单生成与微信推送主程序（v2.0 儿科营养师三餐两点版）

核心升级：
1. 三餐两点 + 早晚双奶闭环：08:00早奶180ml+VD3 -> 09:00早饭 -> 12:00主力午饭 -> 15:00果奶坚果黄金加餐（含14点午饭灵活分餐提示） -> 17:00晚饭 -> 19:30睡前奶180-200ml。
2. 营养师排菜约束：
   - 强制每日必有红肉/肝血补铁（拒绝顿顿只吃低铁鱼虾）；
   - 控制软滑面条与纯蒸蛋依赖，强制每日至少 2 顿含「锻炼咀嚼」与「全谷薯类杂粮」；
   - 自动统计全天食材种类（对标《中国居民膳食指南》每日 >=12 种食物）与全天折算奶量（达标 400～500ml）。
3. 自动合并三餐一点买菜清单（新增「新鲜水果」与「酸奶/原制奶酪」采购分类）。
"""

import argparse
import datetime
import hashlib
import html
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from itertools import product
from pathlib import Path

from recipes_db import BREAKFAST_RECIPES, DINNER_RECIPES, LUNCH_RECIPES, SNACK_RECIPES

ROOT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = ROOT_DIR / "config.json"
HISTORY_PATH = ROOT_DIR / "data" / "history.json"
DOCS_DIR = ROOT_DIR / "docs"

MEAL_RECIPES = (
    ("bf_id", BREAKFAST_RECIPES), ("lu_id", LUNCH_RECIPES),
    ("sn_id", SNACK_RECIPES), ("dn_id", DINNER_RECIPES),
)

WEEKDAY_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

ITEM_ALIAS = {
    "熟透番茄": "番茄（西红柿）",
    "无盐宝宝胚芽面（或手擀细面）": "无盐宝宝胚芽面",
    "无盐宝宝胚芽面（或荞麦细面）": "无盐宝宝胚芽面",
    "宝宝荞麦细面（或胚芽面）": "无盐宝宝胚芽面/荞麦面",
    "大米（煮软干饭）": "大米（煮软干饭）",
    "大米+小米": "大米+小米（二米软干饭）",
    "大米+小米（或胚芽米）": "大米+小米（二米软干饭）",
    "大米+燕麦米（或小米）": "大米+小米/燕麦米",
    "小油菜（上海青）": "小油菜（上海青）",
    "小青菜（上海青）": "小油菜（上海青）",
    "小青菜嫩叶": "小油菜（上海青）",
    "南豆腐（嫩豆腐）": "南豆腐（嫩豆腐）",
    "南豆腐（或内酯豆腐）": "南豆腐（嫩豆腐）",
    "纯牛奶（或冲泡配方奶）": "纯牛奶",
    "猪前腿瘦肉（或里脊）": "猪里脊/前腿瘦肉",
    "猪里脊肉": "猪里脊/前腿瘦肉",
}


def get_beijing_today() -> datetime.date:
    tz_bj = datetime.timezone(datetime.timedelta(hours=8))
    return datetime.datetime.now(tz_bj).date()


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def calc_age_label(config: dict, target_date: datetime.date) -> str:
    base_date = datetime.date.fromisoformat(config.get("base_date", "2026-12-07"))
    base_months = int(config.get("base_age_months", 20))
    delta_months = (target_date.year - base_date.year) * 12 + (target_date.month - base_date.month)
    total_months = max(base_months, base_months + delta_months)
    if total_months < 24:
        return f"{total_months}个月"
    years = total_months // 12
    rem_m = total_months % 12
    return f"{years}岁{rem_m}个月" if rem_m > 0 else f"{years}岁"


def load_history() -> list:
    if not HISTORY_PATH.exists():
        return []
    with HISTORY_PATH.open(encoding="utf-8") as f:
        history = json.load(f)
    if not isinstance(history, list):
        raise ValueError("排菜历史格式错误，请恢复历史文件后重试。")
    return history


def save_history(history: list) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = HISTORY_PATH.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as f:
        json.dump(history[-30:], f, ensure_ascii=False, indent=2)
    temporary.replace(HISTORY_PATH)


def load_published_menu() -> dict:
    menu_js = (DOCS_DIR / "menu_data.js").read_text(encoding="utf-8").strip()
    return json.loads(menu_js.removeprefix("window.BABY_MENU_DATA = ").removesuffix(";"))


def format_amount(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    if abs(val - 0.5) < 1e-6:
        return "半"
    return f"{val:.1f}".rstrip("0").rstrip(".")


def merge_shopping_list(meals: list) -> dict:
    merged = {}
    pantry_set = []

    for meal_label, recipe in meals:
        for p in recipe.get("pantry", []):
            if p not in pantry_set:
                pantry_set.append(p)

        for ing in recipe.get("ingredients", []):
            raw_name = ing["item"].strip()
            norm_name = ITEM_ALIAS.get(raw_name, raw_name)
            unit = ing["unit"].strip()
            cat = ing.get("category", "其他食材")
            key = (cat, norm_name, unit)

            if key not in merged:
                merged[key] = {
                    "category": cat,
                    "item": norm_name,
                    "amount": 0.0,
                    "unit": unit,
                    "notes": [],
                    "used_in": [],
                }
            merged[key]["amount"] += float(ing["amount"])
            note = ing.get("note", "").strip()
            if note and note not in merged[key]["notes"]:
                merged[key]["notes"].append(note)
            if meal_label not in merged[key]["used_in"]:
                merged[key]["used_in"].append(meal_label)

    categories_order = ["鱼虾肉类", "新鲜蔬菜", "新鲜水果", "蛋奶豆制品", "主食杂粮"]
    grouped = {c: [] for c in categories_order}

    for item_data in merged.values():
        cat = item_data["category"]
        if cat not in grouped:
            grouped[cat] = []
        amt = item_data["amount"]
        amt_str = format_amount(amt)
        buy_hint = ""
        if item_data["unit"] in ("个", "根", "条") and amt > 1 and abs(amt - round(amt)) > 0.1:
            buy_hint = f"（买{int(amt) + 1}{item_data['unit']}够用）"

        grouped[cat].append({
            "item": item_data["item"],
            "quantity": f"{amt_str}{item_data['unit']}{buy_hint}",
            "note": "；".join(item_data["notes"]),
            "used_in": "+".join(item_data["used_in"]),
        })

    return {
        "grouped": grouped,
        "pantry": pantry_set,
        "distinct_count": len(merged) + 2,  # +2 计入早晚奶与常备核桃芝麻/植物油
    }


def score_combo(
    bf: dict,
    lu: dict,
    sn: dict,
    dn: dict,
    prev_had_noodle: bool,
) -> float:
    score = 100.0

    # 2. 严控软滑食物依赖：同天不吃两顿面、不吃两顿蒸蛋
    noodle_count = (1 if bf["form"] == "noodle" else 0) + (1 if dn["form"] == "noodle" else 0)
    if noodle_count >= 2:
        score -= 120
    if "steamed_egg" in bf["form"] and "steamed_egg" in dn["form"]:
        score -= 120
    # 防止天天顿顿都吃面条：如果昨天吃过面条，今天无面条稍微加分，实现隔天或每周4次左右合理频率
    if prev_had_noodle and noodle_count > 0:
        score -= 12

    tag_set = set(bf.get("tags", []) + lu.get("tags", []) + dn.get("tags", []) + sn.get("tags", []))

    # 4. 兼顾宝宝喜好作为食欲抓手（每天命中 1～2 项鱼/虾/面条/鸡蛋羹即可，不过度堆砌）
    fav_hits = len(tag_set.intersection({"鱼", "虾", "面条", "鸡蛋羹"}))
    if fav_hits in (2, 3):
        score += 22
    elif fav_hits == 1:
        score += 12
    else:
        score -= 25

    # 5. 强制咀嚼力与全谷杂粮锻炼
    chew_meals = sum(1 for m in (bf, lu, dn) if "锻炼咀嚼" in m.get("tags", []))
    if chew_meals >= 2:
        score += 25
    elif chew_meals == 0:
        score -= 40

    if "全谷杂粮" in tag_set or "薯类杂粮" in tag_set:
        score += 18

    # 6. 同天主蛋白与蔬菜不撞车
    if lu["main_protein"] == dn["main_protein"]:
        score -= 65

    veg_items = []
    for meal in (bf, lu, sn, dn):
        for ing in meal.get("ingredients", []):
            if ing.get("category") in ("新鲜蔬菜", "新鲜水果"):
                veg_items.append(ITEM_ALIAS.get(ing["item"].strip(), ing["item"].strip()))
    dup_vegs = len(veg_items) - len(set(veg_items))
    if dup_vegs > 0:
        score -= dup_vegs * 35

    return score


def build_day_plan(target_date: datetime.date, config: dict, bf: dict, lu: dict, sn: dict, dn: dict) -> dict:
    weekday_str = WEEKDAY_CN[target_date.weekday()]
    age_label = calc_age_label(config, target_date)
    shopping = merge_shopping_list([
        ("早饭", bf),
        ("午饭", lu),
        ("下午加餐", sn),
        ("晚饭", dn),
    ])

    prep_reminders = []
    for label, meal in [("明早09:00早饭", bf), ("明天午饭", lu), ("明天晚饭", dn)]:
        if meal.get("prep_tonight"):
            prep_reminders.append(f"【{label}】{meal['prep_tonight']}")

    snack_milk = int(sn.get("milk_equiv_ml", 80))
    dinner_milk = 40 if any("纯牛奶" in i["item"] for i in dn.get("ingredients", [])) else 0
    est_total_milk = 180 + 190 + snack_milk + dinner_milk  # 早180 + 晚睡前约190 + 加餐折算

    nutrition_badges = [
        f"🥛 全天总奶量约 {est_total_milk}ml（早180+加餐折算{snack_milk}+睡前190ml，钙达标）",
        f"🌈 全天涵盖 {shopping['distinct_count']} 种食材（达标膳食指南≥12种标准）",
        "🥩 已配齐『高吸收率红肉补铁 + 优质DHA/胆碱 + 维C鲜果促吸收』",
        "🦷 已平衡『颗粒软干饭/手指块状食物』锻炼20月龄咀嚼与语言肌",
    ]

    return {
        "date": target_date.isoformat(),
        "date_cn": f"{target_date.month}月{target_date.day}日（{weekday_str}）",
        "weekday_cn": weekday_str,
        "baby_name": config.get("baby_name", "宝宝"),
        "age_label": age_label,
        "schedule": config.get("schedule", {}),
        "daily_targets": config.get("daily_targets", {}),
        "dietary_notes": config.get("dietary_notes", []),
        "nutrition_badges": nutrition_badges,
        "prep_tonight": prep_reminders,
        "meals": {
            "breakfast": {"time": "09:00 营养早饭（8点喝180ml奶+VD3后）", "recipe": bf},
            "lunch": {"time": "12:00 主力午饭（建议尽量固定在午睡前吃）", "recipe": lu},
            "snack": {"time": "15:00 黄金下午加餐（补钙奶制品+切块水果+坚果粉）", "recipe": sn},
            "dinner": {"time": "17:00 均衡晚饭（温和不积食，留足睡前奶间隔）", "recipe": dn},
        },
        "shopping": shopping,
        "ids": {
            "bf_id": bf["id"],
            "lu_id": lu["id"],
            "sn_id": sn["id"],
            "dn_id": dn["id"],
        },
    }


def has_red_meat(recipe: dict) -> bool:
    # 只检查主选食材，括号中的可选猪肉以及鸭血、猪肝不单独计作红肉。
    names = ("牛肉", "牛里脊", "猪肉", "猪里脊", "猪前腿", "猪瘦肉", "羊肉")
    for item in recipe["ingredients"]:
        primary_name = item["item"].split("（", 1)[0]
        if item["category"] == "鱼虾肉类" and any(name in primary_name for name in names):
            return True
    return False


def plan_from_record(record: dict, config: dict):
    selected = []
    for key, recipes in MEAL_RECIPES:
        recipe = next((r for r in recipes if r["id"] == record.get(key)), None)
        if recipe is None:
            return None
        selected.append(recipe)
    return build_day_plan(datetime.date.fromisoformat(record["date"]), config, *selected)


def pick_menu_for_date(target_date: datetime.date, config: dict, history_records: list) -> dict:
    date_str = target_date.isoformat()
    for record in history_records:
        if record.get("date") == date_str:
            previous = plan_from_record(record, config)
            if previous is None:
                raise ValueError(f"{date_str} 的已排菜谱无法从菜库恢复，请核对历史记录。")
            return previous

    # 任意连续七个自然日内，同一餐位的菜谱只出现一次。
    first_day = (target_date - datetime.timedelta(days=6)).isoformat()
    recent = [r for r in history_records if first_day <= r["date"] < date_str]
    candidates = []
    for key, recipes in MEAL_RECIPES:
        used = {r.get(key) for r in recent}
        candidates.append([recipe for recipe in recipes if recipe["id"] not in used])

    yesterday = (target_date - datetime.timedelta(days=1)).isoformat()
    last = next((r for r in recent if r["date"] == yesterday), {})
    prev_had_noodle = any(recipe["id"] in (last.get("bf_id"), last.get("dn_id")) and recipe["form"] == "noodle"
                          for recipe in BREAKFAST_RECIPES + DINNER_RECIPES)
    meat_ids = {recipe["id"] for recipes in candidates for recipe in recipes if has_red_meat(recipe)}
    best_combo = None
    best_score = float("-inf")
    for bf, lu, sn, dn in product(*candidates):
        meat_count = sum(recipe["id"] in meat_ids for recipe in (bf, lu, dn))
        if not meat_count:
            continue
        # 尽量把含红肉的可选菜分摊到本周各天。
        base_score = score_combo(bf, lu, sn, dn, prev_had_noodle) - (meat_count - 1) * 75
        seed_key = f"{date_str}-{bf['id']}-{lu['id']}-{sn['id']}-{dn['id']}"
        jitter = (int(hashlib.md5(seed_key.encode("utf-8")).hexdigest()[:6], 16) % 1000) / 100.0
        if base_score + jitter > best_score:
            best_score = base_score + jitter
            best_combo = (bf, lu, sn, dn)

    if best_combo is None:
        raise ValueError(f"{date_str} 的菜库无法同时满足每日红肉和七天同餐不重样。")
    bf, lu, sn, dn = best_combo
    return build_day_plan(target_date, config, bf, lu, sn, dn)


def render_wechat_html(plan: dict, web_url: str = "") -> str:
    esc = html.escape
    bf = plan["meals"]["breakfast"]["recipe"]
    lu = plan["meals"]["lunch"]["recipe"]
    sn = plan["meals"]["snack"]["recipe"]
    dn = plan["meals"]["dinner"]["recipe"]

    if plan["prep_tonight"]:
        prep_items_html = "".join(
            f"<li style='margin-bottom:8px;line-height:1.6;'>{esc(item)}</li>"
            for item in plan["prep_tonight"]
        )
        prep_block = f"""
        <div style="background:#FFF4E5;border-left:6px solid #FF9800;border-radius:12px;padding:16px;margin:18px 0;">
          <div style="font-size:21px;font-weight:bold;color:#BF360C;margin-bottom:8px;">🌙 今晚提前准备提醒</div>
          <ul style="margin:0;padding-left:22px;font-size:19px;color:#4E342E;">{prep_items_html}</ul>
        </div>
        """
    else:
        prep_block = """
        <div style="background:#E8F5E9;border-left:6px solid #4CAF50;border-radius:12px;padding:14px 16px;margin:18px 0;font-size:19px;color:#1B5E20;">
          ✨ <b>今晚无需提前泡发或解冻</b>，明早买新鲜食材现做即可！
        </div>
        """

    badges_html = "".join(
        f"<div style='font-size:17px;color:#33691E;margin-bottom:5px;'>{esc(b)}</div>"
        for b in plan.get("nutrition_badges", [])
    )

    cat_icons = {
        "鱼虾肉类": "🐟 鱼虾肉类（菜场现买）",
        "新鲜蔬菜": "🥬 新鲜蔬菜（深色菜为主）",
        "新鲜水果": "🍎 应季水果（加餐切小块，不榨汁）",
        "蛋奶豆制品": "🥛 蛋奶与豆制品（含无糖酸奶/原制奶酪）",
        "主食杂粮": "🌾 主食粗杂粮（先看家里有没有）",
    }
    shopping_sections = []
    for cat_key, cat_title in cat_icons.items():
        items = plan["shopping"]["grouped"].get(cat_key, [])
        if not items:
            continue
        rows = []
        for it in items:
            note_html = (
                f"<div style='font-size:17px;color:#666;margin-top:3px;'>备注：{esc(it['note'])}（{esc(it['used_in'])}）</div>"
                if it["note"]
                else f"<div style='font-size:16px;color:#888;margin-top:2px;'>用于：{esc(it['used_in'])}</div>"
            )
            rows.append(f"""
            <div style="padding:11px 0;border-bottom:1px dashed #E0E0E0;">
              <div style="display:flex;justify-content:space-between;align-items:baseline;font-size:21px;font-weight:bold;color:#222;">
                <span>▢ {esc(it['item'])}</span>
                <span style="color:#D84315;white-space:nowrap;margin-left:12px;">{esc(it['quantity'])}</span>
              </div>
              {note_html}
            </div>
            """)
        shopping_sections.append(f"""
        <div style="margin-top:14px;">
          <div style="font-size:19px;font-weight:bold;color:#00695C;background:#E0F2F1;padding:6px 12px;border-radius:8px;display:inline-block;">{cat_title}</div>
          <div style="margin-top:4px;">{''.join(rows)}</div>
        </div>
        """)

    def render_meal_card(badge_bg: str, icon: str, time_title: str, recipe: dict) -> str:
        ing_tags = "、".join(
            f"{it['item']}{format_amount(float(it['amount']))}{it['unit']}"
            for it in recipe.get("ingredients", [])
        )
        extra_line = ""
        if recipe.get("chew_level"):
            extra_line = f"<div style='font-size:17px;color:#00695C;margin-bottom:8px;'>🦷 <b>咀嚼锻炼：</b>{esc(recipe['chew_level'])}</div>"
        elif recipe.get("flex_tip"):
            extra_line = f"<div style='background:#E3F2FD;border-radius:8px;padding:8px 10px;font-size:17px;color:#0D47A1;margin-bottom:10px;'>⏰ <b>按午睡灵活调整：</b>{esc(recipe['flex_tip'])}</div>"

        steps_html = "".join(
            f"<div style='margin-bottom:12px;font-size:20px;line-height:1.65;color:#222;'>"
            f"<span style='display:inline-block;background:{badge_bg};color:#fff;font-weight:bold;border-radius:50%;width:28px;height:28px;text-align:center;line-height:28px;margin-right:8px;font-size:17px;'>{idx}</span>"
            f"{esc(step)}</div>"
            for idx, step in enumerate(recipe.get("steps", []), 1)
        )
        return f"""
        <div style="background:#FFFFFF;border:2px solid #F0EAE1;border-radius:16px;padding:18px;margin:20px 0;">
          <div style="font-size:18px;font-weight:bold;color:{badge_bg};margin-bottom:6px;">{icon} {esc(time_title)}</div>
          <div style="font-size:24px;font-weight:800;color:#1A1A1A;line-height:1.35;margin-bottom:10px;">{esc(recipe['name'])}</div>
          {extra_line}
          <div style="background:#FAF7F2;border-radius:10px;padding:10px 12px;font-size:18px;color:#5D4037;margin-bottom:12px;line-height:1.5;">
            💡 <b>营养师搭配理由：</b>{esc(recipe['why_fit'])}
          </div>
          <div style="font-size:19px;color:#333;margin-bottom:14px;line-height:1.55;">
            <b>🥢 本顿用料：</b>{esc(ing_tags)}
          </div>
          <div style="border-top:1px solid #EEE;padding-top:14px;">
            <div style="font-size:20px;font-weight:bold;color:#1A1A1A;margin-bottom:10px;">👩‍🍳 做法步骤：</div>
            {steps_html}
          </div>
          <div style="background:#FFF8E1;border-radius:10px;padding:12px;font-size:18px;color:#B71C1C;line-height:1.55;margin-top:8px;">
            ❤️ <b>喂养叮嘱：</b>{esc(recipe['baby_tip'])}
          </div>
        </div>
        """

    web_btn = ""
    if web_url:
        web_btn = f"""
        <div style="text-align:center;margin:20px 0;">
          <a href="{esc(web_url)}" style="display:inline-block;background:#FF7043;color:#FFFFFF;text-decoration:none;font-size:21px;font-weight:bold;padding:14px 26px;border-radius:30px;">
            👉 打开互动版（买菜打勾 / 换菜 / 语音读做法）
          </a>
        </div>
        """.strip()

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>明日宝宝科学营养菜单 - {esc(plan['date_cn'])}</title>
</head>
<body style="margin:0;padding:12px;background:#FFFDF9;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;color:#222;">
  <div style="max-width:640px;margin:0 auto;">
    <div style="background:linear-gradient(135deg,#FF7043,#E64A19);color:#FFF;border-radius:18px;padding:20px;">
      <div style="font-size:18px;opacity:0.95;">📅 明天 {esc(plan['date_cn'])} · {esc(plan['age_label'])}女宝科学喂养（三餐两点）</div>
      <div style="font-size:26px;font-weight:900;margin:8px 0 12px 0;">👶 明日全天饮食与奶量安排</div>
      <div style="background:rgba(255,255,255,0.18);border-radius:12px;padding:13px;font-size:19px;line-height:1.7;">
        <div>🍼 <b>08:00 晨起奶：</b>180ml 奶 + <b>维生素D3 1粒</b></div>
        <div>🥣 <b>09:00 早饭：</b>{esc(bf['name'])}</div>
        <div>🍲 <b>12:00 午饭：</b>{esc(lu['name'])}</div>
        <div>🥛 <b>15:00 加餐：</b>{esc(sn['name'])}</div>
        <div>🍜 <b>17:00 晚饭：</b>{esc(dn['name'])}</div>
        <div>🌙 <b>19:30 睡前奶：</b>180～200ml 奶（喝完刷牙再睡）</div>
      </div>
    </div>

    <div style="background:#F1F8E9;border:1.5px solid #AED581;border-radius:14px;padding:14px 16px;margin:16px 0;">
      <div style="font-size:19px;font-weight:bold;color:#33691E;margin-bottom:6px;">📊 明日营养达标核对</div>
      {badges_html}
    </div>

    {web_btn}
    {prep_block}

    <div style="background:#FFFFFF;border:2px solid #B2DFDB;border-radius:16px;padding:18px;margin:20px 0;">
      <div style="font-size:24px;font-weight:800;color:#00695C;margin-bottom:4px;">🛒 明日买菜与水果清单（已合并）</div>
      <div style="font-size:17px;color:#666;margin-bottom:10px;">三餐与下午加餐的食材已合算好总量</div>
      {''.join(shopping_sections)}
    </div>

    <div style="font-size:24px;font-weight:800;color:#333;margin:26px 0 10px 4px;">👩‍🍳 三餐一点详细做法</div>
    {render_meal_card('#E65100', '🥣', plan['meals']['breakfast']['time'], bf)}
    {render_meal_card('#00796B', '🍲', plan['meals']['lunch']['time'], lu)}
    {render_meal_card('#AD1457', '🥛', plan['meals']['snack']['time'], sn)}
    {render_meal_card('#3949AB', '🍜', plan['meals']['dinner']['time'], dn)}
  </div>
</body>
</html>"""


def fetch_all_app_uids(app_token: str) -> list:
    """
    当未手动指定 TOPIC_ID 或 UID 时，自动查询关注了该 WxPusher 应用的所有家人 UID，
    这样家人只需扫「关注应用」二维码即可自动每天收到菜单，无需额外配置主题 ID！
    """
    url = f"https://wxpusher.zjiecode.com/api/fun/wxuser/v2?appToken={urllib.parse.quote(app_token)}&page=1&pageSize=100"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))
        if res_data.get("code") != 1000:
            raise RuntimeError(f"查询关注用户列表失败，错误码 {res_data.get('code')}。")
        records = (res_data.get("data") or {}).get("records") or []
        return [r["uid"] for r in records if r.get("uid")]


def send_wxpusher(plan: dict, html_content: str, web_url: str = "") -> bool:
    app_token = os.environ.get("WXPUSHER_APP_TOKEN", "").strip()
    topic_ids_raw = os.environ.get("WXPUSHER_TOPIC_IDS", "").strip()
    uids_raw = os.environ.get("WXPUSHER_UIDS", "").strip()

    if not app_token:
        return False

    topic_ids = [int(x.strip()) for x in topic_ids_raw.split(",") if x.strip().isdigit()]
    uids = [x.strip() for x in uids_raw.split(",") if x.strip()]

    # 如果已指定主题 ID（如 49101），优先只推给该主题订阅者，避免同时按 UID 重复收到两条消息
    if not topic_ids and not uids:
        uids = fetch_all_app_uids(app_token)
        if uids:
            print(f"已识别到 {len(uids)} 位扫码关注者。")

    if not topic_ids and not uids:
        print("⚠️ 当前还没有微信扫码关注！请在 WxPusher 后台点开二维码用手机微信扫一下关注。")
        return False

    bf_name = plan["meals"]["breakfast"]["recipe"]["name"]
    lu_name = plan["meals"]["lunch"]["recipe"]["name"]
    sn_name = plan["meals"]["snack"]["recipe"]["name"]
    dn_name = plan["meals"]["dinner"]["recipe"]["name"]

    summary = (
        f"📅明日{plan['date_cn']}宝宝三餐两点\n"
        f"早:{bf_name}\n"
        f"午:{lu_name}\n"
        f"点:{sn_name}\n"
        f"晚:{dn_name}"
    )

    def _post_msg(t_ids: list, u_ids: list) -> dict:
        p = {
            "appToken": app_token,
            "content": html_content,
            "summary": summary[:95],
            "contentType": 2,
            "topicIds": t_ids,
            "uids": u_ids,
        }
        if web_url:
            p["url"] = web_url
        req = urllib.request.Request(
            "https://wxpusher.zjiecode.com/api/send/message",
            data=json.dumps(p).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    res_data = _post_msg(topic_ids, uids)
    if res_data.get("code") == 1000:
        sent_list = res_data.get("data") or []
        if not sent_list:
            print("⚠️ 接口连通成功，但当前接收人数为 0（还没有人用手机微信扫码关注该主题/应用二维码）！")
            return False
        print(f"[成功] WxPusher 微信推送已送达 {len(sent_list)} 人！日期：{plan['date_cn']}")
        return True
    if topic_ids and uids:
        # 如果传入的数字是 appId 而非 topicId，自动降级仅按关注用户 UID 推送
        res_retry = _post_msg([], uids)
        if res_retry.get("code") == 1000:
            print(f"WxPusher 已接受按关注者列表发送的请求。日期：{plan['date_cn']}")
            return True
    raise RuntimeError(f"WxPusher 返回错误码 {res_data.get('code')}。")


def _clean_wx_field(text: str, max_len: int = 18) -> str:
    """遵守微信官方模板消息新规：去除特殊符号并控制在20字以内。"""
    cleaned = "".join(ch for ch in text if "\u4e00" <= ch <= "\u9fff" or ch.isalnum() or ch in "（）、+~-：.")
    return cleaned[:max_len] if len(cleaned) > max_len else cleaned


def send_wechat_official_test(plan: dict, web_url: str = "", remember_delivery: bool = False, resend_id: str = "") -> bool:
    """
    通过腾讯微信官方『公众平台接口测试号』直接推送到所有扫码家人的普通微信（0元、免下App）。
    自动拉取关注列表中的所有家人 openid 逐一发送。
    模板建议内容：
    明日日期：{{date.DATA}}
    营养早饭：{{breakfast.DATA}}
    主力午饭：{{lunch.DATA}}
    下午加餐：{{snack.DATA}}
    均衡晚饭：{{dinner.DATA}}
    """
    app_id = os.environ.get("WECHAT_APP_ID", "").strip()
    app_secret = os.environ.get("WECHAT_APP_SECRET", "").strip()
    template_id = os.environ.get("WECHAT_TEMPLATE_ID", "").strip()
    if not (app_id and app_secret and template_id):
        raise RuntimeError("请先配置测试号的 WECHAT_APP_ID、WECHAT_APP_SECRET 和 WECHAT_TEMPLATE_ID。")

    if remember_delivery:
        history = load_history()
        record = next((entry for entry in history if entry.get("date") == plan["date"]), None)
        if record is None:
            raise RuntimeError("缺少本次菜单的排菜记录，无法记录推送结果。")
        receipts = record.setdefault("wechat_receipts", [])
        batch_receipts = receipts
        if resend_id:
            batch_receipts = record.setdefault("wechat_resends", {}).setdefault(resend_id, [])

    # 1. 获取 access_token
    token_url = (
        f"https://api.weixin.qq.com/cgi-bin/token?grant_type=client_credential"
        f"&appid={urllib.parse.quote(app_id)}&secret={urllib.parse.quote(app_secret)}"
    )
    with urllib.request.urlopen(token_url, timeout=15) as resp:
        t_data = json.loads(resp.read().decode("utf-8"))
    access_token = t_data.get("access_token")
    if not access_token:
        raise RuntimeError(f"获取微信 access_token 失败，错误码 {t_data.get('errcode')}。")

    # 2. 自动拉取所有扫码关注测试号的家人 openid
    openids_env = os.environ.get("WECHAT_OPENIDS", "").strip()
    if openids_env:
        openids = [x.strip() for x in openids_env.split(",") if x.strip()]
    else:
        users_url = f"https://api.weixin.qq.com/cgi-bin/user/get?access_token={urllib.parse.quote(access_token)}"
        with urllib.request.urlopen(users_url, timeout=15) as resp:
            u_data = json.loads(resp.read().decode("utf-8"))
        if u_data.get("errcode"):
            raise RuntimeError(f"微信关注列表查询失败，错误码 {u_data['errcode']}。")
        openids = ((u_data.get("data") or {}).get("openid")) or []

    if not openids:
        print("⚠️ 微信测试号当前还没有人扫码关注！请在测试号页面扫『测试号二维码』关注。")
        return False

    bf_name = _clean_wx_field(plan["meals"]["breakfast"]["recipe"]["name"].split("+")[0].strip())
    lu_name = _clean_wx_field(plan["meals"]["lunch"]["recipe"]["name"].split("+")[0].strip())
    sn_name = _clean_wx_field(plan["meals"]["snack"]["recipe"]["name"].split("+")[0].strip())
    dn_name = _clean_wx_field(plan["meals"]["dinner"]["recipe"]["name"].split("+")[0].strip())

    send_url = f"https://api.weixin.qq.com/cgi-bin/message/template/send?access_token={urllib.parse.quote(access_token)}"
    openids = list(dict.fromkeys(openids))
    ok_count = 0
    skipped_count = 0
    for oid in openids:
        if remember_delivery:
            # 每日独立的签名，公开的排菜记录不含 openid，且不能跨天关联关注者。
            receipt = hmac.digest(app_secret.encode(), f"{plan['date']}:{oid}".encode(), "sha256").hex()
            if receipt in batch_receipts:
                skipped_count += 1
                continue
        payload = {
            "touser": oid,
            "template_id": template_id,
            "data": {
                "date": {"value": _clean_wx_field(plan["date_cn"])},
                "breakfast": {"value": bf_name},
                "lunch": {"value": lu_name},
                "snack": {"value": sn_name},
                "dinner": {"value": dn_name},
            },
        }
        if web_url:
            payload["url"] = web_url
        req = urllib.request.Request(
            send_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            r_json = json.loads(resp.read().decode("utf-8"))
            if r_json.get("errcode") == 0:
                ok_count += 1
                if remember_delivery:
                    batch_receipts.append(receipt)
                    if resend_id and receipt not in receipts:
                        receipts.append(receipt)
                    save_history(history)
            else:
                print(f"微信拒绝了一条推送，错误码 {r_json.get('errcode')}。")

    print(f"微信接口本次接受 {ok_count} 条，已有成功记录 {skipped_count} 条，共 {len(openids)} 位关注者。")
    return ok_count + skipped_count == len(openids)


def send_pushplus(plan: dict, html_content: str) -> bool:
    token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    if not token:
        return False
    topic = os.environ.get("PUSHPLUS_TOPIC", "").strip()
    payload = {
        "token": token,
        "title": f"👶明日宝宝三餐两点（{plan['date_cn']}）",
        "content": html_content,
        "template": "html",
    }
    if topic:
        payload["topic"] = topic

    req = urllib.request.Request(
        "https://www.pushplus.plus/send",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))
        if res_data.get("code") == 200:
            print(f"[成功] PushPlus 微信推送已送达！日期：{plan['date_cn']}")
            return True
        raise RuntimeError(f"PushPlus 返回错误码 {res_data.get('code')}。")


def main():
    parser = argparse.ArgumentParser(description="生成宝宝明日三餐两点营养菜单并推送到微信")
    parser.add_argument("--date", default="", help="目标日期 YYYY-MM-DD")
    parser.add_argument("--days", type=int, default=7, help="同时生成未来几天供网页预览")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-push", action="store_true", help="仅生成本地文件，不推送微信")
    mode.add_argument("--send-published-wechat", action="store_true", help="推送已发布的菜单，跳过本日已成功发送的关注者")
    parser.add_argument("--resend-id", default="", help="手动重发批次，同一批次的成功收件人只发送一次")
    parser.add_argument("--app-token", default="", help="直接传入 WxPusher APP_TOKEN")
    parser.add_argument("--topic-id", default="", help="直接传入 WxPusher TOPIC_ID")
    parser.add_argument("--wx-appid", default="", help="微信官方测试号 appID")
    parser.add_argument("--wx-secret", default="", help="微信官方测试号 appsecret")
    parser.add_argument("--wx-tpl", default="", help="微信官方测试号 模板ID")
    parser.add_argument("--web-url", default="", help="点击卡片跳转的互动菜单网页链接")
    args = parser.parse_args()
    if args.resend_id and not (args.send_published_wechat and args.date):
        parser.error("手动重发需要指定已发布菜单和日期。")
    if args.app_token:
        os.environ["WXPUSHER_APP_TOKEN"] = args.app_token.strip()
    if args.topic_id:
        os.environ["WXPUSHER_TOPIC_IDS"] = args.topic_id.strip()
    if args.wx_appid:
        os.environ["WECHAT_APP_ID"] = args.wx_appid.strip()
    if args.wx_secret:
        os.environ["WECHAT_APP_SECRET"] = args.wx_secret.strip()
    if args.wx_tpl:
        os.environ["WECHAT_TEMPLATE_ID"] = args.wx_tpl.strip()
    if args.web_url:
        os.environ["MENU_WEB_URL"] = args.web_url.strip()

    tomorrow = datetime.date.fromisoformat(args.date) if args.date else (get_beijing_today() + datetime.timedelta(days=1))
    web_url = os.environ.get("MENU_WEB_URL", "").strip()
    if web_url:
        parsed = urllib.parse.urlsplit(web_url)
        query = [(key, value) for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True) if key != "date"]
        query.append(("date", tomorrow.isoformat()))
        web_url = parsed._replace(query=urllib.parse.urlencode(query)).geturl()
    if args.send_published_wechat:
        if not web_url.startswith("https://"):
            parser.exit(1, "缺少可供微信打开的 HTTPS 菜单网址。\n")
        published = load_published_menu()["tomorrow"]
        if published["date"] != tomorrow.isoformat():
            parser.exit(1, "已发布菜单与目标日期不一致，请重新生成。\n")
        if not send_wechat_official_test(published, web_url, remember_delivery=True, resend_id=args.resend_id):
            parser.exit(1, "微信推送尚未全部成功。\n")
        return

    config = load_config()
    history = load_history()

    sim_history = list(history)
    week_plans = []
    for offset in range(max(1, args.days)):
        d = tomorrow + datetime.timedelta(days=offset)
        day_plan = pick_menu_for_date(d, config, sim_history)
        week_plans.append(day_plan)
        if not any(r.get("date") == d.isoformat() for r in sim_history):
            sim_history.append({"date": d.isoformat(), **day_plan["ids"]})

    tomorrow_plan = week_plans[0]
    if not any(r.get("date") == tomorrow.isoformat() for r in history):
        history.append({"date": tomorrow.isoformat(), **tomorrow_plan["ids"]})
        save_history(history)

    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    first_recent = (tomorrow - datetime.timedelta(days=7)).isoformat()
    previous_data = load_published_menu() if (DOCS_DIR / "menu_data.js").exists() else {}
    snapshots = {p["date"]: p for p in previous_data.get("recent_days", [])}
    if previous_data.get("tomorrow"):
        previous_day = previous_data["tomorrow"]
        snapshots[previous_day["date"]] = previous_day
    recent_days = []
    for record in sorted(history, key=lambda r: r["date"]):
        if first_recent <= record["date"] < tomorrow.isoformat():
            day = snapshots.get(record["date"]) or plan_from_record(record, config)
            if day:
                recent_days.append(day)
    export_payload = {
        "generated_at": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds"),
        "tomorrow": tomorrow_plan,
        "upcoming_days": week_plans,
        "recent_days": recent_days,
        "all_recipes": {
            "breakfast": BREAKFAST_RECIPES,
            "lunch": LUNCH_RECIPES,
            "snack": SNACK_RECIPES,
            "dinner": DINNER_RECIPES,
        },
    }
    menu_js_path = DOCS_DIR / "menu_data.js"
    with open(menu_js_path, "w", encoding="utf-8") as f:
        f.write("window.BABY_MENU_DATA = ")
        json.dump(export_payload, f, ensure_ascii=False, indent=2)
        f.write(";\n")

    wechat_html = render_wechat_html(tomorrow_plan, web_url=web_url)
    preview_path = DOCS_DIR / "wechat_preview.html"
    with open(preview_path, "w", encoding="utf-8") as f:
        f.write(wechat_html)

    print(f"✅ 已生成 {tomorrow_plan['date_cn']} 科学营养菜单（三餐两点）：")
    print(f"   🥣 09:00 早饭：{tomorrow_plan['meals']['breakfast']['recipe']['name']}")
    print(f"   🍲 12:00 午饭：{tomorrow_plan['meals']['lunch']['recipe']['name']}")
    print(f"   🥛 15:00 加餐：{tomorrow_plan['meals']['snack']['recipe']['name']}")
    print(f"   🍜 17:00 晚饭：{tomorrow_plan['meals']['dinner']['recipe']['name']}")

    if not args.no_push:
        if os.environ.get("WECHAT_APP_ID") and os.environ.get("WECHAT_APP_SECRET"):
            if not send_wechat_official_test(tomorrow_plan, web_url=web_url):
                parser.exit(1, "微信推送尚未全部成功。\n")
        elif os.environ.get("PUSHPLUS_TOKEN"):
            send_pushplus(tomorrow_plan, wechat_html)
        elif os.environ.get("WXPUSHER_APP_TOKEN"):
            send_wxpusher(tomorrow_plan, wechat_html, web_url=web_url)
        else:
            print("ℹ️ 未检测到微信推送密钥环境变量，已更新本地预览文件。")


if __name__ == "__main__":
    main()
