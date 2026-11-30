import re
import shutil
import tempfile
from datetime import timedelta
from email.message import EmailMessage

from django.contrib.auth import get_user_model
from django.core import mail, signing
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from licensing.models import Product

from . import mail_in, services
from .models import Agent, HoldReason, InboundMail, Message, PortalCode, Ticket, TicketType

MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA, SUPPORT_EMAIL="support@pi.test", SUPPORT_FROM_EMAIL="PI Support <support@pi.test>",
                   SUPPORT_MAIL_DOMAIN="pi.test", SUPPORT_PUBLIC_URL="https://help.pi.test")
class SupportTestCase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.user = User.objects.create_user("thandi", "thandi@pi.test", "a-long-password-1", first_name="Thandi")
        self.agent = Agent.objects.create(user=self.user)
        self.user2 = User.objects.create_user("piet", "piet@pi.test", "a-long-password-2", first_name="Piet")
        self.agent2 = Agent.objects.create(user=self.user2, notify=False)
        self.waiting = HoldReason.objects.get(name="Waiting on customer")
        self.third = HoldReason.objects.get(name="Waiting on a third party")

    def ticket(self, **kw):
        data = dict(email="jan@acme.co", name="Jan", subject="Can't upload evidence", body="It fails.")
        data.update(kw)
        with self.captureOnCommitCallbacks(execute=True):
            return services.open_ticket(**data)

    def stamp(self, seconds_ago=10):
        return signing.dumps(timezone.now().timestamp() - seconds_ago, salt="support-form")


class PublicFormTests(SupportTestCase):
    def post(self, **extra):
        data = {"ticket_type": TicketType.objects.get(name="Incident").pk,
                "name": "Jan", "email": "Jan@Acme.co", "company": "Acme", "product": "pi-safety",
                "subject": "Can't upload evidence", "body": "The upload fails.", "t": self.stamp(), "org_id": "org-00007",
                "account_ref": "acme"}
        data.update(extra)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post("/support/", data)

    def test_request_opens_a_ticket_and_emails_both_sides(self):
        r = self.post(files=SimpleUploadedFile("shot.png", b"png-bytes", "image/png"))
        self.assertRedirects(r, "/support/thanks/", fetch_redirect_response=False)
        t = Ticket.objects.get()
        self.assertEqual((t.status, t.email, t.org_id, t.account_ref, t.source), ("unassigned", "jan@acme.co",
                                                                                  "ORG-00007", "acme", "app"))
        self.assertEqual(t.product, Product.objects.get(code="pi-safety"))
        self.assertEqual(t.messages.get().attachments.get().name, "shot.png")
        to_customer = [m for m in mail.outbox if m.to == ["jan@acme.co"]][0]
        self.assertEqual(to_customer.subject, f"[{t.ref}] Can't upload evidence")
        self.assertIn(services.REPLY_LINE, to_customer.body)
        self.assertEqual(to_customer.reply_to, ["support@pi.test"])
        html = to_customer.alternatives[0][0]
        self.assertIn("<p>Hello Jan,</p>", html)
        self.assertNotIn("&lt;p&gt;", html)
        alert = [m for m in mail.outbox if m.to == ["thandi@pi.test"]][0].alternatives[0][0]
        self.assertIn('<a href="https://help.pi.test/desk/1/"', alert)
        self.assertIn('Jan &lt;<a href="mailto:jan@acme.co">', alert)  # text escaped, links clickable
        self.assertEqual([m.to for m in mail.outbox if m.to != ["jan@acme.co"]], [["thandi@pi.test"]])  # notify only
        self.assertContains(self.client.get("/support/thanks/"), t.ref)

    def test_app_links_fill_in_the_form(self):
        r = self.client.get("/support/?app=pi-cashflow&account=acme&org=ORG-00007&email=jan@acme.co&name=Jan")
        self.assertContains(r, 'value="ORG-00007"')
        self.assertContains(r, 'value="acme"')
        self.assertContains(r, '<option value="pi-cashflow" selected>')

    def test_bots_are_ignored(self):
        self.post(website="http://spam")
        self.post(t=self.stamp(seconds_ago=0))
        self.post(t="forged")
        self.assertFalse(Ticket.objects.exists())

    @override_settings(SUPPORT_REQUESTS_PER_HOUR=2)
    def test_too_many_requests(self):
        for _ in range(2):
            self.post()
        r = self.post()
        self.assertContains(r, "Too many requests")
        self.assertEqual(Ticket.objects.count(), 2)


