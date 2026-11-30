from django.contrib import admin

from .models import Agent, HoldReason, InboundMail, Message, Ticket, TicketEvent, TicketType


@admin.register(Agent)
class AgentAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "active", "notify")
    list_filter = ("active",)
    autocomplete_fields = ("user",)

    @admin.display(description="Email")
    def email(self, obj):
        return obj.user.email


@admin.register(HoldReason)
class HoldReasonAdmin(admin.ModelAdmin):
    list_display = ("name", "order", "waits_on_customer", "active")
    list_editable = ("order", "active")


@admin.register(TicketType)
class TicketTypeAdmin(admin.ModelAdmin):
    """Kinds of ticket customers choose from; one in use can be switched off (Active) but not deleted."""
    list_display = ("name", "description", "order", "active")
    list_editable = ("order", "active")


class MessageInline(admin.StackedInline):
    model = Message
    extra = 0
    can_delete = False
    fields = ("kind", "author", "created", "via", "body")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


class EventInline(admin.TabularInline):
    model = TicketEvent
    extra = 0
    can_delete = False
    fields = ("at", "kind", "text", "from_status", "to_status", "by")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    """Read-only list; tickets are worked on the desk (/desk/)."""
    list_display = ("ref", "ticket_type", "subject", "email", "product", "agent", "status", "created")
    list_filter = ("status", "ticket_type", "product", "agent", "source")
    search_fields = ("subject", "email", "company", "org_id", "number")
    inlines = [MessageInline, EventInline]
    readonly_fields = [f.name for f in Ticket._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(InboundMail)
class InboundMailAdmin(admin.ModelAdmin):
    list_display = ("received", "sender", "subject", "result", "ticket")
    search_fields = ("sender", "subject", "message_id")
    readonly_fields = ("message_id", "sender", "subject", "received", "result", "ticket")

    def has_add_permission(self, request):
        return False
