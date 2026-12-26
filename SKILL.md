---
name: roblox-analytics-instrumentation
description: Adds correct Roblox AnalyticsService tracking to a game (onboarding funnel, shop funnel, economy sources and sinks, custom events) and checks existing analytics code for mistakes. Use when the user says things like "why are players leaving", "why do players quit", "where do players drop off", "track retention / drop-off", "add analytics", "add a funnel", "track my economy", "what are players buying", "my analytics charts are empty", or when Luau code uses AnalyticsService, LogCustomEvent, LogEconomyEvent, LogFunnelStepEvent, LogOnboardingFunnelStepEvent or LogJourneyEvent.
---

# Roblox analytics instrumentation

Goal: the user can open the Creator Dashboard and see where players stop, what they earn and spend, and which features they use, without analytics ever breaking the game.

The user may be a beginner. Explain choices in plain words and keep the plan small.

Files in this skill (paths are relative to this SKILL.md):

- `assets/Analytics.luau`: the server wrapper module to copy into the game
- `references/api.md`: exact signatures, limits and examples. Read it before writing any direct `AnalyticsService` call. Do not write signatures from memory.
- `scripts/check_analytics.py`: static checker, Python 3, no dependencies

## Workflow

### 1. Inspect the game first

Do not propose events until you have read the code. Find:

- Layout: Rojo project (`*.project.json`), or does the user paste scripts into Studio?
- Existing analytics: search for `AnalyticsService`, `Analytics`, `LogCustomEvent`, `FireEvent`.
- First session: what a new player does from joining to their first reward. Search `PlayerAdded`, tutorial, quest and spawn code.
- Currencies: every place a balance changes. Search `leaderstats`, `Coins`, `Cash`, `Gems`, `+=`, `-=`.
- Shop: where it opens, where the server confirms a purchase, and `ProcessReceipt` for Robux products.
- `OnServerEvent` / `OnServerInvoke` handlers that you may need to hook.

If analytics already exists, run the checker (step 5) before changing anything.

Also note gameplay bugs that could themselves make players leave, such as a purchase that takes currency and grants nothing. Report them with file and line, in the plan and in the final summary. Do not fix them unless asked.

### 2. Propose a small tracking plan and wait for a yes

Show a table with exact names, the file and function each call goes in, and the question it answers. For example:

| Type | Name | Where | Question it answers |
|---|---|---|---|
| Onboarding | 1 Player Joined, 2 Planted Seed, 3 First Harvest | `PlayerData.server.luau`, `Farm.luau` | Where do new players stop? |
| Economy | `Coins` source and sink | `Currency.luau` | Is it too easy or too hard to earn? |
| Funnel | `Shop`: 1 Opened, 2 Viewed Item, 3 Purchased | `Shop.server.luau` | Where do buyers give up? |
| Custom | `PlantHarvested`, field 1 = plant type | `Farm.luau` | What do players actually do? |

Good defaults:

- Onboarding funnel: 4 to 8 steps, each a real player achievement. Step 1 is joining. This is usually the most useful thing to add first.
- Economy: every place each main currency is gained or spent. Missing one makes the totals wrong.
- One shop funnel, if there is a shop.
- Three to five custom events about the core loop. More can come later.

Leave out anything the game does not have. **Ask the user to confirm or edit the plan before you write code.** Names matter: changing them later splits the data. If nobody can answer, stop after presenting the plan.

### 3. Add the wrapper, once

Copy `assets/Analytics.luau` into server-only code, as a ModuleScript named `Analytics` in `ServerScriptService` (in Rojo, a server folder such as `src/server/Analytics.luau`). For Studio users, give them the full source and say: ServerScriptService, Insert Object, ModuleScript, rename it to `Analytics`, paste.

If the game already has its own working analytics module, fix and extend that one instead of adding a second.

```lua
local ServerScriptService = game:GetService("ServerScriptService")
-- Match this path to where the module really is
local Analytics = require(ServerScriptService.Analytics)

Analytics.logOnboardingStep(player, 2, "Planted Seed")
Analytics.logSource(player, "Coins", 50, newBalance, "Gameplay")
Analytics.logSink(player, "Coins", 80, newBalance, "Shop", "DoubleJumpUpgrade")
Analytics.logCustom(player, "PlantHarvested", 1, { "Plant - Turnip" })

local sessionId = Analytics.newSessionId() -- one per shop visit; keep it and reuse it
Analytics.logFunnelStep(player, "Shop", sessionId, 1, "Opened")
```

The last argument is optional: up to three custom fields, in order. Keep each position's meaning the same for a given event.

### 4. Hook calls after success

Log **after** the thing really happened, on the server:

```lua
local function buyItem(player: Player, itemId: string)
	local item = ITEMS[itemId] -- server-side table
	if not item or not takeCoins(player, item.price) then
		return -- failed purchase: log nothing
	end
	giveItem(player, itemId)
	-- getCoins runs after the deduction, so this is the new balance
	Analytics.logSink(player, "Coins", item.price, getCoins(player), "Shop", itemId)
end
```

- `endingBalance` is the balance after the change.
- `amount` is always positive. `logSink` already means "spent".
- For Robux purchases of currency, log inside `ProcessReceipt` after the grant succeeded, with `"IAP"`. Do not log when the prompt opens.
- Connect `PlayerAdded`, and also loop over `Players:GetPlayers()` for anyone who joined before the script ran.
- If the game saves progress, log onboarding step 1 only for players who have not finished onboarding. Otherwise existing players enter the funnel and look like they quit.
- If it does not save progress, returning players start onboarding again. Repeated steps are ignored, so each player counts once, at the furthest step reached over all visits. Tell the user: the chart shows who **ever** got that far, not who did in their first visit, and players from before tracking was added look new.
- Create a shop session id when the shop opens and store it per player on the server. On close, mark the visit closed but keep the id, so a quick reopen reuses it. Make a new id only after a cooldown. Clear it in `PlayerRemoving`.

