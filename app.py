from contextlib import closing
from datetime import date, datetime, timedelta
import os
import re
import sqlite3
import threading
import webbrowser

from flask import Flask, jsonify, render_template, request
import requests

app = Flask(__name__, template_folder=".")
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ecobote.db")
APP_HOST = "127.0.0.1"
APP_PORT = 5000
APP_URL = f"http://{APP_HOST}:{APP_PORT}"

# Demo shelf-life estimates from the purchase date.
# Actual expiry dates printed on food packaging should always take priority.
CATEGORY_SHELF_LIFE = {
    "Vegetables & Fruits": 7,
    "Dairy": 4,
    "Bakery": 4,
    "Meat & Seafood": 2,
    "Packaged": 120,
    "Grains & Pantry": 180,
}

PRODUCT_KEYWORDS = {
    "Vegetables & Fruits": [
        "tomato", "potato", "onion", "carrot", "beans", "cabbage",
        "cauliflower", "spinach", "coriander", "chilli", "capsicum",
        "cucumber", "brinjal", "okra", "ladies finger", "apple",
        "banana", "mango", "orange", "grapes", "papaya", "watermelon",
        "guava", "lemon", "fruit", "vegetable", "veg",
    ],
    "Dairy": [
        "milk", "curd", "yogurt", "paneer", "cheese", "butter",
        "ghee", "cream", "buttermilk",
    ],
    "Bakery": [
        "bread", "bun", "cake", "rusk", "croissant", "pav",
        "muffin", "pastry",
    ],
    "Meat & Seafood": [
        "chicken", "mutton", "fish", "prawn", "egg", "eggs",
        "meat", "seafood", "crab",
    ],
    "Grains & Pantry": [
        "rice", "dal", "lentil", "wheat", "atta", "flour",
        "sugar", "salt", "oats", "rava", "oil",
    ],
}

RECIPE_CATALOG = [
    {
        "title": "Quick Veggie Stir-Fry",
        "keywords": ["carrot", "capsicum", "broccoli", "cabbage", "beans",
                     "onion", "vegetable", "tomato", "brinjal"],
        "tip": "Chop suitable vegetables, cook thoroughly with garlic and spices, and serve hot.",
    },
    {
        "title": "Masala Omelette / Egg Scramble",
        "keywords": ["egg", "eggs", "tomato", "spinach", "onion",
                     "cheese", "mushroom", "coriander", "chilli"],
        "tip": "Cook the vegetables first, add beaten eggs, and cook until the eggs are fully set.",
    },
    {
        "title": "Vegetable / Chicken Soup",
        "keywords": ["potato", "tomato", "carrot", "corn", "peas",
                     "chicken", "pumpkin", "cabbage"],
        "tip": "Simmer suitable ingredients with water or broth and seasonings until fully cooked.",
    },
    {
        "title": "Fruit Smoothie or Lassi",
        "keywords": ["banana", "apple", "mango", "berry", "grapes",
                     "papaya", "milk", "curd", "yogurt"],
        "tip": "Blend fresh, safe-to-eat fruit with milk or curd. Do not use spoiled ingredients.",
    },
    {
        "title": "Vegetable / Paneer Fried Rice",
        "keywords": ["rice", "carrot", "peas", "beans", "capsicum",
                     "paneer", "onion"],
        "tip": "Use properly stored cooked rice and suitable vegetables or paneer; heat thoroughly.",
    },
    {
        "title": "Stuffed Sandwich / Toast",
        "keywords": ["bread", "pav", "bun", "cheese", "tomato",
                     "cucumber", "potato", "butter"],
        "tip": "Fill bread with suitable vegetables or cheese and toast until hot.",
    },
]


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db():
    with closing(get_db()) as conn:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS active_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    storage TEXT NOT NULL DEFAULT 'Fridge',
                    quantity TEXT NOT NULL,
                    purchase_date TEXT NOT NULL,
                    expiry_date TEXT NOT NULL,
                    reminder_enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    logged_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS shopping_list (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Packaged',
                    reason TEXT NOT NULL DEFAULT 'Manual',
                    checked INTEGER NOT NULL DEFAULT 0
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_active_expiry ON active_items(expiry_date)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_shopping_checked ON shopping_list(checked)"
            )


def compute_exact_expiry(category, purchase_date_str):
    purchase_dt = datetime.strptime(purchase_date_str, "%Y-%m-%d").date()
    days = CATEGORY_SHELF_LIFE.get(category, 7)
    return (purchase_dt + timedelta(days=days)).isoformat()


def _contains_term(haystack, term):
    pattern = r"\b" + re.escape(term.lower()) + r"\b"
    return re.search(pattern, haystack.lower()) is not None


def detect_category(product_name):
    typed = (product_name or "").strip()
    if not typed:
        return "Packaged"
    for category, words in PRODUCT_KEYWORDS.items():
        if any(_contains_term(typed, word) for word in words):
            return category
    return "Packaged"


