from django import forms
from django.conf import settings

from licensing.models import Product

from .models import Agent, HoldReason, TicketType


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class FilesField(forms.FileField):
    widget = MultipleFileInput

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("required", False)
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        files = [f for f in (data if isinstance(data, (list, tuple)) else [data]) if f]
        if len(files) > 5:
            raise forms.ValidationError("Attach at most 5 files.")
        for f in files:
            if f.size > settings.SUPPORT_MAX_FILE_MB * 1024 * 1024:
                raise forms.ValidationError(f"{f.name} is larger than {settings.SUPPORT_MAX_FILE_MB} MB.")
        return files


def product_choices():
    return [("", "Choose…")] + [(p.code, p.name) for p in Product.objects.filter(active=True).order_by("name")] + [
        ("other", "Something else")]


class TypeChoice(forms.ModelChoiceField):
    """Ticket types as radio buttons, each with its short description."""

    widget = forms.RadioSelect

    def __init__(self, **kwargs):
        super().__init__(queryset=TicketType.objects.filter(active=True), empty_label=None, **kwargs)

    def label_from_instance(self, obj):
        return f"{obj.name} – {obj.description}" if obj.description else obj.name


class RequestForm(forms.Form):
    ticket_type = TypeChoice(label="What kind of request is it?")
    name = forms.CharField(label="Your name", max_length=200)
    email = forms.EmailField(label="Email", help_text="We reply to this address.")
    company = forms.CharField(label="Company", max_length=200, required=False)
    product = forms.ChoiceField(label="Which app?", choices=())
    account_ref = forms.CharField(label="Account", max_length=100, required=False, widget=forms.HiddenInput)
    org_id = forms.CharField(label="Org ID", max_length=20, required=False,
                             help_text="If you have one, e.g. ORG-00001 (on the app's Subscription page).")
    subject = forms.CharField(label="Subject", max_length=200)
    body = forms.CharField(label="What do you need help with?", widget=forms.Textarea(attrs={"rows": 7}))
    files = FilesField(label="Screenshots or files", help_text=f"Up to 5 files, {settings.SUPPORT_MAX_FILE_MB} MB each.")
    website = forms.CharField(required=False, widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].choices = product_choices()


class EmailForm(forms.Form):
    email = forms.EmailField(label="Email")


class CodeForm(forms.Form):
    code = forms.CharField(label="Code", max_length=6, min_length=6,
                           widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}))


class ReplyForm(forms.Form):
    body = forms.CharField(label="Your reply", widget=forms.Textarea(attrs={"rows": 5}))
    files = FilesField(label="Files")


class AgentReplyForm(forms.Form):
    body = forms.CharField(label="Message", widget=forms.Textarea(attrs={"rows": 6}))
    internal = forms.BooleanField(label="Internal note (the customer does not see it)", required=False)
    files = FilesField(label="Files")


class HoldForm(forms.Form):
    reason = forms.ModelChoiceField(queryset=HoldReason.objects.filter(active=True), empty_label="Choose a reason…")
    note = forms.CharField(max_length=300, required=False)


class CloseForm(forms.Form):
    resolution = forms.CharField(label="Resolution", widget=forms.Textarea(attrs={"rows": 4}))
    tell_customer = forms.BooleanField(label="Email the resolution to the customer", required=False, initial=True)


class AssignForm(forms.Form):
    agent = forms.ModelChoiceField(queryset=Agent.objects.filter(active=True), required=False,
                                   empty_label="Nobody (unassigned)")


class TicketTypeForm(forms.Form):
    ticket_type = forms.ModelChoiceField(queryset=TicketType.objects.filter(active=True), required=False,
                                         label="Type", empty_label="Not set")


class DeskTicketForm(forms.Form):
    email = forms.EmailField(label="Customer's email")
    ticket_type = forms.ModelChoiceField(queryset=TicketType.objects.filter(active=True), label="Type",
                                         empty_label="Choose…")
    name = forms.CharField(label="Name", max_length=200, required=False)
    company = forms.CharField(label="Company", max_length=200, required=False)
    product = forms.ChoiceField(label="App", choices=(), required=False)
    account_ref = forms.CharField(label="Account", max_length=100, required=False)
    org_id = forms.CharField(label="Org ID", max_length=20, required=False)
    subject = forms.CharField(label="Subject", max_length=200)
    body = forms.CharField(label="First message to the customer", widget=forms.Textarea(attrs={"rows": 5}),
                           help_text="Emailed to the customer with the reference, e.g. what you took down on the phone.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].choices = product_choices()
