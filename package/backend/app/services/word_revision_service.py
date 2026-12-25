"""Word single-draft workflow. Analyse an immutable snapshot, publish the result once."""
import asyncio
import re
import time
import uuid
from dataclasses import replace
from datetime import datetime

from app.services.paragraph_revision import HAN, apply_edits, revise
from app.services.revision_context import ContextReview, rewrite
from app.services.revision_guard import validate_paragraph
from app.services.revision_review import SentencePlan, review
from app.services.word_locks import session_lock

MODE = "cnki_rewrite"
REFERENCES = re.compile(r"^(?:(?:第?[一二三四五六七八九十\d]+[章、.])?参考文献|references|bibliography)[：:]?$", re.I)
END_REFERENCES = re.compile(r"^(?:附录|致谢|后记|appendix|acknowledg)", re.I)
SKIP_TEXT = re.compile(r"^(?:[图表]\s*\d|(?:figure|table)\s*\d|\[\d+\]\s*|目录$|目次$)", re.I)
SKIP_STYLE = re.compile(r"^(?:toc|bibliography|caption|quote|intense quote|目录|引文|题注|参考文献)", re.I)
EDITION = r"([一二三四五六七八九十\d]+年级)(上册|下册)"
BOOK = re.compile(EDITION + r"\s*《([^》\n]{1,60})》")
BOOK_FIRST = re.compile(r"《([^》\n]{1,60})》(?:系|是|属于|选自|出自|为)[^，。；\n]{0,15}?" + EDITION)


def _scope(paragraphs, *, original=False):
    references = False
    for p in paragraphs:
        field = "original_text" if original else "current_text"
        text = "".join(s[field] for s in p["sentences"]).strip()
        compact = re.sub(r"\s+", "", text)
        if REFERENCES.fullmatch(compact):
            references = True
        elif END_REFERENCES.match(compact):
            references = False
        excluded = references or p.get("complex_content") or SKIP_STYLE.match(p["style"]) or SKIP_TEXT.match(text)
        yield p, text, bool(excluded)


def describe_legacy_scope(session):
    """Old whole-document runs have no scope markers. Don't guess partial scopes."""
    if (session.get("processing_mode") != MODE or session.get("status") != "completed"
            or session.get("scope_recorded") or session.get("forked_from") or session.get("imported_from")):
        return
    included = [s for p, _, excluded in _scope(session["paragraphs"], original=True)
                if not excluded for s in p["sentences"] if HAN.search(s["original_text"])]
    if len(included) == session.get("total_to_process"):
        for s in included:
            s["rewrite_scope"] = "legacy"
        session["scope_recorded"] = "legacy"


def prepare(session, selected=None):
    """Mark the scan scope, not suspected AI text. All choices stay empty."""
    session["regenerate_mode"] = "explicit"
    stats = {"changed": 0, "edits": 0, "excluded": 0, "unsafe": 0,
             "model_failed": 0, "reviewed": 0, "reverted": 0, "notes": 0, "concurrent": 0,
             "ignored_vetoes": 0, "alternatives": 0}
    total = 0
    editions = {}
    session["scope_recorded"] = "full" if selected is None else "partial"
    for p, text, excluded in _scope(session["paragraphs"]):
        if text and excluded:
            stats["excluded"] += 1
        if not excluded:
            for grade, edition, title in BOOK.findall(text):
                editions.setdefault((grade, title), set()).add(edition)
            for title, grade, edition in BOOK_FIRST.findall(text):
                editions.setdefault((grade, title), set()).add(edition)
        for s in p["sentences"]:
            # Do not copy the parent version's automatic revision history into this draft.
            s.pop("rewrite", None)
            s.pop("review", None)
            s.pop("rewrite_scope", None)
            s.pop("scope_before", None)
            s.pop("regenerate", None)
            s.pop("manual_skipped", None)
            s.update(suggestions=[], selected_suggestion_id=None, reason=None,
                     needs_mod=bool(s.get("is_applied")))
            if (not excluded and (selected is None or s["id"] in selected)
                    and HAN.search(s["current_text"])):
                s["regenerate"] = True
                s["rewrite_scope"] = "pending"
                if s["current_text"] != s["original_text"]:
                    s["scope_before"] = s["current_text"]
                total += 1
    stats["edition_conflicts"] = [f"{grade}《{title}》" for (grade, title), values in editions.items()
                                  if len(values) > 1][:10]
    session.update(total_to_process=total, need_mod_count=session["modified_count"],
                   current_position=0, rewrite_summary=stats, current_stage="rewriting" if total else "completed")
    return total


