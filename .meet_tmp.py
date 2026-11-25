import asyncio, sys, json
sys.path.insert(0, "agent")
import agent as ag
VRAGEN = ["Wie was Astrid van Zweden?", "Vertel iets over Astrid van Zweden", "Hoe is Astrid van Zweden gestorven?",
          "Wat deed Astrid van Zweden graag?", "Waar is Astrid van Zweden begraven?", "Was Astrid van Zweden populair?"]
async def main():
    a, _ = await ag.maak_agent()
    for v in VRAGEN:
        r = await ag.vraag(a, v)
        print(f"\nVRAAG {v} ({r['seconden']} s)")
        for t in r["tools"]:
            res = t.get("resultaat")
            kort = json.dumps(res, ensure_ascii=False)[:200] if res is not None else ""
            print("  tool:", t["tool"], t["args"], "->", kort)
        print("  ->", r["antwoord"].replace("\n", " ")[:400])
asyncio.run(main())
