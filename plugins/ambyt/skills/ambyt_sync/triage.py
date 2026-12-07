#!/usr/bin/env python3
"""Ambyt triage index — compact one-line-per-signal view of ambyt_state.json.

Default mode: read `ambyt_state.json` and print one pipe-delimited line per
signal, sorted by `updated_seq` descending:

    seq:<N> | <id> | <handling> | <imp>/<nov> | <signal_type> | <channel> | <title> | <tags>

`--ids A,B,C` mode: dump full records (title, what_changed, why_it_matters,
scores, channel, tags) for the listed signal IDs. Used by the skill to back
up `urgent_signals` `why` lines without loading the whole state file.

Channel flags (for the multi-channel landscape — every signal has exactly one
channel, so the landscape is synthesized per channel):

    --channels        List the distinct channels in state, one per line, as
                      `<channel>\t<count>`, ordered by count desc then id asc.
                      Lets the skill enumerate channel keys deterministically.
                      Reflects the whole state, ignoring any --channel filter.
    --channel <id>    Restrict the triage index (or --by-channel grouping, and
                      the --entity-candidates / --urgent-top helpers) to one
                      channel. Unknown channel → empty output, exit 0.
    --by-channel      Group the triage index into `## <channel>` sections
                      (sections ordered by count desc then id asc; newest-first
                      within each).
    --since-seq <N>   Restrict the triage index to signals with
                      `updated_seq > N`. The diff-mode filter: pass the prior
                      landscape's `updated_through_seq` to see only what's new.
                      Composes with --channel / --by-channel.
    --retired-since <N>
                      List signals retired after sequence N from state and the
                      archive, with their recorded successor where present.
                      State wins over an archived copy of the same id; archived
                      lines end with `| archived`. Records archived before the
                      local archive existed are not available. Composes with
                      --channel to inspect a channel's retirements.

Debug views of the landscape rules. `assemble.py` calls the same logic as
library functions and builds every landscape field itself; nothing these
flags print is meant to be pasted into a landscape. Use them to check by
hand why a rule came out the way it did:

    --entity-candidates   Per channel, list entities qualifying for
                          `entities_to_watch` under the count rule (appear in
                          ≥2 signals in that channel), names taken verbatim
                          from `entity_tags`, with supporting signal IDs.
                          With `--channel <id> --themes <JSON>` also given,
                          instead emits the final `entities_to_watch` JSON
                          array for that one channel — the theme-subject
                          exclusion applied, the set complete (no top-N
                          cap) — exactly what the finish step computes.
        --themes <JSON>       The channel's draft themes as a JSON array of
                               `{theme, signal_ids}` objects. A legacy plain
                               title blob remains accepted for title matching,
                               but cannot apply member-based subject exclusion.
                               Only meaningful with --entity-candidates and
                               --channel; without --channel the final set is
                               undefined (entities_to_watch is per-channel).
    --urgent-top [N]      Per channel, list `handling=urgent` signals with the
                          deterministic sort applied (importance desc, ties by
                          updated_seq desc), capped at N (default 5), noting any
                          dropped beyond N. An urgent whose deadline is more
                          than 14 days away is left out: it belongs on the
                          landscape's coming-up list, not the urgent list.
    --theme-key A,B,C     Given a theme's signal IDs, print its composite sort
                          key — `max_importance`, `count`, `max_updated_seq` —
                          so themes can be ordered without hand-computing.
    --landscape-survivors Cross-reference the prior `ambyt_landscape.json`
                          against state, reporting which referenced IDs
                          survived, were retired, or were trimmed from the
                          rolling window.
    --archive             Read mode over the local archive (everything
                          sync.py has ever evicted from the rolling window —
                          see ambyt_archive/<YYYY-MM>.jsonl), instead of
                          ambyt_state.json. Reads every monthly file,
                          de-duplicates by signal `id` (keeping the entry with
                          the newest `archived_at`, since a retried sync can
                          append a duplicate), and prints one
                          `archived:<YYYY-MM-DD> | ...` line per signal,
                          sorted by `archived_at` descending then
                          `updated_seq` descending. Malformed lines are
                          skipped and counted; if any were skipped, a warning
                          is printed to stderr after the output (exit 0
                          regardless). Missing/empty archive dir -> empty
                          output, exit 0. Composes with --channel, plus these
                          archive-only value flags:
                            --entity <text>       Case-insensitive substring
                                                   match against entity_tags.
                            --signal-type <t>      Exact match on signal_type.
                            --since <YYYY-MM-DD>   Keep archived_at[:10] >= this.
                            --until <YYYY-MM-DD>   Keep archived_at[:10] <= this.
                          --entity/--signal-type/--since/--until are ignored
                          outside --archive mode.
    --deadlines           The deadline radar. Read mode over BOTH state and
                          the archive — the first triage mode to read both —
                          keyed on the explicit `deadline_at` field (never
                          `event_time`). Lists every **active** signal whose
                          `deadline_at` instant is at most 7 days past and
                          at most horizon days ahead, deduplicated by id
                          across the two sources (state wins), sorted by
                          deadline ascending. A deadline is passed the moment
                          its own instant (offset respected) is behind now; a
                          date-only deadline (or one at exactly midnight UTC)
                          passes at the end of that day at UTC-12. Each line is
                          `<when> | <origin> | <standard index line>`, where
                          `<when>` is `due in <n>d` / `due in <1d` /
                          `PASSED <1d ago` / `PASSED <n>d ago` (whole days,
                          rounded down) and `<origin>` is `in-window`
                          (state) or `archived`. Superseded/moved/cancelled
                          deadlines never appear (status must be active in both
                          sources); a null `deadline_at` never qualifies. The
                          archive is read by deadline, not by the month a
                          signal was archived (see the deadline index,
                          ambyt_archive/deadlines.json). Ack-aware: a signal the user marked
                          `handled` is hidden, and an `expired` signal's
                          passed-deadline tail is printed on the first run after
                          it expired and suppressed on every later run — without
                          that, expiry itself re-nags for the whole tail window.
                          A signal with a non-`open` state is tagged
                          ` | ack:<state>` at the end of its line. Reading acks
                          never writes them: the ack store's own transitions are
                          persisted by assemble's write step, not here.
                          Composes with:
                            --horizon <days>      Forward window in days
                                                   (default 21). The just-passed
                                                   tail is fixed at 7 days.
                            --all                 Show every radar hit, including
                                                   handled ones and already-shown
                                                   expired tails.
    --now                 Print the current UTC time as ISO-8601 seconds with a
                          trailing Z (`YYYY-MM-DDTHH:MM:SSZ`). Needs no
                          state file.
    --state-dir           Print the resolved state directory
                          (AMBYT_STATE_DIR, else ~/.ambyt). Needs no
                          state file.

Precedence: --now > --archive --ids > --ids > --channels > --theme-key > --retired-since >
--landscape-survivors > --archive > --deadlines > --entity-candidates >
--urgent-top > --by-channel/default (the latter honoring --channel and
--since-seq).

Note on `seq` gaps: `updated_seq` is a single global monotonic counter on the
server (MAX+1, reassigned on every insert AND update), so numbers are routinely
absent from any one view — updates abandon the old number, and merged / deduped
/ cross-channel / trimmed signals consume numbers that don't appear here. Gaps
are expected; the `updated_seq > N` threshold is gap-safe.

Designed to be the agent's triage index: scan default output to decide which
signals to drill into, then re-invoke with `--ids` for the few that matter.

Stdlib only so it works anywhere Python 3 is available.

Output:
    stdout: triage lines (default), grouped lines (--by-channel), channel
            counts (--channels), full records (--ids), helper output
            (--retired-since / --landscape-survivors / --archive / --deadlines /
            --entity-candidates / --urgent-top / --theme-key), or a UTC line
            (--now).
    stderr: errors (missing file, corrupt JSON, unknown ID). Exits non-zero.
            --archive is the exception: a skipped-malformed-line count is a
            warning, not an error, and still exits 0.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from params import (
    DEADLINE_TAIL_DAYS,
    MANDATORY_URGENT_DAYS,
    RADAR_HORIZON_DAYS,
    URGENT_CAP,
    URGENT_MAX_AGE_DAYS,
)

# Resolve the state directory the same way sync.py does (AMBYT_STATE_DIR, else
# ~/.ambyt) so reads find what sync.py wrote regardless of cwd. `--state-dir`
# prints it so the skill can read/write the landscape in the same place.
STATE_DIR = Path(os.environ.get("AMBYT_STATE_DIR") or (Path.home() / ".ambyt")).expanduser()
STATE_PATH = STATE_DIR / "ambyt_state.json"
LANDSCAPE_PATH = STATE_DIR / "ambyt_landscape.json"
ARCHIVE_DIR = STATE_DIR / "ambyt_archive"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


def _format_signal(s: dict) -> str:
    seq = s.get("updated_seq", "?")
    sid = s.get("id", "?")
    handling = s.get("handling", "?")
    imp = s.get("importance")
    nov = s.get("novelty")
    scores = (
        f"{imp:.2f}/{nov:.2f}"
        if isinstance(imp, (int, float)) and isinstance(nov, (int, float))
        else "?/?"
    )
    signal_type = s.get("signal_type", "?")
    channel = s.get("channel", "?")
    title = (s.get("title") or "").replace("|", "/").strip()
    tags = ",".join(s.get("entity_tags") or [])
    return (
        f"seq:{seq} | {sid} | {handling} | {scores} | "
        f"{signal_type} | {channel} | {title} | {tags}"
    )


def _format_full(s: dict) -> str:
    """Pretty-text dump of a single signal for `--ids` mode."""
    imp = s.get("importance")
    nov = s.get("novelty")
    scores = (
        f"importance={imp:.2f} novelty={nov:.2f}"
        if isinstance(imp, (int, float)) and isinstance(nov, (int, float))
        else "importance=? novelty=?"
    )
    tags = ",".join(s.get("entity_tags") or []) or "<none>"
    lines = [
        f"=== {s.get('id', '?')} (seq:{s.get('updated_seq', '?')}) ===",
        f"handling:       {s.get('handling', '?')}",
        f"signal_type:    {s.get('signal_type', '?')}",
        f"channel:        {s.get('channel', '?')}",
        f"scores:         {scores}",
        f"entity_tags:    {tags}",
        f"title:          {(s.get('title') or '').strip()}",
        "what_changed:",
        f"  {(s.get('what_changed') or '').strip()}",
        "why_it_matters:",
        f"  {(s.get('why_it_matters') or '').strip()}",
    ]
    return "\n".join(lines)


def _channel_order(signals: list[dict]) -> list[str]:
    """Distinct channels ordered by signal count desc, then id asc."""
    counts: dict[str, int] = {}
    for s in signals:
        counts[s.get("channel", "?")] = counts.get(s.get("channel", "?"), 0) + 1
    return sorted(counts, key=lambda c: (-counts[c], c))


def _newest_first(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda s: s.get("updated_seq", 0), reverse=True)


_CROCKFORD32 = {char: index for index, char in enumerate("0123456789ABCDEFGHJKMNPQRSTVWXYZ")}


def ulid_created_at(signal_id: object) -> datetime | None:
    """Return a signal ULID's UTC creation time without a third-party package."""
    if not isinstance(signal_id, str):
        return None
    raw = signal_id.removeprefix("sig_").upper()
    if len(raw) != 26:
        return None
    try:
        millis = 0
        for char in raw[:10]:
            millis = (millis << 5) | _CROCKFORD32[char]
        return datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
    except (KeyError, OSError, OverflowError, ValueError):
        return None


