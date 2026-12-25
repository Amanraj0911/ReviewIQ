"""Internal optional evidence allocation. Inputs are verified hunks, hits and pinned lines."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from .evidence import MAX_CATALOG_LINES
from .index import MAX_CHARS, MAX_LINES
from .source_blocks import Boundaries, Span


EXISTING = "existing-v1"
ADAPTIVE = "adaptive-v1"


def policy(value):
    if type(value) is not str or value not in (EXISTING, ADAPTIVE):
        raise ValueError("Unknown evidence allocation policy.")
    return value


@dataclass(frozen=True)
class Block:
    side: str
    path: str
    span: Span

    def keys(self):
        return [(self.side, self.path, n) for n in range(self.span.start, self.span.end + 1)]

    @property
    def test(self):
        path = PurePosixPath(self.path.lower())
        return ("tests" in path.parts or "test" in path.parts or path.stem.startswith("test_")
                or path.stem.endswith(("tests", "_test", ".test", ".spec")))


def _bounded(span, lines):
    return (span.end - span.start < MAX_LINES and
            sum(len(s)+1 for s in lines[span.start-1:span.end]) <= MAX_CHARS+1)


def _targets(boundaries, side, path, start, end, radius, *, edit=False):
    """Offer affected bodies, then smaller decisions. Never expand from a file name alone."""
    lines = boundaries.lines[side][path]
    spans = boundaries.spans(side, path)
    matched = [s for s in spans if s.start <= end and s.end >= start]
    candidates = [s for s in matched if s.kind != "import" and _bounded(s, lines)]
    if candidates:
        # A complete method includes its decisions. Smaller scopes are alternatives under pressure.
        ordered = sorted(candidates, key=lambda s: (s.kind == "branch", s.start, -s.end))
        for span in ordered[:4]:
            yield Block(side, path, span)
        # Preserve nearby imports already retrieved alongside a body. Do not follow them.
        if not edit:
            imports = [s for s in matched if s.kind == "import" and start <= s.start <= s.end <= end
                       and 0 < ordered[0].start - s.end <= radius and _bounded(s, lines)]
            if imports:
                nearby = imports[-1]
                adjacent = Span(nearby.start, ordered[0].start-1, "import")
                if _bounded(adjacent, lines) and not any(s.strip() for s in lines[nearby.end:adjacent.end]):
                    nearby = adjacent
                yield Block(side, path, nearby)
        if len(ordered) > 4:
            boundaries.reasons["scope_limit"] += 1
    else:
        if any(s.kind != "import" for s in matched):
            boundaries.reasons["body_too_large"] += 1
        elif spans:
            boundaries.reasons["no_enclosing_body"] += 1
        # Unsupported syntax gets a short window. Never walk into an adjacent hit to fill slack.
        if edit:
            low, high = max(1, start-radius), min(len(lines), end+radius)
        else:
            low, high = start, min(end, start + 2*radius)
        yield Block(side, path, Span(low, high, "window"))


def _owners(bounds, side, path):
    """Innermost callable per line. A guard alone cannot establish method identity."""
    spans = [s for s in bounds.spans(side, path) if s.symbol]
    owners = {}
    for span in sorted(spans, key=lambda s: s.end-s.start, reverse=True):
        for n in range(span.start, span.end+1):
            owners[n] = span
    return owners, Counter(s.symbol for s in spans)


def _correspondence(bounds, hunks, pairing):
    """Align verified unchanged coordinates for a file, including gaps outside hunks."""
    before, after = hunks[0].base_path, hunks[0].head_path
    base = bounds.lines["base"].get(before)
    head = bounds.lines["head"].get(after)
    if not base or not head:
        pairing["no_base_source" if not base else "no_head_source"] += 1
        return

    old, old_names = _owners(bounds, "base", before)
    new, new_names = _owners(bounds, "head", after)
    changed = {"base": set(), "head": set()}
    for hunk in hunks:
        for side, _, n in hunk.changes:
            changed[side].add(n)
    left = {old[n] for n in changed["base"] if n in old}
    right = {new[n] for n in changed["head"] if n in new}
    if not left and not right:
        pairing["uncertain_correspondence"] += 1
        return

    # verify_changes has already validated every unchanged run and both tails.
    # Filtering out all insertions/deletions recovers the actual patch alignment.
    matches = {}
    if old and new:
        unchanged_base = (n for n in range(1, len(base)+1) if n not in changed["base"])
        unchanged_head = (n for n in range(1, len(head)+1) if n not in changed["head"])
        for i, j in zip(unchanged_base, unchanged_head, strict=True):
            a, b = old.get(i), new.get(j)
            if not a or not b or (a not in left and b not in right):
                continue
            if a.kind != b.kind or a.symbol != b.symbol or base[i-1] != head[j-1]:
                continue
            text = base[i-1].strip()
            if i == a.declaration and j == b.declaration and a.symbol in text:
                matches[a, b] = "aligned_declaration"
            elif (i >= a.body_start and j >= b.body_start and old_names[a.symbol] == new_names[b.symbol] == 1
                  and a.declaration in changed["base"] and b.declaration in changed["head"]
                  and text not in ("", "{", "}", "pass", "...") and not text.startswith(("#", "//", "/*", "*"))):
                matches.setdefault((a, b), "aligned_body")

    for (a, b), reason in matches.items():
        if _bounded(a, base) and _bounded(b, head):
            left.discard(a)
            right.discard(b)
            pairing[reason] += 1
            yield Block("base", before, a), Block("head", after, b)
    if left or right:
        pairing["uncertain_correspondence"] += len(left) + len(right)


def _proposals(selection, hunks, searches):
    bounds = Boundaries(selection.lines)
    lanes = defaultdict(dict)
    files = defaultdict(list)
    pairing, pairs = Counter(), []
    for hunk in hunks:
        files[hunk.file_number].append(hunk)
        if len({k[0] for k in hunk.changes}) == 2:
            pairing["two_sided_hunk"] += 1
        else:
            pairing["one_sided_hunk"] += 1
        # Always keep independent edit proposals even when a counterpart is uncertain.
        for side, path, n in hunk.changes:
            for block in _targets(bounds, side, path, n, n, selection.limits.radius, edit=True):
                lanes[0, side].setdefault(block, 0)
    for group in files.values():
        for base, head in _correspondence(bounds, group, pairing):
            lanes[0, "base"].setdefault(base, 0)
            lanes[0, "head"].setdefault(head, 0)
            pairs.append((base, head))
    for search in searches:
        side = search["side"]
        for hit in search["hits"]:
            for block in _targets(bounds, side, hit["path"], hit["start"], hit["end"], selection.limits.radius):
                lanes[search["criterion"], side].setdefault(block, hit["rank"])
    return lanes, bounds.reasons, pairing, pairs


def _role(lane):
    criterion, side = lane
    return side if criterion else "surrounding"


def _order(block, rank):
    s = block.span
    return (block.test, s.kind in ("window", "import"), rank, s.kind == "branch", s.end-s.start,
            block.path, s.start, s.end)


def _cost(selection, keys):
    return sum(len(selection.text(k).encode("utf8")) + 1 for k in keys)


def _seed_plan(selection, searches, ordered):
    """Protect one actual hit per uncovered search before spending on optional blocks."""
    offers, candidates = defaultdict(set), {}
    for search in searches:
        side = search["side"]
        lane = search["criterion"], side
        hits = {(side, h["path"], n) for h in search["hits"] for n in range(h["start"], h["end"]+1)}
        if not hits or any(k in selection.selected and selection.text(k).strip() for k in hits):
            continue
        for key in hits:
            if selection.text(key).strip():
                offers[key].add(lane)
        for priority, block in enumerate(ordered[lane]):
            for key in block.keys():
                if key not in hits or key not in offers:
                    continue
                if len(selection.text(key)) <= MAX_CHARS:
                    candidates[key] = min(candidates.get(key, priority), priority)

    if not candidates:
        return {}, {}, 0
    costs = {k: _cost(selection, [k]) for k in candidates}
    waiting = set().union(*(offers[k] for k in candidates))
    free = selection.limits.total - selection.used["total"]
    slots = MAX_CATALOG_LINES - selection.headers - len(selection.selected)
    share = free // len(waiting)
    plan = {}
    # Each purchase covers at least one outstanding search. Two passes, at most
    # 2 * criterion_count purchases. Shared coordinates cost one catalog row.
    for stage in ("fair_seed", "recovered_seed"):
        while waiting and len(plan) < slots:
            best = None
            for key, priority in candidates.items():
                count = len(offers[key] & waiting)
                cost = costs[key]
                if not count or cost > free or (stage == "fair_seed" and cost > count * share):
                    continue
                order = (cost / count, -count, priority, key)
                if best is None or order < best:
                    best = order
            if best is None:
                break
            key = best[-1]
            plan[key] = costs[key], stage, offers[key] & waiting
            free -= costs[key]
            waiting.difference_update(offers[key])
    return plan, offers, share


def _schedule(selection, lanes, searches, pairs):
    """Fair first coverage, then pooled round-robin. Charge a coordinate only once."""
    roles = Counter(map(_role, lanes))
    ordered = {lane: sorted(blocks, key=lambda b: _order(b, blocks[b])) for lane, blocks in lanes.items()}
    selected, reasons = Counter(), Counter()
    caps = set()
    reserved, offers, share = _seed_plan(selection, searches, ordered)

    def take(lane, keys, stage, allowance, rows):
        nonlocal reserved
        new = [k for k in keys if k not in selection.selected]
        if not new:
            return False
        cost = _cost(selection, new)
        if len(new) > rows or cost > allowance:
            return False
        if reserved:
            # Any citable coordinate from the same search can fulfil its reservation.
            # Retain one byte/row charge per shared seed until all its searches have support.
            covered = set().union(*(offers.get(k, ()) for k in new))
            remaining = {k: (size, phase, need-covered) for k, (size, phase, need) in reserved.items()
                         if need-covered}
            if (selection.used["total"] + cost + sum(r[0] for r in remaining.values()) > selection.limits.total
                    or len(selection.selected) + selection.headers + len(new) + len(remaining) > MAX_CATALOG_LINES):
                return False
        reason = selection.reserve(_role(lane), new, pooled=True)
        if reason:
            reasons[reason] += 1
            return False
        if reserved:
            reserved = remaining
        selected[stage] += 1
        return True

    available = selection.limits.total - selection.used["total"]
    slots = MAX_CATALOG_LINES - selection.headers - len(selection.selected)

    # Use the two edit turns together if a verified hunk has bodies on both sides.
    # The two paths and line intervals are independent, including across renames.
    for base, head in pairs:
        cap = min(2 * (available // len(lanes)), selection.limits.surrounding)
        if take((0, "base"), base.keys()+head.keys(), "paired_edit", cap, 2 * (slots // len(lanes))):
            break

    # Share each partition and the total, including catalog space, across active lanes.
    # No queue can spend another queue's first turn.
    for lane, blocks in ordered.items():
        if not lane[0] and selected["paired_edit"]:
            continue
        role = _role(lane)
        shares = max(len(lanes), min(2, len(blocks)))
        allowance = min(available // shares, getattr(selection.limits, role) // roles[role])
        for block in blocks:
            if take(lane, block.keys(), "fair_block", allowance, slots // len(lanes)):
                break

    # Spend only reservations still needed after intact pairs and fair blocks.
    for key in tuple(reserved):
        if key not in reserved:
            continue
        cost, stage, need = reserved[key]
        lane = min(need)
        # Prefer the original block and line order within a fair share when
        # doing so leaves every other protected coordinate affordable.
        if stage == "fair_seed" and len(need) == 1:
            choices = (k for b in ordered[lane] for k in b.keys() if lane in offers.get(k, ()))
            if any(take(lane, [k], stage, share, 1) for k in choices):
                continue
        take(lane, [key], stage, cost, 1)

    # Interleave proposals by depth. Prefer operative bodies to tests or uncertain windows.
    pending = []
    for lane, blocks in ordered.items():
        for depth, b in enumerate(blocks):
            large = _cost(selection, [k for k in b.keys() if k not in selection.selected]) > available // 2
            pending.append(((large, b.test, b.span.kind in ("window", "import"), depth, lane[0] != 0,
                             lanes[lane][b], b.span.end-b.span.start, lane), lane, b))
    for _, lane, block in sorted(pending, key=lambda row: row[0]):
        keys = block.keys()
        if all(k in selection.selected for k in keys):
            continue
        if not take(lane, keys, "pooled_block", selection.limits.total, MAX_CATALOG_LINES):
            caps.add(block)

    # A complete block may miss by just a few bytes. Recover only contiguous
    # neighbors of edits inside those failed proposals, never a distant tail.
    missing = {k for lane, blocks in ordered.items() if not lane[0]
               for b in blocks if b in caps for k in b.keys() if k not in selection.selected}
    if missing:
        changes = [k for k, role in selection.selected.items() if role == "changed"]
        for distance in range(1, selection.limits.radius+1):
            for side, path, n in changes:
                for step in (-1, 1):
                    number = n + step*distance
                    key = side, path, number
                    if key in missing and (side, path, number-step) in selection.selected:
                        if take((0, side), [key], "edit_neighbor", selection.limits.total, 1):
                            missing.remove(key)
    return selected, reasons, caps


def _attribute(selection, searches, lanes, capped):
    """Attribute only original hit coordinates. Expansions confer no extra retrieval scores."""
    coverage = []
    seen = {k for k, role in selection.selected.items() if role in ("changed", "surrounding")}
    for search in searches:
        side = search["side"]
        lane = search["criterion"], side
        relevant = {k for b in lanes.get(lane, ()) if b in capped for k in b.keys()}
        candidates, omitted, reused = set(), Counter(), 0
        for hit in search["hits"]:
            for n in range(hit["start"], hit["end"]+1):
                k = side, hit["path"], n
                candidates.add(k)
                if k not in selection.selected:
                    omitted["capacity" if k in relevant else "window_limit"] += 1
                elif k in seen:
                    reused += 1
                else:
                    seen.add(k)
        selection.overlaps[side] += reused
        search.update(reused_lines=reused, exclusions=omitted)
        covered = candidates.intersection(selection.selected)
        coverage.append(dict(criterion=lane[0], side=side, candidate_lines=len(candidates),
                             selected_lines=len(covered), citable=sum(bool(selection.text(k).strip()) for k in covered),
                             reused_occurrences=reused, exclusions=dict(omitted)))
    return coverage


def allocate(selection, hunks, searches):
    lanes, limits, pairing, pairs = _proposals(selection, hunks, searches)
    stages, rejected, capped = _schedule(selection, lanes, searches, pairs)
    pairing["body_pairs"] = len(pairs)
    pairing["complete_body_pairs"] = sum(all(k in selection.selected for k in a.keys()+b.keys())
                                         for a, b in pairs)
    coverage = _attribute(selection, searches, lanes, capped)
    counts, kinds = Counter(), Counter()
    for block in {b for blocks in lanes.values() for b in blocks}:
        keys = block.keys()
        n = sum(k in selection.selected for k in keys)
        status = "full" if n == len(keys) else "partial" if n else "omitted"
        counts[status] += 1
        kinds[block.span.kind + "/" + status] += 1
    used, budget = selection.used, selection.limits
    borrowed = {role: max(0, used[role]-getattr(budget, role)) for role in ("surrounding", "base", "head")}
    by_side = {s: _cost(selection, [k for k in selection.selected if k[0] == s]) for s in ("base", "head")}
    incomplete = {b for b in capped if any(k not in selection.selected for k in b.keys())}
    if any(b in incomplete for lane, blocks in lanes.items() if not lane[0] for b in blocks):
        selection.excluded["surrounding/incomplete"] += 1
    return dict(policy=ADAPTIVE, mandatory_bytes=used["changed"], available_optional_bytes=budget.total-used["changed"],
                used_bytes=dict(used), revision_bytes=by_side, borrowed_bytes=borrowed,
                redistributed_bytes=sum(borrowed.values()), remaining_bytes=budget.total-used["total"],
                remaining_catalog_rows=MAX_CATALOG_LINES-selection.headers-len(selection.selected),
                unique_lines=len(selection.selected), reused_occurrences=sum(selection.overlaps.values()),
                considered=sum(counts.values()), blocks=dict(sorted(counts.items())), boundaries=dict(sorted(kinds.items())),
                selected_by=dict(stages), limits=dict(limits), failed_reservations=dict(rejected),
                pairing=dict(pairing), coverage=coverage)
