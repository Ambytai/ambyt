#!/usr/bin/env python3
"""Ambyt landscape validator — lint a written ambyt_landscape.json against
the skill's determinism rules.

Reads the written artifact (`ambyt_landscape.json`) AND ground truth
(`ambyt_state.json`) from the shared state directory (AMBYT_STATE_DIR,
default ~/.ambyt/), then checks every landscape rule mechanically, so the
agent doesn't rely on remembering to apply them by hand. SKILL.md points here
as the executable spec. The landscape is channel-keyed; every per-channel rule
runs within each `channels.<id>` section.

Checks:
  * shape — version is 2 or 3; `channels` is an object (empty is legal); each
    channel has summary / urgent_signals / active_themes / entities_to_watch,
    plus notable_signals in v3.
  * referential integrity — every id / signal_id referenced exists in state,
    the referenced signal's `channel` matches the section key, and it is not a
    retired (`status="superseded"`) signal (retired signals are dropped, not
    referenced). Mandatory-deadline urgents, coming-up entries and update
    entries can also reference archived signals.
  * theme exclusivity — each signal_id appears in ≤1 active_themes entry per
    channel.
  * active_themes order — matches the composite sort key (max importance desc,
    then signal_ids count desc, then max updated_seq desc).
  * entities_to_watch — each entity appears in ≥2 of the channel's signals,
    verbatim from `entity_tags`, and is not a theme subject (by title or
    member-tag dominance); listed signal_ids actually carry the entity; and
    the set is complete: every qualifying entity is listed.
  * urgent_signals — at most 5 ordinary entries per channel (deadline-forced
    entries do not count toward the cap); sorted importance desc / updated_seq
    desc; every referenced signal is handling=urgent, except one forced in by
    the mandatory-deadline rule; no undated urgent older than the age limit;
    no urgent dated more than 14 days out (that one belongs on coming_up).
  * coming_up (v3) — recomputed with assemble's own rule and compared: each
    entry is an active, urgent-rated, same-channel signal (state, or the
    archive by deadline) dated more than 14 days out and not handled; entries
    are nearest first; at most 8, with `coming_up_more` counting the rest;
    the list is complete; an acknowledged item carries `"ack": "acknowledged"`
    and stays until its final 3 days unless it is an ordinary urgent;
    and no id is on both coming_up and urgent_signals.
  * updated_since_seen (v3) — at most 5 entries with the signal's id, title,
    and update note, newest note first with ties by descending id. Its
    overflow count is a non-negative integer and requires a non-empty list.
  * mandatory deadlines (v3) — every deadline inside the mandatory band, found
    with the radar's own loader, is listed in its channel's urgent_signals.
  * notable_signals (v3) — brief-only, and never also an urgent.
  * ack state (v3) — a `handled` or `expired` signal must not appear in
    urgent_signals / notable_signals; the optional `ack` value is allowlisted
    per surface, and the `via` deadline-lane marker only on urgent_signals.
  * top-level — `as_of` is ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`; `updated_through_seq`
    equals max(updated_seq) over all signals in state.
  * cross_channel (if present) — linked_events reference real IDs spanning ≥2
    distinct channels.

Stdlib only.

Output:
    stdout: `OK` when the landscape is clean, otherwise one `- <violation>`
            line per problem.
    stderr: hard errors (missing/corrupt files). Exits non-zero on any
            violation or hard error; exit 0 only on `OK`.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ack import effective_statuses, load_ack_store
from assemble import coming_up_records, coming_up_section, mandatory_deadline_records, ordinary_urgent_ids
from triage import (
    _deadline_radar,
    _load_archive,
    _parse_deadline_instant,
    deadline_beyond_mandatory_band,
    deadline_more_than,
    deadline_remaining,
    entities_to_watch,
    load_live_deadline_archive,
    urgent_aged_out,
)
from params import (
    ACK_FINAL_NAG_DAYS, COMING_UP_CAP, MANDATORY_URGENT_DAYS,
    RADAR_HORIZON_DAYS, UPDATED_SINCE_SEEN_CAP, URGENT_CAP, URGENT_MAX_AGE_DAYS,
)

# Per-surface allowlists for the v3 optional annotation fields. `acknowledged`
# is the only ack value that ever reaches a written surface: `open` carries no
# marker, and `handled`/`expired` are suppressed out of these lists entirely.
ALLOWED_ACK = {
    "urgent_signals": {"acknowledged"},
    "notable_signals": {"acknowledged"},
    "coming_up": {"acknowledged"},
}
# The deadline-lane marker. Only the urgent surface carries it, and only the
# mandatory-deadline rule sets it.
ALLOWED_VIA = {"deadline"}
SUPPRESSED_ACK = {"handled", "expired"}

# Both files live in the shared state directory (AMBYT_STATE_DIR, else
# ~/.ambyt), the same one sync.py/triage.py resolve — so the validator lints
# the landscape the skill actually wrote, regardless of cwd.
STATE_DIR = Path(os.environ.get("AMBYT_STATE_DIR") or (Path.home() / ".ambyt")).expanduser()
STATE_PATH = STATE_DIR / "ambyt_state.json"
LANDSCAPE_PATH = STATE_DIR / "ambyt_landscape.json"
AS_OF_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


def _load(path: Path) -> dict:
    if not path.exists():
        _die(f"{path} not found")
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        _die(f"could not read {path}: {e}")


def _as_float(v: object) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def _is_active(s: dict) -> bool:
    """A retired (superseded) signal must not appear in the landscape."""
    return s.get("status", "active") == "active"


def _parse_as_of(as_of: object) -> datetime:
    """Return the landscape's own synthesis time, falling back to the wall clock."""
    if isinstance(as_of, str) and as_of.strip():
        try:
            parsed = datetime.fromisoformat(as_of.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _theme_key(signal_ids: list[str], by_id: dict[str, dict]) -> tuple[float, int, int]:
    members = [by_id[sid] for sid in signal_ids if sid in by_id]
    max_imp = max((_as_float(s.get("importance")) for s in members), default=0.0)
    max_seq = max((s.get("updated_seq", 0) for s in members), default=0)
    return (max_imp, len(signal_ids), max_seq)


def _archived_urgents(landscape: dict, by_id: dict[str, dict], radar_archive: list[dict]) -> dict[str, dict]:
    """The archived records behind urgent entries that are not in state.

    An archived urgent appears through the mandatory-deadline rule, so the
    radar's own records cover every case the finish step produces. For an
    urgent id found in neither state nor the radar, the whole archive is read,
    and the checks below judge the record found there as before. Both
    paths use triage.py's loader rules: the newest `archived_at` wins, and on a
    tie the later line does.
    """
    wanted: set[str] = set()
    for section in (landscape.get("channels") or {}).values():
        if not isinstance(section, dict):
            continue
        for item in section.get("urgent_signals") or []:
            sid = item.get("id") if isinstance(item, dict) else None
            if isinstance(sid, str) and sid not in by_id:
                wanted.add(sid)
    if not wanted:
        return {}
    found = {s["id"]: s for s in radar_archive if s.get("id") in wanted}
    if wanted - set(found):
        archived, _skipped = _load_archive()
        found.update({s["id"]: s for s in archived if s.get("id") in wanted - set(found)})
    return found


def validate(landscape: dict, state: dict) -> list[str]:
    """Return a list of violation strings (empty == clean)."""
    v: list[str] = []
    signals = state.get("signals", [])
    by_id = {s.get("id"): s for s in signals if s.get("id")}

    # --- top-level ---
    version = landscape.get("version")
    if version not in (2, 3):
        v.append(f"version is {version!r}, expected 2 or 3")

    as_of = landscape.get("as_of")
    if not isinstance(as_of, str) or not AS_OF_RE.match(as_of):
        v.append(f"as_of {as_of!r} is not ISO-8601 YYYY-MM-DDTHH:MM:SSZ")

    state_max_seq = max((s.get("updated_seq", 0) for s in signals), default=0)
    uts = landscape.get("updated_through_seq")
    if uts != state_max_seq:
        v.append(
            f"updated_through_seq is {uts!r}, expected {state_max_seq} "
            "(max updated_seq in state)"
        )

    channels = landscape.get("channels")
    if not isinstance(channels, dict):
        v.append("channels is missing or not an object")
        return v
    # An EMPTY channels object is legal, not a violation: once the emptiness
    # filter stopped resurrecting dead channels, "nothing to say" became a
    # reachable end state (every channel emptied, or a cold start with no
    # signals). Rejecting it left the pipeline unable to complete that
    # transition at all.

    # Every time-dependent check below is anchored to the landscape's own
    # `as_of`, not to the wall clock. Finish evaluates the deadline band once,
    # writes the file, and validate runs seconds later — across UTC midnight
    # those are different days, and the validator would reject a file that was
    # correct when it was written.
    anchor = _parse_as_of(as_of)
    # The written surfaces must already reflect suppression, so the validator
    # resolves ack state the same way the finish step did — one shared helper,
    # read-only. A missing or unreadable store simply means "no acks".
    ack_statuses: dict[str, str] = {}
    radar_archive: list[dict] = []
    if version == 3:
        # The same loader the finish step and `triage.py --deadlines` use —
        # archive files chosen by deadline, not by archive month — so producer
        # and validator cannot disagree about what has expired or is due.
        # The same reader for the coming-up list: one archive read covers both.
        radar_archive, _skipped = load_live_deadline_archive(anchor, RADAR_HORIZON_DAYS)
        try:
            ack_statuses = effective_statuses(load_ack_store(STATE_DIR), signals, anchor, radar_archive)
        except ValueError:
            ack_statuses = {}
    archive_by_id = _archived_urgents(landscape, by_id, radar_archive) if version == 3 else {}
    for cid, section in channels.items():
        v.extend(_validate_channel(cid, section, by_id, archive_by_id, version == 3, ack_statuses, anchor))

    # --- mandatory deadlines (v3): every one the finish step must force in ---
    # The finish step forces each upcoming deadline in the mandatory band into
    # its channel's urgent_signals. Re-derive that set from the same radar and
    # the same loader, so a deadline cannot drop out of the landscape silently.
    if version == 3:
        radar = _deadline_radar(signals, radar_archive, anchor, RADAR_HORIZON_DAYS)
        for record in mandatory_deadline_records(radar, ack_statuses):
            sid = record["signal"].get("id")
            cid = record["signal"].get("channel")
            section = channels.get(cid)
            listed = {
                item.get("id") for item in (section.get("urgent_signals") or [])
                if isinstance(item, dict)
            } if isinstance(section, dict) else set()
            if sid not in listed:
                v.append(
                    f"[{cid}] urgent_signals is missing {sid!r}, a deadline due "
                    f"{record['deadline_date'].isoformat()} inside the mandatory band "
                    f"({MANDATORY_URGENT_DAYS} days); the finish step must list it"
                )

    # Validate coming-up entries and update notes against the same snapshots
    # the finish step sees. An in-window copy takes precedence.
    if version == 3:
        expected = coming_up_records(
            signals, radar_archive, anchor, ack_statuses, ordinary_urgent_ids(signals, ack_statuses, anchor)
        )
        lookup = {s.get("id"): s for s in radar_archive if s.get("id") not in by_id}
        lookup.update(by_id)
        for cid in sorted(set(expected) | {str(key) for key in channels}):
            section = channels.get(cid)
            v.extend(_validate_coming_up(
                cid, section if isinstance(section, dict) else None,
                expected.get(cid, []), lookup, ack_statuses, anchor,
            ))
            if isinstance(section, dict):
                v.extend(_validate_updated_since_seen(cid, section, lookup))

    if version == 3 and "delta" in landscape:
        delta = landscape["delta"]
        if not isinstance(delta, dict) or "since" not in delta or not isinstance(delta.get("channels"), dict):
            v.append("delta must be an object with since and channels")

    # --- cross_channel (optional) ---
    cc = landscape.get("cross_channel")
    if cc is not None:
        v.extend(_validate_cross_channel(cc, by_id))

    return v


def _validate_channel(
    cid: str,
    section: dict,
    by_id: dict[str, dict],
    archive_by_id: dict[str, dict],
    v3: bool,
    ack_statuses: dict[str, str] | None = None,
    anchor: datetime | None = None,
) -> list[str]:
    v: list[str] = []
    ack_statuses = ack_statuses or {}
    anchor_now = (anchor or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not isinstance(section, dict):
        return [f"[{cid}] section is not an object"]

    required = ("summary", "urgent_signals", "active_themes", "entities_to_watch")
    if v3:
        required += ("notable_signals",)
    for key in required:
        if key not in section:
            v.append(f"[{cid}] missing '{key}'")

    chan_signals = [s for s in by_id.values() if s.get("channel") == cid and _is_active(s)]

    def _ref_ok(sid: str, where: str, *, allow_archived_deadline: bool = False) -> bool:
        s = by_id.get(sid)
        if s is None and allow_archived_deadline:
            s = archive_by_id.get(sid)
        if s is None:
            v.append(f"[{cid}] {where} references unknown signal id {sid!r}")
            return False
        if s.get("channel") != cid:
            v.append(
                f"[{cid}] {where} references signal {sid!r} from another "
                f"channel ({s.get('channel')!r})"
            )
            return False
        if not _is_active(s):
            v.append(
                f"[{cid}] {where} references {s.get('status')!r} signal {sid!r} — "
                "retired (superseded) signals must be dropped from the landscape"
            )
            return False
        return True

    # --- active_themes: exclusivity + order ---
    themes = section.get("active_themes") or []
    seen_in_theme: dict[str, str] = {}
    keys: list[tuple[float, int, int]] = []
    theme_names: list[str] = []
    for t in themes:
        name = t.get("theme", "?")
        theme_names.append(name)
        sids = t.get("signal_ids") or []
        if v3 and "named_member_ids" not in t:
            v.append(f"[{cid}] theme {name!r} missing 'named_member_ids'")
        for sid in sids:
            _ref_ok(sid, f"theme {name!r}")
            if sid in seen_in_theme:
                v.append(
                    f"[{cid}] signal {sid!r} in two themes "
                    f"({seen_in_theme[sid]!r} and {name!r}) — themes must be exclusive"
                )
            else:
                seen_in_theme[sid] = name
        keys.append(_theme_key(sids, by_id))
    for i in range(len(keys) - 1):
        if keys[i] < keys[i + 1]:
            v.append(
                f"[{cid}] active_themes out of order: {theme_names[i]!r} "
                f"{keys[i]} should not precede {theme_names[i + 1]!r} {keys[i + 1]} "
                "(sort: max importance desc, count desc, max updated_seq desc)"
            )

    # --- entities_to_watch ---
    # This shared helper owns both title and member-tag subject exclusions.
    # Calling it here keeps validation identical to assemble and triage.
    expected_entities = {
        entry["entity"]: entry for entry in entities_to_watch(chan_signals, themes)
    }
    for e in section.get("entities_to_watch") or []:
        ent = e.get("entity", "")
        sids = e.get("signal_ids") or []
        for sid in sids:
            if _ref_ok(sid, f"entity {ent!r}"):
                tags = by_id[sid].get("entity_tags") or []
                if ent not in tags:
                    v.append(
                        f"[{cid}] entity {ent!r} not in entity_tags of its "
                        f"listed signal {sid!r}"
                    )
        if ent not in expected_entities:
            count = sum(1 for s in chan_signals if ent in (s.get("entity_tags") or []))
            if count < 2:
                v.append(
                    f"[{cid}] entity {ent!r} appears in {count} signal(s); rule "
                    "requires ≥2 in the channel"
                )
            else:
                v.append(
                    f"[{cid}] entity {ent!r} is a theme subject; "
                    "entities_to_watch excludes theme subjects"
                )

    # --- entities_to_watch: completeness — use triage.py's shared
    # helper so title and member-tag subject exclusions cannot drift.
    listed_entities = {e.get("entity", "") for e in section.get("entities_to_watch") or []}
    for ent, expected in expected_entities.items():
        if ent not in listed_entities:
            v.append(
                f"[{cid}] entity {ent!r} qualifies for entities_to_watch "
                f"({len(expected['signal_ids'])} signals, not a theme subject) but is missing "
                "— the set must be complete"
            )

    # --- urgent_signals: cap, sort, handling source ---
    urgent = section.get("urgent_signals") or []
    sort_keys: list[tuple[float, int]] = []
    ordinary = 0
    urgent_ids: set[str] = set()
    for u in urgent:
        sid = u.get("id", "?")
        urgent_ids.add(sid)
        archived = sid not in by_id and sid in archive_by_id
        if _ref_ok(sid, "urgent_signals", allow_archived_deadline=v3):
            s = by_id.get(sid) or archive_by_id.get(sid)
            deadline = _parse_deadline_instant(s.get("deadline_at"))
            # A brief signal may appear here only when its deadline is inside the
            # mandatory band.  This is the v3 exception to the v2 handling rule.
            # Same instant rule as the radar that forced it in.
            mandatory = v3 and deadline is not None and timedelta(0) <= deadline_remaining(deadline, anchor_now) <= timedelta(days=MANDATORY_URGENT_DAYS)
            if s.get("handling") != "urgent" and not mandatory:
                v.append(
                    f"[{cid}] urgent_signals includes {sid!r} whose handling is "
                    f"{s.get('handling')!r}, not 'urgent'"
                )
            if v3 and s.get("handling") == "urgent" and deadline_beyond_mandatory_band(s.get("deadline_at"), anchor_now):
                v.append(
                    f"[{cid}] urgent_signals includes {sid!r}, dated more than "
                    f"{MANDATORY_URGENT_DAYS} days out; it belongs on coming_up, "
                    "and an item is never on both lists"
                )
            if not mandatory:
                ordinary += 1
                if s.get("handling") == "urgent" and urgent_aged_out(s, anchor or datetime.now(timezone.utc)):
                    v.append(
                        f"[{cid}] urgent_signals includes {sid!r}, an undated urgent "
                        f"created more than {URGENT_MAX_AGE_DAYS} days ago; it has aged "
                        "out of the urgent list"
                    )
            sort_keys.append((_as_float(s.get("importance")), s.get("updated_seq", 0)))
    if ordinary > URGENT_CAP:
        v.append(f"[{cid}] urgent_signals has {ordinary} ordinary entries; cap is {URGENT_CAP}")
    for i in range(len(sort_keys) - 1):
        if sort_keys[i] < sort_keys[i + 1]:
            v.append(
                f"[{cid}] urgent_signals out of order at position {i} "
                "(sort: importance desc, updated_seq desc)"
            )

    # --- notable_signals (v3): grounded, brief-only, and distinct from urgent ---
    if v3:
        for notable in section.get("notable_signals") or []:
            sid = notable.get("id", "?")
            if sid in urgent_ids:
                v.append(f"[{cid}] signal {sid!r} appears in both urgent_signals and notable_signals")
            if _ref_ok(sid, "notable_signals"):
                if by_id[sid].get("handling") != "brief":
                    v.append(f"[{cid}] notable_signals includes {sid!r} whose handling is not 'brief'")
        v.extend(_validate_ack_fields(cid, "notable_signals", section.get("notable_signals") or [], ack_statuses))
        v.extend(_validate_ack_fields(cid, "urgent_signals", urgent, ack_statuses))

    return v


def _validate_updated_since_seen(cid: str, section: dict, lookup: dict[str, dict]) -> list[str]:
    v: list[str] = []
    listed = section.get("updated_since_seen", [])
    if not isinstance(listed, list):
        return [f"[{cid}] updated_since_seen is not an array"]
    if len(listed) > UPDATED_SINCE_SEEN_CAP:
        v.append(f"[{cid}] updated_since_seen has {len(listed)} entries; cap is {UPDATED_SINCE_SEEN_CAP}")
    if "updated_since_seen_more" in section and not listed:
        v.append(f"[{cid}] updated_since_seen_more requires a non-empty updated_since_seen list")
    if listed or "updated_since_seen_more" in section:
        more = section.get("updated_since_seen_more")
        if type(more) is not int or more < 0:
            v.append(f"[{cid}] updated_since_seen_more is {more!r}, expected a whole number >= 0")

    order: list[tuple[int, str]] = []
    for item in listed:
        if not isinstance(item, dict):
            v.append(f"[{cid}] updated_since_seen has a non-object entry")
            continue
        if set(item) != {"id", "title", "note"}:
            v.append(f"[{cid}] updated_since_seen entries must have exactly the keys id, title and note")
            continue
        sid = item["id"]
        signal = lookup.get(sid) if isinstance(sid, str) else None
        if signal is None:
            v.append(f"[{cid}] updated_since_seen references unknown signal id {sid!r}")
            continue
        if signal.get("channel") != cid or not _is_active(signal):
            v.append(f"[{cid}] updated_since_seen references {sid!r}, expected an active signal from this channel")
        for key, source_key in (("title", "title"), ("note", "update_note")):
            expected_value = signal.get(source_key)
            if item[key] != expected_value:
                v.append(f"[{cid}] updated_since_seen entry {sid!r} has {key} {item[key]!r}, expected {expected_value!r}")
        note_seq = signal.get("update_note_seq")
        if not isinstance(note_seq, int) or not signal.get("update_note"):
            v.append(f"[{cid}] updated_since_seen references {sid!r}, which has no update note with a sequence")
        else:
            order.append((note_seq, sid))
    if order != sorted(order, reverse=True):
        v.append(f"[{cid}] updated_since_seen is out of order (sort: update_note_seq desc, id desc)")
    return v


def _validate_coming_up(
    cid: str,
    section: dict | None,
    expected: list[dict],
    lookup: dict[str, dict],
    ack_statuses: dict[str, str],
    anchor: datetime,
) -> list[str]:
    """Check one channel's coming_up list against the recomputed rule."""
    v: list[str] = []
    if section is None:
        if expected:
            v.append(
                f"[{cid}] channel is missing, but {len(expected)} item(s) qualify for its "
                "coming_up list; the finish step must write the channel"
            )
        return v
    listed = section.get("coming_up")
    if listed is None:
        listed = []
        if expected:
            v.append(f"[{cid}] missing 'coming_up' while {len(expected)} item(s) qualify")
    if not isinstance(listed, list):
        return [f"[{cid}] coming_up is not an array"]
    more = section.get("coming_up_more", 0)
    if not isinstance(more, int) or isinstance(more, bool) or more < 0:
        v.append(f"[{cid}] coming_up_more is {more!r}, expected a whole number >= 0")
        more = 0
    urgent_ids = {
        item.get("id") for item in section.get("urgent_signals") or [] if isinstance(item, dict)
    }
    expected_by_id = {record["signal"]["id"]: record for record in expected}
    listed_ids: list[str] = []
    for item in listed:
        if not isinstance(item, dict):
            v.append(f"[{cid}] coming_up has a non-object entry")
            continue
        sid = item.get("id", "?")
        listed_ids.append(sid)
        if sid in urgent_ids:
            v.append(
                f"[{cid}] signal {sid!r} appears in both urgent_signals and coming_up; "
                "an item is never on both lists"
            )
        if sid in expected_by_id:
            wanted_date = expected_by_id[sid]["deadline_date"].isoformat()
            if item.get("date") != wanted_date:
                v.append(f"[{cid}] coming_up entry {sid!r} has date {item.get('date')!r}, expected {wanted_date!r}")
            # The title is the line the brief renders, so it must be the source's.
            wanted_title = expected_by_id[sid]["signal"].get("title")
            if item.get("title") != wanted_title:
                v.append(f"[{cid}] coming_up entry {sid!r} has title {item.get('title')!r}, expected {wanted_title!r}")
            marked = item.get("ack") == "acknowledged"
            if (ack_statuses.get(sid) == "acknowledged") != marked:
                v.append(
                    f"[{cid}] coming_up entry {sid!r} "
                    + ("is marked acknowledged but is not" if marked else "is acknowledged but not marked")
                )
            continue
        signal = lookup.get(sid)
        if signal is None:
            v.append(f"[{cid}] coming_up references unknown signal id {sid!r}")
        elif signal.get("channel") != cid:
            v.append(f"[{cid}] coming_up references signal {sid!r} from another channel ({signal.get('channel')!r})")
        elif signal.get("status", "active") != "active":
            v.append(f"[{cid}] coming_up references {signal.get('status')!r} signal {sid!r}; retired signals are dropped")
        elif signal.get("handling") != "urgent":
            v.append(f"[{cid}] coming_up includes {sid!r} whose handling is {signal.get('handling')!r}, not 'urgent'")
        elif ack_statuses.get(sid) == "acknowledged" and not deadline_more_than(signal.get("deadline_at"), anchor, ACK_FINAL_NAG_DAYS):
            v.append(
                f"[{cid}] coming_up includes {sid!r}, an acknowledged item whose deadline {signal.get('deadline_at')!r} "
                f"is {ACK_FINAL_NAG_DAYS} days out or less; its final reminder belongs on the urgent list"
            )
        elif ack_statuses.get(sid) != "acknowledged" and not deadline_beyond_mandatory_band(signal.get("deadline_at"), anchor):
            v.append(
                f"[{cid}] coming_up includes {sid!r}, whose deadline {signal.get('deadline_at')!r} is not more "
                f"than {MANDATORY_URGENT_DAYS} days out; at that point it belongs on the urgent list"
            )
        elif ack_statuses.get(sid) not in ("handled", "expired"):
            v.append(f"[{cid}] coming_up includes {sid!r}, which does not qualify")
    v.extend(_validate_ack_fields(cid, "coming_up", [item for item in listed if isinstance(item, dict)], ack_statuses))
    if len(listed) > COMING_UP_CAP:
        v.append(f"[{cid}] coming_up has {len(listed)} entries; cap is {COMING_UP_CAP}")
    order = [expected_by_id[sid]["deadline_instant"] for sid in listed_ids if sid in expected_by_id]
    if order != sorted(order):
        v.append(f"[{cid}] coming_up is not nearest first")
    wanted_entries, wanted_more = coming_up_section(expected, ack_statuses)
    wanted_ids = [entry["id"] for entry in wanted_entries]
    missing = [sid for sid in wanted_ids if sid not in listed_ids]
    if missing:
        v.append(
            f"[{cid}] coming_up is missing {', '.join(repr(sid) for sid in missing)}; "
            f"the list must hold the {COMING_UP_CAP} nearest qualifying items"
        )
    elif listed_ids != wanted_ids and order == sorted(order) and set(listed_ids) <= set(expected_by_id):
        v.append(f"[{cid}] coming_up lists {listed_ids}, expected {wanted_ids}")
    if more != wanted_more:
        v.append(
            f"[{cid}] coming_up_more is {more}, expected {wanted_more} "
            f"({len(expected)} qualifying items, {COMING_UP_CAP} listed at most)"
        )
    return v


def _validate_ack_fields(cid: str, surface: str, entries: list[dict], ack_statuses: dict[str, str]) -> list[str]:
    """Check the v3 ack/via annotations and the suppression rule on one surface."""
    v: list[str] = []
    allowed = ALLOWED_ACK.get(surface, set())
    for entry in entries:
        sid = entry.get("id", "?")
        ack = entry.get("ack")
        if ack is not None and ack not in allowed:
            v.append(
                f"[{cid}] {surface} entry {sid!r} has ack {ack!r}; "
                f"allowed here: {sorted(allowed) or 'none'}"
            )
        via = entry.get("via")
        if via is not None and (surface != "urgent_signals" or via not in ALLOWED_VIA):
            v.append(
                f"[{cid}] {surface} entry {sid!r} has via {via!r}; "
                f"allowed: {sorted(ALLOWED_VIA)} on urgent_signals only"
            )
        effective = ack_statuses.get(sid)
        if effective in SUPPRESSED_ACK:
            v.append(
                f"[{cid}] {surface} includes {sid!r}, whose ack state is "
                f"{effective!r} — handled and expired signals must be suppressed "
                "from the action surfaces"
            )
    return v


def _validate_cross_channel(cc: dict, by_id: dict[str, dict]) -> list[str]:
    v: list[str] = []
    for ev in cc.get("linked_events") or []:
        sids = ev.get("signal_ids") or []
        chans = set()
        for sid in sids:
            s = by_id.get(sid)
            if s is None:
                v.append(f"[cross_channel] unknown signal id {sid!r}")
            elif not _is_active(s):
                v.append(
                    f"[cross_channel] links {s.get('status')!r} signal {sid!r} — "
                    "retired (superseded) signals must be dropped"
                )
            else:
                chans.add(s.get("channel"))
        if len(chans) < 2:
            v.append(
                f"[cross_channel] linked_event spans {len(chans)} distinct "
                "channel(s); a link needs ≥2"
            )
    return v


def main() -> None:
    landscape = _load(LANDSCAPE_PATH)
    state = _load(STATE_PATH)
    violations = validate(landscape, state)
    if not violations:
        print("OK")
        return
    for msg in violations:
        print(f"- {msg}")
    sys.exit(1)


if __name__ == "__main__":
    main()
