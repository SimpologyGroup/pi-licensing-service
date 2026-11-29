"""My Profile on the support desk: an agent's own name, email, photo, new-ticket emails and password.
The photo is kept like in the apps (core/profile.py): a centred square JPEG of 256 px, the old file deleted."""
from io import BytesIO

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.core.files.base import ContentFile
from django.shortcuts import redirect, render

PHOTO_SIZE = 256
MAX_UPLOAD = 10 * 1024 * 1024


def square_jpeg(upload):
    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(Image.open(upload))
    if img.mode not in ("RGB", "L"):
        background = Image.new("RGB", img.size, "white")
        background.paste(img, mask=img.convert("RGBA").split()[-1])
        img = background
    img = ImageOps.fit(img.convert("RGB"), (PHOTO_SIZE, PHOTO_SIZE), Image.LANCZOS)
    out = BytesIO()
    img.save(out, "JPEG", quality=88)
    return ContentFile(out.getvalue())


def check_photo(upload):
    from PIL import Image, UnidentifiedImageError

    if upload.size > MAX_UPLOAD:
        raise forms.ValidationError("The photo is too large (10 MB at most).")
    try:
        Image.open(upload).verify()
    except (UnidentifiedImageError, OSError, ValueError):
        raise forms.ValidationError("This picture could not be read. Try a JPEG or PNG.")
    finally:
        upload.seek(0)


def change_photo(agent, upload=None, remove=False):
    old = agent.photo.name if agent.photo else ""
    if upload:
        check_photo(upload)
        try:
            content = square_jpeg(upload)
        except Exception:  # noqa: BLE001 - Pillow could not read it after all
            raise forms.ValidationError("This picture could not be read. Try a JPEG or PNG.")
        agent.photo.save(f"agent-{agent.pk}.jpg", content, save=False)
    elif remove:
        agent.photo = ""
    agent.save()
    if old and old != (agent.photo.name if agent.photo else ""):
        agent.photo.storage.delete(old)


class ProfileForm(forms.Form):
    first_name = forms.CharField(label="Name", max_length=150)
    last_name = forms.CharField(label="Surname", max_length=150, required=False)
    email = forms.EmailField(label="Email", help_text="New-ticket alerts go to this address, and your replies by "
                                                      "email are recognised by it.")
    photo = forms.FileField(label="Photo", required=False, widget=forms.ClearableFileInput(attrs={"accept": "image/*"}),
                            help_text="Shown next to your name and on your replies on the desk. Cropped to a square.")
    remove_photo = forms.BooleanField(required=False)
    notify = forms.BooleanField(label="Email me new tickets", required=False,
                                help_text="New tickets that nobody has yet are emailed to you.")

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if get_user_model().objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError("Another login already uses this email.")
        return email

    def clean_photo(self):
        upload = self.cleaned_data.get("photo")
        if upload:
            check_photo(upload)
        return upload


def _ctx(**extra):
    from django.conf import settings

    return {"company": settings.STORE_COMPANY, "support_email": settings.SUPPORT_EMAIL, **extra}


def profile(request):
    agent, user = request.agent, request.user
    form = ProfileForm(request.POST or None, request.FILES or None, user=user, initial={
        "first_name": user.first_name, "last_name": user.last_name, "email": user.email, "notify": agent.notify})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        user.first_name, user.last_name, user.email = d["first_name"].strip(), d["last_name"].strip(), d["email"]
        user.save(update_fields=["first_name", "last_name", "email"])
        agent.notify = d["notify"]
        try:
            change_photo(agent, upload=d["photo"], remove=d["remove_photo"])
        except forms.ValidationError as exc:
            form.add_error("photo", exc)
        else:
            messages.success(request, "Your profile is saved.")
            return redirect("desk_profile")
    return render(request, "support/desk_profile.html", _ctx(form=form, agent=agent))


def password(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    for field in form.fields.values():
        field.help_text = ""
    if request.method == "POST" and form.is_valid():
        form.save()
        update_session_auth_hash(request, form.user)
        messages.success(request, "Your password is changed.")
        return redirect("desk_profile")
    return render(request, "support/desk_password.html", _ctx(form=form, agent=request.agent))
