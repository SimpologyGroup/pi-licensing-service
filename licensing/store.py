"""The public store: plans per product, a short details form, then Paddle's checkout, and the Paddle webhook.

Plans, prices, limits and features come from the Product and Tier tables (data, never code). Each tier has a yearly
and a monthly price; it can be bought for a period once that price has a Paddle price id (`provider_price_id`,
`provider_price_id_month`) and the store has a Paddle client-side token; otherwise it shows "Coming soon". Each plan
lists what it adds to the one before ("Everything in Starter, plus ...").
"""

import json
import logging

from django import forms
from django.conf import settings
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import paddle, services
from .models import Product, Tier

log = logging.getLogger(__name__)

# How each limit is shown in the store. A counter not listed here is shown by its name.
LIMIT_LABELS = {
    "org_units": "Clients, business units and sites",
    "resources": "People, vehicles and tools",
    "users": "Users",
    "cashflow_lines": "Cash flow lines",
    "safety_file_indexes": "Safety file indexes",
}

# What every tier has (the Free card lists it), and how each feature name in Tier.features is shown, per product.
FREE_INCLUDES = {
    "pi-safety": [
        "Requirements at client, business unit and site level",
        "Evidence documents with versions, issue and expiry dates",
        "Status at a glance: Valid, Expiring Soon, Expired, Missing",
        "Dashboard and Clients and Sites overview",
        "Company-wide documents (letter of good standing, B-BBEE and so on)",
        "Expiry reminder emails",
        "Key contacts and subcontractors",
        "Safety file PDF for one safety file index",
        "Two-factor sign-in, restricted personal data controls, change log and security log",
        "User Guide and FAQ",
        "One Org ID across all Performance Insight applications",
    ],
    "pi-cashflow": [
        "Cash-flow forecast with events and categories",
        "Scenarios",
        "Archiving lines",
        "Two-factor sign-in and security log",
        "One Org ID across all Performance Insight applications",
    ],
}
FEATURE_LABELS = {
    "pi-safety": {
        "safety_file_reports": "Generated reports in safety files (workers list, equipment list, contacts, "
                               "subcontractors, expiry matrix)",
        "reports": "Reports page: Upcoming Expiries and Compliance Status, with PDF and Excel export",
        "import_export": "Import from Excel, and export of all the account's data",
        "print_changes": "Print Changes: only the changed sections of a safety file, for updating paper files",
        "scheduled_reports": "Scheduled report emails (weekly or monthly)",
        "custom_notifications": "Custom notification types: choose which documents, when, and who gets the emails",
        "custom_fields": "Custom fields per resource category",
    },
    "pi-cashflow": {
        "import_export": "Import and export to Excel",
        "salary_lines": "Salary lines, visible only to chosen people",
        "change_history": "Change history on every line",
    },
    "*": {
        "multi_account": "Several accounts for separate companies in a group, under one Org ID",
        "priority_support": "Priority support",
    },
}
PERIODS = {"year": "yearly", "month": "monthly"}


def feature_label(product: Product, name: str) -> str:
    return (FEATURE_LABELS.get(product.code, {}).get(name) or FEATURE_LABELS["*"].get(name)
            or name.replace("_", " ").capitalize())


def period_of(request) -> str:
    return "month" if request.GET.get("period") == "month" else "year"


def price_id(tier: Tier, period: str) -> str:
    return tier.provider_price_id_month if period == "month" else tier.provider_price_id


def store_open() -> bool:
    return bool(settings.PADDLE_CLIENT_TOKEN)


def can_buy(tier: Tier, period: str = "year") -> bool:
    return store_open() and tier.active and not tier.is_free and bool(price_id(tier, period))


def limit_rows(product: Product, tier: Tier) -> list:
    rows = []
    for name in product.limit_names:
        value = (tier.limits or {}).get(name)
        rows.append({"label": LIMIT_LABELS.get(name, name.replace("_", " ").capitalize()),
                     "value": "Unlimited" if value is None else f"{value:,}".replace(",", " ")})
    return rows


def _money(value) -> str:
    return f"{value:,.0f}".replace(",", " ")


