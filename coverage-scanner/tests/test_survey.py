import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from tiguan_survey import decode, framing, guided, policy, report
from tiguan_survey.adapters import Adapter, Capabilities, ObdElevenAdapter, Reply, Target, answers
from tiguan_survey.car import BY_KEY, ENGINE, UNITS
from tiguan_survey.records import Records, read_lines
from tiguan_survey.simulator import SimulatedCar, SimulatedClient
from tiguan_survey.survey import Stop, Survey, split_reply


async def no_sleep(_seconds):
    await asyncio.sleep(0)


class Bench:
    def __init__(self, folder, car=None, plans=({},), baseline=None):
        self.car, self.clients, self.plans = car or SimulatedCar(), [], list(plans)
        self.records = Records(Path(folder))
        self.adapter = ObdElevenAdapter(self.connect, self.records, setup_timeout=0.15)
        self.messages = []
        self.survey = Survey(self.adapter, self.records, baseline, say=self.messages.append, sleep=no_sleep)
        ask = self.survey.ask
        self.survey.ask = lambda unit, req, **k: ask(unit, req, **{**k, "timeout": 0.15})

    async def connect(self):
        plan = self.plans.pop(0) if len(self.plans) > 1 else self.plans[0]
        self.clients.append(SimulatedClient(self.car, **plan))
        return self.clients[-1]


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "survey-1"

    def bench(self, **kwargs):
        b = Bench(self.folder, **kwargs)
        self.addCleanup(b.records.close)
        return b


class PolicyTests(unittest.TestCase):
    def test_every_uds_service_is_refused_unless_listed(self):
        for sid in set(range(256)) - {0x01, 0x02, 0x03, 0x06, 0x07, 0x09, 0x0A, 0x19, 0x22}:
            for tail in (b"", b"\x01", b"\x01\x02", b"\xff\xff\xff", bytes(4), bytes(5), bytes(6)):
                with self.assertRaises(policy.Refused):
                    policy.check_request(bytes([sid]) + tail, "uds")

    def test_every_kwp_service_is_refused_unless_listed(self):
        for sid in set(range(256)) - {0x10, 0x12, 0x17, 0x18, 0x1A, 0x21, 0x22}:
            for tail in (b"", b"\x01", b"\x01\x02", b"\xff\x00", bytes(4)):
                with self.assertRaises(policy.Refused):
                    policy.check_request(bytes([sid]) + tail, "kwp")

    def test_changes_sessions_and_vin_are_refused(self):
        for req, transport in (("14ffffff", "uds"), ("04", "uds"), ("14ff00", "kwp"), ("1003", "uds"), ("1085", "kwp"), ("2e0600", "uds"),
                               ("2701", "uds"), ("3101", "kwp"), ("22f190", "uds"), ("22f187f190", "uds"), ("0902", "uds"), ("2100", "kwp"), ("1a90", "kwp")):
            with self.subTest(req), self.assertRaises(policy.Refused):
                policy.check_request(bytes.fromhex(req), transport)

    def test_raw_can_and_adapter_writes_are_refused(self):
        for payload in ("2001", "2007", "2004", "2005", "2006", "06", "14", "16", "17", "18", "19", "1a", "1b", "7e"):
            for transport in ("uds", "kwp", None):
                with self.subTest(payload), self.assertRaises(policy.Refused):
                    policy.check_obdeleven(bytes.fromhex(payload), transport)
        with self.assertRaises(policy.Refused):
            policy.check_obdeleven(bytes.fromhex("21040014ffffff"), "uds")

    def test_any_driver_gets_the_policy(self):
        class Other(Adapter):
            capabilities = Capabilities("other", ("uds",), 7)
            sent = 0
            async def open(self): ...
            async def close(self): ...
            async def voltage(self): return None
            async def _exchange(self, target, req, timeout):
                self.sent += 1
                return Reply("positive", b"\x62\x10\x0c\x00")
        other, target = Other(), Target("uds", 0x7E0, 0x7E8)
        with self.assertRaises(policy.Refused):
            asyncio.run(other.request(target, bytes.fromhex("14ffffff")))
        self.assertEqual(other.sent, 0)
        self.assertTrue(asyncio.run(other.request(target, bytes.fromhex("22100c"))).ok)


