import unittest

from stabletime.clock import ClockState, CounterStamp, NtsObservation, Unavailable


class ClockTests(unittest.TestCase):
    def observations(self, operators=("cloudflare", "netnod")):
        stamp = CounterStamp(10_000_000, 10_000_000, "11111111-1111-1111-1111-111111111111")
        return stamp, tuple(NtsObservation(op, stamp, 1_800_000_000_000_000_000 + i*5_000_000,
                                          1_800_000_000_010_000_000 + i*5_000_000)
                            for i, op in enumerate(operators))

    def test_two_independent_authenticated_intervals_publish_conservative_contract(self):
        clock = ClockState()
        stamp = CounterStamp(10_000_000, 10_000_000, "11111111-1111-1111-1111-111111111111")
        clock.update((
            NtsObservation("cloudflare", stamp, 1_800_000_000_000_000_000, 1_800_000_000_010_000_000),
            NtsObservation("netnod", stamp, 1_800_000_000_005_000_000, 1_800_000_000_015_000_000),
        ))
        result = clock.response(stamp)
        self.assertEqual(result["contract_version"], "2.0")
        self.assertEqual(result["authentication"], "NTS-verified")
        self.assertEqual(result["operators"], ["cloudflare", "netnod"])
        self.assertEqual(result["estimate"]["earliest_utc"], "2027-01-15T08:00:00.000000000Z")
        self.assertEqual(result["estimate"]["latest_utc"], "2027-01-15T08:00:00.015000000Z")
        self.assertEqual(result["estimate"]["maximum_error_ns"], "7500000")

    def test_later_measurement_projects_outward_without_a_guest_wall_clock(self):
        stamp, observations = self.observations()
        clock = ClockState()
        clock.update(observations)
        later = CounterStamp(stamp.counter + stamp.frequency, stamp.frequency, stamp.boot_id)
        result = clock.response(later)
        self.assertEqual(result["estimate"]["earliest_utc"], "2027-01-15T08:00:00.995024875Z")
        self.assertEqual(result["estimate"]["latest_utc"], "2027-01-15T08:00:01.020025126Z")
        self.assertEqual(result["acquisition_age_ns"], "1005025126")

    def test_two_labels_for_one_operator_are_not_an_independent_quorum(self):
        stamp, observations = self.observations(("cloudflare", "cloudflare"))
        clock = ClockState()
        with self.assertRaises(Unavailable):
            clock.update(observations)
            clock.response(stamp)

    def test_finite_holdover_expires_and_does_not_return_old_evidence(self):
        stamp, observations = self.observations()
        clock = ClockState()
        clock.update(observations)
        middle = CounterStamp(stamp.counter + 40*stamp.frequency, stamp.frequency, stamp.boot_id)
        self.assertEqual(clock.response(middle)["status"], "qualified_holdover")
        expired = CounterStamp(stamp.counter + 300*stamp.frequency, stamp.frequency, stamp.boot_id)
        with self.assertRaisesRegex(Unavailable, "EVIDENCE_EXPIRED"):
            clock.response(expired)
        with self.assertRaisesRegex(Unavailable, "NO_QUORUM"):
            clock.response(stamp)

    def test_regression_or_changed_boot_clears_the_old_epoch(self):
        for changed in (CounterStamp(9_000_000, 10_000_000, "11111111-1111-1111-1111-111111111111"),
                        CounterStamp(10_000_000, 10_000_000, "22222222-2222-2222-2222-222222222222")):
            with self.subTest(changed=changed):
                stamp, observations = self.observations()
                clock = ClockState()
                clock.update(observations)
                old_epoch = clock.response(stamp)["epoch"]
                with self.assertRaises(Unavailable):
                    clock.response(changed)
                clock.update(observations)
                self.assertNotEqual(clock.response(stamp)["epoch"], old_epoch)

    def test_disjoint_source_intervals_refuse_instead_of_averaging_a_false_quorum(self):
        stamp, observations = self.observations()
        clock = ClockState()
        with self.assertRaisesRegex(Unavailable, "SOURCE_INTERVAL_CONTRADICTION"):
            clock.update((observations[0], NtsObservation("netnod", stamp, 1_800_000_001_000_000_000,
                                                         1_800_000_001_010_000_000)))
            clock.response(stamp)

    def test_contradictory_acquisition_never_heals_by_waiting_before_first_read(self):
        stamp, _ = self.observations()
        clock = ClockState()
        with self.assertRaisesRegex(Unavailable, "SOURCE_INTERVAL_CONTRADICTION"):
            clock.update((NtsObservation("cloudflare", stamp, 1_800_000_000_000_000_000,
                                        1_800_000_000_001_000_000),
                          NtsObservation("netnod", stamp, 1_800_000_000_100_000_000,
                                         1_800_000_000_101_000_000)))
        later = CounterStamp(210_000_000, stamp.frequency, stamp.boot_id)
        with self.assertRaisesRegex(Unavailable, "NO_QUORUM"):
            clock.response(later)

    def test_holdover_compares_interrupt_time_to_the_observation_not_process_uptime(self):
        stamp = CounterStamp(10_000_000, 10_000_000, "11111111-1111-1111-1111-111111111111",
                             5_000_000_000, 5_000_000_000)
        clock = ClockState()
        clock.update(tuple(NtsObservation(op, stamp, 1_800_000_000_000_000_000,
                                           1_800_000_000_010_000_000) for op in ("cloudflare", "netnod")))
        after = CounterStamp(20_000_000, stamp.frequency, stamp.boot_id,
                             7_205_000_000_000, 7_205_000_000_000)
        with self.assertRaisesRegex(Unavailable, "COUNTER_SLEEP_OR_RATE_MISMATCH"):
            clock.response(after)
        with self.assertRaisesRegex(Unavailable, "NO_QUORUM"):
            clock.response(stamp)


if __name__ == "__main__":
    unittest.main()
