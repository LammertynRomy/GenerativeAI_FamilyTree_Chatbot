"""Stap 9: de Streamlit-demo. Links de chat met de agent, rechts de stamboom.

De personen uit het laatste antwoord lichten op in de stamboom. Onder elk antwoord staat in
kleine letters hoe de vraag begrepen werd, hoe lang het duurde en welke tools gebruikt werden.
Alles past op één scherm: de pagina scrollt niet, enkel de chat en de stamboom zelf.

Starten:
    docker compose up            # en dan http://localhost:8501
Nodig: een .env-bestand met de Azure-gegevens (zie .env.example en README, stap 7).
"""
import asyncio
import importlib.util
import queue
import sys
import threading
from pathlib import Path
from urllib.parse import unquote, urlsplit

import streamlit as st

MAP = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(MAP / "app"), str(MAP / "stamboom")]

from personen import laad_graaf  # noqa: E402  (na het aanpassen van sys.path)
from stamboom_weergave import personen_uit_bronnen, teken, uitsnede  # noqa: E402

# agent/agent.py inladen via zijn pad: "import agent" zou de map agent/ kunnen vinden
spec = importlib.util.spec_from_file_location("agent_module", MAP / "agent" / "agent.py")
ag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ag)

NAAM = "RoyalBot"
WELKOM = (f"Hallo, ik ben **{NAAM}**, ik beantwoord al je vragen over de Belgische koninklijke familie.")
START = ["Q155004"]   # Filip: de stamboom bij het opstarten, voor er een vraag gesteld is
WACHTTIJD = 300       # seconden; een klein model op een laptop kan traag zijn

# Wat RoyalBot aan het doen is, per MCP-server (zie ag.maak_agent: {toolnaam: server}).
# Roept het model meerdere tools tegelijk aan, dan komen ze samen: "zoekt in de stamboom en ...".
BEZIG = {"stamboom": "zoekt in de stamboom", "verhalen": "zoekt in de Wikipedia-verhalen",
         "wikidata": "vraagt Wikidata op", "beelden": "maakt een beeld",
         "zoek_op_wikipedia": "zoekt live op Wikipedia"}   # een tool met een eigen tekst

# Eigen icoontjes in de stijl en kleuren van de stamboom (zie stamboom_weergave.KLEUREN):
# de chatbot is een mini-stamboom (koppel met stippellijn, lijn naar een kind), de gebruiker
# een eenvoudig silhouet. Geen gezichtjes of robots.
AVATAR = {
    "assistant": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
<rect width="32" height="32" rx="7" fill="#e3ece1"/>
<g fill="none" stroke="#4f6e4a" stroke-width="1.6" stroke-linecap="round">
<rect x="4.5" y="6.5" width="9" height="6" rx="1.5"/><rect x="18.5" y="6.5" width="9" height="6" rx="1.5"/>
<path d="M13.5 9.5h5" stroke-dasharray="1.6 1.6"/><path d="M16 9.5v10"/>
<rect x="11" y="19.5" width="10" height="6" rx="1.5"/></g></svg>""",
    "user": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
<rect width="32" height="32" rx="7" fill="#dfe7f0"/>
<g fill="none" stroke="#4d6580" stroke-width="1.6" stroke-linecap="round">
<circle cx="16" cy="12" r="4.5"/><path d="M8 25.5c0-4.6 3.6-7.5 8-7.5s8 2.9 8 7.5"/></g></svg>""",
}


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

    def stroom(self, generator, wachttijd=None):
        """Een async generator (bv. ag.vraag_stream) uitlezen vanuit Streamlit: de generator
        loopt in de achtergrondloop, de gebeurtenissen komen via een wachtrij hierheen.
        wachttijd: zoveel seconden mag het hoogstens duren tot de volgende gebeurtenis."""
        wachtrij = queue.Queue()

        async def pomp():
            try:
                async for gebeurtenis in generator:
                    wachtrij.put(gebeurtenis)
            except Exception as e:  # doorgeven, zodat de app de fout kan tonen
                wachtrij.put(("fout", e))
            wachtrij.put(None)

        asyncio.run_coroutine_threadsafe(pomp(), self.loop)
        while (gebeurtenis := wachtrij.get(timeout=wachttijd)) is not None:
            if gebeurtenis[0] == "fout":
                raise gebeurtenis[1]
            yield gebeurtenis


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
    return laad_graaf()


