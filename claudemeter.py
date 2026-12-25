#!/usr/bin/env python3
"""ClaudeMeter — Claude plan usage (session, weekly, Fable) in your macOS menubar."""
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone

import warnings
warnings.filterwarnings('ignore', message='urllib3 v2 only supports OpenSSL')  # macOS system Python

import objc
import requests

import activity
from AppKit import (
    NSApplication, NSApplicationActivationPolicyAccessory,
    NSStatusBar, NSVariableStatusItemLength,
    NSWindow, NSWindowStyleMaskBorderless, NSBackingStoreBuffered,
    NSColor, NSScreen, NSFloatingWindowLevel,
    NSEvent, NSLeftMouseDown, NSRightMouseDown,
    NSImage, NSVisualEffectView, NSAnimationContext,
    NSAppearance, NSWorkspace, NSPanel,
)
from Foundation import NSObject, NSTimer, NSOperationQueue, NSMakeRect, NSURL
from WebKit import WKWebView, WKWebViewConfiguration

POLL_INTERVAL = 180.0    # read-only usage check; the endpoint rate-limits faster polling
LIVE_CHECK = 2.0         # seconds between checks of the optional status-line file (local, free)
MIN_GAP = 45.0           # don't refetch usage on open if we fetched this recently
PROBE_MIN_GAP = 15.0
ACTIVITY_INTERVAL = 120.0  # rescan local logs (incremental, ~0.02s)
W, H = 300, 320          # H is only the initial height; the page reports its real height

HERE = os.path.dirname(os.path.abspath(__file__))
ICON_PATH = os.path.join(HERE, 'assets', 'menubar-icon.png')   # template image (adapts to light/dark menubar)
APP_ICON_PATH = os.path.join(HERE, 'assets', 'app-icon.png')
LOCAL_ICON = os.path.join(HERE, 'assets', 'local', 'icon.png')   # optional, git-ignored override
if os.path.exists(LOCAL_ICON):
    ICON_PATH = APP_ICON_PATH = LOCAL_ICON
CONFIG_PATH = os.path.expanduser('~/Library/Application Support/ClaudeMeter/config.json')
THEMES = ('auto', 'claude-light', 'claude-dark', 'vivid', 'mono', 'mono-color', 'glass', 'ascii')
DEFAULT_THEME = 'auto'


def load_config():
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_PATH)


LIVE_PATH = os.path.expanduser('~/Library/Application Support/ClaudeMeter/live.json')


def read_live():
    """Limits Claude Code hands its status line after every reply (written by statusline.py)."""
    try:
        with open(LIVE_PATH) as f:
            live = json.load(f)
        return live if isinstance(live, dict) and live.get('rate_limits') else None
    except (OSError, ValueError):
        return None


def merge_live(data, live):
    """Overlay the instant session/weekly numbers onto the last API snapshot."""
    out = dict(data)
    limits = [dict(l) for l in data.get('limits', [])]
    rl = live.get('rate_limits') or {}
    for pos, (key, label) in enumerate((('five_hour', 'Session'), ('seven_day', 'Weekly'))):
        src = rl.get(key) or {}
        if src.get('used_percentage') is None:
            continue
        pct = float(src['used_percentage'])
        row = {'label': label, 'pct': pct, 'reset': format_reset(src.get('resets_at')),
               'severity': 'critical' if pct >= 100 else 'warning' if pct >= 80 else 'normal'}
        i = next((n for n, l in enumerate(limits) if l['label'] == label), None)
        if i is None:
            limits.insert(min(pos, len(limits)), row)
        else:
            if row['reset'] == '—':
                row['reset'] = limits[i]['reset']
            limits[i] = row
    out['limits'] = limits
    out['updated'] = datetime.fromtimestamp(float(live.get('at', time.time()))).strftime('%H:%M')
    return out


USAGE_URL = 'https://api.anthropic.com/api/oauth/usage'

try:                        # optional, local-only additions (never part of the public repo)
    import local_extras as EXTRAS
except ImportError:
    EXTRAS = None


# NSVisualEffectView constants
MATERIAL_POPOVER = 13   # hudWindow: deeper, richer dark glass
MATERIAL_LIGHT   = 6    # popover: light frosted glass (Liquid Glass theme)
BLENDING_BEHIND  = 0
STATE_ACTIVE     = 1
RESIZE_WH        = 2 | 16   # NSViewWidthSizable | NSViewHeightSizable
NONACTIVATING_PANEL = 1 << 7  # NSWindowStyleMaskNonactivatingPanel

HTML = r"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="color-scheme" content="light dark">
<style>
:root {
  --label: rgba(255,255,255,0.95);
  --label2: rgba(235,235,245,0.62);
  --label3: rgba(235,235,245,0.36);
  --fill: rgba(255,255,255,0.06);
  --fill2: rgba(255,255,255,0.10);
  --sep: rgba(255,255,255,0.08);
  --c0a: #0A84FF; --c0b: #5EDCFF;      /* session  */
  --c1a: #30D158; --c1b: #B8F35A;      /* weekly   */
  --c2a: #BF5AF2; --c2b: #FF6FB5;      /* fable    */
  --c3a: #FF9F0A; --c3b: #FFD60A;
  --c0t: var(--c0b); --c1t: var(--c1b); --c2t: var(--c2b); --c3t: var(--c3b);
  --orange: #FF9F0A; --red: #FF453A; --green: #30D158; --blue: #0A84FF;
}
* { margin: 0; padding: 0; box-sizing: border-box; }
html, body { width: 300px; background: transparent; overflow: hidden; }
body {
  font: 13px/1.3 -apple-system, BlinkMacSystemFont, sans-serif;
  color: var(--label);
  -webkit-user-select: none; cursor: default;
  -webkit-font-smoothing: antialiased;
}
.root { position: relative; padding: 14px 12px 12px; isolation: isolate; }
/* soft colour wash behind everything, like a widget catching light */
.root::before {
  content: ''; position: absolute; inset: 0; z-index: -1; pointer-events: none;
  background:
    radial-gradient(120% 60% at 0% 0%, rgba(10,132,255,0.22), transparent 60%),
    radial-gradient(90% 50% at 100% 30%, rgba(191,90,242,0.16), transparent 65%),
    radial-gradient(80% 40% at 30% 100%, rgba(48,209,88,0.10), transparent 70%);
}
.num { font-family: ui-rounded, -apple-system, sans-serif; font-variant-numeric: tabular-nums; }

/* Header */
.header { display: flex; align-items: center; gap: 10px; padding: 0 2px 12px; }
.logo { width: 30px; height: 30px; border-radius: 8px; flex: none;
  border-radius: 50%; background: #D97757 url(__LOGO__) center / cover no-repeat;
  box-shadow: 0 2px 10px rgba(217,119,87,0.45); }
.head-text { flex: 1; min-width: 0; }
.title { font-size: 15px; font-weight: 600; letter-spacing: -0.015em; }
.subtitle { font-size: 11px; color: var(--label2); margin-top: 1px; display: flex; align-items: center; gap: 5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.subtitle .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--green); flex: none; box-shadow: 0 0 6px currentColor; }
.subtitle.warn { color: var(--orange); }
.icon-btn {
  width: 28px; height: 28px; border-radius: 50%; border: 0; flex: none;
  background: var(--fill); color: var(--label2);
  display: grid; place-items: center;
  box-shadow: inset 0 0.5px 0 rgba(255,255,255,0.1);
  transition: transform 100ms ease-out, background .15s, color .15s;
}
.icon-btn:hover { background: var(--fill2); color: var(--label); }
.icon-btn:active { transform: scale(0.88); }
.icon-btn svg { width: 14px; height: 14px; }
.icon-btn.spin svg { animation: spin .9s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

/* Cards */
.card {
  background: linear-gradient(180deg, rgba(255,255,255,0.085), rgba(255,255,255,0.045));
  border-radius: 14px;
  box-shadow: inset 0 0.5px 0 rgba(255,255,255,0.12), 0 0 0 0.5px rgba(255,255,255,0.04);
}
.card + .card, .section + .card { margin-top: 8px; }
#resets .sec-head { padding-top: 0; }

/* Rings */
.head-btns { display: flex; gap: 6px; flex: none; }
.usage-head { padding-top: 10px; }
.hero { display: block; padding: 16px 14px 14px; }
.hero-top { display: flex; align-items: center; gap: 16px; }
.rings { flex: none; width: 112px; height: 112px; overflow: visible; }
#lg-rest { display: grid; grid-template-columns: repeat(auto-fit, minmax(0, 1fr)); gap: 10px;
  margin-top: 14px; padding-top: 12px; border-top: 0.5px solid var(--sep); }
#lg-rest:empty { display: none; }
#lg-main .lg-val { font-size: 50px; }
#lg-main .lg-val small { font-size: 20px; }
#lg-rest .lg-val { font-size: 28px; }
#lg-rest .lg-val small { font-size: 13px; }
.rings circle { fill: none; stroke-linecap: round; }
.rings .arc { transition: stroke-dashoffset 1.1s cubic-bezier(.22,1,.36,1); }
.legend { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 12px; }
.lg-top { display: flex; flex-direction: column; gap: 2px; }
.lg-name { font-size: 11px; font-weight: 600; color: var(--label2); white-space: nowrap; letter-spacing: 0.01em; }
.lg-val { font-size: 34px; font-weight: 700; letter-spacing: -0.035em; line-height: 1; }
.lg-val small { font-size: 15px; font-weight: 600; margin-left: 1px; letter-spacing: 0; opacity: .7; }
.lg-sub { font-size: 10.5px; color: var(--label3); margin-top: 2px; }
.lg-val.warning { color: var(--orange) !important; }
.lg-val.critical { color: var(--red) !important; }

/* Section heading */
.sec-head { display: flex; justify-content: space-between; align-items: baseline; padding: 6px 4px 6px; }
.sec-title { font-size: 11px; font-weight: 600; color: var(--label2); letter-spacing: 0.02em; }
.sec-count { font-size: 11px; color: var(--label3); }

/* Reset tiles */
.tiles { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.tile {
  position: relative; overflow: hidden; border-radius: 14px; padding: 11px 12px 11px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--a) 30%, transparent), color-mix(in srgb, var(--b) 8%, transparent));
  box-shadow: inset 0 0 0 0.5px color-mix(in srgb, var(--a) 40%, transparent), inset 0 0.5px 0 rgba(255,255,255,0.15);
}
.tile-top { display: flex; justify-content: space-between; align-items: flex-start; }
.tile-icon { width: 24px; height: 24px; border-radius: 7px; display: grid; place-items: center; color: #fff;
  background: linear-gradient(145deg, var(--a), var(--b)); box-shadow: 0 2px 8px color-mix(in srgb, var(--a) 45%, transparent); }
.tile-icon svg { width: 13px; height: 13px; }
.tile-n { font-size: 26px; font-weight: 700; line-height: 1; letter-spacing: -0.03em; }
.tile-label { font-size: 12px; font-weight: 600; margin-top: 10px; }
.tile-sub { font-size: 10.5px; color: var(--label2); margin-top: 1px; }

