--!strict
--[[
	Analytics: a safe server-side wrapper around Roblox AnalyticsService.

	Put this ModuleScript in ServerScriptService and name it "Analytics".

	Every log function returns true if the event was handed to Roblox (or printed,
	in Studio) and false if it was dropped. Bad input produces a warning in the
	server log. It never throws, so analytics cannot break gameplay.

	Log AFTER an action succeeded, and never pass values a client sent you.
]]

local Analytics = {}

-- Limits from the Roblox docs (December 2026). They apply to the whole game, but
-- a server can only count what it has seen itself, so treat these as a safety net.
local MAX_EVENT_NAMES = 100
local MAX_FUNNELS = 10 -- the onboarding funnel is counted as one of these
local MAX_CURRENCIES = 5 -- the docs say 5 in two places and 10 in another
local MAX_TRANSACTION_TYPES = 20 -- above this Roblox groups values as "Other"
local MAX_ITEM_SKUS = 100 -- above this Roblox groups values as "Other"
local MAX_STEP = 100
local MAX_CUSTOM_FIELDS = 3

-- Set to false to stop the "[Analytics] Studio, not sent" lines.
local PRINT_IN_STUDIO = true

-- Up to three custom fields, in order: { "Class - Warrior", "Level - 10" }.
-- Keys "CustomField01" to "CustomField03" are accepted as well.
export type Fields = { [any]: any }

type NameSet = { count: number, seen: { [string]: boolean } }

type Dependencies = {
	service: any,
	isServer: boolean,
	isStudio: boolean,
	sourceFlow: any,
	sinkFlow: any,
	fieldKeys: { string },
	isPlayer: (value: any) -> boolean,
	newGuid: () -> string,
	warn: (message: string) -> (),
	print: (message: string) -> (),
}

type State = {
	deps: Dependencies,
	eventNames: NameSet,
	funnels: NameSet,
	currencies: NameSet,
	transactionTypes: NameSet,
	itemSkus: NameSet,
	warned: { [string]: boolean },
	warnedCount: number,
	loggedSteps: { [any]: { [string]: boolean } },
}

local MAX_DISTINCT_WARNINGS = 200

local currentState: State? = nil

local function newNameSet(): NameSet
	return { count = 0, seen = {} }
end

local function newState(deps: Dependencies): State
	return {
		deps = deps,
		eventNames = newNameSet(),
		funnels = newNameSet(),
		currencies = newNameSet(),
		transactionTypes = newNameSet(),
		itemSkus = newNameSet(),
		warned = {},
		warnedCount = 0,
		-- Weak keys, so players who left can be garbage collected.
		loggedSteps = setmetatable({}, { __mode = "k" }) :: any,
	}
end

local function robloxDependencies(): Dependencies
	local RunService = game:GetService("RunService")
	local HttpService = game:GetService("HttpService")
	local keys = Enum.AnalyticsCustomFieldKeys
	return {
		service = game:GetService("AnalyticsService"),
		isServer = RunService:IsServer(),
		isStudio = RunService:IsStudio(),
		sourceFlow = Enum.AnalyticsEconomyFlowType.Source,
		sinkFlow = Enum.AnalyticsEconomyFlowType.Sink,
		fieldKeys = { keys.CustomField01.Name, keys.CustomField02.Name, keys.CustomField03.Name },
		isPlayer = function(value: any): boolean
			return typeof(value) == "Instance" and value:IsA("Player")
		end,
		newGuid = function(): string
			return HttpService:GenerateGUID(false)
		end,
		warn = function(message: string)
			warn(message)
		end,
		print = function(message: string)
			print(message)
		end,
	}
end

local function getState(): State
	local state = currentState
	if state == nil then
		state = newState(robloxDependencies())
		currentState = state
	end
	return state :: State
end

-- Each distinct message is shown once per server, so a bad call in a loop
-- cannot flood the log.
local function warnOnce(state: State, message: string)
	if state.warned[message] or state.warnedCount >= MAX_DISTINCT_WARNINGS then
		return
	end
	state.warned[message] = true
	state.warnedCount += 1
	state.deps.warn("[Analytics] " .. message)
