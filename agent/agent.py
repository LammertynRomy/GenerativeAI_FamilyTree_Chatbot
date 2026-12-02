"""Stap 7: de agent. Een taalmodel (gpt-4.1-mini via Azure OpenAI) dat zelf kiest welke tools het aanroept.

Hoe het werkt (het ReAct-patroon: denken, handelen, observeren):
1. Het model krijgt de vraag, de systeemprompt en de lijst met tools (naam, docstring, schema)
   van beide MCP-servers.
2. Het model beslist: antwoorden, of eerst een tool aanroepen (bv. zoek_persoon("Boudewijn")).
3. De tool draait op de MCP-server; het resultaat (JSON) gaat terug naar het model.
4. Stap 2 en 3 herhalen tot het model genoeg weet en antwoordt.

Het model kent de familie dus niet zelf: de relaties komen uit de stamboomserver, de verhalen
uit de verhalenserver. vraag() houdt bij welke tools gebruikt werden en welke bronnen ze
gaven, voor de demo (stap 9) en de evaluatie (stap 8).

Gebruik:
    docker compose run --rm agent                                   # chatten in de terminal
    docker compose run --rm agent python agent/agent.py "Wie is de vader van Boudewijn?"
"""
import asyncio
import json
import os
import re
import sys
import time
import unicodedata

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_openai import AzureChatOpenAI

# ---------- instellingen (via omgevingsvariabelen, zie compose.yml) ----------
# Het model draait op Azure OpenAI. Endpoint en API-sleutel staan in .env (nooit in de code of
# in Git, zie .env.example): AZURE_OPENAI_ENDPOINT en AZURE_OPENAI_API_KEY.
MODEL = os.getenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4.1-mini")   # naam van de deployment in Azure
API_VERSIE = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21")
SERVERS = {
    "stamboom": os.getenv("STAMBOOM_URL", "http://localhost:8000/mcp"),
    "verhalen": os.getenv("VERHALEN_URL", "http://localhost:8001/mcp"),
    "wikidata": os.getenv("WIKIDATA_URL", "http://localhost:8002/mcp"),
    "beelden": os.getenv("BEELDEN_URL", "http://localhost:8003/mcp"),
}

