"""Support desk: tickets for every PI app, answered by agents, with the customer writing by email or the portal.

Status: Unassigned (new) → Open (an agent has it) → On Hold (with a reason) → Closed (with a resolution).
Every status change is a TicketEvent, so the time open and the time on hold can be worked out.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class Agent(models.Model):
    """A login that answers tickets on the desk (/desk/)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="support_agent")
    active = models.BooleanField(default=True)
    notify = models.BooleanField("email me new tickets", default=True,
                                 help_text="New and unassigned tickets are emailed to agents with this ticked.")
    photo = models.FileField(upload_to="agents/", blank=True, help_text="Square JPEG, set on My Profile.")

    class Meta:
        ordering = ["user__first_name", "user__username"]

    def __str__(self):
        return self.name

    @property
    def name(self):
        return self.user.get_full_name() or self.user.get_username()

    @property
    def initials(self):
        parts = [p for p in (self.user.first_name, self.user.last_name) if p] or [self.user.get_username()]
        return "".join(p[0] for p in parts[:2]).upper()

    @property
    def photo_url(self):
        from django.urls import reverse

        return f"{reverse('desk_photo', args=[self.pk])}?v={self.photo.name.rsplit('/', 1)[-1]}" if self.photo else ""


class HoldReason(models.Model):
    """Why a ticket waits. "Waiting on customer" goes back to Open by itself when the customer replies."""

    name = models.CharField(max_length=100, unique=True)
    order = models.PositiveSmallIntegerField(default=1)
    waits_on_customer = models.BooleanField(default=False,
                                            help_text="The ticket goes back to Open when the customer replies.")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class TicketType(models.Model):
    """What kind of ticket it is: Incident, Request, Feature Request (Setup → Ticket Types)."""

    name = models.CharField(max_length=60, unique=True)
    description = models.CharField(max_length=200, blank=True, help_text="Shown to customers under the choice.")
    order = models.PositiveSmallIntegerField(default=1)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class Ticket(models.Model):
    UNASSIGNED, OPEN, ON_HOLD, CLOSED = "unassigned", "open", "on_hold", "closed"
    STATUSES = [(UNASSIGNED, "Unassigned"), (OPEN, "Open"), (ON_HOLD, "On Hold"), (CLOSED, "Closed")]
    WEB, APP, EMAIL, DESK = "web", "app", "email", "desk"
    SOURCES = [(WEB, "Support page"), (APP, "App"), (EMAIL, "Email"), (DESK, "Desk")]

    number = models.PositiveIntegerField(unique=True, editable=False)
    subject = models.CharField(max_length=200)
    ticket_type = models.ForeignKey(TicketType, null=True, blank=True, on_delete=models.PROTECT, verbose_name="type")
    status = models.CharField(max_length=12, choices=STATUSES, default=UNASSIGNED, db_index=True)
    agent = models.ForeignKey(Agent, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets")
    hold_reason = models.ForeignKey(HoldReason, null=True, blank=True, on_delete=models.PROTECT)
    hold_note = models.CharField(max_length=300, blank=True)
    resolution = models.TextField(blank=True)
    # Who asked. Email is the key: the portal and email replies are matched on it.
    name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(db_index=True)
    company = models.CharField(max_length=200, blank=True)
    # Which app and account, as given by the customer or the app's Help link (not checked).
    product = models.ForeignKey("licensing.Product", null=True, blank=True, on_delete=models.SET_NULL)
    account_ref = models.CharField("account", max_length=100, blank=True)
    org_id = models.CharField("org ID", max_length=20, blank=True)
    customer = models.ForeignKey("licensing.Customer", null=True, blank=True, on_delete=models.SET_NULL,
                                 help_text="The licensing customer with this email, if there is one.")
    source = models.CharField(max_length=8, choices=SOURCES, default=WEB)
    created = models.DateTimeField(default=timezone.now, db_index=True)
    updated = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    last_customer_message = models.DateTimeField(null=True, blank=True)
    previous = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                 help_text="An older closed ticket this one follows on from.")

    class Meta:
        ordering = ["-created"]

    def __str__(self):
        return f"{self.ref} {self.subject}"

    @property
    def ref(self):
        return f"{settings.SUPPORT_REF_PREFIX}-{self.number:05d}"

    def save(self, *args, **kwargs):
        if not self.number:
            last = Ticket.objects.order_by("-number").values_list("number", flat=True).first()
            self.number = (last or 0) + 1
        super().save(*args, **kwargs)

    # -- timing
    def hold_seconds(self, now=None) -> int:
        """Seconds spent On Hold, from the status changes."""
        now = now or timezone.now()
        total, since = 0, None
        for e in self.events.filter(kind=TicketEvent.STATUS).order_by("at", "id"):
            if e.to_status == Ticket.ON_HOLD and since is None:
                since = e.at
            elif e.to_status != Ticket.ON_HOLD and since is not None:
                total += (e.at - since).total_seconds()
                since = None
        if since is not None:
            total += ((self.closed_at or now) - since).total_seconds()
        return int(total)

    def total_seconds(self, now=None) -> int:
        """Seconds from the ticket's start until it closed (or until now while it is not closed)."""
        end = self.closed_at if self.status == Ticket.CLOSED and self.closed_at else (now or timezone.now())
        return int((end - self.created).total_seconds())


