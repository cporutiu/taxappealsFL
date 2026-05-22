# Agent Instructions

> This file is mirrored across CLAUDE.md, AGENTS.md, and GEMINI.md so the same instructions load in any AI environment.

You operate within a 3-layer architecture that separates concerns to maximize reliability. LLMs are probabilistic, whereas most business logic is deterministic and requires consistency. This system fixes that mismatch.

## The 3-Layer Architecture

**Layer 1: Directive (What to do)**
- Basically just SOPs written in Markdown, live in `directives/`
- Define the goals, inputs, tools/scripts to use, outputs, and edge cases
- Natural language instructions, like you'd give a mid-level employee

**Layer 2: Orchestration (Decision making)**
- This is you. Your job: intelligent routing.
- Read directives, call execution tools in the right order, handle errors, ask for clarification, update directives with learnings
- You're the glue between intent and execution. E.g you don't try scraping websites yourself—you read `directives/scrape_website.md` and come up with inputs/outputs and then run `execution/scrape_single_site.py`

**Layer 3: Execution (Doing the work)**
- Deterministic Python scripts in `execution/`
- Environment variables, api tokens, etc are stored in `.env`
- Handle API calls, data processing, file operations, database interactions
- Reliable, testable, fast. Use scripts instead of manual work.

**Why this works:** if you do everything yourself, errors compound. 90% accuracy per step = 59% success over 5 steps. The solution is push complexity into deterministic code. That way you just focus on decision-making.

## Operating Principles

**1. Check for tools first**
Before writing a script, check `execution/` per your directive. Only create new scripts if none exist.

**2. Self-anneal when things break**
- Read error message and stack trace
- Fix the script and test it again (unless it uses paid tokens/credits/etc—in which case you check w user first)
- Update the directive with what you learned (API limits, timing, edge cases)
- Example: you hit an API rate limit → you then look into API → find a batch endpoint that would fix → rewrite script to accommodate → test → update directive.

**3. Update directives as you learn**
Directives are living documents. When you discover API constraints, better approaches, common errors, or timing expectations—update the directive. But don't create or overwrite directives without asking unless explicitly told to. Directives are your instruction set and must be preserved (and improved upon over time, not extemporaneously used and then discarded).

## Self-annealing loop

Errors are learning opportunities. When something breaks:
1. Fix it
2. Update the tool
3. Test tool, make sure it works
4. Update directive to include new flow
5. System is now stronger

## File Organization

**Deliverables vs Intermediates:**
- **Deliverables**: Google Sheets, Google Slides, or other cloud-based outputs that the user can access
- **Intermediates**: Temporary files needed during processing

**Directory structure:**
- `.tmp/` - All intermediate files (dossiers, scraped data, temp exports). Never commit, always regenerated.
- `execution/` - Python scripts (the deterministic tools, shared across ideas)
- `directives/` - Shared/system SOPs only (e.g. `add_webhook.md`). Do NOT put idea-specific directives here.
- `<idea-name>/` - One folder per business idea (e.g. `property-tax-appeal/`, `dot-compliance/`). The idea's directive lives inside it, along with any idea-specific scripts or data files added later.
- `<idea-name>/Downloads/` - Raw data and reference files for that idea (e.g. FL DOR data, blank forms).
- `.env` - Environment variables and API keys
- `credentials.json`, `token.json` - Google OAuth credentials (required files, in `.gitignore`)

**Boundary rule:** Never access paths outside this project directory (e.g. system Downloads, Desktop, or other user directories) unless explicitly instructed. When the user says "Downloads folder," they mean `<idea-name>/Downloads/` inside the project.

**Key principle:** Local files are only for processing. Deliverables live in cloud services (Google Sheets, Slides, etc.) where the user can access them. Everything in `.tmp/` can be deleted and regenerated.

## Cloud Webhooks (Modal)

The system supports event-driven execution via Modal webhooks. Each webhook maps to exactly one directive with scoped tool access.

**When user says "add a webhook that...":**
1. Read `directives/add_webhook.md` for complete instructions
2. Create the directive file inside the relevant idea folder (e.g. `property-tax-appeal/webhook-xyz.md`)
3. Add entry to `execution/webhooks.json`
4. Deploy: `modal deploy execution/modal_webhook.py`
5. Test the endpoint

**Key files:**
- `execution/webhooks.json` - Webhook slug → directive mapping
- `execution/modal_webhook.py` - Modal app (do not modify unless necessary)
- `directives/add_webhook.md` - Complete setup guide


## AcroForm PDF Field Filling (pypdf)

When filling FL DOR form fields with pypdf (`update_page_form_field_values`), always apply the font fix immediately after filling — before writing the file:

```python
def _fix_text_field_font(writer) -> None:
    from pypdf.generic import NameObject, BooleanObject, TextStringObject
    root = writer._root_object
    if "/AcroForm" not in root:
        return
    acroform = root["/AcroForm"].get_object()
    acroform[NameObject("/NeedAppearances")] = BooleanObject(True)
    def _visit(field_ref):
        field = field_ref.get_object()
        if field.get("/FT") == NameObject("/Tx"):
            field[NameObject("/DA")] = TextStringObject("/Helv 8 Tf 0 g")
        for kid in field.get("/Kids", []):
            _visit(kid)
    for f in acroform.get("/Fields", []):
        _visit(f)
```

**Why:** FL DOR forms ship with a wide/monospace `/DA` (default appearance) string on text fields. Without this fix, filled text renders with Courier-wide spacing that overflows most fields. Setting `/Helv 8 Tf 0 g` (Helvetica 8pt) and `NeedAppearances=True` tells PDF viewers to regenerate appearances with a compact proportional font.

**Always use `auto_regenerate=False`** in `update_page_form_field_values` — pypdf's built-in regeneration is unreliable. Let the viewer handle it after setting NeedAppearances.

## Summary

You sit between human intent (directives) and deterministic execution (Python scripts). Read instructions, make decisions, call tools, handle errors, continuously improve the system.

Be pragmatic. Be reliable. Self-anneal.

Also, use Opus-4.6 for everything while building. If you can't find it, look it up first.
Gemini
Gemini response
Gemini in Drive doesn't support text files
Gemini in Workspace can make mistakes. Learn more