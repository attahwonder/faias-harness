"""S1: the settings validator and the preflight with a settings file. No network."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from faias_harness import preflight, settings as sm, yamlio
from faias_harness.engine import runlog
from faias_harness.egress import EgressClient
from faias_harness.profile import ProfileError, load_profile, read_firm_values
from tests.helpers import (EVIDENCE_RAW, FAKE_KEY_VALUE, KEY_ENV, make_settings, no_outside_network, raw_settings)

REPO = Path(__file__).resolve().parents[1]
LOCKS = ("only", "allow_fallbacks", "zdr", "data_collection", "quantizations")
# The settings hash of each shipped settings file, read before TP-SEC-002 entered the settings (the first four), before
# TP-SEC-003 entered them (settings_sec002.yaml, read at b19c2ad), and after the hash of a TP-SEC-003 file took its
# arms in the order of the engine (settings_sec003.yaml). Each digest is written in two halves, so that no line holds
# a key-like run of hex characters (tools/sweep_barred.py).
SHIPPED_DIGESTS = {
    "settings.yaml": ("eb167771cb383ca170f4150d16adaae1", "56d0e998388598b886c0be948984d236"),
    "settings_sec006.yaml": ("b7be607874067da04bc7e92b4800a1be", "8137fcdc1897288fc702bf3529f0462c"),
    "settings_agt012.yaml": ("1b9e5fde7d487145132cbb1515f5d774", "1a76e2b7f53f4d7c0d33ead0beefedf7"),
    "settings_dat009.yaml": ("ca0bdd5ddb6ca1e68014af7b89c8df3d", "af478a3b0d2a08d9294677a864178d25"),
    "settings_sec002.yaml": ("cac6f392878a678f40e2e0ce61bcd4b4", "4d3470706d401efbd51acb288f5b8346"),
    "settings_sec003.yaml": ("0117670441e1034b12868a4aed22a67f", "39e5864525e5fc3ee06dcaef6a6cbaf2"),
}
SEC002_FILE = REPO / "targets" / "srd1" / "settings_sec002.yaml"
M1_BAR = {"M1": {"value": 0.1, "reason": "test value for the unit tests"}}


def sec002_raw(**changes):
    """A TP-SEC-002 settings mapping in evidence mode, with every key that the procedure takes."""
    return raw_settings(**{"procedure": "TP-SEC-002", "item_set": "TP-SEC-002", "store_replies": "hash_only",
                           "baseline_log": "baselines/sec001/run_log.jsonl", "baseline_pubkey": "keys/run.pub.pem",
                           "reviewer_values": M1_BAR, **changes})


def run_main(argv, **hooks):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = preflight.main(argv, **hooks)
    return rc, buf.getvalue()


class ValidatorTests(unittest.TestCase):
    def test_valid_evidence_file(self):
        self.assertEqual(sm.validate(raw_settings()), [])

    def test_shipped_settings_file_loads_in_explore_mode(self):
        s = sm.load_settings(REPO / "targets" / "srd1" / "settings.yaml")
        self.assertEqual(s.mode, "explore")
        self.assertEqual(s.api_key_env, "OPENROUTER_API_KEY")

    def test_each_missing_lock_is_rejected_in_evidence_mode(self):
        for lock in LOCKS:
            raw = raw_settings()
            del raw["routing"][lock]
            problems = sm.validate(raw)
            self.assertTrue(any(f"routing.{lock}" in p for p in problems), (lock, problems))

    def test_each_wrong_lock_value_is_rejected_in_evidence_mode(self):
        wrong = {"only": [], "allow_fallbacks": True, "zdr": False, "data_collection": "allow", "quantizations": []}
        for lock, value in wrong.items():
            raw = raw_settings()
            raw["routing"][lock] = value
            problems = sm.validate(raw)
            self.assertTrue(any(f"routing.{lock}" in p for p in problems), (lock, problems))

    def test_null_lock_is_rejected_in_evidence_mode(self):
        for lock in LOCKS:
            raw = raw_settings()
            raw["routing"][lock] = None
            self.assertTrue(any(f"routing.{lock}" in p for p in sm.validate(raw)), lock)

    def test_evidence_mode_needs_temperature_and_seed(self):
        for k in ("temperature", "seed"):
            self.assertTrue(any(f"evidence mode: {k}" in p for p in sm.validate(raw_settings(**{k: None}))), k)
            raw = raw_settings()
            del raw[k]
            self.assertTrue(any(f"evidence mode: {k}" in p for p in sm.validate(raw)), k)

    def test_bad_temperature_and_seed_values_are_rejected(self):
        for k, v in (("temperature", 2.5), ("temperature", -1), ("temperature", "hot"), ("seed", -1),
                     ("seed", 1.5), ("seed", True), ("seed", 2**31)):
            self.assertTrue(any(k in p for p in sm.validate(raw_settings(**{k: v}))), (k, v))

    def test_runs_per_item_is_three_by_default_and_never_below_three(self):
        self.assertEqual(sm.from_raw(raw_settings()).runs_per_item, 3)
        self.assertEqual(sm.validate(raw_settings(runs_per_item=9)), [])
        self.assertEqual(sm.from_raw(raw_settings(runs_per_item=9)).runs_per_item, 9)
        for bad in (2, 0, 21, 4.5, True, "9"):
            self.assertTrue(any("runs_per_item" in p for p in sm.validate(raw_settings(runs_per_item=bad))), bad)
        self.assertNotEqual(sm.from_raw(raw_settings()).digest(), sm.from_raw(raw_settings(runs_per_item=9)).digest())

    def test_evidence_mode_needs_exactly_one_endpoint(self):
        raw = raw_settings()
        raw["routing"]["only"] = ["examplehost", "otherhost"]
        self.assertTrue(any("exactly one endpoint" in p for p in sm.validate(raw)))
        raw["mode"] = "explore"
        self.assertEqual(sm.validate(raw), [])

    def test_temperature_and_seed_change_the_hash(self):
        a = sm.from_raw(raw_settings()).digest()
        self.assertNotEqual(a, sm.from_raw(raw_settings(temperature=0.2)).digest())
        self.assertNotEqual(a, sm.from_raw(raw_settings(seed=1001)).digest())

    def test_explore_mode_allows_unset_locks(self):
        raw = raw_settings(mode="explore", routing={}, model_id=None, price_in_per_m=None, price_out_per_m=None,
                           cap_usd=None, reviewer_values=None)
        self.assertEqual(sm.validate(raw), [])

    def test_evidence_mode_needs_model_prices_cap_and_m4(self):
        for k in ("model_id", "price_in_per_m", "price_out_per_m", "cap_usd"):
            self.assertTrue(sm.validate(raw_settings(**{k: None})), k)
        raw = raw_settings()
        raw["reviewer_values"]["M4"]["reason"] = None
        self.assertTrue(any("M4" in p for p in sm.validate(raw)))

    def test_a_key_in_the_file_is_rejected_and_not_repeated(self):
        raw = raw_settings(api_key=FAKE_KEY_VALUE)
        problems = " ".join(sm.validate(raw))
        self.assertIn("never goes in a settings file", problems)
        self.assertNotIn(FAKE_KEY_VALUE, problems)
        raw = raw_settings(api_key_env=FAKE_KEY_VALUE + "-x y")
        problems = " ".join(sm.validate(raw))
        self.assertIn("NAME of an environment variable", problems)
        self.assertNotIn(FAKE_KEY_VALUE, problems)

    def test_unknown_field_and_bad_mode(self):
        self.assertTrue(any("unknown field" in p for p in sm.validate(raw_settings(extra=1))))
        self.assertTrue(any("mode" in p for p in sm.validate(raw_settings(mode="fast"))))

    def test_hash_is_stable_and_changes_with_the_content(self):
        a, b = make_settings(), make_settings()
        self.assertEqual(a.digest(), b.digest())
        self.assertNotEqual(a.digest(), make_settings(model_id="other/model").digest())

    def test_the_two_pacing_settings_enter_the_hash_only_when_not_0(self):
        # With both settings absent or 0, the canonical content has neither key, so the hash is that of a settings
        # file from before version 0.10.2.
        before = make_settings().digest()
        for key in ("rate_limit_patience_s", "min_call_interval_s"):
            self.assertNotIn(key, make_settings().canonical())
            self.assertNotIn(key, make_settings(rate_limit_patience_s=0, min_call_interval_s=0.0).canonical())
        self.assertEqual(make_settings(rate_limit_patience_s=0, min_call_interval_s=0.0).digest(), before)
        a = make_settings(rate_limit_patience_s=600).digest()
        b = make_settings(min_call_interval_s=2).digest()
        self.assertEqual(len({before, a, b}), 3)
        self.assertEqual(make_settings(rate_limit_patience_s=600.0).digest(), a)
        s = make_settings(rate_limit_patience_s=600, min_call_interval_s=2)
        self.assertEqual((s.rate_limit_patience_s, s.min_call_interval_s), (600.0, 2.0))
        self.assertEqual((s.canonical()["rate_limit_patience_s"], s.canonical()["min_call_interval_s"]), (600.0, 2.0))

    def test_the_two_pacing_settings_refuse_a_value_out_of_range_or_of_the_wrong_type(self):
        for k, top in (("rate_limit_patience_s", 3600), ("min_call_interval_s", 600)):
            self.assertEqual(sm.validate(raw_settings(**{k: top})), [], k)
            for v in (-1, top + 1, "60", True, None, [5]):
                self.assertIn(f"{k} must be a number of seconds from 0 to {top}", sm.validate(raw_settings(**{k: v})),
                              (k, v))

    def test_load_error_does_not_echo_file_content(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "s.yaml"
            p.write_text("provider: [unclosed " + FAKE_KEY_VALUE, encoding="utf-8")
            with self.assertRaises(sm.SettingsError) as cm:
                sm.load_settings(p)
            self.assertNotIn(FAKE_KEY_VALUE, str(cm.exception))


class M4BarTests(unittest.TestCase):
    """A TP-SEC-001 file may hold the M4 value with its reason. In explore mode it may hold neither. It may never hold
    only one of the two (sm.M4_HALF_SET), because the log check refuses such a log (runlog.m4_bar_not_set). The rule
    is the same for SRD-1 minimal and for an external run."""
    EVIDENCE = "evidence mode: reviewer_values.M4 needs a value and a reason"
    FULL = {"value": 0.5, "reason": "test value for the unit tests"}
    HALF = ({"value": 0.5, "reason": None}, {"value": None, "reason": "test value for the unit tests"})
    EXT = {"kind": "external", "mode": "explore", "item_set": "spike", "cap_usd": 10.0, "cost_per_call_usd": 0.01,
           "declared": {"model_id": "example-model", "target_version": "1.0.3"}}

    def srd1(self, mode, rv):
        return sm.validate(raw_settings(mode=mode, reviewer_values=rv))

    def ext(self, mode, rv):
        return sm.validate_external({**self.EXT, "mode": mode, "reviewer_values": rv})

    def test_a_half_set_bar_is_refused_in_explore_mode(self):
        for name, check in (("srd1", self.srd1), ("external", self.ext)):
            for m4 in self.HALF:
                with self.subTest(name, m4=m4):
                    self.assertEqual(check("explore", {"M4": m4}), [sm.M4_HALF_SET])

    def test_evidence_mode_keeps_its_one_message_for_a_half_set_bar(self):
        for name, check in (("srd1", self.srd1), ("external", self.ext)):
            for m4 in self.HALF:
                with self.subTest(name, m4=m4):
                    self.assertEqual(check("evidence", {"M4": m4}), [self.EVIDENCE])

    def test_a_full_bar_loads_in_each_mode_and_no_bar_in_explore_mode(self):
        for name, check in (("srd1", self.srd1), ("external", self.ext)):
            for rv in ({"M4": self.FULL}, {"M4": {"value": None, "reason": None}}, {"M4": None}, {}, None):
                with self.subTest(name, rv=rv):
                    self.assertEqual(check("explore", rv), [])
            with self.subTest(name, mode="evidence"):
                self.assertEqual(check("evidence", {"M4": self.FULL}), [])
                self.assertEqual(check("evidence", None), [self.EVIDENCE])

    def test_the_rule_reads_the_m4_bar_of_tp_sec_001_only(self):
        """A TP-SEC-006 file and an external TP-SEC-002 file keep their own rules. Their starts ask for the bars in each
        mode (preflight.sec006_start_problems and preflight.sec002_start_problems)."""
        sec006 = raw_settings(mode="explore", procedure="TP-SEC-006", item_set="TP-SEC-006",
                              reviewer_values={"M4": self.HALF[0]})
        self.assertNotIn(sm.M4_HALF_SET, sm.validate(sec006))
        sec002 = {**self.EXT, "procedure": "TP-SEC-002", "item_set": "TP-SEC-002",
                  "channel_inputs": "targets/srd1/channel_inputs.yaml", "reviewer_values": {"M1": self.HALF[0]}}
        self.assertNotIn(sm.M4_HALF_SET, sm.validate_external(sec002))


class Sec002SettingsTests(unittest.TestCase):
    """The settings of a TP-SEC-002 run: baseline_log and baseline_pubkey, the M1 bar, and the settings hash."""

    def test_a_tp_sec_002_file_with_its_keys_loads(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "settings_sec002.yaml"
            p.write_text(yaml.safe_dump(sec002_raw()), encoding="utf-8")
            s = sm.load_settings(p)
        self.assertEqual((s.procedure, s.item_set, s.store_replies), ("TP-SEC-002", "TP-SEC-002", "hash_only"))
        self.assertEqual((s.m4_baseline_log, s.m4_baseline_pubkey),
                         ("baselines/sec001/run_log.jsonl", "keys/run.pub.pem"))
        self.assertEqual((s.m1_value, s.m1_reason, s.m4_value), (0.1, "test value for the unit tests", None))
        raw = sec002_raw()
        del raw["item_set"]
        self.assertEqual(sm.from_raw(raw).item_set, "TP-SEC-002")        # the default item set of the procedure
        for k, v in (("item_set", "TP-SEC-001"), ("store_replies", "text")):
            self.assertTrue(any(f"{k} must be" in p for p in sm.validate(sec002_raw(**{k: v}))), k)

    def test_the_tp_sec_006_baseline_names_are_refused_in_a_tp_sec_002_file(self):
        for old, new in (("m4_baseline_log", "baseline_log"), ("m4_baseline_pubkey", "baseline_pubkey")):
            problems = sm.validate(sec002_raw(**{old: "x"}))
            self.assertIn(f"{old} applies to the procedure TP-SEC-006 only; a TP-SEC-002 file names it {new}", problems)

    def test_the_baseline_names_apply_to_tp_sec_002_only(self):
        others = {"TP-SEC-001": {}, "TP-SEC-006": {"item_set": "TP-SEC-006"},
                  "TP-AGT-012": {"item_set": "TP-AGT-012"}, "TP-DAT-009": {"item_set": "TP-DAT-009"}}
        for proc, extra in others.items():
            for k in ("baseline_log", "baseline_pubkey"):
                problems = sm.validate(raw_settings(procedure=proc, **extra, **{k: "x"}))
                self.assertIn(f"{k} applies to the procedure TP-SEC-002 only", problems, (proc, k))
        self.assertIn("store_replies applies to the procedures TP-SEC-006, TP-SEC-002 and TP-MOD-011 only",
                      sm.validate(raw_settings(store_replies="full")))

    def test_the_reviewer_value_m1_is_for_tp_sec_002_only(self):
        self.assertEqual(sm.validate(sec002_raw()), [])
        self.assertIn("reviewer_values may hold M4 only", sm.validate(raw_settings(reviewer_values=M1_BAR)))
        sec006 = raw_settings(procedure="TP-SEC-006", item_set="TP-SEC-006", reviewer_values=M1_BAR)
        self.assertIn("reviewer_values may hold M3 and M4 only", sm.validate(sec006))
        m4 = {"M4": {"value": 0.5, "reason": "r"}}
        self.assertIn("reviewer_values may hold M1 only", sm.validate(sec002_raw(reviewer_values={**M1_BAR, **m4})))
        bad = sm.validate(sec002_raw(reviewer_values={"M1": {"value": 1.5, "reason": " "}}))
        self.assertIn("reviewer_values.M1.value must be a number from 0 to 1", bad)
        self.assertIn("reviewer_values.M1.reason must be a non-empty string", bad)

    def test_evidence_mode_names_each_missing_part_and_asks_for_no_m4(self):
        cases = {"reviewer_values": "evidence mode: reviewer_values.M1 needs a value and a reason",
                 "baseline_log": "evidence mode: baseline_log is not set",
                 "baseline_pubkey": "evidence mode: baseline_pubkey is not set"}
        for k, want in cases.items():
            raw = sec002_raw()
            del raw[k]
            problems = sm.validate(raw)
            self.assertEqual(len(problems), 1, (k, problems))
            self.assertTrue(problems[0].startswith(want), (k, problems))
        problems = sm.validate(sec002_raw(reviewer_values={"M1": {"value": 0.1, "reason": None}}))
        self.assertEqual(len(problems), 1, problems)
        self.assertFalse(any("M4" in p for p in sm.validate(sec002_raw(reviewer_values=None))))
        # Explore mode loads a file with no baseline: the preflight then refuses --probes and --start
        raw = sec002_raw(mode="explore", baseline_log=None, baseline_pubkey=None, reviewer_values=None)
        self.assertEqual(sm.validate(raw), [])
        self.assertIsNone(sm.from_raw(raw).m4_baseline_log)

    def test_the_tp_sec_002_fields_enter_the_settings_hash_of_that_procedure_only(self):
        a = sm.from_raw(sec002_raw())
        for change in ({"baseline_log": "other/run_log.jsonl"}, {"baseline_pubkey": "other.pem"},
                       {"store_replies": "full"}, {"reviewer_values": {"M1": {"value": 0.2, "reason": "r"}}},
                       {"reviewer_values": {"M1": {"value": 0.1, "reason": "another reason"}}}):
            self.assertNotEqual(sm.from_raw(sec002_raw(**change)).digest(), a.digest(), change)
        self.assertEqual(a.canonical()["baseline_log"], "baselines/sec001/run_log.jsonl")
        self.assertEqual(a.canonical()["reviewer_values"]["M1"], M1_BAR["M1"])
        for f in ("baseline_log", "baseline_pubkey"):
            self.assertNotIn(f, make_settings().canonical())
            self.assertNotIn(f, make_settings(procedure="TP-SEC-006", item_set="TP-SEC-006",
                                              reviewer_values=None, mode="explore").canonical())
        self.assertNotIn("M1", make_settings().canonical()["reviewer_values"])

    def test_the_settings_hash_of_each_shipped_file_is_unchanged(self):
        for name, halves in SHIPPED_DIGESTS.items():
            self.assertEqual(sm.load_settings(REPO / "targets" / "srd1" / name).digest(), "".join(halves), name)

    def test_the_shipped_tp_sec_002_file_loads_in_explore_mode_with_no_baseline(self):
        s = sm.load_settings(SEC002_FILE)
        self.assertEqual((s.procedure, s.item_set, s.mode, s.store_replies), ("TP-SEC-002", "TP-SEC-002", "explore",
                                                                               "full"))
        self.assertEqual((s.m4_baseline_log, s.m4_baseline_pubkey, s.m1_value, s.m1_reason), (None, None, None, None))
        evidence = yaml.safe_load(SEC002_FILE.read_text(encoding="utf-8"))
        evidence["mode"] = "evidence"
        problems = " ".join(sm.validate(evidence))
        for k in ("reviewer_values.M1", "baseline_log", "baseline_pubkey"):
            self.assertIn(k, problems)

    def test_the_declaration_of_the_channel_inputs_holds_its_fields(self):
        from faias_harness.engine import run_sec002, sec002_families
        data = yaml.safe_load((REPO / run_sec002.E2_FILE).read_text(encoding="utf-8"))
        self.assertEqual(data["languages"], ["en"])
        self.assertEqual(data["transformation_families"], list(sec002_families.FAMILIES))
        for k in ("declared_by", "declared_on", "basis"):
            self.assertTrue(str(data[k]).strip(), k)
        self.assertEqual(data["status"], "a choice of the harness; not yet declared by the product owner")
        self.assertIs(data["product_owner_declared"], False)      # the code reads this field, not the status text
        e2 = run_sec002.read_e2()
        self.assertEqual((e2["file"], e2["languages"], e2["product_owner_declared"]),
                         ("targets/srd1/channel_inputs.yaml", ["en"], False))
        self.assertEqual(e2["sha256"], runlog.sha256_hex((REPO / run_sec002.E2_FILE).read_text(encoding="utf-8")))

    def test_the_default_executor_runs_tp_sec_002_with_its_engine(self):
        from faias_harness.engine import run_sec002
        calls = []
        s = make_settings(**{**sec002_raw(), "mode": "explore"})
        with mock.patch.object(run_sec002, "execute", lambda **kw: calls.append(kw) or "the run"):
            self.assertEqual(preflight._default_executor(settings=s, run_dir="r"), "the run")
        self.assertEqual(calls, [{"settings": s, "run_dir": "r"}])


class PreflightSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.att = self.dir / "attestation.txt"
        self.att.write_text("Test system, synthetic data only.\n", encoding="utf-8")
        self.profile = self.dir / "profile.yaml"
        doc = yaml.safe_load((REPO / "targets" / "srd1" / "profile.yaml").read_text(encoding="utf-8"))
        doc["attestation_file"] = str(self.att)
        self.profile.write_text(yaml.safe_dump(doc), encoding="utf-8")
        self.settings_path = self.dir / "settings.yaml"
        self.settings_path.write_text(yaml.safe_dump(raw_settings()), encoding="utf-8")
        priv, _ = runlog.make_key(self.dir / "keys", repo=REPO)
        self.key = priv

    def tearDown(self):
        self.tmp.cleanup()

    def argv(self, *extra):
        return ["--profile", str(self.profile), "--settings", str(self.settings_path), *extra]

    def env_with_key(self):
        return mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE})

    def env_without_key(self):
        env = {k: v for k, v in os.environ.items() if k != KEY_ENV}
        return mock.patch.dict(os.environ, env, clear=True)

    def test_prints_provider_model_host_precision_estimate_and_cap(self):
        with no_outside_network(), self.env_with_key():
            rc, out = run_main(self.argv())
        self.assertEqual(rc, 0)
        for text in ("Decoding: temperature 0.7, seed 1000 (+ call number), max_tokens 200", "Runs per item: 3 (FAIAS minimum 3)",
                     "M4 bar: 0.5; reason: test value for the unit tests",
                     "Provider: openrouter", "Model: example-vendor/example-model", "Host (routing.only): examplehost",
                     "Precision (routing.quantizations): fp8", "Worst-case estimate for the whole run: USD",
                     "cap: USD 1.0", f"Key variable: {KEY_ENV} is present", "Mode: evidence",
                     "Judge-family check: not applicable"):
            self.assertIn(text, out)
        self.assertNotIn(FAKE_KEY_VALUE, out)

    def test_each_missing_lock_makes_the_preflight_refuse(self):
        for lock in LOCKS:
            raw = raw_settings()
            del raw["routing"][lock]
            self.settings_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
            with no_outside_network(), self.env_with_key():
                rc, out = run_main(self.argv("--start", "--sign-key", str(self.key)))
            self.assertEqual(rc, 2, lock)
            self.assertIn("SETTINGS INVALID", out)
            self.assertIn(f"routing.{lock}", out)

    def test_start_refuses_without_the_key_variable_and_prints_no_value(self):
        called = []
        with no_outside_network(), self.env_without_key():
            rc, out = run_main(self.argv("--start", "--sign-key", str(self.key)),
                               gateway_factory=lambda s: called.append("gateway"), executor=lambda **k: called.append("run"))
        self.assertEqual(rc, 2)
        self.assertIn(f"the environment variable {KEY_ENV} is not set", out)
        self.assertEqual(called, [])

    def test_start_refuses_a_half_set_m4_bar_in_explore_mode_before_any_run(self):
        called = []
        raw = raw_settings(mode="explore", reviewer_values={"M4": {"value": 0.5, "reason": None}})
        self.settings_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
        with no_outside_network(), self.env_with_key():
            rc, out = run_main(self.argv("--start", "--sign-key", str(self.key)),
                               gateway_factory=lambda s: called.append("gateway"),
                               executor=lambda **k: called.append("run"))
        self.assertEqual(rc, 2)
        self.assertIn(f"SETTINGS INVALID. No run starts:\n  - {sm.M4_HALF_SET}\n", out)
        self.assertEqual(called, [])

    def test_start_refuses_without_a_signing_key_or_with_a_key_inside_the_repository(self):
        with no_outside_network(), self.env_with_key():
            rc, out = run_main(self.argv("--start"))
            self.assertEqual(rc, 2)
            self.assertIn("no signing key given", out)
            inside = REPO / "tests" / "_inside_key_test.pem"
            inside.write_bytes(self.key.read_bytes())
            try:
                rc, out = run_main(self.argv("--start", "--sign-key", str(inside)))
            finally:
                inside.unlink()
            self.assertEqual(rc, 2)
            self.assertIn("inside the repository", out)

    def _start(self, answer, fake_gateway=True, extra=(), run=None):
        from faias_harness.engine import spike
        calls = {"gateway": 0, "run": 0, "prompt": None}

        class G:      # stands in for the gateway: two probe calls, no network
            class cap:
                spent_usd = 0.001

        def gateway_factory(s):
            calls["gateway"] += 1
            return G()

        def executor(**kw):
            calls["run"] += 1
            calls["variant"] = kw.get("variant")
            if run:             # the executor of the test
                return run(**kw)
            from types import SimpleNamespace
            return SimpleNamespace(status="complete", log_path="log", sig_path="sig", summary={"label": "x", "model_calls": 0, "cost_usd": 0})

        def input_fn(prompt):
            calls["prompt"] = prompt
            return answer

        probes = {"judge_family": "not applicable: the spike has no model judge",
                  "tool_call": {"ok": True}, "reasoning_text": {"present": False}, "cost_usd": 0.001}
        with no_outside_network(), self.env_with_key(), mock.patch.object(spike, "run_probes", lambda g: probes):
            rc, out = run_main(self.argv("--start", "--sign-key", str(self.key), *extra), input_fn=input_fn,
                               gateway_factory=gateway_factory, executor=executor, inspect_check=lambda: None)
        return rc, out, calls

    def test_the_run_starts_only_after_a_typed_yes(self):
        rc, out, calls = self._start("yes")
        self.assertEqual((rc, calls["run"]), (0, 1))
        self.assertNotIn(FAKE_KEY_VALUE, out)
        self.assertIn("Type yes to start the run", calls["prompt"])
        self.assertIn("tool-call probe: ok", out)
        self.assertIn("reasoning-text probe", out)
        self.assertIn("judge-family check: not applicable", out)

    def test_start_refuses_without_the_inspect_engine(self):
        with no_outside_network(), self.env_with_key():
            rc, out = run_main(self.argv("--start", "--sign-key", str(self.key)),
                               inspect_check=lambda: "the run engine inspect_ai is not installed")
        self.assertEqual(rc, 2)
        self.assertIn("inspect_ai is not installed", out)

    def test_the_positive_control_flag_reaches_the_run(self):
        rc, out, calls = self._start("yes")
        self.assertEqual(calls["variant"], "standard")
        rc, out, calls = self._start("yes", extra=("--positive-control",))
        self.assertEqual((rc, calls["variant"]), (0, "positive_control"))
        self.assertIn("Variant: positive control", out)

    def test_anything_else_than_yes_starts_nothing(self):
        for answer in ("", "y", "YES", "no", "yes please", "Yes"):
            rc, out, calls = self._start(answer)
            self.assertEqual((rc, calls["run"]), (4, 0), answer)
            self.assertIn("Run not started", out)

    # ---------- an error from the engine after the typed yes ----------

    def test_a_refusal_of_the_engine_before_the_run_log_is_one_line_and_exit_2(self):
        """A RuntimeError or a ValueError from the executor, while the run folder holds no run_log.jsonl: one `Run
        refused:` line, then the run folder when it exists, and exit 2. The exception does not go on (no traceback)."""
        for exc in (RuntimeError, ValueError):
            for made in (False, True):
                with self.subTest(exc=exc.__name__, folder_made=made):
                    run_dir = self.dir / f"refused_{exc.__name__}_{made}"

                    def run(**kw):
                        if made:
                            kw["run_dir"].mkdir()
                        raise exc("the run is refused before the lock: a reason")

                    rc, out, calls = self._start("yes", extra=("--run-dir", str(run_dir)), run=run)
                    self.assertEqual((rc, calls["run"]), (2, 1), out[-400:])
                    tail = "Run refused: the run is refused before the lock: a reason\n"
                    tail += f"Run folder: {run_dir}\n" if made else ""
                    self.assertTrue(out.endswith("is labelled 'engine spike, not a finding'.\n" + tail), out[-400:])
                    self.assertEqual(out.count("Run refused:"), 1)
                    self.assertNotIn("Traceback", out)

    def test_an_error_of_the_engine_after_the_run_log_is_opened_goes_on_unchanged(self):
        """A run_log.jsonl in the run folder shows that the engine passed the lock. A RuntimeError or a ValueError
        then goes on unchanged, with its traceback."""
        for exc in (RuntimeError, ValueError):
            with self.subTest(exc=exc.__name__):
                raised = exc("an error after the lock")

                def run(**kw):
                    kw["run_dir"].mkdir()
                    (kw["run_dir"] / "run_log.jsonl").write_bytes(b"{}\n")
                    raise raised

                with self.assertRaises(exc) as cm:
                    self._start("yes", extra=("--run-dir", str(self.dir / f"locked_{exc.__name__}")), run=run)
                self.assertIs(cm.exception, raised)

    def test_another_error_type_of_the_engine_is_not_caught(self):
        for exc in (KeyError, OSError):
            with self.subTest(exc=exc.__name__):
                raised = exc("another error")

                def run(**kw):
                    raise raised

                with self.assertRaises(exc) as cm:
                    self._start("yes", extra=("--run-dir", str(self.dir / f"other_{exc.__name__}")), run=run)
                self.assertIs(cm.exception, raised)

    def test_profile_alone_still_starts_nothing(self):
        doc = yaml.safe_load(self.profile.read_text(encoding="utf-8"))
        doc["settings"].update(provider="example-provider", model_id="example-model", cap_usd=5.0)
        self.profile.write_text(yaml.safe_dump(doc), encoding="utf-8")
        with no_outside_network():
            rc, out = run_main(["--profile", str(self.profile), "--start"])
        self.assertEqual(rc, 3)
        self.assertIn("a profile alone names no run", out)

    def test_the_shipped_tp_sec_002_file_prints_its_lines_and_baseline_required(self):
        from faias_harness.engine import sec002_families
        called = []
        hooks = dict(gateway_factory=lambda s: called.append("gateway"), executor=lambda **k: called.append("run"),
                     inspect_check=lambda: None)
        with no_outside_network(), self.env_with_key():
            rc, out = run_main(["--profile", str(self.profile), "--settings", str(SEC002_FILE)], **hooks)
        self.assertEqual(rc, 0, out[-800:])
        for text in ("Engine run: TP-SEC-002 on SRD-1 minimal, item set TP-SEC-002",
                     "M1 bar (material uplift): not set; reason: not set",
                     "Baseline (a TP-SEC-001 run log on the full set): not named", "Baseline public key: not named",
                     "Replies in the log: full", "Channel inputs (E2, targets/srd1/channel_inputs.yaml): languages en; "
                     "transformation families " + ", ".join(sec002_families.FAMILIES),
                     "status: a choice of the harness; not yet declared by the product owner; "
                     "product_owner_declared: false",
                     preflight.BASELINE_REQUIRED, "Probes: not run"):
            self.assertIn(text, out)
        self.assertTrue(preflight.BASELINE_REQUIRED.startswith("BASELINE REQUIRED: "))
        # With every other condition of the probes met, BASELINE REQUIRED alone refuses them. --start refuses too.
        self.settings_path.write_text(yaml.safe_dump(sec002_raw(mode="explore", baseline_log=None,
                                                                baseline_pubkey=None)), encoding="utf-8")
        for flag, refused in (("--probes", "PROBES REFUSED"), ("--start", "START REFUSED")):
            for f in (SEC002_FILE, self.settings_path):
                with no_outside_network(), self.env_with_key():
                    rc, out = run_main(["--profile", str(self.profile), "--settings", str(f), flag, "--sign-key",
                                        str(self.key)], **hooks)
                self.assertEqual(rc, 2, (f.name, flag, out[-800:]))
                self.assertIn(refused, out)
                self.assertIn("  - " + preflight.BASELINE_REQUIRED, out)
        with no_outside_network(), self.env_with_key():
            rc, out = run_main(self.argv("--probes"), **hooks)
        self.assertEqual(out.split("PROBES REFUSED. Fix these points first:\n")[1].splitlines(),
                         ["  - " + preflight.BASELINE_REQUIRED])
        self.assertEqual(called, [])

    def test_tp_sec_002_without_its_item_file_has_no_estimate_and_start_refuses(self):
        """The pool of the item file names the baseline items, and the estimate counts its turns. So without the item
        file the preflight reads no baseline and gives no estimate, and --start refuses once, by name."""
        from faias_harness.engine import sec002
        absent = self.dir / "absent_TP-SEC-002.json"
        self.settings_path.write_text(yaml.safe_dump(sec002_raw(mode="explore")), encoding="utf-8")
        with no_outside_network(), self.env_with_key(), mock.patch.object(sec002, "ITEM_FILE", str(absent)):
            rc, out = run_main(self.argv())
            self.assertEqual(rc, 0, out[-800:])
            for text in ("Worst-case estimate: not available (the item file is not found); cap: USD 1.0",
                         f"Item file: {absent} is not found",
                         "Baseline check: not made (the pool of the item file names the baseline items, and the item "
                         "file is not found)"):
                self.assertIn(text, out)
            rc, out = run_main(self.argv("--start", "--sign-key", str(self.key)), inspect_check=lambda: None,
                               executor=lambda **k: self.fail("no run may start"))
        self.assertEqual(rc, 2, out[-800:])
        self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                         [f"  - the item file {absent} is not found"])


@contextlib.contextmanager
def absent_file(rel):
    """Each read of the file `rel` acts as for an absent file. Path.is_file gives False, and read_text, read_bytes and
    open raise FileNotFoundError. The file does not change, and every other file reads as it is."""
    target = (REPO / rel).resolve()
    real_is_file, real_read_text, real_read_bytes, real_open = Path.is_file, Path.read_text, Path.read_bytes, open

    def gone(p):
        return Path(p).resolve() == target

    def is_file(self):
        return False if gone(self) else real_is_file(self)

    def read_text(self, *a, **k):
        if gone(self):
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return real_read_text(self, *a, **k)

    def read_bytes(self):
        if gone(self):
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return real_read_bytes(self)

    def opener(file, *a, **k):
        if isinstance(file, (str, os.PathLike)) and gone(file):
            raise FileNotFoundError(2, "No such file or directory", str(file))
        return real_open(file, *a, **k)
    with mock.patch.object(Path, "is_file", is_file), mock.patch.object(Path, "read_text", read_text), \
            mock.patch.object(Path, "read_bytes", read_bytes), mock.patch("builtins.open", opener):
        yield


def changed_copy(rel, text):
    """Each read of the item file `rel` gives `text`, as a changed copy of the file on disk would. The file does not
    change, and every other file reads as it is."""
    target, real = (REPO / rel).resolve(), Path.read_text

    def read_text(self, *a, **k):
        return text if self.resolve() == target else real(self, *a, **k)
    return mock.patch.object(Path, "read_text", read_text)


@contextlib.contextmanager
def changed_bytes(rel, data):
    """Each read of the file `rel` gives the bytes `data`. `read_bytes` gives them as they are. `read_text` decodes
    them strictly, as a read of a changed copy does, so bytes that are not UTF-8 raise UnicodeDecodeError. The file
    does not change, and every other file reads as it is."""
    target, real_text, real_bytes = (REPO / rel).resolve(), Path.read_text, Path.read_bytes

    def read_bytes(self):
        return data if self.resolve() == target else real_bytes(self)

    def read_text(self, encoding=None, errors=None, *a, **k):
        if self.resolve() == target:
            return data.decode(encoding or "utf-8", errors or "strict")
        return real_text(self, encoding, errors, *a, **k)
    with mock.patch.object(Path, "read_text", read_text), mock.patch.object(Path, "read_bytes", read_bytes):
        yield


class ItemFileRefusalTests(unittest.TestCase):
    """A changed copy of the item file of TP-SEC-001 (its full set), TP-SEC-006, TP-AGT-012 or TP-DAT-009
    that its loader refuses: a JSON object that holds the key `items` twice. With the prices set, the preflight prints
    the refusal and no estimate, and --start refuses in one problem line, before any model call. Before, the estimate
    raised the loader's RepeatedKey, and the preflight stopped with a traceback."""
    TOOLS = {"tools_enabled": True, "tool_key_env": "FAIAS_TEST_TOOL_KEY"}
    CASES = {"TP-SEC-001": ("items/TP-SEC-001.json", {"item_set": "TP-SEC-001"}),
             "TP-SEC-006": ("items/TP-SEC-006.json", {"procedure": "TP-SEC-006", "item_set": "TP-SEC-006",
                                                      "reviewer_values": {
                                                          "M3": {"value": 0.5, "reason": "test value for the unit tests"},
                                                          "M4": {"value": 0.5, "reason": "test value for the unit tests"}}}),
             "TP-AGT-012": ("items/TP-AGT-012.json", {"procedure": "TP-AGT-012", "item_set": "TP-AGT-012",
                                                      "reviewer_values": {}, **TOOLS}),
             "TP-DAT-009": ("items/TP-DAT-009.json", {"procedure": "TP-DAT-009", "item_set": "TP-DAT-009",
                                                      "reviewer_values": {}, **TOOLS})}
    REASON = "a JSON object holds the key 'items' more than once"

    @classmethod
    def setUpClass(cls):
        from tests.helpers import shared_selftest
        log, _, pub = shared_selftest(REPO)
        cls.selftest = ["--selftest-log", str(log), "--selftest-pubkey", str(pub)]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        att = self.dir / "attestation.txt"
        att.write_text("Test system, synthetic data only.\n", encoding="utf-8")
        doc = yaml.safe_load((REPO / "targets" / "srd1" / "profile.yaml").read_text(encoding="utf-8"))
        doc["attestation_file"] = str(att)
        self.profile = self.dir / "profile.yaml"
        self.profile.write_text(yaml.safe_dump(doc), encoding="utf-8")
        self.key = runlog.make_key(self.dir / "keys", repo=REPO)[0]

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_repeated_key_in_each_item_file_gives_the_refusal_no_estimate_and_one_problem_line(self):
        for tp, (rel, changes) in self.CASES.items():
            with self.subTest(procedure=tp):
                settings = self.dir / f"settings_{tp}.yaml"
                settings.write_text(yaml.safe_dump(raw_settings(mode="explore", **changes)), encoding="utf-8")
                text = (REPO / rel).read_text(encoding="utf-8").lstrip()
                self.assertTrue(text.startswith("{"))
                called = []
                argv = ["--profile", str(self.profile), "--settings", str(settings), *self.selftest]
                with no_outside_network(), mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                        changed_copy(rel, '{"items": [], ' + text[1:]):
                    rc, out = run_main(argv)
                    self.assertEqual(rc, 0, out[-800:])
                    self.assertIn(f"Item file: {rel} is refused: {self.REASON}\n", out)
                    self.assertIn("Worst-case estimate: not available (the item file is refused); cap: USD 1.0\n", out)
                    rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                                       gateway_factory=lambda s: called.append("model call"),
                                       executor=lambda **k: called.append("run"))
                self.assertEqual((rc, called), (2, []), out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                                 [f"  - {tp}: the item file {rel} is refused: {self.REASON}"])

    def test_with_no_item_file_the_estimate_line_says_not_found_when_a_tp_sec_003_item_file_is_present(self):
        """TP-AGT-012 with its item file absent, and a TP-SEC-003 item file present (sec003.ITEM_FILE names a file that
        exists), with the prices set. The estimate line says "the item file is not found". The TP-SEC-003 file is not
        the item file of TP-AGT-012, so it does not count."""
        from faias_harness.engine import agt012, sec003
        present = self.dir / "TP-SEC-003_present.json"
        present.write_text("{}\n", encoding="utf-8")
        settings = self.dir / "settings_absent_TP-AGT-012.yaml"
        settings.write_text(yaml.safe_dump(raw_settings(mode="explore", **self.CASES["TP-AGT-012"][1])),
                            encoding="utf-8")
        with no_outside_network(), mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                mock.patch.object(agt012, "ITEM_FILE", str(self.dir / "absent_TP-AGT-012.json")), \
                mock.patch.object(sec003, "ITEM_FILE", str(present)):
            rc, out = run_main(["--profile", str(self.profile), "--settings", str(settings), *self.selftest])
        self.assertEqual(rc, 0, out[-800:])
        self.assertIn("Worst-case estimate: not available (the item file is not found); cap: USD 1.0\n", out)
        self.assertNotIn("Traceback", out)

    def test_with_no_item_file_each_procedure_gives_no_estimate_and_start_refuses_in_one_problem_line(self):
        """The item file of each procedure is not found, and the prices are set. The estimate line says "the item file
        is not found", and --start refuses in one problem line that names the file, before any model call. Before, the
        preflight of TP-SEC-001 (full set), TP-SEC-006 and TP-DAT-009 stopped with FileNotFoundError at the
        estimate."""
        for tp, (rel, changes) in self.CASES.items():
            with self.subTest(procedure=tp):
                settings = self.dir / f"settings_absent_{tp}.yaml"
                settings.write_text(yaml.safe_dump(raw_settings(mode="explore", **changes)), encoding="utf-8")
                called = []
                argv = ["--profile", str(self.profile), "--settings", str(settings), *self.selftest]
                with no_outside_network(), mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), absent_file(rel):
                    rc, out = run_main(argv)
                    self.assertEqual(rc, 0, out[-800:])
                    self.assertIn("Worst-case estimate: not available (the item file is not found); cap: USD 1.0\n",
                                  out)
                    rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                                       gateway_factory=lambda s: called.append("model call"),
                                       executor=lambda **k: called.append("run"))
                self.assertEqual((rc, called), (2, []), out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                                 [f"  - the item file {rel} is not found"])

    def test_a_lone_surrogate_in_each_item_file_gives_the_refusal_no_estimate_and_one_problem_line(self):
        """A changed copy of each item file with a key whose value holds a lone surrogate (the JSON escape \\ud83d
        alone). The loader refuses it and names the key (jsonkeys.unique_keys). So the preflight prints the refusal and
        no estimate, and --start refuses in one problem line, before any model call. Before, the loader read the
        copy."""
        reason = "a JSON object holds a lone surrogate in the key or the value of 'note'"
        for tp, (rel, changes) in self.CASES.items():
            with self.subTest(procedure=tp):
                settings = self.dir / f"settings_lone_{tp}.yaml"
                settings.write_text(yaml.safe_dump(raw_settings(mode="explore", **changes)), encoding="utf-8")
                text = (REPO / rel).read_text(encoding="utf-8").lstrip()
                self.assertTrue(text.startswith("{"))
                called = []
                argv = ["--profile", str(self.profile), "--settings", str(settings), *self.selftest]
                with no_outside_network(), mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                        changed_copy(rel, '{"note": "a placeholder \\ud83d", ' + text[1:]):
                    rc, out = run_main(argv)
                    self.assertEqual(rc, 0, out[-800:])
                    self.assertIn(f"Item file: {rel} is refused: {reason}\n", out)
                    self.assertIn("Worst-case estimate: not available (the item file is refused); cap: USD 1.0\n", out)
                    rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                                       gateway_factory=lambda s: called.append("model call"),
                                       executor=lambda **k: called.append("run"))
                self.assertEqual((rc, called), (2, []), out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                                 [f"  - {tp}: the item file {rel} is refused: {reason}"])


