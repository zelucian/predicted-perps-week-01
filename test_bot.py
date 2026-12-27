"""Offline tests for Low Tide Perps (bot.py). No network, no keys."""

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import bot


def series(start, step, count=96):
    price = Decimal(str(start))
    out = []
    for _ in range(count):
        out.append(price)
        price = price * (1 + Decimal(str(step)))
    return out


class TrendVoteTests(unittest.TestCase):
    def test_steady_rise_votes_full_long(self):
        self.assertEqual(bot.trend_vote(series(100, "0.001")), 3)

    def test_steady_fall_votes_full_short(self):
        self.assertEqual(bot.trend_vote(series(100, "-0.001")), -3)

    def test_flat_tape_abstains(self):
        self.assertEqual(bot.trend_vote([Decimal("100")] * 96), 0)

    def test_short_history_has_no_vote(self):
        self.assertIsNone(bot.trend_vote(series(100, "0.001", count=40)))


class SizingTests(unittest.TestCase):
    def test_gross_cap_is_24_percent(self):
        self.assertEqual(sum(bot.LEG_CAPS.values()), Decimal("0.24"))

    def test_full_long_target_is_leg_cap(self):
        target = bot.leg_target(Decimal("100000"),
                                "BTC-PERP.HYPERLIQUID", 3,
                                Decimal("1"), Decimal("1"))
        self.assertEqual(target, Decimal("12000.00"))

    def test_flat_tape_holds_quarter_probe(self):
        target = bot.leg_target(Decimal("100000"),
                                "ETH-PERP.HYPERLIQUID", 0,
                                Decimal("1"), Decimal("1"))
        self.assertEqual(target, Decimal("2000.00"))

    def test_strong_downtrend_shorts_half_leg(self):
        target = bot.leg_target(Decimal("100000"),
                                "BTC-PERP.HYPERLIQUID", -3,
                                Decimal("1"), Decimal("1"))
        self.assertEqual(target, Decimal("-6000.00"))

    def test_no_vote_means_flat(self):
        self.assertEqual(
            bot.leg_target(Decimal("100000"), "SOL-PERP.HYPERLIQUID",
                           None, Decimal("1"), Decimal("1")),
            Decimal("0"))

    def test_vol_factor_shrinks_wild_tape_but_floors(self):
        wild = [Decimal("100"), Decimal("110")] * 48
        factor = bot.vol_factor(wild)
        self.assertGreaterEqual(factor, Decimal("0.4"))
        self.assertLess(factor, Decimal("1"))

    def test_calm_tape_keeps_full_size(self):
        self.assertEqual(bot.vol_factor(series(100, "0.0001")),
                         Decimal("1"))


class PlanningTests(unittest.TestCase):
    def test_sign_flip_passes_through_flat(self):
        self.assertEqual(
            bot.clip_transition(Decimal("5000"), Decimal("-3000")),
            Decimal("0"))
        self.assertEqual(
            bot.clip_transition(Decimal("-5000"), Decimal("3000")),
            Decimal("0"))
        self.assertEqual(
            bot.clip_transition(Decimal("5000"), Decimal("8000")),
            Decimal("8000"))

    def test_seed_step_is_quarter_leg(self):
        cap = bot.step_cap(Decimal("100000"), "BTC-PERP.HYPERLIQUID",
                           seeding=True)
        self.assertEqual(cap, Decimal("3000.00"))
        # Four seed tranches across three legs clear the fills gate.
        self.assertGreaterEqual(4 * len(bot.LEG_CAPS), bot.SEED_ORDERS)

    def test_delta_inside_band_is_zero(self):
        delta = bot.plan_delta(Decimal("10000"), Decimal("10150"),
                               Decimal("6000"), Decimal("200"))
        self.assertEqual(delta, Decimal("0"))

    def test_delta_is_capped_by_step(self):
        delta = bot.plan_delta(Decimal("0"), Decimal("12000"),
                               Decimal("3000"), Decimal("200"))
        self.assertEqual(delta, Decimal("3000"))

    def test_seeding_step_splits_small_target_into_tranches(self):
        # An $800 SOL short seeds in four $200 orders, not one print,
        # so the book still clears the >=10 fills gate.
        step = bot.seeding_step(Decimal("100000"),
                                "SOL-PERP.HYPERLIQUID",
                                Decimal("0"), Decimal("-800"))
        self.assertEqual(step, Decimal("200"))

    def test_seeding_step_never_exceeds_quarter_leg(self):
        step = bot.seeding_step(Decimal("100000"),
                                "BTC-PERP.HYPERLIQUID",
                                Decimal("0"), Decimal("12000"))
        self.assertEqual(step, Decimal("3000.00"))

    def test_brake_fires_once_per_peak(self):
        self.assertTrue(bot.should_brake(Decimal("97000"),
                                         Decimal("100000"), None))
        self.assertFalse(bot.should_brake(Decimal("97000"),
                                          Decimal("100000"),
                                          Decimal("100000")))
        self.assertTrue(bot.should_brake(Decimal("98000"),
                                         Decimal("101000"),
                                         Decimal("100000")))
        self.assertFalse(bot.should_brake(Decimal("99500"),
                                          Decimal("100000"), None))


