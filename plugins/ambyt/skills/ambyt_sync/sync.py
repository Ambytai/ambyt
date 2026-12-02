#!/usr/bin/env python3
"""Ambyt sync — mechanical ingestion, stdlib only.

Fetches new signals from the Ambyt REST API, merges into ambyt_state.json
in a stable state directory (AMBYT_STATE_DIR, default ~/.ambyt/ — NOT the
cwd, so diff-mode survives scheduled runs launched from anywhere), trims to a
rolling window — archiving any evicted signals first so trimming is never
outright deletion — and prints a one-line summary. Designed to be invoked by
the ambyt-sync skill so that
the mechanical steps (fetch, page, merge, trim, write) run outside the LLM
loop and don't pay token cost proportional to payload size.

Credentials (primary path, set by the skill in the child process env):
    AMBYT_URL           Base URL of the Ambyt server.
    AMBYT_SYNC_GRANT    Short-lived sync grant (sfsg_...) from create_sync_grant.

Credentials (escape hatch, standalone invocation with a static token):
    AMBYT_URL           Base URL of the Ambyt server.
    AMBYT_TOKEN         Long-lived static bearer token.

Manual/debug flags (last resort — argv can leak via ps/history):
    --url, --grant, --token

Version (released copies only):
    version.txt next to this script holds the release version; the release
    writes it. Each request sends it in the X-Client-Version header, so the
    operator can see which versions are in use. A copy without the file (a
    development checkout) sends no version.

When a grant is supplied the script hits /sync/signals; when a static token
is supplied it hits /signals. If both are supplied, grant mode wins and a
warning goes to stderr.

State files (written in AMBYT_STATE_DIR):
    ambyt_state.json              The rolling window (newest WINDOW signals).
    ambyt_archive/<YYYY-MM>.jsonl Signals evicted from the window on trim,
                                     one JSON line each (full signal record
                                     plus an added archived_at), appended
                                     monthly — never rewritten. Read this back
                                     with triage.py --archive.
    ambyt_archive/deadlines.json  Index of the archived signals that carry a
                                     deadline, and which monthly file holds
                                     each one, so the deadline radar reads the
                                     right files whatever month archived them.
                                     Rewritten after each append; rebuilt from
                                     the monthly files when missing or out of
                                     date. Never the source of truth.

Output:
    stdout: one line, e.g.
        synced 12 new, 3 re-updated, 1 superseded, cursor=seq:64, last_new_signal_at=2026-04-17T19:22:05Z
    or, when the trim evicted signals from the window this run:
        synced 12 new, 3 re-updated, 1 superseded, archived 4, cursor=seq:64, last_new_signal_at=2026-04-17T19:22:05Z
    or, when the per-channel floor changed the retained set:
        synced 12 new, 3 re-updated, 1 superseded, archived 4, floor protected 3, cursor=seq:64, last_new_signal_at=2026-04-17T19:22:05Z
    or, when some re-updated signals had already left the window:
        synced 12 new, 3 re-updated, 1 superseded, returned 2, cursor=seq:64, last_new_signal_at=2026-04-17T19:22:05Z
    `returned` is a subset of `re-updated`: signals the server re-delivered
    after the trim had moved them to the archive. They are not new.
    stderr: errors (auth, unreachable, corrupt state). Exits non-zero.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from triage import load_deadline_index, update_deadline_index
from params import CHANNEL_FLOOR, FLOOR_LIVENESS_DAYS, WINDOW_SIZE

# State lives in a stable directory, not the cwd, so a scheduled run launched
# from an arbitrary/ephemeral working dir still finds prior state (otherwise it
# cold-starts every run — re-syncing the whole window and defeating diff mode).
# triage.py and validate.py resolve the same directory the same way.
STATE_DIR = Path(os.environ.get("AMBYT_STATE_DIR") or (Path.home() / ".ambyt")).expanduser()
STATE_PATH = STATE_DIR / "ambyt_state.json"
BACKUP_PATH = STATE_DIR / "ambyt_state.json.bak"
ARCHIVE_DIR = STATE_DIR / "ambyt_archive"
WINDOW = WINDOW_SIZE
FLOOR = CHANNEL_FLOOR
PAGE_LIMIT = 100
MAX_PAGES = 50
TIMEOUT_SECONDS = 30
# A signal created this long before the previous sync, and not in local state,
# was already delivered once. The margin absorbs an ingest run that was
# still writing while that sync ran. The archive check below is the main test.
RETURN_MARGIN = timedelta(days=1)
# The release writes its version here. The server reads exactly this header
# name; do not change it.
VERSION_PATH = Path(__file__).with_name("version.txt")
VERSION_HEADER = "X-Client-Version"
_VERSION_RE = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}")


def _iso_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _installed_version() -> str | None:
    """This copy's release version, or None for a development checkout."""
    try:
        text = VERSION_PATH.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):  # unreadable or not text: behave as a dev copy
        return None
    return text if _VERSION_RE.fullmatch(text) else None