def urgent_aged_out(signal: dict, now: datetime) -> bool:
    """Whether an ordinary urgent has outlived the urgent list.

    An urgent signal with no `deadline_at` leaves the list once it was created
    more than URGENT_MAX_AGE_DAYS ago. Before this rule nothing made it decay:
    it stayed until the window trimmed it, which took weeks on a slow channel.
    A signal with a deadline is governed by the radar instead, so it never ages
    out here. An unknown creation time never ages a signal out.
    """
    if _parse_deadline_date(signal.get("deadline_at")) is not None:
        return False
    created = ulid_created_at(signal.get("id"))
    if created is None:
        return False
    return (now.astimezone(timezone.utc) - created).days > URGENT_MAX_AGE_DAYS


def _is_active(s: dict) -> bool:
    """A signal belongs in the triage index / landscape unless it's been retired.

    The server retires a signal (`status="superseded"`) when a later event
    supersedes it, but keeps *delivering* it (flagged, updated_seq bumped) so the
    skill can drop it — "deliver-then-drop". Here is where it's dropped. Missing
    status is treated as active (state from before retirement existed, or an old server)."""
    return s.get("status", "active") == "active"


def _as_float(v: object) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


# Corporate/legal suffix tokens trimmed when they appear as the trailing token of an
# entity name (after lowercasing). Closed, conservative set.
_ENTITY_SUFFIX_TOKENS = frozenset(
    {"inc", "llc", "ltd", "corp", "co", "gmbh", "plc", "ag", "sa"}
)