# Alles past op één scherm: de chat en de stamboom krijgen de hoogte van het venster min
# de rest (titel, knoppen, invoerveld), zodat de pagina zelf nooit hoeft te scrollen.
# De kop van Streamlit (met het bewegende icoon rechtsboven tijdens het zoeken) gaat weg.
STIJL = """<style>
header[data-testid="stHeader"], [data-testid="stStatusWidget"], [data-testid="stToolbar"],
[data-testid="stDecoration"] { display: none !important; }
[data-testid="stMainBlockContainer"] { padding: 1.1rem 2rem 0 2rem !important; max-width: 100% !important; }
h1 { padding: 0 !important; font-size: 1.7rem !important; }
[data-testid="stLayoutWrapper"]:has(> .st-key-chatvak), .st-key-chatvak {
  height: max(220px, calc(100vh - 170px)) !important;
  flex: 0 0 max(220px, calc(100vh - 170px)) !important; }
[data-testid="stLayoutWrapper"]:has(> .st-key-boomvak), .st-key-boomvak,
.st-key-boomvak [data-testid="stElementContainer"], .st-key-boomvak iframe {
  height: max(300px, calc(100vh - 165px)) !important; }
.st-key-boomvak iframe { border: 1px solid rgba(49, 51, 63, 0.2); border-radius: 0.5rem; }
</style>"""


# ---------- weergave van één antwoord ----------
def wikipedia_links(tools):
    """De Wikipedia-pagina's die zoek_op_wikipedia live ophaalde, als (tekst, url); None als
    er niet op Wikipedia gezocht werd."""
    gezocht = [t for t in tools if t["tool"] == "zoek_op_wikipedia"]
    if not gezocht:
        return None
    urls = [u for t in gezocht if isinstance(t.get("resultaat"), dict) and t["resultaat"].get("stukken")
            for u in t["resultaat"].get("bron", [])]
    return [(f"{urlsplit(u).netloc.split('.')[0]}: {unquote(u.rsplit('/wiki/', 1)[-1]).replace('_', ' ')}", u)
            for u in dict.fromkeys(urls)]


def toon_extra(extra):
    """Onder een antwoord: of het van Wikipedia komt, en in kleine letters hoe de vraag begrepen
    werd, de duur en de tools."""
    links = extra.get("wikipedia")
    if links:
        st.markdown(":blue[**Live opgezocht op Wikipedia**, niet uit onze eigen bronnen:] "
                    + ", ".join(f"[{tekst}]({url})" for tekst, url in links))
    elif links is not None:
        st.caption("Ook live op Wikipedia gezocht, maar daar niets bruikbaars gevonden.")
    if extra.get("herschreven"):
        st.caption(f"Opgevat als: *{extra['herschreven']}*")
    tools = ", ".join(t["tool"] for t in extra["tools"]) or "geen"
    st.caption(f"{extra['seconden']} s · tools: {tools}")
    controle = extra["controle"]
    if controle["opnieuw"]:
        st.caption("Namencontrole: eerst niet in de tools: " + ", ".join(controle["eerst_onbekend"])
                   + (" → geweigerd" if controle["onbekend"] else " → verbeterd na een nieuwe poging"))


def toon_beelden(beelden):
    """De beelden van het diffusiemodel (portret, illustratie), altijd met label en bron."""
    for b in beelden:
        pad = MAP / b["beeld"]
        if pad.exists():
            st.image(str(pad), caption=b["label"], width=420)
            if b["bron"]:
                st.caption("Gebaseerd op: " + " · ".join(f"[{i}]({url})" for i, url in enumerate(b["bron"], 1)))


def toon_fotokeuze(keuzes):
    """De echte foto's waaruit de gebruiker kiest (portret, meerdere foto's in Wikidata):
    klein naast elkaar, elk met het label waarmee je ze kiest (jaartal of bestandsnaam)."""
    keuzes = [k for k in keuzes if k.get("voorbeeld") and (MAP / k["voorbeeld"]).exists()]
    if not keuzes:
        return
    for kolom, k in zip(st.columns(min(len(keuzes), 4)), keuzes):
        kolom.image(str(MAP / k["voorbeeld"]), width=150)
        kolom.caption(f"[{k['label']}]({k['origineel']})" if k.get("origineel") else k["label"])


def toon_bericht(bericht):
    with st.chat_message(bericht["rol"], avatar=AVATAR[bericht["rol"]]):
        st.markdown(bericht["tekst"])
        if "extra" in bericht:
            toon_fotokeuze(bericht["extra"].get("fotokeuze", []))
            toon_beelden(bericht["extra"].get("beelden", []))
            toon_extra(bericht["extra"])


# ---------- de pagina ----------
st.set_page_config(page_title=NAAM, page_icon="👑", layout="wide")
st.html(STIJL)
st.session_state.setdefault("berichten", [])     # wat we tonen
st.session_state.setdefault("geschiedenis", [])  # voor vervolgvragen (zie agent.herschrijf)
st.session_state.setdefault("oplichten", [])     # personen uit het laatste antwoord

G, graafbron = stamboom()

agent, fout = None, None
try:
    agent, toolnamen = start_agent()
except Exception as e:  # meestal: de MCP-servers draaien niet (of starten nog op)
    fout = e

chat, boom = st.columns([5, 6], gap="large")

