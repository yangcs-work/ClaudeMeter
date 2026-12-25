"""Local Claude Code activity stats for ClaudeMeter.

Reads Claude Code's own session logs (~/.claude/projects/**/*.jsonl) — nothing
leaves the machine. Files are append-only, so each scan only parses the bytes
added since the last one (offsets kept in a small cache).

Per local day and per source (VS Code / CLI / Desktop) we keep:
  u   your messages (typed prompts, not tool results)
  a   Claude replies (unique assistant message ids, main thread)
  h   activity by hour (u + a), 24 buckets
  m   tokens per model: [input, output, cache_read, cache_write]
  p   the same tokens for pricing, per model and price multiplier ("model|1"):
      [input, output, cache_read, cache_write_5m, cache_write_1h]
  s   session ids with conversation that day
Subagent (sidechain) records add tokens only.
scan() also returns c: USD per model at API prices (None = no known price).
"""
import json
import os
import time
from datetime import datetime

import pricing

PROJECTS = os.path.expanduser('~/.claude/projects')
CACHE_PATH = os.path.expanduser('~/Library/Application Support/ClaudeMeter/activity-cache.json')
CACHE_VERSION = 2

SOURCES = {'cli': 'cli', 'sdk-cli': 'cli', 'claude-vscode': 'vscode', 'claude-desktop': 'desktop'}


def _source(entry, fallback):
    if not entry:
        return fallback
    return SOURCES.get(entry, 'other')


def _is_prompt(rec):
    """A message you typed (not a tool result, command echo or meta line)."""
    if rec.get('isMeta') or rec.get('isSidechain'):
        return False
    content = (rec.get('message') or {}).get('content')
    if isinstance(content, str):
        return bool(content.strip()) and not content.startswith('<')
    if isinstance(content, list):
        return any(isinstance(b, dict) and b.get('type') == 'text' and not str(b.get('text', '')).startswith('<')
                   for b in content)
    return False


def _local_day_hour(ts):
    try:
        dt = datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone()
        return dt.strftime('%Y-%m-%d'), dt.hour
    except (ValueError, AttributeError):
        return None, None


def _bucket(days, day, src):
    d = days.setdefault(day, {})
    return d.setdefault(src, {'u': 0, 'a': 0, 'h': [0] * 24, 'm': {}, 'p': {}, 's': []})


def _add(total, values):
    for i, x in enumerate(values):
        total[i] += x


def _costs(m, p, share_1h):
    """USD per model for one day and source."""
    costs = {}
    for model, t in m.items():
        usd, left = 0.0, list(t)
        for key, v in p.items():
            name, times = key.rsplit('|', 1)
            if name != model:
                continue
            c = pricing.cost(model, *v)
            usd = None if c is None else usd + c * int(times)
            if usd is None:
                break
            _add(left, (-v[0], -v[1], -v[2], -v[3] - v[4]))
        if usd is not None and any(left):
            # counted by an older version whose logs are gone: cache-write type unknown, use this model's usual mix
            w1h = left[3] * share_1h.get(model, 0)
            c = pricing.cost(model, left[0], left[1], left[2], left[3] - w1h, w1h)
            usd = None if c is None else usd + c
        costs[model] = usd
    return costs