def plan(tier: Tier, period: str = "year", before: Tier = None) -> dict:
    """A tier as the store shows it: limits, prices, and the features it adds to the tier before it."""
    had = set((before.features or []) if before else [])
    adds = [feature_label(tier.product, f) for f in (tier.features or []) if f not in had]
    return {"tier": tier, "limits": limit_rows(tier.product, tier), "can_buy": can_buy(tier, period),
            "price": _money(tier.price_month_usd if period == "month" else tier.price_usd),
            "price_year": _money(tier.price_usd), "price_month": _money(tier.price_month_usd),
            "before": before, "adds": adds,
            "includes": FREE_INCLUDES.get(tier.product.code, []) if tier.is_free else []}


def _base(request, **extra):
    return {"support": settings.STORE_SUPPORT_EMAIL, "company": settings.STORE_COMPANY, "open": store_open(),
            **extra}


def index(request):
    period = period_of(request)
    products = []
    for product in Product.objects.filter(active=True).order_by("name"):
        tiers, before = [], None
        for t in product.tiers.filter(active=True).order_by("order"):
            tiers.append(plan(t, period, before))
            before = t
        if tiers:
            products.append({"product": product, "plans": tiers})
    return render(request, "licensing/store/index.html", _base(request, products=products, period=period))


class DetailsForm(forms.Form):
    email = forms.EmailField(label="Email", help_text="The licence is sent here. Use the email you sign in with.")
    name = forms.CharField(label="Your name", max_length=200)
    org = forms.CharField(label="Organisation", max_length=200, required=False,
                          help_text="Your company's name.")
    org_id = forms.CharField(label="Org ID (if you have one)", max_length=20, required=False,
                             help_text="Shown on your app's Subscription page, e.g. ORG-00012.")

    def clean_org_id(self):
        value = "".join(self.cleaned_data.get("org_id", "").split()).upper()
        if value and services.find_organisation(value) is None:
            raise forms.ValidationError("We don't know this Org ID. Check it, or leave it empty.")
        return value

    def clean(self):
        data = super().clean()
        if not data.get("org") and not data.get("org_id"):
            customer = services.Customer.objects.filter(
                email=services.normalise_email(data.get("email", ""))).first() if data.get("email") else None
            if not (customer and customer.organisation_id):
                self.add_error("org", "Type your organisation's name, or its Org ID.")
        return data


def buy(request, tier_code):
    tier = Tier.objects.select_related("product").filter(code=tier_code, active=True, is_free=False).first()
    if tier is None or not tier.product.active:
        raise Http404("No such plan.")
    period = period_of(request)
    form = DetailsForm(request.POST or None)
    checkout = None
    if request.method == "POST" and form.is_valid() and can_buy(tier, period):
        data = form.cleaned_data
        checkout = {
            "environment": settings.PADDLE_ENV,
            "token": settings.PADDLE_CLIENT_TOKEN,
            "items": [{"priceId": price_id(tier, period), "quantity": 1}],
            "customer": {"email": data["email"]},
            "customData": {"email": data["email"], "name": data["name"], "org": data["org"],
                           "org_id": data["org_id"], "tier": tier.code, "period": period},
            "successUrl": request.build_absolute_uri(reverse("store_thanks")) + f"?plan={tier.code}",
        }
    return render(request, "licensing/store/buy.html", _base(
        request, plan=plan(tier, period), product=tier.product, form=form, checkout=checkout, period=period))


def thanks(request):
    tier = Tier.objects.select_related("product").filter(code=request.GET.get("plan", "")).first()
    return render(request, "licensing/store/thanks.html", _base(request, tier=tier))


@csrf_exempt
@require_POST
def paddle_webhook(request):
    body = request.body
    try:
        paddle.verify_signature(body, request.headers.get("Paddle-Signature", ""))
    except paddle.BadSignature as exc:
        log.warning("Paddle webhook refused: %s", exc)
        return HttpResponse("Bad signature.", status=401)
    try:
        payload = json.loads(body)
    except ValueError:
        return HttpResponseBadRequest("Not JSON.")
    if not payload.get("event_id"):
        return HttpResponseBadRequest("No event id.")
    event, _ = paddle.record(payload)
    if event.processed:
        return HttpResponse("Already done.")
    try:
        result = paddle.process(event)
    except Exception as exc:  # Paddle retries on an error: keep the reason on the event for the admin
        log.exception("Paddle webhook %s failed", event.event_id)
        event.result = f"Failed: {exc}"[:300]
        event.save(update_fields=["result"])
        return HttpResponse("Failed; will be retried.", status=500)
    # Waiting for the customer: answer with an error so Paddle sends it again a little later.
    return HttpResponse(result, status=503 if event.processed is None else 200)