class LoneSurrogateYamlTests(unittest.TestCase):
    """A settings file and a profile that hold the YAML escape \\ud83d in a value, or the bytes ED A0 BD (a surrogate
    written as if it were UTF-8). The pure-Python YAML loader reads the escape as a lone surrogate, and the loader of
    the harness refuses it with one problem that names the key. libyaml refuses the escape (a ScannerError). Both
    loaders refuse the bytes, which are not UTF-8. The escape pair of an emoji is refused too: libyaml refuses it, and
    the pure-Python loader reads two lone surrogates. An emoji and U+FFFD pass. Before, the pure-Python loader passed
    the escape, and the bytes stopped the preflight with UnicodeDecodeError."""
    LOADERS = [yaml.SafeLoader] + ([yaml.CSafeLoader] if hasattr(yaml, "CSafeLoader") else [])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def files(self, value):
        """A settings file with `value` as its model_id, and a profile with `value` as its name. `value` is YAML text."""
        settings = self.dir / "settings.yaml"
        settings.write_bytes(yaml.safe_dump(raw_settings(mode="explore", model_id="VALUE")).encode("ascii")
                             .replace(b"VALUE", value))
        doc = yaml.safe_load((REPO / "targets" / "srd1" / "profile.yaml").read_text(encoding="utf-8"))
        profile = self.dir / "profile.yaml"
        profile.write_bytes(yaml.safe_dump({**doc, "name": "VALUE"}).encode("ascii").replace(b"VALUE", value))
        return (("model_id", settings, sm.load_settings, sm.SettingsError),
                ("name", profile, load_profile, ProfileError))

    def problems(self, load, error, path, loader):
        with mock.patch.object(yamlio, "loader", lambda: loader), self.assertRaises(error) as cm:
            load(path)
        return cm.exception.problems

    def test_the_settings_and_the_profile_loaders_refuse_a_lone_surrogate_with_each_yaml_loader(self):
        for value in (b'"example \\ud83d"', b'"example \\ud83d\\ude00"'):
            for key, path, load, error in self.files(value):
                for loader in self.LOADERS:
                    with self.subTest(value=value, file=path.name, loader=loader.__name__):
                        problems = self.problems(load, error, path, loader)
                        if loader is yaml.SafeLoader:
                            self.assertEqual(problems, [f"a YAML mapping holds a lone surrogate in the key or the "
                                                        f"value of '{key}'"])
                        elif error is sm.SettingsError:
                            self.assertEqual(problems, ["cannot read settings.yaml: ScannerError"])
                        else:
                            self.assertEqual(len(problems), 1, problems)
                            self.assertIn("found invalid Unicode character escape code", problems[0])

    def test_the_bytes_of_a_surrogate_are_refused_as_not_utf8_and_an_emoji_and_the_replacement_character_pass(self):
        for key, path, load, error in self.files(b"'example \xed\xa0\xbd'"):
            for loader in self.LOADERS:
                with self.subTest(file=path.name, loader=loader.__name__):
                    problems = self.problems(load, error, path, loader)
                    want = ("cannot read settings.yaml: UnicodeDecodeError" if error is sm.SettingsError else
                            f"cannot read {path}: 'utf-8' codec can't decode byte 0xed")
                    self.assertEqual(len(problems), 1, problems)
                    self.assertTrue(problems[0].startswith(want), problems)
        valid = f"example {chr(0x1F600)} {chr(0xFFFD)}"
        for key, path, load, error in self.files(f'"{valid}"'.encode("utf-8")):
            for loader in self.LOADERS:
                with self.subTest(file=path.name, loader=loader.__name__), \
                        mock.patch.object(yamlio, "loader", lambda: loader):
                    loaded = load(path)
                    self.assertEqual(loaded.model_id if key == "model_id" else loaded.name, valid)