end

local function isFiniteNumber(value: any): boolean
	return type(value) == "number" and value == value and value ~= math.huge and value ~= -math.huge
end

local function isName(value: any): boolean
	return type(value) == "string" and string.find(value, "%S") ~= nil
end

local function isOptionalString(value: any): boolean
	return value == nil or type(value) == "string"
end

-- Returns false if `name` is new and the set is already full.
local function hasRoom(set: NameSet, name: string, limit: number): boolean
	return set.seen[name] == true or set.count < limit
end

local function remember(set: NameSet, name: string)
	if not set.seen[name] then
		set.seen[name] = true
		set.count += 1
	end
end

-- Checks shared by every log function.
local function canLog(state: State, method: string, player: any): boolean
	if not state.deps.isServer then
		warnOnce(state, method .. " was called on the client. Roblox only accepts events from the server.")
		return false
	end
	if not state.deps.isPlayer(player) then
		warnOnce(state, method .. ": the first argument must be a Player.")
		return false
	end
	return true
end

local function buildFields(state: State, method: string, fields: any): { [string]: string }?
	if fields == nil then
		return nil
	end
	if type(fields) ~= "table" then
		warnOnce(state, method .. ": custom fields must be a table. The event is sent without them.")
		return nil
	end

	local fieldKeys = state.deps.fieldKeys
	local result: { [string]: string } = {}
	local used = false
	for key, value in fields do
		local index = if type(key) == "number" then key else table.find(fieldKeys, key)
		local target = if index then fieldKeys[index] else nil
		if target == nil then
			warnOnce(
				state,
				`{method}: custom field key "{tostring(key)}" was ignored. `
					.. `Pass up to {MAX_CUSTOM_FIELDS} values in order, like \{ "Class - Mage" }.`
			)
		elseif type(value) == "string" then
			result[target] = value
			used = true
		elseif type(value) == "number" or type(value) == "boolean" then
			-- Roblox requires strings, so convert the simple types.
			result[target] = tostring(value)
			used = true
		else
			warnOnce(state, `{method}: a custom field of type {type(value)} was ignored. Use a string.`)
		end
	end
	return if used then result else nil
end

local function send(state: State, method: string, summary: string, callback: () -> ()): boolean
	if state.deps.isStudio then
		if PRINT_IN_STUDIO then
			state.deps.print("[Analytics] Studio, not sent: " .. summary)
		end
		return true
	end
	local ok, err = pcall(callback)
	if not ok then
		warnOnce(state, `{method} failed: {tostring(err)}`)
	end
	return ok
end

local function isStep(step: any): boolean
	return isFiniteNumber(step) and step % 1 == 0 and step >= 1 and step <= MAX_STEP
end

-- Roblox ignores a repeated step but still counts it toward the rate limit, so
-- repeats by the same player on this server are dropped here.
local function alreadyLogged(state: State, player: any, key: string): boolean
	local steps = state.loggedSteps[player]
	return steps ~= nil and steps[key] == true
end

local function markLogged(state: State, player: any, key: string)
	local steps = state.loggedSteps[player]
	if steps == nil then
		steps = {}
		state.loggedSteps[player] = steps
	end
	steps[key] = true
end

