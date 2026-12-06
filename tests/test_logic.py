"""Logic tests, the same cases as the macOS app's tests. Run: python3 -m unittest discover -s tests"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from cf1pi import protocol as P                                    # noqa: E402
from cf1pi import session as S                                     # noqa: E402
from cf1pi.controller import FAN_RETRIES, MAX_RETRIES, REQUEST_DELAY, IDLE, State, SwitchController, Triggers  # noqa: E402
from cf1pi.presence import FanPresence, StrapPresence, ant_id_from_name   # noqa: E402
from cf1pi.profiles import Profile, Store, validate                # noqa: E402
from fakes import LUKASZ, PROFILES, ZONA, FakeFan, FakeScheduler, hx, memory_store, run_session, setup  # noqa: E402


class ProtocolTests(unittest.TestCase):
    def test_frames_match_the_app(self):
        self.assertEqual(P.search(1), hx("55 a5 01 09 01 02 ff f2"))
        self.assertEqual(P.search(3), hx("55 a5 01 09 03 02 ff f0"))
        self.assertEqual(P.pair(227435, 2), hx("55 a5 05 07 02 00 6b 78 03 00 ff 0b"))
        self.assertEqual(P.pair(204518, 4), hx("55 a5 05 07 04 00 e6 1e 03 00 fe e8"))
        for seq, tail in [(1, "fe ff"), (5, "fe fb"), (0x12, "fe ee")]:
            self.assertEqual(P.ack(seq), hx("55 a5 00 ff") + bytes([seq]) + hx(tail))

    def test_range_commands_match_the_app(self):
        self.assertEqual(P.set_power_range(100, 370, 1), hx("55 a5 04 04 01 72 01 64 00 ff 1f"))
        self.assertEqual(P.set_power_range(100, 200, 2), hx("55 a5 04 04 02 c8 00 64 00 fe c9"))
        self.assertEqual(P.set_power_range(200, 200, 3), hx("55 a5 04 04 03 c8 00 c8 00 fe 64"))
        self.assertEqual(P.set_power_range(200, 370, 4), hx("55 a5 04 04 04 72 01 c8 00 fe b8"))
        self.assertEqual(P.set_hr_range(140, 165, 5), hx("55 a5 02 03 05 a5 8c fe c4"))
        self.assertEqual(P.set_hr_range(140, 170, 6), hx("55 a5 02 03 06 aa 8c fe be"))
        self.assertEqual(P.set_hr_range(135, 170, 7), hx("55 a5 02 03 07 aa 87 fe c2"))
        self.assertEqual(P.set_hr_range(135, 140, 8), hx("55 a5 02 03 08 8c 87 fe df"))
        echoes = [P.decode(f) for f in P.FrameParser().feed(hx("aa 5a 04 04 06 72 01 64 00 ff 1a") + hx("aa 5a 02 03 0a a5 8c fe bf"))]
        self.assertEqual(echoes, [P.PowerRange(100, 370), P.HRRange(140, 165)])

    def test_capture_frames_decoded_from_split_notifications(self):
        stream = (hx("aa 5a 12 10 01 c8 77 64 04 14 64 00 a5 87 72 01 c8 00 14 28 3c 50 64 fa 2a")
                  + hx("aa 5a 06 06 04 02 00 00 e6 1e 03 fe e6") + hx("aa 5a 06 07 09 02 00 6b 78 03 d3 fe 2e")
                  + hx("aa 5a 02 0a 10 02 01 ff e0") + hx("aa 5a 06 06 12 02 00 01 e6 1e 03 fe d7")
                  + hx("aa 5a 00 ff 04 fe fc") + hx("aa 5a 08 06 03 00 01 00 42 30 43 33 00 ff 05"))
        parser = P.FrameParser()
        frames = []
        for i in range(0, len(stream), 7):
            frames += parser.feed(stream[i:i + 7])
        m = [P.decode(f) for f in frames]
        self.assertEqual(len(m), 7)
        s = m[0].settings
        self.assertEqual((s.power_min, s.power_max, s.hr_min, s.hr_max), (200, 370, 135, 165))
        self.assertEqual(m[1:6], [P.HRStatus(204518, False), P.HRFound(227435, -45), P.HRPairResult(True),
                                  P.HRStatus(204518, True), P.Ack(4)])
        self.assertEqual(m[6], P.Other(0x06))

    def test_parser_resynchronizes(self):
        good = bytearray(hx("aa 5a 02 0a 10 02 01 ff e0"))
        bad = bytearray(good)
        bad[6] ^= 0xFF
        frames = P.FrameParser().feed(hx("00 aa 13") + bytes(bad) + bytes(good))
        self.assertEqual(frames, [P.FanFrame(0x0A, 0x10, bytes([0x02, 0x01]))])


class ProfileTests(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(LUKASZ.validation_errors(), [])
        self.assertTrue(Profile(" ", 1, 1, 2).validation_errors())
        self.assertTrue(Profile("x", 0, 1, 2).validation_errors())
        self.assertTrue(Profile("x", 1, 300, 200).validation_errors())
        self.assertTrue(Profile("x", 1, 1, 2, 170, 150).validation_errors())
        self.assertTrue(Profile("x", 1, 1, 2, 10, 150).validation_errors())
        self.assertIn("duplicateAntID", validate([LUKASZ, Profile("Copy", LUKASZ.ant_id, 1, 2)]))

    def test_store_round_trip_and_mac_json(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            store = Store(path)
            self.assertEqual(store.profiles, [])
            store.set_profiles(PROFILES)
            store.auto_switch = False
            store.save()
            again = Store(path)
            self.assertEqual([p.to_json() for p in again.profiles], [p.to_json() for p in PROFILES])
            self.assertFalse(again.auto_switch)
            self.assertEqual(again.profile(227435).name, "Żona")
        old = Profile.from_json({"id": "6F1B8B54-3C1E-4C4B-9E25-0B6C1E2A1F00", "name": "Żona", "antID": 227435,
                                 "powerMin": 100, "powerMax": 200, "icon": "heart.fill"})
        self.assertEqual((old.hr_min, old.hr_max), (100, 160))


class SessionTests(unittest.TestCase):
    def test_auto_paired_strap_transmitting_nothing_changes(self):
        fan, s = setup(LUKASZ.ant_id, {LUKASZ.ant_id: -55})
        r = run_session(fan, s, S.AUTO)
        self.assertEqual(r.outcome, S.UNCHANGED)
        self.assertEqual(r.profile, LUKASZ)
        self.assertEqual((r.power, r.hr), (S.ALREADY_SET, S.ALREADY_SET))
        self.assertEqual(fan.commands, [])
        self.assertEqual(fan.acks, [1, 2])
        self.assertEqual(fan.disconnects, 1)

    def test_auto_wife_transmitting_search_and_pair_like_the_app(self):
        fan, s = setup(LUKASZ.ant_id, {ZONA.ant_id: -45})
        r = run_session(fan, s, S.AUTO)
        self.assertEqual(r.outcome, S.SWITCHED)
        self.assertEqual((r.profile, r.paired_ant_id, r.paired_connected), (ZONA, ZONA.ant_id, True))
        self.assertEqual(r.found, {ZONA.ant_id: -45})
        self.assertEqual(next(b for b in fan.raw_written if b[3] != 0xFF), hx("55 a5 01 09 01 02 ff f2"))
        self.assertIn(hx("55 a5 05 07 02 00 6b 78 03 00 ff 0b"), fan.raw_written)
        self.assertEqual([c.cmd for c in fan.commands], [0x09, 0x07, 0x04, 0x03])
        self.assertEqual((r.power, r.hr), (S.APPLIED, S.APPLIED))
        fs = fan.fan_settings
        self.assertEqual((fs.power_min, fs.power_max, fs.hr_min, fs.hr_max), (100, 200, 120, 160))

    def test_auto_both_transmitting_lukasz_riding_keeps_him_without_search(self):
        fan, s = setup(LUKASZ.ant_id, {LUKASZ.ant_id: -70, ZONA.ant_id: -40})
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.paired_ant_id), (S.UNCHANGED, LUKASZ.ant_id))
        self.assertEqual(fan.commands, [])

    def test_auto_both_transmitting_wife_riding_keeps_her(self):
        fan, s = setup(ZONA.ant_id, {LUKASZ.ant_id: -40, ZONA.ant_id: -70})
        fan.settings = bytearray(hx("C8 77 64 04 14 64 00 A0 78 C8 00 64 00 14 28 3C 50 64"))
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.paired_ant_id, r.profile), (S.UNCHANGED, ZONA.ant_id, ZONA))
        self.assertEqual(fan.commands, [])

    def test_auto_paired_strap_dropped_out_wins_over_stronger(self):
        fan, s = setup(LUKASZ.ant_id, {LUKASZ.ant_id: -75, ZONA.ant_id: -40})
        fan.connected_on_connect = False
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.paired_ant_id, r.paired_connected), (S.UNCHANGED, LUKASZ.ant_id, True))
        self.assertEqual(fan.paired_id, LUKASZ.ant_id)

    def test_auto_connected_strap_without_profile_is_kept(self):
        fan, s = setup(123456, {123456: -60, ZONA.ant_id: -40})
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.paired_ant_id, r.profile), (S.UNCHANGED, 123456, None))
        self.assertEqual(fan.commands, [])

    def test_force_replaces_connected_strap(self):
        fan, s = setup(LUKASZ.ant_id, {LUKASZ.ant_id: -40, ZONA.ant_id: -70})
        r = run_session(fan, s, S.force(ZONA))
        self.assertEqual((r.outcome, fan.paired_id, r.paired_connected), (S.SWITCHED, ZONA.ant_id, True))
        self.assertEqual((r.power, r.hr), (S.APPLIED, S.APPLIED))

    def test_auto_no_strap_paired_stronger_wins(self):
        fan, s = setup(None, {LUKASZ.ant_id: -70, ZONA.ant_id: -50})
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.profile), (S.SWITCHED, ZONA))

    def test_auto_no_strap_transmitting_previous_restored(self):
        fan, s = setup(LUKASZ.ant_id, {})
        r = run_session(fan, s, S.AUTO)
        self.assertEqual(r.outcome, S.NO_STRAP_FOUND)
        self.assertEqual(fan.paired_id, LUKASZ.ant_id)
        self.assertEqual([c.cmd for c in fan.commands], [0x09, 0x07])
        self.assertEqual(r.power, S.NOT_NEEDED)

    def test_auto_unknown_strap_ignored(self):
        fan, s = setup(LUKASZ.ant_id, {123456: -40})
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, fan.paired_id), (S.NO_STRAP_FOUND, LUKASZ.ant_id))

    def test_force_strap_not_worn_is_not_a_fault(self):
        fan, s = setup(LUKASZ.ant_id, {})
        r = run_session(fan, s, S.force(ZONA))
        self.assertEqual(r.outcome, S.strap_not_transmitting(ZONA.ant_id))
        self.assertEqual((r.paired_ant_id, fan.paired_id), (LUKASZ.ant_id, LUKASZ.ant_id))
        self.assertFalse(any(c.cmd == 0x07 and P.ant_id(c.data[1:]) == ZONA.ant_id for c in fan.commands))

    def test_force_fan_rejects(self):
        fan, s = setup(LUKASZ.ant_id, {ZONA.ant_id: -50})
        fan.reject_pairing = True
        self.assertEqual(run_session(fan, s, S.force(ZONA)).outcome, S.pair_failed(ZONA.ant_id))

    def test_scan_lists_and_restores(self):
        fan, s = setup(LUKASZ.ant_id, {LUKASZ.ant_id: -50, ZONA.ant_id: -60, 99: -80})
        r = run_session(fan, s, S.SCAN)
        self.assertEqual(r.outcome, S.SCANNED)
        self.assertEqual(r.found, {LUKASZ.ant_id: -50, ZONA.ant_id: -60, 99: -80})
        self.assertEqual(fan.paired_id, LUKASZ.ant_id)

    def test_read(self):
        fan, s = setup(ZONA.ant_id, {ZONA.ant_id: -50})
        r = run_session(fan, s, S.READ)
        self.assertEqual((r.outcome, r.paired_ant_id, r.paired_connected, r.profile), (S.CHECKED, ZONA.ant_id, True, ZONA))
        self.assertEqual((r.power, r.hr), (S.DIFFERS, S.DIFFERS))
        self.assertEqual(fan.commands, [])
        fan2, s2 = setup(LUKASZ.ant_id)
        r2 = run_session(fan2, s2, S.READ)
        self.assertEqual((r2.paired_ant_id, r2.paired_connected, r2.power, r2.hr), (LUKASZ.ant_id, False, S.ALREADY_SET, S.ALREADY_SET))
        fan3, s3 = setup(None)
        self.assertIsNone(run_session(fan3, s3, S.READ).paired_ant_id)

    def test_fan_not_reachable(self):
        fan, s = setup()
        fan.reachable = False
        r = run_session(fan, s, S.AUTO)
        self.assertEqual(r.outcome, S.FAN_NOT_FOUND)
        self.assertEqual(fan.disconnects, 1)

    def test_fan_without_settings_leaves_ranges(self):
        fan, s = setup(LUKASZ.ant_id, {LUKASZ.ant_id: -50})
        fan.send_settings = False
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.power, r.hr), (S.UNCHANGED, S.UNKNOWN_FAN_STATE, S.UNKNOWN_FAN_STATE))
        self.assertEqual(fan.commands, [])

    def test_only_changed_hr_range_restored(self):
        fan, s = setup(LUKASZ.ant_id, {LUKASZ.ant_id: -50})
        fan.settings[7:9] = bytes([0x8C, 0x87])
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.power, r.hr), (S.UNCHANGED, S.ALREADY_SET, S.APPLIED))
        self.assertEqual([c.cmd for c in fan.commands], [0x03])

    def test_unconfirmed_range_reported_next_still_sent(self):
        fan, s = setup(LUKASZ.ant_id, {ZONA.ant_id: -50})
        fan.ignore_ranges = True
        r = run_session(fan, s, S.AUTO)
        self.assertEqual((r.outcome, r.power, r.hr), (S.SWITCHED, S.NO_CONFIRMATION, S.NO_CONFIRMATION))
        self.assertEqual([c.cmd for c in fan.commands], [0x09, 0x07, 0x04, 0x03])


def make_controller(fan_setup=None, auto_switch=True):
    scheduler = FakeScheduler()
    fan = FakeFan(scheduler)
    store = memory_store()
    store.auto_switch = auto_switch
    controller = SwitchController(store, scheduler, lambda: fan)
    controller.request_jitter = lambda: 0
    return controller, Triggers(store, controller), fan, scheduler


class ControllerTests(unittest.TestCase):
    def test_retries_until_strap_transmits(self):
        c, _, fan, s = make_controller()
        fan.paired_id = LUKASZ.ant_id
        c.run_auto("test", retry=True)
        s.advance(25)
        self.assertEqual(c.state, State("waitingToRetry", attempt=1, of=MAX_RETRIES))
        self.assertEqual(c.last_result.outcome, S.NO_STRAP_FOUND)
        fan.transmitting = {ZONA.ant_id: -50}
        s.advance(60)
        self.assertEqual(c.state, IDLE)
        self.assertEqual((c.last_result.outcome, c.last_result.profile), (S.SWITCHED, ZONA))
        n = fan.connects
        s.advance(300)
        self.assertEqual(fan.connects, n)

    def test_gives_up_and_ignores_requests_while_busy(self):
        c, _, fan, s = make_controller()
        fan.reachable = False
        c.run_auto("test", retry=True)
        c.run_auto("second")
        self.assertEqual(fan.connects, 1)
        self.assertFalse(c.scan(lambda r: None))
        s.advance(3600)
        self.assertEqual(fan.connects, MAX_RETRIES)
        self.assertEqual(c.state, IDLE)

    def test_wife_puts_strap_on_after_lukasz_took_his_off(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting = LUKASZ.ant_id, {ZONA.ant_id: -60}
        t.strap_event(("appeared", ZONA.ant_id), {ZONA.ant_id})
        self.assertEqual(fan.connects, 0)
        s.advance(60)
        self.assertEqual((c.last_result.outcome, fan.paired_id), (S.SWITCHED, ZONA.ant_id))

    def test_wife_puts_strap_on_while_lukasz_rides(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting = LUKASZ.ant_id, {LUKASZ.ant_id: -80, ZONA.ant_id: -50}
        t.strap_event(("appeared", ZONA.ant_id), {LUKASZ.ant_id, ZONA.ant_id})
        s.advance(60)
        self.assertEqual((c.last_result.outcome, fan.paired_id), (S.UNCHANGED, LUKASZ.ant_id))
        self.assertEqual(fan.commands, [])

    def test_lukasz_takes_off_while_wife_wears(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting = LUKASZ.ant_id, {ZONA.ant_id: -50}
        t.strap_event(("disappeared", LUKASZ.ant_id), {ZONA.ant_id})
        s.advance(60)
        self.assertEqual((c.last_result.outcome, fan.paired_id), (S.SWITCHED, ZONA.ant_id))

    def test_last_strap_off_unknown_strap_and_auto_off_do_nothing(self):
        c, t, fan, s = make_controller()
        t.strap_event(("disappeared", LUKASZ.ant_id), set())
        t.strap_event(("appeared", 999), {999})
        s.advance(60)
        self.assertEqual(fan.connects, 0)
        c2, t2, fan2, s2 = make_controller(auto_switch=False)
        t2.strap_event(("appeared", LUKASZ.ant_id), {LUKASZ.ant_id})
        s2.advance(60)
        self.assertEqual(fan2.connects, 0)

    def test_fan_turned_on_with_strap_worn_switches(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting = LUKASZ.ant_id, {ZONA.ant_id: -50}
        t.fan_turned_on({ZONA.ant_id})
        s.advance(60)
        self.assertEqual((c.last_result.outcome, fan.paired_id), (S.SWITCHED, ZONA.ant_id))

    def test_fan_turned_on_without_strap_only_reads(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting = ZONA.ant_id, {LUKASZ.ant_id: -50}
        t.fan_turned_on(set())
        t.fan_turned_on({999})
        s.advance(60)
        self.assertEqual(fan.connects, 1)
        self.assertEqual(fan.commands, [])
        self.assertEqual((c.last_result.outcome, c.last_result.paired_ant_id), (S.CHECKED, ZONA.ant_id))

    def test_read_merged_with_strap_event_becomes_one_switch(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting = LUKASZ.ant_id, {ZONA.ant_id: -50}
        c.request_read("fan turned on")
        t.strap_event(("appeared", ZONA.ant_id), {ZONA.ant_id})
        s.advance(60)
        self.assertEqual((fan.connects, c.last_result.outcome), (1, S.SWITCHED))

    def test_read_requested_during_a_session_is_dropped(self):
        c, _, fan, s = make_controller()
        fan.paired_id, fan.transmitting = LUKASZ.ant_id, {LUKASZ.ant_id: -50}
        c.run_auto("web")
        c.request_read("fan turned on")
        s.advance(120)
        self.assertEqual((fan.connects, c.last_result.outcome), (1, S.UNCHANGED))

    def test_failed_read_keeps_last_known_rider(self):
        c, _, fan, s = make_controller()
        fan.paired_id = ZONA.ant_id
        c.request_read("x")
        s.advance(60)
        fan.reachable = False
        c.request_read("x")
        s.advance(60)
        self.assertEqual((c.last_result.outcome, c.last_result.paired_ant_id), (S.CHECKED, ZONA.ant_id))
        self.assertEqual(c.state, IDLE)

    def test_other_device_holds_fan_then_event_check_retries(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting, fan.reachable = LUKASZ.ant_id, {ZONA.ant_id: -50}, False
        t.strap_event(("disappeared", LUKASZ.ant_id), {ZONA.ant_id})
        s.advance(REQUEST_DELAY + S.SessionTiming.connect + 1)
        self.assertEqual(c.state, State("waitingToRetry", attempt=1, of=FAN_RETRIES))
        fan.reachable, fan.paired_id = True, ZONA.ant_id
        s.advance(120)
        self.assertEqual((c.state, c.last_result.outcome), (IDLE, S.UNCHANGED))
        self.assertFalse(any(cmd.cmd in (0x09, 0x07) for cmd in fan.commands))

    def test_event_check_gives_up_when_fan_stays_away(self):
        c, t, fan, s = make_controller()
        fan.reachable = False
        t.strap_event(("disappeared", LUKASZ.ant_id), {ZONA.ant_id})
        s.advance(600)
        self.assertEqual((fan.connects, c.state), (FAN_RETRIES, IDLE))

    def test_requests_during_session_run_after_it_merged(self):
        c, t, fan, s = make_controller()
        fan.paired_id, fan.transmitting = LUKASZ.ant_id, {ZONA.ant_id: -50}
        c.run_auto("menu")
        s.advance(2)
        t.strap_event(("appeared", ZONA.ant_id), {ZONA.ant_id})
        t.strap_event(("disappeared", LUKASZ.ant_id), {ZONA.ant_id})
        s.advance(120)
        self.assertEqual(fan.connects, 2)
        self.assertEqual((c.state, fan.paired_id), (IDLE, ZONA.ant_id))


class PresenceTests(unittest.TestCase):
    def test_ant_id_from_garmin_names(self):
        self.assertEqual(ant_id_from_name("HRM200:204518"), 204518)
        self.assertEqual(ant_id_from_name("HRMPro+:227435"), 227435)
        self.assertEqual(ant_id_from_name("HRM-Dual:12345"), 12345)
        for bad in ["Polar H10 A1B2C3D4", "HRM:12a45", "HRM:", None, "fenix 5"]:
            self.assertIsNone(ant_id_from_name(bad))

    def test_strap_presence(self):
        p = StrapPresence()
        self.assertEqual(p.seen(204518, -80, 0), [("appeared", 204518)])
        self.assertEqual(p.seen(204518, -78, 10), [])
        self.assertEqual(p.tick(65), [])
        self.assertEqual(p.tick(71), [("disappeared", 204518)])
        p.seen(1, -80, 100)
        p.shift(40)                      # paused 40 s while talking to the fan
        self.assertEqual(p.tick(195), [])
        self.assertEqual(p.reset(), [("disappeared", 1)])

    def test_fan_presence(self):
        f = FanPresence()
        self.assertFalse(f.is_on(0))
        self.assertTrue(f.seen(0))
        self.assertFalse(f.seen(1))
        self.assertFalse(f.seen(45))
        self.assertTrue(f.is_on(70))
        self.assertFalse(f.is_on(80))
        f.connected(150)
        self.assertTrue(f.is_on(170))
        self.assertTrue(f.seen(400))
        f.reset()
        self.assertTrue(f.seen(401))


if __name__ == "__main__":
    unittest.main()
