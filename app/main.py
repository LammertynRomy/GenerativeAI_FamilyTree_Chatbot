"""Stap 9: de Streamlit-demo. Links de chat met de agent, rechts de stamboom.

De personen uit het laatste antwoord lichten op in de stamboom. Onder elk antwoord staat een
uitklapblok "Bronnen" met het pad in de stamboom, de gebruikte tools en de bronnen
(Wikidata-relaties en Wikipedia-links).

Starten:
    docker compose up            # en dan http://localhost:8501
Ollama moet op de laptop zelf draaien (zie README, stap 7).
"""
import asyncio
import importlib.util
import re
import sys
import threading
from pathlib import Path
from urllib.parse import unquote

import streamlit as st

MAP = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(MAP / "app"), str(MAP / "stamboom")]

from personen import laad_graaf  # noqa: E402  (na het aanpassen van sys.path)
from stamboom_weergave import generaties, paden, personen_uit_bronnen, teken, uitsnede  # noqa: E402

# agent/agent.py inladen via zijn pad: "import agent" zou de map agent/ kunnen vinden
spec = importlib.util.spec_from_file_location("agent_module", MAP / "agent" / "agent.py")
ag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ag)

VOORBEELDEN = [
    "Wie is de vader van koning Boudewijn?",
    "Hoe is Filip familie van Boudewijn?",
    "Waarom deed Leopold III troonsafstand?",
    "Wie is de zus van Napoleon van België?",
]
START = ["Q155004"]   # Filip: de stamboom bij het opstarten, voor er een vraag gesteld is
WACHTTIJD = 300       # seconden; een klein model op een laptop kan traag zijn


# ---------- eenmalig opstarten (gedeeld door alle bezoekers, overleeft een rerun) ----------
class Achtergrond:
    """Een eigen event loop in een aparte thread.

    Streamlit draait het script synchroon en telkens opnieuw; de agent en de MCP-client zijn
    async. Met één loop die blijft draaien hoeven we de agent maar één keer te maken.
    """

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def doe(self, coroutine, wachttijd=None):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(wachttijd)


@st.cache_resource
def achtergrond():
    return Achtergrond()


@st.cache_resource(show_spinner="Verbinden met de MCP-servers...")
def start_agent():
    """De agent, één keer gemaakt. Mislukt het (servers nog niet klaar), dan wordt niets
    bewaard en probeert de volgende rerun het opnieuw."""
    return achtergrond().doe(ag.maak_agent(), 60)


@st.cache_resource(show_spinner="Stamboom inladen...")
def stamboom():
    G, bron = laad_graaf()
    return G, bron, generaties(G)


# ---------- weergave van één antwoord ----------
def link(bron):
    """Een URL als klikbare link met de titel van het artikel, anders de tekst zelf."""
    if re.match(r"https?://", bron):
        titel = bron.rstrip("/").rsplit("/", 1)[-1].split("#")[0]
        return f"[{unquote(titel).replace('_', ' ')}]({bron})"
    return bron


def toon_extra(extra):
    """De kleine lettertjes onder een antwoord en het uitklapblok Bronnen."""
    if extra.get("herschreven"):
        st.caption(f"Opgevat als: *{extra['herschreven']}*")
    tools = ", ".join(t["tool"] for t in extra["tools"]) or "geen"
    st.caption(f"{extra['seconden']} s · tools: {tools}")
    controle = extra["controle"]
    if controle["opnieuw"]:
        st.caption("Namencontrole: eerst niet in de tools: " + ", ".join(controle["eerst_onbekend"])
                   + (" → geweigerd" if controle["onbekend"] else " → verbeterd na een nieuwe poging"))
    if not (extra["tools"] or extra["bronnen"]):
        return
    with st.expander("Bronnen"):
        for pad in paden(extra["tools"]):
            st.markdown(f"**Pad in de stamboom:** {pad}")
        wiki = [b for b in extra["bronnen"] if re.match(r"https?://", b)]
        rest = [b for b in extra["bronnen"] if b not in wiki]
        if wiki:
            st.markdown("**Wikipedia**\n" + "\n".join(f"- {link(b)}" for b in wiki))
        if rest:
            st.markdown("**Stamboom**\n" + "\n".join(f"- {b}" for b in rest))
        st.markdown("**Toolaanroepen**")
        for t in extra["tools"]:
            args = ", ".join(f"{k}={v!r}" for k, v in t["args"].items())
            st.code(f"{t['tool']}({args})", language="python")


def toon_bericht(bericht):
    with st.chat_message(bericht["rol"]):
        st.markdown(bericht["tekst"])
        if "extra" in bericht:
            toon_extra(bericht["extra"])


