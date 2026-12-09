"""models.conf / known.list: validation, atomic writes, group and mode kept."""
import os
import shutil
import stat
import tempfile
import unittest

from ctrl.models import (Models, is_model_file, kv_error, set_key, valid_context,
                        valid_file_name,
                         valid_name, valid_vision)


class ValidNameTests(unittest.TestCase):
    def test_accepts_real_references(self):
        for name in ("llama-3-8b", "meta-llama/Llama-3-8B", "repo:Q4_K_M", "7b", "a.b_c"):
            self.assertTrue(valid_name(name), name)

    def test_rejects_dangerous_names(self):
        for name in ("", "-flag", ".hidden", "a b", "a;b", "a$(x)",
                     "a" * 129, "../etc", "x\n"):
            self.assertFalse(valid_name(name), name)


class ValidVisionTests(unittest.TestCase):
    def test_the_engines_own_words_are_accepted(self):
        for word, want in (("yes", "yes"), ("on", "yes"), ("no", "no"), ("off", "no"),
                           ("GPU", "gpu"), (" cpu ", "cpu")):
            self.assertEqual(want, valid_vision(word), word)

    def test_anything_else_is_refused(self):
        # 'nothing said' and 'a word we do not know' are different, and the API
        # needs to tell them apart: one is the default, the other is a 400.
        for word in (None, "", "maybe", "true", "1", "yes please"):
            self.assertIsNone(valid_vision(word), word)


class ShapeTests(unittest.TestCase):
    def test_a_plain_gguf_is_a_model(self):
        self.assertTrue(is_model_file("Qwen3.6-35B-A3B-UD-IQ4_XS.gguf"))

    def test_a_picture_reader_is_not(self):
        for name in ("mmproj-BF16.gguf", "Qwen4-35B-A3B-MMPROJ-F16.gguf"):
            self.assertFalse(is_model_file(name), name)

    def test_no_part_of_a_split_model_is(self):
        for name in ("Big-00001-of-00002.gguf", "Big-00002-of-00002.gguf"):
            self.assertFalse(is_model_file(name), name)

    def test_something_that_is_not_a_gguf_is_not(self):
        for name in ("notes.txt", "model.gguf.part", "README"):
            self.assertFalse(is_model_file(name), name)


class ModelsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cadger-models-")
        self.models_path = os.path.join(self.dir, "models.conf")
        self.known_path = os.path.join(self.dir, "known.list")
        self.store = Models(self.models_path, self.known_path)

    def test_select_without_a_vision_word_means_no_pictures(self):
        # Not an accident of the default: it is the safe direction. The engine reads
        # VISION only while it sets a model up, so a leftover 'yes' would meet the
        # next text-only model and cost a refused start.
        self.store.select("qwen4", "UD-IQ4_XS")
        self.assertEqual("no", self.store.read()["VISION"])

    def test_select_records_a_vision_request(self):
        self.store.select("qwen4", "UD-IQ4_XS", vision="yes")
        self.assertEqual("yes", self.store.read()["VISION"])
        self.store.select("qwen4", "UD-IQ4_XS", vision="gpu")
        self.assertEqual("gpu", self.store.read()["VISION"])

    def test_available_inventories_the_folder_not_the_history(self):
        # The bug this answers: a model fetched a minute ago was invisible to a
        # client until somebody selected it by name, because the catalogue was only
        # ever the history of what had been ASKED for.
        folder = os.path.join(os.path.dirname(self.models_path), "data", "gguf")
        os.makedirs(folder, exist_ok=True)
        for name in ("Model-UD-IQ4_XS.gguf", "mmproj-BF16.gguf", "Big-00002-of-00002.gguf"):
            open(os.path.join(folder, name), "w", encoding="utf-8").close()
        self.assertEqual(["file:Model-UD-IQ4_XS.gguf"], self.store.available())

    def test_a_split_model_the_store_holds_is_offered_under_its_own_reference(self):
        # The bug this answers: a 32 GB two-part set ON DISK was invisible, because a part
        # is not a model of its own - the folder scan skipped both, so a client was told
        # the store held nothing while the machine's own active model sat in it. The
        # reference offered is the descriptor's (what the installer selects), not a guess.
        folder = os.path.join(os.path.dirname(self.models_path), "data", "gguf")
        os.makedirs(folder, exist_ok=True)
        for name in ("Big-00001-of-00002.gguf", "Big-00002-of-00002.gguf"):
            open(os.path.join(folder, name), "w", encoding="utf-8").close()
        descriptor = {
            "MODEL_COUNT": "2",
            "MODEL_1_REF": "file:Big-00001-of-00002.gguf",
            "MODEL_1_PART_1": "Big-00001-of-00002.gguf|10|aa",
            "MODEL_1_PART_2": "Big-00002-of-00002.gguf|10|bb",
            "MODEL_2_REF": "qwen4/UD-IQ4_XS",       # declared, but nothing of it is here
            "MODEL_2_PART_1": "Absent.gguf|10|cc",
        }
        self.assertEqual(["file:Big-00001-of-00002.gguf"], self.store.available(descriptor))

    def test_an_offer_missing_a_shard_is_not_offered(self):
        # Half a split model does not load, so offering it is a switch that fails - the
        # same mistake as offering a picture reader as a model.
        folder = os.path.join(os.path.dirname(self.models_path), "data", "gguf")
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, "Big-00001-of-00002.gguf"), "w", encoding="utf-8").close()
        descriptor = {
            "MODEL_COUNT": "1",
            "MODEL_1_REF": "file:Big-00001-of-00002.gguf",
            "MODEL_1_PART_1": "Big-00001-of-00002.gguf|10|aa",
            "MODEL_1_PART_2": "Big-00002-of-00002.gguf|10|bb",
        }
        self.assertEqual([], self.store.available(descriptor))

    def test_an_offer_with_no_part_is_offered_once_its_file_is_there(self):
        folder = os.path.join(os.path.dirname(self.models_path), "data", "gguf")
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, "Solo.gguf"), "w", encoding="utf-8").close()
        descriptor = {"MODEL_COUNT": "1", "MODEL_1_REF": "file:Solo.gguf"}
        # ONCE, not twice: the folder scan names the same file, and a list carrying one
        # model twice reads as two models - which is what a client's picker would show.
        self.assertEqual(["file:Solo.gguf"], self.store.available(descriptor))

    def test_an_engine_declaring_nothing_contributes_nothing(self):
        # No MODEL_COUNT, no offers, and a MODEL_COUNT that is not a number: the descriptor
        # is data, and bad data must not invent a model. Legacy descriptors (a bare
        # SUGGEST_FILE) are covered by the folder scan alone, which is why this stays.
        folder = os.path.join(os.path.dirname(self.models_path), "data", "gguf")
        os.makedirs(folder, exist_ok=True)
        open(os.path.join(folder, "Solo.gguf"), "w", encoding="utf-8").close()
        for descriptor in ({}, {"MODEL_COUNT": ""}, {"MODEL_COUNT": "lots"}):
            self.assertEqual(["file:Solo.gguf"], self.store.available(descriptor), descriptor)

    def test_read_missing_is_empty(self):
        self.assertEqual(self.store.read(), {})
        self.assertEqual(self.store.known(), [])

    def test_select_writes_conf_and_known(self):
        self.store.select("meta-llama", "Llama-3-8B")
        cfg = self.store.read()
        self.assertEqual(cfg["FAMILY"], "meta-llama")
        self.assertEqual(cfg["MODEL"], "Llama-3-8B")
        self.assertEqual(cfg["REF"], "meta-llama/Llama-3-8B")
        # And NOTHING ELSE: a selection names a model, it does not decide how it runs. A
        # context or a KV quantisation written here would be cadger's opinion standing in
        # for the engine's own default, which is exactly what this API must not do.
        self.assertNotIn("CONTEXT", cfg)
        self.assertNotIn("KV", cfg)
        # VISION is the exception, and it is not a preference: a 'yes' left over from a
        # previous family would meet a text-only model and cost a refused start.
        self.assertEqual(cfg["VISION"], "no")
        self.assertEqual(self.store.known(), ["meta-llama/Llama-3-8B"])

    def test_a_name_cannot_walk_up_a_directory(self):
        """'..' is refused in every reference: no legitimate family or model contains it,
        and it is the one sequence that turns a name into a path."""
        self.assertFalse(valid_name("a/../../etc/passwd"))
        self.assertFalse(valid_name("../x"))
        self.assertTrue(valid_name("meta-llama/Llama-3-8B"))   # a family keeps its slash

    def test_a_file_model_is_a_bare_filename(self):
        """A 'file:' model names ONE .gguf in the shared folder - never a path out of
        it, which the controller would write into models.conf and the engine follow."""
        self.assertTrue(valid_file_name("Qwen3.6-35B-A3B-UD-IQ4_XS.gguf"))
        self.assertFalse(valid_file_name("sub/dir/x.gguf"))
        self.assertFalse(valid_file_name(".."))
        self.assertFalse(valid_file_name("/etc/passwd"))

    def test_conf_is_mode_0664(self):
        self.store.select("f", "m")
        mode = stat.S_IMODE(os.stat(self.models_path).st_mode)
        self.assertEqual(mode, 0o664)
        mode = stat.S_IMODE(os.stat(self.known_path).st_mode)
        self.assertEqual(mode, 0o664)

    def test_known_is_deduplicated(self):
        self.store.select("f", "m")
        self.store.select("f", "m")
        self.store.select("f", "m")
        self.assertEqual(self.store.known(), ["f/m"])

    def test_known_accumulates_distinct_models(self):
        self.store.select("f", "m1")
        self.store.select("f", "m2")
        self.assertEqual(self.store.known(), ["f/m1", "f/m2"])

    def test_select_keeps_tuning_and_foreign_keys(self):
        with open(self.models_path, "w", encoding="utf-8") as fh:
            fh.write("FAMILY=old\nMODEL=old\nCONTEXT=128k\nKV=q8_0\nEXTRA=keepme\n")
        self.store.select("new", "m")
        cfg = self.store.read()
        self.assertEqual(cfg["CONTEXT"], "128k")   # kept, not reset to default
        self.assertEqual(cfg["KV"], "q8_0")
        self.assertEqual(cfg["EXTRA"], "keepme")
        self.assertEqual(cfg["FAMILY"], "new")

    def test_atomic_write_leaves_no_temp_file(self):
        self.store.select("f", "m")
        leftovers = [n for n in os.listdir(self.dir) if n.startswith(".cadger.tmp")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()


class FileModelTests(unittest.TestCase):
    """'file' is a family name in the reference syntax, and means a local .gguf."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cadger-filemodel-")
        self.models_path = os.path.join(self.dir, "models.conf")
        self.known_path = os.path.join(self.dir, "known.list")
        self.models = Models(self.models_path, self.known_path)

    def test_select_writes_a_file_reference(self):
        self.models.select("file", "Qwen3.6-35B-A3B-UD-IQ4_XS.gguf")
        cfg = self.models.read()
        self.assertEqual(cfg["REF"], "file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf")
        self.assertEqual(cfg["FAMILY"], "file")
        self.assertEqual(cfg["MODEL"], "Qwen3.6-35B-A3B-UD-IQ4_XS.gguf")
        self.assertIn("file:Qwen3.6-35B-A3B-UD-IQ4_XS.gguf", self.models.known())

    def test_select_still_writes_a_catalogue_reference(self):
        self.models.select("qwen36", "UD-Q3_K_M")
        self.assertEqual(self.models.read()["REF"], "qwen36/UD-Q3_K_M")

    def test_gguf_path_points_into_the_store(self):
        # The controller checks this path before switching to a file model, so it has
        # to agree with the store layout the CLI and the supervisor use.
        self.assertEqual(
            self.models.gguf_path("x.gguf"),
            os.path.join(os.path.dirname(self.models_path), "data", "gguf", "x.gguf"))


class ValidContextTests(unittest.TestCase):
    """The window an agent may ask for, in the two spellings the descriptor knows."""

    def test_accepts_a_number_and_a_k_suffix(self):
        for given, want in ((131072, 131072), ("131072", 131072), ("128k", 131072),
                            ("256K", 262144), (" 32k ", 32768), (4096, 4096),
                            (1048576, 1048576), ("1m", None)):
            self.assertEqual(want, valid_context(given), repr(given))

    def test_refuses_what_the_engine_cannot_honour(self):
        # 16 is the engine's own floor; the controller's is higher on purpose, because
        # the engine refuses an over-long prompt rather than truncating it - a window
        # that cannot hold the caller's prompt is a hard failure, not a silent cut.
        for bad in (None, "", "abc", "128k tokens", 0, -1, 100, 1048577, "1.5k", 1e9, True):
            self.assertIsNone(valid_context(bad), repr(bad))


class SelectContextTests(unittest.TestCase):
    """A selection may carry the context, and it lands in models.conf."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cadger-ctx-")
        self.models = Models(os.path.join(self.dir, "models.conf"),
                             os.path.join(self.dir, "known.list"))

    def test_context_is_written_with_the_selection(self):
        self.models.select("qwen4", "UD-IQ4_XS", context=262144)
        self.assertEqual(self.models.read()["CONTEXT"], "262144")

    def test_no_context_leaves_the_default_alone(self):
        self.models.select("qwen4", "UD-IQ4_XS")
        # There IS no shipped default: cadger presets nothing, so the engine's own window
        # stands until somebody asks for another one.
        self.assertNotIn("CONTEXT", self.models.read())

    def test_a_later_selection_keeps_the_context_it_was_given(self):
        self.models.select("qwen4", "UD-IQ4_XS", context=131072)
        self.models.select("qwen4", "UD-Q3_K_M")                  # a model switch
        self.assertEqual(self.models.read()["CONTEXT"], "131072")

    def test_tune_changes_the_window_and_keeps_the_model(self):
        self.models.select("qwen4", "UD-IQ4_XS")
        self.models.tune(context=262144)
        cfg = self.models.read()
        self.assertEqual(cfg["CONTEXT"], "262144")
        self.assertEqual(cfg["REF"], "qwen4/UD-IQ4_XS")
        self.assertEqual(cfg["FAMILY"], "qwen4")

    def test_tune_without_a_model_says_so(self):
        with self.assertRaises(ValueError):
            self.models.tune(context=131072)