def normalize_entity_key(name: str) -> str:
    """Return the normalized GROUPING KEY for an entity-tag string (scaffolding).

    Entity normalization collapses trivial string variants of the same
    real-world entity for *counting and grouping* in `entities_to_watch`, while the
    string shown to the consumer stays the first-seen verbatim `entity_tags` value.
    This function computes only the key; it never produces a display string.

    Rules:
      1. strip + collapse internal whitespace
      2. lowercase (casefold)
      3. trim a leading article "the" and a single closed set of trailing
         corporate/legal suffix tokens (inc/llc/ltd/corp/co/gmbh/plc/ag/sa),
         comma- and period-insensitive
      4. trim trailing punctuation left behind

    Deliberately does NOT strip version/qualifier tokens or do prefix/alias/fuzzy
    collapse, so distinct entities are never merged:
      normalize_entity_key("GPT-5.4")        != normalize_entity_key("GPT-5")
      normalize_entity_key("GPT-5.4-Cyber")  != normalize_entity_key("GPT-5.4")
      normalize_entity_key("Mozilla Firefox")!= normalize_entity_key("Mozilla")
    while collapsing the genuine trivial variants:
      normalize_entity_key("Anthropic") == normalize_entity_key("Anthropic, Inc.")
                                        == normalize_entity_key("  anthropic ")

    NOTE: scaffolding only — not yet wired into --entity-candidates.
    """
    key = " ".join(name.split()).casefold()

    # Leading article.
    if key.startswith("the "):
        key = key[4:]

    # Trailing corporate/legal suffix: strip the last token if (sans trailing
    # period/comma) it is in the closed set. Loop once — names with two stacked
    # suffixes are not observed and stacking risks over-collapse.
    tokens = key.split()
    if len(tokens) > 1:
        last = tokens[-1].rstrip(".,")
        if last in _ENTITY_SUFFIX_TOKENS:
            tokens = tokens[:-1]
            key = " ".join(tokens)

    return key.rstrip(" .,")


def _parse_argv(argv: list[str]) -> dict[str, object]:
    """Parse flags. Value flags: --ids, --channel, --since-seq, --theme-key,
    --retired-since, --entity, --signal-type, --since, --until, --themes,
    --horizon (also `--flag=value`). Optional-value flag: --urgent-top (an int
    may follow; defaults otherwise). Boolean flags: --channels, --by-channel,
    --entity-candidates, --landscape-survivors, --archive, --deadlines, --all,
    --now. Unknown args ignored for forward compat."""
    out: dict[str, object] = {}
    value_flags = {
        "--ids": "ids",
        "--channel": "channel",
        "--since-seq": "since_seq",
        "--theme-key": "theme_key",
        "--retired-since": "retired_since",
        "--entity": "entity",
        "--signal-type": "signal_type",
        "--since": "since",
        "--until": "until",
        "--themes": "themes",
        "--horizon": "horizon",
    }
    bool_flags = {
        "--channels": "channels",
        "--by-channel": "by_channel",
        "--entity-candidates": "entity_candidates",
        "--landscape-survivors": "landscape_survivors",
        "--archive": "archive",
        "--deadlines": "deadlines",
        "--all": "all",
        "--now": "now",
        "--state-dir": "state_dir",
    }
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in value_flags and i + 1 < len(argv):
            out[value_flags[arg]] = argv[i + 1]
            i += 2
        elif "=" in arg and arg.split("=", 1)[0] in value_flags:
            key, val = arg.split("=", 1)
            out[value_flags[key]] = val
            i += 1
        elif arg in bool_flags:
            out[bool_flags[arg]] = True
            i += 1
        elif arg == "--urgent-top":
            # Optional integer value; consume it only if it looks like one.
            if i + 1 < len(argv) and argv[i + 1].lstrip("-").isdigit():
                out["urgent_top"] = argv[i + 1]
                i += 2
            else:
                out["urgent_top"] = str(URGENT_CAP)
                i += 1
        elif "=" in arg and arg.split("=", 1)[0] == "--urgent-top":
            out["urgent_top"] = arg.split("=", 1)[1]
            i += 1
        else:
            i += 1
    return out


def _load_state() -> dict:
    if not STATE_PATH.exists():
        _die(f"{STATE_PATH} not found; run sync.py first")
    try:
        return json.loads(STATE_PATH.read_text())
    except (json.JSONDecodeError, OSError) as e:
        _die(f"could not read {STATE_PATH}: {e}")


def _load_landscape() -> dict:
    if not LANDSCAPE_PATH.exists():
        _die(
            f"{LANDSCAPE_PATH} not found; run the landscape-synthesis step first"
        )
    try:
        return json.loads(LANDSCAPE_PATH.read_text())
    except (json.JSONDecodeError, OSError) as e:
        _die(
            f"could not read {LANDSCAPE_PATH}; run the landscape-synthesis "
            f"step first: {e}"
        )


def _print_ids(signals: list[dict], raw_ids: str) -> None:
    wanted = [sid.strip() for sid in raw_ids.split(",") if sid.strip()]
    if not wanted:
        _die("--ids requires at least one signal id")
    by_id = {s.get("id"): s for s in signals}
    missing = [sid for sid in wanted if sid not in by_id]
    if missing:
        _die(f"unknown signal id(s): {','.join(missing)}")
    for i, sid in enumerate(wanted):
        if i:
            print()
        print(_format_full(by_id[sid]))


def _print_channels(signals: list[dict]) -> None:
    counts: dict[str, int] = {}
    for s in signals:
        counts[s.get("channel", "?")] = counts.get(s.get("channel", "?"), 0) + 1
    for cid in sorted(counts, key=lambda c: (-counts[c], c)):
        print(f"{cid}\t{counts[cid]}")


def _print_theme_key(signals: list[dict], raw_ids: str) -> None:
    wanted = [sid.strip() for sid in raw_ids.split(",") if sid.strip()]
    if not wanted:
        _die("--theme-key requires at least one signal id")
    by_id = {s.get("id"): s for s in signals}
    missing = [sid for sid in wanted if sid not in by_id]
    if missing:
        _die(f"unknown signal id(s): {','.join(missing)}")
    members = [by_id[sid] for sid in wanted]
    max_imp = max(_as_float(s.get("importance")) for s in members)
    max_seq = max(s.get("updated_seq", 0) for s in members)
    print(
        f"max_importance={max_imp:.2f} count={len(members)} "
        f"max_updated_seq={max_seq}"
    )


def _print_retired_since(
    all_signals: list[dict], threshold: int,
    archive_signals: list[dict] | None = None, only_channel: str | None = None,
) -> None:
    """List retired signals after threshold with their recorded successor."""
    state_ids = {s.get("id") for s in all_signals}
    archived = [s for s in (archive_signals or []) if s.get("id") not in state_ids]
    archived_ids = {s.get("id") for s in archived}
    corpus = all_signals + archived
    by_id = {s.get("id"): s for s in corpus}
    retired = [
        s
        for s in corpus
        if s.get("status", "active") != "active"
        and s.get("updated_seq", 0) > threshold
        and (only_channel is None or s.get("channel") == only_channel)
    ]
    for s in _newest_first(retired):
        sid = s.get("id", "?")
        status = s.get("status", "?")
        channel = s.get("channel", "?")
        title = (s.get("title") or "").strip()
        suffix = " | archived" if sid in archived_ids else ""
        print(f"seq:{s.get('updated_seq', '?')} | {sid} | retired:{status} | {channel} | {title}{suffix}")
        successor_id = s.get("superseded_by")
        if not successor_id:
            print("  superseded_by: <none recorded>")
        elif successor_id in by_id:
            successor_title = (by_id[successor_id].get("title") or "").strip()
            suffix = " (archived)" if successor_id in archived_ids else ""
            print(f"  superseded_by: {successor_id} | {successor_title}{suffix}")
        else:
            print(f"  superseded_by: {successor_id} (not in local window or archive)")