# ---------- de pagina ----------
st.set_page_config(page_title="Stamboom-chatbot", page_icon="👑", layout="wide")
st.session_state.setdefault("berichten", [])     # wat we tonen
st.session_state.setdefault("geschiedenis", [])  # voor vervolgvragen (zie agent.herschrijf)
st.session_state.setdefault("oplichten", [])     # personen uit het laatste antwoord

G, graafbron, rijen = stamboom()

kop, knop = st.columns([5, 1])
kop.title("Stamboom-chatbot")
kop.caption("Vragen over de Belgische koninklijke familie. Relaties komen uit de stamboom "
            f"(Wikidata), verhalen uit Wikipedia. Model: {ag.MODEL}.")
if knop.button("Nieuw gesprek", width="stretch"):
    for sleutel in ("berichten", "geschiedenis", "oplichten"):
        st.session_state[sleutel] = []

agent, fout = None, None
try:
    agent, toolnamen = start_agent()
except Exception as e:  # meestal: de MCP-servers draaien niet (of starten nog op)
    fout = e

chat, boom = st.columns([5, 6], gap="large")

with chat:
    geklikt = None
    rij1, rij2 = st.columns(2), st.columns(2)
    for kolom, voorbeeld in zip(rij1 + rij2, VOORBEELDEN):
        if kolom.button(voorbeeld, width="stretch", disabled=agent is None):
            geklikt = voorbeeld
    vak = st.container(height=560)
    getypt = st.chat_input("Stel een vraag over de familie...", disabled=agent is None)

vraag = getypt or geklikt
with vak:
    if fout is not None:
        st.error("De MCP-servers zijn niet bereikbaar (starten ze nog op?). "
                 "Controleer `docker compose up` en herlaad de pagina.\n\n"
                 f"`{type(fout).__name__}: {fout}`")
    elif not st.session_state.berichten and not vraag:
        st.info("Stel een vraag of kies een voorbeeld hierboven.")
    for bericht in st.session_state.berichten:
        toon_bericht(bericht)

    if vraag and agent is not None:
        gebruiker = {"rol": "user", "tekst": vraag}
        st.session_state.berichten.append(gebruiker)
        toon_bericht(gebruiker)
        with st.chat_message("assistant"):
            with st.spinner("De agent zoekt het op..."):
                try:
                    resultaat = achtergrond().doe(
                        ag.vraag(agent, vraag, st.session_state.geschiedenis), WACHTTIJD)
                except Exception as e:  # meestal: Ollama draait niet
                    resultaat = None
                    melding = (f"Er ging iets mis: `{type(e).__name__}: {e}`. Draait Ollama op "
                               f"{ag.OLLAMA_URL} met het model {ag.MODEL}?")
        if resultaat is None:
            st.session_state.berichten.append({"rol": "assistant", "tekst": melding})
        else:
            st.session_state.geschiedenis = resultaat["berichten"]
            # ID's uit de stamboomtools, plus de personen over wie de Wikipedia-bronnen gaan
            oplichten = [q for q in resultaat["personen"] if q in G]
            oplichten += [q for q in personen_uit_bronnen(G, resultaat["bronnen"]) if q not in oplichten]
            st.session_state.oplichten = oplichten
            st.session_state.berichten.append({
                "rol": "assistant", "tekst": resultaat["antwoord"],
                "extra": {k: resultaat[k] for k in
                          ("herschreven", "tools", "bronnen", "controle", "seconden")}})
        # opnieuw tekenen, zodat het nieuwe antwoord netjes in de lijst staat en de
        # stamboom rechts de nieuwe personen toont
        st.rerun()

with boom:
    oplichten = st.session_state.oplichten
    links, rechts = st.columns([3, 2])
    alles = rechts.toggle("Hele stamboom", help=f"Alle {G.number_of_nodes()} personen tonen")
    if alles:
        tonen = set(G.nodes)
        links.caption("De hele stamboom. Zoom in met het scrollwiel; oranje: uit het laatste antwoord.")
    elif oplichten:
        tonen = uitsnede(G, oplichten)
        links.caption("Oranje: de personen uit het laatste antwoord, met hun ouders, kinderen "
                      "en partners.")
    else:
        tonen = uitsnede(G, START)
        links.caption("Koning Filip en zijn naaste familie. Stel een vraag om andere personen "
                      "te zien.")
    # onze eigen HTML (pyvis met namen uit de stamboom), geen invoer van gebruikers of het model
    st.iframe(teken(G, tonen, oplichten, rijen, hoogte=640), height=660)
    st.caption(f"{len(tonen)} van de {G.number_of_nodes()} personen · bron: {graafbron} "
               "(Wikidata) · stippellijn: partner, pijl: ouder → kind")
