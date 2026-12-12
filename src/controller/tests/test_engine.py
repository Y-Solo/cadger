"""The engine surface: what cadger shows a caller, and what it refuses to write.

Two rules drive everything here, and both come from the same lesson: a setting that
cadger accepts and the supervisor then drops would be a setting that silently does
nothing, and a write that leaves the file in a shape the readers disagree with is worse
than no write at all.
"""
import json
import os
import shutil
import tempfile
import unittest

from ctrl import engine
from ctrl.config import Config

DESCRIPTOR = """\
NAME=polystrata
TITLE=PolyStrata
PORT=8080
STORE=/data
DEFAULT_MODEL=qwen36/UD-Q3_K_M
MODEL_ENV=FAMILY={family} MODEL={model}
MODEL_ENV_LOCAL=MODEL_PATH={path}
TUNING_ENV=CONTEXT={context} KV={kv} VISION={vision}
# a comment nobody should lose
ODD_KEY=kept
"""


class SurfaceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cadger-surface-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.cfg = Config.load({"CADGER_CTRL": self.tmp})
        os.makedirs(self.cfg.engines_dir, exist_ok=True)

    def write_descriptor(self, text=DESCRIPTOR, name="polystrata"):
        with open(os.path.join(self.cfg.engines_dir, "%s.conf" % name), "w") as fh:
            fh.write(text)

    def read_env(self):
        return engine.read_kv(self.cfg.engine_env_path)

    def write_env(self, text):
        with open(self.cfg.engine_env_path, "w", encoding="utf-8") as fh:
            fh.write(text)


class DescriptorTests(SurfaceTestCase):
    def test_a_descriptor_is_read_the_way_every_other_reader_reads_it(self):
        self.write_descriptor()
        desc = engine.descriptor(self.cfg, "polystrata")
        self.assertEqual(desc["NAME"], "polystrata")
        self.assertEqual(desc["PORT"], "8080")
        self.assertEqual(desc["ODD_KEY"], "kept")

    def test_a_missing_descriptor_is_empty_not_an_exception(self):
        self.assertEqual({}, engine.descriptor(self.cfg, "nope"))

    def test_the_keys_that_name_the_model_are_found(self):
        desc = {"MODEL_ENV": "FAMILY={family} MODEL={model}",
                "MODEL_ENV_LOCAL": "MODEL_PATH={path}"}
        self.assertEqual(engine.model_keys(desc), {"FAMILY", "MODEL", "MODEL_PATH"})

    def test_the_surface_shows_the_contract_and_the_live_env(self):
        self.write_descriptor()
        self.write_env("STRATA_ROUTE_TAIL_SKIP=7\n")
        with open(self.cfg.models_path, "w") as fh:
            fh.write("REF=qwen4/UD-IQ4_XS\nFAMILY=qwen4\nMODEL=UD-IQ4_XS\n"
                     "CONTEXT=262144\nKV=q8_0\nVISION=yes\n")
        out = engine.surface(self.cfg, "polystrata", engine.read_kv(self.cfg.models_path))
        self.assertEqual(out["engine"], "polystrata")
        self.assertEqual(out["descriptor"]["MODEL_ENV"], "FAMILY={family} MODEL={model}")
        self.assertEqual(out["tuning"], {"context": "262144", "kv": "q8_0", "vision": "yes"})
        self.assertEqual(out["env"], {"STRATA_ROUTE_TAIL_SKIP": "7"})
        # env is engine.env ONLY, and on its own it under-declares: the tuning travels in
        # the descriptor's own environment, which is what env_from_descriptor renders. It is
        # the evidence that VISION=yes really reaches the engine.
        self.assertEqual(out["env_from_descriptor"],
                         {"FAMILY": "qwen4", "MODEL": "UD-IQ4_XS",
                          "CONTEXT": "262144", "KV": "q8_0", "VISION": "yes"})

    def test_the_descriptor_env_leaves_out_a_key_engine_env_owns(self):
        # The supervisor drops the descriptor's copy of any key engine.env sets, so the
        # human's value is the one that reaches the engine. This does the same, or the two
        # would disagree about what the engine gets.
        self.write_descriptor()
        self.write_env("CONTEXT=32768\n")
        with open(self.cfg.models_path, "w") as fh:
            fh.write("REF=qwen4/UD-IQ4_XS\nFAMILY=qwen4\nMODEL=UD-IQ4_XS\n"
                     "CONTEXT=262144\nKV=q8_0\nVISION=yes\n")
        out = engine.surface(self.cfg, "polystrata", engine.read_kv(self.cfg.models_path))
        self.assertNotIn("CONTEXT", out["env_from_descriptor"])
        self.assertEqual(out["env"], {"CONTEXT": "32768"})
        self.assertEqual(out["env_from_descriptor"]["VISION"], "yes")