class KvFormatTests(unittest.TestCase):
    """kv_error: one format refused, for a reason, and nothing else refused at all.

    The reason is the useful half. A caller told only "invalid" tries the same value
    again, and the one format worth refusing is refused for something specific it does:
    upstream runs it as fp16 in silence, the opposite of what asking for q4_0 wanted.
    """

    def test_q4_0_is_refused_with_the_reason(self):
        why = kv_error("q4_0")
        self.assertIsNotNone(why)
        self.assertIn("fp16", why)
        self.assertIn("q8_0", why, "the refusal names the way that works")

    def test_the_formats_that_work_pass(self):
        for good in ("q8_0", "f16", "bf16", "q5_1", "Q8_0", " q8_0 "):
            self.assertIsNone(kv_error(good), good)

    def test_nothing_a_person_types_is_refused_for_being_unknown(self):
        # cadger presets no KV format and refuses none: upstream's vocabulary grows, and a
        # closed list here would refuse a format that works tomorrow.
        self.assertIsNone(kv_error("q4_K_M_future"))

    def test_an_empty_or_impossible_value_is_refused(self):
        for bad in ("", "   ", "q8/0", "-q8", "a" * 40):
            self.assertIsNotNone(kv_error(bad), repr(bad))


class SetKeyTests(unittest.TestCase):
    """set_key: the same edit kv_set makes in shell, comments included."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cadger-setkey-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "settings.conf")

    def test_the_value_is_replaced_where_it_was_and_comments_survive(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("# why\nIDLE_TIMEOUT=60\n# after\n")
        set_key(self.path, "IDLE_TIMEOUT", "15")
        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "# why\nIDLE_TIMEOUT=15\n# after\n")

    def test_a_key_with_no_live_line_is_appended(self):
        # Which is how a setting that was only ever commented out gets a real one.
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("# ENGINE is documented here, commented out:\n#ENGINE=vllm\n")
        set_key(self.path, "ENGINE", "llamacpp")
        with open(self.path, encoding="utf-8") as fh:
            self.assertTrue(fh.read().endswith("\nENGINE=llamacpp\n"))

    def test_a_second_live_line_for_the_same_key_is_dropped(self):
        # kv_set in shell drops every matching line. This keeps one, so the file cannot
        # end up with a key whose winner depends on which reader looks at it.
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("K=1\nOTHER=x\nK=2\n")
        set_key(self.path, "K", "3")
        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "K=3\nOTHER=x\n")


if __name__ == "__main__":
    unittest.main()