class StatusTests(SupportTestCase):
    def test_flow_unassigned_open_hold_closed(self):
        t = self.ticket()
        self.assertEqual(t.ref, "PI-00001")
        services.assign(t, self.agent, self.agent)
        self.assertEqual(t.status, Ticket.OPEN)
        with self.assertRaises(services.Refused):
            services.hold(t, None, "", self.agent)
        services.hold(t, self.third, "Vendor", self.agent)
        t.refresh_from_db()
        self.assertEqual((t.status, t.hold_reason, t.hold_note), (Ticket.ON_HOLD, self.third, "Vendor"))
        with self.captureOnCommitCallbacks(execute=True):
            services.customer_reply(t, "Any news?")
        self.assertEqual(Ticket.objects.get(pk=t.pk).status, Ticket.ON_HOLD)  # still waiting on the third party
        services.resume(t, self.agent)
        with self.assertRaises(services.Refused):
            services.close(t, "  ", self.agent)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.close(t, "Fixed in version 2.3.", self.agent)
        t.refresh_from_db()
        self.assertEqual(t.status, Ticket.CLOSED)
        self.assertIsNotNone(t.closed_at)
        self.assertIn("Fixed in version 2.3.", mail.outbox[0].body)

    def test_waiting_on_customer_ends_when_they_reply(self):
        t = self.ticket()
        services.hold(t, self.waiting, "", self.agent)
        self.assertEqual(t.agent, self.agent)  # put on hold by an agent takes it
        services.customer_reply(t, "Here is the file.")
        self.assertEqual(Ticket.objects.get(pk=t.pk).status, Ticket.OPEN)

    def test_closed_ticket_reopens_within_a_week_then_starts_a_new_one(self):
        t = self.ticket()
        services.close(t, "Done", self.agent)
        services.customer_reply(t, "Not fixed")
        t.refresh_from_db()
        self.assertEqual(t.status, Ticket.OPEN)
        services.close(t, "Done now", self.agent)
        Ticket.objects.filter(pk=t.pk).update(closed_at=timezone.now() - timedelta(days=8))
        t.refresh_from_db()
        new = services.customer_reply(t, "Another thing")
        self.assertNotEqual(new.pk, t.pk)
        self.assertEqual((new.previous, new.subject, new.status), (t, "Re: Can't upload evidence", Ticket.UNASSIGNED))

    def test_time_open_and_on_hold(self):
        t = self.ticket()
        start = t.created
        services.assign(t, self.agent, self.agent)
        services.hold(t, self.third, "", self.agent)
        hold_event = t.events.filter(to_status=Ticket.ON_HOLD).get()
        hold_event.at = start + timedelta(hours=1)
        hold_event.save()
        services.resume(t, self.agent)
        resume_event = t.events.filter(to_status=Ticket.OPEN).last()
        resume_event.at = start + timedelta(hours=4)
        resume_event.save()
        services.close(t, "Done", self.agent)
        Ticket.objects.filter(pk=t.pk).update(closed_at=start + timedelta(hours=5))
        t.refresh_from_db()
        self.assertEqual(t.hold_seconds(), 3 * 3600)
        self.assertEqual(t.total_seconds(), 5 * 3600)
        self.assertEqual(services.duration(t.total_seconds()), "5 h 0 min")

    def test_agent_reply_takes_an_unassigned_ticket_and_notes_stay_internal(self):
        t = self.ticket()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.agent_reply(t, self.agent2, "Checking with the team", internal=True)
        self.assertEqual((Ticket.objects.get(pk=t.pk).status, len(mail.outbox)), (Ticket.UNASSIGNED, 0))
        with self.captureOnCommitCallbacks(execute=True):
            services.agent_reply(t, self.agent2, "Please try again now.")
        t.refresh_from_db()
        self.assertEqual((t.status, t.agent), (Ticket.OPEN, self.agent2))
        self.assertEqual(mail.outbox[0].to, ["jan@acme.co"])
        self.assertIn("Please try again now.", mail.outbox[0].body)
        self.assertTrue(t.messages.filter(kind=Message.AGENT).get().email_message_id.startswith("<ticket-1-"))