class RefusalTests(SurfaceTestCase):
    def test_a_shell_name_is_the_shape_a_key_must_have(self):
        for bad in ("", "1ABC", "A-B", "A.B", "A B", "A\nB"):
            self.assertIsNotNone(engine.refusal(bad, "1", {}), bad)

    def test_the_keys_the_supervisor_would_drop_are_refused_here_too(self):
        for bad in ("PATH", "HOME", "IFS", "LD_PRELOAD", "CADGER_CTRL", "SHELL"):
            self.assertIsNotNone(engine.refusal(bad, "x", {}), bad)

    def test_a_key_that_names_the_model_is_refused_with_a_better_way(self):
        desc = {"MODEL_ENV": "FAMILY={family} MODEL={model}"}
        why = engine.refusal("MODEL", "something-else", desc)
        self.assertIsNotNone(why)
        self.assertIn("/models/select", why)

    def test_a_value_cannot_carry_a_line_break(self):
        self.assertIsNotNone(engine.refusal("OK", "a\nb", {}))
        self.assertIsNone(engine.refusal("OK", "a b\tc", {}))   # spaces are fine

    def test_validate_reports_every_bad_key_at_once(self):
        desc = {"MODEL_ENV": "MODEL={model}"}
        bad = engine.validate({"PATH": "x", "MODEL": "y", "GOOD": "1"}, ["BAD-NAME"], desc)
        self.assertEqual(sorted(bad), ["BAD-NAME", "MODEL", "PATH"])


class WriteEnvTests(SurfaceTestCase):
    def test_it_creates_the_file_when_there_is_none(self):
        engine.write_env(self.cfg, {"STRATA_ROUTE_TAIL_SKIP": "7"}, [])
        self.assertEqual(self.read_env(), {"STRATA_ROUTE_TAIL_SKIP": "7"})

    def test_comments_and_untouched_keys_are_kept_where_they_were(self):
        self.write_env("# the human's note\nENGINE_STAYS=1\n")
        engine.write_env(self.cfg, {"STRATA_DEFER_RANK": "4"}, [])
        text = engine.read_text(self.cfg.engine_env_path)
        self.assertIn("# the human's note", text)
        self.assertIn("ENGINE_STAYS=1", text)
        self.assertIn("STRATA_DEFER_RANK=4", text)

    def test_a_key_present_twice_is_rewritten_in_both_places(self):
        # The supervisor reads last-wins: replacing only the first line would leave the
        # old value winning and the write doing nothing.
        self.write_env("K=old\nOTHER=1\nK=old\n")
        engine.write_env(self.cfg, {"K": "new"}, [])
        self.assertEqual(self.read_env()["K"], "new")
        self.assertNotIn("K=old", engine.read_text(self.cfg.engine_env_path))

    def test_unset_removes_the_line_and_only_that_line(self):
        self.write_env("A=1\nB=2\n")
        engine.write_env(self.cfg, {}, ["A"])
        self.assertEqual(self.read_env(), {"B": "2"})

    def test_setting_and_unsetting_the_same_key_sets_it(self):
        self.write_env("A=1\n")
        engine.write_env(self.cfg, {"A": "2"}, ["A"])
        self.assertEqual(self.read_env(), {"A": "2"})

    def test_unsetting_a_key_that_is_not_there_is_not_an_error(self):
        self.write_env("A=1\n")
        engine.write_env(self.cfg, {}, ["NOPE"])
        self.assertEqual(self.read_env(), {"A": "1"})


