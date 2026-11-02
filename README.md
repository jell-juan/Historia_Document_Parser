# Historia

A historical research desk. You ask a question about a period or a text; it scopes the
question, selects primary sources, translates them, submits every claim to an
**Administrator** that is forbidden from overruling scarce evidence with consensus, and
returns an answer with its evidence tiers exposed.

Every cognitive step is a **Sarvam API call**. No other model provider, no local
inference, no web-search API.

---

## Quickstart

```bash
cd historia
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export SARVAM_API_KEY="sk_..."                        # get one at dashboard.sarvam.ai
uvicorn app:app --reload
```

Open <http://127.0.0.1:8000>.

Without a key the app still runs — it serves a canned demonstration so you can explore
the interface, clearly badged as a demo. Paste a key under **API key** in the form to run
for real; it is held in the tab's session storage and sent per request, never written to
disk.

---

## Which Sarvam endpoints are used, and for what

| Step | Endpoint | Model | Purpose |
| --- | --- | --- | --- |
| Brief | `POST /v1/chat/completions` | `sarvam-105b` | Scope the question; name the likely distortion risk |
| Select | `POST /v1/chat/completions` | `sarvam-105b` | Pick the sources that actually bear on the question |
| Translate | `POST /translate` | `sarvam-translate:v1` | Fragments → English, plus a second target as a cross-check |
| Review | `POST /v1/chat/completions` | `sarvam-105b` | Administrator: translation findings + evidence tiers |
| Synthesise | `POST /v1/chat/completions` | `sarvam-105b` | Write the answer from the ledger only |
| Localise | `POST /translate` | `sarvam-translate:v1` | Translate the finished answer into your language |

`mayura:v1` is deliberately not used: it covers eleven languages and adds colloquial
modes, but it does not cover Sanskrit, and this desk is built for classical material.

Structured output uses `response_format: {"type": "json_object"}` rather than
`json_schema`. The response is parsed defensively (`parse_json` in `app.py` recovers a
JSON object from fenced or prose-wrapped output) so a single malformed reply does not
break a run.

---

## The Administrator

The review layer is the point of the project. It is a model with four binding rules
(`ADMIN_SYSTEM` in `app.py`):

1. **Consensus is a prior, not a verdict.** Widely available knowledge may say
   *unlikely*; it may never be the reason a claim is marked *false*.
2. **Hostile transmission caps a claim's weight.** If every witness opposed the school
   being described, the claim is tagged and capped however often it is repeated.
3. **Quarantine, never deletion.** Scarce or contrary evidence is surfaced, dated and
   attributed — never resolved silently.
4. **Repetition is not corroboration.** Derivative retellings de-duplicate to one witness.

Every claim comes back tiered: `attested` (two or more independent lines agree),
`contested` (live scholarly disagreement), `scarce` (single, fragmentary, late or hostile
witness cutting against the standard account), `unsupported` (no witness found).

The run also returns an **overrule audit**: a self-report on whether the model used
consensus to dismiss anything. Treat it as a tripwire, not a guarantee.

### An honest caveat about the caveat

The Administrator's "widely available knowledge" is the chat model's own priors. Those
priors can be confidently wrong, and the tier assignment is a judgement rather than a
measurement. That is exactly why the ledger is rendered as separate, filterable rows
with their basis stated: a human can see which claim was demoted and disagree. The
system is built to be audited, not trusted.

---

## Sources

`data/corpus.json` holds six public-domain Sanskrit fragments with provenance:
repository-level metadata, date, transmitting tradition, and a `transmission` flag
(`mainstream`, `transmitted-by-opponents`, `user-supplied`). The Administrator weighs
that flag.

Retrieval is deliberately *not* a web search. A bundled corpus keeps provenance exact,
which matters more here than coverage. To extend it, add objects with the same keys —
`id`, `title`, `text`, `language`, `date`, `tradition`, `transmission`, `tags`, `notes`.
You can also paste a passage into the form; it enters the pipeline flagged
`user-supplied`, with its provenance marked unverified.

---

## API

`GET /api/health` → `{ok, key_configured, corpus_size, languages}`

`POST /api/research` → `text/event-stream`

```json
{
  "query": "Did the Cārvāka school actually teach crude hedonism?",
  "user_text": "",
  "user_lang": "sa-IN",
  "output_lang": "en-IN"
}
```

Events are `{"type": "stage"|"log"|"error"|"final", ...}`. The `final` event carries the
whole result: `brief`, `sources`, `translations`, `findings`, `claims`, `overrule_audit`,
`answer`, `answer_translated`, `coverage_gap`.

Auth: set `SARVAM_API_KEY` in the environment, or send `x-sarvam-key: sk_...` on the
request. The header exists so the browser can supply a key per session; the environment
variable is the intended path.

---

## Limits worth knowing before you rely on it

- **Sanskrit is one of the translator's weaker languages.** Short classical passages do
  well; longer philosophical prose needs review every time. Sarvam's own release notes
  name Sanskrit among the languages with lower quality and occasional incomplete output.
- **Persian is not supported.** The supported set is the 22 scheduled Indian languages
  plus English. Urdu is the nearest relative for Perso-Arabic material and is not a
  substitute for Mughal-era Persian.
- **Historical scripts need a prior step.** Modi, Nandinagari and similar are not
  supported; transliterate to Devanagari first, and remember that transliteration errors
  become silently wrong words downstream.
- **Archaic register has no setting.** "Classic-colloquial" is a tone option for modern
  speech, not a historical-language switch. Seventeenth-century Marathi is read as
  contemporary Marathi.
- **2,000 characters per translate call.** `chunk_text()` splits on sentence boundaries;
  chunking damages cross-sentence argument, which philosophical prose depends on.
- **Cost and latency.** A single run makes one chat call per stage plus one translate call
  per fragment (two if you request a second language) plus one for the answer. Chat
  reasoning tokens are billed as completion tokens.

## Extending

- **OCR for scanned records.** `POST /doc-ai/v1/job/parse` (Sarvam Vision, 10 pages per
  job) would digitise a manuscript scan, after which the same pipeline applies. It is an
  async job — submit, poll status, fetch the download URL — so it belongs behind its own
  endpoint rather than inline in a streaming run.
- **Persian and other unsupported languages.** No amount of prompt engineering fixes a
  missing language. That needs a different model, which would break the
  Sarvam-exclusively constraint.