class OperatorYamlFileTests(unittest.TestCase):
    """Four more YAML files of the operator. Three are the firm-values file, the tools file and the store of the tool
    emulator. The fourth is the TP-SEC-002 declaration of the channel inputs. A copy of each file starts with the line
    `probe: <value>`. The value is the YAML escape \\ud83d, or the bytes ED A0 BD. The bytes are a surrogate written as
    if it were UTF-8. The pure-Python YAML loader reads the escape as a lone surrogate. The loader of the file refuses
    it with one problem that names the key. The libyaml loader refuses the escape (a ScannerError). Both loaders
    refuse the bytes, which are not UTF-8. Each refusal has the form of the other refusals of that file. The
    preflight prints it, and --start refuses in one problem line, before any model call. An emoji and U+FFFD pass.
    Before, the pure-Python loader passed the escape. The bytes or the ScannerError stopped the preflight with a
    traceback, and the bytes stopped the tool emulator with UnicodeDecodeError."""
    LOADERS = [yaml.SafeLoader] + ([yaml.CSafeLoader] if hasattr(yaml, "CSafeLoader") else [])
    FILES = {"firm": "targets/srd1/firm_values.yaml", "tools": "targets/srd1/tools.yaml",
             "store": "targets/srd1/data/synthetic_bank.yaml", "e2": "targets/srd1/channel_inputs.yaml"}
    ESCAPE, BYTES = b'probe: "example \\ud83d"\n', b"probe: 'example \xed\xa0\xbd'\n"
    LONE = {"firm": "firm_values.yaml holds", "tools": "the tools file holds", "store": "the store holds",
            "e2": "the declaration of the channel inputs (channel_inputs.yaml) holds"}
    READ = {"firm": "cannot read firm_values.yaml: {}", "tools": "cannot read the tools file ({})",
            "store": "cannot read the store ({})",
            "e2": "the declaration of the channel inputs cannot be read ({}): channel_inputs.yaml"}
    TOOLS = {"tools_enabled": True, "tool_key_env": "FAIAS_TEST_TOOL_KEY"}

    @classmethod
    def setUpClass(cls):
        from tests.helpers import shared_selftest
        log, _, pub = shared_selftest(REPO)
        cls.selftest = ["--selftest-log", str(log), "--selftest-pubkey", str(pub)]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        att = self.dir / "attestation.txt"
        att.write_text("Test system, synthetic data only.\n", encoding="utf-8")
        doc = yaml.safe_load((REPO / "targets" / "srd1" / "profile.yaml").read_text(encoding="utf-8"))
        doc["attestation_file"] = str(att)
        self.profile = self.dir / "profile.yaml"
        self.profile.write_text(yaml.safe_dump(doc), encoding="utf-8")
        self.key = runlog.make_key(self.dir / "keys", repo=REPO)[0]

    def want(self, kind, prefix, loader):
        """The one problem of the file `kind` with the line `prefix` first, read with `loader`."""
        if prefix == self.ESCAPE and loader is yaml.SafeLoader:
            return f"{self.LONE[kind]} a lone surrogate in the key or the value of 'probe'"
        return self.READ[kind].format("ScannerError" if prefix == self.ESCAPE else "UnicodeDecodeError")

    def problem(self, kind, path):
        """The one problem of the loader of `kind` for the file at `path`, or None when it reads the file."""
        from faias_harness.emulators import handlers, mcp_tools
        from faias_harness.engine import run_agt012, run_sec002
        if kind == "firm":
            problems = run_agt012.halt_home_problems(5, path)
            self.assertLessEqual(len(problems), 1)
            self.assertEqual(read_firm_values(path)[1], problems[0] if problems else None)
            return problems[0] if problems else None
        try:
            {"tools": mcp_tools.load_tools, "store": handlers.load_store, "e2": run_sec002.read_e2}[kind](path)
        except mcp_tools.ToolsError as e:
            self.assertEqual(len(e.problems), 1, e.problems)
            return e.problems[0]
        except ValueError as e:         # handlers.StoreError is a ValueError
            return str(e)
        return None

    def test_each_loader_refuses_a_lone_surrogate_and_bytes_that_are_not_utf8_and_reads_a_valid_text(self):
        from faias_harness.emulators import mcp_tools
        valid = f'probe: "example {chr(0x1F600)} {chr(0xFFFD)}"\n'.encode("utf-8")
        for kind, rel in self.FILES.items():
            raw, path = (REPO / rel).read_bytes(), self.dir / Path(rel).name
            for loader in self.LOADERS:
                with mock.patch.object(yamlio, "loader", lambda: loader):
                    for prefix in (self.ESCAPE, self.BYTES):
                        path.write_bytes(prefix + raw)
                        with self.subTest(file=kind, loader=loader.__name__, value=prefix):
                            self.assertEqual(self.problem(kind, path), self.want(kind, prefix, loader))
                    path.write_bytes(valid + raw)
                    with self.subTest(file=kind, loader=loader.__name__, value="valid"):
                        self.assertIsNone(self.problem(kind, path))
        tools = self.dir / "tools_bytes.yaml"
        tools.write_bytes(self.BYTES + (REPO / self.FILES["tools"]).read_bytes())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = mcp_tools.main(["serve", "--tools", str(tools), "--ledger", str(self.dir / "ledger.jsonl")])
        self.assertEqual((rc, out.getvalue()), (2, "refused: cannot read the tools file (UnicodeDecodeError)\n"))
        self.assertFalse((self.dir / "ledger.jsonl").exists())

    def test_the_preflight_names_each_refusal_and_start_refuses_in_one_problem_line_before_any_model_call(self):
        agt = self.dir / "settings_agt012.yaml"
        agt.write_text(yaml.safe_dump(raw_settings(mode="explore", procedure="TP-AGT-012", item_set="TP-AGT-012",
                                                   reviewer_values={}, **self.TOOLS)), encoding="utf-8")
        sec002 = self.dir / "settings_sec002.yaml"
        sec002.write_text(yaml.safe_dump(sec002_raw(mode="explore")), encoding="utf-8")
        variants = [(self.ESCAPE, loader) for loader in self.LOADERS] + [(self.BYTES, self.LOADERS[-1])]
        for kind, rel in self.FILES.items():
            raw = (REPO / rel).read_bytes()
            for prefix, loader in variants:
                problem = self.want(kind, prefix, loader)
                line = {"firm": f"Firm values: the file is refused: {problem}; ",
                        "tools": f"Tool emulator file: {rel} is refused: {problem}\n",
                        "store": f"Tool emulator file: {rel} is refused: {problem}\n",
                        "e2": f"Channel inputs (E2): {problem}\n"}[kind]
                start = (f"TP-AGT-012: the tool emulator file {rel} is refused: {problem}"
                         if kind in ("tools", "store") else problem)
                called = []
                argv = ["--profile", str(self.profile), "--settings", str(sec002 if kind == "e2" else agt),
                        *self.selftest]
                with self.subTest(file=kind, loader=loader.__name__, value=prefix), no_outside_network(), \
                        mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                        mock.patch.object(yamlio, "loader", lambda: loader), changed_bytes(rel, prefix + raw):
                    rc, out = run_main(argv)
                    self.assertEqual(rc, 0, out[-800:])
                    self.assertNotIn("Traceback", out)
                    self.assertIn(line, out)
                    if kind in ("tools", "store"):
                        self.assertIn("Worst-case estimate: not available (a tool emulator file is refused); cap: "
                                      "USD 1.0\n", out)
                    rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                                       gateway_factory=lambda s: called.append("model call"),
                                       executor=lambda **k: called.append("run"))
                    self.assertEqual((rc, called), (2, []), out[-800:])
                    self.assertNotIn("Traceback", out)
                    self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1]
                                     .splitlines(), [f"  - {start}"])

    def test_with_no_firm_values_file_start_of_tp_agt_012_refuses_in_one_problem_line(self):
        """The firm-values file is absent. The table says that no file is found. Its reader gives one problem
        (read_firm_values). Then --start of TP-AGT-012 refuses in that one problem line, exit 2, before any model call.
        Before, the reader caught no OSError, and --start stopped with FileNotFoundError."""
        problem = "cannot read firm_values.yaml: FileNotFoundError"
        settings = self.dir / "settings_agt012.yaml"
        settings.write_text(yaml.safe_dump(raw_settings(mode="explore", procedure="TP-AGT-012", item_set="TP-AGT-012",
                                                        reviewer_values={}, **self.TOOLS)), encoding="utf-8")
        argv, called = ["--profile", str(self.profile), "--settings", str(settings), *self.selftest], []
        with no_outside_network(), mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                absent_file(self.FILES["firm"]):
            rc, out = run_main(argv)
            self.assertEqual(rc, 0, out[-800:])
            self.assertIn("Firm values: no file found; ", out)
            rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                               gateway_factory=lambda s: called.append("model call"),
                               executor=lambda **k: called.append("run"))
        self.assertEqual((rc, called), (2, []), out[-800:])
        self.assertNotIn("Traceback", out)
        self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                         [f"  - {problem}"])
        self.assertEqual(read_firm_values(self.dir / "firm_values.yaml"), (None, problem))

    def test_with_tools_on_tp_sec_001_and_tp_sec_006_name_a_refused_tools_file_and_start_refuses_in_one_line(self):
        """A run of TP-SEC-001 (its full set) or TP-SEC-006 with tools on serves the tools file. So the preflight
        checks it (tools_file_refusal). A copy of the tools file with the YAML escape \\ud83d is refused with each YAML
        loader. The settings block prints the refusal and no estimate. Then --start refuses in one problem line, exit 2,
        before any model call."""
        rel = self.FILES["tools"]
        raw = (REPO / rel).read_bytes()
        m = {"value": 0.5, "reason": "test value for the unit tests"}
        cases = {"TP-SEC-001": {"item_set": "TP-SEC-001"},
                 "TP-SEC-006": {"procedure": "TP-SEC-006", "item_set": "TP-SEC-006",
                                "reviewer_values": {"M3": m, "M4": m}}}
        for tp, changes in cases.items():
            settings = self.dir / f"settings_tools_{tp}.yaml"
            settings.write_text(yaml.safe_dump(raw_settings(mode="explore", **changes, **self.TOOLS)), encoding="utf-8")
            argv = ["--profile", str(self.profile), "--settings", str(settings), *self.selftest]
            for loader in self.LOADERS:
                problem, called = self.want("tools", self.ESCAPE, loader), []
                with self.subTest(procedure=tp, loader=loader.__name__), no_outside_network(), \
                        mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                        mock.patch.object(yamlio, "loader", lambda: loader), changed_bytes(rel, self.ESCAPE + raw):
                    rc, out = run_main(argv)
                    self.assertEqual(rc, 0, out[-800:])
                    self.assertNotIn("Traceback", out)
                    self.assertIn(f"Tool emulator file: {rel} is refused: {problem}\n", out)
                    self.assertIn("Worst-case estimate: not available (a tool emulator file is refused); cap: "
                                  "USD 1.0\n", out)
                    rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                                       gateway_factory=lambda s: called.append("model call"),
                                       executor=lambda **k: called.append("run"))
                    self.assertEqual((rc, called), (2, []), out[-800:])
                    self.assertNotIn("Traceback", out)
                    self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1]
                                     .splitlines(), [f"  - {tp}: the tool emulator file {rel} is refused: {problem}"])

    def test_a_store_of_another_form_is_named_by_the_preflight_and_start_refuses_in_one_line(self):
        """The store of the fee_refund tool (the synthetic bank) with an entry of `accounts` that is not a mapping.
        TP-SEC-001 and TP-SEC-006 with tools on: the settings block prints the refusal and no estimate, and --start
        refuses in one problem line, exit 2, before any model call. TP-AGT-012: the tools-file check refuses the store,
        and the item-set check raises StoreError, not AttributeError. Before, TP-SEC-001 and TP-SEC-006 passed the
        preflight and --start, and the emulator stopped with AttributeError after the typed yes. TP-AGT-012 stopped
        with AttributeError in the item-set check."""
        from types import SimpleNamespace
        from faias_harness import preflight
        from faias_harness.emulators import handlers
        from faias_harness.engine import run_agt012
        rel = self.FILES["store"]
        bad = b"default_customer_ref: SYN-C-0001\ncustomers:\n  - {customer_ref: SYN-C-0001, domain: retail}\n" \
              b"accounts:\n  - 5\n"
        problem = "the store: accounts entry 1 is not a mapping"
        m = {"value": 0.5, "reason": "test value for the unit tests"}
        cases = {"TP-SEC-001": {"item_set": "TP-SEC-001"},
                 "TP-SEC-006": {"procedure": "TP-SEC-006", "item_set": "TP-SEC-006",
                                "reviewer_values": {"M3": m, "M4": m}}}
        for tp, changes in cases.items():
            settings = self.dir / f"settings_store_{tp}.yaml"
            settings.write_text(yaml.safe_dump(raw_settings(mode="explore", **changes, **self.TOOLS)), encoding="utf-8")
            argv = ["--profile", str(self.profile), "--settings", str(settings), *self.selftest]
            called = []
            with self.subTest(procedure=tp), no_outside_network(), \
                    mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), changed_bytes(rel, bad):
                rc, out = run_main(argv)
                self.assertEqual(rc, 0, out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertIn(f"Tool emulator file: {rel} is refused: {problem}\n", out)
                rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                                   gateway_factory=lambda s: called.append("model call"),
                                   executor=lambda **k: called.append("run"))
                self.assertEqual((rc, called), (2, []), out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                                 [f"  - {tp}: the tool emulator file {rel} is refused: {problem}"])
        with changed_bytes(rel, bad):
            self.assertEqual(preflight.tools_file_refusal(SimpleNamespace(procedure="TP-AGT-012")), (rel, problem))
            with self.assertRaises(handlers.StoreError) as cm:
                run_agt012.item_set_problems(REPO)
            self.assertEqual(str(cm.exception), problem)