# The shape the engine writes for a model: JSON, indent=1, no trailing newline, and the
# keys its own start reads back ("args", "args_written", "log", "exe", "port",
# "api_key"). The paths are this machine's; the shape is what matters.
RUN_CONFIG = {
    "exe": "/data/polystrata-src/terminal/engine-poly/strata-poly",
    "args": ["--model", "/data/gguf/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
             "--max-context", "32768", "--expert-profile",
             "/data/PolyStrata-data/packs/qwen4-ud-iq4_xs/expert-profile.txt",
             "--kv", "q8_0"],
    "args_written": ["--model", "/data/gguf/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
                     "--max-context", "32768", "--expert-profile",
                     "/data/PolyStrata-data/packs/qwen4-ud-iq4_xs/expert-profile.txt",
                     "--kv", "q8_0"],
    "log": "/data/polystrata-src/terminal/strata-qwen4-ud-iq4_xs.log",
    "port": 8080,
    "api_key": "sk-not-a-real-key",
}
MODELS = {"FAMILY": "qwen4", "MODEL": "UD-IQ4_XS", "CONTEXT": "262144", "KV": "q8_0"}


class FlagsTestCase(SurfaceTestCase):
    DESC = DESCRIPTOR + ("ARGS_CONF=/data/polystrata-src/terminal/"
                         "strata-{family}-{model}.json\n")

    def write_descriptor(self, text=None, name="polystrata"):
        super().write_descriptor(text if text is not None else self.DESC, name=name)

    def run_config(self, **overrides):
        path = os.path.join(self.cfg.ctrl_dir, "data", "polystrata-src", "terminal",
                            "strata-qwen4-ud-iq4_xs.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        cfg = json.loads(json.dumps(RUN_CONFIG))
        cfg.update(overrides)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(cfg, indent=1))
        return path


class RunConfigPathTests(FlagsTestCase):
    def test_the_engines_own_file_is_rendered_lowered_and_found_here(self):
        self.write_descriptor()
        path = engine.run_config_path(self.cfg, "polystrata", MODELS)
        # 'qwen4-ud-iq4_xs': the engine's own command line lowercases the pair, so a path
        # that kept 'UD-IQ4_XS' would name a file the engine never writes.
        self.assertTrue(path.endswith("strata-qwen4-ud-iq4_xs.json"), path)
        self.assertTrue(path.startswith(self.cfg.ctrl_dir), path)

    def test_an_engine_that_keeps_its_options_as_environment_has_no_file(self):
        self.write_descriptor(text=DESCRIPTOR)   # no ARGS_CONF, like llama.cpp
        self.assertEqual(engine.run_config_path(self.cfg, "polystrata", MODELS), "")

    def test_a_path_means_the_same_thing_on_both_sides(self):
        self.write_descriptor()
        self.assertEqual(engine.host_path(self.cfg, "polystrata", "/data/x/y.json"),
                         os.path.join(self.cfg.ctrl_dir, "data", "x/y.json"))
        # Not under the store: left alone, rather than joined onto the control dir.
        self.assertEqual(engine.host_path(self.cfg, "polystrata", "/tmp/x.json"), "/tmp/x.json")


class FlagMergeTests(FlagsTestCase):
    def test_flags_of_is_the_engines_own_list(self):
        self.assertEqual(engine.flags_of({}), [])
        self.assertEqual(engine.flags_of({engine.USER_KEY: ["--spec", "4"]}), ["--spec", "4"])

    def test_grouping_follows_the_engines_own_rule(self):
        self.assertEqual(engine.flag_groups(["--a", "1", "2", "--b"]), [["--a", "1", "2"], ["--b"]])

    def test_a_multi_value_option_travels_as_the_engine_expects_it(self):
        entries = engine.set_flags([], ["--control-vector-layer-range", "4", "44"])
        self.assertEqual(entries, ["--control-vector-layer-range", "4", "44"])

    def test_setting_replaces_that_option_and_leaves_the_others(self):
        entries = engine.set_flags(RUN_CONFIG["args"], ["--max-context", "131072"])
        self.assertEqual(entries.count("--max-context"), 1)
        self.assertIn("131072", entries)
        self.assertIn("q8_0", entries)                  # --kv untouched
        self.assertNotIn("32768", entries)

    def test_setting_an_option_that_was_not_there_appends_it(self):
        entries = engine.set_flags(RUN_CONFIG["args"], ["--vram-reserve-mib", "700"])
        self.assertEqual(entries[-2:], ["--vram-reserve-mib", "700"])

    def test_a_bare_flag_is_an_option_with_no_value(self):
        entries = engine.set_flags([], ["--vision"])
        self.assertEqual(entries, ["--vision"])

    def test_clearing_takes_the_option_and_its_values(self):
        self.assertEqual(engine.clear_flags(RUN_CONFIG["args"], ["--kv"]),
                         [e for e in RUN_CONFIG["args"] if e != "--kv" and e != "q8_0"])