with chat:
    kop, knop = st.columns([3, 1], vertical_alignment="center")
    kop.title(NAAM)
    if knop.button("Nieuw gesprek", width="stretch"):
        for sleutel in ("berichten", "geschiedenis", "oplichten"):
            st.session_state[sleutel] = []
    vak = st.container(height=400, key="chatvak")   # echte hoogte: zie STIJL
    vraag = st.chat_input("Stel een vraag over de familie...", disabled=agent is None)

with vak:
    if fout is not None:
        if isinstance(fout, RuntimeError) and ".env" in str(fout):   # Azure-gegevens ontbreken
            st.error(f"RoyalBot kan niet starten: {fout}")
        else:
            st.error("De MCP-servers zijn niet bereikbaar (starten ze nog op?). "
                     "Controleer `docker compose up` en herlaad de pagina.\n\n"
                     f"`{type(fout).__name__}: {fout}`")
    # RoyalBot stelt zich één keer voor, als eerste bericht. Enkel voor de weergave: het zit
    # niet in de systeemprompt of de geschiedenis, dus de agent herhaalt het niet bij elk antwoord.
    toon_bericht({"rol": "assistant", "tekst": WELKOM})
    for bericht in st.session_state.berichten:
        toon_bericht(bericht)

    if vraag and agent is not None:
        gebruiker = {"rol": "user", "tekst": vraag}
        st.session_state.berichten.append(gebruiker)
        toon_bericht(gebruiker)
        with st.chat_message("assistant", avatar=AVATAR["assistant"]):
            # Bovenaan wat RoyalBot doet (welke bron), daaronder het antwoord woord per woord.
            # Keurt de namencontrole het antwoord af, dan verdwijnt het en komt het nieuwe.
            plek, tekstvak = st.empty(), st.empty()

            def toon_status(label):     # met een draaiend icoontje, zolang er geen tekst is
                plek.status(label, state="running", expanded=False)

            toon_status("RoyalBot denkt na...")
            resultaat, tekst, vorige, bezig = None, "", None, {}
            try:
                for soort, inhoud in achtergrond().stroom(
                        ag.vraag_stream(agent, vraag, st.session_state.geschiedenis), WACHTTIJD):
                    if soort == "tools":        # ook tekst van vóór een toolaanroep hoort er niet bij
                        if vorige != "tools":   # tools uit dezelfde stap (tegelijk) samen tonen
                            bezig = {}
                        bezig.update(dict.fromkeys(BEZIG.get(t) or BEZIG.get(toolnamen.get(t), "zoekt het op") for t in inhoud))
                        toon_status(f"RoyalBot {' en '.join(bezig)}...")
                        tekst = ""
                        tekstvak.empty()
                    elif soort == "schrijft":
                        toon_status("RoyalBot schrijft het antwoord...")
                    elif soort == "tekst":
                        plek.empty()
                        tekst += inhoud
                        tekstvak.markdown(tekst + " ▌")
                    elif soort == "opnieuw":
                        tekst = ""
                        tekstvak.empty()
                        toon_status("RoyalBot controleert het antwoord en zoekt opnieuw...")
                    elif soort == "klaar":
                        resultaat = inhoud
                    vorige = soort
            except Exception as e:  # meestal: Azure niet bereikbaar of verkeerde gegevens in .env
                resultaat = None
                melding = (f"Er ging iets mis: `{type(e).__name__}: {e}`. Kloppen de "
                           f"Azure-gegevens in .env (deployment {ag.MODEL})?")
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
                "extra": {**{k: resultaat[k] for k in ("herschreven", "tools", "controle", "seconden", "beelden", "fotokeuze")},
                          "wikipedia": wikipedia_links(resultaat["tools"])}})
        # opnieuw tekenen, zodat het nieuwe antwoord netjes in de lijst staat en de
        # stamboom rechts de nieuwe personen toont
        st.rerun()

with boom:
    oplichten = st.session_state.oplichten
    uitleg, schakelaar = st.columns([3, 1], vertical_alignment="center")
    alles = schakelaar.toggle("Hele stamboom", help=f"Alle {G.number_of_nodes()} personen tonen")
    if alles:
        tonen = set(G.nodes)
        uitleg.caption("De hele stamboom; geel: uit het laatste antwoord.")
    elif oplichten:
        tonen = uitsnede(G, oplichten)
        uitleg.caption("Geel: de personen uit het laatste antwoord, met hun ouders, kinderen "
                       "en partners.")
    else:
        tonen = uitsnede(G, START)
        uitleg.caption("Koning Filip en zijn naaste familie. Stel een vraag om andere personen "
                       "te zien.")
    with st.container(key="boomvak"):
        # onze eigen HTML (namen uit de stamboom), geen invoer van gebruikers of het model
        st.iframe(teken(G, tonen, oplichten), height=500)   # echte hoogte: zie STIJL
    st.caption(f"Scrollen om te zoomen, slepen om te verschuiven")
