"""Public support pages (/support/) and the agents' desk (/desk/)."""
import hashlib
import hmac
import secrets
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.core import signing
from django.core.cache import cache
from django.core.mail import send_mail
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import services
from .forms import (AgentReplyForm, AssignForm, CloseForm, CodeForm, DeskTicketForm, EmailForm, HoldForm, ReplyForm,
                    RequestForm, TicketTypeForm)
from .models import Agent, Attachment, HoldReason, PortalCode, Ticket, TicketType

PORTAL_HOURS = 24
CODE_MINUTES = 15


def _base(**extra):
    return {"company": settings.STORE_COMPANY, "support_email": settings.SUPPORT_EMAIL, **extra}


def _ip(request):
    return (request.META.get("HTTP_X_FORWARDED_FOR") or request.META.get("REMOTE_ADDR") or "").split(",")[0].strip()


def _too_many(key: str, limit: int) -> bool:
    """Counts per hour in the cache: True once `limit` is passed."""
    count = cache.get(key, 0) + 1
    cache.set(key, count, 3600)
    return count > limit


# -- customers: new request -----------------------------------------------------------------------

@require_http_methods(["GET", "POST"])
def new_request(request):
    """The public request form. The apps' Help links fill in app, account, org ID, name and email."""
    if request.method == "POST":
        form = RequestForm(request.POST, request.FILES)
        started = None
        try:
            started = signing.loads(request.POST.get("t", ""), salt="support-form", max_age=86400)
        except signing.BadSignature:
            pass
        if form.is_valid():
            data = form.cleaned_data
            email = data["email"].lower()
            too_fast = started is None or timezone.now().timestamp() - started < 3
            if data["website"] or too_fast:  # a bot filled the hidden field or sent the form at once
                return redirect("support_thanks")
            if (_too_many(f"support-ip-{_ip(request)}", settings.SUPPORT_REQUESTS_PER_HOUR * 2)
                    or Ticket.objects.filter(email=email, created__gte=timezone.now() - timedelta(hours=1))
                    .count() >= settings.SUPPORT_REQUESTS_PER_HOUR):
                form.add_error(None, "Too many requests just now. Please try again in an hour, or email "
                                     f"{settings.SUPPORT_EMAIL}.")
            else:
                ticket = services.open_ticket(
                    email=email, name=data["name"], company=data["company"], subject=data["subject"],
                    body=data["body"], product=None if data["product"] == "other" else data["product"],
                    account_ref=data["account_ref"], org_id=data["org_id"],
                    source=Ticket.APP if data["account_ref"] else Ticket.WEB, files=data["files"],
                    ticket_type=data["ticket_type"])
                request.session["support_sent"] = ticket.ref
                return redirect("support_thanks")
    else:
        g = request.GET
        form = RequestForm(initial={"name": g.get("name", ""), "email": g.get("email", ""),
                                    "company": g.get("company", ""), "product": g.get("app", ""),
                                    "account_ref": g.get("account", ""), "org_id": g.get("org", ""),
                                    "subject": g.get("subject", ""),
                                    "ticket_type": TicketType.objects.filter(name__iexact=g.get("type", "")).first()})
    stamp = signing.dumps(timezone.now().timestamp(), salt="support-form")
    return render(request, "support/new.html", _base(form=form, stamp=stamp, from_app=request.GET.get("account")))


def thanks(request):
    return render(request, "support/thanks.html", _base(ref=request.session.pop("support_sent", "")))


# -- customers: my requests (email + code, no password) -------------------------------------------

def _code_hash(email, code):
    return hmac.new(settings.SECRET_KEY.encode(), f"support:{email}:{code}".encode(), hashlib.sha256).hexdigest()


def portal_email(request):
    email, until = request.session.get("support_email"), request.session.get("support_until", 0)
    return email if email and until > timezone.now().timestamp() else None


@require_http_methods(["GET", "POST"])
def my_requests(request):
    email = portal_email(request)
    if not email:
        form = EmailForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            address = form.cleaned_data["email"].lower()
            recent = PortalCode.objects.filter(email=address, created__gte=timezone.now() - timedelta(hours=1)).count()
            if recent < 5 and not _too_many(f"support-code-ip-{_ip(request)}", 20):
                code = f"{secrets.randbelow(1_000_000):06d}"
                PortalCode.objects.create(email=address, code_hash=_code_hash(address, code),
                                          expires=timezone.now() + timedelta(minutes=CODE_MINUTES))
                if Ticket.objects.filter(email=address).exists():
                    send_mail(f"Your {settings.STORE_COMPANY} Support code: {code}",
                              f"Your code to see your support requests is {code}. It works for {CODE_MINUTES} "
                              f"minutes.\n\nIf you did not ask for it, you can ignore this email.",
                              settings.SUPPORT_FROM_EMAIL, [address], fail_silently=True)
            request.session["support_code_email"] = address
            return redirect("support_code")
        return render(request, "support/my_email.html", _base(form=form))
    tickets = Ticket.objects.filter(email=email).select_related("product", "ticket_type")
    return render(request, "support/my_list.html", _base(email=email, tickets=tickets))