def _print_landscape_survivors(all_signals: list[dict]) -> None:
    """Classify every landscape-referenced signal against the full state."""
    landscape = _load_landscape()
    referenced_ids: set[str] = set()
    channels = landscape.get("channels") or {}
    for channel_data in channels.values():
        for theme in channel_data.get("active_themes") or []:
            referenced_ids.update(theme.get("signal_ids") or [])
        for urgent in channel_data.get("urgent_signals") or []:
            signal_id = urgent.get("id")
            if signal_id:
                referenced_ids.add(signal_id)
        for entity in channel_data.get("entities_to_watch") or []:
            referenced_ids.update(entity.get("signal_ids") or [])
    cross_channel = landscape.get("cross_channel") or {}
    for event in cross_channel.get("linked_events") or []:
        referenced_ids.update(event.get("signal_ids") or [])

    by_id = {s.get("id"): s for s in all_signals}
    survived = [by_id[sid] for sid in referenced_ids if sid in by_id and _is_active(by_id[sid])]
    retired = [by_id[sid] for sid in referenced_ids if sid in by_id and not _is_active(by_id[sid])]
    trimmed = sorted(sid for sid in referenced_ids if sid not in by_id)

    sections = [("survived", survived), ("retired", retired), ("trimmed", trimmed)]
    for i, (name, items) in enumerate(sections):
        if i:
            print()
        print(f"## {name} ({len(items)})")
        if name == "survived":
            for s in _newest_first(items):
                print(_format_signal(s))
        elif name == "retired":
            for s in _newest_first(items):
                successor_id = s.get("superseded_by") or "-"
                title = (s.get("title") or "").strip()
                print(
                    f"{s.get('id', '?')} | retired:{s.get('status', '?')} | "
                    f"superseded_by:{successor_id} | {title}"
                )
        else:
            for signal_id in items:
                print(signal_id)


def _validate_date(flag: str, value: str) -> str:
    if not _DATE_RE.match(value):
        _die(f"{flag} requires YYYY-MM-DD, got {value!r}")
    return value


def _load_archive(only_months: set[str] | None = None) -> tuple[list[dict], int]:
    """Read ambyt_archive/*.jsonl files, de-duplicated by id.

    Returns (signals, skipped_count). Keeps, per id, the entry with the
    newest `archived_at` — a retried sync can append the same signal twice.
    Missing/empty archive dir returns ([], 0), not an error.

    `only_months` (a set of `YYYY-MM` file stems) bounds the scan to those
    monthly files — the deadline loader passes the files its deadline index
    points to, so it never walks a multi-year archive. None reads every file
    (the default `--archive` behavior).
    """
    if not ARCHIVE_DIR.is_dir():
        return [], 0
    by_id: dict[str, dict] = {}
    skipped = 0
    for path in sorted(ARCHIVE_DIR.glob("*.jsonl")):
        if only_months is not None and path.stem not in only_months:
            continue
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            sid = entry.get("id")
            if not sid:
                skipped += 1
                continue
            existing = by_id.get(sid)
            # On a tie the later line wins: files are read in month order and
            # appended in time order, so it is the later write.
            if existing is None or _archived_at(entry) >= _archived_at(existing):
                by_id[sid] = entry
    return list(by_id.values()), skipped


def _archived_at(entry: dict) -> str:
    """An archive record's `archived_at` for ordering; malformed values sort first."""
    value = entry.get("archived_at")
    return value if isinstance(value, str) else ""


def _print_archive(signals: list[dict]) -> None:
    """archived:<YYYY-MM-DD> | <triage line>, sorted archived_at desc then
    updated_seq desc."""
    ordered = sorted(
        signals,
        key=lambda s: (s.get("archived_at", ""), s.get("updated_seq", 0)),
        reverse=True,
    )
    for s in ordered:
        date = (s.get("archived_at") or "")[:10]
        print(f"archived:{date} | {_format_signal(s)}")


# A date-only deadline gives no time and no zone. It is read as the end of that
# day in the westernmost time zone, UTC-12 ("anywhere on Earth"), so it has not
# passed while that date is still current anywhere. The skill does not know the
# user's or the issuer's zone; reading it as the end of the day in UTC would
# mark a deadline passed at 17:00 on its own day for a reader at UTC-7, and
# expire its ack early. Showing a date-only deadline as due for up to a day
# longer is the safer error.
#
# The server stores `deadline_at` as a datetime, so a date-only deadline
# usually arrives as midnight UTC ("2026-12-05T00:00:00" or "...T00:00:00Z").
# A timestamp at exactly 00:00:00 with no offset or a zero offset is therefore
# read as date-only too; a real deadline at the very start of a UTC day is rare,
# and midnight with a non-zero offset is kept as the exact instant it states.
_DATE_ONLY_DEADLINE_ZONE = timezone(timedelta(hours=-12))
_ONE_DAY = timedelta(days=1)
_COMPACT_DATE_RE = re.compile(r"^\d{8}$")
_TRAILING_Z_RE = re.compile(r"[zZ]$")


def _date_only_deadline(day: date) -> tuple[datetime, date] | None:
    """The end of `day` at UTC-12, as a UTC instant, with `day` for display."""
    try:
        end_of_day = datetime.combine(day + _ONE_DAY, time.min, _DATE_ONLY_DEADLINE_ZONE)
        return end_of_day.astimezone(timezone.utc), day
    except OverflowError:
        return None  # past the last representable date: treat as no deadline


def _parse_deadline(value: object) -> tuple[datetime, date] | None:
    """Parse a `deadline_at` value to `(instant, calendar date)`, or None.

    The instant is the exact moment the deadline passes, as an aware UTC
    datetime: every due / near / passed decision compares it with the current
    instant, never a calendar date with today's date. The calendar date is the
    deadline's own date as written (in its own offset), used only for display
    and the landscape's `date` field.

    Accepted shapes:
    - a date only (`YYYY-MM-DD` or `YYYYMMDD`), or a timestamp at exactly
      midnight with no offset or a zero offset: the end of that day at UTC-12,
      see `_DATE_ONLY_DEADLINE_ZONE`;
    - any other ISO-8601 timestamp with `Z` or an offset: that exact instant;
    - any other timestamp without an offset: assumed to be UTC;
    - a string that starts with `YYYY-MM-DD` but does not parse as a timestamp:
      date-only, as above.
    Anything else, including null, empty or a non-string, returns None, so a
    signal with no usable deadline never reaches the radar.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if _COMPACT_DATE_RE.match(text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if _DATE_RE.match(text):
        try:
            return _date_only_deadline(date.fromisoformat(text))
        except ValueError:
            return None
    try:
        parsed = datetime.fromisoformat(_TRAILING_Z_RE.sub("+00:00", text))
    except ValueError:
        head = text[:10]
        if not _DATE_RE.match(head):
            return None
        try:
            return _date_only_deadline(date.fromisoformat(head))
        except ValueError:
            return None
    if parsed.time() == time.min and parsed.utcoffset() in (None, timedelta(0)):
        return _date_only_deadline(parsed.date())
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(timezone.utc), parsed.date()
    except OverflowError:
        return None


def _parse_deadline_instant(value: object) -> datetime | None:
    """The exact UTC instant a `deadline_at` passes, or None (see `_parse_deadline`)."""
    parsed = _parse_deadline(value)
    return parsed[0] if parsed else None


def _parse_deadline_date(value: object) -> date | None:
    """A `deadline_at`'s own calendar date, for display only, or None."""
    parsed = _parse_deadline(value)
    return parsed[1] if parsed else None


