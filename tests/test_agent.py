"""Tests voor het uitlezen van de toolresultaten in de agent (stap 7).

Zonder taalmodel en zonder MCP-servers: we maken zelf de berichten die de agent
zou krijgen en kijken of de bronnen, personen en toolaanroepen eruit komen.
De agent zelf (met Azure OpenAI) test je in de terminal:  docker compose run --rm agent
"""
import asyncio
import importlib.util
import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

PAD = Path(__file__).resolve().parent.parent / "agent" / "agent.py"
spec = importlib.util.spec_from_file_location("agent_module", PAD)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


def oproep(id_, naam, args):
    return {"id": id_, "name": naam, "args": args, "type": "tool_call"}


BERICHTEN = [
    HumanMessage("Hoe is Filip familie van Boudewijn?"),
    AIMessage("", tool_calls=[oproep("1", "vind_relatie", {"persoon_x": "Filip", "persoon_y": "Boudewijn"})]),
    ToolMessage(json.dumps({
        "pad": [{"id": "Q155004", "naam": "Filip"}, {"id": "Q3911", "naam": "Albert II"},
                {"id": "Q12973", "naam": "Leopold III"}, {"id": "Q12976", "naam": "Boudewijn I"}],
        "bron": ["Albert II is ouder van Filip (Wikidata)", "Leopold III is ouder van Albert II (Wikidata)"],
    }), tool_call_id="1"),
    AIMessage("Boudewijn is de oom van Filip."),
]


def test_toolaanroepen():
    tools, _, _ = agent.samenvatting(BERICHTEN)
    assert tools[0]["tool"] == "vind_relatie"
    assert tools[0]["args"] == {"persoon_x": "Filip", "persoon_y": "Boudewijn"}
    assert "pad" in tools[0]["resultaat"]


def test_bronnen_en_personen():
    _, bronnen, personen = agent.samenvatting(BERICHTEN)
    assert bronnen == ["Albert II is ouder van Filip (Wikidata)",
                       "Leopold III is ouder van Albert II (Wikidata)"]
    assert personen == ["Q155004", "Q3911", "Q12973", "Q12976"]


def test_kandidaten_lichten_niet_op():
    # bij een dubbelzinnige naam zijn de kandidaten niet "de personen uit het antwoord"
    gegevens = {"fout": "...", "kandidaten": [{"id": "Q230238"}, {"id": "Q170194"}]}
    bronnen, personen = [], []
    agent.verzamel(gegevens, bronnen, personen)
    assert personen == []


def test_bron_als_tekst_en_als_lijst():
    bronnen, personen = [], []
    agent.verzamel({"bron": "Wikidata", "stukken": [{"bron": "https://nl.wikipedia.org/wiki/A"},
                                                    {"bron": "https://nl.wikipedia.org/wiki/A"}]},
                   bronnen, personen)
    assert bronnen == ["Wikidata", "https://nl.wikipedia.org/wiki/A"]


def test_tekstblokken_als_inhoud():
    # langchain-mcp-adapters kan de inhoud als lijst met tekstblokken teruggeven
    assert agent.als_json([{"type": "text", "text": '{"a": 1}'}]) == {"a": 1}
    assert agent.als_json("geen json") == "geen json"


# ---------- namencontrole ----------
def gekend(vraag, resultaat):
    return agent.bekende_tekst([vraag], [ToolMessage(json.dumps(resultaat), tool_call_id="1")])


def test_verzonnen_kinderen_worden_gevonden():
    # het echte geval: vind_relatie zei enkel dat ze getrouwd waren, het model verzon de kinderen
    vraag = "had leopold I kinderen met Louise Marie"
    resultaat = {"relatie": {"zin": "Louise Marie van Orléans is de echtgenote van Leopold I van België."}}
    antwoord = ("Ja, Leopold I van België en Louise Marie van Orléans hadden twee kinderen: "
                "Marie-Adelaïde (1834) en Isabella.")
    assert agent.onbekend_in(antwoord, *gekend(vraag, resultaat)) == ["Marie-Adelaïde", "Isabella", "1834"]


def test_juist_antwoord_is_in_orde():
    vraag = "Wie is de vader van koning Boudewijn?"
    resultaat = {"samenvatting": "Boudewijn I van België heeft 2 ouders: Leopold III van België "
                                 "(vader, geboren 1901, overleden 1983) en Astrid van Zweden (moeder)."}
    antwoord = "De vader van Boudewijn I van België is Leopold III van België (geboren 1901)."
    assert agent.onbekend_in(antwoord, *gekend(vraag, resultaat)) == []


def test_accenten_en_weigering():
    # accenten mogen verschillen; een vriendelijke weigering bevat geen verzonnen namen
    woorden, jaren = gekend("Wie is Fabiola?", {"naam": "Fabiola de Mora y Aragon"})
    assert agent.onbekend_in("Fabiola de Mora y Aragón.", woorden, jaren) == []
    assert agent.onbekend_in("Daar kan ik niet bij helpen. Ik beantwoord enkel vragen over de "
                             "Belgische koninklijke familie.", woorden, jaren) == []


def test_woord_aan_zinsbegin_is_geen_naam():
    # "Kies" en "Daarom" zijn geen namen; "Isabella van Spanje" aan het zinsbegin wel
    woorden, jaren = gekend("Wie zijn de ouders van Astrid?", {"vraag_aan_gebruiker": "Welke Astrid bedoel je?"})
    assert agent.onbekend_in("Welke Astrid bedoel je? Kies een van de twee. Daarom vraag ik het.",
                             woorden, jaren) == []
    assert agent.onbekend_in("Isabella van Spanje is haar moeder.", woorden, jaren) == ["Isabella", "Spanje"]