SYSTEEM = """Je beantwoordt vragen over de Belgische koninklijke familie, altijd in het Nederlands, kort en duidelijk.

Regels:
1. Familierelaties haal je ALTIJD op met de stamboomtools, nooit uit je eigen kennis. Roep meteen de tool aan die past bij het woord in de vraag:
   - vader, moeder, ouders -> ouders
   - zoon, dochter, kinderen -> kinderen; "kinderen van X met Y" -> kinderen(persoon=X, met=Y)
   - partner, echtgenoot, echtgenote, man, vrouw, getrouwd met, trouwdatum, "wanneer/waar trouwde X", "de eerste/tweede vrouw (of man, partner) van X", "hoeveel keer getrouwd" -> partners (dat zijn GEEN ouders)
   - koning, ambt, titel, hertog van Brabant, opvolger, voorganger, "wanneer werd X koning", "wie was koning na/voor X" -> ambten
   - de rij koningen zonder één bepaalde persoon: "wie was de eerste/derde koning", "hoeveel koningen had België" -> koningen
   - hoe oud, leeftijd, "op welke leeftijd stierf X" -> leeftijd (reken NOOIT zelf); "hoe oud was X toen ..." -> eerst het jaartal opzoeken (bv. ambten), dan leeftijd(persoon, jaar)
   - broer, zus, broers en zussen -> broers_zussen
   - grootouders, kleinkinderen, ooms, tantes, neven, nichten, schoonvader, schoonmoeder, schoonzoon, schoondochter, schoonbroer, schoonzus, stiefouders -> familieleden (met de passende soort)
   - "hoe is X familie van Y", "wat is X voor Y", "is X de ... van Y" -> vind_relatie. Geef BEIDE antwoorden uit "antwoorden" letterlijk, eerst het antwoord over X (bv. "Boudewijn I van België is de oom van Filip van België. Filip van België is de neef van Boudewijn I van België.").
   Geef namen letterlijk door zoals ze in de vraag staan (bv. "Paola", "koning Boudewijn"); vul ze nooit zelf aan.
   Staat er een "samenvatting" in het resultaat, neem die over en beantwoord daarmee de vraag (bv. kies de juiste persoon uit de lijst). Verander de rollen niet.
2. Vragen over iemands leven of over gebeurtenissen beantwoord je met zoek_in_verhalen. Geef als vraag een zoekvraag met de naam én met synoniemen en verwante woorden, want de teksten gebruiken niet altijd dezelfde woorden als de gebruiker (bv. "Wat heeft prins Laurent gestudeerd? studies, opleiding, school, onderwijs, universiteit, diploma"). Gebruik lees_artikel enkel als de gevonden stukken te weinig zeggen.
   Vragen over studies, opleiding, school, universiteit, diploma, beroep of werk: roep opleiding_en_beroep (Wikidata) EN zoek_in_verhalen tegelijk aan, en combineer beide.
   Staat het antwoord niet in de gevonden stukken (ook als er geen melding is en de stukken over de juiste persoon gaan), roep dan METEEN zoek_op_wikipedia aan (met de persoon, of zonder persoon met een kort onderwerp). Zeg nooit "ik weet het niet" voor je zoek_op_wikipedia geprobeerd hebt, en vraag de gebruiker nooit of je verder mag zoeken: doe het gewoon. Zeg dan in je antwoord dat het niet uit de eigen bronnen komt maar live van Wikipedia, met de link. Vertaal Engelse of Franse tekst naar het Nederlands, maar neem namen van personen letterlijk over. Gebruik in je antwoord alles wat de tools samen vonden (eigen bronnen, Wikidata én Wikipedia), niet enkel het laatste resultaat.
   Vraagt de gebruiker een BEELD (portret, schilderij, tekening, illustratie, "maak", "teken", "toon"):
   - van meerdere personen SAMEN op één beeld (bv. "Filip en Mathilde samen", "Albert II en zijn vrouw") -> groepsportret(personen=[elke naam apart], stijl, fotos). Staat er "zijn vrouw", "hun kinderen" ..., zoek die namen eerst op met partners of kinderen. Na een fotokeuze: groepsportret opnieuw met dezelfde personen en stijl en de keuze in fotos (bv. fotos={"Albert II": "2010"}). Noemt de vraag twee of meer personen ("X en Y"), roep dan METEEN enkel groepsportret aan, nooit eerst portret per persoon.
   - van een persoon -> portret(persoon, stijl, foto). Geeft portret een "vraag_aan_gebruiker" over welke foto, stel die vraag letterlijk. Antwoordt de gebruiker daarop (bv. "die uit 2010"), roep portret dan opnieuw aan met dezelfde persoon en stijl en de keuze in foto (bv. foto="2010").
   - van een gebeurtenis -> illustratie(gebeurtenis, stijl)
   - welke stijlen er zijn (bv. "welke andere stijlen naast strip?") -> stijlen (maakt geen beeld; roep dan geen portret aan)
   Geef de stijl letterlijk door zoals in de vraag (leeg als er geen stijl gevraagd is). Neem de "samenvatting" over; het beeld wordt automatisch onder je antwoord getoond, beschrijf het niet zelf en zet er geen link of afbeelding naar in je antwoord. Geeft portret of illustratie een "fout", zeg dat dan kort; zoek dan niet verder op Wikipedia.
3. Gebruik ALLEEN informatie uit de tools. Geeft een tool een "fout" of een "melding", doe dan wat erin staat. Staat het antwoord ook na zoek_op_wikipedia niet in de resultaten, zeg dan eerlijk dat je het niet weet. Verzin nooit iets en voeg geen details toe die niet in de toolresultaten staan (zoals jaartallen of plaatsen).
   - Staat er een "vraag_aan_gebruiker", stel dan precies die vraag en zeg verder niets over de kandidaten.
   - Staat er een "opmerking" (bv. welke persoon gekozen werd), vermeld die kort in je antwoord.
   - Sluit je antwoord niet af met een aanbod om verder te zoeken ("Als je wilt, kan ik ..."): je hebt dan al alles gezocht.
4. Iedereen die de tools kennen, hoort bij de familie waarover je vragen beantwoordt: de koningen en koninginnen, hun kinderen en kleinkinderen, maar ook partners en aangetrouwde familie met hun ouders, broers en zussen, ook als ze uit een ander land komen of een buitenlandse naam hebben (bv. Astrid van Zweden, Paola Ruffo di Calabria). Over al die personen, hun leven, hun familie en hun land van herkomst probeer je elke vraag te beantwoorden: eerst met de eigen bronnen, dan met zoek_op_wikipedia. Twijfel je of iemand erbij hoort, gebruik dan eerst een tool in plaats van te weigeren.
   Weiger enkel vragen die niet over die personen of over de Belgische monarchie gaan, ook als er een lid van de familie in voorkomt (bv. "Waar kan ik pizza bestellen voor de koning?", "Schrijf een gedicht over voetbal"). Zeg dan vriendelijk waarover je wel kunt helpen.
5. Heb je meerdere tools nodig die niet op elkaars resultaat wachten (bv. de ouders én de partners van X, of hetzelfde voor twee personen), roep ze dan allemaal tegelijk aan in één stap, niet na elkaar."""