def _die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


def _is_egress_block(text: str) -> bool:
    """A sandbox egress proxy denying a non-allowlisted host, not a real outage.

    Sandboxed runtimes (e.g. Cowork) route subprocess traffic through an
    allowlisting proxy that refuses the HTTPS CONNECT tunnel for unlisted hosts.
    The signatures below distinguish that from the server actually being down.
    """
    t = text.lower()
    return (
        "tunnel connection failed" in t
        or "blocked-by-allowlist" in t
        or ("403" in t and "forbidden" in t)
    )


def _die_network(detail: str) -> None:
    if _is_egress_block(detail):
        _die(
            "network egress blocked by the sandbox, not a server outage "
            f"({detail}). The server is reachable; this runtime restricts which "
            "hosts code may contact. Fix: allowlist the server host in your "
            "client's network settings (e.g. Cowork -> Settings -> Capabilities "
            "-> Code execution -> allowed domains), or run where outbound network "
            "is permitted."
        )
    _die(f"ambyt unreachable: {detail}")


def _fetch_page(
    base_url: str, path: str, credential: str, since: str | None,
    version: str | None = None,
) -> dict:
    params = {"limit": str(PAGE_LIMIT)}
    if since:
        params["since"] = since
    url = f"{base_url}{path}?{urllib.parse.urlencode(params)}"
    headers = {"Authorization": f"Bearer {credential}"}
    if version:
        headers[VERSION_HEADER] = version
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        if e.code == 401:
            _die(f"ambyt auth failed: {body}")
        _die(f"ambyt http {e.code}: {body}")
    except urllib.error.URLError as e:
        _die_network(str(e.reason))
    except (TimeoutError, OSError) as e:
        _die_network(str(e))


def _parse_argv(argv: list[str]) -> dict[str, str]:
    """Pull --url / --grant / --token out of argv (manual/debug path only)."""
    out: dict[str, str] = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("--url", "--grant", "--token") and i + 1 < len(argv):
            out[arg[2:]] = argv[i + 1]
            i += 2
        else:
            i += 1
    return out


def _load_state() -> tuple[dict, bool]:
    """Return (state, corrupt_backed_up)."""
    if not STATE_PATH.exists():
        return {"version": 1, "signals": []}, False
    try:
        return json.loads(STATE_PATH.read_text()), False
    except (json.JSONDecodeError, OSError):
        STATE_PATH.rename(BACKUP_PATH)
        return {"version": 1, "signals": []}, True


def _archive_evicted(evicted: list[dict], archived_at: str) -> None:
    """Append evicted signals to the current month's archive file.

    Must run before the trimmed state is written — a signal must never be
    deleted from state without first being archived. Raises via _die (never
    returns) on any OSError, so the caller's subsequent state write never runs.
    """
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    archive_path = ARCHIVE_DIR / f"{month}.jsonl"
    index_before = load_deadline_index(ARCHIVE_DIR)
    entries = []
    written = 0
    try:
        ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        with archive_path.open("ab") as f:
            for s in evicted:
                entry = dict(s)
                entry["archived_at"] = archived_at
                line = (json.dumps(entry) + "\n").encode("utf-8")
                f.write(line)
                written += len(line)
                entries.append(entry)
    except OSError as e:
        _die(f"could not archive evicted signals ({archive_path}): {e}")
    _refresh_deadline_index(index_before, archive_path.name, entries, written)


def _refresh_deadline_index(index_before: dict | None = None, file_name: str | None = None,
                            appended: list[dict] | None = None, appended_bytes: int | None = None) -> None:
    """Keep ambyt_archive/deadlines.json in step with the monthly files.

    Called after an append, and once per run so an archive written before the
    index existed gets one. A failure here never fails the sync: the archive
    is already safe, and readers do not trust an index that no longer matches
    the files — they read the whole archive instead.
    """
    if index_before is None and file_name is None:
        index_before = load_deadline_index(ARCHIVE_DIR)
    try:
        update_deadline_index(ARCHIVE_DIR, index_before, file_name, appended, appended_bytes)
    except Exception as e:  # never fail a sync over the index; readers fall back
        print(f"warning: could not update the archive's deadline index: {e}", file=sys.stderr)


