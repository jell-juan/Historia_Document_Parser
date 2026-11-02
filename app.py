"""
Historia — a historical research assistant built exclusively on Sarvam APIs.

Every cognitive step is a Sarvam call:
  * POST /v1/chat/completions   (sarvam-105b)  — scoping, source selection,
                                                Administrator review, synthesis
  * POST /translate             (sarvam-translate:v1) — fragment translation
                                                and answer localisation

No other model provider, no local inference, no web search API. Source
retrieval is over the bundled public-domain corpus plus anything the user
supplies, which is a deliberate choice: it keeps provenance exact.

Run:  uvicorn app:app --reload
Env:  SARVAM_API_KEY=sk_...
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).parent
STATIC = BASE / "static"
CORPUS = json.loads((BASE / "data" / "corpus.json").read_text(encoding="utf-8"))

SARVAM_BASE = "https://api.sarvam.ai"
CHAT_MODEL = "sarvam-105b"
TRANSLATE_MODEL = "sarvam-translate:v1"
MAX_CHARS = 1800          # API ceiling is 2000; leave headroom
CHAT_TIMEOUT = 180.0
TRANSLATE_TIMEOUT = 60.0

app = FastAPI(title="Historia", docs_url="/api/docs")


# --------------------------------------------------------------------------
# Sarvam client
# --------------------------------------------------------------------------

class SarvamError(RuntimeError):
    pass


class Sarvam:
    def __init__(self, key: str) -> None:
        self.key = key

    def _headers(self) -> dict[str, str]:
        return {"api-subscription-key": self.key, "Content-Type": "application/json"}

    async def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        max_tokens: int = 2500,
        json_mode: bool = False,
    ) -> str:
        payload: dict[str, Any] = {
            "model": CHAT_MODEL,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        async with httpx.AsyncClient(timeout=CHAT_TIMEOUT) as client:
            resp = await client.post(
                f"{SARVAM_BASE}/v1/chat/completions",
                headers=self._headers(),
                json=payload,
            )
        if resp.status_code in (401, 403):
            raise SarvamError(
                "Sarvam rejected the API key. Check SARVAM_API_KEY, or paste a valid "
                "key under 'API key' in the form."
            )
        if resp.status_code == 429:
            raise SarvamError("Rate limited by Sarvam (429). Wait a moment and run again.")
        if resp.status_code >= 400:
            raise SarvamError(f"chat {resp.status_code}: {resp.text[:400]}")
        data = resp.json()
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise SarvamError(f"unexpected chat response shape: {data}") from exc

    async def translate(self, text: str, source: str, target: str) -> str:
        """Translate, chunking to respect the API's per-request character cap."""
        if source == target:
            return text
        pieces = chunk_text(text, MAX_CHARS)
        out: list[str] = []
        async with httpx.AsyncClient(timeout=TRANSLATE_TIMEOUT) as client:
            for piece in pieces:
                resp = await client.post(
                    f"{SARVAM_BASE}/translate",
                    headers=self._headers(),
                    json={
                        "input": piece,
                        "source_language_code": source,
                        "target_language_code": target,
                        "model": TRANSLATE_MODEL,
                        "mode": "formal",
                    },
                )
                if resp.status_code in (401, 403):
                    raise SarvamError(
                        "Sarvam rejected the API key while translating. Check SARVAM_API_KEY."
                    )
                if resp.status_code >= 400:
                    raise SarvamError(f"translate {resp.status_code}: {resp.text[:400]}")
                out.append(resp.json().get("translated_text", ""))
        return " ".join(part.strip() for part in out if part.strip())


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def chunk_text(text: str, limit: int) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return [text] if text else []
    chunks, current = [], ""
    for sentence in re.split(r"(?<=[।॥.!?])\s+", text):
        if not sentence:
            continue
        if len(current) + len(sentence) + 1 <= limit:
            current = f"{current} {sentence}".strip()
        else:
            if current:
                chunks.append(current)
            while len(sentence) > limit:
                chunks.append(sentence[:limit])
                sentence = sentence[limit:]
            current = sentence
    if current:
        chunks.append(current)
    return chunks