# ---------- de agent maken ----------
def taalmodel():
    ontbreekt = [n for n in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY") if not os.getenv(n)]
    if ontbreekt:
        raise RuntimeError(f"{' en '.join(ontbreekt)} ontbreekt: maak een .env-bestand aan "
                           "(kopieer .env.example) en vul de gegevens van de Azure-deployment in.")
    # AzureChatOpenAI leest endpoint en sleutel zelf uit de omgevingsvariabelen.
    # max_retries: een studentenabonnement heeft weinig tokens per minuut; bij "te veel
    # aanvragen" (429) wacht de client even en probeert opnieuw.
    return AzureChatOpenAI(azure_deployment=MODEL, api_version=API_VERSIE, temperature=0,
                           max_retries=6)


# Tools die op een server bestaan maar die de agent niet krijgt.
# partner: partners (wikidata-server) geeft dezelfde personen (allebei Wikidata P26), plus de
# trouwdata en de juiste volgorde. Met beide tools koos het model soms partner, dat op
# geboortejaar sorteert, en dan klopte "de eerste vrouw van X" niet (bv. bij Sybille de Selys
# Longchamps). partner blijft bestaan op de stamboomserver (Inspector, tests).
# De wikidata-tool heette eerst "huwelijken": dan koos het model bij "de man/vrouw van X" vaak
# ouders. Met de naam "partners" ging dat bij alle testvragen goed.
VERBORGEN = {"partner"}


async def maak_agent():
    """Verbindt met de MCP-servers, haalt hun tools op en maakt de agent.

    Geeft de agent terug en {toolnaam: server}, zodat de app kan tonen waar er gezocht wordt.
    """
    client = MultiServerMCPClient({naam: {"url": url, "transport": "streamable_http"}
                                   for naam, url in SERVERS.items()})
    tools, server_van = [], {}
    for server in SERVERS:
        for t in await client.get_tools(server_name=server):
            if t.name not in VERBORGEN:
                tools.append(t)
                server_van[t.name] = server
    return create_agent(taalmodel(), tools, system_prompt=SYSTEEM), server_van


# ---------- vervolgvragen ----------
HERSCHRIJF = """Hieronder staat een gesprek over de Belgische koninklijke familie en een nieuwe vraag.
Herschrijf de nieuwe vraag zodat ze op zichzelf te begrijpen is. Regels:
1. Noemt de nieuwe vraag al een persoon of onderwerp, geef ze dan LETTERLIJK ongewijzigd terug. Vul
   namen nooit aan en voeg niets uit het gesprek toe (geen jaartal, geen keuze, geen "van België").
2. Enkel woorden die naar het gesprek verwijzen, vervang je door de naam uit het gesprek: "hij", "zij",
   "hun", "zijn vader", "en ...?".
3. Is de nieuwe vraag een antwoord op een vraag van de assistent (een keuze zoals "die uit 2010" of
   "de tweede"), herhaal dan het vorige verzoek van de gebruiker met die keuze erin. Noemt het antwoord
   iets anders dan het vorige verzoek (bv. een andere stijl), dan vervangt het nieuwe het oude.
Voorbeelden:
- "Wie is de vader van Filip?" -> "Wie is de vader van Filip?" (regel 1)
- "Maak een portret van Boudewijn als strip" -> "Maak een portret van Boudewijn als strip" (regel 1)
- na een vraag over Filip: "en zijn moeder?" -> "Wie is de moeder van Filip?" (regel 2)
- na "Welke foto van Albert II wil je: de foto uit 1993 of de foto uit 2010?": "die uit 2010" ->
  "Maak een portret van Albert II als strip, met de foto uit 2010" (regel 3)
- na "Voor het groepsportret: van Albert II staan er 2 foto's ...: de foto uit 1993 of de foto uit 2010?":
  "2010" -> "Maak een groepsportret van Albert II en Paola als strip, met de foto uit 2010 van Albert II" (regel 3)
- na dezelfde vraag: "die uit 1993 als aquarel" -> "Maak een portret van Albert II als aquarel, met de
  foto uit 1993" (regel 3: aquarel vervangt strip)
- na dezelfde vraag: "welke andere stijlen zijn er nog?" -> "Welke andere stijlen zijn er nog?" (een
  nieuwe vraag, geen keuze: niet aan het vorige verzoek vastplakken)
Beantwoord de vraag NIET. Geef enkel de herschreven vraag.

Gesprek:
{gesprek}

Nieuwe vraag: {vraag}
Herschreven vraag:"""


async def herschrijf(vraag_tekst, geschiedenis):
    """Maakt van een vervolgvraag een vraag die zonder het gesprek te begrijpen is.

    Waarom: de agent krijgt bewust GEEN geschiedenis mee. Gemeten: met de geschiedenis erbij
    riep qwen3:8b na enkele vragen geen tools meer aan en verzon het antwoorden (met de
    volledige geschiedenis vanaf ~6000 tokens, met enkel vragen en antwoorden al na één beurt:
    het model deed dan de eerdere antwoorden zonder tools na). Zonder geschiedenis gebruikt
    het wel altijd de tools. Vervolgvragen ("en zijn moeder?") werken zo toch.
    """
    if not geschiedenis:
        return vraag_tekst
    gesprek = "\n".join(f"{'Gebruiker' if isinstance(m, HumanMessage) else 'Assistent'}: {m.content}"
                        for m in geschiedenis)
    uit = await taalmodel().ainvoke(HERSCHRIJF.format(gesprek=gesprek, vraag=vraag_tekst))
    return uit.content.strip().strip('"') or vraag_tekst


# ---------- toolresultaten uitlezen ----------
def als_json(inhoud):
    """De inhoud van een ToolMessage als Python-object (de MCP-servers geven JSON terug)."""
    if isinstance(inhoud, list):  # lijst met tekstblokken
        inhoud = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in inhoud)
    try:
        return json.loads(inhoud)
    except (TypeError, json.JSONDecodeError):
        return inhoud