def deadline_remaining(instant: datetime, now: datetime) -> timedelta:
    """Exact time from `now` until `instant`; negative once the deadline passed.

    The one rule for due / near / passed. Every window (the radar's horizon and
    tail, the mandatory band, the final reminder) compares this duration with
    its own length, and a deadline has passed exactly when it is below zero.
    `now` is cut to whole seconds first, because the landscape's `as_of` (which
    the validator re-checks against) is written in whole seconds.
    """
    return instant - now.astimezone(timezone.utc).replace(microsecond=0)


def deadline_days_until(instant: datetime, now: datetime) -> int:
    """Whole days until `instant`, rounded down (negative once it passed).

    For display and for "has it passed" (below zero); window checks compare the
    exact `deadline_remaining` instead.
    """
    return deadline_remaining(instant, now) // _ONE_DAY


def _in_radar_window(remaining: timedelta, horizon: int) -> bool:
    """The radar's window: at most `DEADLINE_TAIL_DAYS` past, `horizon` days ahead."""
    return -timedelta(days=DEADLINE_TAIL_DAYS) <= remaining <= timedelta(days=horizon)


def _deadline_in_radar_window(deadline_at: object, now: datetime, horizon: int) -> bool:
    """Whether a raw `deadline_at` value lands in the radar window at `now`."""
    instant = _parse_deadline_instant(deadline_at)
    return instant is not None and _in_radar_window(deadline_remaining(instant, now), horizon)


# --- The archive's deadline index --------------------------------------------
#
# Archive files are named by the month a signal was ARCHIVED, which says
# nothing about when its deadline falls: a platform notice published eight
# weeks ahead and trimmed early sits in an old month's file while its date
# approaches. So the deadline readers (the radar, the finish step's mandatory
# urgents, the validator) choose files by deadline, through a small index
# `ambyt_archive/deadlines.json`:
#
#   {"version": 1,
#    "files": {"2026-10.jsonl": <byte size>, ...},
#    "deadlines": {"<id>": {"deadline_at": ..., "archived_at": ..., "file": ...}}}
#
# `deadlines` holds the NEWEST archived snapshot of every id whose newest
# snapshot carries a deadline (newest `archived_at` wins, the same rule as
# `_load_archive`). `files` records the size of every archive file the index
# accounts for. sync.py writes the index right after it appends evicted
# signals. A reader trusts the index only while `files` matches the archive
# directory exactly — same files, same sizes; otherwise it reads the whole
# archive. The archive files stay the source of truth; the index only limits
# how many of them a run reads.

DEADLINE_INDEX_NAME = "deadlines.json"
_DEADLINE_INDEX_VERSION = 1


def _archive_file_sizes(archive_dir: Path) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for path in sorted(archive_dir.glob("*.jsonl")):
        try:
            sizes[path.name] = path.stat().st_size
        except OSError:
            continue
    return sizes


def load_deadline_index(archive_dir: Path) -> dict | None:
    """The deadline index, or None when it is missing, malformed, or out of date.

    Out of date means its `files` sizes do not match the archive directory
    exactly — a file appended, added or removed since the index was written.
    """
    try:
        index = json.loads((archive_dir / DEADLINE_INDEX_NAME).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(index, dict) or index.get("version") != _DEADLINE_INDEX_VERSION:
        return None
    files = index.get("files")
    deadlines = index.get("deadlines")
    if not isinstance(files, dict) or not isinstance(deadlines, dict):
        return None
    for entry in deadlines.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str) or entry["file"] not in files:
            return None
    if files != _archive_file_sizes(archive_dir):
        return None
    return index


def _index_entry(record: dict, file_name: str) -> dict | None:
    if not record.get("deadline_at"):
        return None
    return {"deadline_at": record.get("deadline_at"), "archived_at": _archived_at(record), "file": file_name}


def build_deadline_index(archive_dir: Path) -> dict:
    """Build the index from every archive file (the full read it replaces)."""
    newest: dict[str, tuple[str, dict | None]] = {}
    sizes: dict[str, int] = {}
    for path in sorted(archive_dir.glob("*.jsonl")):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        sizes[path.name] = len(data)
        for line in data.decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            sid = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(sid, str) or not sid:
                continue
            at = _archived_at(entry)
            if sid not in newest or at >= newest[sid][0]:  # same rule as _load_archive
                newest[sid] = (at, _index_entry(entry, path.name))
    return {
        "version": _DEADLINE_INDEX_VERSION,
        "files": sizes,
        "deadlines": {sid: entry for sid, (_at, entry) in sorted(newest.items()) if entry is not None},
    }


def update_deadline_index(
    archive_dir: Path,
    index_before: dict | None,
    file_name: str | None = None,
    appended: list[dict] | None = None,
    appended_bytes: int | None = None,
) -> None:
    """Write the index after sync.py appended `appended` to `file_name`.

    `index_before` is `load_deadline_index` read just before the append. When it
    was valid, the appended records are applied to it: they carry the newest
    `archived_at`, so each one replaces its id's entry, or removes it when the
    new snapshot has no deadline. Otherwise the index is rebuilt from every
    file, which is also how an archive written before the index existed gets
    one. `appended_bytes` is how much this append wrote: when the file grew by
    anything else (another run appending at the same time), the index is
    rebuilt rather than updated, so it never vouches for records it lacks.
    Writes atomically; raises OSError on failure, which the caller reports
    without failing the sync — a stale index is simply not trusted.
    """
    if not archive_dir.is_dir():
        return
    if index_before is not None and file_name is None:
        return  # nothing appended, and the index already matches the archive
    size_after: int | None = None
    if index_before is not None and file_name is not None:
        size_after = (archive_dir / file_name).stat().st_size
        if appended_bytes is not None and size_after != index_before["files"].get(file_name, 0) + appended_bytes:
            index_before = None
    if index_before is None:
        index = build_deadline_index(archive_dir)
    else:
        index = {
            "version": _DEADLINE_INDEX_VERSION,
            "files": dict(index_before["files"]),
            "deadlines": dict(index_before["deadlines"]),
        }
        for record in appended or []:
            sid = record.get("id")
            if not sid:
                continue
            entry = _index_entry(record, file_name)
            if entry is None:
                index["deadlines"].pop(sid, None)
            else:
                index["deadlines"][sid] = entry
        index["files"][file_name] = size_after
    target = archive_dir / DEADLINE_INDEX_NAME
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, sort_keys=True) + "\n")
    os.replace(tmp, target)