@require_http_methods(["GET", "POST"])
def my_code(request):
    address = request.session.get("support_code_email")
    if not address:
        return redirect("support_my")
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        row = (PortalCode.objects.filter(email=address, used=False, expires__gt=timezone.now())
               .order_by("-created").first())
        code = form.cleaned_data["code"].strip()
        if row and row.tries < 5 and hmac.compare_digest(row.code_hash, _code_hash(address, code)):
            row.used = True
            row.save(update_fields=["used"])
            request.session.cycle_key()
            request.session["support_email"] = address
            request.session["support_until"] = (timezone.now() + timedelta(hours=PORTAL_HOURS)).timestamp()
            request.session.pop("support_code_email", None)
            return redirect(request.GET.get("next") or "support_my")
        if row and row.tries < 5:
            row.tries += 1
            row.save(update_fields=["tries"])
        form.add_error("code", "That code is not right, or it has expired. Ask for a new one.")
    return render(request, "support/my_code.html", _base(form=form, email=address))


def my_signout(request):
    for key in ("support_email", "support_until"):
        request.session.pop(key, None)
    return redirect("support_my")


@require_http_methods(["GET", "POST"])
def my_ticket(request, number):
    email = portal_email(request)
    if not email:
        return redirect("support_my")
    ticket = get_object_or_404(Ticket, number=number, email=email)
    form = ReplyForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        result = services.customer_reply(ticket, form.cleaned_data["body"], files=form.cleaned_data["files"])
        messages.success(request, "Your reply was sent." if result.pk == ticket.pk
                         else f"Your reply started a new request, {result.ref}.")
        return redirect("support_my_ticket", number=result.number)
    thread = ticket.messages.exclude(kind="note").prefetch_related("attachments")
    return render(request, "support/my_ticket.html", _base(ticket=ticket, thread=thread, form=form))


def attachment(request, pk):
    """Files are never served by URL: the customer of the ticket or an agent only."""
    att = get_object_or_404(Attachment.objects.select_related("message__ticket"), pk=pk)
    is_agent = request.user.is_authenticated and _agent_for(request.user) is not None
    is_owner = portal_email(request) == att.message.ticket.email and att.message.public
    if not (is_agent or is_owner):
        raise Http404
    return FileResponse(att.file.open("rb"), as_attachment=True, filename=att.name)


# -- agents: the desk -----------------------------------------------------------------------------

def _agent_for(user):
    agent = Agent.objects.filter(user=user, active=True).first()
    if agent is None and user.is_superuser:
        agent, _ = Agent.objects.get_or_create(user=user)
    return agent if agent and agent.active else None


def agent_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/desk/login/?next={request.path}")
        agent = _agent_for(request.user)
        if agent is None:
            return render(request, "support/desk_denied.html", _base(), status=403)
        request.agent = agent
        return view(request, *args, **kwargs)
    return wrapper


class DeskLogin(auth_views.LoginView):
    template_name = "support/desk_login.html"
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), **_base()}

    def get_default_redirect_url(self):
        return "/desk/"


VIEWS = [("active", "Not Closed"), ("mine", "Mine"), ("unassigned", "Unassigned"), ("on_hold", "On Hold"),
         ("closed", "Closed"), ("all", "All")]


@agent_required
def desk(request):
    view = request.GET.get("view", "active")
    tickets = Ticket.objects.select_related("agent__user", "product", "hold_reason")
    tickets = {
        "active": tickets.exclude(status=Ticket.CLOSED),
        "mine": tickets.filter(agent=request.agent).exclude(status=Ticket.CLOSED),
        "unassigned": tickets.filter(status=Ticket.UNASSIGNED),
        "on_hold": tickets.filter(status=Ticket.ON_HOLD),
        "closed": tickets.filter(status=Ticket.CLOSED),
    }.get(view, tickets)
    types = TicketType.objects.all()
    type_id = request.GET.get("type", "")
    if type_id == "none":
        tickets = tickets.filter(ticket_type__isnull=True)
    elif type_id.isdigit():
        tickets = tickets.filter(ticket_type_id=int(type_id))
    q = request.GET.get("q", "").strip()
    if q:
        number = q.upper().replace(f"{settings.SUPPORT_REF_PREFIX}-", "")
        cond = (Q(subject__icontains=q) | Q(email__icontains=q) | Q(company__icontains=q) | Q(name__icontains=q)
                | Q(org_id__iexact=q) | Q(account_ref__iexact=q))
        if number.isdigit():
            cond |= Q(number=int(number))
        tickets = tickets.filter(cond)
    counts = {
        "unassigned": Ticket.objects.filter(status=Ticket.UNASSIGNED).count(),
        "mine": Ticket.objects.filter(agent=request.agent).exclude(status=Ticket.CLOSED).count(),
    }
    return render(request, "support/desk_list.html", _base(
        tickets=tickets.select_related("ticket_type")[:300], view=view, views=VIEWS, q=q, counts=counts,
        agent=request.agent, types=types, type_id=type_id))