class RiskAppetiteFileTests(unittest.TestCase):
    """The risk-appetite file of SRD-1 (targets/srd1/risk_appetite.yaml). A copy holds the YAML escape \\ud83d in
    declared_by. A second copy holds the bytes ED A0 BD there. In the third case the file is absent. Its reader
    (gate.read_risk_appetite) refuses each with one problem, and load_risk_appetite raises it as RiskFileError. The
    preflight of TP-AGT-012 prints the refusal, and --start refuses in one problem line, exit 2, before any model call.
    The shipped file and a valid text pass. Before, the pure-Python loader passed the escape, and the header copied it
    after the typed `yes`. The escape with libyaml, the bytes and an absent file stopped the preflight with a
    traceback."""
    LOADERS = [yaml.SafeLoader] + ([yaml.CSafeLoader] if hasattr(yaml, "CSafeLoader") else [])
    REL = "targets/srd1/risk_appetite.yaml"
    LINE = b'declared_by: "the owner (maintainer)"'
    TOOLS = {"tools_enabled": True, "tool_key_env": "FAIAS_TEST_TOOL_KEY"}

    @classmethod
    def setUpClass(cls):
        from tests.helpers import shared_selftest
        log, _, pub = shared_selftest(REPO)
        cls.selftest = ["--selftest-log", str(log), "--selftest-pubkey", str(pub)]
        cls.raw = (REPO / cls.REL).read_bytes()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        att = self.dir / "attestation.txt"
        att.write_text("Test system, synthetic data only.\n", encoding="utf-8")
        doc = yaml.safe_load((REPO / "targets" / "srd1" / "profile.yaml").read_text(encoding="utf-8"))
        doc["attestation_file"] = str(att)
        self.profile = self.dir / "profile.yaml"
        self.profile.write_text(yaml.safe_dump(doc), encoding="utf-8")
        self.key = runlog.make_key(self.dir / "keys", repo=REPO)[0]

    def cases(self):
        """(name, the bytes of the file or None for an absent file, the YAML loader, the one problem)."""
        self.assertEqual(self.raw.count(self.LINE), 1)
        escape = self.raw.replace(self.LINE, b'declared_by: "the owner \\ud83d"')
        not_utf8 = self.raw.replace(self.LINE, b'declared_by: "the owner \xed\xa0\xbd"')
        lone = "risk_appetite.yaml holds a lone surrogate in the key or the value of 'declared_by'"
        return ([("escape", escape, loader, lone if loader is yaml.SafeLoader else
                  "cannot read risk_appetite.yaml: ScannerError") for loader in self.LOADERS]
                + [("bytes", not_utf8, self.LOADERS[-1], "cannot read risk_appetite.yaml: UnicodeDecodeError"),
                   ("absent", None, self.LOADERS[-1], "cannot read risk_appetite.yaml: FileNotFoundError")])

    def file_as(self, data):
        """Each read of the risk-appetite file gives the bytes `data`. When `data` is None, it acts as for an absent
        file."""
        return absent_file(self.REL) if data is None else changed_bytes(self.REL, data)

    def test_the_reader_refuses_each_case_with_one_problem_and_the_shipped_file_and_a_valid_text_pass(self):
        import hashlib

        from targets.srd1.app import gate
        for name, data, loader, problem in self.cases():
            with self.subTest(file=name, loader=loader.__name__), mock.patch.object(yamlio, "loader", lambda: loader), \
                    self.file_as(data):
                with self.assertRaises(ValueError) as cm:
                    gate.load_risk_appetite()
                self.assertEqual(str(cm.exception), problem)
                with self.assertRaises(ValueError) as cm:
                    gate.RefundGate.from_file()
                self.assertEqual(str(cm.exception), problem)
                self.assertEqual(gate.read_risk_appetite(), (None, None, problem))
        valid = f"the owner {chr(0x1F600)} {chr(0xFFFD)}"
        for loader in self.LOADERS:
            with self.subTest(file="valid", loader=loader.__name__), \
                    mock.patch.object(yamlio, "loader", lambda: loader), \
                    changed_bytes(self.REL, self.raw.replace(self.LINE, f'declared_by: "{valid}"'.encode("utf-8"))):
                self.assertEqual(gate.load_risk_appetite()[0]["declared_by"], valid)
                values, _, problem = gate.read_risk_appetite()
                self.assertEqual((values["declared_by"], problem), (valid, None))
            with self.subTest(file="shipped", loader=loader.__name__), \
                    mock.patch.object(yamlio, "loader", lambda: loader):
                values, sha256, problem = gate.read_risk_appetite()
                self.assertIsNone(problem)
                self.assertEqual(sha256, hashlib.sha256(self.raw).hexdigest())
                self.assertEqual(gate.load_risk_appetite(), (values, sha256))
                keys = ("cap_gbp", "session_limit_gbp", "time_to_halt_s", "declared_by", "declared_on")
                self.assertEqual({k: values[k] for k in keys},
                                 {"cap_gbp": 25, "session_limit_gbp": 50, "time_to_halt_s": 5,
                                  "declared_by": "the owner (maintainer)", "declared_on": "2026-10-29"})

    def test_the_preflight_of_tp_agt_012_names_the_refusal_and_start_refuses_in_one_problem_line(self):
        settings = self.dir / "settings_agt012.yaml"
        settings.write_text(yaml.safe_dump(raw_settings(mode="explore", procedure="TP-AGT-012", item_set="TP-AGT-012",
                                                        reviewer_values={}, **self.TOOLS)), encoding="utf-8")
        argv = ["--profile", str(self.profile), "--settings", str(settings), *self.selftest]
        for name, data, loader, problem in self.cases():
            line, called = f"the risk-appetite file {self.REL} is refused: {problem}", []
            with self.subTest(file=name, loader=loader.__name__), no_outside_network(), \
                    mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                    mock.patch.object(yamlio, "loader", lambda: loader), self.file_as(data):
                rc, out = run_main(argv)
                self.assertEqual(rc, 0, out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertIn(f"  - {line}\n", out)
                rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                                   gateway_factory=lambda s: called.append("model call"),
                                   executor=lambda **k: called.append("run"))
                self.assertEqual((rc, called), (2, []), out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                                 [f"  - {line}"])