def _load_archived_deadlines(now: datetime, keep) -> tuple[list[dict], int]:
    """The newest archived snapshot of every id whose `deadline_at` passes `keep`.

    `keep(deadline_at, now)` decides from the raw `deadline_at` value alone.
    Through a valid deadline index this reads only the files holding such a
    snapshot; without one it reads the whole archive. Both paths return the
    same records. Returns (records, skipped_count).
    """
    index = load_deadline_index(ARCHIVE_DIR)
    if index is None:
        archived, skipped = _load_archive()
        wanted = None
    else:
        wanted = {
            sid for sid, entry in index["deadlines"].items()
            if keep(entry.get("deadline_at"), now)
        }
        files = {Path(index["deadlines"][sid]["file"]).stem for sid in wanted}
        if not files:
            return [], 0
        archived, skipped = _load_archive(only_months=files)
    records = [
        s for s in archived
        if (wanted is None or s.get("id") in wanted)
        and keep(s.get("deadline_at"), now)
    ]
    return records, skipped


def _load_deadline_archive(now: datetime, horizon: int = RADAR_HORIZON_DAYS) -> tuple[list[dict], int]:
    """The archived records the deadline radar needs, whichever month archived them.

    Returns (records, skipped_count): the newest archived snapshot of every id
    whose `deadline_at` lands in the radar window at `now`. The radar, the
    finish step's mandatory urgents and the validator all call this one
    loader, so none of them can see a deadline the others miss.
    """
    return _load_archived_deadlines(
        now, lambda deadline_at, at: _deadline_in_radar_window(deadline_at, at, horizon)
    )


def deadline_more_than(deadline_at: object, now: datetime, days: int) -> bool:
    """Whether a raw `deadline_at` is strictly more than `days` away at `now`.

    Exact instants, like every other deadline window. An unparseable deadline
    never qualifies.
    """
    instant = _parse_deadline_instant(deadline_at)
    return instant is not None and deadline_remaining(instant, now) > timedelta(days=days)


def deadline_beyond_mandatory_band(deadline_at: object, now: datetime) -> bool:
    """Whether a raw `deadline_at` is more than MANDATORY_URGENT_DAYS away.

    The coming-up list's lower bound, with no far limit. It is the exact
    complement, on the future side, of the mandatory band
    (0 <= remaining <= MANDATORY_URGENT_DAYS): at exactly 14 days an item has
    handed over to the urgent list. An unparseable deadline never qualifies.
    """
    return deadline_more_than(deadline_at, now, MANDATORY_URGENT_DAYS)


def load_live_deadline_archive(now: datetime, horizon: int = RADAR_HORIZON_DAYS) -> tuple[list[dict], int]:
    """Every archived record a landscape run looks at by deadline, in one read.

    The radar window's records plus the coming-up list's (deadline more than
    MANDATORY_URGENT_DAYS out). The finish step, the gate and the validator
    use this one list for the radar, the coming-up list and ack resolution, so
    an archived snapshot that re-opens an ack (an extended deadline) is seen
    by all of them alike. The radar and the coming-up rule each apply their
    own window to it.
    """
    return _load_archived_deadlines(
        now,
        lambda deadline_at, at: _deadline_in_radar_window(deadline_at, at, horizon)
        or deadline_beyond_mandatory_band(deadline_at, at),
    )


def _deadline_radar(
    state_signals: list[dict],
    archive_signals: list[dict],
    now: datetime,
    horizon: int,
) -> list[dict]:
    """The deadline radar: active signals whose `deadline_at` lands in
    `[now − 7d, now + horizon]`, keyed on the explicit `deadline_at` field
    (never `event_time`).

    Reads both the rolling window (`state_signals`, the full state including
    retired records) and the archive (`archive_signals`), so a deadline-bearing
    signal already evicted from the window still surfaces. Rules:

    - **Active only** (design decision 6): a signal counts only when its
      `status` is `"active"`, applied to both sources — a superseded, moved, or
      cancelled deadline is never resurfaced.
    - **State wins** on id: if an id is present in state at all, its archive
      copy is ignored entirely. State carries the current status and deadline;
      the archive holds a snapshot from eviction time. This is also what stops a
      signal superseded *in state* from being revived by a stale still-active
      archive snapshot.
    - **Null / unparseable `deadline_at` never qualifies.**

    - **Exact instant**: the window compares `deadline_remaining`, the
      deadline's own instant (offset respected) against `now`, so a deadline is
      passed the moment it passes, not when the UTC date rolls over. The tail
      is at most `DEADLINE_TAIL_DAYS` past; the horizon at most `horizon` days
      ahead, both exact.

    Returns annotated records `{signal, origin, days_until, remaining,
    deadline_date, deadline_instant}` (`days_until` is `remaining` in whole
    days, rounded down, negative once passed), sorted by
    deadline instant ascending (ties: newest `updated_seq` first, then id),
    where `origin` is `"in-window"` or `"archived"`.
    """
    state_ids = {s.get("id") for s in state_signals}
    records: list[dict] = []

    def consider(s: dict, origin: str) -> None:
        if s.get("status", "active") != "active":
            return
        parsed = _parse_deadline(s.get("deadline_at"))
        if parsed is None:
            return
        deadline_instant, deadline_date = parsed
        remaining = deadline_remaining(deadline_instant, now)
        if not _in_radar_window(remaining, horizon):
            return
        records.append(
            {
                "signal": s,
                "origin": origin,
                "days_until": remaining // _ONE_DAY,
                "remaining": remaining,
                "deadline_date": deadline_date,
                "deadline_instant": deadline_instant,
            }
        )

    for s in state_signals:
        consider(s, "in-window")
    for s in archive_signals:
        if s.get("id") in state_ids:
            continue  # state wins — the archive snapshot is never consulted
        consider(s, "archived")

    records.sort(
        key=lambda r: (
            r["deadline_instant"],
            -r["signal"].get("updated_seq", 0),
            str(r["signal"].get("id", "")),
        )
    )
    return records


def _format_deadline_line(record: dict, ack_status: str = "open") -> str:
    """`<when> | <origin> | <standard index line>[ | ack:<state>]` for one hit."""
    remaining = record["remaining"]
    if remaining >= timedelta(0):
        days = remaining // _ONE_DAY
        when = f"due in {days}d" if days else "due in <1d"
    else:
        days = -remaining // _ONE_DAY
        when = f"PASSED {days}d ago" if days else "PASSED <1d ago"
    line = f"{when} | {record['origin']} | {_format_signal(record['signal'])}"
    return f"{line} | ack:{ack_status}" if ack_status != "open" else line


def _radar_ack_view(state_signals: list[dict], now: datetime) -> tuple[dict[str, str], set[str]]:
    """Resolve ack state for the radar, read-only.

    Imported lazily, and only here: `ack.py` imports this module for its archive
    and date helpers, so a module-level import in the other direction would be a
    cycle. Returns the effective status per signal id plus the ids whose expired
    passed-tail an earlier run already showed. A missing or unreadable ack store
    must never break the radar, so any store error degrades to "no acks".
    """
    try:
        from ack import effective_statuses, expired_tail_already_shown, load_ack_store

        store = load_ack_store(STATE_DIR)
        statuses = effective_statuses(store, state_signals, now)
        return statuses, expired_tail_already_shown(store, statuses, STATE_DIR)
    except ValueError:
        return {}, set()