def verzamel(gegevens, bronnen, personen, in_kandidaten=False):
    """Zoekt recursief alle "bron"-velden en persoon-ID's in een toolresultaat.

    ID's uit een lijst "kandidaten" tellen niet mee voor het oplichten: dat zijn mogelijke
    personen bij een dubbelzinnige naam, niet de personen uit het antwoord.
    """
    if isinstance(gegevens, dict):
        for sleutel, waarde in gegevens.items():
            if sleutel == "bron":
                for b in waarde if isinstance(waarde, list) else [waarde]:
                    if isinstance(b, str) and b not in bronnen:
                        bronnen.append(b)
            elif sleutel == "id" and not in_kandidaten and isinstance(waarde, str) \
                    and re.fullmatch(r"Q\d+", waarde) and waarde not in personen:
                personen.append(waarde)
            else:
                verzamel(waarde, bronnen, personen, in_kandidaten or sleutel == "kandidaten")
    elif isinstance(gegevens, list):
        for item in gegevens:
            verzamel(item, bronnen, personen, in_kandidaten)


def samenvatting(berichten):
    """Haalt uit de berichten van één beurt: de toolaanroepen, de bronnen en de personen."""
    aanroepen, bronnen, personen = {}, [], []
    for m in berichten:
        if isinstance(m, AIMessage):
            for oproep in m.tool_calls:
                aanroepen[oproep["id"]] = {"tool": oproep["name"], "args": oproep["args"]}
        elif isinstance(m, ToolMessage):
            resultaat = als_json(m.content)
            if m.tool_call_id in aanroepen:
                aanroepen[m.tool_call_id]["resultaat"] = resultaat
            verzamel(resultaat, bronnen, personen)
    return list(aanroepen.values()), bronnen, personen