def build_recipes(items):
    if not items:
        return []

    suggestions = []
    for recipe in RECIPE_CATALOG:
        matched = [
            item["name"] for item in items
            if any(_contains_term(item["name"], keyword)
                   for keyword in recipe["keywords"])
        ]
        if matched:
            suggestions.append({
                "title": recipe["title"],
                "uses": sorted(set(matched)),
                "tip": recipe["tip"],
            })

    if not suggestions:
        suggestions.append({
            "title": "Quick Mixed Pantry Bowl",
            "uses": [item["name"] for item in items[:4]],
            "tip": "Combine only safe, suitable ingredients with basic spices or grains.",
        })
    return suggestions


@app.route("/")
def index():
    return render_template(
        "ecobote_index.html",
        shelf_life_map=CATEGORY_SHELF_LIFE,
        product_keywords=PRODUCT_KEYWORDS,
    )


@app.route("/api/state", methods=["GET"])
def get_state():
    today = date.today()
    with closing(get_db()) as conn:
        rows = conn.execute(
            "SELECT * FROM active_items ORDER BY expiry_date ASC, id DESC"
        ).fetchall()
        hist_rows = conn.execute(
            "SELECT * FROM history ORDER BY id DESC LIMIT 30"
        ).fetchall()
        all_hist = conn.execute("SELECT status FROM history").fetchall()
        shop_rows = conn.execute(
            "SELECT * FROM shopping_list ORDER BY checked ASC, id DESC"
        ).fetchall()

    active_list = []
    safe_items = []
    expiring_soon = []
    for row in rows:
        exp_dt = datetime.strptime(row["expiry_date"], "%Y-%m-%d").date()
        days_left = (exp_dt - today).days
        is_expired = days_left < 0
        item = {
            "id": row["id"],
            "name": row["name"],
            "category": row["category"],
            "storage": row["storage"],
            "quantity": row["quantity"],
            "purchase_date": row["purchase_date"],
            "expiry_date": row["expiry_date"],
            "reminder_enabled": bool(row["reminder_enabled"]),
            "days_left": days_left,
            "expired": is_expired,
        }
        active_list.append(item)
        if not is_expired:
            safe_items.append(item)
            if days_left <= 3:
                expiring_soon.append(item)

    recipe_source = expiring_soon if expiring_soon else safe_items
    history = [dict(row) for row in hist_rows]
    shopping = [dict(row) for row in shop_rows]

    consumed_count = sum(1 for row in all_hist if row["status"] == "Consumed")
    wasted_count = sum(1 for row in all_hist if row["status"] == "Wasted")
    total_logged = consumed_count + wasted_count
    saved_pct = round(consumed_count / total_logged * 100) if total_logged else 100
    waste_pct = round(wasted_count / total_logged * 100) if total_logged else 0

    return jsonify({
        "active_items": active_list,
        "recipes": build_recipes(recipe_source),
        "using_expiring": bool(expiring_soon),
        "history": history,
        "shopping": shopping,
        "stats": {
            "total_items": len(active_list),
            "expiring_soon": len(expiring_soon),
            "consumed": consumed_count,
            "wasted": wasted_count,
            "saved_pct": saved_pct,
            "waste_pct": waste_pct,
        },
    })


@app.route("/api/barcode/<barcode>", methods=["GET"])
def api_barcode(barcode):
    clean_code = "".join(char for char in barcode if char.isalnum())
    if not clean_code:
        return jsonify({"found": False, "message": "Invalid barcode"}), 400

    try:
        response = requests.get(
            f"https://world.openfoodfacts.org/api/v0/product/{clean_code}.json",
            headers={"User-Agent": "EcoBote/1.0 (local-app)"},
            timeout=6,
        )
        response.raise_for_status()
        payload = response.json()

        if payload.get("status") == 1:
            product = payload.get("product", {})
            raw_categories = (product.get("categories") or "").lower()

            if any(word in raw_categories for word in ["fruit", "vegetable", "produce"]):
                category = "Vegetables & Fruits"
            elif any(word in raw_categories for word in ["dairy", "milk", "yogurt", "cheese", "curd"]):
                category = "Dairy"
            elif any(word in raw_categories for word in ["bread", "bakery", "cake", "bun"]):
                category = "Bakery"
            elif any(word in raw_categories for word in ["meat", "poultry", "fish", "seafood"]):
                category = "Meat & Seafood"
            elif any(word in raw_categories for word in ["grain", "rice", "flour", "lentil", "pulse"]):
                category = "Grains & Pantry"
            else:
                category = "Packaged"

            name = (
                product.get("product_name")
                or product.get("product_name_en")
                or f"Item ({clean_code})"
            )
            quantity = product.get("quantity") or "1 unit"
            today_str = date.today().isoformat()
            expiry_date = compute_exact_expiry(category, today_str)

            return jsonify({
                "found": True,
                "name": name,
                "quantity": quantity,
                "category": category,
                "expiry_date": expiry_date,
            })

        return jsonify({
            "found": False,
            "message": "Product not found. Enter details manually.",
        })
    except requests.RequestException:
        return jsonify({
            "found": False,
            "message": "Could not reach barcode database. Enter details manually.",
        })
    except ValueError:
        return jsonify({
            "found": False,
            "message": "Invalid response from barcode database. Enter details manually.",
        })