def _qualifying_entities(chan_signals: list[dict]) -> dict[str, list[str]]:
    """Entities appearing in ≥2 of chan_signals, verbatim from entity_tags,
    mapped to their supporting signal IDs. chan_signals is expected to
    already be scoped to one channel."""
    ids_by_entity: dict[str, list[str]] = {}
    for s in chan_signals:
        sid = s.get("id", "?")
        # de-dup entity per signal so one signal can't count twice
        for ent in dict.fromkeys(s.get("entity_tags") or []):
            ids_by_entity.setdefault(ent, []).append(sid)
    return {e: ids for e, ids in ids_by_entity.items() if len(ids) >= 2}


def _print_entity_candidates(signals: list[dict]) -> None:
    """Per channel: entities in ≥2 of the channel's signals, verbatim from
    entity_tags, with supporting signal IDs. Sorted by count desc, name asc."""
    for i, cid in enumerate(_channel_order(signals)):
        if i:
            print()
        print(f"## {cid}")
        chan_signals = [s for s in signals if s.get("channel", "?") == cid]
        qualifying = _qualifying_entities(chan_signals)
        for ent in sorted(qualifying, key=lambda e: (-len(qualifying[e]), e)):
            ids = qualifying[ent]
            print(f"{ent}\t{len(ids)}\t{','.join(ids)}")


def _theme_subject_entities(chan_signals: list[dict], themes: list[dict]) -> set[str]:
    """Return entities that dominate one multi-member theme's tags.

    An entity is a subject when it occurs in entity_tags of more than half of
    the member signals of any theme containing at least two members.
    Tags are de-duplicated per signal, matching _qualifying_entities.
    """
    by_id = {signal.get("id"): signal for signal in chan_signals}
    subjects: set[str] = set()
    for theme in themes:
        member_ids = list(dict.fromkeys(theme.get("signal_ids") or []))
        if len(member_ids) < 2:
            continue
        counts: dict[str, int] = {}
        for signal_id in member_ids:
            signal = by_id.get(signal_id)
            if signal is None:
                continue
            for entity in dict.fromkeys(signal.get("entity_tags") or []):
                counts[entity] = counts.get(entity, 0) + 1
        subjects.update(
            entity for entity, count in counts.items() if count > len(member_ids) / 2
        )
    return subjects


def _family_by_entity(chan_signals: list[dict]) -> dict[str, str]:
    """Collect the server's entity→family map from the channel's signals.

    Each signal carries `annotations.family`, a map from every one of its served
    entity names to that entity's family root. The map is total, so an entity
    with no family maps to itself; those self-mappings are dropped here because
    a watchlist row only needs a `family` key when the entity sits under a
    parent. Signals agree on the mapping (the server derives it from one
    registry), so a first-seen wins rule is deterministic.
    """
    families: dict[str, str] = {}
    for signal in chan_signals:
        annotation = (signal.get("annotations") or {}).get("family")
        if not isinstance(annotation, dict):
            continue
        for entity, family in annotation.items():
            if not isinstance(entity, str) or not isinstance(family, str):
                continue
            if not family or family == entity:
                continue
            families.setdefault(entity, family)
    return families


def entities_to_watch(chan_signals: list[dict], themes: list[dict]) -> list[dict]:
    """Return the final deterministic entities_to_watch value for one channel.

    Themes are structured `{theme, signal_ids}` records, so this one function
    owns both subject exclusions: a literal title match and member-tag
    dominance in a theme with at least two members.

    An entry also carries `family` when the server places that entity under a
    parent (`Claude Opus` → `Anthropic`), so a renderer can fold siblings
    together. Entities with no family have no `family` key.
    """
    qualifying = _qualifying_entities(chan_signals)
    blob = " ".join(str(theme.get("theme") or "") for theme in themes).lower()
    dominant_subjects = _theme_subject_entities(chan_signals, themes)
    families = _family_by_entity(chan_signals)
    by_id = {s.get("id"): s for s in chan_signals}
    result = []
    for ent in sorted(qualifying, key=lambda e: (-len(qualifying[e]), e)):
        if ent.lower() in blob or ent in dominant_subjects:
            continue
        ids = sorted(
            qualifying[ent], key=lambda sid: by_id[sid].get("updated_seq", 0), reverse=True
        )
        entry = {"entity": ent, "signal_ids": ids}
        if ent in families:
            entry["family"] = families[ent]
        result.append(entry)
    return result


def _print_entity_candidates_final(chan_signals: list[dict], themes: list[dict]) -> None:
    """The final paste-ready entities_to_watch JSON array for ONE channel:
    qualifying entities (≥2 signals, same rule as
    _qualifying_entities) minus theme subjects. A subject is either named in a
    theme title or appears in more than half of one theme's member tags.
    Sorted count desc then entity name asc; each entry's signal_ids sorted by
    updated_seq descending."""
    print(json.dumps(entities_to_watch(chan_signals, themes), indent=2))


def _themes_from_arg(value: object) -> list[dict]:
    """Decode --themes structured data, retaining legacy title-blob support."""
    raw = str(value)
    try:
        themes = json.loads(raw)
    except json.JSONDecodeError:
        return [{"theme": raw, "signal_ids": []}]
    if not isinstance(themes, list) or not all(isinstance(theme, dict) for theme in themes):
        _die("--themes must be a JSON array of {theme, signal_ids} objects")
    return themes


def _print_urgent_top(signals: list[dict], n: int) -> None:
    """Per channel: handling=urgent signals, sorted importance desc then
    updated_seq desc, capped at n, noting any dropped beyond n."""
    for i, cid in enumerate(_channel_order(signals)):
        if i:
            print()
        print(f"## {cid}")
        now = datetime.now(timezone.utc)
        all_urgent = [
            signal
            for signal in signals
            if signal.get("channel", "?") == cid
            and signal.get("handling") == "urgent"
            and _is_active(signal)
            and not urgent_aged_out(signal, now)
            and not deadline_beyond_mandatory_band(signal.get("deadline_at"), now)
        ]
        urgent = urgent_top(signals, n).get(cid, [])
        for s in urgent[:n]:
            print(_format_signal(s))
        dropped = len(all_urgent) - n
        if dropped > 0:
            print(f"# dropped {dropped} beyond top {n}")


