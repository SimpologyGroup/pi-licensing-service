"""Reads the support mailbox (IMAP) and files each email on its ticket.

- The ticket is found from "[PI-00042]" in the subject, or from our own Message-ID in In-Reply-To/References.
- From the ticket's customer: a customer reply. From an agent's email address: an agent reply that is emailed on
  to the customer ("#note" at the start makes it an internal note). From anyone else: a new ticket.
- No reference: a new ticket.
- Quoted earlier text is cut off; attachments come along. Auto-replies, bounces and our own emails are skipped.
- Each email is handled once (InboundMail keeps its Message-ID) and then marked as read in the mailbox.
"""
import email
import email.policy
import html
import imaplib
import logging
import re
from email.utils import getaddresses, parseaddr

from django.conf import settings
from django.db import transaction

from . import services
from .models import Agent, InboundMail, Ticket

log = logging.getLogger(__name__)

QUOTE_STARTS = [
    re.compile(r"^\s*" + re.escape(services.REPLY_LINE)),
    re.compile(r"^\s*On .{0,200}wrote:\s*$", re.I),
    re.compile(r"^\s*Op .{0,200}geskryf:\s*$", re.I),
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}", re.I),
    re.compile(r"^\s*_{5,}\s*$"),
    re.compile(r"^\s*From:\s.+", re.I),
    re.compile(r"^\s*Sent from my ", re.I),
]


def strip_quoted(text: str) -> str:
    """Keep what the person wrote above the quoted conversation."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    kept = []
    for line in lines:
        if any(p.match(line) for p in QUOTE_STARTS):
            break
        kept.append(line)
    while kept and (not kept[-1].strip() or kept[-1].lstrip().startswith(">")):
        kept.pop()
    body = "\n".join(l for l in kept if not l.lstrip().startswith(">")).strip()
    return body or (text or "").strip()


def html_to_text(value: str) -> str:
    value = re.sub(r"(?is)<(script|style|head).*?</\1>", "", value)
    value = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>|</li>", "\n", value)
    value = re.sub(r"(?s)<blockquote.*?</blockquote>", "", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = html.unescape(value)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def _body_and_files(msg):
    text, html_text, files = None, None, []
    for part in msg.walk():
        if part.is_multipart():
            continue
        disposition = (part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        ctype = part.get_content_type()
        if filename or disposition == "attachment":
            data = part.get_payload(decode=True) or b""
            files.append((filename or "attachment", data, ctype))
        elif ctype == "text/plain" and text is None:
            text = part.get_content()
        elif ctype == "text/html" and html_text is None:
            html_text = part.get_content()
    if text is None and html_text:
        text = html_to_text(html_text)
    return text or "", files


def _is_automatic(msg, sender):
    auto = (msg.get("Auto-Submitted") or "no").lower()
    precedence = (msg.get("Precedence") or "").lower()
    own = {a.lower() for a in (settings.SUPPORT_EMAIL, settings.SUPPORT_FROM_EMAIL) if a}
    return (auto != "no" or precedence in ("bulk", "junk", "auto_reply", "list") or msg.get("X-Autoreply")
            or msg.get("X-Autorespond") or sender in own or sender.startswith(("mailer-daemon@", "postmaster@"))
            or sender == "")


def find_ticket(msg):
    match = services.REF_RE.search(msg.get("Subject") or "")
    if match:
        return Ticket.objects.filter(number=int(match.group(1))).first()
    refs = f"{msg.get('In-Reply-To') or ''} {msg.get('References') or ''}"
    found = re.search(r"<ticket-(\d+)(?:-\d+)?@" + re.escape(settings.SUPPORT_MAIL_DOMAIN) + ">", refs)
    if found:
        return Ticket.objects.filter(number=int(found.group(1))).first()
    return None


def handle(raw: bytes) -> str:
    """File one email. Returns what was done (kept in InboundMail.result)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    message_id = (msg.get("Message-ID") or "").strip()[:300] or f"<no-id-{hash(raw)}>"
    if InboundMail.objects.filter(message_id=message_id).exists():
        return "already handled"
    name, sender = parseaddr(msg.get("From") or "")
    sender = sender.strip().lower()
    subject = re.sub(r"\s+", " ", str(msg.get("Subject") or "")).strip()
    record = InboundMail(message_id=message_id, sender=sender[:300], subject=subject[:300])
    if _is_automatic(msg, sender):
        record.result = "skipped: automatic or own email"
        record.save()
        return record.result
    text, files = _body_and_files(msg)
    body = strip_quoted(text)
    ticket = find_ticket(msg)
    agent = Agent.objects.filter(active=True, user__email__iexact=sender).select_related("user").first()
    with transaction.atomic():
        if ticket and sender == ticket.email:
            result = services.customer_reply(ticket, body, files=files, via=Ticket.EMAIL, email_message_id=message_id,
                                             author=name)
            record.result = "customer reply" if result.pk == ticket.pk else f"new ticket after closed {ticket.ref}"
            ticket = result
        elif ticket and agent:
            internal = body.lstrip().lower().startswith("#note")
            if internal:
                body = body.lstrip()[5:].lstrip(" :\n")
            services.agent_reply(ticket, agent, body, files=files, internal=internal, via=Ticket.EMAIL,
                                 email_message_id=message_id)
            record.result = "agent note" if internal else "agent reply"
        else:
            clean_subject = services.REF_RE.sub("", subject).strip() or "Support request"
            clean_subject = re.sub(r"^(re|fw|fwd|aw)\s*:\s*", "", clean_subject, flags=re.I)
            ccs = ", ".join(a for _, a in getaddresses(msg.get_all("Cc", [])) if a)
            ticket = services.open_ticket(email=sender, name=name, subject=clean_subject,
                                          body=body + (f"\n\n(Copied: {ccs})" if ccs else ""), source=Ticket.EMAIL,
                                          files=files, email_message_id=message_id)
            record.result = "new ticket"
        record.ticket = ticket
        record.save()
    return record.result


def fetch(limit=50) -> list:
    """Read unread emails from the support mailbox and file them. Returns the results."""
    if not settings.SUPPORT_IMAP_HOST:
        return []
    results = []
    box = imaplib.IMAP4_SSL(settings.SUPPORT_IMAP_HOST, settings.SUPPORT_IMAP_PORT, timeout=60)
    try:
        box.login(settings.SUPPORT_IMAP_USER, settings.SUPPORT_IMAP_PASSWORD)
        box.select(settings.SUPPORT_IMAP_FOLDER)
        _, data = box.search(None, "UNSEEN")
        for num in (data[0].split() if data and data[0] else [])[:limit]:
            _, parts = box.fetch(num, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
            try:
                results.append(handle(raw))
            except Exception:
                log.exception("Support email %s could not be filed", num)
                results.append("error")
                continue  # stays unread, so it is tried again and nothing is lost
            box.store(num, "+FLAGS", "\\Seen")
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return results