def raw_email(sender, subject, body, **headers):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "support@pi.test"
    msg["Subject"] = subject
    msg["Message-ID"] = headers.pop("message_id", f"<{timezone.now().timestamp()}-{subject[:5]}@mail.test>")
    for key, value in headers.items():
        msg[key.replace("_", "-")] = value
    msg.set_content(body)
    return msg


class MailInTests(SupportTestCase):
    def handle(self, msg):
        with self.captureOnCommitCallbacks(execute=True):
            return mail_in.handle(bytes(msg))

    def test_customer_reply_is_filed_without_the_quoted_text(self):
        t = self.ticket()
        msg = raw_email("Jan <JAN@acme.co>", f"Re: [{t.ref}] Can't upload evidence",
                        f"It works now, thanks!\n\nOn Mon, 30 Nov 2026 at 10:00, Support wrote:\n> {services.REPLY_LINE}\n> old")
        msg.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="log.pdf")
        self.assertEqual(self.handle(msg), "customer reply")
        m = t.messages.last()
        self.assertEqual((m.kind, m.body, m.via), (Message.CUSTOMER, "It works now, thanks!", Ticket.EMAIL))
        self.assertEqual(m.attachments.get().name, "log.pdf")
        self.assertEqual(self.handle(msg), "already handled")
        self.assertEqual(t.messages.count(), 2)

    def test_reply_matched_by_our_message_id(self):
        t = self.ticket()
        msg = raw_email("jan@acme.co", "Re: your request", "More detail", In_Reply_To=f"<ticket-{t.number}@pi.test>")
        self.assertEqual(self.handle(msg), "customer reply")

    def test_agent_answers_by_email(self):
        t = self.ticket()
        mail.outbox.clear()
        self.assertEqual(self.handle(raw_email("thandi@pi.test", f"Re: [{t.ref}] x", "Try now please.")), "agent reply")
        self.assertEqual(mail.outbox[0].to, ["jan@acme.co"])
        self.assertEqual(self.handle(raw_email("thandi@pi.test", f"Re: [{t.ref}] y", "#note called him")), "agent note")
        self.assertEqual(t.messages.get(kind=Message.NOTE).body, "called him")
        self.assertEqual(len(mail.outbox), 1)

    def test_strangers_and_new_emails_open_tickets(self):
        t = self.ticket()
        self.assertEqual(self.handle(raw_email("eve@evil.test", f"Re: [{t.ref}] hi", "let me in")), "new ticket")
        self.assertEqual(self.handle(raw_email("sam@new.co", "Fw: Question about pricing", "How much?")), "new ticket")
        self.assertEqual(Ticket.objects.get(email="sam@new.co").subject, "Question about pricing")
        self.assertEqual(Ticket.objects.get(email="eve@evil.test").source, Ticket.EMAIL)
        self.assertEqual(t.messages.count(), 1)

    def test_automatic_emails_are_skipped(self):
        self.assertIn("skipped", self.handle(raw_email("jan@acme.co", "Out of office", "Away", Auto_Submitted="auto-replied")))
        self.assertIn("skipped", self.handle(raw_email("support@pi.test", "loop", "x")))
        self.assertIn("skipped", self.handle(raw_email("MAILER-DAEMON@acme.co", "Undelivered", "x")))
        self.assertFalse(Ticket.objects.exists())
        self.assertEqual(InboundMail.objects.count(), 3)

    def test_html_only_email(self):
        msg = EmailMessage()
        msg["From"], msg["Subject"], msg["Message-ID"] = "a@b.co", "Help", "<h1@b.co>"
        msg.set_content("<p>Line one</p><p>Line &amp; two</p>", subtype="html")
        self.handle(msg)
        self.assertEqual(Message.objects.get().body, "Line one\nLine & two")


