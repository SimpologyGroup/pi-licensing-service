"""Ticket rules and the emails they send. Views, the mailbox reader and tests all go through here."""
import logging
import mimetypes
import re
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import linebreaks, urlize
from django.utils.safestring import mark_safe

from licensing.models import Customer, Product

from .models import Agent, Attachment, HoldReason, Message, Ticket, TicketEvent, TicketType

log = logging.getLogger(__name__)

REPLY_LINE = "##- Please type your reply above this line -##"
REF_RE = re.compile(r"\[" + re.escape(settings.SUPPORT_REF_PREFIX) + r"-(\d{1,9})\]")
MAX_FILES = 5


class Refused(Exception):
    """A change the rules don't allow; the message is shown to the person."""


# -- helpers --------------------------------------------------------------------------------------

def find_product(code_or_name: str):
    value = (code_or_name or "").strip()
    if not value:
        return None
    return (Product.objects.filter(code__iexact=value).first()
            or Product.objects.filter(name__iexact=value).first())


def _who(agent=None, email=""):
    return agent.name if agent else (email or "system")


def max_bytes():
    return settings.SUPPORT_MAX_FILE_MB * 1024 * 1024


def _attach(message, files):
    """files: Django uploads, or (name, bytes, content type) from an email. Too big or too many are skipped."""
    saved = []
    for item in list(files or [])[:MAX_FILES]:
        if isinstance(item, tuple):
            name, data, ctype = item
        else:
            name, data, ctype = item.name, item.read(), getattr(item, "content_type", "")
        if not data or len(data) > max_bytes():
            continue
        name = re.sub(r"[^\w.\- ]+", "_", (name or "file").strip())[:200] or "file"
        att = Attachment(message=message, name=name, size=len(data),
                         content_type=ctype or mimetypes.guess_type(name)[0] or "application/octet-stream")
        att.file.save(name, ContentFile(data), save=False)
        att.save()
        saved.append(att)
    return saved


def _event(ticket, kind, by, text="", from_status="", to_status=""):
    TicketEvent.objects.create(ticket=ticket, kind=kind, by=by[:200], text=text[:500],
                               from_status=from_status, to_status=to_status)


def _set_status(ticket, status, by, text="", actor=None):
    """Change the status and log it. actor: the Agent who did it; when that is not the ticket's own agent, the
    ticket's agent is emailed about the change."""
    if ticket.status == status:
        return
    if _changed_by_someone_else(ticket, actor):
        _tell_agent(ticket, ticket.agent, "agent_status", {
            "by": actor.name, "old": dict(Ticket.STATUSES).get(ticket.status, ticket.status),
            "new": dict(Ticket.STATUSES).get(status, status), "note": text})
    old = ticket.status
    ticket.status = status
    if status == Ticket.CLOSED:
        ticket.closed_at = timezone.now()
    elif old == Ticket.CLOSED:
        ticket.closed_at = None  # the earlier resolution stays on record until the next close
    if status != Ticket.ON_HOLD:
        ticket.hold_reason, ticket.hold_note = None, ""
    ticket.save()
    _event(ticket, TicketEvent.STATUS, by, text, from_status=old, to_status=status)


# -- emails ---------------------------------------------------------------------------------------

def thread_id(ticket):
    return f"<ticket-{ticket.number}@{settings.SUPPORT_MAIL_DOMAIN}>"


def portal_link(ticket=None):
    base = settings.SUPPORT_PUBLIC_URL.rstrip("/")
    if not base:
        return ""
    return f"{base}/support/my/{ticket.number}/" if ticket else f"{base}/support/my/"


def _send(ticket, to, template, context, files=(), message=None):
    if not to:
        return
    ctx = {"ticket": ticket, "reply_line": REPLY_LINE, "portal": portal_link(ticket),
           "company": settings.STORE_COMPANY, "support_email": settings.SUPPORT_EMAIL, **context}
    text = render_to_string(f"support/emails/{template}.txt", ctx).strip() + "\n"
    # The text, escaped, with links made clickable and paragraphs kept; marked safe so the template doesn't escape
    # it a second time (that showed the <p> tags in the email).
    body_html = mark_safe(linebreaks(urlize(text, autoescape=True)))
    html = render_to_string("support/emails/base.html", {**ctx, "body_html": body_html})
    msg_id = f"<ticket-{ticket.number}-{timezone.now():%Y%m%d%H%M%S%f}@{settings.SUPPORT_MAIL_DOMAIN}>"
    email = EmailMultiAlternatives(
        subject=f"[{ticket.ref}] {ticket.subject}", body=text, from_email=settings.SUPPORT_FROM_EMAIL,
        to=to if isinstance(to, list) else [to], reply_to=[settings.SUPPORT_EMAIL],
        headers={"Message-ID": msg_id, "In-Reply-To": thread_id(ticket), "References": thread_id(ticket),
                 "Auto-Submitted": "auto-generated" if template in ("received", "agent_alert") else "no"})
    email.attach_alternative(html, "text/html")
    for att in files:
        try:
            with att.file.open("rb") as fh:
                email.attach(att.name, fh.read(), att.content_type)
        except OSError:
            log.warning("Attachment %s is missing", att.pk)
    try:
        email.send()
    except Exception:  # the ticket is saved either way; the agent sees it on the desk
        log.exception("Support email for %s to %s could not be sent", ticket.ref, to)
        return
    if message is not None and not message.email_message_id:
        message.email_message_id = msg_id
        message.save(update_fields=["email_message_id"])