class FlagCheckTests(FlagsTestCase):
    def test_an_ordinary_option_passes(self):
        self.assertEqual({}, engine.check_flags(["--vram-reserve-mib", "700", "--spec", "4"]))

    def test_the_options_the_launcher_writes_are_refused_with_the_reason(self):
        for flag in ("--model", "--pack", "--native", "--ple-gguf", "--expert-profile",
                     "--api-key", "--host", "--port", "--serve"):
            why = engine.check_flags([flag, "x"]).get(flag)
            self.assertIsNotNone(why, flag)
            self.assertIn("launcher", why or "")

    def test_an_option_that_is_not_a_setting_is_refused(self):
        self.assertIn("print", engine.check_flags(["--help"]).get("--help", ""))

    def test_a_value_with_no_option_in_front_is_refused(self):
        why = engine.check_flags(["700"]).get("700")
        self.assertIsNotNone(why)
        self.assertIn("option", why or "")

    def test_a_value_cannot_hold_a_line_break(self):
        self.assertIsNotNone(engine.check_flags(["--spec", "4\n--model", "x"]).get("--spec"))


class RunConfigWriteTests(FlagsTestCase):
    def test_it_writes_the_way_the_engine_writes(self):
        path = self.run_config()
        cfg = engine.read_run_config(path)
        cfg[engine.USER_KEY] = ["--vram-reserve-mib", "700"]
        engine.write_run_config(path, cfg)
        self.assertEqual(engine.read_text(path), json.dumps(cfg, indent=1))
        self.assertEqual(engine.flags_of(engine.read_run_config(path)),
                         ["--vram-reserve-mib", "700"])
        self.assertEqual(engine.flags_of(engine.read_run_config(path + ".bak")), [])

    def test_a_file_that_would_not_start_is_caught_before_it_is_written(self):
        self.assertIsNone(engine.startable(RUN_CONFIG))
        self.assertIn("args", engine.startable({**RUN_CONFIG, "args": []}) or "")
        self.assertIn("not a list", engine.startable({**RUN_CONFIG, engine.USER_KEY: "x"}) or "")
        self.assertIn("not a list", engine.startable({**RUN_CONFIG, "args": [1, 2]}) or "")
        self.assertIn("JSON object", engine.startable([]) or "")

    def test_a_bom_does_not_make_the_engines_file_unreadable(self):
        path = self.run_config()
        with open(path, "rb") as fh:
            raw = fh.read()
        with open(path, "wb") as fh:
            fh.write(b"\xef\xbb\xbf" + raw)
        self.assertEqual(engine.flags_of(engine.read_run_config(path)), [])