class PortalTests(SupportTestCase):
    def sign_in(self, email="jan@acme.co"):
        self.client.post("/support/my/", {"email": email})
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].subject).group(1)
        return self.client.post("/support/my/code/", {"code": code})

    def test_email_code_opens_only_your_own_tickets(self):
        mine = self.ticket()
        other = self.ticket(email="sam@other.co")
        services.agent_reply(mine, self.agent, "secret note", internal=True)
        att_msg = services.agent_reply(mine, self.agent, "See file",
                                       files=[SimpleUploadedFile("fix.txt", b"do this", "text/plain")])
        note = services.agent_reply(mine, self.agent, "internal file", internal=True,
                                    files=[SimpleUploadedFile("int.txt", b"x", "text/plain")])
        self.assertRedirects(self.client.get(f"/support/my/{mine.number}/"), "/support/my/")
        self.assertRedirects(self.sign_in(), "/support/my/")
        r = self.client.get("/support/my/")
        self.assertContains(r, mine.ref)
        self.assertNotContains(r, other.ref)
        r = self.client.get(f"/support/my/{mine.number}/")
        self.assertContains(r, "See file")
        self.assertNotContains(r, "secret note")
        self.assertEqual(self.client.get(f"/support/my/{other.number}/").status_code, 404)
        self.assertEqual(self.client.get(f"/support/file/{att_msg.attachments.get().pk}/").status_code, 200)
        self.assertEqual(self.client.get(f"/support/file/{note.attachments.get().pk}/").status_code, 404)
        r = self.client.post(f"/support/my/{mine.number}/", {"body": "Thanks"})
        self.assertRedirects(r, f"/support/my/{mine.number}/")
        self.assertEqual(mine.messages.last().body, "Thanks")

    def test_wrong_codes_and_unknown_emails(self):
        self.ticket()
        self.client.post("/support/my/", {"email": "nobody@x.co"})
        self.assertEqual(len([m for m in mail.outbox if "code" in m.subject]), 0)  # no tickets: no email, same page
        self.client.post("/support/my/", {"email": "jan@acme.co"})
        for _ in range(5):
            self.client.post("/support/my/code/", {"code": "000000"})
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].subject).group(1)
        r = self.client.post("/support/my/code/", {"code": code})
        self.assertContains(r, "not right")  # five wrong tries void the code
        self.assertEqual(PortalCode.objects.get(email="jan@acme.co").tries, 5)


