"""5 Dec 2026. Staff tickets: staff open tickets straight from the panel with
no form, as many as they like, and closing one asks for no star rating."""
import os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import storage
from cogs import tickets as T, ticket_close, ticket_forms
from test_ticket_form_and_rating import Interaction, clean, GOOD  # noqa: F401 - clean is an autouse fixture
from test_creators_tickets_automod import guild, run  # noqa: F401 - guild is a fixture


def staff_member(guild):
    m = guild.member("mod")
    m.roles.append(guild.staff)
    return m


def test_staff_skip_the_form_and_can_open_many(guild):
    staff = staff_member(guild)
    for n in range(3):
        i = Interaction(guild, staff)
        run(ticket_forms.start_ticket_form(i, "other"))
        assert i.response.modal is None
    tickets = list(storage.data["open_tickets"].values())
    assert len(tickets) == 3 and all(t["user_id"] == staff.id and t.get("staff_ticket") for t in tickets)
    channel = guild.get_channel(int(next(iter(storage.data["open_tickets"]))))
    overwrite = channel.overwrites[staff]
    assert overwrite.attach_files and overwrite.embed_links


def test_players_still_get_the_form_and_one_ticket(guild):
    m = guild.member("foxie")
    run(ticket_forms.submit_ticket_form(Interaction(guild, m), "launcher", {"summary": GOOD, "when": "today"}))
    i = Interaction(guild, m)
    run(ticket_forms.start_ticket_form(i, "game"))
    assert i.response.modal is None and len(storage.data["open_tickets"]) == 1
    (ticket,) = storage.data["open_tickets"].values()
    assert not ticket.get("staff_ticket")
    channel = guild.get_channel(int(next(iter(storage.data["open_tickets"]))))
    assert channel.overwrites[m].attach_files and channel.overwrites[m].embed_links


def test_closing_a_staff_ticket_asks_no_stars_and_sends_no_dm(guild):
    staff = staff_member(guild)
    run(ticket_forms.start_ticket_form(Interaction(guild, staff), "other"))
    (channel_id, _), = storage.data["open_tickets"].items()
    channel = guild.get_channel(int(channel_id))
    i = Interaction(guild, staff, channel)
    run(T.ask_to_close(i))
    assert [c.custom_id for c in i.response.modal.children] == ["reason"]
    run(ticket_close.close_ticket_now(Interaction(guild, staff, channel), "done", None, False))
    assert not storage.data["open_tickets"] and channel.deleted
    assert staff.dms == [] and storage.data.get("ticket_ratings", {}).get("count", 0) == 0