class LogTailTests(FlagsTestCase):
    def test_the_last_lines_of_the_engines_log_come_back(self):
        self.write_descriptor()
        self.run_config()
        log = os.path.join(self.cfg.ctrl_dir, "data", "polystrata-src", "terminal",
                           "strata-qwen4-ud-iq4_xs.log")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("\n".join("line %d" % n for n in range(50)) + "\n")
        tail, truncated = engine.log_tail(self.cfg, "polystrata", MODELS, lines=3)
        self.assertEqual(tail.splitlines(), ["line 47", "line 48", "line 49"])
        # 50 lines in, 3 back: the tail is a cut, and it says so rather than reading as
        # the whole log.
        self.assertTrue(truncated)

    def test_a_tail_that_is_the_whole_log_is_not_truncated(self):
        self.write_descriptor()
        self.run_config()
        log = os.path.join(self.cfg.ctrl_dir, "data", "polystrata-src", "terminal",
                           "strata-qwen4-ud-iq4_xs.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("line 0\nline 1\n")
        tail, truncated = engine.log_tail(self.cfg, "polystrata", MODELS)
        self.assertEqual(tail.splitlines(), ["line 0", "line 1"])
        self.assertFalse(truncated)

    def test_the_key_is_taken_out_of_it(self):
        self.write_descriptor()
        self.run_config()
        log = os.path.join(self.cfg.ctrl_dir, "data", "polystrata-src", "terminal",
                           "strata-qwen4-ud-iq4_xs.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("engine said: key sk-not-a-real-key in use\n")
        self.assertNotIn("sk-not-a-real-key", engine.log_tail(self.cfg, "polystrata", MODELS)[0])

    def test_no_log_yet_is_not_an_error(self):
        self.write_descriptor()
        self.assertEqual(("", False), engine.log_tail(self.cfg, "polystrata", MODELS))


class LaunchTailTests(FlagsTestCase):
    """What CADGER saw while starting the engine.

    The engine's own log is written by the engine's setup, so a start that dies before
    writing a line left a caller with nothing to read at all: the words that explained the
    death - an option it did not understand, a draft model that was not there - went to the
    supervisor's stderr, where no route could reach them. The supervisor copies them into
    the store at every start, truncated, and this is the route that hands them back.
    """

    def capture(self, text):
        self.write_descriptor()
        path = os.path.join(self.cfg.ctrl_dir, "data", engine.LAUNCH_LOG_NAME)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_the_last_launch_comes_back(self):
        self.capture("strata-poly: --mtp needs a value, none was given\nerror: refusing to start\n")
        tail, truncated = engine.launch_tail(self.cfg, "polystrata")
        self.assertIn("needs a value", tail)
        self.assertIn("refusing to start", tail)
        self.assertFalse(truncated)

    def test_an_old_launch_is_a_cut_and_says_so(self):
        self.capture("\n".join("log %d" % n for n in range(60)) + "\n")
        tail, truncated = engine.launch_tail(self.cfg, "polystrata", lines=3)
        self.assertEqual(tail.splitlines(), ["log 57", "log 58", "log 59"])
        self.assertTrue(truncated)

    def test_the_key_is_taken_out_of_it(self):
        self.write_descriptor()
        key = self.cfg.upstream_key
        if not key:
            self.skipTest("no upstream key in this configuration")
        self.capture("engine said: %s\n" % key)
        self.assertNotIn(key, engine.launch_tail(self.cfg, "polystrata")[0])

    def test_no_launch_yet_is_not_an_error(self):
        self.write_descriptor()
        self.assertEqual(("", False), engine.launch_tail(self.cfg, "polystrata"))


class TuningForwardedTests(FlagsTestCase):
    def test_only_a_descriptor_that_carries_the_placeholder_passes_it_on(self):
        self.assertEqual(engine.tuning_forwarded({"TUNING_ENV": "CONTEXT={context} KV={kv}"}),
                         {"context": True, "kv": True, "vision": False})
        self.assertEqual(engine.tuning_forwarded({"TUNING_ENV": ""}),
                         {"context": False, "kv": False, "vision": False})
        self.assertEqual(engine.tuning_forwarded({}),
                         {"context": False, "kv": False, "vision": False})


class HostFactsTests(SurfaceTestCase):
    """Which machine is this: the parsers, then the answer itself."""

    def test_meminfo_is_read_in_mib(self):
        self.assertEqual(
            engine.parse_meminfo("MemTotal:       32749548 kB\nMemAvailable:    9437184 kB\n"
                                 "SwapTotal:              0 kB\n"),
            {"total_mib": 31981, "available_mib": 9216})

    def test_cpuinfo_gives_the_model_and_the_cpu_count(self):
        text = ("processor\t: 0\nmodel name\t: AMD Ryzen 5 5600X 6-Core Processor\n\n"
                "processor\t: 1\nmodel name\t: AMD Ryzen 5 5600X 6-Core Processor\n")
        self.assertEqual(engine.parse_cpuinfo(text),
                         {"model": "AMD Ryzen 5 5600X 6-Core Processor", "cpus": 2})

    def test_a_load_that_is_not_three_numbers_is_not_guessed(self):
        self.assertEqual(engine.parse_loadavg("0.52 0.41 0.35 1/1000 12345"), [0.52, 0.41, 0.35])
        self.assertEqual(engine.parse_loadavg("garbage"), [])

    def test_the_recorded_card_comes_back_and_a_fresh_driver_wins(self):
        # A card's driver moves under you and the doctor keeps 'gpu.driver' current, while
        # the NAME and the VRAM only exist in the install record: both are used, and the
        # fresh one wins for the field it covers.
        with open(os.path.join(self.cfg.ctrl_dir, "host"), "w") as fh:
            fh.write("GPU_NAME=NVIDIA GeForce RTX 5070\nGPU_VRAM_MIB=12227\n"
                     "GPU_DRIVER=615.78.08\nRECORDED=2026-12-08T21:00:00Z\n")
        with open(os.path.join(self.cfg.ctrl_dir, "gpu.driver"), "w") as fh:
            fh.write("620.85.02\n")
        facts = engine.host_facts(self.cfg)
        self.assertEqual(facts["gpu"], {"name": "NVIDIA GeForce RTX 5070", "vram_mib": "12227",
                                        "driver": "620.85.02"})
        self.assertEqual(facts["gpu_recorded_at"], "2026-12-08T21:00:00Z")

    def test_no_record_and_no_card_is_an_answer_not_an_error(self):
        facts = engine.host_facts(self.cfg)      # nothing recorded in this temp control dir
        self.assertEqual(facts["gpu"], {"name": "", "vram_mib": "", "driver": ""})
        self.assertIn("cpus", facts["cpu"])
        self.assertIn("total_mib", facts["memory"])


class PackFileTests(unittest.TestCase):
    """The store's own file for a pack, when the descriptor's declared offers name nothing.

    This is the mismatch a real machine sat on, and it is worth the lines it takes to close:
    models.conf carried REF=qwen4/UD-IQ4_XS while the descriptor declares that very model as
    an offer whose MODEL_1_REF is "file:Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf". No
    declared offer matched, so every finder that keyed on the reference answered nothing:
    GET /engine reported the last launch's args as EMPTY, its own log_tail as empty (the
    derived file name does not exist either), POST /engine/flags answered 404 for the active
    local model, and the DESCRIPTOR never recognised the model as already set up - so every
    start re-ran a full setup, re-hashing a 20.5 GB model, that any interruption left
    unfinished. The machine looked like it refused to start, and neither side said why.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cadger-pack-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.gguf = os.path.join(self.tmp, "gguf")
        os.makedirs(self.gguf)
        for name in ("Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf", "mmproj-BF16.gguf"):
            open(os.path.join(self.gguf, name), "w").close()

    def test_the_pack_in_the_file_name_finds_the_model(self):
        names = engine.pack_file_names({"FAMILY": "qwen4", "MODEL": "UD-IQ4_XS"}, self.gguf)
        self.assertEqual({"Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"}, names)

    def test_nothing_matching_the_pack_is_an_empty_answer_not_a_guess(self):
        self.assertEqual(set(), engine.pack_file_names({"MODEL": "UD-Q8_K_XL"}, self.gguf))

    def test_a_declared_offer_still_wins_over_the_pack(self):
        desc = {"MODEL_1_REF": "qwen4/UD-IQ4_XS",
                "MODEL_1_PART_1": "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf|1|h|u"}
        names = engine.model_file_names(desc, {"REF": "qwen4/UD-IQ4_XS"}, self.gguf)
        self.assertEqual({"Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"}, names)

    def test_a_reference_no_offer_declares_falls_back_to_the_pack(self):
        # The real machine's shape: the offer is a "file:" one, models.conf says otherwise.
        desc = {"MODEL_1_REF": "file:Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"}
        names = engine.model_file_names(desc,
                                        {"REF": "qwen4/UD-IQ4_XS", "MODEL": "UD-IQ4_XS"},
                                        self.gguf)
        self.assertEqual({"Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"}, names)


class EmptyEnvValueTests(unittest.TestCase):
    """`KV=` is not "no setting": engine.env lines are exported verbatim and the engine reads
    several of them as a flag's value, so an empty one hands it a bare option that eats the
    next argument. A machine was locked out that way - the setting looked removed in the
    file, the engine refused every start, and every start re-asked for the same empty value.
    """

    DESC = {"MODEL_ENV": "FAMILY={family} MODEL={model}"}

    def test_an_empty_value_is_refused_with_the_way_out(self):
        why = engine.refusal("KV", "", self.DESC)
        self.assertIn("not a setting", why)
        self.assertIn("unset", why, "the reason names the lever that works")

    def test_whitespace_is_empty_too(self):
        self.assertIsNotNone(engine.refusal("KV", "   ", self.DESC))

    def test_removing_a_key_is_always_allowed(self):
        self.assertIsNone(engine.refusal("KV", None, self.DESC))
        self.assertEqual({}, engine.validate({}, ["KV"], self.DESC),
                         "an unset is not an empty value")

    def test_a_real_value_is_still_allowed(self):
        self.assertIsNone(engine.refusal("KV", "q8_0", self.DESC))


if __name__ == "__main__":
    unittest.main()