/* Footer */
.foot { display: flex; align-items: center; justify-content: space-between; padding: 10px 12px; gap: 10px; }
.foot-label { font-size: 12px; color: var(--label2); }
.foot-val { display: flex; align-items: center; gap: 8px; font-size: 12px; font-variant-numeric: tabular-nums; }
.mini-track { width: 48px; height: 5px; border-radius: 3px; background: rgba(255,255,255,0.1); overflow: hidden; }
.mini-fill { height: 100%; width: 0; border-radius: 3px; background: linear-gradient(90deg, var(--c1a), var(--c1b)); transition: width 1s cubic-bezier(.22,1,.36,1); }
.link {
  display: flex; align-items: center; justify-content: center; gap: 6px; width: 100%;
  margin-top: 8px; min-height: 34px; border: 0; border-radius: 12px;
  font: inherit; font-size: 12.5px; font-weight: 600; color: #fff;
  background: linear-gradient(180deg, #2F95FF, #0A6CFF);
  box-shadow: inset 0 0.5px 0 rgba(255,255,255,0.35), 0 3px 12px rgba(10,132,255,0.35);
  transition: transform 100ms ease-out, filter .15s;
}
.link:hover { filter: brightness(1.08); }
.link:active { transform: scale(0.97); }
.link svg { width: 11px; height: 11px; }

/* Empty / error state */
.state { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; height: 200px; text-align: center; padding: 0 20px; }
.state-text { font-size: 12px; color: var(--label2); }
.spinner { width: 20px; height: 20px; border-radius: 50%; border: 2px solid var(--sep); border-top-color: var(--label2); animation: spin .8s linear infinite; }
.retry { font: inherit; font-size: 12px; font-weight: 600; color: #fff; background: var(--fill2); border: 0; border-radius: 8px; padding: 5px 14px; }
.retry:active { transform: scale(.96); }

/* ══ Tabs + Activity ═════════════════════════════════════════════════════ */
.seg { display: inline-flex; background: var(--fill); border-radius: 9px; padding: 2px; gap: 2px; }
.seg button { border: 0; background: none; font: inherit; font-size: 11.5px; color: var(--label2);
  padding: 4px 10px; border-radius: 7px; transition: background .15s, color .15s; }
.seg button:hover { color: var(--label); }
.seg button.on { background: var(--fill2); color: var(--label); font-weight: 600;
  box-shadow: 0 0.5px 1px rgba(0,0,0,0.12); }
.tabs { display: flex; margin: 0 0 10px; }
.tabs button { flex: 1; padding: 5px 0; font-size: 12px; }
html.claude-light .seg button.on, html.mono .seg button.on, html.glass .seg button.on { background: #fff; }
html.mono .seg, html.mono .seg button, html.ascii .seg, html.ascii .seg button { border-radius: 2px; }
html.ascii .seg button.on { background: var(--acc); color: #141413; }

.act-filters { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 8px; flex-wrap: wrap; }
.act-filters .seg button { padding: 3px 8px; font-size: 11px; }
.stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.stat { background: var(--card, var(--fill)); border-radius: 10px; padding: 9px 10px; box-shadow: inset 0 0 0 0.5px var(--edge, transparent); }
html.mono .stat { border-radius: 3px; background: #fff; box-shadow: inset 0 0 0 1px #111; }
html.glass .stat { background: linear-gradient(180deg, rgba(255,255,255,0.72), rgba(255,255,255,0.38)); box-shadow: var(--hl); border-radius: 14px; }
html.ascii .stat { border-radius: 0; background: transparent; box-shadow: inset 0 0 0 1px var(--sep); }
.stat.wide { grid-column: 1 / -1; display: flex; justify-content: space-between; align-items: center; }
.stat.wide .stat-v { margin-top: 0; }
.stat-k { font-size: 10px; color: var(--label2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.stat-v { font-size: 17px; font-weight: 700; margin-top: 2px; letter-spacing: -0.02em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
html.claude .stat-v { font-family: ui-serif, "New York", Georgia, serif; font-weight: 500; font-size: 19px; }
.heat { padding: 11px 12px 10px; margin-top: 8px; }
.heat-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.heat-title { font-size: 11px; font-weight: 600; color: var(--label2); }
.heat-legend { display: flex; align-items: center; gap: 3px; font-size: 9.5px; color: var(--label3); }
.heat-legend i { width: 9px; height: 9px; border-radius: 2px; display: block; }
.heat-grid { display: grid; grid-auto-flow: column; grid-template-columns: repeat(13, minmax(0, 1fr)); grid-template-rows: repeat(7, auto); gap: 3px; }
.hc { aspect-ratio: 1 / 1; width: 100%; min-width: 0; border-radius: 3px; background: var(--fill2); cursor: pointer; transition: transform .1s; }
.hc.empty { cursor: default; visibility: hidden; }
.hc.today { box-shadow: 0 0 0 1px var(--label2); }
.hc.sel { box-shadow: 0 0 0 1.5px var(--label); }
html.mono .hc, html.ascii .hc { border-radius: 0; }
.heat-months { display: grid; grid-template-columns: repeat(13, minmax(0, 1fr)); gap: 3px; white-space: nowrap; font-size: 9px; color: var(--label3); margin-bottom: 3px; height: 11px; }
.models { padding: 4px 12px; margin-top: 8px; }
.mrow { padding: 8px 0; }
.mrow + .mrow { border-top: 0.5px solid var(--sep); }
.mtop { display: flex; justify-content: space-between; font-size: 12px; }
.mname { font-weight: 600; }
.mtot { color: var(--label2); font-variant-numeric: tabular-nums; }
.mtot b { color: var(--label); font-weight: 600; margin-left: 8px; }
.mbar { display: flex; height: 6px; border-radius: 3px; overflow: hidden; margin-top: 5px; background: var(--fill2); }
.mbar i { display: block; height: 100%; }
.mleg { display: flex; flex-wrap: wrap; gap: 4px 10px; margin-top: 5px; font-size: 9.5px; color: var(--label3); }
.mleg b { font-weight: 500; color: var(--label2); }
.mleg span::before { content: ''; display: inline-block; width: 6px; height: 6px; border-radius: 2px; margin-right: 4px; background: var(--k); vertical-align: 0; }
.act-foot { font-size: 10px; color: var(--label3); text-align: center; margin-top: 8px; }
.dayv { padding: 11px 12px 12px; margin-top: 8px; }
.dayv-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.dayv-title { font-size: 13px; font-weight: 600; }
.dayv-nav { display: flex; gap: 4px; }
.dayv-nav button { width: 22px; height: 22px; border: 0; border-radius: 6px; background: var(--fill); color: var(--label2); font: inherit; font-size: 12px; }
.dayv-nav button:disabled { opacity: .3; }
.dayv-big { font-size: 26px; font-weight: 700; letter-spacing: -0.03em; }
html.claude .dayv-big { font-family: ui-serif, "New York", Georgia, serif; font-weight: 500; }
.dayv-top { display: flex; justify-content: space-between; }
.dayv-top > :last-child { text-align: right; }
.dayv-sub { font-size: 10.5px; color: var(--label2); margin-bottom: 8px; }
.kv { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 12px; font-size: 11.5px; }
.kv div { display: flex; justify-content: space-between; padding: 3px 0; border-bottom: 0.5px solid var(--sep); }
.kv span:last-child { font-weight: 600; font-variant-numeric: tabular-nums; }

/* ══ Interaction: tooltip, focus, hover/press ══════════════════════════ */
.tip { position: fixed; left: 0; top: 0; z-index: 50; pointer-events: none; min-width: 96px; max-width: 220px;
  padding: 8px 10px; border-radius: 10px; font-size: 11px; line-height: 1.35;
  color: #fff; background: rgba(28,28,30,0.92); -webkit-backdrop-filter: blur(12px);
  box-shadow: 0 8px 24px rgba(0,0,0,0.28), inset 0 0 0 0.5px rgba(255,255,255,0.12);
  opacity: 0; transform: translate(-999px, -999px); transition: opacity .12s ease-out; }
.tip.on { opacity: 1; }
.tip-k { display: flex; align-items: center; gap: 6px; font-weight: 600; color: rgba(255,255,255,0.75); }
.tip-k i { width: 7px; height: 7px; border-radius: 50%; flex: none; }
.tip-v { font-size: 20px; font-weight: 700; letter-spacing: -0.02em; margin: 2px 0 1px; font-variant-numeric: tabular-nums; }
.tip-v small { font-size: 12px; opacity: .7; margin-left: 1px; }
.tip-s { color: rgba(255,255,255,0.62); }
.tip-row { display: flex; justify-content: space-between; gap: 12px; color: rgba(255,255,255,0.7); }
.tip-row b { color: #fff; font-weight: 600; font-variant-numeric: tabular-nums; }
.tip-date { font-weight: 600; margin-bottom: 4px; }
html.mono .tip, html.ascii .tip { border-radius: 2px; }
html.ascii .tip { background: #0b0b0a; box-shadow: inset 0 0 0 1px #D97757; font-family: Menlo, monospace; }
html.claude-light .tip, html.claude-dark .tip { background: rgba(38,38,36,0.94); }

/* rings: focus one, dim the rest */
.rings .ring { transition: opacity .18s ease-out; cursor: pointer; }
.rings.focus .ring { opacity: .22; }
.rings.focus .ring.on { opacity: 1; }
.rings .ring.on .arc { filter: drop-shadow(0 0 3px color-mix(in srgb, currentColor 40%, transparent)); }
.lg { transition: opacity .18s ease-out; cursor: default; }
.hero.focus .lg { opacity: .3; }
.hero.focus .lg.on { opacity: 1; }

/* heatmap */
.heat-grid.focus .hc:not(.hover):not(.empty) { opacity: .55; }
.hc { transition: transform .1s ease-out, opacity .15s ease-out; }
.hc.hover { transform: scale(1.3); box-shadow: 0 0 0 1.5px var(--label); z-index: 1; position: relative; }

/* model bars */
.mbar { height: 8px; cursor: default; }
.mbar i { transition: opacity .15s ease-out; }
.mbar.focus i:not(.hover) { opacity: .3; }

/* hover / press on everything clickable */
button { cursor: pointer; }
button:focus-visible, .hc:focus-visible { outline: 2px solid var(--c0a); outline-offset: 2px; }
.seg button:not(.on):hover { background: var(--fill); color: var(--label); }
.seg button:active { transform: scale(0.96); }
.back:active, .dayv-nav button:active, .retry:active { transform: scale(0.94); }
.dayv-nav button:hover:not(:disabled) { background: var(--fill2); color: var(--label); }
.retry:hover { background: var(--fill2); }
.tile { transition: transform .18s cubic-bezier(.22,1,.36,1), box-shadow .18s ease-out, filter .18s; }
.tile:hover { transform: translateY(-2px); filter: brightness(1.04); }
.stat { transition: background .15s, transform .18s cubic-bezier(.22,1,.36,1); }
.stat:hover { transform: translateY(-1px); background: var(--fill2); }
html.mono .stat:hover { background: #f4f4f4; } html.ascii .stat:hover { background: rgba(217,119,87,0.08); }
html.claude-light .stat:hover { background: #fff; box-shadow: inset 0 0 0 0.5px var(--edge), 0 4px 12px rgba(20,20,19,0.06); }
.card.foot, .mrow { transition: background .15s; }
.theme .sw { transition: box-shadow .15s, transform .18s cubic-bezier(.22,1,.36,1); }
.theme:hover .sw { transform: translateY(-2px); box-shadow: inset 0 0 0 0.5px rgba(128,128,128,0.35), 0 6px 16px rgba(0,0,0,0.12); }
.theme.on:hover .sw { box-shadow: 0 0 0 2px var(--accent, #0A84FF), 0 6px 16px rgba(0,0,0,0.12); }
.icon-btn:hover svg { transform: scale(1.08); } .icon-btn svg { transition: transform .15s ease-out; }
#refresh:hover svg { transform: rotate(30deg); }

@media (prefers-reduced-motion: reduce) {
  .tile:hover, .stat:hover, .theme:hover .sw, .hc.hover { transform: none; }
}

/* ══ Claude themes ══════════════════════════════════════════════════════ */
html.claude-dark {
  --label: #FAF9F5; --label2: #C2C0B6; --label3: #8F8D85;
  --fill: rgba(250,249,245,0.05); --fill2: rgba(250,249,245,0.09); --sep: rgba(222,220,209,0.12);
  --c0a: #C2603F; --c0b: #E8957A; --c1a: #B98A5E; --c1b: #E3C18F; --c2a: #8A7BC4; --c2b: #C3B8EC;
  --green: #8FB573; --orange: #E8A55A; --red: #E5675A;
  --root-bg: #262624; --card: #30302E; --edge: rgba(222,220,209,0.14);
  --glow: rgba(217,119,87,0.16); --icon-fg: #FAF9F5;
}
html.claude-light {
  --label: #141413; --label2: #5E5D59; --label3: #8A8880;
  --fill: rgba(20,20,19,0.04); --fill2: rgba(20,20,19,0.07); --sep: rgba(20,20,19,0.08);
  --c0a: #C6613F; --c0b: #E5967A; --c1a: #A97A4C; --c1b: #D9B48A; --c2a: #6E5DB8; --c2b: #A99BE0;
  --c0t: #C6613F; --c1t: #9A6E43; --c2t: #6E5DB8;
  --green: #5E8C3A; --orange: #C26A17; --red: #C9463A;
  --root-bg: #FAF9F5; --card: #FFFFFF; --edge: rgba(20,20,19,0.09);
  --glow: rgba(217,119,87,0.10); --icon-fg: #FFFFFF;
}
html.claude .root { background: var(--root-bg); }
html.claude .root::before {
  background: radial-gradient(110% 55% at 10% 0%, var(--glow), transparent 62%);
}
html.claude .title { font-family: ui-serif, "New York", Georgia, serif; font-size: 18px; font-weight: 500; letter-spacing: -0.01em; }
html.claude .logo, html.claude .subtitle .dot { box-shadow: none; }
html.claude .num, html.claude .lg-val, html.claude .tile-n { font-family: ui-serif, "New York", Georgia, serif; font-weight: 500; letter-spacing: -0.02em; }
html.claude .lg-val small { font-family: -apple-system, sans-serif; opacity: .6; }
html.claude .tile-n { font-size: 30px; }
html.claude .lg-name { color: var(--label); font-weight: 500; font-size: 12px; }
html.claude .card { background: var(--card); border-radius: 12px; box-shadow: inset 0 0 0 0.5px var(--edge); }
html.claude-light .card { box-shadow: inset 0 0 0 0.5px var(--edge), 0 1px 2px rgba(20,20,19,0.04); }
html.claude .icon-btn { background: transparent; border-radius: 8px; box-shadow: inset 0 0 0 0.5px var(--edge); }
html.claude .icon-btn:hover { background: var(--fill2); }
html.claude .sec-title { font-family: ui-serif, "New York", Georgia, serif; font-size: 13px; font-weight: 500; color: var(--label); letter-spacing: 0; }
html.claude .tile { border-radius: 12px; background: color-mix(in srgb, var(--a) 12%, var(--card));
  box-shadow: inset 0 0 0 0.5px color-mix(in srgb, var(--a) 30%, transparent); }
html.claude .tile-icon { border-radius: 6px; background: var(--a); box-shadow: none; color: var(--icon-fg); }
html.claude .tile-label { font-weight: 500; }
html.claude .mini-track { background: var(--fill2); }
html.claude .mini-fill { background: var(--c0a); }
html.claude .link { border-radius: 10px; color: #FAF9F5; font-weight: 500; background: #C6613F;
  box-shadow: inset 0 0.5px 0 rgba(255,255,255,0.18); }
html.claude .link:hover { filter: none; background: #D97757; }
html.claude .retry { color: var(--label); }

/* ══ Mono: monochrome + monospace ════════════════════════════════════════ */
html.mono {
  --label: #111111; --label2: #5f5f5f; --label3: #9a9a9a;
  --fill: rgba(0,0,0,0.04); --fill2: rgba(0,0,0,0.08); --sep: rgba(0,0,0,0.12);
  --c0a: #111; --c0b: #111; --c1a: #5f5f5f; --c1b: #5f5f5f; --c2a: #a3a3a3; --c2b: #a3a3a3;
  --c0t: #111; --c1t: #111; --c2t: #111;
  --green: #111; --orange: #B35C00; --red: #D0021B;
}
html.mono body { font-family: ui-monospace, "SF Mono", Menlo, monospace; font-size: 12px; }
html.mono .root { background: #FFFFFF; }
html.mono .root::before { display: none; }
html.mono .logo { filter: grayscale(1) contrast(1.2); box-shadow: none; }
html.mono .title { font-size: 14px; font-weight: 600; letter-spacing: -0.02em; }
html.mono .lg-val { letter-spacing: -0.05em; }
html.mono .num, html.mono .lg-val, html.mono .tile-n { font-family: ui-monospace, "SF Mono", Menlo, monospace; font-weight: 600; }
html.mono .lg-name { color: #111; font-weight: 600; font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; }
html.mono .lg-sub, html.mono .tile-sub, html.mono .subtitle { font-size: 10px; }
html.mono .lg-sub { font-size: 9.5px; letter-spacing: -0.03em; white-space: nowrap; }
html.mono .tile-label { font-size: 10px; white-space: nowrap; letter-spacing: 0.02em; }
html.mono .card { background: #fff; border-radius: 3px; box-shadow: inset 0 0 0 1px #111; }
html.mono .icon-btn { border-radius: 3px; background: #fff; color: #111; box-shadow: inset 0 0 0 1px #111; }
html.mono .icon-btn:hover { background: #111; color: #fff; }
html.mono .subtitle .dot { box-shadow: none; border-radius: 0; }
html.mono .sec-title { color: #111; text-transform: uppercase; letter-spacing: 0.06em; font-size: 10.5px; }
html.mono .tile { border-radius: 3px; background: #fff; box-shadow: inset 0 0 0 1px #111; }
html.mono .tile:last-child { background: #111; color: #fff; }
html.mono .tile:last-child .tile-sub { color: rgba(255,255,255,0.6); }
html.mono .tile:last-child .tile-icon { background: #fff; color: #111; }
html.mono .tile-icon { border-radius: 2px; background: #111; color: #fff; box-shadow: none; }
html.mono .tile-label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; }
html.mono .mini-track { border-radius: 0; background: rgba(0,0,0,0.1); }
html.mono .mini-fill { border-radius: 0; background: #111; }
html.mono .link { border-radius: 3px; background: #111; color: #fff; box-shadow: none; font-weight: 500; text-transform: uppercase; letter-spacing: 0.06em; font-size: 11px; }
html.mono .link:hover { filter: none; background: #333; }
html.mono .rings circle { stroke-linecap: butt; }
html.mono .theme.on .sw { --accent: #111; }
html.mono .check { background: #111; }

/* Mono Color: same layout, flat bold colour */
html.mono-color {
  --c0a: #FF4F1F; --c0b: #FF4F1F; --c1a: #1F5BFF; --c1b: #1F5BFF; --c2a: #8B3DFF; --c2b: #8B3DFF;
  --c0t: #FF4F1F; --c1t: #1F5BFF; --c2t: #8B3DFF;
  --green: #00A651;
}
html.mono-color .logo { filter: none; }
html.mono-color .tile-icon { background: var(--a); }
html.mono-color .tile:last-child { background: #8B3DFF; box-shadow: inset 0 0 0 1px #111; }
html.mono-color .tile:last-child .tile-icon { background: #fff; color: #8B3DFF; }
html.mono-color .tile:last-child .tile-sub { color: rgba(255,255,255,0.75); }
html.mono-color .mini-fill { background: #00A651; }
html.mono-color .link { background: #FF4F1F; color: #111; box-shadow: inset 0 0 0 1px #111; }
html.mono-color .link:hover { background: #FF6A3D; }
html.mono-color .theme.on .sw { --accent: #FF4F1F; }
html.mono-color .check { background: #FF4F1F; }

/* ══ Liquid Glass ══════════════════════════════════════════════════════ */
html.glass {
  --label: #1D1D1F; --label2: rgba(60,60,67,0.72); --label3: rgba(60,60,67,0.5);
  --fill: rgba(255,255,255,0.35); --fill2: rgba(255,255,255,0.55); --sep: rgba(60,60,67,0.12);
  --c0a: #0A84FF; --c0b: #5AC8FA; --c1a: #30C55A; --c1b: #A6E36A; --c2a: #AF52DE; --c2b: #FF7AC6;
  --c0t: #0071E3; --c1t: #1F8F3E; --c2t: #9B3FD0;
  --green: #30C55A; --orange: #FF9500; --red: #FF3B30;
  --hl: inset 0 1px 0 rgba(255,255,255,0.95), inset 0 -1px 0 rgba(255,255,255,0.35), inset 0 0 0 0.5px rgba(255,255,255,0.7);
}
html.glass .root { background: rgba(255,255,255,0.22); }
html.glass .root::before { display: none; }
html.glass .title { font-size: 17px; font-weight: 700; letter-spacing: -0.025em; }
html.glass .subtitle .dot { box-shadow: 0 0 0 2px rgba(255,255,255,0.7); }
html.glass .logo { box-shadow: 0 4px 12px rgba(217,119,87,0.35), 0 0 0 2px rgba(255,255,255,0.7); }
html.glass .card, html.glass .tile, html.glass .icon-btn {
  background: linear-gradient(180deg, rgba(255,255,255,0.72), rgba(255,255,255,0.38));
  -webkit-backdrop-filter: blur(24px) saturate(180%); backdrop-filter: blur(24px) saturate(180%);
  box-shadow: var(--hl), 0 8px 24px rgba(30,30,60,0.10);
}
html.glass .card { border-radius: 22px; }
html.glass .hero { padding: 16px; }
html.glass .icon-btn { color: var(--label); }
html.glass .icon-btn:hover { background: rgba(255,255,255,0.85); }
html.glass .lg-name { color: var(--label); font-weight: 600; font-size: 12px; }
html.glass .lg-val { font-weight: 700; }
html.glass .lg-val small { opacity: .55; }
html.glass .sec-title { color: var(--label); font-size: 13px; font-weight: 700; letter-spacing: -0.01em; }
html.glass .tile { border-radius: 20px;
  background: linear-gradient(150deg, color-mix(in srgb, var(--a) 26%, rgba(255,255,255,0.7)), rgba(255,255,255,0.4) 70%); }
html.glass .tile-icon { border-radius: 50%; box-shadow: inset 0 1px 0 rgba(255,255,255,0.6), 0 3px 8px color-mix(in srgb, var(--a) 40%, transparent); }
html.glass .tile-n { color: var(--label); font-weight: 700; }
html.glass .tile-label { font-weight: 600; }
html.glass .foot { padding: 11px 14px; }
html.glass .mini-track { background: rgba(60,60,67,0.12); height: 6px; border-radius: 99px; }
html.glass .mini-fill { border-radius: 99px; }
html.glass .link { border-radius: 999px; min-height: 38px; color: #fff; font-weight: 600;
  background: linear-gradient(180deg, rgba(64,156,255,0.95), rgba(10,110,255,0.92));
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.6), inset 0 -1px 0 rgba(0,40,120,0.25), 0 8px 20px rgba(10,110,255,0.35); }

/* ══ ASCII: terminal ═════════════════════════════════════════════════════ */
html.ascii {
  --label: #E8E6DC; --label2: #9C9A92; --label3: #6B6A64;
  --fill: rgba(232,230,220,0.05); --fill2: rgba(232,230,220,0.1); --sep: rgba(232,230,220,0.15);
  --acc: #D97757; --green: #8FB573; --orange: #E5B45A; --red: #E5675A; --fable: #B4A7EA; --wk: #D9B48A;
  --c0a: #D97757; --c1a: #D9B48A; --c2a: #B4A7EA; --c3a: #8FB573;
}
#ascii { display: none; }
html.ascii #ascii { display: block; }
html.ascii .hero, html.ascii #resets, html.ascii #extra, html.ascii .usage-head { display: none !important; }
html.ascii body { font-family: Menlo, ui-monospace, monospace; font-size: 11.3px; }
html.ascii .root { background: #141413; }
html.ascii .root::before { display: none; }
html.ascii .logo { display: none; }
html.ascii .title { font-size: 13px; font-weight: 600; text-transform: lowercase; }
html.ascii .title::before { content: '✻ '; color: var(--acc); }
html.ascii .subtitle { font-size: 10.5px; }
html.ascii .subtitle .dot { border-radius: 0; box-shadow: none; }
html.ascii .icon-btn { border-radius: 0; background: transparent; color: var(--label2); box-shadow: inset 0 0 0 1px var(--sep); }
html.ascii .icon-btn:hover { color: var(--acc); box-shadow: inset 0 0 0 1px var(--acc); }
html.ascii pre { font: inherit; line-height: 1.3; white-space: pre; color: var(--label); }
html.ascii pre .d { color: var(--label3); }
html.ascii pre .m { color: var(--label2); }
html.ascii pre .a { color: var(--acc); }
html.ascii pre .w { color: var(--wk); }
html.ascii pre .f { color: var(--fable); }
html.ascii pre .g { color: var(--green); }
html.ascii pre .warning { color: var(--orange); }
html.ascii pre .critical { color: var(--red); }
html.ascii .link { border-radius: 0; background: transparent; color: var(--acc); box-shadow: inset 0 0 0 1px var(--acc);
  font-weight: 500; text-transform: lowercase; min-height: 30px; }
html.ascii .link::before { content: '['; } html.ascii .link::after { content: ']'; }
html.ascii .link:hover { filter: none; background: var(--acc); color: #141413; }
html.ascii .link svg { display: none; }
html.ascii .theme.on .sw { --accent: #D97757; }
html.ascii .check { background: #D97757; border-radius: 0; }
html.ascii .view-title { text-transform: lowercase; font-size: 13px; }
html.ascii .sw, html.ascii .back { border-radius: 0; }
.sw pre { font: 9px/1.35 Menlo, ui-monospace, monospace; white-space: pre; }

/* ══ Settings view ══════════════════════════════════════════════════════ */
.view-head { display: flex; align-items: center; gap: 8px; padding: 2px 2px 12px; }
.back { display: flex; align-items: center; gap: 2px; border: 0; background: none; font: inherit; font-size: 13px;
  color: var(--label2); padding: 4px 6px 4px 2px; border-radius: 6px; }
.back:hover { color: var(--label); background: var(--fill); }
.back svg { width: 14px; height: 14px; }
.view-title { font-size: 15px; font-weight: 600; flex: 1; text-align: center; margin-right: 50px; }
html.claude .view-title { font-family: ui-serif, "New York", Georgia, serif; font-weight: 500; font-size: 17px; }
.set-label { font-size: 11px; font-weight: 600; color: var(--label2); padding: 0 4px 6px; letter-spacing: 0.02em; }
.themes { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.theme { border: 0; background: none; font: inherit; color: inherit; text-align: left; padding: 0; border-radius: 12px; }
.theme:active { transform: scale(0.97); transition: transform 100ms ease-out; }
.sw { position: relative; height: 64px; border-radius: 10px; overflow: hidden; display: flex; align-items: center; gap: 8px; padding: 0 10px;
  box-shadow: inset 0 0 0 0.5px rgba(128,128,128,0.35); transition: box-shadow .15s; }
.theme.on .sw { box-shadow: 0 0 0 2px var(--accent, #0A84FF); }
html.claude .theme.on .sw { --accent: #D97757; }
.sw.split::after { content: ''; position: absolute; inset: 0 0 0 50%; background: #262624; z-index: 0; }
.sw > * { position: relative; z-index: 1; }
.sw-ring { width: 34px; height: 34px; flex: none; }
.sw-lines { flex: 1; display: flex; flex-direction: column; gap: 5px; }
.sw-lines i { display: block; height: 5px; border-radius: 3px; }
.theme-name { font-size: 12px; font-weight: 500; margin: 6px 2px 0; display: flex; align-items: center; justify-content: space-between; }
.theme-sub { font-size: 10.5px; color: var(--label3); margin: 1px 2px 0; }
.check { width: 14px; height: 14px; border-radius: 50%; display: none; place-items: center; background: var(--accent, #0A84FF); color: #fff; }
html.claude .check { background: #D97757; }
.theme.on .check { display: grid; }
.check svg { width: 8px; height: 8px; }

@media (prefers-reduced-motion: reduce) {
  .rings .arc, .mini-fill { transition: none; }
  .icon-btn.spin svg, .spinner { animation-duration: 2.5s; }
}
</style>
</head>
<body>
<div class="tip" id="tip"></div>
<div class="root" id="root">
  <div class="header" id="main-head">
    <div class="logo"></div>
    <div class="head-text">
      <div class="title">Claude Usage</div>
      <div class="subtitle" id="sub">Loading…</div>
    </div>
    <div class="head-btns">
    <button class="icon-btn" id="open-usage" title="Open usage page on claude.ai" onclick="post('open', 'https://claude.ai/settings/usage')">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3.5H3.5v9h9V10"/><path d="M9 2.5h4.5V7"/><path d="M13.5 2.5 7.5 8.5"/></svg>
    </button>
    <button class="icon-btn" id="gear" title="Settings" onclick="openSettings()">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="8" cy="8" r="2.2"/><path d="M8 1.8v1.6M8 12.6v1.6M14.2 8h-1.6M3.4 8H1.8M12.4 3.6l-1.1 1.1M4.7 11.3l-1.1 1.1M12.4 12.4l-1.1-1.1M4.7 4.7 3.6 3.6"/>
      </svg>
    </button>
    <button class="icon-btn" id="refresh" title="Refresh" onclick="refresh()">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
        <path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9"/><path d="M13.5 2.5v3h-3"/>
      </svg>
    </button>
    </div>
  </div>

  <div class="seg tabs" id="tabs">
    <button data-tab="limits" class="on" onclick="switchTab('limits')">Limits</button>
    <button data-tab="activity" onclick="switchTab('activity')">Activity</button>
  </div>

  <div id="state" class="state">
    <div class="spinner" id="spinner"></div>
    <div class="state-text" id="state-text">Fetching your limits…</div>
    <button class="retry" id="retry" style="display:none" onclick="refresh()">Try again</button>
  </div>

  <div id="settings" style="display:none">
    <div class="view-head">
      <button class="back" onclick="closeSettings()">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3 5 8l5 5"/></svg>Back
      </button>
      <div class="view-title">Settings</div>
    </div>
    <div class="set-label">Appearance</div>
    <div class="themes" id="themes"></div>
  </div>

  <div id="content" style="display:none">
    <div class="section" id="resets" style="display:none"></div>
    <div class="card foot" id="extra" style="display:none"></div>
    <div id="ascii"><pre id="ascii-pre"></pre></div>
    <div class="sec-head usage-head"><span class="sec-title">Usage limits</span><span class="sec-count" id="usage-src"></span></div>
    <div class="card hero">
      <div class="hero-top">
        <svg class="rings" id="rings" viewBox="0 0 112 112"></svg>
        <div class="legend" id="lg-main"></div>
      </div>
      <div id="lg-rest"></div>
    </div>
  </div>
  <div id="activity" style="display:none">
    <div class="act-filters">
      <div class="seg" id="rng"></div>
      <div class="seg" id="srcs"></div>
    </div>
    <div id="act-main">
      <div class="stats" id="ov"></div>
      <div class="card heat">
        <div class="heat-head"><span class="heat-title">Last 13 weeks</span><span class="heat-legend" id="heat-legend"></span></div>
        <div class="heat-months" id="heat-months"></div>
        <div class="heat-grid" id="heat"></div>
      </div>
      <div class="card models" id="models"></div>
    </div>
    <div class="card dayv" id="dayv" style="display:none"></div>
    <div class="act-foot" id="act-foot">Reading your Claude Code logs…</div>
  </div>
  <span id="link" style="display:none"></span>
</div>

<script>
const STROKE = 12, GAP = 3, SIZE = 112;
let hasData = false;

function post(name, v) {
  try { window.webkit.messageHandlers[name].postMessage(v); } catch (e) {}
}
function reportHeight() {
  requestAnimationFrame(() => post('resize', document.getElementById('root').offsetHeight));
}
function refresh() {
  document.getElementById('refresh').classList.add('spin');
  post('refresh', '');
}
function esc(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function buildRings(n) {
  const svg = document.getElementById('rings');
  if (svg.dataset.n == n) return;
  svg.dataset.n = n;
  let defs = '<defs>', body = '';
  for (let i = 0; i < n; i++) {
    const r = SIZE / 2 - STROKE / 2 - i * (STROKE + GAP);
    const c = 2 * Math.PI * r;
    defs += `<linearGradient id="g${i}" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="var(--c${i}b)"/><stop offset="1" stop-color="var(--c${i}a)"/></linearGradient>`;
    body += `<g class="ring" data-ring="${i}"><circle cx="56" cy="56" r="${r}" stroke="var(--c${i}a)" stroke-width="${STROKE}" opacity=".2"/>
      <circle class="arc" id="arc${i}" cx="56" cy="56" r="${r}" stroke="url(#g${i})" stroke-width="${STROKE}"
        stroke-dasharray="${c}" stroke-dashoffset="${c}" data-c="${c}" transform="rotate(-90 56 56)"/></g>`;
  }
  svg.innerHTML = defs + '</defs>' + body;
}

function update(d) {
  hasData = true;
  renderAscii(d);
  const limits = d.limits.slice(0, 4);
  document.getElementById('state').style.display = 'none';
  document.getElementById('content').style.display = tab === 'limits' ? 'block' : 'none';
  document.getElementById('refresh').classList.remove('spin');

  const worst = limits.reduce((w, l) => l.severity === 'critical' ? 'critical'
                  : (l.severity === 'warning' && w !== 'critical') ? 'warning' : w, 'normal');
  const statusText = {normal: 'Within limits', warning: 'Nearing a limit', critical: 'Limit reached'}[worst];
  const statusCol = {normal: 'var(--green)', warning: 'var(--orange)', critical: 'var(--red)'}[worst];
  const sub = document.getElementById('sub');
  sub.classList.remove('warn');
  sub.innerHTML = `<span class="dot" title="${statusText}" style="background:${statusCol};color:${statusCol}"></span>` +
    [d.plan, worst === 'normal' ? '' : statusText, d.updated].filter(Boolean).map(esc).join(' · ');

  buildRings(limits.length);
  requestAnimationFrame(() => limits.forEach((l, i) => {
    const arc = document.getElementById('arc' + i);
    const c = +arc.dataset.c;
    const p = Math.max(0, Math.min(100, l.pct));
    arc.setAttribute('stroke-dashoffset', c * (1 - p / 100));
    arc.style.opacity = p === 0 ? 0 : 1;
  }));

  curLimits = limits;
  const lgItem = (l, i) => `
    <div class="lg" data-ring="${i}">
      <div class="lg-top">
        <span class="lg-name">${esc(l.label.replace('Weekly · ', ''))}</span>
        <span class="lg-val num ${esc(l.severity)}" style="color:var(--c${i}t)">${Math.round(l.pct)}<small>%</small></span>
      </div>
      <div class="lg-sub">Resets ${esc(l.reset)}</div>
    </div>`;
  document.getElementById('lg-main').innerHTML = limits.length ? lgItem(limits[0], 0) : '';
  document.getElementById('lg-rest').innerHTML = limits.slice(1).map((l, i) => lgItem(l, i + 1)).join('');

  const rs = document.getElementById('resets');
  const groups = d.resets || [];
  if (groups.length) {
    const total = groups.reduce((n, g) => n + g.left, 0);
    const KIND = {
      full:  ['var(--c1a)', 'var(--c1b)', '<path d="M11 6.5A4.5 4.5 0 1 1 9.7 3.3"/><path d="M11 1.8v2.6H8.4"/>'],
      fable: ['var(--c2a)', 'var(--c2b)', '<path d="M6.5 1.2 7.8 5.2 11.8 6.5 7.8 7.8 6.5 11.8 5.2 7.8 1.2 6.5 5.2 5.2Z" fill="currentColor"/>'],
    };
    rs.innerHTML = `<div class="sec-head"><span class="sec-title">Limit resets</span>
        <span class="sec-count">${total} available</span></div><div class="tiles">` +
      groups.map(g => { const [a, b, path] = KIND[g.kind] || KIND.full; return `
      <div class="tile" style="--a:${a};--b:${b}">
        <div class="tile-top">
          <span class="tile-icon"><svg viewBox="0 0 13 13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${path}</svg></span>
          <span class="tile-n num">${g.left}</span>
        </div>
        <div class="tile-label">${esc(g.label)}</div>
        <div class="tile-sub">Use by ${esc(g.until)}${g.ready ? '' : ' · not yet'}</div>
      </div>`; }).join('') + '</div>';
    rs.style.display = 'block';
  } else {
    rs.style.display = 'none';
  }

  const ex = document.getElementById('extra');
  if (d.extra) {
    const pct = d.extra.limit ? Math.min(100, d.extra.used / d.extra.limit * 100) : 0;
    ex.innerHTML = `<span class="foot-label">Extra usage</span>
      <span class="foot-val">${d.extra.enabled
        ? `<span class="mini-track"><span class="mini-fill" id="xfill"></span></span>${esc(d.extra.text)}`
        : '<span style="color:var(--label3)">Off</span>'}</span>`;
    ex.style.display = 'flex';
    const xf = document.getElementById('xfill');
    if (xf) requestAnimationFrame(() => { xf.style.width = Math.max(pct, 0) + '%';
      if (pct >= 80) xf.style.background = 'var(--red)'; else if (pct >= 50) xf.style.background = 'var(--orange)'; });
  } else {
    ex.style.display = 'none';
  }
  reportHeight();
}

function showError(msg) {
  document.getElementById('refresh').classList.remove('spin');
  const sub = document.getElementById('sub');
  if (hasData) {               // keep the last good numbers, just flag the failed refresh
    sub.textContent = "Couldn't refresh · " + msg;
    sub.classList.add('warn');
    return;
  }
  sub.textContent = 'Not connected';
  document.getElementById('spinner').style.display = 'none';
  document.getElementById('state-text').textContent = msg;
  document.getElementById('retry').style.display = 'block';
  reportHeight();
}


/* ── ASCII renderer ── */
const AW = 40;                                       // box width in characters
function seg(t, c) { return {t: String(t), c: c || ''}; }
function line(segs) {                                // pad a row of segments to the box interior
  const inner = AW - 4;
  let len = segs.reduce((n, s) => n + [...s.t].length, 0);
  if (len > inner) { const last = segs[segs.length - 1]; last.t = [...last.t].slice(0, inner - len + [...last.t].length - 1).join('') + '…'; len = inner; }
  return [seg('│ ', 'd'), ...segs, seg(' '.repeat(inner - len)), seg(' │', 'd')];
}
function boxTop(title) { return [seg('┌─ ', 'd'), seg(title, 'm'), seg(' ' + '─'.repeat(AW - 5 - title.length) + '┐', 'd')]; }
function boxBottom() { return [seg('└' + '─'.repeat(AW - 2) + '┘', 'd')]; }
function bar(p, n) { const f = Math.round(Math.max(0, Math.min(100, p)) / 100 * n); return '█'.repeat(f) + '░'.repeat(n - f); }
function paint(rows) {
  return rows.map(r => r.map(s => s.c ? `<span class="${s.c}">${esc(s.t)}</span>` : esc(s.t)).join('')).join('\n');
}
function renderAscii(d) {
  const col = ['a', 'w', 'f', 'g'];
  const usage = [boxTop('usage')];
  d.limits.slice(0, 4).forEach((l, i) => {
    const name = l.label.replace('Weekly · ', '').toLowerCase().slice(0, 8).padEnd(9);
    const pct = String(Math.round(l.pct)).padStart(3) + '%';
    const sev = l.severity !== 'normal' ? l.severity : '';
    usage.push(line([seg(name), seg(bar(l.pct, 22), sev || col[i]), seg(' '), seg(pct, sev)]));
    usage.push(line([seg('         ↳ resets ' + l.reset.toLowerCase(), 'd')]));
  });
  usage.push(boxBottom());
  const rows = [];
  if ((d.resets || []).length) {
    const total = d.resets.reduce((n, g) => n + g.left, 0);
    rows.push(boxTop(`resets · ${total} left`));
    d.resets.forEach(g => {
      const name = (g.kind === 'fable' ? 'fable' : 'full limit').padEnd(11);
      rows.push(line([seg('[' + g.left + '] ', g.kind === 'fable' ? 'f' : 'g'), seg(name), seg('use by ' + g.until.toLowerCase(), 'm')]));
    });
    rows.push(boxBottom());
  }
  if (d.extra) {
    rows.push(boxTop('extra usage'));
    rows.push(line(d.extra.enabled ? [seg(bar(d.extra.limit ? d.extra.used / d.extra.limit * 100 : 0, 10), 'g'), seg('  ' + d.extra.text)] : [seg('off', 'm')]));
    rows.push(boxBottom());
  }
  document.getElementById('ascii-pre').innerHTML = paint(rows.concat(usage));
}


/* ── Tabs ── */
let tab = 'limits';
function switchTab(t) {
  tab = t;
  document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === t));
  const lim = t === 'limits';
  document.getElementById('content').style.display = lim && hasData ? 'block' : 'none';
  document.getElementById('state').style.display = lim && !hasData ? 'flex' : 'none';
  document.getElementById('activity').style.display = lim ? 'none' : 'block';
  if (!lim) { post('activity', ''); renderActivity(); }
  reportHeight();
}

/* ── Activity (local Claude Code logs) ── */
let act = null, actRange = '30', actSrc = 'all', actDay = null;
const SRC_NAMES = {vscode: 'VS Code', cli: 'CLI', desktop: 'Desktop', other: 'Other'};
const fmtN = n => n >= 1e9 ? (n / 1e9).toFixed(1) + 'B' : n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M'
  : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'K' : String(n);
const fmtHour = h => h == null ? '—' : `${String(h).padStart(2, '0')}:00`;
function modelName(id) {
  const m = String(id).replace(/^claude-/, '').replace(/-\d{8}$/, '').split('-');
  const fam = m.shift() || id;
  return fam.charAt(0).toUpperCase() + fam.slice(1) + (m.length ? ' ' + m.join('.') : '');
}
const dayKey = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

function updateActivity(data) {
  act = data;
  if (tab === 'activity') renderActivity();
}

function sumDays(keys) {
  const t = {u: 0, a: 0, h: Array(24).fill(0), m: {}, c: {}, s: new Set(), days: 0};
  keys.forEach(k => {
    const bySrc = act.days[k] || {};
    let any = false;
    Object.entries(bySrc).forEach(([src, b]) => {
      if (actSrc !== 'all' && src !== actSrc) return;
      t.u += b.u; t.a += b.a;
      b.h.forEach((x, i) => t.h[i] += x);
      Object.entries(b.m).forEach(([mod, v]) => {
        const r = t.m[mod] || (t.m[mod] = [0, 0, 0, 0]);
        v.forEach((x, i) => r[i] += x);
      });
      Object.entries(b.c || {}).forEach(([mod, x]) => {     // null = no known price for this model
        t.c[mod] = x == null || t.c[mod] === null ? null : (t.c[mod] || 0) + x;
      });
      b.s.forEach(x => t.s.add(x));
      if (b.u + b.a > 0) any = true;
    });
    if (any) t.days++;
  });
  return t;
}
const tokIO = t => Object.values(t.m).reduce((n, v) => n + v[0] + v[1], 0);
const tokAll = t => Object.values(t.m).reduce((n, v) => n + v[0] + v[1] + v[2] + v[3], 0);
const fmtUSD = x => x == null ? '—' : x > 0 && x < .01 ? '<$0.01'
  : '$' + x.toLocaleString('en-US', x >= 1000 ? {maximumFractionDigits: 0} : {minimumFractionDigits: 2, maximumFractionDigits: 2});
function costText(t) {                               // "+" = some tokens have no known price
  const v = Object.values(t.c), known = v.filter(x => x != null);
  if (v.length && !known.length) return '—';
  return fmtUSD(known.reduce((n, x) => n + x, 0)) + (known.length < v.length ? '+' : '');
}
const peak = t => { const mx = Math.max(...t.h); return mx > 0 ? t.h.indexOf(mx) : null; };
const topModel = t => { const e = Object.entries(t.m).sort((a, b) => (b[1][0] + b[1][1]) - (a[1][0] + a[1][1]))[0]; return e ? modelName(e[0]) : '—'; };

function rangeKeys() {
  const all = Object.keys(act.days).sort();
  if (actRange === 'all') return all;
  const n = +actRange, out = [], d = new Date();
  for (let i = 0; i < n; i++) { out.push(dayKey(d)); d.setDate(d.getDate() - 1); }
  return out;
}

function segButtons(el, items, cur, fn) {
  el.innerHTML = items.map(([v, label]) => `<button class="${v === cur ? 'on' : ''}" onclick="${fn}('${v}')">${label}</button>`).join('');
}
function setRange(v) { actRange = v; renderActivity(); }
function setSrc(v) { actSrc = v; renderActivity(); }

function renderActivity() {
  clearHover();
  const foot = document.getElementById('act-foot');
  if (!act) { foot.textContent = 'Reading your Claude Code logs…'; reportHeight(); return; }
  segButtons(document.getElementById('rng'), [['7', '7D'], ['30', '30D'], ['all', 'All']], actRange, 'setRange');
  const srcs = new Set();
  Object.values(act.days).forEach(b => Object.keys(b).forEach(s => srcs.add(s)));
  const srcEl = document.getElementById('srcs');
  if (srcs.size > 1) {
    segButtons(srcEl, [['all', 'All']].concat([...srcs].sort().map(s => [s, SRC_NAMES[s] || s])), actSrc, 'setSrc');
    srcEl.style.display = '';
  } else srcEl.style.display = 'none';

  if (actDay) { renderDay(); }
  else {
    document.getElementById('act-main').style.display = '';
    document.getElementById('dayv').style.display = 'none';
    const t = sumDays(rangeKeys());
    const tiles = [['Sessions', t.s.size], ['Tokens', fmtN(tokIO(t))], ['All tokens', fmtN(tokAll(t))],
                   ['Active days', t.days], ['Peak hour', fmtHour(peak(t))], ['Top model', topModel(t)]];
    document.getElementById('ov').innerHTML = `<div class="stat wide"><div class="stat-k">Cost at API prices</div><div class="stat-v">${esc(costText(t))}</div></div>` + tiles.map(([k, v]) =>
      `<div class="stat"><div class="stat-k">${k}</div><div class="stat-v">${esc(v)}</div></div>`).join('');
    renderHeat();
    document.getElementById('models').innerHTML = modelRows(t) || '<div class="mrow" style="color:var(--label3);font-size:12px">No usage in this range</div>';
  }
  foot.textContent = `From your local Claude Code logs · ${Object.keys(act.days).length} days kept · scanned ${act.scanned}`;
  reportHeight();
}

function modelRows({m, c}) {
  const KC = ['var(--c0a)', 'var(--c1a)', 'var(--c2a)', 'var(--c3a, #FF9F0A)'];
  const KN = ['Input', 'Output', 'Cache read', 'Cache write'];
  return Object.entries(m).sort((a, b) => (b[1][0] + b[1][1] + b[1][2] + b[1][3]) - (a[1][0] + a[1][1] + a[1][2] + a[1][3]))
    .map(([mod, v]) => {
      const tot = v[0] + v[1] + v[2] + v[3] || 1;
      return `<div class="mrow"><div class="mtop"><span class="mname">${esc(modelName(mod))}</span><span class="mtot">${fmtN(tot)}<b>${esc(fmtUSD(c[mod]))}</b></span></div>
        <div class="mbar">${v.map((x, i) => `<i data-seg="${KN[i]}|${fmtN(x)}|${(x / tot * 100).toFixed(x / tot < .01 ? 2 : 0)}|${KC[i]}" style="width:${x / tot * 100}%;background:${KC[i]}"></i>`).join('')}</div>
        <div class="mleg">${v.map((x, i) => `<span style="--k:${KC[i]}">${KN[i]} <b>${fmtN(x)}</b></span>`).join('')}</div></div>`;
    }).join('');
}

function heatLevel(n, max) { if (!n) return 0; const r = n / max; return r > .75 ? 4 : r > .5 ? 3 : r > .25 ? 2 : 1; }
const HEAT = ['var(--fill2)', 'color-mix(in srgb, var(--c0a) 28%, transparent)', 'color-mix(in srgb, var(--c0a) 52%, transparent)',
              'color-mix(in srgb, var(--c0a) 76%, transparent)', 'var(--c0a)'];
function renderHeat() {
  const WEEKS = 13, today = new Date(); today.setHours(0, 0, 0, 0);
  const start = new Date(today); start.setDate(start.getDate() - ((today.getDay() + 6) % 7) - (WEEKS - 1) * 7);  // Monday
  const cells = [], months = [], vals = {};
  let max = 0;
  for (let i = 0; i < WEEKS * 7; i++) {
    const d = new Date(start); d.setDate(start.getDate() + i);
    const k = dayKey(d), t = sumDays([k]), n = t.u + t.a;
    vals[k] = n; if (d <= today) max = Math.max(max, n);
  }
  for (let i = 0; i < WEEKS * 7; i++) {
    const d = new Date(start); d.setDate(start.getDate() + i);
    const k = dayKey(d), future = d > today;
    if (i % 7 === 0) months.push(d.getDate() <= 7 ? d.toLocaleString('en', {month: 'short'}) : '');
    cells.push(future ? '<div class="hc empty"></div>'
      : `<div class="hc${k === dayKey(today) ? ' today' : ''}" data-k="${k}" style="background:${HEAT[heatLevel(vals[k], max)]}" onclick="openDay('${k}')"></div>`);
  }
  document.getElementById('heat').innerHTML = cells.join('');
  document.getElementById('heat-months').innerHTML = months.map(m => `<span>${m}</span>`).join('');
  document.getElementById('heat-legend').innerHTML = 'Less' + HEAT.map(c => `<i style="background:${c}"></i>`).join('') + 'More';
}

function openDay(k) { actDay = k; renderActivity(); }
function shiftDay(n) { const d = new Date(actDay + 'T12:00'); d.setDate(d.getDate() + n); actDay = dayKey(d); renderActivity(); }
function closeDay() { actDay = null; renderActivity(); }
function renderDay() {
  document.getElementById('act-main').style.display = 'none';
  const el = document.getElementById('dayv'); el.style.display = 'block';
  const t = sumDays([actDay]), all = tokAll(t);
  const tot = [0, 1, 2, 3].map(i => Object.values(t.m).reduce((n, v) => n + v[i], 0));
  const d = new Date(actDay + 'T12:00'), isToday = actDay === dayKey(new Date());
  el.innerHTML = `
    <div class="dayv-head">
      <button class="back" onclick="closeDay()"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3 5 8l5 5"/></svg>Back</button>
      <span class="dayv-title">${d.toLocaleDateString('en', {weekday: 'short', day: 'numeric', month: 'short'})}</span>
      <span class="dayv-nav"><button onclick="shiftDay(-1)">◀</button><button onclick="shiftDay(1)" ${isToday ? 'disabled' : ''}>▶</button></span>
    </div>
    <div class="dayv-top">
      <div><div class="dayv-big num">${fmtN(all)}</div><div class="dayv-sub">all tokens, including cache</div></div>
      <div><div class="dayv-big num">${esc(costText(t))}</div><div class="dayv-sub">at API prices</div></div>
    </div>
    <div class="kv">
      <div><span>Input</span><span>${fmtN(tot[0])}</span></div><div><span>Output</span><span>${fmtN(tot[1])}</span></div>
      <div><span>Cache read</span><span>${fmtN(tot[2])}</span></div><div><span>Cache write</span><span>${fmtN(tot[3])}</span></div>
      <div><span>Your messages</span><span>${t.u}</span></div><div><span>Claude replies</span><span>${t.a}</span></div>
      <div><span>Sessions</span><span>${t.s.size}</span></div><div><span>Peak hour</span><span>${fmtHour(peak(t))}</span></div>
    </div>
    <div class="models" style="padding:0;margin-top:6px">${modelRows(t)}</div>`;
}


/* ── Hover interactions ── */
let curLimits = [];
const tipEl = () => document.getElementById('tip');
function showTip(html, e) {
  const t = tipEl();
  if (t.dataset.html !== html) { t.innerHTML = html; t.dataset.html = html; }
  t.classList.add('on');
  const r = t.getBoundingClientRect(), W = document.getElementById('root').offsetWidth || window.innerWidth;
  let x = e.clientX + 14, y = e.clientY - r.height - 12;
  if (x + r.width > W - 6) x = Math.max(6, e.clientX - r.width - 14);
  if (y < 6) y = e.clientY + 18;
  t.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
}
function hideTip() { tipEl().classList.remove('on'); }

function focusRing(i) {
  const svg = document.getElementById('rings'), hero = document.querySelector('.hero');
  svg.classList.toggle('focus', i !== null); hero.classList.toggle('focus', i !== null);
  document.querySelectorAll('[data-ring]').forEach(el => el.classList.toggle('on', i !== null && +el.dataset.ring === i));
}
function ringTip(i) {
  const l = curLimits[i]; if (!l) return '';
  const p = Math.round(l.pct), left = Math.max(0, 100 - p);
  return `<div class="tip-k"><i style="background:var(--c${i}a)"></i>${esc(l.label)}</div>
    <div class="tip-v">${p}<small>% used</small></div>
    <div class="tip-s">${left}% left · resets ${esc(l.reset)}</div>`;
}
function heatTip(k) {
  const t = sumDays([k]), d = new Date(k + 'T12:00');
  const date = d.toLocaleDateString('en', {weekday: 'short', day: 'numeric', month: 'short'});
  if (!t.u && !t.a) return `<div class="tip-date">${date}</div><div class="tip-s">No activity</div>`;
  return `<div class="tip-date">${date}</div>
    <div class="tip-row"><span>Your messages</span><b>${t.u}</b></div>
    <div class="tip-row"><span>Claude replies</span><b>${t.a}</b></div>
    <div class="tip-row"><span>Tokens</span><b>${fmtN(tokIO(t))}</b></div>
    <div class="tip-row"><span>With cache</span><b>${fmtN(tokAll(t))}</b></div>
    <div class="tip-row"><span>At API prices</span><b>${esc(costText(t))}</b></div>
    <div class="tip-row"><span>Sessions</span><b>${t.s.size}</b></div>
    <div class="tip-s" style="margin-top:4px">Click for details</div>`;
}
let hovered = null;
function clearHover() {
  if (!hovered && !tipEl().classList.contains('on')) return;
  focusRing(null);
  document.querySelectorAll('.hc.hover, .mbar i.hover').forEach(el => el.classList.remove('hover'));
  document.querySelectorAll('.heat-grid.focus, .mbar.focus').forEach(el => el.classList.remove('focus'));
  hideTip(); hovered = null;
}
document.addEventListener('pointermove', e => {
  const ring = e.target.closest && e.target.closest('[data-ring]');
  if (ring) {
    const i = +ring.dataset.ring;
    if (hovered !== ring) { clearHover(); hovered = ring; focusRing(i); }
    showTip(ringTip(i), e); return;
  }
  const cell = e.target.closest && e.target.closest('.hc[data-k]');
  if (cell) {
    if (hovered !== cell) { clearHover(); hovered = cell; cell.classList.add('hover'); cell.parentElement.classList.add('focus'); }
    showTip(heatTip(cell.dataset.k), e); return;
  }
  const seg = e.target.closest && e.target.closest('[data-seg]');
  if (seg) {
    if (hovered !== seg) { clearHover(); hovered = seg; seg.classList.add('hover'); seg.parentElement.classList.add('focus'); }
    const [name, val, pct, col] = seg.dataset.seg.split('|');
    showTip(`<div class="tip-k"><i style="background:${col}"></i>${name}</div><div class="tip-v">${val}</div><div class="tip-s">${pct}% of this model's tokens</div>`, e);
    return;
  }
  // pointer is in a gap inside the same group (between squares, rings or bar segments): keep state, just follow
  const GROUP = '.heat-grid, .rings, .mbar';
  const grp = e.target.closest && e.target.closest(GROUP);
  if (hovered && grp && hovered.closest && hovered.closest(GROUP) === grp) {
    if (document.contains(hovered)) { tipEl().classList.contains('on') && showTip(tipEl().dataset.html, e); return; }
  }
  clearHover();
});
document.addEventListener('pointerleave', clearHover);
document.documentElement.addEventListener('mouseleave', clearHover);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { if (actDay) closeDay(); else post('close', ''); }
  if (actDay && e.key === 'ArrowLeft') shiftDay(-1);
  if (actDay && e.key === 'ArrowRight' && actDay !== dayKey(new Date())) shiftDay(1);
});

/* ── Themes & settings ── */
const THEMES = [
  {id: 'auto',         name: 'Claude Auto',  sub: 'Follows your Mac', bg: '#FAF9F5', split: true,
   ring: ['#C6613F', '#D4A27F', '#8A7BC4'], line: 'rgba(20,20,19,.14)'},
  {id: 'claude-light', name: 'Claude Light', sub: 'Ivory',            bg: '#FAF9F5',
   ring: ['#C6613F', '#D4A27F', '#8A7BC4'], line: 'rgba(20,20,19,.14)'},
  {id: 'claude-dark',  name: 'Claude Dark',  sub: 'Warm charcoal',    bg: '#262624',
   ring: ['#E8957A', '#E3C18F', '#C3B8EC'], line: 'rgba(250,249,245,.18)'},
  {id: 'vivid',        name: 'Vivid',        sub: 'Bright glass',     bg: 'linear-gradient(135deg,#16233d,#2a1838)',
   ring: ['#5EDCFF', '#B8F35A', '#FF6FB5'], line: 'rgba(255,255,255,.2)'},
  {id: 'mono',         name: 'Mono',         sub: 'Black & white',    bg: '#FFFFFF',
   ring: ['#111', '#5f5f5f', '#a3a3a3'], line: 'rgba(0,0,0,.2)', square: true},
  {id: 'mono-color',   name: 'Mono Color',   sub: 'Flat & bold',      bg: '#FFFFFF',
   ring: ['#FF4F1F', '#1F5BFF', '#8B3DFF'], line: 'rgba(0,0,0,.2)'},
  {id: 'glass',        name: 'Liquid Glass', sub: 'Frosted & glossy',  bg: 'radial-gradient(70% 70% at 20% 10%,#FFB89A,transparent 70%),radial-gradient(70% 70% at 90% 60%,#C9AEFF,transparent 70%),#F3EAF3',
   ring: ['#0A84FF', '#30C55A', '#AF52DE'], line: 'rgba(255,255,255,.85)'},
  {id: 'ascii',        name: 'ASCII',        sub: 'Terminal',         bg: '#141413',
   html: `<pre><span style="color:#6B6A64">┌─ usage ───────┐</span>
<span style="color:#6B6A64">│</span> <span style="color:#E8E6DC">ses</span> <span style="color:#D97757">████░░░░░</span> <span style="color:#6B6A64">│</span>
<span style="color:#6B6A64">│</span> <span style="color:#E8E6DC">wk </span> <span style="color:#D9B48A">██░░░░░░░</span> <span style="color:#6B6A64">│</span>
<span style="color:#6B6A64">└───────────────┘</span></pre>`},
];
let theme = '__THEME__';
const darkMQ = window.matchMedia('(prefers-color-scheme: dark)');

function applyTheme() {
  const cls = theme === 'auto' ? ['claude', darkMQ.matches ? 'claude-dark' : 'claude-light']
            : theme.startsWith('claude-') ? ['claude', theme]
            : theme === 'mono-color' ? ['mono', 'mono-color'] : [theme];
  document.documentElement.className = cls.join(' ');
  document.querySelectorAll('.theme').forEach(b => b.classList.toggle('on', b.dataset.id === theme));
}
darkMQ.addEventListener('change', () => { if (theme === 'auto') applyTheme(); });

function swatch(t) {
  if (t.html) return `<div class="sw" style="background:${t.bg}">${t.html}</div>`;
  const arcs = t.ring.map((c, i) => {
    const r = 15 - i * 5, len = 2 * Math.PI * r;
    return `<circle cx="17" cy="17" r="${r}" fill="none" stroke="${c}" stroke-width="3.4" opacity=".25"/>
            <circle cx="17" cy="17" r="${r}" fill="none" stroke="${c}" stroke-width="3.4" stroke-linecap="round"
              stroke-dasharray="${len}" stroke-dashoffset="${len * (0.35 + i * 0.18)}" transform="rotate(-90 17 17)"/>`;
  }).join('');
  return `<div class="sw${t.split ? ' split' : ''}" style="background:${t.bg}">
      <svg class="sw-ring" viewBox="0 0 34 34">${arcs}</svg>
      <div class="sw-lines"><i style="background:${t.line};width:80%"></i><i style="background:${t.line};width:55%"></i><i style="background:${t.ring[0]};width:40%"></i></div>
    </div>`;
}
function renderThemes() {
  document.getElementById('themes').innerHTML = THEMES.map(t => `
    <button class="theme" data-id="${t.id}" onclick="pickTheme('${t.id}')">
      ${swatch(t)}
      <div class="theme-name">${t.name}<span class="check"><svg viewBox="0 0 8 8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M1.5 4.2 3.2 5.8 6.5 2.3"/></svg></span></div>
      <div class="theme-sub">${t.sub}</div>
    </button>`).join('');
}
function pickTheme(id) {
  theme = id;
  applyTheme();
  post('setTheme', id);
}
function openSettings() {
  ['main-head', 'tabs', 'content', 'state', 'activity', 'link'].forEach(id => document.getElementById(id).dataset.prev = document.getElementById(id).style.display);
  ['main-head', 'tabs', 'content', 'state', 'activity', 'link'].forEach(id => document.getElementById(id).style.display = 'none');
  document.getElementById('settings').style.display = 'block';
  reportHeight();
}
function closeSettings() {
  document.getElementById('settings').style.display = 'none';
  ['main-head', 'tabs', 'content', 'state', 'activity', 'link'].forEach(id => {
    const el = document.getElementById(id); el.style.display = el.dataset.prev || ''; });
  reportHeight();
}
renderThemes();
applyTheme();
reportHeight();
</script>
</body>
</html>"""


def _logo_data_uri():
    try:
        import base64
        with open(APP_ICON_PATH, 'rb') as f:
            return 'data:image/png;base64,' + base64.b64encode(f.read()).decode()
    except OSError:
        return ''


HTML = HTML.replace('__LOGO__', _logo_data_uri())


# ── Auth ──────────────────────────────────────────────────────────────────────

def get_auth_token():
    try:
        raw = subprocess.check_output(
            ['security', 'find-generic-password', '-s', 'Claude Code-credentials', '-w'],
            stderr=subprocess.DEVNULL,
        ).decode().strip()
        return json.loads(raw)['claudeAiOauth']['accessToken']
    except Exception:
        return None


# ── Usage ─────────────────────────────────────────────────────────────────────

def _parse_time(value):
    """Accepts an ISO-8601 string or a unix timestamp; returns an aware datetime or None."""
    if value in (None, ''):
        return None
    try:
        return datetime.fromtimestamp(float(value), timezone.utc)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None


def format_reset(value):
    dt = _parse_time(value)
    if dt is None:
        return '—'
    delta = (dt - datetime.now(timezone.utc)).total_seconds()
    if delta <= 60:
        return 'shortly'
    h, m = int(delta // 3600), int((delta % 3600) // 60)
    if h < 24:
        return f'in {h} hr {m} min' if h else f'in {m} min'
    return dt.astimezone().strftime('%a %H:%M')


def _label(limit):
    kind = limit.get('kind', '')
    model = ((limit.get('scope') or {}).get('model') or {}).get('display_name')
    if kind == 'session':
        return 'Session'
    if kind == 'weekly_all':
        return 'Weekly'
    if model:
        return f'Weekly · {model}' if limit.get('group') == 'weekly' else model
    return kind.replace('_', ' ').capitalize()


def parse_resets(ce):
    """Group limit-reset grants into 'Full reset' and 'Fable reset' rows."""
    groups = {}
    for g in (ce or {}).get('grants') or []:
        left = int(g.get('resets_left') or 0)
        if left <= 0:
            continue
        text = f"{g.get('id', '')} {g.get('label', '')}".lower()
        kind = 'fable' if 'fable' in text else 'full'
        ends = _parse_time(g.get('ends_at'))
        grp = groups.setdefault(kind, {'kind': kind, 'left': 0, 'ends': None, 'ready': False})
        grp['left'] += left
        grp['ready'] = grp['ready'] or bool(g.get('usable_now'))
        if ends and (grp['ends'] is None or ends < grp['ends']):
            grp['ends'] = ends
    out = []
    for kind in ('full', 'fable'):
        if kind in groups:
            g = groups[kind]
            name = 'Full limit reset' if kind == 'full' else 'Fable reset'
            out.append({'kind': kind, 'left': g['left'], 'ready': g['ready'],
                        'label': name + ('s' if g['left'] > 1 else ''),
                        'until': g['ends'].astimezone().strftime('%-d %b') if g['ends'] else '—'})
    return out


def fetch_usage(token):
    headers = {
        'authorization': f'Bearer {token}',
        'anthropic-beta': 'oauth-2025-04-20',
        'content-type': 'application/json',
    }
    url = USAGE_URL
    if EXTRAS:
        headers.update(EXTRAS.extra_headers())
        url += EXTRAS.USAGE_QUERY
    resp = requests.get(url, headers=headers, timeout=15)
    if resp.status_code == 429:
        raise RuntimeError('Rate limited, will retry')
    if resp.status_code == 401:
        raise RuntimeError('Sign-in expired — open Claude Code')
    resp.raise_for_status()
    u = resp.json()

    limits = []
    for l in u.get('limits') or []:
        limits.append({
            'label': _label(l),
            'pct': float(l.get('percent') or 0),
            'reset': format_reset(l.get('resets_at')),
            'severity': l.get('severity') or 'normal',
        })
    if not limits:   # older response shape
        for key, label in (('five_hour', 'Session'), ('seven_day', 'Weekly')):
            if u.get(key):
                pct = float(u[key].get('utilization') or 0)
                limits.append({'label': label, 'pct': pct,
                               'reset': format_reset(u[key].get('resets_at')),
                               'severity': 'critical' if pct >= 100 else 'warning' if pct >= 80 else 'normal'})

    extra = None
    spend = u.get('spend')
    if spend:
        exp = (spend.get('used') or {}).get('exponent', 2)
        used = (spend.get('used') or {}).get('amount_minor', 0) / 10 ** exp
        lim_obj = spend.get('limit') or {}
        lim = lim_obj.get('amount_minor', 0) / 10 ** lim_obj.get('exponent', 2) if lim_obj else 0
        extra = {'enabled': bool(spend.get('enabled')), 'used': used, 'limit': lim,
                 'text': f'${used:,.2f} of ${lim:,.0f}' if lim else f'${used:,.2f}'}

    tier = (((u.get('cedar_ember') or {}).get('event_props') or {}).get('tier') or '')
    plan = tier.replace('claude_', '').replace('_', ' ').strip().title().replace('X', 'x') if tier else ''

    return {'limits': limits, 'extra': extra, 'resets': parse_resets(u.get('cedar_ember')), 'plan': plan,
            'updated': datetime.now().strftime('%H:%M')}


# ── JS → Python bridge ────────────────────────────────────────────────────────

class KeyPanel(NSPanel):
    """Non-activating panel that can become key without stealing focus from your current app.
    WebKit only delivers hover (mouse-moved) events to the key window."""
    def canBecomeKeyWindow(self):
        return True


class ScriptHandler(NSObject):
    def initWithDelegate_(self, delegate):
        self = objc.super(ScriptHandler, self).init()
        if self is None:
            return None
        self._delegate = delegate
        return self

    def userContentController_didReceiveScriptMessage_(self, _controller, message):
        name = message.name()
        if name == 'resize':
            self._delegate.resizePanel(message.body())
        elif name == 'activity':
            self._delegate.triggerActivity()
        elif name == 'setTheme':
            self._delegate.setTheme(str(message.body()))
        elif name == 'close':
            self._delegate.hidePanel()
        elif name == 'open':
            url = str(message.body())
            if url.startswith('https://claude.ai/'):
                NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))
                self._delegate.hidePanel()
        else:
            self._delegate.refreshAll()


# ── App delegate ──────────────────────────────────────────────────────────────

class AppDelegate(NSObject):

    def applicationDidFinishLaunching_(self, _notif):
        self._monitor = None
        self._height = H
        self._lastPoll = 0.0
        self._api = None        # last good API snapshot
        self._apiAt = 0.0
        self._liveMtime = 0.0
        self._probe = None      # last session/weekly from the Haiku probe
        self._lastProbe = 0.0
        self._setupStatusItem()
        self._setupPanel()
        self._startPolling()
        self.triggerPoll()
        self.triggerProbe()
        self.triggerActivity()

    # ── Status item ───────────────────────────────────────────────────────────

    def _setupStatusItem(self):
        self._item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        btn = self._item.button()
        if os.path.exists(ICON_PATH):
            icon = NSImage.alloc().initWithContentsOfFile_(ICON_PATH)
            icon.setSize_((16, 16) if ICON_PATH == LOCAL_ICON else (18, 18))
            icon.setTemplate_(ICON_PATH != LOCAL_ICON)   # the bundled gauge adapts to light/dark menubars
            btn.setImage_(icon)
        btn.setTitle_(' —')
        btn.setAction_('onStatusClick:')
        btn.setTarget_(self)

    def onStatusClick_(self, _sender):
        if self._panel.isVisible():
            self._hidePanel()
        else:
            self._showPanel()

    # ── Panel ─────────────────────────────────────────────────────────────────

    def _setupPanel(self):
        self._panel = KeyPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H), NSWindowStyleMaskBorderless | NONACTIVATING_PANEL, NSBackingStoreBuffered, False,
        )
        self._panel.setHidesOnDeactivate_(False)
        self._panel.setBecomesKeyOnlyIfNeeded_(False)
        self._panel.setLevel_(NSFloatingWindowLevel)
        self._panel.setOpaque_(False)
        self._panel.setBackgroundColor_(NSColor.clearColor())
        self._panel.setHasShadow_(True)

        vfv = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, W, H))
        vfv.setMaterial_(MATERIAL_POPOVER)
        vfv.setBlendingMode_(BLENDING_BEHIND)
        vfv.setState_(STATE_ACTIVE)
        vfv.setWantsLayer_(True)
        vfv.layer().setCornerRadius_(16)
        vfv.layer().setMasksToBounds_(True)
        self._panel.setContentView_(vfv)
        self._vfv = vfv

        cfg = WKWebViewConfiguration.alloc().init()
        self._bridge = ScriptHandler.alloc().initWithDelegate_(self)
        ucc = cfg.userContentController()
        ucc.addScriptMessageHandler_name_(self._bridge, 'refresh')
        ucc.addScriptMessageHandler_name_(self._bridge, 'resize')
        ucc.addScriptMessageHandler_name_(self._bridge, 'open')
        ucc.addScriptMessageHandler_name_(self._bridge, 'setTheme')
        ucc.addScriptMessageHandler_name_(self._bridge, 'activity')
        ucc.addScriptMessageHandler_name_(self._bridge, 'close')

        self._wv = WKWebView.alloc().initWithFrame_configuration_(NSMakeRect(0, 0, W, H), cfg)
        self._wv.setValue_forKey_(False, 'drawsBackground')
        self._wv.setAutoresizingMask_(RESIZE_WH)
        vfv.addSubview_(self._wv)
        self._config = load_config()
        theme = self._config.get('theme')
        self._theme = theme if theme in THEMES else DEFAULT_THEME
        self._applyAppearance()
        self._wv.loadHTMLString_baseURL_(HTML.replace('__THEME__', self._theme), None)

    @objc.python_method
    def _anchor(self):
        """Top-centre point under the menubar icon (screen coords)."""
        btn = self._item.button()
        win = btn.window() if btn else None
        if win:
            f = win.frame()
            return f.origin.x + f.size.width / 2, f.origin.y - 4
        sf = NSScreen.mainScreen().frame()
        return sf.size.width - W / 2 - 8, sf.size.height - 26

    @objc.python_method
    def _applyAppearance(self):
        name = {'claude-light': 'NSAppearanceNameAqua',
                'claude-dark': 'NSAppearanceNameDarkAqua',
                'vivid': 'NSAppearanceNameDarkAqua',
                'mono': 'NSAppearanceNameAqua',
                'mono-color': 'NSAppearanceNameAqua',
                'glass': 'NSAppearanceNameAqua',
                'ascii': 'NSAppearanceNameDarkAqua'}.get(self._theme)
        # 'auto' -> None: follow the system, so the page's prefers-color-scheme tracks macOS
        self._panel.setAppearance_(NSAppearance.appearanceNamed_(name) if name else None)
        # Liquid Glass wants a light, see-through backing; everything else uses the deeper HUD glass
        self._vfv.setMaterial_(MATERIAL_LIGHT if self._theme == 'glass' else MATERIAL_POPOVER)

    @objc.python_method
    def setTheme(self, theme):
        if theme not in THEMES:
            return
        self._theme = theme
        self._applyAppearance()
        self._config['theme'] = theme
        try:
            save_config(self._config)
        except OSError:
            pass

    @objc.python_method
    def resizePanel(self, height):
        try:
            h = max(120, min(780, int(height)))
        except (TypeError, ValueError):
            return
        if h == self._height:
            return
        self._height = h
        f = self._panel.frame()
        top = f.origin.y + f.size.height
        self._panel.setFrame_display_(NSMakeRect(f.origin.x, top - h, W, h), True)

    def _showPanel(self):
        cx, top = self._anchor()
        sf = NSScreen.mainScreen().frame()
        x = max(8, min(cx - W / 2, sf.size.width - W - 8))
        self._panel.setFrame_display_(NSMakeRect(x, top - self._height, W, self._height), True)
        self._panel.setAlphaValue_(0.0)
        self._panel.setAcceptsMouseMovedEvents_(True)
        self._panel.makeKeyAndOrderFront_(None)
        NSAnimationContext.beginGrouping()
        NSAnimationContext.currentContext().setDuration_(0.14)
        self._panel.animator().setAlphaValue_(1.0)
        NSAnimationContext.endGrouping()
        self._monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSLeftMouseDown | NSRightMouseDown, self._onOutsideClick
        )
        if EXTRAS:
            if time.time() - self._lastProbe > PROBE_MIN_GAP:
                self.triggerProbe()
        elif time.time() - self._lastPoll > MIN_GAP:
            self.triggerPoll()

    @objc.python_method
    def hidePanel(self):
        self._hidePanel()

    def _hidePanel(self):
        self._panel.orderOut_(None)
        if self._monitor:
            NSEvent.removeMonitor_(self._monitor)
            self._monitor = None

    @objc.python_method
    def _onOutsideClick(self, _event):
        loc = NSEvent.mouseLocation()
        f = self._panel.frame()
        inside = (f.origin.x <= loc.x <= f.origin.x + f.size.width and
                  f.origin.y <= loc.y <= f.origin.y + f.size.height)
        if not inside:
            self._hidePanel()

    # ── Polling ───────────────────────────────────────────────────────────────

    def _startPolling(self):
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            EXTRAS.USAGE_INTERVAL if EXTRAS else POLL_INTERVAL, self, 'onTimer:', None, True
        )
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            LIVE_CHECK, self, 'onLiveTimer:', None, True
        )
        if EXTRAS:
            NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                EXTRAS.PROBE_INTERVAL, self, 'onProbeTimer:', None, True
            )
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            ACTIVITY_INTERVAL, self, 'onActivityTimer:', None, True
        )

    def onProbeTimer_(self, _timer):
        self.triggerProbe()

    def onActivityTimer_(self, _timer):
        self.triggerActivity()

    @objc.python_method
    def triggerActivity(self):
        if getattr(self, '_actBusy', False):
            return
        self._actBusy = True
        threading.Thread(target=self._activityScan, daemon=True).start()

    @objc.python_method
    def _activityScan(self):
        try:
            data = activity.scan()
        except Exception:
            data = None
        finally:
            self._actBusy = False
        if data is not None:
            self._onMain(lambda d=data: self._wv.evaluateJavaScript_completionHandler_(
                f'updateActivity({json.dumps(d, separators=(",", ":"))})', None))

    @objc.python_method
    def refreshAll(self):
        """Refresh button: session/weekly now, the rest if the usage endpoint allows."""
        self.triggerProbe()
        if time.time() - self._lastPoll > MIN_GAP:
            self.triggerPoll()

    @objc.python_method
    def triggerProbe(self):
        if not EXTRAS:
            return
        self._lastProbe = time.time()
        threading.Thread(target=self._probePoll, daemon=True).start()

    @objc.python_method
    def _probePoll(self):
        token = get_auth_token()
        if not token:
            return
        try:
            snap = EXTRAS.probe_limits(token)
        except Exception:
            return              # the 10-min usage fetch still keeps the panel populated
        self._onMain(lambda s=snap: self._setProbe(s))

    @objc.python_method
    def _setProbe(self, snap):
        self._probe = snap
        self._render()

    def onTimer_(self, _timer):
        self.triggerPoll()

    def onLiveTimer_(self, _timer):
        try:
            mtime = os.path.getmtime(LIVE_PATH)
        except OSError:
            return
        if mtime != self._liveMtime:
            self._liveMtime = mtime
            self._render()

    @objc.python_method
    def triggerPoll(self):
        self._lastPoll = time.time()
        threading.Thread(target=self._poll, daemon=True).start()

    @objc.python_method
    def _poll(self):
        token = get_auth_token()
        if not token:
            self._onMain(lambda: self._showError('Sign in to Claude Code first: run `claude` in Terminal and use /login, then click Try again.'))
            return
        try:
            data = fetch_usage(token)
            self._onMain(lambda d=data: self._updateUI(d))
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else '?'
            self._onMain(lambda msg=f'HTTP {code}': self._showError(msg))
        except Exception as e:
            self._onMain(lambda msg=str(e)[:80]: self._showError(msg))

    @objc.python_method
    def _onMain(self, fn):
        NSOperationQueue.mainQueue().addOperationWithBlock_(fn)

    @objc.python_method
    def _updateUI(self, data):
        self._api = data
        self._apiAt = time.time()
        self._render()

    @objc.python_method
    def _render(self):
        """Draw the latest view: API snapshot, with newer status-line numbers on top."""
        data = self._api or {'limits': [], 'extra': None, 'resets': [], 'plan': '', 'updated': ''}
        # newest of: status-line file (terminal Claude Code) or the Haiku probe
        fresh = [x for x in (read_live(), self._probe) if x]
        if fresh:
            newest = max(fresh, key=lambda x: float(x.get('at', 0)))
            if float(newest.get('at', 0)) >= self._apiAt:
                data = merge_live(data, newest)
        if not data['limits']:
            return False
        btn = self._item.button()
        session = next((l for l in data['limits'] if l['label'] == 'Session'), None)
        main = session or (data['limits'][0] if data['limits'] else None)
        btn.setTitle_(f" {round(main['pct'])}%" if main else ' —')
        btn.setToolTip_('\n'.join(f"{l['label']}: {round(l['pct'])}% · resets {l['reset']}"
                                  for l in data['limits']))
        self._wv.evaluateJavaScript_completionHandler_(f'update({json.dumps(data)})', None)
        return True

    @objc.python_method
    def _showError(self, msg):
        if self._api is None:
            self._render()      # still show the status-line numbers if we have them
        if not self._item.button().title().strip().endswith('%'):
            self._item.button().setTitle_(' —')
        self._wv.evaluateJavaScript_completionHandler_(f'showError({json.dumps(msg)})', None)


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    app.run()


if __name__ == '__main__':
    main()
