"""
The rules of join verification: everything found out about an applicant
(Evidence), the limits staff can change (Thresholds), and decide(), the one
function that turns the facts into approve, review or deny. Nothing here asks
a website anything: cogs/verify_sources.py does that, and its notes at the top
explain the season medals. Split out of it on 19 Dec 2026.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict

import crossban_api

VALVE_SOURCE = "Valve game servers"

# The helper's Steam profile that players add as a friend (29 Sep 2026).
# RANK_HELPER_PROFILE in .env can change it.
RANK_HELPER_PROFILE = (os.getenv("RANK_HELPER_PROFILE") or "https://steamcommunity.com/id/your-helper-account/").strip()

FASTCUP_SOURCE = "FastCup"
LEETIFY_SOURCE = "Leetify API"

# The two checks for cheating that other sites do for us: their name in
# Evidence.sources -> what staff call it, and what it would have told us.
CSTRACKER_SOURCE = "CSTracker (csst.at API)"
CHEATER_CHECKS = {
    CSTRACKER_SOURCE: ("CSTracker", "their cheater rating and VAC live flags"),
    "CrossBan": ("CrossBan", "the ban list shared between servers"),
}

# Premier medal colour -> (lowest rating in that band, highest rating in it).
MEDAL_BANDS = {
    1: (0, 4999),
    2: (5000, 9999),
    3: (10000, 14999),
    4: (15000, 19999),
    5: (20000, 24999),
    6: (25000, 29999),
    7: (30000, 10**9),
}

MEDAL_NAMES = {1: "grey", 2: "light blue", 3: "blue", 4: "purple", 5: "pink", 6: "red", 7: "gold"}


# ---------------------------------------------------------------------------
# What we found out, and what we decided
# ---------------------------------------------------------------------------

# Everything that was found out about one applicant.
@dataclass
class Evidence:
    steam_id: str
    steam_name: str | None = None
    profile_url: str | None = None

    # Steam
    profile_public: bool | None = None       # None = could not ask Steam
    game_details_public: bool | None = None
    hours: float | None = None               # CS2 and CS:GO added together
    hours_cs2: float | None = None           # the app 730 part
    hours_csgo: float | None = None          # the separate CS:GO app part
    vac_bans: int | None = None
    game_bans: int | None = None
    days_since_last_ban: int | None = None

    # Rank. premier_best is the highest single rating any source showed us.
    premier_best: int | None = None
    premier_best_source: str | None = None
    premier_current: int | None = None
    season_medals: dict = field(default_factory=dict)   # {"4": 7, "3": 7, ...}
    faceit_best_level: int | None = None
    faceit_best_source: str | None = None
    faceit_nickname: str | None = None                  # the FACEIT account tied to this Steam
    # 13 Dec 2026: FastCup, only when the player gave a profile link.
    fastcup_rating: int | None = None        # CS2 5v5 rating, only if the profile is theirs
    fastcup_url: str | None = None           # the profile page that was read
    fastcup_other_steam: str | None = None   # the profile belongs to this other Steam account
    # 14 Dec 2026: best Esplay rating (Esportal's successor), from Leetify.
    esplay_best: int | None = None
    esplay_best_source: str | None = None

    # Trust
    trust: float | None = None
    trust_source: str | None = None
    # 22 Nov 2026: what moved CSTracker's score, worst first, e.g.
    # "K/D ratio -12.4%", and the stats it marks red (most suspicious).
    trust_reasons: list = field(default_factory=list)
    red_signs: list = field(default_factory=list)
    vaclive_flags: int | None = None
    other_platform_bans: list = field(default_factory=list)  # e.g. FACEIT bans from Leetify
    # 17 Oct 2026: bans on CrossBan, the list shared between Discord servers.
    # Each is {"guild_name", "reason", "banned_at", "matched_by", ...}.
    crossbans: list = field(default_factory=list)

    # Our rank helper can only see Steam friends (29 Sep 2026). When the
    # player hasn't added it yet, this is the helper's own SteamID64, so the
    # player can be told exactly who to add.
    valve_friend_needed: str | None = None

    # Per-source result, in plain words, for the review embed.
    sources: dict = field(default_factory=dict)

    # --- helpers the collectors use -------------------------------------
    def offer_premier(self, value: int | None, source: str) -> None:
        if value is None or value <= 0:
            return
        if self.premier_best is None or value > self.premier_best:
            self.premier_best = value
            self.premier_best_source = source

    def offer_faceit(self, level: int | None, source: str) -> None:
        if not level:
            return
        if self.faceit_best_level is None or level > self.faceit_best_level:
            self.faceit_best_level = level
            self.faceit_best_source = source

    def offer_esplay(self, value: int | None, source: str) -> None:
        if value is None or value <= 0:
            return
        if self.esplay_best is None or value > self.esplay_best:
            self.esplay_best = value
            self.esplay_best_source = source

    def offer_trust(self, value: float | None, source: str) -> None:
        if value is None:
            return
        if self.trust is None:
            self.trust, self.trust_source = value, source

    def offer_vaclive(self, count: int | None) -> None:
        if count is None:
            return
        self.vaclive_flags = max(self.vaclive_flags or 0, count)

    def source_ok(self, name: str) -> bool:
        return self.sources.get(name) == "ok"

    def unanswered(self) -> list[str]:
        """The cheater checks that were asked but did not answer (20 Dec 2026).
        No answer is not the same as nothing found. A player CSTracker does
        not know is an answer, and so is a check that isn't set up."""
        return [name for name in CHEATER_CHECKS if str(self.sources.get(name) or "").startswith("error")]

    def to_dict(self) -> dict:
        return asdict(self)


