# PI - Licensing Service

Licences for the PI apps (Safety Compliance Insight, PI-Cashflow Management, later products).
Owner: Johann Kruger (Simpology). Design: https://claude.ai/artifact/VJAm4jcwHu1XLs9AEoE3hL

## Stack and how to run

- Django 5.2, PostgreSQL 16, waitress + whitenoise, same conventions as the two apps (`.env`, `start.sh`).
  No django-tenants: this service has one shared database `pi_licensing`.
- Port **8002** (Cash Flow 8000, Safety Compliance 8001).
- Ubuntu server (office): `/opt/pi-licensing-service`, runs as `piapps`, systemd `pi-licensing` and
  `pi-licensing-mail`. Update with `./scripts/ubuntu/update.sh` (backup to `backups/`, keeps 30; pull, packages,
  migrate, restart both, check). It never touches `keys/`.
- Python 3.11+: always `.venv/bin/python manage.py ...`; `./start.sh --install` makes the venv (on macOS in
  `.venv.nosync`, so iCloud leaves it alone). Tests: `manage.py test licensing support` and the package tests
  (`cd package && python -m unittest discover -s tests`); all must pass before a commit.
  `DB_ENGINE=sqlite` runs them without PostgreSQL for a quick check only.

## Rules

- `package/src/pi_license` (src layout, so a stray `pi_license` folder can't hide it) is installed by both apps:
  keep it dependency-light (cryptography only, standard library for HTTP) and backwards compatible. Certificate format changes bump `SCHEMA_VERSION`
  (optional claims left out when empty, like `account`/`installation`, don't: older packages ignore them).
  Bump the package version in `package/pyproject.toml` with every change, and the apps pin a commit in requirements.
- Proof (`licensing/proof.py`): an app key only lists or uses licences its account has proved: an email confirmed
  with an emailed six-digit code (`EmailCode` hashed, `EmailProof` 24 h), the linked organisation (`OrgLink`, made
  from a confirmed email of that organisation or by using one of its licences) or the certificate. Never return or
  create anything for an unconfirmed email. The website key (no product) needs no proof.
- One Org ID across different apps works on every plan. A second account of the same app (separate companies in a
  group) may link to an organisation (`org-links` or activation) only while it holds a usable licence of that app
  with `multi_account` (Enterprise): `proof.check_room`, error `enterprise_needed`. Accounts are told apart by
  account name, so the same account on a new server is not counted twice; links made before stay.
- One licence, one app account: `Activation` (unique per licence, app client + schema name); `services.InUse` when
  another account has it. Free licences are per account. Certificates name the account once tied.
- Organisations (`Organisation`): `org_id` ORG-<pk, 5 digits> is set once on the first save from the primary key,
  so it is unique across products and never reused; `save()` refuses a change and `delete()` refuses always (admin
  too; Customer FK is PROTECT). Customers belong to one organisation; certificates carry `org` (name) and `org_id`
  (optional claim). Manual licences in the admin pick a Customer (autocomplete), never type an email.
- Products and tiers are data (`Product`, `Tier`), never code. The agreed tiers (Free, Starter, Professional,
  Enterprise; codes `<app>-t1..t4` never change) are in `licensing/catalogue.py`, loaded by migrations 0002 and 0010;
  later changes are made in the admin or by a new data migration. `Tier.features` lists every feature the tier
  includes (each tier has the lower tiers' too); the apps check them, the store shows what each adds
  (`store.FEATURE_LABELS`, `FREE_INCLUDES`). Each tier has a yearly (`price_usd`, `provider_price_id`) and a monthly
  price (`price_month_usd`, `provider_price_id_month`); `License.interval` records which was bought.
  `current_certificate` issues a new certificate when the tier's limits, features or grace days change.
- Limits are a plain name → number map (`null` = unlimited). Safety Compliance counts clients + business units +
  sites together as `org_units`.
- Licence rules live in `licensing/services.py`: a paid licence counts while active, payment overdue or cancelled
  until period end + the product's `grace_days` (Admin → Products; certificates carry it to the apps); then it expires and the customer is on the product's free tier (issued on
  the spot, renews itself). Data in the apps is never touched by a lapse.
- Private keys only in `SIGNING_KEYS_DIR/<kid>.pem` (mode 600, never committed); only `licensing/keystore.py`
  reads them. Never delete an old key file: certificates signed with it must keep verifying.
- API keys: only the SHA-256 hash is stored (`AppClient`); app keys are limited to their product. The API is server
  to server; keys never go to a browser.
- South African English, plain short wording, as in the apps.

## Support desk (`support` app)

- Public `/support/` (request form, prefilled from the apps' Help links: `?app=<product code>&account=&org=&email=&name=`;
  honeypot + signed time stamp + SUPPORT_REQUESTS_PER_HOUR) and `/support/my/` (own tickets after an emailed code,
  session 24 h). Agents work on `/desk/` (Agent rows; superusers get one). Rules only in `support/services.py`:
  Unassigned → Open (assigned) → On Hold (HoldReason required) → Closed (resolution required); every change is a
  TicketEvent (timing: `hold_seconds`, `total_seconds`). Customer reply: ends a `waits_on_customer` hold, reopens a
  closed ticket within SUPPORT_REOPEN_DAYS, later starts a new ticket (`previous`).
- Ticket types (`TicketType`, Setup → Ticket Types; Incident, Request, Feature Request from migration 0005): required
  on the request form (`?type=<name>` preselects), set on the desk (`set_type`, logged), list filter. Agent emails:
  `_tell_agent` sends "assigned to you" when someone else assigns a ticket, and the owner gets `agent_status` when
  another agent changes its status (`_set_status(..., actor=)`); customer-reply alerts say when the reply reopened
  the ticket or ended a hold.
- Email: subject `[PI-00042]`, Message-ID `<ticket-N-...@SUPPORT_MAIL_DOMAIN>`, reply line on top.
  `support/mail_in.py` (`fetch_support_mail`, IMAP UNSEEN, marked read after filing, InboundMail once per
  Message-ID): ticket's email = customer reply, agent's email = reply to the customer (`#note` = internal), anyone
  else = new ticket; quoted text cut; auto-replies skipped. Attachments in MEDIA_ROOT, only through `support_file`.
- Look: `support/base.html` uses the apps' colour variables (light/dark, `localStorage.theme`, same key as Setup's
  toggle). Desk header: brand, Tickets, New Ticket, Setup (staff only, `/admin/`), avatar + name → My Profile
  (`support/profile.py`: name, email, photo as a 256 px square JPEG served by `desk_photo` to agents only, new-ticket
  emails, appearance, Change Password). Setup's "View site" link is the Support Desk (`templates/admin/base_site.html`).

## GitHub

- `SimpologyGroup/pi-licensing-service` (private). Features and data model changes go on a branch with a pull
  request for Johann to merge.

## Store and Paddle

- `licensing/store.py` (public pages `/store/`, `/store/<tier code>/`, `/store/thanks/`, webhook `/webhooks/paddle`)
  and `licensing/paddle.py` (signature check, events → licences, licence email). Plans come from Product/Tier; a
  tier is for sale only with `provider_price_id` and `PADDLE_CLIENT_TOKEN`.
- Webhooks: `Paddle-Signature` HMAC checked with `PADDLE_WEBHOOK_SECRET` (never sent to a browser; the client-side
  token is). Every event is stored once (`WebhookEvent`); an older event than one applied to the same
  subscription is skipped. Licences are matched by `provider_subscription_id`, tiers by price id; revoked stays
  revoked. Store labels for limits are in `store.LIMIT_LABELS`.