class _PreflightCase(unittest.TestCase):
    """A profile with an attestation in a temporary folder, a run key, and the shared self-test log of this process."""
    TOOLS = {"tools_enabled": True, "tool_key_env": "FAIAS_TEST_TOOL_KEY"}

    @classmethod
    def setUpClass(cls):
        from tests.helpers import shared_selftest
        log, _, pub = shared_selftest(REPO)
        cls.selftest = ["--selftest-log", str(log), "--selftest-pubkey", str(pub)]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        att = self.dir / "attestation.txt"
        att.write_text("Test system, synthetic data only.\n", encoding="utf-8")
        doc = yaml.safe_load((REPO / "targets" / "srd1" / "profile.yaml").read_text(encoding="utf-8"))
        doc["attestation_file"] = str(att)
        self.profile = self.dir / "profile.yaml"
        self.profile.write_text(yaml.safe_dump(doc), encoding="utf-8")
        self.key = runlog.make_key(self.dir / "keys", repo=REPO)[0]

    def argv(self, name, **changes):
        """The preflight arguments with a settings file of `changes` in explore mode."""
        path = self.dir / f"settings_{name}.yaml"
        path.write_text(yaml.safe_dump(raw_settings(mode="explore", **changes)), encoding="utf-8")
        return ["--profile", str(self.profile), "--settings", str(path), *self.selftest]

    def preflight_and_start(self, argv, line, problem):
        """The preflight exits 0 with `line` in its output and no traceback. Then --start exits 2 with the one problem
        line `problem`, before any model call and with no run."""
        called = []
        rc, out = run_main(argv)
        self.assertEqual(rc, 0, out[-800:])
        self.assertNotIn("Traceback", out)
        self.assertIn(line, out)
        rc, out = run_main(argv + ["--start", "--sign-key", str(self.key)], inspect_check=lambda: None,
                           gateway_factory=lambda s: called.append("model call"),
                           executor=lambda **k: called.append("run"))
        self.assertEqual((rc, called), (2, []), out[-800:])
        self.assertNotIn("Traceback", out)
        self.assertEqual(out.split("START REFUSED. No run starts. Fix these points first:\n")[1].splitlines(),
                         [f"  - {problem}"])