--[[
	One step of the onboarding (first session) funnel.
	Steps are whole numbers from 1 to 100. Start at 1 and do not log out of order:
	Roblox treats skipped earlier steps as completed.
]]
function Analytics.logOnboardingStep(player: Player, step: number, stepName: string?, fields: Fields?): boolean
	local state = getState()
	local method = "logOnboardingStep"
	if not canLog(state, method, player) then
		return false
	end
	if not isStep(step) then
		warnOnce(state, `{method}: step must be a whole number from 1 to {MAX_STEP}.`)
		return false
	end
	if not isOptionalString(stepName) then
		warnOnce(state, method .. ": stepName must be a string or nil.")
		return false
	end
	local setKey = "\0onboarding" -- cannot clash with a real funnel name
	if not hasRoom(state.funnels, setKey, MAX_FUNNELS) then
		warnOnce(state, `{method}: more than {MAX_FUNNELS} funnels in use. Event dropped.`)
		return false
	end
	local stepKey = `{setKey}\0{step}`
	if alreadyLogged(state, player, stepKey) then
		return false
	end

	local customFields = buildFields(state, method, fields)
	local sent = send(state, method, `onboarding step {step} {stepName or ""}`, function()
		state.deps.service:LogOnboardingFunnelStepEvent(player, step, stepName, customFields)
	end)
	if sent then
		remember(state.funnels, setKey)
		markLogged(state, player, stepKey)
	end
	return sent
end

-- A new id for one attempt at a recurring funnel, such as one shop visit.
-- Create it at step 1, store it, and pass the same id to every later step.
function Analytics.newSessionId(): string
	return getState().deps.newGuid()
end

--[[
	One step of any other funnel.
	Recurring funnels (shop, upgrades) need a sessionId: see newSessionId.
	Pass nil only for a funnel each player goes through once.
]]
function Analytics.logFunnelStep(
	player: Player,
	funnelName: string,
	sessionId: string?,
	step: number,
	stepName: string?,
	fields: Fields?
): boolean
	local state = getState()
	local method = "logFunnelStep"
	if not canLog(state, method, player) then
		return false
	end
	if not isName(funnelName) then
		warnOnce(state, method .. ": funnelName must be a non-empty string.")
		return false
	end
	if sessionId ~= nil and not isName(sessionId) then
		warnOnce(state, `{method} "{funnelName}": sessionId must be a non-empty string or nil. It comes before step.`)
		return false
	end
	if not isStep(step) then
		warnOnce(state, `{method} "{funnelName}": step must be a whole number from 1 to {MAX_STEP}.`)
		return false
	end
	if not isOptionalString(stepName) then
		warnOnce(state, `{method} "{funnelName}": stepName must be a string or nil.`)
		return false
	end
	if not hasRoom(state.funnels, funnelName, MAX_FUNNELS) then
		warnOnce(state, `{method}: more than {MAX_FUNNELS} funnels in use. Extra funnels are dropped.`)
		return false
	end
	local stepKey = `{funnelName}\0{sessionId or ""}\0{step}`
	if alreadyLogged(state, player, stepKey) then
		return false
	end

	local customFields = buildFields(state, method, fields)
	local sent = send(state, method, `funnel "{funnelName}" step {step} {stepName or ""}`, function()
		state.deps.service:LogFunnelStepEvent(player, funnelName, sessionId, step, stepName, customFields)
	end)
	if sent then
		remember(state.funnels, funnelName)
		markLogged(state, player, stepKey)
	end
	return sent
end

