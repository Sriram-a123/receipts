"""Step 8, the release note: the facts (RAG), the AI's draft, and the checks of every sentence.

WHAT this file does
    - `gather_facts(...)` builds the material the AI may use, each piece under a
      fixed source name the AI must cite: the pull request's title and text, its
      linked issue, the public-interface comparison (receipts.interface) and the
      rows of step 7's "before and after" table. This is the RAG part of step 8:
      retrieval by exact lookup of the right facts, never by guessing.
    - `write_note(...)`: decides by rule whether a note is needed and narrows its
      type (receipts.notes.type_by_rule); asks the AI for a draft in which every
      sentence names its sources; refuses a type outside what the rules allow and
      a source that does not exist; asks a second, separate AI call about each
      sentence ("do these sources support exactly this?") and cuts every sentence
      that is not supported; then runs the fixed checks and the project's own
      note tool in draft mode.
    - `check_existing_note(...)` (step 8.6): when the pull request already adds a
      note, checks it instead: is its type what the rules require, do its code
      names exist, and (one AI call) does it say what the facts show.

WHY this particular way
    - Notes written from structured facts are better than notes written from a
      raw change, and every sentence can be traced to a fact.
    - The type is the rules' decision wherever a rule decides it; the AI chooses
      only inside what is left, and must give its reason.
    - The checking call is separate from the writing call and sees one sentence
      and only the sources that sentence cites, so a sentence cannot lean on
      something the writer merely "knew".
    - A note is only ever a suggestion shown in the comment; a person commits it.

EXAMPLE (page 02's pull request)
    facts = gather_facts(title="Deprecate naive datetimes in last_modified", body="...", issue="...",
                         interface_diff={"added": [], "removed": [], "reshaped": []}, table_rows=[...])
    result = write_note(model, checker, facts, rules, kinds={"code"}, known_names=..., project_root=...)
    result["text"] -> "Deprecated passing a naive datetime to ``StreamResponse.last_modified`` ..."
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from receipts.ai.model import Model
from receipts.notes import NotesRules, fixed_checks, towncrier_accepts, type_by_rule

NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string"},
        "type_reason": {"type": "string"},
        "sentences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "sources"],
            },
        },
    },
    "required": ["type", "type_reason", "sentences"],
}
CHECK_SCHEMA = {
    "type": "object",
    "properties": {"supported": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["supported", "reason"],
}


def gather_facts(
    *,
    title: str,
    body: str,
    issue: str,
    interface_diff: dict[str, list[str]],
    table_rows: list[dict[str, str]],
) -> dict[str, Any]:
    """The facts the AI may use, each under the source name it must cite."""
    facts: dict[str, Any] = {
        "pull_request.title": title,
        "pull_request.text": body[:6000],
        "issue": issue[:6000],
        "interface": interface_diff,
    }
    for number, row in enumerate(table_rows, start=1):
        facts[f"table.row{number}"] = row
    return facts


def _instructions(rules: NotesRules, decision: dict[str, Any]) -> str:
    forced = decision["forced_type"]
    type_rule = (
        f"The type MUST be {forced!r}: {decision['reason']}."
        if forced
        else f"Choose the type among {decision['allowed']} and give your reason."
    )
    return (
        "Write the release note for this pull request, for the project's change log.\n"
        f"Rules of the project: write in the {rules.tense} tense, for {rules.audience}; one or two sentences; "
        "reStructuredText, with code names in double backquotes; "
        + ("never write issue or pull request numbers; " if not rules.numbers_in_text else "")
        + "say what changed for users, not how it was implemented.\n"
        f"{type_rule}\n"
        "Use only the facts in the material. For every sentence, list the names of the facts it rests on "
        "(for example 'pull_request.text' or 'table.row1'). If the facts do not support a note, return no sentences."
    )


def _supported(checker: Model, sentence: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    sources = {name: facts[name] for name in sentence["sources"] if name in facts}
    return checker.ask(
        "Do these sources support exactly this sentence, and nothing more? A sentence that adds anything the "
        "sources do not say is not supported.",
        {"sentence": sentence["text"], "sources": sources},
        CHECK_SCHEMA,
    )


def write_note(
    writer: Model,
    checker: Model,
    facts: dict[str, Any],
    rules: NotesRules,
    *,
    kinds: set[str],
    known_names: set[str],
    project_root: Path | None,
    issue_number: str,
) -> dict[str, Any]:
    decision = type_by_rule(kinds, facts["interface"], rules)
    if not decision["needed"]:
        return {"status": "not needed", "reason": decision["reason"]}

    draft = writer.ask(_instructions(rules, decision), facts, NOTE_SCHEMA)
    note_type = draft.get("type", "")
    if note_type not in decision["allowed"]:
        return {"status": "refused", "reason": f"the type {note_type!r} is outside what the rules allow"}

    kept, cut = [], []
    for sentence in draft.get("sentences", []):
        unknown = [s for s in sentence.get("sources", []) if s not in facts]
        if unknown or not sentence.get("sources"):
            cut.append({"text": sentence.get("text", ""), "reason": f"cites no existing source ({unknown})"})
            continue
        verdict = _supported(checker, sentence, facts)
        (kept if verdict.get("supported") else cut).append(
            sentence
            if verdict.get("supported")
            else {"text": sentence["text"], "reason": verdict.get("reason", "")}
        )
    if not kept:
        return {"status": "nothing supported", "type": note_type, "cut": cut}

    text = " ".join(s["text"].strip() for s in kept)
    problems = fixed_checks(text, note_type, rules, known_names)
    if (
        project_root is not None
        and not problems
        and not towncrier_accepts(project_root, rules, issue_number, note_type, text)
    ):
        problems.append("the project's note tool did not accept the note")
    return {
        "status": "drafted" if not problems else "failed checks",
        "type": note_type,
        "type_reason": draft.get("type_reason", ""),
        "text": text,
        "sources": sorted({s for sentence in kept for s in sentence["sources"]}),
        "cut": cut,
        "problems": problems,
        "file": rules.filename.format(issue=issue_number, type=note_type),
        "path": rules.folder + rules.filename.format(issue=issue_number, type=note_type),  # where it goes
    }


def check_existing_note(
    checker: Model,
    note: dict[str, str],
    text: str,
    facts: dict[str, Any],
    rules: NotesRules,
    *,
    kinds: set[str],
    known_names: set[str],
) -> dict[str, Any]:
    """Step 8.6: the three questions about a note the pull request already adds."""
    decision = type_by_rule(kinds, facts["interface"], rules)
    problems = fixed_checks(text, note["type"], rules, known_names)
    if decision["forced_type"] and note["type"] != decision["forced_type"]:
        problems.append(f"the type should be {decision['forced_type']!r}: {decision['reason']}")
    verdict = checker.ask(
        "Does this release note say what the facts show the change does, without claiming anything they do not?",
        {"note": text, "facts": facts},
        CHECK_SCHEMA,
    )
    if not verdict.get("supported"):
        problems.append(f"the note does not match the change: {verdict.get('reason', '')}")
    return {"status": "fine" if not problems else "problems", "file": note["path"], "problems": problems}
