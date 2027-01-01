"""
Region roles: which region a player is in (from their usual ping and the
country Windows is set to) and giving them that region's role. NOT a cog:
cogs/live_info.py runs sync_regions() on a timer, and cogs/set_roles.py has
the Hide my region button. Split out of cogs/live_info.py on 19 Dec 2026.
"""
from __future__ import annotations

import asyncio

import discord

import botlog
from cogs import set_roles
from cogs.live_settings import conf
from cogs.supporter_roles import is_proven_link
from storage import data, save_data

REGION_CHANGES_PER_RUN = 40  # so a first run on a big server is spread out

CONTINENT_NAMES = ("Europe", "North America", "South America", "Asia", "Oceania", "Africa")

_CONTINENT_CODES = {
    "Europe": "AD AL AT AX BA BE BG BY CH CY CZ DE DK EE ES FI FO FR GB GG GI GR HR HU IE IM IS IT JE LI LT LU "
              "LV MC MD ME MK MT NL NO PL PT RO RS RU SE SI SJ SK SM UA VA XK",
    "North America": "AG AI AW BB BL BM BQ BS BZ CA CR CU CW DM DO GD GL GP GT HN HT JM KN KY LC MF MQ MS MX NI "
                     "PA PM PR SV SX TC TT US VC VG VI",
    "South America": "AR BO BR CL CO EC FK GF GY PE PY SR UY VE",
    "Asia": "AE AF AM AZ BD BH BN BT CN GE HK ID IL IN IQ IR JO JP KG KH KP KR KW KZ LA LB LK MM MN MO MV MY NP "
            "OM PH PK PS QA SA SG SY TH TJ TL TM TR TW UZ VN YE",
    "Oceania": "AS AU CK FJ FM GU KI MH MP NC NF NR NU NZ PF PG PN PW SB TK TO TV VU WF WS",
    "Africa": "AO BF BI BJ BW CD CF CG CI CM CV DJ DZ EG EH ER ET GA GH GM GN GQ GW KE KM LR LS LY MA MG ML MR "
              "MU MW MZ NA NE NG RE RW SC SD SH SL SN SO SS ST SZ TD TG TN TZ UG YT ZA ZM ZW",
}

CONTINENT_OF = {code: name for name, codes in _CONTINENT_CODES.items() for code in codes.split()}


def continent_for(country: str) -> str | None:
    return CONTINENT_OF.get((country or "").strip().upper())


# Our game servers are in Germany. Nobody in the Americas or Oceania gets
# under this ping to them (New York to Frankfurt is about 80 ms between data
# centres, before home internet), so a ping this low means Europe.
EUROPE_PING_MS = 80

# Windows guesses that a low ping overrules. Asia and Africa are left alone,
# because Turkey, Israel, Egypt or Morocco can have a low ping to Germany too.
_PING_OVERRULES = (None, "North America", "South America", "Oceania")


def region_for(country: str, ping=None) -> str | None:
    """The continent role for a player: their Windows country, unless their
    usual ping to our servers proves they are in Europe."""
    continent = continent_for(country)
    if isinstance(ping, (int, float)) and not isinstance(ping, bool) \
            and 0 <= ping < EUROPE_PING_MS and continent in _PING_OVERRULES:
        return "Europe"
    return continent


# ---------------------------------------------------------------------------
# Region roles
# ---------------------------------------------------------------------------

def _region_role(guild, continent: str):
    role = guild.get_role(conf()["region_role_ids"].get(continent) or 0)
    if role is None:
        role = discord.utils.get(guild.roles, name=continent)
        if role is not None:
            conf()["region_role_ids"][continent] = role.id
    return role


async def remove_region_role(member) -> bool:
    """Take away the region role the bot gave this member, if any."""
    c = conf()
    continent = c["region_granted"].pop(str(member.id), None)
    if continent is None:
        return False
    save_data(data)
    role = _region_role(member.guild, continent)
    if role is not None and role in member.roles:
        await member.remove_roles(role, reason="Region role hidden or no longer right")
    return True


async def sync_regions(guild, feed: dict) -> int:
    """Give each launcher-linked player the role for their continent. Returns
    how many members were changed."""
    countries = feed.get("countries")
    pings = feed.get("pings")
    if not isinstance(countries, dict):
        countries = {}
    if not isinstance(pings, dict):
        pings = {}
    if not countries and not pings:
        return 0
    c = conf()
    changed = 0
    for uid, player in list(data["players"].items()):
        if changed >= REGION_CHANGES_PER_RUN:
            break
        if not is_proven_link(player):
            continue
        member = guild.get_member(int(uid)) if str(uid).isdigit() else None
        if member is None:
            continue
        if set_roles.region_hidden(uid):
            if uid in c["region_granted"]:
                await remove_region_role(member)
                changed += 1
            continue
        steam_id = str(player.get("steam_id") or "")
        continent = region_for(countries.get(steam_id) or "", pings.get(steam_id))
        if continent is None:
            continue
        try:
            role = _region_role(guild, continent)
            if role is None:
                role = await guild.create_role(name=continent, reason="Region roles from the launcher")
                c["region_role_ids"][continent] = role.id
                botlog.decision("live", f"made the region role {continent}")
            previous = c["region_granted"].get(uid)
            if previous and previous != continent:
                old = _region_role(guild, previous)
                if old is not None and old in member.roles:
                    await member.remove_roles(old, reason="Region changed")
            if role not in member.roles:
                await member.add_roles(role, reason="Region from the launcher")
                changed += 1
                await asyncio.sleep(0.3)
            if previous != continent:
                c["region_granted"][uid] = continent
        except discord.HTTPException as error:
            botlog.swallowed(f"live: region role for {botlog.who(member)}", error)
    if changed:
        save_data(data)
        botlog.decision("live", f"region roles: {changed} members brought up to date")
    return changed
