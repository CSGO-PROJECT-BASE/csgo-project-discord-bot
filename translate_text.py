"""
Auto translate (5 Dec 2026): the part with no Discord code in it.

When somebody writes in another language, the bot posts an English
translation under their message. This file does two jobs for that:

1. looks_foreign(text): a quick guess, made on the bot itself with no
   internet, at whether a message is NOT English. Only messages that pass
   this guess are ever sent to the translation service. That matters for two
   reasons: the free DeepL plan allows 500,000 characters a month and DeepL
   counts every character it is sent (English ones too), and it means ordinary
   English chat never leaves Discord at all.

2. translate(session, text): asks DeepL (https://www.deepl.com, the official
   API, key in .env as DEEPL_API_KEY) for the English. DeepL also says which
   language the text was in. If DeepL says it was English after all, the bot
   posts nothing.

cogs/translate.py holds the Discord side (the listener and the command).
Tests: tests/test_translate.py.
"""
import asyncio
import os
import re
import unicodedata

import aiohttp

DEEPL_FREE = "https://api-free.deepl.com"
DEEPL_PRO = "https://api.deepl.com"
# British English (the community is run from the UK).
TARGET_LANGUAGE = "EN-GB"
TIMEOUT_SECONDS = 12
# The most text from one message that is sent for translation.
MAX_SEND_CHARS = 1500


class TranslateError(Exception):
    """DeepL could not translate this one. Carry on; try the next message."""


class BadKey(TranslateError):
    """DeepL refused the key (wrong, missing or switched off)."""


class QuotaOut(TranslateError):
    """This month's characters are used up. Nothing more until next month."""


class Busy(TranslateError):
    """DeepL is busy or could not be reached. Wait a little, then carry on."""


def api_key() -> str:
    return (os.getenv("DEEPL_API_KEY") or "").strip()


def api_base(key: str) -> str:
    # DeepL's free keys end in ":fx" and must use the free address.
    return DEEPL_FREE if key.endswith(":fx") else DEEPL_PRO


def _headers(key: str) -> dict:
    return {"Authorization": f"DeepL-Auth-Key {key}", "User-Agent": "CsgoProjectBot/1.0"}


async def translate(session, text: str, key: str = None):
    """Ask DeepL for the English. Returns (language code DeepL detected, such
    as "ES", and the translation). Raises one of the errors above."""
    key = key or api_key()
    if not key:
        raise BadKey("DEEPL_API_KEY is not set")
    detail = ""
    payload = None
    try:
        async with session.post(
            api_base(key) + "/v2/translate",
            json={"text": [text], "target_lang": TARGET_LANGUAGE},
            headers=_headers(key),
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
        ) as response:
            status = response.status
            if status == 200:
                payload = await response.json(content_type=None)
            else:
                detail = (await response.text())[:200]
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
        raise Busy(f"could not reach DeepL: {error!r}") from error
    if status == 403:
        raise BadKey("DeepL refused the key in DEEPL_API_KEY")
    if status == 456:
        raise QuotaOut("this month's DeepL characters are used up")
    if status in (429, 529) or status >= 500:
        raise Busy(f"DeepL answered {status}")
    if status != 200:
        raise TranslateError(f"DeepL answered {status}: {detail}")
    try:
        first = payload["translations"][0]
        return str(first.get("detected_source_language") or "").upper(), str(first.get("text") or "")
    except (KeyError, IndexError, TypeError, AttributeError) as error:
        raise TranslateError(f"DeepL sent an answer the bot could not read: {str(payload)[:200]}") from error


async def usage(session, key: str = None):
    """(characters used this month, characters allowed) as DeepL counts them,
    or None when it cannot be asked."""
    key = key or api_key()
    if not key:
        return None
    try:
        async with session.get(
            api_base(key) + "/v2/usage",
            headers=_headers(key),
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
        ) as response:
            if response.status != 200:
                return None
            payload = await response.json(content_type=None)
        return int(payload["character_count"]), int(payload["character_limit"])
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
        return None


