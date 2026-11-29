"""The agreed products and tiers. First loaded by migration 0002 (25 Nov 2026); the tiers below (agreed 29 Nov 2026,
"Pricing Tiers" doc) by migration 0010. Later changes go in the admin or a new data migration.

- Four tiers per app: Free, Starter, Professional, Enterprise. The codes (safety-t1 ...) stay as they were, so
  licences and certificates already out there keep working.
- Each tier is "everything in the one before, plus ...": `features` lists every feature the tier includes; the store
  shows only what it adds. Features every tier has (security, POPIA controls ...) are not listed: the apps always
  allow them.
- Limits: a name → maximum map, None = unlimited. Over a limit, the app is read-only (view, export, download only)
  until the account is back under it or has a bigger licence.
- Prices in USD: yearly costs the same as 10 months.
"""

SAFETY_STARTER = ["safety_file_reports", "reports", "import_export"]
SAFETY_PRO = SAFETY_STARTER + ["print_changes", "scheduled_reports", "custom_notifications", "custom_fields"]
SAFETY_ENTERPRISE = SAFETY_PRO + ["multi_account", "priority_support"]

CASHFLOW_STARTER = ["import_export"]
CASHFLOW_PRO = CASHFLOW_STARTER + ["salary_lines", "change_history"]
CASHFLOW_ENTERPRISE = CASHFLOW_PRO + ["multi_account", "priority_support"]

# (code, name, limits, features, yearly USD, monthly USD, free)
PRODUCTS = [
    {
        "code": "pi-safety",
        "name": "Safety Compliance Insight",
        "limit_names": ["org_units", "resources", "users", "safety_file_indexes"],
        "tiers": [
            ("safety-t1", "Free", {"org_units": 5, "resources": 10, "users": 2, "safety_file_indexes": 1},
             [], "0", "0", True),
            ("safety-t2", "Starter", {"org_units": 15, "resources": 25, "users": 5, "safety_file_indexes": None},
             SAFETY_STARTER, "148", "15", False),
            ("safety-t3", "Professional", {"org_units": 50, "resources": 75, "users": 15, "safety_file_indexes": None},
             SAFETY_PRO, "298", "30", False),
            ("safety-t4", "Enterprise", {"org_units": 500, "resources": 750, "users": None,
                                         "safety_file_indexes": None},
             SAFETY_ENTERPRISE, "748", "75", False),
        ],
    },
    {
        "code": "pi-cashflow",
        "name": "PI-Cashflow Management",
        "limit_names": ["users", "cashflow_lines"],
        "tiers": [
            ("cashflow-t1", "Free", {"users": 1, "cashflow_lines": 50}, [], "0", "0", True),
            ("cashflow-t2", "Starter", {"users": 3, "cashflow_lines": 200}, CASHFLOW_STARTER, "148", "15", False),
            ("cashflow-t3", "Professional", {"users": 5, "cashflow_lines": 400}, CASHFLOW_PRO, "248", "25", False),
            ("cashflow-t4", "Enterprise", {"users": 25, "cashflow_lines": 2000}, CASHFLOW_ENTERPRISE, "448", "45",
             False),
        ],
    },
]


def load(Product, Tier, all_fields=False):
    """Write the catalogue. Migration 0002 runs before the newer fields exist, so it writes only the first ones."""
    for spec in PRODUCTS:
        product, _ = Product.objects.update_or_create(
            code=spec["code"], defaults={"name": spec["name"], "limit_names": spec["limit_names"]}
        )
        for order, (code, name, limits, features, year, month, free) in enumerate(spec["tiers"], start=1):
            values = {"product": product, "name": name, "order": order, "limits": limits, "price_usd": year,
                      "interval": "year", "is_free": free}
            if all_fields:
                values.update(features=features, price_month_usd=month)
            Tier.objects.update_or_create(code=code, defaults=values)