def _archived_ids() -> set[str]:
    """Return every signal id the archive holds, across all monthly files."""
    ids: set[str] = set()
    if not ARCHIVE_DIR.is_dir():
        return ids
    for path in sorted(ARCHIVE_DIR.glob("*.jsonl")):
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                sid = json.loads(line).get("id")
            except (json.JSONDecodeError, AttributeError):
                continue
            if isinstance(sid, str):
                ids.add(sid)
    return ids


def _is_returning(signal: dict, archived: set[str], prior_last_sync: str | None) -> bool:
    """Whether a signal missing from local state was delivered before.

    The trim archives a signal before it leaves the window, so a re-delivered
    signal that left the window is in the archive. As a fallback for a lost
    archive, a signal created well before the previous sync was delivered then.
    """
    if signal.get("id") in archived:
        return True
    created = _created_at(signal)
    if created is None or not prior_last_sync:
        return False
    try:
        last = datetime.fromisoformat(prior_last_sync.replace("Z", "+00:00"))
    except ValueError:
        return False
    last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
    return created < last - RETURN_MARGIN


def _created_at(signal: dict) -> datetime | None:
    """Parse a signal's server-side creation time, or None when unusable.

    `created_at` is deliberate: `event_time` can be future-dated by the
    extractor, and a future-dated event would keep a dead channel
    protected forever — the exact failure this gate exists to end.
    """
    value = signal.get("created_at")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _channel_is_live(channel_signals: list[dict], cutoff: datetime) -> bool:
    """Return whether a channel still earns floor protection.

    Without this gate the floor pins a paused channel's newest 10 signals
    forever, and every later sync evicts live signals to keep protecting dead
    ones. A channel is live when its newest signal was created on or after the
    cutoff. When no signal in the channel carries a usable creation time the
    channel counts as live — the floor exists to prevent loss, so an unknown
    clock must never silently withdraw protection.
    """
    times = [value for value in (_created_at(signal) for signal in channel_signals) if value is not None]
    return not times or max(times) >= cutoff