# The limits an applicant has to meet.
@dataclass
class Thresholds:
    premier_min: int = 7500
    faceit_min_level: int = 4
    fastcup_min: int = 750               # 13 Dec 2026: FastCup CS2 5v5 rating
    esplay_min: int = 1                  # 14 Dec 2026: Esplay rating (1 = any rating at all)
    min_hours: float = 100
    trust_review_at: float = 75.0       # this value AND BELOW goes to an admin
    review_unknown_trust: bool = False  # no trust rating anywhere -> admin (off: trust is a hint, 28 Sep 2026)
    # 7 Oct 2026: nobody could say whether the player has VAC live flags ->
    # admin. 22 Nov 2026: read again from CSTracker through csst.at's API. Still
    # off by default: with it on, every player CSTracker has never seen goes to
    # a mod, and the owner wants the bot, not moderators, to be the gate.
    review_unknown_vaclive: bool = False
    # 20 Dec 2026: CSTracker or CrossBan did not answer, even after asking
    # again -> admin. Off: let in, and the mods get a notice.
    review_no_answer: bool = False
    # 17 Oct 2026: an applicant on CrossBan is turned down instead of going to
    # an admin. Set with /cs crossban settings (applications).
    crossban_deny: bool = False

    # 20 Dec 2026: A RULE SET TO 0 IS OFF. It used to stay half on: with
    # Premier at 0, anyone without a Premier rating was still asked to add our
    # Steam account or sent to a mod, and with hours at 0, anyone with private
    # game details was still held up.
    @property
    def rank_on(self) -> bool:
        """Premier at 0 switches the whole rank rule off: the other ranks are
        only other ways to pass it."""
        return self.premier_min > 0

    @property
    def hours_on(self) -> bool:
        return self.min_hours > 0


@dataclass
class Decision:
    outcome: str                   # "approve" | "review" | "deny" | "fix"
    deny: list = field(default_factory=list)
    fix: list = field(default_factory=list)
    review: list = field(default_factory=list)
    passed: list = field(default_factory=list)

    def reasons(self) -> list:
        return {"deny": self.deny, "fix": self.fix, "review": self.review}.get(self.outcome, [])


def rank_summary(ev: Evidence) -> str:
    parts = []
    if ev.premier_best is not None:
        parts.append(f"Premier {ev.premier_best:,}")
    if ev.season_medals:
        best_colour = max(ev.season_medals.values())
        parts.append(f"best season medal {MEDAL_NAMES.get(best_colour, '?')}")
    if ev.faceit_best_level is not None:
        parts.append(f"FACEIT level {ev.faceit_best_level}")
    if ev.fastcup_rating is not None:
        parts.append(f"FastCup {ev.fastcup_rating:,}")
    if ev.esplay_best is not None:
        parts.append(f"Esplay {ev.esplay_best:,}")
    return ", ".join(parts) if parts else "no rank found"