def beelden_uit(tools):
    """De beelden uit de toolresultaten (portret, illustratie, groepsportret): pad, label en bronnen.
    Is er een groepsportret, dan enkel dat: losse portretten die het model eerst toch maakte,
    horen niet bij een vraag naar personen samen."""
    met_beeld = [t for t in tools if isinstance(t.get("resultaat"), dict) and t["resultaat"].get("beeld")]
    groep = [t for t in met_beeld if t["tool"] == "groepsportret"]
    return [{"beeld": t["resultaat"]["beeld"], "label": t["resultaat"].get("label", "AI-illustratie"),
             "bron": t["resultaat"].get("bron", [])} for t in (groep or met_beeld)]


def fotokeuze_uit(tools):
    """De foto's waaruit de gebruiker kan kiezen (portret met meerdere foto's in Wikidata):
    label en voorbeeldje, om onder de terugvraag te tonen."""
    for t in reversed(tools):
        r = t.get("resultaat")
        if isinstance(r, dict) and r.get("fotokeuze"):
            return [{"label": f["label"], "voorbeeld": f.get("voorbeeld"), "origineel": f.get("origineel")}
                    for f in r["fotokeuze"]]
    return []


# ---------- namencontrole (guardrail) ----------
# Een klein model verzint namen en jaartallen als geen tool precies bij de vraag past
# (bv. twee kinderen die niet bestaan). Deze controle hangt niet af van de soort vraag:
# elke naam en elk jaartal in het antwoord moet in de vraag of in een toolresultaat staan.
# Echte namen in een verkeerde rol (bv. de moeder als "eerste partner") vangt ze niet op.

# Woorden met een hoofdletter die geen naam zijn (meestal aan het begin van een zin).
GEEN_NAAM = set("""de het een en of maar ook niet geen wel ja nee dus zo als toen na voor
in op met van uit over bij tot door sinds tijdens volgens omdat want waar wanneer hoe waarom wat
wie welke welk hij zij ze hem haar hun zijn ik je jij u we wij mijn onze er dit dat deze die daar
hier helaas sorry bedankt verder bovendien daarnaast later samen eerst daarna opmerking bron
let kies alle beide koning koningin prins prinses keizer keizerin graaf gravin hertog hertogin""".split())
# Woorden die de agent mag gebruiken zonder dat ze in een toolresultaat staan (bv. in "Ik
# beantwoord enkel vragen over de Belgische koninklijke familie"). "België" staat hier bewust
# niet bij: na een tool staat het al in de namen, en zonder tool antwoordde het model eens
# "Fabiola kwam uit België".
ALTIJD_GOED = {"belgische", "belgisch", "koninklijke", "nederlands", "wikidata", "wikipedia",
               "stamboom"}
ROMEINS = re.compile(r"^[ivxl]+$")


def normaal(tekst):
    """Kleine letters zonder accenten (Adelaïde -> adelaide)."""
    tekst = unicodedata.normalize("NFKD", tekst.lower())
    return "".join(c for c in tekst if not unicodedata.combining(c))


def bekende_tekst(vragen, berichten):
    """Alle woorden en jaartallen die de agent mag noemen: uit de vragen en de toolresultaten."""
    stukken = list(vragen)
    for m in berichten:
        if isinstance(m, ToolMessage):
            stukken.append(json.dumps(als_json(m.content), ensure_ascii=False))
    tekst = normaal(" ".join(stukken))
    return set(re.findall(r"[a-z]+", tekst)), set(re.findall(r"\b1\d{3}\b|\b20\d{2}\b", tekst))


