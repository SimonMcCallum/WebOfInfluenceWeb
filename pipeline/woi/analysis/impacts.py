"""Extract who-wins/who-loses from a policy document into policy_impacts.

Input: a Regulatory Impact Statement PDF (or any policy document) linked to a
policy_items row. Output: one row per affected stakeholder group or named
organisation, with direction (-2..+2), any official dollar estimate, the
officials' own words as evidence, and review_status 'unreviewed'. Nothing
from here feeds a published score until a person confirms it in /review.

The model is told to report what the document says, not to judge the policy:
an RIS usually states who bears costs and who gets benefits; when it doesn't,
the model must say "not stated" rather than infer.

Backends (WOI_LLM env var):
  anthropic            Claude API, PDF sent natively (tables and layout kept).
                       Model WOI_LLM_MODEL, default claude-opus-5-5.
  ollama[:model]       local Ollama at WOI_OLLAMA_URL (default
                       http://127.0.0.1:11434), PDF text via pdftotext.
                       Free and private; slower and less reliable.
Both use the same JSON schema, so results are interchangeable.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import requests
import yaml

from .. import config
from ..db import transaction

GROUPS_FILE = Path(__file__).with_name("stakeholders.yaml")


def stakeholder_codes() -> list[dict]:
    return yaml.safe_load(GROUPS_FILE.read_text())["groups"]


def impact_schema(codes: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["summary", "decision", "impacts", "named_beneficiaries"],
        "properties": {
            "summary": {"type": "string", "description": "2-3 sentences: what the proposal does"},
            "decision": {"type": "string", "description": "The preferred/recommended option, as stated"},
            "impacts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["group", "direction", "confidence", "rationale", "evidence_quote", "annual_nzd", "nzd_basis"],
                    "properties": {
                        "group": {"type": "string", "enum": codes},
                        "direction": {"type": "integer", "enum": [-2, -1, 0, 1, 2]},
                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                        "rationale": {"type": "string"},
                        "evidence_quote": {"type": "string", "description": "verbatim from the document"},
                        "annual_nzd": {"type": ["number", "null"], "description": "official annual $ estimate if the document gives one, else null"},
                        "nzd_basis": {"type": ["string", "null"]},
                    },
                },
            },
            "named_beneficiaries": {
                "type": "array",
                "description": "Specific companies or organisations the document names as gaining or losing",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "direction", "evidence_quote"],
                    "properties": {
                        "name": {"type": "string"},
                        "direction": {"type": "integer", "enum": [-2, -1, 0, 1, 2]},
                        "evidence_quote": {"type": "string"},
                    },
                },
            },
        },
    }


def system_prompt(groups: list[dict]) -> str:
    lines = "\n".join(f"- {g['code']}: {g['name']} ({g['kind']})" for g in groups)
    return f"""You extract the distributional effects of New Zealand government policy proposals from official documents (Regulatory Impact Statements, Cabinet papers, Bills' explanatory notes) for a public research database.

Report what the document itself says about who gains and who bears costs under the recommended option. Rules:
- Only list a group when the document gives a basis for it. Quote the sentence(s) verbatim in evidence_quote.
- direction: +2 large benefit, +1 benefit, 0 mixed/negligible, -1 cost, -2 large cost — relative to the status quo, for that group.
- confidence: high = the document states the effect explicitly (ideally quantified); medium = clearly implied by the mechanism described; low = plausible reading of an indirect effect.
- annual_nzd only when the document gives a dollar figure for that group; never estimate one yourself.
- Use taxpayers_general for fiscal cost/saving to the Crown. Use future_generations only for effects the document frames as long-term (climate, debt, environment).
- named_beneficiaries: specific firms or organisations the document names (e.g. a company receiving an exemption).
- Do not judge whether the policy is good. If the document is silent on distribution, return an empty impacts list.

Stakeholder group codes:
{lines}"""


def _pdf_text(path: Path) -> str:
    out = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=120)
    return out.stdout


def _call_anthropic(path: Path, title: str, groups: list[dict], schema: dict) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    data = base64.standard_b64encode(path.read_bytes()).decode()
    response = client.beta.messages.create(
        model=os.environ.get("WOI_LLM_MODEL", "claude-opus-5-5"),
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": schema}},
        system=[{"type": "text", "text": system_prompt(groups), "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}},
            {"type": "text", "text": f"Document: {title}\nExtract the distributional effects."},
        ]}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"model declined: {response.stop_details}")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("output truncated (max_tokens)")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def _call_ollama(path: Path, title: str, groups: list[dict], schema: dict, model: str) -> dict:
    text = _pdf_text(path)
    url = os.environ.get("WOI_OLLAMA_URL", "http://127.0.0.1:11434")
    r = requests.post(f"{url}/api/chat", json={
        "model": model, "stream": False, "format": schema,
        "options": {"num_ctx": 65536, "temperature": 0},
        "messages": [{"role": "system", "content": system_prompt(groups)},
                     {"role": "user", "content": f"Document: {title}\n\n{text}\n\nExtract the distributional effects."}],
    }, timeout=3600)
    r.raise_for_status()
    return json.loads(r.json()["message"]["content"])


def extract(path: Path, title: str) -> tuple[dict, str]:
    groups = stakeholder_codes()
    schema = impact_schema([g["code"] for g in groups])
    backend = os.environ.get("WOI_LLM", "ollama:gemma4:e4b")
    if backend == "anthropic":
        return _call_anthropic(path, title, groups, schema), f"llm:{os.environ.get('WOI_LLM_MODEL', 'claude-opus-5-5')}"
    model = backend.split(":", 1)[1] if ":" in backend else "gemma4:e4b"
    return _call_ollama(path, title, groups, schema, model), f"llm:ollama/{model}"


def run(limit: int = 10, policy_id: int | None = None) -> None:
    """Extract impacts for policy items whose document has no impacts yet."""
    from ..resolve import Resolver

    with transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, code FROM stakeholder_groups")
            group_ids = {r["code"]: r["id"] for r in cur.fetchall()}
            cur.execute(
                f"""SELECT p.id, p.title, s.archive_path FROM policy_items p
                    JOIN source_documents s ON s.id = p.source_document_id
                    WHERE s.content_type = 'application/pdf'
                      AND {'p.id = %s' if policy_id else 'NOT EXISTS (SELECT 1 FROM policy_impacts i WHERE i.policy_id = p.id)'}
                    ORDER BY p.decided_date DESC LIMIT %s""",
                (policy_id, limit) if policy_id else (limit,),
            )
            todo = cur.fetchall()
    print(f"{len(todo)} policy document(s) to assess")
    for p in todo:
        path = config.DATA_DIR / p["archive_path"]
        try:
            result, assessed_by = extract(path, p["title"])
        except Exception as e:  # keep going; one bad PDF shouldn't stop a batch
            print(f"  !! #{p['id']} {p['title'][:60]}: {e}")
            continue
        with transaction() as conn:
            res = Resolver(conn)
            with conn.cursor() as cur:
                cur.execute("DELETE FROM policy_impacts WHERE policy_id=%s AND review_status='unreviewed'", (p["id"],))
                cur.execute("UPDATE policy_items SET summary=COALESCE(summary,%s) WHERE id=%s", (result["summary"], p["id"]))
                for i in result["impacts"]:
                    cur.execute(
                        """INSERT INTO policy_impacts (policy_id, stakeholder_group_id, direction, magnitude_nzd,
                               magnitude_basis, confidence, rationale, evidence_quote, assessed_by)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (p["id"], group_ids.get(i["group"]), i["direction"], i["annual_nzd"], i["nzd_basis"],
                         i["confidence"], i["rationale"], i["evidence_quote"], assessed_by),
                    )
                for b in result["named_beneficiaries"]:
                    oid = res.organization(b["name"], context=f"policy #{p['id']} {p['title'][:80]}")
                    cur.execute(
                        """INSERT INTO policy_impacts (policy_id, organization_id, direction, confidence, rationale,
                               evidence_quote, assessed_by) VALUES (%s,%s,%s,'high',%s,%s,%s)""",
                        (p["id"], oid, b["direction"], f"Named in document: {b['name']}", b["evidence_quote"], assessed_by),
                    )
                res.review("impact", "policy_items", p["id"], f"Check extracted impacts: {p['title'][:200]}",
                           {"summary": result["summary"], "decision": result["decision"],
                            "n_impacts": len(result["impacts"]), "assessed_by": assessed_by},
                           {"action": "confirm_impacts", "policy_id": p["id"]}, 4)
        print(f"  #{p['id']} {len(result['impacts'])} impacts, {len(result['named_beneficiaries'])} named  {p['title'][:70]}")