def decide(
    ev: Evidence,
    th: Thresholds,
    *,
    duplicate_of: str | None = None,
    launcher_steam_mismatch: str | None = None,
    typed_faceit: str | None = None,
) -> Decision:
    """Turn evidence into approve / review / deny / fix.

    Order of precedence: a hard rule break (deny) beats everything, then
    something the player can fix themselves (fix), then anything an admin
    must look at (review). Only a clean sheet is approved.
    """
    d = Decision(outcome="approve")

    # ---- Bans -----------------------------------------------------------
    total_bans = None
    if ev.vac_bans is not None or ev.game_bans is not None:
        total_bans = (ev.vac_bans or 0) + (ev.game_bans or 0)
    if total_bans is None:
        d.review.append("Could not read Steam bans, so they need checking by hand.")
    elif total_bans >= 2:
        d.deny.append(
            f"The Steam account has {total_bans} VAC or game bans on record. "
            "Several bans are not allowed."
        )
    elif total_bans == 1:
        kind = "VAC ban" if (ev.vac_bans or 0) == 1 else "game ban"
        when = f", {ev.days_since_last_ban} days ago" if ev.days_since_last_ban is not None else ""
        d.review.append(
            f"One {kind} on record{when}. Steam does not say which game it was "
            "for, so an admin must check it is not a Counter-Strike ban."
        )
    else:
        d.passed.append("No VAC or game bans.")

    if ev.other_platform_bans:
        d.review.append("Banned on another platform: " + "; ".join(ev.other_platform_bans) + ".")

    # ---- CrossBan (17 Oct 2026) -------------------------------------------
    if ev.crossbans:
        servers = []
        for ban in ev.crossbans:
            name = str(ban.get("guild_name") or "Unnamed server")
            if name not in servers:
                servers.append(name)
        where = ", ".join(servers[:5]) + (f" and {len(servers) - 5} more" if len(servers) > 5 else "")
        if th.crossban_deny:
            # The player reads deny reasons, so other servers' reasons stay out.
            d.deny.append(
                f"You are on CrossBan, the ban list shared between Discord servers "
                f"(banned in {where})."
            )
        else:
            details = "; ".join(
                f"{ban.get('guild_name') or 'Unnamed server'}: "
                f"{str(ban.get('reason') or 'no reason given')[:120]} ({crossban_api.when(ban)})"
                for ban in ev.crossbans[:5]
            )
            d.review.append(
                f"On CrossBan, the ban list shared between servers: banned in {len(ev.crossbans)} "
                f"place(s). {details}."
            )
    elif ev.sources.get("CrossBan") == "ok":
        d.passed.append("Not on CrossBan.")

    # ---- VAC live -------------------------------------------------------
    if ev.vaclive_flags:
        d.deny.append(
            f"{ev.vaclive_flags} VAC live flag(s) found in their Premier history. "
            "Any VAC live flag is an instant denial."
        )
    elif ev.vaclive_flags == 0:
        d.passed.append("No VAC live flags.")
    elif th.review_unknown_vaclive:
        d.review.append(
            "VAC live flags could not be checked (CSTracker had no answer for this player)."
        )

    # ---- Steam profile and playtime --------------------------------------
    if ev.profile_public is False:
        d.fix.append(
            "Your Steam profile is private. Set Profile to Public in Steam "
            "(Profile, Edit Profile, Privacy Settings), then apply again."
        )
    if th.hours_on and ev.profile_public is not False and ev.game_details_public is False:
        d.fix.append(
            "Your Steam game details are private, so we can't see your CS "
            "hours. Set Game details to Public in Steam's Privacy Settings "
            "(and untick 'Always keep my total playtime private'), then apply again."
        )
    if not th.hours_on:
        if ev.profile_public is None:
            d.review.append("Steam could not be reached, so check by hand that their profile is public.")
    elif ev.hours is not None:
        if ev.hours < th.min_hours:
            d.deny.append(
                f"{ev.hours:.0f} hours in CS2 and CS:GO combined. "
                f"The minimum is {th.min_hours:.0f} hours."
            )
        else:
            d.passed.append(f"{ev.hours:,.0f} hours played.")
    elif ev.profile_public is None:
        d.review.append("Steam could not be reached, so hours and privacy need checking by hand.")
    elif ev.profile_public and ev.game_details_public is None:
        # 7 Oct 2026: Steam showed the profile but did not answer about
        # playtime (see check_steam). That is not the player's doing.
        d.review.append("Steam did not answer when asked for their hours, so those need checking by hand.")

    # ---- Rank (any season, Premier OR FACEIT) ------------------------------
    rank_met = not th.rank_on  # rule off: nothing to meet
    rank_ambiguous = False
    if th.rank_on and ev.premier_best is not None and ev.premier_best >= th.premier_min:
        rank_met = True
        d.passed.append(f"Premier {ev.premier_best:,} (from {ev.premier_best_source}).")
    for season, colour in sorted(ev.season_medals.items()):
        low, high = MEDAL_BANDS.get(int(colour), (0, 0))
        if low >= th.premier_min and not rank_met:
            rank_met = True
            d.passed.append(
                f"Season {season} Premier medal is {MEDAL_NAMES[int(colour)]} "
                f"({low:,}+ rating)."
            )
        elif low < th.premier_min <= high:
            rank_ambiguous = True
    if ev.faceit_best_level is not None and ev.faceit_best_level >= th.faceit_min_level and not rank_met:
        rank_met = True
        d.passed.append(f"FACEIT level {ev.faceit_best_level} (from {ev.faceit_best_source}).")
    # 13 Dec 2026: a FastCup rating counts too, but only from a profile that is
    # linked to the Steam account they applied with.
    if ev.fastcup_rating is not None and ev.fastcup_rating >= th.fastcup_min and not rank_met:
        rank_met = True
        d.passed.append(f"FastCup rating {ev.fastcup_rating:,} ({ev.fastcup_url}).")
    # 14 Dec 2026: an Esplay rating (Esportal's successor) counts too.
    if ev.esplay_best is not None and ev.esplay_best >= th.esplay_min and not rank_met:
        rank_met = True
        d.passed.append(f"Esplay rating {ev.esplay_best:,} (from {ev.esplay_best_source}).")
    if th.rank_on and ev.fastcup_other_steam:
        d.review.append(
            f"The FastCup profile they gave ({ev.fastcup_url}) belongs to a different Steam "
            f"account (`{ev.fastcup_other_steam}`), not the one they applied with."
        )

    if not rank_met and ev.valve_friend_needed:
        # 29 Sep 2026: Valve only tells our rank helper about its Steam
        # friends. The player can sort that in seconds, so it's a fix, not a
        # mod's job.
        link = RANK_HELPER_PROFILE or (
            f"https://steamcommunity.com/profiles/{ev.valve_friend_needed}"
            if ev.valve_friend_needed.isdigit() else "our Steam account")
        d.fix.append(
            f"**Next step:** add our Steam account as a friend: {link}\n"
            "Steam only shows your Premier rating to friends. It accepts your request straight away "
            "and removes you again after the check. Then press **Start verification** again."
        )

    if not rank_met:
        # A denial needs certainty on BOTH halves of the rule. Every Premier
        # season: only our rank helper (Valve's season medals) covers them.
        # FACEIT peak as well as current: nothing we ask shows the peak any
        # more (4 Nov 2026: csst.at dropped), so only "this Steam account has
        # no FACEIT account at all" settles it. Otherwise it's a mod's call,
        # never a wrong denial.
        premier_checked = ev.source_ok(VALVE_SOURCE)
        faceit_checked = ev.sources.get("FACEIT API") == "not found"
        seasons_checked = premier_checked and faceit_checked
        # 13 Dec 2026: a FastCup link that could not be read is never a reason
        # to turn someone down. It goes to a mod, who can open the link.
        fastcup_state = ev.sources.get(FASTCUP_SOURCE)
        fastcup_unread = bool(fastcup_state) and fastcup_state.startswith("error")
        # 22 Dec 2026 review: Esplay ratings are only seen through Leetify. When
        # Leetify did not answer, or has no key, a denial would be a guess.
        esplay_checked = ev.sources.get(LEETIFY_SOURCE) in ("ok", "not found")
        no_data = (ev.premier_best is None and not ev.season_medals
                   and ev.faceit_best_level is None and ev.fastcup_rating is None
                   and ev.esplay_best is None)
        if rank_ambiguous:
            d.review.append(
                "A Premier season medal shows 5,000 to 9,999, which can't tell us "
                f"whether they reached {th.premier_min:,}. Best found: {rank_summary(ev)}."
            )
        elif fastcup_unread:
            d.review.append(
                f"They gave a FastCup profile but it could not be read ({fastcup_state}). "
                f"Best found elsewhere: {rank_summary(ev)}. Check their FastCup rating by hand"
                + (f": {ev.fastcup_url}" if ev.fastcup_url else ".")
            )
        elif no_data:
            d.review.append("No Premier rating, season medal, FACEIT level, FastCup or Esplay rating could be found anywhere.")
        elif not seasons_checked:
            d.review.append(
                f"Best found so far is {rank_summary(ev)}, but "
                + ("past Premier seasons could not be checked (our rank helper had no answer)"
                   if not premier_checked else "their best ever FACEIT level can't be checked automatically")
                + ". Their links are below."
            )
        elif not esplay_checked:
            d.review.append(
                f"Best found so far is {rank_summary(ev)}, but their Esplay rating could not be seen: "
                + ("Leetify did not answer" if ev.sources.get(LEETIFY_SOURCE)
                   else "Leetify is not being asked (no LEETIFY_API_KEY in the bot's .env)")
                + ". Check Esplay by hand if they play there."
            )
        else:
            d.deny.append(
                f"Highest rank found in any season is {rank_summary(ev)}. The minimum "
                f"is Premier {th.premier_min:,}, FACEIT level {th.faceit_min_level}, "
                f"a FastCup rating of {th.fastcup_min:,} or "
                + ("any Esplay rating" if th.esplay_min <= 1 else f"an Esplay rating of {th.esplay_min:,}")
                + ". If you play on Esplay, sign in to Leetify (leetify.com) and connect your "
                "Esplay account there, so we can see your Esplay rating."
            )

    # ---- Trust rating (CSTracker's suspected cheater score) ------------------
    # 22 Nov 2026: read again, from csst.at's API. 100 is fully trusted, low is
    # suspicious. At or below the line it goes to a mod with the reasons
    # CSTracker gives, never straight to a denial: the score is a guess made
    # from stats, and good players can look odd too.
    if ev.trust is None:
        if th.review_unknown_trust:
            d.review.append("No trust rating found (CSTracker does not know this player).")
    elif ev.trust <= th.trust_review_at:
        why = ""
        if ev.trust_reasons:
            why += " What lowered it: " + ", ".join(ev.trust_reasons[:4]) + "."
        if ev.red_signs:
            why += " Marked red by CSTracker: " + ", ".join(ev.red_signs[:5]) + "."
        d.review.append(
            f"CSTracker trust rating (suspected cheater score) is {ev.trust:.0f}%, "
            f"which is {th.trust_review_at:.0f}% or below.{why}"
        )
    else:
        d.passed.append(f"CSTracker trust rating {ev.trust:.0f}%.")

    # ---- A cheater check that did not answer (20 Dec 2026) ------------------
    if th.review_no_answer:
        for name in ev.unanswered():
            label, what = CHEATER_CHECKS[name]
            d.review.append(f"{label} did not answer, so {what} could not be checked. "
                            "Press Recheck later, or look at the links below.")

    # ---- Account ownership / alt checks ---------------------------------
    if duplicate_of:
        d.review.append(
            f"This Steam account is already used by another Discord member ({duplicate_of})."
        )
    if launcher_steam_mismatch:
        d.review.append(
            "They previously linked a different Steam account through the launcher "
            f"({launcher_steam_mismatch})."
        )
    if th.rank_on and typed_faceit and ev.faceit_nickname and typed_faceit.lower() != ev.faceit_nickname.lower():
        d.review.append(
            f"They typed FACEIT name '{typed_faceit}', but the FACEIT account linked "
            f"to this Steam is '{ev.faceit_nickname}'."
        )

    if d.deny:
        d.outcome = "deny"
    elif d.fix:
        d.outcome = "fix"
    elif d.review:
        d.outcome = "review"
    return d
