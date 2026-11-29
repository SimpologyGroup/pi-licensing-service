from django.db import migrations

REASONS = [
    ("Waiting on customer", 1, True),
    ("Waiting on a third party", 2, False),
    ("Waiting on a fix or new version", 3, False),
    ("Scheduled for later", 4, False),
]


def add(apps, schema_editor):
    HoldReason = apps.get_model("support", "HoldReason")
    for name, order, customer in REASONS:
        HoldReason.objects.get_or_create(name=name, defaults={"order": order, "waits_on_customer": customer})


class Migration(migrations.Migration):
    dependencies = [("support", "0001_support_desk")]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