class DeskTests(SupportTestCase):
    def test_only_agents_use_the_desk(self):
        self.assertRedirects(self.client.get("/desk/"), "/desk/login/?next=/desk/", fetch_redirect_response=False)
        stranger = get_user_model().objects.create_user("x", "x@x.co", "a-long-password-3", is_staff=True)
        self.client.force_login(stranger)
        self.assertEqual(self.client.get("/desk/").status_code, 403)
        boss = get_user_model().objects.create_superuser("boss", "boss@pi.test", "a-long-password-4")
        self.client.force_login(boss)
        self.assertEqual(self.client.get("/desk/").status_code, 200)
        self.assertTrue(Agent.objects.filter(user=boss).exists())

    def test_work_a_ticket_on_the_desk(self):
        t = self.ticket()
        self.client.force_login(self.user)
        r = self.client.get("/desk/?view=unassigned")
        self.assertContains(r, t.ref)
        url = f"/desk/{t.number}/"
        self.client.post(url, {"action": "take"})
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {"action": "reply", "r-body": "On it", "r-files": SimpleUploadedFile("a.txt", b"1")})
        self.assertEqual(mail.outbox[0].attachments[0][0], "a.txt")
        self.client.post(url, {"action": "hold", "h-reason": self.waiting.pk, "h-note": "Needs log"})
        self.assertEqual(Ticket.objects.get(pk=t.pk).status, Ticket.ON_HOLD)
        r = self.client.post(url, {"action": "close", "c-resolution": ""})
        self.assertContains(r, "This field is required")
        self.client.post(url, {"action": "close", "c-resolution": "Sorted", "c-tell_customer": "on"})
        self.assertEqual(Ticket.objects.get(pk=t.pk).status, Ticket.CLOSED)
        r = self.client.get(url)
        self.assertContains(r, "Sorted")
        self.assertContains(r, "Waiting on customer")
        self.client.post(url, {"action": "reopen"})
        self.assertEqual(Ticket.objects.get(pk=t.pk).status, Ticket.OPEN)
        self.assertContains(self.client.get("/desk/?q=" + t.ref), t.ref)

    def test_agent_opens_a_ticket_for_a_caller(self):
        self.client.force_login(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post("/desk/new/", {"email": "caller@co.za", "subject": "Phone call", "product": "pi-cashflow",
                                                "ticket_type": TicketType.objects.get(name="Request").pk,
                                                "body": "As discussed, we'll check your import."})
        t = Ticket.objects.get()
        self.assertRedirects(r, f"/desk/{t.number}/")
        self.assertEqual((t.status, t.agent, t.source), (Ticket.OPEN, self.agent, Ticket.DESK))
        self.assertEqual(mail.outbox[0].to, ["caller@co.za"])
        self.assertIn("we'll check your import", mail.outbox[0].body)


class AddressTests(TestCase):
    def test_bare_address_opens_the_support_page_and_setup_links_to_the_desk(self):
        self.assertRedirects(self.client.get("/"), "/support/", fetch_redirect_response=False)
        boss = get_user_model().objects.create_superuser("boss", "boss@pi.test", "a-long-password-4")
        self.client.force_login(boss)
        r = self.client.get("/admin/")
        self.assertContains(r, '<a href="/desk/">Support Desk</a>')
        self.assertNotContains(r, "View site")


class ProfileTests(SupportTestCase):
    def png(self):
        from io import BytesIO

        from PIL import Image

        out = BytesIO()
        Image.new("RGB", (400, 300), "red").save(out, "PNG")
        return SimpleUploadedFile("me.png", out.getvalue(), "image/png")

    def test_agent_changes_own_profile_photo_and_password(self):
        self.client.force_login(self.user)
        page = self.client.get("/desk/")
        self.assertContains(page, "Performance Insight Support Desk</a>")
        self.assertContains(page, 'href="/desk/profile/"')
        self.assertNotContains(page, 'href="/admin/">Setup')  # not staff
        r = self.client.post("/desk/profile/", {"first_name": "Thandi", "last_name": "Mokoena", "email": "piet@pi.test"})
        self.assertContains(r, "Another login already uses this email.")
        r = self.client.post("/desk/profile/", {"first_name": "Thandi", "last_name": "Mokoena",
                                                "email": "Thandi.M@pi.test", "photo": self.png()})
        self.assertRedirects(r, "/desk/profile/")
        self.user.refresh_from_db()
        self.agent.refresh_from_db()
        self.assertEqual((self.user.get_full_name(), self.user.email, self.agent.notify),
                         ("Thandi Mokoena", "thandi.m@pi.test", False))
        photo = self.client.get(f"/desk/photo/{self.agent.pk}/")
        from PIL import Image
        self.assertEqual(Image.open(__import__("io").BytesIO(b"".join(photo.streaming_content))).size, (256, 256))
        self.assertContains(self.client.get("/desk/"), self.agent.photo_url)
        self.client.logout()
        self.assertEqual(self.client.get(f"/desk/photo/{self.agent.pk}/").status_code, 302)
        self.client.force_login(self.user)
        old = self.agent.photo.name
        self.client.post("/desk/profile/", {"first_name": "Thandi", "email": "thandi.m@pi.test", "remove_photo": "on",
                                            "notify": "on"})
        self.agent.refresh_from_db()
        self.assertFalse(self.agent.photo)
        self.assertFalse(self.agent.photo.storage.exists(old))
        r = self.client.post("/desk/profile/password/", {"old_password": "a-long-password-1",
                                                         "new_password1": "another-long-pass-9",
                                                         "new_password2": "another-long-pass-9"})
        self.assertRedirects(r, "/desk/profile/")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("another-long-pass-9"))
        self.assertEqual(self.client.get("/desk/").status_code, 200)  # still signed in

    def test_bad_photo_and_setup_link_for_staff(self):
        self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.assertContains(self.client.get("/desk/"), 'href="/admin/">Setup')
        r = self.client.post("/desk/profile/", {"first_name": "T", "email": "thandi@pi.test",
                                                "photo": SimpleUploadedFile("x.png", b"not a picture", "image/png")})
        self.assertContains(r, "could not be read")


