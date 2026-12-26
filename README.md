# Roblox Analytics Instrumentation

A free skill for Claude Code that adds correct Roblox analytics to your game, so you can see where players quit, what they earn and spend, and which features they use.

It is for people who build Roblox games with Claude Code, including beginners, using Rojo or pasting scripts into Studio.

## What it does

1. Reads your game's code.
2. Proposes a small tracking plan and asks you to confirm it.
3. Adds one server module, `Analytics`, and calls it after things really happen (a purchase succeeded, a step was finished).
4. Checks the code for common mistakes.
5. Tells you how to confirm that events arrive.

It does not fix retention by itself. It shows you where to look.

## Install

```bash
git clone https://github.com/Relisheddd/roblox-analytics-instrumentation ~/.claude/skills/roblox-analytics-instrumentation
```

Or copy this folder so that `SKILL.md` ends up at one of these paths:

- All your projects: `~/.claude/skills/roblox-analytics-instrumentation/SKILL.md`
- One project: `.claude/skills/roblox-analytics-instrumentation/SKILL.md`

Then start a new Claude Code session. The checker needs Python 3. Nothing else is required.

## Example prompts

- "Why are players leaving my game? Add analytics so I can find out."
- "Track drop-off in my tutorial."
- "Track how players earn and spend coins."
- "Check my existing analytics code."

## What gets added to your game

- One ModuleScript, `Analytics`, in ServerScriptService. It checks its input, limits the number of different names, and catches errors so analytics cannot break gameplay.
- Short calls in your existing server scripts, for example `Analytics.logOnboardingStep(player, 2, "Planted Seed")`.

In Studio the module prints events instead of sending them, because Roblox only accepts events from the server of a published game. After publishing, use **View Events** on the Economy, Funnel or Custom analytics page. Charts typically take about 24 hours.

## Using the checker yourself

```bash
python3 scripts/check_analytics.py path/to/your/src
```

It reports client-side calls, deprecated or unknown methods, names built at runtime, too many names, wrong custom fields, negative amounts, funnel session mistakes and more. Exit code 0 means no errors (there may be warnings), 1 means errors, 2 means it could not run. To silence a finding, put `-- analytics-ignore` on that line or the line above.

## Limitations

- **Not tested inside live Roblox.** The wrapper's tests use a mock service.
- The checker is heuristic. It can miss problems, cannot follow every variable, and cannot tell whether a call is in the right place.
- It only recognises direct `AnalyticsService` calls and this skill's wrapper.
- Limits are per game, but the wrapper can only count names on its own server.
- Journey events are documented in `references/api.md` but not included in the wrapper.
- Roblox's docs disagree on the currency limit (5 or 10). This skill plans for 5.

Roblox also offers its own `/rbx-instrument-analytics` skill for Studio MCP and Assistant.

## Tests

From this folder:

```bash
python3 tests/test_checker.py
luau tests/test_wrapper.luau
```

## Source

Based on the Roblox creator docs (github.com/Roblox/creator-docs), read in December 2026. Roblox can change its API, so check the live docs if something looks off. This is not an official Roblox product.

## License

MIT. See [LICENSE](LICENSE).