def _alert_agents(ticket, message, what):
    """Email the ticket's agent, or every agent who wants new tickets while nobody has it."""
    if ticket.agent:
        to = [ticket.agent.user.email] if ticket.agent.active and ticket.agent.user.email else []
    else:
        to = [a.user.email for a in Agent.objects.filter(active=True, notify=True).select_related("user")
              if a.user.email]
    desk = _desk_link(ticket)
    for address in to:
        _send(ticket, address, "agent_alert", {"message": message, "what": what, "desk": desk})


def _desk_link(ticket):
    return settings.SUPPORT_PUBLIC_URL.rstrip("/") + f"/desk/{ticket.number}/" if settings.SUPPORT_PUBLIC_URL else ""


def _tell_agent(ticket, agent, template, context):
    """Email one agent about their ticket (after the change is saved)."""
    if agent and agent.active and agent.user.email:
        address = agent.user.email
        transaction.on_commit(lambda: _send(Ticket.objects.get(pk=ticket.pk), address, template,
                                            {"desk": _desk_link(ticket), **context}))


def _changed_by_someone_else(ticket, by):
    """True when an agent changed a ticket that belongs to another agent (the owner is told by email)."""
    return isinstance(by, Agent) and ticket.agent_id is not None and ticket.agent_id != by.pk


# -- customer side --------------------------------------------------------------------------------

@transaction.atomic
def open_ticket(*, email, subject, body, name="", company="", product=None, account_ref="", org_id="",
                source=Ticket.WEB, files=(), email_message_id="", previous=None, agent=None, ticket_type=None):
    email = email.strip().lower()
    ticket = Ticket.objects.create(
        email=email, subject=(subject or "Support request").strip()[:200], name=name.strip()[:200],
        company=company.strip()[:200], product=product if isinstance(product, Product) else find_product(product),
        account_ref=account_ref.strip()[:100], org_id=org_id.strip().upper()[:20], source=source,
        customer=Customer.objects.filter(email=email).first(), previous=previous,
        ticket_type=ticket_type or (previous.ticket_type if previous else None),
        last_customer_message=timezone.now() if source != Ticket.DESK else None)
    message = Message.objects.create(
        ticket=ticket, kind=Message.AGENT if source == Ticket.DESK else Message.CUSTOMER, agent=agent,
        author=agent.name if agent else (name or email), body=body.strip(), via=source,
        email_message_id=email_message_id[:300])
    files = _attach(message, files)
    _event(ticket, TicketEvent.STATUS, _who(agent, email), "Ticket opened", to_status=Ticket.UNASSIGNED)
    if agent:
        assign(ticket, agent, agent)
    transaction.on_commit(lambda: _after_open(ticket.pk, message.pk))
    return ticket


def _after_open(ticket_pk, message_pk):
    ticket = Ticket.objects.get(pk=ticket_pk)
    message = Message.objects.get(pk=message_pk)
    if ticket.source == Ticket.DESK:
        _send(ticket, ticket.email, "agent_reply", {"message": message}, files=message.attachments.all(),
              message=message)
    else:
        _send(ticket, ticket.email, "received", {"message": message})
        _alert_agents(ticket, message, "New ticket")


@transaction.atomic
def customer_reply(ticket, body, files=(), via=Ticket.WEB, email_message_id="", author=""):
    """The customer wrote again. A closed ticket opens again within SUPPORT_REOPEN_DAYS; after that the
    message starts a new ticket that follows on from it. Waiting on the customer ends."""
    if ticket.status == Ticket.CLOSED:
        if ticket.closed_at and timezone.now() - ticket.closed_at > timedelta(days=settings.SUPPORT_REOPEN_DAYS):
            return open_ticket(email=ticket.email, subject=f"Re: {ticket.subject}", body=body, name=ticket.name,
                               company=ticket.company, product=ticket.product, account_ref=ticket.account_ref,
                               org_id=ticket.org_id, source=via, files=files, email_message_id=email_message_id,
                               previous=ticket)
        _set_status(ticket, Ticket.OPEN if ticket.agent else Ticket.UNASSIGNED, ticket.email,
                    "Opened again by the customer's reply")
        what = "Customer replied: this opened the closed ticket again"
    elif ticket.status == Ticket.ON_HOLD and ticket.hold_reason and ticket.hold_reason.waits_on_customer:
        _set_status(ticket, Ticket.OPEN, ticket.email, "The customer replied")
        what = "Customer replied: this took the ticket off hold"
    else:
        what = "Customer replied"
    message = Message.objects.create(ticket=ticket, kind=Message.CUSTOMER, author=author or ticket.name or ticket.email,
                                     body=body.strip(), via=via, email_message_id=email_message_id[:300])
    _attach(message, files)
    ticket.last_customer_message = timezone.now()
    ticket.save(update_fields=["last_customer_message", "updated"])
    transaction.on_commit(lambda: _alert_agents(Ticket.objects.get(pk=ticket.pk), message, what))
    return ticket


