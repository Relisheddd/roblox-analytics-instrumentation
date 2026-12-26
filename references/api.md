# AnalyticsService reference

Source: Roblox creator documentation (github.com/Roblox/creator-docs), read December 2026. If the live docs at create.roblox.com/docs disagree with this file, trust the live docs.

Events can only be sent **from the server** and **in published games**. They cannot be sent from the client or from Studio.

## Which method

| You want to know | Method |
|---|---|
| Where new players stop | `LogOnboardingFunnelStepEvent` |
| Where players give up in a shop, upgrade or level path | `LogFunnelStepEvent` |
| What players earn and spend | `LogEconomyEvent` |
| Anything else you can count or measure | `LogCustomEvent` |
| Which route players take through branching content | `LogJourneyEvent` |

## Signatures

`?` marks parameters the docs describe as optional or give a default for. None of these methods return a value.

```lua
AnalyticsService:LogOnboardingFunnelStepEvent(
	player: Player,
	step: number,            -- whole number, 1 to 100
	stepName: string?,       -- display only
	customFields: {[string]: string}?
)

AnalyticsService:LogFunnelStepEvent(
	player: Player,
	funnelName: string,
	funnelSessionId: string?, -- needed for recurring funnels only
	step: number?,           -- whole number, 1 to 100, default 1
	stepName: string?,       -- display only
	customFields: {[string]: string}?
)

AnalyticsService:LogEconomyEvent(
	player: Player,
	flowType: Enum.AnalyticsEconomyFlowType, -- Source or Sink
	currencyType: string,
	amount: number,          -- always positive, also for sinks
	endingBalance: number,   -- balance AFTER the transaction, 0 or more
	transactionType: string, -- enum .Name or your own string
	itemSku: string?,
	customFields: {[string]: string}?
)

AnalyticsService:LogCustomEvent(
	player: Player,
	eventName: string,
	value: number?,          -- default 1
	customFields: {[string]: string}?
)

AnalyticsService:LogJourneyEvent(
	player: Player,
	journeyName: string,
	nodeName: string,
	journeySessionId: string?,
	customFields: {[string]: string}?
)
```

## Onboarding funnel (one time per player)

```lua
AnalyticsService:LogOnboardingFunnelStepEvent(player, 1, "Player Joined")
AnalyticsService:LogOnboardingFunnelStepEvent(player, 2, "Plant Seed")
```

## Recurring funnel

The same id for every step of one attempt, and a new id for the next attempt:

```lua
local HttpService = game:GetService("HttpService")
local sessionId = HttpService:GenerateGUID()

AnalyticsService:LogFunnelStepEvent(player, "ArmoryCheckout", sessionId, 1, "Opened Store")
AnalyticsService:LogFunnelStepEvent(player, "ArmoryCheckout", sessionId, 2, "Viewed Item")
```

For upgrades that take place over several play sessions, the docs suggest a stable key such as `<playerId>-<itemId>` instead of a GUID.

### Funnel behaviour

- A funnel starts when step 1 is logged.
- Repeated steps in the same session, or with a `nil` session id, are ignored. They still use the rate limit.
- Skipped steps are treated as completed: logging step 3 completes 1 and 2.
- Filters and custom field breakdowns use the values from the **first step** only. Put custom fields on step 1.
- Players belong to the date they entered the funnel, even if they finish later.
- Only the 10 most recent session ids per player are tracked for each funnel. Reusing an older one counts as a new session.
- After more than 180 days without events for a funnel, a returning player counts as new for it.
- After you change steps, set the dashboard's date range to start at the change.

## Economy

```lua
-- Earned 50 coins; the balance is now 100
AnalyticsService:LogEconomyEvent(
	player,
	Enum.AnalyticsEconomyFlowType.Source,
	"Coins",
	50,
	100,
	Enum.AnalyticsEconomyTransactionType.Gameplay.Name
)

-- Spent 80 coins; the balance is now 20. The amount stays positive.
AnalyticsService:LogEconomyEvent(
	player,
	Enum.AnalyticsEconomyFlowType.Sink,
	"Coins",
	80,
	20,
	Enum.AnalyticsEconomyTransactionType.Shop.Name,
	"DoubleJumpUpgrade"
)
```

