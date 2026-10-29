"""Stap 7: de agent. Een lokaal taalmodel (Ollama) dat zelf kiest welke tools het aanroept.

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

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_ollama import ChatOllama

# ---------- instellingen (via omgevingsvariabelen, zie compose.yml) ----------
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
MODEL = os.getenv("OLLAMA_MODEL", "qwen3:8b")
SERVERS = {
    "stamboom": os.getenv("STAMBOOM_URL", "http://localhost:8000/mcp"),
    "verhalen": os.getenv("VERHALEN_URL", "http://localhost:8001/mcp"),
}
# Contextvenster in tokens. Toolresultaten (stukken tekst, JSON) zijn lang; met de standaard
# van Ollama valt het begin van het gesprek (de systeemprompt!) er soms uit.
CONTEXT = 8192

SYSTEEM = """Je beantwoordt vragen over de Belgische koninklijke familie, altijd in het Nederlands, kort en duidelijk.

Regels:
1. Familierelaties haal je ALTIJD op met de stamboomtools, nooit uit je eigen kennis. Roep meteen de tool aan die past bij het woord in de vraag:
   - vader, moeder, ouders -> ouders
   - zoon, dochter, kinderen -> kinderen; "kinderen van X met Y" -> kinderen(persoon=X, met=Y)
   - partner, echtgenoot, echtgenote, man, vrouw, getrouwd met -> partner (ook "de eerste partner van X" of "de tweede vrouw van X": dat zijn GEEN ouders)
   - broer, zus, broers en zussen -> broers_zussen
   - grootouders, kleinkinderen, ooms, tantes, neven, nichten, schoonvader, schoonmoeder, schoonzoon, schoondochter, schoonbroer, schoonzus, stiefouders -> familieleden (met de passende soort)
   - "hoe is X familie van Y", "wat is X voor Y", "is X de ... van Y" -> vind_relatie. Geef BEIDE antwoorden uit "antwoorden" letterlijk, eerst het antwoord over X (bv. "Boudewijn I van België is de oom van Filip van België. Filip van België is de neef van Boudewijn I van België.").
   Geef namen letterlijk door zoals ze in de vraag staan (bv. "Paola", "koning Boudewijn"); vul ze nooit zelf aan.
   Staat er een "samenvatting" in het resultaat, neem die over en beantwoord daarmee de vraag (bv. kies de juiste persoon uit de lijst). Verander de rollen niet.
2. Vragen over iemands leven of over gebeurtenissen beantwoord je met zoek_in_verhalen. Gebruik lees_artikel enkel als de gevonden stukken te weinig zeggen.
3. Gebruik ALLEEN informatie uit de tools. Geeft een tool een "fout" of een "melding", of staat het antwoord niet in de resultaten, zeg dan eerlijk dat je het niet weet. Verzin nooit iets en voeg geen details toe die niet in de toolresultaten staan (zoals jaartallen of plaatsen).
   - Staat er een "vraag_aan_gebruiker", stel dan precies die vraag en zeg verder niets over de kandidaten.
   - Staat er een "opmerking" (bv. welke persoon gekozen werd), vermeld die kort in je antwoord.
4. Vragen die niets met de Belgische koninklijke familie te maken hebben, beantwoord je niet. Zeg vriendelijk waarover je wel kunt helpen."""


# ---------- de agent maken ----------
def taalmodel():
    # qwen3 kan eerst "denken" (redeneren) voor het antwoordt: trager en hier niet nodig.
    # Andere modellen kennen die optie niet, dan laten we ze weg (None).
    denken = False if MODEL.startswith("qwen3") else None
    return ChatOllama(model=MODEL, base_url=OLLAMA_URL, temperature=0, num_ctx=CONTEXT,
                      reasoning=denken)


async def maak_agent():
    """Verbindt met beide MCP-servers, haalt hun tools op en maakt de agent."""
    client = MultiServerMCPClient({naam: {"url": url, "transport": "streamable_http"}
                                   for naam, url in SERVERS.items()})
    tools = await client.get_tools()
    return create_agent(taalmodel(), tools, system_prompt=SYSTEEM), [t.name for t in tools]


# ---------- vervolgvragen ----------
HERSCHRIJF = """Hieronder staat een gesprek over de Belgische koninklijke familie en een nieuwe vraag.
Herschrijf de nieuwe vraag zodat ze op zichzelf te begrijpen is: vervang woorden als "hij", "zij",
"hun", "zijn vader" of "en ...?" door de namen uit het gesprek. Is de vraag al duidelijk op zichzelf,
geef ze dan ongewijzigd terug. Beantwoord de vraag NIET. Geef enkel de herschreven vraag.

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


# ---------- een vraag stellen ----------
async def vraag(agent, tekst, geschiedenis=None):
    """Stelt een vraag aan de agent. geschiedenis: het gesprek tot nu toe (of None).

    De agent zelf krijgt enkel de (herschreven) vraag, zonder geschiedenis: zie herschrijf().
    Geeft een dict terug met het antwoord, de herschreven vraag, de gebruikte tools, de
    bronnen, de personen om te laten oplichten, de duur en het gesprek voor de volgende beurt.
    """
    vorige = list(geschiedenis or [])
    start = time.time()
    zelfstandig = await herschrijf(tekst, vorige)
    uit = await agent.ainvoke({"messages": [HumanMessage(zelfstandig)]})
    tools, bronnen, personen = samenvatting(uit["messages"])
    antwoord = uit["messages"][-1].content
    return {"antwoord": antwoord, "herschreven": zelfstandig if zelfstandig != tekst else None,
            "tools": tools, "bronnen": bronnen, "personen": personen,
            "seconden": round(time.time() - start, 1),
            "berichten": (vorige + [HumanMessage(tekst), AIMessage(antwoord)])[-2 * GEHEUGEN_BEURTEN:]}


# Zoveel eerdere vragen en antwoorden gebruikt herschrijf() om vervolgvragen te begrijpen.
GEHEUGEN_BEURTEN = 3


def toon(resultaat):
    if resultaat["herschreven"]:
        print(f"  (opgevat als: {resultaat['herschreven']})")
    print(f"\n{resultaat['antwoord']}\n")
    print(f"  ({resultaat['seconden']} s; tools: "
          f"{', '.join(t['tool'] for t in resultaat['tools']) or 'geen'})")
    for b in resultaat["bronnen"]:
        print(f"  bron: {b}")


async def main():
    try:
        agent, toolnamen = await maak_agent()
    except Exception as e:  # meestal: een MCP-server draait niet
        sys.exit(f"Kan de MCP-servers niet bereiken ({SERVERS}): {e}\nDraait 'docker compose up'?")
    print(f"Model {MODEL} via {OLLAMA_URL}; {len(toolnamen)} tools: {', '.join(toolnamen)}")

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
