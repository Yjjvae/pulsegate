#!/usr/bin/env python3
"""A3.3 fixed-slot scheduler/replay core; no network, sleeps, subprocesses or faults."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

NS = 1_000_000_000
PERIOD = NS
DEADLINE = 5 * NS
STABLE_SLOTS = 10
MAX_SLOTS = 14400       # Four hours of predeclared 1 Hz samples.
MAX_BYTES = 64 * 1024**2
DEMO_SHA = hashlib.sha256(b"hello from mock upstream\n").hexdigest()


class EvidenceError(ValueError):
    """Malformed or contradictory input, not an observed service failure."""


def need(ok, message):
    if not ok:
        raise EvidenceError(message)


def natural(x):
    return type(x) is int and x >= 0


def digest(b):
    return hashlib.sha256(b).hexdigest()


def hex64(v):
    return type(v) is str and re.fullmatch(r"[a-f0-9]{64}", v) is not None


def alias(v):
    return type(v) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", v) is not None


def exact(x, keys, what):
    need(type(x) is dict and set(x) == set(keys), "invalid " + what + " fields")


def labels(xs, what, nonempty=True):
    need(type(xs) is list and all(alias(v) for v in xs) and len(xs) == len(set(xs))
         and (bool(xs) or not nonempty), "invalid " + what)


def strict_json(text):
    def pairs(items):
        d = {}
        for k, v in items:
            need(k not in d, "duplicate JSON key")
            d[k] = v
        return d
    def bad_constant(value):
        raise EvidenceError("non-finite JSON number")
    return json.loads(text, object_pairs_hook=pairs, parse_constant=bad_constant)


def anchor(x):
    exact(x, ("mono_before_ns", "utc_ns", "mono_after_ns"), "UTC anchor")
    need(all(natural(v) for v in x.values()), "negative/noninteger anchor")
    lo, hi = x["mono_before_ns"], x["mono_after_ns"]
    need(lo <= hi and hi - lo <= 10_000_000, "UTC anchor bracket exceeds 10ms")
    return x


def anchor_offset(x):
    return x["utc_ns"] - (x["mono_before_ns"] + x["mono_after_ns"]) // 2


def freeze_tree(value):
    if type(value) is dict:
        return MappingProxyType({k:freeze_tree(v) for k,v in value.items()})
    if type(value) is list:
        return tuple(freeze_tree(v) for v in value)
    return value


@dataclass(frozen=True, init=False, slots=True)
class Plan:
    _canonical: bytes
    _raw: object

    def __init__(self, *args, **kwargs):
        raise EvidenceError("construct Plan only by validated Plan.parse")

    @property
    def raw(self):
        # Deep read-only snapshot, safe for frequent polling. No repeated
        # JSON copies; use to_dict() for explicit serialization only.
        return self._raw

    def to_dict(self):
        return strict_json(self._canonical.decode("utf-8"))

    @classmethod
    def parse(cls, raw):
        exact(raw, ("schema", "run_id", "probe", "probe_lock_sha256", "boot_sha256",
                    "t0_ns", "slots", "period_ns", "deadline_ns",
                    "max_start_lateness_ns", "max_deadline_dispatch_lateness_ns",
                    "max_cancel_ack_lateness_ns", "utc_anchor",
                    "max_utc_shift_ns", "assertions", "instance_aliases",
                    "operation_kind", "operation_assertions"), "plan")
        need(type(raw["schema"]) is int and raw["schema"] == 1 and alias(raw["run_id"]),
             "plan schema/opaque run alias")
        need(raw["probe"] in ("demo_exact", "business_read"), "probe kind")
        need(hex64(raw["probe_lock_sha256"]) and hex64(raw["boot_sha256"]),
             "missing fixed probe/boot digest")
        need(type(raw["period_ns"]) is int and raw["period_ns"] == PERIOD
             and type(raw["deadline_ns"]) is int and raw["deadline_ns"] == DEADLINE,
             "A3.3 period/deadline must be exactly 1s/5s")
        for k, limit in (("max_start_lateness_ns", PERIOD),
                         ("max_deadline_dispatch_lateness_ns", PERIOD),
                         ("max_cancel_ack_lateness_ns", 2 * NS),
                         ("max_utc_shift_ns", NS)):
            need(natural(raw[k]) and 0 < raw[k] <= limit, "invalid prelocked " + k)
        need(natural(raw["slots"]) and 1 <= raw["slots"] <= MAX_SLOTS
             and natural(raw["t0_ns"]), "invalid slot count/origin")
        need(0 <= raw["t0_ns"] - anchor(raw["utc_anchor"])["mono_after_ns"] <= PERIOD,
             "UTC anchor must immediately precede schedule origin")
        labels(raw["assertions"], "assertion labels")
        if raw["probe"] == "demo_exact":
            need(raw["assertions"] == ["body_exact"], "demo must have exact body assertion")
        labels(raw["instance_aliases"], "instance aliases", False)
        need(raw["operation_kind"] in ("none", "normal_switch", "bad_release_rollback",
                                       "fault_recovery", "manual_recovery"), "operation kind")
        labels(raw["operation_assertions"], "operation assertions",
               raw["operation_kind"] != "none")
        need(raw["operation_kind"] != "none" or raw["operation_assertions"] == [],
             "operation assertion without operation")
        need(raw["max_cancel_ack_lateness_ns"] >= raw["max_deadline_dispatch_lateness_ns"],
             "cancel ack budget smaller than dispatch budget")
        # Preserve validated insertion order for serialization; store only
        # immutable bytes and recursively immutable values, never caller's dict.
        encoded=json.dumps(raw, ensure_ascii=False, allow_nan=False,
                           separators=(",",":")).encode("utf-8")
        obj=object.__new__(cls)
        object.__setattr__(obj,"_canonical",encoded)
        object.__setattr__(obj,"_raw",freeze_tree(strict_json(encoded.decode("utf-8"))))
        return obj

    def scheduled(self, slot):
        need(type(slot) is int and 0 <= slot < self.raw["slots"], "slot outside lock")
        return self.raw["t0_ns"] + slot * PERIOD

    def deadline(self, slot):
        return self.scheduled(slot) + DEADLINE

    def launch_limit(self, slot):
        return self.scheduled(slot) + self.raw["max_start_lateness_ns"]

    def request_id(self, slot):
        self.scheduled(slot)
        return f"{self.raw['run_id']}-{slot:06d}"

    @property
    def schedule_end(self):
        return self.raw["t0_ns"] + self.raw["slots"] * PERIOD


def checked_plan(plan):
    # Public entry points revalidate immutable canonical bytes once and own
    # a fresh immutable Plan. Reject bypassed construction/altered fields.
    need(type(plan) is Plan and isinstance(getattr(plan,"_canonical",None),bytes)
         and isinstance(getattr(plan,"_raw",None),MappingProxyType),"unvalidated Plan")
    verified=Plan.parse(plan.to_dict())
    need(plan.raw==verified.raw,"inconsistent immutable Plan")
    return verified


def bool_assertions(value, wanted):
    need(type(value) is dict and set(value) == set(wanted)
         and all(type(v) is bool for v in value.values()), "assertion set/type differs from lock")


def initial_rows(plan):
    return [dict(slot=i, request_id=plan.request_id(i),
                 planned_ns=plan.scheduled(i), deadline_ns=plan.deadline(i),
                 start_ns=None, miss_ns=None, deadline_event_ns=None,
                 cancel_begin_ns=None, cancel=None, result=None) for i in range(plan.raw["slots"])]


def apply_slot(plan, rows, e):
    """Validate a raw slot event into the row, without inferring success."""
    kind = e["event"]
    base = {"seq", "at_ns", "event", "slot", "request_id"}
    extra = {
        "start": set(),
        "miss": {"reason"},
        "deadline": set(),
        "cancel_begin": set(),
        "cancel_ack": {"closed"},
        "result": {"kind", "http_status", "instance", "assertions", "body_sha256"},
    }
    need(kind in extra, "unknown slot event")
    exact(e, base | extra[kind], kind)
    i = e["slot"]
    plan.scheduled(i)
    row, now = rows[i], e["at_ns"]
    need(e["request_id"] == row["request_id"], "request identity mismatch")
    if kind == "start":
        need(row["start_ns"] is None and row["miss_ns"] is None
             and row["result"] is None and row["deadline_event_ns"] is None,
             "duplicate/contradictory start")
        need(row["planned_ns"] <= now < plan.launch_limit(i), "start outside prelocked launch slot")
        row["start_ns"] = now
    elif kind == "miss":
        need(row["start_ns"] is None and row["miss_ns"] is None
             and row["result"] is None and row["deadline_event_ns"] is None,
             "miss conflicts with request")
        need(now >= plan.launch_limit(i), "premature missed slot")
        need(e["reason"] == "launch_window_elapsed", "unknown miss reason")
        row["miss_ns"] = now
    else:
        need(row["start_ns"] is not None and now >= row["start_ns"],
             "request event without actual start")
        if kind == "deadline":
            need(row["deadline_event_ns"] is None and now >= row["deadline_ns"],
                 "duplicate/premature deadline")
            # A completed on-time result before timer dispatch is not pending.
            need(row["result"] is None, "deadline after completed result")
            row["deadline_event_ns"] = now
        elif kind == "cancel_begin":
            need(row["deadline_event_ns"] is not None and row["cancel_begin_ns"] is None
                 and now >= row["deadline_event_ns"], "actual cancellation without unique logical deadline")
            row["cancel_begin_ns"] = now
        elif kind == "cancel_ack":
            need(row["cancel_begin_ns"] is not None and row["cancel"] is None
                 and now >= row["cancel_begin_ns"] and type(e["closed"]) is bool,
                 "cancel ack without unique actual cancellation")
            row["cancel"] = dict(at_ns=now, closed=e["closed"])
        else:
            need(row["result"] is None, "duplicate request result/retry")
            need(type(e["kind"]) is str and e["kind"] in ("response", "transport_error", "adapter_error"),
                 "unknown result kind")
            status, instance, sha = e["http_status"], e["instance"], e["body_sha256"]
            need(instance is None or type(instance) is str and instance in plan.raw["instance_aliases"],
                 "unregistered instance alias")
            need(sha is None or hex64(sha), "invalid body SHA")
            if e["kind"] == "response":
                need(type(status) is int and 100 <= status <= 599, "response without HTTP status")
                bool_assertions(e["assertions"], plan.raw["assertions"])
                if plan.raw["probe"] == "demo_exact" and status == 200:
                    need(hex64(sha), "demo 200 missing actual body digest")
                    need(e["assertions"]["body_exact"] == (sha == DEMO_SHA),
                         "demo exact-byte assertion contradicts digest")
            else:
                # A header may have been received before a failure; its status is
                # diagnostic only. No complete-body assertion from partial I/O.
                need(status is None or type(status) is int and 100 <= status <= 599,
                     "invalid partial HTTP status")
                need(e["assertions"] is None and sha is None,
                     "transport/adapter failure claimed full-body proof")
            # All values are validated atoms except the exact bool assertion
            # map; snapshot it independently, never borrow caller storage.
            row["result"] = {k: e[k] for k in ("at_ns", "kind", "http_status", "instance",
                                               "assertions", "body_sha256")}
            if e["assertions"] is not None:
                row["result"]["assertions"] = e["assertions"].copy()


class FixedScheduler:
    """Pure dispatcher contract; calls never sleep or make a request.

    poll(now) emits due launch candidates and records every overdue miss and
    deadline event. A caller must invoke start(slot, actual_dispatch_ns) only
    immediately before dispatch; a returned candidate is NOT an actual start.
    Finish callbacks are journaled in observation order. Adapter cancellation
    is external and must acknowledge transport closure with cancel_ack.
    """
    __slots__=("_plan","_rows","_events","_last_ns","_started_slot",
               "_next_slot","_pending","_sealed")

    @property
    def plan(self):
        return self._plan

    @property
    def last_ns(self):
        return self._last_ns

    @property
    def rows(self):
        # Diagnostic copy only, not mutable scheduling state.
        return strict_json(json.dumps(self._rows))

    def events_since(self, cursor):
        need(type(cursor) is int and 0 <= cursor <= len(self._events), "invalid journal cursor")
        return strict_json(json.dumps(self._events[cursor:]))

    @property
    def events(self):
        return self.events_since(0)

    def __init__(self, plan):
        self._plan = checked_plan(plan)
        plan = self._plan
        self._rows = initial_rows(plan)
        self._events = []
        self._last_ns = plan.raw["utc_anchor"]["mono_after_ns"]
        self._started_slot = -1
        self._next_slot = 0
        self._pending = set()
        self._sealed = False

    def _clock(self, now):
        need(not self._sealed and natural(now) and now >= self._last_ns,
             "scheduler monotonic clock reversed or sealed")
        self._last_ns = now

    def _put(self, event_kind, i, now, **kwargs):
        self._clock(now)
        e = dict(seq=len(self._events), at_ns=now, event=event_kind, slot=i,
                 request_id=self._plan.request_id(i), **kwargs)
        if event_kind == "start":
            need(i > self._started_slot and i == self._next_slot, "actual starts not in slot order")
        apply_slot(self._plan, self._rows, e)
        # Preserve the validated observed event separately from scheduling
        # state and from the mutable adapter argument. Other values are atoms.
        if event_kind == "result" and e["assertions"] is not None:
            e["assertions"] = e["assertions"].copy()
        if event_kind == "start":
            self._started_slot = i
            self._next_slot += 1
            self._pending.add(i)
        elif event_kind == "miss":
            self._next_slot += 1
        elif event_kind in ("result", "deadline"):
            self._pending.discard(i)
        self._events.append(e)

    def poll(self, now):
        self._clock(now)
        cancel, launch = [], []
        # Expire each independently. Deadline action is recorded before the
        # next launch; the adapter may process pending completed callbacks
        # before poll at the same timestamp, never after accepting expiration.
        for i in sorted(self._pending):
            r = self._rows[i]
            if now >= r["deadline_ns"]:
                self._put("deadline", i, now)
                cancel.append(i)
        # At most a bounded number of pending requests and one due new slot;
        # skip overdue slots exactly once, without an O(total_slots) poll.
        while self._next_slot < len(self._rows):
            i = self._next_slot
            r = self._rows[i]
            if now >= self._plan.launch_limit(i):
                self._put("miss", i, now, reason="launch_window_elapsed")
            elif r["planned_ns"] <= now:
                launch.append(dict(slot=i, request_id=r["request_id"],
                                   planned_ns=r["planned_ns"], deadline_ns=r["deadline_ns"]))
                break
            else:
                break
        need(len(launch) <= 1, "overlapping launch windows")
        return dict(launch=launch, cancel=cancel)

    def start(self, slot, now):
        self._put("start", slot, now)

    def result(self, slot, now, *, kind, http_status=None, instance=None,
               assertions=None, body_sha256=None):
        self._put("result", slot, now, kind=kind, http_status=http_status,
                  instance=instance, assertions=assertions, body_sha256=body_sha256)

    def cancel_begin(self, slot, now):
        # Adapter records immediately before actual owned transport cancel;
        # poll's logical deadline is not actual transport cancellation.
        self._put("cancel_begin", slot, now)

    def cancel_ack(self, slot, now, *, closed):
        self._put("cancel_ack", slot, now, closed=closed)

    def operation_begin(self, now):
        self._clock(now)
        need(self._plan.raw["operation_kind"] != "none"
             and not any(x["event"] == "operation_begin" for x in self._events),
             "operation begin outside plan or duplicate")
        self._events.append(dict(seq=len(self._events), at_ns=now, event="operation_begin"))

    def operation_end(self, now, checks):
        self._clock(now)
        bool_assertions(checks, self._plan.raw["operation_assertions"])
        need(any(x["event"] == "operation_begin" for x in self._events)
             and not any(x["event"] == "operation_end" for x in self._events),
             "operation end without unique begin")
        self._events.append(dict(seq=len(self._events), at_ns=now,
                                event="operation_end", checks=checks.copy()))

    def seal(self, now, end_anchor, *, all_owned_requests_settled, boot_sha256):
        self._clock(now)
        need(type(all_owned_requests_settled) is bool and hex64(boot_sha256),
             "invalid seal completion/boot proof")
        anchor(end_anchor)
        self._events.append(dict(seq=len(self._events), at_ns=now, event="seal",
                                utc_anchor=end_anchor.copy(), boot_sha256=boot_sha256,
                                all_owned_requests_settled=all_owned_requests_settled))
        self._sealed = True
        return json.loads(json.dumps(self._events))


def classify(plan, row):
    """A scored slot and instrumentation quality facts, both retained."""
    r = row.copy()
    at, end, deadline = r["start_ns"], r["result"], r["deadline_ns"]
    expired, cb, ca = r["deadline_event_ns"], r["cancel_begin_ns"], r["cancel"]
    issues = []
    if r["miss_ns"] is not None:
        state, reason = "failure", "missed_launch_slot"
        scored_end, actual_end = None, None
        issues.append("missed_launch_slot")
    elif at is None:
        state, reason = "unknown", "unrecorded_slot"
        scored_end, actual_end = None, None
        issues.append("unrecorded_slot")
    elif expired is not None or (end is not None and end["at_ns"] > deadline):
        state, reason = "failure", "absolute_deadline"
        scored_end = deadline
        actual_end = ca["at_ns"] if ca and ca["closed"] else end["at_ns"] if end is not None else None
        if expired is None:
            issues.append("deadline_not_dispatched")
        else:
            if expired - deadline > plan.raw["max_deadline_dispatch_lateness_ns"]:
                issues.append("deadline_decision_late")
            if cb is None:
                issues.append("cancel_invocation_unproved")
            elif cb - deadline > plan.raw["max_deadline_dispatch_lateness_ns"]:
                issues.append("deadline_dispatch_late")
            if ca is None or not ca["closed"]:
                issues.append("transport_closure_unproved")
            elif ca["at_ns"] - deadline > plan.raw["max_cancel_ack_lateness_ns"]:
                issues.append("cancel_ack_late")
    elif end is None:
        state, reason = "unknown", "unfinished_request_without_deadline"
        scored_end, actual_end = None, None
        issues.append(reason)
    else:
        scored_end = actual_end = end["at_ns"]
        if end["kind"] == "adapter_error":
            state, reason = "failure", "adapter_error"
            issues.append(reason)
        elif end["kind"] != "response":
            state, reason = "failure", "transport_error"
        elif end["http_status"] != 200:
            state, reason = "failure", "http_non_200"
        elif not all(end["assertions"].values()):
            state, reason = "failure", "business_assertion_failed"
        else:
            state, reason = "success", "complete_correct"
    # No inference from a missing interval, timeout, or instance alias.
    r.update(state=state, reason=reason, scored_end_ns=scored_end,
             actual_end_ns=actual_end, issues=issues,
             launch_lateness_ns=at - r["planned_ns"] if at is not None else None,
             completion_after_deadline=bool(end is not None and end["at_ns"] > deadline),
             deadline_decision_lateness_ns=expired - deadline if expired is not None else None,
             deadline_dispatch_lateness_ns=cb - deadline if cb is not None else None,
             instance= end["instance"] if end is not None else None)
    return r


def failure_segments(rows):
    out = []
    active = []
    previous_unknown, gap_before = False, False
    for r in rows:
        if r["state"] == "failure":
            if not active:gap_before = previous_unknown
            active.append(r)
            previous_unknown = False
            continue
        if active:
            first, last = active[0], active[-1]
            closed = r["state"] == "success"
            out.append(dict(status="closed" if closed and not gap_before else "evidence_insufficient",
                            first_slot=first["slot"], last_slot=last["slot"],
                            first_planned_ns=first["planned_ns"], last_planned_ns=last["planned_ns"],
                            failure_slots=len(active),
                            next_success_slot=r["slot"] if closed else None,
                            estimated_span_ns=(r["planned_ns"] if closed else
                                               last["planned_ns"]) - first["planned_ns"]))
            active = []
        previous_unknown = r["state"] == "unknown"
    if active:
        first, last = active[0], active[-1]
        out.append(dict(status="evidence_insufficient" if gap_before else "open", first_slot=first["slot"], last_slot=last["slot"],
                        first_planned_ns=first["planned_ns"], last_planned_ns=last["planned_ns"],
                        failure_slots=len(active), next_success_slot=None,
                        estimated_span_ns=last["planned_ns"] - first["planned_ns"]))
    return out


def stable_windows(rows):
    out, current, streak = [], None, []
    previous_unknown = False
    for r in rows:
        if r["state"] == "failure":
            if current is None:
                current = dict(first_failure_slot=r["slot"],
                               first_failure_planned_ns=r["planned_ns"],
                               first_success_slot=None, first_success_completed_ns=None,
                               first_success_elapsed_ns=None, earliest_success_completion_ns=None,
                               earliest_success_completion_slot=None, evidence_gap=previous_unknown)
            streak = []
        elif r["state"] == "unknown":
            if current is not None:
                current["evidence_gap"] = True
            streak = []
        elif current is not None:
            if current["first_success_slot"] is None:
                current.update(first_success_slot=r["slot"],
                               first_success_completed_ns=r["scored_end_ns"],
                               first_success_elapsed_ns=r["scored_end_ns"] -
                               current["first_failure_planned_ns"])
            if current["earliest_success_completion_ns"] is None or r["scored_end_ns"] < current["earliest_success_completion_ns"]:
                current.update(earliest_success_completion_ns=r["scored_end_ns"],
                               earliest_success_completion_slot=r["slot"])
            streak.append(r)
            if len(streak) == STABLE_SLOTS:
                first = streak[0]
                current.update(status="evidence_insufficient" if current["evidence_gap"] else "closed",
                               stable_start_slot=first["slot"],
                               stable_start_completed_ns=first["scored_end_ns"],
                               stable_elapsed_ns=None if current["evidence_gap"] else
                               first["scored_end_ns"] - current["first_failure_planned_ns"],
                               confirmed_by_slot=streak[-1]["slot"],
                               confirmation_completed_ns=max(x["scored_end_ns"] for x in streak),
                               consecutive_success_slots=STABLE_SLOTS)
                out.append(current)
                current, streak = None, []
        previous_unknown = r["state"] == "unknown"
    if current is not None:
        current.update(status="evidence_insufficient" if current["evidence_gap"] else "open",
                       stable_start_slot=None, stable_start_completed_ns=None,
                       stable_elapsed_ns=None, confirmed_by_slot=None,
                       confirmation_completed_ns=None, consecutive_success_slots=len(streak))
        out.append(current)
    return out


def analyze(plan, events):
    plan=checked_plan(plan)
    rows = initial_rows(plan)
    issues, last_ns, last_start = [], plan.raw["utc_anchor"]["mono_after_ns"], -1
    sealed, op_begin, op_end = None, None, None
    need(type(events) is list and len(events) <= plan.raw["slots"] * 6 + 3,
         "journal count exceeds bounded format")
    # Pure replay owns a deep input snapshot, so later adapter/caller edits
    # cannot change already-derived evidence/report values. Never normalize
    # before checking strict types. Caller must not concurrently mutate
    # during the snapshot itself (single-threaded core contract).
    events=copy.deepcopy(events)
    for seq, e in enumerate(events):
        need(type(e) is dict and {"seq", "at_ns", "event"} <= set(e)
             and type(e["seq"]) is int and e["seq"] == seq
             and natural(e["at_ns"]) and e["at_ns"] >= last_ns
             and type(e["event"]) is str and sealed is None,
             "event sequence/time/after-seal contradiction")
        now, kind = e["at_ns"], e["event"]
        last_ns = now
        if kind == "operation_begin":
            exact(e, ("seq", "at_ns", "event"), kind)
            need(plan.raw["operation_kind"] != "none" and op_begin is None,
                 "duplicate/unplanned operation")
            op_begin = now
        elif kind == "operation_end":
            exact(e, ("seq", "at_ns", "event", "checks"), kind)
            need(op_begin is not None and op_end is None and now >= op_begin,
                 "operation end without unique start")
            bool_assertions(e["checks"], plan.raw["operation_assertions"])
            op_end = dict(e,checks=e["checks"].copy())
        elif kind == "seal":
            exact(e, ("seq", "at_ns", "event", "utc_anchor", "boot_sha256",
                      "all_owned_requests_settled"), kind)
            need(hex64(e["boot_sha256"]) and type(e["all_owned_requests_settled"]) is bool,
                 "seal identity/type")
            need(0 <= now - anchor(e["utc_anchor"])["mono_after_ns"] <= PERIOD
                 and e["utc_anchor"]["mono_before_ns"] >= plan.raw["t0_ns"],
                 "end UTC anchor outside observed schedule")
            sealed = dict(e,utc_anchor=e["utc_anchor"].copy())
        else:
            apply_slot(plan, rows, e)
            if kind == "start":
                need(e["slot"] > last_start, "actual start sequence not increasing")
                last_start = e["slot"]
    rows = [classify(plan, r) for r in rows]
    same_boot=sealed is not None and sealed["boot_sha256"] == plan.raw["boot_sha256"]
    if sealed is None:
        issues.append("journal_unsealed")
        clock = None
    else:
        if sealed["at_ns"] < plan.schedule_end:
            issues.append("schedule_ended_early")
        if not sealed["all_owned_requests_settled"]:
            issues.append("owned_requests_unsettled")
        if not same_boot:
            issues.append("boot_changed")
        begin, end = dict(plan.raw["utc_anchor"]), sealed["utc_anchor"]
        shift = anchor_offset(end) - anchor_offset(begin)
        bound = ((begin["mono_after_ns"] - begin["mono_before_ns"] +
                  end["mono_after_ns"] - end["mono_before_ns"] + 1) // 2)
        utc_ok = same_boot and abs(shift) + bound <= plan.raw["max_utc_shift_ns"]
        clock = dict(start_anchor=begin, end_anchor=end, offset_shift_ns=shift if same_boot else None,
                     endpoint_bracket_bound_ns=bound, utc_correlation_available=utc_ok,
                     limitation="monotonic scoring only; endpoint anchors estimate UTC mapping, not server time or proof against intermediate clock adjustments")
        if not utc_ok:
            issues.append("utc_correlation_unproved")
    for r in rows:
        if r["issues"]:
            issues.extend(f"slot:{r['slot']}:{x}" for x in r["issues"])
    offset = anchor_offset(plan.raw["utc_anchor"]) if clock and clock["utc_correlation_available"] else None
    for r in rows:
        r["utc_estimate_ns"] = {k: r[k] + offset if offset is not None and r[k] is not None else None
                                for k in ("planned_ns", "start_ns", "actual_end_ns", "scored_end_ns")}
    counts = {k: sum(r["state"] == k for r in rows) for k in ("success", "failure", "unknown")}
    failures = {}
    for r in rows:
        if r["state"] == "failure":
            failures[r["reason"]] = failures.get(r["reason"], 0) + 1
    started_failures = sum(r["state"] == "failure" and r["start_ns"] is not None for r in rows)
    segments = failure_segments(rows)
    windows = stable_windows(rows)
    if not same_boot:
        # Do not elevate syntactically complete arithmetic to an actual
        # duration when the common monotonic boot is unconfirmed.
        for segment in segments:segment["status"]="evidence_insufficient"
        for window in windows:
            window["status"]="evidence_insufficient"
            window["stable_elapsed_ns"]=None
            window["first_success_elapsed_ns"]=None
    operation = None
    if plan.raw["operation_kind"] != "none":
        target = {"normal_switch": 30, "bad_release_rollback": 60}.get(plan.raw["operation_kind"])
        verified = op_end is not None and all(op_end["checks"].values())
        elapsed = op_end["at_ns"] - op_begin if op_end is not None else None
        op_in_window=op_begin is not None and op_end is not None and plan.raw["t0_ns"] <= op_begin <= op_end["at_ns"] <= plan.schedule_end
        op_same_boot=sealed is not None and sealed["boot_sha256"] == plan.raw["boot_sha256"]
        operation = dict(kind=plan.raw["operation_kind"], begin_ns=op_begin,
                         verification_end_ns=op_end["at_ns"] if op_end else None,
                         verified=verified, checks=op_end["checks"] if op_end else None,
                         elapsed_ns=elapsed if op_same_boot else None,
                         suggested_target_seconds=target,
                         timeline_within_sampling_window=op_in_window,
                         same_boot_confirmed=op_same_boot,
                         within_suggested_target=(elapsed <= target * NS)
                         if verified and target is not None and op_in_window and op_same_boot else None,
                         scope="operation elapsed to verification; not continuous service unavailability or release gate")
        if op_begin is None or op_end is None:
            issues.append("operation_timeline_incomplete")
        elif not op_in_window:
            issues.append("operation_outside_sampling_window")
    evidence_complete = not issues
    closed = [x for x in segments if x["status"] == "closed"]
    return dict(schema=1, run_id=plan.raw["run_id"], probe=plan.raw["probe"],
                plan=plan.to_dict(), evidence_complete=evidence_complete, quality_issues=issues,
                sampling_continuity_available=same_boot and all(r["start_ns"] is not None for r in rows),
                monotonic_timing_available=same_boot,
                counts=counts, failure_counts_by_reason=dict(sorted(failures.items())),
                started_requests=sum(r["start_ns"] is not None for r in rows),
                failed_started_requests=started_failures,
                missed_launch_slots=failures.get("missed_launch_slot", 0),
                slots=rows, clock=clock,
                max_launch_lateness_ns_observed=max((r["launch_lateness_ns"] for r in rows
                                                     if r["launch_lateness_ns"] is not None), default=None),
                observed_zero_failures=evidence_complete and counts["failure"] == 0,
                failure_segments=segments,
                max_closed_failure_segment=dict(
                    failure_slots=max(x["failure_slots"] for x in closed),
                    estimated_span_ns=max(x["estimated_span_ns"] for x in closed)) if closed else None,
                stable_recovery_windows=windows if counts["failure"] else None,
                success_without_instance=sum(r["state"] == "success" and r["instance"] is None for r in rows),
                operation=operation, continuous_unavailability_seconds=None,
                release_gate_passed=False,
                limitations=["sampling estimates, never continuous unreachability",
                             "no failures observed cannot rule out subsecond interruption",
                             "ten consecutive slots confirm the first slot completion; other nine do not extend recovery endpoint",
                             "instance aliases need independent service log confirmation",
                             "pure core does not establish actual runtime dispatch, cancellation, fault, transfer or business evidence"])


def read_small(path):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_BYTES,
         "input must be bounded regular file")
    data = path.read_bytes()
    need(len(data) <= MAX_BYTES, "input exceeds cap")
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="read plan JSON and append-only journal JSONL; stdout only")
    r.add_argument("--plan", type=Path, required=True)
    r.add_argument("--plan-sha256", required=True)
    r.add_argument("--journal", type=Path, required=True)
    r.add_argument("--journal-sha256")
    a = ap.parse_args(argv)
    try:
        plan_bytes, journal_bytes = read_small(a.plan), read_small(a.journal)
        need(hex64(a.plan_sha256) and digest(plan_bytes) == a.plan_sha256, "plan lock SHA mismatch")
        need(a.journal_sha256 is None or hex64(a.journal_sha256)
             and digest(journal_bytes) == a.journal_sha256, "journal lock SHA mismatch")
        plan = Plan.parse(strict_json(plan_bytes.decode("utf-8")))
        lines = journal_bytes.decode("utf-8").splitlines()
        need(len(lines) <= plan.raw["slots"] * 6 + 3 and all(line.strip() for line in lines),
             "blank/oversized journal")
        events = [strict_json(line) for line in lines]
        report = analyze(plan, events)
        report.update(plan_sha256=digest(plan_bytes), journal_sha256=digest(journal_bytes))
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if report["evidence_complete"] else 2
    except (ValueError, UnicodeError, OSError, TypeError, KeyError, RecursionError) as exc:
        # Do not echo input values, real paths or body/header contents.
        print(json.dumps(dict(error=type(exc).__name__, evidence_complete=False,
                              release_gate_passed=False)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
