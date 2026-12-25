<p align="center"><img src="assets/app-icon-512.png" width="96" alt="ClaudeMeter icon"></p>

<h1 align="center">ClaudeMeter</h1>

<p align="center">Your Claude plan limits and Claude Code activity, in the macOS menu bar.</p>

<p align="center"><img src="docs/hero.png" width="860" alt="ClaudeMeter: limits, activity and day detail"></p>

> **Unofficial.** ClaudeMeter is a personal project. It is not made by, endorsed by or affiliated with Anthropic.

## What it shows

**Limits tab**
- Your **session (5-hour)** and **weekly** usage, plus any per-model weekly limit (for example Fable), each with its reset time
- **Extra usage** spend against your monthly cap, if you have it turned on
- The session % right in the menu bar, with every limit in the tooltip
- Turns orange when you are close to a limit and red when you hit one

**Activity tab** (read from Claude Code's logs on your Mac)
- Sessions, tokens (input + output), all tokens including cache, active days, peak hour and top model
- **Cost at API prices**: what the same tokens would cost on the Claude API, in total, per day and per model. It is an equivalent for comparison, not a bill
- 7-day / 30-day / all-time ranges, and a filter by where you used Claude Code (VS Code, terminal, desktop app)
- A 13-week heatmap; tap a day to see that day's tokens, messages, replies, sessions and models
- Per-model token breakdown (input, output, cache read, cache write)

**Hover for details**
- Point at a ring (or its label) to bring it forward, dim the others, and see how much is used and left, and when it resets
- Point at a heatmap square for that day's messages, Claude replies, tokens and sessions; click it to open the day
- Point at a model's token bar to see each part (input, output, cache read, cache write) and its share
- Keyboard: `Esc` closes the panel (or the day view); `←` / `→` step through days

<p align="center"><img src="docs/hover.png" width="860" alt="Hover tooltips on the rings, heatmap and model bars"></p>

**Eight themes** in Settings: Claude Auto / Light / Dark, Vivid, Mono, Mono Color, Liquid Glass and ASCII.

<p align="center"><img src="docs/themes.png" width="860" alt="Themes"></p>

## Requirements

- macOS 13 or newer
- Python 3.9+ (the one that comes with Xcode Command Line Tools is fine: `xcode-select --install`)
- [Claude Code](https://code.claude.com) installed and **signed in** with your Claude account (Pro, Max, Team or Enterprise)

## Install

```bash
git clone https://github.com/yangcs-work/ClaudeMeter.git
cd ClaudeMeter
./install.sh
```

The installer creates a private Python environment in `~/Library/Application Support/ClaudeMeter`, installs the dependencies, and registers ClaudeMeter to start at login. A gauge icon appears in your menu bar.

The first time it runs, macOS asks whether Python may read the **"Claude Code-credentials"** item in your Keychain. Choose **Always Allow**. That is how ClaudeMeter uses your existing Claude Code sign-in.

## Your account

There is nothing to set up. ClaudeMeter uses whichever Claude account you are signed in to in Claude Code:

- Not signed in yet? Run `claude` in Terminal and use `/login`, then click **Try again** in the panel.
- To switch accounts, sign in to the other account in Claude Code. ClaudeMeter picks it up on the next refresh.

ClaudeMeter never stores your sign-in. It reads it from the Keychain each time it checks your limits, and sends it only to `api.anthropic.com`.

## How it works and what it reads

| Data | Source | How often |
|---|---|---|
| Limits, reset times, extra usage | The same usage endpoint Claude Code uses for `/usage` (read-only) | Every 3 minutes, and when you open the panel |
| Activity | `~/.claude/projects/**/*.jsonl` on your Mac | Every 2 minutes (only new lines are read) |

- ClaudeMeter **never sends messages to Claude** and never uses your plan's capacity.
- Activity data **never leaves your Mac**. Its summary cache lives in `~/Library/Application Support/ClaudeMeter/`.
- Claude Code deletes logs older than 30 days by default (`cleanupPeriodDays`). ClaudeMeter keeps its own counts, so your history keeps growing after old logs are cleaned up.

### Optional: instant updates in the terminal

If you use Claude Code in a terminal, you can have it pass your limits to ClaudeMeter after every reply, with no extra requests. Add this to `~/.claude/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "python3 /path/to/ClaudeMeter/statusline.py"
}
```

You also get a small status line under the prompt, for example `✻ Opus 5.5 · 5h 42% · 7d 23%`. (The VS Code extension does not run status lines, so this only helps in the terminal.)

## Uninstall

```bash
./uninstall.sh            # stop it and remove the login item
./uninstall.sh --purge    # also delete its settings, activity cache and logs
```

## Good to know

- The usage endpoint is not a public, documented API. Anthropic can change it at any time, which could break the Limits tab until ClaudeMeter is updated. The Activity tab does not depend on it.
- The endpoint is rate-limited, which is why ClaudeMeter checks every 3 minutes instead of continuously. If it does get limited, the panel keeps your last numbers and retries.
- API prices are a fixed table in `pricing.py`, taken from [Anthropic's pricing page](https://platform.claude.com/docs/en/about-claude/pricing). A model that is not in the table shows `—`, and totals that leave one out end in `+`.
- Logs: `~/Library/Logs/ClaudeMeter/`.
- Want a different icon? Put a PNG at `assets/local/icon.png` (git-ignored) and restart ClaudeMeter.

## License

[MIT](LICENSE)
