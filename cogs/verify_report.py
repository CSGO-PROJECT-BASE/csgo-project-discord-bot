"""
The report card staff see for an application (review channel, log channel and
/cs verify check). NOT a cog. Split out of cogs/verification.py on 19 Dec 2026.
"""
from __future__ import annotations

import discord

import crossban_api
from cogs import verify_sources as vs
from cogs.verify_common import COLOUR, OUTCOME_WORD, bullet, clip, thresholds


# The card staff see with everything that was found.
def evidence_embed(ev: vs.Evidence, decision: vs.Decision, answers: dict | None, title: str) -> discord.Embed:
    e = discord.Embed(title=title, colour=COLOUR.get(decision.outcome, discord.Color.greyple()))
    e.description = f"**Automatic result: {OUTCOME_WORD[decision.outcome]}**"
    reasons = decision.deny + decision.fix + decision.review
    if reasons:
        e.add_field(name="Why", value=clip(bullet(reasons)), inline=False)
    if decision.passed:
        e.add_field(name="Checks passed", value=clip(bullet(decision.passed)), inline=False)

    hours = f"{ev.hours:,.0f}" if ev.hours is not None else "unknown"
    if ev.hours is not None and getattr(ev, "hours_csgo", None):
        hours += f" hours ({ev.hours_cs2 or 0:,.0f} in CS2, {ev.hours_csgo:,.0f} in the CS:GO app)"
    else:
        hours += " hours"
    bans = "unknown" if ev.vac_bans is None else f"{ev.vac_bans} VAC, {ev.game_bans} game"
    privacy = {True: "public", False: "private", None: "unknown"}[ev.profile_public]
    e.add_field(
        name="Steam",
        value=f"{ev.steam_name or '?'} (`{ev.steam_id}`)\nProfile {privacy}, {hours}\nBans: {bans}",
        inline=True,
    )
    medals = ", ".join(
        f"S{s} {vs.MEDAL_NAMES.get(int(c), '?')}" for s, c in sorted(ev.season_medals.items(), reverse=True)
    ) or "none found"
    premier = f"{ev.premier_best:,} ({ev.premier_best_source})" if ev.premier_best else "not found"
    faceit = f"level {ev.faceit_best_level} ({ev.faceit_best_source})" if ev.faceit_best_level else "not found"
    # 13 Dec 2026: FastCup, only shown when they gave a profile link.
    fastcup_url = getattr(ev, "fastcup_url", None)
    fastcup_rating = getattr(ev, "fastcup_rating", None)
    fastcup = ""
    if fastcup_url:
        shown = f"{fastcup_rating:,}" if fastcup_rating is not None else (
            ev.sources.get(vs.FASTCUP_SOURCE) or "not read")
        fastcup = f"\nFastCup: {shown} ([profile]({fastcup_url}))"
    rank_on = thresholds().rank_on
    e.add_field(
        name="Rank",
        value="Not looked at: the rank rule is off" if not rank_on else
              f"Best Premier: {premier}\nSeason medals: {medals}\nBest FACEIT: {faceit}"
              + (f"\nFACEIT account: {ev.faceit_nickname}" if ev.faceit_nickname else "")
              + fastcup
              + (f"\nEsplay: {ev.esplay_best:,} ({ev.esplay_best_source})"
                 if getattr(ev, "esplay_best", None) else ""),
        inline=True,
    )
    # 22 Nov 2026: CSTracker's suspected cheater score is read again, through
    # csst.at's official API. Shown whenever the key is set, so staff can see
    # "not found" as well as a score.
    if vs.CSST_API_KEY or ev.trust is not None or ev.vaclive_flags is not None:
        trust = f"{ev.trust:.0f}% ({ev.trust_source})" if ev.trust is not None else "not found"
        vaclive = "unknown" if ev.vaclive_flags is None else str(ev.vaclive_flags)
        lines = [f"Trust rating (100 = trusted, low = suspected cheater): {trust}",
                 f"VAC live flags: {vaclive}"]
        reasons = getattr(ev, "trust_reasons", None) or []
        red = getattr(ev, "red_signs", None) or []
        if reasons:
            lines.append("What lowered it: " + ", ".join(reasons[:5]))
        if red:
            lines.append("Marked red by CSTracker: " + ", ".join(red[:6]))
        e.add_field(name="Trust (CSTracker)", value=clip("\n".join(lines), 1024), inline=False)
    crossbans = getattr(ev, "crossbans", None) or []
    if crossbans:
        # 17 Oct 2026: bans on CrossBan, the list shared between servers.
        e.add_field(
            name=f"CrossBan: banned in {len(crossbans)} place(s)",
            value=clip(bullet(crossban_api.describe(b) for b in crossbans)),
            inline=False,
        )
    e.add_field(name="Sources", value=clip(bullet(f"{k}: {v}" for k, v in ev.sources.items())), inline=False)
    if answers:
        if rank_on:
            e.add_field(name="FACEIT they typed", value=clip(answers.get("faceit") or "N/A", 256), inline=True)
        if answers.get("fastcup"):
            e.add_field(name="FastCup they typed", value=clip(answers["fastcup"], 256), inline=True)
        e.add_field(name="How they found us", value=clip(answers.get("found"), 256), inline=True)
        e.add_field(name="What they hope to see", value=clip(answers.get("hopes"), 700), inline=False)
        if answers.get("steam"):
            # 4 Oct 2026: shown so staff can see at a glance when the link
            # somebody pasted is not their own profile.
            e.add_field(name="Steam link they typed", value=clip(f"`{answers['steam']}`", 256), inline=False)
    e.add_field(
        name="Links",
        value=" | ".join(f"[{k}]({v})" for k, v in vs.links_for(ev.steam_id).items()),
        inline=False,
    )
    return e
