"""Run with: python3 tests/test_checker.py"""
import contextlib
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.dont_write_bytecode = True
import check_analytics as ca  # noqa: E402

S = 'local AnalyticsService = game:GetService("AnalyticsService")\n'
W = "local Analytics = require(game.ServerScriptService.Analytics)\n"
KEY = "Enum.AnalyticsCustomFieldKeys.CustomField01"
ECONOMY = 'A:LogEconomyEvent(player, Enum.AnalyticsEconomyFlowType.Sink, "Coins", %s, 20, %s)'
SHOP = "Enum.AnalyticsEconomyTransactionType.Shop"

GOOD = S + '''
-- AnalyticsService:FireEvent("comment")
--[==[ AnalyticsService:LogCustomEvent(player, "a" .. player.UserId) ]==]
local text = "AnalyticsService:FireCustomEvent(player)"
local shown = `{player.Name} has {tostring(`{1}`)}`
local EVENT = "MissionStarted"
local id = HttpService:GenerateGUID()
AnalyticsService:LogOnboardingFunnelStepEvent(player, 1, "Joined")
AnalyticsService:LogFunnelStepEvent(player, "Shop", id, 1, "Opened")
AnalyticsService:LogCustomEvent(player, EVENT)
pcall(AnalyticsService.LogCustomEvent, AnalyticsService, player, "Deaths", 1)
AnalyticsService:LogEconomyEvent(
	player, -- who
	Enum.AnalyticsEconomyFlowType.Sink,
	"Coins", 80, --[[ price ]] 20,
	Enum.AnalyticsEconomyTransactionType.Shop.Name, "Sword",
	{ [Enum.AnalyticsCustomFieldKeys.CustomField01.Name] = "Level - " .. tostring(level) }
)
'''


def found(src, path="Main.server.luau"):
    checker = ca.Checker()
    checker.check_source(path, src)
    checker.finish()
    return [(f.level, f.rule) for f in checker.findings]


class CheckerTests(unittest.TestCase):
    def test_good_code_is_clean(self):
        for src in (
            GOOD,
            W + 'Analytics.logSink(player, "Coins", price, balance, "Shop", item, { "Mage", 3 })',
            'Gun:FireEvent("a" .. b)',
            'local AnalyticsService\nAnalyticsService = Knit.GetService("AnalyticsService")\nAnalyticsService:Track(1)',
            S + "-- analytics-ignore\nAnalyticsService:FireEvent(1)",
        ):
            self.assertEqual(found(src), [], src)

    def test_bad_calls(self):
        e, w = "error", "warning"
        for call, level, rule in [
            *((f"A:{name}(player)", e, "deprecated") for name in ca.DEPRECATED),
            ("A:TrackEvent(player)", e, "unknown-method"),
            ('A.LogCustomEvent(player, "X")', e, "call-syntax"),
            ("A:LogCustomEvent(player)", e, "missing-argument"),
            ('A:LogCustomEvent(player, "P" .. kind)', w, "dynamic-name"),
            ("A:LogCustomEvent(player, `P{kind}`)", w, "dynamic-name"),
            ('A:LogCustomEvent(\n\tplayer,\n\t"J" .. player.UserId\n)', e, "dynamic-name"),
            ('A:LogCustomEvent(player, "X", 1, { Level = "3" })', e, "custom-field-key"),
            (f'A:LogCustomEvent(player, "X", 1, {{ [{KEY}] = "3" }})', e, "custom-field-key"),
            (f'A:LogCustomEvent(player, "X", 1, {{ [{KEY}.Name] = 3 }})', e, "custom-field-value"),
            (ECONOMY % ("-80", SHOP + ".Name"), e, "economy-amount"),
            (ECONOMY % ("80", SHOP), e, "enum-name"),
            ('A:LogFunnelStepEvent(player, "Shop", nil, 1)', w, "funnel-session"),
            ('A:LogFunnelStepEvent(player, "Map", 1, "Open")', e, "funnel-session"),
            ('A:LogFunnelStepEvent(player, "Map", H:GenerateGUID(false), 1)', e, "funnel-session"),
            ("A:LogOnboardingFunnelStepEvent(player, 101)", e, "funnel-step"),
            ('A:LogCustomEvent(Players.LocalPlayer, "X")', e, "client-call"),
        ]:
            with self.subTest(call=call):
                src = S.replace("local AnalyticsService", "local A") + call
                self.assertIn((level, rule), found(src))

    def test_hand_typed_custom_field_keys(self):
        for key in ("CustomField01", '["CustomField01"]', "['CustomField03']"):
            fields = '(player, "X", 1, { %s = "sword" })' % key
            with self.subTest(key=key):
                self.assertEqual(found(S + "AnalyticsService:LogCustomEvent" + fields),
                                 [("warning", "custom-field-key")])
                self.assertEqual(found(W + "Analytics.logCustom" + fields), [])

    def test_wrapper_calls(self):
        self.assertEqual(found(W + 'Analytics.logSink(player, "Coins", -5, 0, "Shop")'),
                         [("error", "economy-amount")])

    def test_client_scripts(self):
        src = S + 'AnalyticsService:LogCustomEvent(player, "X")'
        self.assertEqual(found(src, "Main.client.luau"), [("error", "client-call")])
        self.assertEqual(found(src, "src/client/Hud.luau"), [("warning", "client-call")])

    def test_limits(self):
        event = 'AnalyticsService:LogCustomEvent(player, "E%d")\n'
        funnel = 'AnalyticsService:LogFunnelStepEvent(player, "F%d", nil, 1)\n'
        coin = 'Analytics.logSource(player, "C%d", 1, 1, "Gameplay")\n'
        for line, count, expected in [(event, 80, []), (event, 101, ["error"]), (funnel, 10, []),
                                      (funnel, 11, ["error"]), (coin, 5, []), (coin, 6, ["warning"]),
                                      (coin, 11, ["error"])]:
            with self.subTest(line=line, count=count):
                src = S + W + "".join(line % i for i in range(count))
                self.assertEqual([level for level, _ in found(src)], expected)

    def test_exit_codes(self):
        with tempfile.TemporaryDirectory(dir=HERE) as folder:
            path = os.path.join(folder, "a.server.luau")
            for src, code in [(GOOD, 0), (S + 'AnalyticsService:LogCustomEvent(p, "P" .. k)', 0),
                              (S + "AnalyticsService:FireEvent(1)", 1)]:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(src)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ca.main([folder]), code)

    def test_warns_when_no_calls_found(self):
        with tempfile.TemporaryDirectory(dir=HERE) as folder:
            for src, code, warns in [("print(1)", 0, True), (GOOD, 0, False),
                                     (S + "AnalyticsService:FireEvent(1)", 1, False)]:
                with open(os.path.join(folder, "a.server.luau"), "w", encoding="utf-8") as handle:
                    handle.write(src)
                out = io.StringIO()
                with self.subTest(src=src):
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(ca.main([folder]), code)
                    self.assertEqual("WARNING: no analytics calls" in out.getvalue(), warns)


if __name__ == "__main__":
    unittest.main()