class RawTests(Case):
    """The raw CAN test: the only code that may open raw CAN."""
    REQUEST = bytes.fromhex("210d00e0070000080201050000000000")

    def check(self, car=None, adapter_class=None, **kwargs):
        from unittest import mock
        from tiguan_survey import raw_test
        from tiguan_survey.simulator import RawSimulatedClient
        self.client = RawSimulatedClient(car or SimulatedCar(), **kwargs)
        async def connect():
            return self.client
        records = Records(self.folder)
        self.addCleanup(records.close)
        with mock.patch.multiple(raw_test, SETTLE=0.02, LISTEN=0.15, BEFORE_ALL=0.15, MOMENT=0.005, ANSWER=0.1, AFTER=0.1, QUIET=0.05, GET_READY=0.02, HOLD=0.05):
            adapter = (adapter_class or raw_test.RawTestAdapter)(connect, records, setup_timeout=0.15)
            result, self.text = asyncio.run(raw_test.run(adapter, records, say=lambda _t: None))
        self.assertEqual(self.client.trouble, [])
        self.assertLessEqual(self.client.sent.count(b"\x20\x01"), 1)
        return tuple(result[k][0] for k in ("broadcasts", "can_send", "silent_setting")), self.client.sent.count(self.REQUEST)

    def test_no_broadcasts_and_one_request(self):
        self.assertEqual(self.check(), (("NONE SEEN", "YES", "NOT TESTED"), 1))
        self.assertIn("Raw mode closed: confirmed", self.text)
        self.assertIn("engine: no change", self.text)

    def test_broadcasts_are_heard_before_anything_is_sent(self):
        self.assertEqual(self.check(broadcasts=(0x1A0, 0x280)), (("YES", "YES", "NOT TESTED"), 1))
        phases = [o["phase"] for o in read_lines(self.folder / "observations.jsonl") if o["kind"] == "can"]
        self.assertGreaterEqual(phases.count("before sending 100-1FF"), 3)
        self.assertIn("action: brake", phases)

    def test_broadcasts_without_an_answer(self):
        self.assertEqual(self.check(broadcasts=(0x1A0,), answers=False), (("YES", "NOT SHOWN", "NOT TESTED"), 2))

    def test_messages_caused_by_the_request_or_left_over_are_unclear(self):
        self.assertEqual(self.check(broadcasts=(0x1A0,), late=True)[0][0], "UNCLEAR")

    def test_leftovers_are_unclear(self):
        self.assertEqual(self.check(once=(0x300,))[0][0], "UNCLEAR")

    def test_nothing_received_is_unknown_and_stops_after_two_requests(self):
        self.assertEqual(self.check(answers=False), (("UNKNOWN", "NOT SHOWN", "NOT TESTED"), 2))

    def test_second_request_only_when_the_first_is_lost(self):
        self.assertEqual(self.check(ignore_first=True), (("NONE SEEN", "YES", "NOT TESTED"), 2))

    def test_coolant_reply_from_before_the_request_never_counts(self):
        self.assertEqual(self.check(stale=True, answers=False), (("UNCLEAR", "NOT SHOWN", "NOT TESTED"), 2))
        self.assertIn("not confirmed by an answer", self.text)

    def test_coolant_replies_both_before_and_after_are_unclear(self):
        self.assertEqual(self.check(stale=True), (("UNCLEAR", "UNCLEAR", "NOT TESTED"), 1))

    def test_a_frame_only_counts_once_the_request_has_gone(self):
        from tiguan_survey.raw_test import is_answer
        frame = {"id": 0x7E8, "data": bytes.fromhex("0341053100000000"), "requests": 0}
        self.assertFalse(is_answer(frame))
        self.assertTrue(is_answer({**frame, "requests": 1}))

    def test_a_burst_is_not_a_broadcast(self):
        self.assertEqual(self.check(once=(0x300,) * 20)[0][0], "UNCLEAR")
        timing = [o for o in read_lines(self.folder / "observations.jsonl") if o["kind"] == "timing"]
        self.assertEqual([(o["id"], o["count"], o["pattern"]) for o in timing if o["id"] == "300"], [("300", 20, "irregular")] * 2)   # own group, then all IDs

    def test_timing_rule(self):
        from tiguan_survey.raw_test import timing
        pattern = lambda times: timing(times, 3.0)["pattern"]
        every = lambda step, start=0.0, stop=3.0: [start + step * k for k in range(int((stop - start) / step + 0.999))]
        jitter = [t + (0.04 if k % 3 else 0) for k, t in enumerate(every(0.1))]
        batched = [round(t / 0.06 + 0.5) * 0.06 for t in every(0.01)]            # Bluetooth delivers several at once
        for name, times in {"10 ms": every(0.01), "20 ms": every(0.02), "100 ms": every(0.1), "500 ms": every(0.5, 0.2), "jitter": jitter,
                            "batched": batched, "one short stall": [t for t in every(0.02) if not 1.0 < t < 1.25]}.items():
            with self.subTest(name):
                self.assertEqual(pattern(times), "periodic")
        for name, times in {"one": [1.0], "burst": every(0.005, 1.0, 1.2), "burst at the start": every(0.01, 0.0, 0.4), "two bursts": every(0.01, 0.0, 0.2) + every(0.01, 2.5, 2.7),
                            "burst and a straggler": [0.0, 0.01, 0.02, 0.03, 2.9], "pairs": [0, 0.01, 1, 1.01, 2, 2.01], "stops halfway": every(0.05, 0.0, 1.5),
                            "starts halfway": every(0.05, 1.5), "three only": [0.1, 1.1, 2.1]}.items():
            with self.subTest(name):
                self.assertEqual(pattern(times), "irregular")

    def test_an_answer_is_only_claimed_to_prove_its_own_filter(self):
        self.check()
        self.assertIn("confirms that 7E8 passes that setting", self.text)
        self.assertIn("does not guarantee that every other ID does", self.text)
        self.assertIn("evidence against broadcasts at the socket, not proof", self.text)

    def test_filter_is_all_ids_and_untouched_from_before_the_request(self):
        for kwargs in ({}, {"ignore_first": True}, {"broadcasts": (0x1A0,)}):
            with self.subTest(kwargs):
                self.check(**kwargs)
                sent = self.client.sent
                first = sent.index(self.REQUEST)
                before = [p for p in sent[:first] if p[:1] == b"\x22" and p[1] in (1, 2)][-2:]
                self.assertEqual(before, [bytes.fromhex("22010000000000"), bytes.fromhex("2202000000000000")])
                after = sent[first:]
                listened = [i for i, p in enumerate(after) if p == b"\x15"][0]      # link check after the listening
                self.assertEqual(set(after[:listened]), {self.REQUEST})
                self.assertIn("listening after it: yes", self.text)

    def test_any_sign_of_loss_rules_out_none_seen(self):
        self.assertEqual(self.check(damage_raw=True), (("UNKNOWN", "YES", "NOT TESTED"), 1))
        self.assertIn("1 damaged Bluetooth messages", self.text)
        self.assertEqual(self.check(deaf_after=9)[0][0], "UNKNOWN")
        self.assertIn("stopped answering", self.text)

    def test_every_sign_of_loss_blocks_none_seen(self):
        from tiguan_survey.raw_test import ALL_AFTER, conclude
        good = {"selected": True, "filter": True, "answered": True, "accepted": 1, "answer_filter": "all IDs", "all_ids_held": True, "damaged": 0,
                "broken": 0, "odd": 0, "seconds": {}, "links": [{"when": ALL_AFTER, "volts": 12.5, "ms": 30}]}
        heard = lambda **change: conclude({**good, **change}, [], True)["broadcasts"][0]
        self.assertEqual(heard(), "NONE SEEN")
        for change in ({"damaged": 1}, {"broken": 1}, {"odd": 1}, {"links": []}, {"links": [{"when": ALL_AFTER, "volts": None, "ms": None}]},
                       {"links": [{"when": ALL_AFTER, "volts": 12.5, "ms": 1500}]}, {"all_ids_held": False}, {"answer_filter": None}, {"answered": False}):
            with self.subTest(change):
                self.assertEqual(heard(**change), "UNKNOWN")

    def test_a_silent_link_stops_the_test_before_the_request(self):
        for checks in (0, 3, 8):
            with self.subTest(checks):
                self.assertEqual(self.check(deaf_after=checks)[1], 0)

    def test_messages_lost_at_full_load_are_reported_and_still_count_as_seen(self):
        self.assertEqual(self.check(broadcasts=(0x1A0, 0x280), drop_all=10)[0][0], "YES")
        self.assertIn("arrived less often", self.text)

    def test_cut_off_bluetooth_data_is_counted(self):
        reader = framing.FrameReader()
        whole = framing.encode(b"\x15")
        reader.feed(whole + whole)
        self.assertEqual(reader.broken, 0)
        reader.feed(whole[:4] + whole)
        self.assertEqual(reader.broken, 1)
        reader.feed(whole[3:4] + whole)
        self.assertEqual(reader.broken, 2)

    def test_closed_filter_is_never_reported_as_no_broadcasts(self):
        """What happened on the car: raw mode opened, but its filter hid the broadcasts and the engine's answer."""
        self.assertEqual(self.check(broadcasts=(0x1A0,), filter_works=False), (("UNKNOWN", "NOT SHOWN", "NOT TESTED"), 2))

    def test_refused_filter_sends_nothing(self):
        self.assertEqual(self.check(broadcasts=(0x1A0,), refuse_filter=True), (("UNKNOWN", "UNKNOWN", "NOT TESTED"), 0))

    def test_every_id_is_covered_and_heavy_traffic_is_narrowed(self):
        from tiguan_survey import raw_test
        for can_id in range(0x800):
            self.assertEqual(sum(not (can_id ^ n << 8) & raw_test.SLICE for n in range(8)), 1)
        frames = lambda n: [{"phase": "before sending 200-2FF", "id": i, "data": b"", "requests": 0} for i in (0x1A0, 0x280) for _ in range(n)]
        self.assertEqual(raw_test.action_filter(frames(100)), (0, 0))
        self.assertEqual(raw_test.action_filter(frames(1000)), (0x200, 0x700))

    def test_refused_raw_mode_sends_nothing(self):
        self.assertEqual(self.check(refuse_raw=True), (("UNKNOWN", "UNKNOWN", "NOT TESTED"), 0))

    def test_ordinary_diagnostics_never_resume_unless_closing_is_confirmed(self):
        self.check(stuck=True)                                   # check() fails if anything ordinary is sent while raw is open
        self.assertIn("NOT CONFIRMED", self.text)
        self.assertIn("not checked afterwards", self.text)

    def test_unsafe_or_incomplete_readings_never_open_raw(self):
        from tiguan_survey.raw_test import CannotTest
        class Odd(SimulatedCar):
            odd = {}
            def pid(self, n):
                return self.odd.get(n, super().pid(n))
        for field, value in (("rpm", 800), ("speed", 5), ("volts", (11, 99)), ("odd", {0x0C: b""}), ("odd", {0x0C: b"\0"}),
                             ("odd", {0x0C: bytes(3)}), ("odd", {0x0D: b""}), ("odd", {0x0D: bytes(2)})):
            car = Odd()
            setattr(car, field, value)
            with self.subTest(field, value=value), self.assertRaises(CannotTest):
                self.check(car)
            self.assertNotIn(b"\x20\x01", self.client.sent)

    def test_bluetooth_drop_in_raw_mode_is_noticed(self):
        from tiguan_survey.adapters import Disconnected
        from tiguan_survey.raw_test import RawTestAdapter
        made = []
        class Dropping(RawTestAdapter):
            async def send_once(self):
                made.append(self)
                self.client.is_connected = False
                await super().send_once()
        with self.assertRaises((Disconnected, AssertionError)):
            self.check(adapter_class=Dropping, broadcasts=(0x1A0,))
        self.assertTrue(made[0].raw_used and not made[0].raw_open)

    def test_voltage_is_rechecked_just_before_raw(self):
        from tiguan_survey.raw_test import CannotTest, RawTestAdapter
        class Sagging(RawTestAdapter):
            reads = 0
            async def voltage(self):
                self.reads += 1
                return 12.3 if self.reads == 1 else 11.9
        with self.assertRaises(CannotTest):
            self.check(adapter_class=Sagging)
        self.assertNotIn(b"\x20\x01", self.client.sent)

    def test_only_the_two_extra_commands_are_allowed(self):
        from tiguan_survey import raw_test
        adapter = raw_test.RawTestAdapter(None, None)
        with self.assertRaises(policy.Refused):
            adapter._check(raw_test.SEND_RAW, None)               # raw mode is not open
        with self.assertRaises(policy.Refused):
            adapter._check(bytes.fromhex("22010000070000"), None)
        adapter.raw_open = True
        adapter._check(raw_test.SEND_RAW, None)
        adapter._check(bytes.fromhex("22010000070000"), None)
        for payload in ("2201010007000000", "2202010000010000", "2203", "220003", "220103000000", "2007", "2004", "210d00e0070000080314ffffff000000", "210d00df070000080201050000000000"):
            with self.subTest(payload), self.assertRaises(policy.Refused):
                adapter._check(bytes.fromhex(payload), None)


