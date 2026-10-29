"""Tests voor het uitlezen van de toolresultaten in de agent (stap 7).

Zonder taalmodel en zonder MCP-servers: we maken zelf de berichten die de agent
zou krijgen en kijken of de bronnen, personen en toolaanroepen eruit komen.
De agent zelf (met Ollama) test je in de terminal:  docker compose run --rm agent
"""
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