# -- agent side -----------------------------------------------------------------------------------

@transaction.atomic
def agent_reply(ticket, agent, body, files=(), internal=False, via=Ticket.DESK, email_message_id=""):
    if not body.strip():
        raise Refused("Type a message first.")
    if ticket.status == Ticket.UNASSIGNED and not internal:
        assign(ticket, agent, agent)
    message = Message.objects.create(ticket=ticket, kind=Message.NOTE if internal else Message.AGENT, agent=agent,
                                     author=agent.name, body=body.strip(), via=via,
                                     email_message_id=email_message_id[:300])
    saved = _attach(message, files)
    ticket.save(update_fields=["updated"])
    if not internal:
        transaction.on_commit(lambda: _send(ticket, ticket.email, "agent_reply", {"message": message},
                                            files=saved, message=message))
    return message


@transaction.atomic
def assign(ticket, agent, by):
    """Give the ticket to an agent (None: back to nobody). An unassigned ticket becomes Open."""
    if ticket.agent_id == (agent.pk if agent else None):
        return
    ticket.agent = agent
    ticket.save(update_fields=["agent", "updated"])
    _event(ticket, TicketEvent.ASSIGNED, _who(by), f"Assigned to {agent.name}" if agent else "Unassigned")
    if agent and not (isinstance(by, Agent) and by.pk == agent.pk):
        _tell_agent(ticket, agent, "agent_assigned", {"by": _who(by)})
    if agent and ticket.status == Ticket.UNASSIGNED:
        _set_status(ticket, Ticket.OPEN, _who(by))
    elif not agent and ticket.status == Ticket.OPEN:
        _set_status(ticket, Ticket.UNASSIGNED, _who(by))


@transaction.atomic
def hold(ticket, reason: HoldReason, note, by):
    if ticket.status == Ticket.CLOSED:
        raise Refused("A closed ticket can't go on hold. Open it again first.")
    if not reason:
        raise Refused("Choose why the ticket is on hold.")
    if not ticket.agent:
        assign(ticket, by, by)
    _set_status(ticket, Ticket.ON_HOLD, _who(by), f"{reason.name}{': ' + note if note else ''}", actor=by)
    ticket.hold_reason, ticket.hold_note = reason, (note or "").strip()[:300]
    ticket.save(update_fields=["hold_reason", "hold_note", "updated"])


@transaction.atomic
def resume(ticket, by):
    if ticket.status != Ticket.ON_HOLD:
        raise Refused("The ticket is not on hold.")
    _set_status(ticket, Ticket.OPEN, _who(by), "Off hold", actor=by)


@transaction.atomic
def close(ticket, resolution, by, tell_customer=True):
    if not (resolution or "").strip():
        raise Refused("Write the resolution before closing the ticket.")
    if ticket.status == Ticket.CLOSED:
        raise Refused("The ticket is already closed.")
    if not ticket.agent:
        assign(ticket, by, by)
    ticket.resolution = resolution.strip()
    ticket.save(update_fields=["resolution", "updated"])
    _set_status(ticket, Ticket.CLOSED, _who(by), "Closed", actor=by)
    if tell_customer:
        transaction.on_commit(lambda: _send(ticket, ticket.email, "closed",
                                            {"reopen_days": settings.SUPPORT_REOPEN_DAYS}))


@transaction.atomic
def reopen(ticket, by):
    if ticket.status != Ticket.CLOSED:
        raise Refused("The ticket is not closed.")
    _set_status(ticket, Ticket.OPEN if ticket.agent else Ticket.UNASSIGNED, _who(by), "Opened again", actor=by)


@transaction.atomic
def set_type(ticket, ticket_type, by):
    """Change what kind of ticket it is (Incident, Request, Feature Request ...)."""
    if ticket.ticket_type_id == (ticket_type.pk if ticket_type else None):
        return
    old = ticket.ticket_type.name if ticket.ticket_type else "none"
    ticket.ticket_type = ticket_type
    ticket.save(update_fields=["ticket_type", "updated"])
    _event(ticket, TicketEvent.NOTE, _who(by), f"Type: {old} → {ticket_type.name if ticket_type else 'none'}")


def duration(seconds: int) -> str:
    """3 d 4 h, 5 h 10 min, 12 min."""
    minutes = max(0, seconds) // 60
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {mins} min"
    return f"{mins} min"