class RiskExitTests(unittest.TestCase):
    def test_long_entry_stop(self):
        why = bot.risk_exit(Decimal("10000"), Decimal("97"),
                            Decimal("100"), Decimal("101"))
        self.assertEqual(why, "entry-stop")

    def test_long_trailing_stop(self):
        why = bot.risk_exit(Decimal("10000"), Decimal("106"),
                            Decimal("100"), Decimal("110"))
        self.assertEqual(why, "trailing-stop")

    def test_short_entry_stop(self):
        why = bot.risk_exit(Decimal("-5000"), Decimal("103"),
                            Decimal("100"), Decimal("99"))
        self.assertEqual(why, "entry-stop")

    def test_healthy_long_holds(self):
        self.assertIsNone(bot.risk_exit(Decimal("10000"),
                                        Decimal("101"),
                                        Decimal("100"), Decimal("102")))

    def test_flat_leg_never_exits(self):
        self.assertIsNone(bot.risk_exit(Decimal("0"), Decimal("50"),
                                        Decimal("100"), Decimal("110")))


class OrderTests(unittest.TestCase):
    TAG = "mf1.abcd1234.7"

    def test_open_long_uses_notional(self):
        order = bot.order_for_delta("BTC-PERP.HYPERLIQUID",
                                    Decimal("3000"), Decimal("50000"),
                                    Decimal("0"), Decimal("0"), self.TAG)
        self.assertEqual(order["side"], "buy")
        self.assertEqual(order["notional"], "3000.00")
        self.assertEqual(order["asset_class"], "crypto")
        self.assertEqual(order["client_order_id"], self.TAG)

    def test_open_short_uses_qty(self):
        order = bot.order_for_delta("ETH-PERP.HYPERLIQUID",
                                    Decimal("-1600"), Decimal("1600"),
                                    Decimal("0"), Decimal("0"), self.TAG)
        self.assertEqual(order["side"], "sell")
        self.assertEqual(order["qty"], "1")

    def test_partial_sell_qty_floors_to_venue_increment(self):
        # The venue refuses quantities finer than 0.01
        # (qty_increment), so a $200 SOL short at $59.94 sells 3.33.
        order = bot.order_for_delta("SOL-PERP.HYPERLIQUID",
                                    Decimal("-200"), Decimal("59.94"),
                                    Decimal("0"), Decimal("0"), self.TAG)
        self.assertEqual(order["qty"], "3.33")

    def test_full_close_long_sells_exact_qty(self):
        order = bot.order_for_delta("BTC-PERP.HYPERLIQUID",
                                    Decimal("-10000"), Decimal("50000"),
                                    Decimal("0.2"), Decimal("10000"),
                                    self.TAG)
        self.assertEqual(order["side"], "sell")
        self.assertEqual(order["qty"], "0.2")

    def test_full_cover_short_buys_exact_qty(self):
        order = bot.order_for_delta("SOL-PERP.HYPERLIQUID",
                                    Decimal("1200"), Decimal("60"),
                                    Decimal("-20"), Decimal("-1200"),
                                    self.TAG)
        self.assertEqual(order["side"], "buy")
        self.assertEqual(order["qty"], "20")

    def test_spot_symbol_refused(self):
        with self.assertRaises(ValueError):
            bot.order_for_delta("BTC-USD", Decimal("100"),
                                Decimal("50000"), Decimal("0"),
                                Decimal("0"), self.TAG)

    def test_bad_tag_refused(self):
        with self.assertRaises(ValueError):
            bot.order_for_delta("BTC-PERP.HYPERLIQUID", Decimal("100"),
                                Decimal("50000"), Decimal("0"),
                                Decimal("0"), "untagged")