class WireTests(unittest.TestCase):
    def test_every_request_size_fits_one_write_and_round_trips(self):
        for seed in range(300):
            payload = bytes([0x21, 7, 0, 0x22]) + bytes((seed * k * 7 + (4, 5, 15)[k % 3]) & 0xFF if seed else (4, 5, 15)[k % 3] for k in range(6))
            wire = framing.encode(payload)
            self.assertLessEqual(len(wire), 20)
            self.assertEqual(framing.decode_body(framing.FrameReader().feed(wire)[0]), payload)

    def test_real_capture_bytes(self):
        frame = framing.FrameReader().feed(bytes.fromhex("0f8d85e9ac04"))   # generation request from a saved capture
        self.assertEqual(framing.decode_body(frame[0]), b"\x08")

    def test_late_replies_are_not_accepted(self):
        self.assertFalse(answers(bytes.fromhex("22100c"), bytes.fromhex("62100d00")))
        self.assertFalse(answers(bytes.fromhex("2105"), bytes.fromhex("6104000000")))
        self.assertTrue(answers(bytes.fromhex("22100c1234"), bytes.fromhex("6212340102")))


class DecodeTests(unittest.TestCase):
    def test_scalings_match_atlas_pairs(self):
        for key, number, raw, value in (("7E0", 0x100C, "0514", 13), ("7E0", 0x105E, "025f", 12.14), ("7E0", 0x11BC, "316a", 50.6),
                                        ("7E0", 0x162D, "0aff", 8.4), ("7E0", 0x1A6C, "07c7", 3.982), ("714", 0x202F, "42", 8)):
            self.assertAlmostEqual(decode.did(key, number, bytes.fromhex(raw))["value"], value, 2)

    def test_wrong_length_stays_raw(self):
        self.assertIsNone(decode.did("7E0", 0x100C, b"\x01"))
        self.assertIsNone(decode.group(b"\x01\x02"))

    def test_codes_and_extended_data(self):
        self.assertEqual(decode.sae_code(b"\x01\x30"), "P0130")
        self.assertEqual(decode.sae_code(b"\xc1\x00"), "U0100")
        self.assertEqual(decode.engine_extended(bytes.fromhex("590600504e2001020602ff02996c0001eb93")), {"times": 6, "km": 170348})

    def test_split_reply(self):
        self.assertEqual(split_reply(bytes.fromhex("410c0c800d00"), {b"\x0c": 2, b"\x0d": 1}), {b"\x0c": b"\x0c\x80", b"\x0d": b"\x00"})
        self.assertIsNone(split_reply(bytes.fromhex("410c0c80"), {b"\x0c": 2, b"\x0d": 1}))


