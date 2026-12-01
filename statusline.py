#!/usr/bin/env python3
"""Claude Code status line for ClaudeMeter.

Claude Code pipes session JSON (including `rate_limits`) to this script after
every reply. We save the limits for ClaudeMeter to pick up instantly, then
print a one-line status. No network calls; must stay fast and never fail.
"""
import json
import os
import sys
import time

LIVE_PATH = os.path.expanduser('~/Library/Application Support/ClaudeMeter/live.json')


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}

    limits = data.get('rate_limits') or {}
    if limits:
        try:
            os.makedirs(os.path.dirname(LIVE_PATH), exist_ok=True)
            tmp = f'{LIVE_PATH}.{os.getpid()}.tmp'
            with open(tmp, 'w') as f:
                json.dump({'at': time.time(), 'rate_limits': limits}, f)
            os.replace(tmp, LIVE_PATH)
        except OSError:
            pass

    parts = []
    model = (data.get('model') or {}).get('display_name')
    if model:
        parts.append(model)
    for key, label in (('five_hour', '5h'), ('seven_day', '7d')):
        pct = (limits.get(key) or {}).get('used_percentage')
        if pct is not None:
            parts.append(f'{label} {round(float(pct))}%')
    print('✻ ' + ' · '.join(parts) if parts else '✻')


if __name__ == '__main__':
    main()