@app.route("/api/items", methods=["POST"])
def add_item():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    category = data.get("category") or detect_category(name)
    storage = data.get("storage") or "Fridge"
    quantity = (data.get("quantity") or "1 unit").strip()
    purchase_date = data.get("purchase_date") or date.today().isoformat()
    expiry_date = data.get("expiry_date") or compute_exact_expiry(category, purchase_date)
    reminder_enabled = 1 if data.get("reminder_enabled", True) else 0

    if not name:
        return jsonify({"error": "Product name is required"}), 400
    if category not in CATEGORY_SHELF_LIFE:
        return jsonify({"error": "Invalid category"}), 400

    try:
        datetime.strptime(purchase_date, "%Y-%m-%d")
        datetime.strptime(expiry_date, "%Y-%m-%d")
    except ValueError:
        return jsonify({"error": "Dates must use YYYY-MM-DD format"}), 400

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    with closing(get_db()) as conn:
        with conn:
            conn.execute("""
                INSERT INTO active_items
                (name, category, storage, quantity, purchase_date, expiry_date,
                 reminder_enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                name, category, storage, quantity, purchase_date, expiry_date,
                reminder_enabled, now_str,
            ))
            conn.execute("""
                INSERT INTO history (name, category, quantity, status, logged_at)
                VALUES (?, ?, ?, ?, ?)
            """, (name, category, quantity, f"Added (Exp: {expiry_date})", now_str))

    return jsonify({"ok": True}), 201


@app.route("/api/items/<int:item_id>/log", methods=["POST"])
def log_item(item_id):
    data = request.get_json(silent=True) or {}
    status = data.get("status", "Consumed")
    add_to_shop = bool(data.get("add_to_shopping", False))
    if status not in ("Consumed", "Wasted"):
        return jsonify({"error": "Invalid status"}), 400

    with closing(get_db()) as conn:
        with conn:
            row = conn.execute(
                "SELECT * FROM active_items WHERE id = ?", (item_id,)
            ).fetchone()
            if not row:
                return jsonify({"error": "Item not found"}), 404

            conn.execute("""
                INSERT INTO history (name, category, quantity, status, logged_at)
                VALUES (?, ?, ?, ?, ?)
            """, (
                row["name"], row["category"], row["quantity"], status,
                datetime.now().strftime("%Y-%m-%d %H:%M"),
            ))
            conn.execute("DELETE FROM active_items WHERE id = ?", (item_id,))

            if add_to_shop:
                conn.execute("""
                    INSERT INTO shopping_list (name, category, reason, checked)
                    VALUES (?, ?, ?, 0)
                """, (row["name"], row["category"], f"After {status}"))

    return jsonify({"ok": True})


@app.route("/api/shopping", methods=["POST"])
def add_shopping():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Item name is required"}), 400

    category = data.get("category") or detect_category(name)
    if category not in CATEGORY_SHELF_LIFE:
        category = "Packaged"

    with closing(get_db()) as conn:
        with conn:
            conn.execute("""
                INSERT INTO shopping_list (name, category, reason, checked)
                VALUES (?, ?, ?, 0)
            """, (name, category, "Restock"))

    return jsonify({"ok": True}), 201


@app.route("/api/shopping/<int:shop_id>/toggle", methods=["PATCH"])
def toggle_shopping(shop_id):
    with closing(get_db()) as conn:
        with conn:
            row = conn.execute(
                "SELECT checked FROM shopping_list WHERE id = ?", (shop_id,)
            ).fetchone()
            if not row:
                return jsonify({"error": "Shopping item not found"}), 404
            new_value = 0 if row["checked"] else 1
            conn.execute(
                "UPDATE shopping_list SET checked = ? WHERE id = ?",
                (new_value, shop_id),
            )

    return jsonify({"ok": True})


def open_browser_once():
    threading.Timer(1.0, lambda: webbrowser.open(APP_URL)).start()


init_db()

if __name__ == "__main__":
    debug_enabled = os.getenv("FLASK_DEBUG", "1") == "1"
    # When Werkzeug reloader is active, only open the browser on the child process.
    if not debug_enabled or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        open_browser_once()
    app.run(host=APP_HOST, port=APP_PORT, debug=debug_enabled)