class TicketEvent(models.Model):
    """What happened to a ticket: status changes, assignment. Kept for timing and the ticket's history."""

    STATUS, ASSIGNED, NOTE = "status", "assigned", "note"
    KINDS = [(STATUS, "Status"), (ASSIGNED, "Assigned"), (NOTE, "Note")]

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=10, choices=KINDS)
    at = models.DateTimeField(default=timezone.now)
    by = models.CharField(max_length=200, blank=True, help_text="Agent name, the customer's email or 'system'.")
    from_status = models.CharField(max_length=12, blank=True)
    to_status = models.CharField(max_length=12, blank=True)
    text = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["at", "id"]

    @property
    def to_label(self):
        return dict(Ticket.STATUSES).get(self.to_status, "")


class Message(models.Model):
    """One message on a ticket: from the customer, an agent's reply, or an internal note (agents only)."""

    CUSTOMER, AGENT, NOTE = "customer", "agent", "note"
    KINDS = [(CUSTOMER, "Customer"), (AGENT, "Reply"), (NOTE, "Internal note")]

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="messages")
    kind = models.CharField(max_length=10, choices=KINDS)
    agent = models.ForeignKey(Agent, null=True, blank=True, on_delete=models.SET_NULL)
    author = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    created = models.DateTimeField(default=timezone.now)
    via = models.CharField(max_length=8, choices=Ticket.SOURCES, default=Ticket.WEB)
    email_message_id = models.CharField(max_length=300, blank=True, db_index=True,
                                        help_text="Message-ID of the email it came in as or went out as.")

    class Meta:
        ordering = ["created", "id"]

    @property
    def public(self):
        return self.kind != Message.NOTE


def attachment_path(instance, filename):
    return f"support/{instance.message.ticket.number}/{timezone.now():%Y%m%d%H%M%S}-{filename[-120:]}"


class Attachment(models.Model):
    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=attachment_path, max_length=300)
    name = models.CharField(max_length=200)
    size = models.PositiveIntegerField(default=0)
    content_type = models.CharField(max_length=120, blank=True)

    def __str__(self):
        return self.name


class PortalCode(models.Model):
    """A six-digit code emailed to open the customer's own tickets on the portal. Stored hashed."""

    email = models.EmailField(db_index=True)
    code_hash = models.CharField(max_length=64)
    created = models.DateTimeField(default=timezone.now)
    expires = models.DateTimeField()
    tries = models.PositiveSmallIntegerField(default=0)
    used = models.BooleanField(default=False)


class InboundMail(models.Model):
    """Every email read from the support mailbox, once (by Message-ID), with what was done with it."""

    message_id = models.CharField(max_length=300, unique=True)
    sender = models.CharField(max_length=300, blank=True)
    subject = models.CharField(max_length=300, blank=True)
    received = models.DateTimeField(default=timezone.now)
    result = models.CharField(max_length=300, blank=True)
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.SET_NULL)