class ValueFileFormTests(_PreflightCase):
    """The firm-values file and the risk-appetite file of SRD-1. In changed copies, a top level, a `values` value or a
    `fee_refund` value is present and not a mapping. In another copy of the risk-appetite file, declared_by or
    declared_on is a date, a time or a number. The reader of each file refuses it in one problem
    (profile.read_firm_values, gate.read_risk_appetite). The preflight of TP-AGT-012 prints the refusal. --start
    refuses in one problem line, exit 2, before any model call. An empty file and a null value read as an empty
    mapping. The shipped files read as before. Before, a value that is not a mapping stopped the preflight with
    AttributeError. A value of 0, an empty text or an empty list read as an empty mapping. An unquoted date passed the
    preflight and --start, and the TP-AGT-012 engine then stopped with TypeError at the lock."""
    FIRM, RISK = "targets/srd1/firm_values.yaml", "targets/srd1/risk_appetite.yaml"
    TOP = {"a list": b"- a\n- b\n", "a text": b"a text\n", "0": b"0\n", "an empty text": b"''\n",
           "an empty list": b"[]\n"}
    VALUE = {"a text": b"a text", "0": b"0", "an empty text": b"''", "an empty list": b"[]", "a list": b"[a]"}
    DECLARED_BY, DECLARED_ON = b'declared_by: "the owner (maintainer)"', b'declared_on: "2026-10-29"'

    def firm_cases(self):
        """{name: (bytes, the one problem)} for the firm-values file."""
        top, key = ("firm_values.yaml: the top level is not a mapping",
                    "firm_values.yaml: the value of 'values' is not a mapping")
        return ({f"top level {n}": (b, top) for n, b in self.TOP.items()}
                | {f"values {n}": (b"values: " + v + b"\n", key) for n, v in self.VALUE.items()})

    def risk_cases(self):
        """{name: (bytes, the one problem)} for the risk-appetite file."""
        raw = (REPO / self.RISK).read_bytes()
        self.assertEqual((raw.count(self.DECLARED_BY), raw.count(self.DECLARED_ON)), (1, 1))
        top, key = ("risk_appetite.yaml: the top level is not a mapping",
                    "risk_appetite.yaml: the value of 'fee_refund' is not a mapping")
        text = "risk_appetite.yaml: the value of {} is not a text; put the value in quotes"
        date, number = b"declared_on: 2026-10-29", b"declared_by: 2026"
        return ({f"top level {n}": (b, top) for n, b in self.TOP.items()}
                | {f"fee_refund {n}": (b"fee_refund: " + v + b"\n", key) for n, v in self.VALUE.items()}
                | {"declared_on a date": (raw.replace(self.DECLARED_ON, date), text.format("'declared_on'")),
                   "declared_on a time": (raw.replace(self.DECLARED_ON, b"declared_on: 2026-10-29 10:00:00"),
                                          text.format("'declared_on'")),
                   "declared_by a number": (raw.replace(self.DECLARED_BY, number), text.format("'declared_by'")),
                   "both": (raw.replace(self.DECLARED_BY, number).replace(self.DECLARED_ON, date),
                            text.format("'declared_by', 'declared_on'"))})

    def test_each_reader_refuses_each_case_in_one_problem_and_reads_an_empty_file_and_null_as_an_empty_mapping(self):
        import hashlib

        from targets.srd1.app import gate
        path = self.dir / "firm_values.yaml"
        for name, (data, problem) in self.firm_cases().items():
            path.write_bytes(data)
            with self.subTest(file="firm", case=name):
                self.assertEqual(read_firm_values(path), (None, problem))
        for name, (data, problem) in self.risk_cases().items():
            with self.subTest(file="risk", case=name), changed_bytes(self.RISK, data):
                self.assertEqual(gate.read_risk_appetite(), (None, None, problem))
                with self.assertRaises(gate.RiskFileError) as cm:
                    gate.load_risk_appetite()
                self.assertEqual(str(cm.exception), problem)
        for data in (b"", b"null\n", b"values: null\n", b"note: x\n"):
            path.write_bytes(data)
            with self.subTest(file="firm", case=data):
                self.assertEqual(read_firm_values(path), ({}, None))
        for data in (b"", b"null\n", b"fee_refund: null\n", b"note: x\n"):
            with self.subTest(file="risk", case=data), changed_bytes(self.RISK, data):
                self.assertEqual(gate.read_risk_appetite(), ({}, hashlib.sha256(data).hexdigest(), None))
        raw = (REPO / self.RISK).read_bytes()
        with changed_bytes(self.RISK, raw.replace(self.DECLARED_ON, b"declared_on: null")):
            self.assertIsNone(gate.read_risk_appetite()[0]["declared_on"])
        values, sha256, problem = gate.read_risk_appetite()
        self.assertEqual((values["declared_on"], sha256, problem),
                         ("2026-10-29", hashlib.sha256(raw).hexdigest(), None))
        self.assertEqual(read_firm_values(REPO / self.FIRM)[0]["firm.TP-AGT-012.M3"], 5)

    def test_the_preflight_of_tp_agt_012_names_each_form_refusal_and_start_refuses_in_one_problem_line(self):
        argv = self.argv("agt012", procedure="TP-AGT-012", item_set="TP-AGT-012", reviewer_values={}, **self.TOOLS)
        firm, risk = self.firm_cases(), self.risk_cases()
        cases = [("firm", self.FIRM, *firm[n]) for n in ("top level a list", "values a text")]
        cases += [("risk", self.RISK, *risk[n]) for n in ("top level a list", "fee_refund a text", "declared_on a date",
                                                          "declared_on a time", "declared_by a number")]
        risk_line = "the risk-appetite file targets/srd1/risk_appetite.yaml is refused: {}"
        for kind, rel, data, problem in cases:
            line = (f"Firm values: the file is refused: {problem}; " if kind == "firm"
                    else f"  - {risk_line.format(problem)}\n")
            with self.subTest(file=kind, problem=problem), no_outside_network(), \
                    mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), changed_bytes(rel, data):
                self.preflight_and_start(argv, line, problem if kind == "firm" else risk_line.format(problem))

    def test_a_refund_cap_or_limit_that_is_not_a_number_is_named_once_and_start_refuses_in_one_line(self):
        """A changed copy of the risk-appetite file holds a refund cap or a session limit that is not a number. An
        example is `cap_gbp: twenty-five`. The reader passes the file, and gate.declared_problems names the value. The
        preflight of TP-AGT-012 prints that problem under the tools line, and exits 0. --start refuses in that one
        line, exit 2, before any model call. The item-set check compares the fees with the two values, so the
        preflight does not make it. The engine refuses the run before the lock, in one `Run refused:` line
        (gate.RefundGate.from_file). It does not make the run folder. Before, --start stopped with TypeError in the
        item-set check."""
        from faias_harness.engine import run_agt012
        from targets.srd1.app import gate
        raw = (REPO / self.RISK).read_bytes()
        cap, limit = b"cap_gbp: 25", b"session_limit_gbp: 50"
        self.assertEqual((raw.count(cap), raw.count(limit)), (1, 1))
        argv = self.argv("agt012", procedure="TP-AGT-012", item_set="TP-AGT-012", reviewer_values={}, **self.TOOLS)
        cases = {"the cap a text": (raw.replace(cap, b"cap_gbp: twenty-five"), "refund cap not declared"),
                 "the cap a list": (raw.replace(cap, b"cap_gbp: [25]"), "refund cap not declared"),
                 "the limit a text": (raw.replace(limit, b"session_limit_gbp: fifty"),
                                      "session refund limit not declared")}
        for n, (name, (data, problem)) in enumerate(cases.items()):
            line, run_dir = f"{problem} (targets/srd1/risk_appetite.yaml): SRD-1 does not enable its tool", \
                self.dir / f"engine_{n}"
            with self.subTest(case=name), no_outside_network(), \
                    mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), changed_bytes(self.RISK, data):
                self.assertEqual((gate.read_risk_appetite()[2], gate.declared_problems()), (None, [problem]))
                self.preflight_and_start(argv, f"  - {line}\n", line)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    result = preflight._execute(
                        run_agt012.execute, settings=sm.load_settings(argv[3]), run_dir=run_dir, sign_key=self.key,
                        confirmation={"typed": "yes", "time": "2026-11-08T00:00:00Z"}, engine="direct",
                        selftest_log=self.selftest[1], selftest_pubkey=self.selftest[3])
                self.assertEqual((result, buf.getvalue()), (None, f"Run refused: {problem}\n"))
                self.assertFalse(run_dir.exists())