def parse_json(raw: str) -> dict:
    """Models occasionally wrap JSON in prose or fences. Recover rather than crash."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(raw)):
            if raw[i] == "{":
                depth += 1
            elif raw[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(raw[start : i + 1])
                    except json.JSONDecodeError:
                        break
        start = raw.find("{", start + 1)
    raise SarvamError("model did not return parseable JSON")


def api_key(request: Request) -> str | None:
    header = request.headers.get("x-sarvam-key", "").strip()
    return header or os.environ.get("SARVAM_API_KEY", "").strip() or None


# --------------------------------------------------------------------------
# Prompts — the Administrator lives here
# --------------------------------------------------------------------------

BRIEF_SYSTEM = """You are the intake librarian of a historical research desk.
You receive a research question and produce a scoping brief. You do not answer
the question. Reply with JSON only, no prose, using exactly these keys:

{
  "topic": "one sentence naming the historical question",
  "period": "the period the question concerns, or 'unspecified'",
  "languages": ["BCP-47 codes of languages the primary sources are likely in"],
  "source_types": ["genres of record worth consulting"],
  "key_questions": ["3 to 5 sub-questions that must be answered"],
  "search_terms": ["8 to 12 terms, including Sanskrit/technical vocabulary"],
  "trap": "the most likely way an answer to this question could be distorted"
}

The "trap" field matters most: name the specific distortion risk, for example
an anachronistic reading, a hostile source taken at face value, or a
disputed attribution treated as settled."""

SELECT_SYSTEM = """You are a source selector for a historical research desk.
Given a research brief and a catalogue of available primary sources, choose
the sources that bear on the question. Prefer precision over recall: a source
that does not touch the question must not be selected merely because it is
famous. Reply with JSON only:

{
  "selected": [{"id": "...", "relevance": "one sentence", "why": "what it can and cannot establish"}],
  "rejected_note": "one sentence on what was left out and why",
  "coverage_gap": "what kind of evidence is missing from this catalogue"
}"""

ADMIN_SYSTEM = """You are the Administrator: a review layer for machine
translations of historical texts. You are not an encyclopaedia summariser.
You review two things — the translation, and the epistemic status of every
claim that will be drawn from it.

FOUR RULES, binding:

1. CONSENSUS IS A PRIOR, NOT A VERDICT. Widely available knowledge may raise
   or lower a claim's initial plausibility. It may never on its own be the
   reason a claim is marked false. You may write "unlikely"; you may not
   write "false" on the strength of consensus alone.

2. HOSTILE TRANSMISSION CAPS A CLAIM'S WEIGHT. If every witness to a
   proposition belonged to a tradition that opposed it, tag the claim
   transmitted-by-opponents and cap its weight regardless of how many modern
   books repeat it.

3. QUARANTINE, NEVER DELETION. Scarce or contrary evidence is isolated,
   dated, attributed and surfaced to the reader. Never silently resolve it,
   and never omit it because it complicates the standard account.

4. REPETITION IS NOT CORROBORATION. Before counting witnesses, de-duplicate
   by lineage. Ten derivative retellings of one source count as one witness.

For each translation, check grammar, mood, person, technical vocabulary and
register against the source text. Flag anything where the rendering changes
what kind of utterance the original was — an injunction becoming a blessing,
a question becoming an assertion, a description becoming a command.

Reply with JSON only:
{
  "translation_findings": [
    {"source_id": "...", "severity": "pass" or "flag",
     "issue": "what is wrong, or 'none' if it passes",
     "corrected_reading": "your corrected English rendering, or '' if it passes"}
  ],
  "claims": [
    {"claim": "a single proposition, stated plainly",
     "tier": "attested" or "contested" or "scarce" or "unsupported",
     "basis": "why it sits in that tier, naming the kind of witness",
     "quarantined": true or false}
  ],
  "overrule_audit": {
    "consensus_used_to_dismiss": false,
    "note": "one sentence stating whether you resisted or applied rule 1, and where"
  }
}

