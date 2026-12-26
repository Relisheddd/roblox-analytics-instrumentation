-- Run with: luau tests/test_wrapper.luau
-- Uses a mock AnalyticsService. It does not contact Roblox.
local Analytics = require("../assets/Analytics") :: any

local calls, warnings, prints = {}, {}, {}
local passed, failed = 0, 0
local player = { mock = true }

local function test(name: string, overrides: any, body: () -> ())
	calls, warnings, prints = {}, {}, {}
	local deps: any = {
		service = setmetatable({}, {
			__index = function(_, method)
				return function(_, ...)
					table.insert(calls, { method, select(2, ...) })
				end
			end,
		}),
		isServer = true,
		isStudio = false,
		sourceFlow = "SOURCE",
		sinkFlow = "SINK",
		fieldKeys = { "CustomField01", "CustomField02", "CustomField03" },
		isPlayer = function(value)
			return type(value) == "table" and value.mock == true
		end,
		newGuid = function()
			return "guid"
		end,
		warn = function(message)
			table.insert(warnings, message)
		end,
		print = function(message)
			table.insert(prints, message)
		end,
	}
	for key, value in overrides do
		deps[key] = value
	end
	Analytics._setDependenciesForTests(deps)
	local ok, err = pcall(body)
	if ok then
		passed += 1
	else
		failed += 1
		print(`FAIL {name}: {err}`)
	end
end

local function expect(index: number, ...)
	for i = 1, select("#", ...) do
		assert(calls[index][i] == select(i, ...), `call {index} value {i} is {calls[index][i]}`)
	end
end

test("arguments reach the service in order", {}, function()
	Analytics.logOnboardingStep(player, 1, "Joined")
	Analytics.logFunnelStep(player, "Shop", Analytics.newSessionId(), 2, "Viewed")
	Analytics.logSource(player, "Coins", 50, 100, "Gameplay")
	Analytics.logSink(player, "Coins", 80, 20, "Shop", "Sword")
	Analytics.logCustom(player, "Kill")
	expect(1, "LogOnboardingFunnelStepEvent", 1, "Joined")
	expect(2, "LogFunnelStepEvent", "Shop", "guid", 2, "Viewed")
	expect(3, "LogEconomyEvent", "SOURCE", "Coins", 50, 100, "Gameplay")
	expect(4, "LogEconomyEvent", "SINK", "Coins", 80, 20, "Shop", "Sword")
	expect(5, "LogCustomEvent", "Kill", 1)
	assert(#warnings == 0)
end)

test("custom fields are mapped to string values", {}, function()
	Analytics.logCustom(player, "A", 1, { "Mage", 10 })
	assert(calls[1][4].CustomField01 == "Mage" and calls[1][4].CustomField02 == "10")
	assert(Analytics.logCustom(player, "A", 1, { Class = "Mage" }))
	assert(calls[2][4] == nil and #warnings == 1)
end)

test("bad input is dropped", {}, function()
	for _, bad in { 0, -5, 0 / 0, math.huge, "5" } :: { any } do
		assert(not Analytics.logSink(player, "Coins", bad, 10, "Shop"))
		assert(not Analytics.logOnboardingStep(player, bad))
	end
	assert(not Analytics.logOnboardingStep(player, 101))
	assert(not Analytics.logFunnelStep(player, "Shop", 1, 1))
	assert(not Analytics.logCustom(nil, "A"))
	assert(not Analytics.logCustom(player, ""))
	assert(#calls == 0 and #warnings > 0)
end)

test("repeated steps are sent once per session", {}, function()
	assert(Analytics.logFunnelStep(player, "Shop", "a", 1))
	assert(not Analytics.logFunnelStep(player, "Shop", "a", 1))
	assert(Analytics.logFunnelStep(player, "Shop", "b", 1))
end)

test("names are capped", {}, function()
	Analytics.logOnboardingStep(player, 1)
	for i = 1, 105 do
		Analytics.logCustom(player, "E" .. i)
		Analytics.logFunnelStep(player, "F" .. i, nil, 1)
		Analytics.logSource(player, "C" .. i, 1, 1, "Gameplay")
	end
	assert(#calls == 100 + 10 + 5, #calls)
end)

test("service errors do not reach the game", { service = {} }, function()
	assert(Analytics.logCustom(player, "A") == false and #warnings == 1)
end)

test("the client is refused", { isServer = false }, function()
	assert(not Analytics.logCustom(player, "A") and #calls == 0)
end)

test("Studio prints instead of sending", { isStudio = true }, function()
	assert(Analytics.logCustom(player, "A") and #calls == 0 and #prints == 1)
end)

print(`{passed} passed, {failed} failed`)
if failed > 0 then
	error("wrapper tests failed")
end