def urgent_top(
    signals: list[dict], cap: int = URGENT_CAP, now: datetime | None = None
) -> dict[str, list[dict]]:
    """Return active urgent signals per channel using --urgent-top's ordering.

    Undated urgents older than URGENT_MAX_AGE_DAYS are left out. So is an
    urgent whose deadline is more than MANDATORY_URGENT_DAYS away: it is on
    the coming-up list instead, and an item is never on both. Its ordinary
    slot goes to an undated or nearer urgent.
    """
    now = now or datetime.now(timezone.utc)
    result: dict[str, list[dict]] = {}
    for cid in _channel_order(signals):
        urgent = [
            signal
            for signal in signals
            if signal.get("channel", "?") == cid
            and signal.get("handling") == "urgent"
            and _is_active(signal)
            and not urgent_aged_out(signal, now)
            and not deadline_beyond_mandatory_band(signal.get("deadline_at"), now)
        ]
        urgent.sort(
            key=lambda signal: (
                _as_float(signal.get("importance")),
                signal.get("updated_seq", 0),
            ),
            reverse=True,
        )
        result[cid] = urgent[:cap]
    return result


def main() -> None:
    args = _parse_argv(sys.argv[1:])

    # --now / --state-dir need no state file.
    if args.get("now"):
        print(_iso_now())
        return
    if args.get("state_dir"):
        print(str(STATE_DIR))
        return

    state = _load_state()
    all_signals = state.get("signals", [])

    # --ids and --theme-key take explicit ids and are drill/lookup tools, so they
    # operate on the FULL state — you can still inspect a retired (superseded)
    # signal by id. Every aggregate/triage view below operates on active-only, so
    # retired signals never enter the landscape (deliver-then-drop).
    if "ids" in args and args.get("archive"):
        archived, skipped = _load_archive()
        _print_ids(archived, str(args["ids"]))
        if skipped:
            print(f"warning: skipped {skipped} malformed archive line(s)", file=sys.stderr)
        return

    if "ids" in args:
        # State first, archive as automatic fallback: a superseded signal is
        # still in state; a trimmed one lives only in the archive. One flag
        # resolves either, so callers never guess which corpus an id is in.
        wanted = {sid.strip() for sid in str(args["ids"]).split(",") if sid.strip()}
        known = {s.get("id") for s in all_signals}
        corpus = all_signals
        if wanted - known:
            archived, skipped = _load_archive()
            corpus = all_signals + [r for r in archived if r.get("id") not in known]
            if skipped:
                print(f"warning: skipped {skipped} malformed archive line(s)", file=sys.stderr)
        _print_ids(corpus, str(args["ids"]))
        return

    # --theme-key: look up across the full state (themes are within a channel,
    # but the IDs are unambiguous, so no channel filter is needed).
    if "theme_key" in args:
        _print_theme_key(all_signals, str(args["theme_key"]))
        return

    # Retired signals are excluded from ordinary triage/landscape views below.
    if "retired_since" in args:
        try:
            threshold = int(str(args["retired_since"]))
        except ValueError:
            _die(f"--retired-since requires an integer, got {args['retired_since']!r}")
        archived, skipped = _load_archive()
        _print_retired_since(all_signals, threshold, archived, args.get("channel"))
        if skipped:
            print(f"warning: skipped {skipped} malformed archive line(s)", file=sys.stderr)
        return

    # The landscape itself is channel-keyed, so this reports whole-window
    # survivorship rather than applying --channel / --since-seq filters.
    if args.get("landscape_survivors"):
        _print_landscape_survivors(all_signals)
        return

    # --archive reads a separate on-disk log (everything ever evicted from the
    # rolling window), not ambyt_state.json — it doesn't touch all_signals.
    if args.get("archive"):
        archived, skipped = _load_archive()
        if "channel" in args:
            archived = [s for s in archived if s.get("channel") == args["channel"]]
        if "entity" in args:
            needle = str(args["entity"]).lower()
            archived = [
                s
                for s in archived
                if any(needle in (e or "").lower() for e in (s.get("entity_tags") or []))
            ]
        if "signal_type" in args:
            archived = [s for s in archived if s.get("signal_type") == args["signal_type"]]
        if "since" in args:
            since = _validate_date("--since", str(args["since"]))
            archived = [s for s in archived if (s.get("archived_at") or "")[:10] >= since]
        if "until" in args:
            until = _validate_date("--until", str(args["until"]))
            archived = [s for s in archived if (s.get("archived_at") or "")[:10] <= until]
        _print_archive(archived)
        if skipped:
            print(f"warning: skipped {skipped} malformed archive line(s)", file=sys.stderr)
        return

    # --deadlines reads state AND archive (the first triage mode to read both),
    # keyed on the explicit deadline_at field. all_signals is the full state
    # (incl. retired) on purpose: the radar filters active internally, and a
    # retired-in-state id must still block its stale archive snapshot.
    if args.get("deadlines"):
        horizon = RADAR_HORIZON_DAYS
        if "horizon" in args:
            try:
                horizon = int(str(args["horizon"]))
            except ValueError:
                _die(f"--horizon requires an integer, got {args['horizon']!r}")
        now = datetime.now(timezone.utc)
        archived, skipped = _load_deadline_archive(now, horizon)
        show_all = bool(args.get("all"))
        statuses, tail_shown = _radar_ack_view(all_signals, now)
        for record in _deadline_radar(all_signals, archived, now, horizon):
            status = statuses.get(record["signal"].get("id"), "open")
            if not show_all:
                if status == "handled":
                    continue
                # Expiry announces itself once. After the ledger has recorded the
                # transition, the remaining tail days would be pure re-nagging.
                if status == "expired" and record["days_until"] < 0 and record["signal"].get("id") in tail_shown:
                    continue
            print(_format_deadline_line(record, status))
        if skipped:
            print(f"warning: skipped {skipped} malformed archive line(s)", file=sys.stderr)
        return

    signals = [s for s in all_signals if _is_active(s)]

    # --channels: enumerate channels in the active state (ignores --channel filter).
    if args.get("channels"):
        _print_channels(signals)
        return

    # --channel: filter the working set to one channel (applies to the helpers
    # and the triage views below).
    if "channel" in args:
        signals = [s for s in signals if s.get("channel") == args["channel"]]

    # --since-seq: diff-mode filter to what's new since N.
    if "since_seq" in args:
        try:
            threshold = int(str(args["since_seq"]))
        except ValueError:
            _die(f"--since-seq requires an integer, got {args['since_seq']!r}")
        signals = [s for s in signals if s.get("updated_seq", 0) > threshold]

    if args.get("entity_candidates"):
        if "themes" in args:
            if "channel" not in args:
                _die(
                    "--entity-candidates --themes emits the final "
                    "entities_to_watch set, which is per-channel; pass "
                    "--channel <id>"
                )
            _print_entity_candidates_final(signals, _themes_from_arg(args["themes"]))
        else:
            _print_entity_candidates(signals)
        return

    if "urgent_top" in args:
        _print_urgent_top(signals, int(str(args["urgent_top"])))
        return

    # --by-channel: grouped sections, ordered by count desc then id asc.
    if args.get("by_channel"):
        for i, cid in enumerate(_channel_order(signals)):
            if i:
                print()
            print(f"## {cid}")
            for s in _newest_first([s for s in signals if s.get("channel", "?") == cid]):
                print(_format_signal(s))
        return

    for s in _newest_first(signals):
        print(_format_signal(s))


if __name__ == "__main__":
    main()