**Never trust values sent by the client.** Exploiters can fire any remote with anything. When only the client knows about an action (such as opening a menu), accept a signal and let the server choose the rest:

```lua
local ALLOWED_STEPS = { [3] = "Opened Map", [4] = "Closed Tutorial" }

onboardingEvent.OnServerEvent:Connect(function(player, step)
	if type(step) ~= "number" then
		return
	end
	local stepName = ALLOWED_STEPS[step]
	if stepName then
		Analytics.logOnboardingStep(player, step, stepName)
	end
end)
```

Never pass through a client's event name, currency, amount, balance or price. Client-only signals can still be faked or spammed, so add a cooldown and prefer steps the server can see for itself. For a shop that opens only on the client:

```lua
local REOPEN_SECONDS = 30 -- our choice, not a Roblox limit
local visits = {} -- set visits[player] = nil in PlayerRemoving

shopToggled.OnServerEvent:Connect(function(player, isOpen)
	local visit = visits[player]
	if isOpen == false and visit and visit.open then
		visit.open, visit.closedAt = false, os.clock()
	elseif isOpen == true and visit and (visit.open or os.clock() - visit.closedAt < REOPEN_SECONDS) then
		visit.open = true -- same visit: keep the id, log nothing
	elseif isOpen == true then
		visit = { id = Analytics.newSessionId(), open = true, closedAt = 0 }
		visits[player] = visit
		Analytics.logFunnelStep(player, "Shop", visit.id, 1, "Opened")
	end
end)
```

### 5. Run the checker

```bash
python3 <skill folder>/scripts/check_analytics.py <game source folder>
```

Fix every error. Read each warning and fix it or tell the user why it is fine. Exit code 1 means there are errors, 0 means none (warnings may remain), 2 means it could not run. A clean result does not prove that calls are in the right place, so reread each hook yourself.

If the code only lives in Studio, save the scripts to a folder first, named `Something.server.luau`, `Something.client.luau` or `Something.luau`, or skip this step and say that you skipped it.

### 6. Tell the user how to verify

Do not say analytics is working until events have been seen in the dashboard. Say:

1. In Studio nothing is sent. Roblox only accepts events from the server of a **published** game. The wrapper prints `[Analytics] Studio, not sent: ...` so you can check that hooks fire.
2. Publish, join the live game and do each tracked action.
3. In the Creator Dashboard open the game's Analytics, then the Economy, Funnel or Custom page, and click **View Events**. It is near real time; refresh to update.
4. Charts typically take about 24 hours to appear.
5. If events are missing, look at the game's error report and the server log for `[Analytics]` warnings.

Then say which chart to look at first: the onboarding funnel, at the step with the biggest drop.

## Hard limits

| Thing | Limit |
|---|---|
| All AnalyticsService requests | 120 + (20 x CCU) per minute |
| Custom event names | 100 |
| Funnels | 10 (count onboarding as one) |
| Steps per funnel | 1 to 100, starting at 1 |
| Currencies | Stay at 5 or fewer. Roblox's docs say 5 in two places and 10 in another |
| Transaction types | 20, then grouped as "Other" |
| Item SKUs | 100, then grouped as "Other" |
| Custom fields | 3 per event; 8,000 combined values, then grouped as "Other" |

## Pitfalls

- **Client calls.** LocalScripts cannot send events.
- **Names built from data**, such as `"Plant" .. plantName`. Use one event, `PlantHarvested`, and put the plant in a custom field. Never put a user id or player name in an event name.
- **Custom field keys** in direct calls must be `Enum.AnalyticsCustomFieldKeys.CustomField01.Name` (01 to 03). Any other key is ignored. Values must be strings.
- **`transactionType` is a string.** In direct calls pass `Enum.AnalyticsEconomyTransactionType.Shop.Name`, with `.Name`.
- **`LogFunnelStepEvent` order** is player, funnel name, **session id**, step, step name. Leaving out the session id shifts everything.
- **Recurring funnels need a session id** that is the same for all steps of one attempt and new for the next. Without one, repeat visits are ignored.
- **Skipped steps count as completed.** Logging step 3 marks 1 and 2 as done, so never log steps out of order.
- **Repeated funnel steps are ignored but still use the rate limit.**
- **High-frequency actions** (each hit, each coin) should be batched: count them, then log one event with the total as `value`.
- **Double logging.** Do not log the same frequent action as both an economy and a custom event unless the custom event answers a different question. Both use the rate limit.
- **Deprecated, never use:** `FireEvent`, `FireCustomEvent`, `FireInGameEconomyEvent`, `FireLogEvent`, `FirePlayerProgressionEvent`.
- **`LogProgression*` methods** exist, but the docs say they do not currently display in any Roblox chart. Use a funnel for level progress.

## Journeys (only if asked)

For branching paths, use `LogJourneyEvent`. The journey must first be configured and published in the Creator Hub, and names in code must match it exactly. The wrapper does not cover it. See `references/api.md`. A normal funnel is the better start for most games.

## Finish with

A short summary: the final event list, files changed, checker result, what you did not test, and the verification steps above.
