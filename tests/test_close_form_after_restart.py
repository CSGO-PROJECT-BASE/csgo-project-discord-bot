"""11 Dec 2026. The close form must still close the ticket after a bot
restart. Before, the bot only knew a close form while it stayed running; a
form opened before a restart was thrown away on Submit and Discord said
"Something went wrong. Try again." Now the sent form is read straight from
what Discord sends, so nothing has to be remembered."""
import os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import discord

import storage
from cogs import tickets as T, ticket_close, ticket_forms
from test_ticket_form_and_rating import Interaction, clean, GOOD, ticket_of  # noqa: F401 - clean is an autouse fixture
from test_creators_tickets_automod import guild, run  # noqa: F401 - guild is a fixture


def sent_form(guild, user, channel, custom_id, boxes, newer_layout=False):
    i = Interaction(guild, user, channel)
    i.type = discord.InteractionType.modal_submit
    if newer_layout:
        rows = [{"type": 18, "component": {"type": 4, "custom_id": k, "value": v}} for k, v in boxes.items()]
    else:
        rows = [{"type": 1, "components": [{"type": 4, "custom_id": k, "value": v}]} for k, v in boxes.items()]
    i.data = {"custom_id": custom_id, "components": rows}
    return i


def test_staff_close_form_works_without_the_bot_remembering_it(guild):
    m = guild.member("player")
    async def send(text=None, **kw): return types.SimpleNamespace(id=777)
    m.send = send
    channel = ticket_of(guild, m)
    staff = guild.member("mod")
    i = sent_form(guild, staff, channel, "csticket:close", {"reason": "told them due to playercount at this time of day"})
    assert run(T.handle_close_form(i)) is True
    assert not storage.data["open_tickets"] and channel.deleted
    assert "Ticket closed by" in i.said


def test_player_close_form_with_stars_in_the_newer_layout(guild):
    m = guild.member("happy")
    channel = ticket_of(guild, m)
    i = sent_form(guild, m, channel, "csticket:close:rated", {"stars": "4", "reason": "sorted, thanks"}, newer_layout=True)
    assert run(T.handle_close_form(i)) is True
    assert not storage.data["open_tickets"] and channel.deleted
    assert storage.data["ticket_ratings"]["by_star"] == {"4": 1}


def test_other_forms_are_left_alone(guild):
    m = guild.member("happy")
    i = sent_form(guild, m, None, "csticket:form:launcher", {"summary": GOOD})
    assert run(T.handle_close_form(i)) is False


def test_the_form_object_itself_does_nothing_so_nothing_closes_twice(guild):
    m = guild.member("happy")
    channel = ticket_of(guild, m)
    modal = ticket_close.CloseTicketModal(ask_stars=False)
    run(modal.on_submit(Interaction(guild, m, channel)))
    assert str(channel.id) in storage.data["open_tickets"] and not channel.deleted


# 16 Dec 2026: the ticket form (the one behind each panel button) the same way.

def test_ticket_form_opens_a_ticket_without_the_bot_remembering_it(guild):
    m = guild.member("newplayer")
    i = sent_form(guild, m, None, "csticket:form:launcher", {"summary": GOOD, "when": "today"})
    assert run(T.handle_ticket_form(i)) is True
    assert len(storage.data["open_tickets"]) == 1
    assert "Your ticket is open" in i.said


def test_ticket_form_in_the_newer_layout(guild):
    m = guild.member("newplayer2")
    i = sent_form(guild, m, None, "csticket:form:game", {"summary": GOOD, "when": "joining a match"}, newer_layout=True)
    assert run(T.handle_ticket_form(i)) is True
    assert len(storage.data["open_tickets"]) == 1


def test_ticket_form_still_refuses_a_thin_description(guild):
    m = guild.member("newplayer3")
    i = sent_form(guild, m, None, "csticket:form:launcher", {"summary": "help"})
    assert run(T.handle_ticket_form(i)) is True
    assert not storage.data["open_tickets"]
    assert "too short" in i.said


def test_ticket_form_for_a_kind_no_longer_on_the_panel(guild):
    m = guild.member("newplayer4")
    i = sent_form(guild, m, None, "csticket:form:gone_now", {"summary": GOOD})
    assert run(T.handle_ticket_form(i)) is True
    assert not storage.data["open_tickets"]


def test_close_forms_are_not_taken_as_ticket_forms(guild):
    m = guild.member("happy")
    i = sent_form(guild, m, None, "csticket:close", {"reason": "done"})
    assert run(T.handle_ticket_form(i)) is False


def test_the_ticket_form_object_itself_does_nothing_so_nothing_opens_twice(guild):
    m = guild.member("newplayer5")
    modal = ticket_forms.TicketFormModal("launcher")
    run(modal.on_submit(Interaction(guild, m)))
    assert not storage.data["open_tickets"]