def _local_plan(paragraphs, protected, *, notes_only=False):
    """Number eligible rule edits in source order before any model request."""
    plans, number = [], 0
    for p in paragraphs:
        if not any(s.get("regenerate") for s in p["sentences"]):
            continue
        context = "".join(s["current_text"] for s in p["sentences"])
        try:
            edits = [] if notes_only else revise(context, protected=protected, word_layout=True)[1]
        except ValueError:
            plans.append((p, None))
            continue
        rows, offset, cursor = [], 0, 0
        for s in p["sentences"]:
            text = s["current_text"]
            end = offset + len(text)
            changes = {}
            while cursor < len(edits) and edits[cursor].start < end:
                e = edits[cursor]
                if not offset <= e.start < e.end <= end:
                    raise ValueError("本地改写跨越了句段边界")
                if s.get("regenerate"):
                    number += 1
                    changes[number] = replace(e, start=e.start - offset, end=e.end - offset)
                cursor += 1
            if s.get("regenerate"):
                rows.append(SentencePlan(s["id"], text, changes))
            offset = end
        plans.append((p, rows))
    return plans


def _safe_subset(paragraph, rows, reverted, protected):
    """Even a subset can form a new protected token at a replacement boundary."""
    if not any(key in reverted for row in rows for key in row.edits):
        return True
    by_id = {row.sentence_id: row for row in rows}
    offset, kept = 0, []
    for s in paragraph["sentences"]:
        row = by_id.get(s["id"])
        if row:
            kept.extend(replace(e, start=e.start + offset, end=e.end + offset)
                        for key, e in row.edits.items() if key not in reverted)
        offset += len(s["current_text"])
    source = "".join(s["current_text"] for s in paragraph["sentences"])
    try:
        _, checked = revise(source, style=False, protected=protected, word_layout=True, extra=kept)
    except ValueError:
        return False
    return checked == kept


def _alternative(paragraph, sentence, row, reverted, protected):
    """Propose only substitutions at vetoed positions, relative to the committed text."""
    changes, delta = [], 0
    for key, edit in row.edits.items():
        if key not in reverted:
            delta += len(edit.after) - len(edit.before)
        elif alt := reverted[key].get("alternative"):
            changes.append(replace(edit, start=edit.start + delta, end=edit.end + delta, after=alt))
    if not changes:
        return None
    text = sentence["current_text"]
    try:
        candidate = apply_edits(text, changes)
        if candidate == text or candidate == sentence["original_text"]:
            return None
        # Check the final paragraph as well, including protected terms across sentence boundaries.
        validate_paragraph(paragraph, [SentencePlan(sentence["id"], text, {})],
                           {sentence["id"]: candidate}, protected)
    except ValueError:
        return None
    return {"text": candidate, "steps": [
        {"start": e.start, "text": e.before, "replacement": e.after} for e in reversed(changes)]}


def _publish_sentence(s, changes, at, origin="local"):
    before = s["current_text"]
    after = apply_edits(before, changes)
    # The export path replays fragment_edits chronologically. Apply the rightmost
    # replacement first so no earlier run position is invalidated.
    steps = [{"start": e.start, "text": e.before, "replacement": e.after} for e in reversed(changes)]
    if before == after:
        return
    if before == s["original_text"]:
        s["fragment_edits"] = []
    if "fragment_edits" in s:
        s["fragment_edits"].extend(steps)
    edits = [{"start": e.start, "before": e.before, "after": e.after, "reason": e.reason}
             for e in changes]
    # The initial automatic history and the text share the atomic session.json write.
    # Future manual edits are still appended to the ordinary history log.
    s["rewrite"] = {"id": uuid.uuid4().hex[:12], "sentence_id": s["id"], "method": MODE,
                    "before": before, "after": after, "at": at, "edits": edits, "origin": origin}
    s.update(current_text=after, needs_mod=True, is_applied=after != s["original_text"],
             reason="、".join(dict.fromkeys(e.reason for e in changes)))