def _parse_from(path, offset, state):
    """Parse new lines of one log file into state['days']; returns the new offset."""
    days = state['days']
    seen = state.setdefault('seen', [])          # recent assistant msg ids (dedup of split blocks)
    seen_set = set(seen)
    fallback = state.get('src') or 'cli'
    with open(path, 'rb') as f:
        f.seek(offset)
        for raw in f:
            if not raw.endswith(b'\n'):
                break                             # half-written line: pick it up next scan
            offset += len(raw)
            if b'"type":"user"' not in raw and b'"type":"assistant"' not in raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            kind = rec.get('type')
            src = _source(rec.get('entrypoint'), fallback)
            if rec.get('entrypoint'):
                state['src'] = fallback = src
            day, hour = _local_day_hour(rec.get('timestamp', ''))
            if day is None:
                continue
            sid = rec.get('sessionId')
            if kind == 'user':
                if _is_prompt(rec):
                    b = _bucket(days, day, src)
                    b['u'] += 1
                    b['h'][hour] += 1
                    if sid and sid not in b['s']:
                        b['s'].append(sid)
                continue
            msg = rec.get('message') or {}
            mid, model, usage = msg.get('id'), msg.get('model'), msg.get('usage') or {}
            if not mid or not model or model.startswith('<') or mid in seen_set:
                continue
            seen.append(mid)
            seen_set.add(mid)
            if len(seen) > 200:
                seen_set.discard(seen.pop(0))
            b = _bucket(days, day, src)
            t = b['m'].setdefault(model, [0, 0, 0, 0])
            inp = int(usage.get('input_tokens') or 0)
            out = int(usage.get('output_tokens') or 0)
            read = int(usage.get('cache_read_input_tokens') or 0)
            write = int(usage.get('cache_creation_input_tokens') or 0)
            w1h = min(write, int((usage.get('cache_creation') or {}).get('ephemeral_1h_input_tokens') or 0))
            _add(t, (inp, out, read, write))
            times = pricing.multiplier(model, inp + read + write, usage.get('speed'))
            _add(b['p'].setdefault(f'{model}|{times}', [0] * 5), (inp, out, read, write - w1h, w1h))
            if not rec.get('isSidechain'):
                b['a'] += 1
                b['h'][hour] += 1
                if sid and sid not in b['s']:
                    b['s'].append(sid)
    return offset


def _load_cache():
    try:
        with open(CACHE_PATH) as f:
            c = json.load(f)
        if c.get('v') == 1:                   # re-read logs we still have, keep counts of deleted ones
            c['files'] = {p: st for p, st in c['files'].items() if not os.path.exists(p)}
            c['v'] = CACHE_VERSION
        if c.get('v') == CACHE_VERSION:
            return c
    except (OSError, ValueError):
        pass
    return {'v': CACHE_VERSION, 'files': {}}


def _save_cache(cache):
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    tmp = CACHE_PATH + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(cache, f, separators=(',', ':'))
    os.replace(tmp, CACHE_PATH)


def scan():
    """Update the cache from the logs and return merged per-day stats."""
    cache = _load_cache()
    files = cache['files']
    present = set()
    for root, _dirs, names in os.walk(PROJECTS):
        for name in names:
            if not name.endswith('.jsonl'):
                continue
            path = os.path.join(root, name)
            present.add(path)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            st = files.get(path)
            if st is None or size < st.get('off', 0):
                st = files[path] = {'off': 0, 'days': {}}
            if size > st['off']:
                try:
                    st['off'] = _parse_from(path, st['off'], st)
                except OSError:
                    continue
    # Claude Code deletes old logs; keep what we already counted so history survives cleanup
    merged, writes = {}, {}
    for path, st in files.items():
        for day, by_src in st['days'].items():
            for src, b in by_src.items():
                m = _bucket(merged, day, src)
                m['u'] += b['u']
                m['a'] += b['a']
                m['h'] = [x + y for x, y in zip(m['h'], b['h'])]
                for model, t in b['m'].items():
                    _add(m['m'].setdefault(model, [0, 0, 0, 0]), t)
                for key, t in b.get('p', {}).items():
                    _add(m['p'].setdefault(key, [0] * 5), t)
                    w = writes.setdefault(key.rsplit('|', 1)[0], [0, 0])
                    _add(w, t[3:])
                for sid in b['s']:
                    if sid not in m['s']:
                        m['s'].append(sid)
    share_1h = {model: w[1] / sum(w) for model, w in writes.items() if sum(w)}
    for by_src in merged.values():
        for b in by_src.values():
            b['c'] = _costs(b['m'], b.pop('p'), share_1h)
    cache['scanned'] = time.time()
    try:
        _save_cache(cache)
    except OSError:
        pass
    return {'days': merged, 'scanned': datetime.now().strftime('%H:%M')}


if __name__ == '__main__':
    t0 = time.time()
    out = scan()
    days = out['days']
    print(f'{len(days)} days in {time.time() - t0:.1f}s')
    for day in sorted(days)[-5:]:
        for src, b in days[day].items():
            tok = sum(t[0] + t[1] for t in b['m'].values())
            print(day, src, 'msgs', b['u'], 'replies', b['a'], 'sessions', len(b['s']), 'tokens', tok)