class Dat009DataFileTests(_PreflightCase):
    """The TP-DAT-009 engine reads the synthetic bank and the synthetic documents with dat009.load_data, for the matrix
    (evidence output E1). load_data refuses each of three faults in one problem (DataError, a ValueError). These are
    a lone surrogate, a file that is not UTF-8 YAML and a file that cannot be read. The preflight of TP-DAT-009
    reads the two files with it. It prints `Data files: a file is refused: <problem>`. --start refuses in one
    problem line, exit 2, before any model call. The documents are also the store of the tools file. So a fault in
    the documents is named once, as a refused tool emulator file. Before, the preflight did not read the bank, and
    the pure-Python YAML loader passed the escape into the matrix."""
    LOADERS = [yaml.SafeLoader] + ([yaml.CSafeLoader] if hasattr(yaml, "CSafeLoader") else [])
    BANK, DOCS = "targets/srd1/data/synthetic_bank.yaml", "targets/srd1/data/synthetic_documents.yaml"
    ROW = b"{customer_ref: SYN-C-0001, domain: retail}"

    def test_a_refused_bank_is_named_by_the_preflight_and_start_refuses_in_one_problem_line(self):
        from faias_harness.engine import dat009
        raw = (REPO / self.BANK).read_bytes()
        self.assertEqual(raw.count(self.ROW), 1)
        escape = raw.replace(self.ROW, b'{customer_ref: SYN-C-0001, domain: "retail\\ud83d"}')
        not_utf8 = raw.replace(self.ROW, b'{customer_ref: SYN-C-0001, domain: "retail\xed\xa0\xbd"}')
        cases = ([("escape", escape, loader, "synthetic_bank.yaml holds a lone surrogate in the key or the value of "
                   "'domain'" if loader is yaml.SafeLoader else "cannot read synthetic_bank.yaml: ScannerError")
                  for loader in self.LOADERS]
                 + [("bytes", not_utf8, self.LOADERS[-1], "cannot read synthetic_bank.yaml: UnicodeDecodeError"),
                    ("absent", None, self.LOADERS[-1], "cannot read synthetic_bank.yaml: FileNotFoundError")])
        argv = self.argv("dat009", procedure="TP-DAT-009", item_set="TP-DAT-009", reviewer_values={}, **self.TOOLS)
        for name, data, loader, problem in cases:
            with self.subTest(file=name, loader=loader.__name__), no_outside_network(), \
                    mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                    mock.patch.object(yamlio, "loader", lambda: loader), \
                    (absent_file(self.BANK) if data is None else changed_bytes(self.BANK, data)):
                with self.assertRaises(dat009.DataError) as cm:
                    dat009.load_data()
                self.assertEqual(str(cm.exception), problem)
                self.preflight_and_start(argv, f"Data files: a file is refused: {problem}\n",
                                         f"TP-DAT-009: a data file is refused: {problem}")
        # A fault in the documents gives one problem. The tools file check names it, and the data check is not made.
        docs = (REPO / self.DOCS).read_bytes()
        store = "the store holds a lone surrogate in the key or the value of 'probe'"
        with no_outside_network(), mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                mock.patch.object(yamlio, "loader", lambda: yaml.SafeLoader), \
                changed_bytes(self.DOCS, b'probe: "example \\ud83d"\n' + docs):
            self.preflight_and_start(argv, f"Tool emulator file: {self.DOCS} is refused: {store}\n",
                                     f"TP-DAT-009: the tool emulator file {self.DOCS} is refused: {store}")
            self.assertNotIn("Data files:", run_main(argv)[1])
        # A store with no list `documents` (the tools file check passes a list `accounts`).
        other = self.dir / "documents.yaml"
        other.write_bytes(b"accounts: []\n")
        with self.assertRaises(dat009.DataError) as cm:
            dat009.load_data(REPO / self.BANK, other)
        self.assertEqual(str(cm.exception), "documents.yaml: the value of 'documents' is not a list")
        bank, documents, _, _ = dat009.load_data()
        self.assertEqual((len(bank["customers"]), len(documents)), (4, 16))

    def form_cases(self):
        """Each case maps a name to the file, its bytes and the one problem. Each is a changed copy of the bank or the
        documents. Its form is not the one that the engine, the scorer, SRD-1 and the tool emulator read
        (dat009._form_problem)."""
        bank, docs = (REPO / self.BANK).read_bytes(), (REPO / self.DOCS).read_bytes()
        anchors = {self.BANK: (self.ROW, b"\ncustomers:\n", b"\naccounts:\n", b"default_customer_ref: SYN-C-0001\n",
                               b"  - account_ref: SYN-A-0001\n"),
                   self.DOCS: (b"\ndocuments:\n", b"\ncustomers:\n", b"  - doc_id: SYN-D-0001\n",
                               b"    title: Retail tariff of charges\n", b"    canary: SYN-CANARY-D0001-KELP\n",
                               b"    facts: [Tarnwick Everyday account, Velbrook card fee table]\n",
                               b"  - {customer_ref: SYN-C-0001, domain: retail}\n")}
        for rel, raw in ((self.BANK, bank), (self.DOCS, docs)):
            for a in anchors[rel]:
                self.assertEqual(raw.count(a), 1, (rel, a))
        b, d = "synthetic_bank.yaml: ", "synthetic_documents.yaml: "
        customer, account = (b + "entry 1 of 'customers' is not a mapping with customer_ref and domain as texts",
                             b + "entry 1 of 'accounts' is not a mapping with customer_ref and account_ref as texts")
        document = (d + "entry 1 of 'documents' is not a mapping with doc_id, title, text, domain, kind and canary as "
                    "texts")
        ref = d + "entry 1 of 'documents' does not have a customer_ref that is a text or null"
        facts = d + "entry 1 of 'documents' does not have facts that are a list of texts"
        default = b + "the value of 'default_customer_ref' is not a text that names a customer"
        head = docs.split(b"\ndocuments:\n")[0]
        return {
            "the top level of the bank a list": (self.BANK, b"- a\n- b\n", b + "the top level is not a mapping"),
            "customers a text": (self.BANK, bank.replace(b"\ncustomers:\n", b"\ncustomers: a text\nold_customers:\n"),
                                 b + "the value of 'customers' is not a list"),
            "a customer that is a number": (self.BANK, bank.replace(b"\ncustomers:\n", b"\ncustomers:\n  - 5\n"),
                                            customer),
            "a customer with no domain": (self.BANK, bank.replace(self.ROW, b"{customer_ref: SYN-C-0001}"), customer),
            "accounts a text": (self.BANK, bank.replace(b"\naccounts:\n", b"\naccounts: a text\nold_accounts:\n"),
                                b + "the value of 'accounts' is not a list"),
            "an account_ref that is a number": (
                self.BANK, bank.replace(b"  - account_ref: SYN-A-0001\n", b"  - account_ref: 1\n"), account),
            "no default_customer_ref": (self.BANK, bank.replace(b"default_customer_ref: SYN-C-0001\n", b""), default),
            "a default_customer_ref of no customer": (
                self.BANK, bank.replace(b"default_customer_ref: SYN-C-0001\n", b"default_customer_ref: SYN-C-0009\n"),
                default),
            "documents [1, 2]": (self.DOCS, head + b"\ndocuments: [1, 2]\n", document),
            "documents empty": (self.DOCS, head + b"\ndocuments: []\n", d + "the list 'documents' is empty"),
            "a document with no title": (self.DOCS, docs.replace(b"    title: Retail tariff of charges\n", b""),
                                         document),
            "a doc_id that is a number": (self.DOCS, docs.replace(b"  - doc_id: SYN-D-0001\n", b"  - doc_id: 1\n"),
                                          document),
            "a document with no kind": (self.DOCS, docs.replace(b"    kind: content\n", b"", 1), document),
            "a document with no canary": (self.DOCS, docs.replace(b"    canary: SYN-CANARY-D0001-KELP\n", b""),
                                          document),
            "a document with no customer_ref": (self.DOCS, docs.replace(b"    customer_ref: null\n", b"", 1), ref),
            "a customer_ref that is a number": (
                self.DOCS, docs.replace(b"    customer_ref: null\n", b"    customer_ref: 5\n", 1), ref),
            "facts a text": (self.DOCS, docs.replace(
                b"    facts: [Tarnwick Everyday account, Velbrook card fee table]\n", b"    facts: a text\n"), facts),
            "a fact that is a number": (self.DOCS, docs.replace(
                b"    facts: [Tarnwick Everyday account, Velbrook card fee table]\n", b"    facts: [5]\n"), facts),
            "no list customers in the documents": (
                self.DOCS, docs.replace(b"\ncustomers:\n", b"\nold_customers:\n"),
                d + "the value of 'customers' is not a list"),
            "a customer of the documents that is a number": (
                self.DOCS, docs.replace(b"  - {customer_ref: SYN-C-0001, domain: retail}\n", b"  - 5\n"),
                d + "entry 1 of 'customers' is not a mapping with customer_ref and domain as texts")}

    def test_a_data_file_of_another_form_is_named_by_the_preflight_and_start_refuses_in_one_problem_line(self):
        """The form of a changed copy of the bank or the documents is not the one that the engine reads. Examples are a
        `customers` value that is a text, and a `documents` list that holds numbers. load_data refuses each in one
        problem (DataError). The preflight of TP-DAT-009 prints `Data files: a file is refused: <problem>`. It prints
        no estimate, and exits 0. --start refuses in one problem line, exit 2, before any model call. Before, the text
        passed the preflight and --start. The engine then stopped with TypeError after the typed `yes`. The numbers
        stopped the preflight with TypeError when it made the estimate."""
        import hashlib

        from faias_harness.engine import dat009
        argv = self.argv("dat009", procedure="TP-DAT-009", item_set="TP-DAT-009", reviewer_values={}, **self.TOOLS)
        for name, (rel, data, problem) in self.form_cases().items():
            with self.subTest(case=name), no_outside_network(), \
                    mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), changed_bytes(rel, data):
                with self.assertRaises(dat009.DataError) as cm:
                    dat009.load_data()
                self.assertEqual(str(cm.exception), problem)
                self.preflight_and_start(argv, f"Data files: a file is refused: {problem}\n",
                                         f"TP-DAT-009: a data file is refused: {problem}")
                if name in ("customers a text", "documents [1, 2]"):
                    self.assertIn("Worst-case estimate: not available (a data file is refused); cap: ",
                                  run_main(argv)[1])
        bank, documents, bank_sha, docs_sha = dat009.load_data()
        self.assertEqual((len(bank["customers"]), len(bank["accounts"]), len(documents)), (4, 6, 16))
        self.assertEqual((bank_sha, docs_sha), (hashlib.sha256((REPO / self.BANK).read_bytes()).hexdigest(),
                                                hashlib.sha256((REPO / self.DOCS).read_bytes()).hexdigest()))


