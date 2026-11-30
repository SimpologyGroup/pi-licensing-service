from django.db import migrations

TYPES = [
    ("Incident", 1, "Something isn't working."),
    ("Request", 2, "A question, or something to do for you, like adding a user or changing an account."),
    ("Feature Request", 3, "Something new you'd like added to the app."),
]


def add(apps, schema_editor):
    TicketType = apps.get_model("support", "TicketType")
    for name, order, description in TYPES:
        TicketType.objects.get_or_create(name=name, defaults={"order": order, "description": description})


class Migration(migrations.Migration):
    dependencies = [("support", "0004_ticket_types")]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