class SurveyTests(Case):
    def small(self):
        """Shrink discovery so the tests are quick; the code path is the real one."""
        import tiguan_survey.survey as s
        units = [u.__class__(u.label, u.name, u.target, {"7E0": ((0x1230, 0x1240),), "714": ((0x22E8, 0x22F8),)}.get(u.target.key, ()), u.groups, u.seconds)
                 for u in UNITS if u.target.key in ("7E0", "714", "TP03", "TP20", "TP09")]
        old = s.UNITS
        s.UNITS = units
        self.addCleanup(setattr, s, "UNITS", old)
        s.BY_KEY.update({u.target.key: u for u in units})
        self.addCleanup(s.BY_KEY.update, {u.target.key: u for u in old})

    async def everything(self, b):
        await b.adapter.open()
        await b.survey.start("off")
        for step in (b.survey.faults, b.survey.standard, b.survey.speed):
            await step()
        await b.survey.discover(priority=True)
        await b.survey.discover(priority=False)

    def test_whole_survey_and_report(self):
        self.small()
        baseline = {"items": {"7E0:22100c": {"name": "Fuel level", "answered": True}, "7E0:0149": {"name": "Pedal", "answered": True}, "7E0:221235": {"name": "x", "answered": False}}}
        b = self.bench(baseline=baseline)
        async def go():
            await self.everything(b)
            presses = {"accelerator": "accelerator", "brake": "brake", "clutch": "clutch"}
            state = {}
            async def prompt(text):
                if "you will" in text:
                    state["now"] = presses.get(text.split(" - ")[0].strip().lower())
                b.car.pressed = {state["now"]} if "ACTION" in text and "you will" not in text and state["now"] else set()
                return ""
            await guided.run(b.survey, prompt)
            b.car.rpm = 850
            await b.survey.idle()
            await b.adapter.close()
        asyncio.run(go())
        done = b.survey.done
        self.assertIn(("7E0", "221234"), {k for k, v in done.items() if v["status"] == "positive"})
        self.assertIn(("714", "2222f0"), {k for k, v in done.items() if v["status"] == "positive"})
        self.assertIn(("TP03", "2103"), done)
        self.assertEqual(done["TP20", "1200 04061d".replace(" ", "")]["status"], "negative")
        sent = b"".join(b.clients[0].sent)
        self.assertNotIn(b"\x12\x35", sent)                       # Atlas already knows this one is refused
        target = report.write(self.folder, baseline, "test")
        text = (self.folder / "summary.txt").read_text(encoding="utf-8")
        for expected in ("fault 00504E", "seen 6 times, at 170348 km", "fault 01565", "Standard freeze frame: Coolant temperature 83",
                         "ABS brakes 2103 byte [7]", "Central electrics 2109 byte [7]", "Engine 0149", "Several values per request (standard): works"):
            self.assertIn(expected, text)
        rows = (self.folder / "coverage.csv").read_text(encoding="utf-8-sig")
        self.assertRegex(rows, r"221234.*NEW")
        self.assertRegex(rows, r"22100c.*already read")
        self.assertTrue(target.exists())
        for a in read_lines(self.folder / "observations.jsonl"):
            if a["kind"] == "action" and a["action"] in ("first gear", "headlights"):
                self.assertEqual(a["candidates"], [])             # nothing moved, so nothing is claimed

    def test_units_without_multi_reads_are_tried_one_at_a_time(self):
        self.small()
        b = self.bench()
        b.car.batch = False
        asyncio.run(self.everything(b))
        self.assertEqual(b.survey.done["7E0", "221234"]["status"], "positive")
        self.assertFalse(any(o["kind"] == "ruled_out" for o in b.records.observations()))

    def test_bluetooth_drops_and_damaged_frames(self):
        self.small()
        b = self.bench(plans=({"drop_after": 40}, {"drop_after": 60}, {"damage_every": 17}))
        asyncio.run(self.everything(b))
        self.assertEqual(len(b.clients), 3)
        self.assertEqual(b.survey.done["7E0", "221234"]["status"], "positive")

    def test_resume_does_not_repeat(self):
        self.small()
        first = self.bench()
        asyncio.run(self.everything(first))
        first.records.close()
        second = Bench(self.folder)
        self.addCleanup(second.records.close)
        async def go():
            await second.adapter.open()
            await second.survey.start("off")
            await second.survey.faults()
            await second.survey.discover(priority=True)
            await second.survey.discover(priority=False)
        asyncio.run(go())
        self.assertLess(len(second.clients[0].sent), 15)
        for name in ("raw.jsonl", "observations.jsonl"):
            seqs = [r["seq"] for r in read_lines(self.folder / name)]
            self.assertEqual(seqs, list(range(1, len(seqs) + 1)))

    def test_nothing_atlas_has_is_asked_again(self):
        self.small()
        names = ("7E0:22f190", "7E0:22100c", "7E0:0105", "7E0:221234", "7E0:190600504eff", "714:2222f0")
        b = self.bench(baseline={"items": {n: {"name": "x", "answered": True} for n in names}})
        asyncio.run(self.everything(b))
        survey = {(o["unit"], o["request"]) for o in b.records.observations() if o["kind"] == "request" and o["purpose"] in ("survey", "batch")}
        for name in names:
            self.assertNotIn(tuple(name.split(":")), survey)
        self.assertFalse([r for _, r in survey if len(r) == 14 and "1234" in (r[2:6], r[6:10], r[10:14])])
        self.assertNotIn(b"\xf1\x90", b"".join(b.clients[0].sent))
        self.assertIn((ENGINE.target.key, "22100c"), {(u.target.key, r.hex()) for u, r in b.survey.readable()})   # still usable in steps 3 and 4

    def test_guided_rule_on_real_patterns(self):
        from tiguan_survey.guided import follows
        self.assertEqual(follows(0x20, 0xD7, 0x23, 0xDC), "yes")     # clutch position, first car test
        self.assertEqual(follows(0, 1, 0, 1), "yes")                 # switch
        self.assertEqual(follows(0xC3, 0xC3, 0x23, 0xC3), "half")    # accelerator held at the first rest
        self.assertIsNone(follows(0x18, 0x13, 0x1D, 0x27))           # noise
        self.assertIsNone(follows(5, 5, 5, 5))

    def test_groups_from_the_first_car_test(self):
        value = lambda unit, n, raw: [(f.get("name"), f["value"]) for f in decode.group(bytes.fromhex(raw), unit, n)]
        self.assertEqual(value("TP03", 5, "530dac2503e52500a7250062")[0], ("Brake pressure", 35.0))
        self.assertEqual(value("TP03", 5, "530dac2503e52500a7250062")[3], ("Brake light switch", "brake lights on"))
        self.assertEqual(value("TP03", 5, "53ffe72503e52500a7250063")[0][1], -0.25)
        self.assertEqual(value("TP33", 18, "1540c0280f4e1a28301a2831"), [("Battery voltage", 12.288), ("Battery current (minus = draining)", -9.7),
                                                                         ("Battery temperature 1", 8), ("Battery temperature 2", 9)])
        self.assertEqual(value("TP19", 8, "3600e02500872500ad250080")[:2], [("Clutch pedal position, raw", 224), ("Reverse gear", "on")])
        self.assertEqual(value("TP20", 50, "25008825008825008725021b")[2], ("Brake pedal state", "on"))
        self.assertEqual(value("TP19", 0x5D, "250000" * 5 + "5f0430303039")[-1], (None, "0009"))
        frame = decode.kwp_freeze(bytes.fromhex("52006c016a0401770105740000fb9ce43625003267059425008825008725008825008825008804061d"))
        self.assertEqual((frame["kind"], frame["times"], frame["km"], frame["clock"], frame["date"]), ("open circuit or short to plus", 1, 66932, "14:16:54", None))
        self.assertEqual([v["value"] for v in frame["values"]], ["ignition off", 12.4, "off", "on", "off", "off", "off"])
        self.assertIsNone(decode.kwp_freeze(b"\x52\x00"))

    def test_plan_counts(self):
        from tiguan_survey import plan
        rows = {r["unit"].target.key: r for r in plan.rows({"items": {"714:222203": {"name": "Odometer", "answered": True}, "714:222204": {"name": None, "answered": False}}})}
        size = sum(high - low + 1 for low, high in BY_KEY["714"].ranges)
        self.assertEqual((len(rows["714"]["has"]), rows["714"]["refused"], rows["714"]["new"]), (1, 1, f"{size - 2} identifiers"))
        self.assertEqual((rows["TP03"]["has"], rows["TP03"]["step"]), ({}, "2"))

    def test_firmware_is_optional(self):
        b = self.bench()
        b.car.firmware = None
        async def go():
            await b.adapter.open()
            await b.survey.start("off")
        asyncio.run(go())
        self.assertIn("not needed", b.messages[0])

    def test_safety_stops(self):
        for change, text in ((lambda c: setattr(c, "speed", 5), "moving"), (lambda c: setattr(c, "volts", (11, 50)), "battery"),
                             (lambda c: c.dids[0x7E0].update({0xF187: b"03L906018QP "}), "not the 2016")):
            car = SimulatedCar()
            change(car)
            b = self.bench(car=car)
            async def go():
                await b.adapter.open()
                await b.survey.start("off")
            with self.subTest(text), self.assertRaisesRegex(Stop, text):
                asyncio.run(go())

    def test_silent_unit_is_reported_not_called_fault_free(self):
        b = self.bench(plans=({"silent": (0x746, 0x03)},))
        async def go():
            await b.adapter.open()
            await b.survey.start("off")
            await b.survey.faults()
        asyncio.run(go())
        report.write(self.folder, None, "test")
        text = (self.folder / "summary.txt").read_text(encoding="utf-8")
        self.assertRegex(text, r"Climate control: NOT READ")
        self.assertRegex(text, r"ABS brakes: NOT READ")

    def test_decoded_values_are_separate_and_traceable(self):
        b = self.bench()
        async def go():
            await b.adapter.open()
            await b.survey.start("off")
            await b.survey.ask(ENGINE, bytes.fromhex("22100c"))
        asyncio.run(go())
        row = next(r for r in b.records.decoded_rows() if r["request"] == "22100c")
        obs = {o["seq"]: o for o in b.records.observations()}[row["observation"]]
        self.assertEqual((row["value"], obs["reply"]), (13.0, "62100c0514"))
        self.assertNotIn("value", obs)
        raw = [r for r in read_lines(self.folder / "raw.jsonl") if obs["raw"][0] <= r["seq"] <= obs["raw"][1]]
        self.assertIn("21030022100c", [r.get("payload") for r in raw])


if __name__ == "__main__":
    unittest.main()