def _commit(sid, plans, stats, result):
    from app.services.word_opt_service import get_session, save_session
    with session_lock(sid):
        session = get_session(sid)
        if not session or session.get("pending_link") or session.get("status") != "processing":
            return
        if session.get("locked"):
            session.update(status="failed", current_stage="failed", error_message="已定稿，解除锁定后可重试")
            save_session(session)
            return
        now = datetime.utcnow().isoformat()
        context = isinstance(result, ContextReview)
        if result is not None:
            stats["model_failed"] = result.failed_batches
        if context:
            stats.update(ai_changed=0, local_changed=0, rejected=0, skipped=len(result.skipped))
        for source, rows in plans:
            p = session["paragraphs"][source["index"]]
            state = "checked"
            # Do not publish even a note from a stale paragraph snapshot.
            if p["sentences"] != source["sentences"]:
                stats["concurrent"] += 1
                state = "concurrent"
                rows = []
            elif rows is None:
                stats["unsafe"] += 1
                state = "unsafe"
                rows = []
            rejected = context and bool(rows) and source["id"] in result.rejected
            if rejected:
                stats["rejected"] += 1
            reviewed = result is not None and _safe_subset(
                source, rows, result.reverted, session.get("protected_terms", []))
            by_id = {row.sentence_id: row for row in rows}
            for s in p["sentences"]:
                if s.pop("regenerate", None) or s.get("rewrite_scope") == "pending":
                    s["rewrite_scope"] = state
                row = by_id.get(s["id"])
                if not row:
                    continue
                checked = reviewed and row.sentence_id in result.checked
                # Review can only subtract from the list of automatically published edits.
                # Context editing has its own validated decision for each sentence.
                changes = [e for key, e in row.edits.items() if not checked or key not in result.reverted]
                origin = "local"
                if rejected:
                    changes = []
                elif context and checked:
                    decision = result.changes[row.sentence_id]
                    if decision != changes:
                        changes, origin = decision, "ai"
                if changes:
                    _publish_sentence(s, changes, now, origin)
                    stats["changed"] += 1
                    stats["edits"] += len(changes)
                    if context:
                        stats[origin + "_changed"] += 1
                if checked or rejected:
                    stats["reviewed"] += int(checked)
                    stats["ignored_vetoes"] += result.ignored.get(row.sentence_id, 0)
                    reverted = [{"id": key, "start": e.start, "before": e.before, "after": e.after,
                                 **{k: result.reverted[key][k] for k in ("kind", "reason", "evidence")}}
                                for key, e in row.edits.items() if key in result.reverted]
                    note = result.notes.get(row.sentence_id)
                    if reverted or note:
                        s["review"] = {"text": s["current_text"], "reverted": reverted, "note": note}
                        stats["reverted"] += len(reverted)
                        stats["notes"] += int(bool(note))
            if reviewed and not context:
                # Every retained edit in this paragraph must already be in place.
                for s in p["sentences"]:
                    if not s.get("review", {}).get("reverted"):
                        continue
                    candidate = _alternative(p, s, by_id[s["id"]], result.reverted,
                                             session.get("protected_terms", []))
                    if candidate:
                        s["review"]["alternative"] = candidate
                        stats["alternatives"] += 1
        sentences = [s for p in session["paragraphs"] for s in p["sentences"]]
        session.update(status="completed", current_stage="completed", progress=100.0,
                       current_position=session["total_to_process"], completed_at=now,
                       modified_count=sum(bool(s["is_applied"]) for s in sentences),
                       need_mod_count=sum(bool(s["needs_mod"]) for s in sentences),
                       error_message=None, rewrite_summary=stats)
        if stats["changed"] or stats["reverted"] or stats["notes"]:
            session.update(updated_at=now, revision=session.get("revision", 0) + 1)
        save_session(session)


def _progress(sid, position, publish):
    from app.services.word_opt_service import get_session, save_session
    with session_lock(sid):
        current = get_session(sid)
        if not current or current.get("status") != "processing" or current.get("pending_link"):
            return False
        if current.get("locked"):
            current.update(status="failed", current_stage="failed", error_message="已定稿，解除锁定后可重试")
            save_session(current)
            return False
        if not publish:
            return True
        stage = "context_rewriting" if current.get("ai_rewrite") else "reviewing"
        current.update(current_stage=stage, current_position=position,
                       progress=round(10 + 85 * position / max(current["total_to_process"], 1), 1))
        save_session(current)
        return True


def fail(sid):
    from app.services.word_opt_service import get_session, save_session
    with session_lock(sid):
        session = get_session(sid)
        if session and session.get("status") == "processing":
            session.update(status="failed", current_stage="failed", error_message="改写未完成，已保留原文，可重试")
            save_session(session)


async def process(session):
    sid = session["session_id"]
    if session.get("locked"):
        fail(sid)
        return
    stats = {"reviewed": 0, "reverted": 0, "notes": 0, "ignored_vetoes": 0,
             "alternatives": 0, **session["rewrite_summary"]}
    notes_only = bool(session.get("notes_only"))
    plans = await asyncio.to_thread(_local_plan, session["paragraphs"], session.get("protected_terms", []),
                                    notes_only=notes_only)
    result = None
    if session.get("ai_review") is True or session.get("ai_rewrite") is True:
        last_save = 0

        async def still_processing(position):
            nonlocal last_save
            now = time.monotonic()
            publish = not position or now - last_save >= 3
            if publish:
                last_save = now
            return await asyncio.to_thread(_progress, sid, position, publish)

        if session.get("ai_review") is True:
            result = await review(plans, still_processing, notes_only=notes_only)
        else:
            result = await rewrite(plans, session.get("protected_terms", []), still_processing)
        if result is None:
            return
    await asyncio.to_thread(_commit, sid, plans, stats, result)