def test_meervoud_van_een_naam():
    woorden, jaren = gekend("Wie zijn de ouders van Astrid?", {"vraag_aan_gebruiker": "Welke Astrid bedoel je?"})
    assert agent.onbekend_in("Er zijn meerdere Astrids. Welke Astrid bedoel je?", woorden, jaren) == []


# ---------- streaming (vraag_stream) met een nep-agent, zonder model ----------
class NepAgent:
    """Doet alsof hij de LangGraph-agent is: per beurt een vaste reeks stream-gebeurtenissen.
    beurten: per beurt (toolnaam of None, toolresultaat, antwoordtekst)."""

    def __init__(self, beurten):
        self.beurten = list(beurten)

    async def astream(self, invoer, stream_mode):
        from langchain_core.messages import AIMessageChunk
        tool, resultaat, antwoord = self.beurten.pop(0)
        berichten = list(invoer["messages"])
        if tool:
            yield "messages", (AIMessageChunk("", tool_call_chunks=[
                {"name": tool, "args": "{}", "id": "t1", "index": 0}]), {})
            tm = ToolMessage(json.dumps(resultaat), tool_call_id="t1")
            yield "messages", (tm, {})
            berichten += [AIMessage("", tool_calls=[oproep("t1", tool, {})]), tm]
        for woord in antwoord.split(" "):
            yield "messages", (AIMessageChunk(woord + " "), {})
        yield "values", {"messages": berichten + [AIMessage(antwoord)]}


def alles(agent_, tekst):
    async def lees():
        return [g async for g in agent.vraag_stream(agent_, tekst)]
    return asyncio.run(lees())


VADER = {"id": "Q12973", "samenvatting": "De vader van Boudewijn is Leopold III van België."}


def test_stream_toont_tool_dan_tekst():
    uit = alles(NepAgent([("ouders", VADER, "Leopold III van België is zijn vader.")]),
                "Wie is de vader van Boudewijn?")
    soorten = [s for s, _ in uit]
    assert soorten[:2] == ["tools", "schrijft"] and soorten[-1] == "klaar"
    assert uit[0][1] == ["ouders"]
    assert "".join(i for s, i in uit if s == "tekst").strip() == "Leopold III van België is zijn vader."
    resultaat = uit[-1][1]
    assert resultaat["antwoord"] == "Leopold III van België is zijn vader."
    assert resultaat["personen"] == ["Q12973"] and not resultaat["controle"]["opnieuw"]


def test_stream_namencontrole_keurt_af_en_herkansing():
    # eerst een verzonnen naam, na de feedback een juist antwoord
    uit = alles(NepAgent([("ouders", VADER, "Zijn vader is Karel de Grote."),
                          (None, None, "Leopold III van België is zijn vader.")]),
                "Wie is de vader van Boudewijn?")
    assert ("opnieuw", ["Karel", "Grote"]) in uit
    assert uit[-1][1]["antwoord"] == "Leopold III van België is zijn vader."
    assert uit[-1][1]["controle"]["opnieuw"] and not uit[-1][1]["controle"]["onbekend"]


def test_vraag_geeft_zelfde_eindresultaat():
    nep = NepAgent([("ouders", VADER, "Leopold III van België is zijn vader.")])
    resultaat = asyncio.run(agent.vraag(nep, "Wie is de vader van Boudewijn?"))
    assert resultaat["antwoord"] == "Leopold III van België is zijn vader."
    assert [t["tool"] for t in resultaat["tools"]] == ["ouders"]


# ---------- vertaalde woorden uit Engelse/Franse Wikipedia-tekst ----------
class NepModel:
    def __init__(self, antwoord):
        self.antwoord, self.vragen = antwoord, []

    async def ainvoke(self, prompt):
        self.vragen.append(prompt)
        return AIMessage(self.antwoord)


WIKI = ToolMessage(json.dumps({"stukken": [
    {"taal": "en", "tekst": "She spent summers on the Baltic Sea and learned French."}]}), tool_call_id="w")


def test_vertaling_wordt_aanvaard_verzinsel_niet(monkeypatch):
    nep = NepModel('```json\n["Oostzee", "Frans"]\n```')
    monkeypatch.setattr(agent, "taalmodel", lambda: nep)
    vertaald = []
    onbekend = asyncio.run(agent.nog_onbekend(
        "Ze was vaak aan de Oostzee, sprak Frans en had een hond Bello.", ["Hoe was haar jeugd?"],
        [WIKI], vertaald))
    assert vertaald == ["Oostzee", "Frans"] and onbekend == ["Bello"]
    assert "Baltic Sea" in nep.vragen[0]


def test_geen_extra_aanroep_zonder_anderstalige_tekst(monkeypatch):
    nep = NepModel('["Bello"]')
    monkeypatch.setattr(agent, "taalmodel", lambda: nep)
    nl = ToolMessage(json.dumps({"stukken": [{"taal": "nl", "tekst": "Ze had een kat."}]}), tool_call_id="n")
    assert asyncio.run(agent.nog_onbekend("Ze had een hond Bello.", ["vraag"], [nl], [])) == ["Bello"]
    assert nep.vragen == []                              # het model werd niet gevraagd


def test_jaartal_wordt_niet_als_vertaling_gezien(monkeypatch):
    monkeypatch.setattr(agent, "taalmodel", lambda: NepModel('["1999"]'))
    assert asyncio.run(agent.nog_onbekend("Ze trouwde in 1999.", ["vraag"], [WIKI], [])) == ["1999"]
