from django.db import migrations


def load_tiers(apps, schema_editor):
    """Free, Starter, Professional and Enterprise per app, with features and monthly prices (catalogue.py)."""
    from licensing import catalogue

    catalogue.load(apps.get_model("licensing", "Product"), apps.get_model("licensing", "Tier"), all_fields=True)


class Migration(migrations.Migration):
    dependencies = [("licensing", "0009_tier_prices")]
    operations = [migrations.RunPython(load_tiers, migrations.RunPython.noop)]