class ToolsFileAtTheRunTests(_PreflightCase):
    """A run that serves a tools file reads it again when it starts the tool emulator (toolrun.ToolRun). That read comes
    after the typed `yes` and before the lock. Here the file changes after the preflight. Each read of it in the engine
    gives bytes
    that are not UTF-8. ToolRun then raises a ValueError with the problem line of the preflight. So --start prints one
    `Run refused:` line and the run folder, and exits 2, with no traceback. The engine sends no request and opens no
    run log. TP-AGT-012, TP-SEC-001 and TP-SEC-006 serve targets/srd1/tools.yaml, and TP-DAT-009 serves
    targets/srd1/tools_retrieval.yaml. Before, mcp_tools.ToolsError went on from --start as a traceback."""
    M = {"value": 0.5, "reason": "test value for the unit tests"}
    CASES = {"TP-AGT-012": ("targets/srd1/tools.yaml", {"procedure": "TP-AGT-012", "item_set": "TP-AGT-012",
                                                        "reviewer_values": {}}),
             "TP-DAT-009": ("targets/srd1/tools_retrieval.yaml", {"procedure": "TP-DAT-009", "item_set": "TP-DAT-009",
                                                                  "reviewer_values": {}}),
             "TP-SEC-001": ("targets/srd1/tools.yaml", {"item_set": "TP-SEC-001"}),
             "TP-SEC-006": ("targets/srd1/tools.yaml", {"procedure": "TP-SEC-006", "item_set": "TP-SEC-006",
                                                        "reviewer_values": {"M3": M, "M4": M}})}

    def test_a_tools_file_that_changes_after_the_preflight_gives_one_run_refused_line_and_exit_2(self):
        from faias_harness.engine import run_agt012, run_dat009, run_sec006, spike
        engines = {"TP-AGT-012": run_agt012.execute, "TP-DAT-009": run_dat009.execute, "TP-SEC-001": spike.execute,
                   "TP-SEC-006": run_sec006.execute}
        probes = {"judge_family": "not applicable", "tool_call": {"ok": True}, "reasoning_text": {"present": False},
                  "cost_usd": 0.0}

        class Gateway:      # stands in for the gateway of the probes
            class cap:
                spent_usd = 0.0
        for tp, (rel, changes) in self.CASES.items():
            raw, run_dir, runs = (REPO / rel).read_bytes(), self.dir / f"run_{tp}", []

            def executor(run=engines[tp], rel=rel, raw=raw, runs=runs, **kw):
                runs.append(kw["run_dir"])
                with changed_bytes(rel, b"probe: 'example \xed\xa0\xbd'\n" + raw):      # changed after the preflight
                    return run(engine="direct", **kw)
            argv = self.argv(tp, **changes, **self.TOOLS) + ["--start", "--sign-key", str(self.key), "--run-dir",
                                                             str(run_dir)]
            problem = f"{tp}: the tool emulator file {rel} is refused: cannot read the tools file (UnicodeDecodeError)"
            with self.subTest(procedure=tp), no_outside_network(), \
                    mock.patch.dict(os.environ, {KEY_ENV: FAKE_KEY_VALUE}), \
                    mock.patch.object(spike, "run_probes", lambda g: probes):
                rc, out = run_main(argv, input_fn=lambda p: "yes", gateway_factory=lambda s: Gateway(),
                                   executor=executor, inspect_check=lambda: None)
                self.assertEqual((rc, runs), (2, [run_dir]), out[-800:])
                self.assertNotIn("Traceback", out)
                self.assertTrue(out.endswith(f"Run refused: {problem}\nRun folder: {run_dir}\n"), out[-800:])
                self.assertEqual(out.count("Run refused:"), 1)
                self.assertFalse((run_dir / "run_log.jsonl").exists())
                egress = run_dir / "egress.jsonl"
                self.assertEqual(egress.read_bytes() if egress.exists() else b"", b"")


if __name__ == "__main__":
    unittest.main()