Recommended transaction types (you may also use your own strings):

| Name | Use for | Direction |
|---|---|---|
| `IAP` | Currency bought with Robux | source |
| `TimedReward` | Daily bonus | source |
| `Onboarding` | Welcome bonus | source |
| `Shop` | Buying or selling in a shop | source or sink |
| `Gameplay` | Quest reward, gameplay cost | source or sink |
| `ContextualPurchase` | An impulse buy such as an extra life | sink |

## Custom events

```lua
AnalyticsService:LogCustomEvent(player, "MissionStarted")                -- counter
AnalyticsService:LogCustomEvent(player, "MissionCompletedDuration", 120) -- with a value
```

The dashboard offers count, unique users, average, sum, min, max and average per user. Use the value to batch: one event with value 10 instead of ten events.

## Custom fields

```lua
AnalyticsService:LogCustomEvent(player, "PlantSeed", 1, {
	[Enum.AnalyticsCustomFieldKeys.CustomField01.Name] = "Plant - Turnip",
	[Enum.AnalyticsCustomFieldKeys.CustomField02.Name] = "Level - " .. tostring(level),
})
```

- The only keys are `CustomField01.Name`, `CustomField02.Name` and `CustomField03.Name`. Anything else is ignored.
- Values must be strings. Convert numbers and booleans with `tostring`.
- Prefer custom fields to extra event names, funnels or currencies.

## Limits

| Thing | Limit |
|---|---|
| Total requests per minute, all methods | 120 + (20 x CCU) |
| Custom event names | 100 |
| Funnels | 10 (the docs give "Onboarding" as an example, so count it) |
| Steps per funnel | 100 |
| Currencies | **The docs disagree**: 5 in the API reference and in the economy guide, 10 in the limits table. Plan for 5. |
| Transaction types | 20, then grouped as "Other" |
| Item SKUs | 100, then grouped as "Other" |
| Custom fields | 3 per event |
| Custom field values | 8,000 combined, then grouped as "Other" |

The docs say these limits reset daily. An event stays visible on the dashboard until 90 days after its last data.

## Journeys

Use these for branching paths, not straight lines. The journey must be configured first: in Creator Hub, **Analytics**, **Journeys**, **Create**, with 2 to 10 stages of 1 to 10 nodes each. Journey and node names in code must exactly match the published configuration.

```lua
local journeySessionId = HttpService:GenerateGUID(false) -- one per attempt

AnalyticsService:LogJourneyEvent(player, "StoreCheckout", "OpenedStore", journeySessionId)
AnalyticsService:LogJourneyEvent(player, "StoreCheckout", "ViewedSword", journeySessionId)
```

- Leave out the session id for a journey that happens once per player.
- Journey names: letters, numbers, `.`, `-` and `_`, up to 50 characters, not starting with `_`.
- Node names: up to 50 characters, no commas, quotes, apostrophes or line breaks, not starting with `__`.
- Do not configure or log `__entry__`. Roblox adds it.
- You do not pass a stage number. Roblox finds the stage from the node name.
- An unknown node does not advance the journey.

`assets/Analytics.luau` does not wrap journeys. Call the service from server code inside `pcall`.

## Checking that events arrive

On the Economy, Funnel or Custom page of the game's Analytics, click **View Events** for a near real-time list. Refresh to update it. Charts typically take 24 hours. The game's error report shows errors from event tracking.

## Do not use

| Deprecated | Use instead |
|---|---|
| `FireCustomEvent` | `LogCustomEvent` |
| `FireInGameEconomyEvent` | `LogEconomyEvent` |
| `FirePlayerProgressionEvent` | Docs name `LogProgressionEvent`; see the note below |
| `FireEvent` | `LogCustomEvent`, `LogEconomyEvent` |
| `FireLogEvent` | No replacement given |
| `ApiKey` property | No replacement given |

`LogProgressionEvent`, `LogProgressionStartEvent`, `LogProgressionCompleteEvent` and `LogProgressionFailEvent` are not deprecated, but the docs say they do not currently display in any Roblox-provided chart. To see level progress, use `LogFunnelStepEvent`.