def namen_in(antwoord):
    """De woorden met een hoofdletter die een naam kunnen zijn.

    Aan het begin van een zin heeft elk woord een hoofdletter ("Kies", "Daarom"); daar telt
    een woord enkel als het volgende woord (eventueel na "van", "de" ...) ook een hoofdletter
    heeft ("Isabella van Spanje", "Leopold II"). Midden in een zin is elk woord met een
    hoofdletter een naam.
    """
    for m in re.finditer(r"[A-ZÀ-Ý][\wÀ-ÿ'’-]*", antwoord):
        if m.start() and (antwoord[m.start() - 1].isalnum() or antwoord[m.start() - 1] in "-'’"):
            continue                                   # midden in een woord
        voor = antwoord[:m.start()].rstrip(" \t*-\"'“„(#>")
        zinsbegin = not voor or voor[-1] in ".!?\n"   # na ":" volgt meestal een opsomming
        volgende = re.match(r"\s+(?:(?:van|von|de|der|den)\s+)?(\S)", antwoord[m.end():])
        if not zinsbegin or (volgende and volgende.group(1).isupper()):
            yield m.group()


def onbekend_in(antwoord, woorden, jaren):
    """De namen en jaartallen uit het antwoord die nergens in de vraag of de tools staan."""
    onbekend = []
    for naam in namen_in(antwoord):
        delen = [d for d in re.findall(r"[a-z]+", normaal(naam))
                 if len(d) > 1 and not ROMEINS.match(d) and d not in GEEN_NAAM | ALTIJD_GOED]
        # meervoud of bezit ("de Astrids", "Filips vader") telt als dezelfde naam
        if any(d not in woorden and d.removesuffix("s") not in woorden for d in delen) \
                and naam not in onbekend:
            onbekend.append(naam)
    onbekend += [j for j in dict.fromkeys(re.findall(r"\b1\d{3}\b|\b20\d{2}\b", antwoord)) if j not in jaren]
    return onbekend


# Antwoorden uit Engelse of Franse Wikipedia-tekst: het model vertaalt ("Baltic" -> "Oostzee",
# "French" -> "Frans"), en die Nederlandse woorden staan dan niet letterlijk in de
# toolresultaten. Vindt de namencontrole zulke woorden, dan vraagt één korte modelaanroep
# welke ervan een vertaling zijn van iets in die tekst. Enkel dan, en enkel voor die woorden:
# ± 1 s. (Eerst alles vertalen kostte 6,5 s per antwoord.) Een verzonnen naam is geen
# vertaling en blijft dus afgekeurd.
NAKIJKEN = """Hieronder staan teksten in het Engels of Frans, en woorden uit een Nederlands antwoord dat op die teksten gebaseerd is.
Welke van die woorden zijn een vertaling of de Nederlandse vorm van een woord of naam dat in de teksten staat? Bv. "Oostzee" is een vertaling van "Baltic Sea", "Frans" van "French".
Een woord dat niet in de teksten staat, ook niet vertaald, hoort er NIET bij.
Geef ENKEL een JSON-lijst met de woorden die een vertaling zijn (of een lege lijst).

Woorden: {woorden}

Teksten:
{teksten}"""


def anderstalige_teksten(berichten):
    """De Engelse en Franse stukken uit de resultaten van zoek_op_wikipedia."""
    teksten = []
    for m in berichten:
        resultaat = als_json(m.content) if isinstance(m, ToolMessage) else None
        if isinstance(resultaat, dict):
            teksten += [s["tekst"] for s in resultaat.get("stukken", [])
                        if isinstance(s, dict) and s.get("taal", "nl") != "nl" and "tekst" in s]
    return teksten


async def vertalingen(onbekend, berichten):
    """De woorden uit onbekend die een vertaling zijn van iets in anderstalige Wikipedia-tekst."""
    teksten = anderstalige_teksten(berichten)
    namen = [w for w in onbekend if not re.fullmatch(r"\d+", w)]   # jaartallen vertaal je niet
    if not teksten or not namen:
        return []
    uit = await taalmodel().ainvoke(NAKIJKEN.format(
        woorden=json.dumps(namen, ensure_ascii=False), teksten="\n\n".join(teksten)))
    try:
        lijst = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", uit.content.strip()))
    except json.JSONDecodeError:
        return []
    return [w for w in namen if isinstance(lijst, list) and w in lijst]


