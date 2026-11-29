from django.db import migrations


def lower_case(apps, schema_editor):
    """Store customer emails lower case. One that would clash with another customer (the same email in other
    capitals) is left alone: merge those in the admin (Customers → Merge selected customers)."""
    Customer = apps.get_model("licensing", "Customer")
    for customer in Customer.objects.all():
        email = (customer.email or "").strip().lower()
        if email != customer.email and not Customer.objects.filter(email=email).exclude(pk=customer.pk).exists():
            customer.email = email
            customer.save(update_fields=["email"])


class Migration(migrations.Migration):
    dependencies = [("licensing", "0006_email_codes")]
    operations = [migrations.RunPython(lower_case, migrations.RunPython.noop)]