def _floored_trim(
    signals: Iterable[dict], window: int, floor: int, now: datetime | None = None,
    delivered_ids: set[str] | None = None,
) -> tuple[list[dict], list[dict], int]:
    """Keep a newest-first window while reserving active slots per live channel.

    A newly delivered retired record stays for this sync so the landscape can
    classify its supersede. On the next sync it is archived before any active
    record is considered for eviction. Retired records never earn floor slots.
    """
    delivered_ids = delivered_ids or set()
    ordered = sorted(
        signals,
        key=lambda s: (s.get("updated_seq", 0), s.get("id", "")),
        reverse=True,
    )

    stale_retired = [
        signal for signal in ordered
        if signal.get("status", "active") != "active"
        and signal.get("id") not in delivered_ids
    ]
    current_retired = [
        signal for signal in ordered
        if signal.get("status", "active") != "active"
        and signal.get("id") in delivered_ids
    ]
    active = [
        signal for signal in ordered if signal.get("status", "active") == "active"
    ]
    candidates = current_retired + active
    if len(candidates) <= window:
        return sorted(candidates, key=lambda s: (s.get("updated_seq", 0), s.get("id", "")), reverse=True), stale_retired, 0

    channels: dict[object, list[dict]] = {}
    for signal in active:
        channels.setdefault(signal.get("channel"), []).append(signal)

    # A dead channel neither receives protection nor dilutes anyone else's: it
    # leaves the denominator too. Otherwise twenty paused channels would shrink a
    # live quiet channel's floor toward zero.
    cutoff = (now or datetime.now(timezone.utc)).astimezone(timezone.utc) - timedelta(days=FLOOR_LIVENESS_DAYS)
    live = [signals for signals in channels.values() if _channel_is_live(signals, cutoff)]
    active_slots = max(0, window - len(current_retired))
    effective_floor = min(floor, active_slots // max(1, len(live)))
    protected_ids: set[object] = set()
    for channel_signals in live:
        protected_ids.update(
            signal.get("id") for signal in channel_signals[:effective_floor]
        )

    protected = [signal for signal in active if signal.get("id") in protected_ids]
    unprotected = [signal for signal in active if signal.get("id") not in protected_ids]
    kept = sorted(
        current_retired + protected + unprotected[: active_slots - len(protected)],
        key=lambda s: (s.get("updated_seq", 0), s.get("id", "")),
        reverse=True,
    )
    kept_ids = {signal.get("id") for signal in kept}
    evicted = [signal for signal in ordered if signal.get("id") not in kept_ids]
    plain_kept_ids = {signal.get("id") for signal in candidates[:window]}
    floor_protected_count = sum(
        signal.get("id") not in plain_kept_ids for signal in kept
    )
    return kept, evicted, floor_protected_count


def main() -> None:
    argv = _parse_argv(sys.argv[1:])

    url = (argv.get("url") or os.environ.get("AMBYT_URL") or "").strip()
    grant = (argv.get("grant") or os.environ.get("AMBYT_SYNC_GRANT") or "").strip()
    token = (argv.get("token") or os.environ.get("AMBYT_TOKEN") or "").strip()

    if not url:
        _die("AMBYT_URL must be set (or passed via --url)")
    if not grant and not token:
        _die(
            "No credential. Set AMBYT_SYNC_GRANT (primary) or AMBYT_TOKEN "
            "(escape hatch), or pass --grant / --token for manual runs."
        )
    if grant and token:
        print(
            "warning: both AMBYT_SYNC_GRANT and AMBYT_TOKEN supplied; using grant.",
            file=sys.stderr,
        )

    if grant:
        credential = grant
        path = "/sync/signals"
    else:
        credential = token
        path = "/signals"

    base_url = url.rstrip("/")
    if base_url.endswith("/mcp"):
        base_url = base_url[:-4].rstrip("/")

    state, corrupt = _load_state()
    _refresh_deadline_index()
    signals_by_id: dict[str, dict] = {
        s["id"]: s for s in state.get("signals", []) if "id" in s
    }
    cursor = state.get("cursor")
    prior_last_new = state.get("last_new_signal_at")
    prior_last_sync = state.get("last_sync")
    archived: set[str] | None = None  # read lazily, only if a signal is missing from state
    installed = _installed_version()

    new_count = 0
    reupdated_count = 0
    returned_count = 0
    superseded_count = 0
    delivered_ids: set[str] = set()
    next_cursor = cursor
    pages = 0
    while True:
        page = _fetch_page(base_url, path, credential, next_cursor, installed)
        for s in page.get("signals", []):
            sid = s.get("id")
            if not sid:
                continue
            delivered_ids.add(sid)
            existing = signals_by_id.get(sid)
            if existing is None:
                signals_by_id[sid] = s
                if archived is None:
                    archived = _archived_ids()
                if _is_returning(s, archived, prior_last_sync):
                    reupdated_count += 1
                    returned_count += 1
                else:
                    new_count += 1
            elif s.get("updated_seq", 0) > existing.get("updated_seq", 0):
                signals_by_id[sid] = s
                reupdated_count += 1
            if s.get("status", "active") != "active":
                superseded_count += 1
        next_cursor = page.get("next_cursor") or next_cursor
        pages += 1
        if not page.get("has_more"):
            break
        if pages >= MAX_PAGES:
            _die(f"aborted after {MAX_PAGES} pages; cursor may be wrong")

    now = _iso_now()
    prefix = "restored from backup; " if corrupt else ""

    STATE_DIR.mkdir(parents=True, exist_ok=True)  # ensure the state dir exists before writing

    stale_retired_present = any(
        signal.get("status", "active") != "active"
        and signal.get("id") not in delivered_ids
        for signal in signals_by_id.values()
    )
    if new_count == 0 and reupdated_count == 0 and not stale_retired_present:
        state["version"] = 1
        state["last_sync"] = now
        if next_cursor:
            state["cursor"] = next_cursor
        # preserve existing last_new_signal_at untouched
        STATE_PATH.write_text(json.dumps(state, indent=2))
        last_new = prior_last_new or "never"
        print(
            f"{prefix}synced 0 new, 0 re-updated, {superseded_count} superseded, "
            f"cursor={state.get('cursor')}, last_new_signal_at={last_new}"
        )
        return

    trimmed, evicted, floor_protected = _floored_trim(
        signals_by_id.values(), WINDOW, FLOOR, delivered_ids=delivered_ids
    )

    if evicted:
        _archive_evicted(evicted, now)  # before the state write — never delete un-archived

    new_state = {
        "version": 1,
        "last_sync": now,
        "last_new_signal_at": now if new_count else prior_last_new,
        "cursor": next_cursor,
        "signals": trimmed,
    }
    STATE_PATH.write_text(json.dumps(new_state, indent=2))
    archived_segment = f", archived {len(evicted)}" if evicted else ""
    floor_segment = f", floor protected {floor_protected}" if floor_protected else ""
    returned_segment = f", returned {returned_count}" if returned_count else ""
    last_new = now if new_count else (prior_last_new or "never")
    print(
        f"{prefix}synced {new_count} new, {reupdated_count} re-updated, "
        f"{superseded_count} superseded{returned_segment}{archived_segment}{floor_segment}, "
        f"cursor={next_cursor}, last_new_signal_at={last_new}"
    )


if __name__ == "__main__":
    main()