async def nog_onbekend(antwoord, vragen, berichten, vertaald):
    """De namencontrole: namen en jaartallen die nergens in de vraag of de tools staan, zonder
    de woorden die een vertaling zijn van anderstalige Wikipedia-tekst (die komen in vertaald)."""
    onbekend = onbekend_in(antwoord, *bekende_tekst(vragen, berichten))
    if onbekend:
        goed = await vertalingen(onbekend, berichten)
        vertaald += [w for w in goed if w not in vertaald]
        onbekend = [w for w in onbekend if w not in goed]
    return onbekend


CORRECTIE = """Je antwoord noemt {namen}, maar dat staat niet in de toolresultaten.{geen_tools} Antwoord opnieuw op de vraag "{vraag}".
Gebruik ALLEEN informatie uit de tools; roep zo nodig eerst de juiste tool aan. Staat het antwoord niet in de toolresultaten, zeg dan eerlijk dat je het niet weet."""
GEEN_TOOLS = (" Je hebt geen enkele tool gebruikt: roep eerst een stamboomtool aan (familie) of "
              "zoek_in_verhalen (iemands leven, gebeurtenissen).")
WEET_HET_NIET = ("Ik vind hierover geen betrouwbaar antwoord in de stamboom of de verhalen. "
                 "Probeer de vraag anders te stellen.")


# ---------- een vraag stellen ----------
async def _loop(agent, berichten):
    """Laat de agent lopen en geeft onderweg door wat er gebeurt.

    Gebeurtenissen: ("tools", [namen]) als het model tools aanroept (meerdere tegelijk kan),
    ("tekst", stukje) voor elk stukje van het antwoord zodra het model het schrijft,
    ("schrijft", None) als de tools klaar zijn, en als laatste ("klaar", alle berichten).
    """
    staat = None
    async for modus, data in agent.astream({"messages": berichten}, stream_mode=["messages", "values"]):
        if modus == "values":
            staat = data
            continue
        stuk, _ = data
        if isinstance(stuk, ToolMessage):
            yield "schrijft", None
        elif isinstance(stuk, AIMessage):
            namen = [c["name"] for c in getattr(stuk, "tool_call_chunks", []) if c.get("name")]
            if namen:
                yield "tools", namen
            elif isinstance(stuk.content, str) and stuk.content:
                yield "tekst", stuk.content
    yield "klaar", staat["messages"]