local function logEconomy(
	method: string,
	isSource: boolean,
	player: any,
	currency: any,
	amount: any,
	endingBalance: any,
	transactionType: any,
	itemSku: any,
	fields: any
): boolean
	local state = getState()
	if not canLog(state, method, player) then
		return false
	end
	if not isName(currency) then
		warnOnce(state, method .. ": currency must be a non-empty string.")
		return false
	end
	if not isFiniteNumber(amount) or amount <= 0 then
		warnOnce(state, `{method} "{currency}": amount must be a number above 0, also when spending.`)
		return false
	end
	if not isFiniteNumber(endingBalance) or endingBalance < 0 then
		warnOnce(state, `{method} "{currency}": endingBalance must be a number, 0 or more (the balance afterwards).`)
		return false
	end
	if not isName(transactionType) then
		warnOnce(state, `{method} "{currency}": transactionType must be a string such as "Shop" or "Gameplay".`)
		return false
	end
	if not isOptionalString(itemSku) then
		warnOnce(state, `{method} "{currency}": itemSku must be a string or nil.`)
		return false
	end
	if not hasRoom(state.currencies, currency, MAX_CURRENCIES) then
		warnOnce(state, `{method}: more than {MAX_CURRENCIES} currencies in use. Extra currencies are dropped.`)
		return false
	end
	-- Roblox still accepts these above the limit, so warn but send.
	if not hasRoom(state.transactionTypes, transactionType, MAX_TRANSACTION_TYPES) then
		warnOnce(state, `More than {MAX_TRANSACTION_TYPES} transaction types: Roblox groups the rest as "Other".`)
	else
		remember(state.transactionTypes, transactionType)
	end
	if itemSku ~= nil then
		if not hasRoom(state.itemSkus, itemSku, MAX_ITEM_SKUS) then
			warnOnce(state, `More than {MAX_ITEM_SKUS} item SKUs: Roblox groups the rest as "Other".`)
		else
			remember(state.itemSkus, itemSku)
		end
	end

	local customFields = buildFields(state, method, fields)
	local flow = if isSource then state.deps.sourceFlow else state.deps.sinkFlow
	local direction = if isSource then "source" else "sink"
	local summary = `{direction} {amount} {currency}, balance {endingBalance}, {transactionType} {itemSku or ""}`
	local sent = send(state, method, summary, function()
		state.deps.service:LogEconomyEvent(
			player,
			flow,
			currency,
			amount,
			endingBalance,
			transactionType,
			itemSku,
			customFields
		)
	end)
	if sent then
		remember(state.currencies, currency)
	end
	return sent
end

--[[
	The player GAINED currency. `endingBalance` is the balance after the gain.
	Recommended transactionType for gains: "IAP" (bought with Robux),
	"TimedReward", "Onboarding", "Shop", "Gameplay".
]]
function Analytics.logSource(
	player: Player,
	currency: string,
	amount: number,
	endingBalance: number,
	transactionType: string,
	itemSku: string?,
	fields: Fields?
): boolean
	return logEconomy(
		"logSource",
		true,
		player,
		currency,
		amount,
		endingBalance,
		transactionType,
		itemSku,
		fields
	)
end

--[[
	The player SPENT currency. `amount` is still positive, and `endingBalance` is
	the balance after paying.
	Recommended transactionType for spending: "Shop", "Gameplay",
	"ContextualPurchase" (for example an extra life).
]]
function Analytics.logSink(
	player: Player,
	currency: string,
	amount: number,
	endingBalance: number,
	transactionType: string,
	itemSku: string?,
	fields: Fields?
): boolean
	return logEconomy(
		"logSink",
		false,
		player,
		currency,
		amount,
		endingBalance,
		transactionType,
		itemSku,
		fields
	)
end

--[[
	A custom event. `value` defaults to 1, which makes it a counter.
	Keep eventName a fixed string and put details in custom fields:
	logCustom(player, "PlantHarvested", 1, { "Plant - Turnip" })
]]
function Analytics.logCustom(player: Player, eventName: string, value: number?, fields: Fields?): boolean
	local state = getState()
	local method = "logCustom"
	if not canLog(state, method, player) then
		return false
	end
	if not isName(eventName) then
		warnOnce(state, method .. ": eventName must be a non-empty string.")
		return false
	end
	local eventValue: any = if value == nil then 1 else value
	if not isFiniteNumber(eventValue) then
		warnOnce(state, `{method} "{eventName}": value must be a normal number (not NaN or infinite).`)
		return false
	end
	if not hasRoom(state.eventNames, eventName, MAX_EVENT_NAMES) then
		warnOnce(state, `{method}: more than {MAX_EVENT_NAMES} event names in use. Extra names are dropped.`)
		return false
	end

	local customFields = buildFields(state, method, fields)
	local sent = send(state, method, `custom "{eventName}" value {eventValue}`, function()
		state.deps.service:LogCustomEvent(player, eventName, eventValue, customFields)
	end)
	if sent then
		remember(state.eventNames, eventName)
	end
	return sent
end

-- For automated tests only: replaces the Roblox services and clears all state.
function Analytics._setDependenciesForTests(deps: any)
	currentState = newState(deps :: Dependencies)
end

return Analytics