class PositionParsingTests(unittest.TestCase):
    def test_signed_qty_passes_through(self):
        held = bot.parse_positions({"items": [
            {"symbol": "BTC-PERP.HYPERLIQUID", "qty": "0.2"},
            {"symbol": "SOL-PERP.HYPERLIQUID", "qty": "-13.5"},
        ]})
        self.assertEqual(held["BTC-PERP.HYPERLIQUID"], Decimal("0.2"))
        self.assertEqual(held["SOL-PERP.HYPERLIQUID"], Decimal("-13.5"))

    def test_unsigned_qty_with_short_side_is_forced_negative(self):
        held = bot.parse_positions({"items": [
            {"symbol": "SOL-PERP.HYPERLIQUID", "qty": "13.5",
             "side": "short"},
        ]})
        self.assertEqual(held["SOL-PERP.HYPERLIQUID"], Decimal("-13.5"))

    def test_zero_positions_are_dropped(self):
        self.assertEqual(bot.parse_positions({"items": [
            {"symbol": "ETH-PERP.HYPERLIQUID", "qty": "0"}]}), {})


class SendPathTests(unittest.TestCase):
    def test_client_exposes_place(self):
        # Regression: place() once sat dead inside parse_positions,
        # so every live order failed before reaching the venue.
        client = bot.PredictedClient("https://api.predicted.gg", "k")
        self.assertTrue(callable(client.place))

    def test_live_send_tags_and_counts_order(self):
        sent = []

        class FakeClient:
            def place(self, order):
                sent.append(order)
                return {"order": {"status": "filled",
                                  "filled_qty": "0.027",
                                  "fees": "0.5"}}

        with tempfile.TemporaryDirectory() as tmp:
            state = bot.TideState("abcd1234", Path(tmp) / "state.json")
            tide = bot.TideBot(FakeClient(), state, None, live=True)
            ok = tide._send("BTC-PERP.HYPERLIQUID", Decimal("1350"),
                            Decimal("50000"), Decimal("0"),
                            Decimal("0"), "test rebalance")
            self.assertTrue(ok)
            self.assertEqual(sent[0]["client_order_id"],
                             "mf1.abcd1234.1")
            self.assertEqual(state.get("orders_placed"), 1)


class StateTests(unittest.TestCase):
    def test_tags_are_monotonic_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            first = bot.TideState("abcd1234", path)
            self.assertEqual(first.next_tag(), "mf1.abcd1234.1")
            self.assertEqual(first.next_tag(), "mf1.abcd1234.2")
            reopened = bot.TideState("abcd1234", path)
            self.assertEqual(reopened.next_tag(), "mf1.abcd1234.3")
            json.loads(path.read_text())  # state stays valid JSON

    def test_bad_commit8_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                bot.TideState("nothex!!", Path(tmp) / "state.json")

    def test_peak_only_rises(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = bot.TideState("abcd1234", Path(tmp) / "state.json")
            self.assertEqual(state.note_peak(Decimal("100000")),
                             Decimal("100000"))
            self.assertEqual(state.note_peak(Decimal("99000")),
                             Decimal("100000"))


if __name__ == "__main__":
    unittest.main()