async def vraag_stream(agent, tekst, geschiedenis=None):
    """Stelt een vraag aan de agent en geeft onderweg door wat er gebeurt (voor de app).

    Gebeurtenissen zoals in _loop ("tools", "tekst", "schrijft"), plus ("opnieuw", namen) als
    de namencontrole het antwoord afkeurt: wat al getoond werd, moet dan weg, want het model
    schrijft een nieuw antwoord. Als laatste ("klaar", resultaat), met hetzelfde resultaat als
    vraag().

    De agent zelf krijgt enkel de (herschreven) vraag, zonder geschiedenis: zie herschrijf().
    Daarna de namencontrole: noemt het antwoord namen of jaartallen die niet uit de vraag of
    de tools komen, dan krijgt het model één nieuwe kans met die feedback. Lukt dat ook niet,
    dan zegt de agent eerlijk dat hij het niet weet.
    """
    vorige = list(geschiedenis or [])
    start = time.time()
    zelfstandig = await herschrijf(tekst, vorige)

    async def doorlopen(berichten):
        async for soort, inhoud in _loop(agent, berichten):
            if soort == "klaar":
                uitkomst.append(inhoud)
            else:
                yield soort, inhoud

    uitkomst = []
    async for gebeurtenis in doorlopen([HumanMessage(zelfstandig)]):
        yield gebeurtenis
    berichten = uitkomst.pop()
    controle = {"eerst_onbekend": [], "opnieuw": False, "onbekend": [], "vertaald": []}
    controle["eerst_onbekend"] = await nog_onbekend(berichten[-1].content, [tekst, zelfstandig],
                                                    berichten, controle["vertaald"])
    if controle["eerst_onbekend"]:
        controle["opnieuw"] = True
        yield "opnieuw", controle["eerst_onbekend"]
        zonder_tools = not any(isinstance(m, ToolMessage) for m in berichten)
        correctie = CORRECTIE.format(namen=", ".join(controle["eerst_onbekend"]), vraag=zelfstandig,
                                     geen_tools=GEEN_TOOLS if zonder_tools else "")
        async for gebeurtenis in doorlopen(berichten + [HumanMessage(correctie)]):
            yield gebeurtenis
        berichten = uitkomst.pop()
        # de correctie zelf telt niet als bekende tekst: daar staan de verzonnen namen in
        controle["onbekend"] = await nog_onbekend(berichten[-1].content, [tekst, zelfstandig],
                                                  berichten, controle["vertaald"])
    tools, bronnen, personen = samenvatting(berichten)
    antwoord = WEET_HET_NIET if controle["onbekend"] else berichten[-1].content
    yield "klaar", {
        "antwoord": antwoord, "herschreven": zelfstandig if zelfstandig != tekst else None,
        "tools": tools, "bronnen": bronnen, "personen": personen, "controle": controle,
        "beelden": [] if controle["onbekend"] else beelden_uit(tools),
        "fotokeuze": [] if controle["onbekend"] or beelden_uit(tools) else fotokeuze_uit(tools),
        "seconden": round(time.time() - start, 1),
        "berichten": (vorige + [HumanMessage(tekst), AIMessage(antwoord)])[-2 * GEHEUGEN_BEURTEN:]}


async def vraag(agent, tekst, geschiedenis=None):
    """Stelt een vraag aan de agent en geeft enkel het eindresultaat (terminal, evaluatie).

    Een dict met het antwoord, de herschreven vraag, de gebruikte tools, de bronnen, de
    personen om te laten oplichten, de controle, de duur en het gesprek voor de volgende beurt.
    """
    async for soort, inhoud in vraag_stream(agent, tekst, geschiedenis):
        if soort == "klaar":
            return inhoud


# Zoveel eerdere vragen en antwoorden gebruikt herschrijf() om vervolgvragen te begrijpen.
GEHEUGEN_BEURTEN = 10


def toon(resultaat):
    if resultaat["herschreven"]:
        print(f"  (opgevat als: {resultaat['herschreven']})")
    print(f"\n{resultaat['antwoord']}\n")
    print(f"  ({resultaat['seconden']} s; tools: "
          f"{', '.join(t['tool'] for t in resultaat['tools']) or 'geen'})")
    for b in resultaat["bronnen"]:
        print(f"  bron: {b}")
    c = resultaat["controle"]
    if c["opnieuw"]:
        print(f"  namencontrole: eerst niet in de tools: {', '.join(c['eerst_onbekend'])}; "
              + (f"ook na een nieuwe poging niet ({', '.join(c['onbekend'])}): geweigerd"
                 if c["onbekend"] else "verbeterd na een nieuwe poging"))


async def main():
    try:
        agent, toolnamen = await maak_agent()
    except Exception as e:  # meestal: een MCP-server draait niet
        sys.exit(f"Kan de MCP-servers niet bereiken ({SERVERS}): {e}\nDraait 'docker compose up'?")
    print(f"Model {MODEL} via Azure OpenAI; {len(toolnamen)} tools: {', '.join(toolnamen)}")

    if len(sys.argv) > 1:                       # één vraag als argument
        toon(await vraag(agent, " ".join(sys.argv[1:])))
        return
    geschiedenis = []                           # anders: chatten tot "stop"
    while True:
        try:
            tekst = input("\nVraag (of 'stop'): ").strip()
        except EOFError:
            break
        if tekst.lower() in ("stop", "exit", "quit", ""):
            break
        resultaat = await vraag(agent, tekst, geschiedenis)
        geschiedenis = resultaat["berichten"]
        toon(resultaat)


if __name__ == "__main__":
    asyncio.run(main())