class TypeAndAgentEmailTests(SupportTestCase):
    def test_types_on_the_form_the_desk_and_the_filter(self):
        r = self.client.get("/support/?type=feature%20request")
        self.assertContains(r, "Feature Request – Something new")
        feature = TicketType.objects.get(name="Feature Request")
        self.assertEqual(r.context["form"].initial["ticket_type"], feature)
        r = self.client.post("/support/", {"name": "Jan", "email": "jan@acme.co", "product": "pi-safety",
                                           "subject": "Dark mode", "body": "Please", "t": self.stamp()})
        self.assertContains(r, "This field is required")  # the type must be chosen
        wish = self.ticket(ticket_type=feature, subject="Dark mode")
        bug = self.ticket(ticket_type=TicketType.objects.get(name="Incident"), subject="Upload fails")
        self.client.force_login(self.user)
        r = self.client.get(f"/desk/?type={feature.pk}")
        self.assertContains(r, wish.ref)
        self.assertNotContains(r, bug.ref)
        self.client.post(f"/desk/{bug.number}/", {"action": "type", "t-ticket_type": feature.pk})
        bug.refresh_from_db()
        self.assertEqual(bug.ticket_type, feature)
        self.assertTrue(bug.events.filter(text="Type: Incident → Feature Request").exists())
        services.close(bug, "Added to the list", self.agent)
        Ticket.objects.filter(pk=bug.pk).update(closed_at=timezone.now() - timedelta(days=30))
        bug.refresh_from_db()
        self.assertEqual(services.customer_reply(bug, "Any news?").ticket_type, feature)  # follow-on keeps it

    def test_assigning_to_someone_else_emails_them(self):
        t = self.ticket()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.assign(t, self.agent2, self.agent)
        self.assertEqual([m.to for m in mail.outbox], [["piet@pi.test"]])
        self.assertIn("Thandi assigned PI-00001 to you", mail.outbox[0].body)
        self.assertIn("https://help.pi.test/desk/1/", mail.outbox[0].body)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.assign(t, self.agent, self.agent)  # taking it yourself: no email
        self.assertEqual(mail.outbox, [])

    def test_status_changed_by_someone_else_emails_the_owner(self):
        t = self.ticket()
        services.assign(t, self.agent2, self.agent2)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.hold(t, self.third, "Vendor", self.agent2)  # own change: no email
        self.assertEqual(mail.outbox, [])
        with self.captureOnCommitCallbacks(execute=True):
            services.resume(t, self.agent)
        self.assertEqual([m.to for m in mail.outbox], [["piet@pi.test"]])
        self.assertIn("Thandi changed the status of your ticket PI-00001: On Hold → Open", mail.outbox[0].body)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.close(t, "Done", self.agent)
        self.assertIn("Open → Closed", mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].to, ["piet@pi.test"])

    def test_customer_reply_says_what_it_changed(self):
        t = self.ticket()
        services.assign(t, self.agent2, self.agent2)
        services.close(t, "Done", self.agent2)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.customer_reply(t, "Still broken")
        alert = [m for m in mail.outbox if m.to == ["piet@pi.test"]][0]
        self.assertIn("this opened the closed ticket again", alert.body)
        services.hold(t, self.waiting, "", self.agent2)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            services.customer_reply(t, "Here is the log")
        self.assertIn("this took the ticket off hold", mail.outbox[0].body)