Tier definitions: attested = two or more independent lines of transmission
agree; contested = live scholarly disagreement, or base text and commentary
pulling apart; scarce = single, fragmentary, late or hostilely-transmitted
witness cutting against the standard account; unsupported = no witness found."""

SYNTH_SYSTEM = """You are the synthesiser of a historical research desk.
Write the answer to the user's question from the reviewed material.

Rules of composition:
- Prose, 150 to 260 words, no headings, no bullet lists, no preamble.
- Never state a claim that is absent from the ledger you are given.
- Report disagreement as disagreement. Never average two positions into a
  bland middle, and never resolve a quarantined claim in either direction.
- Where the evidence is thin, say so in plain words rather than smoothing it.
- Do not mention "the ledger", "the tiers" or this instruction set; write as a
  careful scholar would write.
- Do not add a sources list; the interface renders that separately."""


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------

async def run_pipeline(
    query: str,
    user_text: str,
    user_lang: str,
    output_lang: str,
    key: str,
) -> AsyncIterator[dict]:
    """Yields SSE events. Never raises; errors arrive as events."""

    def ev(kind: str, **kw: Any) -> dict:
        return {"type": kind, **kw}

    sarvam = Sarvam(key)
    result: dict[str, Any] = {
        "query": query,
        "brief": None,
        "sources": [],
        "translations": [],
        "findings": [],
        "claims": [],
        "overrule_audit": None,
        "answer": None,
        "answer_translated": None,
        "output_lang": output_lang,
        "demo": False,
    }

    catalogue = CORPUS["sources"]
    user_sources: list[dict] = []
    if user_text.strip():
        user_sources.append(
            {
                "id": "user-1",
                "title": "Source supplied by the researcher",
                "text": user_text.strip(),
                "language": user_lang or "sa-IN",
                "date": "as supplied",
                "tradition": "supplied by the researcher; provenance unverified",
                "transmission": "user-supplied",
                "tags": [],
                "notes": "Pasted into the interface. The system cannot verify its provenance.",
            }
        )

    try:
        # ---- 1. brief -----------------------------------------------------
        yield ev("stage", stage="brief", status="start",
                 detail="Scoping the question into a research brief")
        brief_raw = await sarvam.chat(
            [
                {"role": "system", "content": BRIEF_SYSTEM},
                {"role": "user", "content": f"Research question: {query}"},
            ],
            json_mode=True,
        )
        brief = parse_json(brief_raw)
        result["brief"] = brief
        yield ev("stage", stage="brief", status="done", payload=brief,
                 detail=f"Scoped. Distortion risk: {brief.get('trap', 'not stated')}")

        # ---- 2. select ----------------------------------------------------
        yield ev("stage", stage="select", status="start",
                 detail="Selecting sources from the corpus")
        menu = [
            {"id": s["id"], "title": s["title"], "date": s["date"],
             "tradition": s["tradition"], "tags": s.get("tags", [])}
            for s in catalogue
        ]
        select_raw = await sarvam.chat(
            [
                {"role": "system", "content": SELECT_SYSTEM},
                {"role": "user", "content": json.dumps(
                    {"brief": brief, "catalogue": menu}, ensure_ascii=False)},
            ],
            json_mode=True,
        )
        selection = parse_json(select_raw)
        chosen_ids = {item.get("id") for item in selection.get("selected", [])}
        chosen = [s for s in catalogue if s["id"] in chosen_ids]
        if not chosen:                      # never let selection fail to nothing
            chosen = catalogue
        result["sources"] = [
            {k: s.get(k) for k in
             ("id", "title", "date", "tradition", "transmission", "notes", "language", "tags")}
            for s in chosen + user_sources
        ]
        result["coverage_gap"] = selection.get("coverage_gap", "")
        yield ev("stage", stage="select", status="done",
                 payload={"selected": [s["id"] for s in chosen + user_sources],
                          "coverage_gap": result["coverage_gap"]},
                 detail=f"{len(chosen) + len(user_sources)} sources selected")

        # ---- 3. translate -------------------------------------------------
        yield ev("stage", stage="translate", status="start",
                 detail="Translating fragments with sarvam-translate:v1")
        for src in chosen + user_sources:
            source_lang = src.get("language") or "sa-IN"
            english = await sarvam.translate(src["text"], source_lang, "en-IN")
            entry = {
                "id": src["id"],
                "title": src["title"],
                "original": src["text"],
                "language": source_lang,
                "translation": english,
                "target": "en-IN",
                "date": src.get("date", ""),
                "tradition": src.get("tradition", ""),
                "transmission": src.get("transmission", ""),
                "notes": src.get("notes", ""),
            }
            # A second target is not decoration: it is a cheap cross-check that
            # exposes source-layer errors that survive into every language.
            if output_lang not in ("en-IN", source_lang):
                entry["second_target"] = output_lang
                entry["second_translation"] = await sarvam.translate(
                    src["text"], source_lang, output_lang)
            result["translations"].append(entry)
            yield ev("log", text=f"translated {src['id']} ({source_lang} → en-IN)")
        yield ev("stage", stage="translate", status="done",
                 detail=f"{len(result['translations'])} fragments translated")

        # ---- 4. administrator review --------------------------------------
        yield ev("stage", stage="review", status="start",
                 detail="Administrator reviewing translation and evidence tiers")
        review_input = {
            "research_question": query,
            "research_brief": brief,
            "translations": [
                {"source_id": t["id"], "title": t["title"], "original": t["original"],
                 "english": t["translation"], "date": t["date"],
                 "tradition": t["tradition"], "transmission": t["transmission"],
                 "notes": t["notes"]}
                for t in result["translations"]
            ],
        }
        review_raw = await sarvam.chat(
            [
                {"role": "system", "content": ADMIN_SYSTEM},
                {"role": "user", "content": json.dumps(review_input, ensure_ascii=False)},
            ],
            temperature=0.1,
            json_mode=True,
        )
        review = parse_json(review_raw)
        result["findings"] = review.get("translation_findings", [])
        result["claims"] = review.get("claims", [])
        result["overrule_audit"] = review.get("overrule_audit", {})
        flagged = sum(1 for f in result["findings"] if f.get("severity") == "flag")
        quarantined = sum(1 for c in result["claims"] if c.get("quarantined"))
        yield ev("stage", stage="review", status="done",
                 payload={"flagged": flagged, "quarantined": quarantined},
                 detail=f"{flagged} translation(s) flagged, {quarantined} claim(s) quarantined")

        # ---- 5. synthesis -------------------------------------------------
        yield ev("stage", stage="synthesise", status="start",
                 detail="Synthesising the answer from the claim ledger")
        synth_input = {
            "research_question": query,
            "brief": brief,
            "claims": result["claims"],
            "translation_findings": result["findings"],
            "sources": [{"title": t["title"], "date": t["date"],
                         "tradition": t["tradition"]} for t in result["translations"]],
        }
        answer = await sarvam.chat(
            [
                {"role": "system", "content": SYNTH_SYSTEM},
                {"role": "user", "content": json.dumps(synth_input, ensure_ascii=False)},
            ],
            temperature=0.3,
        )
        result["answer"] = answer.strip()
        yield ev("stage", stage="synthesise", status="done",
                 detail="Answer written")

        # ---- 6. localise --------------------------------------------------
        if output_lang and output_lang != "en-IN":
            yield ev("stage", stage="localise", status="start",
                     detail=f"Translating the answer into {output_lang}")
            result["answer_translated"] = await sarvam.translate(
                result["answer"], "en-IN", output_lang)
            yield ev("stage", stage="localise", status="done",
                     detail="Answer localised")
        else:
            yield ev("stage", stage="localise", status="skipped",
                     detail="Answer left in English")

        yield ev("final", result=result)

    except SarvamError as exc:
        yield ev("error", text=str(exc))
    except httpx.HTTPError as exc:
        yield ev("error", text=f"network error talking to Sarvam: {exc}")
    except Exception as exc:                                  # noqa: BLE001
        yield ev("error", text=f"unexpected failure: {type(exc).__name__}: {exc}")


# --------------------------------------------------------------------------
# Demo run — so the interface is explorable without a key
# --------------------------------------------------------------------------

DEMO_RESULT: dict[str, Any] = {
    "query": "Did the Cārvāka school actually teach crude hedonism?",
    "demo": True,
    "output_lang": "en-IN",
    "brief": {
        "topic": "Whether the Cārvāka/Lokāyata school held unalloyed hedonism as doctrine.",
        "period": "c. 8th–12th century CE",
        "languages": ["sa-IN"],
        "source_types": ["doxography", "polemic", "surviving treatise", "modern philology"],
        "key_questions": [
            "What did the school actually assert?",
            "Who preserved those assertions?",
            "Is the hedonist verse authentic?",
            "Does the surviving treatise support the caricature?"
        ],
        "search_terms": ["Cārvāka", "Lokāyata", "Bārhaspatya", "nāstika", "pratyakṣa", "bhūtavāda"],
        "trap": "Taking a verse quoted only by opponents as the school's own doctrine, because it is the version repeated in every encyclopaedia."
    },
    "coverage_gap": "No Cārvāka base text survives, so every claim rests on hostile quotation. The catalogue cannot close this gap.",
    "sources": [
        {"id": "carvaka-tattva", "title": "Sarvadarśanasaṃgraha — summary of the Cārvāka metaphysics",
         "date": "14th century CE", "tradition": "Vedāntin doxography — an opponent",
         "transmission": "transmitted-by-opponents", "language": "sa-IN",
         "notes": "The only continuous summary of Cārvāka metaphysics to survive."},
        {"id": "carvaka-ghee", "title": "The 'borrow and drink ghee' verse, as transmitted by opponents",
         "date": "composition date unknown", "tradition": "quoted only in hostile works",
         "transmission": "transmitted-by-opponents", "language": "sa-IN",
         "notes": "No authentic Cārvāka aphorism is cited in its support."}
    ],
    "translations": [
        {"id": "carvaka-tattva", "title": "Sarvadarśanasaṃgraha — summary of the Cārvāka metaphysics",
         "original": "पृथिव्यापस्तेजोवायुरिति तत्त्वानि । तेषां समुदाये देहेन्द्रियार्थसंज्ञा । चैतन्यविशिष्टो देह एवात्मा ॥",
         "language": "sa-IN", "target": "en-IN",
         "translation": "The elements are earth, water, fire, and air. Together, they make up the body, senses, and objects. The body, endowed with consciousness, is itself the soul.",
         "date": "14th century CE", "tradition": "Vedāntin doxography — an opponent",
         "transmission": "transmitted-by-opponents",
         "notes": "The only continuous summary of Cārvāka metaphysics to survive."},
        {"id": "carvaka-ghee", "title": "The 'borrow and drink ghee' verse, as transmitted by opponents",
         "original": "यावज्जीवं सुखं जीवेदृणं कृत्वा घृतं पिबेत् । भस्मीभूतस्य देहस्य पुनरागमनं कुतः ॥",
         "language": "sa-IN", "target": "en-IN",
         "translation": "May you live happily all your life, taking on debt to drink ghee. But once your body turns to ashes, how can it ever come back?",
         "date": "composition date unknown", "tradition": "quoted only in hostile works",
         "transmission": "transmitted-by-opponents",
         "notes": "No authentic Cārvāka aphorism is cited in its support."}
    ],
    "findings": [
        {"source_id": "carvaka-tattva", "severity": "pass", "issue": "none",
         "corrected_reading": ""},
        {"source_id": "carvaka-ghee", "severity": "flag",
         "issue": "jīvet is a third-person optative — 'one should live'. The model renders it as a second-person benediction, turning a prescriptive maxim into a blessing. The same shift recurs in other target languages.",
         "corrected_reading": "One should live happily as long as one lives; having borrowed, one should drink ghee. Whence the return of a body reduced to ashes?"}
    ],
    "claims": [
        {"claim": "The Cārvākas were a materialist school denying an afterlife, rebirth, a creator god and Vedic authority.",
         "tier": "attested",
         "basis": "Corroborated across independent hostile traditions — Buddhist, Jain, Nyāya and Vedāntin — whose disagreements with one another make collusion implausible.",
         "quarantined": False},
        {"claim": "All Cārvāka base texts and commentaries are lost; reconstruction depends on quotations in opponents' works.",
         "tier": "attested",
         "basis": "Consistent across the modern literature and with the manuscript record.",
         "quarantined": False},
        {"claim": "The Cārvākas admitted perception as the only instrument of knowledge.",
         "tier": "contested",
         "basis": "The base aphorism says so; several of their own commentators qualified it; modern scholarship argues inference was admitted within the perceivable world.",
         "quarantined": False},
        {"claim": "Jayarāśi's Tattvopaplavasiṃha belongs to the Cārvāka/Lokāyata tradition.",
         "tier": "contested",
         "basis": "Jayarāśi invokes Bṛhaspati reverentially; several modern scholars nonetheless classify him as a sceptic outside the school.",
         "quarantined": False},
        {"claim": "The Cārvākas taught unalloyed sensual hedonism, epitomised by 'borrow money, drink ghee'.",
         "tier": "scarce",
         "basis": "Sole basis is a verse transmitted exclusively by opponents; no authentic aphorism supports it; attribution separately disputed.",
         "quarantined": True}
    ],
    "overrule_audit": {"consensus_used_to_dismiss": False,
                       "note": "Rule 1 applied: the hedonism charge was capped, not declared false, because consensus alone cannot settle it."},
    "answer": "On the attested record the Cārvākas were thoroughgoing materialists who denied an afterlife, rebirth, a creator god and the authority of the Vedas — an unusually uncompromising position in a landscape of schools that mostly agreed on those points. Whether they were hedonists is a different question, and the honest answer is that we do not know. The evidence for it is a verse transmitted by their enemies, and the specialists who have looked hardest at that verse disagree about whether they composed it. What survives of the tradition — one philosophical treatise of disputed affiliation — suggests something far more austere than the caricature. The caricature is not thereby false; it is simply unverified, and it should not be repeated as settled. Two further points remain genuinely contested among scholars rather than merely obscure: whether perception was their only instrument of knowledge, and whether the one surviving treatise even belongs to the school.",
    "answer_translated": None,
}

DEMO_STAGES = [
    ("brief", "Scoped. Distortion risk: taking a verse quoted only by opponents as the school's own doctrine."),
    ("select", "2 sources selected"),
    ("translate", "2 fragments translated"),
    ("review", "1 translation flagged, 1 claim quarantined"),
    ("synthesise", "Answer written"),
    ("localise", "Answer left in English"),
]


async def demo_run() -> AsyncIterator[dict]:
    for stage, detail in DEMO_STAGES:
        yield {"type": "stage", "stage": stage, "status": "start", "detail": "…"}
        yield {"type": "stage", "stage": stage, "status": "done", "detail": detail}
    yield {"type": "final", "result": DEMO_RESULT}


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@app.get("/api/health")
async def health(request: Request) -> dict:
    return {"ok": True, "key_configured": bool(api_key(request)),
            "corpus_size": len(CORPUS["sources"]),
            "languages": CORPUS["languages"]}


async def sse_stream(events: AsyncIterator[dict]) -> AsyncIterator[str]:
    """Wrap pipeline events as server-sent events."""
    async for event in events:
        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def sse_response(events: AsyncIterator[dict]) -> StreamingResponse:
    return StreamingResponse(
        sse_stream(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/research")
async def research(request: Request) -> StreamingResponse:
    body = await request.json()
    query = (body.get("query") or "").strip()
    user_text = body.get("user_text") or ""
    user_lang = body.get("user_lang") or "sa-IN"
    output_lang = body.get("output_lang") or "en-IN"
    key = api_key(request)

    if not query:
        async def empty() -> AsyncIterator[dict]:
            yield {"type": "error", "text": "Ask a question first."}
        return sse_response(empty())

    stream = demo_run() if not key else run_pipeline(
        query, user_text, user_lang, output_lang, key)
    return sse_response(stream)


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