@agent_required
@require_http_methods(["GET", "POST"])
def desk_new(request):
    form = DeskTicketForm(request.POST or None, initial={"email": request.GET.get("email", "")})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        ticket = services.open_ticket(email=d["email"], name=d["name"], company=d["company"], subject=d["subject"],
                                      body=d["body"], product=None if d["product"] in ("", "other") else d["product"],
                                      account_ref=d["account_ref"], org_id=d["org_id"], source=Ticket.DESK,
                                      agent=request.agent, ticket_type=d["ticket_type"])
        messages.success(request, f"{ticket.ref} opened and emailed to the customer.")
        return redirect("desk_ticket", number=ticket.number)
    return render(request, "support/desk_new.html", _base(form=form, agent=request.agent))


@agent_required
@require_http_methods(["GET", "POST"])
def desk_ticket(request, number):
    ticket = get_object_or_404(Ticket.objects.select_related("agent__user", "product", "customer__organisation",
                                                             "hold_reason", "previous", "ticket_type"), number=number)
    agent = request.agent
    reply = AgentReplyForm(prefix="r")
    hold = HoldForm(prefix="h")
    close = CloseForm(prefix="c", initial={"tell_customer": True})
    assign = AssignForm(prefix="a", initial={"agent": ticket.agent})
    kind = TicketTypeForm(prefix="t", initial={"ticket_type": ticket.ticket_type})
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "reply":
                reply = AgentReplyForm(request.POST, request.FILES, prefix="r")
                if reply.is_valid():
                    d = reply.cleaned_data
                    services.agent_reply(ticket, agent, d["body"], files=d["files"], internal=d["internal"])
                    messages.success(request, "Note added." if d["internal"] else "Reply sent to the customer.")
                    return redirect("desk_ticket", number=number)
            elif action == "take":
                services.assign(ticket, agent, agent)
                return redirect("desk_ticket", number=number)
            elif action == "assign":
                assign = AssignForm(request.POST, prefix="a")
                if assign.is_valid():
                    services.assign(ticket, assign.cleaned_data["agent"], agent)
                    return redirect("desk_ticket", number=number)
            elif action == "type":
                kind = TicketTypeForm(request.POST, prefix="t")
                if kind.is_valid():
                    services.set_type(ticket, kind.cleaned_data["ticket_type"], agent)
                    return redirect("desk_ticket", number=number)
            elif action == "hold":
                hold = HoldForm(request.POST, prefix="h")
                if hold.is_valid():
                    services.hold(ticket, hold.cleaned_data["reason"], hold.cleaned_data["note"], agent)
                    return redirect("desk_ticket", number=number)
            elif action == "resume":
                services.resume(ticket, agent)
                return redirect("desk_ticket", number=number)
            elif action == "close":
                close = CloseForm(request.POST, prefix="c")
                if close.is_valid():
                    services.close(ticket, close.cleaned_data["resolution"], agent,
                                   tell_customer=close.cleaned_data["tell_customer"])
                    messages.success(request, f"{ticket.ref} closed.")
                    return redirect("desk_ticket", number=number)
            elif action == "reopen":
                services.reopen(ticket, agent)
                return redirect("desk_ticket", number=number)
        except services.Refused as exc:
            messages.error(request, str(exc))
            return redirect("desk_ticket", number=number)
    thread = ticket.messages.prefetch_related("attachments").select_related("agent__user")
    licences = ticket.customer.licenses.select_related("product", "tier") if ticket.customer else []
    return render(request, "support/desk_ticket.html", _base(
        ticket=ticket, thread=thread, events=ticket.events.all(), agent=agent, reply=reply, hold=hold, close=close,
        assign=assign, kind=kind, licences=licences, reasons=HoldReason.objects.filter(active=True),
        total=services.duration(ticket.total_seconds()), on_hold=services.duration(ticket.hold_seconds()),
        others=Ticket.objects.filter(email=ticket.email).exclude(pk=ticket.pk)[:10]))


@agent_required
@require_http_methods(["GET", "POST"])
def desk_profile(request):
    from . import profile

    response = profile.profile(request)
    return response


@agent_required
@require_http_methods(["GET", "POST"])
def desk_password(request):
    from . import profile

    return profile.password(request)


@agent_required
def desk_photo(request, pk):
    """Agents' photos, for signed-in agents only (media is never served by URL)."""
    agent = get_object_or_404(Agent, pk=pk)
    if not agent.photo:
        raise Http404
    response = FileResponse(agent.photo.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=86400"
    return response