LANGUAGE_NAMES = {
    "AR": "Arabic", "BG": "Bulgarian", "CS": "Czech", "DA": "Danish", "DE": "German", "EL": "Greek",
    "ES": "Spanish", "ET": "Estonian", "FI": "Finnish", "FR": "French", "HE": "Hebrew", "HI": "Hindi",
    "HU": "Hungarian", "ID": "Indonesian", "IT": "Italian", "JA": "Japanese", "KO": "Korean",
    "LT": "Lithuanian", "LV": "Latvian", "NB": "Norwegian", "NO": "Norwegian", "NL": "Dutch",
    "PL": "Polish", "PT": "Portuguese", "RO": "Romanian", "RU": "Russian", "SK": "Slovak",
    "SL": "Slovenian", "SV": "Swedish", "TH": "Thai", "TR": "Turkish", "UK": "Ukrainian",
    "VI": "Vietnamese", "ZH": "Chinese",
}


def language_name(code: str) -> str:
    code = (code or "").upper()
    return LANGUAGE_NAMES.get(code) or LANGUAGE_NAMES.get(code.split("-")[0]) or (code or "another language")


# ------------------------------------------------------------
# Tidying a message before it is looked at or sent
# ------------------------------------------------------------

_CODE_BLOCK = re.compile(r"```.*?```", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_DISCORD_TAG = re.compile(r"<(?:a?:\w+:\d+|@[!&]?\d+|#\d+|t:\d+(?::\w)?|/[\w -]+:\d+)>")
_SHORTCODE = re.compile(r":[A-Za-z0-9_+\-]{2,}:")
_NAME_OR_CHANNEL = re.compile(r"[@#]\S+")
_HAS_DIGIT_OR_UNDERSCORE = re.compile(r"\S*[\d_]\S*")
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*")
_NOT_LETTER_OR_DIGIT = re.compile(r"[\W_]+")


def tidy(text: str) -> str:
    """The message without the parts that are not language: code, links,
    custom emoji and Discord's own tags. This is what gets translated."""
    text = unicodedata.normalize("NFKC", text or "")
    for pattern in (_CODE_BLOCK, _INLINE_CODE, _URL, _DISCORD_TAG, _SHORTCODE):
        text = pattern.sub(" ", text)
    return re.sub(r"[ \t]+", " ", text).strip()[:MAX_SEND_CHARS]


def same_meaning(original: str, translated: str) -> bool:
    """True when the "translation" is just the same words back (a name, a
    laugh, something DeepL could not translate)."""
    a = _NOT_LETTER_OR_DIGIT.sub("", (original or "").casefold())
    b = _NOT_LETTER_OR_DIGIT.sub("", (translated or "").casefold())
    return a == b


# ------------------------------------------------------------
# Is this message in another language? (a guess, made offline)
# ------------------------------------------------------------

# Alphabets that are never English: Greek, Cyrillic, Armenian, Hebrew, Arabic,
# the Indian scripts, Thai, Georgian, Korean, Japanese and Chinese.
_OTHER_ALPHABETS = (
    (0x0370, 0x03FF), (0x0400, 0x052F), (0x0530, 0x058F), (0x0590, 0x05FF), (0x0600, 0x06FF),
    (0x0750, 0x077F), (0x0900, 0x0DFF), (0x0E00, 0x0E7F), (0x10A0, 0x10FF), (0x1100, 0x11FF),
    (0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF),
    (0xFB50, 0xFDFF), (0xFE70, 0xFEFF),
)


def _alphabet(character: str) -> int:
    """Which of the other alphabets this character belongs to, or -1."""
    code = ord(character)
    for index, (low, high) in enumerate(_OTHER_ALPHABETS):
        if low <= code <= high:
            return index
    return -1


def _other_alphabet(character: str) -> bool:
    return _alphabet(character) >= 0


def _words(text: str) -> set:
    return set(text.split())


# Everyday English words, plus the short forms and game talk a Counter-Strike
# server is full of. A word in here never counts as a sign of another language,
# even when another language uses it too ("die" and "was" are German words,
# "ty" is Polish for "you").
ENGLISH = _words("""
a about above after again against ago all almost alone along already also although always am among an and
another any anybody anyone anything anyway are aren't around as ask asked at away back bad be because been
before behind being below best better between big bit both bring but buy by call called came can can't cannot
car care case change check come comes coming could couldn't day days did didn't die died different do does
doesn't doing don't done down during each early either else end enough even ever every everybody everyone
everything far fast feel few find fine first for found free friend friends from full fun game games gave get
gets getting give go goes going gone good got great guy guys had half hand happen happened hard has hasn't hat
have haven't having he he's hear heard hello help her here hey hi high him his hit hold home hope how however
i i'd i'll i'm i've idea if in inside instead into is isn't it it's its just keep kind knew know last late
later least leave left less let let's life like line little live long look looking lot love low made main make
makes making man many matter may maybe me mean men might mind mine minute money month more most much must my
name near need needs never new next nice night no nobody not nothing now of off often oh ok okay old on once
one only open or other our out outside over own part people per place play played player players playing
please point pot put real really right run said same saw say says see seen set she should shouldn't show side
since sin small so some somebody someone something sometimes soon sorry start still stop such sun sure take
talk team tell than thank thanks that that's the their them then there there's these they they're thing
things think this those though thought three through till time times to today together told tomorrow tonight
too took top try trying turn two under until up us use used using very wait want wanted wants war was wasn't
watch way we we're week well went were weren't what what's when where which while who who's whole why will
win with within without won won't work would wouldn't wrong yeah year years yes yesterday yet you you're
you've your yours bare bin fur van comment most alt min med pre pro plus
aint cant couldnt didnt doesnt dont hasnt havent hes id ill im isnt ive lets shes shouldnt thats theres
theyre wasnt werent whats whos wont wouldnt youre youve gonna wanna gotta kinda dunno lemme gimme
ace af afk ai aim aimbot anti awp banned bhop bomb bot bots bro bruh btw buff bug bugged carry cheat cheater
cheaters cheating clip clutch comp crash ct cya dc defuse demo dm drop dw ea eco elo eu ez faceit ff flash fps
frag fr ffs gg gh gj gl glhf gn gz ha haha hahaha hax hf hs idc idk ig ikr imo irl jk kd kek kick knife lag
laggy league lf lfg lmao lmfao lobby lol lul mate mb mm mod mods molly na nade nah nerf ngl noob noobs np nt
nvm omg omfg op ping plant pls plz pog pug queue rank rage rekt rip rn rofl rush sec server servers skin skins
smh smoke smurf spray stfu sup tbf tbh thx tk toxic trade ty tyvm vac vc wallhack wp wtf wth xd ya yo yup
""")

# Common little words of other languages (with and without their accents, the
# way people type them). Anything that is also in ENGLISH above is taken out
# below, so only words English does not use are left.
_OTHER_LANGUAGES = _words("""
que el la los las un una es en por para con se lo como pero mas más muy yo tu tú mi te si sí esta está este
eso esto hola gracias porque cuando donde quien bien todo todos tambien también ahora aqui aquí hacer tengo
tiene tienes puedo puede puedes quiero quieres vamos juego jugar jugando amigo amigos hermano bueno buenas
buenos dias días noches nada algo hay soy eres somos estoy estas estás del al nos les ese esa ya hasta desde
sin sobre entre alguien nadie siempre nunca mucho muchas muchos poco mejor peor verdad claro vez favor ayuda
ustedes nosotros ellos usted qué cómo dónde pasa necesito tengo quién
não nao sim você voce vc eu ele ela nós eles uma uns os da dos das em na nas pra com sem mas quando onde pq
muito muita bem bom boa obrigado obrigada olá ola oi tudo isso isto esse essa agora também tambem já ainda só
tenho tem temos posso pode quero bora jogo cara mano galera alguem alguém ninguem mais menos meu minha seu
sua dele foi ser estar estou tá são sao era fazer faz tô valeu vlw blz beleza kkk kkkk kkkkk então entao
quem quer jogar comigo jogando preciso ajuda
le les une des du de et est qui je il elle nous vous ils ne pas pour dans sur avec ce cette ces mon ma mes
ton ta sa mais ou où donc oui non bonjour salut merci très tres aussi comme quand pourquoi quoi ça ca c'est
j'ai t'es qu'il d'accord n'est j'suis suis sommes êtes sont avons avez ont fait faire peux peut veux veut
tout tous rien quelqu'un jouer jeu mec frère frere alors encore déjà deja ici là maintenant toujours jamais
moins être avoir
der das den dem ein eine einen einem einer und ist nicht ich du er sie wir ihr mit auf für fuer von zu im
aus bei nach wie wer wo wann warum aber oder wenn dann auch noch nur schon sehr gut ja nein danke bitte
hallo mein meine dein deine kein keine haben habe hast sein bist sind seid kann kannst können muss mal doch
hier jetzt heute immer nie alles nichts etwas jemand spielen spiel bruder digga mir mich dir dich uns euch
ihm ihn zum zur über unter vor weil dass ob mehr viel wieder geht gehen machen macht gibt wird werden wurde
il gli uno di da su tra fra è che chi cosa io lui lei noi voi loro ti ci vi mio mia tuo tua suo questo
questa quello quella sono sei siamo siete ho hai abbiamo hanno ciao grazie prego bene molto anche ancora
già gia ora adesso qui qua sempre mai tutto tutti niente qualcosa qualcuno fatto puoi può voglio vuoi
giocare gioco fratello amico ragazzi allora però perché perche della dei delle alla nel nella più piu essere
avere
het een niet ik jij je hij zij ze wij jullie op met voor naar bij uit aan om als maar dat dit deze wat wie
waar wanneer waarom hoe ook nog wel geen nee hoi dank bedankt goed heel erg mijn jouw zijn haar ons hun heb
hebt heeft hebben kun kunnen wil wilt moet nu altijd nooit niets iets iemand spel maat gewoon echt toch dus
omdat mij jou meer veel waren
nie się sie jest że ze co jak tak ale po za od dla czy ja ona oni wy mnie cię cie tego tym tam tutaj już juz
jeszcze tylko też tez bardzo dobrze dobry dobra cześć czesc siema dzięki dzieki dziękuję proszę prosze masz
mamy macie mają jestem jesteś jestes są był byl być byc mogę moge możesz mozesz może moze chcę chce chcesz
gdzie kiedy dlaczego kto nic coś ktoś wszystko zawsze nigdy teraz dzisiaj grać grac gra gramy kurwa ziom
jeśli jesli albo lub więc wiec przez przy bez nad który ktory która które będzie bedzie
bir bu şu ve ile için icin ama fakat çünkü cunku mı mu mü ne neden nasıl nasil nerede sen biz siz onlar
benim senin bizim var yok evet hayır hayir merhaba selam teşekkürler tesekkurler sağol sagol lütfen lutfen
çok cok iyi kötü kotu güzel guzel şimdi simdi bugün bugun burada orada hiç hic şey sey kadar gibi daha değil
degil oyun oynamak oynuyor kardeş kardes kanka abi tamam olur oldu olarak bana sana beni seni bunu zaman
sonra önce yani beyler arkadaşlar arkadaslar
og och jag jeg han hon hun ni det är har inte ikke ett et på av för til som eller att så hva hvad vad hvor
når när hvorfor varför nej nei hej hei tack takk tak godt mycket meget veldig också også bara nå här där
din vår kunne vil vill ska skal måste må spela spille spil alla alle allt ingen inget något noe noget någon
noen aldrig aldri alltid altid idag hur hvordan mig meg deg oss bror kompis
ei että etta mutta tai kun jos niin kuin minä mina sinä sina hän mä sä mun tämä tama tuo mikä mika mitä
mita missä miksi kuka kyllä kylla joo moi terve kiitos hyvä hyva paljon myös myos vain nyt aina koskaan
kaikki mitään jotain olen olet olemme ovat oli voi voin haluan pelata peli veli kanssa sitten vielä viela
ole ette eivät
și este nu că ce unde când cand în cu pe pentru din dar sau el noi ei ele niște mea tău tau sunt ești esti
suntem avem bună buna mulțumesc multumesc mersi bine foarte mai acum aici acolo tot toți toti nimic ceva
cineva mereu poți poti vreau vrei joc juca frate deci doar încă inca
jsem jsi jsme jste jsou som sme ste sú ano áno já mám máš má máme ahoj čau cau díky diky děkuji dekuji
ďakujem prosím prosim dobře dobre dobrý velmi veľmi taky také tiež už uz ještě jeste ešte tady teď dnes
vždy nikdy všechno vsechno něco neco niečo někdo kde kdy proč prečo kdo hrát hrat hra hrať kámo kamo
protože protoze pretože nebo alebo když kdyz keď při pri může muze môže chci chcem chceš
és az egy nem igen hogy vagy én ők nincs lesz vagyok vagyunk vannak szia sziasztok helló köszönöm koszonom
köszi koszi kérem jó nagyon még már csak itt ott mindig soha minden semmi valami valaki mit miért miert hol
mikor hogyan játék jatek tesó teso haver akkor mert ezt azt nekem neked velem tudom tudok akarok lehet kell
yang ini itu tidak ada saya aku kamu kita mereka dengan untuk dari ke pada akan bisa sudah belum juga atau
tapi karena apa siapa kapan bagaimana kenapa terima kasih selamat malam bagus banyak sekali sekarang teman
""") - ENGLISH


def _is_english_word(word: str) -> bool:
    if word in ENGLISH:
        return True
    if "'" in word:
        # "player's", "that'll", "dont" typed as "don't" and so on.
        return word.split("'")[0] in ENGLISH or word.replace("'", "") in ENGLISH
    return False


def looks_foreign(text: str) -> bool:
    """A guess at whether this message is in a language other than English.
    It leans towards False: missing a foreign message costs nothing, while a
    wrong True spends DeepL characters (DeepL then says "that was English"
    and nothing is posted)."""
    text = tidy(text)
    text = _NAME_OR_CHANNEL.sub(" ", text)
    if not text.strip():
        return False

    # 1. Another alphabet (Russian, Arabic, Chinese...). Two of its letters
    #    side by side (from the same alphabet) make a word; lone ones are
    #    usually a text face such as the shrug.
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    other = [c for c in letters if _other_alphabet(c)]
    if len(other) >= 2 and len(other) >= 0.4 * len(letters):
        run = longest = 0
        previous = -1
        for character in text:
            alphabet = _alphabet(character)
            run = (run + 1 if alphabet == previous else 1) if alphabet >= 0 else 0
            previous = alphabet
            longest = max(longest, run)
        if longest >= 2:
            return True

    # 2. Our own alphabet (Spanish, German, Polish, Turkish...). Map names,
    #    Steam ids and anything else with a digit or underscore are left out.
    text = _HAS_DIGIT_OR_UNDERSCORE.sub(" ", text).lower().replace("\u2019", "'")
    words = [w for w in _WORD.findall(text) if len(w) > 1]
    if len(words) < 2:
        return False
    english = sum(1 for w in words if _is_english_word(w))
    signs = [w for w in words if not _is_english_word(w) and (w in _OTHER_LANGUAGES or not w.isascii())]
    different = len(set(signs))
    if different >= 2 and len(signs) > english:
        return True
    # A longer message with almost no English in it and at least one sign.
    if len(words) >= 6 and different >= 1 and english <= 0.15 * len(words):
        return True
    return False
